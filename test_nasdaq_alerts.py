"""Offline rule, episode, cadence and popup-worker checks for Nasdaq alerts."""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import fcntl
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import nasdaq_alerts

TZ = timezone(timedelta(hours=8))
AT = datetime(2026, 12, 11, 10, 30, tzinfo=TZ)


def row(at=AT, **changes):
    value = {"code": "513100", "name": "纳指ETF国泰", "kind": "nasdaq100",
             "listed_type": "ETF", "quote_time": at.strftime("%Y%m%d%H%M%S"),
             "trade_date": at.date().isoformat(), "premium_basis": "IOPV溢价",
             "premium_date": at.date().isoformat(), "premium": 4.9,
             "day_change_pct": -.5, "week_change_pct": -.5,
             "price": 2.1, "premium_nav": 2.0}
    return {**value, **changes}


def snapshot(rows=None, at=AT):
    return {"ts": at.isoformat(), "trade_date": at.date().isoformat(),
            "rows": [row(at)] if rows is None else rows}


class NasdaqRuleTests(unittest.TestCase):
    def evaluate(self, **changes):
        return nasdaq_alerts.evaluate(row(**changes), AT)

    def test_premium_or_daily_and_weekly_rule(self):
        cases = [({"premium": 4.99, "day_change_pct": None, "week_change_pct": None}, True),
                 ({"premium": 6., "day_change_pct": -3.1, "week_change_pct": -5.1}, True),
                 ({"premium": None, "day_change_pct": -3.1, "week_change_pct": -5.1}, True),
                 ({"premium": 6., "day_change_pct": -3.1, "week_change_pct": -4.9}, False),
                 ({"premium": 6., "day_change_pct": -2.9, "week_change_pct": -5.1}, False),
                 ({"premium": 6., "day_change_pct": -.5, "week_change_pct": -.5}, False)]
        for values, expected in cases:
            with self.subTest(values=values):
                actual, reasons = self.evaluate(**values)
                self.assertIs(actual, expected)
                self.assertIsInstance(reasons, list)
                if expected:
                    self.assertTrue(reasons)

    def test_thresholds_are_strict_and_floating_point_safe(self):
        for premium, daily, weekly in ((5., -3., -5.), (5., -3.1, -5.), (5., -3., -5.1),
                                       (5., -3.000000000000002, -5.1)):
            with self.subTest(premium=premium, daily=daily, weekly=weekly):
                actual, _ = self.evaluate(premium=premium, day_change_pct=daily, week_change_pct=weekly)
                self.assertIs(actual, False)

    def test_unknown_values_use_three_valued_logic(self):
        cases = [({"premium": None, "day_change_pct": None, "week_change_pct": None}, None),
                 ({"premium": float("nan"), "day_change_pct": None, "week_change_pct": None}, None),
                 ({"premium": float("inf"), "day_change_pct": None, "week_change_pct": None}, None),
                 ({"premium": 6., "day_change_pct": None, "week_change_pct": -6.}, None),
                 ({"premium": 6., "day_change_pct": None, "week_change_pct": -4.}, False),
                 ({"premium": None, "day_change_pct": -2., "week_change_pct": -6.}, None)]
        for values, expected in cases:
            with self.subTest(values=values):
                self.assertIs(self.evaluate(**values)[0], expected)

    def test_stale_or_wrong_date_quotes_cannot_trigger(self):
        values = [row(AT - timedelta(minutes=90)),
                  row(AT - timedelta(days=1)),
                  row(AT + timedelta(hours=1)),
                  row(quote_time="invalid"),
                  row(trade_date="2026-12-10")]
        for value in values:
            with self.subTest(value=value):
                self.assertIsNone(nasdaq_alerts.evaluate(value, AT)[0])

    def test_stale_premium_reference_does_not_disable_valid_declines(self):
        self.assertIsNone(self.evaluate(premium_date="2026-12-10")[0])
        self.assertIs(self.evaluate(premium_date="2026-12-10", day_change_pct=-3.1,
                                   week_change_pct=-5.1)[0], True)
        self.assertIsNone(self.evaluate(premium_basis="静态净值溢价")[0])


class NasdaqStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="qdii-nasdaq-test-")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.api = SimpleNamespace(log=Mock(), now_cn=lambda: AT)

    def update(self, at=AT, **changes):
        return nasdaq_alerts.update_snapshot(self.folder, snapshot([row(at, **changes)], at), at)

    def pending(self):
        return nasdaq_alerts.pending_items(self.folder)

    def test_only_nasdaq_etfs_are_considered(self):
        rows = [row(), row(code="513500", kind="spx500", name="标普500ETF"),
                row(code="160213", listed_type="LOF")]
        items = nasdaq_alerts.update_snapshot(self.folder, snapshot(rows), AT)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["row"]["code"], "513100")

    def test_episode_id_stays_stable_and_acknowledgement_stops_repeats(self):
        first = self.update()
        self.assertEqual(len(first), 1)
        same = self.update(AT + timedelta(minutes=30), premium=4.5)
        self.assertEqual([i["id"] for i in same], [i["id"] for i in first])
        self.assertTrue(nasdaq_alerts.acknowledge(self.folder, [first[0]["id"]]))
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.update(AT + timedelta(minutes=60), premium=4.2), [])

    def test_false_then_true_starts_a_new_episode(self):
        first = self.update()
        nasdaq_alerts.acknowledge(self.folder, [first[0]["id"]])
        self.update(AT + timedelta(minutes=30), premium=8., day_change_pct=0., week_change_pct=0.)
        again = self.update(AT + timedelta(minutes=60), premium=4.8)
        self.assertEqual(len(again), 1)
        self.assertNotEqual(again[0]["id"], first[0]["id"])

    def test_unknown_does_not_reset_acknowledged_episode(self):
        first = self.update()
        nasdaq_alerts.acknowledge(self.folder, [first[0]["id"]])
        self.update(AT + timedelta(minutes=30), premium=None, day_change_pct=None, week_change_pct=None)
        self.assertEqual(self.update(AT + timedelta(minutes=60), premium=4.8), [])

    def test_switching_true_branches_does_not_create_new_episode(self):
        first = self.update()
        nasdaq_alerts.acknowledge(self.folder, [first[0]["id"]])
        self.assertEqual(self.update(AT + timedelta(minutes=30), premium=8.,
                                     day_change_pct=-3.5, week_change_pct=-6.), [])

    def test_recovery_keeps_unacknowledged_alert_pending(self):
        first = self.update()
        recovered = self.update(AT + timedelta(minutes=30), premium=8., day_change_pct=0., week_change_pct=0.)
        self.assertEqual([i["id"] for i in recovered], [i["id"] for i in first])
        self.assertEqual([i["id"] for i in self.pending()], [i["id"] for i in first])

    def test_acknowledging_displayed_ids_does_not_acknowledge_new_arrivals(self):
        displayed = self.update()
        later_at = AT + timedelta(minutes=30)
        later = nasdaq_alerts.update_snapshot(self.folder, snapshot([row(later_at),
                    row(later_at, code="159941", name="纳指ETF广发")], later_at), later_at)
        self.assertEqual(len(later), 2)
        self.assertTrue(nasdaq_alerts.acknowledge(self.folder, [i["id"] for i in displayed]))
        self.assertEqual([i["row"]["code"] for i in self.pending()], ["159941"])

    def test_half_hour_slot_deduplicates_successful_checks(self):
        collector = Mock(side_effect=lambda api, at: snapshot([row(at)], at))
        with patch.object(nasdaq_alerts, "collect_snapshot", collector), \
                patch.object(nasdaq_alerts, "spawn_worker", return_value=True) as spawn:
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)
            self.assertEqual(collector.call_count, 1)
            # A duplicate scheduler invocation may restart a failed pending
            # worker; the worker's own lock prevents duplicate actual windows.
            self.assertEqual(spawn.call_count, 2)
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT + timedelta(minutes=30)), 0)
            self.assertEqual(collector.call_count, 2)
            self.assertEqual(len(self.pending()), 1)

    def test_checks_skip_non_half_hour_and_closed_market(self):
        invalid = [AT + timedelta(minutes=5), AT.replace(hour=12, minute=0),
                   AT.replace(hour=8, minute=30), AT + timedelta(days=1)]
        with patch.object(nasdaq_alerts, "collect_snapshot") as collect, \
                patch.object(nasdaq_alerts, "spawn_worker") as spawn:
            for at in invalid:
                self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=at), 0)
            collect.assert_not_called()
            spawn.assert_not_called()

    def test_collection_failure_does_not_consume_slot_and_can_retry(self):
        with patch.object(nasdaq_alerts, "collect_snapshot", side_effect=[RuntimeError("offline"), snapshot()]) as collect, \
                patch.object(nasdaq_alerts, "spawn_worker", return_value=True):
            self.assertNotEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)
            self.assertEqual(self.pending(), [])
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)
            self.assertEqual(collect.call_count, 2)
            self.assertEqual(len(self.pending()), 1)

    def test_all_unknown_metrics_do_not_consume_slot(self):
        unknown = snapshot([row(premium=None, day_change_pct=None, week_change_pct=None)])
        with patch.object(nasdaq_alerts, "collect_snapshot", side_effect=[unknown, snapshot()]) as collect, \
                patch.object(nasdaq_alerts, "spawn_worker", return_value=True):
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 1)
            self.assertEqual(self.pending(), [])
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)
            self.assertEqual(collect.call_count, 2)

    def test_slow_collection_rechecks_freshness_before_publication(self):
        self.api.now_cn = lambda: AT + timedelta(minutes=6)
        with patch.object(nasdaq_alerts, "collect_snapshot", return_value=snapshot()), \
                patch.object(nasdaq_alerts, "spawn_worker") as spawn:
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 1)
            self.assertEqual(self.pending(), [])
            spawn.assert_not_called()
        self.api.now_cn = lambda: AT
        with patch.object(nasdaq_alerts, "collect_snapshot", return_value=snapshot()), \
                patch.object(nasdaq_alerts, "spawn_worker", return_value=True):
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)

    def test_worker_launch_failure_keeps_pending_and_retries(self):
        with patch.object(nasdaq_alerts, "collect_snapshot", return_value=snapshot()), \
                patch.object(nasdaq_alerts, "spawn_worker", side_effect=[OSError("cannot launch worker"), None]) as spawn:
            self.assertNotEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)
            original = self.pending()
            self.assertEqual(len(original), 1)
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)
            self.assertEqual(spawn.call_count, 2)
            self.assertEqual([i["id"] for i in self.pending()], [i["id"] for i in original])

    def test_corrupt_state_cannot_silently_discard_acknowledgements(self):
        state_file = self.folder / "nasdaq-combo.json"
        state_file.write_text("invalid json")
        with patch.object(nasdaq_alerts, "collect_snapshot") as collect, \
                patch.object(nasdaq_alerts, "spawn_worker") as spawn:
            self.assertNotEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT), 0)
            self.assertEqual(state_file.read_text(), "invalid json")
            collect.assert_not_called()
            spawn.assert_not_called()

    def test_no_alert_collection_does_not_change_episodes_ack_or_slots(self):
        self.update()
        state_file = self.folder / "nasdaq-combo.json"
        before = state_file.read_bytes()
        with patch.object(nasdaq_alerts, "collect_snapshot", return_value=snapshot([row(premium=8.)])), \
                patch.object(nasdaq_alerts, "spawn_worker") as spawn, redirect_stdout(StringIO()):
            self.assertEqual(nasdaq_alerts.check_once(self.api, self.folder, at=AT, alert=False), 0)
            self.assertEqual(state_file.read_bytes(), before)
            spawn.assert_not_called()

    def test_popup_failure_does_not_acknowledge_alert(self):
        before = self.update()
        popup = Mock(return_value=False)
        with self.assertLogs(level="ERROR"):
            self.assertNotEqual(nasdaq_alerts.popup_worker(self.folder, popup=popup), 0)
        self.assertEqual([i["id"] for i in self.pending()], [i["id"] for i in before])
        popup.assert_called_once()

    def test_popup_confirm_callback_acknowledges_visible_items(self):
        self.update()
        def popup(title, body, acknowledged, confirm_callback, **options):
            rendered = body() if callable(body) else body
            self.assertIn("513100", rendered)
            self.assertFalse(acknowledged())
            self.assertEqual(options.get("reminder_seconds", 1800), 1800)
            confirm_callback()
            self.assertTrue(acknowledged())
            return True
        self.assertEqual(nasdaq_alerts.popup_worker(self.folder, popup=popup), 0)
        self.assertEqual(self.pending(), [])

    def test_new_episode_arriving_at_confirmation_is_shown_separately(self):
        self.update()
        calls = []
        def popup(title, body, acknowledged, confirm_callback, **options):
            rendered = body()
            calls.append(rendered)
            if len(calls) == 1:
                self.assertIn("513100", rendered)
                nasdaq_alerts.update_snapshot(self.folder, snapshot([row(),
                    row(code="159941", name="纳指ETF广发")]), AT)
                confirm_callback()
                self.assertTrue(acknowledged())
                self.assertEqual([i["row"]["code"] for i in self.pending()], ["159941"])
            else:
                self.assertEqual(len(calls), 2)
                self.assertIn("159941", rendered)
                self.assertNotIn("513100", rendered)
                confirm_callback()
                self.assertTrue(acknowledged())
            return True
        self.assertEqual(nasdaq_alerts.popup_worker(self.folder, popup=popup), 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.pending(), [])

    def test_popup_worker_lock_prevents_duplicate_window(self):
        before = self.update()
        lock_path = self.folder / "nasdaq-popup.lock"
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                popup = Mock(side_effect=AssertionError("duplicate popup"))
                self.assertEqual(nasdaq_alerts.popup_worker(self.folder, popup=popup), 0)
                popup.assert_not_called()
                self.assertEqual([i["id"] for i in self.pending()], [i["id"] for i in before])
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


if __name__ == "__main__":
    unittest.main()
