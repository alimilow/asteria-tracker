"""Local loopback HTTP server powering Asteria Tracker's UI and REST API."""

from __future__ import annotations

import json
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import APP_NAME, __version__
from .assets_service import AssetsService
from .background_manager import BackgroundManager
from .config import add_recent_search, get_resource_root, load_settings, update_settings
from .demo_data import get_demo_live, get_demo_profile, get_demo_search_player
from .discord_rpc import DiscordRPCManager
from .henrik_client import HenrikApiError, HenrikClient
from .icon_gen import ensure_assets_icons
from .overlay_manager import OverlayManager
from .riot_client import RiotLocalClient
from .updater import UpdateManager


_OVERLAY_SETTING_KEYS = {
    "overlay_enabled",
    "overlay_mode",
    "overlay_compact_team",
    "overlay_hotkey",
    "overlay_team_hotkey",
    "overlay_position",
    "overlay_opacity",
    "overlay_only_when_focused",
    "overlay_auto_show_in_match",
    "overlay_compact_width",
    "overlay_board_width",
    "language",
    "color_scheme",
    "seed_color",
    "demo_scenario",
    "demo_rank_tier",
    "reveal_hidden_names",
}

_BACKGROUND_SETTING_KEYS = {
    "run_in_background",
    "minimize_to_tray",
    "start_with_windows",
    "start_minimized",
    "language",
    "overlay_enabled",
    "discord_rpc_enabled",
    "theme_mode",
    "color_scheme",
    "seed_color",
}


def _resolve_ui_accent(settings: dict[str, Any]) -> str:
    if settings.get("color_scheme") == "accent":
        raw = str(settings.get("seed_color") or "#DF4B50").strip()
        return "#DF4B50" if raw.upper() == "#5B8CFF" else raw
    return "#DF4B50"


class AsteriaBackend:
    """Coordinates configuration, Valorant assets, read-only Riot sync, HenrikDev, Discord RPC, Overlay, and demo fallback."""

    def __init__(
        self,
        web_dir: Path | str | None = None,
        settings_path: Path | str | None = None,
        *,
        start_discord_rpc: bool = False,
        discord_presence_factory: Any = None,
        start_overlay: bool = False,
        overlay_win32_adapter: Any = None,
        start_tray: bool = False,
        tray_adapter: Any = None,
        startup_registry: Any = None,
        updater: UpdateManager | None = None,
    ) -> None:
        self.root_dir = get_resource_root()
        self.web_dir = Path(web_dir) if web_dir else (self.root_dir / "web")
        self.settings_path = settings_path
        self.assets = AssetsService()
        self.henrik = HenrikClient(self.assets)
        self.riot = RiotLocalClient(self.assets, henrik=self.henrik)
        ico_path, _ = ensure_assets_icons(self.web_dir / "assets")
        self._ui_sync_cb: Any = None

        init_settings = load_settings(self.settings_path)
        self.discord_rpc = DiscordRPCManager(
            enabled=bool(init_settings.get("discord_rpc_enabled", False)),
            show_rank_score=bool(init_settings.get("discord_rpc_show_rank_score", True)),
            live_poller=self._poll_real_live_for_rpc,
            is_valorant_running=lambda: self.riot.is_valorant_running(),
            presence_factory=discord_presence_factory,
        )
        accent_color = _resolve_ui_accent(init_settings)
        self.overlay = OverlayManager(
            enabled=bool(init_settings.get("overlay_enabled", False)),
            mode=str(init_settings.get("overlay_mode", "compact")),
            hotkey=str(init_settings.get("overlay_hotkey", "alt+x")),
            team_hotkey=str(init_settings.get("overlay_team_hotkey", "alt+c")),
            position=str(init_settings.get("overlay_position", "top-right")),
            opacity=int(init_settings.get("overlay_opacity", 88)),
            only_when_focused=bool(init_settings.get("overlay_only_when_focused", True)),
            auto_show_in_match=bool(init_settings.get("overlay_auto_show_in_match", True)),
            compact_width=int(init_settings.get("overlay_compact_width", 364)),
            board_width=int(init_settings.get("overlay_board_width", 784)),
            compact_team=str(init_settings.get("overlay_compact_team", "enemy")),
            language=str(init_settings.get("language", "es")),
            accent_color=accent_color,
            live_poller=self._poll_real_live_for_rpc,
            preview_provider=self._build_overlay_preview_live,
            on_size_changed=self._persist_overlay_size,
            on_compact_team_changed=self._persist_overlay_compact_team,
            win32_adapter=overlay_win32_adapter,
        )
        self.updater = updater or UpdateManager(
            auto_check=bool(init_settings.get("auto_check_updates", True)),
        )
        self.background = BackgroundManager(
            run_in_background=bool(init_settings.get("run_in_background", True)),
            minimize_to_tray=bool(init_settings.get("minimize_to_tray", False)),
            start_with_windows=bool(init_settings.get("start_with_windows", False)),
            start_minimized=bool(init_settings.get("start_minimized", False)),
            language=str(init_settings.get("language", "es")),
            overlay_enabled=bool(init_settings.get("overlay_enabled", False)),
            discord_rpc_enabled=bool(init_settings.get("discord_rpc_enabled", False)),
            theme_mode=str(init_settings.get("theme_mode", "dark")),
            accent_color=accent_color,
            icon_path=ico_path,
            tray_adapter=tray_adapter,
            startup_registry=startup_registry,
        )
        self.background.bind_handlers(
            on_toggle_overlay=self._tray_toggle_overlay,
            on_toggle_discord_rpc=self._tray_toggle_discord_rpc,
        )
        if start_discord_rpc and init_settings.get("discord_rpc_enabled", False):
            self.discord_rpc.start()
        if start_overlay:
            self.overlay.start()
        if start_tray:
            self.background.start()

    def set_ui_sync_callback(self, callback: Any) -> None:
        self._ui_sync_cb = callback

    def _notify_ui_sync(self) -> None:
        cb = self._ui_sync_cb
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _tray_toggle_overlay(self) -> None:
        settings = load_settings(self.settings_path)
        self.save_settings({"overlay_enabled": not bool(settings.get("overlay_enabled", False))})
        self._notify_ui_sync()

    def _tray_toggle_discord_rpc(self) -> None:
        settings = load_settings(self.settings_path)
        self.save_settings({"discord_rpc_enabled": not bool(settings.get("discord_rpc_enabled", False))})
        self._notify_ui_sync()

    def _persist_overlay_size(self, mode: str, width: int) -> None:
        key = "overlay_board_width" if mode == "board" else "overlay_compact_width"
        update_settings({key: int(width)}, self.settings_path)

    def _persist_overlay_compact_team(self, team: str) -> None:
        update_settings({"overlay_compact_team": str(team)}, self.settings_path)

    def _poll_real_live_for_rpc(self) -> dict[str, Any] | None:
        """Read-only Riot Client state poll shared by Discord RPC, In-Game Overlay, and Tray."""
        settings = load_settings(self.settings_path)
        live = self.riot.get_live_match(settings)
        self.background.update_live_state(live)
        return live

    def _build_overlay_preview_live(self) -> dict[str, Any]:
        """Provide Preview Mode demo match payload for live Overlay previewing."""
        settings = load_settings(self.settings_path)
        self.assets.ensure_loaded()
        scenario = str(settings.get("demo_scenario") or "ingame")
        demo_tier = int(settings.get("demo_rank_tier", 26))
        reveal_hidden = bool(settings.get("reveal_hidden_names", True))
        return get_demo_live(scenario, demo_tier, self.assets, reveal_hidden_names=reveal_hidden)

    def start_background_services(self, *, start_tray: bool = True) -> None:
        """Start optional background integrations (System Tray, Discord RPC, In-Game Overlay, and Auto-Updater)."""
        settings = load_settings(self.settings_path)
        self.assets.ensure_loaded()
        self.assets.start_media_prefetch()
        if start_tray:
            self.background.start()
        if settings.get("discord_rpc_enabled", False):
            self.discord_rpc.start()
        self.overlay.start()
        self.updater.start_background_check(delay_seconds=3.5)

    def shutdown(self) -> None:
        """Cleanly stop background services, remove tray icon, unregister overlay hotkey, and close Discord IPC."""
        self.background.shutdown()
        self.updater.stop()
        self.overlay.shutdown()
        self.discord_rpc.stop()

    def get_background_status(self) -> dict[str, Any]:
        return self.background.get_status()

    def hide_to_background(self) -> dict[str, Any]:
        ok = self.background.request_hide_window()
        return {"ok": ok, "background": self.get_background_status()}

    def quit_application(self) -> dict[str, Any]:
        ok = self.background.request_quit_app()
        return {"ok": ok, "background": self.get_background_status()}

    def get_update_status(self) -> dict[str, Any]:
        return self.updater.get_status()

    def check_for_updates(self, *, async_run: bool = True) -> dict[str, Any]:
        return self.updater.check_for_updates(async_run=async_run, silent=False)

    def download_update(self, *, async_run: bool = True) -> dict[str, Any]:
        return self.updater.download_update(async_run=async_run)

    def install_update(self) -> dict[str, Any]:
        return self.updater.install_and_restart()

    def open_release_page(self) -> bool:
        return self.updater.open_release_page()

    def get_discord_rpc_status(self) -> dict[str, Any]:
        return self.discord_rpc.get_status()

    def set_discord_rpc(self, enabled: bool, show_rank_score: bool) -> dict[str, Any]:
        return self.save_settings({
            "discord_rpc_enabled": bool(enabled),
            "discord_rpc_show_rank_score": bool(show_rank_score),
        })

    def get_overlay_status(self) -> dict[str, Any]:
        return self.overlay.get_status()

    def get_overlay_snapshot(self, *, preview_override: bool = False) -> dict[str, Any]:
        snap = self.overlay.build_snapshot()
        if preview_override and not snap.get("live"):
            snap["preview"] = True
            snap["preview_data"] = True
            snap["live"] = self._build_overlay_preview_live()
        return snap

    def set_overlay_preview(self, active: bool) -> dict[str, Any]:
        return self.overlay.set_preview(bool(active))

    def toggle_overlay_preview(self) -> dict[str, Any]:
        return self.overlay.toggle_preview()

    def set_overlay_recording(self, recording: bool) -> dict[str, Any]:
        return self.overlay.set_hotkey_recording(bool(recording))

    def set_overlay_compact_team(self, team: str | None = None) -> dict[str, Any]:
        if team is None or not str(team).strip():
            self.overlay.cycle_compact_team()
            return self.get_overlay_status()
        return self.overlay.set_compact_team(str(team), persist=True)

    def get_bootstrap(self) -> dict[str, Any]:
        self.assets.ensure_loaded()
        settings = load_settings(self.settings_path)
        return {
            "app": {"name": APP_NAME, "version": __version__},
            "settings": settings,
            "diagnostics": self.riot.get_diagnostics(settings),
            "discord_rpc": self.get_discord_rpc_status(),
            "overlay": self.get_overlay_status(),
            "background": self.get_background_status(),
            "update": self.get_update_status(),
            "rank_tiers": self.assets.get_all_representative_tiers(),
        }

    def get_live(self, scenario_override: str | None = None) -> dict[str, Any]:
        settings = load_settings(self.settings_path)
        demo_mode = settings.get("demo_mode", "auto")
        scenario = scenario_override or settings.get("demo_scenario", "ingame")
        demo_tier = int(settings.get("demo_rank_tier", 26))
        reveal_hidden = bool(settings.get("reveal_hidden_names", True))

        if demo_mode == "demo":
            return get_demo_live(scenario, demo_tier, self.assets, reveal_hidden_names=reveal_hidden)

        live = self.riot.get_live_match(settings)
        self.discord_rpc.update_from_live(live)
        self.overlay.update_from_live(live)
        self.background.update_live_state(live)
        if live and (
            live.get("state") in ("INGAME", "PREGAME")
            or (live.get("state") == "MENUS" and scenario_override is None)
        ):
            return live

        if demo_mode == "live_only":
            if live:
                return live
            return {
                "source": "riot_local",
                "state": "OFFLINE",
                "demo_scenario": "",
                "match_id": "",
                "queue_id": "",
                "queue_label": "Sin conexión",
                "server_label": "Valorant cerrado",
                "map": self.assets.get_map("Ascent"),
                "score": {"ally": 0, "enemy": 0, "rounds": []},
                "ally_side": "",
                "enemy_side": "",
                "ally_avg_tier": self.assets.get_tier(0),
                "enemy_avg_tier": self.assets.get_tier(0),
                "ally_team": [],
                "enemy_team": [],
                "self_tier": 0,
                "status_message": "Abre Valorant y Riot Client para detectar automáticamente tu partida en vivo.",
            }

        return get_demo_live(scenario, demo_tier, self.assets, reveal_hidden_names=reveal_hidden)

    def get_profile(self, mode: str = "all", act: str = "latest") -> dict[str, Any]:
        settings = load_settings(self.settings_path)
        demo_mode = settings.get("demo_mode", "auto")
        demo_tier = int(settings.get("demo_rank_tier", 26))

        if demo_mode != "demo":
            riot_profile = self.riot.get_own_profile(settings, mode=mode, act=act)
            if riot_profile:
                return riot_profile

            riot_id = str(settings.get("player_riot_id") or "").strip()
            api_key = str(settings.get("henrik_api_key") or "").strip()
            if "#" in riot_id and api_key:
                name, tag = riot_id.split("#", 1)
                try:
                    return self.henrik.lookup_player(
                        name, tag, str(settings.get("region", "latam")), api_key, mode=mode, act=act
                    )
                except HenrikApiError:
                    pass

        return get_demo_profile(demo_tier, self.assets, mode=mode, act=act)

    def search_player(
        self,
        name: str,
        tag: str,
        region: str,
        mode: str = "all",
        act: str = "latest",
    ) -> dict[str, Any]:
        settings = load_settings(self.settings_path)
        clean_name = name.strip()
        clean_tag = tag.strip()
        if not clean_name or not clean_tag:
            raise ValueError("Ingresa un Riot ID válido con formato Nombre#TAG.")

        api_key = str(settings.get("henrik_api_key") or "").strip()
        if api_key:
            profile = self.henrik.lookup_player(clean_name, clean_tag, region, api_key, mode=mode, act=act)
        else:
            profile = get_demo_search_player(clean_name, clean_tag, region, self.assets, mode=mode, act=act)

        add_recent_search(
            profile["player"]["riot_id"],
            profile["player"]["region"],
            profile["rank"]["current_tier"],
            self.settings_path,
        )
        return profile

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        updated = update_settings(patch, self.settings_path)
        if patch and ("reveal_hidden_names" in patch or "henrik_api_key" in patch):
            self.riot.clear_match_cache()
        if patch and ("discord_rpc_enabled" in patch or "discord_rpc_show_rank_score" in patch):
            self.discord_rpc.configure(
                enabled=bool(updated.get("discord_rpc_enabled", False)),
                show_rank_score=bool(updated.get("discord_rpc_show_rank_score", True)),
                wait_timeout=0.35,
            )
        if patch and any(k in _OVERLAY_SETTING_KEYS for k in patch):
            accent_color = _resolve_ui_accent(updated)
            self.overlay.configure(
                enabled=bool(updated.get("overlay_enabled", False)),
                mode=str(updated.get("overlay_mode", "compact")),
                hotkey=str(updated.get("overlay_hotkey", "alt+x")),
                team_hotkey=str(updated.get("overlay_team_hotkey", "alt+c")),
                position=str(updated.get("overlay_position", "top-right")),
                opacity=int(updated.get("overlay_opacity", 88)),
                only_when_focused=bool(updated.get("overlay_only_when_focused", True)),
                auto_show_in_match=bool(updated.get("overlay_auto_show_in_match", True)),
                compact_width=int(updated.get("overlay_compact_width", 364)),
                board_width=int(updated.get("overlay_board_width", 784)),
                compact_team=str(updated.get("overlay_compact_team", "enemy")),
                language=str(updated.get("language", "es")),
                accent_color=accent_color,
            )
        if patch and any(k in _BACKGROUND_SETTING_KEYS for k in patch):
            self.background.configure(
                run_in_background=bool(updated.get("run_in_background", True)),
                minimize_to_tray=bool(updated.get("minimize_to_tray", False)),
                start_with_windows=bool(updated.get("start_with_windows", False)),
                start_minimized=bool(updated.get("start_minimized", False)),
                language=str(updated.get("language", "es")),
                overlay_enabled=bool(updated.get("overlay_enabled", False)),
                discord_rpc_enabled=bool(updated.get("discord_rpc_enabled", False)),
                theme_mode=str(updated.get("theme_mode", "dark")),
                accent_color=_resolve_ui_accent(updated),
                sync_startup=("start_with_windows" in patch or "start_minimized" in patch),
            )
        if patch and "auto_check_updates" in patch:
            self.updater.configure(auto_check=bool(updated.get("auto_check_updates", True)))
        return {
            "settings": updated,
            "diagnostics": self.riot.get_diagnostics(updated),
            "discord_rpc": self.get_discord_rpc_status(),
            "overlay": self.get_overlay_status(),
            "background": self.get_background_status(),
            "update": self.get_update_status(),
        }

    def refresh_caches(self) -> dict[str, Any]:
        self.riot.clear_runtime_cache()
        self.henrik.clear_cache()
        if self.assets.online_loaded:
            self.assets.refresh_async()
        else:
            self.assets.ensure_loaded(force_refresh=True)
        return {"ok": True}


class AsteriaServer:
    """Embedded HTTP server bound strictly to 127.0.0.1."""

    def __init__(self, backend: AsteriaBackend | None = None, host: str = "127.0.0.1", port: int = 0) -> None:
        self.backend = backend or AsteriaBackend()
        self.host = host
        self._server = ThreadingHTTPServer((host, port), self._make_handler())
        self.port = int(self._server.server_address[1])
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="AsteriaHTTP")
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self.backend.shutdown()

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        backend = self.backend
        web_dir = backend.web_dir.resolve()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return  # Keep terminal output quiet and clean

            def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}

            def _serve_static(self, rel_path: str) -> None:
                clean = rel_path.lstrip("/") or "index.html"
                if clean == "favicon.ico":
                    clean = "assets/asteria.ico"
                target = (web_dir / clean).resolve()
                if not str(target).startswith(str(web_dir)) or not target.is_file():
                    self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                    return
                mime, _ = mimetypes.guess_type(str(target))
                if target.suffix == ".js":
                    mime = "application/javascript; charset=utf-8"
                elif target.suffix == ".css":
                    mime = "text/css; charset=utf-8"
                elif target.suffix == ".html":
                    mime = "text/html; charset=utf-8"
                elif target.suffix == ".svg":
                    mime = "image/svg+xml"
                elif target.suffix == ".ico":
                    mime = "image/x-icon"
                data = target.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)
                try:
                    if path == "/api/bootstrap":
                        self._send_json(backend.get_bootstrap())
                    elif path == "/api/live":
                        scen = (qs.get("scenario") or [None])[0]
                        self._send_json(backend.get_live(scen))
                    elif path == "/api/profile":
                        mode = (qs.get("mode") or ["all"])[0]
                        act = (qs.get("act") or ["latest"])[0]
                        self._send_json(backend.get_profile(mode=mode, act=act))
                    elif path == "/api/search":
                        name = (qs.get("name") or [""])[0]
                        tag = (qs.get("tag") or [""])[0]
                        region = (qs.get("region") or ["latam"])[0]
                        mode = (qs.get("mode") or ["all"])[0]
                        act = (qs.get("act") or ["latest"])[0]
                        self._send_json(backend.search_player(name, tag, region, mode=mode, act=act))
                    elif path == "/api/diagnostics":
                        settings = load_settings(backend.settings_path)
                        self._send_json(backend.riot.get_diagnostics(settings))
                    elif path == "/api/discord-rpc":
                        self._send_json(backend.get_discord_rpc_status())
                    elif path == "/api/overlay":
                        self._send_json(backend.get_overlay_status())
                    elif path == "/api/background":
                        self._send_json(backend.get_background_status())
                    elif path == "/api/update":
                        self._send_json(backend.get_update_status())
                    elif path == "/api/overlay/snapshot":
                        prev_flag = (qs.get("preview") or ["0"])[0] in ("1", "true", "yes")
                        self._send_json(backend.get_overlay_snapshot(preview_override=prev_flag))
                    elif path == "/api/media":
                        media_url = (qs.get("url") or [""])[0]
                        data, mime, status = backend.assets.get_cached_media(media_url)
                        if status == "invalid":
                            self._send_json({"error": "URL de recurso no permitida"}, HTTPStatus.BAD_REQUEST)
                        elif data is not None:
                            self.send_response(HTTPStatus.OK)
                            self.send_header("Content-Type", mime or "image/png")
                            self.send_header("Cache-Control", "public, max-age=604800")
                            self.send_header("Content-Length", str(len(data)))
                            self.end_headers()
                            self.wfile.write(data)
                        else:
                            self.send_response(HTTPStatus.FOUND)
                            self.send_header("Location", media_url)
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                    elif not path.startswith("/api/"):
                        self._serve_static(path)
                    else:
                        self._send_json({"error": "Endpoint no encontrado"}, HTTPStatus.NOT_FOUND)
                except (ValueError, HenrikApiError) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"error": f"Error interno: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                try:
                    body = self._read_json_body()
                    if path == "/api/settings":
                        self._send_json(backend.save_settings(body))
                    elif path == "/api/overlay/preview":
                        if "active" in body:
                            st = backend.set_overlay_preview(bool(body.get("active")))
                        else:
                            st = backend.toggle_overlay_preview()
                        self._send_json({"overlay": st})
                    elif path == "/api/overlay/recording":
                        st = backend.set_overlay_recording(bool(body.get("recording", False)))
                        self._send_json({"overlay": st})
                    elif path == "/api/overlay/team":
                        st = backend.set_overlay_compact_team(body.get("team") if "team" in body else None)
                        self._send_json({"overlay": st})
                    elif path == "/api/background/hide":
                        self._send_json(backend.hide_to_background())
                    elif path == "/api/background/quit":
                        self._send_json(backend.quit_application())
                    elif path == "/api/update/check":
                        st = backend.check_for_updates(async_run=True)
                        self._send_json({"update": st})
                    elif path == "/api/update/download":
                        st = backend.download_update(async_run=True)
                        self._send_json({"update": st})
                    elif path == "/api/update/install":
                        self._send_json(backend.install_update())
                    elif path == "/api/update/open-release":
                        self._send_json({"ok": backend.open_release_page()})
                    elif path == "/api/test-henrik":
                        ok, msg = backend.henrik.test_key(str(body.get("api_key") or ""))
                        self._send_json({"ok": ok, "message": msg})
                    elif path == "/api/refresh":
                        self._send_json(backend.refresh_caches())
                    else:
                        self._send_json({"error": "Endpoint no encontrado"}, HTTPStatus.NOT_FOUND)
                except Exception as exc:
                    self._send_json({"error": f"Error en petición: {exc}"}, HTTPStatus.BAD_REQUEST)

        return Handler
