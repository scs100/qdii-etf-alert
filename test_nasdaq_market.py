"""Offline collector tests: python3 -m unittest test_nasdaq_market."""
from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import nasdaq_market as market

CODE, SYMBOL = "513100", "sh513100"
AT = datetime(2026, 11, 16, 14, 5, tzinfo=market.TZ)
PAST = ["2026-11-06", "2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"]
TODAY = "2026-11-16"
TARGET = {"code": CODE, "name": "纳指ETF国泰", "kind": "nasdaq100", "listed_type": "ETF"}


def quote(**updates):
    return {"code": CODE, "price": .94, "prev_close": 1., "iopv": 1., "change_pct": -6,
            "quote_time": "20261116140459", "trade_date": TODAY, **updates}


def bars(days=None, prices=None):
    days = [*PAST, TODAY] if days is None else days
    prices = [1.] * len(days) if prices is None else prices
    return [[day, str(price), str(price), str(price), str(price), "1000"]
            for day, price in zip(days, prices)]


def tencent(rows=None, key="qfqday", code=CODE):
    return {"data": {SYMBOL: {key: bars() if rows is None else rows,
                              "qt": {SYMBOL: ["1", "纳指ETF", code]}}}}


def calendar(rows=None):
    return {"data": {"sh000001": {"day": bars() if rows is None else rows}}}


def fake_api(q=None, primary=None, secondary=None, calendar_data=None, targets=None):
    targets = [TARGET] if targets is None else targets
    q = quote() if q is None else q
    calendar_data = calendar() if calendar_data is None else calendar_data
    primary = tencent() if primary is None else primary

    def get(url, timeout):
        value = calendar_data if "param=sh000001," in url else secondary if "eastmoney.com" in url else primary
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise OSError("provider offline")
        return json.dumps(value)

    return SimpleNamespace(load_fund_universe=Mock(return_value=targets),
                           discover_targets=Mock(return_value=targets),
                           fetch_tencent_quotes=Mock(return_value={CODE: q}),
                           tencent_symbol=lambda code: ("sz" if code.startswith("15") else "sh") + code,
                           http_get_retry=Mock(side_effect=get))


class NasdaqMarketTests(unittest.TestCase):
    def collect(self, **kwargs):
        at = kwargs.pop("at", AT)
        api = fake_api(**kwargs)
        return market.collect_snapshot(api, at), api

    def test_only_onshore_nasdaq_etfs_are_requested(self):
        targets = [TARGET,
                   {**TARGET, "code": "513500", "kind": "spx500"},
                   {**TARGET, "code": "161130", "listed_type": "LOF"}]
        snap, api = self.collect(targets=targets)
        api.discover_targets.assert_called_once_with(targets, False)
        api.fetch_tencent_quotes.assert_called_once_with([CODE])
        self.assertEqual([r["code"] for r in snap["rows"]], [CODE])
        row = snap["rows"][0]
        self.assertAlmostEqual(row["day_change_pct"], -6)
        self.assertAlmostEqual(row["week_change_pct"], -6)
        self.assertAlmostEqual(row["premium"], -6)
        self.assertEqual(row["week_start_date"], "2026-11-09")
        self.assertEqual(row["week_end_date"], TODAY)
        self.assertEqual(row["premium_basis"], "IOPV溢价")
        self.assertEqual(row["price_history_basis"], "tencent_qfqday")
        self.assertFalse(snap["errors"])

    def test_invalid_or_stale_quote_never_produces_metrics(self):
        for update in ({"code": "159941"}, {"price": 0}, {"price": "nan"}, {"price": "inf"},
                       {"quote_time": "20261113150000"}, {"quote_time": "20261116135959"},
                       {"quote_time": "20261116140601"}, {"quote_time": "20261116092959"},
                       {"trade_date": "2026-11-13"}):
            with self.subTest(update=update):
                snap, api = self.collect(q=quote(**update))
                self.assertEqual(snap["rows"], [])
                self.assertTrue(snap["errors"])
                api.http_get_retry.assert_not_called()
        accepted, _ = self.collect(q=quote(quote_time="20261116140600"))
        self.assertEqual(len(accepted["rows"]), 1)

    def test_missing_iopv_is_unknown_while_declines_remain_available(self):
        for value in (None, 0, "nan", "inf", -1):
            with self.subTest(value=value):
                snap, _ = self.collect(q=quote(iopv=value))
                row = snap["rows"][0]
                self.assertIsNone(row["premium"])
                self.assertIsNone(row["premium_date"])
                self.assertAlmostEqual(row["day_change_pct"], -6)
                self.assertAlmostEqual(row["week_change_pct"], -6)

    def test_daily_mismatch_does_not_hide_valid_premium(self):
        for update in ({"prev_close": None}, {"prev_close": "nan"}, {"change_pct": 0},
                       {"change_pct": None}, {"change_pct": "inf"}):
            with self.subTest(update=update):
                snap, _ = self.collect(q=quote(**update))
                row = snap["rows"][0]
                self.assertIsNone(row["day_change_pct"])
                self.assertAlmostEqual(row["premium"], -6)
                self.assertTrue(row["price_change_error"])

    def test_history_and_calendar_failure_preserve_daily_and_premium(self):
        cases = ({"primary": OSError("Tencent down")},
                 {"calendar_data": OSError("calendar down")},
                 {"calendar_data": calendar(bars(PAST))})
        for case in cases:
            with self.subTest(case=case):
                snap, _ = self.collect(**case)
                row = snap["rows"][0]
                self.assertAlmostEqual(row["day_change_pct"], -6)
                self.assertAlmostEqual(row["premium"], -6)
                self.assertIsNone(row["week_change_pct"])
                self.assertTrue(snap["errors"])

    def test_unadjusted_and_corrupt_history_cannot_become_weekly_crash(self):
        invalid = []
        invalid.append(tencent(key="day"))
        invalid.append(tencent(code="159941"))
        invalid.append(tencent(bars([*PAST, TODAY, "2026-11-17"])))
        invalid.append(tencent(bars([*PAST, PAST[-1], TODAY])))
        invalid.append(tencent(bars([day for day in [*PAST, TODAY] if day != "2026-11-10"])))
        invalid.append(tencent(bars(prices=[5, 5, 5, 5, 1, 1, 1])))
        invalid.append(tencent(bars(prices=[1, 1, 1, 1, 1, .9, .9])))
        bad_ohlc = bars()
        bad_ohlc[0][3] = ".5"
        invalid.append(tencent(bad_ohlc))
        for payload in invalid:
            with self.subTest(payload=payload):
                snap, _ = self.collect(primary=payload)
                row = snap["rows"][0]
                self.assertIsNone(row["week_change_pct"])
                self.assertAlmostEqual(row["day_change_pct"], -6)
                self.assertTrue(row["price_change_error"])

    def test_eastmoney_adjusted_fallback_is_validated(self):
        fallback = {"data": {"code": CODE,
                              "klines": [",".join(row) for row in bars()]}}
        snap, api = self.collect(primary=tencent(key="day"), secondary=fallback)
        self.assertAlmostEqual(snap["rows"][0]["week_change_pct"], -6)
        self.assertEqual(snap["rows"][0]["price_history_basis"], "eastmoney_fqt1")
        self.assertTrue(any("secid=1.513100" in c.args[0] and "fqt=1" in c.args[0]
                            for c in api.http_get_retry.call_args_list))
        for data in ({"data": None}, {"data": {**fallback["data"], "code": "159941"}},
                     {"data": {**fallback["data"], "klines": []}}):
            snap, _ = self.collect(primary=tencent(key="day"), secondary=data)
            self.assertIsNone(snap["rows"][0]["week_change_pct"])

    def test_1500_collection_uses_quote_time_to_choose_intraday_or_close(self):
        at = datetime(2026, 11, 16, 15, 0, tzinfo=market.TZ)
        current = bars(prices=[1] * 6 + [.93])
        snap, _ = self.collect(at=at, q=quote(quote_time="20261116145959"), primary=tencent(current))
        self.assertAlmostEqual(snap["rows"][0]["week_change_pct"], -6)
        self.assertEqual(snap["rows"][0]["week_start_date"], "2026-11-09")
        snap, _ = self.collect(at=at, q=quote(quote_time="20261116150000"), primary=tencent(current))
        self.assertIsNone(snap["rows"][0]["week_change_pct"])
        current[-1][1:5] = [".94"] * 4
        snap, _ = self.collect(at=at, q=quote(quote_time="20261116150000"), primary=tencent(current))
        self.assertAlmostEqual(snap["rows"][0]["week_change_pct"], -6)
        self.assertEqual(snap["rows"][0]["week_start_date"], "2026-11-09")

    def test_calendar_dates_alone_never_trigger_or_substitute_index_changes(self):
        insane_index = bars(prices=[1000, 900, 800, 700, 600, 500, 400])
        snap, _ = self.collect(calendar_data=calendar(insane_index))
        self.assertAlmostEqual(snap["rows"][0]["week_change_pct"], -6)
        self.assertAlmostEqual(snap["rows"][0]["day_change_pct"], -6)

    def test_collect_requires_timezone_and_real_targets(self):
        with self.assertRaises(ValueError):
            market.collect_snapshot(fake_api(), AT.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            market.collect_snapshot(fake_api(targets=[]), AT)


if __name__ == "__main__":
    unittest.main()
