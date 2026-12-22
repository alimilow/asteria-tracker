"""Custom Matte Obsidian Win32 popup context menu for Asteria Tracker's system tray.

Architecture & safety guarantees:
- Pure Python + Win32 ctypes (`user32`, `gdi32`, `msimg32`, `dwmapi`, `shcore`) — zero extra packages.
- Runs synchronously inside `AsteriaTrayLoop` with its own modal GetMessageW loop until click,
  keyboard selection, Escape, or focus loss (WM_ACTIVATE / WM_KILLFOCUS).
- Double-buffered GDI painting + ClearType typography + premultiplied BGRA supersampled sprites
  for the split-"A" brand emblem, Lucide-style vector icons, and interactive toggle switches.
- Every allocated GDI object (HFONT, HBRUSH, HPEN, HBITMAP, HDC) is strictly released in finally
  blocks to prevent handle leaks.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import functools
import math
import sys
from typing import Any

from .icon_gen import LOGO_MONOGRAM_PATHS, LOGO_STAR_PATHS, _rasterize_paths_coverage
from .window_resize import _POINT, _RECT

MENU_LOGICAL_WIDTH = 256
MENU_HEADER_HEIGHT = 52
MENU_ROW_HEIGHT = 34
MENU_SEP_HEIGHT = 9
MENU_PAD_X = 6
MENU_PAD_Y = 6

# Win32 window & painting constants
CS_VREDRAW = 0x0001
CS_HREDRAW = 0x0002
CS_DROPSHADOW = 0x00020000

WS_POPUP = 0x80000000
WS_CLIPCHILDREN = 0x02000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080

SW_SHOW = 5
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

WM_DESTROY = 0x0002
WM_ACTIVATE = 0x0006
WM_KILLFOCUS = 0x0008
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
WM_ERASEBKGND = 0x0014
WM_CANCELMODE = 0x001F
WM_SETCURSOR = 0x0020
WM_KEYDOWN = 0x0100
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_CAPTURECHANGED = 0x0215
WM_MOUSELEAVE = 0x02A3

WA_INACTIVE = 0
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_UP = 0x26
VK_DOWN = 0x28

IDC_ARROW = 32512
IDC_HAND = 32649

MONITOR_DEFAULTTONEAREST = 2
MDT_EFFECTIVE_DPI = 0

TME_LEAVE = 0x00000002

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2

TRANSPARENT_BK = 1
DT_LEFT = 0x00000000
DT_SINGLELINE = 0x00000020
DT_VCENTER = 0x00000004
DT_END_ELLIPSIS = 0x00008000
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
CLEARTYPE_QUALITY = 5
DEFAULT_CHARSET = 1
FW_NORMAL = 400
FW_MEDIUM = 500
FW_SEMIBOLD = 600
FW_BOLD = 700
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01

TRAY_MENU_CLASS = "AsteriaTrackerTrayMenu"
ERROR_CLASS_ALREADY_EXISTS = 1410

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("style", ctypes.c_uint),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class _PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", _RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_ubyte * 32),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("hwndTrack", wintypes.HWND),
        ("dwHoverTime", wintypes.DWORD),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


def rgb_to_colorref(rgb: tuple[int, int, int]) -> int:
    """Convert an (R, G, B) tuple into a Win32 GDI COLORREF (0x00BBGGRR)."""
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return (b << 16) | (g << 8) | r


def parse_hex_rgb(hex_str: str | None, default: tuple[int, int, int] = (223, 75, 80)) -> tuple[int, int, int]:
    """Parse #RGB or #RRGGBB into an (R, G, B) tuple safely."""
    clean = str(hex_str or "").strip().lstrip("#")
    if len(clean) == 3:
        clean = "".join(ch + ch for ch in clean)
    if len(clean) != 6:
        return default
    try:
        val = int(clean, 16)
    except ValueError:
        return default
    return (val >> 16) & 255, (val >> 8) & 255, val & 255


def get_tray_menu_palette(
    theme_mode: str = "dark",
    accent_color: str = "#DF4B50",
) -> dict[str, Any]:
    """Return Matte Obsidian Dark or Light palette colors matching Asteria Tracker."""
    is_light = str(theme_mode or "dark").strip().lower() == "light"
    accent = parse_hex_rgb(accent_color, (223, 75, 80))
    if is_light:
        return {
            "theme": "light",
            "bg": (246, 246, 249),
            "header_bg": (238, 238, 243),
            "hover_bg": (230, 230, 238),
            "pressed_bg": (221, 221, 230),
            "border": (214, 214, 224),
            "separator": (224, 224, 232),
            "text": (20, 20, 23),
            "text_sub": (90, 90, 100),
            "text_muted": (122, 122, 134),
            "icon_muted": (74, 74, 85),
            "accent": accent,
            "danger": (208, 56, 62),
            "danger_hover_bg": (248, 228, 229),
            "switch_off_bg": (204, 204, 214),
            "switch_knob": (255, 255, 255),
            "status_live": (29, 154, 76),
            "status_lobby": (15, 157, 143),
            "status_idle": (134, 134, 144),
            "monogram": (20, 20, 23),
        }
    return {
        "theme": "dark",
        "bg": (20, 20, 22),
        "header_bg": (15, 15, 16),
        "hover_bg": (32, 32, 36),
        "pressed_bg": (38, 38, 43),
        "border": (44, 44, 50),
        "separator": (36, 36, 42),
        "text": (244, 244, 246),
        "text_sub": (166, 166, 174),
        "text_muted": (122, 122, 130),
        "icon_muted": (196, 196, 204),
        "accent": accent,
        "danger": (235, 107, 112),
        "danger_hover_bg": (45, 24, 27),
        "switch_off_bg": (46, 46, 52),
        "switch_knob": (248, 248, 250),
        "status_live": (78, 201, 120),
        "status_lobby": (56, 198, 180),
        "status_idle": (126, 126, 133),
        "monogram": (244, 244, 246),
    }


def compute_tray_menu_layout(
    items: list[dict[str, Any]],
    *,
    scale: float = 1.0,
    show_header: bool = True,
) -> dict[str, Any]:
    """Compute DPI-scaled menu dimensions and row hit-rectangles."""
    sc = max(1.0, min(3.0, float(scale or 1.0)))

    def px(val: float) -> int:
        return max(1, int(round(val * sc)))

    width = px(MENU_LOGICAL_WIDTH)
    pad_x = px(MENU_PAD_X)
    pad_y = px(MENU_PAD_Y)
    header_h = px(MENU_HEADER_HEIGHT) if show_header else 0
    row_h = px(MENU_ROW_HEIGHT)
    sep_h = px(MENU_SEP_HEIGHT)

    rows: list[dict[str, Any]] = []
    y = header_h + (pad_y if items else 0)
    for item in items:
        if item.get("separator"):
            rows.append({
                "separator": True,
                "selectable": False,
                "rect": (pad_x, y, width - pad_x, y + sep_h),
                "line_y": y + sep_h // 2,
            })
            y += sep_h
            continue

        cmd_id = int(item.get("id") or 0)
        rows.append({
            "separator": False,
            "selectable": cmd_id > 0,
            "id": cmd_id,
            "label": str(item.get("label") or ""),
            "default": bool(item.get("default")),
            "checked": bool(item.get("checked")),
            "toggle": bool(item.get("toggle")),
            "danger": bool(item.get("danger")),
            "icon": str(item.get("icon") or ""),
            "rect": (pad_x, y, width - pad_x, y + row_h),
        })
        y += row_h

    height = max(header_h + pad_y, y + pad_y)
    return {
        "width": width,
        "height": height,
        "scale": sc,
        "pad_x": pad_x,
        "pad_y": pad_y,
        "header_rect": (0, 0, width, header_h) if show_header else None,
        "rows": rows,
    }


def compute_tray_menu_position(
    anchor_x: int,
    anchor_y: int,
    menu_w: int,
    menu_h: int,
    work_rect: tuple[int, int, int, int],
    *,
    gap: int = 8,
) -> tuple[int, int]:
    """Place the popup above/beside the taskbar icon, strictly clamped within work_rect."""
    wl, wt, wr, wb = (int(v) for v in work_rect)
    work_w = max(1, wr - wl)
    work_h = max(1, wb - wt)

    eff_gap_x = min(gap, max(0, (work_w - menu_w) // 2))
    eff_gap_y = min(gap, max(0, (work_h - menu_h) // 2))

    min_x = wl + eff_gap_x
    max_x = max(min_x, wr - menu_w - eff_gap_x)
    mid_x = wl + work_w // 2
    if anchor_x >= mid_x:
        cand_x = anchor_x - menu_w + 18
    else:
        cand_x = anchor_x - 18
    x = max(min_x, min(max_x, cand_x))

    min_y = wt + eff_gap_y
    max_y = max(min_y, wb - menu_h - eff_gap_y)
    mid_y = wt + work_h // 2
    if anchor_y < wt or (anchor_y <= mid_y and anchor_y - menu_h - gap < wt):
        cand_y = anchor_y + gap
    else:
        cand_y = anchor_y - menu_h - gap
    y = max(min_y, min(max_y, cand_y))
    return int(x), int(y)


def hit_test_tray_menu(rows: list[dict[str, Any]], x: int, y: int) -> int:
    """Return the index of the selectable row under (x, y), or -1."""
    for idx, row in enumerate(rows):
        if not row.get("selectable"):
            continue
        rl, rt, rr, rb = row["rect"]
        if rl <= x < rr and rt <= y < rb:
            return idx
    return -1


def next_selectable_index(rows: list[dict[str, Any]], current_idx: int, delta: int) -> int:
    """Step to the next/previous selectable row wrapping cleanly around separators."""
    selectable = [idx for idx, r in enumerate(rows) if r.get("selectable")]
    if not selectable:
        return -1
    step = 1 if delta >= 0 else -1
    if current_idx not in selectable:
        return selectable[0] if step > 0 else selectable[-1]
    pos = selectable.index(current_idx)
    return selectable[(pos + step) % len(selectable)]


def _clamp01(val: float) -> float:
    return 0.0 if val < 0.0 else (1.0 if val > 1.0 else val)


def _smoothstep_alpha(dist: float) -> float:
    return _clamp01(0.5 - dist)


def _rounded_rect_sdf(px: float, py: float, cx: float, cy: float, half_w: float, half_h: float, r: float) -> float:
    qx = abs(px - cx) - (half_w - r)
    qy = abs(py - cy) - (half_h - r)
    out_x = max(qx, 0.0)
    out_y = max(qy, 0.0)
    return math.hypot(out_x, out_y) + min(max(qx, qy), 0.0) - r


def _segment_dist(px: float, py: float, x0: float, y0: float, x1: float, y1: float) -> float:
    vx = x1 - x0
    vy = y1 - y0
    wx = px - x0
    wy = py - y0
    len2 = vx * vx + vy * vy
    if len2 <= 1e-8:
        return math.hypot(wx, wy)
    t = _clamp01((wx * vx + wy * vy) / len2)
    return math.hypot(px - (x0 + t * vx), py - (y0 + t * vy))


def _pack_premultiplied_bgra(pixels: list[tuple[int, int, int, float]]) -> bytes:
    buf = bytearray(len(pixels) * 4)
    for i, (r, g, b, alpha_f) in enumerate(pixels):
        a = int(round(_clamp01(alpha_f) * 255.0))
        if a <= 0:
            continue
        idx = i * 4
        buf[idx] = (b * a + 127) // 255
        buf[idx + 1] = (g * a + 127) // 255
        buf[idx + 2] = (r * a + 127) // 255
        buf[idx + 3] = a
    return bytes(buf)


@functools.lru_cache(maxsize=32)
def rasterize_rounded_rect_bgra(
    width: int,
    height: int,
    radius: float,
    fill_rgb: tuple[int, int, int],
    *,
    alpha: int = 255,
    border_rgb: tuple[int, int, int] | None = None,
) -> bytes:
    """Render an antialiased rounded rectangle sprite in premultiplied BGRA."""
    w = max(1, int(width))
    h = max(1, int(height))
    r = min(float(radius), w * 0.5, h * 0.5)
    cx = w * 0.5
    cy = h * 0.5
    alpha_scale = _clamp01(alpha / 255.0)
    out: list[tuple[int, int, int, float]] = []

    for py_i in range(h):
        py = py_i + 0.5
        for px_i in range(w):
            px = px_i + 0.5
            dist = _rounded_rect_sdf(px, py, cx, cy, cx, cy, r)
            cov = _smoothstep_alpha(dist) * alpha_scale
            if cov <= 0.0:
                out.append((0, 0, 0, 0.0))
            elif border_rgb is not None and -1.05 < dist < 0.45:
                t_border = _clamp01((dist + 1.05) / 1.05)
                cr = int(round(fill_rgb[0] + (border_rgb[0] - fill_rgb[0]) * t_border))
                cg = int(round(fill_rgb[1] + (border_rgb[1] - fill_rgb[1]) * t_border))
                cb = int(round(fill_rgb[2] + (border_rgb[2] - fill_rgb[2]) * t_border))
                out.append((cr, cg, cb, cov))
            else:
                out.append((fill_rgb[0], fill_rgb[1], fill_rgb[2], cov))
    return _pack_premultiplied_bgra(out)


@functools.lru_cache(maxsize=24)
def rasterize_brand_logo_bgra(
    size: int,
    monogram_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
) -> bytes:
    """Render Asteria's split-'A' emblem + 4-pointed star in premultiplied BGRA."""
    sz = max(8, int(size))
    ss = 6 if sz <= 32 else 4
    mono_cov = _rasterize_paths_coverage(LOGO_MONOGRAM_PATHS, sz, ss=ss)
    star_cov = _rasterize_paths_coverage(LOGO_STAR_PATHS, sz, ss=ss)
    out: list[tuple[int, int, int, float]] = []
    for m_a, s_a in zip(mono_cov, star_cov):
        total = m_a + s_a
        if total <= 0.0:
            out.append((0, 0, 0, 0.0))
            continue
        wm = m_a / total
        ws = s_a / total
        r = int(round(monogram_rgb[0] * wm + accent_rgb[0] * ws))
        g = int(round(monogram_rgb[1] * wm + accent_rgb[1] * ws))
        b = int(round(monogram_rgb[2] * wm + accent_rgb[2] * ws))
        out.append((r, g, b, min(1.0, total)))
    return _pack_premultiplied_bgra(out)


@functools.lru_cache(maxsize=24)
def rasterize_circle_bgra(size: int, color_rgb: tuple[int, int, int]) -> bytes:
    """Render an antialiased circular dot sprite in premultiplied BGRA."""
    sz = max(4, int(size))
    c = sz * 0.5
    rad = c - 0.6
    out: list[tuple[int, int, int, float]] = []
    for y in range(sz):
        py = y + 0.5
        for x in range(sz):
            px = x + 0.5
            cov = _smoothstep_alpha(math.hypot(px - c, py - c) - rad)
            out.append((color_rgb[0], color_rgb[1], color_rgb[2], cov))
    return _pack_premultiplied_bgra(out)


@functools.lru_cache(maxsize=24)
def rasterize_switch_bgra(
    width: int,
    height: int,
    checked: bool,
    track_on_rgb: tuple[int, int, int],
    track_off_rgb: tuple[int, int, int],
    knob_rgb: tuple[int, int, int],
) -> bytes:
    """Render an antialiased pill toggle switch matching asteria-switch in premultiplied BGRA."""
    w = max(12, int(width))
    h = max(8, int(height))
    cx = w * 0.5
    cy = h * 0.5
    r_track = cy - 0.25
    track_rgb = track_on_rgb if checked else track_off_rgb
    knob_cx = (w - cy) if checked else cy
    knob_r = h * 0.34
    out: list[tuple[int, int, int, float]] = []

    for y in range(h):
        py = y + 0.5
        for x in range(w):
            px = x + 0.5
            t_cov = _smoothstep_alpha(_rounded_rect_sdf(px, py, cx, cy, cx - 0.25, r_track, r_track))
            if t_cov <= 0.0:
                out.append((0, 0, 0, 0.0))
                continue
            k_cov = _smoothstep_alpha(math.hypot(px - knob_cx, py - cy) - knob_r)
            cr = int(round(track_rgb[0] + (knob_rgb[0] - track_rgb[0]) * k_cov))
            cg = int(round(track_rgb[1] + (knob_rgb[1] - track_rgb[1]) * k_cov))
            cb = int(round(track_rgb[2] + (knob_rgb[2] - track_rgb[2]) * k_cov))
            out.append((cr, cg, cb, t_cov))
    return _pack_premultiplied_bgra(out)


@functools.lru_cache(maxsize=64)
def rasterize_menu_icon_bgra(kind: str, size: int, color_rgb: tuple[int, int, int]) -> bytes:
    """Render crisp antialiased Lucide-style vector glyphs in premultiplied BGRA."""
    sz = max(10, int(size))
    half_stroke = max(0.68, sz * 0.056)
    s = sz / 24.0
    out: list[tuple[int, int, int, float]] = []

    for y in range(sz):
        py = y + 0.5
        for x in range(sz):
            px = x + 0.5
            d = 999.0
            if kind == "open":
                # Pop-out window + northeast arrow
                segs = (
                    (11 * s, 5 * s, 6 * s, 5 * s),
                    (6 * s, 5 * s, 6 * s, 18 * s),
                    (6 * s, 18 * s, 19 * s, 18 * s),
                    (19 * s, 18 * s, 19 * s, 13 * s),
                    (12 * s, 12 * s, 20 * s, 4 * s),
                    (15 * s, 4 * s, 20 * s, 4 * s),
                    (20 * s, 4 * s, 20 * s, 9 * s),
                )
                d = min(_segment_dist(px, py, *seg) for seg in segs) - half_stroke
            elif kind == "hide":
                # Dock / minimize chevron downward into tray line
                segs = (
                    (5 * s, 18 * s, 19 * s, 18 * s),
                    (12 * s, 5 * s, 12 * s, 14 * s),
                    (7.5 * s, 10 * s, 12 * s, 14.5 * s),
                    (16.5 * s, 10 * s, 12 * s, 14.5 * s),
                )
                d = min(_segment_dist(px, py, *seg) for seg in segs) - half_stroke
            elif kind == "overlay":
                # Nested tactical HUD frame + inner reticle square
                outer = abs(_rounded_rect_sdf(px, py, 12 * s, 12 * s, 8.5 * s, 8.5 * s, 2.5 * s)) - half_stroke
                inner = abs(_rounded_rect_sdf(px, py, 14.5 * s, 9.5 * s, 3.0 * s, 3.0 * s, 0.8 * s)) - half_stroke * 0.9
                d = min(outer, inner)
            elif kind == "discord":
                # Clean activity / headset pulse waveform
                segs = (
                    (3 * s, 12 * s, 7 * s, 12 * s),
                    (7 * s, 12 * s, 9.5 * s, 5.5 * s),
                    (9.5 * s, 5.5 * s, 14.5 * s, 18.5 * s),
                    (14.5 * s, 18.5 * s, 17 * s, 12 * s),
                    (17 * s, 12 * s, 21 * s, 12 * s),
                )
                d = min(_segment_dist(px, py, *seg) for seg in segs) - half_stroke
            elif kind == "quit":
                # Power emblem (top vertical stem + open ring below)
                stem = _segment_dist(px, py, 12 * s, 3.5 * s, 12 * s, 11.5 * s) - half_stroke
                ang = math.atan2(py - 12.5 * s, px - 12 * s)
                # Gap centered at top (-pi/2)
                if -2.2 < ang < -0.94:
                    arc = 999.0
                else:
                    arc = abs(math.hypot(px - 12 * s, py - 12.5 * s) - 7.5 * s) - half_stroke
                d = min(stem, arc)
            else:
                d = abs(math.hypot(px - 12 * s, py - 12 * s) - 5.5 * s) - half_stroke

            cov = _smoothstep_alpha(d)
            out.append((color_rgb[0], color_rgb[1], color_rgb[2], cov))
    return _pack_premultiplied_bgra(out)


class Win32CustomTrayMenu:
    """Native GDI double-buffered popup menu styled after Matte Obsidian Asteria UI."""

    def __init__(
        self,
        *,
        user32: Any = None,
        hinstance: int = 0,
        window_class: str = TRAY_MENU_CLASS,
    ) -> None:
        self.available = sys.platform == "win32"
        self._user32 = user32
        self._gdi32: Any = None
        self._msimg32: Any = None
        self._dwmapi: Any = None
        self._shcore: Any = None
        self._hinstance = int(hinstance or 0)
        self._window_class = str(window_class or TRAY_MENU_CLASS)
        self._class_registered = False
        self._wndproc_ref: Any = None
        if self.available:
            self._init_bindings()

    def _init_bindings(self) -> None:
        user32 = self._user32 or ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        msimg32 = ctypes.WinDLL("msimg32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        if not self._hinstance:
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wintypes.HMODULE
            self._hinstance = int(kernel32.GetModuleHandleW(None) or 0)

        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.DefWindowProcW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, ctypes.c_uint, ctypes.c_uint]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.SetFocus.argtypes = [wintypes.HWND]
        user32.SetFocus.restype = wintypes.HWND
        user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT), wintypes.BOOL]
        user32.InvalidateRect.restype = wintypes.BOOL
        user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        user32.BeginPaint.restype = wintypes.HDC
        user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        user32.EndPaint.restype = wintypes.BOOL
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        user32.GetClientRect.restype = wintypes.BOOL
        user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(_RECT), wintypes.HBRUSH]
        user32.FillRect.restype = ctypes.c_int
        user32.FrameRect.argtypes = [wintypes.HDC, ctypes.POINTER(_RECT), wintypes.HBRUSH]
        user32.FrameRect.restype = ctypes.c_int
        user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(_RECT), ctypes.c_uint]
        user32.DrawTextW.restype = ctypes.c_int
        user32.TrackMouseEvent.argtypes = [ctypes.POINTER(_TRACKMOUSEEVENT)]
        user32.TrackMouseEvent.restype = wintypes.BOOL
        user32.SetCapture.argtypes = [wintypes.HWND]
        user32.SetCapture.restype = wintypes.HWND
        user32.ReleaseCapture.argtypes = []
        user32.ReleaseCapture.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.SetCursor.argtypes = [wintypes.HANDLE]
        user32.SetCursor.restype = wintypes.HANDLE
        user32.MonitorFromPoint.argtypes = [_POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int

        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(_BITMAPINFO), ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
        gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
        gdi32.CreateFontW.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
        ]
        gdi32.CreateFontW.restype = wintypes.HFONT
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetBkMode.restype = ctypes.c_int
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
        gdi32.SetTextColor.restype = wintypes.COLORREF
        gdi32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        gdi32.BitBlt.restype = wintypes.BOOL

        msimg32.AlphaBlend.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            _BLENDFUNCTION,
        ]
        msimg32.AlphaBlend.restype = wintypes.BOOL

        self._user32 = user32
        self._gdi32 = gdi32
        self._msimg32 = msimg32
        try:
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            dwmapi.DwmSetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ]
            dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
            self._dwmapi = dwmapi
        except Exception:
            self._dwmapi = None
        try:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            shcore.GetDpiForMonitor.argtypes = [
                wintypes.HANDLE, ctypes.c_int,
                ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ]
            shcore.GetDpiForMonitor.restype = ctypes.c_long
            self._shcore = shcore
        except Exception:
            self._shcore = None

    def _ensure_class_registered(self) -> bool:
        if self._class_registered:
            return True
        if not self._user32:
            return False
        if self._wndproc_ref is None:
            self._wndproc_ref = WNDPROC(lambda h, m, w, l: self._dispatch_wndproc(h, m, w, l))
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.style = CS_HREDRAW | CS_VREDRAW | CS_DROPSHADOW
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = wintypes.HINSTANCE(self._hinstance)
        wc.hCursor = self._user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        wc.lpszClassName = self._window_class
        atom = self._user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            if err != ERROR_CLASS_ALREADY_EXISTS:
                return False
        self._class_registered = True
        return True

    def _dispatch_wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        handler = getattr(self, "_active_wndproc", None)
        if handler is not None:
            return handler(hwnd, msg, wparam, lparam)
        return int(self._user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _get_anchor_monitor_metrics(self) -> tuple[int, int, tuple[int, int, int, int], float]:
        pt = _POINT()
        self._user32.GetCursorPos(ctypes.byref(pt))
        ax, ay = int(pt.x), int(pt.y)
        work_rect = (
            0,
            0,
            max(640, int(self._user32.GetSystemMetrics(0) or 1920)),
            max(480, int(self._user32.GetSystemMetrics(1) or 1080)),
        )
        dpi_scale = 1.0
        hmon = self._user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
        if hmon:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if self._user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                rw = mi.rcWork
                work_rect = (int(rw.left), int(rw.top), int(rw.right), int(rw.bottom))
            if self._shcore is not None:
                dx = ctypes.c_uint(96)
                dy = ctypes.c_uint(96)
                try:
                    if int(self._shcore.GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy))) == 0:
                        if dx.value >= 96:
                            dpi_scale = max(1.0, min(3.0, dx.value / 96.0))
                except Exception:
                    pass
        return ax, ay, work_rect, dpi_scale

    def _blit_bgra(self, hdc: int, x: int, y: int, w: int, h: int, bgra_bytes: bytes) -> None:
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = int(w)
        bmi.bmiHeader.biHeight = -int(h)  # Top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        bits_ptr = ctypes.c_void_p()
        src_dc = self._gdi32.CreateCompatibleDC(hdc)
        if not src_dc:
            return
        hbmp = self._gdi32.CreateDIBSection(src_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            if hbmp:
                self._gdi32.DeleteObject(hbmp)
            self._gdi32.DeleteDC(src_dc)
            return

        old_obj = None
        try:
            ctypes.memmove(bits_ptr.value, bgra_bytes, len(bgra_bytes))
            old_obj = self._gdi32.SelectObject(src_dc, hbmp)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            self._msimg32.AlphaBlend(hdc, int(x), int(y), int(w), int(h), src_dc, 0, 0, int(w), int(h), blend)
        finally:
            if old_obj:
                self._gdi32.SelectObject(src_dc, old_obj)
            self._gdi32.DeleteObject(hbmp)
            self._gdi32.DeleteDC(src_dc)

    def _paint_menu(
        self,
        hwnd: int,
        layout: dict[str, Any],
        palette: dict[str, Any],
        context: dict[str, Any],
        hovered_idx: int,
        pressed_idx: int,
        *,
        draw_border: bool = True,
    ) -> None:
        ps = _PAINTSTRUCT()
        hdc = self._user32.BeginPaint(hwnd, ctypes.byref(ps))
        if not hdc:
            return

        w = int(layout["width"])
        h = int(layout["height"])
        sc = float(layout["scale"])
        px = lambda v: max(1, int(round(v * sc)))

        mem_dc = self._gdi32.CreateCompatibleDC(hdc)
        mem_bmp = self._gdi32.CreateCompatibleBitmap(hdc, w, h)
        old_bmp = self._gdi32.SelectObject(mem_dc, mem_bmp) if mem_dc and mem_bmp else None

        brushes: list[int] = []
        fonts: list[int] = []
        old_font: Any = None

        def select_font(hf: int) -> None:
            nonlocal old_font
            if not hf:
                return
            prev = self._gdi32.SelectObject(target_dc, hf)
            if old_font is None and prev:
                old_font = prev

        def make_brush(rgb: tuple[int, int, int]) -> int:
            br = int(self._gdi32.CreateSolidBrush(rgb_to_colorref(rgb)) or 0)
            if br:
                brushes.append(br)
            return br

        def make_font(pt: float, weight: int) -> int:
            fh = -px(pt)
            for face in ("Segoe UI Variable Text", "Segoe UI"):
                hf = int(
                    self._gdi32.CreateFontW(
                        fh, 0, 0, 0, weight, 0, 0, 0,
                        DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, face,
                    )
                    or 0
                )
                if hf:
                    fonts.append(hf)
                    return hf
            return 0

        try:
            target_dc = mem_dc if (mem_dc and mem_bmp) else hdc
            bg_br = make_brush(palette["bg"])
            header_br = make_brush(palette["header_bg"])
            sep_br = make_brush(palette["separator"])
            border_br = make_brush(palette["border"])

            full_rc = _RECT(0, 0, w, h)
            self._user32.FillRect(target_dc, ctypes.byref(full_rc), bg_br)
            self._gdi32.SetBkMode(target_dc, TRANSPARENT_BK)

            f_title = make_font(12.5, FW_SEMIBOLD)
            f_sub = make_font(10.5, FW_NORMAL)
            f_ver = make_font(10.0, FW_MEDIUM)
            f_item = make_font(12.0, FW_MEDIUM)
            f_item_def = make_font(12.0, FW_SEMIBOLD)

            # 1. Header band (emblem + app title + live status dot + version)
            header_rect = layout.get("header_rect")
            if header_rect:
                hl, ht, hr, hb = header_rect
                hdr_rc = _RECT(hl, ht, hr, hb)
                self._user32.FillRect(target_dc, ctypes.byref(hdr_rc), header_br)

                logo_sz = px(20)
                logo_x = px(13)
                logo_y = ht + (hb - ht - logo_sz) // 2
                logo_bgra = rasterize_brand_logo_bgra(logo_sz, palette["monogram"], palette["accent"])
                self._blit_bgra(target_dc, logo_x, logo_y, logo_sz, logo_sz, logo_bgra)

                text_x = logo_x + logo_sz + px(10)
                ver_text = str(context.get("version") or "")
                ver_w = px(48) if ver_text else 0

                select_font(f_title)
                self._gdi32.SetTextColor(target_dc, rgb_to_colorref(palette["text"]))
                title_rc = _RECT(text_x, ht + px(8), hr - px(12) - ver_w, ht + px(27))
                self._user32.DrawTextW(
                    target_dc,
                    str(context.get("title") or "Asteria Tracker"),
                    -1,
                    ctypes.byref(title_rc),
                    DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS,
                )

                if ver_text:
                    select_font(f_ver)
                    self._gdi32.SetTextColor(target_dc, rgb_to_colorref(palette["text_muted"]))
                    ver_rc = _RECT(hr - px(12) - ver_w, ht + px(8), hr - px(12), ht + px(27))
                    self._user32.DrawTextW(
                        target_dc,
                        ver_text,
                        -1,
                        ctypes.byref(ver_rc),
                        DT_SINGLELINE | DT_VCENTER | 0x00000002,  # DT_RIGHT
                    )

                dot_sz = px(7)
                dot_rgb = palette.get(f"status_{context.get('status_kind', 'idle')}", palette["status_idle"])
                dot_bgra = rasterize_circle_bgra(dot_sz, dot_rgb)
                self._blit_bgra(target_dc, text_x, ht + px(33), dot_sz, dot_sz, dot_bgra)

                select_font(f_sub)
                self._gdi32.SetTextColor(target_dc, rgb_to_colorref(palette["text_sub"]))
                sub_rc = _RECT(text_x + dot_sz + px(6), ht + px(27), hr - px(12), hb - px(6))
                self._user32.DrawTextW(
                    target_dc,
                    str(context.get("subtitle") or ""),
                    -1,
                    ctypes.byref(sub_rc),
                    DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS,
                )

                hdr_line = _RECT(hl, hb - 1, hr, hb)
                self._user32.FillRect(target_dc, ctypes.byref(hdr_line), sep_br)

            # 2. Menu rows & hairline separators
            icon_sz = px(15)
            sw_w = px(30)
            sw_h = px(16)
            for idx, row in enumerate(layout["rows"]):
                rl, rt, rr, rb = row["rect"]
                if row.get("separator"):
                    ly = int(row["line_y"])
                    s_rc = _RECT(rl + px(6), ly, rr - px(6), ly + 1)
                    self._user32.FillRect(target_dc, ctypes.byref(s_rc), sep_br)
                    continue

                is_hover = idx == hovered_idx
                is_press = idx == pressed_idx and is_hover
                is_danger = bool(row.get("danger"))
                if is_hover or is_press:
                    pill_rgb = palette["danger_hover_bg"] if is_danger else (
                        palette["pressed_bg"] if is_press else palette["hover_bg"]
                    )
                    pill_bgra = rasterize_rounded_rect_bgra(rr - rl, rb - rt, px(8), pill_rgb)
                    self._blit_bgra(target_dc, rl, rt, rr - rl, rb - rt, pill_bgra)

                icon_name = str(row.get("icon") or "")
                icon_rgb = (
                    palette["danger"] if is_danger else (
                        palette["accent"] if row.get("default") else (
                            palette["text"] if is_hover else palette["icon_muted"]
                        )
                    )
                )
                icon_x = rl + px(10)
                icon_y = rt + (rb - rt - icon_sz) // 2
                icon_bgra = rasterize_menu_icon_bgra(icon_name, icon_sz, icon_rgb)
                self._blit_bgra(target_dc, icon_x, icon_y, icon_sz, icon_sz, icon_bgra)

                text_left = icon_x + icon_sz + px(10)
                text_right = rr - px(10)
                if row.get("toggle"):
                    sw_x = rr - px(10) - sw_w
                    sw_y = rt + (rb - rt - sw_h) // 2
                    sw_bgra = rasterize_switch_bgra(
                        sw_w,
                        sw_h,
                        bool(row.get("checked")),
                        palette["accent"],
                        palette["switch_off_bg"],
                        palette["switch_knob"],
                    )
                    self._blit_bgra(target_dc, sw_x, sw_y, sw_w, sw_h, sw_bgra)
                    text_right = sw_x - px(8)

                select_font(f_item_def if row.get("default") else f_item)
                txt_rgb = palette["danger"] if is_danger else palette["text"]
                self._gdi32.SetTextColor(target_dc, rgb_to_colorref(txt_rgb))
                txt_rc = _RECT(text_left, rt, text_right, rb)
                self._user32.DrawTextW(
                    target_dc,
                    str(row.get("label") or ""),
                    -1,
                    ctypes.byref(txt_rc),
                    DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS,
                )

            if draw_border:
                # 1px crisp outer hairline border on Windows 10 (Win11 uses DWMWA_BORDER_COLOR)
                self._user32.FrameRect(target_dc, ctypes.byref(full_rc), border_br)

            if target_dc is mem_dc:
                self._gdi32.BitBlt(hdc, 0, 0, w, h, mem_dc, 0, 0, SRCCOPY)
        finally:
            if old_font:
                self._gdi32.SelectObject(target_dc, old_font)
            for hf in fonts:
                self._gdi32.DeleteObject(hf)
            for br in brushes:
                self._gdi32.DeleteObject(br)
            if old_bmp and mem_dc:
                self._gdi32.SelectObject(mem_dc, old_bmp)
            if mem_bmp:
                self._gdi32.DeleteObject(mem_bmp)
            if mem_dc:
                self._gdi32.DeleteDC(mem_dc)
            self._user32.EndPaint(hwnd, ctypes.byref(ps))

    def show(
        self,
        owner_hwnd: int,
        items: list[dict[str, Any]],
        context: dict[str, Any] | None = None,
    ) -> int | None:
        """Display the custom Matte Obsidian tray menu and return the chosen command ID (or None on error)."""
        if not self.available or not self._user32 or not self._gdi32 or not self._msimg32:
            return None
        if not self._ensure_class_registered():
            return None

        ctx = dict(context or {})
        palette = get_tray_menu_palette(
            str(ctx.get("theme_mode") or "dark"),
            str(ctx.get("accent_color") or "#DF4B50"),
        )
        anchor_x, anchor_y, work_rect, dpi_scale = self._get_anchor_monitor_metrics()
        layout = compute_tray_menu_layout(items, scale=dpi_scale, show_header=True)
        x, y = compute_tray_menu_position(anchor_x, anchor_y, layout["width"], layout["height"], work_rect)

        state: dict[str, Any] = {
            "selected": 0,
            "hovered": -1,
            "pressed": -1,
            "tracking_leave": False,
            "ready": False,
            "draw_border": True,
            "closed": False,
            "repost_quit": None,
        }
        hand_cursor = self._user32.LoadCursorW(None, ctypes.c_void_p(IDC_HAND))
        arrow_cursor = self._user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))

        def _close_menu(hwnd: int, selected_id: int = 0) -> None:
            if state["closed"]:
                return
            state["closed"] = True
            state["selected"] = int(selected_id or 0)
            self._user32.ReleaseCapture()
            self._user32.DestroyWindow(wintypes.HWND(hwnd))

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            try:
                if msg == WM_ERASEBKGND:
                    return 1
                if msg == WM_PAINT:
                    self._paint_menu(
                        hwnd,
                        layout,
                        palette,
                        ctx,
                        state["hovered"],
                        state["pressed"],
                        draw_border=bool(state["draw_border"]),
                    )
                    return 0
                if msg == WM_SETCURSOR:
                    cur = hand_cursor if state["hovered"] >= 0 and hand_cursor else arrow_cursor
                    if cur:
                        self._user32.SetCursor(cur)
                        return 1
                if msg == WM_MOUSEMOVE:
                    if not state["tracking_leave"]:
                        tme = _TRACKMOUSEEVENT(ctypes.sizeof(_TRACKMOUSEEVENT), TME_LEAVE, wintypes.HWND(hwnd), 0)
                        self._user32.TrackMouseEvent(ctypes.byref(tme))
                        state["tracking_leave"] = True
                    mx = ctypes.c_short(lparam & 0xFFFF).value
                    my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                    next_hover = hit_test_tray_menu(layout["rows"], mx, my)
                    if next_hover != state["hovered"]:
                        state["hovered"] = next_hover
                        self._user32.InvalidateRect(wintypes.HWND(hwnd), None, False)
                    return 0
                if msg == WM_MOUSELEAVE:
                    state["tracking_leave"] = False
                    if state["hovered"] != -1 or state["pressed"] != -1:
                        state["hovered"] = -1
                        state["pressed"] = -1
                        self._user32.InvalidateRect(wintypes.HWND(hwnd), None, False)
                    return 0
                if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                    mx = ctypes.c_short(lparam & 0xFFFF).value
                    my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                    idx = hit_test_tray_menu(layout["rows"], mx, my)
                    state["pressed"] = idx
                    state["hovered"] = idx
                    self._user32.SetCapture(wintypes.HWND(hwnd))
                    self._user32.InvalidateRect(wintypes.HWND(hwnd), None, False)
                    return 0
                if msg in (WM_LBUTTONUP, WM_RBUTTONUP):
                    mx = ctypes.c_short(lparam & 0xFFFF).value
                    my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                    idx = hit_test_tray_menu(layout["rows"], mx, my)
                    was_pressed = state["pressed"]
                    state["pressed"] = -1
                    self._user32.ReleaseCapture()
                    if idx >= 0 and idx == was_pressed:
                        _close_menu(hwnd, int(layout["rows"][idx]["id"]))
                    else:
                        self._user32.InvalidateRect(wintypes.HWND(hwnd), None, False)
                    return 0
                if msg == WM_KEYDOWN:
                    vk = int(wparam) & 0xFFFF
                    if vk == VK_ESCAPE:
                        _close_menu(hwnd, 0)
                        return 0
                    if vk in (VK_DOWN, VK_UP):
                        nxt = next_selectable_index(layout["rows"], state["hovered"], 1 if vk == VK_DOWN else -1)
                        if nxt != state["hovered"]:
                            state["hovered"] = nxt
                            self._user32.InvalidateRect(wintypes.HWND(hwnd), None, False)
                        return 0
                    if vk in (VK_RETURN, VK_SPACE):
                        idx = state["hovered"]
                        if 0 <= idx < len(layout["rows"]) and layout["rows"][idx].get("selectable"):
                            _close_menu(hwnd, int(layout["rows"][idx]["id"]))
                        return 0
                if msg == WM_CAPTURECHANGED:
                    if state["pressed"] != -1:
                        state["pressed"] = -1
                        self._user32.InvalidateRect(wintypes.HWND(hwnd), None, False)
                    return 0
                if msg == WM_ACTIVATE:
                    if state["ready"] and (int(wparam) & 0xFFFF) == WA_INACTIVE:
                        _close_menu(hwnd, 0)
                    return 0
                if msg == WM_KILLFOCUS:
                    if state["ready"]:
                        _close_menu(hwnd, 0)
                    return 0
                if msg in (WM_CANCELMODE, WM_CLOSE):
                    _close_menu(hwnd, 0)
                    return 0
                if msg == WM_DESTROY:
                    state["closed"] = True
                    return 0
            except Exception:
                pass
            return int(self._user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        if owner_hwnd:
            try:
                self._user32.SetForegroundWindow(wintypes.HWND(owner_hwnd))
            except Exception:
                pass
        prev_handler = getattr(self, "_active_wndproc", None)
        self._active_wndproc = _wnd_proc
        hwnd = int(
            self._user32.CreateWindowExW(
                WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                self._window_class,
                "",
                WS_POPUP | WS_CLIPCHILDREN,
                x,
                y,
                layout["width"],
                layout["height"],
                wintypes.HWND(owner_hwnd) if owner_hwnd else None,
                None,
                wintypes.HINSTANCE(self._hinstance),
                None,
            )
            or 0
        )
        if not hwnd:
            self._active_wndproc = prev_handler
            return None

        try:
            if self._dwmapi is not None:
                try:
                    pref = ctypes.c_int(DWMWCP_ROUND)
                    self._dwmapi.DwmSetWindowAttribute(
                        wintypes.HWND(hwnd), DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref),
                    )
                    b_col = ctypes.c_uint(rgb_to_colorref(palette["border"]))
                    hr = int(
                        self._dwmapi.DwmSetWindowAttribute(
                            wintypes.HWND(hwnd), DWMWA_BORDER_COLOR, ctypes.byref(b_col), ctypes.sizeof(b_col),
                        )
                    )
                    if hr == 0:
                        state["draw_border"] = False
                except Exception:
                    pass

            self._user32.SetWindowPos(
                wintypes.HWND(hwnd),
                wintypes.HWND(HWND_TOPMOST),
                x,
                y,
                layout["width"],
                layout["height"],
                SWP_SHOWWINDOW,
            )
            self._user32.ShowWindow(wintypes.HWND(hwnd), SW_SHOW)
            self._user32.SetForegroundWindow(wintypes.HWND(hwnd))
            self._user32.SetFocus(wintypes.HWND(hwnd))
            state["ready"] = True
            self._user32.InvalidateRect(wintypes.HWND(hwnd), None, False)

            msg_struct = wintypes.MSG()
            while not state["closed"]:
                ret = int(self._user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0))
                if ret <= 0:
                    if ret == 0:
                        state["repost_quit"] = int(msg_struct.wParam)
                    break
                self._user32.TranslateMessage(ctypes.byref(msg_struct))
                self._user32.DispatchMessageW(ctypes.byref(msg_struct))
        finally:
            if not state["closed"]:
                try:
                    self._user32.DestroyWindow(wintypes.HWND(hwnd))
                except Exception:
                    pass
            if state["repost_quit"] is not None:
                try:
                    self._user32.PostQuitMessage(int(state["repost_quit"]))
                except Exception:
                    pass
            self._active_wndproc = prev_handler

        return int(state["selected"] or 0)
