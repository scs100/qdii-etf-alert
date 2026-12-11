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
        self.delete_count = 0

    def pack(self, **kwargs):
        pass

    def configure(self, **kwargs):
        self.options.update(kwargs)

    def insert(self, position, contents):
        self.contents += contents
        self.insert_count += 1

    def delete(self, start, end):
        self.contents = ""
        self.delete_count += 1

    def set(self, *args):
        pass

    def yview(self, *args):
        return self.scroll

    def yview_moveto(self, fraction):
        self.scroll = (fraction, self.scroll[1])


class FakeFont:
    def __init__(self, root=None, **options):
        self.options = dict(options)

    def configure(self, **options):
        self.options.update(options)


class FakeStyle:
    def __init__(self, root):
        self.styles = {}

    def configure(self, name, **options):
        self.styles.setdefault(name, {}).update(options)


class FakeRoot:
    def __init__(self, window_system="x11", screen_width=1280, screen_height=900, dpi=96):
        self.tk = SimpleNamespace(call=lambda *args: window_system)
        self.screen_width = screen_width
        self.screen_height = screen_height
        self.dpi = dpi
        self.protocols = {}
        self.bindings = {}
        self.global_bindings = {}
        self.commands = {}
        self.scheduled = []
        self.cancelled = []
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
        self.minimum = args

    def winfo_fpixels(self, units):
        assert units == "1i"
        return self.dpi

    def winfo_screenwidth(self):
        return self.screen_width

    def winfo_screenheight(self):
        return self.screen_height

    def protocol(self, name, callback):
        self.protocols[name] = callback

    def bind(self, event, callback, add=None):
        self.bindings[event] = callback

    def bind_all(self, event, callback):
        self.global_bindings[event] = callback

    def createcommand(self, name, callback):
        self.commands[name] = callback

    def after(self, delay, callback):
        self.scheduled.append((delay, callback))
        return f"after-{len(self.scheduled)}"

    def after_cancel(self, identifier):
        self.cancelled.append(identifier)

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
    def setUp(self):
        # Reproduce the user's legacy Tk: Noto and PingFang are unavailable,
        # while its real X11 Chinese family is exposed as 'song ti'.
        self.font_support = SimpleNamespace(Font=FakeFont,
            families=Mock(return_value=("fixed", "gothic", "song ti", "fangsong ti")))
        patcher = patch.object(desktop_popup, "_load_font_support", return_value=self.font_support)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_popup(self, body="行情内容", window_system="x11", **screen):
        root = FakeRoot(window_system=window_system, **screen)
        state = {"acked": False}
        confirm = Mock(side_effect=lambda: state.update(acked=True))
        tk = SimpleNamespace(Text=FakeWidget)
        ttk = SimpleNamespace(Frame=FakeWidget, Label=FakeWidget,
                              Scrollbar=FakeWidget, Button=FakeWidget, Style=FakeStyle)
        popup = desktop_popup._PersistentPopup(root, tk, ttk, "纳指提醒", body,
                                               lambda: state["acked"], confirm, 1800, 1)
        return popup, root, state, confirm

    def test_explicit_cjk_fonts_and_positive_line_spacing_in_every_region(self):
        popup, root, state, confirm = self.make_popup()
        self.assertEqual(popup.font_family, "song ti")
        for font in (popup.body_font, popup.title_font, popup.small_font, popup.button_font):
            self.assertEqual(font.options["family"], "song ti")
            self.assertLess(font.options["size"], 0)  # Actual pixels, not system points.
        self.assertIs(popup.text.options["font"], popup.body_font)
        self.assertIs(popup.style.styles["Nasdaq.Title.TLabel"]["font"], popup.title_font)
        self.assertIs(popup.style.styles["Nasdaq.Status.TLabel"]["font"], popup.small_font)
        self.assertIs(popup.style.styles["Nasdaq.Confirm.TButton"]["font"], popup.button_font)
        self.assertIs(popup.style.styles["Nasdaq.Zoom.TButton"]["font"], popup.small_font)
        self.assertEqual(popup.title_font.options["weight"], "normal")
        self.assertEqual(popup.button_font.options["weight"], "normal")
        for key in ("spacing1", "spacing2", "spacing3"):
            self.assertGreater(popup.text.options[key], 0)
        confirm.assert_not_called()

    def test_initial_window_and_minimum_fit_small_or_high_dpi_screens(self):
        for width, height, dpi in ((800, 600, 96), (1280, 720, 144), (4096, 2304, 120)):
            with self.subTest(width=width, height=height, dpi=dpi):
                popup, root, state, confirm = self.make_popup(screen_width=width, screen_height=height, dpi=dpi)
                client = root.size.split("+", 1)[0]
                initial_width, initial_height = map(int, client.split("x"))
                self.assertLessEqual(initial_width, width)
                self.assertLessEqual(initial_height, height)
                self.assertLessEqual(root.minimum[0], initial_width)
                self.assertLessEqual(root.minimum[1], initial_height)
                self.assertEqual(popup._window_size, (initial_width, initial_height))
                self.assertGreaterEqual(-popup.body_font.options["size"], 20)

    def test_resize_debounces_root_events_and_ignores_child_configures(self):
        popup, root, state, confirm = self.make_popup()
        scheduled = len(root.scheduled)
        popup._on_resize(SimpleNamespace(widget=popup.text, width=900, height=700))
        popup._on_resize(SimpleNamespace(widget=root, width=1, height=700))
        self.assertEqual(len(root.scheduled), scheduled)
        popup._on_resize(SimpleNamespace(widget=root, width=1000, height=750))
        first = popup._resize_job
        popup._on_resize(SimpleNamespace(widget=root, width=1200, height=850))
        self.assertEqual(root.cancelled, [first])
        self.assertEqual(root.scheduled[-1][0], 100)
        self.assertNotEqual(popup._resize_job, first)
        root.scheduled[-1][1]()
        self.assertIsNone(popup._resize_job)
        self.assertEqual(popup._window_size, (1200, 850))
        confirm.assert_not_called()

    def test_small_window_keeps_readability_floor_even_when_zoomed_out(self):
        popup, root, state, confirm = self.make_popup()
        popup._apply_layout(300, 240)
        for _ in range(12):
            popup._change_zoom(-.1)
        self.assertEqual(popup.zoom, .75)
        self.assertGreaterEqual(-popup.body_font.options["size"], 20)
        self.assertEqual(popup.text.options["state"], "disabled")
        self.assertFalse(state["acked"])

    def test_zoom_persists_across_resize_and_wrap_tracks_available_width(self):
        popup, root, state, confirm = self.make_popup("完整正文不会在调整大小时被重写\n" * 20)
        popup._apply_layout(960, 720)
        popup._change_zoom(.1)
        zoom = popup.zoom
        narrow_wrap = popup.status.options["wraplength"]
        narrow_title_wrap = popup.title_label.options["wraplength"]
        before_text, before_inserts, before_deletes = popup.text.contents, popup.text.insert_count, popup.text.delete_count
        popup._on_resize(SimpleNamespace(widget=root, width=1600, height=1100))
        popup._apply_resize()
        self.assertEqual(popup.zoom, zoom)
        self.assertGreater(popup.status.options["wraplength"], narrow_wrap)
        self.assertGreater(popup.title_label.options["wraplength"], narrow_title_wrap)
        self.assertEqual(popup.text.contents, before_text)
        self.assertEqual(popup.text.insert_count, before_inserts)
        self.assertEqual(popup.text.delete_count, before_deletes)
        self.assertEqual(popup.text.scroll[0], .3)
        popup._change_zoom(0)
        self.assertEqual(popup.zoom, 1.)
        confirm.assert_not_called()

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
                              Scrollbar=FakeWidget, Button=FakeWidget, Style=FakeStyle)
        with patch.object(desktop_popup, "_load_tk", return_value=(tk, ttk)):
            self.assertFalse(desktop_popup.show_persistent("title", "body", lambda: False, Mock()))
        self.assertTrue(root.destroyed)

    def test_invalid_intervals_are_rejected(self):
        for interval in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                desktop_popup.show_persistent("title", "body", lambda: False, Mock(), reminder_seconds=interval)


if __name__ == "__main__":
    unittest.main()
