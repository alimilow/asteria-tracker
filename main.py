"""Desktop entrypoint for Asteria Tracker."""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import urllib.request
import webbrowser
from typing import Any

from asteria import APP_NAME
from asteria.background_manager import SingleInstanceGuard, bring_window_to_foreground
from asteria.config import get_app_data_dir, get_resource_root, load_settings
from asteria.icon_gen import ensure_assets_icons
from asteria.server import AsteriaBackend, AsteriaServer
from asteria.window_resize import Win32WindowResizer

MAIN_MIN_WIDTH = 860
MAIN_MIN_HEIGHT = 560


class WindowApi:
    """Minimal pywebview JS bridge exposing native controls, frameless resize, tray lifecycle, and Discord RPC sync."""

    def __init__(
        self,
        backend: AsteriaBackend | None = None,
        resizer: Win32WindowResizer | None = None,
        *,
        start_hidden: bool = False,
    ) -> None:
        self._window: Any = None
        self._backend: AsteriaBackend | None = backend
        self._resizer: Win32WindowResizer = resizer or Win32WindowResizer()
        self._maximized: bool = False
        self._minimized: bool = False
        self._visible: bool = not bool(start_hidden)
        self._quitting: bool = False
        self._shutdown_lock = threading.Lock()
        self._did_shutdown: bool = False

    def set_initial_hidden(self, hidden: bool) -> None:
        self._visible = not bool(hidden)

    def is_visible(self) -> bool:
        return bool(self._visible)

    def attach(self, window: Any) -> None:
        self._window = window
        events = getattr(window, "events", None)
        if events is not None:
            try:
                events.minimized += self._on_minimized
            except Exception:
                pass
            try:
                events.maximized += self._on_maximized
            except Exception:
                pass
            try:
                events.restored += self._on_restored
            except Exception:
                pass
            try:
                events.closing += self._on_closing
            except Exception:
                pass
            try:
                events.closed += self._on_closed
            except Exception:
                pass

    def _resolve_hwnd(self) -> int:
        window = self._window
        if window is None:
            return 0
        native = getattr(window, "native", None)
        if native is not None:
            handle_obj = getattr(native, "Handle", None)
            if handle_obj is not None:
                for fn in (
                    lambda h: int(h.ToInt64()),
                    lambda h: int(h.ToInt32()),
                    lambda h: int(h),
                ):
                    try:
                        val = fn(handle_obj)
                        if val:
                            return val
                    except Exception:
                        continue
        return 0

    def _notify_js_maximized(self, is_max: bool) -> None:
        window = self._window
        if window is None:
            return
        try:
            flag = "true" if is_max else "false"
            window.evaluate_js(f"window.__asteriaWindowMaximized && window.__asteriaWindowMaximized({flag});")
        except Exception:
            pass

    def _notify_js_visibility(self, visible: bool) -> None:
        window = self._window
        if window is None or not hasattr(window, "evaluate_js"):
            return
        flag = "true" if visible else "false"
        script = f"window.__asteriaWindowVisibilityChanged && window.__asteriaWindowVisibilityChanged({flag});"

        def _eval() -> None:
            try:
                window.evaluate_js(script)
            except Exception:
                pass

        threading.Thread(target=_eval, daemon=True, name="AsteriaNotifyVis").start()

    def notify_js_settings_synced(self) -> None:
        window = self._window
        if window is None or not self._visible or not hasattr(window, "evaluate_js"):
            return

        def _eval() -> None:
            try:
                window.evaluate_js("window.__asteriaBackgroundSync && window.__asteriaBackgroundSync();")
            except Exception:
                pass

        threading.Thread(target=_eval, daemon=True, name="AsteriaNotifySync").start()

    def _should_hide_on_close(self) -> bool:
        if self._quitting or self._backend is None:
            return False
        return bool(self._backend.background.should_hide_on_close())

    def _should_hide_on_minimize(self) -> bool:
        if self._quitting or self._backend is None:
            return False
        return bool(self._backend.background.should_hide_on_minimize())

    def _perform_backend_shutdown_once(self) -> None:
        with self._shutdown_lock:
            if self._did_shutdown:
                return
            self._did_shutdown = True
        if self._backend is not None:
            try:
                self._backend.shutdown()
            except Exception:
                pass

    def _on_minimized(self) -> None:
        self._minimized = True
        self._resizer.end()
        if self._should_hide_on_minimize():
            # Defer Hide() off the minimize transition so WinForms settles WindowState cleanly
            timer = threading.Timer(0.02, self.hide_to_background, kwargs={"notify_first_time": True})
            timer.daemon = True
            timer.start()

    def _on_maximized(self) -> None:
        self._maximized = True
        self._minimized = False
        self._resizer.end()
        self._notify_js_maximized(True)

    def _on_restored(self) -> None:
        self._maximized = False
        self._minimized = False
        self._notify_js_maximized(False)

    def begin_resize(self, direction: str) -> dict[str, Any]:
        if self._window is None or self._maximized:
            return {"ok": False}
        hwnd = self._resolve_hwnd()
        if not hwnd:
            return {"ok": False}
        return self._resizer.begin(
            hwnd,
            direction,
            min_logical_w=MAIN_MIN_WIDTH,
            min_logical_h=MAIN_MIN_HEIGHT,
        )

    def update_resize(self, dx_css: float = 0.0, dy_css: float = 0.0) -> bool:
        if self._maximized:
            return False
        return self._resizer.update(dx_css=dx_css, dy_css=dy_css)

    def end_resize(self) -> bool:
        return self._resizer.end()

    def _on_closing(self) -> bool | None:
        if self._should_hide_on_close():
            # Defer Hide() off the synchronous WinForms FormClosing callback so args.Cancel settles cleanly
            timer = threading.Timer(0.02, self.hide_to_background, kwargs={"notify_first_time": True})
            timer.daemon = True
            timer.start()
            return False
        self._quitting = True
        self._perform_backend_shutdown_once()
        return None

    def _on_closed(self) -> None:
        self._quitting = True
        self._perform_backend_shutdown_once()

    def set_discord_rpc(self, enabled: bool, show_rank_score: bool) -> dict[str, Any]:
        if self._backend is None:
            return {
                "discord_rpc": {
                    "status": "disabled",
                    "enabled": False,
                    "show_rank_score": bool(show_rank_score),
                    "connected": False,
                }
            }
        return self._backend.set_discord_rpc(bool(enabled), bool(show_rank_score))

    def get_discord_rpc_status(self) -> dict[str, Any]:
        if self._backend is None:
            return {
                "status": "disabled",
                "enabled": False,
                "show_rank_score": True,
                "connected": False,
            }
        return self._backend.get_discord_rpc_status()

    def get_overlay_status(self) -> dict[str, Any]:
        if self._backend is None:
            return {
                "status": "disabled",
                "enabled": False,
                "visible": False,
                "preview": False,
                "mode": "compact",
                "hotkey": "alt+x",
                "hotkey_label": "Alt + X",
            }
        return self._backend.get_overlay_status()

    def set_overlay_settings(self, patch: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._backend is None:
            return {"overlay": self.get_overlay_status()}
        return self._backend.save_settings(patch if isinstance(patch, dict) else {})

    def set_overlay_preview(self, active: bool) -> dict[str, Any]:
        if self._backend is None:
            return {"overlay": self.get_overlay_status()}
        return {"overlay": self._backend.set_overlay_preview(bool(active))}

    def toggle_overlay_preview(self) -> dict[str, Any]:
        if self._backend is None:
            return {"overlay": self.get_overlay_status()}
        return {"overlay": self._backend.toggle_overlay_preview()}

    def set_overlay_recording(self, recording: bool) -> dict[str, Any]:
        if self._backend is None:
            return {"overlay": self.get_overlay_status()}
        return {"overlay": self._backend.set_overlay_recording(bool(recording))}

    def get_update_status(self) -> dict[str, Any]:
        if self._backend is None:
            return {"status": "idle", "update_available": False, "can_self_update": False}
        return self._backend.get_update_status()

    def check_for_updates(self) -> dict[str, Any]:
        if self._backend is None:
            return {"update": self.get_update_status()}
        return {"update": self._backend.check_for_updates(async_run=True)}

    def download_update(self) -> dict[str, Any]:
        if self._backend is None:
            return {"update": self.get_update_status()}
        return {"update": self._backend.download_update(async_run=True)}

    def install_update(self) -> dict[str, Any]:
        if self._backend is None:
            return {"ok": False, "update": self.get_update_status()}
        return self._backend.install_update()

    def open_release_page(self) -> dict[str, Any]:
        if self._backend is None:
            return {"ok": False}
        return {"ok": self._backend.open_release_page()}

    def get_background_status(self) -> dict[str, Any]:
        if self._backend is None:
            return {
                "status": "disabled",
                "run_in_background": False,
                "minimize_to_tray": False,
                "start_with_windows": False,
                "start_minimized": False,
                "tray_active": False,
                "tray_supported": False,
                "startup_supported": False,
                "window_hidden": not self._visible,
                "can_hide": False,
                "can_quit": self._window is not None,
                "startup_error": "",
            }
        return self._backend.get_background_status()

    def set_background_settings(self, patch: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._backend is None:
            return {"background": self.get_background_status()}
        return self._backend.save_settings(patch if isinstance(patch, dict) else {})

    def hide_to_background(self, notify_first_time: bool = True) -> dict[str, Any]:
        if self._window is None or self._quitting:
            return {"ok": False, "background": self.get_background_status()}
        if self._backend is not None and not self._backend.background.is_tray_active():
            return {"ok": False, "background": self.get_background_status()}
        self._resizer.end()
        try:
            self._window.hide()
        except Exception:
            return {"ok": False, "background": self.get_background_status()}
        self._visible = False
        self._notify_js_visibility(False)
        if self._backend is not None:
            self._backend.background.set_window_hidden(True, notify_first_time=bool(notify_first_time))
        return {"ok": True, "background": self.get_background_status()}

    def show_from_background(self) -> bool:
        if self._window is None or self._quitting:
            return False
        try:
            self._window.show()
        except Exception:
            return False
        if self._minimized:
            try:
                self._window.restore()
            except Exception:
                pass
            self._minimized = False
        hwnd = self._resolve_hwnd()
        if hwnd:
            bring_window_to_foreground(hwnd)
        self._visible = True
        if self._backend is not None:
            self._backend.background.set_window_hidden(False)
        self._notify_js_visibility(True)
        return True

    def minimize(self) -> bool:
        if self._window is None:
            return False
        if self._should_hide_on_minimize():
            res = self.hide_to_background(notify_first_time=True)
            return bool(res.get("ok"))
        self._window.minimize()
        return True

    def toggle_maximize(self) -> bool:
        if self._window is None:
            return False
        if self._maximized:
            self._window.restore()
            self._maximized = False
        else:
            self._window.maximize()
            self._maximized = True
        return self._maximized

    def is_maximized(self) -> bool:
        return self._maximized

    def quit_app(self) -> bool:
        if self._window is None:
            return False
        self._quitting = True
        self._visible = False
        self._resizer.end()
        self._perform_backend_shutdown_once()
        self._window.destroy()
        return True

    def close(self) -> bool:
        if self._window is None:
            return False
        if self._should_hide_on_close():
            res = self.hide_to_background(notify_first_time=True)
            if res.get("ok"):
                return True
        return self.quit_app()


def should_start_in_background(
    init_settings: dict[str, Any],
    *,
    cli_background: bool = False,
    cli_show: bool = False,
    env: dict[str, str] | Any | None = None,
    tray_active: bool = True,
) -> bool:
    """Decide whether to start hidden in the tray, respecting explicit post-update force-show."""
    env_map = os.environ if env is None else env
    raw_force = str(env_map.pop("ASTERIA_FORCE_SHOW", "") or "").strip().lower()
    force_show = bool(cli_show) or raw_force in ("1", "true", "yes")
    if force_show:
        return False
    want_hidden = bool(init_settings.get("run_in_background", True)) and (
        bool(cli_background) or bool(init_settings.get("start_minimized", False))
    )
    return bool(want_hidden and tray_active)


def run_self_check() -> int:
    """Start local backend on an ephemeral port, verify core routes + pywebview import, and exit."""
    import webview  # noqa: F401 - verifies Edge WebView2 Python binding is installed
    if sys.platform == "win32":
        import webview.platforms.edgechromium  # noqa: F401 - verifies WebView2 / pythonnet / clr_loader in frozen exe

    backend = AsteriaBackend()
    if not (backend.web_dir / "index.html").is_file():
        if sys.stderr:
            print(f"CHECK_FAIL missing_web_index web_dir={backend.web_dir}", file=sys.stderr)
        return 1

    server = AsteriaServer(backend=backend, port=0)
    server.start()
    try:
        for route in (
            "/",
            "/styles/tokens.css",
            "/styles/asteria-ui.css",
            "/styles/app.css",
            "/js/theme-engine.js",
            "/overlay.html",
            "/styles/overlay.css",
            "/js/overlay.js",
            "/api/bootstrap",
            "/api/live",
            "/api/profile",
            "/api/diagnostics",
            "/api/discord-rpc",
            "/api/overlay",
            "/api/background",
            "/api/update",
            "/api/overlay/snapshot?preview=1",
        ):
            try:
                with urllib.request.urlopen(f"{server.base_url}{route}", timeout=30) as resp:
                    if resp.status != 200:
                        if sys.stderr:
                            print(f"CHECK_FAIL route={route} status={resp.status}", file=sys.stderr)
                        return 1
            except Exception as exc:
                if sys.stderr:
                    print(f"CHECK_FAIL route={route} error={exc}", file=sys.stderr)
                return 1
        if sys.stdout:
            frozen = bool(getattr(sys, "frozen", False))
            print(f"CHECK_OK url={server.base_url} assets_online={backend.assets.online_loaded} frozen={frozen}")
        return 0
    finally:
        server.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} — Valorant Companion")
    parser.add_argument("--web", action="store_true", help="Open in default browser instead of native desktop window.")
    parser.add_argument("--port", type=int, default=0, help="Local port to bind (0 = ephemeral free port).")
    parser.add_argument("--check", action="store_true", help="Run non-blocking smoke check and exit.")
    parser.add_argument(
        "--background",
        "--minimized",
        dest="background",
        action="store_true",
        help="Start hidden in the Windows system tray (background mode).",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Show the main window on startup even when start_minimized is enabled.",
    )
    parser.add_argument(
        "--allow-multiple",
        action="store_true",
        help="Bypass the single-instance lock (for debugging).",
    )
    args = parser.parse_args()

    if args.check:
        return run_self_check()

    single_instance: SingleInstanceGuard | None = None
    if not args.web and not args.allow_multiple:
        single_instance = SingleInstanceGuard()
        if not single_instance.acquire():
            if not args.background:
                single_instance.notify_existing_instance()
            return 0

    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AsteriaTracker.Desktop.1")
        except Exception:
            pass

    ico_path, _ = ensure_assets_icons(get_resource_root() / "web" / "assets")
    backend = AsteriaBackend()
    server = AsteriaServer(backend=backend, port=args.port)
    server.start()

    if args.web:
        backend.start_background_services(start_tray=False)
        if sys.stdout:
            print(f"{APP_NAME} corriendo en {server.base_url} (Ctrl+C para cerrar)")
        webbrowser.open(server.base_url)
        try:
            import time
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            server.stop()
            return 0

    try:
        import webview

        webview_storage = get_app_data_dir() / "webview2"
        webview_storage.mkdir(parents=True, exist_ok=True)

        init_settings = load_settings(backend.settings_path)
        window_api = WindowApi(backend=backend)
        backend.set_ui_sync_callback(window_api.notify_js_settings_synced)
        backend.background.bind_handlers(
            on_show_window=window_api.show_from_background,
            on_hide_window=window_api.hide_to_background,
            on_quit_app=window_api.quit_app,
            is_window_visible=window_api.is_visible,
            icon_path=ico_path,
        )
        backend.start_background_services(start_tray=True)

        start_in_background = should_start_in_background(
            init_settings,
            cli_background=bool(args.background),
            cli_show=bool(args.show),
            tray_active=backend.background.is_tray_active(),
        )
        window_api.set_initial_hidden(start_in_background)
        if start_in_background:
            backend.background.set_window_hidden(True, notify_first_time=False)

        window = webview.create_window(
            APP_NAME,
            url=server.base_url,
            width=1380,
            height=880,
            min_size=(MAIN_MIN_WIDTH, MAIN_MIN_HEIGHT),
            background_color="#000000",
            frameless=True,
            easy_drag=False,
            resizable=True,
            hidden=start_in_background,
            text_select=True,
            js_api=window_api,
        )
        window_api.attach(window)
        backend.updater.set_exit_handler(window_api.quit_app)

        # Secondary external WebView2 window for Vanguard-safe click-through In-Game Overlay
        overlay_window = webview.create_window(
            backend.overlay.OVERLAY_WINDOW_TITLE,
            url=f"{server.base_url}/overlay.html",
            width=364,
            height=324,
            x=18,
            y=18,
            frameless=True,
            easy_drag=False,
            resizable=False,
            shadow=False,
            focus=False,
            on_top=True,
            transparent=False,
            background_color="#0B0B0E",
            hidden=True,
            text_select=False,
            js_api=backend.overlay.create_window_api(),
        )
        backend.overlay.attach_window(overlay_window)
        try:
            webview.start(
                gui="edgechromium",
                icon=str(ico_path),
                storage_path=str(webview_storage),
                private_mode=False,
            )
        except TypeError:
            try:
                webview.start(gui="edgechromium", icon=str(ico_path))
            except TypeError:
                webview.start(gui="edgechromium")
    finally:
        server.stop()
        if single_instance is not None:
            single_instance.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
