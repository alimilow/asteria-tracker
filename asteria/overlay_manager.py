"""Vanguard-safe external In-Game Overlay manager for Asteria Tracker.

Architecture & safety guarantees:
- Strictly an external secondary WebView2 window managed by Windows DWM.
- Zero DirectX/OpenGL hooks, zero DLL injection, zero Valorant process handles.
- Native Win32 global hotkey via user32.RegisterHotKey on a dedicated daemon thread
  with its own GetMessageW loop (zero SetWindowsHookEx / keyboard hooks).
- Win32 click-through, non-activating, topmost, tool-window styles applied via ctypes:
  WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW.
- Passive foreground window check via GetForegroundWindow + GetWindowTextW/GetClassNameW.
- Zero-jitter DOM updates pushed only when match data or overlay preferences change.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import sys
import threading
import time
from typing import Any, Callable

from .window_resize import (
    _POINT,
    _RECT,
    compute_proportional_overlay_rect,
    normalize_resize_direction,
)

# Win32 extended window styles
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

OVERLAY_EX_STYLE_BASE = (
    WS_EX_TOPMOST
    | WS_EX_LAYERED
    | WS_EX_NOACTIVATE
    | WS_EX_TOOLWINDOW
)
OVERLAY_EX_STYLE_FLAGS = OVERLAY_EX_STYLE_BASE | WS_EX_TRANSPARENT

# Win32 SetWindowPos / ShowWindow / LayeredWindow constants
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_HIDEWINDOW = 0x0080

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SW_SHOWNA = 8

LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002

# Chroma key RGB(1, 0, 1) -> COLORREF 0x00010001 punches out transparent corners around rounded cards
TRANSPARENCY_KEY_RGB = (1, 0, 1)
TRANSPARENCY_KEY_COLORREF = 0x00010001

# Windows 11 DWM rounded corner preference (bonus crisp corners)
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2

# Win32 screen metrics
SM_CXSCREEN = 0
SM_CYSCREEN = 1

# Win32 Hotkey / Thread message constants
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
WM_APP_REBIND = 0x8001
PM_NOREMOVE = 0x0000

HOTKEY_ID = 0xA571
HOTKEY_TEAM_ID = 0xA572

# Safe Win32 virtual-key map: canonical_key -> (vk_code, display_label, allow_standalone)
_HOTKEY_KEY_MAP: dict[str, tuple[int, str, bool]] = {
    **{chr(c): (c - 32, chr(c).upper(), False) for c in range(ord("a"), ord("z") + 1)},
    **{str(d): (0x30 + d, str(d), False) for d in range(10)},
    **{f"f{n}": (0x6F + n, f"F{n}", True) for n in range(1, 13)},
    **{f"num{d}": (0x60 + d, f"Num {d}", True) for d in range(10)},
    "num*": (0x6A, "Num *", True),
    "num+": (0x6B, "Num +", True),
    "num-": (0x6D, "Num -", True),
    "num.": (0x6E, "Num .", True),
    "num/": (0x6F, "Num /", True),
    "insert": (0x2D, "Insert", True),
    "home": (0x24, "Home", True),
    "end": (0x23, "End", True),
    "pageup": (0x21, "PgUp", True),
    "pagedown": (0x22, "PgDn", True),
    "pause": (0x13, "Pause", True),
    "scrolllock": (0x91, "ScrollLock", True),
    "delete": (0x2E, "Delete", False),
    "tab": (0x09, "Tab", False),
    "space": (0x20, "Space", False),
    "up": (0x26, "Up", False),
    "down": (0x28, "Down", False),
    "left": (0x25, "Left", False),
    "right": (0x27, "Right", False),
    "backquote": (0xC0, "`", False),
    "minus": (0xBD, "-", False),
    "equal": (0xBB, "=", False),
    "bracketleft": (0xDB, "[", False),
    "bracketright": (0xDD, "]", False),
    "backslash": (0xDC, "\\", False),
    "semicolon": (0xBA, ";", False),
    "quote": (0xDE, "'", False),
    "comma": (0xBC, ",", False),
    "period": (0xBE, ".", False),
    "slash": (0xBF, "/", False),
}

_HOTKEY_KEY_ALIASES: dict[str, str] = {
    "ins": "insert",
    "del": "delete",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "pgdown": "pagedown",
    "tilde": "backquote",
    "`": "backquote",
    "-": "minus",
    "=": "equal",
    "[": "bracketleft",
    "]": "bracketright",
    "\\": "backslash",
    ";": "semicolon",
    "'": "quote",
    ",": "comma",
    ".": "period",
    "/": "slash",
    "numpad0": "num0",
    "numpad1": "num1",
    "numpad2": "num2",
    "numpad3": "num3",
    "numpad4": "num4",
    "numpad5": "num5",
    "numpad6": "num6",
    "numpad7": "num7",
    "numpad8": "num8",
    "numpad9": "num9",
    "numpadmultiply": "num*",
    "numpadadd": "num+",
    "numpadsubtract": "num-",
    "numpaddecimal": "num.",
    "numpaddivide": "num/",
}

_HOTKEY_MOD_ORDER: tuple[tuple[str, int, str], ...] = (
    ("ctrl", MOD_CONTROL, "Ctrl"),
    ("alt", MOD_ALT, "Alt"),
    ("shift", MOD_SHIFT, "Shift"),
)

_HOTKEY_MOD_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "option": "alt",
    "shift": "shift",
}

_BLOCKED_HOTKEYS: frozenset[str] = frozenset({
    "alt+f4",
    "alt+tab",
    "alt+shift+tab",
    "ctrl+alt+tab",
    "ctrl+alt+delete",
    "ctrl+shift+escape",
})

# Default quick presets kept for backwards compatibility
HOTKEY_SPECS: dict[str, tuple[int, int, str]] = {
    "alt+x": (MOD_ALT | MOD_NOREPEAT, 0x58, "Alt + X"),
    "alt+z": (MOD_ALT | MOD_NOREPEAT, 0x5A, "Alt + Z"),
    "ctrl+shift+o": (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x4F, "Ctrl + Shift + O"),
    "f9": (MOD_NOREPEAT, 0x78, "F9"),
}

DEFAULT_HOTKEY_ID = "alt+x"
DEFAULT_TEAM_HOTKEY_ID = "alt+c"
VALID_COMPACT_TEAMS: tuple[str, ...] = ("enemy", "ally", "both")
DEFAULT_COMPACT_TEAM = "enemy"
DEFAULT_COMPACT_WIDTH = 364
DEFAULT_COMPACT_HEIGHT = 324
MIN_COMPACT_WIDTH = 280
MAX_COMPACT_WIDTH = 560

DEFAULT_BOARD_WIDTH = 784
DEFAULT_BOARD_HEIGHT = 360
MIN_BOARD_WIDTH = 580
MAX_BOARD_WIDTH = 1200

MIN_OVERLAY_SCALE = 0.78
MAX_OVERLAY_SCALE = 1.48
OVERLAY_EDGE_MARGIN = 18

MONITOR_POLL_INTERVAL_SECONDS = 0.45
LIVE_FALLBACK_POLL_INTERVAL_SECONDS = 6.0


def clamp_overlay_width(mode: str, raw: Any) -> int:
    """Sanitize a custom overlay logical width for compact or board mode."""
    is_board = str(mode or "").strip().lower() == "board"
    default_w = DEFAULT_BOARD_WIDTH if is_board else DEFAULT_COMPACT_WIDTH
    min_w = MIN_BOARD_WIDTH if is_board else MIN_COMPACT_WIDTH
    max_w = MAX_BOARD_WIDTH if is_board else MAX_COMPACT_WIDTH
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return default_w
    if val <= 0:
        return default_w
    return max(min_w, min(max_w, val))


def compute_overlay_scale(mode: str, custom_width: int | None) -> float:
    """Derive crisp proportional HUD scale factor from the mode's logical width."""
    is_board = str(mode or "").strip().lower() == "board"
    default_w = DEFAULT_BOARD_WIDTH if is_board else DEFAULT_COMPACT_WIDTH
    width = clamp_overlay_width(mode, custom_width)
    return round(max(MIN_OVERLAY_SCALE, min(MAX_OVERLAY_SCALE, width / float(default_w))), 4)


def normalize_compact_team(raw: Any, fallback: str = DEFAULT_COMPACT_TEAM) -> str:
    """Normalize the Compact HUD roster display mode ('enemy', 'ally', or 'both')."""
    val = str(raw or "").strip().lower()
    if val in VALID_COMPACT_TEAMS:
        return val
    return fallback if fallback in VALID_COMPACT_TEAMS else DEFAULT_COMPACT_TEAM


def compute_overlay_layout_signature(
    mode: str,
    live: dict[str, Any] | None,
    *,
    preview: bool = False,
    compact_team: str = DEFAULT_COMPACT_TEAM,
) -> tuple[str, str, str, int, bool]:
    """Return a stable layout fingerprint that changes whenever roster/state height changes."""
    norm_mode = "board" if str(mode or "").strip().lower() == "board" else "compact"
    if not isinstance(live, dict):
        return norm_mode, "OFFLINE", "none", 0, bool(preview)

    state = str(live.get("state") or "OFFLINE").upper()
    if state == "OFFLINE":
        return norm_mode, "OFFLINE", "none", 0, bool(preview)

    mode_meta = live.get("mode_meta") if isinstance(live.get("mode_meta"), dict) else {}
    layout = str(mode_meta.get("layout") or "rounds").lower()
    is_ffa = layout == "ffa" or str(live.get("queue_id") or "").lower() == "deathmatch"
    ally_list = live.get("ally_team") if isinstance(live.get("ally_team"), list) else []
    enemy_list = live.get("enemy_team") if isinstance(live.get("enemy_team"), list) else []
    lobby_raw = live.get("lobby_players") if isinstance(live.get("lobby_players"), list) else []
    lobby_list = lobby_raw if lobby_raw else ally_list

    if is_ffa:
        cap = 12 if norm_mode == "board" else 8
        rows = min(cap, len(lobby_list))
        return norm_mode, state, "ffa", rows, bool(preview)
    if state == "MENUS":
        rows = min(5, len(lobby_list))
        return norm_mode, "MENUS", "menus", rows, bool(preview)
    if state == "PREGAME" or len(enemy_list) == 0:
        rows = min(5, len(ally_list))
        return norm_mode, "PREGAME", "pregame", rows, bool(preview)

    if norm_mode == "board":
        rows = min(5, max(len(ally_list), len(enemy_list)))
        return norm_mode, state, "match", rows, bool(preview)

    team_view = normalize_compact_team(compact_team)
    if team_view == "both":
        rows = min(5, len(ally_list)) + min(5, len(enemy_list))
        return norm_mode, state, "match_both", rows, bool(preview)
    if team_view == "ally":
        rows = min(5, len(ally_list))
        return norm_mode, state, "match_ally", rows, bool(preview)
    rows = min(5, len(enemy_list))
    return norm_mode, state, "match", rows, bool(preview)


def estimate_overlay_content_height(
    mode: str,
    live: dict[str, Any] | None,
    *,
    scale: float = 1.0,
    compact_team: str = DEFAULT_COMPACT_TEAM,
) -> int:
    """Estimate logical overlay height immediately on state/roster transitions before DOM reflow."""
    norm_mode, state, kind, rows, _ = compute_overlay_layout_signature(
        mode, live, compact_team=compact_team
    )
    sc = max(MIN_OVERLAY_SCALE, min(MAX_OVERLAY_SCALE, float(scale or 1.0)))

    if norm_mode == "board":
        if state == "OFFLINE":
            base_h = 224
        elif kind == "ffa":
            grid_rows = max(1, (max(1, rows) + 1) // 2)
            base_h = 132 + grid_rows * 44
        elif kind == "menus":
            base_h = 132 + max(1, rows) * 44
        elif kind == "pregame":
            base_h = 132 + max(3, rows) * 44
        else:
            base_h = 132 + max(1, rows) * 44
    else:
        if state == "OFFLINE":
            base_h = 190
        elif kind == "match_both":
            eff_rows = max(2, rows)
            base_h = 160 + eff_rows * 40 + max(0, eff_rows - 2) * 3
        else:
            eff_rows = max(1, rows)
            base_h = 100 + eff_rows * 44 + max(0, eff_rows - 1) * 3

    return max(130, min(900, int(round(base_h * sc))))


def parse_hotkey(raw: str | None) -> tuple[str, int, int, str] | None:
    """Parse and validate any safe Win32 RegisterHotKey combo string.

    Returns (canonical_id, win32_modifiers, vk_code, display_label) or None if invalid/unsafe.
    """
    text = str(raw or "").strip().lower()
    if not text:
        return None

    # Split '+' carefully while preserving trailing literal '+' in 'num+'
    tokens: list[str] = []
    if text.endswith("num+"):
        prefix = text[:-4].strip()
        if prefix:
            tokens.extend(t.strip() for t in prefix.rstrip("+").split("+") if t.strip())
        tokens.append("num+")
    else:
        tokens = [t.strip() for t in text.split("+") if t.strip()]

    if not tokens:
        return None

    mods: set[str] = set()
    main_key: str | None = None
    for tok in tokens:
        if tok in _HOTKEY_MOD_ALIASES:
            mods.add(_HOTKEY_MOD_ALIASES[tok])
            continue
        if tok in ("win", "meta", "super", "cmd", "command", "os", "lwin", "rwin"):
            return None
        mapped = _HOTKEY_KEY_ALIASES.get(tok, tok)
        if mapped in _HOTKEY_KEY_MAP:
            if main_key is not None:
                return None  # Reject multi-key chords like "a+b"
            main_key = mapped
        else:
            return None

    if main_key is None:
        return None

    vk_code, key_label, allow_standalone = _HOTKEY_KEY_MAP[main_key]
    if not mods and not allow_standalone:
        return None

    ordered_mods = [name for name, _, _ in _HOTKEY_MOD_ORDER if name in mods]
    canonical = "+".join([*ordered_mods, main_key])
    if canonical in _BLOCKED_HOTKEYS:
        return None

    win_mods = MOD_NOREPEAT
    label_parts: list[str] = []
    for name, flag, pretty in _HOTKEY_MOD_ORDER:
        if name in mods:
            win_mods |= flag
            label_parts.append(pretty)
    label_parts.append(key_label)
    return canonical, win_mods, vk_code, " + ".join(label_parts)


def is_valid_hotkey(raw: str | None) -> bool:
    return parse_hotkey(raw) is not None


def normalize_hotkey(raw: str | None, fallback: str = DEFAULT_HOTKEY_ID) -> str:
    parsed = parse_hotkey(raw)
    if parsed is not None:
        return parsed[0]
    fb = parse_hotkey(fallback)
    return fb[0] if fb is not None else DEFAULT_HOTKEY_ID


def get_hotkey_spec(hotkey_id: str | None) -> tuple[int, int, str]:
    """Return (win32_modifiers, vk_code, display_label) for any valid hotkey combo."""
    parsed = parse_hotkey(hotkey_id) or parse_hotkey(DEFAULT_HOTKEY_ID)
    assert parsed is not None
    return parsed[1], parsed[2], parsed[3]


def format_hotkey_label(hotkey_id: str | None) -> str:
    return get_hotkey_spec(hotkey_id)[2]


def is_valorant_window(title: str, class_name: str) -> bool:
    """Passively detect whether a foreground window title/class belongs to Valorant."""
    clean_title = str(title or "").strip().upper()
    clean_class = str(class_name or "").strip().lower()
    if clean_class == "unrealwindow" and "VALORANT" in clean_title:
        return True
    if clean_title == "VALORANT":
        return True
    return False


def compute_overlay_geometry(
    mode: str,
    position: str,
    screen_w: int,
    screen_h: int,
    *,
    dpi_scale: float = 1.0,
    content_height: int | None = None,
    custom_width: int | None = None,
) -> tuple[int, int, int, int]:
    """Compute physical (x, y, width, height) for the overlay on the primary monitor."""
    scale = max(1.0, min(3.0, float(dpi_scale or 1.0)))
    sw = max(640, int(screen_w or 1920))
    sh = max(480, int(screen_h or 1080))
    margin = int(round(OVERLAY_EDGE_MARGIN * scale))
    max_logical_h = max(220, int((sh - margin * 2) / scale))

    if mode == "board":
        logical_w = clamp_overlay_width("board", custom_width)
        raw_h = content_height if content_height is not None else DEFAULT_BOARD_HEIGHT
        logical_h = max(150, min(min(920, max_logical_h), int(raw_h)))
        phys_w = min(sw - margin * 2, int(round(logical_w * scale)))
        phys_h = min(sh - margin * 2, int(round(logical_h * scale)))
        x = max(margin, (sw - phys_w) // 2)
        y = max(margin, (sh - phys_h) // 2)
        return x, y, phys_w, phys_h

    # Compact HUD mode
    logical_w = clamp_overlay_width("compact", custom_width)
    raw_h = content_height if content_height is not None else DEFAULT_COMPACT_HEIGHT
    logical_h = max(130, min(min(880, max_logical_h), int(raw_h)))
    phys_w = min(sw - margin * 2, int(round(logical_w * scale)))
    phys_h = min(sh - margin * 2, int(round(logical_h * scale)))

    pos = str(position or "top-right").strip().lower()
    if pos == "top-left":
        x = margin
        y = margin
    elif pos == "center":
        x = max(margin, (sw - phys_w) // 2)
        y = max(margin, (sh - phys_h) // 2)
    else:
        # Default: top-right
        x = max(margin, sw - phys_w - margin)
        y = margin
    return x, y, phys_w, phys_h


class Win32OverlayAdapter:
    """Thin, 64-bit-safe ctypes wrapper over user32/dwmapi for the external overlay HWND."""

    def __init__(self) -> None:
        self.available = sys.platform == "win32"
        self._user32: Any = None
        self._kernel32: Any = None
        self._dwmapi: Any = None
        if self.available:
            self._init_bindings()

    def _init_bindings(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = wintypes.LONG
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        user32.SetWindowLongW.restype = wintypes.LONG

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

        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL

        user32.SetLayeredWindowAttributes.argtypes = [
            wintypes.HWND,
            wintypes.COLORREF,
            wintypes.BYTE,
            wintypes.DWORD,
        ]
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL

        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND

        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int

        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND

        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
        user32.RegisterHotKey.restype = wintypes.BOOL

        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL

        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_uint,
        ]
        user32.PeekMessageW.restype = wintypes.BOOL

        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            ctypes.c_uint,
            ctypes.c_uint,
        ]
        user32.GetMessageW.restype = ctypes.c_int

        user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            ctypes.c_uint,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.PostThreadMessageW.restype = wintypes.BOOL

        if hasattr(user32, "GetDpiForWindow"):
            user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            user32.GetDpiForWindow.restype = ctypes.c_uint

        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL

        user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL

        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        self._user32 = user32
        self._kernel32 = kernel32
        try:
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            dwmapi.DwmSetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
            self._dwmapi = dwmapi
        except Exception:
            self._dwmapi = None

    def get_current_thread_id(self) -> int:
        if not self._kernel32:
            return 0
        return int(self._kernel32.GetCurrentThreadId())

    def get_screen_size(self) -> tuple[int, int]:
        if not self._user32:
            return 1920, 1080
        w = int(self._user32.GetSystemMetrics(SM_CXSCREEN) or 1920)
        h = int(self._user32.GetSystemMetrics(SM_CYSCREEN) or 1080)
        return max(640, w), max(480, h)

    def get_dpi_scale(self, hwnd: int) -> float:
        if not self._user32 or not hwnd:
            return 1.0
        try:
            if hasattr(self._user32, "GetDpiForWindow"):
                dpi = int(self._user32.GetDpiForWindow(hwnd) or 96)
                if dpi >= 96:
                    return dpi / 96.0
        except Exception:
            pass
        return 1.0

    def find_window_by_title(self, title: str) -> int:
        if not self._user32 or not title:
            return 0
        try:
            hwnd = self._user32.FindWindowW(None, title)
            return int(hwnd or 0)
        except Exception:
            return 0

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        if not self._user32 or not hwnd:
            return None
        rect = _RECT()
        try:
            if not self._user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
                return None
            return (
                int(rect.left),
                int(rect.top),
                max(1, int(rect.right - rect.left)),
                max(1, int(rect.bottom - rect.top)),
            )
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

    def apply_overlay_styles(
        self,
        hwnd: int,
        opacity_pct: int,
        *,
        interactive: bool = False,
        use_colorkey: bool = False,
    ) -> bool:
        """Apply topmost, no-activate, tool-window, layered opacity, and click-through flags.

        WS_EX_TRANSPARENT is ALWAYS enabled during gameplay (interactive=False) and ONLY
        temporarily cleared when the user interacts with the overlay outside Valorant
        (e.g. resizing from corners during Preview Mode).
        """
        if not self._user32 or not hwnd:
            return False
        try:
            current = int(self._user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
            if interactive:
                desired = ((current | OVERLAY_EX_STYLE_BASE) & ~WS_EX_TRANSPARENT) & ~WS_EX_APPWINDOW
            else:
                desired = (current | OVERLAY_EX_STYLE_FLAGS) & ~WS_EX_APPWINDOW
            self._user32.SetWindowLongW(hwnd, GWL_EXSTYLE, desired)
            self._user32.SetWindowPos(
                hwnd,
                wintypes.HWND(HWND_TOPMOST),
                0,
                0,
                0,
                0,
                SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_FRAMECHANGED,
            )
            self.set_opacity(hwnd, opacity_pct, use_colorkey=use_colorkey)
            if self._dwmapi is not None:
                pref = ctypes.c_int(DWMWCP_ROUND)
                self._dwmapi.DwmSetWindowAttribute(
                    hwnd,
                    DWMWA_WINDOW_CORNER_PREFERENCE,
                    ctypes.byref(pref),
                    ctypes.sizeof(pref),
                )
            return True
        except Exception:
            return False

    def set_bounds_topmost(self, hwnd: int, x: int, y: int, width: int, height: int) -> bool:
        if not self._user32 or not hwnd:
            return False
        try:
            return bool(
                self._user32.SetWindowPos(
                    hwnd,
                    wintypes.HWND(HWND_TOPMOST),
                    int(x),
                    int(y),
                    max(1, int(width)),
                    max(1, int(height)),
                    SWP_NOACTIVATE,
                )
            )
        except Exception:
            return False

    def set_opacity(self, hwnd: int, opacity_pct: int, *, use_colorkey: bool = False) -> bool:
        if not self._user32 or not hwnd:
            return False
        raw = int(opacity_pct)
        if raw <= 0:
            alpha_byte = 0
        else:
            clamped = max(50, min(100, raw))
            alpha_byte = max(1, min(255, int(round((clamped / 100.0) * 255))))
        flags = (LWA_COLORKEY | LWA_ALPHA) if use_colorkey else LWA_ALPHA
        key = TRANSPARENCY_KEY_COLORREF if use_colorkey else 0
        try:
            return bool(self._user32.SetLayeredWindowAttributes(hwnd, key, alpha_byte, flags))
        except Exception:
            return False

    def set_geometry_and_visibility(
        self,
        hwnd: int,
        x: int,
        y: int,
        width: int,
        height: int,
        *,
        visible: bool,
    ) -> bool:
        if not self._user32 or not hwnd:
            return False
        try:
            if visible:
                self._user32.SetWindowPos(
                    hwnd,
                    wintypes.HWND(HWND_TOPMOST),
                    int(x),
                    int(y),
                    int(width),
                    int(height),
                    SWP_NOACTIVATE | SWP_SHOWWINDOW,
                )
                self._user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            else:
                self._user32.SetWindowPos(
                    hwnd,
                    wintypes.HWND(HWND_TOPMOST),
                    int(x),
                    int(y),
                    int(width),
                    int(height),
                    SWP_NOACTIVATE | SWP_HIDEWINDOW,
                )
                self._user32.ShowWindow(hwnd, SW_HIDE)
            return True
        except Exception:
            return False

    def hide_window(self, hwnd: int) -> bool:
        if not self._user32 or not hwnd:
            return False
        try:
            return bool(self._user32.ShowWindow(hwnd, SW_HIDE))
        except Exception:
            return False

    def get_foreground_window_info(self) -> tuple[str, str]:
        """Passively read foreground window title and class without touching any game process."""
        if not self._user32:
            return "", ""
        try:
            hwnd = self._user32.GetForegroundWindow()
            if not hwnd:
                return "", ""
            title_buf = ctypes.create_unicode_buffer(256)
            cls_buf = ctypes.create_unicode_buffer(128)
            self._user32.GetWindowTextW(hwnd, title_buf, 256)
            self._user32.GetClassNameW(hwnd, cls_buf, 128)
            return title_buf.value, cls_buf.value
        except Exception:
            return "", ""

    def is_valorant_focused(self) -> bool:
        title, cls_name = self.get_foreground_window_info()
        return is_valorant_window(title, cls_name)

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk_code: int) -> bool:
        if not self._user32:
            return False
        try:
            return bool(self._user32.RegisterHotKey(None, int(hotkey_id), int(modifiers), int(vk_code)))
        except Exception:
            return False

    def unregister_hotkey(self, hotkey_id: int) -> bool:
        if not self._user32:
            return False
        try:
            return bool(self._user32.UnregisterHotKey(None, int(hotkey_id)))
        except Exception:
            return False

    def init_thread_message_queue(self) -> None:
        if not self._user32:
            return
        msg = wintypes.MSG()
        self._user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

    def get_message(self) -> tuple[int, wintypes.MSG]:
        msg = wintypes.MSG()
        if not self._user32:
            return 0, msg
        ret = int(self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
        return ret, msg

    def post_thread_message(self, thread_id: int, message: int, wparam: int = 0, lparam: int = 0) -> bool:
        if not self._user32 or not thread_id:
            return False
        try:
            return bool(self._user32.PostThreadMessageW(int(thread_id), int(message), int(wparam), int(lparam)))
        except Exception:
            return False


class OverlayWindowApi:
    """Minimal pywebview JS bridge exposed exclusively to overlay.html."""

    def __init__(self, manager: OverlayManager) -> None:
        self._manager = manager

    def report_overlay_height(self, height: int) -> bool:
        return self._manager.report_content_height(height)

    def get_initial_snapshot(self) -> dict[str, Any]:
        return self._manager.build_snapshot()

    def begin_overlay_resize(self, direction: str) -> dict[str, Any]:
        return self._manager.begin_resize(direction)

    def update_overlay_resize(self, dx_css: float = 0.0, dy_css: float = 0.0) -> dict[str, Any]:
        return self._manager.update_resize(dx_css=dx_css, dy_css=dy_css)

    def end_overlay_resize(self) -> dict[str, Any]:
        return self._manager.end_resize()

    def set_overlay_compact_team(self, team: str) -> dict[str, Any]:
        return self._manager.set_compact_team(team, persist=True)


class OverlayManager:
    """Thread-safe controller for Asteria Tracker's external Vanguard-safe In-Game Overlay."""

    OVERLAY_WINDOW_TITLE = "Asteria Overlay"

    def __init__(
        self,
        *,
        enabled: bool = False,
        mode: str = "compact",
        hotkey: str = "alt+x",
        position: str = "top-right",
        opacity: int = 88,
        only_when_focused: bool = True,
        auto_show_in_match: bool = True,
        compact_width: int = DEFAULT_COMPACT_WIDTH,
        board_width: int = DEFAULT_BOARD_WIDTH,
        compact_team: str = DEFAULT_COMPACT_TEAM,
        team_hotkey: str = DEFAULT_TEAM_HOTKEY_ID,
        language: str = "es",
        accent_color: str = "#5B8CFF",
        live_poller: Callable[[], dict[str, Any] | None] | None = None,
        preview_provider: Callable[[], dict[str, Any]] | None = None,
        on_size_changed: Callable[[str, int], None] | None = None,
        on_compact_team_changed: Callable[[str], None] | None = None,
        win32_adapter: Win32OverlayAdapter | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._live_poller = live_poller
        self._preview_provider = preview_provider
        self._on_size_changed = on_size_changed
        self._on_compact_team_changed = on_compact_team_changed
        self._win32 = win32_adapter or Win32OverlayAdapter()
        self._clock = clock

        self._lock = threading.RLock()
        self._geom_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._monitor_wakeup = threading.Event()
        self._hotkey_ready = threading.Event()

        self._hotkey_thread: threading.Thread | None = None
        self._hotkey_tid: int = 0
        self._monitor_thread: threading.Thread | None = None

        self._enabled = bool(enabled)
        self._mode = mode if mode in ("compact", "board") else "compact"
        self._hotkey = normalize_hotkey(hotkey)
        self._team_hotkey = normalize_hotkey(team_hotkey, fallback=DEFAULT_TEAM_HOTKEY_ID)
        self._position = position if position in ("top-left", "top-right", "center") else "top-right"
        self._opacity = max(50, min(100, int(opacity)))
        self._only_when_focused = bool(only_when_focused)
        self._auto_show_in_match = bool(auto_show_in_match)
        self._compact_width = clamp_overlay_width("compact", compact_width)
        self._board_width = clamp_overlay_width("board", board_width)
        self._compact_team_default = normalize_compact_team(compact_team)
        self._compact_team = self._compact_team_default
        self._language = "en" if language == "en" else "es"
        self._accent_color = str(accent_color or "#5B8CFF").strip() or "#5B8CFF"

        self._preview_active = False
        self._recording_hotkey = False
        self._manual_override: bool | None = None
        self._valorant_focused = False
        self._hotkey_registered = False
        self._registered_hotkey_id = ""
        self._team_hotkey_registered = False
        self._registered_team_hotkey_id = ""
        self._visible = False
        self._last_live_data: dict[str, Any] | None = None
        self._last_live_state = ""
        self._last_live_push_at = 0.0

        self._window: Any = None
        self._hwnd: int = 0
        self._page_loaded = False
        self._use_colorkey = False
        self._content_height_by_mode: dict[str, int] = {
            "compact": int(round(DEFAULT_COMPACT_HEIGHT * compute_overlay_scale("compact", self._compact_width))),
            "board": int(round(DEFAULT_BOARD_HEIGHT * compute_overlay_scale("board", self._board_width))),
        }
        self._last_layout_sig: tuple[str, str, str, int, bool] | None = None
        self._last_pushed_sig = ""
        self._last_geometry: tuple[int, int, int, int, bool, bool] | None = None
        self._resize_session: dict[str, Any] | None = None
        self._resizing_active = False
        self._started = False

    def create_window_api(self) -> OverlayWindowApi:
        return OverlayWindowApi(self)

    def start(self) -> None:
        """Start the dedicated hotkey thread and passive focus-monitor thread (idempotent)."""
        with self._lock:
            if self._started and not self._stop_event.is_set():
                return
            self._stop_event.clear()
            self._started = True

            if self._win32.available and (self._hotkey_thread is None or not self._hotkey_thread.is_alive()):
                self._hotkey_ready.clear()
                self._hotkey_thread = threading.Thread(
                    target=self._hotkey_loop,
                    daemon=True,
                    name="AsteriaOverlayHotkey",
                )
                self._hotkey_thread.start()

            if self._monitor_thread is None or not self._monitor_thread.is_alive():
                self._monitor_thread = threading.Thread(
                    target=self._monitor_loop,
                    daemon=True,
                    name="AsteriaOverlayMonitor",
                )
                self._monitor_thread.start()

        self._monitor_wakeup.set()

    def attach_window(self, window: Any) -> None:
        """Attach the secondary pywebview overlay window and wire Win32 lifecycle hooks."""
        with self._lock:
            self._window = window
            self._hwnd = 0
            self._page_loaded = False
            self._last_pushed_sig = ""
            self._last_geometry = None

        events = getattr(window, "events", None)
        if events is not None:
            for ev_name, handler in (
                ("before_show", self._on_window_before_show),
                ("shown", self._on_window_shown),
                ("loaded", self._on_window_loaded),
            ):
                ev = getattr(events, ev_name, None)
                if ev is not None:
                    try:
                        ev += handler
                    except Exception:
                        pass

        # If window already has a native handle (e.g. in unit tests or late attach), initialize immediately
        if self._resolve_hwnd():
            self._prepare_native_form()
            self._apply_window_state(force_geometry=True)

    def _resolve_hwnd(self) -> int:
        with self._lock:
            if self._hwnd:
                return self._hwnd
            window = self._window

        if window is None:
            return 0

        hwnd = 0
        native = getattr(window, "native", None)
        if native is not None:
            handle_obj = getattr(native, "Handle", None)
            if handle_obj is not None:
                try:
                    hwnd = int(handle_obj.ToInt64())
                except Exception:
                    try:
                        hwnd = int(handle_obj.ToInt32())
                    except Exception:
                        try:
                            hwnd = int(handle_obj)
                        except Exception:
                            hwnd = 0

        if not hwnd:
            title = str(getattr(window, "title", "") or self.OVERLAY_WINDOW_TITLE)
            hwnd = self._win32.find_window_by_title(title)

        if hwnd:
            with self._lock:
                self._hwnd = hwnd
        return hwnd

    def _apply_styles_safe(self, hwnd: int, opacity: int, *, interactive: bool, use_colorkey: bool) -> bool:
        try:
            return bool(
                self._win32.apply_overlay_styles(
                    hwnd,
                    opacity,
                    interactive=interactive,
                    use_colorkey=use_colorkey,
                )
            )
        except TypeError:
            return bool(self._win32.apply_overlay_styles(hwnd, opacity, use_colorkey=use_colorkey))

    def _current_width_locked(self, mode: str | None = None) -> int:
        m = mode if mode in ("compact", "board") else self._mode
        return self._board_width if m == "board" else self._compact_width

    def _current_scale_locked(self, mode: str | None = None) -> float:
        m = mode if mode in ("compact", "board") else self._mode
        return compute_overlay_scale(m, self._current_width_locked(m))

    def _compute_is_interactive_locked(self) -> bool:
        """Allow edge/corner resizing ONLY outside Valorant focus (strictly click-through in-game)."""
        if self._valorant_focused:
            return False
        if self._preview_active:
            return True
        return bool(self._visible and not self._only_when_focused)

    def _prepare_native_form(self) -> None:
        """Apply Win32 overlay styles without calling WinForms APIs that recreate the HWND.

        IMPORTANT: Never mutate Form.ShowInTaskbar or Form.TransparencyKey after Handle
        creation because WinForms calls RecreateHandle(), which destroys the HWND while
        WebView2's EnsureCoreWebView2Async is binding to it (causing 0x80004004 E_ABORT).
        Win32 WS_EX_TOOLWINDOW (without WS_EX_APPWINDOW) already hides the overlay from
        both the taskbar and Alt+Tab safely without recreating the handle.
        """
        with self._lock:
            opacity = self._opacity
            visible_now = self._visible
            interactive = self._compute_is_interactive_locked()
            self._use_colorkey = False

        hwnd = self._resolve_hwnd()
        if hwnd:
            self._apply_styles_safe(
                hwnd,
                opacity if visible_now else 0,
                interactive=interactive and visible_now,
                use_colorkey=False,
            )
            if not visible_now:
                self._win32.hide_window(hwnd)

    def _set_native_visible(self, visible: bool) -> None:
        """Synchronize WinForms Form.Visible on the UI thread without calling Activate().

        Updating Form.Visible ensures CoreWebView2Controller.IsVisible turns True when the
        overlay is revealed (so WebView2 paints) and False when hidden (0% GPU cost), while
        WS_EX_NOACTIVATE prevents any focus steal from Valorant.
        """
        with self._lock:
            window = self._window
        native = getattr(window, "native", None) if window is not None else None
        if native is None:
            return

        def _apply() -> None:
            try:
                if bool(getattr(native, "Visible", None)) != bool(visible):
                    native.Visible = bool(visible)
            except Exception:
                pass

        try:
            if getattr(native, "InvokeRequired", False):
                from System import Func, Type  # type: ignore[import-not-found]
                native.Invoke(Func[Type](_apply))
            else:
                _apply()
        except Exception:
            pass

    def _on_window_before_show(self) -> None:
        self._prepare_native_form()

    def _on_window_shown(self) -> None:
        hwnd = self._resolve_hwnd()
        with self._lock:
            should_show = self._visible
            opacity = self._opacity
            interactive = self._compute_is_interactive_locked()
        if hwnd:
            self._apply_styles_safe(
                hwnd,
                opacity if should_show else 0,
                interactive=interactive and should_show,
                use_colorkey=False,
            )
            if not should_show:
                self._win32.hide_window(hwnd)

    def _on_window_loaded(self) -> None:
        with self._lock:
            self._page_loaded = True
            self._last_pushed_sig = ""
        self._prepare_native_form()
        self._apply_window_state(force_geometry=True, force_push=True)

    def configure(
        self,
        *,
        enabled: bool | None = None,
        mode: str | None = None,
        hotkey: str | None = None,
        team_hotkey: str | None = None,
        position: str | None = None,
        opacity: int | None = None,
        only_when_focused: bool | None = None,
        auto_show_in_match: bool | None = None,
        compact_width: int | None = None,
        board_width: int | None = None,
        compact_team: str | None = None,
        language: str | None = None,
        accent_color: str | None = None,
    ) -> dict[str, Any]:
        """Update overlay settings immediately and reflect changes live without blocking UI."""
        rebind_hotkey = False
        opacity_changed = False
        geometry_changed = False

        with self._lock:
            if enabled is not None:
                next_enabled = bool(enabled)
                if next_enabled != self._enabled:
                    self._enabled = next_enabled
                    rebind_hotkey = True
                    if not next_enabled:
                        self._manual_override = None
            if mode is not None and mode in ("compact", "board") and mode != self._mode:
                self._mode = mode
                self._last_layout_sig = None
                rebind_hotkey = True
                geometry_changed = True
            if hotkey is not None:
                parsed_hk = parse_hotkey(hotkey)
                if parsed_hk is not None and (parsed_hk[0] != self._hotkey or self._recording_hotkey):
                    self._hotkey = parsed_hk[0]
                    self._recording_hotkey = False
                    rebind_hotkey = True
            if team_hotkey is not None:
                parsed_thk = parse_hotkey(team_hotkey)
                if parsed_thk is not None and (parsed_thk[0] != self._team_hotkey or self._recording_hotkey):
                    self._team_hotkey = parsed_thk[0]
                    self._recording_hotkey = False
                    rebind_hotkey = True
            if position is not None and position in ("top-left", "top-right", "center") and position != self._position:
                self._position = position
                geometry_changed = True
            if opacity is not None:
                clamped_op = max(50, min(100, int(opacity)))
                if clamped_op != self._opacity:
                    self._opacity = clamped_op
                    opacity_changed = True
            if only_when_focused is not None:
                next_only = bool(only_when_focused)
                if next_only != self._only_when_focused:
                    self._only_when_focused = next_only
                    geometry_changed = True
            if auto_show_in_match is not None:
                self._auto_show_in_match = bool(auto_show_in_match)
            if compact_team is not None:
                norm_ct = normalize_compact_team(compact_team)
                if norm_ct != self._compact_team_default or norm_ct != self._compact_team:
                    self._compact_team_default = norm_ct
                    self._compact_team = norm_ct
                    self._last_layout_sig = None
                    self._content_height_by_mode["compact"] = estimate_overlay_content_height(
                        "compact",
                        self._last_live_data,
                        scale=compute_overlay_scale("compact", self._compact_width),
                        compact_team=norm_ct,
                    )
                    geometry_changed = True
            if compact_width is not None:
                cw = clamp_overlay_width("compact", compact_width)
                if cw != self._compact_width:
                    self._compact_width = cw
                    self._last_layout_sig = None
                    self._content_height_by_mode["compact"] = estimate_overlay_content_height(
                        "compact",
                        self._last_live_data,
                        scale=compute_overlay_scale("compact", cw),
                        compact_team=self._compact_team,
                    )
                    geometry_changed = True
            if board_width is not None:
                bw = clamp_overlay_width("board", board_width)
                if bw != self._board_width:
                    self._board_width = bw
                    self._last_layout_sig = None
                    self._content_height_by_mode["board"] = estimate_overlay_content_height(
                        "board",
                        self._last_live_data,
                        scale=compute_overlay_scale("board", bw),
                    )
                    geometry_changed = True
            if language is not None:
                self._language = "en" if language == "en" else "es"
            if accent_color is not None:
                clean_acc = str(accent_color).strip()
                if clean_acc.startswith("#") and len(clean_acc) in (4, 7):
                    self._accent_color = clean_acc

            should_start = (self._enabled or self._preview_active) and not self._started
            hwnd = self._hwnd
            cur_opacity = self._opacity
            use_colorkey = self._use_colorkey

        if should_start:
            self.start()

        if rebind_hotkey:
            self._signal_hotkey_rebind()

        if opacity_changed and hwnd:
            self._win32.set_opacity(hwnd, cur_opacity, use_colorkey=use_colorkey)

        self._apply_window_state(force_geometry=geometry_changed)
        self._monitor_wakeup.set()
        return self.get_status()

    def set_hotkey_recording(self, recording: bool) -> dict[str, Any]:
        """Temporarily suspend RegisterHotKey while the user records a new shortcut in Settings."""
        changed = False
        with self._lock:
            next_val = bool(recording)
            if next_val != self._recording_hotkey:
                self._recording_hotkey = next_val
                changed = True
        if changed:
            self._signal_hotkey_rebind()
        return self.get_status()

    def set_preview(self, active: bool) -> dict[str, Any]:
        """Toggle real-time Overlay Preview mode using Preview Mode / demo match data."""
        with self._lock:
            self._preview_active = bool(active)
            self._last_layout_sig = None
            if not self._preview_active:
                self._resizing_active = False
                self._resize_session = None
                self._compact_team = self._compact_team_default
            should_start = self._preview_active and not self._started
        if should_start:
            self.start()
        self._signal_hotkey_rebind()
        self._apply_window_state(force_geometry=True, force_push=True)
        self._monitor_wakeup.set()
        return self.get_status()

    def set_compact_team(self, team: str, *, persist: bool = True) -> dict[str, Any]:
        """Set Compact HUD roster view ('enemy', 'ally', or 'both'), optionally persisting default."""
        norm_team = normalize_compact_team(team)
        cb: Callable[[str], None] | None = None
        with self._lock:
            self._compact_team = norm_team
            if persist:
                self._compact_team_default = norm_team
                cb = self._on_compact_team_changed
            self._last_layout_sig = None
            self._content_height_by_mode["compact"] = estimate_overlay_content_height(
                "compact",
                self._last_live_data,
                scale=self._current_scale_locked("compact"),
                compact_team=norm_team,
            )
        if cb is not None:
            try:
                cb(norm_team)
            except Exception:
                pass
        self._apply_window_state(force_geometry=True, force_push=True)
        return self.get_status()

    def cycle_compact_team(self) -> str:
        """Cycle Compact HUD team display mid-match or during Preview Mode."""
        with self._lock:
            if self._mode != "compact" or (not self._enabled and not self._preview_active):
                return self._compact_team
            if self._compact_team_default == "both":
                cycle_map = {"both": "ally", "ally": "enemy", "enemy": "both"}
                next_team = cycle_map.get(self._compact_team, "ally")
            else:
                if self._compact_team == "enemy":
                    next_team = "ally"
                elif self._compact_team == "ally":
                    next_team = "enemy"
                else:
                    next_team = "ally"
            self._compact_team = next_team
            self._last_layout_sig = None
            self._content_height_by_mode["compact"] = estimate_overlay_content_height(
                "compact",
                self._last_live_data,
                scale=self._current_scale_locked("compact"),
                compact_team=next_team,
            )
        self._apply_window_state(force_geometry=True, force_push=True)
        return next_team

    def toggle_preview(self) -> dict[str, Any]:
        with self._lock:
            next_val = not self._preview_active
        return self.set_preview(next_val)

    def toggle_hotkey(self) -> bool:
        """Handle global hotkey press: toggle preview off or toggle in-game overlay visibility."""
        with self._lock:
            if self._preview_active:
                self._preview_active = False
                self._resizing_active = False
                self._resize_session = None
                self._compact_team = self._compact_team_default
                self._last_layout_sig = None
                should_rebind = True
                self._visible = self._compute_should_show_locked()
            elif not self._enabled:
                return False
            else:
                currently_visible = self._compute_should_show_locked()
                self._manual_override = not currently_visible
                should_rebind = False

        if should_rebind:
            self._signal_hotkey_rebind()
        self._apply_window_state(force_geometry=True, force_push=True)
        self._monitor_wakeup.set()
        return self._visible

    def report_content_height(self, height: int) -> bool:
        """Update cached logical height for the active overlay mode and resize without stealing focus."""
        try:
            h_val = int(round(float(height)))
        except (TypeError, ValueError):
            return False
        if h_val < 110 or h_val > 960:
            return False

        with self._lock:
            if self._resizing_active:
                return False
            mode = self._mode
            prev = self._content_height_by_mode.get(mode, DEFAULT_COMPACT_HEIGHT)
            prev_geom = self._last_geometry
            hwnd = self._hwnd
            self._content_height_by_mode[mode] = h_val

        # Never skip if the actual applied window height differs from the reported content height
        dpi_scale = self._win32.get_dpi_scale(hwnd) if hwnd else 1.0
        expected_phys_h = int(round(h_val * dpi_scale))
        applied_phys_h = prev_geom[3] if prev_geom is not None else 0
        if abs(h_val - prev) < 2 and abs(expected_phys_h - applied_phys_h) < 3:
            return False

        self._apply_window_state(force_geometry=True, push_js=False)
        return True

    def begin_resize(self, direction: str) -> dict[str, Any]:
        """Start an interactive corner/edge drag resize while overlay is unlocked outside Valorant."""
        norm_dir = normalize_resize_direction(direction)
        if not norm_dir:
            return {"ok": False}

        with self._lock:
            if not self._compute_is_interactive_locked():
                return {"ok": False}
            mode = self._mode
            cur_w = self._current_width_locked(mode)
            cur_scale = compute_overlay_scale(mode, cur_w)
            cached_h = self._content_height_by_mode.get(
                mode,
                DEFAULT_BOARD_HEIGHT if mode == "board" else DEFAULT_COMPACT_HEIGHT,
            )
            last_geom = self._last_geometry

        hwnd = self._resolve_hwnd()
        if not hwnd:
            return {"ok": False}

        dpi = self._win32.get_dpi_scale(hwnd)
        rect = None
        if hasattr(self._win32, "get_window_rect"):
            rect = self._win32.get_window_rect(hwnd)
        if rect is None and last_geom is not None:
            rect = (last_geom[0], last_geom[1], last_geom[2], last_geom[3])
        if rect is None:
            screen_w, screen_h = self._win32.get_screen_size()
            rect = compute_overlay_geometry(
                mode,
                self._position,
                screen_w,
                screen_h,
                dpi_scale=dpi,
                content_height=cached_h,
                custom_width=cur_w,
            )

        cursor = self._win32.get_cursor_pos() if hasattr(self._win32, "get_cursor_pos") else None
        screen_w, screen_h = self._win32.get_screen_size()
        current_logical_h = max(120.0, rect[3] / max(1.0, dpi))
        base_unscaled_h = max(120, int(round(current_logical_h / max(MIN_OVERLAY_SCALE, cur_scale))))

        with self._lock:
            self._resizing_active = True
            self._resize_session = {
                "hwnd": hwnd,
                "mode": mode,
                "direction": norm_dir,
                "start_rect": rect,
                "start_cursor": cursor,
                "dpi_scale": dpi,
                "base_unscaled_h": base_unscaled_h,
                "screen_w": screen_w,
                "screen_h": screen_h,
            }
        return {
            "ok": True,
            "direction": norm_dir,
            "mode": mode,
            "width": cur_w,
            "scale": cur_scale,
        }

    def update_resize(self, dx_css: float = 0.0, dy_css: float = 0.0) -> dict[str, Any]:
        """Apply one frame of proportional corner/edge overlay resizing."""
        with self._lock:
            sess = dict(self._resize_session) if self._resize_session else None
            if not sess or not self._resizing_active or self._valorant_focused:
                return {"ok": False}

        dpi = float(sess["dpi_scale"])
        cur_cursor = (
            self._win32.get_cursor_pos()
            if (sess.get("start_cursor") is not None and hasattr(self._win32, "get_cursor_pos"))
            else None
        )
        if cur_cursor is not None and sess.get("start_cursor") is not None:
            dx = cur_cursor[0] - sess["start_cursor"][0]
            dy = cur_cursor[1] - sess["start_cursor"][1]
        else:
            dx = int(round(float(dx_css or 0.0) * dpi))
            dy = int(round(float(dy_css or 0.0) * dpi))

        mode = str(sess["mode"])
        is_board = mode == "board"
        nx, ny, phys_w, phys_h, logical_w, scale = compute_proportional_overlay_rect(
            sess["start_rect"],
            sess["direction"],
            dx,
            dy,
            default_w=DEFAULT_BOARD_WIDTH if is_board else DEFAULT_COMPACT_WIDTH,
            min_w=MIN_BOARD_WIDTH if is_board else MIN_COMPACT_WIDTH,
            max_w=MAX_BOARD_WIDTH if is_board else MAX_COMPACT_WIDTH,
            base_unscaled_h=int(sess["base_unscaled_h"]),
            dpi_scale=dpi,
            min_scale=MIN_OVERLAY_SCALE,
            max_scale=MAX_OVERLAY_SCALE,
            screen_w=int(sess["screen_w"]),
            screen_h=int(sess["screen_h"]),
        )

        hwnd = int(sess["hwnd"])
        logical_h = max(120, int(round(phys_h / max(1.0, dpi))))
        with self._geom_lock:
            if hasattr(self._win32, "set_bounds_topmost"):
                self._win32.set_bounds_topmost(hwnd, nx, ny, phys_w, phys_h)
            else:
                self._win32.set_geometry_and_visibility(hwnd, nx, ny, phys_w, phys_h, visible=True)
            with self._lock:
                if is_board:
                    self._board_width = logical_w
                else:
                    self._compact_width = logical_w
                self._content_height_by_mode[mode] = logical_h
                self._last_geometry = (nx, ny, phys_w, phys_h, True, True)

        return {"ok": True, "mode": mode, "width": logical_w, "height": logical_h, "scale": scale}

    def end_resize(self) -> dict[str, Any]:
        """Finish interactive overlay resize, persist chosen width, and align smoothly."""
        with self._lock:
            sess = self._resize_session
            self._resize_session = None
            self._resizing_active = False
            mode = str((sess or {}).get("mode") or self._mode)
            width = self._current_width_locked(mode)
            scale = compute_overlay_scale(mode, width)
            cb = self._on_size_changed
            self._last_pushed_sig = ""

        if sess is not None and cb is not None:
            try:
                cb(mode, width)
            except Exception:
                pass

        self._apply_window_state(force_geometry=True, push_js=True)
        return {"ok": True, "mode": mode, "width": width, "scale": scale}

    def reset_size(self, mode: str | None = None) -> dict[str, Any]:
        """Reset custom overlay width back to default for the given mode (or active mode)."""
        with self._lock:
            target_mode = mode if mode in ("compact", "board") else self._mode
            default_w = DEFAULT_BOARD_WIDTH if target_mode == "board" else DEFAULT_COMPACT_WIDTH
            if target_mode == "board":
                self._board_width = default_w
            else:
                self._compact_width = default_w
            self._last_layout_sig = None
            self._content_height_by_mode[target_mode] = estimate_overlay_content_height(
                target_mode,
                self._last_live_data,
                scale=1.0,
            )
            cb = self._on_size_changed

        if cb is not None:
            try:
                cb(target_mode, default_w)
            except Exception:
                pass
        self._apply_window_state(force_geometry=True, force_push=True)
        return self.get_status()

    def update_from_live(self, live_data: dict[str, Any] | None) -> None:
        """Ingest latest Riot live snapshot without duplicating API requests."""
        now = self._clock()
        clean_live = dict(live_data) if isinstance(live_data, dict) else None
        next_state = str((clean_live or {}).get("state") or "OFFLINE").upper()
        if clean_live and str(clean_live.get("source") or "") != "riot_local":
            # Keep demo snapshots out of real live match state (preview uses preview_provider)
            clean_live = None
            next_state = "OFFLINE"

        geometry_dirty = False
        rebind_team_hotkey = False
        with self._lock:
            prev_state = self._last_live_state
            self._last_live_data = clean_live
            self._last_live_state = next_state
            self._last_live_push_at = now

            if prev_state != next_state:
                geometry_dirty = True
                if next_state == "INGAME":
                    self._compact_team = self._compact_team_default
                if (prev_state == "INGAME") != (next_state == "INGAME"):
                    rebind_team_hotkey = True
                if self._auto_show_in_match:
                    was_active = prev_state in ("INGAME", "PREGAME")
                    is_active = next_state in ("INGAME", "PREGAME")
                    if is_active and not was_active:
                        # Entered Agent Select / In Match -> auto-show cleanly
                        self._manual_override = None
                    elif not is_active and was_active:
                        # Returned to Menus / Closed -> auto-hide cleanly
                        self._manual_override = None

            # Update estimated height immediately if layout/state/roster count changed (Lobby -> Match fix!)
            if not self._preview_active:
                next_sig = compute_overlay_layout_signature(
                    self._mode,
                    clean_live,
                    preview=False,
                    compact_team=self._compact_team,
                )
                if next_sig != self._last_layout_sig:
                    self._last_layout_sig = next_sig
                    self._content_height_by_mode[self._mode] = estimate_overlay_content_height(
                        self._mode,
                        clean_live,
                        scale=self._current_scale_locked(),
                        compact_team=self._compact_team,
                    )
                    geometry_dirty = True

            should_sync = self._enabled or self._preview_active
            should_rebind_now = rebind_team_hotkey and (
                self._enabled or self._preview_active or self._team_hotkey_registered
            )

        if should_rebind_now:
            self._signal_hotkey_rebind()
        if should_sync:
            self._apply_window_state(force_geometry=geometry_dirty)
            self._monitor_wakeup.set()

    def _compute_should_show_locked(self) -> bool:
        if self._preview_active:
            return True
        if not self._enabled:
            return False
        if self._only_when_focused and not self._valorant_focused:
            return False

        in_active_match = self._last_live_state in ("INGAME", "PREGAME")
        if self._auto_show_in_match:
            if in_active_match:
                return self._manual_override is not False
            return self._manual_override is True

        return self._manual_override is True

    def build_snapshot(self) -> dict[str, Any]:
        """Build the lightweight JSON payload rendered by overlay.html."""
        with self._lock:
            mode = self._mode
            position = self._position
            opacity = self._opacity
            hotkey = self._hotkey
            team_hotkey = self._team_hotkey
            compact_team = self._compact_team
            language = self._language
            accent = self._accent_color
            preview_active = self._preview_active
            interactive = self._compute_is_interactive_locked()
            width = self._current_width_locked(mode)
            scale = compute_overlay_scale(mode, width)
            live = dict(self._last_live_data) if isinstance(self._last_live_data, dict) else None

        is_preview_data = False
        active_live = live
        if preview_active:
            if not active_live or str(active_live.get("state") or "").upper() not in ("INGAME", "PREGAME"):
                if self._preview_provider is not None:
                    try:
                        active_live = self._preview_provider()
                        is_preview_data = True
                    except Exception:
                        pass

        # Ensure estimated height always tracks the active rendered payload (including Preview/Lobby->Match)
        with self._lock:
            if not self._resizing_active:
                sig = compute_overlay_layout_signature(
                    mode,
                    active_live,
                    preview=preview_active,
                    compact_team=compact_team,
                )
                if sig != self._last_layout_sig:
                    self._last_layout_sig = sig
                    self._content_height_by_mode[mode] = estimate_overlay_content_height(
                        mode,
                        active_live,
                        scale=scale,
                        compact_team=compact_team,
                    )

        return {
            "mode": mode,
            "compact_team": compact_team,
            "position": position,
            "opacity": opacity,
            "hotkey": hotkey,
            "hotkey_label": format_hotkey_label(hotkey),
            "team_hotkey": team_hotkey,
            "team_hotkey_label": format_hotkey_label(team_hotkey),
            "language": language,
            "accent_color": accent,
            "preview": preview_active,
            "preview_data": is_preview_data,
            "interactive": interactive,
            "width": width,
            "scale": scale,
            "live": active_live,
        }

    def _apply_window_state(
        self,
        *,
        force_geometry: bool = False,
        force_push: bool = False,
        push_js: bool = True,
    ) -> None:
        with self._lock:
            should_show_initial = self._compute_should_show_locked()
            self._visible = should_show_initial
            window = self._window
            page_loaded = self._page_loaded

        # 1. Push JSON snapshot to overlay.html ONLY when content actually changed (zero FPS jitter)
        if push_js and window is not None and page_loaded and (should_show_initial or force_push):
            snapshot = self.build_snapshot()
            serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            should_eval = False
            with self._lock:
                if force_push or serialized != self._last_pushed_sig:
                    self._last_pushed_sig = serialized
                    should_eval = True
            if should_eval:
                try:
                    window.evaluate_js(
                        f"window.__asteriaOverlayPush && window.__asteriaOverlayPush({serialized});"
                    )
                except Exception:
                    pass

        hwnd = self._resolve_hwnd()
        if not hwnd:
            return

        # 2. Read FRESH geometry & style state AFTER evaluate_js inside _geom_lock (fixes Lobby->Match race!)
        with self._geom_lock:
            with self._lock:
                should_show = self._compute_should_show_locked()
                self._visible = should_show
                if self._valorant_focused and self._resizing_active:
                    # Strictly cancel any drag resize the instant Valorant regains focus
                    self._resizing_active = False
                    self._resize_session = None
                if self._resizing_active and should_show:
                    return
                interactive = self._compute_is_interactive_locked()
                mode = self._mode
                position = self._position
                opacity = self._opacity
                custom_width = self._current_width_locked(mode)
                content_h = self._content_height_by_mode.get(
                    mode,
                    DEFAULT_BOARD_HEIGHT if mode == "board" else DEFAULT_COMPACT_HEIGHT,
                )
                use_colorkey = self._use_colorkey
                prev_geom = self._last_geometry

            screen_w, screen_h = self._win32.get_screen_size()
            dpi_scale = self._win32.get_dpi_scale(hwnd)
            x, y, phys_w, phys_h = compute_overlay_geometry(
                mode,
                position,
                screen_w,
                screen_h,
                dpi_scale=dpi_scale,
                content_height=content_h,
                custom_width=custom_width,
            )
            next_geom = (x, y, phys_w, phys_h, should_show, interactive)
            was_visible = prev_geom[4] if prev_geom is not None else False
            if force_geometry or next_geom != prev_geom:
                if should_show:
                    # Ensure Win32 styles (including click-through state) are applied BEFORE waking WinForms Visible=True
                    self._apply_styles_safe(hwnd, opacity, interactive=interactive, use_colorkey=use_colorkey)
                    if not was_visible:
                        self._set_native_visible(True)
                        # Re-assert styles in case WinForms touched ex-style or alpha on visibility transition
                        self._apply_styles_safe(hwnd, opacity, interactive=interactive, use_colorkey=use_colorkey)
                    self._win32.set_geometry_and_visibility(
                        hwnd,
                        x,
                        y,
                        phys_w,
                        phys_h,
                        visible=True,
                    )
                else:
                    self._win32.set_geometry_and_visibility(
                        hwnd,
                        x,
                        y,
                        phys_w,
                        phys_h,
                        visible=False,
                    )
                    if was_visible:
                        self._set_native_visible(False)
                with self._lock:
                    self._last_geometry = next_geom

    def _signal_hotkey_rebind(self) -> None:
        if not self._win32.available:
            return
        with self._lock:
            tid = self._hotkey_tid
        if not tid and self._hotkey_thread is not None and self._hotkey_thread.is_alive():
            self._hotkey_ready.wait(timeout=1.0)
            with self._lock:
                tid = self._hotkey_tid
        if tid:
            self._win32.post_thread_message(tid, WM_APP_REBIND, 0, 0)

    def _sync_hotkey_registration_on_thread(self) -> None:
        with self._lock:
            want_registered = (
                (self._enabled or self._preview_active)
                and not self._recording_hotkey
                and not self._stop_event.is_set()
            )
            target_hk = self._hotkey
            currently_registered = self._hotkey_registered
            current_hk = self._registered_hotkey_id

            want_team_registered = (
                (self._preview_active or (self._enabled and self._last_live_state == "INGAME"))
                and self._mode == "compact"
                and not self._recording_hotkey
                and not self._stop_event.is_set()
                and bool(self._team_hotkey)
                and self._team_hotkey != self._hotkey
            )
            target_team_hk = self._team_hotkey
            currently_team_registered = self._team_hotkey_registered
            current_team_hk = self._registered_team_hotkey_id

        if not want_registered:
            if currently_registered:
                self._win32.unregister_hotkey(HOTKEY_ID)
            with self._lock:
                self._hotkey_registered = False
                self._registered_hotkey_id = ""
        elif not (currently_registered and current_hk == target_hk):
            if currently_registered:
                self._win32.unregister_hotkey(HOTKEY_ID)
            mods, vk, _ = get_hotkey_spec(target_hk)
            ok = self._win32.register_hotkey(HOTKEY_ID, mods, vk)
            with self._lock:
                self._hotkey_registered = ok
                self._registered_hotkey_id = target_hk if ok else ""

        if not want_team_registered:
            if currently_team_registered:
                self._win32.unregister_hotkey(HOTKEY_TEAM_ID)
            with self._lock:
                self._team_hotkey_registered = False
                self._registered_team_hotkey_id = ""
        elif not (currently_team_registered and current_team_hk == target_team_hk):
            if currently_team_registered:
                self._win32.unregister_hotkey(HOTKEY_TEAM_ID)
            mods, vk, _ = get_hotkey_spec(target_team_hk)
            ok_team = self._win32.register_hotkey(HOTKEY_TEAM_ID, mods, vk)
            with self._lock:
                self._team_hotkey_registered = ok_team
                self._registered_team_hotkey_id = target_team_hk if ok_team else ""

    def _hotkey_loop(self) -> None:
        """Dedicated daemon thread owning RegisterHotKey and GetMessageW (no keyboard hooks)."""
        self._win32.init_thread_message_queue()
        tid = self._win32.get_current_thread_id()
        with self._lock:
            self._hotkey_tid = tid
        self._hotkey_ready.set()

        try:
            self._sync_hotkey_registration_on_thread()
            while not self._stop_event.is_set():
                ret, msg = self._win32.get_message()
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY and int(msg.wParam) == HOTKEY_ID:
                    self.toggle_hotkey()
                elif msg.message == WM_HOTKEY and int(msg.wParam) == HOTKEY_TEAM_ID:
                    self.cycle_compact_team()
                elif msg.message == WM_APP_REBIND:
                    self._sync_hotkey_registration_on_thread()
        finally:
            if self._hotkey_registered:
                self._win32.unregister_hotkey(HOTKEY_ID)
            if self._team_hotkey_registered:
                self._win32.unregister_hotkey(HOTKEY_TEAM_ID)
            with self._lock:
                self._hotkey_registered = False
                self._registered_hotkey_id = ""
                self._team_hotkey_registered = False
                self._registered_team_hotkey_id = ""
                self._hotkey_tid = 0

    def _monitor_step_once(self) -> float:
        """Check passive Valorant window focus and optionally pull cached live state."""
        with self._lock:
            enabled = self._enabled
            preview = self._preview_active
            only_focused = self._only_when_focused
            prev_focused = self._valorant_focused
            last_push = self._last_live_push_at

        if not enabled and not preview:
            if prev_focused:
                with self._lock:
                    self._valorant_focused = False
            self._apply_window_state(push_js=False)
            return 10.0

        focused = self._win32.is_valorant_focused() if self._win32.available else False
        focus_changed = focused != prev_focused
        if focus_changed:
            with self._lock:
                self._valorant_focused = focused

        # Background live sync ONLY when overlay is enabled, Valorant is relevant, and main UI hasn't pushed recently
        now = self._clock()
        if (
            enabled
            and self._live_poller is not None
            and (focused or not only_focused)
            and (now - last_push) >= LIVE_FALLBACK_POLL_INTERVAL_SECONDS
        ):
            try:
                polled = self._live_poller()
                self.update_from_live(polled)
            except Exception:
                pass
        elif focus_changed:
            self._apply_window_state()

        return MONITOR_POLL_INTERVAL_SECONDS

    def _monitor_loop(self) -> None:
        while not self._stop_event.is_set():
            self._monitor_wakeup.clear()
            wait_sec = self._monitor_step_once()
            if self._stop_event.is_set():
                break
            self._monitor_wakeup.wait(timeout=max(0.15, wait_sec))

    def get_status(self) -> dict[str, Any]:
        """Return thread-safe Overlay status for Settings UI pill, dock indicator, and diagnostics."""
        with self._lock:
            if self._preview_active:
                status = "preview"
            elif not self._enabled:
                status = "disabled"
            elif self._visible:
                status = "active"
            else:
                status = "ready"
            return {
                "status": status,
                "enabled": self._enabled,
                "visible": self._visible,
                "preview": self._preview_active,
                "interactive": self._compute_is_interactive_locked(),
                "mode": self._mode,
                "compact_team": self._compact_team,
                "compact_team_default": self._compact_team_default,
                "hotkey": self._hotkey,
                "hotkey_label": format_hotkey_label(self._hotkey),
                "hotkey_registered": self._hotkey_registered,
                "team_hotkey": self._team_hotkey,
                "team_hotkey_label": format_hotkey_label(self._team_hotkey),
                "team_hotkey_registered": self._team_hotkey_registered,
                "recording_hotkey": self._recording_hotkey,
                "position": self._position,
                "opacity": self._opacity,
                "compact_width": self._compact_width,
                "board_width": self._board_width,
                "width": self._current_width_locked(),
                "scale": self._current_scale_locked(),
                "only_when_focused": self._only_when_focused,
                "auto_show_in_match": self._auto_show_in_match,
                "valorant_focused": self._valorant_focused,
                "window_attached": self._window is not None,
            }

    def shutdown(self, timeout: float = 2.0) -> None:
        """Unregister global hotkey, stop background threads, and cleanly destroy overlay window."""
        with self._lock:
            self._stop_event.set()
            self._preview_active = False
            self._visible = False
            tid = self._hotkey_tid
            hk_thread = self._hotkey_thread
            mon_thread = self._monitor_thread
            window = self._window
            hwnd = self._hwnd
            self._window = None
            self._hwnd = 0
            self._started = False

        self._monitor_wakeup.set()
        if tid:
            self._win32.post_thread_message(tid, WM_QUIT, 0, 0)

        if hk_thread is not None and hk_thread.is_alive() and hk_thread is not threading.current_thread():
            hk_thread.join(timeout=timeout)
        if mon_thread is not None and mon_thread.is_alive() and mon_thread is not threading.current_thread():
            mon_thread.join(timeout=timeout)

        if hwnd:
            self._win32.hide_window(hwnd)
        if window is not None:
            try:
                window.destroy()
            except Exception:
                pass
