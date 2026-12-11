"""The public CLI routes to the portable Nasdaq reminder without Web coupling."""
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import alert_schedule
import monitor
import nasdaq_alerts


class MonitorNasdaqTests(unittest.TestCase):
    def test_hourly_uses_fixed_combo_profile_despite_old_settings(self):
        at = datetime(2026, 12, 11, 10, 30, tzinfo=monitor.TZ)
        cfg = {"check_interval_minutes": 5, "premium_threshold_pct": 10,
               "nasdaq_daily_drop_threshold_pct": 2}
        with patch.object(monitor, "now_cn", return_value=at), \
                patch.object(nasdaq_alerts, "check_once", return_value=0) as check:
            self.assertEqual(monitor.cmd_hourly(cfg), 0)
        check.assert_called_once_with(monitor, monitor.STATE_DIR, at=at, alert=True)

    def test_no_alert_routes_without_consuming_acknowledgements(self):
        with patch.object(nasdaq_alerts, "check_once", return_value=0) as check:
            self.assertEqual(monitor.cmd_hourly({}, alert=False), 0)
        self.assertIs(check.call_args.kwargs["alert"], False)

    def test_watch_uses_same_profile(self):
        with patch.object(monitor, "cmd_hourly", return_value=0) as hourly:
            self.assertEqual(monitor.cmd_watch({}), 0)
        hourly.assert_called_once_with({})

    def test_install_selects_current_interpreter_and_reports_failure(self):
        with patch.object(alert_schedule, "install", return_value=SimpleNamespace(platform="darwin")) as install:
            self.assertEqual(monitor.cmd_install(), 0)
            install.assert_called_once_with(monitor.ROOT, monitor.sys.executable)
        with patch.object(alert_schedule, "install", side_effect=alert_schedule.ScheduleInstallError("Tk missing")):
            self.assertEqual(monitor.cmd_install(), 1)

    def test_cli_exposes_hourly_no_alert(self):
        with patch.object(monitor.sys, "argv", ["monitor.py", "hourly", "--no-alert"]), \
                patch.object(monitor, "load_config", return_value={}), \
                patch.object(monitor, "cmd_hourly", return_value=0) as hourly, \
                patch.object(monitor, "STATE_DIR", Path("/tmp")):
            self.assertEqual(monitor.main(), 0)
        hourly.assert_called_once_with({}, alert=False)


if __name__ == "__main__":
    unittest.main()
