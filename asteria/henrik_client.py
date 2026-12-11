"""Pure remote HTTPS client for HenrikDev Valorant API (player lookup & offline stats)."""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Any
from urllib.parse import quote

import requests

from .assets_service import (
    MODE_LABELS,
    AssetsService,
    compute_selected_act_summary,
    get_live_mode_meta,
    normalize_mode,
)

_HENRIK_QUERY_MODE_MAP: dict[str, str] = {
    "competitive": "competitive",
    "unrated": "unrated",
    "swiftplay": "swiftplay",
    "spikerush": "spikerush",
    "deathmatch": "deathmatch",
    "hurm": "teamdeathmatch",
    "premier": "premier",
    "custom": "custom",
    "ggteam": "escalation",
    "onefa": "replication",
    "snowball": "snowball",
}

HENRIK_BASE = "https://api.henrikdev.xyz"
CACHE_TTL_SECONDS = 120

# HenrikDev uses 'na' for LATAM/BR MMR & matches in some endpoints unless specified
HENRIK_REGION_MAP = {
    "auto": "latam",
    "latam": "latam",
    "na": "na",
    "br": "br",
    "eu": "eu",
    "ap": "ap",
    "kr": "kr",
}


def _format_duration_label(val: Any) -> str:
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


class HenrikApiError(Exception):
    """User-facing error returned by HenrikDev lookup."""


class HenrikClient:
    """Remote player stats & search client via HenrikDev API with short TTL caching."""

    def __init__(self, assets: AssetsService) -> None:
        self.assets = assets
        self._lock = threading.RLock()
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "AsteriaTracker/1.0"
        self._base_cache: dict[tuple[str, str, str, str], tuple[float, dict[str, Any], str, dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = {}
        self._matches_cache: dict[tuple[str, str, str, str, str], tuple[float, list[dict[str, Any]]]] = {}
        self._puuid_unreachable_until: float = 0.0
        self._puuid_fail_cooldown: float = 60.0
        self._puuid_rate_limited_until: float = 0.0
        self._puuid_auth_blocked: dict[str, float] = {}
        self._puuid_miss_cache: dict[str, float] = {}
        self._puuid_miss_ttl: float = 600.0
        self._last_puuid_outcome: str = ""
        self._last_puuid_retry_after: float = 0.0

    def clear_cache(self) -> None:
        with self._lock:
            self._base_cache.clear()
            self._matches_cache.clear()
            self._puuid_unreachable_until = 0.0
            self._puuid_rate_limited_until = 0.0
            self._puuid_auth_blocked.clear()
            self._puuid_miss_cache.clear()

    def is_puuid_lookup_in_cooldown(self, api_key: str = "") -> bool:
        now = time.monotonic()
        with self._lock:
            if now < self._puuid_unreachable_until or now < self._puuid_rate_limited_until:
                return True
            clean_key = str(api_key or "").strip()
            if clean_key:
                key_hash = hashlib.sha256(clean_key.encode("utf-8")).hexdigest()[:12]
                if now < self._puuid_auth_blocked.get(key_hash, 0.0):
                    return True
            return False

    def is_puuid_known_miss(self, puuid: str) -> bool:
        clean = str(puuid or "").strip()
        if not clean:
            return True
        now = time.monotonic()
        with self._lock:
            exp = self._puuid_miss_cache.get(clean, 0.0)
            if exp > now:
                return True
            if exp:
                self._puuid_miss_cache.pop(clean, None)
            return False

    def puuid_cooldown_remaining(self, api_key: str = "") -> float:
        now = time.monotonic()
        with self._lock:
            rem = max(0.0, self._puuid_unreachable_until - now, self._puuid_rate_limited_until - now)
            clean_key = str(api_key or "").strip()
            if clean_key:
                key_hash = hashlib.sha256(clean_key.encode("utf-8")).hexdigest()[:12]
                rem = max(rem, self._puuid_auth_blocked.get(key_hash, 0.0) - now)
            return rem

    def _get(self, path: str, api_key: str) -> dict[str, Any]:
        headers = {"Authorization": api_key.strip()} if api_key.strip() else {}
        try:
            res = self._session.get(f"{HENRIK_BASE}{path}", headers=headers, timeout=10)
        except requests.RequestException as exc:
            raise HenrikApiError(f"Error de red al conectar con HenrikDev API: {exc}") from exc

        if res.status_code == 401 or res.status_code == 403:
            raise HenrikApiError("API Key de HenrikDev inválida o sin permisos. Verifica tu clave en Ajustes.")
        if res.status_code == 404:
            raise HenrikApiError("No se encontró ese jugador o no tiene historial competitivo reciente en esa región.")
        if res.status_code == 429:
            raise HenrikApiError("Límite de peticiones de HenrikDev alcanzado temporalmente. Intenta en unos segundos.")
        if res.status_code >= 400:
            raise HenrikApiError(f"HenrikDev API respondió con código {res.status_code}.")

        try:
            return res.json()
        except ValueError as exc:
            raise HenrikApiError("Respuesta inválida de HenrikDev API.") from exc

    def test_key(self, api_key: str) -> tuple[bool, str]:
        if not api_key.strip():
            return False, "Ingresa una API Key primero."
        try:
            self._get("/valorant/v2/account/TenZ/SEN", api_key)
            return True, "API Key válida y conectada correctamente."
        except HenrikApiError as exc:
            return False, str(exc)

    def lookup_name_by_puuid(self, puuid: str, api_key: str) -> tuple[str, str] | None:
        """Resolve a player's Riot ID (GameName, TagLine) from PUUID via HenrikDev Account API."""
        clean_puuid = str(puuid or "").strip()
        clean_key = str(api_key or "").strip()
        if not clean_puuid or not clean_key:
            return None
        with self._lock:
            if time.monotonic() < self._puuid_unreachable_until:
                self._last_puuid_outcome = "network_error"
                return None
        enc_puuid = quote(clean_puuid)
        headers = {"Authorization": clean_key}
        last_code = 0
        for path in (
            f"/valorant/v2/by-puuid/account/{enc_puuid}",
            f"/valorant/v1/by-puuid/account/{enc_puuid}",
        ):
            try:
                res = self._session.get(f"{HENRIK_BASE}{path}", headers=headers, timeout=(1.5, 3.5))
            except requests.RequestException:
                with self._lock:
                    self._puuid_unreachable_until = time.monotonic() + self._puuid_fail_cooldown
                    self._last_puuid_outcome = "network_error"
                    self._last_puuid_retry_after = self._puuid_fail_cooldown
                return None
            last_code = int(getattr(res, "status_code", 0) or 0)
            if last_code in (401, 403):
                with self._lock:
                    self._last_puuid_outcome = "auth_error"
                    self._last_puuid_retry_after = 300.0
                return None
            if last_code == 429:
                wait_s = 30.0
                try:
                    raw_ra = str(
                        (res.headers or {}).get("Retry-After")
                        or (res.headers or {}).get("x-ratelimit-reset")
                        or ""
                    ).strip()
                    if raw_ra:
                        wait_s = max(5.0, min(120.0, float(raw_ra)))
                except (ValueError, TypeError):
                    wait_s = 30.0
                with self._lock:
                    self._last_puuid_outcome = "rate_limited"
                    self._last_puuid_retry_after = wait_s
                return None
            if last_code == 200:
                with self._lock:
                    self._puuid_unreachable_until = 0.0
                    self._last_puuid_outcome = "ok"
                    self._last_puuid_retry_after = 0.0
                try:
                    data = (res.json() or {}).get("data")
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    name = str(data.get("name") or "").strip()
                    tag = str(data.get("tag") or "").strip()
                    if name:
                        return (name, tag or "VAL")
        with self._lock:
            self._last_puuid_outcome = "not_found" if last_code == 404 else "miss"
            self._last_puuid_retry_after = self._puuid_miss_ttl if last_code == 404 else 30.0
        return None

    def lookup_name_by_puuid_smart(self, puuid: str, api_key: str) -> tuple[str, str] | None:
        """Quota-aware wrapper around `lookup_name_by_puuid` with 404 negative cache & 429/401 cooldowns."""
        clean_puuid = str(puuid or "").strip()
        clean_key = str(api_key or "").strip()
        if not clean_puuid or not clean_key:
            return None
        if self.is_puuid_lookup_in_cooldown(clean_key) or self.is_puuid_known_miss(clean_puuid):
            return None

        with self._lock:
            self._last_puuid_outcome = ""
            self._last_puuid_retry_after = 0.0
        pair = self.lookup_name_by_puuid(clean_puuid, clean_key)
        if pair is not None:
            with self._lock:
                self._puuid_miss_cache.pop(clean_puuid, None)
            return pair

        now = time.monotonic()
        with self._lock:
            outcome = self._last_puuid_outcome
            retry_s = self._last_puuid_retry_after
            if outcome == "rate_limited":
                self._puuid_rate_limited_until = max(self._puuid_rate_limited_until, now + max(5.0, retry_s))
            elif outcome == "auth_error":
                key_hash = hashlib.sha256(clean_key.encode("utf-8")).hexdigest()[:12]
                self._puuid_auth_blocked[key_hash] = max(self._puuid_auth_blocked.get(key_hash, 0.0), now + 300.0)
            elif outcome == "not_found":
                self._puuid_miss_cache[clean_puuid] = now + self._puuid_miss_ttl
                while len(self._puuid_miss_cache) > 500:
                    oldest = next(iter(self._puuid_miss_cache))
                    self._puuid_miss_cache.pop(oldest, None)
        return None

    def _get_base_player_data(
        self,
        name: str,
        tag: str,
        region: str,
        api_key: str,
    ) -> tuple[dict[str, Any], str, dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        key_hash = hashlib.sha256(api_key.strip().encode("utf-8")).hexdigest()[:12]
        reg = HENRIK_REGION_MAP.get(region.lower(), "latam")
        cache_key = (name.strip().lower(), tag.strip().lower(), reg, key_hash)
        now = time.time()

        with self._lock:
            cached = self._base_cache.get(cache_key)
            if cached and (now - cached[0]) < CACHE_TTL_SECONDS:
                return cached[1], cached[2], cached[3], cached[4], cached[5]

        enc_name = quote(name.strip())
        enc_tag = quote(tag.strip())

        acc_json = self._get(f"/valorant/v2/account/{enc_name}/{enc_tag}", api_key)
        raw_acc = acc_json.get("data")
        acc = raw_acc if isinstance(raw_acc, dict) else {}
        actual_region = str(acc.get("region") or reg).lower()

        mmr_v3: dict[str, Any] = {}
        mmr_v2: dict[str, Any] = {}
        try:
            res_v3 = self._get(f"/valorant/v3/mmr/{actual_region}/pc/{enc_name}/{enc_tag}", api_key).get("data")
            if isinstance(res_v3, dict):
                mmr_v3 = res_v3
        except HenrikApiError:
            mmr_v3 = {}

        if not mmr_v3:
            try:
                res_v2 = self._get(f"/valorant/v2/mmr/{actual_region}/{enc_name}/{enc_tag}", api_key).get("data")
                if isinstance(res_v2, dict):
                    mmr_v2 = res_v2
            except HenrikApiError:
                mmr_v2 = {}

        mmr_hist: list[dict[str, Any]] = []
        try:
            hist_raw = self._get(f"/valorant/v1/mmr-history/{actual_region}/{enc_name}/{enc_tag}", api_key).get("data")
            if isinstance(hist_raw, list):
                mmr_hist = [h for h in hist_raw if isinstance(h, dict)]
        except HenrikApiError:
            mmr_hist = []

        with self._lock:
            self._base_cache[cache_key] = (now, acc, actual_region, mmr_v3, mmr_v2, mmr_hist)
        return acc, actual_region, mmr_v3, mmr_v2, mmr_hist

    def _get_mode_matches(
        self,
        name: str,
        tag: str,
        actual_region: str,
        mode: str,
        api_key: str,
    ) -> list[dict[str, Any]]:
        key_hash = hashlib.sha256(api_key.strip().encode("utf-8")).hexdigest()[:12]
        cache_key = (name.strip().lower(), tag.strip().lower(), actual_region.lower(), mode, key_hash)
        now = time.time()

        with self._lock:
            cached = self._matches_cache.get(cache_key)
            if cached and (now - cached[0]) < CACHE_TTL_SECONDS:
                return cached[1]

        enc_name = quote(name.strip())
        enc_tag = quote(tag.strip())
        henrik_mode = _HENRIK_QUERY_MODE_MAP.get(mode)
        if mode == "all" or not henrik_mode:
            m_path = f"/valorant/v3/matches/{actual_region}/{enc_name}/{enc_tag}?size=10"
        else:
            m_path = f"/valorant/v3/matches/{actual_region}/{enc_name}/{enc_tag}?size=10&mode={henrik_mode}"

        raw_matches: list[dict[str, Any]] = []
        try:
            matches_raw = self._get(m_path, api_key).get("data")
            if isinstance(matches_raw, list):
                raw_matches = [m for m in matches_raw if isinstance(m, dict)]
        except HenrikApiError:
            raw_matches = []

        with self._lock:
            self._matches_cache[cache_key] = (now, raw_matches)
        return raw_matches

    def _extract_acts(self, mmr_v3: dict[str, Any], mmr_v2: dict[str, Any]) -> list[dict[str, Any]]:
        acts: list[dict[str, Any]] = []
        if mmr_v3:
            seasonal = mmr_v3.get("seasonal") if isinstance(mmr_v3.get("seasonal"), list) else []
            for sdata in reversed(seasonal):
                if not isinstance(sdata, dict):
                    continue
                games = int(sdata.get("games", 0) or 0)
                if games <= 0:
                    continue
                season_obj = sdata.get("season") if isinstance(sdata.get("season"), dict) else {}
                sid = str(season_obj.get("id") or "").strip()
                short = str(season_obj.get("short") or "").strip()
                if not sid:
                    continue
                wins = int(sdata.get("wins", 0) or 0)
                losses = max(0, games - wins)
                end_tier_obj = sdata.get("end_tier") if isinstance(sdata.get("end_tier"), dict) else {}
                end_tier = int(end_tier_obj.get("id", 0) or 0)
                end_rr = int(sdata.get("end_rr", 0) or 0)
                label = self.assets.get_season_label(sid, short) or short.upper() or sid
                acts.append({
                    "id": sid,
                    "short": short.lower(),
                    "label": label,
                    "wins": wins,
                    "losses": losses,
                    "games": games,
                    "winrate": round((wins / games) * 100, 1),
                    "end_tier": end_tier,
                    "end_rr": end_rr,
                })
        elif mmr_v2:
            by_season = mmr_v2.get("by_season") if isinstance(mmr_v2.get("by_season"), dict) else {}
            for skey, sdata in reversed(list(by_season.items())):
                if not isinstance(sdata, dict) or sdata.get("error"):
                    continue
                games = int(sdata.get("number_of_games", 0) or 0)
                if games <= 0:
                    continue
                wins = int(sdata.get("wins", 0) or 0)
                losses = max(0, games - wins)
                end_tier = int(sdata.get("final_rank", 0) or 0)
                label = self.assets.get_season_label(skey, skey) or str(skey).upper()
                acts.append({
                    "id": str(skey),
                    "short": str(skey).lower(),
                    "label": label,
                    "wins": wins,
                    "losses": losses,
                    "games": games,
                    "winrate": round((wins / games) * 100, 1),
                    "end_tier": end_tier,
                    "end_rr": 0,
                })
        return acts

    def lookup_player(
        self,
        name: str,
        tag: str,
        region: str,
        api_key: str,
        mode: str = "all",
        act: str = "latest",
    ) -> dict[str, Any]:
        if not api_key.strip():
            raise HenrikApiError("Configura tu API Key gratuita de HenrikDev en Ajustes para buscar jugadores reales.")

        norm_mode = normalize_mode(mode)
        acc, actual_region, mmr_v3, mmr_v2, mmr_hist = self._get_base_player_data(name, tag, region, api_key)
        raw_matches = self._get_mode_matches(name, tag, actual_region, norm_mode, api_key)

        puuid = str(acc.get("puuid") or "")
        disp_name = str(acc.get("name") or name)
        disp_tag = str(acc.get("tag") or tag)

        # Rank & peak parsing (v3 MMR primary, v2 MMR fallback)
        curr_tier_num = curr_rr = last_change = 0
        peak_tier_num = 0
        peak_season = ""
        fallback_wins = fallback_games = 0

        if mmr_v3:
            current = mmr_v3.get("current") if isinstance(mmr_v3.get("current"), dict) else {}
            curr_tier_obj = current.get("tier") if isinstance(current.get("tier"), dict) else {}
            curr_tier_num = int(curr_tier_obj.get("id", 0) or 0)
            curr_rr = int(current.get("rr", 0) or 0)
            last_change = int(current.get("last_change", 0) or 0)

            peak = mmr_v3.get("peak") if isinstance(mmr_v3.get("peak"), dict) else {}
            peak_tier_obj = peak.get("tier") if isinstance(peak.get("tier"), dict) else {}
            peak_tier_num = int(peak_tier_obj.get("id", curr_tier_num) or curr_tier_num)
            peak_season_obj = peak.get("season") if isinstance(peak.get("season"), dict) else {}
            peak_season = self.assets.get_season_label(
                peak_season_obj.get("id"),
                str(peak_season_obj.get("short") or ""),
            )

            seasonal = mmr_v3.get("seasonal") if isinstance(mmr_v3.get("seasonal"), list) else []
            for sdata in reversed(seasonal):
                if isinstance(sdata, dict) and int(sdata.get("games", 0) or 0) > 0:
                    fallback_wins = int(sdata.get("wins", 0) or 0)
                    fallback_games = int(sdata.get("games", 0) or 0)
                    break
        else:
            curr_data = mmr_v2.get("current_data") if isinstance(mmr_v2.get("current_data"), dict) else {}
            curr_tier_num = int(curr_data.get("currenttier", 0) or 0)
            curr_rr = int(curr_data.get("ranking_in_tier", 0) or 0)
            last_change = int(curr_data.get("mmr_change_to_last_game", 0) or 0)

            highest = mmr_v2.get("highest_rank") if isinstance(mmr_v2.get("highest_rank"), dict) else {}
            peak_tier_num = int(highest.get("tier", curr_tier_num) or curr_tier_num)
            peak_season = self.assets.get_season_label(None, str(highest.get("season") or ""))

            by_season = mmr_v2.get("by_season") if isinstance(mmr_v2.get("by_season"), dict) else {}
            for _, sdata in reversed(list(by_season.items())):
                if isinstance(sdata, dict) and not sdata.get("error") and int(sdata.get("number_of_games", 0) or 0) > 0:
                    fallback_wins = int(sdata.get("wins", 0) or 0)
                    fallback_games = int(sdata.get("number_of_games", 0) or 0)
                    break

        curr_tier_obj = self.assets.get_tier(curr_tier_num)
        acts = self._extract_acts(mmr_v3, mmr_v2)
        act_summary = compute_selected_act_summary(acts, act, curr_tier_obj, self.assets)
        if not acts and fallback_games > 0:
            act_summary["act_wins"] = fallback_wins
            act_summary["act_games"] = fallback_games
            act_summary["act_losses"] = max(0, fallback_games - fallback_wins)
            act_summary["act_winrate"] = round((fallback_wins / fallback_games) * 100, 1)

        selected_act = act_summary["act"]
        selected_act_label = act_summary["act_label"]

        raw_match_meta: dict[str, dict[str, Any]] = {}
        for m in raw_matches:
            if not isinstance(m, dict) or m.get("is_available", True) is False:
                continue
            meta = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
            mid = str(meta.get("matchid") or "")
            if not mid:
                continue
            map_info = self.assets.get_map(meta.get("map"))
            players_block = m.get("players") if isinstance(m.get("players"), dict) else {}
            all_pl = players_block.get("all_players") if isinstance(players_block.get("all_players"), list) else []
            me_pl = next(
                (
                    p for p in all_pl
                    if isinstance(p, dict) and (
                        (puuid and p.get("puuid") == puuid)
                        or (str(p.get("name", "")).lower() == disp_name.lower() and str(p.get("tag", "")).lower() == disp_tag.lower())
                    )
                ),
                None,
            )
            agent_name = self.assets.get_agent(me_pl.get("character"))["name"] if me_pl else ""
            score_str = ""
            teams = m.get("teams") if isinstance(m.get("teams"), dict) else {}
            if me_pl and teams:
                my_tm = str(me_pl.get("team") or "").lower()
                tm_obj = teams.get(my_tm) if isinstance(teams.get(my_tm), dict) else {}
                if tm_obj:
                    score_str = f"{int(tm_obj.get('rounds_won', 0) or 0)} - {int(tm_obj.get('rounds_lost', 0) or 0)}"
            raw_match_meta[mid] = {
                "map": map_info["name"],
                "map_splash": map_info.get("splash", ""),
                "score": score_str,
                "agent": agent_name,
                "started_at": str(meta.get("game_start_patched") or meta.get("game_start") or ""),
            }

        rr_by_match = {str(h.get("match_id")): int(h.get("mmr_change_to_last_game", 0) or 0) for h in mmr_hist if h.get("match_id")}
        filtered_hist = mmr_hist
        if selected_act != "all":
            act_hist = [h for h in mmr_hist if str(h.get("season_id") or "").lower() == selected_act.lower()]
            if act_hist:
                filtered_hist = act_hist

        rr_trend = []
        for idx, h in enumerate(reversed(filtered_hist[:10]), start=1):
            mid = str(h.get("match_id") or "")
            meta_entry = raw_match_meta.get(mid, {})
            delta = int(h.get("mmr_change_to_last_game", 0) or 0)
            tier_num = int(h.get("currenttier", 0) or 0)
            tier_obj = self.assets.get_tier(tier_num)
            raw_map = h.get("map")
            if isinstance(raw_map, dict):
                raw_map_val = raw_map.get("id") or raw_map.get("name") or ""
            else:
                raw_map_val = str(raw_map or "")
            m_info = self.assets.get_map(raw_map_val) if raw_map_val else None
            map_name = m_info["name"] if m_info and m_info["name"] != "Desconocido" else meta_entry.get("map", "")
            map_splash = (m_info.get("splash", "") if m_info and m_info["name"] != "Desconocido" else "") or meta_entry.get("map_splash", "")
            rr_trend.append({
                "label": f"P{idx}",
                "match_id": mid,
                "map": map_name,
                "map_splash": map_splash,
                "rr": int(h.get("ranking_in_tier", 0) or 0),
                "delta": delta,
                "bonus": 0,
                "tier": tier_num,
                "tier_name": tier_obj.get("name", ""),
                "tier_icon": tier_obj.get("small_icon") or tier_obj.get("large_icon") or "",
                "season_id": str(h.get("season_id") or ""),
                "started_at": str(h.get("date") or meta_entry.get("started_at") or ""),
                "score": meta_entry.get("score", ""),
                "agent": meta_entry.get("agent", ""),
                "result": "W" if delta > 0 else ("L" if delta < 0 else "D"),
            })

        matches_out = []
        agent_agg: dict[str, dict[str, Any]] = {}
        map_agg: dict[str, dict[str, Any]] = {}
        total_k = total_d = total_score = total_rounds = total_head = total_body = total_leg = total_dmg = total_wins = 0
        total_available_for_mode = 0

        for m in raw_matches:
            if not isinstance(m, dict) or m.get("is_available", True) is False:
                continue
            meta = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
            raw_mode_id = str(meta.get("mode_id") or "")
            raw_mode_name = str(meta.get("mode") or "")
            raw_map_name = str(meta.get("map") or "")
            map_url_hint = "/maps/duel/" if raw_map_name.lower().startswith("skirmish") else raw_map_name
            mode_meta = get_live_mode_meta(raw_mode_id, raw_mode_name, map_id=map_url_hint)
            match_mode = mode_meta["mode_id"]
            is_custom_match = bool(mode_meta.get("is_custom", False))
            if norm_mode != "all":
                if norm_mode == "custom":
                    if not (is_custom_match or match_mode == "custom"):
                        continue
                elif match_mode != norm_mode:
                    continue

            total_available_for_mode += 1

            season_obj = meta.get("season") if isinstance(meta.get("season"), dict) else {}
            match_season_id = str(meta.get("season_id") or season_obj.get("id") or "").strip()
            match_season_short = str(season_obj.get("short") or "").strip()
            if selected_act != "all":
                if not match_season_id:
                    continue
                if match_season_id.lower() != selected_act.lower() and (
                    not match_season_short or match_season_short.lower() != selected_act.lower()
                ):
                    continue

            players_block = m.get("players") if isinstance(m.get("players"), dict) else {}
            raw_players_list = players_block.get("all_players") if isinstance(players_block.get("all_players"), list) else []
            players = [p for p in raw_players_list if isinstance(p, dict)]
            me = next(
                (p for p in players if (puuid and p.get("puuid") == puuid) or
                 (str(p.get("name", "")).lower() == disp_name.lower() and str(p.get("tag", "")).lower() == disp_tag.lower())),
                None,
            )
            if not me:
                continue

            st = me.get("stats") if isinstance(me.get("stats"), dict) else {}
            kills = int(st.get("kills", 0) or 0)
            deaths = int(st.get("deaths", 0) or 0)
            assists = int(st.get("assists", 0) or 0)
            score = int(st.get("score", 0) or 0)
            head = int(st.get("headshots", 0) or 0)
            body = int(st.get("bodyshots", 0) or 0)
            leg = int(st.get("legshots", 0) or 0)
            dmg = int(me.get("damage_made", 0) or 0)

            sorted_scores = sorted(
                (int((p.get("stats") if isinstance(p.get("stats"), dict) else {}).get("score", 0) or 0) for p in players),
                reverse=True,
            )
            pos = sorted_scores.index(score) + 1 if score in sorted_scores else 5
            placement = "MVP" if pos == 1 else (f"{pos}º" if pos <= 3 else "")

            is_dm = match_mode == "deathmatch"
            my_team = str(me.get("team") or "").lower()
            teams = m.get("teams") if isinstance(m.get("teams"), dict) else {}
            team_obj = teams.get(my_team) if isinstance(teams.get(my_team), dict) else {}

            if is_dm or not team_obj:
                ally_rounds = kills
                enemy_rounds = max(
                    (int((p.get("stats") if isinstance(p.get("stats"), dict) else {}).get("kills", 0) or 0) for p in players),
                    default=kills,
                )
                won = pos == 1
                res_code = "W" if won else "L"
                rounds_played = max(1, int(meta.get("rounds_played") or 1))
            else:
                won = bool(team_obj.get("has_won"))
                ally_rounds = int(team_obj.get("rounds_won", 0) or 0)
                enemy_rounds = int(team_obj.get("rounds_lost", 0) or 0)
                rounds_played = max(1, int(meta.get("rounds_played") or (ally_rounds + enemy_rounds) or 1))
                res_code = "D" if ally_rounds == enemy_rounds else ("W" if won else "L")

            hits = head + body + leg
            acs = round(score / rounds_played)
            hs_pct = round((head / hits) * 100) if hits else 0
            adr = round(dmg / rounds_played) if dmg else round(acs * 0.65)
            kd = round(kills / max(1, deaths), 2)

            map_info = self.assets.get_map(meta.get("map"))
            agent_info = self.assets.get_agent(me.get("character"))
            if res_code == "W":
                total_wins += 1

            total_k += kills
            total_d += deaths
            total_score += score
            total_rounds += rounds_played
            total_head += head
            total_body += body
            total_leg += leg
            total_dmg += dmg

            au = agent_info["uuid"]
            ag = agent_agg.setdefault(au, {
                **agent_info, "matches": 0, "wins": 0, "kills": 0, "deaths": 0, "score": 0, "rounds": 0, "head": 0, "hits": 0,
            })
            ag["matches"] += 1
            ag["wins"] += 1 if res_code == "W" else 0
            ag["kills"] += kills
            ag["deaths"] += deaths
            ag["score"] += score
            ag["rounds"] += rounds_played
            ag["head"] += head
            ag["hits"] += hits

            mu = map_info["uuid"]
            mp = map_agg.setdefault(mu, {**map_info, "matches": 0, "wins": 0, "kills": 0, "deaths": 0})
            mp["matches"] += 1
            mp["wins"] += 1 if res_code == "W" else 0
            mp["kills"] += kills
            mp["deaths"] += deaths

            mid = str(meta.get("matchid") or "")
            sb_layout = "ffa" if (is_dm or not team_obj) else "teams"
            sb_ally: list[dict[str, Any]] = []
            sb_enemy: list[dict[str, Any]] = []
            for pl in players:
                pst = pl.get("stats") if isinstance(pl.get("stats"), dict) else {}
                pk = int(pst.get("kills", 0) or 0)
                pd_ = int(pst.get("deaths", 0) or 0)
                pa = int(pst.get("assists", 0) or 0)
                psc = int(pst.get("score", 0) or 0)
                ph = int(pst.get("headshots", 0) or 0)
                pb = int(pst.get("bodyshots", 0) or 0)
                pl_ = int(pst.get("legshots", 0) or 0)
                phits = ph + pb + pl_
                pdmg = int(pl.get("damage_made", 0) or 0)
                pacs = round(psc / rounds_played)
                phs = round((ph / phits) * 100) if phits else 0
                padr = round(pdmg / rounds_played) if pdmg else round(pacs * 0.65)
                pkd = round(pk / max(1, pd_), 2)
                ppos = sorted_scores.index(psc) + 1 if psc in sorted_scores else 5
                pplc = "MVP" if ppos == 1 else (f"{ppos}º" if ppos <= 3 else "")
                pname = str(pl.get("name") or pl.get("gameName") or "Jugador").strip() or "Jugador"
                ptag = str(pl.get("tag") or pl.get("tagLine") or "VAL").strip() or "VAL"
                ptier_num = int(pl.get("currenttier", 0) or 0)
                sb_row = {
                    "puuid": str(pl.get("puuid") or ""),
                    "name": pname,
                    "tag": ptag,
                    "riot_id": f"{pname}#{ptag}",
                    "is_target": pl is me,
                    "team": str(pl.get("team") or ""),
                    "agent": self.assets.get_agent(pl.get("character")),
                    "tier": self.assets.get_tier(ptier_num),
                    "kills": pk,
                    "deaths": pd_,
                    "assists": pa,
                    "kd": pkd,
                    "acs": pacs,
                    "hs_pct": phs,
                    "adr": padr,
                    "placement": pplc,
                }
                if sb_layout == "ffa" or str(pl.get("team") or "").lower() == my_team:
                    sb_ally.append(sb_row)
                else:
                    sb_enemy.append(sb_row)

            if sb_layout == "ffa":
                sb_ally.sort(key=lambda r: (r["kills"], r["acs"]), reverse=True)
            else:
                sb_ally.sort(key=lambda r: (r["acs"], r["kills"]), reverse=True)
                sb_enemy.sort(key=lambda r: (r["acs"], r["kills"]), reverse=True)

            matches_out.append({
                "match_id": mid,
                "mode_id": match_mode,
                "is_custom": is_custom_match,
                "queue": mode_meta["display_label"],
                "season_id": match_season_id,
                "season_label": self.assets.get_season_label(match_season_id, match_season_short),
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
                "rr_change": rr_by_match.get(mid),
                "started_at": meta.get("game_start_patched") or meta.get("game_start") or "",
                "duration_label": _format_duration_label(meta.get("game_length")),
                "placement": placement,
                "scoreboard": {
                    "layout": sb_layout,
                    "ally_players": sb_ally,
                    "enemy_players": sb_enemy,
                },
            })

        n_m = len(matches_out)
        hits_all = total_head + total_body + total_leg
        raw_card = acc.get("card")
        if isinstance(raw_card, dict):
            card_small = str(raw_card.get("small") or "")
            card_wide = str(raw_card.get("wide") or "")
        elif isinstance(raw_card, str) and raw_card.strip():
            cid = raw_card.strip()
            card_small = f"https://media.valorant-api.com/playercards/{cid}/smallart.png"
            card_wide = f"https://media.valorant-api.com/playercards/{cid}/wideart.png"
        else:
            card_small = ""
            card_wide = ""

        # Winrate adjusts directly to selected Act when viewing All/Competitive with seasonal records
        use_act_winrate = norm_mode in ("all", "competitive") and act_summary["act_games"] > 0
        if use_act_winrate:
            display_winrate = act_summary["act_winrate"]
            winrate_sub = f"{selected_act_label} ({act_summary['act_wins']}V - {act_summary['act_losses']}D)"
        else:
            display_winrate = round((total_wins / n_m) * 100, 1) if n_m else 0.0
            winrate_sub = f"{n_m} partidas ({MODE_LABELS.get(norm_mode, norm_mode)})"

        return {
            "source": "henrik",
            "status_note": "Datos obtenidos vía HenrikDev API (100% remoto, cero archivos locales).",
            "filters": {
                "mode": norm_mode,
                "mode_label": MODE_LABELS.get(norm_mode, norm_mode.title()),
                "act": selected_act,
                "act_label": selected_act_label,
            },
            "acts": acts,
            "player": {
                "puuid": puuid,
                "name": disp_name,
                "tag": disp_tag,
                "riot_id": f"{disp_name}#{disp_tag}",
                "region": actual_region.upper(),
                "level": int(acc.get("account_level", 0) or 0),
                "card_small": card_small,
                "card_wide": card_wide,
            },
            "rank": {
                "current_tier": curr_tier_obj,
                "rr": curr_rr,
                "last_rr_change": last_change,
                "peak_tier": self.assets.get_tier(peak_tier_num),
                "peak_season": peak_season,
                "act_wins": act_summary["act_wins"],
                "act_losses": act_summary["act_losses"],
                "act_games": act_summary["act_games"],
                "act_winrate": act_summary["act_winrate"],
                "selected_act_label": selected_act_label,
                "selected_act_tier": act_summary["selected_act_tier"],
            },
            "kpis": {
                "winrate": display_winrate,
                "winrate_subtitle": winrate_sub,
                "kd": round(total_k / max(1, total_d), 2) if n_m else 0.0,
                "acs": round(total_score / max(1, total_rounds)) if n_m else 0,
                "hs_pct": round((total_head / hits_all) * 100, 1) if hits_all else 0.0,
                "adr": round(total_dmg / max(1, total_rounds)) if total_rounds else 0,
                "dda_r": 0,
                "matches_analyzed": n_m,
                "total_matches_unfiltered_by_act": total_available_for_mode,
                "hit_distribution": {
                    "head": round((total_head / hits_all) * 100) if hits_all else 0,
                    "body": round((total_body / hits_all) * 100) if hits_all else 0,
                    "leg": round((total_leg / hits_all) * 100) if hits_all else 0,
                },
            },
            "rr_trend": rr_trend,
            "top_agents": [
                {
                    "uuid": ag["uuid"], "name": ag["name"], "role": ag["role"], "icon": ag["icon"],
                    "matches": ag["matches"], "wins": ag["wins"],
                    "winrate": round((ag["wins"] / ag["matches"]) * 100),
                    "kd": round(ag["kills"] / max(1, ag["deaths"]), 2),
                    "acs": round(ag["score"] / max(1, ag["rounds"])),
                    "hs_pct": round((ag["head"] / ag["hits"]) * 100) if ag["hits"] else 0,
                }
                for ag in sorted(agent_agg.values(), key=lambda x: (x["matches"], x["wins"]), reverse=True)[:5]
            ],
            "best_maps": [
                {
                    "uuid": mp["uuid"], "name": mp["name"], "splash": mp["splash"],
                    "matches": mp["matches"], "wins": mp["wins"],
                    "winrate": round((mp["wins"] / mp["matches"]) * 100),
                    "kd": round(mp["kills"] / max(1, mp["deaths"]), 2),
                }
                for mp in sorted(map_agg.values(), key=lambda x: (x["matches"], x["wins"]), reverse=True)[:5]
            ],
            "matches": matches_out,
        }
