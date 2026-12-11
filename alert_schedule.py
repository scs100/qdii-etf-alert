"""Install the user's Nasdaq reminder schedule on Linux or macOS.

Scheduling stays independent of the monitor's market-data and popup logic.
The monitor remains responsible for its Asia/Shanghai market-session guard,
30-minute slot guard, and per-slot/process locking.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import plistlib
import subprocess
import sys
from typing import Callable


LINUX_SERVICE = "qdii-etf-alert.service"
LINUX_TIMER = "qdii-etf-alert.timer"
MAC_LABEL = "com.qdii-etf-alert.nasdaq"


class ScheduleInstallError(RuntimeError):
    """The schedule was not fully installed or activated."""


@dataclass(frozen=True)
class ScheduleFile:
    path: Path
    content: bytes


@dataclass(frozen=True)
class SchedulePlan:
    platform: str
    files: tuple[ScheduleFile, ...]
    commands: tuple[tuple[str, ...], ...]
    log_directory: Path | None = None


def _absolute_path(value: str | Path, label: str) -> Path:
    text = os.fspath(value)
    if any(char in text for char in ("\n", "\r", "\0")):
        raise ValueError(f"{label} contains a control character")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    return path.resolve()


def _systemd_string(value: str | Path, *, executable_argument: bool = False) -> str:
    """Quote a unit argument without invoking a shell or expanding unit specifiers."""
    text = os.fspath(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if executable_argument:
        text = text.replace("$", "$$")
    return '"' + text + '"'


def _systemd_directory(value: Path) -> str:
    # WorkingDirectory accepts its complete literal value, unlike ExecStart's
    # argument list: surrounding quotes become part of the path. A final slash
    # also prevents a directory ending in a backslash from continuing the line.
    return os.fspath(value).replace("%", "%%").rstrip("/") + "/"


def prepare(root: str | Path, python_executable: str | Path, platform: str | None = None,
            *, home: str | Path | None = None, uid: int | None = None) -> SchedulePlan:
    """Render files and activation commands without writing or starting anything.

    ``root`` and ``python_executable`` are absolute paths. ``home`` and ``uid``
    are explicit injection points for tests or a caller selecting its own user.
    Only the onshore Nasdaq reminder is managed; OTC and Web units are untouched.
    """
    selected = platform or sys.platform
    root = _absolute_path(root, "Project directory")
    executable = _absolute_path(python_executable, "Python executable")
    home = _absolute_path(home or Path.home(), "Home directory")
    monitor = root / "monitor.py"
    if selected.startswith("linux"):
        unit_dir = home / ".config/systemd/user"
        service = "\n".join((
            "[Unit]",
            "Description=Nasdaq ETF combination reminder",
            "After=network-online.target graphical-session.target",
            "",
            "[Service]",
            "Type=oneshot",
            "TimeoutStartSec=4min",
            # The acknowledged popup runs in a child worker after the scan exits.
            "KillMode=process",
            f"WorkingDirectory={_systemd_directory(root)}",
            "Environment=PYTHONUNBUFFERED=1",
            f"ExecStart={_systemd_string(executable, executable_argument=True)} "
            f"{_systemd_string(monitor, executable_argument=True)} hourly",
            "",
        ))
        timer = "\n".join((
            "[Unit]",
            "Description=Nasdaq ETF checks every 30 minutes during China market hours",
            "",
            "[Timer]",
            "OnStartupSec=15s",
            "OnCalendar=Mon..Fri *-*-* 09:30:00 Asia/Shanghai",
            "OnCalendar=Mon..Fri *-*-* 10,11:00,30:00 Asia/Shanghai",
            "OnCalendar=Mon..Fri *-*-* 13,14:00,30:00 Asia/Shanghai",
            "OnCalendar=Mon..Fri *-*-* 15:00:00 Asia/Shanghai",
            f"Unit={LINUX_SERVICE}",
            "Persistent=false",
            "AccuracySec=1s",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        ))
        return SchedulePlan("linux", (
            ScheduleFile(unit_dir / LINUX_SERVICE, service.encode()),
            ScheduleFile(unit_dir / LINUX_TIMER, timer.encode()),
        ), (
            ("systemctl", "--user", "daemon-reload"),
            ("systemctl", "--user", "enable", "--now", LINUX_TIMER),
            # Restart reloads an already-running old 5/10-minute timer too.
            ("systemctl", "--user", "restart", LINUX_TIMER),
        ))
    if selected == "darwin":
        selected_uid = os.getuid() if uid is None else uid
        if isinstance(selected_uid, bool) or not isinstance(selected_uid, int) or selected_uid <= 0:
            raise ValueError("Use the logged-in macOS desktop user's non-root UID")
        domain = f"gui/{selected_uid}"
        target = f"{domain}/{MAC_LABEL}"
        path = home / "Library/LaunchAgents" / f"{MAC_LABEL}.plist"
        log_dir = home / "Library/Logs/qdii-etf-alert"
        data = {
            "Label": MAC_LABEL,
            "ProgramArguments": [str(executable), str(monitor), "hourly"],
            "WorkingDirectory": str(root),
            "RunAtLoad": True,
            # launchd calendar times follow the host timezone. A minute heartbeat
            # lets the monitor apply its own China-time :00/:30 market guard even
            # when the Mac is in a timezone whose offset is not whole half-hours.
            "StartInterval": 60,
            "ProcessType": "Interactive",
            "AbandonProcessGroup": True,
            "LimitLoadToSessionType": "Aqua",
            "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
            "StandardOutPath": str(log_dir / "scheduler.log"),
            "StandardErrorPath": str(log_dir / "scheduler-error.log"),
        }
        return SchedulePlan("darwin", (ScheduleFile(path, plistlib.dumps(data)),), (
            ("launchctl", "bootout", target),
            ("launchctl", "enable", target),
            ("launchctl", "bootstrap", domain, str(path)),
            ("launchctl", "kickstart", target),
        ), log_dir)
    raise ValueError(f"Unsupported scheduling platform: {selected}")


def _run(command: tuple[str, ...], runner: Callable, *, allow_missing: bool = False) -> None:
    try:
        result = runner(list(command), capture_output=True, text=True, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ScheduleInstallError(f"Could not run {command[0]}: {exc}") from exc
    # bootout reports 3/113 when a first-time install has no registered job.
    allowed = (0, 3, 113) if allow_missing else (0,)
    if result.returncode not in allowed:
        detail = (result.stderr or result.stdout or "").strip()
        raise ScheduleInstallError(f"{' '.join(command)} failed ({result.returncode}): {detail}")


def install(root: str | Path, python_executable: str | Path, platform: str | None = None,
            *, home: str | Path | None = None, runner: Callable = subprocess.run,
            uid: int | None = None) -> SchedulePlan:
    """Write and activate the current user's schedule, or raise on any failure.

    Calling this is an explicit install action. Rendering alone is available via
    :func:`prepare`. No process is started when this module is merely imported.
    """
    plan = prepare(root, python_executable, platform, home=home, uid=uid)
    root = _absolute_path(root, "Project directory")
    executable = _absolute_path(python_executable, "Python executable")
    if not (root / "monitor.py").is_file():
        raise ScheduleInstallError(f"Monitor entry point is missing: {root / 'monitor.py'}")
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ScheduleInstallError(f"Python executable is missing or not executable: {executable}")
    # Check the selected interpreter, which may be a Conda/venv Python unrelated
    # to the system Python's Tk package. This never creates a desktop window.
    try:
        _run((str(executable), "-c", "import tkinter; import tkinter.scrolledtext"), runner)
    except ScheduleInstallError as exc:
        raise ScheduleInstallError(f"The selected Python cannot import Tkinter: {exc}") from exc
    try:
        for item in plan.files:
            item.path.parent.mkdir(parents=True, exist_ok=True)
            temp = item.path.with_suffix(item.path.suffix + ".tmp")
            temp.write_bytes(item.content)
            temp.replace(item.path)
        if plan.log_directory:
            plan.log_directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ScheduleInstallError(f"Could not write user schedule: {exc}") from exc
    if plan.platform == "linux":
        names = [name for name in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")
                 if os.environ.get(name)]
        if names:
            _run(("systemctl", "--user", "import-environment", *names), runner)
    for command in plan.commands:
        _run(command, runner, allow_missing=plan.platform == "darwin" and command[1] == "bootout")
    return plan
