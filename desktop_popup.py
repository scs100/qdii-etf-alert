"""Persistent acknowledgement dialogs for Linux and macOS desktop sessions.

Tk is imported lazily so collecting market data does not require a graphical
session or an installed Tk package. The dialog has no dismissal timeout: window
close requests and Escape leave it open, and only persisted acknowledgement can
finish it. Reminder ticks reuse and raise the same window.
"""
from __future__ import annotations

import logging
import math
from typing import Callable

LOGGER = logging.getLogger(__name__)
DEFAULT_STATUS = "请点「确认收到」停止本次提醒；关闭窗口和 Esc 不会确认。"
BODY_ERROR_STATUS = "读取最新提醒失败，保留当前内容并继续重试。"


def _load_tk():
    import tkinter as tk
    from tkinter import ttk

    return tk, ttk


class _PersistentPopup:
    def __init__(self, root, tk, ttk, title, body, acknowledged, confirm_callback,
                 reminder_seconds, poll_seconds, initial_body=None):
        self.root = root
        self.acknowledged = acknowledged
        self.confirm_callback = confirm_callback
        self.reminder_ms = max(1, round(reminder_seconds * 1000))
        self.poll_ms = max(1, round(poll_seconds * 1000))
        self.confirmed = False
        self.closed = False
        self.status_text = DEFAULT_STATUS
        self.body_source = body
        self.body_text = str(body() if callable(body) else body) if initial_body is None else str(initial_body)

        root.title(title)
        root.geometry("800x600")
        root.minsize(480, 320)
        root.protocol("WM_DELETE_WINDOW", self._ignore_close)
        for event in ("<Escape>", "<Control-w>", "<Command-w>"):
            try:
                root.bind(event, self._ignore_close)
            except Exception:
                # Command is not a recognised modifier on some Linux Tk builds.
                pass
        if root.tk.call("tk", "windowingsystem") == "aqua":
            # Aqua's application-menu Quit bypasses WM_DELETE_WINDOW. Tk's
            # documented Tcl hook covers that path as well as Cmd+Q.
            root.createcommand("::tk::mac::Quit", self._ignore_close)
            root.bind("<Command-q>", self._ignore_close)
            root.bind_all("<Command-q>", self._ignore_close)

        outer = ttk.Frame(root, padding=16)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text=title, font=("TkDefaultFont", 15, "bold"),
                  wraplength=740).pack(anchor="w", pady=(0, 12))
        content = ttk.Frame(outer)
        content.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(content, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        self.text = tk.Text(content, wrap="word", padx=10, pady=10,
                            yscrollcommand=scrollbar.set)
        self.text.pack(side="left", fill="both", expand=True)
        self.text.insert("1.0", self.body_text)
        self.text.configure(state="disabled")
        scrollbar.configure(command=self.text.yview)
        self.status = ttk.Label(outer, text=self.status_text, wraplength=740)
        self.status.pack(anchor="w", pady=(12, 8))
        self.button = ttk.Button(outer, text="确认收到", command=self._confirm)
        self.button.pack(anchor="e")

    def _set_status(self, value):
        if self.status_text != value:
            self.status_text = value
            self.status.configure(text=value)

    def _read_acknowledgement(self):
        try:
            return bool(self.acknowledged())
        except Exception as exc:
            message = "读取确认状态失败，请稍后重试。"
            if self.status_text != message:
                LOGGER.warning("Cannot read desktop acknowledgement: %s", exc)
            self._set_status(message)
            return None

    def _refresh_body(self):
        if not callable(self.body_source):
            return True
        try:
            content = str(self.body_source())
        except Exception as exc:
            if self.status_text != BODY_ERROR_STATUS:
                LOGGER.warning("Cannot refresh desktop alert text: %s", exc)
            self._set_status(BODY_ERROR_STATUS)
            return False
        if content != self.body_text:
            position = self.text.yview()
            self.text.configure(state="normal")
            self.text.delete("1.0", "end")
            self.text.insert("1.0", content)
            self.text.configure(state="disabled")
            if position:
                self.text.yview_moveto(position[0])
            self.body_text = content
        if self.status_text == BODY_ERROR_STATUS:
            self._set_status(DEFAULT_STATUS)
        return True

    def _finish(self):
        self.confirmed = True
        self.closed = True
        self.root.destroy()

    def _confirm(self):
        if self.closed:
            return
        try:
            self.confirm_callback()
        except Exception as exc:
            LOGGER.warning("Cannot persist desktop acknowledgement: %s", exc)
            self._set_status("确认未保存，请再次点击「确认收到」。")
            return
        if self._read_acknowledgement():
            self._finish()
        else:
            # A callback finishing successfully is not itself proof that its
            # durable acknowledgement was written.
            self._set_status("确认未保存，请再次点击「确认收到」。")

    def _raise(self):
        if self.closed:
            return
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.attributes("-topmost", True)
            self.root.after(250, self._release_topmost)
        except Exception:
            pass

    def _release_topmost(self):
        if not self.closed:
            try:
                self.root.attributes("-topmost", False)
            except Exception:
                pass

    def _ignore_close(self, _event=None):
        self._raise()
        self._set_status(DEFAULT_STATUS)
        return "break"

    def _poll(self):
        if self.closed:
            return
        if self._refresh_body() and self._read_acknowledgement():
            self._finish()
        else:
            self.root.after(self.poll_ms, self._poll)

    def _remind(self):
        if self.closed:
            return
        if self._refresh_body() and self._read_acknowledgement():
            self._finish()
            return
        self._raise()
        try:
            self.root.bell()
        except Exception:
            pass
        self.root.after(self.reminder_ms, self._remind)

    def run(self):
        self._raise()
        self.root.after(self.poll_ms, self._poll)
        self.root.after(self.reminder_ms, self._remind)
        self.root.mainloop()
        return self.confirmed


def show_persistent(title: str, body: str | Callable[[], str], acknowledged: Callable[[], bool],
                    confirm_callback: Callable[[], object], reminder_seconds: float = 1800,
                    poll_seconds: float = 1.0) -> bool:
    """Block until acknowledgement, returning False if a dialog cannot run.

    ``acknowledged`` must read the durable acknowledgement state. The button
    calls ``confirm_callback`` and verifies that state before closing; a failed
    write leaves the dialog visible. External acknowledgement is noticed within
    ``poll_seconds``. ``body`` may be a factory to refresh aggregated alerts;
    it runs once before the initial acknowledgement check, then before each
    poll. The confirmation button does not refresh first, so its callback can
    acknowledge exactly the IDs captured by the last displayed body factory.
    No subprocess timeout, hidden auto-dismissal or Linux-only
    executable is used, so the same code works with Linux and macOS Tk.

    The caller should keep the alert pending and retry/log a visible failure if
    False is returned (for example Python lacks Tk or has no desktop session).
    """
    if not callable(acknowledged) or not callable(confirm_callback):
        raise TypeError("Acknowledgement callbacks must be callable")
    if (not math.isfinite(reminder_seconds) or reminder_seconds <= 0
            or not math.isfinite(poll_seconds) or poll_seconds <= 0):
        raise ValueError("Reminder and poll intervals must be finite and positive")
    try:
        initial_body = str(body() if callable(body) else body)
    except Exception as exc:
        LOGGER.error("Cannot load initial desktop alert text: %s", exc)
        return False
    try:
        if acknowledged():
            return True
    except Exception:
        # A transient state read failure must never fabricate acknowledgement.
        pass
    root = None
    try:
        tk, ttk = _load_tk()
        root = tk.Tk()
        popup = _PersistentPopup(root, tk, ttk, str(title), body, acknowledged,
                                 confirm_callback, reminder_seconds, poll_seconds, initial_body=initial_body)
        return popup.run()
    except Exception as exc:
        LOGGER.error("Persistent desktop popup unavailable: %s", exc)
        return False
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
