"""Readable sizing, screen bounds, installed-family fallback and zoom limits."""
import unittest

from popup_layout import choose_cjk_family, initial_size, layout_for_size


class FontSelectionTests(unittest.TestCase):
    def test_prefers_an_installed_chinese_sans_family(self):
        self.assertEqual(choose_cjk_family(["fixed", "SimSun", "Noto Sans CJK SC"]),
                         "Noto Sans CJK SC")
        self.assertEqual(choose_cjk_family(["PingFang SC", "Noto Sans CJK SC"]), "PingFang SC")

    def test_legacy_x11_chinese_names_are_not_replaced_by_missing_noto(self):
        self.assertEqual(choose_cjk_family(["fixed", "song ti", "fangsong ti"]), "song ti")
        self.assertEqual(choose_cjk_family(["fixed", "fangsong ti"]), "fangsong ti")

    def test_matching_is_case_insensitive_but_returns_actual_family(self):
        self.assertEqual(choose_cjk_family(["fixed", "nOtO sAnS cJk sC"]), "nOtO sAnS cJk sC")
        self.assertEqual(choose_cjk_family(["SONG TI"]), "SONG TI")

    def test_no_chinese_font_uses_a_real_default_or_sans_fallback(self):
        self.assertEqual(choose_cjk_family(["Arial", "fixed"], "Arial"), "Arial")
        self.assertEqual(choose_cjk_family(["DejaVu Sans", "fixed"]), "DejaVu Sans")
        self.assertEqual(choose_cjk_family([], "Helvetica"), "Helvetica")


class ResponsiveSizingTests(unittest.TestCase):
    def test_initial_window_and_minimum_fit_small_normal_and_hidpi_screens(self):
        for width, height, scale in ((640, 480, 1), (1024, 768, 1),
                                      (1920, 1080, 1.5), (3840, 2160, 1.5)):
            with self.subTest(width=width, height=height, scale=scale):
                w, h, minimum_w, minimum_h = initial_size(width, height, scale)
                self.assertLessEqual(w + round(40 * scale), width)
                self.assertLessEqual(h + round(80 * scale), height)
                self.assertGreater(minimum_w, 0)
                self.assertGreater(minimum_h, 0)
                self.assertLessEqual(minimum_w, w)
                self.assertLessEqual(minimum_h, h)
                self.assertLessEqual(w, 1600 * scale)
                self.assertLessEqual(h, 1100 * scale)

    def test_readable_body_title_and_button_at_common_window_sizes(self):
        small = layout_for_size(480, 360)
        regular = layout_for_size(960, 640)
        large = layout_for_size(1600, 1100)
        self.assertGreaterEqual(small.body_px, 20)
        self.assertTrue(24 <= regular.body_px <= 28)
        self.assertTrue(32 <= large.body_px <= 36)
        for layout in (small, regular, large):
            self.assertGreater(layout.title_px, layout.body_px)
            self.assertGreaterEqual(layout.small_px, 18)
            self.assertGreaterEqual(layout.button_px, 22)
            self.assertGreaterEqual(layout.button_px + layout.button_padding[1] * 2, 44)
            self.assertGreaterEqual(layout.line_spacing, 4)

    def test_enlarging_both_window_dimensions_never_shrinks_text(self):
        previous = None
        for width, height in ((480, 360), (640, 480), (800, 600), (1100, 800), (1600, 1100)):
            layout = layout_for_size(width, height)
            if previous:
                self.assertGreaterEqual(layout.body_px, previous.body_px)
                self.assertGreaterEqual(layout.wraplength, previous.wraplength)
            previous = layout

    def test_zoom_is_clamped_and_does_not_defeat_body_readability_floor(self):
        minimum = layout_for_size(960, 640, zoom=.75)
        maximum = layout_for_size(960, 640, zoom=1.6)
        self.assertEqual(layout_for_size(960, 640, zoom=-10), minimum)
        self.assertEqual(layout_for_size(960, 640, zoom=20), maximum)
        self.assertLess(minimum.body_px, maximum.body_px)
        self.assertGreaterEqual(layout_for_size(480, 360, zoom=.75).body_px, 20)

    def test_hidpi_density_does_not_double_count_window_pixel_growth(self):
        normal = layout_for_size(960, 640)
        hidpi = layout_for_size(1440, 960, scale=1.5)
        self.assertLessEqual(abs(hidpi.body_px - normal.body_px * 1.5), 1)
        self.assertEqual(layout_for_size(960, 640, scale=-1), normal)
        self.assertEqual(layout_for_size(1440, 960, scale=10), hidpi)

    def test_wrap_width_and_padding_remain_positive_on_tiny_windows(self):
        layout = layout_for_size(180, 160)
        self.assertGreater(layout.wraplength, 0)
        self.assertGreater(layout.padding, 0)
        self.assertGreaterEqual(layout.body_px, 20)

    def test_invalid_dimensions_or_nonfinite_scaling_are_rejected(self):
        for dimensions in ((0, 600), (-1, 600), (800, float("nan"))):
            with self.subTest(dimensions=dimensions), self.assertRaises(ValueError):
                layout_for_size(*dimensions)
        for options in ({"zoom": float("inf")}, {"scale": float("nan")}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                layout_for_size(800, 600, **options)


if __name__ == "__main__":
    unittest.main()
