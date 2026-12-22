"""Native Windows background execution, System Tray icon, startup registry, and single-instance guard.

Architecture & safety guarantees:
- Pure Python + Win32 ctypes (`user32`, `shell32`, `kernel32`) and stdlib `winreg` — zero extra packages.
- Dedicated daemon thread (`AsteriaTrayLoop`) owns its hidden Win32 message window, `Shell_NotifyIconW`
  lifecycle, `TaskbarCreated` Explorer-restart recovery, and `TrackPopupMenuEx` context menu.
- Zero cross-thread WinForms UI deadlocks: menu callbacks dispatch cleanly onto lightweight daemon threads.
- Never hides the main window unless the tray icon is confirmed active, preventing orphaned invisible windows.
- Handles `WM_QUERYENDSESSION` / `WM_ENDSESSION` so Asteria never blocks Windows shutdown or logout.
- Win32 Named Mutex + `WM_APP_SHOW_MAIN` single-instance guard reopens the running background window if
  the user launches Asteria Tracker a second time.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import threading
from typing import Any, Callable

from . import APP_NAME, __version__
from .tray_menu import Win32CustomTrayMenu
from .window_resize import _POINT

if sys.platform == "win32":
    import winreg
else:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]


# Single-instance & Win32 message window identifiers
SINGLE_INSTANCE_MUTEX_NAME = "Local\\AsteriaTracker.SingleInstance.v1"
TRAY_WINDOW_CLASS = "AsteriaTrackerTrayHost"
TRAY_WINDOW_TITLE = "AsteriaTrackerTrayHostWindow"
TRAY_ICON_UID = 0xA572
STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_REG_VALUE_NAME = "AsteriaTracker"

# Win32 error codes
ERROR_ALREADY_EXISTS = 183
ERROR_CLASS_ALREADY_EXISTS = 1410

# Win32 messages
WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

WM_APP_TRAY_CALLBACK = 0x8001
WM_APP_SHOW_MAIN = 0x8002
WM_APP_SYNC_TRAY = 0x8003
WM_APP_BALLOON = 0x8004

# Shell_NotifyIcon constants
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010

NIIF_INFO = 0x00000001
NIIF_USER = 0x00000004
NIIF_NOSOUND = 0x00000010

# Icon loading constants
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512

# Popup menu constants
MF_STRING = 0x00000000
MF_CHECKED = 0x00000008
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

# ShowWindow constants
SW_SHOW = 5
SW_RESTORE = 9

# Context menu command IDs
MENU_ID_OPEN = 1001
MENU_ID_HIDE = 1002
MENU_ID_TOGGLE_OVERLAY = 1003
MENU_ID_TOGGLE_DISCORD = 1004
MENU_ID_QUIT = 1099

# 64-bit safe LRESULT & WNDPROC
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _TIMEOUT_OR_VERSION(ctypes.Union):
    _fields_ = [
        ("uTimeout", ctypes.c_uint),
        ("uVersion", ctypes.c_uint),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", ctypes.c_uint),
        ("uFlags", ctypes.c_uint),
        ("uCallbackMessage", ctypes.c_uint),
        ("hIcon", wintypes.HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("u", _TIMEOUT_OR_VERSION),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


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


def _clip_text(text: str, max_len: int) -> str:
    clean = str(text or "").strip()
    if len(clean) <= max_len:
        return clean
    if max_len <= 1:
        return clean[:max_len]
    return clean[: max_len - 1].rstrip() + "…"


def build_startup_command(
    *,
    start_minimized: bool = False,
    is_frozen: bool | None = None,
    executable: Path | str | None = None,
    entry_script: Path | str | None = None,
) -> str:
    """Build the Windows HKCU Run command string for frozen .exe or source checkout."""
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    exe = Path(executable or sys.executable).resolve()
    bg_flag = " --background" if start_minimized else ""

    if frozen:
        return f'"{exe}"{bg_flag}'

    pyw = exe.with_name("pythonw.exe")
    launcher = pyw if pyw.is_file() else exe
    if entry_script is not None:
        script = Path(entry_script).resolve()
    else:
        script = (Path(__file__).resolve().parent.parent / "main.py").resolve()
    return f'"{launcher}" "{script}"{bg_flag}'


def format_tray_tooltip(
    live_data: dict[str, Any] | None = None,
    *,
    language: str = "es",
    hidden: bool = False,
) -> str:
    """Build a crisp, localized Windows tray icon tooltip (<= 120 chars)."""
    is_en = str(language or "es").strip().lower() == "en"
    if isinstance(live_data, dict) and str(live_data.get("source") or "") == "riot_local":
        state = str(live_data.get("state") or "").upper()
        map_info = live_data.get("map") if isinstance(live_data.get("map"), dict) else {}
        map_name = str(map_info.get("name") or "").strip()
        if state == "INGAME":
            label = "In Match" if is_en else "En partida"
            detail = f"{label} ({map_name})" if map_name else label
            return _clip_text(f"{APP_NAME} · {detail}", 120)
        if state == "PREGAME":
            label = "Agent Select" if is_en else "Selección de agente"
            detail = f"{label} ({map_name})" if map_name else label
            return _clip_text(f"{APP_NAME} · {detail}", 120)
        if state == "MENUS":
            label = "In Lobby" if is_en else "En Lobby"
            return _clip_text(f"{APP_NAME} · {label}", 120)

    if hidden:
        suffix = "Running in background" if is_en else "En segundo plano"
        return _clip_text(f"{APP_NAME} · {suffix}", 120)
    return APP_NAME


def get_tray_strings(language: str = "es") -> dict[str, str]:
    """Localized strings for native Windows tray context menu and one-time notification."""
    if str(language or "es").strip().lower() == "en":
        return {
            "open": f"Open {APP_NAME}",
            "hide": "Hide to background",
            "overlay": "In-Game Overlay",
            "discord": "Discord Rich Presence",
            "quit": f"Quit {APP_NAME}",
            "balloon_title": f"{APP_NAME} is running in the background",
            "balloon_body": "Asteria stays active in the system tray. Click the icon anytime to reopen.",
        }
    return {
        "open": f"Abrir {APP_NAME}",
        "hide": "Ocultar en segundo plano",
        "overlay": "Overlay In-Game",
        "discord": "Discord Rich Presence",
        "quit": f"Salir de {APP_NAME}",
        "balloon_title": f"{APP_NAME} en segundo plano",
        "balloon_body": "Asteria sigue activo en la bandeja del sistema. Haz clic en el icono para reabrirlo.",
    }


def bring_window_to_foreground(hwnd: int) -> bool:
    """Safely restore and focus a top-level Win32 window handle."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL

        handle = wintypes.HWND(int(hwnd))
        if user32.IsIconic(handle):
            user32.ShowWindow(handle, SW_RESTORE)
        else:
            user32.ShowWindow(handle, SW_SHOW)
        user32.BringWindowToTop(handle)
        user32.SetForegroundWindow(handle)
        return True
    except Exception:
        return False


class SingleInstanceGuard:
    """Win32 Named Mutex single-instance guard with wake-up signaling to existing tray host."""

    def __init__(self, mutex_name: str = SINGLE_INSTANCE_MUTEX_NAME) -> None:
        self._mutex_name = str(mutex_name or SINGLE_INSTANCE_MUTEX_NAME)
        self._handle: int = 0
        self._acquired: bool = False

    def acquire(self) -> bool:
        """Acquire the process mutex. Returns False if another Asteria instance is already running."""
        if sys.platform != "win32":
            self._acquired = True
            return True
        if self._acquired:
            return True
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.CreateMutexW(None, False, self._mutex_name)
            last_err = ctypes.get_last_error()
            if not handle:
                # Fail open if OS denies mutex creation unexpectedly
                self._acquired = True
                return True
            if last_err == ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                self._acquired = False
                return False
            self._handle = int(handle)
            self._acquired = True
            return True
        except Exception:
            self._acquired = True
            return True

    def notify_existing_instance(
        self,
        *,
        tray_window_class: str = TRAY_WINDOW_CLASS,
        fallback_window_title: str = APP_NAME,
    ) -> bool:
        """Signal an already-running Asteria instance to show and focus its main window."""
        if sys.platform != "win32":
            return False
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL

            tray_hwnd = int(user32.FindWindowW(tray_window_class, None) or 0)
            if tray_hwnd:
                return bool(user32.PostMessageW(tray_hwnd, WM_APP_SHOW_MAIN, 0, 0))

            main_hwnd = int(user32.FindWindowW(None, fallback_window_title) or 0)
            if main_hwnd:
                return bring_window_to_foreground(main_hwnd)
            return False
        except Exception:
            return False

    def release(self) -> None:
        handle = self._handle
        self._handle = 0
        self._acquired = False
        if sys.platform == "win32" and handle:
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                kernel32.CloseHandle(wintypes.HANDLE(handle))
            except Exception:
                pass


class Win32StartupRegistry:
    """HKCU Windows Startup registry helper (zero admin privileges required)."""

    def __init__(
        self,
        *,
        reg_path: str = STARTUP_REG_PATH,
        value_name: str = STARTUP_REG_VALUE_NAME,
    ) -> None:
        self.available = sys.platform == "win32" and winreg is not None
        self._reg_path = reg_path
        self._value_name = value_name

    def get_command(self) -> str:
        if not self.available or winreg is None:
            return ""
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._reg_path, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, self._value_name)
                return str(val or "")
        except FileNotFoundError:
            return ""
        except OSError:
            return ""

    def is_enabled(self) -> bool:
        return bool(self.get_command().strip())

    def set_enabled(self, enabled: bool, command: str = "") -> tuple[bool, str]:
        if not self.available or winreg is None:
            return False, "Windows Startup solo está disponible en Windows."
        try:
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER,
                self._reg_path,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                if enabled:
                    clean_cmd = str(command or "").strip()
                    if not clean_cmd:
                        return False, "Comando de inicio vacío."
                    winreg.SetValueEx(key, self._value_name, 0, winreg.REG_SZ, clean_cmd)
                else:
                    try:
                        winreg.DeleteValue(key, self._value_name)
                    except FileNotFoundError:
                        pass
            return True, ""
        except OSError as exc:
            return False, str(exc)


class Win32TrayAdapter:
    """Pure-ctypes Win32 notification area icon + context menu host running on its own thread."""

    def __init__(
        self,
        *,
        window_class: str = TRAY_WINDOW_CLASS,
        window_title: str = TRAY_WINDOW_TITLE,
    ) -> None:
        self.available = sys.platform == "win32"
        self._window_class = window_class
        self._window_title = window_title
        self._user32: Any = None
        self._shell32: Any = None
        self._kernel32: Any = None
        self._hinstance: int = 0
        self._hwnd: int = 0
        self._hicon: int = 0
        self._owns_icon: bool = False
        self._icon_added: bool = False
        self._taskbar_created_msg: int = 0
        self._wndproc_ref: Any = None
        self._menu_open: bool = False
        self._menu_context: dict[str, Any] = {}
        self._custom_menu: Win32CustomTrayMenu | None = None
        if self.available:
            self._init_bindings()
            self._custom_menu = Win32CustomTrayMenu(hinstance=self._hinstance)

    def set_menu_context(self, context: dict[str, Any] | None) -> None:
        self._menu_context = dict(context or {})

    def _init_bindings(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL

        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL

        user32.DefWindowProcW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT

        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = ctypes.c_uint
        user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None

        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            ctypes.c_uint,
            ctypes.c_uint,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT

        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = wintypes.HICON
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL

        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, ctypes.c_uint, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, ctypes.c_uint, ctypes.c_uint]
        user32.SetMenuDefaultItem.restype = wintypes.BOOL
        user32.TrackPopupMenuEx.argtypes = [
            wintypes.HMENU,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenuEx.restype = ctypes.c_int
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL

        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL

        self._user32 = user32
        self._shell32 = shell32
        self._kernel32 = kernel32
        self._hinstance = int(kernel32.GetModuleHandleW(None) or 0)
        self._taskbar_created_msg = int(user32.RegisterWindowMessageW("TaskbarCreated") or 0)

    def _load_icon(self, icon_path: Path | str | None) -> None:
        self._release_icon()
        if not self._user32:
            return
        if icon_path is not None:
            p = Path(icon_path)
            if p.is_file():
                try:
                    handle = self._user32.LoadImageW(
                        None,
                        str(p),
                        IMAGE_ICON,
                        0,
                        0,
                        LR_LOADFROMFILE | LR_DEFAULTSIZE,
                    )
                    if handle:
                        self._hicon = int(handle)
                        self._owns_icon = True
                        return
                except Exception:
                    pass
        try:
            fallback = self._user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
            self._hicon = int(fallback or 0)
            self._owns_icon = False
        except Exception:
            self._hicon = 0
            self._owns_icon = False

    def _release_icon(self) -> None:
        if self._owns_icon and self._hicon and self._user32:
            try:
                self._user32.DestroyIcon(wintypes.HICON(self._hicon))
            except Exception:
                pass
        self._hicon = 0
        self._owns_icon = False

    def _make_nid(self, flags: int, tooltip: str = "") -> _NOTIFYICONDATAW:
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = wintypes.HWND(self._hwnd)
        nid.uID = TRAY_ICON_UID
        nid.uFlags = flags
        nid.uCallbackMessage = WM_APP_TRAY_CALLBACK
        if self._hicon:
            nid.hIcon = wintypes.HICON(self._hicon)
        if tooltip:
            nid.szTip = _clip_text(tooltip, 127)
        return nid

    def add_or_update_icon(self, tooltip: str) -> bool:
        if not self._shell32 or not self._hwnd:
            return False
        flags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid = self._make_nid(flags, tooltip)
        cmd = NIM_MODIFY if self._icon_added else NIM_ADD
        ok = bool(self._shell32.Shell_NotifyIconW(cmd, ctypes.byref(nid)))
        if not ok and cmd == NIM_MODIFY:
            ok = bool(self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        if ok:
            self._icon_added = True
        return ok

    def remove_icon(self) -> bool:
        if not self._shell32 or not self._hwnd or not self._icon_added:
            self._icon_added = False
            return True
        nid = self._make_nid(0)
        ok = bool(self._shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid)))
        self._icon_added = False
        return ok

    def show_balloon(self, title: str, body: str, tooltip: str) -> bool:
        if not self._shell32 or not self._hwnd or not self._icon_added:
            return False
        nid = self._make_nid(NIF_INFO | NIF_TIP, tooltip)
        nid.szInfoTitle = _clip_text(title, 63)
        nid.szInfo = _clip_text(body, 255)
        nid.dwInfoFlags = (NIIF_USER | NIIF_NOSOUND) if self._hicon else (NIIF_INFO | NIIF_NOSOUND)
        if self._hicon:
            nid.hBalloonIcon = wintypes.HICON(self._hicon)
        return bool(self._shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))

    def show_context_menu(self, items: list[dict[str, Any]]) -> int:
        if not self._user32 or not self._hwnd or self._menu_open:
            return 0
        self._menu_open = True
        hmenu = 0
        try:
            if self._custom_menu is not None:
                try:
                    custom_selected = self._custom_menu.show(self._hwnd, items, self._menu_context)
                except Exception:
                    custom_selected = None
                if custom_selected is not None:
                    self._user32.PostMessageW(wintypes.HWND(self._hwnd), WM_NULL, 0, 0)
                    return int(custom_selected)

            hmenu = int(self._user32.CreatePopupMenu() or 0)
            if not hmenu:
                return 0
            default_id = 0
            for item in items:
                if item.get("separator"):
                    self._user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                    continue
                cmd_id = int(item.get("id") or 0)
                label = str(item.get("label") or "")
                flags = MF_STRING
                if item.get("checked"):
                    flags |= MF_CHECKED
                self._user32.AppendMenuW(hmenu, flags, cmd_id, label)
                if item.get("default"):
                    default_id = cmd_id
            if default_id:
                self._user32.SetMenuDefaultItem(hmenu, default_id, 0)

            pt = _POINT()
            self._user32.GetCursorPos(ctypes.byref(pt))
            self._user32.SetForegroundWindow(wintypes.HWND(self._hwnd))
            selected = int(
                self._user32.TrackPopupMenuEx(
                    hmenu,
                    TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                    pt.x,
                    pt.y,
                    wintypes.HWND(self._hwnd),
                    None,
                )
                or 0
            )
            self._user32.PostMessageW(wintypes.HWND(self._hwnd), WM_NULL, 0, 0)
            return selected
        except Exception:
            return 0
        finally:
            if hmenu and self._user32:
                try:
                    self._user32.DestroyMenu(hmenu)
                except Exception:
                    pass
            self._menu_open = False

    def post_message(self, msg_id: int, wparam: int = 0, lparam: int = 0) -> bool:
        if not self._user32 or not self._hwnd:
            return False
        try:
            return bool(self._user32.PostMessageW(wintypes.HWND(self._hwnd), int(msg_id), int(wparam), int(lparam)))
        except Exception:
            return False

    def run_message_loop(
        self,
        *,
        icon_path: Path | str | None,
        on_ready: Callable[[int], None],
        on_sync: Callable[[], None],
        on_balloon: Callable[[], None],
        on_left_click: Callable[[], None],
        on_right_click: Callable[[], None],
        on_wake_main: Callable[[], None],
        on_system_shutdown: Callable[[], None],
    ) -> None:
        """Create hidden Win32 tray host window and pump messages until WM_CLOSE/WM_QUIT."""
        if not self.available or not self._user32:
            on_ready(0)
            return

        self._load_icon(icon_path)

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            try:
                if self._taskbar_created_msg and msg == self._taskbar_created_msg:
                    self._icon_added = False
                    on_sync()
                    return 0
                if msg == WM_APP_TRAY_CALLBACK:
                    evt = int(lparam) & 0xFFFF
                    if evt in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                        try:
                            self._user32.SetForegroundWindow(wintypes.HWND(hwnd))
                        except Exception:
                            pass
                        on_left_click()
                    elif evt in (WM_RBUTTONUP, WM_CONTEXTMENU):
                        try:
                            self._user32.SetForegroundWindow(wintypes.HWND(hwnd))
                        except Exception:
                            pass
                        on_right_click()
                    return 0
                if msg == WM_APP_SHOW_MAIN:
                    on_wake_main()
                    return 0
                if msg == WM_APP_SYNC_TRAY:
                    on_sync()
                    return 0
                if msg == WM_APP_BALLOON:
                    on_balloon()
                    return 0
                if msg == WM_QUERYENDSESSION:
                    return 1
                if msg == WM_ENDSESSION:
                    if wparam:
                        on_system_shutdown()
                    return 0
                if msg == WM_CLOSE:
                    self.remove_icon()
                    self._user32.DestroyWindow(wintypes.HWND(hwnd))
                    return 0
                if msg == WM_DESTROY:
                    self.remove_icon()
                    self._user32.PostQuitMessage(0)
                    return 0
            except Exception:
                pass
            return int(self._user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = WNDPROC(_wnd_proc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = wintypes.HINSTANCE(self._hinstance)
        wc.hIcon = wintypes.HICON(self._hicon)
        wc.hIconSm = wintypes.HICON(self._hicon)
        wc.lpszClassName = self._window_class

        atom = self._user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            if err != ERROR_CLASS_ALREADY_EXISTS:
                self._release_icon()
                on_ready(0)
                return

        hwnd = int(
            self._user32.CreateWindowExW(
                0,
                self._window_class,
                self._window_title,
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                wintypes.HINSTANCE(self._hinstance),
                None,
            )
            or 0
        )
        self._hwnd = hwnd
        if not hwnd:
            self._release_icon()
            on_ready(0)
            return

        try:
            on_sync()
            on_ready(hwnd)
            msg_struct = wintypes.MSG()
            while True:
                ret = int(self._user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0))
                if ret <= 0:
                    break
                self._user32.TranslateMessage(ctypes.byref(msg_struct))
                self._user32.DispatchMessageW(ctypes.byref(msg_struct))
        finally:
            self.remove_icon()
            self._hwnd = 0
            try:
                self._user32.UnregisterClassW(self._window_class, wintypes.HINSTANCE(self._hinstance))
            except Exception:
                pass
            self._release_icon()
            self._wndproc_ref = None


class BackgroundManager:
    """Thread-safe controller for background execution, Windows system tray, and startup registry."""

    def __init__(
        self,
        *,
        run_in_background: bool = True,
        minimize_to_tray: bool = False,
        start_with_windows: bool = False,
        start_minimized: bool = False,
        language: str = "es",
        overlay_enabled: bool = False,
        discord_rpc_enabled: bool = False,
        theme_mode: str = "dark",
        accent_color: str = "#DF4B50",
        icon_path: Path | str | None = None,
        tray_adapter: Any = None,
        startup_registry: Any = None,
        is_frozen: bool | None = None,
        executable: Path | str | None = None,
        entry_script: Path | str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._run_in_background = bool(run_in_background)
        self._minimize_to_tray = bool(minimize_to_tray)
        self._start_with_windows = bool(start_with_windows)
        self._start_minimized = bool(start_minimized)
        self._language = "en" if str(language or "es").strip().lower() == "en" else "es"
        self._overlay_enabled = bool(overlay_enabled)
        self._discord_rpc_enabled = bool(discord_rpc_enabled)
        self._theme_mode = "light" if str(theme_mode or "dark").strip().lower() == "light" else "dark"
        self._accent_color = str(accent_color or "#DF4B50").strip() or "#DF4B50"
        self._icon_path = Path(icon_path) if icon_path else None

        self._tray = tray_adapter if tray_adapter is not None else Win32TrayAdapter()
        self._startup = startup_registry if startup_registry is not None else Win32StartupRegistry()
        self._is_frozen = is_frozen
        self._executable = executable
        self._entry_script = entry_script

        self._on_show_window: Callable[[], None] | None = None
        self._on_hide_window: Callable[[], None] | None = None
        self._on_quit_app: Callable[[], None] | None = None
        self._on_toggle_overlay: Callable[[], None] | None = None
        self._on_toggle_discord_rpc: Callable[[], None] | None = None
        self._is_window_visible_cb: Callable[[], bool] | None = None

        self._window_hidden = False
        self._last_live_data: dict[str, Any] | None = None
        self._last_tooltip = APP_NAME
        self._balloon_shown = False
        self._pending_balloon: tuple[str, str] | None = None
        self._startup_error = ""

        self._started = False
        self._tray_active = False
        self._hwnd = 0
        self._ready_event = threading.Event()
        self._sync_event = threading.Event()
        self._thread: threading.Thread | None = None

    def bind_handlers(
        self,
        *,
        on_show_window: Callable[[], None] | None = None,
        on_hide_window: Callable[[], None] | None = None,
        on_quit_app: Callable[[], None] | None = None,
        on_toggle_overlay: Callable[[], None] | None = None,
        on_toggle_discord_rpc: Callable[[], None] | None = None,
        is_window_visible: Callable[[], bool] | None = None,
        icon_path: Path | str | None = None,
    ) -> None:
        with self._lock:
            if on_show_window is not None:
                self._on_show_window = on_show_window
            if on_hide_window is not None:
                self._on_hide_window = on_hide_window
            if on_quit_app is not None:
                self._on_quit_app = on_quit_app
            if on_toggle_overlay is not None:
                self._on_toggle_overlay = on_toggle_overlay
            if on_toggle_discord_rpc is not None:
                self._on_toggle_discord_rpc = on_toggle_discord_rpc
            if is_window_visible is not None:
                self._is_window_visible_cb = is_window_visible
            if icon_path is not None:
                self._icon_path = Path(icon_path)

    def _dispatch_async(self, fn: Callable[[], None] | None) -> None:
        if fn is None:
            return

        def _runner() -> None:
            try:
                fn()
            except Exception:
                pass

        threading.Thread(target=_runner, daemon=True, name="AsteriaTrayAction").start()

    def build_menu_items(self) -> list[dict[str, Any]]:
        with self._lock:
            lang = self._language
            overlay_on = self._overlay_enabled
            discord_on = self._discord_rpc_enabled
            visible_cb = self._is_window_visible_cb
            hidden_flag = self._window_hidden

        is_visible = not hidden_flag
        if visible_cb is not None:
            try:
                is_visible = bool(visible_cb())
            except Exception:
                pass

        strings = get_tray_strings(lang)
        items: list[dict[str, Any]] = [
            {"id": MENU_ID_OPEN, "label": strings["open"], "default": True, "icon": "open"},
        ]
        if is_visible:
            items.append({"id": MENU_ID_HIDE, "label": strings["hide"], "icon": "hide"})
        items.extend([
            {"separator": True},
            {
                "id": MENU_ID_TOGGLE_OVERLAY,
                "label": strings["overlay"],
                "checked": overlay_on,
                "toggle": True,
                "icon": "overlay",
            },
            {
                "id": MENU_ID_TOGGLE_DISCORD,
                "label": strings["discord"],
                "checked": discord_on,
                "toggle": True,
                "icon": "discord",
            },
            {"separator": True},
            {"id": MENU_ID_QUIT, "label": strings["quit"], "danger": True, "icon": "quit"},
        ])
        return items

    def build_menu_context(self) -> dict[str, Any]:
        """Return current branding, theme, and concise status metadata for the custom tray menu."""
        with self._lock:
            lang = self._language
            is_en = lang == "en"
            live_data = self._last_live_data
            hidden = self._window_hidden
            theme_mode = self._theme_mode
            accent_color = self._accent_color

        subtitle = (
            ("Running in background" if hidden else "Active in system tray")
            if is_en
            else ("En segundo plano" if hidden else "Activo en bandeja")
        )
        status_kind = "idle"
        if isinstance(live_data, dict) and str(live_data.get("source") or "") == "riot_local":
            state = str(live_data.get("state") or "").upper()
            map_info = live_data.get("map") if isinstance(live_data.get("map"), dict) else {}
            map_name = str(map_info.get("name") or "").strip()
            if state == "INGAME":
                label = "In Match" if is_en else "En partida"
                subtitle = f"{label} · {map_name}" if map_name else label
                status_kind = "live"
            elif state == "PREGAME":
                label = "Agent Select" if is_en else "Selección"
                subtitle = f"{label} · {map_name}" if map_name else label
                status_kind = "live"
            elif state == "MENUS":
                subtitle = "In Lobby" if is_en else "En Lobby"
                status_kind = "lobby"

        return {
            "title": APP_NAME,
            "version": f"v{__version__}",
            "subtitle": subtitle,
            "status_kind": status_kind,
            "theme_mode": theme_mode,
            "accent_color": accent_color,
        }

    def handle_menu_command(self, cmd_id: int) -> None:
        with self._lock:
            on_show = self._on_show_window
            on_hide = self._on_hide_window
            on_overlay = self._on_toggle_overlay
            on_discord = self._on_toggle_discord_rpc
            on_quit = self._on_quit_app

        if cmd_id == MENU_ID_OPEN:
            self._dispatch_async(on_show)
        elif cmd_id == MENU_ID_HIDE:
            self._dispatch_async(on_hide)
        elif cmd_id == MENU_ID_TOGGLE_OVERLAY:
            self._dispatch_async(on_overlay)
        elif cmd_id == MENU_ID_TOGGLE_DISCORD:
            self._dispatch_async(on_discord)
        elif cmd_id == MENU_ID_QUIT:
            self._dispatch_async(on_quit)

    def _sync_tray_on_thread(self) -> None:
        with self._lock:
            want_icon = self._run_in_background
            tooltip = format_tray_tooltip(
                self._last_live_data,
                language=self._language,
                hidden=self._window_hidden,
            )
            self._last_tooltip = tooltip

        if want_icon:
            ok = bool(self._tray.add_or_update_icon(tooltip))
            with self._lock:
                self._tray_active = ok
        else:
            self._tray.remove_icon()
            with self._lock:
                self._tray_active = False
        self._sync_event.set()

    def _show_balloon_on_thread(self) -> None:
        with self._lock:
            pending = self._pending_balloon
            self._pending_balloon = None
            tooltip = self._last_tooltip
            active = self._tray_active
        if pending and active:
            self._tray.show_balloon(pending[0], pending[1], tooltip)

    def _signal_tray_sync(self, *, wait_timeout: float = 0.0) -> None:
        with self._lock:
            started = self._started
        if started and getattr(self._tray, "available", False):
            if wait_timeout > 0.0:
                self._sync_event.clear()
            posted = self._tray.post_message(WM_APP_SYNC_TRAY)
            if posted and wait_timeout > 0.0:
                self._sync_event.wait(timeout=wait_timeout)

    def _on_tray_left_click(self) -> None:
        with self._lock:
            on_show = self._on_show_window
        self._dispatch_async(on_show)

    def _on_tray_right_click(self) -> None:
        items = self.build_menu_items()
        if hasattr(self._tray, "set_menu_context"):
            self._tray.set_menu_context(self.build_menu_context())
        cmd = int(self._tray.show_context_menu(items) or 0)
        if cmd:
            self.handle_menu_command(cmd)

    def _on_system_shutdown(self) -> None:
        with self._lock:
            on_quit = self._on_quit_app
        self._dispatch_async(on_quit)

    def sync_startup_registration(self) -> tuple[bool, str]:
        """Synchronize the HKCU Windows Run registry entry with current startup preferences."""
        with self._lock:
            enabled = self._start_with_windows
            start_min = self._start_minimized and self._run_in_background
            is_frozen = self._is_frozen
            executable = self._executable
            entry_script = self._entry_script

        if not getattr(self._startup, "available", False):
            if enabled:
                msg = "Inicio con Windows solo está disponible en Windows."
                with self._lock:
                    self._startup_error = msg
                return False, msg
            with self._lock:
                self._startup_error = ""
            return True, ""

        cmd = build_startup_command(
            start_minimized=start_min,
            is_frozen=is_frozen,
            executable=executable,
            entry_script=entry_script,
        )
        ok, err = self._startup.set_enabled(enabled, cmd)
        with self._lock:
            self._startup_error = "" if ok else str(err or "No se pudo actualizar el inicio de Windows.")
        return ok, err

    def start(self, *, wait_timeout: float = 2.0) -> bool:
        """Start the dedicated Windows tray loop thread and sync startup registry if enabled."""
        with self._lock:
            if self._started:
                return self._tray_active
            if not getattr(self._tray, "available", False):
                self._started = False
                self._tray_active = False
                return False
            self._started = True
            self._ready_event.clear()
            icon_path = self._icon_path

        def _on_ready(hwnd: int) -> None:
            with self._lock:
                self._hwnd = int(hwnd or 0)
                if not hwnd:
                    self._tray_active = False
            self._ready_event.set()

        def _run() -> None:
            try:
                self._tray.run_message_loop(
                    icon_path=icon_path,
                    on_ready=_on_ready,
                    on_sync=self._sync_tray_on_thread,
                    on_balloon=self._show_balloon_on_thread,
                    on_left_click=self._on_tray_left_click,
                    on_right_click=self._on_tray_right_click,
                    on_wake_main=self._on_tray_left_click,
                    on_system_shutdown=self._on_system_shutdown,
                )
            finally:
                with self._lock:
                    self._hwnd = 0
                    self._tray_active = False
                    self._started = False
                self._ready_event.set()

        thread = threading.Thread(target=_run, daemon=True, name="AsteriaTrayLoop")
        with self._lock:
            self._thread = thread
        thread.start()
        self._ready_event.wait(timeout=max(0.1, float(wait_timeout)))

        # Refresh startup command path if user already enabled start_with_windows
        with self._lock:
            should_refresh_startup = self._start_with_windows
        if should_refresh_startup:
            self.sync_startup_registration()

        return self.is_tray_active()

    def configure(
        self,
        *,
        run_in_background: bool | None = None,
        minimize_to_tray: bool | None = None,
        start_with_windows: bool | None = None,
        start_minimized: bool | None = None,
        language: str | None = None,
        overlay_enabled: bool | None = None,
        discord_rpc_enabled: bool | None = None,
        theme_mode: str | None = None,
        accent_color: str | None = None,
        sync_startup: bool = False,
    ) -> dict[str, Any]:
        need_tray_sync = False
        need_startup_sync = False
        need_show_if_hidden = False

        with self._lock:
            if run_in_background is not None:
                next_bg = bool(run_in_background)
                if next_bg != self._run_in_background:
                    self._run_in_background = next_bg
                    need_tray_sync = True
                    if self._start_with_windows:
                        need_startup_sync = True
                    if not next_bg and self._window_hidden:
                        need_show_if_hidden = True
            if minimize_to_tray is not None:
                self._minimize_to_tray = bool(minimize_to_tray)
            if start_with_windows is not None:
                next_sw = bool(start_with_windows)
                if next_sw != self._start_with_windows or sync_startup:
                    self._start_with_windows = next_sw
                    need_startup_sync = True
            if start_minimized is not None:
                next_sm = bool(start_minimized)
                if next_sm != self._start_minimized:
                    self._start_minimized = next_sm
                    if self._start_with_windows:
                        need_startup_sync = True
            if language is not None:
                next_lang = "en" if str(language).strip().lower() == "en" else "es"
                if next_lang != self._language:
                    self._language = next_lang
                    need_tray_sync = True
            if overlay_enabled is not None:
                self._overlay_enabled = bool(overlay_enabled)
            if discord_rpc_enabled is not None:
                self._discord_rpc_enabled = bool(discord_rpc_enabled)
            if theme_mode is not None:
                self._theme_mode = "light" if str(theme_mode).strip().lower() == "light" else "dark"
            if accent_color is not None:
                clean_acc = str(accent_color).strip()
                if clean_acc.startswith("#") and len(clean_acc) in (4, 7):
                    self._accent_color = clean_acc
            on_show = self._on_show_window

        if need_startup_sync or sync_startup:
            self.sync_startup_registration()
        if need_tray_sync:
            self._signal_tray_sync(wait_timeout=0.25)
        if need_show_if_hidden and on_show is not None:
            self._dispatch_async(on_show)

        return self.get_status()

    def set_window_hidden(self, hidden: bool, *, notify_first_time: bool = False) -> None:
        should_balloon = False
        with self._lock:
            next_hidden = bool(hidden)
            changed = next_hidden != self._window_hidden
            self._window_hidden = next_hidden
            if next_hidden and notify_first_time and not self._balloon_shown and self._tray_active:
                self._balloon_shown = True
                strings = get_tray_strings(self._language)
                self._pending_balloon = (strings["balloon_title"], strings["balloon_body"])
                should_balloon = True
            started = self._started

        if changed:
            self._signal_tray_sync()
        if should_balloon and started and getattr(self._tray, "available", False):
            self._tray.post_message(WM_APP_BALLOON)

    def update_live_state(self, live_data: dict[str, Any] | None) -> None:
        with self._lock:
            self._last_live_data = dict(live_data) if isinstance(live_data, dict) else None
            next_tip = format_tray_tooltip(
                self._last_live_data,
                language=self._language,
                hidden=self._window_hidden,
            )
            changed = next_tip != self._last_tooltip
        if changed:
            self._signal_tray_sync()

    def is_tray_active(self) -> bool:
        with self._lock:
            return bool(self._tray_active)

    def should_hide_on_close(self) -> bool:
        with self._lock:
            return bool(self._run_in_background and self._tray_active)

    def should_hide_on_minimize(self) -> bool:
        with self._lock:
            return bool(self._run_in_background and self._minimize_to_tray and self._tray_active)

    def request_hide_window(self) -> bool:
        with self._lock:
            can_hide = self._run_in_background and self._tray_active and self._on_hide_window is not None
            cb = self._on_hide_window
        if not can_hide or cb is None:
            return False
        self._dispatch_async(cb)
        return True

    def request_quit_app(self) -> bool:
        with self._lock:
            cb = self._on_quit_app
        if cb is None:
            return False
        self._dispatch_async(cb)
        return True

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            bg_enabled = self._run_in_background
            tray_active = self._tray_active
            tray_supported = bool(getattr(self._tray, "available", False))
            startup_supported = bool(getattr(self._startup, "available", False))
            startup_enabled = self._start_with_windows
            status = "disabled"
            if bg_enabled:
                status = "active" if tray_active else "ready"
            return {
                "status": status,
                "run_in_background": bg_enabled,
                "minimize_to_tray": self._minimize_to_tray,
                "start_with_windows": startup_enabled,
                "start_minimized": self._start_minimized,
                "tray_active": tray_active,
                "tray_supported": tray_supported,
                "startup_supported": startup_supported,
                "window_hidden": self._window_hidden,
                "can_hide": bool(bg_enabled and tray_active and self._on_hide_window is not None),
                "can_quit": self._on_quit_app is not None,
                "startup_error": self._startup_error,
            }

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._lock:
            started = self._started
            thread = self._thread
        if started and getattr(self._tray, "available", False):
            self._tray.post_message(WM_CLOSE)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lock:
            self._tray_active = False
            self._started = False
            self._hwnd = 0
            self._thread = None
