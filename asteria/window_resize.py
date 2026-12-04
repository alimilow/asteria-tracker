"""Shared DPI-aware Win32 frameless window resize helpers for Asteria Tracker.

Used by both the main frameless Asteria Tracker window (WindowApi) and the
external In-Game Overlay window (OverlayManager) when unlocked in interactive mode.
Zero Windows hooks, zero DLL injection, zero non-client border chrome artifacts.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import threading
from typing import Any

VALID_RESIZE_DIRECTIONS: frozenset[str] = frozenset({"n", "s", "e", "w", "nw", "ne", "sw", "se"})

SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SM_CXSCREEN = 0
SM_CYSCREEN = 1


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def normalize_resize_direction(direction: str | None) -> str | None:
    clean = str(direction or "").strip().lower()
    return clean if clean in VALID_RESIZE_DIRECTIONS else None


def compute_resized_rect(
    start_rect: tuple[int, int, int, int],
    direction: str,
    dx: int,
    dy: int,
    *,
    min_w: int,
    min_h: int,
    max_w: int | None = None,
    max_h: int | None = None,
) -> tuple[int, int, int, int]:
    """Compute clamped (x, y, width, height) for any 8-way edge/corner resize drag.

    start_rect is (x, y, width, height) in physical pixels.
    Keeps opposite edges rock-steady when clamping to min/max bounds.
    """
    sx, sy, sw, sh = (int(start_rect[0]), int(start_rect[1]), int(start_rect[2]), int(start_rect[3]))
    sright = sx + sw
    sbottom = sy + sh

    min_width = max(1, int(min_w))
    min_height = max(1, int(min_h))
    max_width = max(min_width, int(max_w)) if max_w is not None else None
    max_height = max(min_height, int(max_h)) if max_h is not None else None

    new_x = sx
    new_y = sy
    new_w = sw
    new_h = sh

    if "e" in direction:
        w = sw + int(dx)
        if w < min_width:
            w = min_width
        if max_width is not None and w > max_width:
            w = max_width
        new_w = w
    elif "w" in direction:
        w = sw - int(dx)
        if w < min_width:
            w = min_width
        if max_width is not None and w > max_width:
            w = max_width
        new_w = w
        new_x = sright - new_w

    if "s" in direction:
        h = sh + int(dy)
        if h < min_height:
            h = min_height
        if max_height is not None and h > max_height:
            h = max_height
        new_h = h
    elif "n" in direction:
        h = sh - int(dy)
        if h < min_height:
            h = min_height
        if max_height is not None and h > max_height:
            h = max_height
        new_h = h
        new_y = sbottom - new_h

    return new_x, new_y, new_w, new_h


def compute_proportional_overlay_rect(
    start_rect: tuple[int, int, int, int],
    direction: str,
    dx: int,
    dy: int,
    *,
    default_w: int,
    min_w: int,
    max_w: int,
    base_unscaled_h: int,
    dpi_scale: float = 1.0,
    min_scale: float = 0.78,
    max_scale: float = 1.48,
    screen_w: int = 1920,
    screen_h: int = 1080,
) -> tuple[int, int, int, int, int, float]:
    """Compute proportional (phys_x, phys_y, phys_w, phys_h, logical_w, scale) for overlay drag.

    Dragging any corner or edge smoothly scales the HUD width & proportional scale while
    anchoring the opposite corner/edge so the dragged corner tracks the cursor naturally.
    """
    dpi = max(1.0, min(3.0, float(dpi_scale or 1.0)))
    sx, sy, sw, sh = (int(start_rect[0]), int(start_rect[1]), max(1, int(start_rect[2])), max(1, int(start_rect[3])))
    sright = sx + sw
    sbottom = sy + sh

    start_logical_w = max(1.0, sw / dpi)
    start_logical_h = max(1.0, sh / dpi)
    unscaled_h = max(120.0, float(base_unscaled_h))

    has_horiz = ("e" in direction) or ("w" in direction)
    has_vert = ("n" in direction) or ("s" in direction)

    # Signed positive delta means growing outward in that axis
    grow_x = int(dx) if "e" in direction else (-int(dx) if "w" in direction else 0)
    grow_y = int(dy) if "s" in direction else (-int(dy) if "n" in direction else 0)

    ratio_w = (sw + grow_x) / float(sw) if has_horiz else 1.0
    ratio_h = (sh + grow_y) / float(sh) if has_vert else 1.0

    if has_horiz and has_vert:
        # Pick the axis the user moved more decisively so diagonal corner drags feel natural
        ratio = ratio_w if abs(ratio_w - 1.0) >= abs(ratio_h - 1.0) else ratio_h
        target_logical_w = start_logical_w * ratio
    elif has_horiz:
        target_logical_w = start_logical_w + (grow_x / dpi)
    else:
        # Pure vertical edge drag scales proportionally via height change
        target_logical_w = start_logical_w * ratio_h

    # Clamp logical width against configured bounds and monitor width
    max_screen_logical_w = max(min_w, int((screen_w - int(round(24 * dpi))) / dpi))
    eff_max_w = min(int(max_w), max_screen_logical_w)
    clamped_logical_w = max(int(min_w), min(eff_max_w, int(round(target_logical_w))))

    scale = max(min_scale, min(max_scale, clamped_logical_w / float(max(1, int(default_w)))))
    max_screen_logical_h = max(150, int((screen_h - int(round(24 * dpi))) / dpi))
    target_logical_h = max(120, min(max_screen_logical_h, int(round(unscaled_h * scale))))

    # If screen height capped the growth, keep scale consistent with what fits on screen
    if unscaled_h * scale > max_screen_logical_h and unscaled_h > 0:
        scale = max(min_scale, min(scale, max_screen_logical_h / unscaled_h))
        clamped_logical_w = max(int(min_w), min(eff_max_w, int(round(default_w * scale))))

    phys_w = max(1, int(round(clamped_logical_w * dpi)))
    phys_h = max(1, int(round(target_logical_h * dpi)))

    # Anchor opposite edge cleanly
    if "w" in direction:
        new_x = sright - phys_w
    else:
        new_x = sx

    if "n" in direction:
        new_y = sbottom - phys_h
    else:
        new_y = sy

    # Keep overlay comfortably inside primary screen bounds
    new_x = max(0, min(max(0, int(screen_w) - phys_w), new_x))
    new_y = max(0, min(max(0, int(screen_h) - phys_h), new_y))

    return new_x, new_y, phys_w, phys_h, clamped_logical_w, round(scale, 4)


class Win32WindowResizer:
    """Thread-safe Win32 frameless window drag-resize controller using SetWindowPos."""

    def __init__(self) -> None:
        self.available = sys.platform == "win32"
        self._user32: Any = None
        self._lock = threading.RLock()
        self._session: dict[str, Any] | None = None
        if self.available:
            self._init_bindings()

    def _init_bindings(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL

        user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL

        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int

        if hasattr(user32, "GetDpiForWindow"):
            user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            user32.GetDpiForWindow.restype = ctypes.c_uint

        self._user32 = user32

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        if not self._user32 or not hwnd:
            return None
        rect = _RECT()
        try:
            if not self._user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
                return None
            return int(rect.left), int(rect.top), max(1, int(rect.right - rect.left)), max(1, int(rect.bottom - rect.top))
        except Exception:
            return None

    def get_cursor_pos(self) -> tuple[int, int] | None:
        if not self._user32:
            return None
        pt = _POINT()
        try:
            if not self._user32.GetCursorPos(ctypes.byref(pt)):
                return None
            return int(pt.x), int(pt.y)
        except Exception:
            return None

    def get_dpi_scale(self, hwnd: int) -> float:
        if not self._user32 or not hwnd:
            return 1.0
        try:
            if hasattr(self._user32, "GetDpiForWindow"):
                dpi = int(self._user32.GetDpiForWindow(int(hwnd)) or 96)
                if dpi >= 96:
                    return dpi / 96.0
        except Exception:
            pass
        return 1.0

    def set_window_rect(self, hwnd: int, x: int, y: int, width: int, height: int) -> bool:
        if not self._user32 or not hwnd:
            return False
        try:
            return bool(
                self._user32.SetWindowPos(
                    int(hwnd),
                    None,
                    int(x),
                    int(y),
                    max(1, int(width)),
                    max(1, int(height)),
                    SWP_NOZORDER | SWP_NOACTIVATE,
                )
            )
        except Exception:
            return False

    def begin(
        self,
        hwnd: int,
        direction: str,
        *,
        min_logical_w: int,
        min_logical_h: int,
        max_logical_w: int | None = None,
        max_logical_h: int | None = None,
    ) -> dict[str, Any]:
        norm_dir = normalize_resize_direction(direction)
        if not norm_dir or not hwnd or not self.available:
            return {"ok": False}

        rect = self.get_window_rect(hwnd)
        if rect is None:
            return {"ok": False}

        dpi = self.get_dpi_scale(hwnd)
        cursor = self.get_cursor_pos()

        with self._lock:
            self._session = {
                "hwnd": int(hwnd),
                "direction": norm_dir,
                "start_rect": rect,
                "start_cursor": cursor,
                "dpi_scale": dpi,
                "min_phys_w": max(1, int(round(min_logical_w * dpi))),
                "min_phys_h": max(1, int(round(min_logical_h * dpi))),
                "max_phys_w": int(round(max_logical_w * dpi)) if max_logical_w is not None else None,
                "max_phys_h": int(round(max_logical_h * dpi)) if max_logical_h is not None else None,
            }
        return {"ok": True, "direction": norm_dir, "dpi_scale": dpi}

    def update(self, dx_css: float = 0.0, dy_css: float = 0.0) -> bool:
        with self._lock:
            sess = dict(self._session) if self._session else None
        if not sess:
            return False

        dpi = float(sess["dpi_scale"])
        cur_cursor = self.get_cursor_pos() if sess.get("start_cursor") is not None else None
        if cur_cursor is not None and sess.get("start_cursor") is not None:
            dx = cur_cursor[0] - sess["start_cursor"][0]
            dy = cur_cursor[1] - sess["start_cursor"][1]
        else:
            dx = int(round(float(dx_css or 0.0) * dpi))
            dy = int(round(float(dy_css or 0.0) * dpi))

        nx, ny, nw, nh = compute_resized_rect(
            sess["start_rect"],
            sess["direction"],
            dx,
            dy,
            min_w=sess["min_phys_w"],
            min_h=sess["min_phys_h"],
            max_w=sess["max_phys_w"],
            max_h=sess["max_phys_h"],
        )
        return self.set_window_rect(sess["hwnd"], nx, ny, nw, nh)

    def end(self) -> bool:
        with self._lock:
            had = self._session is not None
            self._session = None
        return had
