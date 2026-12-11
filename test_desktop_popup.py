"""Persistent dialog behavior without requiring Linux or macOS window servers."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import desktop_popup


class FakeWidget:
    def __init__(self, *args, **kwargs):
        self.options = dict(kwargs)
        self.contents = ""
        self.scroll = (.3, .7)
        self.insert_count = 0

    def pack(self, **kwargs):
        pass

    def configure(self, **kwargs):
        self.options.update(kwargs)

    def insert(self, position, contents):
        self.contents += contents
        self.insert_count += 1

    def delete(self, start, end):
        self.contents = ""

    def set(self, *args):
        pass

    def yview(self, *args):
        return self.scroll

    def yview_moveto(self, fraction):
        self.scroll = (fraction, self.scroll[1])


class FakeRoot:
    def __init__(self, window_system="x11"):
        self.tk = SimpleNamespace(call=lambda *args: window_system)
        self.protocols = {}
        self.bindings = {}
        self.global_bindings = {}
        self.commands = {}
        self.scheduled = []
        self.destroyed = False
        self.raised = 0
        self.bells = 0
        self.topmost = []
        self.mainloop_action = None

    def title(self, value):
        self.window_title = value

    def geometry(self, value):
        self.size = value

    def minsize(self, *args):
        pass

    def protocol(self, name, callback):
        self.protocols[name] = callback

    def bind(self, event, callback):
        self.bindings[event] = callback

    def bind_all(self, event, callback):
        self.global_bindings[event] = callback

    def createcommand(self, name, callback):
        self.commands[name] = callback

    def after(self, delay, callback):
        self.scheduled.append((delay, callback))

    def destroy(self):
        self.destroyed = True

    def deiconify(self):
        pass

    def lift(self):
        self.raised += 1

    def attributes(self, key, value):
        self.topmost.append((key, value))

    def bell(self):
        self.bells += 1

    def mainloop(self):
        if self.mainloop_action:
            self.mainloop_action()


class PersistentPopupTests(unittest.TestCase):
    def make_popup(self, body="行情内容", window_system="x11"):
        root = FakeRoot(window_system=window_system)
        state = {"acked": False}
        confirm = Mock(side_effect=lambda: state.update(acked=True))
        tk = SimpleNamespace(Text=FakeWidget)
        ttk = SimpleNamespace(Frame=FakeWidget, Label=FakeWidget,
                              Scrollbar=FakeWidget, Button=FakeWidget)
        popup = desktop_popup._PersistentPopup(root, tk, ttk, "纳指提醒", body,
                                               lambda: state["acked"], confirm, 1800, 1)
        return popup, root, state, confirm

    def test_close_escape_and_keyboard_close_do_not_acknowledge(self):
        popup, root, state, confirm = self.make_popup()
        root.protocols["WM_DELETE_WINDOW"]()
        for event in ("<Escape>", "<Control-w>", "<Command-w>"):
            self.assertEqual(root.bindings[event](object()), "break")
        self.assertFalse(root.destroyed)
        self.assertFalse(state["acked"])
        self.assertFalse(popup.confirmed)
        confirm.assert_not_called()

    def test_aqua_quit_menu_and_command_q_do_not_close_or_acknowledge(self):
        popup, root, state, confirm = self.make_popup(window_system="aqua")
        self.assertEqual(root.commands["::tk::mac::Quit"](), "break")
        self.assertEqual(root.bindings["<Command-q>"](object()), "break")
        self.assertEqual(root.global_bindings["<Command-q>"](object()), "break")
        self.assertFalse(root.destroyed)
        self.assertFalse(popup.confirmed)
        self.assertFalse(state["acked"])
        confirm.assert_not_called()
        popup.button.options["command"]()
        self.assertTrue(root.destroyed)
        self.assertTrue(popup.confirmed)
        confirm.assert_called_once_with()

    def test_linux_does_not_install_aqua_quit_hook_or_command_q_binding(self):
        popup, root, state, confirm = self.make_popup(window_system="x11")
        self.assertEqual(root.commands, {})
        self.assertEqual(root.global_bindings, {})
        self.assertNotIn("<Command-q>", root.bindings)
        self.assertFalse(root.destroyed)

    def test_explicit_confirmation_persists_before_destroying(self):
        popup, root, state, confirm = self.make_popup()
        popup.button.options["command"]()
        confirm.assert_called_once_with()
        self.assertTrue(state["acked"])
        self.assertTrue(root.destroyed)
        self.assertTrue(popup.confirmed)

    def test_failed_or_nonpersisted_confirmation_keeps_dialog_open(self):
        for failure in (False, True):
            popup, root, state, confirm = self.make_popup()
            confirm.side_effect = OSError("disk full") if failure else None
            with self.assertLogs("desktop_popup", level="WARNING") if failure else self.subTest():
                popup._confirm()
            self.assertFalse(state["acked"])
            self.assertFalse(root.destroyed)
            self.assertIn("确认未保存", popup.status.options["text"])

    def test_external_acknowledgement_closes_without_reconfirming(self):
        popup, root, state, confirm = self.make_popup()
        state["acked"] = True
        popup._poll()
        self.assertTrue(popup.confirmed)
        self.assertTrue(root.destroyed)
        confirm.assert_not_called()

    def test_read_error_does_not_close_or_fabricate_acknowledgement(self):
        popup, root, state, confirm = self.make_popup()
        popup.acknowledged = Mock(side_effect=OSError("state temporarily missing"))
        with self.assertLogs("desktop_popup", level="WARNING"):
            popup._poll()
        self.assertFalse(root.destroyed)
        self.assertFalse(popup.confirmed)
        self.assertEqual(root.scheduled[-1][0], 1000)
        confirm.assert_not_called()

    def test_reminder_raises_same_window_every_thirty_minutes(self):
        popup, root, state, confirm = self.make_popup()
        popup._remind()
        popup._remind()
        self.assertEqual(root.raised, 2)
        self.assertEqual(root.bells, 2)
        self.assertEqual(sum(delay == 1_800_000 for delay, _ in root.scheduled), 2)
        self.assertFalse(root.destroyed)
        confirm.assert_not_called()
        state["acked"] = True
        popup._remind()
        self.assertEqual(root.raised, 2)
        self.assertTrue(root.destroyed)

    def test_complete_text_is_readonly_and_scrollable_without_truncation(self):
        body = "代码 日跌幅 周跌幅 IOPV溢价\n" + "纳指ETF 159941 -3.2% -6% 4.8%\n" * 200
        popup, root, state, confirm = self.make_popup(body)
        self.assertEqual(popup.text.contents, body)
        self.assertEqual(popup.text.options["state"], "disabled")
        self.assertTrue(callable(popup.text.options["yscrollcommand"]))

    def test_dynamic_body_refreshes_in_place_and_preserves_scroll(self):
        body = {"value": "first alert"}
        popup, root, state, confirm = self.make_popup(lambda: body["value"])
        self.assertEqual(popup.text.contents, "first alert")
        popup._poll()
        self.assertEqual(popup.text.insert_count, 1)
        body["value"] = "first alert\nsecond alert"
        popup._poll()
        self.assertEqual(popup.text.contents, body["value"])
        self.assertEqual(popup.text.insert_count, 2)
        self.assertEqual(popup.text.scroll[0], .3)
        self.assertEqual(popup.text.options["state"], "disabled")
        self.assertFalse(root.destroyed)

    def test_confirmation_does_not_read_new_undisplayed_body(self):
        factory = Mock(return_value="visible episode")
        popup, root, state, confirm = self.make_popup(factory)
        factory.return_value = "new episode not yet displayed"
        popup._confirm()
        factory.assert_called_once_with()
        confirm.assert_called_once_with()

    def test_dynamic_body_failure_keeps_previous_text_and_window(self):
        factory = Mock(return_value="visible alert")
        popup, root, state, confirm = self.make_popup(factory)
        factory.side_effect = OSError("temporary state failure")
        state["acked"] = True
        with self.assertLogs("desktop_popup", level="WARNING"):
            popup._poll()
        self.assertEqual(popup.text.contents, "visible alert")
        self.assertFalse(root.destroyed)
        self.assertFalse(popup.confirmed)

    def test_initial_body_factory_runs_before_acknowledgement_check(self):
        calls = []
        factory = Mock(side_effect=lambda: calls.append("body") or "visible")
        acknowledged = Mock(side_effect=lambda: calls.append("ack") or True)
        self.assertTrue(desktop_popup.show_persistent("title", factory, acknowledged, Mock()))
        self.assertEqual(calls, ["body", "ack"])

    def test_already_acknowledged_needs_no_tk_or_graphical_session(self):
        with patch.object(desktop_popup, "_load_tk", side_effect=AssertionError("must not import Tk")):
            self.assertTrue(desktop_popup.show_persistent("title", "body", lambda: True, Mock()))

    def test_missing_tk_or_display_returns_false(self):
        for loader in (Mock(side_effect=ImportError("no tkinter")),
                       Mock(return_value=(SimpleNamespace(Tk=Mock(side_effect=RuntimeError("no display"))), None))):
            with patch.object(desktop_popup, "_load_tk", loader), self.assertLogs("desktop_popup", level="ERROR"):
                self.assertFalse(desktop_popup.show_persistent("title", "body", lambda: False, Mock()))

    def test_unexpected_mainloop_exit_is_not_acknowledgement(self):
        root = FakeRoot()
        tk = SimpleNamespace(Tk=lambda: root, Text=FakeWidget)
        ttk = SimpleNamespace(Frame=FakeWidget, Label=FakeWidget,
                              Scrollbar=FakeWidget, Button=FakeWidget)
        with patch.object(desktop_popup, "_load_tk", return_value=(tk, ttk)):
            self.assertFalse(desktop_popup.show_persistent("title", "body", lambda: False, Mock()))
        self.assertTrue(root.destroyed)

    def test_invalid_intervals_are_rejected(self):
        for interval in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                desktop_popup.show_persistent("title", "body", lambda: False, Mock(), reminder_seconds=interval)


if __name__ == "__main__":
    unittest.main()
