"""Offline rendering and activation failure tests; no real user jobs are installed."""
from __future__ import annotations

import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import alert_schedule as schedule


class RecordingRunner:
    def __init__(self, fail_on=None, returncode=1, bootout_code=113):
        self.calls = []
        self.fail_on = fail_on
        self.returncode = returncode
        self.bootout_code = bootout_code

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        code = self.bootout_code if args[:2] == ["launchctl", "bootout"] else 0
        if self.fail_on and self.fail_on in args:
            code = self.returncode
        return subprocess.CompletedProcess(args, code, stdout="", stderr="activation rejected" if code else "")


class ScheduleTests(unittest.TestCase):
    def test_linux_render_uses_selected_paths_and_china_half_hour_slots(self):
        plan = schedule.prepare("/tmp/我的 repo %$", "/tmp/python executable", "linux", home="/tmp/home")
        service, timer = [item.content.decode() for item in plan.files]
        self.assertIn('WorkingDirectory=/tmp/我的 repo %%$/', service)
        self.assertIn('ExecStart="/tmp/python executable" "/tmp/我的 repo %%$$/monitor.py" hourly', service)
        self.assertIn("KillMode=process", service)
        self.assertNotIn("/home/jdhc", service)
        self.assertNotIn("DISPLAY=:1", service)
        self.assertNotIn("XDG_RUNTIME_DIR", service)
        self.assertIn("09:30:00 Asia/Shanghai", timer)
        self.assertIn("10,11:00,30:00 Asia/Shanghai", timer)
        self.assertIn("13,14:00,30:00 Asia/Shanghai", timer)
        self.assertIn("15:00:00 Asia/Shanghai", timer)
        self.assertIn("Persistent=false", timer)
        self.assertIn("OnStartupSec=15s", timer)
        self.assertEqual(plan.commands[-1], ("systemctl", "--user", "restart", "qdii-etf-alert.timer"))

    def test_mac_plist_preserves_literal_arguments_and_uses_gui_domain(self):
        root = '/tmp/我的 repo "$(echo unsafe)"'
        plan = schedule.prepare(root, "/opt/Python 3/python3", "darwin", home="/tmp/home", uid=501)
        data = plistlib.loads(plan.files[0].content)
        self.assertEqual(data["ProgramArguments"], ["/opt/Python 3/python3", root + "/monitor.py", "hourly"])
        self.assertEqual(data["WorkingDirectory"], root)
        self.assertEqual(data["StartInterval"], 60)
        self.assertNotIn("StartCalendarInterval", data)
        self.assertTrue(data["RunAtLoad"])
        self.assertEqual(data["LimitLoadToSessionType"], "Aqua")
        self.assertTrue(data["AbandonProcessGroup"])
        self.assertEqual(plan.commands[0], ("launchctl", "bootout", "gui/501/com.qdii-etf-alert.nasdaq"))
        self.assertEqual(plan.commands[2][1:3], ("bootstrap", "gui/501"))
        self.assertEqual(plan.files[0].path, Path("/tmp/home/Library/LaunchAgents/com.qdii-etf-alert.nasdaq.plist"))

    def test_prepare_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "unused-home"
            plan = schedule.prepare(tmp, sys.executable, "darwin", home=home, uid=501)
            self.assertFalse(home.exists())
            self.assertFalse(any(item.path.exists() for item in plan.files))

    def test_linux_install_writes_only_alert_units_and_refreshes_graphical_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            (root / "monitor.py").write_text("# fixture")
            home = Path(tmp) / "home"
            runner = RecordingRunner()
            with patch.dict(os.environ, {"DISPLAY": ":9", "XAUTHORITY": "/tmp/auth"}, clear=True):
                plan = schedule.install(root, sys.executable, "linux", home=home, runner=runner)
            self.assertTrue(all(item.path.read_bytes() == item.content for item in plan.files))
            self.assertEqual({item.path.name for item in plan.files}, {schedule.LINUX_SERVICE, schedule.LINUX_TIMER})
            self.assertEqual(runner.calls[0][0], [str(Path(sys.executable).resolve()), "-c", "import tkinter; import tkinter.scrolledtext"])
            self.assertEqual(runner.calls[1][0], ["systemctl", "--user", "import-environment", "DISPLAY", "XAUTHORITY"])
            self.assertTrue(all(call[1] == {"capture_output": True, "text": True, "check": False} for call in runner.calls))
            self.assertFalse(list(home.rglob("*otc*")))
            self.assertFalse(list(home.rglob("*web*")))

    def test_mac_first_install_tolerates_absent_old_job_then_activates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            (root / "monitor.py").write_text("# fixture")
            runner = RecordingRunner(bootout_code=113)
            plan = schedule.install(root, sys.executable, "darwin", home=Path(tmp) / "home", uid=502, runner=runner)
            self.assertTrue(plan.files[0].path.exists())
            self.assertTrue(plan.log_directory.is_dir())
            self.assertEqual([call[0][1] for call in runner.calls if call[0][0] == "launchctl"],
                             ["bootout", "enable", "bootstrap", "kickstart"])
            self.assertEqual(runner.calls[-1][0][-1], "gui/502/com.qdii-etf-alert.nasdaq")

    def test_install_failure_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "monitor.py").write_text("# fixture")
            runner = RecordingRunner(fail_on="bootstrap", returncode=5)
            with self.assertRaisesRegex(schedule.ScheduleInstallError, "bootstrap.*failed"):
                schedule.install(root, sys.executable, "darwin", home=root / "home", uid=501, runner=runner)
            self.assertNotIn("kickstart", [call[0][1] for call in runner.calls])
            runner = RecordingRunner(fail_on="bootout", returncode=5)
            with self.assertRaisesRegex(schedule.ScheduleInstallError, "bootout.*failed"):
                schedule.install(root, sys.executable, "darwin", home=root / "home", uid=501, runner=runner)
            self.assertEqual(len(runner.calls), 2)

    def test_linux_activation_failure_propagates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "monitor.py").write_text("# fixture")
            runner = RecordingRunner(fail_on="daemon-reload", returncode=1)
            with patch.dict(os.environ, {}, clear=True), self.assertRaises(schedule.ScheduleInstallError):
                schedule.install(root, sys.executable, "linux", home=root / "home", runner=runner)
            self.assertEqual(len(runner.calls), 2)

    def test_selected_python_tk_failure_does_not_write_or_activate_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "monitor.py").write_text("# fixture")
            home = root / "home"
            runner = RecordingRunner(fail_on="import tkinter; import tkinter.scrolledtext", returncode=1)
            with self.assertRaisesRegex(schedule.ScheduleInstallError, "selected Python cannot import Tkinter"):
                schedule.install(root, sys.executable, "linux", home=home, runner=runner)
            self.assertEqual(runner.calls[0][0][0], str(Path(sys.executable).resolve()))
            self.assertEqual(len(runner.calls), 1)
            self.assertFalse(home.exists())

    def test_missing_executable_or_entry_point_does_not_write_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            with self.assertRaises(schedule.ScheduleInstallError):
                schedule.install(root, sys.executable, "linux", home=home, runner=RecordingRunner())
            self.assertFalse(home.exists())
            (root / "monitor.py").write_text("# fixture")
            with self.assertRaises(schedule.ScheduleInstallError):
                schedule.install(root, root / "missing-python", "linux", home=home, runner=RecordingRunner())
            self.assertFalse(home.exists())

    def test_rejects_bad_platform_paths_and_root_gui_uid(self):
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            schedule.prepare("/tmp/project", sys.executable, "win32")
        for value in ("relative/project", "/tmp/project\nExecStart=unsafe"):
            with self.assertRaises(ValueError):
                schedule.prepare(value, sys.executable, "linux")
        for uid in (0, -1, True):
            with self.assertRaises(ValueError):
                schedule.prepare("/tmp/project", sys.executable, "darwin", uid=uid)


if __name__ == "__main__":
    unittest.main()
