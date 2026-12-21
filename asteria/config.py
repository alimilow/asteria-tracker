"""Thread-safe configuration persistence for Asteria Tracker."""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

from .overlay_manager import (
    DEFAULT_BOARD_WIDTH,
    DEFAULT_COMPACT_WIDTH,
    clamp_overlay_width,
    normalize_hotkey,
)

_LOCK = threading.RLock()

DEFAULT_SETTINGS: dict[str, Any] = {
    "language": "es",
    "theme_mode": "dark",
    "color_scheme": "monochrome",
    "dynamic_rank_color": False,
    "seed_color": "#9A82DB",
    "riot_sync_enabled": True,
    "reveal_hidden_names": True,
    "discord_rpc_enabled": False,
    "discord_rpc_show_rank_score": True,
    "overlay_enabled": False,
    "overlay_mode": "compact",
    "overlay_compact_team": "enemy",
    "overlay_hotkey": "alt+x",
    "overlay_team_hotkey": "alt+c",
    "overlay_position": "top-right",
    "overlay_opacity": 88,
    "overlay_only_when_focused": True,
    "overlay_auto_show_in_match": True,
    "overlay_compact_width": DEFAULT_COMPACT_WIDTH,
    "overlay_board_width": DEFAULT_BOARD_WIDTH,
    "run_in_background": True,
    "minimize_to_tray": False,
    "start_with_windows": False,
    "start_minimized": False,
    "auto_check_updates": True,
    "region": "auto",
    "henrik_api_key": "",
    "player_riot_id": "",
    "demo_mode": "auto",
    "demo_scenario": "ingame",
    "demo_rank_tier": 26,
    "recent_searches": [],
    "pinned_scout": [],
}

VALID_LANGUAGES = {"es", "en"}
VALID_COLOR_SCHEMES = {"monochrome", "accent"}
VALID_REGIONS = {"auto", "latam", "na", "br", "eu", "ap", "kr"}
VALID_THEME_MODES = {"dark", "light"}
VALID_DEMO_MODES = {"auto", "demo", "live_only"}
VALID_DEMO_SCENARIOS = {"ingame", "deathmatch", "pregame", "menus"}
VALID_OVERLAY_MODES = {"compact", "board"}
VALID_OVERLAY_COMPACT_TEAMS = {"enemy", "ally", "both"}
VALID_OVERLAY_HOTKEYS = {"alt+x", "alt+z", "ctrl+shift+o", "f9"}
VALID_OVERLAY_POSITIONS = {"top-left", "top-right", "center"}


def get_resource_root() -> Path:
    """Return base directory containing bundled static resources (source tree or PyInstaller _MEIPASS)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


def get_app_data_dir() -> Path:
    """Return persistent directory for Asteria Tracker settings and caches."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata) / "AsteriaTracker"
    else:
        base = Path(__file__).resolve().parent.parent / "data"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_settings_path(custom_path: Path | str | None = None) -> Path:
    """Return path to settings.json."""
    if custom_path is not None:
        p = Path(custom_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return get_app_data_dir() / "settings.json"


def _sanitize_settings(raw: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(DEFAULT_SETTINGS)
    for k, v in raw.items():
        if k in merged:
            merged[k] = v

    if merged["language"] not in VALID_LANGUAGES:
        merged["language"] = "es"
    if merged["theme_mode"] not in VALID_THEME_MODES:
        merged["theme_mode"] = "dark"
    if merged["color_scheme"] not in VALID_COLOR_SCHEMES:
        merged["color_scheme"] = "monochrome"
    if merged["region"] not in VALID_REGIONS:
        merged["region"] = "auto"
    if merged["demo_mode"] not in VALID_DEMO_MODES:
        merged["demo_mode"] = "auto"
    if merged["demo_scenario"] not in VALID_DEMO_SCENARIOS:
        merged["demo_scenario"] = "ingame"
    if merged["overlay_mode"] not in VALID_OVERLAY_MODES:
        merged["overlay_mode"] = "compact"
    if merged["overlay_compact_team"] not in VALID_OVERLAY_COMPACT_TEAMS:
        merged["overlay_compact_team"] = "enemy"
    merged["overlay_hotkey"] = normalize_hotkey(merged.get("overlay_hotkey"), fallback="alt+x")
    merged["overlay_team_hotkey"] = normalize_hotkey(merged.get("overlay_team_hotkey"), fallback="alt+c")
    if merged["overlay_team_hotkey"] == merged["overlay_hotkey"]:
        merged["overlay_team_hotkey"] = "alt+c" if merged["overlay_hotkey"] != "alt+c" else "alt+v"
    if merged["overlay_position"] not in VALID_OVERLAY_POSITIONS:
        merged["overlay_position"] = "top-right"

    merged["dynamic_rank_color"] = False
    merged["riot_sync_enabled"] = True
    merged["reveal_hidden_names"] = bool(merged.get("reveal_hidden_names", True))
    merged["discord_rpc_enabled"] = bool(merged.get("discord_rpc_enabled", False))
    merged["discord_rpc_show_rank_score"] = bool(merged.get("discord_rpc_show_rank_score", True))
    merged["overlay_enabled"] = bool(merged.get("overlay_enabled", False))
    merged["overlay_only_when_focused"] = bool(merged.get("overlay_only_when_focused", True))
    merged["overlay_auto_show_in_match"] = bool(merged.get("overlay_auto_show_in_match", True))
    merged["run_in_background"] = bool(merged.get("run_in_background", True))
    merged["minimize_to_tray"] = bool(merged.get("minimize_to_tray", False))
    merged["start_with_windows"] = bool(merged.get("start_with_windows", False))
    merged["start_minimized"] = bool(merged.get("start_minimized", False))
    merged["auto_check_updates"] = bool(merged.get("auto_check_updates", True))

    try:
        ov_opacity = int(merged.get("overlay_opacity", 88))
    except (TypeError, ValueError):
        ov_opacity = 88
    merged["overlay_opacity"] = max(50, min(100, ov_opacity))
    merged["overlay_compact_width"] = clamp_overlay_width("compact", merged.get("overlay_compact_width"))
    merged["overlay_board_width"] = clamp_overlay_width("board", merged.get("overlay_board_width"))

    seed = str(merged.get("seed_color") or "#9A82DB").strip()
    if not (seed.startswith("#") and len(seed) in (4, 7)):
        seed = "#9A82DB"
    merged["seed_color"] = seed

    try:
        tier = int(merged.get("demo_rank_tier", 26))
    except (TypeError, ValueError):
        tier = 26
    merged["demo_rank_tier"] = max(0, min(27, tier))

    merged["henrik_api_key"] = str(merged.get("henrik_api_key") or "").strip()
    merged["player_riot_id"] = str(merged.get("player_riot_id") or "").strip()

    if not isinstance(merged.get("recent_searches"), list):
        merged["recent_searches"] = []
    else:
        merged["recent_searches"] = merged["recent_searches"][:8]

    if not isinstance(merged.get("pinned_scout"), list):
        merged["pinned_scout"] = []
    else:
        merged["pinned_scout"] = merged["pinned_scout"][:10]

    return merged


def load_settings(settings_path: Path | str | None = None) -> dict[str, Any]:
    """Load settings from disk, returning sanitized defaults if missing."""
    path = get_settings_path(settings_path)
    with _LOCK:
        if not path.exists():
            return copy.deepcopy(DEFAULT_SETTINGS)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return _sanitize_settings(data)
        except (OSError, json.JSONDecodeError):
            pass
        return copy.deepcopy(DEFAULT_SETTINGS)


def save_settings(settings: dict[str, Any], settings_path: Path | str | None = None) -> dict[str, Any]:
    """Sanitize and atomically persist settings to disk."""
    path = get_settings_path(settings_path)
    with _LOCK:
        clean = _sanitize_settings(settings)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        return clean


def update_settings(patch: dict[str, Any], settings_path: Path | str | None = None) -> dict[str, Any]:
    """Apply a partial settings patch and persist it."""
    with _LOCK:
        current = load_settings(settings_path)
        for key, value in (patch or {}).items():
            if key in DEFAULT_SETTINGS:
                current[key] = value
        return save_settings(current, settings_path)


def add_recent_search(riot_id: str, region: str, tier_info: dict[str, Any] | None = None,
                      settings_path: Path | str | None = None) -> dict[str, Any]:
    """Record a player lookup in recent searches (up to 8 unique entries)."""
    with _LOCK:
        current = load_settings(settings_path)
        entry = {
            "riot_id": riot_id,
            "region": region,
            "tier_name": (tier_info or {}).get("name", ""),
            "tier_icon": (tier_info or {}).get("small_icon", "") or (tier_info or {}).get("large_icon", ""),
        }
        filtered = [x for x in current["recent_searches"]
                    if str(x.get("riot_id", "")).lower() != riot_id.lower()]
        current["recent_searches"] = [entry] + filtered[:7]
        return save_settings(current, settings_path)
