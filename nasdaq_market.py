"""Fresh onshore Nasdaq ETF quotes and independently calendar-checked returns.

This collector deliberately avoids purchase quotas, feeder funds, US references,
and the local Web application. Missing history disables W, never a valid P or D.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
from typing import Any

TZ = timezone(timedelta(hours=8))
HISTORY_ENDPOINT = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"


def _positive(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _stock_payload(payload, symbol):
    data = payload["data"][symbol]
    reported = (data.get("qt") or {}).get(symbol)
    if reported is not None and (len(reported) < 3 or str(reported[2]) != symbol[2:]):
        raise ValueError("日线基金代码不匹配")
    return data


def _parse_bars(rows, end_day):
    if not isinstance(rows, list) or not rows:
        raise ValueError("前复权日线缺失")
    parsed = []
    previous_day = ""
    for cells in rows:
        if not isinstance(cells, (list, tuple)) or len(cells) < 5:
            raise ValueError("日线字段不足")
        day = datetime.strptime(str(cells[0]), "%Y-%m-%d").date()
        text = day.isoformat()
        if day.weekday() >= 5 or text > end_day or text <= previous_day:
            raise ValueError("日线含未来、重复、倒序或周末日期")
        opened, close, high, low = (_positive(cell) for cell in cells[1:5])
        if any(value is None for value in (opened, close, high, low)):
            raise ValueError("日线OHLC不是有限正数")
        if low > min(opened, close) + 1e-9 or high < max(opened, close) - 1e-9 or low > high:
            raise ValueError("日线OHLC不一致")
        # A mixed raw/adjusted split must never become a large weekly crash.
        if parsed and abs(close / parsed[-1][1] - 1) > .35:
            raise ValueError("前复权日线异常跳变，无法确认份额拆分已经调整")
        parsed.append((text, close))
        previous_day = text
    return parsed


def _calendar(api, at):
    """Use only dates from a domestic index, never its return as a signal."""
    symbol = "sh000001"
    raw = api.http_get_retry(f"{HISTORY_ENDPOINT}?param={symbol},day,,,16,qfq", timeout=8)
    data = _stock_payload(json.loads(raw), symbol)
    rows = data.get("qfqday") or data.get("day")
    if not isinstance(rows, list) or not rows:
        raise ValueError("境内交易日历缺失")
    dates = []
    for row in rows:
        day = datetime.strptime(str(row[0]), "%Y-%m-%d").date()
        text = day.isoformat()
        if day.weekday() >= 5 or text > at.date().isoformat() or (dates and text <= dates[-1]):
            raise ValueError("境内交易日历含未来、重复、倒序或周末日期")
        dates.append(text)
    if dates[-1] != at.date().isoformat():
        raise ValueError("境内交易日历尚未更新到今日")
    return dates


def _weekly(bars, row, calendar):
    end = row["trade_date"]
    position = calendar.index(end)
    if position < 5:
        raise ValueError("境内交易日历不足5个已完成交易日")
    required = calendar[position - 5:position]
    mapping = dict(bars)
    if any(day not in mapping for day in required):
        raise ValueError("前复权日线缺失5交易日窗口内的境内交易日")
    calendar_set = set(calendar)
    if any(calendar[0] <= day <= end and day not in calendar_set for day in mapping):
        raise ValueError("基金日线与境内交易日历不一致")
    previous = row["prev_close"]
    if previous is None:
        raise ValueError("昨收缺失，不能校验前复权日线")
    if abs(mapping[required[-1]] - previous) > max(.00101, previous * .0005):
        raise ValueError("昨收与前复权日线不一致")
    stamp = datetime.strptime(row["quote_time"], "%Y%m%d%H%M%S")
    # A fresh 14:59 quote collected at 15:00 remains an intraday observation.
    if stamp.hour * 60 + stamp.minute >= 900:
        if end not in mapping or abs(mapping[end] - row["price"]) > max(.00101, row["price"] * .0005):
            raise ValueError("收盘报价缺少同日前复权收盘确认")
    change = _finite((row["price"] / mapping[required[0]] - 1) * 100)
    if change is None:
        raise ValueError("周涨跌计算不是有限数值")
    return {"week_change_pct": change,
            "week_start_date": required[0], "week_end_date": end}


def _fetch_weekly(api, row, calendar):
    code = row["code"]
    symbol = api.tencent_symbol(code)
    failures = []
    for source in ("tencent_qfqday", "eastmoney_fqt1"):
        try:
            if source == "tencent_qfqday":
                raw = api.http_get_retry(f"{HISTORY_ENDPOINT}?param={symbol},day,,,16,qfq", timeout=8)
                data = _stock_payload(json.loads(raw), symbol)
                # Never silently reinterpret an unadjusted `day` as adjusted.
                rows = data.get("qfqday")
            else:
                secid = f"{'0' if code.startswith('15') else '1'}.{code}"
                url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
                       f"?secid={secid}&klt=101&fqt=1&end=20500101&lmt=16"
                       "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61")
                data = json.loads(api.http_get_retry(url, timeout=8)).get("data")
                if not data or str(data.get("code")) != code:
                    raise ValueError("备用前复权日线基金代码不匹配")
                rows = [text.split(",") for text in data.get("klines") or []]
            bars = _parse_bars(rows, row["trade_date"])
            return {**_weekly(bars, row, calendar), "price_history_basis": source}, None
        except Exception as exc:  # noqa: BLE001 - individual providers may fail.
            failures.append(f"{source}: {exc}")
    return {}, "; ".join(failures)


def _quote_row(target, quote, at):
    code = target["code"]
    if not quote or str(quote.get("code") or "") != code:
        raise ValueError("报价缺失或基金代码不匹配")
    stamp = str(quote.get("quote_time") or "")
    quote_at = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=TZ)
    if (quote_at.date() != at.date() or quote_at.weekday() >= 5
            or quote_at.hour * 60 + quote_at.minute < 570
            or quote_at > at + timedelta(seconds=60)
            or at - quote_at > timedelta(minutes=5)
            or quote.get("trade_date") not in (None, "", at.date().isoformat())):
        raise ValueError("报价不是今日开盘后5分钟内有效行情，或时间在未来")
    price = _positive(quote.get("price"))
    if price is None:
        raise ValueError("现价不是有限正数")
    previous, iopv = _positive(quote.get("prev_close")), _positive(quote.get("iopv"))
    premium = (price / iopv - 1) * 100 if iopv is not None else None
    premium = _finite(premium)
    row: dict[str, Any] = {**target, "price": price, "prev_close": previous,
                           "iopv": iopv, "premium": premium, "premium_basis": "IOPV溢价",
                           "premium_date": at.date().isoformat() if premium is not None else None,
                           "trade_date": at.date().isoformat(), "quote_time": stamp,
                           "day_change_pct": None, "week_change_pct": None,
                           "week_start_date": None, "week_end_date": None,
                           "price_history_basis": "unavailable", "price_change_error": None}
    reported = _finite(quote.get("change_pct"))
    daily = _finite((price / previous - 1) * 100) if previous is not None else None
    if daily is not None and reported is not None and abs(daily - reported) <= .05 + 1e-10:
        row["day_change_pct"] = daily
    else:
        row["price_change_error"] = "日涨跌未知：现价/昨收无效，或与报价涨跌幅不一致"
    return row


def collect_snapshot(api, at):
    """Collect only fresh Nasdaq-100 onshore ETFs using the committed monitor API."""
    if at.tzinfo is None:
        raise ValueError("采集时间必须带时区")
    at = at.astimezone(TZ)
    targets = [target for target in api.discover_targets(api.load_fund_universe(), False)
               if target.get("kind") == "nasdaq100" and target.get("listed_type") == "ETF"]
    if not targets:
        raise ValueError("未发现纳指100场内ETF")
    quotes = api.fetch_tencent_quotes([target["code"] for target in targets])
    rows, errors = [], []
    for target in targets:
        try:
            rows.append(_quote_row(target, quotes.get(target["code"]), at))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{target['code']} 行情不可用: {exc}")
    if not rows:
        return {"ts": at.isoformat(timespec="seconds"), "trade_date": at.date().isoformat(),
                "rows": [], "errors": errors}
    try:
        calendar = _calendar(api, at)
        calendar_error = None
    except Exception as exc:  # noqa: BLE001
        calendar, calendar_error = None, f"境内交易日历不可用: {exc}"

    def complete(row):
        if calendar is None:
            changes, error = {}, calendar_error
        else:
            changes, error = _fetch_weekly(api, row, calendar)
        row.update(changes)
        if error:
            row["price_change_error"] = "; ".join(filter(None, (row["price_change_error"], error)))
        return row

    with ThreadPoolExecutor(max_workers=min(5, len(rows))) as pool:
        rows = list(pool.map(complete, rows))
    errors.extend(f"{row['code']} {row['price_change_error']}" for row in rows if row["price_change_error"])
    return {"ts": at.isoformat(timespec="seconds"), "trade_date": at.date().isoformat(),
            "rows": rows, "errors": errors}
