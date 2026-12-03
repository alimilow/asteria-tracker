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


class WindowApi:
    """Minimal pywebview JS bridge exposing native controls and Discord RPC sync."""

    def __init__(self, backend: AsteriaBackend | None = None) -> None:
        self._window: Any = None
        self._backend: AsteriaBackend | None = backend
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

    def _on_maximized(self) -> None:
        self._maximized = True

    def _on_restored(self) -> None:
        self._maximized = False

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
        for route in ("/", "/styles/tokens.css", "/api/bootstrap", "/api/live", "/api/profile", "/api/diagnostics", "/api/discord-rpc"):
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
        min_size=(1024, 680),
        background_color="#000000",
        frameless=True,
        easy_drag=False,
        resizable=True,
        text_select=True,
        js_api=window_api,
    )
    window_api.attach(window)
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
