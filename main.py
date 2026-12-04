"""Desktop entrypoint for Asteria Tracker."""

from __future__ import annotations

import argparse
import ctypes
import sys
import urllib.request
import webbrowser
from typing import Any

from asteria import APP_NAME
from asteria.config import get_app_data_dir, get_resource_root
from asteria.icon_gen import ensure_assets_icons
from asteria.server import AsteriaBackend, AsteriaServer
from asteria.window_resize import Win32WindowResizer

MAIN_MIN_WIDTH = 860
MAIN_MIN_HEIGHT = 560


class WindowApi:
    """Minimal pywebview JS bridge exposing native controls, frameless resize, and Discord RPC sync."""

    def __init__(
        self,
        backend: AsteriaBackend | None = None,
        resizer: Win32WindowResizer | None = None,
    ) -> None:
        self._window: Any = None
        self._backend: AsteriaBackend | None = backend
        self._resizer: Win32WindowResizer = resizer or Win32WindowResizer()
        self._maximized: bool = False

    def attach(self, window: Any) -> None:
        self._window = window
        events = getattr(window, "events", None)
        if events is not None:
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
                events.closed += self._on_closing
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

    def _on_maximized(self) -> None:
        self._maximized = True
        self._resizer.end()
        self._notify_js_maximized(True)

    def _on_restored(self) -> None:
        self._maximized = False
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

    def _on_closing(self) -> None:
        if self._backend is not None:
            try:
                self._backend.shutdown()
            except Exception:
                pass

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

    def minimize(self) -> bool:
        if self._window is None:
            return False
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

    def close(self) -> bool:
        if self._window is None:
            return False
        self._on_closing()
        self._window.destroy()
        return True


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
            "/overlay.html",
            "/styles/overlay.css",
            "/js/overlay.js",
            "/api/bootstrap",
            "/api/live",
            "/api/profile",
            "/api/diagnostics",
            "/api/discord-rpc",
            "/api/overlay",
            "/api/update",
            "/api/overlay/snapshot?preview=1",
        ):
            with urllib.request.urlopen(f"{server.base_url}{route}", timeout=20) as resp:
                if resp.status != 200:
                    if sys.stderr:
                        print(f"CHECK_FAIL route={route} status={resp.status}", file=sys.stderr)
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
    args = parser.parse_args()

    if args.check:
        return run_self_check()

    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AsteriaTracker.Desktop.1")
        except Exception:
            pass

    backend = AsteriaBackend()
    backend.start_background_services()
    ico_path, _ = ensure_assets_icons(get_resource_root() / "web" / "assets")
    server = AsteriaServer(backend=backend, port=args.port)
    server.start()

    if args.web:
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

    import webview

    webview_storage = get_app_data_dir() / "webview2"
    webview_storage.mkdir(parents=True, exist_ok=True)

    window_api = WindowApi(backend=backend)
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
        text_select=True,
        js_api=window_api,
    )
    window_api.attach(window)
    backend.updater.set_exit_handler(window_api.close)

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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
