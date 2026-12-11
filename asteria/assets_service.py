"""Valorant static assets & metadata client backed by valorant-api.com."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .config import get_app_data_dir

VALORANT_API_BASE = "https://valorant-api.com/v1"
VALORANT_MEDIA_HOST = "media.valorant-api.com"
DEFAULT_TIER_EPISODE_UUID = "03621f52-342b-cf4e-4f86-9350a49c6d04"
DEFAULT_CLIENT_VERSION = "release-13.11-shipping-8-6022148"
CACHE_TTL_SECONDS = 86400
_MAX_MEDIA_BYTES = 4 * 1024 * 1024
_SHARED_API_UNREACHABLE_UNTIL: float = 0.0
_SHARED_API_LOCK = threading.Lock()

MODE_LABELS = {
    "all": "Todos",
    "competitive": "Competitivo",
    "unrated": "Normal",
    "swiftplay": "Swiftplay",
    "spikerush": "Spike Rush",
    "deathmatch": "Deathmatch",
    "hurm": "Team DM",
    "skirmish": "Escaramuza",
    "custom": "Personalizada",
    "premier": "Premier",
    "ggteam": "Escalada",
    "onefa": "Replicación",
    "snowball": "Pelea de Nieve",
    "aros": "Todo Aleatorio",
    "retake": "Retake",
    "knockout": "Knockout",
    "gauntlet": "Gauntlet",
    "newmap": "Mapa Nuevo",
    "shootingrange": "Campo de Tiro",
    "botmatch": "Entrenamiento",
}

FALLBACK_SEASONS = [
    ("9d85c932-4820-c060-09c3-668636d4df1b", "V26 · ACT II", "2026-03-04T00:00:00Z"),
    ("ce2783e8-44fc-dd48-3da3-33b5ba6c4a22", "V26 · ACT III", "2026-04-29T00:00:00Z"),
    ("4f0864e2-40af-28a4-de2c-0e9e64e75f23", "V26 · ACT IV", "2026-06-24T00:00:00Z"),
    ("8102cd81-43a0-d0d7-bd59-47b8fe9bed1b", "V26 · ACT V", "2026-08-19T00:00:00Z"),
    ("d816f426-48ea-f052-117f-9697a155b319", "V26 · ACT VI", "2026-10-14T00:00:00Z"),
]


def format_mode_display_label(mode_id: str, is_custom: bool = False) -> str:
    """Return a user-friendly Spanish display label for a canonical mode + custom flag."""
    base = MODE_LABELS.get(mode_id, mode_id.replace("_", " ").title() if mode_id else "Valorant")
    if is_custom and mode_id and mode_id != "custom":
        return f"Personalizada · {base}"
    return base


def normalize_mode(raw_mode: str | None) -> str:
    """Normalize any Valorant queue, mode name, or Unreal ModeID path to Asteria's canonical key."""
    m = str(raw_mode or "all").strip().lower()
    aliases = {
        "": "all",
        "todos": "all",
        "ranked": "competitive",
        "competitivo": "competitive",
        "normal": "unrated",
        "standard": "unrated",
        "estandar": "unrated",
        "estándar": "unrated",
        "teamdeathmatch": "hurm",
        "team deathmatch": "hurm",
        "team dm": "hurm",
        "tdm": "hurm",
        "dm": "deathmatch",
        "spike rush": "spikerush",
        "quickbomb": "spikerush",
        "escaramuza": "skirmish",
        "escaramuzas": "skirmish",
        "duel": "skirmish",
        "customgame": "custom",
        "custom game": "custom",
        "personalizada": "custom",
        "partida personalizada": "custom",
        "escalation": "ggteam",
        "escalada": "ggteam",
        "gungame": "ggteam",
        "gun game": "ggteam",
        "replication": "onefa",
        "replicacion": "onefa",
        "replicación": "onefa",
        "oneforall": "onefa",
        "one for all": "onefa",
        "snowballfight": "snowball",
        "snowball fight": "snowball",
        "pelea de nieve": "snowball",
        "pelea de bolas de nieve": "snowball",
        "all random one site": "aros",
        "allrandomonesite": "aros",
        "todo aleatorio": "aros",
        "todo aleatorio un sitio": "aros",
        "fortcollins": "retake",
        "dodgeball": "knockout",
        "gauntlet: glitched": "gauntlet",
        "abilitydraft": "gauntlet",
        "abilitydraftarena": "gauntlet",
        "new map": "newmap",
        "mapa nuevo": "newmap",
        "the range": "shootingrange",
        "range": "shootingrange",
        "practice": "shootingrange",
        "practica": "shootingrange",
        "práctica": "shootingrange",
        "campo de tiro": "shootingrange",
        "bot match": "botmatch",
        "npe": "botmatch",
        "npev2": "botmatch",
        "onboarding": "botmatch",
        "basic training": "botmatch",
        "entrenamiento": "botmatch",
        "tutorial": "botmatch",
    }
    if m in aliases:
        return aliases[m]
    if m in MODE_LABELS:
        return m
    # Substring / prefix matches for queue variants (e.g. skirmish1v1, skirmish2v2, skirmish_ascension)
    # and Unreal Engine ModeID paths (/Game/GameModes/...)
    if "skirmish" in m:
        return "skirmish"
    if "deathmatch/deathmatch" in m or "deathmatchgamemode" in m:
        return "deathmatch"
    if "hurm" in m or "teamdeathmatch" in m:
        return "hurm"
    if "swiftplay" in m:
        return "swiftplay"
    if "quickbomb" in m or "spikerush" in m:
        return "spikerush"
    if "gungame" in m or "escalation" in m:
        return "ggteam"
    if "oneforall" in m or "replication" in m:
        return "onefa"
    if "snowball" in m:
        return "snowball"
    if "/aros/" in m or "aros_gamemode" in m or "arosgamemode" in m:
        return "aros"
    if "fortcollins" in m or "retake" in m:
        return "retake"
    if "dodgeball" in m or "knockout" in m:
        return "knockout"
    if "abilitydraft" in m or "gauntlet" in m:
        return "gauntlet"
    if "shootingrange" in m:
        return "shootingrange"
    if "bottraining" in m or "newplayerexperience" in m or "npev2" in m:
        return "botmatch"
    if "custom" in m:
        return "custom"
    return "all"


def get_live_mode_meta(
    queue_id: str | None,
    mode_id: str | None = None,
    is_ffa_override: bool = False,
    provisioning_flow: str | None = None,
    map_id: str | None = None,
    is_custom: bool = False,
) -> dict[str, Any]:
    """Return layout, objective, round/side rules, and custom flag for any Valorant game mode."""
    raw_q = str(queue_id or "").strip().lower()
    raw_m = str(mode_id or "").strip().lower()
    raw_pf = str(provisioning_flow or "").strip().lower()
    raw_map = str(map_id or "").strip().lower()

    custom_flag = bool(
        is_custom
        or raw_pf == "customgame"
        or raw_q in ("custom", "customgame", "custom game", "personalizada")
    )

    def _pack(
        canonical: str,
        layout: str,
        has_sides: bool,
        has_rounds: bool,
        win_target: int,
        halftime_round: int,
        max_reg_rounds: int,
        objective_label: str,
    ) -> dict[str, Any]:
        return {
            "mode_id": canonical,
            "is_custom": custom_flag,
            "display_label": format_mode_display_label(canonical, custom_flag),
            "layout": layout,
            "has_sides": has_sides,
            "has_rounds": has_rounds,
            "win_target": win_target,
            "halftime_round": halftime_round,
            "max_reg_rounds": max_reg_rounds,
            "objective_label": objective_label,
        }

    # 1. Deathmatch (matchmade or custom)
    if (
        is_ffa_override
        or raw_q in ("deathmatch", "dm")
        or "deathmatch/deathmatch" in raw_m
        or "deathmatchgamemode" in raw_m
    ):
        return _pack("deathmatch", "ffa", False, False, 40, 0, 0, "Todos contra todos · Meta 40 bajas")

    # 2. Skirmish / Escaramuza (1v1, 2v2, 3v3, 5v5, Ascension — matchmade or custom)
    if (
        "skirmish" in raw_q
        or raw_q in ("escaramuza", "escaramuzas", "duel")
        or "skirmish" in raw_m
        or "/maps/duel/" in raw_map
    ):
        return _pack("skirmish", "rounds", False, True, 10, 0, 19, "Escaramuza · Primero a 10 rondas")

    # 3. Team Deathmatch (HURM — matchmade or custom)
    if (
        raw_q in ("hurm", "teamdeathmatch", "team deathmatch", "team dm", "tdm")
        or "hurm" in raw_m
        or "/maps/hurm/" in raw_map
    ):
        return _pack("hurm", "tdm", False, False, 100, 0, 0, "5v5 · Meta 100 bajas")

    # 4. Swiftplay (matchmade or custom)
    if raw_q == "swiftplay" or "swiftplay" in raw_m:
        return _pack("swiftplay", "rounds", True, True, 5, 4, 8, "5v5 · Primero a 5 rondas")

    # 5. Spike Rush (matchmade or custom)
    if raw_q in ("spikerush", "quickbomb", "spike rush") or "quickbomb" in raw_m:
        return _pack("spikerush", "rounds", True, True, 4, 3, 7, "5v5 · Primero a 4 rondas")

    # 6. Escalation (Gun Game)
    if raw_q in ("ggteam", "escalation", "escalada", "gungame", "gun game") or "gungame" in raw_m:
        return _pack("ggteam", "tdm", False, False, 12, 0, 0, "5v5 · Carrera de 12 niveles")

    # 7. Replication (One For All)
    if raw_q in ("onefa", "replication", "replicacion", "replicación", "oneforall") or "oneforall" in raw_m:
        return _pack("onefa", "rounds", True, True, 5, 4, 8, "5v5 · Primero a 5 rondas")

    # 8. Snowball Fight
    if raw_q in ("snowball", "snowballfight", "snowball fight") or "snowball" in raw_m:
        return _pack("snowball", "tdm", False, False, 50, 0, 0, "5v5 · Meta 50 bajas")

    # 9. All Random One Site (AROS)
    if raw_q in ("aros", "all random one site", "allrandomonesite") or "/aros/" in raw_m or "aros" in raw_m:
        return _pack("aros", "rounds", True, True, 5, 4, 8, "5v5 · Primero a 5 rondas")

    # 10. Retake (FortCollins)
    if raw_q in ("retake", "fortcollins") or "fortcollins" in raw_m:
        return _pack("retake", "rounds", True, True, 5, 4, 8, "Retake · Primero a 5 rondas")

    # 11. Knockout (Dodgeball)
    if raw_q in ("knockout", "dodgeball") or "dodgeball" in raw_m:
        return _pack("knockout", "rounds", False, True, 5, 0, 9, "Knockout · Primero a 5 rondas")

    # 12. Gauntlet: Glitched (AbilityDraft)
    if (
        raw_q in ("gauntlet", "gauntlet: glitched", "abilitydraft", "abilitydraftarena")
        or "abilitydraft" in raw_m
        or "/maps/abilitydraft/" in raw_map
    ):
        return _pack("gauntlet", "rounds", False, True, 5, 0, 9, "Gauntlet · Primero a 5 rondas")

    # 13. The Range (Shooting Range)
    if (
        raw_pf == "shootingrange"
        or raw_q in ("shootingrange", "range", "the range", "practice", "campo de tiro")
        or "shootingrange" in raw_m
        or "/maps/poveglia" in raw_map
    ):
        return _pack("shootingrange", "practice", False, False, 0, 0, 0, "Campo de tiro · Práctica libre")

    # 14. Basic Training / Onboarding / Bot Match
    if (
        raw_pf == "newplayerexperience"
        or raw_q in ("botmatch", "bot match", "npe", "npev2", "onboarding", "basic training", "entrenamiento")
        or "bottraining" in raw_m
        or "newplayerexperience" in raw_m
        or "npev2" in raw_m
        or "/maps/npev2/" in raw_map
    ):
        return _pack("botmatch", "practice", False, False, 0, 0, 0, "Entrenamiento · Partida con bots")

    # 15. Standard Custom Match (e.g. Custom Bomb / Standard 5v5 or solo custom)
    if custom_flag:
        return _pack("custom", "rounds", True, True, 13, 12, 24, "Personalizada · Primero a 13 rondas")

    # 16. Standard Matchmade modes (Competitive, Unrated, Premier, New Map)
    resolved = normalize_mode(raw_q)
    if resolved == "all":
        resolved = "unrated" if "bomb" in raw_m else "competitive"
    return _pack(resolved, "rounds", True, True, 13, 12, 24, "5v5 · Primero a 13 rondas")


def format_season_short(short_code: str | None) -> str:
    """Format compact season code like 'e11a6' into a readable act title."""
    raw = str(short_code or "").strip()
    if not raw:
        return ""
    m = re.match(r"^e(\d+)a(\d+)$", raw, flags=re.IGNORECASE)
    if m:
        return f"Ep {m.group(1)} · Acto {m.group(2)}"
    return raw.upper()

ROLE_TRANSLATIONS = {
    "Duelist": "Duelista",
    "Initiator": "Iniciador",
    "Controller": "Controlador",
    "Sentinel": "Centinela",
}

DIVISION_LABELS_ES = {
    "UNRANKED": "Sin rango",
    "IRON": "Hierro",
    "BRONZE": "Bronce",
    "SILVER": "Plata",
    "GOLD": "Oro",
    "PLATINUM": "Platino",
    "DIAMOND": "Diamante",
    "ASCENDANT": "Ascendente",
    "IMMORTAL": "Inmortal",
    "RADIANT": "Radiante",
}

RANK_SEED_COLORS = {
    "UNRANKED": "#7C83FD",
    "IRON": "#8E9099",
    "BRONZE": "#B8865B",
    "SILVER": "#9AA8B6",
    "GOLD": "#E8BA36",
    "PLATINUM": "#42B8C7",
    "DIAMOND": "#B388FF",
    "ASCENDANT": "#34C78A",
    "IMMORTAL": "#D94A7B",
    "RADIANT": "#F6D365",
}

FALLBACK_TIER_NAMES = {
    0: ("UNRANKED", "Sin rango", "7C83FDff"),
    3: ("IRON", "Hierro 1", "868986ff"),
    4: ("IRON", "Hierro 2", "868986ff"),
    5: ("IRON", "Hierro 3", "868986ff"),
    6: ("BRONZE", "Bronce 1", "a87b56ff"),
    7: ("BRONZE", "Bronce 2", "a87b56ff"),
    8: ("BRONZE", "Bronce 3", "a87b56ff"),
    9: ("SILVER", "Plata 1", "bbc2c4ff"),
    10: ("SILVER", "Plata 2", "bbc2c4ff"),
    11: ("SILVER", "Plata 3", "bbc2c4ff"),
    12: ("GOLD", "Oro 1", "eccf56ff"),
    13: ("GOLD", "Oro 2", "eccf56ff"),
    14: ("GOLD", "Oro 3", "eccf56ff"),
    15: ("PLATINUM", "Platino 1", "59a9b6ff"),
    16: ("PLATINUM", "Platino 2", "59a9b6ff"),
    17: ("PLATINUM", "Platino 3", "59a9b6ff"),
    18: ("DIAMOND", "Diamante 1", "b489c4ff"),
    19: ("DIAMOND", "Diamante 2", "b489c4ff"),
    20: ("DIAMOND", "Diamante 3", "b489c4ff"),
    21: ("ASCENDANT", "Ascendente 1", "6ae2afff"),
    22: ("ASCENDANT", "Ascendente 2", "6ae2afff"),
    23: ("ASCENDANT", "Ascendente 3", "6ae2afff"),
    24: ("IMMORTAL", "Inmortal 1", "bb3d65ff"),
    25: ("IMMORTAL", "Inmortal 2", "bb3d65ff"),
    26: ("IMMORTAL", "Inmortal 3", "bb3d65ff"),
    27: ("RADIANT", "Radiante", "ffffaaff"),
}

FALLBACK_MAPS = [
    ("1c18ab1f-420d-0d8b-71d0-77ad3c439115", "Corrode", "/Game/Maps/Rook/Rook"),
    ("7eaecc1b-4337-bbf6-6ab9-04b8f06b3319", "Ascent", "/Game/Maps/Ascent/Ascent"),
    ("2bee0dc9-4ffe-519b-1cbd-7fbe763a6047", "Haven", "/Game/Maps/Triad/Triad"),
    ("d960549e-485c-e861-8d71-aa9d1aed12a2", "Split", "/Game/Maps/Bonsai/Bonsai"),
    ("2c9d57ec-4431-9c5e-2939-8f9ef6dd5cba", "Bind", "/Game/Maps/Duality/Duality"),
    ("2fe4ed3a-450a-948b-6d6b-e89a78e680a9", "Lotus", "/Game/Maps/Jam/Jam"),
    ("92584fbe-486a-b1b2-9faa-39b0f486b498", "Sunset", "/Game/Maps/Juliett/Juliett"),
    ("224b0a95-48b9-f703-1bd8-67aca101a61f", "Abyss", "/Game/Maps/Infinity/Infinity"),
    ("fd267378-4d1d-484f-ff52-77821ed10dc2", "Pearl", "/Game/Maps/Pitt/Pitt"),
    ("e2ad5c54-4114-a870-9641-8ea21279579a", "Icebox", "/Game/Maps/Port/Port"),
    ("2fb9a4fd-47b8-4e7d-a969-74b4046ebd53", "Breeze", "/Game/Maps/Foxtrot/Foxtrot"),
    ("b529448b-4d60-346e-e89e-00a4c527a405", "Fracture", "/Game/Maps/Canyon/Canyon"),
    ("skirmish-a", "Skirmish A", "/Game/Maps/Duel/Duel_1/Skirmish_A"),
    ("skirmish-b", "Skirmish B", "/Game/Maps/Duel/Duel_2/Skirmish_B"),
    ("skirmish-c", "Skirmish C", "/Game/Maps/Duel/Duel_3/Skirmish_C"),
    ("skirmish-d", "Skirmish D", "/Game/Maps/Duel/Duel_Platform/Skirmish_D"),
    ("skirmish-e", "Skirmish E", "/Game/Maps/Duel/Duel_Heady/Skirmish_E"),
    ("hurm-alley", "District", "/Game/Maps/HURM/HURM_Alley/HURM_Alley"),
    ("hurm-bowl", "Kasbah", "/Game/Maps/HURM/HURM_Bowl/HURM_Bowl"),
    ("hurm-helix", "Drift", "/Game/Maps/HURM/HURM_Helix/HURM_Helix"),
    ("hurm-hightide", "Glitch", "/Game/Maps/HURM/HURM_HighTide/HURM_HighTide"),
    ("hurm-yard", "Piazza", "/Game/Maps/HURM/HURM_Yard/HURM_Yard"),
    ("gauntlet", "Gauntlet", "/Game/Maps/AbilityDraft/AbilityDraft"),
    ("summit", "Summit", "/Game/Maps/Plummet/Plummet"),
    ("range", "The Range", "/Game/Maps/Poveglia/Range"),
    ("range-v2", "The Range", "/Game/Maps/PovegliaV2/RangeV2"),
    ("npev2", "Basic Training", "/Game/Maps/NPEV2/NPEV2"),
]

FALLBACK_AGENTS = [
    ("e370fa57-4757-3604-3648-499e1f642d3f", "Gekko", "Iniciador"),
    ("dade69b4-4f5a-8528-247b-219e5a1facd6", "Fade", "Iniciador"),
    ("5f8d3a7f-467b-97f3-062c-13acf203c006", "Breach", "Iniciador"),
    ("cc8b64c8-4b25-4ff9-6e7f-37b4da43d235", "Deadlock", "Centinela"),
    ("b444168c-4e35-8076-db47-ef9bf368f384", "Tejo", "Iniciador"),
    ("f94c3b30-42be-e959-889c-5aa313dba261", "Raze", "Duelista"),
    ("22697a3d-45bf-8dd7-4fec-84a9e28c69d7", "Chamber", "Centinela"),
    ("601dbbe7-43ce-be57-2a40-4abd24953621", "KAY/O", "Iniciador"),
    ("6f2a04ca-43e0-be17-7f36-b3908627744d", "Skye", "Iniciador"),
    ("117ed9e3-49f3-6512-3ccf-0cada7e3823b", "Cypher", "Centinela"),
    ("320b2a48-4d9b-a075-30f1-1f93a9b638fa", "Sova", "Iniciador"),
    ("7c8a4701-4de6-9355-b254-e09bc2a34b72", "Miks", "Controlador"),
    ("1e58de9c-4950-5125-93e9-a0aee9f98746", "Killjoy", "Centinela"),
    ("95b78ed7-4637-86d9-7e41-71ba8c293152", "Harbor", "Controlador"),
    ("efba5359-4016-a1e5-7626-b1ae76895940", "Vyse", "Centinela"),
    ("707eab51-4836-f488-046a-cda6bf494859", "Viper", "Controlador"),
    ("ddd5a15c-4fbe-42fa-3789-11a55ca5ee04", "Hush", "Duelista"),
    ("eb93336a-449b-9c1b-0a54-a891f7921d69", "Phoenix", "Duelista"),
    ("92eeef5d-43b5-1d4a-8d03-b3927a09034b", "Veto", "Centinela"),
    ("41fb69c1-4189-7b37-f117-bcaf1e96f1bf", "Astra", "Controlador"),
    ("9f0d8ba9-4140-b941-57d3-a7ad57c6b417", "Brimstone", "Controlador"),
    ("0e38b510-41a8-5780-5e8f-568b2a4f2d6c", "Iso", "Duelista"),
    ("1dbf2edd-4729-0984-3115-daa5eed44993", "Clove", "Controlador"),
    ("bb2a4828-46eb-8cd1-e765-15848195d751", "Neon", "Duelista"),
    ("7f94d92c-4234-0a36-9646-3a87eb8b5c89", "Yoru", "Duelista"),
    ("df1cb487-4902-002e-5c17-d28e83e78588", "Waylay", "Duelista"),
    ("569fdd95-4d10-43ab-ca70-79becc718b46", "Sage", "Centinela"),
    ("a3bfb853-43b2-7238-a4f1-ad90e9e46bcc", "Reyna", "Duelista"),
    ("8e253930-4c05-31dd-1b6c-968525494517", "Omen", "Controlador"),
    ("add6443a-41bd-e414-f6ad-e58d267f4e95", "Jett", "Duelista"),
]


def _normalize_hex_rgba(raw: str | None, default: str = "#7C83FD") -> str:
    if not raw:
        return default
    clean = raw.strip().lstrip("#")
    if len(clean) >= 6:
        return "#" + clean[:6]
    return default


def _translate_tier_name(tier_name: str, division_name: str) -> str:
    upper_name = (tier_name or "").upper().strip()
    upper_div = (division_name or "").upper().strip()
    if upper_name.startswith("UNUSED"):
        return "Sin rango"
    base_es = DIVISION_LABELS_ES.get(upper_div)
    if base_es:
        parts = upper_name.split()
        if len(parts) == 2 and parts[1].isdigit():
            return f"{base_es} {parts[1]}"
        return base_es
    return upper_name.title() if upper_name else "Sin rango"


class AssetsService:
    """Loads, caches, and resolves Valorant ranks, agents, maps, seasons, and build versions."""

    def __init__(self, cache_dir: Path | str | None = None) -> None:
        self._lock = threading.RLock()
        base = Path(cache_dir) if cache_dir else get_app_data_dir() / "cache"
        base.mkdir(parents=True, exist_ok=True)
        self._cache_path = base / "valorant_assets.json"
        self._media_cache_dir = base / "media"
        self._media_cache_dir.mkdir(parents=True, exist_ok=True)
        self._loaded = False
        self._online_loaded = False
        self._api_unreachable_until: float = 0.0
        self._media_unreachable_until: float = 0.0
        self._refresh_in_flight = False
        self._prefetch_started = False
        self._media_session = requests.Session()
        self._media_session.headers["User-Agent"] = "AsteriaTracker/1.0"
        self._client_version = DEFAULT_CLIENT_VERSION
        self._tiers: dict[int, dict[str, Any]] = {}
        self._agents_by_uuid: dict[str, dict[str, Any]] = {}
        self._agents_by_name: dict[str, dict[str, Any]] = {}
        self._maps_by_url: dict[str, dict[str, Any]] = {}
        self._maps_by_uuid: dict[str, dict[str, Any]] = {}
        self._maps_by_name: dict[str, dict[str, Any]] = {}
        self._seasons: dict[str, dict[str, Any]] = {}
        self._current_season_id: str = "d816f426-48ea-f052-117f-9697a155b319"
        self._init_fallbacks()

    def _init_fallbacks(self) -> None:
        for tier_id, (div_name, es_name, color_hex) in FALLBACK_TIER_NAMES.items():
            ep = DEFAULT_TIER_EPISODE_UUID
            small_icon = (
                f"https://media.valorant-api.com/competitivetiers/{ep}/{tier_id}/smallicon.png"
                if tier_id in (0,) or tier_id >= 3 else ""
            )
            large_icon = (
                f"https://media.valorant-api.com/competitivetiers/{ep}/{tier_id}/largeicon.png"
                if tier_id in (0,) or tier_id >= 3 else ""
            )
            self._tiers[tier_id] = {
                "tier": tier_id,
                "name": es_name,
                "division": DIVISION_LABELS_ES.get(div_name, div_name.title()),
                "division_key": div_name,
                "color": _normalize_hex_rgba(color_hex),
                "seed_color": RANK_SEED_COLORS.get(div_name, "#7C83FD"),
                "small_icon": small_icon,
                "large_icon": large_icon,
            }

        for uuid, name, map_url in FALLBACK_MAPS:
            item = {
                "uuid": uuid,
                "name": name,
                "map_url": map_url,
                "splash": f"https://media.valorant-api.com/maps/{uuid}/splash.png",
                "list_icon": f"https://media.valorant-api.com/maps/{uuid}/listviewicon.png",
            }
            self._maps_by_uuid[uuid.lower()] = item
            self._maps_by_url[map_url.lower()] = item
            self._maps_by_name[name.lower()] = item

        for uuid, name, role in FALLBACK_AGENTS:
            item = {
                "uuid": uuid,
                "name": name,
                "role": role,
                "role_icon": "",
                "icon": f"https://media.valorant-api.com/agents/{uuid}/displayicon.png",
                "portrait": f"https://media.valorant-api.com/agents/{uuid}/fullportrait.png",
            }
            self._agents_by_uuid[uuid.lower()] = item
            self._agents_by_name[name.lower()] = item

        for idx, (sid, title, start) in enumerate(FALLBACK_SEASONS):
            self._seasons[sid.lower()] = {
                "uuid": sid.lower(),
                "title": title,
                "type": "EAresSeasonType::Act",
                "start": start,
                "end": "",
                "order": idx,
            }

    def ensure_loaded(self, force_refresh: bool = False) -> None:
        start_bg_refresh = False
        with self._lock:
            if self._loaded and not force_refresh:
                return
            if not force_refresh:
                loaded_disk, is_fresh = self._load_from_disk_cache()
                if loaded_disk:
                    self._loaded = True
                    if not is_fresh and not self._refresh_in_flight:
                        self._refresh_in_flight = True
                        start_bg_refresh = True
                else:
                    self._refresh_from_api()
                    self._loaded = True
            else:
                if not self._loaded:
                    self._load_from_disk_cache()
                self._api_unreachable_until = 0.0
                self._media_unreachable_until = 0.0
                self._refresh_from_api(ignore_shared_cooldown=True)
                self._loaded = True

        if start_bg_refresh:
            threading.Thread(
                target=self._background_refresh_worker,
                daemon=True,
                name="AsteriaAssetsRefresh",
            ).start()

    def refresh_async(self) -> None:
        """Reset cooldowns and refresh assets metadata in a background thread without blocking callers."""
        with self._lock:
            self._api_unreachable_until = 0.0
            self._media_unreachable_until = 0.0
            if self._refresh_in_flight:
                return
            self._refresh_in_flight = True
        threading.Thread(
            target=self._background_refresh_worker,
            daemon=True,
            name="AsteriaAssetsRefresh",
        ).start()

    def _background_refresh_worker(self) -> None:
        try:
            self._refresh_from_api()
        finally:
            with self._lock:
                self._refresh_in_flight = False

    def _load_from_disk_cache(self) -> tuple[bool, bool]:
        if not self._cache_path.exists():
            return False, False
        try:
            payload = json.loads(self._cache_path.read_text(encoding="utf-8"))
            fetched_at = float(payload.get("fetched_at", 0))
            is_fresh = (time.time() - fetched_at) <= CACHE_TTL_SECONDS
            self._ingest_api_payload(payload)
            self._online_loaded = True
            return True, is_fresh
        except (OSError, ValueError, TypeError, KeyError):
            return False, False

    def _refresh_from_api(self, *, ignore_shared_cooldown: bool = False) -> None:
        global _SHARED_API_UNREACHABLE_UNTIL
        now = time.monotonic()
        with self._lock:
            if now < self._api_unreachable_until:
                return
        if not ignore_shared_cooldown:
            with _SHARED_API_LOCK:
                if now < _SHARED_API_UNREACHABLE_UNTIL:
                    return
        session = requests.Session()
        session.headers["User-Agent"] = "AsteriaTracker/1.0"
        try:
            ver_res = session.get(f"{VALORANT_API_BASE}/version", timeout=(1.2, 4.0)).json()
            tiers_res = session.get(f"{VALORANT_API_BASE}/competitivetiers", timeout=(2.0, 6.0)).json()
            agents_res = session.get(f"{VALORANT_API_BASE}/agents?isPlayableCharacter=true", timeout=(2.0, 6.0)).json()
            maps_res = session.get(f"{VALORANT_API_BASE}/maps", timeout=(2.0, 6.0)).json()
            seasons_res = session.get(f"{VALORANT_API_BASE}/seasons", timeout=(2.0, 6.0)).json()

            payload = {
                "fetched_at": time.time(),
                "version": ver_res.get("data") or {},
                "tiers": (tiers_res.get("data") or [])[-1] if tiers_res.get("data") else {},
                "agents": agents_res.get("data") or [],
                "maps": maps_res.get("data") or [],
                "seasons": seasons_res.get("data") or [],
            }
            with self._lock:
                self._ingest_api_payload(payload)
                self._online_loaded = True
                self._api_unreachable_until = 0.0
            with _SHARED_API_LOCK:
                _SHARED_API_UNREACHABLE_UNTIL = 0.0
            tmp = self._cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._cache_path)
        except requests.RequestException:
            until = time.monotonic() + 90.0
            with self._lock:
                self._api_unreachable_until = until
            with _SHARED_API_LOCK:
                _SHARED_API_UNREACHABLE_UNTIL = max(_SHARED_API_UNREACHABLE_UNTIL, until)
        except Exception:
            # Keep stale disk cache or built-in fallbacks gracefully if user is offline
            pass

    @staticmethod
    def is_allowed_media_url(url: str) -> bool:
        raw = str(url or "").strip()
        if not raw:
            return False
        try:
            parsed = urlparse(raw)
        except ValueError:
            return False
        if parsed.scheme != "https":
            return False
        if (parsed.hostname or "").lower() != VALORANT_MEDIA_HOST:
            return False
        if not parsed.path or ".." in parsed.path:
            return False
        return True

    def _media_cache_file(self, url: str) -> Path:
        parsed_path = urlparse(url).path.lower()
        ext = ".png"
        for cand in (".png", ".webp", ".jpg", ".jpeg", ".svg"):
            if parsed_path.endswith(cand):
                ext = cand
                break
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
        return self._media_cache_dir / f"{digest}{ext}"

    @staticmethod
    def _mime_for_media_path(path: Path) -> str:
        suf = path.suffix.lower()
        if suf == ".webp":
            return "image/webp"
        if suf in (".jpg", ".jpeg"):
            return "image/jpeg"
        if suf == ".svg":
            return "image/svg+xml"
        return "image/png"

    def get_cached_media(self, url: str) -> tuple[bytes | None, str, str]:
        """Serve an allowlisted media.valorant-api.com image from local disk cache or fetch & cache it.

        Returns `(bytes_or_none, mime_type, status)` where status is one of:
        `"hit"`, `"fetched"`, `"redirect"`, or `"invalid"`.
        """
        clean_url = str(url or "").strip()
        if not self.is_allowed_media_url(clean_url):
            return None, "", "invalid"

        cache_file = self._media_cache_file(clean_url)
        if cache_file.is_file():
            try:
                data = cache_file.read_bytes()
                if data:
                    return data, self._mime_for_media_path(cache_file), "hit"
            except OSError:
                pass

        with self._lock:
            if time.monotonic() < self._media_unreachable_until:
                return None, "", "redirect"

        try:
            res = self._media_session.get(clean_url, timeout=(2.0, 4.0))
        except requests.RequestException:
            with self._lock:
                self._media_unreachable_until = time.monotonic() + 60.0
            return None, "", "redirect"
        except Exception:
            return None, "", "redirect"

        if res.status_code != 200:
            return None, "", "redirect"

        ctype = str(res.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if not ctype.startswith("image/"):
            return None, "", "redirect"

        raw = res.content or b""
        if not raw or len(raw) > _MAX_MEDIA_BYTES:
            return None, "", "redirect"

        with self._lock:
            self._media_unreachable_until = 0.0
        try:
            tmp = cache_file.with_suffix(cache_file.suffix + ".tmp")
            tmp.write_bytes(raw)
            tmp.replace(cache_file)
        except OSError:
            pass
        return raw, ctype, "fetched"

    def start_media_prefetch(self) -> None:
        """Opportunistically pre-cache agent & rank icons in the background when media CDN is online."""
        with self._lock:
            if self._prefetch_started or not self._online_loaded:
                return
            self._prefetch_started = True
            urls: list[str] = []
            for a in self._agents_by_uuid.values():
                u = str(a.get("icon") or "").strip()
                if u and self.is_allowed_media_url(u):
                    urls.append(u)
            for t in self._tiers.values():
                for k in ("small_icon", "large_icon"):
                    u = str(t.get(k) or "").strip()
                    if u and self.is_allowed_media_url(u):
                        urls.append(u)
                        break

        unique_urls = list(dict.fromkeys(urls))
        if not unique_urls:
            return

        def _worker() -> None:
            for u in unique_urls:
                with self._lock:
                    if time.monotonic() < self._media_unreachable_until:
                        return
                cache_file = self._media_cache_file(u)
                if cache_file.is_file() and cache_file.stat().st_size > 0:
                    continue
                self.get_cached_media(u)

        threading.Thread(target=_worker, daemon=True, name="AsteriaMediaPrefetch").start()

    def _ingest_api_payload(self, payload: dict[str, Any]) -> None:
        version = payload.get("version") or {}
        if version.get("riotClientVersion"):
            self._client_version = str(version["riotClientVersion"])

        tiers_block = payload.get("tiers") or {}
        for t in tiers_block.get("tiers") or []:
            tier_num = int(t.get("tier", 0))
            div_key = str(t.get("divisionName") or "UNRANKED").upper()
            raw_name = str(t.get("tierName") or "UNRANKED")
            if raw_name.upper().startswith("UNUSED"):
                continue
            self._tiers[tier_num] = {
                "tier": tier_num,
                "name": _translate_tier_name(raw_name, div_key),
                "division": DIVISION_LABELS_ES.get(div_key, div_key.title()),
                "division_key": div_key,
                "color": _normalize_hex_rgba(t.get("color"), "#7C83FD"),
                "seed_color": RANK_SEED_COLORS.get(div_key, "#7C83FD"),
                "small_icon": t.get("smallIcon") or "",
                "large_icon": t.get("largeIcon") or "",
            }

        for a in payload.get("agents") or []:
            uuid = str(a.get("uuid") or "").lower()
            name = str(a.get("displayName") or "")
            if not uuid or not name:
                continue
            role_obj = a.get("role") or {}
            role_en = str(role_obj.get("displayName") or "")
            item = {
                "uuid": uuid,
                "name": name,
                "role": ROLE_TRANSLATIONS.get(role_en, role_en or "Agente"),
                "role_icon": role_obj.get("displayIcon") or "",
                "icon": a.get("displayIcon") or "",
                "portrait": a.get("fullPortrait") or a.get("bustPortrait") or "",
            }
            self._agents_by_uuid[uuid] = item
            self._agents_by_name[name.lower()] = item

        for m in payload.get("maps") or []:
            uuid = str(m.get("uuid") or "").lower()
            name = str(m.get("displayName") or "")
            map_url = str(m.get("mapUrl") or "")
            if not uuid or not name:
                continue
            item = {
                "uuid": uuid,
                "name": name,
                "map_url": map_url,
                "splash": m.get("splash") or "",
                "list_icon": m.get("listViewIcon") or "",
            }
            self._maps_by_uuid[uuid] = item
            if map_url:
                self._maps_by_url[map_url.lower()] = item
            self._maps_by_name[name.lower()] = item

        now = datetime.now(timezone.utc)
        matched_current = ""
        latest_started_sid = ""
        latest_started_ts = float("-inf")
        latest_any_sid = ""
        latest_any_ts = float("-inf")
        for idx, s in enumerate(payload.get("seasons") or []):
            sid = str(s.get("uuid") or "").lower()
            if not sid:
                continue
            title = str(s.get("title") or s.get("displayName") or sid)
            self._seasons[sid] = {
                "uuid": sid,
                "title": title.replace("//", "·").strip(),
                "type": s.get("type") or "",
                "start": s.get("startTime") or "",
                "end": s.get("endTime") or "",
                "order": idx,
            }
            if s.get("type") == "EAresSeasonType::Act" and s.get("startTime"):
                try:
                    st = datetime.fromisoformat(s["startTime"].replace("Z", "+00:00"))
                    st_ts = st.timestamp()
                    if st_ts > latest_any_ts:
                        latest_any_ts = st_ts
                        latest_any_sid = sid
                    if st <= now and st_ts > latest_started_ts:
                        latest_started_ts = st_ts
                        latest_started_sid = sid
                    if s.get("endTime"):
                        en = datetime.fromisoformat(s["endTime"].replace("Z", "+00:00"))
                        if st <= now <= en:
                            matched_current = sid
                except ValueError:
                    pass
        self._current_season_id = (
            matched_current or latest_started_sid or latest_any_sid or self._current_season_id
        )

    @property
    def client_version(self) -> str:
        self.ensure_loaded()
        return self._client_version

    @property
    def online_loaded(self) -> bool:
        return self._online_loaded

    @property
    def current_season_id(self) -> str:
        self.ensure_loaded()
        return self._current_season_id

    def get_tier(self, tier_id: int | None) -> dict[str, Any]:
        self.ensure_loaded()
        tid = int(tier_id) if tier_id is not None else 0
        if tid in self._tiers:
            return dict(self._tiers[tid])
        return dict(self._tiers.get(0, {
            "tier": 0,
            "name": "Sin rango",
            "division": "Sin rango",
            "division_key": "UNRANKED",
            "color": "#7C83FD",
            "seed_color": "#7C83FD",
            "small_icon": "",
            "large_icon": "",
        }))

    def get_all_representative_tiers(self) -> list[dict[str, Any]]:
        """Return one representative tier per division for UI rank simulator."""
        self.ensure_loaded()
        reps = [3, 6, 9, 12, 15, 18, 21, 24, 27]
        return [self.get_tier(t) for t in reps]

    def get_agent(self, uuid_or_name: str | None) -> dict[str, Any]:
        self.ensure_loaded()
        key = str(uuid_or_name or "").strip().lower()
        if key in self._agents_by_uuid:
            return dict(self._agents_by_uuid[key])
        if key in self._agents_by_name:
            return dict(self._agents_by_name[key])
        return {
            "uuid": key or "unknown",
            "name": "Por elegir" if not key else key.title(),
            "role": "Agente",
            "role_icon": "",
            "icon": "",
            "portrait": "",
        }

    def get_map(self, map_ref: str | None) -> dict[str, Any]:
        self.ensure_loaded()
        key = str(map_ref or "").strip().lower()
        if key in self._maps_by_url:
            return dict(self._maps_by_url[key])
        if key in self._maps_by_uuid:
            return dict(self._maps_by_uuid[key])
        if key in self._maps_by_name:
            return dict(self._maps_by_name[key])
        # Partial suffix match for map paths like /Game/Maps/Rook/Rook
        if "/" in key:
            tail = key.rsplit("/", 1)[-1]
            for url_k, val in self._maps_by_url.items():
                if url_k.endswith("/" + tail):
                    return dict(val)
        return {
            "uuid": key or "unknown",
            "name": key.rsplit("/", 1)[-1].title() if key else "Mapa",
            "map_url": map_ref or "",
            "splash": "",
            "list_icon": "",
        }

    def get_season_label(self, season_id: str | None, short_fallback: str = "") -> str:
        self.ensure_loaded()
        if season_id:
            info = self._seasons.get(str(season_id).lower())
            if info and info.get("title"):
                return str(info["title"])
        return format_season_short(short_fallback)

    def get_season_order_index(self, season_id: str | None) -> int:
        self.ensure_loaded()
        if not season_id:
            return -1
        info = self._seasons.get(str(season_id).lower())
        if not info:
            return -1
        start = str(info.get("start") or "")
        if start:
            try:
                return int(datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp())
            except ValueError:
                pass
        return int(info.get("order", -1))


def compute_selected_act_summary(
    acts: list[dict[str, Any]],
    requested_act: str | None,
    current_tier: dict[str, Any],
    assets: AssetsService,
) -> dict[str, Any]:
    """Resolve 'latest', 'all', or a specific season ID against the player's acts list."""
    req = str(requested_act or "latest").strip()
    req_lower = req.lower()

    if req_lower == "latest":
        if acts:
            sel = acts[0]
            end_tid = sel.get("end_tier")
            return {
                "act": sel["id"],
                "act_label": sel["label"],
                "act_wins": int(sel.get("wins", 0) or 0),
                "act_losses": int(sel.get("losses", 0) or 0),
                "act_games": int(sel.get("games", 0) or 0),
                "act_winrate": sel.get("winrate", 0),
                "selected_act_tier": assets.get_tier(end_tid) if end_tid else current_tier,
            }
        req_lower = "all"

    if req_lower != "all":
        for a in acts:
            if str(a.get("id", "")).lower() == req_lower or (a.get("short") and str(a["short"]).lower() == req_lower):
                end_tid = a.get("end_tier")
                return {
                    "act": a["id"],
                    "act_label": a["label"],
                    "act_wins": int(a.get("wins", 0) or 0),
                    "act_losses": int(a.get("losses", 0) or 0),
                    "act_games": int(a.get("games", 0) or 0),
                    "act_winrate": a.get("winrate", 0),
                    "selected_act_tier": assets.get_tier(end_tid) if end_tid else current_tier,
                }

    total_wins = sum(int(a.get("wins", 0) or 0) for a in acts)
    total_games = sum(int(a.get("games", 0) or 0) for a in acts)
    total_losses = max(0, total_games - total_wins)
    total_wr = round((total_wins / total_games) * 100, 1) if total_games > 0 else 0
    return {
        "act": "all",
        "act_label": "Todos los actos",
        "act_wins": total_wins,
        "act_losses": total_losses,
        "act_games": total_games,
        "act_winrate": total_wr,
        "selected_act_tier": current_tier,
    }
