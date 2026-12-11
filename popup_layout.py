"""Pure font selection and responsive sizing for the persistent alert window."""
from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class PopupLayout:
    body_px: int
    title_px: int
    small_px: int
    button_px: int
    padding: int
    line_spacing: int
    wraplength: int
    button_padding: tuple[int, int]


# Match the families Tk actually exposes, including its legacy X11 names.
# Returning an unavailable preferred name would silently select a poor fallback.
_CJK_FAMILIES = (
    "PingFang SC", "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC",
    "Microsoft YaHei", "Microsoft YaHei UI", "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei", "Heiti SC", "Hiragino Sans GB", "Droid Sans Fallback",
    "Songti SC", "SimHei", "SimSun", "宋体", "song ti", "fangsong ti",
    "Arial Unicode MS",
)


def choose_cjk_family(families, default_family="sans-serif") -> str:
    """Prefer an installed CJK family and preserve its actual spelling."""
    available = {str(family).strip().casefold(): str(family).strip()
                 for family in families if str(family).strip()}
    for candidate in _CJK_FAMILIES:
        if candidate.casefold() in available:
            return available[candidate.casefold()]
    if str(default_family).casefold() in available:
        return available[str(default_family).casefold()]
    for candidate in ("sans-serif", "DejaVu Sans", "Arial", "Helvetica", "Liberation Sans"):
        if candidate.casefold() in available:
            return available[candidate.casefold()]
    # The caller's actual default is the safest fallback when no Chinese font
    # was found. Do not invent a Noto/PingFang family which is not installed.
    return str(default_family)


def _finite(value, label):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{label} must be finite")
    return value


def _density(scale):
    return min(1.5, max(1., _finite(scale, "scale")))


def _dimensions(width, height):
    width, height = _finite(width, "width"), _finite(height, "height")
    if width <= 0 or height <= 0:
        raise ValueError("Window and screen dimensions must be positive")
    return max(1, round(width)), max(1, round(height))


def initial_size(screen_width, screen_height, scale=1.0):
    """Return initial/minimum client sizes, leaving room for desktop decorations."""
    screen_width, screen_height = _dimensions(screen_width, screen_height)
    scale = _density(scale)
    available_width = max(1, screen_width - round(40 * scale))
    available_height = max(1, screen_height - round(80 * scale))
    width = max(1, min(round(screen_width * .75), round(1600 * scale), available_width))
    height = max(1, min(round(screen_height * .75), round(1100 * scale), available_height))
    minimum_width = min(width, round(560 * scale))
    minimum_height = min(height, round(380 * scale))
    return width, height, minimum_width, minimum_height


def layout_for_size(width, height, zoom=1.0, scale=1.0) -> PopupLayout:
    """Size text from window space, never from the amount of alert content.

    Values are pixels, for use as negative Tk font sizes. Normalising by the
    density factor prevents a high-DPI window from also receiving an accidental
    second increase from its larger physical pixel dimensions. User zoom is
    bounded, with a final 20px readability floor for the body.
    """
    width, height = _dimensions(width, height)
    scale = _density(scale)
    zoom = min(1.6, max(.75, _finite(zoom, "zoom")))
    logical_width, logical_height = width / scale, height / scale
    growth = min((logical_width - 480) / 1120, (logical_height - 320) / 780)
    growth = min(1., max(0., growth))
    body = max(round(20 * scale), round((20 + 16 * growth) * scale * zoom))
    title = round(body * 1.18)
    small = max(round(18 * scale), round(body * .82))
    button = max(round(22 * scale), round(body * .95))
    padding = round(min(32 * scale, max(12 * scale, min(width, height) * .025)))
    horizontal = max(round(20 * scale), round(body * .9))
    vertical = max(round(8 * scale), math.ceil((44 * scale - button) / 2))
    return PopupLayout(
        body_px=body,
        title_px=title,
        small_px=small,
        button_px=button,
        padding=padding,
        line_spacing=max(round(4 * scale), round(body * .24)),
        wraplength=max(80, width - padding * 4 - round(30 * scale)),
        button_padding=(horizontal, vertical),
    )
