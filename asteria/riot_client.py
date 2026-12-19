"""Strictly read-only Riot Client local companion for Asteria Tracker.

Never modifies game files, never hooks or injects into game processes, never
reads ShooterGame.log, and never issues mutating pregame/core-game POST calls.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.exceptions import InsecureRequestWarning

from .assets_service import (
    MODE_LABELS,
    AssetsService,
    compute_selected_act_summary,
    get_live_mode_meta,
    normalize_mode,
)
from .config import get_app_data_dir

CLIENT_PLATFORM = (
    "ew0KCSJwbGF0Zm9ybVR5cGUiOiAiUEMiLA0KCSJwbGF0Zm9ybU9TIjogIldpbmRvd3MiLA0KCSJwbGF"
    "0Zm9ybU9TVmVyc2lvbiI6ICIxMC4wLjE5MDQyLjEuMjU2LjY0Yml0IiwNCgkicGxhdGZvcm1DaGlwc2"
    "V0IjogIlVua25vd24iDQp9"
)

REGION_TO_SHARD = {
    "na": "na",
    "latam": "na",
    "br": "na",
    "eu": "eu",
    "ap": "ap",
    "kr": "kr",
}

QUEUE_LABELS = {
    "competitive": "Competitivo",
    "unrated": "Normal",
    "swiftplay": "Swiftplay",
    "spikerush": "Spike Rush",
    "deathmatch": "Deathmatch",
    "hurm": "Team Deathmatch",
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

_RIOT_HISTORY_QUEUE_PARAMS: frozenset[str] = frozenset({
    "competitive",
    "unrated",
    "swiftplay",
    "spikerush",
    "deathmatch",
    "hurm",
    "premier",
    "ggteam",
    "onefa",
    "snowball",
})

_NON_PLAYING_TEAM_IDS: frozenset[str] = frozenset({"neutral", "spectator", "observer"})

POD_CITY_MAP = [
    ("mexico", "Ciudad de México"),
    ("miami", "Miami"),
    ("santiago", "Santiago"),
    ("bogota", "Bogotá"),
    ("saopaulo", "São Paulo"),
    ("virginia", "Virginia"),
    ("georgia", "Atlanta"),
    ("texas", "Dallas"),
    ("illinois", "Chicago"),
    ("california", "California"),
    ("oregon", "Oregón"),
    ("madrid", "Madrid"),
    ("frankfurt", "Fráncfort"),
    ("paris", "París"),
    ("london", "Londres"),
    ("stockholm", "Estocolmo"),
    ("warsaw", "Varsovia"),
    ("istanbul", "Estambul"),
    ("bahrain", "Baréin"),
    ("singapore", "Singapur"),
    ("tokyo", "Tokio"),
    ("hongkong", "Hong Kong"),
    ("sydney", "Sídney"),
    ("mumbai", "Bombay"),
    ("seoul", "Seúl"),
]


@dataclass(frozen=True)
class LockfileInfo:
    name: str
    pid: int
    port: int
    password: str
    protocol: str


def default_lockfile_path() -> Path:
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "Riot Games" / "Riot Client" / "Config" / "lockfile"


def parse_lockfile_text(content: str) -> LockfileInfo | None:
    """Parse Riot Client lockfile contents (`name:pid:port:password:protocol`)."""
    raw = (content or "").strip()
    parts = raw.split(":")
    if len(parts) != 5:
        return None
    name, pid_s, port_s, password, protocol = parts
    try:
        pid = int(pid_s)
        port = int(port_s)
    except ValueError:
        return None
    if not password or port <= 0:
        return None
    return LockfileInfo(name=name, pid=pid, port=port, password=password, protocol=protocol or "https")


def has_active_valorant_session(sessions: Any) -> bool:
    """Return True when Riot Client external-sessions contains an active Valorant session."""
    if not isinstance(sessions, dict):
        return False
    for sess in sessions.values():
        if not isinstance(sess, dict):
            continue
        product_id = str(sess.get("productId") or "").strip().lower()
        patchline = str(sess.get("patchlineFullName") or "").strip().lower()
        launch = sess.get("launchConfiguration") if isinstance(sess.get("launchConfiguration"), dict) else {}
        executable = str(launch.get("executable") or "").strip().lower()
        working_dir = str(launch.get("workingDirectory") or "").strip().lower()
        arguments = launch.get("arguments") if isinstance(launch.get("arguments"), list) else []
        is_valorant = (
            product_id == "valorant"
            or "valorant" in patchline
            or "valorant" in executable
            or "valorant" in working_dir
            or any("-ares-deployment=" in str(arg).lower() for arg in arguments)
        )
        if not is_valorant:
            continue
        exit_reason = sess.get("exitReason")
        phase = str(sess.get("phase") or "").strip().lower()
        if exit_reason not in (None, "", "null"):
            continue
        if phase in ("stopped", "exited", "terminated", "failed"):
            continue
        return True
    return False


def format_pod_location(game_pod_id: str | None) -> str:
    """Convert Riot GamePodID string into a readable server city name."""
    raw = (game_pod_id or "").lower()
    if not raw:
        return "Servidor Riot"
    for needle, label in POD_CITY_MAP:
        if needle in raw:
            return label
    seg = raw.split(".")[-1]
    return seg.replace("-", " ").title() if seg else "Servidor Riot"


def parse_presence_payload(private_b64: str | None) -> dict[str, Any]:
    """Decode Riot chat presence `private` base64 JSON across legacy and nested schemas."""
    if not private_b64:
        return {}
    try:
        padded = private_b64 + "=" * (-len(private_b64) % 4)
        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
        data = json.loads(decoded)
        if not isinstance(data, dict):
            return {}
    except Exception:
        return {}

    mp = data.get("matchPresenceData") if isinstance(data.get("matchPresenceData"), dict) else {}
    party = data.get("partyPresenceData") if isinstance(data.get("partyPresenceData"), dict) else {}
    pp = data.get("playerPresenceData") if isinstance(data.get("playerPresenceData"), dict) else {}

    def pick(key: str, default: Any = None) -> Any:
        if key in mp and mp[key] is not None:
            return mp[key]
        if key in party and party[key] is not None:
            return party[key]
        if key in pp and pp[key] is not None:
            return pp[key]
        return data.get(key, default)

    raw_tier = int(pick("competitiveTier", 0) or 0)
    if raw_tier in (1, 2):
        raw_tier = 0

    return {
        "session_loop_state": str(pick("sessionLoopState", "") or "").upper(),
        "match_map": str(pick("matchMap", "") or ""),
        "queue_id": str(pick("queueId", "") or "").lower(),
        "provisioning_flow": str(pick("provisioningFlow", "") or ""),
        "custom_game_name": str(pick("customGameName", "") or ""),
        "custom_game_team": str(pick("customGameTeam", "") or ""),
        "is_idle": bool(pick("isIdle", False)),
        "ally_score": int(pick("partyOwnerMatchScoreAllyTeam", 0) or 0),
        "enemy_score": int(pick("partyOwnerMatchScoreEnemyTeam", 0) or 0),
        "party_id": str(pick("partyId", "") or ""),
        "party_size": int(pick("partySize", 1) or 1),
        "party_state": str(pick("partyState", "") or "").upper(),
        "party_accessibility": str(pick("partyAccessibility", "") or "").upper(),
        "is_party_owner": bool(pick("isPartyOwner", False)),
        "player_card_id": str(pick("playerCardId", "") or ""),
        "account_level": int(pick("accountLevel", 0) or 0),
        "competitive_tier": raw_tier,
    }


_NIL_UUID = "00000000-0000-0000-0000-000000000000"


def _clean_party_id(raw: Any) -> str:
    pid = str(raw or "").strip()
    if not pid or pid == _NIL_UUID:
        return ""
    return pid


def _results_compatible(res_a: str, res_b: str) -> bool:
    """Return True unless one partner clearly won (W) and the other clearly lost (L).

    In Competitive, a Draw can grant +2 RR (W) to one partner and 0 RR (D) to the other,
    and a demotion-shield loss can grant 0 RR (D) vs negative RR (L).
    """
    a = str(res_a or "").strip().upper()
    b = str(res_b or "").strip().upper()
    if not a or not b or a == b or a == "D" or b == "D":
        return True
    return False


def _merge_recent_matches(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Merge recent match records by match_id while preserving results, queue, and order."""
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for source in (existing or (), incoming or ()):
        for item in source:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("match_id") or "").strip()
            if not mid:
                continue
            res = str(item.get("result") or "").strip().upper()
            st = int(item.get("start_time", 0) or 0)
            q = str(item.get("queue") or "").strip().lower()
            cur = merged.get(mid)
            if cur is None:
                merged[mid] = {"match_id": mid, "result": res, "start_time": st, "queue": q}
                order.append(mid)
            else:
                if not cur["result"] and res:
                    cur["result"] = res
                if st > cur["start_time"]:
                    cur["start_time"] = st
                if not cur["queue"] and q:
                    cur["queue"] = q
    items = [(idx, merged[mid]) for idx, mid in enumerate(order)]
    if any(rec["start_time"] > 0 for _, rec in items):
        items.sort(key=lambda pair: (0 if pair[1]["start_time"] > 0 else 1, -pair[1]["start_time"], pair[0]))
    return [rec for _, rec in items[:limit]]


def extract_match_party_summary(detail: dict[str, Any]) -> dict[str, Any] | None:
    """Extract compact partyId/teamId summary from a Riot PD match-details payload."""
    if not isinstance(detail, dict):
        return None
    raw_players = detail.get("players") or detail.get("Players") or []
    if not isinstance(raw_players, list):
        return None
    info = detail.get("matchInfo") or detail.get("MatchInfo") or {}
    match_id = str(info.get("matchId") or info.get("MatchID") or "").strip()
    game_start_ms = int(info.get("gameStartMillis") or info.get("GameStartMillis") or 0)
    queue_id = str(info.get("queueID") or info.get("QueueID") or "").strip().lower()
    players: dict[str, dict[str, str]] = {}
    for pl in raw_players:
        if not isinstance(pl, dict):
            continue
        subj = str(pl.get("subject") or pl.get("Subject") or "").strip()
        if not subj:
            continue
        pid = _clean_party_id(pl.get("partyId") if "partyId" in pl else pl.get("PartyID"))
        tid = str(pl.get("teamId") or pl.get("TeamID") or "").strip()
        players[subj] = {"party_id": pid, "team_id": tid}
    if not players:
        return None
    return {
        "match_id": match_id,
        "game_start_ms": game_start_ms,
        "queue_id": queue_id,
        "players": players,
    }


def _is_current_or_newer_season(
    sid: str,
    current_season_id: str | None,
    season_order_fn: Any = None,
) -> bool:
    """Return True when `sid` matches `current_season_id` or is at least as recent."""
    if not current_season_id:
        return True
    clean_sid = str(sid or "").strip()
    if clean_sid and clean_sid.lower() == current_season_id.lower():
        return True
    if clean_sid and season_order_fn is not None:
        try:
            s_ord = int(season_order_fn(clean_sid))
            c_ord = int(season_order_fn(current_season_id))
            return s_ord < 0 or c_ord < 0 or s_ord >= c_ord
        except (TypeError, ValueError):
            return False
    return False


def extract_peak_tier(
    mmr_json: dict[str, Any] | None,
    current_season_id: str | None = None,
    season_order_fn: Any = None,
) -> dict[str, Any]:
    """Extract current tier, RR, peak tier across all seasons, and per-act W-L stats."""
    result: dict[str, Any] = {
        "current_tier": 0,
        "rr": 0,
        "peak_tier": 0,
        "peak_season_id": "",
        "act_wins": 0,
        "act_losses": 0,
        "act_games": 0,
        "act_winrate": 0,
        "seasonal_list": [],
    }
    if not isinstance(mmr_json, dict):
        return result

    lcu = mmr_json.get("LatestCompetitiveUpdate")
    if not isinstance(lcu, dict):
        lcu = {}
    lcu_tier = int(lcu.get("TierAfterUpdate", 0) or 0)
    if lcu_tier in (1, 2):
        lcu_tier = 0
    lcu_rr = int(lcu.get("RankedRatingAfterUpdate", 0) or 0)
    lcu_sid = str(lcu.get("SeasonID") or "").strip()

    comp = (mmr_json.get("QueueSkills") or {}).get("competitive") or {}
    seasonal = comp.get("SeasonalInfoBySeasonID") or {}
    if not isinstance(seasonal, dict):
        seasonal = {}

    active_entry = None
    if seasonal:
        if current_season_id:
            for sid, info in seasonal.items():
                if sid.lower() == current_season_id.lower():
                    active_entry = info
                    break
        if active_entry is None and lcu_sid and _is_current_or_newer_season(lcu_sid, current_season_id, season_order_fn):
            for sid, info in seasonal.items():
                if sid.lower() == lcu_sid.lower():
                    active_entry = info
                    break
        if active_entry is None and not current_season_id:
            if season_order_fn is not None:
                best_key: tuple[int, int] | None = None
                for idx, (sid, info) in enumerate(seasonal.items()):
                    try:
                        s_ord = int(season_order_fn(sid))
                    except (TypeError, ValueError):
                        s_ord = -1
                    cand_key = (s_ord, idx)
                    if best_key is None or cand_key > best_key:
                        best_key = cand_key
                        active_entry = info
            else:
                entries = list(seasonal.values())
                active_entry = entries[-1] if entries else None

    if isinstance(active_entry, dict):
        curr_tier = int(active_entry.get("CompetitiveTier", 0) or 0)
        if curr_tier in (1, 2):
            curr_tier = 0
        wins = int(active_entry.get("NumberOfWinsWithPlacements", active_entry.get("NumberOfWins", 0)) or 0)
        games = int(active_entry.get("NumberOfGames", 0) or 0)
        losses = max(0, games - wins)
        result["current_tier"] = curr_tier
        result["rr"] = int(active_entry.get("RankedRating", 0) or 0)
        result["act_wins"] = wins
        result["act_games"] = games
        result["act_losses"] = losses
        result["act_winrate"] = round((wins / games) * 100) if games > 0 else 0

    if (
        result["current_tier"] == 0
        and lcu_tier >= 3
        and (not lcu_sid or _is_current_or_newer_season(lcu_sid, current_season_id, season_order_fn))
    ):
        result["current_tier"] = lcu_tier
        result["rr"] = lcu_rr

    peak = max(result["current_tier"], lcu_tier if lcu_tier >= 3 else 0)
    peak_sid = lcu_sid if (lcu_tier >= 3 and lcu_tier == peak and lcu_sid) else ""
    seasonal_list: list[dict[str, Any]] = []
    for sid, info in seasonal.items():
        if not isinstance(info, dict):
            continue
        tier_val = int(info.get("CompetitiveTier", 0) or 0)
        if tier_val >= 3 and tier_val > peak:
            peak = tier_val
            peak_sid = sid
        wins_by_tier = info.get("WinsByTier") or {}
        if isinstance(wins_by_tier, dict):
            for k, count in wins_by_tier.items():
                try:
                    t_num = int(k)
                    c_num = int(count)
                except (TypeError, ValueError):
                    continue
                if t_num >= 3 and c_num > 0 and t_num > peak:
                    peak = t_num
                    peak_sid = sid

        s_games = int(info.get("NumberOfGames", 0) or 0)
        if s_games > 0:
            s_wins = int(info.get("NumberOfWinsWithPlacements", info.get("NumberOfWins", 0)) or 0)
            s_tier = 0 if tier_val in (1, 2) else tier_val
            seasonal_list.append({
                "id": str(sid),
                "wins": s_wins,
                "losses": max(0, s_games - s_wins),
                "games": s_games,
                "winrate": round((s_wins / s_games) * 100, 1),
                "end_tier": s_tier,
                "end_rr": int(info.get("RankedRating", 0) or 0),
            })

    result["peak_tier"] = peak
    result["peak_season_id"] = peak_sid
    result["seasonal_list"] = seasonal_list
    return result


class RoundTimelineTracker:
    """Tracks live round winner pips per match_id by observing score changes."""

    def __init__(self) -> None:
        self._match_id: str = ""
        self._ally: int = 0
        self._enemy: int = 0
        self._rounds: list[dict[str, Any]] = []

    def update(self, match_id: str, ally_score: int, enemy_score: int) -> list[dict[str, Any]]:
        ally_score = max(0, int(ally_score or 0))
        enemy_score = max(0, int(enemy_score or 0))

        if match_id != self._match_id:
            self._match_id = match_id
            self._ally = 0
            self._enemy = 0
            self._rounds = []

        # Backfill gracefully if joined mid-match or score jumped multiple rounds
        d_ally = max(0, ally_score - self._ally)
        d_enemy = max(0, enemy_score - self._enemy)

        while d_ally > 0 or d_enemy > 0:
            if d_ally > 0:
                self._rounds.append({"round": len(self._rounds) + 1, "winner": "ally"})
                d_ally -= 1
            if d_enemy > 0:
                self._rounds.append({"round": len(self._rounds) + 1, "winner": "enemy"})
                d_enemy -= 1

        if ally_score < self._ally or enemy_score < self._enemy:
            # Handle score reset / remake cleanly
            self._rounds = (
                [{"round": i + 1, "winner": "ally"} for i in range(ally_score)]
                + [{"round": ally_score + j + 1, "winner": "enemy"} for j in range(enemy_score)]
            )

        self._ally = ally_score
        self._enemy = enemy_score
        return list(self._rounds)


class RiotLocalClient:
    """Strictly read-only Riot Client + GLZ/PD companion client."""

    def __init__(self, assets: AssetsService, henrik: Any = None) -> None:
        self.assets = assets
        self._henrik = henrik
        self._lock = threading.RLock()
        self._live_fetch_lock = threading.RLock()
        self._last_live_cache: tuple[float, dict[str, Any] | None] = (0.0, None)
        self._match_locks: dict[str, threading.Lock] = {}
        self._last_version_refresh: float | None = None
        self._round_tracker = RoundTimelineTracker()
        self._match_player_cache: dict[str, dict[str, dict[str, Any]]] = {}
        self._player_mmr_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._name_cache: dict[str, tuple[str, str]] = {}
        self._incog_inflight: dict[str, threading.Event] = {}
        self._incog_sem = threading.Semaphore(3)
        self._friends_synced_at: float = 0.0
        self._active_lockfile: LockfileInfo | None = None
        self._pd_backoff_until: float = 0.0
        assets_cache_base = getattr(assets, "_cache_path", None)
        cache_root = assets_cache_base.parent if isinstance(assets_cache_base, Path) else (get_app_data_dir() / "cache")
        self._name_disk_cache_path = cache_root / "player_names.json"
        self._load_name_disk_cache()
        self._premade_disk_cache_path = cache_root / "known_premades.json"
        self._match_party_cache: dict[str, dict[str, Any]] = {}
        self._match_detail_retry_after: dict[str, float] = {}
        self._known_premades: dict[tuple[str, str], dict[str, Any]] = {}
        self._load_premade_disk_cache()
        self._match_disk_cache_dir = cache_root / "matches"
        self._match_disk_cache_dir.mkdir(parents=True, exist_ok=True)
        # Local loopback HTTPS uses a self-signed cert managed by Riot Client
        self._local_session = requests.Session()
        self._local_session.verify = False
        urllib3.disable_warnings(InsecureRequestWarning)
        # Remote Riot APIs use normal verified TLS with bounded connection pooling
        self._remote_session = requests.Session()
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        self._remote_session.mount("https://", adapter)
        self._remote_session.mount("http://", adapter)

    def _load_name_disk_cache(self) -> None:
        """Load persisted PUUID -> (GameName, TagLine) pairs so repeat & incognito players resolve in 0ms."""
        path = self._name_disk_cache_path
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            now = time.time()
            max_age = 7 * 86400.0
            loaded: dict[str, tuple[str, str]] = {}
            for puuid, val in raw.items():
                if not isinstance(puuid, str) or not puuid:
                    continue
                if isinstance(val, list) and len(val) >= 2:
                    gname = str(val[0] or "").strip()
                    gtag = str(val[1] or "VAL").strip() or "VAL"
                    ts = float(val[2]) if len(val) >= 3 and isinstance(val[2], (int, float)) else now
                    if gname and gname != "Jugador" and (now - ts) <= max_age:
                        loaded[puuid] = (gname, gtag)
            if loaded:
                with self._lock:
                    self._name_cache.update(loaded)
        except Exception:
            pass

    def _save_name_disk_cache_locked(self) -> None:
        """Persist resolved Riot IDs atomically (caller holds `self._lock`)."""
        try:
            self._name_disk_cache_path.parent.mkdir(parents=True, exist_ok=True)
            now = int(time.time())
            items = list(self._name_cache.items())[-4000:]
            payload = {p: [n, t, now] for p, (n, t) in items if n and n != "Jugador"}
            tmp = self._name_disk_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._name_disk_cache_path)
        except Exception:
            pass

    def clear_match_cache(self) -> None:
        """Clear per-match player cache while preserving resolved Riot ID names."""
        with self._lock:
            self._match_player_cache.clear()
        with self._live_fetch_lock:
            self._last_live_cache = (0.0, None)

    def _load_premade_disk_cache(self) -> None:
        """Load persisted confirmed premade pairs from disk (30-day TTL)."""
        path = self._premade_disk_cache_path
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            now = time.time()
            max_age = 30 * 86400.0
            loaded: dict[tuple[str, str], dict[str, Any]] = {}
            for key_str, val in raw.items():
                if not isinstance(key_str, str) or "|" not in key_str or not isinstance(val, dict):
                    continue
                a, b = key_str.split("|", 1)
                if not a or not b or a == b:
                    continue
                ts = float(val.get("ts", 0.0) or 0.0)
                if ts > 0.0 and (now - ts) > max_age:
                    continue
                mids = [str(m) for m in (val.get("match_ids") or []) if m][:5]
                count = max(int(val.get("count", 0) or 0), len(mids), 1)
                pair = (a, b) if a < b else (b, a)
                loaded[pair] = {"ts": ts or now, "count": count, "match_ids": mids}
            if loaded:
                with self._lock:
                    self._known_premades.update(loaded)
        except Exception:
            pass

    def _save_premade_disk_cache_locked(self) -> None:
        """Persist confirmed premade pairs atomically (caller holds `self._lock`)."""
        try:
            self._premade_disk_cache_path.parent.mkdir(parents=True, exist_ok=True)
            ordered = sorted(
                self._known_premades.items(),
                key=lambda kv: float(kv[1].get("ts", 0.0) or 0.0),
            )[-2000:]
            payload = {
                f"{a}|{b}": {
                    "ts": float(meta.get("ts", 0.0) or 0.0),
                    "count": int(meta.get("count", 1) or 1),
                    "match_ids": list(meta.get("match_ids") or [])[:5],
                }
                for (a, b), meta in ordered
            }
            tmp = self._premade_disk_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._premade_disk_cache_path)
        except Exception:
            pass

    def _record_match_detail_parties(
        self,
        detail: dict[str, Any],
        *,
        persist: bool = True,
    ) -> dict[str, Any] | None:
        """Index exact partyId data from match-details, seed names, and record known premades."""
        summary = extract_match_party_summary(detail)
        if summary is None:
            return None
        mid = summary["match_id"]
        game_start_ms = int(summary["game_start_ms"] or 0)
        match_ts_sec = (game_start_ms / 1000.0) if game_start_ms > 0 else time.time()

        raw_players = detail.get("players") or detail.get("Players") or []
        names_to_seed: dict[str, tuple[str, str]] = {}
        for pl in raw_players:
            if not isinstance(pl, dict):
                continue
            subj = str(pl.get("subject") or pl.get("Subject") or "").strip()
            gname = str(pl.get("gameName") or pl.get("GameName") or "").strip()
            gtag = str(pl.get("tagLine") or pl.get("TagLine") or "").strip()
            if subj and gname and gname != "Jugador":
                names_to_seed[subj] = (gname, gtag or "VAL")

        by_party: dict[str, list[str]] = {}
        for subj, pdata in summary["players"].items():
            pid = pdata["party_id"]
            if pid:
                by_party.setdefault(pid, []).append(subj)

        changed_names = False
        changed_premades = False
        with self._lock:
            if mid:
                self._match_party_cache[mid] = summary
                self._match_detail_retry_after.pop(mid, None)
                while len(self._match_party_cache) > 200:
                    oldest = next(iter(self._match_party_cache))
                    self._match_party_cache.pop(oldest, None)

            for subj, pair in names_to_seed.items():
                existing_name = self._name_cache.get(subj)
                if existing_name is None or not existing_name[0] or existing_name[0] == "Jugador":
                    self._name_cache[subj] = pair
                    changed_names = True

            for members in by_party.values():
                if len(members) < 2:
                    continue
                for i in range(len(members)):
                    for j in range(i + 1, len(members)):
                        a, b = members[i], members[j]
                        if a == b:
                            continue
                        key = (a, b) if a < b else (b, a)
                        prev = self._known_premades.get(key)
                        prev_mids = list(prev.get("match_ids") or []) if prev else []
                        new_mids = list(prev_mids)
                        if mid and mid not in new_mids:
                            new_mids.insert(0, mid)
                            new_mids = new_mids[:5]
                        prev_ts = float(prev.get("ts", 0.0) or 0.0) if prev else 0.0
                        new_ts = max(prev_ts, match_ts_sec)
                        new_count = max(len(new_mids), int(prev.get("count", 0) or 0) if prev else 0, 1)
                        if prev is None or new_mids != prev_mids or new_ts > prev_ts or new_count != prev.get("count"):
                            self._known_premades[key] = {
                                "ts": new_ts,
                                "count": new_count,
                                "match_ids": new_mids,
                            }
                            changed_premades = True

            if persist and changed_names:
                self._save_name_disk_cache_locked()
            if persist and changed_premades:
                self._save_premade_disk_cache_locked()
        return summary

    def clear_runtime_cache(self) -> None:
        with self._lock:
            self._match_player_cache.clear()
            self._player_mmr_cache.clear()
            self._match_party_cache.clear()
            self._match_detail_retry_after.clear()
            self._pd_backoff_until = 0.0
            self._friends_synced_at = 0.0
        with self._live_fetch_lock:
            self._last_live_cache = (0.0, None)

    def _get_match_lock(self, match_id: str) -> threading.Lock:
        with self._lock:
            return self._match_locks.setdefault(match_id, threading.Lock())

    def _maybe_refresh_client_version(self) -> bool:
        with self._lock:
            now = time.monotonic()
            if self._last_version_refresh is not None and now - self._last_version_refresh < 60.0:
                return False
            self._last_version_refresh = now
            old_ver = self.assets.client_version
            self.assets.ensure_loaded(force_refresh=True)
            return self.assets.client_version != old_ver

    def read_lockfile(self, custom_path: Path | None = None) -> LockfileInfo | None:
        path = custom_path or default_lockfile_path()
        if not path.exists():
            return None
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
            return parse_lockfile_text(text)
        except OSError:
            return None

    def _local_headers(self, lockfile: LockfileInfo) -> dict[str, str]:
        token = base64.b64encode(f"riot:{lockfile.password}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}"}

    def _local_get(self, lockfile: LockfileInfo, path: str, timeout: float = 2.5) -> dict[str, Any] | None:
        url = f"{lockfile.protocol}://127.0.0.1:{lockfile.port}{path}"
        try:
            res = self._local_session.get(url, headers=self._local_headers(lockfile), timeout=timeout)
            if res.status_code == 200:
                return res.json()
        except Exception:
            return None
        return None

    def get_local_auth(self, lockfile: LockfileInfo) -> dict[str, str] | None:
        data = self._local_get(lockfile, "/entitlements/v1/token")
        if not data or not data.get("accessToken") or not data.get("token") or not data.get("subject"):
            time.sleep(0.2)
            data = self._local_get(lockfile, "/entitlements/v1/token")
        if not data or not data.get("accessToken") or not data.get("token") or not data.get("subject"):
            return None
        return {
            "access_token": str(data["accessToken"]),
            "entitlement_token": str(data["token"]),
            "puuid": str(data["subject"]),
        }

    def is_valorant_running(self, lockfile: LockfileInfo | None = None) -> bool:
        """Return True only when Valorant itself is open (not merely Riot Client in system tray)."""
        lf = lockfile or self.read_lockfile()
        if not lf:
            self._last_live_cache = (0.0, None)
            return False

        sessions = self._local_get(lf, "/product-session/v1/external-sessions", timeout=2.0)
        if isinstance(sessions, dict) and sessions:
            active = has_active_valorant_session(sessions)
            if not active:
                self._last_live_cache = (0.0, None)
            return active

        # Fallback only if external-sessions returned empty/unavailable
        auth = self.get_local_auth(lf)
        if auth:
            own_pres, _ = self._get_presences(lf, auth["puuid"])
            if own_pres:
                return True
        self._last_live_cache = (0.0, None)
        return False

    def detect_region_shard(
        self,
        lockfile: LockfileInfo,
        override: str = "auto",
        *,
        sessions: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        if override and override != "auto":
            reg = override.lower()
            return reg, REGION_TO_SHARD.get(reg, "na")

        sess_map = (
            sessions
            if isinstance(sessions, dict)
            else (self._local_get(lockfile, "/product-session/v1/external-sessions") or {})
        )
        for _, sess in sess_map.items():
            if not isinstance(sess, dict):
                continue
            launch_args = sess.get("launchConfiguration", {}).get("arguments") or []
            for arg in launch_args:
                m = re.search(r"-ares-deployment=([a-zA-Z]+)", str(arg))
                if m:
                    reg = m.group(1).lower()
                    return reg, REGION_TO_SHARD.get(reg, "na")

        locale_info = self._local_get(lockfile, "/riotclient/region-locale") or {}
        raw_reg = str(locale_info.get("region") or "latam").lower()
        # Normalize common Riot region codes
        reg = {"la1": "latam", "la2": "latam", "las": "latam", "lan": "latam"}.get(raw_reg, raw_reg)
        if reg not in REGION_TO_SHARD:
            reg = "latam"
        return reg, REGION_TO_SHARD[reg]

    def _riot_headers(self, auth: dict[str, str]) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {auth['access_token']}",
            "X-Riot-Entitlements-JWT": auth["entitlement_token"],
            "X-Riot-ClientPlatform": CLIENT_PLATFORM,
            "X-Riot-ClientVersion": self.assets.client_version,
        }

    def _get_presences(self, lockfile: LockfileInfo, self_puuid: str) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        data = (
            self._local_get(lockfile, "/chat/v4/presences")
            or self._local_get(lockfile, "/chat/v1/presences")
            or {}
        )
        presences = data.get("presences") or []
        by_puuid: dict[str, dict[str, Any]] = {}
        own_presence: dict[str, Any] = {}
        for item in presences:
            if not isinstance(item, dict) or item.get("product") != "valorant":
                continue
            if str(item.get("state") or "").strip().lower() == "offline":
                continue
            puuid = str(item.get("puuid") or "")
            parsed = parse_presence_payload(item.get("private"))
            parsed["game_name"] = item.get("game_name") or ""
            parsed["game_tag"] = item.get("game_tag") or ""
            if puuid:
                by_puuid[puuid] = parsed
                if puuid == self_puuid:
                    own_presence = parsed
        return own_presence, by_puuid

    def _get_local_self_identity(self, lockfile: LockfileInfo, self_puuid: str) -> tuple[str, str] | None:
        """Read the local player's own Riot ID directly from Riot Client loopback APIs (zero remote calls)."""
        if not self_puuid:
            return None
        with self._lock:
            cached = self._name_cache.get(self_puuid)
            if cached is not None:
                return cached

        for ep, name_key, tag_key in (
            ("/player-account/aliases/v1/active", "game_name", "tag_line"),
            ("/chat/v1/session", "game_name", "game_tag"),
        ):
            data = self._local_get(lockfile, ep, timeout=1.5)
            if isinstance(data, dict):
                gname = str(data.get(name_key) or "").strip()
                gtag = str(data.get(tag_key) or "").strip()
                if gname:
                    pair = (gname, gtag or "VAL")
                    self._merge_name_cache({self_puuid: pair}, {})
                    return pair
        return None

    def _seed_names_from_presences(self, all_presences: dict[str, dict[str, Any]]) -> None:
        """Seed the in-memory Riot ID cache from already-fetched local chat presences."""
        if not all_presences:
            return
        seeded: dict[str, tuple[str, str]] = {}
        for pid, pres in all_presences.items():
            if not pid or not isinstance(pres, dict):
                continue
            gname = str(pres.get("game_name") or "").strip()
            gtag = str(pres.get("game_tag") or "").strip()
            if gname:
                seeded[pid] = (gname, gtag or "VAL")
        if seeded:
            self._merge_name_cache(seeded, {})

    def _seed_names_from_friends(self, lockfile: LockfileInfo) -> None:
        """Read-only local Riot Client friends list seeding (0 remote calls, refreshed every 5 min)."""
        now = time.monotonic()
        with self._lock:
            if self._friends_synced_at > 0.0 and (now - self._friends_synced_at) < 300.0:
                return
            self._friends_synced_at = now
        data = self._local_get(lockfile, "/chat/v4/friends", timeout=1.5)
        friends = (data or {}).get("friends") if isinstance(data, dict) else None
        if not isinstance(friends, list):
            return
        seeded: dict[str, tuple[str, str]] = {}
        for fr in friends:
            if not isinstance(fr, dict):
                continue
            pid = str(fr.get("puuid") or "").strip()
            gname = str(fr.get("game_name") or "").strip()
            gtag = str(fr.get("game_tag") or "").strip()
            if pid and gname:
                seeded[pid] = (gname, gtag or "VAL")
        if seeded:
            self._merge_name_cache(seeded, {})

    def _remember_player_mmr(self, puuid: str, mmr: dict[str, Any], now: float | None = None) -> None:
        if not puuid or not isinstance(mmr, dict) or not mmr.get("mmr_ok"):
            return
        ts = time.monotonic() if now is None else now
        clean = {
            k: v
            for k, v in mmr.items()
            if k not in (
                "name",
                "tag",
                "name_ok",
                "retry_count",
                "retry_after",
                "mmr_retry_count",
                "mmr_retry_after",
                "name_retry_count",
                "name_retry_after",
                "upd_retry_count",
                "upd_retry_after",
                "history_ok",
                "history_retry_count",
                "history_retry_after",
                "fetched_at",
            )
        }
        with self._lock:
            self._player_mmr_cache[puuid] = (ts, clean)
            while len(self._player_mmr_cache) > 120:
                oldest = next(iter(self._player_mmr_cache))
                self._player_mmr_cache.pop(oldest, None)

    def _get_recent_player_mmr(self, puuid: str, now: float, max_age: float = 600.0) -> dict[str, Any] | None:
        with self._lock:
            item = self._player_mmr_cache.get(puuid)
            if not item:
                return None
            saved_at, data = item
            if (now - saved_at) > max_age:
                return None
            return dict(data)

    def _glz_get_with_retry(self, url: str, auth: dict[str, str], timeout: float = 4.5) -> requests.Response | None:
        """Issue a read-only Riot GLZ GET request with 401 token refresh and 429/5xx single retry."""
        for attempt in range(2):
            try:
                res = self._remote_session.get(url, headers=self._riot_headers(auth), timeout=timeout)
            except Exception:
                if attempt == 0:
                    time.sleep(0.25)
                    continue
                return None
            status = int(getattr(res, "status_code", 0) or 0)
            if status == 401 and attempt == 0:
                lf = self._active_lockfile or self.read_lockfile()
                if lf is not None:
                    fresh = self.get_local_auth(lf)
                    if fresh:
                        auth.update(fresh)
                        continue
            if status in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(0.35)
                continue
            return res
        return None

    def _pd_request_with_retry(
        self,
        method: str,
        url: str,
        auth: dict[str, str],
        *,
        json_body: Any = None,
        timeout: float = 6.0,
        retries: int = 2,
    ) -> tuple[int, Any]:
        """Issue a read-only Riot PD request with shared 429 backoff, 401 refresh, and client-version refresh."""
        last_status = 0
        for attempt in range(retries + 1):
            with self._lock:
                backoff_rem = self._pd_backoff_until - time.monotonic()
            if backoff_rem > 0.0:
                time.sleep(min(2.5, backoff_rem))

            headers = self._riot_headers(auth)
            try:
                res = self._remote_session.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    timeout=timeout,
                )
            except requests.RequestException:
                if attempt < retries:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                return 0, None
            except Exception:
                return 0, None

            last_status = int(getattr(res, "status_code", 0) or 0)
            if last_status == 200:
                try:
                    return 200, res.json()
                except Exception:
                    return 200, None

            if last_status == 401 and attempt < retries:
                lf = self._active_lockfile or self.read_lockfile()
                if lf is not None:
                    fresh = self.get_local_auth(lf)
                    if fresh:
                        auth.update(fresh)
                        continue

            if last_status == 429 and attempt < retries:
                raw_ra = ""
                try:
                    raw_ra = str((res.headers or {}).get("Retry-After") or "").strip()
                except Exception:
                    raw_ra = ""
                wait_s = 0.6 * (attempt + 1)
                if raw_ra:
                    try:
                        wait_s = max(0.35, min(4.0, float(raw_ra)))
                    except ValueError:
                        pass
                with self._lock:
                    self._pd_backoff_until = max(self._pd_backoff_until, time.monotonic() + wait_s)
                time.sleep(wait_s)
                continue

            if last_status in (500, 502, 503, 504) and attempt < retries:
                time.sleep(0.4 * (attempt + 1))
                continue

            if last_status == 400 and attempt < retries:
                body_text = str(getattr(res, "text", "") or "").upper()
                if "BAD_CLIENT_VERSION" in body_text and self._maybe_refresh_client_version():
                    continue

            return last_status, None

        return last_status, None

    def _split_cached_names(self, puuids: list[str]) -> tuple[dict[str, tuple[str, str]], list[str]]:
        unique_puuids = [str(p) for p in dict.fromkeys(puuids) if p]
        out: dict[str, tuple[str, str]] = {}
        missing: list[str] = []
        with self._lock:
            for p in unique_puuids:
                cached_name = self._name_cache.get(p)
                if cached_name is not None:
                    out[p] = cached_name
                else:
                    missing.append(p)
        return out, missing

    def _merge_name_cache(self, fetched: dict[str, tuple[str, str]], out: dict[str, tuple[str, str]]) -> dict[str, tuple[str, str]]:
        if fetched:
            changed = False
            with self._lock:
                for k, v in fetched.items():
                    if k and v[0] and v[0] != "Jugador" and self._name_cache.get(k) != v:
                        self._name_cache[k] = v
                        changed = True
                while len(self._name_cache) > 4000:
                    oldest = next(iter(self._name_cache))
                    self._name_cache.pop(oldest, None)
                if changed:
                    self._save_name_disk_cache_locked()
            out.update(fetched)
        return out

    def _fetch_names(self, shard: str, auth: dict[str, str], puuids: list[str]) -> dict[str, tuple[str, str]]:
        out, missing = self._split_cached_names(puuids)
        if not missing:
            return out

        url = f"https://pd.{shard}.a.pvp.net/name-service/v2/players"
        fetched: dict[str, tuple[str, str]] = {}
        for i in range(0, len(missing), 50):
            chunk = missing[i : i + 50]
            status, data = self._pd_request_with_retry(
                "PUT",
                url,
                auth,
                json_body=chunk,
                timeout=6.0,
                retries=2,
            )
            if status != 200 or not isinstance(data, list):
                continue
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                subj = str(entry.get("Subject") or "")
                gname = str(entry.get("GameName") or "").strip()
                gtag = str(entry.get("TagLine") or "").strip()
                if subj and gname:
                    fetched[subj] = (gname, gtag or "VAL")

        return self._merge_name_cache(fetched, out)

    def _fetch_names_henrik(
        self,
        puuids: list[str],
        henrik_api_key: str,
        *,
        match_id: str = "",
        wait_budget: float = 0.65,
    ) -> dict[str, tuple[str, str]]:
        """Non-blocking, deduplicated, quota-aware HenrikDev fallback for Incognito names.

        Waits at most `wait_budget` seconds for fast hits so healthy networks reveal hidden
        names on the first paint, while slow/unreachable networks return immediately and
        finish asynchronously in daemon threads without stalling `/api/live`.
        """
        out, missing = self._split_cached_names(puuids)
        clean_key = str(henrik_api_key or "").strip()
        if not missing or self._henrik is None or not clean_key:
            return out
        if hasattr(self._henrik, "is_puuid_lookup_in_cooldown") and self._henrik.is_puuid_lookup_in_cooldown(clean_key):
            return out

        lookup_fn = (
            self._henrik.lookup_name_by_puuid_smart
            if hasattr(self._henrik, "lookup_name_by_puuid_smart")
            else self._henrik.lookup_name_by_puuid
        )

        # Filter out known 404 misses and cap to 8 per match to protect Basic Key 30 req/min quota
        targets: list[str] = []
        for p in missing:
            if hasattr(self._henrik, "is_puuid_known_miss") and self._henrik.is_puuid_known_miss(p):
                continue
            targets.append(p)
            if len(targets) >= 8:
                break
        if not targets:
            return out

        wait_events: list[tuple[str, threading.Event]] = []
        to_spawn: list[tuple[str, threading.Event]] = []
        with self._lock:
            for p in targets:
                existing_ev = self._incog_inflight.get(p)
                if existing_ev is not None:
                    wait_events.append((p, existing_ev))
                else:
                    ev = threading.Event()
                    self._incog_inflight[p] = ev
                    wait_events.append((p, ev))
                    to_spawn.append((p, ev))

        def _worker(target_puuid: str, done_ev: threading.Event) -> None:
            pair: tuple[str, str] | None = None
            try:
                with self._incog_sem:
                    if hasattr(self._henrik, "is_puuid_lookup_in_cooldown") and self._henrik.is_puuid_lookup_in_cooldown(clean_key):
                        return
                    pair = lookup_fn(target_puuid, clean_key)
                if pair:
                    self._merge_name_cache({target_puuid: pair}, {})
                    if match_id:
                        with self._lock:
                            bucket = self._match_player_cache.get(match_id)
                            if isinstance(bucket, dict) and target_puuid in bucket:
                                bucket[target_puuid]["name"] = pair[0]
                                bucket[target_puuid]["tag"] = pair[1]
                                bucket[target_puuid]["name_ok"] = True
                                bucket[target_puuid]["name_retry_count"] = 0
                                bucket[target_puuid]["name_retry_after"] = 0.0
                        with self._live_fetch_lock:
                            self._last_live_cache = (0.0, None)
            except Exception:
                pass
            finally:
                with self._lock:
                    if self._incog_inflight.get(target_puuid) is done_ev:
                        self._incog_inflight.pop(target_puuid, None)
                done_ev.set()

        for p, ev in to_spawn:
            threading.Thread(
                target=_worker,
                args=(p, ev),
                daemon=True,
                name=f"AsteriaIncog-{p[:8]}",
            ).start()

        deadline = time.monotonic() + max(0.0, float(wait_budget))
        for _, ev in wait_events:
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                break
            ev.wait(timeout=rem)

        with self._lock:
            for p in targets:
                cached = self._name_cache.get(p)
                if cached is not None:
                    out[p] = cached
        return out

    def _fetch_player_match_history(
        self,
        shard: str,
        auth: dict[str, str],
        puuid: str,
        end_index: int = 20,
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Fetch recent match IDs across all queues (single non-retried PD GET)."""
        hist_status, hist_raw = self._pd_request_with_retry(
            "GET",
            f"https://pd.{shard}.a.pvp.net/match-history/v1/history/{puuid}?startIndex=0&endIndex={end_index}",
            auth,
            timeout=3.5,
            retries=0,
        )
        if hist_status == 429:
            with self._lock:
                self._pd_backoff_until = max(self._pd_backoff_until, time.monotonic() + 1.5)
            return False, []
        if hist_status != 200 or not isinstance(hist_raw, dict):
            return False, []
        items: list[dict[str, Any]] = []
        for item in (hist_raw.get("History") or [])[:end_index]:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("MatchID") or "").strip()
            if not mid:
                continue
            items.append({
                "match_id": mid,
                "result": "",
                "start_time": int(item.get("GameStartTime", 0) or 0),
                "queue": str(item.get("QueueID") or "").strip().lower(),
            })
        return True, items

    def _fetch_player_updates_only(
        self,
        shard: str,
        auth: dict[str, str],
        puuid: str,
        *,
        fetch_history_for_parties: bool = True,
    ) -> dict[str, Any]:
        """Retry competitiveupdates (without repeating /mmr/v1/players) for a player whose upd_ok was False."""
        upd_status, upd_raw = self._pd_request_with_retry(
            "GET",
            f"https://pd.{shard}.a.pvp.net/mmr/v1/players/{puuid}/competitiveupdates?startIndex=0&endIndex=20&queue=competitive",
            auth,
            timeout=5.0,
            retries=2,
        )
        updates_json = upd_raw if isinstance(upd_raw, dict) else {}
        cur_sid = self.assets.current_season_id
        form = []
        recent_matches: list[dict[str, Any]] = []
        last_rr_change = 0
        matches = updates_json.get("Matches") or []
        for idx, m in enumerate(matches[:20]):
            if not isinstance(m, dict):
                continue
            mid = str(m.get("MatchID") or "").strip()
            delta = int(m.get("RankedRatingEarned", 0) or 0)
            res_code = "W" if delta > 0 else ("L" if delta < 0 else "D")
            if mid:
                recent_matches.append({
                    "match_id": mid,
                    "result": res_code,
                    "start_time": int(m.get("MatchStartTime", 0) or 0),
                    "queue": "competitive",
                })
            if idx < 5:
                if idx == 0:
                    last_rr_change = delta
                map_info = self.assets.get_map(m.get("MapID"))
                form.append({
                    "result": res_code,
                    "rr_delta": delta,
                    "map": map_info["name"],
                })

        rescue_tier = 0
        rescue_rr = 0
        if matches and isinstance(matches[0], dict):
            m0 = matches[0]
            m_tier = int(m0.get("TierAfterUpdate", 0) or 0)
            if m_tier in (1, 2):
                m_tier = 0
            m_rr = int(m0.get("RankedRatingAfterUpdate", 0) or 0)
            m_sid = str(m0.get("SeasonID") or "").strip()
            if m_tier >= 3 and (
                not m_sid or _is_current_or_newer_season(m_sid, cur_sid, self.assets.get_season_order_index)
            ):
                rescue_tier = m_tier
                rescue_rr = m_rr

        history_ok = False
        if fetch_history_for_parties and upd_status == 200 and not recent_matches:
            history_ok, hist_matches = self._fetch_player_match_history(shard, auth, puuid, end_index=20)
            if hist_matches:
                recent_matches = hist_matches

        return {
            "form": form,
            "last_rr_change": last_rr_change,
            "recent_matches": recent_matches,
            "upd_ok": upd_status == 200,
            "history_ok": history_ok,
            "rescue_tier": rescue_tier,
            "rescue_rr": rescue_rr,
        }

    def _fetch_player_mmr_and_form(
        self,
        shard: str,
        auth: dict[str, str],
        puuid: str,
        *,
        fetch_history_for_parties: bool = True,
    ) -> dict[str, Any]:
        mmr_status, mmr_raw = self._pd_request_with_retry(
            "GET",
            f"https://pd.{shard}.a.pvp.net/mmr/v1/players/{puuid}",
            auth,
            timeout=5.0,
            retries=2,
        )
        upd_status, upd_raw = self._pd_request_with_retry(
            "GET",
            f"https://pd.{shard}.a.pvp.net/mmr/v1/players/{puuid}/competitiveupdates?startIndex=0&endIndex=20&queue=competitive",
            auth,
            timeout=5.0,
            retries=2,
        )

        mmr_json = mmr_raw if isinstance(mmr_raw, dict) else {}
        updates_json = upd_raw if isinstance(upd_raw, dict) else {}
        cur_sid = self.assets.current_season_id
        extracted = extract_peak_tier(
            mmr_json,
            cur_sid,
            season_order_fn=self.assets.get_season_order_index,
        )

        form = []
        recent_matches: list[dict[str, Any]] = []
        last_rr_change = 0
        matches = updates_json.get("Matches") or []
        for idx, m in enumerate(matches[:20]):
            if not isinstance(m, dict):
                continue
            mid = str(m.get("MatchID") or "").strip()
            delta = int(m.get("RankedRatingEarned", 0) or 0)
            res_code = "W" if delta > 0 else ("L" if delta < 0 else "D")
            if mid:
                recent_matches.append({
                    "match_id": mid,
                    "result": res_code,
                    "start_time": int(m.get("MatchStartTime", 0) or 0),
                    "queue": "competitive",
                })
            if idx < 5:
                if idx == 0:
                    last_rr_change = delta
                map_info = self.assets.get_map(m.get("MapID"))
                form.append({
                    "result": res_code,
                    "rr_delta": delta,
                    "map": map_info["name"],
                })

        if extracted["current_tier"] == 0 and matches and isinstance(matches[0], dict):
            m0 = matches[0]
            m_tier = int(m0.get("TierAfterUpdate", 0) or 0)
            if m_tier in (1, 2):
                m_tier = 0
            m_rr = int(m0.get("RankedRatingAfterUpdate", 0) or 0)
            m_sid = str(m0.get("SeasonID") or "").strip()
            if m_tier >= 3 and (
                not m_sid or _is_current_or_newer_season(m_sid, cur_sid, self.assets.get_season_order_index)
            ):
                extracted["current_tier"] = m_tier
                extracted["rr"] = m_rr
                extracted["peak_tier"] = max(extracted["peak_tier"], m_tier)

        history_ok = False
        if fetch_history_for_parties and upd_status == 200 and not recent_matches:
            history_ok, hist_matches = self._fetch_player_match_history(shard, auth, puuid, end_index=20)
            if hist_matches:
                recent_matches = hist_matches

        return {
            **extracted,
            "form": form,
            "last_rr_change": last_rr_change,
            "recent_matches": recent_matches,
            "mmr_ok": mmr_status == 200,
            "upd_ok": upd_status == 200,
            "history_ok": history_ok,
        }

    def get_diagnostics(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Return safe connection diagnostics without leaking secrets."""
        lockfile = self.read_lockfile()
        riot_enabled = True
        auth_ok = False
        valorant_running = False
        region = settings.get("region", "auto")
        shard = REGION_TO_SHARD.get(region, "na") if region != "auto" else "na"
        loop_state = "OFFLINE"

        if lockfile:
            sessions = self._local_get(lockfile, "/product-session/v1/external-sessions") or {}
            auth = self.get_local_auth(lockfile)
            auth_ok = auth is not None
            region, shard = self.detect_region_shard(
                lockfile,
                str(settings.get("region", "auto")),
                sessions=sessions,
            )
            has_sessions_map = isinstance(sessions, dict) and bool(sessions)
            session_active = has_active_valorant_session(sessions)
            if auth:
                own_pres, _ = self._get_presences(lockfile, auth["puuid"])
                valorant_running = session_active if has_sessions_map else bool(own_pres)
                if valorant_running:
                    loop_state = own_pres.get("session_loop_state") or "MENUS"
            else:
                valorant_running = session_active

        return {
            "riot_sync_enabled": riot_enabled,
            "lockfile_found": lockfile is not None,
            "riot_client_reachable": auth_ok,
            "valorant_running": valorant_running,
            "region": region,
            "shard": shard,
            "session_state": loop_state,
            "client_version": self.assets.client_version,
            "assets_online": self.assets.online_loaded,
            "henrik_key_configured": bool(settings.get("henrik_api_key")),
            "vanguard_safety": {
                "read_only_lockfile": True,
                "zero_game_dir_access": True,
                "zero_memory_hooks": True,
                "zero_overlay_injection": True,
                "zero_mutating_actions": True,
            },
        }

    def _fetch_own_party(
        self,
        glz_base: str,
        puuid: str,
        headers: dict[str, str],
        fallback_party_id: str = "",
        auth: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Read-only lookup of the local player's current GLZ party and its members."""
        party_id = ""
        try:
            url = f"{glz_base}/parties/v1/players/{puuid}"
            if auth is not None:
                res = self._glz_get_with_retry(url, auth, timeout=4.0)
            else:
                res = self._remote_session.get(url, headers=headers, timeout=4)
            if res is not None and res.status_code == 200:
                party_id = str(res.json().get("CurrentPartyID") or "")
        except Exception:
            party_id = ""

        if not party_id:
            party_id = str(fallback_party_id or "")
        if not party_id:
            return None

        try:
            p_url = f"{glz_base}/parties/v1/parties/{party_id}"
            if auth is not None:
                p_res = self._glz_get_with_retry(p_url, auth, timeout=4.0)
            else:
                p_res = self._remote_session.get(p_url, headers=headers, timeout=4)
            if p_res is not None and p_res.status_code == 200:
                data = p_res.json()
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return None

    def get_live_match(self, settings: dict[str, Any]) -> dict[str, Any] | None:
        """Query local Riot Client & GLZ/PD read-only APIs for Lobby, Pregame, or Core-Game state."""
        with self._live_fetch_lock:
            now = time.monotonic()
            cached_at, cached_val = self._last_live_cache
            if cached_val is not None and (now - cached_at) < 2.0:
                return cached_val
            result = self._fetch_live_match_uncached(settings)
            self._last_live_cache = (time.monotonic(), result)
            return result

    def _fetch_live_match_uncached(self, settings: dict[str, Any]) -> dict[str, Any] | None:
        lockfile = self.read_lockfile()
        if not lockfile:
            return None
        self._active_lockfile = lockfile

        sessions = self._local_get(lockfile, "/product-session/v1/external-sessions", timeout=2.0)
        if isinstance(sessions, dict) and sessions and not has_active_valorant_session(sessions):
            # Riot Client is running in the system tray, but Valorant itself is closed
            return None

        auth = self.get_local_auth(lockfile)
        if not auth:
            return None

        puuid = auth["puuid"]
        own_pres, all_presences = self._get_presences(lockfile, puuid)
        if not has_active_valorant_session(sessions) and not own_pres:
            return None

        self._seed_names_from_presences(all_presences)
        self._seed_names_from_friends(lockfile)
        self._get_local_self_identity(lockfile, puuid)

        reveal_hidden = bool(settings.get("reveal_hidden_names", True))
        henrik_api_key = str(settings.get("henrik_api_key") or "").strip()
        region, shard = self.detect_region_shard(
            lockfile,
            str(settings.get("region", "auto")),
            sessions=sessions if isinstance(sessions, dict) else None,
        )
        headers = self._riot_headers(auth)
        loop_state = str(own_pres.get("session_loop_state") or "").upper()

        glz_base = f"https://glz-{region}-1.{shard}.a.pvp.net"
        own_party = self._fetch_own_party(
            glz_base,
            puuid,
            headers,
            fallback_party_id=own_pres.get("party_id") or "",
            auth=auth,
        )
        own_party_puuids: set[str] = set()
        party_tier_hints: dict[str, int] = {}
        for m in (own_party or {}).get("Members") or []:
            subj = str(m.get("Subject") or "")
            if not subj:
                continue
            own_party_puuids.add(subj)
            ct = int(m.get("CompetitiveTier", 0) or 0)
            if ct >= 3:
                party_tier_hints[subj] = ct

        try:
            cg_player = self._glz_get_with_retry(
                f"{glz_base}/core-game/v1/players/{puuid}",
                auth,
                timeout=4.0,
            )
            if cg_player is not None and cg_player.status_code == 200:
                match_id = str(cg_player.json().get("MatchID") or "")
                if match_id:
                    cg_match = self._glz_get_with_retry(
                        f"{glz_base}/core-game/v1/matches/{match_id}",
                        auth,
                        timeout=5.0,
                    )
                    if cg_match is not None and cg_match.status_code == 200:
                        return self._build_core_game_payload(
                            cg_match.json(),
                            puuid,
                            shard,
                            auth,
                            own_pres,
                            all_presences,
                            own_party_puuids=own_party_puuids,
                            party_tier_hints=party_tier_hints,
                            reveal_hidden_names=reveal_hidden,
                            henrik_api_key=henrik_api_key,
                        )
        except Exception:
            pass

        try:
            pg_player = self._glz_get_with_retry(
                f"{glz_base}/pregame/v1/players/{puuid}",
                auth,
                timeout=4.0,
            )
            if pg_player is not None and pg_player.status_code == 200:
                match_id = str(pg_player.json().get("MatchID") or "")
                if match_id:
                    pg_match = self._glz_get_with_retry(
                        f"{glz_base}/pregame/v1/matches/{match_id}",
                        auth,
                        timeout=5.0,
                    )
                    if pg_match is not None and pg_match.status_code == 200:
                        return self._build_pregame_payload(
                            pg_match.json(),
                            puuid,
                            shard,
                            auth,
                            own_pres,
                            all_presences,
                            own_party_puuids=own_party_puuids,
                            party_tier_hints=party_tier_hints,
                            reveal_hidden_names=reveal_hidden,
                            henrik_api_key=henrik_api_key,
                        )
        except Exception:
            pass

        # Detect Practice / The Range when presence reports INGAME on Poveglia/ShootingRange
        pres_pf = str(own_pres.get("provisioning_flow") or "").lower()
        pres_map = str(own_pres.get("match_map") or "")
        if loop_state == "INGAME" and (
            pres_pf in ("shootingrange", "newplayerexperience")
            or "/maps/poveglia" in pres_map.lower()
            or "/maps/npev2/" in pres_map.lower()
        ):
            return self._build_practice_payload(
                puuid,
                region,
                shard,
                auth,
                own_pres,
                all_presences,
                reveal_hidden_names=reveal_hidden,
                henrik_api_key=henrik_api_key,
            )

        if loop_state == "MENUS" or own_pres or own_party:
            return self._build_lobby_payload(
                own_party,
                puuid,
                region,
                shard,
                auth,
                own_pres,
                all_presences,
                reveal_hidden_names=reveal_hidden,
                henrik_api_key=henrik_api_key,
            )
        return None

    def _extract_incognito_puuids(self, players: list[dict[str, Any]], self_puuid: str) -> set[str]:
        return {
            str(p.get("Subject") or "")
            for p in players
            if p.get("Subject")
            and bool((p.get("PlayerIdentity") or {}).get("Incognito", False))
            and str(p.get("Subject") or "") != self_puuid
        }

    @staticmethod
    def _retry_backoff_seconds(attempt_num: int) -> float:
        if attempt_num <= 3:
            return 4.5
        if attempt_num <= 6:
            return 10.0
        return 25.0

    def _collect_candidate_party_match_ids(
        self,
        ordered_puuids: list[str],
        bucket: dict[str, dict[str, Any]],
        team_by_puuid: dict[str, str],
        own_party_puuids: set[str],
        now: float,
    ) -> list[str]:
        """Find unverified shared match IDs among same-team non-own-party players."""
        team_members: dict[str, list[str]] = {}
        for p in ordered_puuids:
            if not p or p in own_party_puuids:
                continue
            tid = str(team_by_puuid.get(p) or "")
            if tid:
                team_members.setdefault(tid, []).append(p)

        with self._lock:
            party_cache = dict(self._match_party_cache)
            retry_after = dict(self._match_detail_retry_after)

        mid_teammates: dict[str, set[str]] = {}
        mid_max_ts: dict[str, int] = {}
        for members in team_members.values():
            if len(members) < 2:
                continue
            for i in range(len(members)):
                a = members[i]
                rec_a = (bucket.get(a) or {}).get("recent_matches") or []
                if not rec_a:
                    continue
                map_a = {
                    str(r.get("match_id") or ""): str(r.get("result") or "")
                    for r in rec_a
                    if isinstance(r, dict) and r.get("match_id")
                }
                ts_a = {
                    str(r.get("match_id") or ""): int(r.get("start_time", 0) or 0)
                    for r in rec_a
                    if isinstance(r, dict) and r.get("match_id")
                }
                for j in range(i + 1, len(members)):
                    b = members[j]
                    rec_b = (bucket.get(b) or {}).get("recent_matches") or []
                    if not rec_b:
                        continue
                    map_b = {
                        str(r.get("match_id") or ""): str(r.get("result") or "")
                        for r in rec_b
                        if isinstance(r, dict) and r.get("match_id")
                    }
                    ts_b = {
                        str(r.get("match_id") or ""): int(r.get("start_time", 0) or 0)
                        for r in rec_b
                        if isinstance(r, dict) and r.get("match_id")
                    }
                    union_mids = set(map_a) | set(map_b)
                    already_verified_same = False
                    for mid in union_mids:
                        summary = party_cache.get(mid)
                        if not summary:
                            continue
                        p_map = summary.get("players") or {}
                        pa = p_map.get(a)
                        pb = p_map.get(b)
                        if pa and pb and pa.get("party_id") and pa["party_id"] == pb.get("party_id"):
                            already_verified_same = True
                            break
                    if already_verified_same:
                        continue
                    for mid in map_a:
                        if mid not in map_b:
                            continue
                        if not _results_compatible(map_a[mid], map_b[mid]):
                            continue
                        if mid in party_cache or retry_after.get(mid, 0.0) > now:
                            continue
                        mid_teammates.setdefault(mid, set()).update((a, b))
                        st = max(ts_a.get(mid, 0), ts_b.get(mid, 0))
                        if st > mid_max_ts.get(mid, 0):
                            mid_max_ts[mid] = st

        return sorted(
            mid_teammates.keys(),
            key=lambda m: (len(mid_teammates[m]), mid_max_ts.get(m, 0)),
            reverse=True,
        )

    def _enrich_players(
        self,
        match_id: str,
        puuids: list[str],
        shard: str,
        auth: dict[str, str],
        *,
        incognito_puuids: set[str] | None = None,
        reveal_hidden_names: bool = False,
        henrik_api_key: str = "",
        self_puuid: str = "",
        fetch_history_for_parties: bool = True,
        time_budget_sec: float = 6.5,
        team_by_puuid: dict[str, str] | None = None,
        own_party_puuids: set[str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        ordered_puuids = [p for p in dict.fromkeys(puuids) if p]
        if self_puuid and self_puuid in ordered_puuids:
            ordered_puuids = [self_puuid] + [p for p in ordered_puuids if p != self_puuid]
        incog_set = set(incognito_puuids or ())
        can_reveal_henrik = bool(reveal_hidden_names and str(henrik_api_key or "").strip() and self._henrik is not None)
        match_lock = self._get_match_lock(match_id)

        with match_lock:
            started_at = time.monotonic()
            now = started_at
            is_party = match_id.startswith("party:")
            party_ttl = 120.0
            team_map = {str(k): str(v or "") for k, v in (team_by_puuid or {}).items() if k}
            own_set = set(own_party_puuids or ())
            phase2_enabled = bool(fetch_history_for_parties and team_map and not is_party)
            team_counts: dict[str, int] = {}
            if phase2_enabled:
                for p in ordered_puuids:
                    tid = team_map.get(p, "")
                    if tid and p not in own_set:
                        team_counts[tid] = team_counts.get(tid, 0) + 1
            party_eligible_puuids = [
                p
                for p in ordered_puuids
                if phase2_enabled and p not in own_set and team_counts.get(team_map.get(p, ""), 0) >= 2
            ]

            with self._lock:
                cached = self._match_player_cache.setdefault(match_id, {})
                need_mmr: list[str] = []
                need_upd: list[str] = []
                need_names: list[str] = []
                need_history_pre: list[str] = []
                for p in ordered_puuids:
                    entry = cached.get(p)
                    if entry is None:
                        need_mmr.append(p)
                        need_names.append(p)
                        continue
                    mmr_retry_after = float(entry.get("mmr_retry_after", entry.get("retry_after", 0.0)) or 0.0)
                    upd_retry_after = float(entry.get("upd_retry_after", 0.0) or 0.0)
                    name_retry_after = float(entry.get("name_retry_after", entry.get("retry_after", 0.0)) or 0.0)
                    expired_party = is_party and (now - float(entry.get("fetched_at", 0.0) or 0.0) > party_ttl)
                    if (entry.get("mmr_ok") is False and now >= mmr_retry_after) or expired_party:
                        need_mmr.append(p)
                    elif entry.get("mmr_ok") is True and entry.get("upd_ok") is False and now >= upd_retry_after:
                        need_upd.append(p)
                    incog_needs_lookup = (
                        p in incog_set
                        and can_reveal_henrik
                        and str(entry.get("name") or "Jugador") == "Jugador"
                    )
                    if (entry.get("name_ok") is False or incog_needs_lookup) and now >= name_retry_after:
                        need_names.append(p)
                    if (
                        p in party_eligible_puuids
                        and entry.get("upd_ok") is not False
                        and entry.get("history_ok") is not True
                        and now >= float(entry.get("history_retry_after", 0.0) or 0.0)
                    ):
                        need_history_pre.append(p)
                cached_snapshot = {k: dict(v) for k, v in cached.items()}
                backoff_ok_pre = self._pd_backoff_until <= now

            cand_mids_pre = (
                self._collect_candidate_party_match_ids(ordered_puuids, cached_snapshot, team_map, own_set, now)
                if (phase2_enabled and backoff_ok_pre)
                else []
            )
            can_phase2_pre = bool(phase2_enabled and backoff_ok_pre and (need_history_pre or cand_mids_pre))
            if not need_mmr and not need_names and not need_upd and not can_phase2_pre:
                return cached_snapshot

            names = self._fetch_names(shard, auth, need_names) if need_names else {}
            unresolved_incog = [p for p in need_names if p not in names and p in incog_set]
            henrik_attempted = False
            if unresolved_incog and can_reveal_henrik:
                henrik_attempted = True
                names.update(
                    self._fetch_names_henrik(
                        unresolved_incog,
                        henrik_api_key,
                        match_id=match_id,
                    )
                )
            henrik_in_cooldown = bool(
                henrik_attempted
                and self._henrik is not None
                and hasattr(self._henrik, "is_puuid_lookup_in_cooldown")
                and self._henrik.is_puuid_lookup_in_cooldown(henrik_api_key)
            )

            mmr_results: dict[str, dict[str, Any]] = {}
            mmr_deferred: set[str] = set()
            if need_mmr:
                pool = ThreadPoolExecutor(max_workers=min(4, len(need_mmr)))
                try:
                    if fetch_history_for_parties:
                        futures = {
                            p: pool.submit(self._fetch_player_mmr_and_form, shard, auth, p)
                            for p in need_mmr
                        }
                    else:
                        futures = {
                            p: pool.submit(
                                self._fetch_player_mmr_and_form,
                                shard,
                                auth,
                                p,
                                fetch_history_for_parties=False,
                            )
                            for p in need_mmr
                        }
                    _, pending_futs = futures_wait(
                        futures.values(),
                        timeout=max(0.5, float(time_budget_sec)),
                    )
                    for p, fut in futures.items():
                        if fut in pending_futs:
                            mmr_deferred.add(p)
                            continue
                        try:
                            mmr_results[p] = fut.result(timeout=0.05)
                        except Exception:
                            mmr_results[p] = {
                                **extract_peak_tier(None),
                                "form": [],
                                "last_rr_change": 0,
                                "recent_matches": [],
                                "mmr_ok": False,
                                "upd_ok": False,
                            }
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)

            upd_results: dict[str, dict[str, Any]] = {}
            rem_after_mmr = float(time_budget_sec) - (time.monotonic() - started_at)
            if need_upd and rem_after_mmr >= 0.5:
                upd_pool = ThreadPoolExecutor(max_workers=min(3, len(need_upd)))
                try:
                    upd_futs = {
                        p: upd_pool.submit(
                            self._fetch_player_updates_only,
                            shard,
                            auth,
                            p,
                            fetch_history_for_parties=fetch_history_for_parties,
                        )
                        for p in need_upd
                    }
                    _, upd_pending = futures_wait(upd_futs.values(), timeout=max(0.5, rem_after_mmr))
                    for p, fut in upd_futs.items():
                        if fut in upd_pending:
                            continue
                        try:
                            upd_results[p] = fut.result(timeout=0.05)
                        except Exception:
                            upd_results[p] = {"upd_ok": False, "history_ok": False, "recent_matches": []}
                finally:
                    upd_pool.shutdown(wait=False, cancel_futures=True)

            with self._lock:
                while len(self._match_player_cache) > 4:
                    oldest = next((k for k in self._match_player_cache if k != match_id), None)
                    if oldest is None:
                        break
                    self._match_player_cache.pop(oldest, None)
                if len(self._match_locks) > 16:
                    for mid_k in [k for k in list(self._match_locks) if k != match_id and k not in self._match_player_cache]:
                        lk = self._match_locks.get(mid_k)
                        if lk is not None and not lk.locked():
                            self._match_locks.pop(mid_k, None)

                bucket = self._match_player_cache.setdefault(match_id, {})
                done_at = time.monotonic()
                meta_keys = (
                    "name",
                    "tag",
                    "name_ok",
                    "retry_count",
                    "retry_after",
                    "mmr_retry_count",
                    "mmr_retry_after",
                    "name_retry_count",
                    "name_retry_after",
                    "upd_retry_count",
                    "upd_retry_after",
                    "history_ok",
                    "history_retry_count",
                    "history_retry_after",
                    "fetched_at",
                )
                for p in set(need_names) | set(need_mmr) | set(need_upd):
                    prev = bucket.get(p) or {}
                    cached_global_name = self._name_cache.get(p)
                    if p in names:
                        gname, gtag = names[p]
                        name_ok = True
                    elif cached_global_name is not None and cached_global_name[0] and cached_global_name[0] != "Jugador":
                        gname, gtag = cached_global_name
                        name_ok = True
                    elif prev.get("name_ok") is True and prev.get("name") and str(prev.get("name")) != "Jugador":
                        gname = str(prev["name"])
                        gtag = str(prev.get("tag") or "VAL")
                        name_ok = True
                    elif p in incog_set and not can_reveal_henrik:
                        gname = str(prev.get("name") or "Jugador")
                        gtag = str(prev.get("tag") or "VAL")
                        name_ok = True
                    else:
                        gname = str(prev.get("name") or "Jugador")
                        gtag = str(prev.get("tag") or "VAL")
                        name_ok = False

                    if p in mmr_results:
                        new_mmr = mmr_results[p]
                        if new_mmr.get("mmr_ok"):
                            self._remember_player_mmr(p, new_mmr, done_at)
                        fallback_mmr = (
                            self._get_recent_player_mmr(p, done_at)
                            if (not new_mmr.get("mmr_ok") and int(new_mmr.get("current_tier", 0) or 0) == 0)
                            else None
                        )
                        preserve_prev_rank = (
                            not new_mmr.get("mmr_ok")
                            and int(new_mmr.get("current_tier", 0) or 0) == 0
                            and int(prev.get("current_tier", 0) or 0) >= 3
                        )
                        if preserve_prev_rank:
                            merged_mmr = {k: v for k, v in prev.items() if k not in meta_keys}
                            merged_mmr["mmr_ok"] = False
                            merged_mmr["upd_ok"] = bool(new_mmr.get("upd_ok", False))
                        elif fallback_mmr is not None:
                            merged_mmr = dict(fallback_mmr)
                            merged_mmr["mmr_ok"] = False
                            merged_mmr["upd_ok"] = bool(new_mmr.get("upd_ok", False))
                        else:
                            merged_mmr = dict(new_mmr)
                        mmr_ok = bool(new_mmr.get("mmr_ok", True))
                    elif p in mmr_deferred:
                        fallback_mmr = self._get_recent_player_mmr(p, done_at)
                        if prev:
                            merged_mmr = {k: v for k, v in prev.items() if k not in meta_keys}
                        elif fallback_mmr is not None:
                            merged_mmr = dict(fallback_mmr)
                        else:
                            merged_mmr = {
                                **extract_peak_tier(None),
                                "form": [],
                                "last_rr_change": 0,
                                "recent_matches": [],
                                "upd_ok": False,
                            }
                        merged_mmr["mmr_ok"] = False
                        mmr_ok = False
                    else:
                        merged_mmr = {k: v for k, v in prev.items() if k not in meta_keys}
                        mmr_ok = bool(prev.get("mmr_ok", True))

                    upd_ok = bool(merged_mmr.get("upd_ok", prev.get("upd_ok", True)))
                    history_ok = bool(prev.get("history_ok", False))
                    history_retry_count = int(prev.get("history_retry_count", 0) or 0)
                    history_retry_after = float(prev.get("history_retry_after", 0.0) or 0.0)

                    if p in mmr_results:
                        new_mmr = mmr_results[p]
                        merged_mmr["recent_matches"] = _merge_recent_matches(
                            prev.get("recent_matches") or [],
                            merged_mmr.get("recent_matches") or [],
                        )
                        if new_mmr.get("history_ok"):
                            history_ok = True
                            history_retry_count = 0
                            history_retry_after = 0.0
                        if new_mmr.get("upd_ok") is False:
                            upd_retry_count = int(prev.get("upd_retry_count", 0) or 0) + 1
                            upd_retry_after = done_at + self._retry_backoff_seconds(upd_retry_count)
                            upd_ok = False
                        else:
                            upd_retry_count = 0
                            upd_retry_after = 0.0
                            upd_ok = True
                    elif p in upd_results:
                        u_res = upd_results[p]
                        if u_res.get("upd_ok"):
                            merged_mmr["form"] = u_res.get("form") or []
                            merged_mmr["last_rr_change"] = int(u_res.get("last_rr_change", 0) or 0)
                            merged_mmr["recent_matches"] = _merge_recent_matches(
                                prev.get("recent_matches") or [],
                                u_res.get("recent_matches") or [],
                            )
                            if int(merged_mmr.get("current_tier", 0) or 0) == 0 and int(u_res.get("rescue_tier", 0) or 0) >= 3:
                                rt = int(u_res["rescue_tier"])
                                merged_mmr["current_tier"] = rt
                                merged_mmr["rr"] = int(u_res.get("rescue_rr", 0) or 0)
                                merged_mmr["peak_tier"] = max(int(merged_mmr.get("peak_tier", 0) or 0), rt)
                            upd_ok = True
                            upd_retry_count = 0
                            upd_retry_after = 0.0
                            if u_res.get("history_ok"):
                                history_ok = True
                                history_retry_count = 0
                                history_retry_after = 0.0
                        else:
                            upd_ok = False
                            upd_retry_count = int(prev.get("upd_retry_count", 0) or 0) + 1
                            upd_retry_after = done_at + self._retry_backoff_seconds(upd_retry_count)
                    else:
                        upd_retry_count = int(prev.get("upd_retry_count", 0) or 0)
                        upd_retry_after = float(prev.get("upd_retry_after", 0.0) or 0.0)

                    merged_mmr["upd_ok"] = upd_ok

                    if p in mmr_deferred:
                        # Budget-deferred players should be picked up immediately on the next poll
                        mmr_retry_count = int(prev.get("mmr_retry_count", prev.get("retry_count", 0)) or 0)
                        mmr_retry_after = done_at
                    elif not mmr_ok:
                        mmr_retry_count = int(prev.get("mmr_retry_count", prev.get("retry_count", 0)) or 0) + 1
                        mmr_retry_after = done_at + self._retry_backoff_seconds(mmr_retry_count)
                    else:
                        mmr_retry_count = 0
                        mmr_retry_after = 0.0

                    if not name_ok:
                        name_retry_count = int(prev.get("name_retry_count", 0) or 0) + 1
                        if p in incog_set and p in self._incog_inflight:
                            name_retry_after = done_at + 1.5
                        elif p in incog_set and (
                            henrik_in_cooldown
                            or (
                                self._henrik is not None
                                and hasattr(self._henrik, "is_puuid_known_miss")
                                and self._henrik.is_puuid_known_miss(p)
                            )
                        ):
                            cd_rem = (
                                self._henrik.puuid_cooldown_remaining(henrik_api_key)
                                if (self._henrik is not None and hasattr(self._henrik, "puuid_cooldown_remaining"))
                                else 30.0
                            )
                            name_retry_after = done_at + max(30.0, cd_rem)
                        else:
                            name_retry_after = done_at + self._retry_backoff_seconds(name_retry_count)
                    else:
                        name_retry_count = 0
                        name_retry_after = 0.0

                    bucket[p] = {
                        **merged_mmr,
                        "name": gname,
                        "tag": gtag,
                        "name_ok": name_ok,
                        "mmr_ok": mmr_ok,
                        "upd_ok": upd_ok,
                        "history_ok": history_ok,
                        "retry_count": mmr_retry_count,
                        "retry_after": mmr_retry_after,
                        "mmr_retry_count": mmr_retry_count,
                        "mmr_retry_after": mmr_retry_after,
                        "upd_retry_count": upd_retry_count,
                        "upd_retry_after": upd_retry_after,
                        "history_retry_count": history_retry_count,
                        "history_retry_after": history_retry_after,
                        "name_retry_count": name_retry_count,
                        "name_retry_after": name_retry_after,
                        "fetched_at": done_at,
                    }
                bucket_snapshot = {k: dict(v) for k, v in bucket.items()}

            if not phase2_enabled or mmr_deferred:
                return bucket_snapshot

            # Phase 2a: All-queue match history for party-eligible teammates/enemies
            now2 = time.monotonic()
            rem2 = float(time_budget_sec) - (now2 - started_at)
            if rem2 >= 1.2 and self._pd_backoff_until <= now2:
                need_hist = [
                    p
                    for p in party_eligible_puuids
                    if bucket_snapshot.get(p) is not None
                    and bucket_snapshot[p].get("upd_ok") is not False
                    and bucket_snapshot[p].get("history_ok") is not True
                    and now2 >= float(bucket_snapshot[p].get("history_retry_after", 0.0) or 0.0)
                ]
                h_batch = need_hist[:4]
                if h_batch:
                    h_pool = ThreadPoolExecutor(max_workers=min(2, len(h_batch)))
                    h_results: dict[str, tuple[bool, list[dict[str, Any]]]] = {}
                    try:
                        h_futs = {
                            p: h_pool.submit(self._fetch_player_match_history, shard, auth, p, 20)
                            for p in h_batch
                        }
                        _, h_pending = futures_wait(h_futs.values(), timeout=min(rem2, 3.0))
                        for p, fut in h_futs.items():
                            if fut in h_pending:
                                continue
                            try:
                                h_results[p] = fut.result(timeout=0.05)
                            except Exception:
                                h_results[p] = (False, [])
                    finally:
                        h_pool.shutdown(wait=False, cancel_futures=True)
                    if h_results:
                        h_done_at = time.monotonic()
                        with self._lock:
                            bucket = self._match_player_cache.setdefault(match_id, {})
                            for p, (ok, items) in h_results.items():
                                ent = bucket.get(p)
                                if not ent:
                                    continue
                                if ok:
                                    ent["recent_matches"] = _merge_recent_matches(ent.get("recent_matches") or [], items)
                                    ent["history_ok"] = True
                                    ent["history_retry_count"] = 0
                                    ent["history_retry_after"] = 0.0
                                else:
                                    cnt = int(ent.get("history_retry_count", 0) or 0) + 1
                                    ent["history_retry_count"] = cnt
                                    ent["history_retry_after"] = h_done_at + self._retry_backoff_seconds(cnt)
                            bucket_snapshot = {k: dict(v) for k, v in bucket.items()}

            # Phase 2b: Verify exact partyId via match-details for shared matches
            now3 = time.monotonic()
            rem3 = float(time_budget_sec) - (now3 - started_at)
            if rem3 >= 1.0 and self._pd_backoff_until <= now3:
                cand_mids = self._collect_candidate_party_match_ids(
                    ordered_puuids,
                    bucket_snapshot,
                    team_map,
                    own_set,
                    now3,
                )
                d_batch = cand_mids[:3]
                if d_batch:
                    headers = self._riot_headers(auth)
                    d_pool = ThreadPoolExecutor(max_workers=min(2, len(d_batch)))
                    d_results: dict[str, dict[str, Any] | None] = {}
                    try:
                        d_futs = {
                            mid: d_pool.submit(self._get_cached_match_detail, mid, shard, headers, auth)
                            for mid in d_batch
                        }
                        _, d_pending = futures_wait(d_futs.values(), timeout=min(rem3, 3.5))
                        for mid, fut in d_futs.items():
                            if fut in d_pending:
                                continue
                            try:
                                d_results[mid] = fut.result(timeout=0.05)
                            except Exception:
                                d_results[mid] = None
                    finally:
                        d_pool.shutdown(wait=False, cancel_futures=True)
                    saw_detail = False
                    fail_until = time.monotonic() + 20.0
                    for mid, detail in d_results.items():
                        if isinstance(detail, dict):
                            if self._record_match_detail_parties(detail, persist=False) is not None:
                                saw_detail = True
                        else:
                            with self._lock:
                                self._match_detail_retry_after[mid] = fail_until
                                while len(self._match_detail_retry_after) > 200:
                                    oldest = next(iter(self._match_detail_retry_after))
                                    self._match_detail_retry_after.pop(oldest, None)
                    if saw_detail:
                        with self._lock:
                            self._save_premade_disk_cache_locked()
                            self._save_name_disk_cache_locked()
            return bucket_snapshot

    def _assign_party_groups(
        self,
        players: list[dict[str, Any]],
        all_presences: dict[str, dict[str, Any]],
        self_puuid: str = "",
        enriched: dict[str, dict[str, Any]] | None = None,
        own_party_puuids: set[str] | None = None,
        same_team_id: str = "",
        match_party_cache: dict[str, dict[str, Any]] | None = None,
        known_premades: dict[tuple[str, str], dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Detect parties across own GLZ party, chat presences, match-details partyId, history, and known premades."""
        unique_puuids: list[str] = []
        team_by_pid: dict[str, str] = {}
        for pl in players:
            pid = str(pl.get("Subject") or "")
            if pid and pid not in team_by_pid:
                unique_puuids.append(pid)
                team_by_pid[pid] = str(pl.get("TeamID") or same_team_id or "")

        if not unique_puuids:
            return {}

        if match_party_cache is None or known_premades is None:
            with self._lock:
                party_cache = dict(self._match_party_cache) if match_party_cache is None else match_party_cache
                premades_map = dict(self._known_premades) if known_premades is None else known_premades
        else:
            party_cache = match_party_cache
            premades_map = known_premades

        parent = {p: p for p in unique_puuids}
        comp_size = {p: 1 for p in unique_puuids}
        has_likely = {p: False for p in unique_puuids}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str, likely: bool = False) -> None:
            ra, rb = find(a), find(b)
            if ra == rb:
                return
            if comp_size[ra] < comp_size[rb]:
                ra, rb = rb, ra
            parent[rb] = ra
            comp_size[ra] += comp_size[rb]
            has_likely[ra] = has_likely[ra] or has_likely[rb] or likely

        # Signal A: Exact own-party PUUIDs from GLZ Party API
        own_in_match = [p for p in unique_puuids if p in (own_party_puuids or set())]
        own_set = set(own_in_match)
        if len(own_in_match) >= 2:
            head = own_in_match[0]
            for m in own_in_match[1:]:
                union(head, m, likely=False)

        # Signal B: Exact chat presence party_id matching
        by_pres_party: dict[str, list[str]] = {}
        for pid in unique_puuids:
            pres = all_presences.get(pid) or {}
            party_id = _clean_party_id(pres.get("party_id"))
            if party_id:
                by_pres_party.setdefault(party_id, []).append(pid)
        for _, members in by_pres_party.items():
            if len(members) >= 2:
                head = members[0]
                for m in members[1:]:
                    union(head, m, likely=False)

        # Signal C & D: Same-team match-details partyId verification, recent match overlap, and known premades
        if enriched or party_cache or premades_map:
            enr = enriched or {}
            now_sec = time.time()
            now_ms = int(now_sec * 1000)
            n_u = len(unique_puuids)
            for i in range(n_u):
                a = unique_puuids[i]
                tid_a = team_by_pid.get(a, "")
                if not tid_a or a in own_set:
                    continue
                rec_a = (enr.get(a) or {}).get("recent_matches") or []
                map_a: dict[str, str] = {}
                pos_a: dict[str, int] = {}
                for idx, r in enumerate(rec_a):
                    if not isinstance(r, dict):
                        continue
                    mid = str(r.get("match_id") or "")
                    if mid and mid not in map_a:
                        map_a[mid] = str(r.get("result") or "")
                        pos_a[mid] = idx
                pres_party_a = _clean_party_id((all_presences.get(a) or {}).get("party_id"))

                for j in range(i + 1, n_u):
                    b = unique_puuids[j]
                    if b in own_set or team_by_pid.get(b, "") != tid_a:
                        continue
                    if find(a) == find(b):
                        continue
                    pres_party_b = _clean_party_id((all_presences.get(b) or {}).get("party_id"))
                    if pres_party_a and pres_party_b and pres_party_a != pres_party_b:
                        continue
                    rec_b = (enr.get(b) or {}).get("recent_matches") or []
                    map_b: dict[str, str] = {}
                    pos_b: dict[str, int] = {}
                    for idx, r in enumerate(rec_b):
                        if not isinstance(r, dict):
                            continue
                        mid = str(r.get("match_id") or "")
                        if mid and mid not in map_b:
                            map_b[mid] = str(r.get("result") or "")
                            pos_b[mid] = idx

                    verified_mids_for_pair: set[str] = set()
                    verified_same = 0
                    verified_same_recent = False
                    latest_match_verified_diff = False
                    for mid in set(map_a) | set(map_b):
                        summary = party_cache.get(mid)
                        if not summary:
                            continue
                        p_map = summary.get("players") or {}
                        pa = p_map.get(a)
                        pb = p_map.get(b)
                        if not (pa and pb):
                            continue
                        verified_mids_for_pair.add(mid)
                        pid_a = _clean_party_id(pa.get("party_id"))
                        pid_b = _clean_party_id(pb.get("party_id"))
                        tm_a = str(pa.get("team_id") or "")
                        tm_b = str(pb.get("team_id") or "")
                        if pid_a and pid_b and pid_a == pid_b and (not tm_a or not tm_b or tm_a == tm_b):
                            verified_same += 1
                            gs_ms = int(summary.get("game_start_ms", 0) or 0)
                            ia = pos_a.get(mid)
                            ib = pos_b.get(mid)
                            if (
                                (ia is not None and ia < 3)
                                or (ib is not None and ib < 3)
                                or gs_ms == 0
                                or (now_ms - gs_ms) <= 12 * 3600 * 1000
                            ):
                                verified_same_recent = True
                        elif (pid_a and pid_b and pid_a != pid_b) or (tm_a and tm_b and tm_a != tm_b):
                            if pos_a.get(mid) == 0 or pos_b.get(mid) == 0:
                                latest_match_verified_diff = True

                    edge_likely: bool | None = None
                    if verified_same >= 2 or (verified_same == 1 and verified_same_recent):
                        edge_likely = False
                    elif verified_same == 1:
                        edge_likely = True
                    else:
                        unverified_shared = [
                            mid
                            for mid in map_a
                            if mid in map_b
                            and mid not in verified_mids_for_pair
                            and _results_compatible(map_a[mid], map_b[mid])
                        ]
                        if len(unverified_shared) >= 2:
                            edge_likely = False
                        elif (
                            len(unverified_shared) == 1
                            and rec_a
                            and rec_b
                            and rec_a[0].get("match_id")
                            and rec_a[0]["match_id"] == rec_b[0].get("match_id")
                            and rec_a[0]["match_id"] in unverified_shared
                        ):
                            edge_likely = True
                        elif not latest_match_verified_diff and premades_map:
                            kp = premades_map.get((a, b) if a < b else (b, a))
                            if kp and (now_sec - float(kp.get("ts", 0.0) or 0.0)) <= 14 * 86400.0:
                                edge_likely = True

                    if edge_likely is None:
                        continue
                    if comp_size[find(a)] + comp_size[find(b)] > 5:
                        continue
                    union(a, b, likely=edge_likely)

        # Group vertices into ordered components of size >= 2
        comps: dict[str, list[str]] = {}
        for pid in unique_puuids:
            r = find(pid)
            comps.setdefault(r, []).append(pid)

        multi_comps = [members for members in comps.values() if len(members) >= 2]
        if not multi_comps:
            return {}

        own_comp = next((c for c in multi_comps if self_puuid and self_puuid in c), None)
        other_comps = [c for c in multi_comps if c is not own_comp]

        group_map: dict[str, dict[str, Any]] = {}
        if own_comp:
            for pid in own_comp:
                group_map[pid] = {
                    "group": 1,
                    "is_own_party": True,
                    "size": len(own_comp),
                    "confidence": "confirmed",
                    "color_idx": 0,
                    "member_puuids": list(own_comp),
                }
            next_num = 2
        else:
            next_num = 1

        for idx, members in enumerate(other_comps):
            root = find(members[0])
            conf = "likely" if has_likely.get(root) else "confirmed"
            color_idx = 1 + (idx % 4)
            grp_num = next_num + idx
            for pid in members:
                group_map[pid] = {
                    "group": grp_num,
                    "is_own_party": False,
                    "size": len(members),
                    "confidence": conf,
                    "color_idx": color_idx,
                    "member_puuids": list(members),
                }
        return group_map

    def _build_player_row(
        self,
        raw_player: dict[str, Any],
        self_puuid: str,
        enriched: dict[str, dict[str, Any]],
        party_groups: dict[str, Any],
        char_id_key: str = "CharacterID",
        all_players_lookup: dict[str, dict[str, Any]] | None = None,
        in_lobby: bool = False,
        is_party_leader: bool = False,
        is_ready: bool = True,
        tier_hints: dict[str, int] | None = None,
        reveal_hidden_names: bool = False,
    ) -> dict[str, Any]:
        puuid = str(raw_player.get("Subject") or "")
        identity = raw_player.get("PlayerIdentity") or {}
        level = int(identity.get("AccountLevel", 0) or 0)
        info = enriched.get(puuid, {})

        def resolve_identity(pid: str, raw_rec: dict[str, Any]) -> tuple[str, str, bool, bool]:
            ident = raw_rec.get("PlayerIdentity") or {}
            is_incog = bool(ident.get("Incognito", False))
            p_info = enriched.get(pid, {})
            real_n = str(p_info.get("name") or "Jugador")
            real_t = str(p_info.get("tag") or "VAL")
            revealed = bool(is_incog and pid != self_puuid and reveal_hidden_names and real_n != "Jugador")
            if is_incog and pid != self_puuid and not revealed:
                return (
                    self.assets.get_agent(raw_rec.get(char_id_key))["name"],
                    "Oculto",
                    True,
                    False,
                )
            return real_n, real_t, is_incog, revealed

        name, tag, incognito, is_revealed = resolve_identity(puuid, raw_player)

        pg_raw = party_groups.get(puuid)
        if isinstance(pg_raw, dict):
            party_group = int(pg_raw.get("group", 0) or 0)
            is_own_party = bool(pg_raw.get("is_own_party", False))
            party_size = int(pg_raw.get("size", 1) or 1)
            party_confidence = str(pg_raw.get("confidence", "confirmed"))
            party_color_idx = int(pg_raw.get("color_idx", 0) or 0)
            member_puuids = [str(m) for m in (pg_raw.get("member_puuids") or []) if m and m != puuid]
        elif isinstance(pg_raw, int) and pg_raw > 0:
            party_group = pg_raw
            is_own_party = False
            party_size = 2
            party_confidence = "confirmed"
            party_color_idx = 1 + ((pg_raw - 1) % 4)
            member_puuids = []
        else:
            party_group = 0
            is_own_party = False
            party_size = 1
            party_confidence = ""
            party_color_idx = 0
            member_puuids = []

        party_members: list[str] = []
        for mpid in member_puuids:
            m_raw = (all_players_lookup or {}).get(mpid) or {}
            m_name, m_tag, _, _ = resolve_identity(mpid, m_raw)
            party_members.append(f"{m_name}#{m_tag}")

        curr_tier_id = int(info.get("current_tier", 0) or 0)
        if curr_tier_id in (1, 2):
            curr_tier_id = 0
        if curr_tier_id == 0:
            hint_ct = int((tier_hints or {}).get(puuid, 0) or raw_player.get("CompetitiveTier", 0) or 0)
            if hint_ct >= 3:
                curr_tier_id = hint_ct
        peak_tier_id = max(int(info.get("peak_tier", 0) or 0), curr_tier_id)
        rank_loading = bool(
            info.get("mmr_ok") is False
            and curr_tier_id == 0
            and int(info.get("retry_count", 0) or 0) < 5
        )
        agent_info = self.assets.get_agent(raw_player.get(char_id_key))
        card_id = str(identity.get("PlayerCardID") or raw_player.get("PlayerCardID") or "").strip()
        player_card = f"https://media.valorant-api.com/playercards/{card_id}/displayicon.png" if card_id else ""

        with self._lock:
            incog_resolving = bool(incognito and not is_revealed and reveal_hidden_names and puuid in self._incog_inflight)

        return {
            "puuid": puuid,
            "name": name,
            "tag": tag,
            "riot_id": f"{name}#{tag}",
            "is_self": puuid == self_puuid,
            "incognito": incognito,
            "incognito_revealed": is_revealed,
            "incognito_resolving": incog_resolving,
            "level": level,
            "party_group": party_group,
            "is_own_party": is_own_party,
            "party_size": party_size,
            "party_confidence": party_confidence,
            "party_color_idx": party_color_idx,
            "party_members": party_members,
            "in_lobby": in_lobby,
            "is_party_leader": is_party_leader,
            "is_ready": is_ready,
            "player_card": player_card,
            "character_selection_state": str(raw_player.get("CharacterSelectionState") or "").lower(),
            "agent": agent_info,
            "current_tier": self.assets.get_tier(curr_tier_id),
            "rr": int(info.get("rr", 0) or 0),
            "peak_tier": self.assets.get_tier(peak_tier_id),
            "rank_loading": rank_loading,
            "act_wins": int(info.get("act_wins", 0) or 0),
            "act_losses": int(info.get("act_losses", 0) or 0),
            "act_games": int(info.get("act_games", 0) or 0),
            "act_winrate": int(info.get("act_winrate", 0) or 0),
            "kd": None,
            "hs_pct": None,
            "form": info.get("form") or [],
        }

    def _avg_tier(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        ranked = [r["current_tier"]["tier"] for r in rows if r["current_tier"]["tier"] >= 3]
        if not ranked:
            return self.assets.get_tier(0)
        return self.assets.get_tier(round(sum(ranked) / len(ranked)))

    def _build_practice_payload(
        self,
        self_puuid: str,
        region: str,
        shard: str,
        auth: dict[str, str],
        own_pres: dict[str, Any],
        all_presences: dict[str, dict[str, Any]],
        reveal_hidden_names: bool = False,
        henrik_api_key: str = "",
    ) -> dict[str, Any]:
        pres_pf = str(own_pres.get("provisioning_flow") or "")
        pres_map = str(own_pres.get("match_map") or "/Game/Maps/Poveglia/Range")
        mode_meta = get_live_mode_meta(
            own_pres.get("queue_id"),
            provisioning_flow=pres_pf,
            map_id=pres_map,
        )
        raw_self = {
            "Subject": self_puuid,
            "PlayerIdentity": {
                "Subject": self_puuid,
                "AccountLevel": int(own_pres.get("account_level", 0) or 0),
                "PlayerCardID": str(own_pres.get("player_card_id") or ""),
                "Incognito": False,
            },
        }
        enriched = self._enrich_players(
            f"practice:{self_puuid}",
            [self_puuid],
            shard,
            auth,
            reveal_hidden_names=reveal_hidden_names,
            henrik_api_key=henrik_api_key,
            self_puuid=self_puuid,
            fetch_history_for_parties=False,
        )
        self._apply_presence_name_fallbacks(enriched, [self_puuid], all_presences)
        row = self._build_player_row(
            raw_self,
            self_puuid,
            enriched,
            {},
            all_players_lookup={self_puuid: raw_self},
            tier_hints=self._merge_tier_hints(all_presences),
            reveal_hidden_names=reveal_hidden_names,
        )
        return {
            "source": "riot_local",
            "state": "INGAME",
            "demo_scenario": "",
            "match_id": f"practice:{mode_meta['mode_id']}:{self_puuid}",
            "queue_id": mode_meta["mode_id"],
            "is_custom": False,
            "queue_label": mode_meta["display_label"],
            "mode_meta": mode_meta,
            "server_label": f"Riot {region.upper()}",
            "map": self.assets.get_map(pres_map),
            "score": {"ally": 0, "enemy": 0, "rounds": []},
            "ally_side": "",
            "enemy_side": "",
            "ally_avg_tier": row["current_tier"],
            "enemy_avg_tier": self.assets.get_tier(0),
            "lobby_avg_tier": row["current_tier"],
            "ally_team": [row],
            "enemy_team": [],
            "lobby_players": [row],
            "self_tier": row["current_tier"]["tier"],
            "status_message": "Sesión de práctica detectada vía Riot Client local.",
        }

    def _build_lobby_payload(
        self,
        own_party: dict[str, Any] | None,
        self_puuid: str,
        region: str,
        shard: str,
        auth: dict[str, str],
        own_pres: dict[str, Any],
        all_presences: dict[str, dict[str, Any]],
        reveal_hidden_names: bool = False,
        henrik_api_key: str = "",
    ) -> dict[str, Any]:
        party_id = str((own_party or {}).get("ID") or own_pres.get("party_id") or "")
        party_state = str((own_party or {}).get("State") or own_pres.get("party_state") or "DEFAULT").upper()
        accessibility = str((own_party or {}).get("Accessibility") or own_pres.get("party_accessibility") or "OPEN").upper()
        mm_data = (own_party or {}).get("MatchmakingData") or {}
        custom_data = (own_party or {}).get("CustomGameData") if isinstance((own_party or {}).get("CustomGameData"), dict) else {}
        custom_settings = custom_data.get("Settings") if isinstance(custom_data.get("Settings"), dict) else {}
        custom_membership = custom_data.get("Membership") if isinstance(custom_data.get("Membership"), dict) else {}

        pres_pf = str(own_pres.get("provisioning_flow") or "")
        is_custom_lobby = (
            party_state in ("CUSTOM_GAME_SETUP", "CUSTOM_GAME_STARTING")
            or bool(custom_settings.get("Mode") or custom_settings.get("Map"))
            or pres_pf.lower() == "customgame"
        )
        if is_custom_lobby:
            raw_mode_path = str(custom_settings.get("Mode") or "")
            raw_map_id = str(custom_settings.get("Map") or own_pres.get("match_map") or "")
            mode_meta = get_live_mode_meta(
                "",
                raw_mode_path,
                provisioning_flow="CustomGame",
                map_id=raw_map_id,
                is_custom=True,
            )
            server_pod = str(custom_settings.get("GamePod") or "")
            server_label = format_pod_location(server_pod) if server_pod else f"Riot {region.upper()}"
            map_ref = raw_map_id or "Ascent"
        else:
            raw_queue = str(mm_data.get("QueueID") or own_pres.get("queue_id") or "competitive").lower()
            raw_map_id = str(own_pres.get("match_map") or "")
            mode_meta = get_live_mode_meta(raw_queue or "competitive", provisioning_flow=pres_pf, map_id=raw_map_id)
            server_label = f"Riot {region.upper()}"
            map_ref = raw_map_id or "Ascent"
        queue_id = mode_meta["mode_id"]

        raw_members = list((own_party or {}).get("Members") or [])
        existing_subjects = {str(m.get("Subject") or "") for m in raw_members if isinstance(m, dict) and m.get("Subject")}
        if is_custom_lobby and custom_membership:
            for slot_key in (
                "teamOne", "teamTwo", "teamSpectate", "teamOneCoaches", "teamTwoCoaches",
                "TeamOne", "TeamTwo", "TeamSpectate", "TeamOneCoaches", "TeamTwoCoaches",
            ):
                slot_list = custom_membership.get(slot_key)
                if not isinstance(slot_list, list):
                    continue
                for entry in slot_list:
                    subj = str(entry.get("Subject") or "") if isinstance(entry, dict) else ""
                    if subj and subj not in existing_subjects:
                        existing_subjects.add(subj)
                        pres = all_presences.get(subj) or {}
                        raw_members.append({
                            "Subject": subj,
                            "IsOwner": bool(pres.get("is_party_owner", False)),
                            "IsReady": True,
                            "PlayerIdentity": {
                                "Subject": subj,
                                "AccountLevel": int(pres.get("account_level", 0) or 0),
                                "PlayerCardID": str(pres.get("player_card_id") or ""),
                                "Incognito": False,
                            },
                        })
        if not raw_members:
            # Synthesize lobby members from local Riot chat presences sharing our party_id
            seen: set[str] = set()
            if party_id:
                for pid, pres in all_presences.items():
                    if str(pres.get("party_id") or "") == party_id and pid not in seen:
                        seen.add(pid)
                        raw_members.append({
                            "Subject": pid,
                            "IsOwner": bool(pres.get("is_party_owner", False)),
                            "IsReady": True,
                            "PlayerIdentity": {
                                "Subject": pid,
                                "AccountLevel": int(pres.get("account_level", 0) or 0),
                                "PlayerCardID": str(pres.get("player_card_id") or ""),
                                "Incognito": False,
                            },
                        })
            if self_puuid not in seen:
                raw_members.insert(0, {
                    "Subject": self_puuid,
                    "IsOwner": bool(own_pres.get("is_party_owner", True)),
                    "IsReady": True,
                    "PlayerIdentity": {
                        "Subject": self_puuid,
                        "AccountLevel": int(own_pres.get("account_level", 0) or 0),
                        "PlayerCardID": str(own_pres.get("player_card_id") or ""),
                        "Incognito": False,
                    },
                })

        puuids = [str(m.get("Subject") or "") for m in raw_members if m.get("Subject")]
        enriched = self._enrich_players(
            f"party:{party_id or self_puuid}",
            puuids,
            shard,
            auth,
            incognito_puuids=self._extract_incognito_puuids(raw_members, self_puuid),
            reveal_hidden_names=reveal_hidden_names,
            henrik_api_key=henrik_api_key,
            self_puuid=self_puuid,
            fetch_history_for_parties=False,
        )

        # Fallback tier or name hints directly from presence / party member record (without mutating cache)
        for m in raw_members:
            pid = str(m.get("Subject") or "")
            if not pid:
                continue
            ent = dict(enriched.get(pid) or extract_peak_tier(None))
            pres = all_presences.get(pid) or {}
            if (not ent.get("name") or ent.get("name") == "Jugador") and pres.get("game_name"):
                ent["name"] = pres["game_name"]
                ent["tag"] = pres.get("game_tag") or "VAL"
            if int(ent.get("current_tier", 0) or 0) == 0:
                hint = int(m.get("CompetitiveTier", 0) or pres.get("competitive_tier", 0) or 0)
                if hint >= 3:
                    ent["current_tier"] = hint
                    ent["peak_tier"] = max(int(ent.get("peak_tier", 0) or 0), hint)
            enriched[pid] = ent

        party_size = len(raw_members)
        party_groups: dict[str, dict[str, Any]] = {}
        if party_size >= 2:
            for pid in puuids:
                party_groups[pid] = {
                    "group": 1,
                    "is_own_party": True,
                    "size": party_size,
                    "confidence": "confirmed",
                    "color_idx": 0,
                    "member_puuids": list(puuids),
                }

        players_lookup = {str(m.get("Subject") or ""): m for m in raw_members if m.get("Subject")}
        lobby_players: list[dict[str, Any]] = []
        self_tier = 0
        for m in raw_members:
            pid = str(m.get("Subject") or "")
            is_leader = bool(m.get("IsOwner") or m.get("IsModerator") or (all_presences.get(pid) or {}).get("is_party_owner"))
            is_ready = bool(m.get("IsReady", True))
            row = self._build_player_row(
                m,
                self_puuid,
                enriched,
                party_groups,
                all_players_lookup=players_lookup,
                in_lobby=True,
                is_party_leader=is_leader,
                is_ready=is_ready,
                reveal_hidden_names=reveal_hidden_names,
            )
            if row["is_self"]:
                self_tier = row["current_tier"]["tier"]
            lobby_players.append(row)

        lobby_players.sort(
            key=lambda r: (
                0 if r["is_self"] else 1,
                0 if r["is_party_leader"] else 1,
                -int(r["current_tier"]["tier"]),
                -int(r["rr"]),
            )
        )
        lobby_avg = self._avg_tier(lobby_players)

        return {
            "source": "riot_local",
            "state": "MENUS",
            "lobby_state": party_state,
            "party_accessibility": accessibility,
            "party_size": party_size,
            "demo_scenario": "menus",
            "match_id": "",
            "queue_id": queue_id,
            "is_custom": bool(mode_meta.get("is_custom", False)),
            "queue_label": mode_meta["display_label"],
            "mode_meta": mode_meta,
            "server_label": server_label,
            "map": self.assets.get_map(map_ref),
            "score": {"ally": 0, "enemy": 0, "rounds": []},
            "ally_side": "",
            "enemy_side": "",
            "ally_avg_tier": lobby_avg,
            "enemy_avg_tier": self.assets.get_tier(0),
            "lobby_avg_tier": lobby_avg,
            "ally_team": lobby_players,
            "enemy_team": [],
            "lobby_players": lobby_players,
            "self_tier": self_tier,
            "status_message": "Lobby conectado vía Riot Client local (solo lectura).",
        }

    def _apply_presence_name_fallbacks(
        self,
        enriched: dict[str, dict[str, Any]],
        puuids: list[str],
        all_presences: dict[str, dict[str, Any]],
    ) -> None:
        """Populate unresolved player names from local chat presences / global name cache without mutating match cache."""
        for pid in puuids:
            if not pid:
                continue
            ent = dict(enriched.get(pid) or extract_peak_tier(None))
            if not ent.get("name") or str(ent.get("name")) == "Jugador":
                pres = all_presences.get(pid) or {}
                if pres.get("game_name"):
                    ent["name"] = str(pres["game_name"]).strip()
                    ent["tag"] = str(pres.get("game_tag") or "VAL").strip() or "VAL"
                else:
                    with self._lock:
                        cached_name = self._name_cache.get(pid)
                    if cached_name is not None and cached_name[0] and cached_name[0] != "Jugador":
                        ent["name"] = cached_name[0]
                        ent["tag"] = cached_name[1] or "VAL"
            enriched[pid] = ent

    def _merge_tier_hints(
        self,
        all_presences: dict[str, dict[str, Any]],
        party_tier_hints: dict[str, int] | None = None,
    ) -> dict[str, int]:
        tier_hints: dict[str, int] = dict(party_tier_hints or {})
        for pid, pres in all_presences.items():
            ct = int(pres.get("competitive_tier", 0) or 0)
            if ct >= 3 and pid not in tier_hints:
                tier_hints[pid] = ct
        return tier_hints

    def _build_core_game_payload(
        self,
        match: dict[str, Any],
        self_puuid: str,
        shard: str,
        auth: dict[str, str],
        own_pres: dict[str, Any],
        all_presences: dict[str, dict[str, Any]],
        own_party_puuids: set[str] | None = None,
        party_tier_hints: dict[str, int] | None = None,
        reveal_hidden_names: bool = False,
        henrik_api_key: str = "",
    ) -> dict[str, Any]:
        match_id = str(match.get("MatchID") or "")
        players = match.get("Players") or []
        puuids = [str(p.get("Subject") or "") for p in players if p.get("Subject")]

        self_team_id = ""
        for p in players:
            if p.get("Subject") == self_puuid:
                self_team_id = str(p.get("TeamID") or "")
                break

        active_teams = {
            str(p.get("TeamID") or "")
            for p in players
            if p.get("TeamID")
            and not bool(p.get("IsCoach", False))
            and str(p.get("TeamID") or "").lower() not in _NON_PLAYING_TEAM_IDS
        }
        if not self_team_id or self_team_id.lower() in _NON_PLAYING_TEAM_IDS:
            self_team_id = "Blue" if "Blue" in active_teams else (next(iter(active_teams), "Blue"))

        mm_data = match.get("MatchmakingData") if isinstance(match.get("MatchmakingData"), dict) else None
        mm_queue = str((mm_data or {}).get("QueueID") or "").strip().lower()
        pres_queue = str(own_pres.get("queue_id") or "").strip().lower()
        provisioning_flow = str(match.get("ProvisioningFlow") or own_pres.get("provisioning_flow") or "").strip()
        raw_mode_path = str(match.get("ModeID") or "").strip()
        raw_map_id = str(match.get("MapID") or own_pres.get("match_map") or "").strip()
        is_custom = (
            provisioning_flow.lower() == "customgame"
            or mm_queue == "custom"
            or (not mm_queue and mm_data is None and bool(raw_mode_path))
            or (not mm_queue and str(own_pres.get("party_state") or "").upper() in ("CUSTOM_GAME_SETUP", "CUSTOM_GAME_STARTING"))
        )
        raw_queue = "" if is_custom else (mm_queue or pres_queue)
        is_ffa_override = len(players) > 10 and len(active_teams) > 2
        mode_meta = get_live_mode_meta(
            raw_queue,
            raw_mode_path,
            is_ffa_override=is_ffa_override,
            provisioning_flow=provisioning_flow,
            map_id=raw_map_id,
            is_custom=is_custom,
        )
        queue_id = mode_meta["mode_id"]

        team_by_puuid = (
            {
                str(p.get("Subject") or ""): str(p.get("TeamID") or "")
                for p in players
                if p.get("Subject")
                and not bool(p.get("IsCoach", False))
                and str(p.get("TeamID") or "").lower() not in _NON_PLAYING_TEAM_IDS
            }
            if mode_meta["layout"] != "ffa"
            else None
        )
        enriched = self._enrich_players(
            match_id,
            puuids,
            shard,
            auth,
            incognito_puuids=self._extract_incognito_puuids(players, self_puuid),
            reveal_hidden_names=reveal_hidden_names,
            henrik_api_key=henrik_api_key,
            self_puuid=self_puuid,
            fetch_history_for_parties=(mode_meta["layout"] != "ffa"),
            team_by_puuid=team_by_puuid,
            own_party_puuids=own_party_puuids,
        )
        self._apply_presence_name_fallbacks(enriched, puuids, all_presences)
        tier_hints = self._merge_tier_hints(all_presences, party_tier_hints)

        # Order players ally-first before assigning party numbers so ally party numbers appear first
        ordered_for_party = (
            [p for p in players if p.get("TeamID") == self_team_id]
            + [p for p in players if p.get("TeamID") != self_team_id]
        )
        party_groups = self._assign_party_groups(
            ordered_for_party,
            all_presences,
            self_puuid=self_puuid,
            enriched=enriched,
            own_party_puuids=own_party_puuids,
        )
        players_lookup = {str(p.get("Subject") or ""): p for p in players if p.get("Subject")}

        ally_team: list[dict[str, Any]] = []
        enemy_team: list[dict[str, Any]] = []
        lobby_players: list[dict[str, Any]] = []
        self_tier = 0

        if mode_meta["layout"] == "ffa":
            for p in players:
                if bool(p.get("IsCoach", False)) or str(p.get("TeamID") or "").lower() in _NON_PLAYING_TEAM_IDS:
                    continue
                row = self._build_player_row(
                    p,
                    self_puuid,
                    enriched,
                    party_groups,
                    all_players_lookup=players_lookup,
                    tier_hints=tier_hints,
                    reveal_hidden_names=reveal_hidden_names,
                )
                if row["is_self"]:
                    self_tier = row["current_tier"]["tier"]
                lobby_players.append(row)
            lobby_players.sort(
                key=lambda r: (1 if r["is_self"] else 0, r["current_tier"]["tier"], r["rr"]),
                reverse=True,
            )
            ally_team = lobby_players
            lobby_avg = self._avg_tier(lobby_players)
            ally_score = enemy_score = 0
            rounds: list[dict[str, Any]] = []
            ally_side = ""
            enemy_side = ""
            avg_a = lobby_avg
            avg_e = self.assets.get_tier(0)
        else:
            for p in players:
                p_tid = str(p.get("TeamID") or "")
                if (bool(p.get("IsCoach", False)) or p_tid.lower() in _NON_PLAYING_TEAM_IDS) and active_teams:
                    continue
                row = self._build_player_row(
                    p,
                    self_puuid,
                    enriched,
                    party_groups,
                    all_players_lookup=players_lookup,
                    tier_hints=tier_hints,
                    reveal_hidden_names=reveal_hidden_names,
                )
                if row["is_self"]:
                    self_tier = row["current_tier"]["tier"]
                if p_tid == self_team_id:
                    ally_team.append(row)
                else:
                    enemy_team.append(row)

            def party_sort_key(r: dict[str, Any]) -> tuple[int, int, int, int]:
                pg = int(r.get("party_group") or 0)
                if r.get("is_own_party"):
                    return (0, 0, 0 if r.get("is_self") else 1, -int(r["current_tier"]["tier"]))
                if pg > 0:
                    return (1, pg, 0, -int(r["current_tier"]["tier"]))
                return (2, 99, 0 if r.get("is_self") else 1, -int(r["current_tier"]["tier"]))

            ally_team.sort(key=party_sort_key)
            enemy_team.sort(key=party_sort_key)

            ally_score = int(own_pres.get("ally_score", 0) or 0)
            enemy_score = int(own_pres.get("enemy_score", 0) or 0)
            avg_a = self._avg_tier(ally_team)
            avg_e = self._avg_tier(enemy_team)
            lobby_avg = self.assets.get_tier(0)

            if mode_meta["mode_id"] in ("skirmish", "custom") and ally_team:
                n_a = len(ally_team)
                n_e = len(enemy_team)
                if n_e > 0:
                    fmt = f"{n_a}v{n_e}"
                    mode_meta["team_format"] = fmt
                    win_t = int(mode_meta.get("win_target", 0) or 0)
                    if win_t > 0:
                        mode_meta["objective_label"] = f"{fmt} · Primero a {win_t} rondas"
                elif is_custom:
                    mode_meta["team_format"] = "Solo"
                    mode_meta["objective_label"] = "Partida personalizada en solitario"

            if mode_meta["has_rounds"]:
                rounds = self._round_tracker.update(match_id, ally_score, enemy_score)
                if mode_meta["has_sides"]:
                    total_rounds = ally_score + enemy_score
                    halftime = int(mode_meta.get("halftime_round", 12) or 12)
                    first_half = (total_rounds < halftime) if halftime > 0 else True
                    ally_starts_attack = self_team_id == "Red"
                    ally_attacking = ally_starts_attack if first_half else not ally_starts_attack
                    ally_side = "Attack" if ally_attacking else "Defense"
                    enemy_side = "Defense" if ally_attacking else "Attack"
                else:
                    ally_side = ""
                    enemy_side = ""
            else:
                rounds = []
                ally_side = ""
                enemy_side = ""

        return {
            "source": "riot_local",
            "state": "INGAME",
            "demo_scenario": "",
            "match_id": match_id,
            "queue_id": queue_id,
            "is_custom": bool(mode_meta.get("is_custom", False)),
            "queue_label": mode_meta["display_label"],
            "mode_meta": mode_meta,
            "server_label": format_pod_location(match.get("GamePodID")),
            "map": self.assets.get_map(raw_map_id),
            "score": {
                "ally": ally_score,
                "enemy": enemy_score,
                "rounds": rounds,
            },
            "ally_side": ally_side,
            "enemy_side": enemy_side,
            "ally_avg_tier": avg_a,
            "enemy_avg_tier": avg_e,
            "lobby_avg_tier": lobby_avg,
            "ally_team": ally_team,
            "enemy_team": enemy_team,
            "lobby_players": lobby_players,
            "self_tier": self_tier,
            "status_message": "Sincronización en vivo (solo lectura vía Riot Client local).",
        }

    def _build_pregame_payload(
        self,
        match: dict[str, Any],
        self_puuid: str,
        shard: str,
        auth: dict[str, str],
        own_pres: dict[str, Any],
        all_presences: dict[str, dict[str, Any]],
        own_party_puuids: set[str] | None = None,
        party_tier_hints: dict[str, int] | None = None,
        reveal_hidden_names: bool = False,
        henrik_api_key: str = "",
    ) -> dict[str, Any]:
        match_id = str(match.get("ID") or "")
        ally_block = match.get("AllyTeam") or {}
        players = ally_block.get("Players") or []
        team_id = str(ally_block.get("TeamID") or "Blue")
        puuids = [str(p.get("Subject") or "") for p in players if p.get("Subject")]
        enriched = self._enrich_players(
            match_id,
            puuids,
            shard,
            auth,
            incognito_puuids=self._extract_incognito_puuids(players, self_puuid),
            reveal_hidden_names=reveal_hidden_names,
            henrik_api_key=henrik_api_key,
            self_puuid=self_puuid,
            team_by_puuid={p: team_id for p in puuids},
            own_party_puuids=own_party_puuids,
        )
        self._apply_presence_name_fallbacks(enriched, puuids, all_presences)
        tier_hints = self._merge_tier_hints(all_presences, party_tier_hints)
        party_groups = self._assign_party_groups(
            players,
            all_presences,
            self_puuid=self_puuid,
            enriched=enriched,
            own_party_puuids=own_party_puuids,
            same_team_id=team_id,
        )
        players_lookup = {str(p.get("Subject") or ""): p for p in players if p.get("Subject")}

        ally_team: list[dict[str, Any]] = []
        self_tier = 0
        for p in players:
            row = self._build_player_row(
                p,
                self_puuid,
                enriched,
                party_groups,
                all_players_lookup=players_lookup,
                tier_hints=tier_hints,
                reveal_hidden_names=reveal_hidden_names,
            )
            if row["is_self"]:
                self_tier = row["current_tier"]["tier"]
            ally_team.append(row)

        ally_team.sort(
            key=lambda r: (
                0 if r.get("is_own_party") else (1 if r.get("party_group") else 2),
                int(r.get("party_group") or 99),
                0 if r.get("is_self") else 1,
                -int(r["current_tier"]["tier"]),
            )
        )

        pg_queue = str(match.get("QueueID") or "").strip().lower()
        pres_queue = str(own_pres.get("queue_id") or "").strip().lower()
        provisioning_flow = str(match.get("ProvisioningFlow") or own_pres.get("provisioning_flow") or "").strip()
        raw_mode_path = str(match.get("Mode") or "").strip()
        raw_map_id = str(match.get("MapID") or own_pres.get("match_map") or "").strip()
        is_custom = (
            provisioning_flow.lower() == "customgame"
            or pg_queue == "custom"
            or (not pg_queue and str(own_pres.get("party_state") or "").upper() in ("CUSTOM_GAME_SETUP", "CUSTOM_GAME_STARTING"))
        )
        raw_queue = "" if is_custom else (pg_queue or pres_queue)
        mode_meta = get_live_mode_meta(
            raw_queue,
            raw_mode_path,
            provisioning_flow=provisioning_flow,
            map_id=raw_map_id,
            is_custom=is_custom,
        )
        queue_id = mode_meta["mode_id"]
        return {
            "source": "riot_local",
            "state": "PREGAME",
            "demo_scenario": "",
            "match_id": match_id,
            "queue_id": queue_id,
            "is_custom": bool(mode_meta.get("is_custom", False)),
            "queue_label": mode_meta["display_label"],
            "mode_meta": mode_meta,
            "server_label": format_pod_location(match.get("GamePodID")),
            "map": self.assets.get_map(raw_map_id),
            "score": {"ally": 0, "enemy": 0, "rounds": []},
            "ally_side": ("Attack" if team_id == "Red" else "Defense") if mode_meta["has_sides"] else "",
            "enemy_side": ("Defense" if team_id == "Red" else "Attack") if mode_meta["has_sides"] else "",
            "ally_avg_tier": self._avg_tier(ally_team),
            "enemy_avg_tier": self.assets.get_tier(0),
            "lobby_avg_tier": self.assets.get_tier(0),
            "ally_team": ally_team,
            "enemy_team": [],
            "lobby_players": [],
            "self_tier": self_tier,
            "status_message": "Selección de agente en curso. Los enemigos aparecerán cuando inicie la carga de la partida.",
        }

    def _get_cached_match_detail(
        self,
        match_id: str,
        shard: str,
        headers: dict[str, str],
        auth: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        safe_mid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(match_id or ""))
        if not safe_mid:
            return None
        cache_file = self._match_disk_cache_dir / f"{safe_mid}.json"
        if cache_file.exists():
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        try:
            url = f"https://pd.{shard}.a.pvp.net/match-details/v1/matches/{match_id}"
            if auth is not None:
                status, data = self._pd_request_with_retry("GET", url, auth, timeout=6.0, retries=1)
                if status == 200 and isinstance(data, dict):
                    cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    return data
                return None
            res = self._remote_session.get(url, headers=headers, timeout=7)
            if res.status_code == 200:
                data = res.json()
                cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                return data
        except Exception:
            pass
        return None

    def get_own_profile(
        self,
        settings: dict[str, Any],
        mode: str = "all",
        act: str = "latest",
    ) -> dict[str, Any] | None:
        """Fetch local logged-in player's personal rank, KPIs, top agents, maps, and recent matches."""
        lockfile = self.read_lockfile()
        if not lockfile:
            return None
        self._active_lockfile = lockfile
        auth = self.get_local_auth(lockfile)
        if not auth:
            return None

        puuid = auth["puuid"]
        self._get_local_self_identity(lockfile, puuid)
        region, shard = self.detect_region_shard(lockfile, str(settings.get("region", "auto")))
        headers = self._riot_headers(auth)

        names = self._fetch_names(shard, auth, [puuid])
        gname, gtag = names.get(puuid, ("Jugador", "VAL"))
        mmr_summary = self._fetch_player_mmr_and_form(shard, auth, puuid, fetch_history_for_parties=False)
        if mmr_summary.get("mmr_ok"):
            self._remember_player_mmr(puuid, mmr_summary)

        norm_mode = normalize_mode(mode)
        # Fetch recent match history (only pass Riot queue param for Riot single-queue IDs;
        # custom / skirmish / compound modes are filtered locally from full recent history)
        history_ids: list[str] = []
        try:
            end_idx = 25 if norm_mode in ("custom", "skirmish") else 20
            hist_url = f"https://pd.{shard}.a.pvp.net/match-history/v1/history/{puuid}?startIndex=0&endIndex={end_idx}"
            if norm_mode in _RIOT_HISTORY_QUEUE_PARAMS:
                hist_url += f"&queue={norm_mode}"
            hist_st, hist_data = self._pd_request_with_retry("GET", hist_url, auth, timeout=6.0, retries=1)
            if hist_st == 200 and isinstance(hist_data, dict):
                history_ids = [
                    str(item.get("MatchID"))
                    for item in (hist_data.get("History") or [])
                    if item.get("MatchID")
                ]
        except Exception:
            history_ids = []

        # Map RR delta by matchId from competitiveupdates
        rr_by_match: dict[str, int] = {}
        rr_trend: list[dict[str, Any]] = []
        try:
            upd_st, upd_data = self._pd_request_with_retry(
                "GET",
                f"https://pd.{shard}.a.pvp.net/mmr/v1/players/{puuid}/competitiveupdates?startIndex=0&endIndex=20&queue=competitive",
                auth,
                timeout=6.0,
                retries=1,
            )
            if upd_st == 200 and isinstance(upd_data, dict):
                upd_matches = upd_data.get("Matches") or []
                for m in upd_matches:
                    mid = str(m.get("MatchID") or "")
                    delta = int(m.get("RankedRatingEarned", 0) or 0)
                    if mid:
                        rr_by_match[mid] = delta
                for idx, m in enumerate(reversed(upd_matches[:20]), start=1):
                    mid = str(m.get("MatchID") or "")
                    delta = int(m.get("RankedRatingEarned", 0) or 0)
                    tier_after = int(m.get("TierAfterUpdate", 0) or 0)
                    tier_obj = self.assets.get_tier(tier_after)
                    raw_map_id = m.get("MapID") or ""
                    map_info = self.assets.get_map(raw_map_id) if raw_map_id else None
                    map_name = map_info["name"] if map_info and map_info["name"] != "Desconocido" else ""
                    rr_trend.append({
                        "label": f"P{idx}",
                        "match_id": mid,
                        "map": map_name,
                        "map_splash": map_info.get("splash", "") if map_info else "",
                        "rr": int(m.get("RankedRatingAfterUpdate", 0) or 0),
                        "rr_before": int(m.get("RankedRatingBeforeUpdate", 0) or 0),
                        "delta": delta,
                        "bonus": int(m.get("RankedRatingPerformanceBonus", 0) or 0),
                        "tier": tier_after,
                        "tier_name": tier_obj.get("name", ""),
                        "tier_icon": tier_obj.get("small_icon") or tier_obj.get("large_icon") or "",
                        "season_id": str(m.get("SeasonID") or ""),
                        "started_at": _format_epoch_ms(m.get("MatchStartTime")),
                        "score": "",
                        "agent": "",
                        "result": "W" if delta > 0 else ("L" if delta < 0 else "D"),
                    })
        except Exception:
            pass

        match_details: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(self._get_cached_match_detail, mid, shard, headers, auth) for mid in history_ids[:20]]
            for fut in futs:
                try:
                    d = fut.result(timeout=8)
                    if d:
                        match_details.append(d)
                except Exception:
                    pass

        if match_details:
            for d in match_details:
                self._record_match_detail_parties(d, persist=False)
            with self._lock:
                self._save_premade_disk_cache_locked()
                self._save_name_disk_cache_locked()

        missing_name_puuids: list[str] = []
        seen_missing: set[str] = set()
        for d in match_details:
            for pl in (d.get("players") or []):
                subj = str(pl.get("subject") or "")
                if not subj or subj in seen_missing:
                    continue
                if not str(pl.get("gameName") or "").strip() or not str(pl.get("tagLine") or "").strip():
                    seen_missing.add(subj)
                    missing_name_puuids.append(subj)

        resolved_names: dict[str, tuple[str, str]] = {}
        if missing_name_puuids:
            for i in range(0, len(missing_name_puuids), 50):
                chunk = missing_name_puuids[i : i + 50]
                try:
                    resolved_names.update(self._fetch_names(shard, auth, chunk))
                except Exception:
                    pass

        return build_profile_from_riot_matches(
            puuid=puuid,
            name=gname,
            tag=gtag,
            region=region,
            mmr_summary=mmr_summary,
            rr_trend=rr_trend,
            rr_by_match=rr_by_match,
            match_details=match_details,
            assets=self.assets,
            source="riot_local",
            mode=mode,
            act=act,
            resolved_names=resolved_names,
        )


_MONTHS_ES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def _format_epoch_ms(ms: Any) -> str:
    try:
        val = int(ms)
        if val <= 0:
            return ""
        if val > 10_000_000_000:
            val = val / 1000.0
        dt = datetime.fromtimestamp(val)
        return f"{dt.day} {_MONTHS_ES[dt.month - 1]} · {dt.hour:02d}:{dt.minute:02d}"
    except Exception:
        return str(ms or "")


def _format_duration_seconds(val: Any) -> str:
    try:
        sec = int(float(val or 0))
        if sec <= 0:
            return ""
        if sec > 10000:
            sec = sec // 1000
        m, s = divmod(sec, 60)
        return f"{m}m {s:02d}s"
    except Exception:
        return ""


def build_profile_from_riot_matches(
    puuid: str,
    name: str,
    tag: str,
    region: str,
    mmr_summary: dict[str, Any],
    rr_trend: list[dict[str, Any]],
    rr_by_match: dict[str, int],
    match_details: list[dict[str, Any]],
    assets: AssetsService,
    source: str = "riot_local",
    mode: str = "all",
    act: str = "latest",
    resolved_names: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Aggregate Riot match-details JSON payloads into Asteria's normalized Profile schema."""
    norm_mode = normalize_mode(mode)
    curr_tier = assets.get_tier(mmr_summary.get("current_tier", 0))
    peak_tier = assets.get_tier(mmr_summary.get("peak_tier", 0))

    raw_seasonal = mmr_summary.get("seasonal_list") or []
    ordered_seasonal = sorted(
        enumerate(raw_seasonal),
        key=lambda item: (assets.get_season_order_index(item[1].get("id")), item[0]),
        reverse=True,
    )
    acts = [
        {
            "id": str(s["id"]),
            "short": "",
            "label": assets.get_season_label(s["id"]) or str(s["id"]),
            "wins": int(s.get("wins", 0) or 0),
            "losses": int(s.get("losses", 0) or 0),
            "games": int(s.get("games", 0) or 0),
            "winrate": s.get("winrate", 0),
            "end_tier": int(s.get("end_tier", 0) or 0),
            "end_rr": int(s.get("end_rr", 0) or 0),
        }
        for _, s in ordered_seasonal
    ]
    act_summary = compute_selected_act_summary(acts, act, curr_tier, assets)
    if not acts and int(mmr_summary.get("act_games", 0) or 0) > 0:
        act_summary["act_wins"] = int(mmr_summary.get("act_wins", 0) or 0)
        act_summary["act_losses"] = int(mmr_summary.get("act_losses", 0) or 0)
        act_summary["act_games"] = int(mmr_summary.get("act_games", 0) or 0)
        act_summary["act_winrate"] = float(mmr_summary.get("act_winrate", 0) or 0)

    selected_act = act_summary["act"]
    selected_act_label = act_summary["act_label"]

    match_meta_by_id: dict[str, dict[str, Any]] = {}
    for detail in match_details:
        mi = detail.get("matchInfo") or {}
        mid = str(mi.get("matchId") or "")
        if not mid:
            continue
        players = detail.get("players") or []
        me = next((p for p in players if p.get("subject") == puuid), None)
        score_str = ""
        agent_name = ""
        if me:
            agent_name = assets.get_agent(me.get("characterId"))["name"]
            teams = detail.get("teams") or []
            my_tid = me.get("teamId")
            if teams and my_tid is not None:
                ally_r = enemy_r = 0
                for tm in teams:
                    if tm.get("teamId") == my_tid:
                        ally_r = int(tm.get("roundsWon", 0) or 0)
                    else:
                        enemy_r = int(tm.get("roundsWon", 0) or 0)
                score_str = f"{ally_r} - {enemy_r}"
        map_info = assets.get_map(mi.get("mapId"))
        match_meta_by_id[mid] = {
            "map": map_info["name"],
            "map_splash": map_info.get("splash", ""),
            "score": score_str,
            "agent": agent_name,
        }

    filtered_rr = rr_trend
    if selected_act != "all":
        act_rr = [p for p in rr_trend if str(p.get("season_id") or "").lower() == selected_act.lower()]
        if act_rr:
            filtered_rr = act_rr
    enriched_rr: list[dict[str, Any]] = []
    for idx, p in enumerate(filtered_rr[-10:], start=1):
        tier_obj = assets.get_tier(int(p.get("tier", 0) or 0))
        meta = match_meta_by_id.get(str(p.get("match_id") or "")) or {}
        map_name = str(p.get("map") or "")
        if not map_name or map_name == "Desconocido":
            map_name = meta.get("map") or ""
        map_splash = p.get("map_splash") or meta.get("map_splash") or ""
        enriched_rr.append({
            **p,
            "label": f"P{idx}",
            "map": map_name,
            "map_splash": map_splash,
            "tier_name": p.get("tier_name") or tier_obj.get("name", ""),
            "tier_icon": p.get("tier_icon") or tier_obj.get("small_icon") or tier_obj.get("large_icon") or "",
            "score": p.get("score") or meta.get("score", ""),
            "agent": p.get("agent") or meta.get("agent", ""),
        })
    filtered_rr = enriched_rr

    matches_out: list[dict[str, Any]] = []
    agent_agg: dict[str, dict[str, Any]] = {}
    map_agg: dict[str, dict[str, Any]] = {}

    total_kills = total_deaths = total_assists = total_score = total_rounds = 0
    total_head = total_body = total_leg = total_dmg = 0
    total_wins = 0
    total_available_for_mode = 0
    account_level = 0
    card_id = ""

    for detail in match_details:
        mi = detail.get("matchInfo") or {}
        match_id = str(mi.get("matchId") or "")
        raw_q = str(mi.get("queueID") or "").strip().lower()
        raw_gm = str(mi.get("gameMode") or "").strip()
        raw_pf = str(mi.get("provisioningFlowID") or "").strip()
        raw_map = str(mi.get("mapId") or "").strip()
        mode_meta = get_live_mode_meta(
            raw_q,
            raw_gm,
            provisioning_flow=raw_pf,
            map_id=raw_map,
        )
        match_mode = mode_meta["mode_id"]
        is_custom_match = bool(mode_meta.get("is_custom", False))
        players = detail.get("players") or []
        me = next((p for p in players if p.get("subject") == puuid), None)
        if not me:
            continue

        account_level = max(account_level, int(me.get("accountLevel", 0) or 0))
        if not card_id and me.get("playerCard"):
            card_id = str(me["playerCard"])

        if norm_mode != "all":
            if norm_mode == "custom":
                if not (is_custom_match or match_mode == "custom"):
                    continue
            elif match_mode != norm_mode:
                continue

        total_available_for_mode += 1

        match_season_id = str(mi.get("seasonId") or "").strip()
        if selected_act != "all":
            if not match_season_id or match_season_id.lower() != selected_act.lower():
                continue

        stats = me.get("stats") or {}
        kills = int(stats.get("kills", 0) or 0)
        deaths = int(stats.get("deaths", 0) or 0)
        assists = int(stats.get("assists", 0) or 0)
        score = int(stats.get("score", 0) or 0)

        # Placement among players by score
        sorted_scores = sorted((int((p.get("stats") or {}).get("score", 0) or 0) for p in players), reverse=True)
        rank_pos = sorted_scores.index(score) + 1 if score in sorted_scores else 5
        placement = "MVP" if rank_pos == 1 else (f"{rank_pos}º" if rank_pos <= 3 else "")

        my_team_id = me.get("teamId")
        teams = detail.get("teams") or []
        is_dm = mode_meta["layout"] == "ffa"
        ally_rounds = enemy_rounds = 0
        won = False

        if is_dm or not teams:
            ally_rounds = kills
            enemy_rounds = max((int((p.get("stats") or {}).get("kills", 0) or 0) for p in players), default=kills)
            won = rank_pos == 1
            res_code = "W" if won else "L"
            rounds_played = 1
        else:
            for t in teams:
                if t.get("teamId") == my_team_id:
                    ally_rounds = int(t.get("roundsWon", 0) or 0)
                    won = bool(t.get("won"))
                else:
                    enemy_rounds = int(t.get("roundsWon", 0) or 0)
            rounds_played = max(1, ally_rounds + enemy_rounds)
            res_code = "D" if ally_rounds == enemy_rounds else ("W" if won else "L")

        acs = round(score / rounds_played)

        # Compute hit counts + damage across roundResults for ALL players in a single pass
        dmg_by_subj: dict[str, list[int]] = {}
        for rr in detail.get("roundResults") or []:
            for ps in rr.get("playerStats") or []:
                subj = str(ps.get("subject") or "")
                if not subj:
                    continue
                bucket = dmg_by_subj.setdefault(subj, [0, 0, 0, 0])
                for d_item in ps.get("damage") or []:
                    bucket[0] += int(d_item.get("headshots", 0) or 0)
                    bucket[1] += int(d_item.get("bodyshots", 0) or 0)
                    bucket[2] += int(d_item.get("legshots", 0) or 0)
                    bucket[3] += int(d_item.get("damage", 0) or 0)

        head, body, leg, dmg = dmg_by_subj.get(puuid, [0, 0, 0, 0])
        hits = head + body + leg
        hs_pct = round((head / hits) * 100) if hits > 0 else 0
        adr = round(dmg / rounds_played) if dmg > 0 else round(acs * 0.65)
        kd = round(kills / max(1, deaths), 2)

        # Build full match scoreboard (ally vs enemy, or FFA leaderboard for Deathmatch)
        sb_ally: list[dict[str, Any]] = []
        sb_enemy: list[dict[str, Any]] = []
        sb_layout = "ffa" if (is_dm or not teams) else "teams"
        for pl in players:
            p_subj = str(pl.get("subject") or "")
            p_st = pl.get("stats") or {}
            p_k = int(p_st.get("kills", 0) or 0)
            p_d = int(p_st.get("deaths", 0) or 0)
            p_a = int(p_st.get("assists", 0) or 0)
            p_sc = int(p_st.get("score", 0) or 0)
            p_head, p_body, p_leg, p_dmg = dmg_by_subj.get(p_subj, [0, 0, 0, 0])
            p_hits = p_head + p_body + p_leg
            p_acs = round(p_sc / rounds_played)
            p_hs = round((p_head / p_hits) * 100) if p_hits > 0 else 0
            p_adr = round(p_dmg / rounds_played) if p_dmg > 0 else round(p_acs * 0.65)
            p_kd = round(p_k / max(1, p_d), 2)
            p_pos = sorted_scores.index(p_sc) + 1 if p_sc in sorted_scores else 5
            p_plc = "MVP" if p_pos == 1 else (f"{p_pos}º" if p_pos <= 3 else "")
            fallback_name, fallback_tag = (resolved_names or {}).get(p_subj, ("", ""))
            p_name = str(pl.get("gameName") or fallback_name or "Jugador").strip() or "Jugador"
            p_tag = str(pl.get("tagLine") or fallback_tag or "VAL").strip() or "VAL"
            sb_row = {
                "puuid": p_subj,
                "name": p_name,
                "tag": p_tag,
                "riot_id": f"{p_name}#{p_tag}",
                "is_target": p_subj == puuid,
                "team": str(pl.get("teamId") or ""),
                "agent": assets.get_agent(pl.get("characterId")),
                "tier": assets.get_tier(int(pl.get("competitiveTier", 0) or 0)),
                "kills": p_k,
                "deaths": p_d,
                "assists": p_a,
                "kd": p_kd,
                "acs": p_acs,
                "hs_pct": p_hs,
                "adr": p_adr,
                "placement": p_plc,
            }
            if sb_layout == "ffa" or pl.get("teamId") == my_team_id:
                sb_ally.append(sb_row)
            else:
                sb_enemy.append(sb_row)

        if sb_layout == "ffa":
            sb_ally.sort(key=lambda r: (r["kills"], r["acs"]), reverse=True)
        else:
            sb_ally.sort(key=lambda r: (r["acs"], r["kills"]), reverse=True)
            sb_enemy.sort(key=lambda r: (r["acs"], r["kills"]), reverse=True)

        map_info = assets.get_map(mi.get("mapId"))
        agent_info = assets.get_agent(me.get("characterId"))
        if res_code == "W":
            total_wins += 1

        total_kills += kills
        total_deaths += deaths
        total_assists += assists
        total_score += score
        total_rounds += rounds_played
        total_head += head
        total_body += body
        total_leg += leg
        total_dmg += dmg

        # Aggregate agents
        au = agent_info["uuid"]
        ag = agent_agg.setdefault(au, {
            **agent_info,
            "matches": 0, "wins": 0, "kills": 0, "deaths": 0, "score": 0, "rounds": 0, "head": 0, "hits": 0,
        })
        ag["matches"] += 1
        ag["wins"] += 1 if res_code == "W" else 0
        ag["kills"] += kills
        ag["deaths"] += deaths
        ag["score"] += score
        ag["rounds"] += rounds_played
        ag["head"] += head
        ag["hits"] += hits

        # Aggregate maps
        mu = map_info["uuid"]
        mp = map_agg.setdefault(mu, {
            **map_info,
            "matches": 0, "wins": 0, "kills": 0, "deaths": 0,
        })
        mp["matches"] += 1
        mp["wins"] += 1 if res_code == "W" else 0
        mp["kills"] += kills
        mp["deaths"] += deaths

        matches_out.append({
            "match_id": match_id,
            "mode_id": match_mode,
            "is_custom": is_custom_match,
            "queue": mode_meta["display_label"],
            "season_id": match_season_id,
            "season_label": assets.get_season_label(match_season_id),
            "map": map_info,
            "agent": agent_info,
            "result": res_code,
            "score_ally": ally_rounds,
            "score_enemy": enemy_rounds,
            "kills": kills,
            "deaths": deaths,
            "assists": assists,
            "kd": kd,
            "acs": acs,
            "hs_pct": hs_pct,
            "adr": adr,
            "rr_change": rr_by_match.get(match_id),
            "started_at": _format_epoch_ms(mi.get("gameStartMillis")),
            "duration_label": _format_duration_seconds(mi.get("gameLengthMillis")),
            "placement": placement,
            "scoreboard": {
                "layout": sb_layout,
                "ally_players": sb_ally,
                "enemy_players": sb_enemy,
            },
        })

    n_matches = len(matches_out)
    all_hits = total_head + total_body + total_leg
    use_act_winrate = norm_mode in ("all", "competitive") and act_summary["act_games"] > 0
    if use_act_winrate:
        display_winrate = act_summary["act_winrate"]
        winrate_sub = f"{selected_act_label} ({act_summary['act_wins']}V - {act_summary['act_losses']}D)"
    else:
        display_winrate = round((total_wins / n_matches) * 100, 1) if n_matches else 0.0
        winrate_sub = f"{n_matches} partidas ({MODE_LABELS.get(norm_mode, norm_mode)})"

    kpis = {
        "winrate": display_winrate,
        "winrate_subtitle": winrate_sub,
        "kd": round(total_kills / max(1, total_deaths), 2) if n_matches else 0.0,
        "acs": round(total_score / max(1, total_rounds)) if n_matches else 0,
        "hs_pct": round((total_head / all_hits) * 100, 1) if all_hits else 0.0,
        "adr": round(total_dmg / max(1, total_rounds)) if total_rounds and total_dmg else 0,
        "dda_r": 0,
        "matches_analyzed": n_matches,
        "total_matches_unfiltered_by_act": total_available_for_mode,
        "hit_distribution": {
            "head": round((total_head / all_hits) * 100) if all_hits else 0,
            "body": round((total_body / all_hits) * 100) if all_hits else 0,
            "leg": round((total_leg / all_hits) * 100) if all_hits else 0,
        },
    }

    top_agents = []
    for ag in sorted(agent_agg.values(), key=lambda x: (x["matches"], x["wins"]), reverse=True)[:5]:
        top_agents.append({
            "uuid": ag["uuid"],
            "name": ag["name"],
            "role": ag["role"],
            "icon": ag["icon"],
            "matches": ag["matches"],
            "wins": ag["wins"],
            "winrate": round((ag["wins"] / ag["matches"]) * 100),
            "kd": round(ag["kills"] / max(1, ag["deaths"]), 2),
            "acs": round(ag["score"] / max(1, ag["rounds"])),
            "hs_pct": round((ag["head"] / ag["hits"]) * 100) if ag["hits"] else 0,
        })

    best_maps = []
    for mp in sorted(map_agg.values(), key=lambda x: (x["matches"], x["wins"]), reverse=True)[:5]:
        best_maps.append({
            "uuid": mp["uuid"],
            "name": mp["name"],
            "splash": mp["splash"],
            "matches": mp["matches"],
            "wins": mp["wins"],
            "winrate": round((mp["wins"] / mp["matches"]) * 100),
            "kd": round(mp["kills"] / max(1, mp["deaths"]), 2),
        })

    card_small = f"https://media.valorant-api.com/playercards/{card_id}/smallart.png" if card_id else ""
    card_wide = f"https://media.valorant-api.com/playercards/{card_id}/wideart.png" if card_id else ""

    return {
        "source": source,
        "status_note": "Datos reales obtenidos de tu sesión local en modo solo lectura.",
        "filters": {
            "mode": norm_mode,
            "mode_label": MODE_LABELS.get(norm_mode, norm_mode.title()),
            "act": selected_act,
            "act_label": selected_act_label,
        },
        "acts": acts,
        "player": {
            "puuid": puuid,
            "name": name,
            "tag": tag,
            "riot_id": f"{name}#{tag}",
            "region": region.upper(),
            "level": account_level,
            "card_small": card_small,
            "card_wide": card_wide,
        },
        "rank": {
            "current_tier": curr_tier,
            "rr": int(mmr_summary.get("rr", 0) or 0),
            "last_rr_change": int(mmr_summary.get("last_rr_change", 0) or 0),
            "peak_tier": peak_tier,
            "peak_season": assets.get_season_label(mmr_summary.get("peak_season_id")),
            "act_wins": act_summary["act_wins"],
            "act_losses": act_summary["act_losses"],
            "act_games": act_summary["act_games"],
            "act_winrate": act_summary["act_winrate"],
            "selected_act_label": selected_act_label,
            "selected_act_tier": act_summary["selected_act_tier"],
        },
        "kpis": kpis,
        "rr_trend": filtered_rr,
        "top_agents": top_agents,
        "best_maps": best_maps,
        "matches": matches_out,
    }
