#!/usr/bin/env python3
"""Thirty-minute Nasdaq combination alerts with durable explicit acknowledgement."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from nasdaq_market import collect_snapshot

TZ = timezone(timedelta(hours=8))
INTERVAL_SECONDS = 1800
STATE_FILE = "nasdaq-combo.json"
RULE = "IOPV溢价<5% 或（日跌>3% 且 近5交易日跌>5%）"
EPSILON = 1e-10


def now_cn():
    return datetime.now(TZ)


def is_check_time(at):
    at = at.astimezone(TZ)
    minutes = at.hour * 60 + at.minute
    return at.weekday() < 5 and at.minute in (0, 30) and (
        570 <= minutes <= 690 or 780 <= minutes <= 900)


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def evaluate(row, at):
    """Three-valued rule; unknown data must not fabricate a reset or a trigger."""
    at = at.astimezone(TZ)
    if row.get("kind") != "nasdaq100" or row.get("listed_type") != "ETF":
        return None, []
    try:
        stamp = datetime.strptime(str(row.get("quote_time") or ""), "%Y%m%d%H%M%S").replace(tzinfo=TZ)
    except ValueError:
        return None, []
    if (stamp.date() != at.date() or row.get("trade_date") != stamp.date().isoformat()
            or stamp.hour * 60 + stamp.minute < 570 or stamp > at + timedelta(seconds=60)
            or at - stamp > timedelta(minutes=5)):
        return None, []
    premium = _number(row.get("premium"))
    if row.get("premium_basis") != "IOPV溢价" or row.get("premium_date") != row.get("trade_date"):
        premium = None
    daily, weekly = _number(row.get("day_change_pct")), _number(row.get("week_change_pct"))
    low = None if premium is None else premium < 5 - EPSILON
    d = None if daily is None else daily < -3 - EPSILON
    w = None if weekly is None else weekly < -5 - EPSILON
    combined = True if d is True and w is True else False if d is False or w is False else None
    result = True if low is True or combined is True else False if low is False and combined is False else None
    reasons = []
    if low is True:
        reasons.append("IOPV溢价<5%")
    if combined is True:
        reasons.append("日跌>3% 且 近5交易日跌>5%")
    return result, reasons


@contextmanager
def _lock(state_dir, name, blocking=True):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / name).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        try:
            yield handle
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read(state_dir):
    path = Path(state_dir) / STATE_FILE
    if not path.exists():
        return {"version": 1, "episodes": {}, "pending": {}, "acked": {}}
    # Corruption is an error, never a new empty state which could lose acknowledgements.
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1 or any(not isinstance(data.get(k), dict) for k in ("episodes", "pending", "acked")):
        raise ValueError("纳指提醒状态文件格式无效")
    return data


def _write(state_dir, data):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".nasdaq-combo-", suffix=".tmp", dir=state_dir)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, state_dir / STATE_FILE)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _safe(value):
    """State must remain valid JSON even when a provider returns NaN."""
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def pending_items(state_dir):
    with _lock(state_dir, "nasdaq-state.lock"):
        state = _read(state_dir)
        return [item for key, item in sorted(state["pending"].items()) if key not in state["acked"]]


def update_snapshot(state_dir, snap, at, check_slot=None):
    at = at.astimezone(TZ)
    with _lock(state_dir, "nasdaq-state.lock"):
        state = _read(state_dir)
        for row in snap.get("rows", []):
            truth, reasons = evaluate(row, at)
            code = str(row.get("code") or "")
            if not code or row.get("kind") != "nasdaq100" or row.get("listed_type") != "ETF":
                continue
            previous = state["episodes"].get(code, {})
            stamp = str(row.get("quote_time") or "")
            if stamp < previous.get("asof", ""):
                continue
            if truth is None:
                # Missing or stale data cannot retire a confirmed ongoing episode.
                continue
            sequence = int(previous.get("sequence", 0))
            if truth:
                if previous.get("active"):
                    alert_id = previous["id"]
                else:
                    sequence += 1
                    alert_id = f"nasdaq-combo-{code}-{sequence}"
                state["episodes"][code] = {"active": True, "sequence": sequence,
                                           "id": alert_id, "asof": stamp}
                if alert_id not in state["acked"]:
                    old = state["pending"].get(alert_id, {})
                    state["pending"][alert_id] = {"id": alert_id, "code": code, "name": row.get("name", ""),
                        "first_trigger": old.get("first_trigger") or at.isoformat(timespec="seconds"),
                        "updated_at": at.isoformat(timespec="seconds"), "row": _safe(row),
                        "reasons": reasons, "still_triggered": True}
            else:
                state["episodes"][code] = {**previous, "active": False, "sequence": sequence, "asof": stamp}
                if previous.get("id") in state["pending"]:
                    state["pending"][previous["id"]].update(row=_safe(row), still_triggered=False,
                        updated_at=at.isoformat(timespec="seconds"))
        state["last_check_slot"] = (check_slot or at).astimezone(TZ).strftime("%Y-%m-%dT%H:%M")
        state["snapshot"] = _safe(snap)
        _write(state_dir, state)
        return [item for key, item in sorted(state["pending"].items()) if key not in state["acked"]]


def acknowledge(state_dir, ids):
    """Only acknowledge IDs actually displayed, never newly arrived hidden alerts."""
    if not ids:
        return False
    with _lock(state_dir, "nasdaq-state.lock"):
        state = _read(state_dir)
        stamp = now_cn().isoformat(timespec="seconds")
        for alert_id in ids:
            if alert_id in state["pending"]:
                state["acked"][alert_id] = stamp
                del state["pending"][alert_id]
        _write(state_dir, state)
    return True


def spawn_worker(state_dir):
    state_dir = Path(state_dir).resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    try:
        with _lock(state_dir, "nasdaq-popup.lock", blocking=False):
            pass
    except BlockingIOError:
        return True
    with (state_dir / "nasdaq-popup.log").open("a", encoding="utf-8") as log:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "popup-worker", "--state-dir", str(state_dir)],
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
    return True


def _log(api, message):
    if callable(getattr(api, "log", None)):
        api.log(message)
    else:
        logging.info(message)


def check_once(api, state_dir, at=None, alert=True):
    at = (at or api.now_cn()).astimezone(TZ)
    state_dir = Path(state_dir)
    try:
        # A previous unconfirmed alert survives restarts and the end of trading.
        if alert and pending_items(state_dir):
            if spawn_worker(state_dir) is False:
                raise RuntimeError("启动纳指持久弹窗失败")
        if not is_check_time(at):
            _log(api, "非纳指30分钟检查时点，跳过新行情")
            return 0
        with _lock(state_dir, "nasdaq-check.lock", blocking=False):
            if alert:
                with _lock(state_dir, "nasdaq-state.lock"):
                    if _read(state_dir).get("last_check_slot") == at.strftime("%Y-%m-%dT%H:%M"):
                        return 0
            snap = collect_snapshot(api, at)
            for error in snap.get("errors", []):
                _log(api, f"纳指行情部分不可用: {error}")
            if not snap.get("rows"):
                raise RuntimeError("没有可核实的场内纳指ETF行情")
            finished = max(at, api.now_cn().astimezone(TZ))
            if all(evaluate(row, finished)[0] is None for row in snap["rows"]):
                raise RuntimeError("全部组合条件未知或采集完成时行情已过期，本轮不消耗检查时点")
            if not alert:
                print(json.dumps(_safe(snap), ensure_ascii=False, indent=2, allow_nan=False))
                return 0
            pending = update_snapshot(state_dir, snap, finished, check_slot=at)
            if pending:
                if spawn_worker(state_dir) is False:
                    raise RuntimeError("启动纳指持久弹窗失败")
            _log(api, f"纳指组合检查完成：{len(snap['rows'])}只，{len(pending)}项待确认；{RULE}")
        return 0
    except BlockingIOError:
        _log(api, "已有纳指检查正在运行，跳过重复检查")
        return 0
    except Exception as exc:
        _log(api, f"纳指组合检查失败（保留原提醒与确认状态）: {exc}")
        return 1


def _percent(value):
    number = _number(value)
    return "不可用" if number is None else f"{number:+.2f}%"


def format_pending(items):
    lines = ["纳指100场内ETF组合提醒", RULE,
             "未确认时窗口保持，每30分钟重新置前；只有点“确认收到”才停止本次提醒。", ""]
    for item in items:
        row = item["row"]
        lines += [f"{item['code']} {item.get('name', '')}",
                  f"日涨跌 {_percent(row.get('day_change_pct'))}；近5交易日 {_percent(row.get('week_change_pct'))}",
                  f"IOPV溢价 {_percent(row.get('premium'))}；现价 {row.get('price', '不可用')}",
                  f"触发：{'；'.join(item['reasons'])}",
                  f"行情时间 {row.get('quote_time', '不可用')}；首次触发 {item['first_trigger']}",
                  f"周区间 {row.get('week_start_date') or '不可用'} 至 {row.get('week_end_date') or '不可用'}"]
        if not item.get("still_triggered", True):
            lines.append("最新行情条件已恢复；历史触发仍等待你确认。")
        lines.append("")
    lines += ["确认后，同一持续命中不重复提醒；条件明确恢复后再命中，会产生新提醒。",
              "跌幅为这只ETF自身场内价格变化；IOPV为参考净值。"]
    return "\n".join(lines)


def popup_worker(state_dir, popup=None):
    if popup is None:
        from desktop_popup import show_persistent
        popup = show_persistent
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    handle = (state_dir / "nasdaq-popup.lock").open("a")
    acquired = False
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            return 0
        while True:
            displayed = []

            def body():
                items = pending_items(state_dir)
                content = format_pending(items)
                displayed[:] = [item["id"] for item in items]
                return content

            def acknowledged():
                with _lock(state_dir, "nasdaq-state.lock"):
                    state = _read(state_dir)
                    return not displayed or all(key in state["acked"] for key in displayed)

            def confirm():
                return acknowledge(state_dir, list(displayed))

            if not popup("纳指组合提醒 · 确认收到后停止", body, acknowledged, confirm,
                         reminder_seconds=INTERVAL_SECONDS):
                logging.error("持久弹窗未完成，待确认记录已保留；下次检查重试")
                return 1
            # Release the worker lock while holding state lock, so a publisher
            # cannot miss the handover between an empty queue and worker exit.
            with _lock(state_dir, "nasdaq-state.lock"):
                if not _read(state_dir)["pending"]:
                    fcntl.flock(handle, fcntl.LOCK_UN)
                    acquired = False
                    return 0
    except Exception:
        logging.exception("纳指持久弹窗失败；未确认的提醒保持待处理")
        return 1
    finally:
        if acquired:
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("popup-worker",))
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/share/qdii-etf-alert")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return popup_worker(args.state_dir)


if __name__ == "__main__":
    raise SystemExit(main())
