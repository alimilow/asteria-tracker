"""Automated verification suite for Asteria Tracker."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from asteria.assets_service import AssetsService, get_live_mode_meta
from asteria.config import add_recent_search, get_resource_root, load_settings, save_settings, update_settings
from asteria.demo_data import get_demo_live, get_demo_profile, get_demo_search_player
from asteria.henrik_client import HenrikApiError, HenrikClient
from asteria.icon_gen import encode_ico, encode_png, ensure_assets_icons, render_asteria_rgba
from asteria.riot_client import (
    REGION_TO_SHARD,
    RiotLocalClient,
    RoundTimelineTracker,
    build_profile_from_riot_matches,
    extract_peak_tier,
    format_pod_location,
    parse_lockfile_text,
    parse_presence_payload,
)
from asteria.server import AsteriaBackend, AsteriaServer


class TestConfig(unittest.TestCase):
    def test_save_load_update_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            defaults = load_settings(sp)
            self.assertEqual(defaults["theme_mode"], "dark")
            self.assertEqual(defaults["color_scheme"], "monochrome")
            self.assertEqual(defaults["language"], "es")
            self.assertTrue(defaults["riot_sync_enabled"])
            self.assertTrue(defaults["reveal_hidden_names"])

            saved = save_settings({"theme_mode": "light", "demo_rank_tier": 27, "region": "latam", "riot_sync_enabled": False, "reveal_hidden_names": False}, sp)
            self.assertEqual(saved["theme_mode"], "light")
            self.assertEqual(saved["demo_rank_tier"], 27)
            self.assertTrue(saved["riot_sync_enabled"])  # Always-on live detection cannot be disabled
            self.assertFalse(saved["reveal_hidden_names"])

            toggled_back = update_settings({"reveal_hidden_names": True}, sp)
            self.assertTrue(toggled_back["reveal_hidden_names"])

            patched = update_settings({"language": "en", "color_scheme": "accent", "seed_color": "#3EB4C9"}, sp)
            self.assertEqual(patched["language"], "en")
            self.assertEqual(patched["color_scheme"], "accent")
            self.assertEqual(patched["seed_color"], "#3EB4C9")

            fallback = update_settings({"language": "fr", "color_scheme": "unknown"}, sp)
            self.assertEqual(fallback["language"], "es")
            self.assertEqual(fallback["color_scheme"], "monochrome")

            add_recent_search("Asteria#VAL", "LATAM", {"name": "Inmortal 3", "small_icon": "https://x"}, sp)
            add_recent_search("asteria#val", "LATAM", {"name": "Radiante", "small_icon": "https://y"}, sp)
            loaded = load_settings(sp)
            self.assertEqual(len(loaded["recent_searches"]), 1)
            self.assertEqual(loaded["recent_searches"][0]["tier_name"], "Radiante")

    def test_get_resource_root_source_and_frozen(self) -> None:
        expected_root = Path(__file__).resolve().parent.parent
        self.assertEqual(get_resource_root(), expected_root)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "_MEIPASS", tmp, create=True):
                self.assertEqual(get_resource_root(), Path(tmp))


class TestRiotParsingHelpers(unittest.TestCase):
    def test_lockfile_parsing(self) -> None:
        parsed = parse_lockfile_text("Riot Client:12345:58268:secretPass99:https")
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.name, "Riot Client")
        self.assertEqual(parsed.pid, 12345)
        self.assertEqual(parsed.port, 58268)
        self.assertEqual(parsed.password, "secretPass99")
        self.assertEqual(parsed.protocol, "https")

        self.assertIsNone(parse_lockfile_text(""))
        self.assertIsNone(parse_lockfile_text("bad:notint:58268:pw:https"))
        self.assertIsNone(parse_lockfile_text("only:three:parts"))

    def test_region_to_shard_mapping(self) -> None:
        self.assertEqual(REGION_TO_SHARD["latam"], "na")
        self.assertEqual(REGION_TO_SHARD["br"], "na")
        self.assertEqual(REGION_TO_SHARD["na"], "na")
        self.assertEqual(REGION_TO_SHARD["eu"], "eu")
        self.assertEqual(REGION_TO_SHARD["ap"], "ap")
        self.assertEqual(REGION_TO_SHARD["kr"], "kr")

    def test_presence_payload_nested_and_flat(self) -> None:
        nested = {
            "matchPresenceData": {
                "sessionLoopState": "INGAME",
                "matchMap": "/Game/Maps/Rook/Rook",
                "queueId": "competitive",
            },
            "partyPresenceData": {
                "partyId": "party-abc",
                "partySize": 2,
                "partyOwnerMatchScoreAllyTeam": 10,
                "partyOwnerMatchScoreEnemyTeam": 5,
            },
            "accountLevel": 224,
        }
        b64_nested = base64.b64encode(json.dumps(nested).encode("utf-8")).decode("ascii")
        res_nested = parse_presence_payload(b64_nested)
        self.assertEqual(res_nested["session_loop_state"], "INGAME")
        self.assertEqual(res_nested["match_map"], "/Game/Maps/Rook/Rook")
        self.assertEqual(res_nested["ally_score"], 10)
        self.assertEqual(res_nested["enemy_score"], 5)
        self.assertEqual(res_nested["party_id"], "party-abc")
        self.assertEqual(res_nested["party_size"], 2)

        flat = {
            "sessionLoopState": "PREGAME",
            "matchMap": "/Game/Maps/Triad/Triad",
            "queueId": "unrated",
            "partyOwnerMatchScoreAllyTeam": 0,
            "partyOwnerMatchScoreEnemyTeam": 0,
            "accountLevel": 150,
        }
        b64_flat = base64.b64encode(json.dumps(flat).encode("utf-8")).decode("ascii")
        res_flat = parse_presence_payload(b64_flat)
        self.assertEqual(res_flat["session_loop_state"], "PREGAME")
        self.assertEqual(res_flat["match_map"], "/Game/Maps/Triad/Triad")
        self.assertEqual(res_flat["account_level"], 150)

    def test_extract_peak_tier_uses_wins_by_tier(self) -> None:
        mmr_json = {
            "QueueSkills": {
                "competitive": {
                    "SeasonalInfoBySeasonID": {
                        "old-season": {
                            "CompetitiveTier": 21,
                            "WinsByTier": {"21": 4, "24": 2, "27": 1},
                        },
                        "curr-season": {
                            "CompetitiveTier": 22,
                            "RankedRating": 64,
                            "NumberOfWinsWithPlacements": 15,
                            "NumberOfGames": 25,
                            "WinsByTier": {"22": 10},
                        },
                    }
                }
            }
        }
        extracted = extract_peak_tier(mmr_json, current_season_id="curr-season")
        self.assertEqual(extracted["current_tier"], 22)
        self.assertEqual(extracted["rr"], 64)
        self.assertEqual(extracted["peak_tier"], 27)
        self.assertEqual(extracted["peak_season_id"], "old-season")
        self.assertEqual(extracted["act_wins"], 15)
        self.assertEqual(extracted["act_losses"], 10)
        self.assertEqual(extracted["act_winrate"], 60)

    def test_pod_location_and_round_tracker(self) -> None:
        self.assertEqual(format_pod_location("aresriot.aws-mex1-prod.latam-gp-mexico-1"), "Ciudad de México")
        self.assertEqual(format_pod_location("aresriot.aws-usw2-prod.na-gp-miami-1"), "Miami")
        self.assertEqual(format_pod_location("aresriot.aws-sae1-prod.latam-gp-santiago-1"), "Santiago")
        self.assertEqual(format_pod_location("aresriot.aws-euc1-prod.eu-gp-frankfurt-1"), "Fráncfort")
        self.assertEqual(format_pod_location("aresriot.aws-apse1-prod.ap-gp-singapore-1"), "Singapur")

        tracker = RoundTimelineTracker()
        r1 = tracker.update("m1", 1, 0)
        r2 = tracker.update("m1", 1, 1)
        r3 = tracker.update("m1", 2, 1)
        self.assertEqual([x["winner"] for x in r3], ["ally", "enemy", "ally"])
        self.assertEqual(len(r1), 1)
        self.assertEqual(len(r2), 2)
        r_new = tracker.update("m2", 0, 1)
        self.assertEqual(r_new, [{"round": 1, "winner": "enemy"}])


class TestDemoAssetsIconsAndServer(unittest.TestCase):
    def test_demo_payloads_have_real_media_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            ingame = get_demo_live("ingame", 26, assets)
            self.assertEqual(ingame["state"], "INGAME")
            self.assertEqual(len(ingame["ally_team"]), 5)
            self.assertEqual(len(ingame["enemy_team"]), 5)
            self.assertTrue(ingame["map"]["splash"].startswith("https://media.valorant-api.com/"))
            self.assertTrue(ingame["ally_team"][0]["current_tier"]["large_icon"].startswith("https://media.valorant-api.com/"))

            pregame = get_demo_live("pregame", 24, assets)
            self.assertEqual(pregame["state"], "PREGAME")
            self.assertEqual(len(pregame["ally_team"]), 5)
            self.assertEqual(pregame["enemy_team"], [])

            menus = get_demo_live("menus", 24, assets)
            self.assertEqual(menus["state"], "MENUS")

            prof = get_demo_profile(26, assets)
            self.assertEqual(len(prof["matches"]), 7)
            self.assertEqual(len(get_demo_profile(26, assets, act="all")["matches"]), 12)
            self.assertGreater(len(prof["top_agents"]), 0)
            self.assertGreater(len(prof["rr_trend"]), 0)
            for rr_pt in prof["rr_trend"]:
                self.assertTrue(rr_pt["map"])
                self.assertTrue(rr_pt["score"])
                self.assertTrue(rr_pt["tier_name"])
                self.assertIn("delta", rr_pt)
                self.assertIn("rr", rr_pt)

            search = get_demo_search_player("TenZ", "SEN", "na", assets)
            self.assertEqual(search["player"]["riot_id"], "TenZ#SEN")

    def test_icon_generator_headers(self) -> None:
        rgba = render_asteria_rgba(64)
        png = encode_png(rgba, 64, 64)
        ico = encode_ico((256, 32, 16))
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(ico.startswith(b"\x00\x00\x01\x00"))
        # Verify 256px frame is PNG and <=128px frames are standard 32-bit DIB/BMP (header size 40)
        import struct
        count = struct.unpack_from("<H", ico, 4)[0]
        self.assertEqual(count, 3)
        for idx, expected_s in enumerate((256, 32, 16)):
            w, h, _, _, _, bpp, size_bytes, offset = struct.unpack_from("<BBBBHHII", ico, 6 + idx * 16)
            self.assertEqual(bpp, 32)
            frame = ico[offset:offset + size_bytes]
            if expected_s >= 256:
                self.assertEqual((w, h), (0, 0))
                self.assertTrue(frame.startswith(b"\x89PNG\r\n\x1a\n"))
            else:
                self.assertEqual((w, h), (expected_s, expected_s))
                bi_size, bi_w, bi_h, bi_planes, bi_bpp = struct.unpack_from("<IiiHH", frame, 0)
                self.assertEqual((bi_size, bi_w, bi_h, bi_planes, bi_bpp), (40, expected_s, expected_s * 2, 1, 32))

        pixels = [rgba[i:i + 4] for i in range(0, len(rgba), 4)]
        has_dark_bg = any(p[3] > 200 and p[0] < 40 and p[1] < 40 and p[2] < 45 for p in pixels)
        has_transparent_bg = pixels[0][3] == 0 and pixels[-1][3] == 0
        has_bright_fg = any(p[3] > 200 and p[0] > 230 and p[1] > 230 and p[2] > 230 for p in pixels)
        has_blue_star = any(p[3] > 200 and p[2] > 220 and (p[2] - p[0]) > 100 for p in pixels)
        self.assertFalse(has_dark_bg)
        self.assertTrue(has_transparent_bg)
        self.assertTrue(has_bright_fg)
        self.assertTrue(has_blue_star)

        assets_dir = Path(__file__).resolve().parent.parent / "web" / "assets"
        svg_path = assets_dir / "asteria-logo.svg"
        mark_path = assets_dir / "asteria-mark.svg"
        self.assertTrue(svg_path.exists())
        self.assertTrue(mark_path.exists())
        svg_text = svg_path.read_text(encoding="utf-8")
        mark_text = mark_path.read_text(encoding="utf-8")
        for text in (svg_text, mark_text):
            self.assertIn("<svg", text)
            self.assertNotIn("<rect", text)
            self.assertIn("M 256 71.4 L 290.1 134.4", text)
            self.assertIn("M 305.2 162.3 L 434.3 400.7", text)
            self.assertIn("#5A89FE", text)

        with tempfile.TemporaryDirectory() as tmp:
            ico_p, png_p = ensure_assets_icons(tmp)
            self.assertTrue(ico_p.exists())
            self.assertTrue(png_p.exists())

    def test_http_server_endpoints_and_no_secret_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            backend = AsteriaBackend(settings_path=sp)
            server = AsteriaServer(backend=backend, port=0)
            server.start()
            try:
                with patch.object(backend.riot, "read_lockfile", return_value=None):
                    for ep in (
                        "/",
                        "/favicon.ico",
                        "/assets/asteria-logo.svg",
                        "/assets/asteria-mark.svg",
                        "/assets/asteria-icon.png",
                        "/assets/asteria.ico",
                        "/styles/tokens.css",
                        "/styles/asteria-ui.css",
                        "/styles/app.css",
                        "/js/theme-engine.js",
                        "/js/i18n.js",
                        "/js/app.js",
                        "/api/bootstrap",
                        "/api/live",
                        "/api/profile",
                        "/api/search?name=Asteria&tag=VAL&region=latam",
                    ):
                        with urllib.request.urlopen(f"{server.base_url}{ep}", timeout=8) as r:
                            self.assertEqual(r.status, 200)
                            raw_bytes = r.read()
                            if ep.startswith("/api/"):
                                json.loads(raw_bytes.decode("utf-8"))
                            elif ep.endswith(".ico"):
                                self.assertTrue(raw_bytes.startswith(b"\x00\x00\x01\x00"))
                            elif ep.endswith(".png"):
                                self.assertTrue(raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

                    with urllib.request.urlopen(f"{server.base_url}/api/diagnostics", timeout=8) as r:
                        diag_text = r.read().decode("utf-8")
                        diag = json.loads(diag_text)
                        self.assertIn("vanguard_safety", diag)
                        for forbidden in ("access_token", "accessToken", "entitlement_token", "password"):
                            self.assertNotIn(forbidden, diag_text)

                    req = urllib.request.Request(
                        f"{server.base_url}/api/settings",
                        data=json.dumps({"theme_mode": "light", "demo_rank_tier": 21}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=8) as r:
                        self.assertEqual(r.status, 200)
                        res = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(res["settings"]["theme_mode"], "light")
                        self.assertEqual(res["settings"]["demo_rank_tier"], 21)
            finally:
                server.stop()


class TestHenrikClient(unittest.TestCase):
    def test_henrik_lookup_handles_v2_string_card_and_v3_mmr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            client = HenrikClient(assets)

            def fake_get(path: str, api_key: str) -> dict:
                if path == "/valorant/v2/account/Boyo/tired":
                    return {
                        "status": 200,
                        "data": {
                            "puuid": "puuid-boyo",
                            "region": "na",
                            "account_level": 195,
                            "name": "Boyo",
                            "tag": "tired",
                            "card": "910ace70-4d3b-3c53-2c55-5f9fa179caa8",
                        },
                    }
                if path == "/valorant/v3/mmr/na/pc/Boyo/tired":
                    return {
                        "status": 200,
                        "data": {
                            "current": {"tier": {"id": 24, "name": "Immortal 1"}, "rr": 42, "last_change": 19},
                            "peak": {"tier": {"id": 25, "name": "Immortal 2"}, "season": {"short": "e11a2"}},
                            "seasonal": [
                                {"wins": 10, "games": 20},
                                {"wins": 45, "games": 89},
                            ],
                        },
                    }
                if path == "/valorant/v1/mmr-history/na/Boyo/tired":
                    return {
                        "status": 200,
                        "data": [
                            {"match_id": "m-ok", "ranking_in_tier": 42, "mmr_change_to_last_game": 19, "currenttier": 24},
                            "unexpected-string-item",
                        ],
                    }
                if path == "/valorant/v3/matches/na/Boyo/tired?size=10":
                    return {
                        "status": 200,
                        "data": [
                            {"is_available": False, "metadata": {}},
                            {
                                "is_available": True,
                                "metadata": {
                                    "matchid": "m-ok",
                                    "mode": "Competitive",
                                    "map": "Lotus",
                                    "rounds_played": 20,
                                    "game_start_patched": "2026-11-24",
                                },
                                "players": {
                                    "all_players": [
                                        {
                                            "puuid": "puuid-boyo",
                                            "name": "Boyo",
                                            "tag": "tired",
                                            "team": "Blue",
                                            "character": "Clove",
                                            "damage_made": 3100,
                                            "stats": {
                                                "kills": 20,
                                                "deaths": 12,
                                                "assists": 7,
                                                "score": 5200,
                                                "headshots": 14,
                                                "bodyshots": 30,
                                                "legshots": 6,
                                            },
                                        }
                                    ]
                                },
                                "teams": {"blue": {"has_won": True, "rounds_won": 13, "rounds_lost": 7}},
                            },
                        ],
                    }
                raise HenrikApiError(f"Unexpected path {path}")

            with patch.object(client, "_get", side_effect=fake_get):
                profile = client.lookup_player("Boyo", "tired", "latam", "fake-key")

            self.assertEqual(profile["player"]["riot_id"], "Boyo#tired")
            self.assertEqual(
                profile["player"]["card_small"],
                "https://media.valorant-api.com/playercards/910ace70-4d3b-3c53-2c55-5f9fa179caa8/smallart.png",
            )
            self.assertEqual(
                profile["player"]["card_wide"],
                "https://media.valorant-api.com/playercards/910ace70-4d3b-3c53-2c55-5f9fa179caa8/wideart.png",
            )
            self.assertEqual(profile["rank"]["current_tier"]["tier"], 24)
            self.assertEqual(profile["rank"]["rr"], 42)
            self.assertEqual(profile["rank"]["peak_tier"]["tier"], 25)
            self.assertEqual(profile["rank"]["peak_season"], "Ep 11 · Acto 2")
            self.assertEqual(profile["rank"]["act_wins"], 45)
            self.assertEqual(profile["rank"]["act_games"], 89)
            self.assertEqual(len(profile["matches"]), 1)
            self.assertEqual(profile["matches"][0]["rr_change"], 19)
            self.assertEqual(profile["matches"][0]["map"]["name"], "Lotus")
            self.assertEqual(len(profile["rr_trend"]), 1)
            self.assertEqual(profile["rr_trend"][0]["map"], "Lotus")
            self.assertEqual(profile["rr_trend"][0]["delta"], 19)
            self.assertEqual(profile["rr_trend"][0]["score"], "13 - 7")

    def test_henrik_mode_act_filtering_cache_and_deathmatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            client = HenrikClient(assets)
            act6 = "d816f426-48ea-f052-117f-9697a155b319"
            act5 = "8102cd81-43a0-d0d7-bd59-47b8fe9bed1b"
            calls: list[str] = []

            def fake_get(path: str, api_key: str) -> dict:
                calls.append(path)
                if path == "/valorant/v2/account/Boyo/tired":
                    return {"status": 200, "data": {"puuid": "p1", "region": "na", "name": "Boyo", "tag": "tired", "card": ""}}
                if path == "/valorant/v3/mmr/na/pc/Boyo/tired":
                    return {
                        "status": 200,
                        "data": {
                            "current": {"tier": {"id": 24}, "rr": 10, "last_change": 15},
                            "peak": {"tier": {"id": 24}, "season": {"id": act6, "short": "e11a6"}},
                            "seasonal": [
                                {"season": {"id": act5, "short": "e11a5"}, "wins": 50, "games": 100, "end_tier": {"id": 23}},
                                {"season": {"id": act6, "short": "e11a6"}, "wins": 30, "games": 40, "end_tier": {"id": 24}},
                            ],
                        },
                    }
                if path == "/valorant/v1/mmr-history/na/Boyo/tired":
                    return {"status": 200, "data": []}
                if path == "/valorant/v3/matches/na/Boyo/tired?size=10":
                    return {
                        "status": 200,
                        "data": [
                            {
                                "is_available": True,
                                "metadata": {"matchid": "m6", "mode_id": "competitive", "season_id": act6, "map": "Lotus", "rounds_played": 20},
                                "players": {"all_players": [{"puuid": "p1", "team": "Blue", "character": "Clove", "stats": {"kills": 20, "deaths": 10, "assists": 4, "score": 5000}}]},
                                "teams": {"blue": {"has_won": True, "rounds_won": 13, "rounds_lost": 7}},
                            },
                            {
                                "is_available": True,
                                "metadata": {"matchid": "m5", "mode_id": "competitive", "season_id": act5, "map": "Ascent", "rounds_played": 22},
                                "players": {"all_players": [{"puuid": "p1", "team": "Red", "character": "Fade", "stats": {"kills": 15, "deaths": 15, "assists": 5, "score": 4000}}]},
                                "teams": {"red": {"has_won": False, "rounds_won": 9, "rounds_lost": 13}},
                            },
                        ],
                    }
                if path == "/valorant/v3/matches/na/Boyo/tired?size=10&mode=deathmatch":
                    return {
                        "status": 200,
                        "data": [
                            {
                                "is_available": True,
                                "metadata": {"matchid": "dm1", "mode_id": "deathmatch", "season_id": act6, "map": "Bind"},
                                "players": {
                                    "all_players": [
                                        {"puuid": "p1", "team": "", "character": "Reyna", "stats": {"kills": 40, "deaths": 18, "assists": 2, "score": 4200}},
                                        {"puuid": "p2", "team": "", "character": "Jett", "stats": {"kills": 32, "deaths": 20, "assists": 1, "score": 3300}},
                                    ]
                                },
                                "teams": None,
                            }
                        ],
                    }
                raise HenrikApiError(f"Unexpected path {path}")

            with patch.object(client, "_get", side_effect=fake_get):
                # 1. Default latest act (act6: 30/40 = 75.0%)
                p_act6 = client.lookup_player("Boyo", "tired", "latam", "key1", mode="all", act="latest")
                self.assertEqual(p_act6["rank"]["act_winrate"], 75.0)
                self.assertEqual(p_act6["kpis"]["winrate"], 75.0)
                self.assertEqual([m["match_id"] for m in p_act6["matches"]], ["m6"])
                base_calls = len(calls)

                # 2. Switch to act5 (50/100 = 50.0%) -> 0 extra HTTP calls (cached!)
                p_act5 = client.lookup_player("Boyo", "tired", "latam", "key1", mode="all", act=act5)
                self.assertEqual(len(calls), base_calls)
                self.assertEqual(p_act5["rank"]["act_winrate"], 50.0)
                self.assertEqual(p_act5["kpis"]["winrate"], 50.0)
                self.assertEqual([m["match_id"] for m in p_act5["matches"]], ["m5"])

                # 3. Switch to all acts (80/140 = 57.1%) -> 0 extra HTTP calls
                p_all = client.lookup_player("Boyo", "tired", "latam", "key1", mode="all", act="all")
                self.assertEqual(len(calls), base_calls)
                self.assertEqual(p_all["rank"]["act_winrate"], 57.1)
                self.assertEqual(p_all["kpis"]["winrate"], 57.1)
                self.assertEqual(len(p_all["matches"]), 2)

                # 4. Switch to deathmatch -> ONLY 1 extra HTTP call for matches
                p_dm = client.lookup_player("Boyo", "tired", "latam", "key1", mode="deathmatch", act=act6)
                self.assertEqual(len(calls), base_calls + 1)
                self.assertEqual(len(p_dm["matches"]), 1)
                self.assertEqual(p_dm["matches"][0]["result"], "W")
                self.assertEqual(p_dm["kpis"]["winrate"], 100.0)

    def test_demo_and_server_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            p_swift = get_demo_profile(26, assets, mode="swiftplay", act="all")
            self.assertTrue(all(m["mode_id"] == "swiftplay" for m in p_swift["matches"]))
            self.assertGreater(len(p_swift["acts"]), 1)

            s_comp = get_demo_search_player("Asteria", "VAL", "latam", assets, mode="competitive", act="all")
            self.assertTrue(all(m["mode_id"] == "competitive" for m in s_comp["matches"]))

            sp = Path(tmp) / "settings.json"
            backend = AsteriaBackend(settings_path=sp)
            server = AsteriaServer(backend=backend, port=0)
            server.start()
            try:
                with patch.object(backend.riot, "read_lockfile", return_value=None):
                    for ep in (
                        "/api/search?name=Asteria&tag=VAL&region=latam&mode=competitive&act=all",
                        "/api/profile?mode=swiftplay&act=all",
                    ):
                        with urllib.request.urlopen(f"{server.base_url}{ep}", timeout=8) as r:
                            self.assertEqual(r.status, 200)
                            data = json.loads(r.read().decode("utf-8"))
                            self.assertIn("filters", data)
                            self.assertIn("acts", data)
            finally:
                server.stop()


class TestLiveModesAndScoreboards(unittest.TestCase):
    def test_get_live_mode_meta_layouts_and_rules(self) -> None:
        dm = get_live_mode_meta("deathmatch")
        self.assertEqual(dm["layout"], "ffa")
        self.assertFalse(dm["has_sides"])
        self.assertFalse(dm["has_rounds"])

        tdm = get_live_mode_meta("hurm")
        self.assertEqual(tdm["layout"], "tdm")
        self.assertFalse(tdm["has_sides"])
        self.assertEqual(tdm["win_target"], 100)

        swift = get_live_mode_meta("swiftplay")
        self.assertEqual(swift["layout"], "rounds")
        self.assertEqual(swift["halftime_round"], 4)
        self.assertEqual(swift["max_reg_rounds"], 8)

        spike = get_live_mode_meta("spikerush")
        self.assertEqual(spike["halftime_round"], 3)
        self.assertEqual(spike["max_reg_rounds"], 7)

        for q in ("competitive", "premier"):
            meta = get_live_mode_meta(q)
            self.assertEqual(meta["layout"], "rounds")
            self.assertEqual(meta["halftime_round"], 12)
            self.assertEqual(meta["max_reg_rounds"], 24)

    def test_riot_core_game_deathmatch_ffa_and_swiftplay_halftime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p0"}

            dm_players = [
                {
                    "Subject": f"p{i}",
                    "TeamID": f"Team{i}",
                    "CharacterID": "add6443a-41bd-e414-f6ad-e58d267f4e95",
                    "PlayerIdentity": {"AccountLevel": 100 + i, "Incognito": False},
                }
                for i in range(12)
            ]
            enriched_dm = {
                f"p{i}": {"name": f"Player{i}", "tag": "VAL", "current_tier": 15 + (i % 6), "rr": 50, "peak_tier": 18, "act_wins": 5, "act_losses": 5, "act_games": 10, "act_winrate": 50, "form": []}
                for i in range(12)
            }
            dm_match = {
                "MatchID": "dm-live-1",
                "MapID": "/Game/Maps/Duality/Duality",
                "ModeID": "/Game/GameModes/Deathmatch/DeathmatchGameMode.DeathmatchGameMode_C",
                "GamePodID": "aresriot.aws-mex1-prod.latam-gp-mexico-1",
                "MatchmakingData": {"QueueID": "deathmatch"},
                "Players": dm_players,
            }
            with patch.object(rc, "_enrich_players", return_value=enriched_dm):
                dm_payload = rc._build_core_game_payload(dm_match, "p0", "na", auth, {"ally_score": 0, "enemy_score": 0}, {})
            self.assertEqual(dm_payload["mode_meta"]["layout"], "ffa")
            self.assertEqual(len(dm_payload["ally_team"]), 12)
            self.assertEqual(dm_payload["enemy_team"], [])
            self.assertEqual(dm_payload["ally_side"], "")
            self.assertEqual(dm_payload["score"]["rounds"], [])

            sw_players = [
                {
                    "Subject": f"s{i}",
                    "TeamID": "Red" if i < 5 else "Blue",
                    "CharacterID": "add6443a-41bd-e414-f6ad-e58d267f4e95",
                    "PlayerIdentity": {"AccountLevel": 100, "Incognito": False},
                }
                for i in range(10)
            ]
            enriched_sw = {f"s{i}": {"name": f"S{i}", "tag": "VAL", "current_tier": 18, "rr": 20, "peak_tier": 18, "act_wins": 1, "act_losses": 1, "act_games": 2, "act_winrate": 50, "form": []} for i in range(10)}
            sw_match = {
                "MatchID": "sw-live-1",
                "MapID": "/Game/Maps/Ascent/Ascent",
                "MatchmakingData": {"QueueID": "swiftplay"},
                "Players": sw_players,
            }
            with patch.object(rc, "_enrich_players", return_value=enriched_sw):
                sw_before = rc._build_core_game_payload(sw_match, "s0", "na", auth, {"ally_score": 2, "enemy_score": 1}, {})
                sw_after = rc._build_core_game_payload(sw_match, "s0", "na", auth, {"ally_score": 3, "enemy_score": 1}, {})
            self.assertEqual(sw_before["ally_side"], "Attack")
            self.assertEqual(sw_after["ally_side"], "Defense")

    def test_demo_deathmatch_and_scoreboards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            dm_live = get_demo_live("deathmatch", 24, assets)
            self.assertEqual(dm_live["mode_meta"]["layout"], "ffa")
            self.assertEqual(len(dm_live["ally_team"]), 12)
            self.assertEqual(dm_live["enemy_team"], [])

            prof = get_demo_profile(26, assets, mode="all", act="all")
            comp_match = next(m for m in prof["matches"] if m["mode_id"] == "competitive")
            dm_match = next(m for m in prof["matches"] if m["mode_id"] == "deathmatch")
            self.assertEqual(comp_match["scoreboard"]["layout"], "teams")
            self.assertEqual(len(comp_match["scoreboard"]["ally_players"]), 5)
            self.assertEqual(len(comp_match["scoreboard"]["enemy_players"]), 5)
            self.assertEqual(dm_match["scoreboard"]["layout"], "ffa")
            self.assertEqual(len(dm_match["scoreboard"]["ally_players"]), 12)

            # Verify RiotLocalClient build_profile_from_riot_matches emits full scoreboard, uses resolved_names, and enriches rr_trend
            detail = {
                "matchInfo": {
                    "matchId": "rm1",
                    "queueID": "competitive",
                    "seasonId": "d816f426-48ea-f052-117f-9697a155b319",
                    "mapId": "/Game/Maps/Ascent/Ascent",
                    "gameStartMillis": 1795560000000,
                    "gameLengthMillis": 1800000,
                },
                "players": [
                    {
                        "subject": f"u{i}",
                        "gameName": "" if i == 1 else f"User{i}",
                        "tagLine": "" if i == 1 else "LAT",
                        "teamId": "Blue" if i < 5 else "Red",
                        "characterId": "add6443a-41bd-e414-f6ad-e58d267f4e95",
                        "competitiveTier": 21,
                        "accountLevel": 150,
                        "stats": {"kills": 15 + i, "deaths": 10, "assists": 4, "score": 3000 + i * 100},
                    }
                    for i in range(10)
                ],
                "teams": [
                    {"teamId": "Blue", "roundsWon": 13, "roundsLost": 7, "won": True},
                    {"teamId": "Red", "roundsWon": 7, "roundsLost": 13, "won": False},
                ],
                "roundResults": [],
            }
            riot_prof = build_profile_from_riot_matches(
                puuid="u0",
                name="User0",
                tag="LAT",
                region="latam",
                mmr_summary={"current_tier": 21, "peak_tier": 22, "rr": 50, "seasonal_list": []},
                rr_trend=[{"label": "P1", "match_id": "rm1", "rr": 50, "delta": 21, "tier": 21, "season_id": "d816f426-48ea-f052-117f-9697a155b319", "result": "W"}],
                rr_by_match={},
                match_details=[detail],
                assets=assets,
                mode="competitive",
                act="all",
                resolved_names={"u1": ("ResolvedOne", "MEX")},
            )
            sb = riot_prof["matches"][0]["scoreboard"]
            self.assertEqual(sb["layout"], "teams")
            self.assertEqual(len(sb["ally_players"]), 5)
            self.assertEqual(len(sb["enemy_players"]), 5)
            self.assertIn("tier", sb["ally_players"][0])
            self.assertIn("agent", sb["ally_players"][0])
            self.assertTrue(riot_prof["matches"][0]["duration_label"])
            resolved_row = next(r for r in sb["ally_players"] if r["puuid"] == "u1")
            self.assertEqual(resolved_row["riot_id"], "ResolvedOne#MEX")
            self.assertEqual(riot_prof["rr_trend"][0]["map"], "Ascent")
            self.assertEqual(riot_prof["rr_trend"][0]["score"], "13 - 7")

    def test_party_detection_own_party_and_enemy_recent_matches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "a0"}

            players = [
                {
                    "Subject": f"a{i}",
                    "TeamID": "Blue",
                    "CharacterID": "add6443a-41bd-e414-f6ad-e58d267f4e95",
                    "PlayerIdentity": {"AccountLevel": 100 + i, "Incognito": False},
                }
                for i in range(5)
            ] + [
                {
                    "Subject": f"e{i}",
                    "TeamID": "Red",
                    "CharacterID": "add6443a-41bd-e414-f6ad-e58d267f4e95",
                    "PlayerIdentity": {"AccountLevel": 200 + i, "Incognito": False},
                }
                for i in range(5)
            ]

            def mk_enr(name: str, recent: list[dict[str, str]]) -> dict:
                return {
                    "name": name,
                    "tag": "VAL",
                    "current_tier": 21,
                    "rr": 50,
                    "peak_tier": 22,
                    "act_wins": 10,
                    "act_losses": 8,
                    "act_games": 18,
                    "act_winrate": 56,
                    "form": [],
                    "recent_matches": recent,
                }

            enriched = {
                "a0": mk_enr("SelfUser", [{"match_id": "x0", "result": "W"}]),
                "a1": mk_enr("AllyFriend", [{"match_id": "x1", "result": "L"}]),
                "a2": mk_enr("AllySolo", [{"match_id": "shared-opp-1", "result": "W"}, {"match_id": "shared-opp-2", "result": "W"}]),
                "a3": mk_enr("AllyThree", []),
                "a4": mk_enr("AllyFour", []),
                "e0": mk_enr("EnemyDuoA", [{"match_id": "em1", "result": "W"}, {"match_id": "em2", "result": "L"}]),
                "e1": mk_enr("EnemyDuoB", [{"match_id": "em1", "result": "W"}, {"match_id": "em2", "result": "L"}]),
                "e2": mk_enr("EnemyLikelyA", [{"match_id": "em3", "result": "W"}]),
                "e3": mk_enr("EnemyLikelyB", [{"match_id": "em3", "result": "W"}]),
                "e4": mk_enr("EnemySolo", [{"match_id": "shared-opp-1", "result": "W"}, {"match_id": "shared-opp-2", "result": "W"}]),
            }
            cg_match = {
                "MatchID": "party-cg-1",
                "MapID": "/Game/Maps/Ascent/Ascent",
                "GamePodID": "aresriot.aws-mex1-prod.latam-gp-mexico-1",
                "MatchmakingData": {"QueueID": "competitive"},
                "Players": players,
            }
            with patch.object(rc, "_enrich_players", return_value=enriched):
                payload = rc._build_core_game_payload(
                    cg_match,
                    "a0",
                    "na",
                    auth,
                    {"ally_score": 4, "enemy_score": 3},
                    {},
                    own_party_puuids={"a0", "a1"},
                )

            by_puuid = {r["puuid"]: r for r in payload["ally_team"] + payload["enemy_team"]}
            self.assertTrue(by_puuid["a0"]["is_own_party"])
            self.assertTrue(by_puuid["a1"]["is_own_party"])
            self.assertEqual(by_puuid["a0"]["party_group"], 1)
            self.assertEqual(by_puuid["a0"]["party_confidence"], "confirmed")
            self.assertEqual(by_puuid["a0"]["party_size"], 2)
            self.assertEqual(by_puuid["a0"]["party_members"], ["AllyFriend#VAL"])

            self.assertFalse(by_puuid["e0"]["is_own_party"])
            self.assertEqual(by_puuid["e0"]["party_group"], by_puuid["e1"]["party_group"])
            self.assertGreater(by_puuid["e0"]["party_group"], 1)
            self.assertEqual(by_puuid["e0"]["party_confidence"], "confirmed")
            self.assertEqual(by_puuid["e0"]["party_members"], ["EnemyDuoB#VAL"])

            self.assertEqual(by_puuid["e2"]["party_group"], by_puuid["e3"]["party_group"])
            self.assertGreater(by_puuid["e2"]["party_group"], 1)
            self.assertEqual(by_puuid["e2"]["party_confidence"], "likely")

            # Opposing-team players sharing prior matches must never merge
            self.assertEqual(by_puuid["a2"]["party_group"], 0)
            self.assertEqual(by_puuid["e4"]["party_group"], 0)

    def test_lobby_payload_and_server_live_menus(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p-self"}

            own_party = {
                "ID": "party-xyz",
                "State": "MATCHMAKING",
                "Accessibility": "CLOSED",
                "MatchmakingData": {"QueueID": "competitive"},
                "Members": [
                    {
                        "Subject": "p-self",
                        "IsOwner": True,
                        "IsReady": True,
                        "PlayerIdentity": {
                            "Subject": "p-self",
                            "AccountLevel": 210,
                            "PlayerCardID": "card-1",
                            "Incognito": False,
                        },
                    },
                    {
                        "Subject": "p-mate",
                        "IsOwner": False,
                        "IsReady": False,
                        "PlayerIdentity": {
                            "Subject": "p-mate",
                            "AccountLevel": 185,
                            "PlayerCardID": "card-2",
                            "Incognito": False,
                        },
                    },
                ],
            }
            enriched = {
                "p-self": {"name": "Boyo", "tag": "tired", "current_tier": 21, "rr": 65, "peak_tier": 22, "act_wins": 12, "act_losses": 8, "act_games": 20, "act_winrate": 60, "form": []},
                "p-mate": {"name": "DuoMate", "tag": "LAT", "current_tier": 20, "rr": 40, "peak_tier": 21, "act_wins": 9, "act_losses": 9, "act_games": 18, "act_winrate": 50, "form": []},
            }
            with patch.object(rc, "_enrich_players", return_value=enriched):
                lobby = rc._build_lobby_payload(own_party, "p-self", "latam", "na", auth, {}, {})

            self.assertEqual(lobby["state"], "MENUS")
            self.assertEqual(lobby["lobby_state"], "MATCHMAKING")
            self.assertEqual(lobby["party_accessibility"], "CLOSED")
            self.assertEqual(lobby["party_size"], 2)
            self.assertEqual(len(lobby["lobby_players"]), 2)
            self.assertTrue(lobby["lobby_players"][0]["is_self"])
            self.assertTrue(lobby["lobby_players"][0]["is_party_leader"])
            self.assertTrue(lobby["lobby_players"][0]["in_lobby"])
            self.assertTrue(lobby["lobby_players"][0]["is_own_party"])
            self.assertIn("card-1/displayicon.png", lobby["lobby_players"][0]["player_card"])
            self.assertFalse(lobby["lobby_players"][1]["is_ready"])

            demo_menus = get_demo_live("menus", 24, assets)
            self.assertEqual(demo_menus["state"], "MENUS")
            self.assertEqual(len(demo_menus["lobby_players"]), 3)
            self.assertTrue(demo_menus["lobby_players"][0]["in_lobby"])
            self.assertTrue(demo_menus["lobby_players"][0]["is_own_party"])

            demo_ingame = get_demo_live("ingame", 24, assets)
            self_row = next(r for r in demo_ingame["ally_team"] if r["is_self"])
            self.assertTrue(self_row["is_own_party"])
            self.assertEqual(self_row["party_group"], 1)
            self.assertEqual(self_row["party_size"], 3)

            # Backend in auto mode must return real Riot MENUS lobby instead of demo fallback
            sp = Path(tmp) / "settings.json"
            backend = AsteriaBackend(settings_path=sp)
            with patch.object(backend.riot, "get_live_match", return_value=lobby):
                served = backend.get_live()
            self.assertEqual(served["source"], "riot_local")
            self.assertEqual(served["lobby_state"], "MATCHMAKING")
            self.assertEqual(len(served["lobby_players"]), 2)


class _FakeResponse:
    def __init__(self, status_code: int, payload=None, headers=None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._payload


class TestLiveRankReliability(unittest.TestCase):
    def test_extract_peak_tier_lcu_and_unplaced_current_act(self) -> None:
        # 1. LatestCompetitiveUpdate rescues current_tier even when SeasonalInfoBySeasonID is empty
        mmr_empty_seasonal = {
            "LatestCompetitiveUpdate": {
                "SeasonID": "d816f426-48ea-f052-117f-9697a155b319",
                "TierAfterUpdate": 21,
                "RankedRatingAfterUpdate": 47,
            },
            "QueueSkills": {"competitive": {"SeasonalInfoBySeasonID": {}}},
        }
        res_lcu = extract_peak_tier(
            mmr_empty_seasonal,
            current_season_id="d816f426-48ea-f052-117f-9697a155b319",
        )
        self.assertEqual(res_lcu["current_tier"], 21)
        self.assertEqual(res_lcu["rr"], 47)
        self.assertEqual(res_lcu["peak_tier"], 21)

        # 2. Unplaced in current season keeps current_tier=0 while preserving older peak_tier
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            act5 = "8102cd81-43a0-d0d7-bd59-47b8fe9bed1b"
            act6 = "d816f426-48ea-f052-117f-9697a155b319"
            mmr_unplaced = {
                "QueueSkills": {
                    "competitive": {
                        "SeasonalInfoBySeasonID": {
                            act5: {
                                "CompetitiveTier": 22,
                                "RankedRating": 80,
                                "NumberOfWinsWithPlacements": 30,
                                "NumberOfGames": 50,
                                "WinsByTier": {"22": 10},
                            }
                        }
                    }
                }
            }
            res_unplaced = extract_peak_tier(
                mmr_unplaced,
                current_season_id=act6,
                season_order_fn=assets.get_season_order_index,
            )
            self.assertEqual(res_unplaced["current_tier"], 0)
            self.assertEqual(res_unplaced["peak_tier"], 22)

            # 3. Unknown future season UUID (order == -1) in LatestCompetitiveUpdate is accepted
            mmr_future_lcu = {
                "LatestCompetitiveUpdate": {
                    "SeasonID": "99999999-aaaa-bbbb-cccc-111111111111",
                    "TierAfterUpdate": 24,
                    "RankedRatingAfterUpdate": 33,
                },
                "QueueSkills": {"competitive": {"SeasonalInfoBySeasonID": {}}},
            }
            res_future = extract_peak_tier(
                mmr_future_lcu,
                current_season_id=act6,
                season_order_fn=assets.get_season_order_index,
            )
            self.assertEqual(res_future["current_tier"], 24)
            self.assertEqual(res_future["rr"], 33)

    def test_parse_presence_and_assets_season_fallback(self) -> None:
        pres_raw = {
            "playerPresenceData": {"competitiveTier": 18, "queueId": "competitive"},
            "partyPresenceData": {"partyId": "p-1", "partySize": 1},
        }
        b64 = base64.b64encode(json.dumps(pres_raw).encode("utf-8")).decode("ascii")
        parsed = parse_presence_payload(b64)
        self.assertEqual(parsed["competitive_tier"], 18)

        pres_unranked = base64.b64encode(json.dumps({"competitiveTier": 2}).encode("utf-8")).decode("ascii")
        self.assertEqual(parse_presence_payload(pres_unranked)["competitive_tier"], 0)

        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            assets._ingest_api_payload({
                "version": {},
                "tiers": {"tiers": []},
                "agents": [],
                "maps": [],
                "seasons": [
                    {
                        "uuid": "old-act-1",
                        "title": "ACT I",
                        "type": "EAresSeasonType::Act",
                        "startTime": "2024-01-01T00:00:00Z",
                        "endTime": "2024-03-01T00:00:00Z",
                    },
                    {
                        "uuid": "latest-past-act",
                        "title": "ACT II",
                        "type": "EAresSeasonType::Act",
                        "startTime": "2025-05-01T00:00:00Z",
                        "endTime": "2025-07-01T00:00:00Z",
                    },
                ],
            })
            assets._loaded = True
            self.assertEqual(assets.current_season_id, "latest-past-act")

    def test_fetch_player_mmr_and_form_429_retry_and_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p1"}
            act_id = assets.current_season_id

            # Case 1: 429 on /mmr retries and succeeds
            mmr_calls = 0

            def req_429_then_ok(method, url, **kwargs):
                nonlocal mmr_calls
                if "/competitiveupdates" in url:
                    return _FakeResponse(200, {"Matches": []})
                if "/match-history" in url:
                    return _FakeResponse(200, {"History": []})
                if "/mmr/v1/players/" in url:
                    mmr_calls += 1
                    if mmr_calls == 1:
                        return _FakeResponse(429, headers={"Retry-After": "1"})
                    return _FakeResponse(
                        200,
                        {
                            "QueueSkills": {
                                "competitive": {
                                    "SeasonalInfoBySeasonID": {
                                        act_id: {
                                            "CompetitiveTier": 19,
                                            "RankedRating": 55,
                                            "NumberOfWinsWithPlacements": 6,
                                            "NumberOfGames": 10,
                                        }
                                    }
                                }
                            }
                        },
                    )
                return _FakeResponse(404)

            with patch.object(rc._remote_session, "request", side_effect=req_429_then_ok), patch(
                "asteria.riot_client.time.sleep"
            ) as mock_sleep:
                res = rc._fetch_player_mmr_and_form("na", auth, "p1")
            self.assertEqual(mmr_calls, 2)
            mock_sleep.assert_called()
            self.assertTrue(res["mmr_ok"])
            self.assertEqual(res["current_tier"], 19)
            self.assertEqual(res["rr"], 55)

            # Case 2: /mmr fails 500 -> rescue from competitiveupdates, keep mmr_ok=False
            def req_mmr_500_upd_ok(method, url, **kwargs):
                if "/competitiveupdates" in url:
                    return _FakeResponse(
                        200,
                        {
                            "Matches": [
                                {
                                    "MatchID": "m-upd",
                                    "SeasonID": act_id,
                                    "TierAfterUpdate": 24,
                                    "RankedRatingAfterUpdate": 72,
                                    "RankedRatingEarned": 18,
                                    "MapID": "/Game/Maps/Ascent/Ascent",
                                }
                            ]
                        },
                    )
                return _FakeResponse(500)

            with patch.object(rc._remote_session, "request", side_effect=req_mmr_500_upd_ok), patch(
                "asteria.riot_client.time.sleep"
            ):
                rescued = rc._fetch_player_mmr_and_form("na", auth, "p1")
            self.assertFalse(rescued["mmr_ok"])
            self.assertTrue(rescued["upd_ok"])
            self.assertEqual(rescued["current_tier"], 24)
            self.assertEqual(rescued["rr"], 72)

            # Case 3: competitiveupdates returns 429 -> must NOT amplify with /match-history call
            called_urls: list[str] = []

            def req_upd_429(method, url, **kwargs):
                called_urls.append(url)
                if "/competitiveupdates" in url:
                    return _FakeResponse(429)
                return _FakeResponse(200, {})

            with patch.object(rc._remote_session, "request", side_effect=req_upd_429), patch(
                "asteria.riot_client.time.sleep"
            ):
                no_amp = rc._fetch_player_mmr_and_form("na", auth, "p1")
            self.assertFalse(no_amp["upd_ok"])
            self.assertFalse(any("/match-history/" in u for u in called_urls))

            # Case 4: BAD_CLIENT_VERSION refreshes AssetsService once and retries with new version
            seen_versions: list[str] = []

            def fake_ensure(force_refresh: bool = False) -> None:
                if force_refresh:
                    assets._client_version = "release-13.99-shipping-1-9999999"
                assets._loaded = True

            def req_bad_ver(method, url, headers=None, **kwargs):
                seen_versions.append((headers or {}).get("X-Riot-ClientVersion", ""))
                if len(seen_versions) == 1:
                    return _FakeResponse(400, text='{"errorCode":"BAD_CLIENT_VERSION"}')
                if "/competitiveupdates" in url:
                    return _FakeResponse(200, {"Matches": []})
                if "/match-history" in url:
                    return _FakeResponse(200, {"History": []})
                return _FakeResponse(
                    200,
                    {
                        "QueueSkills": {
                            "competitive": {
                                "SeasonalInfoBySeasonID": {
                                    act_id: {"CompetitiveTier": 16, "RankedRating": 12, "NumberOfWinsWithPlacements": 1, "NumberOfGames": 2}
                                }
                            }
                        }
                    },
                )

            with patch.object(assets, "ensure_loaded", side_effect=fake_ensure), patch.object(
                rc._remote_session, "request", side_effect=req_bad_ver
            ):
                ver_res = rc._fetch_player_mmr_and_form("na", auth, "p1")
            self.assertTrue(ver_res["mmr_ok"])
            self.assertEqual(ver_res["current_tier"], 16)
            self.assertEqual(seen_versions[1], "release-13.99-shipping-1-9999999")

    def test_enrich_players_retries_failed_mmr_and_clears_rank_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p1"}
            fake_clock = [100.0]

            mmr_calls: list[str] = []

            def fake_fetch_names(shard, auth_arg, puuids):
                return {p: (f"Name{p}", "LAT") for p in puuids}

            def fake_fetch_mmr(shard, auth_arg, puuid):
                mmr_calls.append(puuid)
                if puuid == "p2" and fake_clock[0] < 105.0:
                    return {
                        **extract_peak_tier(None),
                        "form": [],
                        "last_rr_change": 0,
                        "recent_matches": [],
                        "mmr_ok": False,
                        "upd_ok": False,
                    }
                return {
                    **extract_peak_tier(None),
                    "current_tier": 21 if puuid == "p2" else 18,
                    "peak_tier": 22,
                    "rr": 44,
                    "form": [],
                    "last_rr_change": 0,
                    "recent_matches": [],
                    "mmr_ok": True,
                    "upd_ok": True,
                }

            with patch("asteria.riot_client.time.monotonic", side_effect=lambda: fake_clock[0]), patch.object(
                rc, "_fetch_names", side_effect=fake_fetch_names
            ), patch.object(rc, "_fetch_player_mmr_and_form", side_effect=fake_fetch_mmr):
                first = rc._enrich_players("m-retry", ["p1", "p2"], "na", auth)
                self.assertTrue(first["p1"]["mmr_ok"])
                self.assertEqual(first["p1"]["current_tier"], 18)
                self.assertFalse(first["p2"]["mmr_ok"])
                self.assertEqual(first["p2"]["current_tier"], 0)

                row_loading = rc._build_player_row(
                    {"Subject": "p2", "PlayerIdentity": {"AccountLevel": 90, "Incognito": False}},
                    "p1",
                    first,
                    {},
                )
                self.assertTrue(row_loading["rank_loading"])

                # With presence/party tier hint, tier is populated immediately and rank_loading clears
                row_hinted = rc._build_player_row(
                    {"Subject": "p2", "PlayerIdentity": {"AccountLevel": 90, "Incognito": False}},
                    "p1",
                    first,
                    {},
                    tier_hints={"p2": 20},
                )
                self.assertEqual(row_hinted["current_tier"]["tier"], 20)
                self.assertFalse(row_hinted["rank_loading"])

                # Still inside 4.5s cooldown -> does not re-fetch p2 yet
                fake_clock[0] = 102.0
                rc._enrich_players("m-retry", ["p1", "p2"], "na", auth)
                self.assertEqual(mmr_calls.count("p2"), 1)

                # Past cooldown -> retries ONLY failed p2 (never re-fetches already-ok p1) and recovers rank
                fake_clock[0] = 106.0
                second = rc._enrich_players("m-retry", ["p1", "p2"], "na", auth)
                self.assertEqual(mmr_calls.count("p1"), 1)
                self.assertEqual(mmr_calls.count("p2"), 2)
                self.assertTrue(second["p2"]["mmr_ok"])
                self.assertEqual(second["p2"]["current_tier"], 21)

                row_ready = rc._build_player_row(
                    {"Subject": "p2", "PlayerIdentity": {"AccountLevel": 90, "Incognito": False}},
                    "p1",
                    second,
                    {},
                )
                self.assertFalse(row_ready["rank_loading"])
                self.assertEqual(row_ready["current_tier"]["tier"], 21)

    def test_reveal_hidden_names_setting_and_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p_self"}
            jett_uuid = "add6443a-41bd-e414-f6ad-e58d267f4e95"
            players = [
                {
                    "Subject": "p_self",
                    "TeamID": "Blue",
                    "CharacterID": jett_uuid,
                    "PlayerIdentity": {"AccountLevel": 100, "Incognito": False},
                },
                {
                    "Subject": "p_str",
                    "TeamID": "Red",
                    "CharacterID": jett_uuid,
                    "PlayerIdentity": {"AccountLevel": 250, "Incognito": True},
                },
                {
                    "Subject": "p_mate",
                    "TeamID": "Red",
                    "CharacterID": "a3bfb853-43b2-7238-a4f1-ad90e9e46bcc",
                    "PlayerIdentity": {"AccountLevel": 210, "Incognito": False},
                },
            ]
            enriched = {
                "p_self": {"name": "Boyo", "tag": "tired", "current_tier": 21, "rr": 50, "peak_tier": 22, "act_wins": 5, "act_losses": 5, "act_games": 10, "act_winrate": 50, "form": [], "recent_matches": []},
                "p_str": {"name": "RealStreamer", "tag": "999", "current_tier": 24, "rr": 80, "peak_tier": 25, "act_wins": 10, "act_losses": 5, "act_games": 15, "act_winrate": 67, "form": [], "recent_matches": [{"match_id": "m1", "result": "W"}, {"match_id": "m2", "result": "W"}]},
                "p_mate": {"name": "DuoPartner", "tag": "LAT", "current_tier": 23, "rr": 30, "peak_tier": 24, "act_wins": 8, "act_losses": 7, "act_games": 15, "act_winrate": 53, "form": [], "recent_matches": [{"match_id": "m1", "result": "W"}, {"match_id": "m2", "result": "W"}]},
            }
            cg_match = {
                "MatchID": "incog-m1",
                "MapID": "/Game/Maps/Ascent/Ascent",
                "GamePodID": "aresriot.aws-mex1-prod.latam-gp-mexico-1",
                "MatchmakingData": {"QueueID": "competitive"},
                "Players": players,
            }

            with patch.object(rc, "_enrich_players", return_value=enriched):
                masked = rc._build_core_game_payload(cg_match, "p_self", "na", auth, {}, {}, reveal_hidden_names=False)
                revealed = rc._build_core_game_payload(cg_match, "p_self", "na", auth, {}, {}, reveal_hidden_names=True)

            m_str = next(r for r in masked["enemy_team"] if r["puuid"] == "p_str")
            m_mate = next(r for r in masked["enemy_team"] if r["puuid"] == "p_mate")
            self.assertEqual(m_str["riot_id"], "Jett#Oculto")
            self.assertTrue(m_str["incognito"])
            self.assertFalse(m_str["incognito_revealed"])
            self.assertEqual(m_mate["party_members"], ["Jett#Oculto"])

            r_str = next(r for r in revealed["enemy_team"] if r["puuid"] == "p_str")
            r_mate = next(r for r in revealed["enemy_team"] if r["puuid"] == "p_mate")
            self.assertEqual(r_str["riot_id"], "RealStreamer#999")
            self.assertTrue(r_str["incognito"])
            self.assertTrue(r_str["incognito_revealed"])
            self.assertEqual(r_mate["party_members"], ["RealStreamer#999"])

            # Fallback to masked when enriched name is still unknown ("Jugador")
            enriched_unknown = {
                **enriched,
                "p_str": {**enriched["p_str"], "name": "Jugador", "tag": "VAL"},
            }
            with patch.object(rc, "_enrich_players", return_value=enriched_unknown):
                unresolved = rc._build_core_game_payload(cg_match, "p_self", "na", auth, {}, {}, reveal_hidden_names=True)
            u_str = next(r for r in unresolved["enemy_team"] if r["puuid"] == "p_str")
            self.assertEqual(u_str["riot_id"], "Jett#Oculto")
            self.assertFalse(u_str["incognito_revealed"])

            # Demo mode masking and revealing of zenith#PRO
            demo_masked = get_demo_live("ingame", 24, assets, reveal_hidden_names=False)
            demo_revealed = get_demo_live("ingame", 24, assets, reveal_hidden_names=True)
            dm_zenith = next(r for r in demo_masked["enemy_team"] if r["puuid"] == "demo-zenith")
            dr_zenith = next(r for r in demo_revealed["enemy_team"] if r["puuid"] == "demo-zenith")
            self.assertEqual(dm_zenith["riot_id"], "Tejo#Oculto")
            self.assertTrue(dm_zenith["incognito"])
            self.assertFalse(dm_zenith["incognito_revealed"])
            self.assertEqual(dr_zenith["riot_id"], "zenith#PRO")
            self.assertTrue(dr_zenith["incognito"])
            self.assertTrue(dr_zenith["incognito_revealed"])

    def test_henrik_lookup_name_by_puuid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            client = HenrikClient(assets)

            # 1. v2 succeeds
            with patch.object(
                client._session,
                "get",
                return_value=_FakeResponse(200, {"data": {"name": "JhonWinko", "tag": "C0TA"}}),
            ):
                self.assertEqual(client.lookup_name_by_puuid("p-1", "key1"), ("JhonWinko", "C0TA"))

            # 2. v2 returns 404, falls back to v1
            calls_404: list[str] = []

            def fake_v2_404_v1_ok(url, headers=None, timeout=6):
                calls_404.append(url)
                if "/v2/" in url:
                    return _FakeResponse(404, {})
                return _FakeResponse(200, {"data": {"name": "VNS tronx", "tag": "TRX07"}})

            with patch.object(client._session, "get", side_effect=fake_v2_404_v1_ok):
                self.assertEqual(client.lookup_name_by_puuid("p-2", "key1"), ("VNS tronx", "TRX07"))
            self.assertEqual(len(calls_404), 2)

            # 3. v2 returns 429 or 401 -> stops immediately without hitting v1
            for code in (429, 401):
                calls_stop: list[str] = []

                def fake_stop(url, headers=None, timeout=6, _c=code):
                    calls_stop.append(url)
                    return _FakeResponse(_c, {})

                with patch.object(client._session, "get", side_effect=fake_stop):
                    self.assertIsNone(client.lookup_name_by_puuid("p-3", "key1"))
                self.assertEqual(len(calls_stop), 1)

    def test_incognito_blanked_by_riot_resolved_via_henrik_and_cached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            henrik = HenrikClient(assets)
            rc = RiotLocalClient(assets, henrik=henrik)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p_self"}
            chamber_uuid = "add6443a-41bd-e414-f6ad-e58d267f4e95"
            act_id = assets.current_season_id

            players = [
                {
                    "Subject": "p_self",
                    "TeamID": "Blue",
                    "CharacterID": chamber_uuid,
                    "PlayerIdentity": {"AccountLevel": 100, "Incognito": False},
                },
                {
                    "Subject": "p_incog",
                    "TeamID": "Red",
                    "CharacterID": chamber_uuid,
                    "PlayerIdentity": {"AccountLevel": 447, "Incognito": True},
                },
                {
                    "Subject": "p_norm",
                    "TeamID": "Red",
                    "CharacterID": "a3bfb853-43b2-7238-a4f1-ad90e9e46bcc",
                    "PlayerIdentity": {"AccountLevel": 180, "Incognito": False},
                },
            ]
            cg_match = {
                "MatchID": "blank-incog-m1",
                "MapID": "/Game/Maps/Ascent/Ascent",
                "GamePodID": "aresriot.aws-mex1-prod.latam-gp-mexico-1",
                "MatchmakingData": {"QueueID": "competitive"},
                "Players": players,
            }

            def fake_riot_req(method, url, **kwargs):
                if "/name-service/v2/players" in url:
                    return _FakeResponse(
                        200,
                        [
                            {"DisplayName": "", "Subject": "p_self", "GameName": "Ali", "TagLine": "rawr"},
                            {"DisplayName": "", "Subject": "p_incog", "GameName": "", "TagLine": ""},
                            {"DisplayName": "", "Subject": "p_norm", "GameName": "NormalUser", "TagLine": "LAT"},
                        ],
                    )
                if "/competitiveupdates" in url:
                    return _FakeResponse(200, {"Matches": []})
                if "/match-history/" in url:
                    return _FakeResponse(200, {"History": []})
                return _FakeResponse(
                    200,
                    {
                        "QueueSkills": {
                            "competitive": {
                                "SeasonalInfoBySeasonID": {
                                    act_id: {"CompetitiveTier": 21, "RankedRating": 40, "NumberOfWinsWithPlacements": 5, "NumberOfGames": 10}
                                }
                            }
                        }
                    },
                )

            henrik_calls: list[str] = []

            def fake_henrik_lookup(puuid: str, api_key: str):
                henrik_calls.append(puuid)
                if puuid == "p_incog":
                    return ("JhonWinko", "C0TA")
                return None

            with patch.object(rc._remote_session, "request", side_effect=fake_riot_req), patch.object(
                henrik, "lookup_name_by_puuid", side_effect=fake_henrik_lookup
            ):
                # 1. reveal_hidden_names=False -> 0 Henrik calls, row masked, name_ok=True (no retry loop)
                masked = rc._build_core_game_payload(
                    cg_match, "p_self", "na", auth, {}, {}, reveal_hidden_names=False, henrik_api_key="key1"
                )
                m_row = next(r for r in masked["enemy_team"] if r["puuid"] == "p_incog")
                self.assertEqual(len(henrik_calls), 0)
                self.assertEqual(m_row["name"], "Jett")
                self.assertEqual(m_row["tag"], "Oculto")
                self.assertFalse(m_row["incognito_revealed"])
                self.assertTrue(rc._match_player_cache["blank-incog-m1"]["p_incog"]["name_ok"])

                # 2. Clear match cache + reveal_hidden_names=True -> Henrik called ONLY once for p_incog
                rc.clear_match_cache()
                revealed = rc._build_core_game_payload(
                    cg_match, "p_self", "na", auth, {}, {}, reveal_hidden_names=True, henrik_api_key="key1"
                )
                r_row = next(r for r in revealed["enemy_team"] if r["puuid"] == "p_incog")
                self.assertEqual(henrik_calls, ["p_incog"])
                self.assertEqual(r_row["riot_id"], "JhonWinko#C0TA")
                self.assertTrue(r_row["incognito"])
                self.assertTrue(r_row["incognito_revealed"])

                # 3. Clear match cache again -> _name_cache serves p_incog with 0 extra Henrik calls
                rc.clear_match_cache()
                cached_res = rc._build_core_game_payload(
                    cg_match, "p_self", "na", auth, {}, {}, reveal_hidden_names=True, henrik_api_key="key1"
                )
                c_row = next(r for r in cached_res["enemy_team"] if r["puuid"] == "p_incog")
                self.assertEqual(henrik_calls, ["p_incog"])
                self.assertEqual(c_row["riot_id"], "JhonWinko#C0TA")
                self.assertTrue(c_row["incognito_revealed"])


class TestFramelessWindowBridge(unittest.TestCase):
    def test_window_api_controls_and_unattached_safety(self) -> None:
        from main import WindowApi

        api = WindowApi()
        self.assertFalse(api.minimize())
        self.assertFalse(api.toggle_maximize())
        self.assertFalse(api.close())
        self.assertFalse(api.is_maximized())

        calls: list[str] = []

        class _FakeWindow:
            def minimize(self) -> None:
                calls.append("minimize")

            def maximize(self) -> None:
                calls.append("maximize")

            def restore(self) -> None:
                calls.append("restore")

            def destroy(self) -> None:
                calls.append("destroy")

        api.attach(_FakeWindow())
        self.assertTrue(api.minimize())
        self.assertTrue(api.toggle_maximize())
        self.assertTrue(api.is_maximized())
        self.assertFalse(api.toggle_maximize())
        self.assertFalse(api.is_maximized())
        self.assertTrue(api.close())
        self.assertEqual(calls, ["minimize", "maximize", "restore", "destroy"])


class TestDiscordRichPresence(unittest.TestCase):
    @staticmethod
    def _sample_live(
        *,
        state: str = "INGAME",
        source: str = "riot_local",
        match_id: str = "match-rpc-1",
        queue_id: str = "competitive",
        map_name: str = "Corrode",
        ally: int = 7,
        enemy: int = 5,
        tier: int = 17,
        rr: int = 9,
        agent_name: str = "Jett",
        sel_state: str = "locked",
        lobby_state: str = "DEFAULT",
    ) -> dict:
        rank_icon = (
            f"https://media.valorant-api.com/competitivetiers/03621f52-342b-cf4e-4f86-9350a49c6d04/{tier}/smallicon.png"
            if tier >= 3
            else ""
        )
        row = {
            "puuid": "p-self",
            "is_self": True,
            "character_selection_state": sel_state,
            "agent": {"name": agent_name},
            "current_tier": {
                "tier": tier,
                "name": "Platino 3" if tier == 17 else "Sin rango",
                "small_icon": rank_icon,
                "large_icon": rank_icon,
            },
            "rr": rr,
        }
        return {
            "source": source,
            "state": state,
            "lobby_state": lobby_state,
            "match_id": match_id,
            "queue_id": queue_id,
            "mode_meta": {"mode_id": queue_id, "layout": "ffa" if queue_id == "deathmatch" else "rounds"},
            "map": {"name": map_name, "splash": "https://media.valorant-api.com/maps/fake/splash.png"},
            "score": {"ally": ally, "enemy": enemy, "rounds": []},
            "ally_team": [row],
            "enemy_team": [],
            "lobby_players": [row] if state == "MENUS" else [],
        }

    def test_payload_mapping_and_strict_branding_assets(self) -> None:
        from asteria.discord_rpc import (
            DISCORD_CLIENT_ID,
            DISCORD_LOGO_ASSET,
            build_presence_payload,
        )

        self.assertEqual(DISCORD_CLIENT_ID, "1577875289344708839")
        self.assertEqual(DISCORD_LOGO_ASSET, "asteria_logo")

        # 1. Competitive INGAME with show_rank_score=True
        ingame = self._sample_live(state="INGAME", queue_id="competitive", map_name="Corrode", ally=7, enemy=5, tier=17, rr=9)
        p_full = build_presence_payload(ingame, show_rank_score=True, match_start_ts=1700000100)
        assert p_full is not None
        self.assertEqual(p_full["large_image"], "asteria_logo")
        self.assertEqual(p_full["large_text"], "Asteria Tracker")
        self.assertTrue(p_full["small_image"].startswith("https://media.valorant-api.com/competitivetiers/"))
        self.assertEqual(p_full["small_text"], "Platinum 3 · 9 RR")
        self.assertEqual(p_full["details"], "Competitive · Corrode")
        self.assertEqual(p_full["state"], "7 - 5 · Platinum 3 (9 RR)")
        self.assertEqual(p_full["start"], 1700000100)

        # 2. Competitive INGAME with show_rank_score=False (no small_image/small_text!)
        p_priv = build_presence_payload(ingame, show_rank_score=False, match_start_ts=1700000100)
        assert p_priv is not None
        self.assertEqual(p_priv["large_image"], "asteria_logo")
        self.assertNotIn("small_image", p_priv)
        self.assertNotIn("small_text", p_priv)
        self.assertEqual(p_priv["details"], "In Match · Competitive")
        self.assertEqual(p_priv["state"], "Playing Jett")
        self.assertEqual(p_priv["start"], 1700000100)

        # 3. Unrated INGAME shows score only when show_rank_score=True
        unrated = self._sample_live(state="INGAME", queue_id="unrated", map_name="Ascent", ally=6, enemy=4, tier=17, rr=9)
        p_unr = build_presence_payload(unrated, show_rank_score=True, match_start_ts=1700000200)
        assert p_unr is not None
        self.assertEqual(p_unr["details"], "Unrated · Ascent")
        self.assertEqual(p_unr["state"], "6 - 4")

        # 4. Deathmatch INGAME has no 0-0 score
        dm = self._sample_live(state="INGAME", queue_id="deathmatch", map_name="Bind", ally=0, enemy=0, tier=17, rr=9)
        p_dm = build_presence_payload(dm, show_rank_score=True, match_start_ts=1700000300)
        assert p_dm is not None
        self.assertEqual(p_dm["details"], "Deathmatch · Bind")
        self.assertEqual(p_dm["state"], "Platinum 3 (9 RR)")

        # 5. PREGAME (Agent Select)
        pg_locked = self._sample_live(state="PREGAME", map_name="Haven", agent_name="Jett", sel_state="locked")
        p_pg1 = build_presence_payload(pg_locked, show_rank_score=True)
        assert p_pg1 is not None
        self.assertEqual(p_pg1["large_image"], "asteria_logo")
        self.assertEqual(p_pg1["details"], "Agent Select · Haven")
        self.assertEqual(p_pg1["state"], "Locked Jett")
        self.assertNotIn("start", p_pg1)

        pg_choosing = self._sample_live(state="PREGAME", map_name="Haven", agent_name="Por elegir", sel_state="")
        p_pg2 = build_presence_payload(pg_choosing, show_rank_score=False)
        assert p_pg2 is not None
        self.assertEqual(p_pg2["details"], "Agent Select")
        self.assertEqual(p_pg2["state"], "Choosing an agent...")
        self.assertNotIn("small_image", p_pg2)

        # 6. MENUS (Lobby & Queue)
        lobby = self._sample_live(state="MENUS", lobby_state="DEFAULT", tier=17, rr=9)
        p_lob = build_presence_payload(lobby, show_rank_score=True)
        assert p_lob is not None
        self.assertEqual(p_lob["details"], "In Lobby")
        self.assertEqual(p_lob["state"], "Platinum 3 · 9 RR")

        queue = self._sample_live(state="MENUS", lobby_state="MATCHMAKING", tier=17, rr=9)
        p_q = build_presence_payload(queue, show_rank_score=False)
        assert p_q is not None
        self.assertEqual(p_q["details"], "In Queue")
        self.assertEqual(p_q["state"], "Idle in Menus")
        self.assertNotIn("small_image", p_q)

        # 7. OFFLINE, None, or synthetic demo source -> None (triggers rpc.clear())
        self.assertIsNone(build_presence_payload(None, show_rank_score=True))
        self.assertIsNone(build_presence_payload(self._sample_live(state="OFFLINE"), show_rank_score=True))
        self.assertIsNone(build_presence_payload(self._sample_live(state="INGAME", source="demo"), show_rank_score=True))

    def test_manager_diffing_cooldown_reconnect_and_clean_shutdown(self) -> None:
        from asteria.discord_rpc import DiscordNotFound, DiscordRPCManager, PipeClosed

        now_mono = [100.0]
        now_wall = [1700001000.0]
        events: list[tuple[str, Any]] = []
        fail_connect_times = [1]
        fail_next_update = [False]

        class _FakePresence:
            def __init__(self, cid: str) -> None:
                self.cid = cid

            def connect(self) -> None:
                if fail_connect_times[0] > 0:
                    fail_connect_times[0] -= 1
                    events.append(("connect_fail", self.cid))
                    raise DiscordNotFound("Discord closed")
                events.append(("connect_ok", self.cid))

            def update(self, **kwargs: Any) -> None:
                if fail_next_update[0]:
                    fail_next_update[0] = False
                    events.append(("update_pipe_closed", kwargs))
                    raise PipeClosed("pipe closed")
                events.append(("update", kwargs))

            def clear(self) -> None:
                events.append(("clear", None))

            def close(self) -> None:
                events.append(("close", None))

        mgr = DiscordRPCManager(
            client_id="1577875289344708839",
            enabled=True,
            show_rank_score=True,
            update_cooldown=15.0,
            reconnect_interval=15.0,
            presence_factory=lambda cid: _FakePresence(cid),
            clock=lambda: now_mono[0],
            wall_clock=lambda: now_wall[0],
        )

        # 1. First step fails silently with DiscordNotFound -> waiting_discord
        mgr._step_once()
        self.assertEqual(mgr.get_status()["status"], "waiting_discord")

        # 2. Before 15s reconnect interval, does not spam connect
        now_mono[0] += 5.0
        mgr._step_once()
        self.assertEqual(len([e for e in events if e[0] == "connect_fail"]), 1)

        # 3. After 15s reconnect interval, connects cleanly and updates INGAME presence
        now_mono[0] += 11.0
        mgr.update_from_live(self._sample_live(state="INGAME", match_id="m-1", ally=1, enemy=0))
        mgr._step_once()
        self.assertEqual(mgr.get_status()["status"], "connected")
        updates = [e[1] for e in events if e[0] == "update"]
        self.assertEqual(len(updates), 1)
        first_start = updates[0]["start"]
        self.assertEqual(first_start, 1700001000)
        self.assertEqual(updates[0]["large_image"], "asteria_logo")

        # 4. Identical payload -> state diffing skips IPC update
        now_mono[0] += 20.0
        mgr.update_from_live(self._sample_live(state="INGAME", match_id="m-1", ally=1, enemy=0))
        mgr._step_once()
        self.assertEqual(len([e for e in events if e[0] == "update"]), 1)

        # 5. Round change 4s after update -> throttled by 15s cooldown
        now_mono[0] = 120.0  # 4s after update at t=116
        now_wall[0] += 45.0
        mgr.update_from_live(self._sample_live(state="INGAME", match_id="m-1", ally=2, enemy=0))
        wait_s = mgr._step_once()
        self.assertGreater(wait_s, 0.0)
        self.assertEqual(len([e for e in events if e[0] == "update"]), 1)

        # 6. After 15s cooldown passes -> sends updated score with SAME start timestamp!
        now_mono[0] = 132.0  # 16s after update at t=116
        mgr._step_once()
        updates = [e[1] for e in events if e[0] == "update"]
        self.assertEqual(len(updates), 2)
        self.assertEqual(updates[1]["state"], "2 - 0 · Platinum 3 (9 RR)")
        self.assertEqual(updates[1]["start"], first_start)

        # 7. Riot Client disconnects (OFFLINE) -> rpc.clear() called once
        mgr.update_from_live(None)
        mgr._step_once()
        mgr._step_once()
        self.assertEqual(len([e for e in events if e[0] == "clear"]), 1)

        # 8. PipeClosed during update -> falls back to waiting_discord and reconnects cleanly
        fail_next_update[0] = True
        now_mono[0] += 20.0
        mgr.update_from_live(self._sample_live(state="MENUS"))
        mgr._step_once()
        self.assertEqual(mgr.get_status()["status"], "waiting_discord")

        now_mono[0] += 16.0
        mgr._step_once()
        self.assertEqual(mgr.get_status()["status"], "connected")

        # 9. Disabling switch -> calls clear() + close() and reports disabled
        mgr.configure(enabled=False)
        mgr._step_once()
        self.assertEqual(mgr.get_status()["status"], "disabled")
        self.assertGreaterEqual(len([e for e in events if e[0] == "close"]), 2)

    def test_rpc_keepalive_and_transient_offline_guard(self) -> None:
        from asteria.discord_rpc import DiscordRPCManager

        now_mono = [200.0]
        now_wall = [1700005000.0]
        events: list[tuple[str, Any]] = []
        riot_running = [True]

        class _FakePresence:
            def connect(self) -> None:
                events.append(("connect", None))

            def update(self, **kwargs: Any) -> None:
                events.append(("update", kwargs))

            def clear(self) -> None:
                events.append(("clear", None))

            def close(self) -> None:
                events.append(("close", None))

        mgr = DiscordRPCManager(
            client_id="1577875289344708839",
            enabled=True,
            show_rank_score=True,
            update_cooldown=15.0,
            keepalive_interval=45.0,
            offline_grace_polls=3,
            is_riot_running=lambda: riot_running[0],
            presence_factory=lambda _cid: _FakePresence(),
            clock=lambda: now_mono[0],
            wall_clock=lambda: now_wall[0],
        )

        # 1. Connect and send initial INGAME presence
        mgr.update_from_live(self._sample_live(state="INGAME", match_id="m-keep", ally=4, enemy=10))
        mgr._step_once()
        updates = [e[1] for e in events if e[0] == "update"]
        self.assertEqual(len(updates), 1)
        start_ts = updates[0]["start"]

        # 2. At +20s with identical state -> skipped (under 45s keepalive)
        now_mono[0] += 20.0
        mgr._step_once()
        self.assertEqual(len([e for e in events if e[0] == "update"]), 1)

        # 3. At +46s with identical state -> keepalive re-sends exact same start timestamp!
        now_mono[0] += 26.0
        now_wall[0] += 46.0
        mgr._step_once()
        updates = [e[1] for e in events if e[0] == "update"]
        self.assertEqual(len(updates), 2)
        self.assertEqual(updates[1]["start"], start_ts)
        self.assertEqual(updates[1]["state"], "4 - 10 · Platinum 3 (9 RR)")

        # 4. Two transient None polls while Riot lockfile STILL exists -> does NOT clear or reset start!
        mgr.update_from_live(None)
        mgr._step_once()
        mgr.update_from_live(None)
        mgr._step_once()
        self.assertEqual(len([e for e in events if e[0] == "clear"]), 0)
        self.assertTrue(mgr.get_status()["presence_active"])

        # Recovery on next poll updates score with the EXACT SAME start timestamp
        now_mono[0] += 20.0
        mgr.update_from_live(self._sample_live(state="INGAME", match_id="m-keep", ally=5, enemy=10))
        mgr._step_once()
        updates = [e[1] for e in events if e[0] == "update"]
        self.assertEqual(len(updates), 3)
        self.assertEqual(updates[2]["start"], start_ts)
        self.assertEqual(updates[2]["state"], "5 - 10 · Platinum 3 (9 RR)")

        # 5. Valorant closes -> clears AND closes Discord IPC immediately (waiting_valorant)!
        riot_running[0] = False
        mgr.update_from_live(None)
        mgr._step_once()
        self.assertEqual(len([e for e in events if e[0] == "clear"]), 1)
        self.assertEqual(len([e for e in events if e[0] == "close"]), 1)
        st_closed = mgr.get_status()
        self.assertFalse(st_closed["presence_active"])
        self.assertFalse(st_closed["connected"])
        self.assertFalse(st_closed["valorant_running"])
        self.assertEqual(st_closed["status"], "waiting_valorant")

    def test_discord_rpc_auto_turns_off_when_valorant_closed(self) -> None:
        from asteria.discord_rpc import DiscordRPCManager
        from asteria.riot_client import LockfileInfo, has_active_valorant_session

        # 1. Verify external-sessions detection separates Riot Client tray / LoL / exited vs active Valorant
        tray_only_sessions = {
            "host_app": {
                "exitCode": 0,
                "exitReason": None,
                "launchConfiguration": {"arguments": [], "executable": "", "workingDirectory": ""},
                "patchlineFullName": "riot_client",
                "phase": "None",
                "productId": "riot_client",
            }
        }
        lol_only_sessions = {
            **tray_only_sessions,
            "lol-1": {
                "exitCode": 0,
                "exitReason": None,
                "launchConfiguration": {"arguments": [], "executable": "LeagueClient.exe", "workingDirectory": ""},
                "patchlineFullName": "League of Legends",
                "phase": "Running",
                "productId": "league_of_legends",
            },
        }
        exited_val_sessions = {
            **tray_only_sessions,
            "val-old": {
                "exitCode": 0,
                "exitReason": "UserExit",
                "launchConfiguration": {"arguments": ["-ares-deployment=latam"], "executable": "VALORANT.exe"},
                "patchlineFullName": "VALORANT",
                "phase": "Stopped",
                "productId": "valorant",
            },
        }
        active_val_sessions = {
            **tray_only_sessions,
            "val-live": {
                "exitCode": 0,
                "exitReason": None,
                "launchConfiguration": {
                    "arguments": ["-ares-deployment=latam"],
                    "executable": "C:/Riot Games/VALORANT/live/VALORANT.exe",
                    "workingDirectory": "C:/Riot Games/VALORANT/live",
                },
                "patchlineFullName": "VALORANT",
                "phase": "None",
                "productId": "valorant",
            },
        }
        self.assertFalse(has_active_valorant_session(tray_only_sessions))
        self.assertFalse(has_active_valorant_session(lol_only_sessions))
        self.assertFalse(has_active_valorant_session(exited_val_sessions))
        self.assertTrue(has_active_valorant_session(active_val_sessions))

        # 2. RiotLocalClient with Riot Client in tray (lockfile + auth OK, Valorant closed)
        #    MUST report is_valorant_running()=False, get_live_match()=None, and session_state='OFFLINE'
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            fake_lf = LockfileInfo(name="Riot Client", pid=1234, port=55555, password="pw", protocol="https")
            fake_auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p-self"}

            def fake_local_get_tray(_lf, path, timeout=2.5):
                if path == "/product-session/v1/external-sessions":
                    return tray_only_sessions
                if path == "/chat/v4/presences":
                    return {"presences": [{"puuid": "p-self", "product": "riot_client", "state": "chat", "private": None}]}
                if path == "/riotclient/region-locale":
                    return {"region": "la1"}
                return None

            with patch.object(rc, "read_lockfile", return_value=fake_lf), patch.object(
                rc, "get_local_auth", return_value=fake_auth
            ), patch.object(rc, "_local_get", side_effect=fake_local_get_tray):
                self.assertFalse(rc.is_valorant_running())
                self.assertIsNone(rc.get_live_match({"region": "auto"}))
                diag = rc.get_diagnostics({"region": "auto"})
                self.assertTrue(diag["lockfile_found"])
                self.assertTrue(diag["riot_client_reachable"])
                self.assertFalse(diag["valorant_running"])
                self.assertEqual(diag["session_state"], "OFFLINE")

            def fake_local_get_open(_lf, path, timeout=2.5):
                if path == "/product-session/v1/external-sessions":
                    return active_val_sessions
                return None

            with patch.object(rc, "read_lockfile", return_value=fake_lf), patch.object(
                rc, "_local_get", side_effect=fake_local_get_open
            ):
                self.assertTrue(rc.is_valorant_running())

        # 3. DiscordRPCManager lifecycle: closed -> open -> closed -> reopened
        now_mono = [300.0]
        now_wall = [1700010000.0]
        val_open = [False]
        events: list[tuple[str, Any]] = []

        class _FakePresence:
            def connect(self) -> None:
                events.append(("connect", None))

            def update(self, **kwargs: Any) -> None:
                events.append(("update", kwargs))

            def clear(self) -> None:
                events.append(("clear", None))

            def close(self) -> None:
                events.append(("close", None))

        live_state: list[dict[str, Any] | None] = [None]
        mgr = DiscordRPCManager(
            client_id="1577875289344708839",
            enabled=True,
            show_rank_score=True,
            update_cooldown=15.0,
            valorant_poll_interval=5.0,
            live_poller=lambda: live_state[0],
            is_valorant_running=lambda: val_open[0],
            presence_factory=lambda _cid: _FakePresence(),
            clock=lambda: now_mono[0],
            wall_clock=lambda: now_wall[0],
        )

        # Valorant closed at startup -> stays off, 0 Discord IPC connections!
        wait_s = mgr._step_once()
        self.assertEqual(wait_s, 5.0)
        self.assertEqual(events, [])
        self.assertEqual(mgr.get_status()["status"], "waiting_valorant")
        self.assertFalse(mgr.get_status()["connected"])

        # Valorant opens in Lobby -> connects immediately and updates Discord presence
        val_open[0] = True
        live_state[0] = self._sample_live(state="MENUS", lobby_state="DEFAULT", tier=17, rr=9)
        now_mono[0] += 5.0
        mgr._step_once()
        self.assertEqual(mgr.get_status()["status"], "connected")
        self.assertTrue(mgr.get_status()["connected"])
        self.assertTrue(mgr.get_status()["presence_active"])
        self.assertEqual(len([e for e in events if e[0] == "connect"]), 1)
        self.assertEqual(len([e for e in events if e[0] == "update"]), 1)

        # Valorant closes -> clears & closes Discord IPC immediately without disabling user toggle
        val_open[0] = False
        live_state[0] = None
        now_mono[0] += 5.0
        mgr._step_once()
        self.assertEqual(mgr.get_status()["status"], "waiting_valorant")
        self.assertTrue(mgr.get_status()["enabled"])
        self.assertFalse(mgr.get_status()["connected"])
        self.assertFalse(mgr.get_status()["presence_active"])
        self.assertEqual(len([e for e in events if e[0] == "clear"]), 1)
        self.assertEqual(len([e for e in events if e[0] == "close"]), 1)

        # Valorant reopens later -> automatically reconnects and resumes presence
        val_open[0] = True
        live_state[0] = self._sample_live(state="INGAME", match_id="m-reopen", ally=1, enemy=0)
        now_mono[0] += 5.0
        now_wall[0] += 600.0
        mgr._step_once()
        self.assertEqual(mgr.get_status()["status"], "connected")
        self.assertEqual(len([e for e in events if e[0] == "connect"]), 2)
        updates = [e[1] for e in events if e[0] == "update"]
        self.assertEqual(len(updates), 2)
        self.assertEqual(updates[1]["start"], 1700010600)

    def test_config_server_and_window_api_discord_rpc_integration(self) -> None:
        from main import WindowApi

        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            defaults = load_settings(sp)
            self.assertFalse(defaults["discord_rpc_enabled"])
            self.assertTrue(defaults["discord_rpc_show_rank_score"])

            cleared: list[str] = []

            class _FakePresence:
                def connect(self) -> None:
                    cleared.append("connect")

                def update(self, **kwargs: Any) -> None:
                    cleared.append(f"update:{kwargs.get('details')}")

                def clear(self) -> None:
                    cleared.append("clear")

                def close(self) -> None:
                    cleared.append("close")

            backend = AsteriaBackend(settings_path=sp, discord_presence_factory=lambda _cid: _FakePresence())
            server = AsteriaServer(backend=backend, port=0)
            server.start()
            try:
                # 1. With Valorant closed, enabling Discord RPC stays cleanly off ('waiting_valorant')
                with patch.object(backend.riot, "read_lockfile", return_value=None):
                    with urllib.request.urlopen(f"{server.base_url}/api/bootstrap", timeout=8) as r:
                        boot = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(boot["discord_rpc"]["status"], "disabled")

                    with urllib.request.urlopen(f"{server.base_url}/api/discord-rpc", timeout=8) as r:
                        st = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(st["status"], "disabled")

                    api = WindowApi(backend=backend)
                    res_closed = api.set_discord_rpc(True, False)
                    self.assertTrue(res_closed["settings"]["discord_rpc_enabled"])
                    self.assertFalse(res_closed["settings"]["discord_rpc_show_rank_score"])
                    self.assertEqual(res_closed["discord_rpc"]["status"], "waiting_valorant")
                    self.assertFalse(res_closed["discord_rpc"]["connected"])
                    self.assertEqual(cleared, [])

                # 2. When Valorant is running, enabling Discord RPC connects and disabling shuts down cleanly
                with patch.object(backend.riot, "is_valorant_running", return_value=True), patch.object(
                    backend.riot, "get_live_match", return_value=None
                ):
                    res = api.set_discord_rpc(True, False)
                    self.assertEqual(res["discord_rpc"]["status"], "connected")
                    self.assertEqual(api.get_discord_rpc_status()["status"], "connected")

                    persisted = load_settings(sp)
                    self.assertTrue(persisted["discord_rpc_enabled"])
                    self.assertFalse(persisted["discord_rpc_show_rank_score"])

                    res_off = api.set_discord_rpc(False, False)
                    self.assertEqual(res_off["discord_rpc"]["status"], "disabled")
            finally:
                server.stop()
            self.assertIn("connect", cleared)
            self.assertIn("clear", cleared)
            self.assertIn("close", cleared)

    def test_all_valorant_modes_custom_and_skirmish_detection(self) -> None:
        from asteria.assets_service import normalize_mode
        from asteria.discord_rpc import build_presence_payload

        # 1. Verify normalize_mode & get_live_mode_meta cover every official Valorant game mode
        self.assertEqual(normalize_mode("skirmish2v2"), "skirmish")
        self.assertEqual(normalize_mode("Escaramuza"), "skirmish")
        self.assertEqual(normalize_mode("CustomGame"), "custom")
        self.assertEqual(normalize_mode("Escalation"), "ggteam")
        self.assertEqual(normalize_mode("Replication"), "onefa")
        self.assertEqual(normalize_mode("Snowball Fight"), "snowball")
        self.assertEqual(normalize_mode("All Random One Site"), "aros")
        self.assertEqual(normalize_mode("Retake"), "retake")
        self.assertEqual(normalize_mode("Knockout"), "knockout")
        self.assertEqual(normalize_mode("Gauntlet: Glitched"), "gauntlet")
        self.assertEqual(normalize_mode("The Range"), "shootingrange")
        self.assertEqual(normalize_mode("Bot Match"), "botmatch")

        cases = [
            ("skirmish2v2", "", "", "", "skirmish", False, "rounds", False, 10),
            ("", "/Game/GameModes/Skirmish/SkirmishGameMode.SkirmishGameMode_C", "CustomGame", "/Game/Maps/Duel/Duel_1/Skirmish_A", "skirmish", True, "rounds", False, 10),
            ("", "/Game/GameModes/SkirmishAscension/SkirmishAscensionGameMode.SkirmishAscensionGameMode_C", "Matchmaking", "", "skirmish", False, "rounds", False, 10),
            ("", "/Game/GameModes/Bomb/BombGameMode.BombGameMode_C", "CustomGame", "/Game/Maps/Ascent/Ascent", "custom", True, "rounds", True, 13),
            ("", "/Game/GameModes/Deathmatch/DeathmatchGameMode.DeathmatchGameMode_C", "CustomGame", "", "deathmatch", True, "ffa", False, 40),
            ("ggteam", "/Game/GameModes/GunGame/GunGameTeamsGameMode.GunGameTeamsGameMode_C", "Matchmaking", "", "ggteam", False, "tdm", False, 12),
            ("onefa", "/Game/GameModes/OneForAll/OneForAll_GameMode_DataAsset_Desktop", "Matchmaking", "", "onefa", False, "rounds", True, 5),
            ("snowball", "/Game/GameModes/SnowballFight/SnowballFightGameMode_PrimaryAsset", "Matchmaking", "", "snowball", False, "tdm", False, 50),
            ("", "/Game/GameModes/AROS/AROS_GameMode_PrimaryAsset", "Matchmaking", "", "aros", False, "rounds", True, 5),
            ("", "/Game/GameModes/FortCollins/FortCollins_PrimaryAsset", "Matchmaking", "", "retake", False, "rounds", True, 5),
            ("", "/Game/GameModes/Dodgeball/Dodgeball_GameMode_PrimaryAsset", "Matchmaking", "", "knockout", False, "rounds", False, 5),
            ("", "/Game/GameModes/AbilityDraftArena/AbilityDraftArenaGameMode_PrimaryAsset", "Matchmaking", "/Game/Maps/AbilityDraft/AbilityDraft", "gauntlet", False, "rounds", False, 5),
            ("", "", "ShootingRange", "/Game/Maps/PovegliaV2/RangeV2", "shootingrange", False, "practice", False, 0),
            ("", "/Game/GameModes/NPEV2/NPEV2_GameMode_PrimaryAsset", "NewPlayerExperience", "/Game/Maps/NPEV2/NPEV2", "botmatch", False, "practice", False, 0),
        ]
        for q, mpath, pf, map_id, exp_mode, exp_custom, exp_layout, exp_sides, exp_target in cases:
            meta = get_live_mode_meta(q, mpath, provisioning_flow=pf, map_id=map_id)
            self.assertEqual(meta["mode_id"], exp_mode, msg=(q, mpath, pf))
            self.assertEqual(meta["is_custom"], exp_custom, msg=(q, mpath, pf))
            self.assertEqual(meta["layout"], exp_layout, msg=(q, mpath, pf))
            self.assertEqual(meta["has_sides"], exp_sides, msg=(q, mpath, pf))
            self.assertEqual(meta["win_target"], exp_target, msg=(q, mpath, pf))

        # 2. RiotLocalClient live core-game: Custom Skirmish 2v2 with stale competitive presence & spectator
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p0"}
            sk_players = [
                {"Subject": "p0", "TeamID": "Blue", "CharacterID": "add6443a-41bd-e414-f6ad-e58d267f4e95", "PlayerIdentity": {"AccountLevel": 100}},
                {"Subject": "p1", "TeamID": "Blue", "CharacterID": "add6443a-41bd-e414-f6ad-e58d267f4e95", "PlayerIdentity": {"AccountLevel": 101}},
                {"Subject": "p2", "TeamID": "Red", "CharacterID": "add6443a-41bd-e414-f6ad-e58d267f4e95", "PlayerIdentity": {"AccountLevel": 102}},
                {"Subject": "p3", "TeamID": "Red", "CharacterID": "add6443a-41bd-e414-f6ad-e58d267f4e95", "PlayerIdentity": {"AccountLevel": 103}},
                {"Subject": "spec", "TeamID": "Neutral", "IsCoach": True, "CharacterID": "", "PlayerIdentity": {"AccountLevel": 50}},
            ]
            enriched = {
                f"p{i}": {"name": f"Pl{i}", "tag": "VAL", "current_tier": 17, "rr": 25, "peak_tier": 18, "act_wins": 5, "act_losses": 5, "act_games": 10, "act_winrate": 50, "form": []}
                for i in range(4)
            }
            sk_match = {
                "MatchID": "custom-sk-2v2",
                "MapID": "/Game/Maps/Duel/Duel_1/Skirmish_A",
                "ModeID": "/Game/GameModes/Skirmish/SkirmishGameMode.SkirmishGameMode_C",
                "ProvisioningFlow": "CustomGame",
                "GamePodID": "aresriot.aws-mex1-prod.latam-gp-mexico-1",
                "MatchmakingData": None,
                "Players": sk_players,
            }
            stale_pres = {"queue_id": "competitive", "ally_score": 6, "enemy_score": 4}
            with patch.object(rc, "_enrich_players", return_value=enriched):
                sk_payload = rc._build_core_game_payload(sk_match, "p0", "na", auth, stale_pres, {})

            self.assertEqual(sk_payload["queue_id"], "skirmish")
            self.assertTrue(sk_payload["is_custom"])
            self.assertEqual(sk_payload["queue_label"], "Personalizada · Escaramuza")
            self.assertEqual(sk_payload["map"]["name"], "Skirmish A")
            self.assertEqual(len(sk_payload["ally_team"]), 2)
            self.assertEqual(len(sk_payload["enemy_team"]), 2)
            self.assertEqual(sk_payload["ally_side"], "")
            self.assertEqual(sk_payload["mode_meta"]["team_format"], "2v2")
            self.assertEqual(sk_payload["mode_meta"]["win_target"], 10)

            # Verify Discord RPC formats Custom Skirmish cleanly (no ranked RR leak)
            rpc_sk = build_presence_payload(sk_payload, show_rank_score=True, match_start_ts=1700002000)
            assert rpc_sk is not None
            self.assertEqual(rpc_sk["details"], "Custom Skirmish · Skirmish A")
            self.assertEqual(rpc_sk["state"], "6 - 4")
            self.assertEqual(rpc_sk["large_image"], "asteria_logo")

            # 3. RiotLocalClient live core-game: Custom Standard 5v5 with MatchmakingData=None
            cust_match = {
                "MatchID": "custom-bomb-1",
                "MapID": "/Game/Maps/Ascent/Ascent",
                "ModeID": "/Game/GameModes/Bomb/BombGameMode.BombGameMode_C",
                "ProvisioningFlow": "CustomGame",
                "MatchmakingData": None,
                "Players": sk_players[:4],
            }
            with patch.object(rc, "_enrich_players", return_value=enriched):
                cust_payload = rc._build_core_game_payload(cust_match, "p0", "na", auth, stale_pres, {})
            self.assertEqual(cust_payload["queue_id"], "custom")
            self.assertTrue(cust_payload["is_custom"])
            self.assertEqual(cust_payload["queue_label"], "Personalizada")

            # 4. RiotLocalClient Custom Game Lobby (CUSTOM_GAME_SETUP with Skirmish B + Membership merge)
            custom_party = {
                "ID": "party-custom-1",
                "State": "CUSTOM_GAME_SETUP",
                "Accessibility": "CLOSED",
                "MatchmakingData": {"QueueID": "competitive"},
                "CustomGameData": {
                    "Settings": {
                        "Map": "/Game/Maps/Duel/Duel_2/Skirmish_B",
                        "Mode": "/Game/GameModes/Skirmish/SkirmishGameMode.SkirmishGameMode_C",
                        "GamePod": "aresriot.aws-mex1-prod.latam-gp-mexico-1",
                    },
                    "Membership": {
                        "teamOne": [{"Subject": "p0"}],
                        "teamTwo": [{"Subject": "p2"}],
                    },
                },
                "Members": [{"Subject": "p0", "IsOwner": True, "IsReady": True, "PlayerIdentity": {"Subject": "p0", "AccountLevel": 100}}],
            }
            with patch.object(rc, "_enrich_players", return_value=enriched):
                cust_lobby = rc._build_lobby_payload(custom_party, "p0", "latam", "na", auth, {"party_state": "CUSTOM_GAME_SETUP"}, {})
            self.assertEqual(cust_lobby["queue_id"], "skirmish")
            self.assertTrue(cust_lobby["is_custom"])
            self.assertEqual(cust_lobby["queue_label"], "Personalizada · Escaramuza")
            self.assertEqual(cust_lobby["map"]["name"], "Skirmish B")
            self.assertEqual(len(cust_lobby["lobby_players"]), 2)

            rpc_cl = build_presence_payload(cust_lobby, show_rank_score=True)
            assert rpc_cl is not None
            self.assertEqual(rpc_cl["details"], "Custom Lobby · Skirmish")

            # 5. Match history: custom skirmish + custom standard recognized & filterable
            sk_detail = {
                "matchInfo": {
                    "matchId": "hist-sk-1",
                    "queueID": "",
                    "provisioningFlowID": "CustomGame",
                    "gameMode": "/Game/GameModes/Skirmish/SkirmishGameMode.SkirmishGameMode_C",
                    "seasonId": "d816f426-48ea-f052-117f-9697a155b319",
                    "mapId": "/Game/Maps/Duel/Duel_1/Skirmish_A",
                    "gameStartMillis": 1795560000000,
                    "gameLengthMillis": 600000,
                },
                "players": [
                    {"subject": "p0", "gameName": "Pl0", "tagLine": "VAL", "teamId": "Blue", "characterId": "add6443a-41bd-e414-f6ad-e58d267f4e95", "competitiveTier": 17, "accountLevel": 100, "stats": {"kills": 14, "deaths": 6, "assists": 2, "score": 3200}},
                    {"subject": "p2", "gameName": "Pl2", "tagLine": "VAL", "teamId": "Red", "characterId": "add6443a-41bd-e414-f6ad-e58d267f4e95", "competitiveTier": 17, "accountLevel": 100, "stats": {"kills": 6, "deaths": 14, "assists": 1, "score": 1800}},
                ],
                "teams": [
                    {"teamId": "Blue", "roundsWon": 10, "roundsLost": 4, "won": True},
                    {"teamId": "Red", "roundsWon": 4, "roundsLost": 10, "won": False},
                ],
                "roundResults": [],
            }
            prof_sk = build_profile_from_riot_matches(
                puuid="p0", name="Pl0", tag="VAL", region="latam",
                mmr_summary={"current_tier": 17, "peak_tier": 18, "rr": 25, "seasonal_list": []},
                rr_trend=[], rr_by_match={}, match_details=[sk_detail], assets=assets, mode="skirmish", act="all",
            )
            self.assertEqual(len(prof_sk["matches"]), 1)
            self.assertEqual(prof_sk["matches"][0]["mode_id"], "skirmish")
            self.assertTrue(prof_sk["matches"][0]["is_custom"])
            self.assertEqual(prof_sk["matches"][0]["queue"], "Personalizada · Escaramuza")

            prof_cust = build_profile_from_riot_matches(
                puuid="p0", name="Pl0", tag="VAL", region="latam",
                mmr_summary={"current_tier": 17, "peak_tier": 18, "rr": 25, "seasonal_list": []},
                rr_trend=[], rr_by_match={}, match_details=[sk_detail], assets=assets, mode="custom", act="all",
            )
            self.assertEqual(len(prof_cust["matches"]), 1)


class _FakeWin32Adapter:
    """Deterministic Win32 adapter stub for headless/CI testing of OverlayManager."""

    def __init__(self, screen: tuple[int, int] = (1920, 1080), dpi_scale: float = 1.0) -> None:
        self.available = True
        self.screen = screen
        self.dpi_scale = dpi_scale
        self.valorant_focused = False
        self.calls: list[tuple[str, Any]] = []
        self.registered_hotkeys: list[tuple[int, int, int]] = []
        self.unregistered_hotkeys: list[int] = []
        self._msg_queue: list[tuple[int, Any]] = []
        self._msg_event = threading.Event()
        self._tid = 4242

    def get_current_thread_id(self) -> int:
        return self._tid

    def get_screen_size(self) -> tuple[int, int]:
        return self.screen

    def get_dpi_scale(self, hwnd: int) -> float:
        return self.dpi_scale

    def find_window_by_title(self, title: str) -> int:
        return 0

    def apply_overlay_styles(
        self,
        hwnd: int,
        opacity_pct: int,
        *,
        interactive: bool = False,
        use_colorkey: bool = True,
    ) -> bool:
        self.calls.append(("apply_styles", (hwnd, opacity_pct, use_colorkey, interactive)))
        return True

    def set_opacity(self, hwnd: int, opacity_pct: int, *, use_colorkey: bool = True) -> bool:
        self.calls.append(("set_opacity", (hwnd, opacity_pct, use_colorkey)))
        return True

    def set_geometry_and_visibility(
        self, hwnd: int, x: int, y: int, width: int, height: int, *, visible: bool
    ) -> bool:
        self.last_rect = (int(x), int(y), int(width), int(height))
        self.calls.append(("set_geom", (hwnd, x, y, width, height, visible)))
        return True

    def set_bounds_topmost(self, hwnd: int, x: int, y: int, width: int, height: int) -> bool:
        self.last_rect = (int(x), int(y), int(width), int(height))
        self.calls.append(("set_bounds", (hwnd, x, y, width, height)))
        return True

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        return getattr(self, "last_rect", None)

    def get_cursor_pos(self) -> tuple[int, int] | None:
        return None

    def hide_window(self, hwnd: int) -> bool:
        self.calls.append(("hide", hwnd))
        return True

    def is_valorant_focused(self) -> bool:
        return self.valorant_focused

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk_code: int) -> bool:
        self.registered_hotkeys.append((hotkey_id, modifiers, vk_code))
        return True

    def unregister_hotkey(self, hotkey_id: int) -> bool:
        self.unregistered_hotkeys.append(hotkey_id)
        return True

    def init_thread_message_queue(self) -> None:
        return

    def get_message(self) -> tuple[int, Any]:
        while not self._msg_queue:
            self._msg_event.wait(timeout=0.05)
            self._msg_event.clear()
        return self._msg_queue.pop(0)

    def post_thread_message(self, thread_id: int, message: int, wparam: int = 0, lparam: int = 0) -> bool:
        from asteria.overlay_manager import WM_QUIT

        class _Msg:
            pass

        m = _Msg()
        m.message = message
        m.wParam = wparam
        m.lParam = lparam
        ret = 0 if message == WM_QUIT else 1
        self._msg_queue.append((ret, m))
        self._msg_event.set()
        return True


class TestInGameOverlay(unittest.TestCase):
    def test_overlay_config_persistence_and_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            defaults = load_settings(sp)
            self.assertFalse(defaults["overlay_enabled"])
            self.assertEqual(defaults["overlay_mode"], "compact")
            self.assertEqual(defaults["overlay_hotkey"], "alt+x")
            self.assertEqual(defaults["overlay_position"], "top-right")
            self.assertEqual(defaults["overlay_opacity"], 88)
            self.assertTrue(defaults["overlay_only_when_focused"])
            self.assertTrue(defaults["overlay_auto_show_in_match"])

            saved = update_settings(
                {
                    "overlay_enabled": True,
                    "overlay_mode": "board",
                    "overlay_hotkey": "ctrl+shift+o",
                    "overlay_position": "top-left",
                    "overlay_opacity": 140,
                    "overlay_only_when_focused": False,
                    "overlay_auto_show_in_match": False,
                },
                sp,
            )
            self.assertTrue(saved["overlay_enabled"])
            self.assertEqual(saved["overlay_mode"], "board")
            self.assertEqual(saved["overlay_hotkey"], "ctrl+shift+o")
            self.assertEqual(saved["overlay_position"], "top-left")
            self.assertEqual(saved["overlay_opacity"], 100)
            self.assertFalse(saved["overlay_only_when_focused"])
            self.assertFalse(saved["overlay_auto_show_in_match"])

            sanitized = update_settings(
                {
                    "overlay_mode": "invalid",
                    "overlay_hotkey": "win+r",
                    "overlay_position": "bottom",
                    "overlay_opacity": 12,
                },
                sp,
            )
            self.assertEqual(sanitized["overlay_mode"], "compact")
            self.assertEqual(sanitized["overlay_hotkey"], "alt+x")
            self.assertEqual(sanitized["overlay_position"], "top-right")
            self.assertEqual(sanitized["overlay_opacity"], 50)

    def test_overlay_geometry_valorant_focus_and_win32_flags(self) -> None:
        from asteria.overlay_manager import (
            OVERLAY_EX_STYLE_FLAGS,
            WS_EX_LAYERED,
            WS_EX_NOACTIVATE,
            WS_EX_TOOLWINDOW,
            WS_EX_TOPMOST,
            WS_EX_TRANSPARENT,
            compute_overlay_geometry,
            is_valorant_window,
        )

        # All 5 required Vanguard-safe non-intrusive Win32 flags must be present
        for flag in (WS_EX_TOPMOST, WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW):
            self.assertEqual(OVERLAY_EX_STYLE_FLAGS & flag, flag)

        # Passive foreground window matching
        self.assertTrue(is_valorant_window("VALORANT  ", "UnrealWindow"))
        self.assertTrue(is_valorant_window("VALORANT", "SomeClass"))
        self.assertFalse(is_valorant_window("VALORANT Tracker - Google Chrome", "Chrome_WidgetWin_1"))
        self.assertFalse(is_valorant_window("Asteria Tracker", "WindowsForms10.Window.8.app.0"))

        # Geometry math across Compact HUD and Match Board
        x_tr, y_tr, w_tr, h_tr = compute_overlay_geometry("compact", "top-right", 1920, 1080, dpi_scale=1.0, content_height=320)
        self.assertEqual((x_tr, y_tr, w_tr, h_tr), (1920 - 364 - 18, 18, 364, 320))

        x_tl, y_tl, w_tl, h_tl = compute_overlay_geometry("compact", "top-left", 1920, 1080, dpi_scale=1.0, content_height=320)
        self.assertEqual((x_tl, y_tl, w_tl, h_tl), (18, 18, 364, 320))

        x_bd, y_bd, w_bd, h_bd = compute_overlay_geometry("board", "top-right", 1920, 1080, dpi_scale=1.0, content_height=480)
        self.assertEqual((x_bd, y_bd, w_bd, h_bd), ((1920 - 784) // 2, (1080 - 480) // 2, 784, 480))

        # High-DPI clamp keeps window safely inside 1280x720
        x_sm, y_sm, w_sm, h_sm = compute_overlay_geometry("board", "center", 1280, 720, dpi_scale=1.5, content_height=600)
        self.assertGreaterEqual(x_sm, 0)
        self.assertGreaterEqual(y_sm, 0)
        self.assertLessEqual(x_sm + w_sm, 1280)
        self.assertLessEqual(y_sm + h_sm, 720)

    def test_overlay_auto_visibility_hotkey_preview_diffing_and_shutdown(self) -> None:
        from asteria.overlay_manager import HOTKEY_ID, OverlayManager

        fake_win32 = _FakeWin32Adapter(screen=(1920, 1080), dpi_scale=1.0)
        eval_scripts: list[str] = []
        destroyed: list[bool] = []
        forbidden_calls: list[str] = []

        class _FakeHandle:
            def ToInt64(self) -> int:
                return 0x12345

        class _FakeNative:
            Handle = _FakeHandle()
            ShowInTaskbar = True
            TopMost = False
            InvokeRequired = False

        class _FakeOverlayWindow:
            title = "Asteria Overlay"
            native = _FakeNative()

            def evaluate_js(self, script: str) -> None:
                eval_scripts.append(script)

            def show(self) -> None:
                forbidden_calls.append("show")

            def move(self, x: int, y: int) -> None:
                forbidden_calls.append("move")

            def resize(self, w: int, h: int) -> None:
                forbidden_calls.append("resize")

            def destroy(self) -> None:
                destroyed.append(True)

        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            demo_match = get_demo_live("ingame", 24, assets)

            mgr = OverlayManager(
                enabled=False,
                mode="compact",
                hotkey="alt+x",
                position="top-right",
                opacity=88,
                only_when_focused=True,
                auto_show_in_match=True,
                preview_provider=lambda: demo_match,
                win32_adapter=fake_win32,
            )
            fake_win = _FakeOverlayWindow()
            mgr.attach_window(fake_win)
            mgr._on_window_loaded()

            # 1. Disabled -> hidden, never uses pywebview show()/move()/resize()
            self.assertFalse(mgr.get_status()["visible"])
            self.assertEqual(mgr.get_status()["status"], "disabled")
            self.assertEqual(forbidden_calls, [])

            # 2. Preview Overlay shows immediately using Preview Mode data even when disabled & unfocused
            st_prev = mgr.set_preview(True)
            self.assertTrue(st_prev["visible"])
            self.assertTrue(st_prev["preview"])
            self.assertEqual(st_prev["status"], "preview")
            self.assertGreaterEqual(len(eval_scripts), 1)
            self.assertIn("Corrode", eval_scripts[-1])

            # Changing opacity & position updates Win32 immediately
            mgr.configure(opacity=72, position="top-left")
            self.assertTrue(any(c[0] == "set_opacity" and c[1][1] == 72 for c in fake_win32.calls))
            last_geom = [c[1] for c in fake_win32.calls if c[0] == "set_geom"][-1]
            self.assertEqual(last_geom[1], 18)  # top-left x == 18

            # Hotkey press closes Preview cleanly
            mgr.toggle_hotkey()
            self.assertFalse(mgr.get_status()["preview"])
            self.assertFalse(mgr.get_status()["visible"])

            # 3. Enable overlay + auto-show during live match gated on Valorant focus
            mgr.configure(enabled=True, only_when_focused=True, auto_show_in_match=True)
            live_ingame = {**demo_match, "source": "riot_local", "state": "INGAME"}
            mgr.update_from_live(live_ingame)
            self.assertFalse(mgr.get_status()["visible"])  # Valorant not focused yet

            # Valorant gains focus -> auto-shows!
            fake_win32.valorant_focused = True
            mgr._monitor_step_once()
            self.assertTrue(mgr.get_status()["visible"])
            self.assertEqual(mgr.get_status()["status"], "active")

            # Identical live update must NOT re-evaluate JS (DOM diffing)
            eval_count_before = len(eval_scripts)
            mgr.update_from_live(live_ingame)
            self.assertEqual(len(eval_scripts), eval_count_before)

            # Pressing hotkey hides overlay during match; pressing again restores it
            mgr.toggle_hotkey()
            self.assertFalse(mgr.get_status()["visible"])
            mgr.toggle_hotkey()
            self.assertTrue(mgr.get_status()["visible"])

            # Returning to MENUS auto-hides overlay
            mgr.update_from_live({**demo_match, "source": "riot_local", "state": "MENUS"})
            self.assertFalse(mgr.get_status()["visible"])

            # Entering PREGAME auto-shows again
            mgr.update_from_live({**demo_match, "source": "riot_local", "state": "PREGAME"})
            self.assertTrue(mgr.get_status()["visible"])

            # Valorant loses focus -> immediately hides
            fake_win32.valorant_focused = False
            mgr._monitor_step_once()
            self.assertFalse(mgr.get_status()["visible"])

            # 4. Shutdown unregisters hotkey and destroys overlay window cleanly
            mgr.start()
            time.sleep(0.08)
            self.assertTrue(any(h[0] == HOTKEY_ID for h in fake_win32.registered_hotkeys))
            mgr.shutdown()
            self.assertIn(HOTKEY_ID, fake_win32.unregistered_hotkeys)
            self.assertEqual(destroyed, [True])
            self.assertEqual(forbidden_calls, [])

    def test_overlay_server_endpoints_and_window_api_integration(self) -> None:
        from main import WindowApi

        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            fake_win32 = _FakeWin32Adapter()
            backend = AsteriaBackend(settings_path=sp, overlay_win32_adapter=fake_win32)
            server = AsteriaServer(backend=backend, port=0)
            server.start()
            try:
                with patch.object(backend.riot, "read_lockfile", return_value=None):
                    for path in ("/overlay.html", "/styles/overlay.css", "/js/overlay.js"):
                        with urllib.request.urlopen(f"{server.base_url}{path}", timeout=8) as r:
                            self.assertEqual(r.status, 200)
                            body = r.read().decode("utf-8")
                            self.assertTrue(len(body) > 40)
                            if path.endswith(".css"):
                                self.assertNotIn("backdrop-filter:", body)
                                self.assertNotIn("@keyframes", body)

                    with urllib.request.urlopen(f"{server.base_url}/api/bootstrap", timeout=8) as r:
                        boot = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(boot["overlay"]["status"], "disabled")

                    with urllib.request.urlopen(f"{server.base_url}/api/overlay/snapshot?preview=1", timeout=8) as r:
                        snap = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(snap["preview"])
                        self.assertIsNotNone(snap["live"])
                        self.assertEqual(snap["live"]["map"]["name"], "Corrode")

                    api = WindowApi(backend=backend)
                    res = api.set_overlay_settings(
                        {"overlay_enabled": True, "overlay_mode": "board", "overlay_hotkey": "f9", "overlay_opacity": 80}
                    )
                    self.assertTrue(res["settings"]["overlay_enabled"])
                    self.assertEqual(res["overlay"]["mode"], "board")
                    self.assertEqual(res["overlay"]["hotkey_label"], "F9")
                    self.assertEqual(res["overlay"]["opacity"], 80)

                    prev_res = api.set_overlay_preview(True)
                    self.assertTrue(prev_res["overlay"]["preview"])
                    self.assertTrue(prev_res["overlay"]["visible"])
                    api.set_overlay_preview(False)
                    self.assertFalse(api.get_overlay_status()["preview"])
            finally:
                server.stop()

    def test_custom_hotkey_parser_recording_pause_and_persistence(self) -> None:
        from asteria.overlay_manager import (
            HOTKEY_ID,
            MOD_ALT,
            MOD_CONTROL,
            MOD_NOREPEAT,
            MOD_SHIFT,
            OverlayManager,
            format_hotkey_label,
            is_valid_hotkey,
            parse_hotkey,
        )
        from main import WindowApi

        # 1. Valid custom combos & canonical ordering
        p_csv = parse_hotkey("shift+ctrl+v")
        self.assertEqual(p_csv, ("ctrl+shift+v", MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x56, "Ctrl + Shift + V"))
        self.assertEqual(parse_hotkey("f8"), ("f8", MOD_NOREPEAT, 0x77, "F8"))
        self.assertEqual(parse_hotkey("insert"), ("insert", MOD_NOREPEAT, 0x2D, "Insert"))
        self.assertEqual(parse_hotkey("num0"), ("num0", MOD_NOREPEAT, 0x60, "Num 0"))
        self.assertEqual(parse_hotkey("alt+num+"), ("alt+num+", MOD_ALT | MOD_NOREPEAT, 0x6B, "Alt + Num +"))
        self.assertEqual(parse_hotkey("ctrl+tab"), ("ctrl+tab", MOD_CONTROL | MOD_NOREPEAT, 0x09, "Ctrl + Tab"))
        self.assertEqual(format_hotkey_label("ctrl+alt+backquote"), "Ctrl + Alt + `")

        # 2. Unsafe / OS-reserved / bare typing keys are rejected cleanly
        for bad in ("x", "w", "space", "tab", "alt+f4", "alt+tab", "ctrl+alt+delete", "win+r", "ctrl+alt", "a+b", ""):
            self.assertFalse(is_valid_hotkey(bad), msg=f"Expected invalid: {bad}")

        # 3. Persistence of arbitrary valid custom hotkeys
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            saved = update_settings({"overlay_hotkey": "Shift+Alt+Q"}, sp)
            self.assertEqual(saved["overlay_hotkey"], "alt+shift+q")
            reloaded = load_settings(sp)
            self.assertEqual(reloaded["overlay_hotkey"], "alt+shift+q")

            # 4. Recording mode suspends active RegisterHotKey and rebinds cleanly on save
            fake_win32 = _FakeWin32Adapter()
            mgr = OverlayManager(enabled=True, hotkey="alt+x", win32_adapter=fake_win32)
            mgr.start()
            try:
                time.sleep(0.08)
                self.assertEqual(len(fake_win32.registered_hotkeys), 1)
                self.assertEqual(fake_win32.registered_hotkeys[-1][2], 0x58)  # 'X'

                # Enter recording -> unregisters active hotkey so pressing old combo doesn't trigger overlay
                st_rec = mgr.set_hotkey_recording(True)
                self.assertTrue(st_rec["recording_hotkey"])
                time.sleep(0.08)
                self.assertIn(HOTKEY_ID, fake_win32.unregistered_hotkeys)
                self.assertFalse(mgr.get_status()["hotkey_registered"])

                # Apply recorded custom shortcut -> resumes & registers new VK code
                mgr.configure(hotkey="ctrl+shift+v")
                time.sleep(0.08)
                st_after = mgr.get_status()
                self.assertFalse(st_after["recording_hotkey"])
                self.assertTrue(st_after["hotkey_registered"])
                self.assertEqual(st_after["hotkey"], "ctrl+shift+v")
                self.assertEqual(st_after["hotkey_label"], "Ctrl + Shift + V")
                self.assertEqual(fake_win32.registered_hotkeys[-1], (HOTKEY_ID, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x56))
            finally:
                mgr.shutdown()

            # 5. WindowApi & backend recording endpoint roundtrip
            backend = AsteriaBackend(settings_path=sp, overlay_win32_adapter=_FakeWin32Adapter())
            api = WindowApi(backend=backend)
            try:
                r1 = api.set_overlay_recording(True)
                self.assertTrue(r1["overlay"]["recording_hotkey"])
                r2 = api.set_overlay_settings({"overlay_hotkey": "f8"})
                self.assertEqual(r2["settings"]["overlay_hotkey"], "f8")
                self.assertEqual(r2["overlay"]["hotkey_label"], "F8")
                self.assertFalse(r2["overlay"]["recording_hotkey"])
            finally:
                backend.shutdown()

    def test_main_window_8way_resize_math_and_api(self) -> None:
        from asteria.window_resize import Win32WindowResizer, compute_resized_rect
        from main import MAIN_MIN_HEIGHT, MAIN_MIN_WIDTH, WindowApi

        # 1. Pure 8-way rect math with min-size clamp & anchored opposite edges
        start = (200, 100, 1200, 800)
        # Bottom-right expand
        self.assertEqual(
            compute_resized_rect(start, "se", 120, 60, min_w=860, min_h=560),
            (200, 100, 1320, 860),
        )
        # Top-left shrink clamped to min_size -> opposite right (1400) & bottom (900) stay rock-steady
        nx, ny, nw, nh = compute_resized_rect(start, "nw", 600, 500, min_w=860, min_h=560)
        self.assertEqual((nw, nh), (860, 560))
        self.assertEqual(nx + nw, 200 + 1200)
        self.assertEqual(ny + nh, 100 + 800)
        # Pure west drag expands left while right edge stays fixed
        wx, wy, ww, wh = compute_resized_rect(start, "w", -150, 40, min_w=860, min_h=560)
        self.assertEqual((wx, wy, ww, wh), (50, 100, 1350, 800))

        # 2. WindowApi resize bridge with fake Win32 resizer
        applied: list[tuple[int, int, int, int, int]] = []

        class _FakeResizer(Win32WindowResizer):
            def __init__(self) -> None:
                super().__init__()
                self.available = True
                self.rect = (100, 100, 1200, 800)

            def get_window_rect(self, hwnd: int):
                return self.rect

            def get_cursor_pos(self):
                return None

            def get_dpi_scale(self, hwnd: int) -> float:
                return 1.25

            def set_window_rect(self, hwnd: int, x: int, y: int, width: int, height: int) -> bool:
                self.rect = (x, y, width, height)
                applied.append((hwnd, x, y, width, height))
                return True

        class _FakeHandle:
            def ToInt64(self) -> int:
                return 0xCAFE

        class _FakeNative:
            Handle = _FakeHandle()

        class _FakeMainWin:
            native = _FakeNative()
            events = None

            def maximize(self) -> None:
                return

            def restore(self) -> None:
                return

        resizer = _FakeResizer()
        api = WindowApi(backend=None, resizer=resizer)
        api.attach(_FakeMainWin())

        beg = api.begin_resize("se")
        self.assertTrue(beg["ok"])
        self.assertEqual(beg["dpi_scale"], 1.25)
        self.assertTrue(api.update_resize(80, 40))  # 100px x 50px physical delta at 1.25x DPI
        self.assertEqual(applied[-1], (0xCAFE, 100, 100, 1300, 850))

        # Clamped to min_size scaled by 1.25x DPI
        self.assertTrue(api.update_resize(-1000, -1000))
        self.assertEqual(applied[-1][3], int(round(MAIN_MIN_WIDTH * 1.25)))
        self.assertEqual(applied[-1][4], int(round(MAIN_MIN_HEIGHT * 1.25)))
        self.assertTrue(api.end_resize())

        # Maximized window refuses resize
        api.toggle_maximize()
        self.assertFalse(api.begin_resize("se")["ok"])

    def test_overlay_lobby_to_match_auto_resize_and_corner_resize(self) -> None:
        from asteria.overlay_manager import (
            DEFAULT_BOARD_WIDTH,
            DEFAULT_COMPACT_WIDTH,
            OverlayManager,
        )

        fake_win32 = _FakeWin32Adapter(screen=(1920, 1080), dpi_scale=1.0)
        persisted_sizes: list[tuple[str, int]] = []
        eval_calls: list[dict[str, Any]] = []

        class _FakeHandle:
            def ToInt64(self) -> int:
                return 0x55AA

        class _FakeNative:
            Handle = _FakeHandle()
            InvokeRequired = False
            Visible = False

        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            demo_menus_1p = get_demo_live("menus", 22, assets)
            demo_menus_1p["source"] = "riot_local"
            demo_menus_1p["lobby_players"] = demo_menus_1p["lobby_players"][:1]
            demo_menus_1p["ally_team"] = demo_menus_1p["lobby_players"][:1]

            demo_ingame_5p = get_demo_live("ingame", 24, assets)
            demo_ingame_5p["source"] = "riot_local"

            demo_dm = get_demo_live("deathmatch", 24, assets)
            demo_dm["source"] = "riot_local"

            mgr: OverlayManager

            class _FakeOverlayWindow:
                title = "Asteria Overlay"
                native = _FakeNative()

                def evaluate_js(self, script: str) -> None:
                    # Simulate worst-case old race: JS reports new DOM height DURING evaluate_js!
                    prefix = "window.__asteriaOverlayPush && window.__asteriaOverlayPush("
                    if prefix in script:
                        payload = json.loads(script.split(prefix, 1)[1].rsplit(");", 1)[0])
                        eval_calls.append(payload)
                        live = payload.get("live") or {}
                        st = str(live.get("state") or "OFFLINE").upper()
                        if st == "MENUS":
                            mgr.report_content_height(152)
                        elif str((live.get("mode_meta") or {}).get("layout") or "") == "ffa":
                            mgr.report_content_height(468)
                        elif st == "INGAME":
                            mgr.report_content_height(342)

                def destroy(self) -> None:
                    return

            mgr = OverlayManager(
                enabled=True,
                mode="compact",
                position="top-right",
                opacity=90,
                only_when_focused=True,
                auto_show_in_match=False,
                preview_provider=lambda: demo_ingame_5p,
                on_size_changed=lambda m, w: persisted_sizes.append((m, w)),
                win32_adapter=fake_win32,
            )
            fake_win = _FakeOverlayWindow()
            mgr.attach_window(fake_win)
            mgr._on_window_loaded()

            # 1. Open overlay in Lobby (MENUS, 1 player) while Valorant is focused
            fake_win32.valorant_focused = True
            mgr._monitor_step_once()
            mgr.update_from_live(demo_menus_1p)
            mgr.toggle_hotkey()  # Manually open overlay while sitting in Lobby
            self.assertTrue(mgr.get_status()["visible"])
            self.assertFalse(mgr.get_status()["interactive"])  # Strictly click-through over Valorant
            lobby_geom = [c[1] for c in fake_win32.calls if c[0] == "set_geom"][-1]
            self.assertEqual(lobby_geom[4], 152)

            # 2. Transition Lobby -> In-Game 5v5 Match while overlay stays open: MUST grow to 342px!
            mgr.update_from_live(demo_ingame_5p)
            match_geom = [c[1] for c in fake_win32.calls if c[0] == "set_geom"][-1]
            self.assertTrue(match_geom[5])
            self.assertEqual(match_geom[4], 342)
            self.assertGreater(match_geom[4], lobby_geom[4] + 120)

            # 3. Transition In-Game -> Deathmatch FFA: MUST expand further to 468px!
            mgr.update_from_live(demo_dm)
            dm_geom = [c[1] for c in fake_win32.calls if c[0] == "set_geom"][-1]
            self.assertEqual(dm_geom[4], 468)

            # 4. Transition Deathmatch -> Lobby (MENUS 1 player): MUST shrink back to 152px!
            mgr.update_from_live(demo_menus_1p)
            back_geom = [c[1] for c in fake_win32.calls if c[0] == "set_geom"][-1]
            self.assertEqual(back_geom[4], 152)

            # 5. Cannot resize while Valorant is focused (Vanguard click-through protection)
            self.assertFalse(mgr.begin_resize("sw")["ok"])

            # 6. Leave Valorant focus and enter Preview Mode -> unlocks corner resize (interactive=True)
            fake_win32.valorant_focused = False
            mgr._monitor_step_once()
            st_prev = mgr.set_preview(True)
            self.assertTrue(st_prev["interactive"])
            last_style = [c[1] for c in fake_win32.calls if c[0] == "apply_styles"][-1]
            self.assertTrue(last_style[3])  # interactive=True -> WS_EX_TRANSPARENT cleared outside Valorant

            # Drag bottom-left ('sw') corner left by -90px to enlarge top-right overlay
            beg = mgr.begin_resize("sw")
            self.assertTrue(beg["ok"])
            start_right = fake_win32.last_rect[0] + fake_win32.last_rect[2]
            upd = mgr.update_resize(-90, 60)
            self.assertTrue(upd["ok"])
            self.assertGreater(upd["width"], DEFAULT_COMPACT_WIDTH)
            self.assertGreater(upd["scale"], 1.0)
            # Opposite right edge stayed anchored while dragging 'sw'
            self.assertEqual(fake_win32.last_rect[0] + fake_win32.last_rect[2], start_right)

            end_res = mgr.end_resize()
            self.assertTrue(end_res["ok"])
            self.assertEqual(persisted_sizes[-1], ("compact", end_res["width"]))

            # 7. Returning focus to Valorant immediately restores strict click-through (interactive=False)
            fake_win32.valorant_focused = True
            mgr._monitor_step_once()
            self.assertFalse(mgr.get_status()["interactive"])
            last_style_in_game = [c[1] for c in fake_win32.calls if c[0] == "apply_styles"][-1]
            self.assertFalse(last_style_in_game[3])  # WS_EX_TRANSPARENT strictly re-applied

            # 8. Persisted overlay sizes sanitize bounds in settings.json
            sp = Path(tmp) / "settings.json"
            saved_sizes = update_settings({"overlay_compact_width": 9999, "overlay_board_width": 100}, sp)
            self.assertEqual(saved_sizes["overlay_compact_width"], 560)
            self.assertEqual(saved_sizes["overlay_board_width"], 580)
            reset_st = mgr.reset_size("compact")
            self.assertEqual(reset_st["compact_width"], DEFAULT_COMPACT_WIDTH)
            self.assertEqual(reset_st["board_width"], DEFAULT_BOARD_WIDTH)

    def test_compact_hud_team_switcher_hotkey_and_layout(self) -> None:
        from asteria.overlay_manager import (
            HOTKEY_ID,
            HOTKEY_TEAM_ID,
            MOD_ALT,
            MOD_NOREPEAT,
            OverlayManager,
            compute_overlay_layout_signature,
            estimate_overlay_content_height,
        )

        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            saved = update_settings(
                {"overlay_compact_team": "ally", "overlay_team_hotkey": "Ctrl+Shift+C"},
                sp,
            )
            self.assertEqual(saved["overlay_compact_team"], "ally")
            self.assertEqual(saved["overlay_team_hotkey"], "ctrl+shift+c")

            bad = update_settings(
                {
                    "overlay_compact_team": "invalid_view",
                    "overlay_hotkey": "alt+c",
                    "overlay_team_hotkey": "alt+c",
                },
                sp,
            )
            self.assertEqual(bad["overlay_compact_team"], "enemy")
            self.assertNotEqual(bad["overlay_team_hotkey"], bad["overlay_hotkey"])

            assets = AssetsService(cache_dir=tmp)
            demo_match = get_demo_live("ingame", 24, assets)
            demo_match["source"] = "riot_local"
            demo_menus = get_demo_live("menus", 22, assets)
            demo_menus["source"] = "riot_local"

            sig_enemy = compute_overlay_layout_signature("compact", demo_match, compact_team="enemy")
            sig_ally = compute_overlay_layout_signature("compact", demo_match, compact_team="ally")
            sig_both = compute_overlay_layout_signature("compact", demo_match, compact_team="both")
            self.assertEqual(sig_enemy[2], "match")
            self.assertEqual(sig_ally[2], "match_ally")
            self.assertEqual(sig_both[2], "match_both")
            self.assertEqual(sig_both[3], 10)

            h_enemy = estimate_overlay_content_height("compact", demo_match, compact_team="enemy")
            h_both = estimate_overlay_content_height("compact", demo_match, compact_team="both")
            self.assertGreater(h_both, h_enemy + 100)

            persisted_teams: list[str] = []
            fake_win32 = _FakeWin32Adapter()
            mgr = OverlayManager(
                enabled=True,
                mode="compact",
                hotkey="alt+x",
                team_hotkey="alt+c",
                compact_team="enemy",
                preview_provider=lambda: demo_match,
                on_compact_team_changed=lambda tm: persisted_teams.append(tm),
                win32_adapter=fake_win32,
            )
            mgr.start()
            try:
                time.sleep(0.08)
                # Outside INGAME/preview, only the main toggle hotkey is claimed
                self.assertTrue(any(h[0] == HOTKEY_ID for h in fake_win32.registered_hotkeys))
                self.assertFalse(any(h[0] == HOTKEY_TEAM_ID for h in fake_win32.registered_hotkeys))
                self.assertFalse(mgr.get_status()["team_hotkey_registered"])

                # Entering INGAME claims HOTKEY_TEAM_ID in compact mode
                mgr.update_from_live(demo_match)
                time.sleep(0.08)
                self.assertTrue(
                    any(h == (HOTKEY_TEAM_ID, MOD_ALT | MOD_NOREPEAT, 0x43) for h in fake_win32.registered_hotkeys)
                )
                self.assertTrue(mgr.get_status()["team_hotkey_registered"])

                # Mid-match toggle cycles enemy <-> ally cleanly without mutating saved default
                self.assertEqual(mgr.cycle_compact_team(), "ally")
                self.assertEqual(mgr.get_status()["compact_team"], "ally")
                self.assertEqual(mgr.get_status()["compact_team_default"], "enemy")
                self.assertEqual(mgr.cycle_compact_team(), "enemy")

                # Setting default 'both' persists and expands cycle both -> ally -> enemy -> both
                st_both = mgr.set_compact_team("both", persist=True)
                self.assertEqual(st_both["compact_team"], "both")
                self.assertEqual(st_both["compact_team_default"], "both")
                self.assertEqual(persisted_teams[-1], "both")
                self.assertEqual(mgr.cycle_compact_team(), "ally")
                self.assertEqual(mgr.cycle_compact_team(), "enemy")
                self.assertEqual(mgr.cycle_compact_team(), "both")

                # Returning to MENUS releases HOTKEY_TEAM_ID automatically
                mgr.update_from_live(demo_menus)
                time.sleep(0.08)
                self.assertIn(HOTKEY_TEAM_ID, fake_win32.unregistered_hotkeys)
                self.assertFalse(mgr.get_status()["team_hotkey_registered"])

                # Entering Preview Mode also activates HOTKEY_TEAM_ID for live testing
                mgr.set_preview(True)
                time.sleep(0.08)
                self.assertTrue(mgr.get_status()["team_hotkey_registered"])

                # Switching to Match Board releases HOTKEY_TEAM_ID
                mgr.configure(mode="board")
                time.sleep(0.08)
                self.assertFalse(mgr.get_status()["team_hotkey_registered"])
            finally:
                mgr.shutdown()

            # HTTP endpoint POST /api/overlay/team works both explicitly and as cycle
            backend = AsteriaBackend(settings_path=sp, overlay_win32_adapter=_FakeWin32Adapter())
            server = AsteriaServer(backend=backend, port=0)
            server.start()
            try:
                backend.set_overlay_preview(True)
                req_set = urllib.request.Request(
                    f"{server.base_url}/api/overlay/team",
                    data=json.dumps({"team": "both"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_set, timeout=8) as r:
                    ov1 = json.loads(r.read().decode("utf-8"))["overlay"]
                    self.assertEqual(ov1["compact_team"], "both")
                    self.assertEqual(load_settings(sp)["overlay_compact_team"], "both")

                req_cyc = urllib.request.Request(
                    f"{server.base_url}/api/overlay/team",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_cyc, timeout=8) as r:
                    ov2 = json.loads(r.read().decode("utf-8"))["overlay"]
                    self.assertEqual(ov2["compact_team"], "ally")
            finally:
                server.stop()


class TestGitHubAutoUpdater(unittest.TestCase):
    def test_semver_url_allowlist_env_sanitization_and_script(self) -> None:
        from asteria.updater import (
            build_windows_update_script,
            extract_sha256_digest,
            is_allowed_download_url,
            is_newer_version,
            sanitize_child_env,
            select_release_exe_asset,
        )

        self.assertTrue(is_newer_version("v1.1.0", "1.0.0"))
        self.assertTrue(is_newer_version("v1.10.0", "1.2.9"))
        self.assertTrue(is_newer_version("1.0.0", "1.0.0-beta.1"))
        self.assertFalse(is_newer_version("1.0.0", "1.0.0"))
        self.assertFalse(is_newer_version("v1.0.0-rc.1", "1.0.0"))
        self.assertFalse(is_newer_version("0.9.9", "1.0.0"))

        self.assertTrue(is_allowed_download_url("https://github.com/alimilow/asteria-tracker/releases/download/v1.1.0/AsteriaTracker.exe"))
        self.assertTrue(is_allowed_download_url("https://objects.githubusercontent.com/github-production-release-asset/123"))
        self.assertFalse(is_allowed_download_url("http://github.com/alimilow/asteria-tracker/releases/download/v1.1.0/AsteriaTracker.exe"))
        self.assertFalse(is_allowed_download_url("https://evil.example.com/AsteriaTracker.exe"))

        sha_sample = "a" * 64
        asset = select_release_exe_asset([
            {"name": "notes.txt", "browser_download_url": "https://github.com/a/b/notes.txt"},
            {"name": "AsteriaTracker.exe", "size": 1024, "digest": f"sha256:{sha_sample}", "browser_download_url": "https://github.com/a/b/AsteriaTracker.exe"},
        ])
        self.assertIsNotNone(asset)
        self.assertEqual(extract_sha256_digest(asset), sha_sample)

        cleaned = sanitize_child_env({
            "PATH": "C:\\Windows",
            "_PYI_APPLICATION_HOME_DIR": "C:\\Temp\\_MEI123",
            "_PYI_ARCHIVE_FILE": "C:\\AsteriaTracker.exe",
            "_MEIPASS2": "C:\\Temp\\_MEI123",
            "APPDATA": "C:\\Users\\Test\\AppData\\Roaming",
        })
        self.assertIn("PATH", cleaned)
        self.assertIn("APPDATA", cleaned)
        self.assertNotIn("_PYI_APPLICATION_HOME_DIR", cleaned)
        self.assertNotIn("_PYI_ARCHIVE_FILE", cleaned)
        self.assertNotIn("_MEIPASS2", cleaned)

        script = build_windows_update_script(
            Path("C:/Apps/100%/AsteriaTracker.exe"),
            Path("C:/Temp/staged.exe"),
            parent_pid=1234,
            bootloader_pid=5678,
        )
        self.assertIn("chcp 65001", script)
        self.assertIn("TARGET_PID=1234", script)
        self.assertIn("BOOTLOADER_PID=5678", script)
        self.assertIn("100%%", script)
        self.assertIn('set "_PYI_ARCHIVE_FILE="', script)
        self.assertIn('set "PYINSTALLER_RESET_ENVIRONMENT=1"', script)
        self.assertIn('set "ASTERIA_FORCE_SHOW=1"', script)
        self.assertIn("fail_restore", script)
        self.assertIn('start "" "%TARGET%"', script)

    def test_updater_check_download_verify_and_install_lifecycle(self) -> None:
        import hashlib
        from asteria.updater import UpdateManager

        exe_bytes = b"MZ" + (b"\x90" * 4094)
        good_sha = hashlib.sha256(exe_bytes).hexdigest()

        class _FakeStreamResp:
            def __init__(self, status_code: int, *, json_data=None, chunks=None, url: str = "", headers=None) -> None:
                self.status_code = status_code
                self._json = json_data
                self._chunks = chunks or []
                self.url = url
                self.headers = headers or {}

            def json(self):
                return self._json

            def iter_content(self, chunk_size: int = 65536):
                for ch in self._chunks:
                    yield ch

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _FakeHttpSession:
            def __init__(self, release_payload: dict[str, Any], payload_bytes: bytes) -> None:
                self.release_payload = release_payload
                self.payload_bytes = payload_bytes

            def get(self, url: str, **kwargs):
                if "api.github.com" in url:
                    return _FakeStreamResp(200, json_data=self.release_payload, url=url)
                mid = len(self.payload_bytes) // 2
                return _FakeStreamResp(
                    200,
                    chunks=[self.payload_bytes[:mid], self.payload_bytes[mid:]],
                    url="https://objects.githubusercontent.com/asteria-release",
                    headers={"Content-Length": str(len(self.payload_bytes))},
                )

        release_json = {
            "tag_name": "v1.2.0",
            "name": "Asteria Tracker v1.2.0",
            "body": "- In-Game Overlay\n- Corner Resize\n- GitHub Auto-Updater",
            "html_url": "https://github.com/alimilow/asteria-tracker/releases/tag/v1.2.0",
            "published_at": "2026-12-03T18:00:00Z",
            "draft": False,
            "prerelease": False,
            "assets": [
                {
                    "name": "AsteriaTracker.exe",
                    "size": len(exe_bytes),
                    "digest": f"sha256:{good_sha}",
                    "browser_download_url": "https://github.com/alimilow/asteria-tracker/releases/download/v1.2.0/AsteriaTracker.exe",
                }
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            upd_dir = Path(tmp) / "updates"
            fake_exe = Path(tmp) / "AsteriaTracker.exe"
            fake_exe.write_bytes(b"MZOLD")

            # 1. Valid check -> download -> SHA-256 verified -> frozen self-replace script launched
            exit_called = threading.Event()
            sess_ok = _FakeHttpSession(release_json, exe_bytes)
            mgr = UpdateManager(
                current_version="1.0.0",
                updates_dir=upd_dir,
                is_frozen=True,
                current_executable=fake_exe,
                http_session=sess_ok,
                on_request_exit=exit_called.set,
                min_valid_exe_bytes=128,
            )

            st_check = mgr.check_for_updates(async_run=False)
            self.assertEqual(st_check["status"], "available")
            self.assertTrue(st_check["update_available"])
            self.assertEqual(st_check["latest_version"], "1.2.0")
            self.assertEqual(st_check["asset_sha256"], good_sha)

            st_dl = mgr.download_update(async_run=False)
            self.assertEqual(st_dl["status"], "ready")
            self.assertEqual(st_dl["progress_pct"], 100)
            staged = Path(st_dl["staged_path"])
            self.assertTrue(staged.is_file())
            self.assertEqual(staged.read_bytes(), exe_bytes)

            with patch("asteria.updater.subprocess.Popen") as mock_popen:
                res_inst = mgr.install_and_restart()
            self.assertTrue(res_inst["ok"])
            self.assertEqual(res_inst["mode"], "self_replace")
            self.assertEqual(res_inst["update"]["status"], "installing")
            mock_popen.assert_called_once()
            popen_kwargs = mock_popen.call_args.kwargs
            self.assertFalse(any(k.startswith(("_PYI_", "_MEIPASS")) for k in popen_kwargs["env"]))
            self.assertEqual(popen_kwargs["creationflags"] & 0x00000008, 0)  # Must never set DETACHED_PROCESS
            self.assertNotEqual(popen_kwargs["creationflags"] & 0x08000000, 0)  # CREATE_NO_WINDOW
            self.assertEqual(popen_kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(popen_kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(popen_kwargs["stderr"], subprocess.DEVNULL)
            self.assertTrue((upd_dir / "apply_update.cmd").is_file())
            self.assertTrue(exit_called.wait(timeout=1.5))

            # 2. Tampered SHA-256 must be rejected and cleaned up
            bad_sess = _FakeHttpSession(release_json, b"MZ" + (b"\x41" * 4094))
            mgr_bad = UpdateManager(
                current_version="1.0.0",
                updates_dir=upd_dir / "bad",
                is_frozen=True,
                current_executable=fake_exe,
                http_session=bad_sess,
                min_valid_exe_bytes=128,
            )
            mgr_bad.check_for_updates(async_run=False)
            st_bad = mgr_bad.download_update(async_run=False)
            self.assertEqual(st_bad["status"], "error")
            self.assertIn("SHA-256", st_bad["error"])
            self.assertFalse((upd_dir / "bad" / "AsteriaTracker-1.2.0.exe").exists())

            # 3. Non-MZ payload (e.g. HTML error page) rejected immediately
            html_sess = _FakeHttpSession(release_json, b"<html>not an exe</html>" + b" " * 4073)
            mgr_html = UpdateManager(
                current_version="1.0.0",
                updates_dir=upd_dir / "html",
                is_frozen=True,
                current_executable=fake_exe,
                http_session=html_sess,
                min_valid_exe_bytes=128,
            )
            mgr_html.check_for_updates(async_run=False)
            st_html = mgr_html.download_update(async_run=False)
            self.assertEqual(st_html["status"], "error")

            # 4. Source mode NEVER overwrites python.exe
            mgr_src = UpdateManager(
                current_version="1.0.0",
                updates_dir=upd_dir / "src",
                is_frozen=False,
                http_session=sess_ok,
                min_valid_exe_bytes=128,
            )
            mgr_src.check_for_updates(async_run=False)
            mgr_src.download_update(async_run=False)
            with patch("asteria.updater.subprocess.Popen") as mock_exp:
                res_src = mgr_src.install_and_restart()
            self.assertTrue(res_src["ok"])
            self.assertEqual(res_src["mode"], "source_open_folder")
            self.assertFalse(res_src["update"]["can_self_update"])
            mock_exp.assert_called_once()

            # 5. Cleanup removes leftover artifacts cleanly
            mgr.cleanup_old_artifacts()
            self.assertFalse((upd_dir / "apply_update.cmd").exists())

    def test_windows_update_script_real_execution_and_force_show(self) -> None:
        from asteria.updater import (
            CREATE_NEW_PROCESS_GROUP,
            CREATE_NO_WINDOW,
            _escape_cmd_value,
            build_windows_update_script,
        )
        from main import should_start_in_background

        # Post-update relaunch must show window even when start_minimized is enabled
        bg_settings = {"run_in_background": True, "start_minimized": True}
        self.assertTrue(should_start_in_background(bg_settings, env={}, tray_active=True))
        env_show = {"ASTERIA_FORCE_SHOW": "1"}
        self.assertFalse(should_start_in_background(bg_settings, env=env_show, tray_active=True))
        self.assertNotIn("ASTERIA_FORCE_SHOW", env_show)
        self.assertFalse(should_start_in_background(bg_settings, cli_background=True, cli_show=True, env={}, tray_active=True))

        if sys.platform != "win32":
            return

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            app_dir = base / "Carpeta (Música & 100%)"
            upd_dir = base / "AppData (José & Co)" / "updates"
            app_dir.mkdir(parents=True)
            upd_dir.mkdir(parents=True)

            target = app_dir / "AsteriaTracker.exe"
            staged = upd_dir / "AsteriaTracker-1.2.1.exe"
            err_log = upd_dir / "last_update_error.log"
            target.write_bytes(b"OLD_BINARY")
            staged.write_bytes(b"NEW_BINARY")
            err_log.write_text("old error", encoding="utf-8")

            sleeper = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(0.5)"],
                creationflags=CREATE_NO_WINDOW,
            )
            marker = base / "relaunched.txt"
            probe_py = base / "probe.py"
            probe_py.write_text(
                "import os, sys\n"
                "with open(sys.argv[1], 'w', encoding='utf-8') as f:\n"
                "    pyi = [k for k in os.environ if k.startswith(('_PYI_', '_MEIPASS'))]\n"
                "    f.write(f\"{os.getcwd()}|{os.environ.get('ASTERIA_FORCE_SHOW', '')}|{','.join(pyi)}\")\n",
                encoding="utf-8",
            )
            script_text = build_windows_update_script(
                target,
                staged,
                parent_pid=sleeper.pid,
                log_path=err_log,
            )
            relaunch_cmd = f'"{_escape_cmd_value(sys.executable)}" "{_escape_cmd_value(str(probe_py))}" "{_escape_cmd_value(str(marker))}"'
            script_text = script_text.replace('start "" "%TARGET%"', relaunch_cmd)
            script_path = upd_dir / "apply_update.cmd"
            script_path.write_text(script_text, encoding="utf-8")

            env = dict(os.environ)
            env["_PYI_ARCHIVE_FILE"] = "C:\\stale.exe"
            env["_MEIPASS2"] = "C:\\stale_mei"

            proc = subprocess.Popen(
                ["cmd.exe", "/d", "/c", "call", f".\\{script_path.name}"],
                cwd=str(upd_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
            rc = proc.wait(timeout=15)
            sleeper.wait(timeout=5)

            self.assertEqual(rc, 0)
            self.assertEqual(target.read_bytes(), b"NEW_BINARY")
            self.assertFalse(staged.exists())
            self.assertFalse(script_path.exists())
            self.assertFalse(err_log.exists())
            self.assertTrue(marker.is_file())
            cwd_seen, force_show_seen, pyi_seen = marker.read_text(encoding="utf-8").split("|")
            self.assertEqual(Path(cwd_seen).resolve(), app_dir.resolve())
            self.assertEqual(force_show_seen, "1")
            self.assertEqual(pyi_seen, "")

            # Rollback safety: missing staged file restores original target and writes error log
            rb_target = base / "rb" / "AsteriaTracker.exe"
            rb_upd = base / "rb" / "updates"
            rb_upd.mkdir(parents=True)
            rb_target.write_bytes(b"KEEP_OLD")
            rb_log = rb_upd / "last_update_error.log"
            rb_script = rb_upd / "apply_update.cmd"
            rb_text = build_windows_update_script(
                rb_target,
                rb_upd / "missing.exe",
                parent_pid=0,
                log_path=rb_log,
            ).replace('start "" "%TARGET%"', "rem skip relaunch")
            rb_script.write_text(rb_text, encoding="utf-8")
            proc_rb = subprocess.Popen(
                ["cmd.exe", "/d", "/c", "call", f".\\{rb_script.name}"],
                cwd=str(rb_upd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
            self.assertEqual(proc_rb.wait(timeout=10), 0)
            self.assertEqual(rb_target.read_bytes(), b"KEEP_OLD")
            self.assertTrue(rb_log.is_file())
            self.assertFalse(rb_script.exists())

    def test_updater_server_endpoints_and_config_persistence(self) -> None:
        from asteria.updater import UpdateManager
        from main import WindowApi

        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            self.assertTrue(load_settings(sp)["auto_check_updates"])
            saved = update_settings({"auto_check_updates": False}, sp)
            self.assertFalse(saved["auto_check_updates"])

            upd = UpdateManager(current_version="1.0.0", auto_check=False, updates_dir=Path(tmp) / "upd", is_frozen=False)
            backend = AsteriaBackend(settings_path=sp, overlay_win32_adapter=_FakeWin32Adapter(), updater=upd)
            server = AsteriaServer(backend=backend, port=0)
            server.start()
            try:
                with patch.object(backend.riot, "read_lockfile", return_value=None):
                    with urllib.request.urlopen(f"{server.base_url}/api/bootstrap", timeout=8) as r:
                        boot = json.loads(r.read().decode("utf-8"))
                        self.assertIn("update", boot)
                        self.assertEqual(boot["update"]["status"], "idle")

                    with urllib.request.urlopen(f"{server.base_url}/api/update", timeout=8) as r:
                        st = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(st["current_version"], "1.0.0")

                    api = WindowApi(backend=backend)
                    self.assertEqual(api.get_update_status()["current_version"], "1.0.0")
                    res = backend.save_settings({"auto_check_updates": True})
                    self.assertTrue(res["settings"]["auto_check_updates"])
                    self.assertTrue(res["update"]["auto_check_updates"])
            finally:
                server.stop()


class _FakeTrayAdapter:
    """In-memory fake Win32 tray adapter for deterministic background/tray tests."""

    def __init__(self, *, available: bool = True, fail_add: bool = False) -> None:
        self.available = available
        self.fail_add = fail_add
        self.icon_added = False
        self.tooltips: list[str] = []
        self.balloons: list[tuple[str, str]] = []
        self.menu_items_history: list[list[dict[str, Any]]] = []
        self.next_menu_cmd = 0
        self.events: list[str] = []
        self._queue: queue.Queue[int] = queue.Queue()

    def add_or_update_icon(self, tooltip: str) -> bool:
        if self.fail_add:
            return False
        self.icon_added = True
        self.tooltips.append(tooltip)
        self.events.append("add_or_update")
        return True

    def remove_icon(self) -> bool:
        self.icon_added = False
        self.events.append("remove")
        return True

    def show_balloon(self, title: str, body: str, tooltip: str) -> bool:
        self.balloons.append((title, body))
        self.events.append("balloon")
        return True

    def show_context_menu(self, items: list[dict[str, Any]]) -> int:
        self.menu_items_history.append(items)
        return self.next_menu_cmd

    def post_message(self, msg_id: int, wparam: int = 0, lparam: int = 0) -> bool:
        self._queue.put(int(msg_id))
        return True

    def run_message_loop(
        self,
        *,
        icon_path: Any,
        on_ready: Any,
        on_sync: Any,
        on_balloon: Any,
        on_left_click: Any,
        on_right_click: Any,
        on_wake_main: Any,
        on_system_shutdown: Any,
    ) -> None:
        from asteria.background_manager import (
            WM_APP_BALLOON,
            WM_APP_SHOW_MAIN,
            WM_APP_SYNC_TRAY,
            WM_CLOSE,
            WM_ENDSESSION,
        )

        if not self.available:
            on_ready(0)
            return

        on_sync()
        on_ready(4242)
        while True:
            msg = self._queue.get()
            if msg == WM_CLOSE:
                self.remove_icon()
                break
            elif msg == WM_APP_SYNC_TRAY:
                on_sync()
            elif msg == WM_APP_BALLOON:
                on_balloon()
            elif msg == WM_APP_SHOW_MAIN:
                on_wake_main()
            elif msg == WM_ENDSESSION:
                on_system_shutdown()
            elif msg == 0x9001:
                on_left_click()
            elif msg == 0x9002:
                on_right_click()


class _FakeStartupRegistry:
    """In-memory fake HKCU Startup registry for unit tests."""

    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.command = ""
        self.calls: list[tuple[bool, str]] = []

    def get_command(self) -> str:
        return self.command

    def is_enabled(self) -> bool:
        return bool(self.command)

    def set_enabled(self, enabled: bool, command: str = "") -> tuple[bool, str]:
        self.calls.append((bool(enabled), str(command)))
        if not self.available:
            return False, "unavailable"
        self.command = str(command) if enabled else ""
        return True, ""


class TestBackgroundModeAndTray(unittest.TestCase):
    def test_startup_command_tooltip_and_config_defaults(self) -> None:
        from asteria.background_manager import (
            build_startup_command,
            format_tray_tooltip,
            get_tray_strings,
        )

        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            defaults = load_settings(sp)
            self.assertTrue(defaults["run_in_background"])
            self.assertFalse(defaults["minimize_to_tray"])
            self.assertFalse(defaults["start_with_windows"])
            self.assertFalse(defaults["start_minimized"])

            updated = update_settings(
                {
                    "run_in_background": False,
                    "minimize_to_tray": True,
                    "start_with_windows": True,
                    "start_minimized": True,
                },
                sp,
            )
            self.assertFalse(updated["run_in_background"])
            self.assertTrue(updated["minimize_to_tray"])
            self.assertTrue(updated["start_with_windows"])
            self.assertTrue(updated["start_minimized"])

            fake_exe = Path(tmp) / "AsteriaTracker.exe"
            cmd_frozen_vis = build_startup_command(start_minimized=False, is_frozen=True, executable=fake_exe)
            cmd_frozen_bg = build_startup_command(start_minimized=True, is_frozen=True, executable=fake_exe)
            self.assertEqual(cmd_frozen_vis, f'"{fake_exe.resolve()}"')
            self.assertEqual(cmd_frozen_bg, f'"{fake_exe.resolve()}" --background')

            fake_py = Path(tmp) / "python.exe"
            fake_pyw = Path(tmp) / "pythonw.exe"
            fake_script = Path(tmp) / "main.py"
            fake_pyw.write_bytes(b"")
            cmd_src = build_startup_command(
                start_minimized=True,
                is_frozen=False,
                executable=fake_py,
                entry_script=fake_script,
            )
            self.assertIn("pythonw.exe", cmd_src)
            self.assertIn("--background", cmd_src)

        # Tooltips and localized strings
        self.assertIn("En segundo plano", format_tray_tooltip(None, language="es", hidden=True))
        self.assertIn("Running in background", format_tray_tooltip(None, language="en", hidden=True))
        live_ingame = {"source": "riot_local", "state": "INGAME", "map": {"name": "Ascent"}}
        self.assertIn("Ascent", format_tray_tooltip(live_ingame, language="es", hidden=True))
        self.assertIn("In Match", format_tray_tooltip(live_ingame, language="en", hidden=True))
        self.assertIn("Abrir", get_tray_strings("es")["open"])
        self.assertIn("Open", get_tray_strings("en")["open"])

    def test_background_manager_tray_menu_startup_and_balloon(self) -> None:
        from asteria.background_manager import (
            BackgroundManager,
            MENU_ID_HIDE,
            MENU_ID_OPEN,
            MENU_ID_QUIT,
            MENU_ID_TOGGLE_DISCORD,
            MENU_ID_TOGGLE_OVERLAY,
        )

        tray = _FakeTrayAdapter()
        reg = _FakeStartupRegistry()
        triggered: list[str] = []
        done_evt = threading.Event()

        def _mark(name: str) -> None:
            triggered.append(name)
            done_evt.set()

        mgr = BackgroundManager(
            run_in_background=True,
            minimize_to_tray=False,
            start_with_windows=False,
            start_minimized=False,
            language="es",
            overlay_enabled=True,
            discord_rpc_enabled=False,
            tray_adapter=tray,
            startup_registry=reg,
            is_frozen=True,
            executable=Path("C:/Apps/AsteriaTracker.exe"),
        )
        mgr.bind_handlers(
            on_show_window=lambda: _mark("show"),
            on_hide_window=lambda: _mark("hide"),
            on_quit_app=lambda: _mark("quit"),
            on_toggle_overlay=lambda: _mark("overlay"),
            on_toggle_discord_rpc=lambda: _mark("discord"),
            is_window_visible=lambda: not mgr.get_status()["window_hidden"],
        )

        self.assertTrue(mgr.start())
        try:
            self.assertTrue(mgr.is_tray_active())
            self.assertTrue(mgr.should_hide_on_close())
            self.assertFalse(mgr.should_hide_on_minimize())

            # Context menu when visible includes Hide option and reflects Overlay checkmark
            items_vis = mgr.build_menu_items()
            ids_vis = [it.get("id") for it in items_vis if not it.get("separator")]
            self.assertIn(MENU_ID_OPEN, ids_vis)
            self.assertIn(MENU_ID_HIDE, ids_vis)
            ov_item = next(it for it in items_vis if it.get("id") == MENU_ID_TOGGLE_OVERLAY)
            dc_item = next(it for it in items_vis if it.get("id") == MENU_ID_TOGGLE_DISCORD)
            self.assertTrue(ov_item["checked"])
            self.assertFalse(dc_item["checked"])

            # Balloon fires only once per session on first hide
            mgr.set_window_hidden(True, notify_first_time=True)
            mgr.set_window_hidden(False)
            mgr.set_window_hidden(True, notify_first_time=True)
            time.sleep(0.08)
            self.assertEqual(len(tray.balloons), 1)

            # Hidden menu omits Hide option
            items_hid = mgr.build_menu_items()
            ids_hid = [it.get("id") for it in items_hid if not it.get("separator")]
            self.assertNotIn(MENU_ID_HIDE, ids_hid)

            # Menu actions dispatch cleanly
            for cmd_id, expected in (
                (MENU_ID_OPEN, "show"),
                (MENU_ID_HIDE, "hide"),
                (MENU_ID_TOGGLE_OVERLAY, "overlay"),
                (MENU_ID_TOGGLE_DISCORD, "discord"),
                (MENU_ID_QUIT, "quit"),
            ):
                done_evt.clear()
                mgr.handle_menu_command(cmd_id)
                self.assertTrue(done_evt.wait(timeout=1.0), f"command {expected} did not fire")
                self.assertEqual(triggered[-1], expected)

            # Enabling Windows startup writes HKCU Run command (with --background when start_minimized=True)
            mgr.configure(start_with_windows=True, start_minimized=True, minimize_to_tray=True, sync_startup=True)
            self.assertTrue(reg.is_enabled())
            self.assertIn("--background", reg.get_command())
            self.assertTrue(mgr.should_hide_on_minimize())

            # Disabling run_in_background removes tray icon & strips --background from startup command
            done_evt.clear()
            mgr.configure(run_in_background=False)
            self.assertFalse(mgr.is_tray_active())
            self.assertFalse(mgr.should_hide_on_close())
            self.assertNotIn("--background", reg.get_command())
            # Window was hidden -> automatically restored when background mode disabled
            self.assertTrue(done_evt.wait(timeout=1.0))
            self.assertEqual(triggered[-1], "show")

            # Disabling Windows startup cleans registry entry
            mgr.configure(start_with_windows=False, sync_startup=True)
            self.assertFalse(reg.is_enabled())
        finally:
            mgr.shutdown()
            self.assertFalse(tray.icon_added)

    def test_window_api_and_server_background_lifecycle(self) -> None:
        from main import WindowApi

        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "settings.json"
            tray = _FakeTrayAdapter()
            reg = _FakeStartupRegistry()
            backend = AsteriaBackend(
                settings_path=sp,
                overlay_win32_adapter=_FakeWin32Adapter(),
                tray_adapter=tray,
                startup_registry=reg,
                start_tray=True,
            )
            calls: list[str] = []

            class _FakeDesktopWindow:
                def hide(self) -> None:
                    calls.append("hide")

                def show(self) -> None:
                    calls.append("show")

                def minimize(self) -> None:
                    calls.append("minimize")

                def restore(self) -> None:
                    calls.append("restore")

                def maximize(self) -> None:
                    calls.append("maximize")

                def destroy(self) -> None:
                    calls.append("destroy")

            api = WindowApi(backend=backend)
            api.attach(_FakeDesktopWindow())
            backend.background.bind_handlers(
                on_show_window=api.show_from_background,
                on_hide_window=api.hide_to_background,
                on_quit_app=api.quit_app,
                is_window_visible=api.is_visible,
            )
            server = AsteriaServer(backend=backend, port=0)
            server.start()
            try:
                # 1. Closing hides to background instead of destroying when run_in_background=True & tray active
                self.assertTrue(api.close())
                self.assertEqual(calls, ["hide"])
                self.assertFalse(api.is_visible())

                # 2. Restoring from tray shows window again
                self.assertTrue(api.show_from_background())
                self.assertEqual(calls, ["hide", "show"])
                self.assertTrue(api.is_visible())

                # 3. _on_closing() cancels WinForms close (returns False) while background mode is active
                cancel_result = api._on_closing()
                self.assertIs(cancel_result, False)
                time.sleep(0.06)
                self.assertFalse(api.is_visible())

                # Restore and test minimize_to_tray toggle
                self.assertTrue(api.show_from_background())
                self.assertTrue(api.minimize())
                self.assertEqual(calls[-1], "minimize")

                api.set_background_settings({"minimize_to_tray": True})
                self.assertTrue(api.minimize())
                self.assertEqual(calls[-1], "hide")
                self.assertFalse(api.is_visible())
                self.assertTrue(api.show_from_background())

                # 4. REST endpoints return live background state and sync startup registry
                with patch.object(backend.riot, "read_lockfile", return_value=None):
                    with urllib.request.urlopen(f"{server.base_url}/api/background", timeout=8) as r:
                        bg_st = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(bg_st["run_in_background"])
                        self.assertTrue(bg_st["tray_active"])
                        self.assertTrue(bg_st["can_hide"])
                        self.assertTrue(bg_st["can_quit"])

                    req = urllib.request.Request(
                        f"{server.base_url}/api/settings",
                        data=json.dumps({"start_with_windows": True, "start_minimized": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=8) as r:
                        saved_res = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(saved_res["settings"]["start_with_windows"])
                        self.assertTrue(saved_res["background"]["start_with_windows"])
                        self.assertTrue(reg.is_enabled())

                # 5. Tray overlay toggle flips persisted setting and invokes UI sync callback
                synced: list[bool] = []
                backend.set_ui_sync_callback(lambda: synced.append(True))
                backend._tray_toggle_overlay()
                self.assertTrue(load_settings(sp)["overlay_enabled"])
                self.assertEqual(len(synced), 1)

                # 6. quit_app() bypasses hide-on-close and truly destroys the window
                self.assertTrue(api.quit_app())
                self.assertEqual(calls[-1], "destroy")
            finally:
                server.stop()

    def test_win32_tray_struct_and_single_instance_guard(self) -> None:
        from asteria.background_manager import (
            SingleInstanceGuard,
            _NOTIFYICONDATAW,
        )

        # Verify 64-bit / 32-bit Windows NOTIFYICONDATAW struct size matches Win32 SDK ABI
        if sys.platform == "win32":
            expected_size = 976 if ctypes.sizeof(ctypes.c_void_p) == 8 else 956
            self.assertEqual(ctypes.sizeof(_NOTIFYICONDATAW), expected_size)

            unique_mutex = f"Local\\AsteriaTracker.TestMutex.{os.getpid()}.{time.time_ns()}"
            g1 = SingleInstanceGuard(unique_mutex)
            g2 = SingleInstanceGuard(unique_mutex)
            try:
                self.assertTrue(g1.acquire())
                self.assertFalse(g2.acquire())
            finally:
                g2.release()
                g1.release()

            # After release, a new guard can acquire cleanly
            g3 = SingleInstanceGuard(unique_mutex)
            try:
                self.assertTrue(g3.acquire())
            finally:
                g3.release()

    def test_custom_tray_menu_layout_positioning_sprites_and_context(self) -> None:
        from asteria import __version__
        from asteria.background_manager import BackgroundManager, MENU_ID_OPEN, MENU_ID_QUIT
        from asteria.tray_menu import (
            compute_tray_menu_layout,
            compute_tray_menu_position,
            get_tray_menu_palette,
            hit_test_tray_menu,
            next_selectable_index,
            rasterize_brand_logo_bgra,
            rasterize_circle_bgra,
            rasterize_menu_icon_bgra,
            rasterize_rounded_rect_bgra,
            rasterize_switch_bgra,
        )

        pal_dark = get_tray_menu_palette("dark", "#DF4B50")
        pal_light = get_tray_menu_palette("light", "#9A82DB")
        self.assertEqual(pal_dark["theme"], "dark")
        self.assertEqual(pal_dark["bg"], (20, 20, 22))
        self.assertEqual(pal_light["theme"], "light")
        self.assertEqual(pal_light["accent"], (154, 130, 219))

        tray = _FakeTrayAdapter()
        reg = _FakeStartupRegistry()
        mgr = BackgroundManager(
            language="es",
            overlay_enabled=True,
            discord_rpc_enabled=False,
            theme_mode="dark",
            accent_color="#DF4B50",
            tray_adapter=tray,
            startup_registry=reg,
        )
        items = mgr.build_menu_items()
        self.assertEqual(items[0]["icon"], "open")
        self.assertEqual(items[0]["id"], MENU_ID_OPEN)
        self.assertTrue(items[3]["toggle"])
        self.assertEqual(items[-1]["id"], MENU_ID_QUIT)
        self.assertTrue(items[-1]["danger"])

        mgr.update_live_state({"source": "riot_local", "state": "INGAME", "map": {"name": "Ascent"}})
        ctx = mgr.build_menu_context()
        self.assertEqual(ctx["version"], f"v{__version__}")
        self.assertEqual(ctx["status_kind"], "live")
        self.assertIn("Ascent", ctx["subtitle"])
        self.assertEqual(ctx["theme_mode"], "dark")

        mgr.configure(theme_mode="light", accent_color="#2DD4BF", language="en")
        ctx_en = mgr.build_menu_context()
        self.assertEqual(ctx_en["theme_mode"], "light")
        self.assertEqual(ctx_en["accent_color"], "#2DD4BF")
        self.assertIn("In Match", ctx_en["subtitle"])

        layout = compute_tray_menu_layout(items, scale=1.25, show_header=True)
        self.assertGreater(layout["width"], 300)
        self.assertGreater(layout["height"], 200)
        rows = layout["rows"]

        # Hit test hits selectable row 0, ignores separator
        r0 = rows[0]["rect"]
        self.assertEqual(hit_test_tray_menu(rows, (r0[0] + r0[2]) // 2, (r0[1] + r0[3]) // 2), 0)
        sep_idx = next(i for i, r in enumerate(rows) if r["separator"])
        sr = rows[sep_idx]["rect"]
        self.assertEqual(hit_test_tray_menu(rows, (sr[0] + sr[2]) // 2, (sr[1] + sr[3]) // 2), -1)

        # Keyboard stepping wraps and skips separators cleanly
        first_idx = next_selectable_index(rows, -1, 1)
        last_idx = next_selectable_index(rows, -1, -1)
        self.assertEqual(first_idx, 0)
        self.assertEqual(rows[last_idx]["id"], MENU_ID_QUIT)
        self.assertEqual(next_selectable_index(rows, last_idx, 1), first_idx)
        nxt = next_selectable_index(rows, sep_idx - 1, 1)
        self.assertFalse(rows[nxt]["separator"])

        # Positioning stays clamped inside both primary and negative-coord secondary monitor work rects
        for anchor, work in (
            ((1860, 1060), (0, 0, 1920, 1040)),      # bottom-right Windows taskbar
            ((1860, 16), (0, 40, 1920, 1080)),       # top taskbar
            ((4, 1060), (0, 0, 1920, 1040)),         # far-left overflow
            ((-240, 990), (-1920, 0, 0, 1040)),      # secondary left monitor
        ):
            px, py = compute_tray_menu_position(anchor[0], anchor[1], 256, 260, work)
            self.assertGreaterEqual(px, work[0])
            self.assertLessEqual(px + 256, work[2])
            self.assertGreaterEqual(py, work[1])
            self.assertLessEqual(py + 260, work[3])

        # Premultiplied BGRA sprite invariants (byte length == w*h*4 and RGB channels <= alpha)
        for sprite, exp_len in (
            (rasterize_brand_logo_bgra(20, pal_dark["monogram"], pal_dark["accent"]), 20 * 20 * 4),
            (rasterize_switch_bgra(30, 16, True, pal_dark["accent"], pal_dark["switch_off_bg"], pal_dark["switch_knob"]), 30 * 16 * 4),
            (rasterize_rounded_rect_bgra(244, 34, 8, pal_dark["hover_bg"]), 244 * 34 * 4),
            (rasterize_circle_bgra(7, pal_dark["status_live"]), 7 * 7 * 4),
            (rasterize_menu_icon_bgra("overlay", 15, pal_dark["icon_muted"]), 15 * 15 * 4),
        ):
            self.assertEqual(len(sprite), exp_len)
            for off in range(0, len(sprite), 4):
                a = sprite[off + 3]
                self.assertLessEqual(sprite[off], a)
                self.assertLessEqual(sprite[off + 1], a)
                self.assertLessEqual(sprite[off + 2], a)

    def test_win32_tray_adapter_isolated_dll_and_live_startup(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Windows-only Win32 tray host test")

        from asteria.background_manager import BackgroundManager, Win32TrayAdapter, _WNDCLASSEXW as _TrayWNDCLASSEXW
        from asteria.tray_menu import _WNDCLASSEXW as _MenuWNDCLASSEXW

        host_cls = f"AsteriaTrackerTrayTest.{os.getpid()}.{time.time_ns()}"
        menu_cls = f"AsteriaTrackerMenuTest.{os.getpid()}.{time.time_ns()}"
        adapter = Win32TrayAdapter(window_class=host_cls, window_title=host_cls)
        self.assertIsNotNone(adapter._custom_menu)
        assert adapter._custom_menu is not None
        adapter._custom_menu._window_class = menu_cls

        self.assertIsNot(adapter._custom_menu._user32, adapter._user32)
        self.assertEqual(adapter._user32.RegisterClassExW.argtypes, [ctypes.POINTER(_TrayWNDCLASSEXW)])
        self.assertEqual(adapter._custom_menu._user32.RegisterClassExW.argtypes, [ctypes.POINTER(_MenuWNDCLASSEXW)])

        reg = _FakeStartupRegistry()
        mgr = BackgroundManager(
            run_in_background=True,
            tray_adapter=adapter,
            startup_registry=reg,
        )
        try:
            started = mgr.start(wait_timeout=3.0)
            self.assertTrue(started)
            self.assertTrue(mgr.is_tray_active())
            self.assertTrue(adapter._custom_menu._ensure_class_registered())
            self.assertEqual(adapter._user32.RegisterClassExW.argtypes, [ctypes.POINTER(_TrayWNDCLASSEXW)])
        finally:
            try:
                if adapter._custom_menu._class_registered and adapter._custom_menu._user32:
                    adapter._custom_menu._user32.UnregisterClassW(menu_cls, ctypes.c_void_p(adapter._custom_menu._hinstance))
            except Exception:
                pass
            mgr.shutdown(timeout=3.0)
        self.assertFalse(mgr.is_tray_active())


class TestStabilityAndOfflineResilience(unittest.TestCase):
    def test_windows_discord_pipe_discovery_and_multi_pipe_handshake(self) -> None:
        import asyncio
        import struct
        from asteria.discord_rpc import (
            DiscordNotFound,
            InvalidPipe,
            _AsteriaPresence,
            discover_windows_discord_pipes,
        )

        self.assertEqual(len(discover_windows_discord_pipes()), 10)
        self.assertEqual(discover_windows_discord_pipes()[0], r"\\.\pipe\discord-ipc-0")
        self.assertEqual(discover_windows_discord_pipes(2), [r"\\.\pipe\discord-ipc-2"])

        if _AsteriaPresence is None:
            self.skipTest("pypresence is not installed")

        # Verify _AsteriaPresence skips missing/broken pipes (0, 1) and connects to pipe 2
        loop = asyncio.new_event_loop()
        try:
            pres = _AsteriaPresence("1234567890", loop=loop, connection_timeout=1, response_timeout=1)
            attempted: list[str] = []

            class _FakeWriter:
                def __init__(self) -> None:
                    self.writes: list[bytes] = []
                    self.closed = False

                def write(self, data: bytes) -> None:
                    self.writes.append(data)

                def close(self) -> None:
                    self.closed = True

            class _FakeReader:
                def __init__(self, payload: bytes) -> None:
                    self._buf = bytearray(payload)

                async def readexactly(self, n: int) -> bytes:
                    if len(self._buf) < n:
                        raise asyncio.IncompleteReadError(bytes(self._buf), n)
                    out = bytes(self._buf[:n])
                    del self._buf[:n]
                    return out

            ready_body = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            ready_frame = struct.pack("<ii", 1, len(ready_body)) + ready_body

            async def fake_create_rw(ipc_path: str) -> None:
                attempted.append(ipc_path)
                if ipc_path.endswith("-0"):
                    raise FileNotFoundError("no pipe 0")
                if ipc_path.endswith("-1"):
                    # Pipe exists but drops immediately during handshake
                    pres.sock_writer = _FakeWriter()
                    pres.sock_reader = _FakeReader(b"")
                    return
                pres.sock_writer = _FakeWriter()
                pres.sock_reader = _FakeReader(ready_frame)

            with patch("asteria.discord_rpc.sys.platform", "win32"), patch.object(
                pres, "create_reader_writer", side_effect=fake_create_rw
            ):
                loop.run_until_complete(pres.handshake())

            self.assertEqual(
                attempted,
                [
                    r"\\.\pipe\discord-ipc-0",
                    r"\\.\pipe\discord-ipc-1",
                    r"\\.\pipe\discord-ipc-2",
                ],
            )
            self.assertEqual(pres._connected_ipc_path, r"\\.\pipe\discord-ipc-2")

            # When every pipe fails, handshake raises DiscordNotFound cleanly
            async def fake_all_missing(ipc_path: str) -> None:
                raise InvalidPipe()

            with patch("asteria.discord_rpc.sys.platform", "win32"), patch.object(
                pres, "create_reader_writer", side_effect=fake_all_missing
            ):
                with self.assertRaises(DiscordNotFound):
                    loop.run_until_complete(pres.handshake())
        finally:
            loop.close()

    def test_henrik_circuit_breaker_and_riot_non_blocking_enrichment(self) -> None:
        import requests as req_mod

        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            henrik = HenrikClient(assets)
            rc = RiotLocalClient(assets, henrik=henrik)

            # 1. Henrik network timeout trips circuit breaker so subsequent lookups fail-fast in 0ms
            net_calls = 0

            def fake_timeout(url, headers=None, timeout=None):
                nonlocal net_calls
                net_calls += 1
                raise req_mod.ConnectTimeout("timed out")

            with patch.object(henrik._session, "get", side_effect=fake_timeout):
                self.assertIsNone(henrik.lookup_name_by_puuid("p-1", "key1"))
                self.assertTrue(henrik.is_puuid_lookup_in_cooldown())
                self.assertIsNone(henrik.lookup_name_by_puuid("p-2", "key1"))
                self.assertIsNone(henrik.lookup_name_by_puuid("p-3", "key1"))
            self.assertEqual(net_calls, 1)

            henrik.clear_cache()
            self.assertFalse(henrik.is_puuid_lookup_in_cooldown())

            # 2. _enrich_players respects time budget and picks up deferred players immediately on next poll
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p_self"}
            mmr_seen: list[str] = []

            def slow_other(shard, auth_arg, puuid):
                mmr_seen.append(puuid)
                if puuid == "p_slow" and mmr_seen.count("p_slow") == 1:
                    time.sleep(0.8)
                return {
                    **extract_peak_tier(None),
                    "current_tier": 15 if puuid == "p_self" else 18,
                    "peak_tier": 18,
                    "rr": 65,
                    "form": [],
                    "last_rr_change": 0,
                    "recent_matches": [],
                    "mmr_ok": True,
                    "upd_ok": True,
                }

            with patch.object(rc, "_fetch_names", return_value={"p_self": ("Ali", "rawr"), "p_slow": ("Slow", "123")}), patch.object(
                rc, "_fetch_player_mmr_and_form", side_effect=slow_other
            ):
                t0 = time.monotonic()
                first = rc._enrich_players(
                    "m-budget",
                    ["p_slow", "p_self"],
                    "na",
                    auth,
                    self_puuid="p_self",
                    time_budget_sec=0.2,
                )
                elapsed = time.monotonic() - t0
                # Returns promptly without blocking for the slow player, while p_self is resolved
                self.assertLess(elapsed, 0.75)
                self.assertTrue(first["p_self"]["mmr_ok"])
                self.assertEqual(first["p_self"]["current_tier"], 15)
                self.assertFalse(first["p_slow"]["mmr_ok"])

                # Next poll immediately retries deferred p_slow (no 4.5s penalty cooldown)
                second = rc._enrich_players(
                    "m-budget",
                    ["p_slow", "p_self"],
                    "na",
                    auth,
                    self_puuid="p_self",
                    time_budget_sec=2.0,
                )
                self.assertTrue(second["p_slow"]["mmr_ok"])
                self.assertEqual(second["p_slow"]["current_tier"], 18)

    def test_riot_recovery_past_five_retries_401_refresh_and_ffa_no_history(self) -> None:
        from asteria.riot_client import LockfileInfo

        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "old-tok", "entitlement_token": "ent", "puuid": "p_self"}
            fake_clock = [100.0]

            # 1. _pd_request_with_retry refreshes auth token on 401 and succeeds
            rc._active_lockfile = LockfileInfo("Riot Client", 1, 1234, "pwd", "https")
            seen_auth_headers: list[str] = []

            def fake_401_then_200(method, url, headers=None, **kwargs):
                seen_auth_headers.append((headers or {}).get("Authorization", ""))
                if len(seen_auth_headers) == 1:
                    return _FakeResponse(401)
                return _FakeResponse(200, [{"Subject": "p_self", "GameName": "Ali", "TagLine": "rawr"}])

            with patch.object(
                rc,
                "get_local_auth",
                return_value={"access_token": "fresh-tok", "entitlement_token": "ent2", "puuid": "p_self"},
            ), patch.object(rc._remote_session, "request", side_effect=fake_401_then_200):
                st, data = rc._pd_request_with_retry("PUT", "https://pd.na.a.pvp.net/name-service/v2/players", auth, json_body=["p_self"])
            self.assertEqual(st, 200)
            self.assertEqual(seen_auth_headers, ["Bearer old-tok", "Bearer fresh-tok"])
            self.assertEqual(auth["access_token"], "fresh-tok")

            # 2. _enrich_players never permanently gives up after 5 retries — heals on retry #6
            attempts = 0

            def fail_five_then_ok(shard, auth_arg, puuid):
                nonlocal attempts
                attempts += 1
                if attempts <= 5:
                    return {
                        **extract_peak_tier(None),
                        "form": [],
                        "last_rr_change": 0,
                        "recent_matches": [],
                        "mmr_ok": False,
                        "upd_ok": False,
                    }
                return {
                    **extract_peak_tier(None),
                    "current_tier": 12,
                    "peak_tier": 14,
                    "rr": 89,
                    "act_wins": 10,
                    "act_losses": 8,
                    "act_games": 18,
                    "act_winrate": 56,
                    "form": [],
                    "last_rr_change": 15,
                    "recent_matches": [],
                    "mmr_ok": True,
                    "upd_ok": True,
                }

            with patch("asteria.riot_client.time.monotonic", side_effect=lambda: fake_clock[0]), patch.object(
                rc, "_fetch_names", return_value={"p_self": ("dnnchzz", "31414")}
            ), patch.object(rc, "_fetch_player_mmr_and_form", side_effect=fail_five_then_ok):
                for _ in range(5):
                    res = rc._enrich_players("m-heal", ["p_self"], "na", auth)
                    self.assertFalse(res["p_self"]["mmr_ok"])
                    fake_clock[0] += 30.0
                healed = rc._enrich_players("m-heal", ["p_self"], "na", auth)
                self.assertTrue(healed["p_self"]["mmr_ok"])
                self.assertEqual(healed["p_self"]["current_tier"], 12)
                self.assertEqual(healed["p_self"]["rr"], 89)

            # 3. Deathmatch (FFA) skips /match-history calls and falls back to presence name
            called_urls: list[str] = []

            def fake_pd_dm(method, url, **kwargs):
                called_urls.append(url)
                if "/name-service/" in url:
                    return _FakeResponse(500)
                if "/competitiveupdates" in url:
                    return _FakeResponse(200, {"Matches": []})
                if "/mmr/v1/players/" in url:
                    return _FakeResponse(200, {})
                return _FakeResponse(200, {})

            dm_match = {
                "MatchID": "dm-no-hist-1",
                "MapID": "/Game/Maps/Ascent/Ascent",
                "MatchmakingData": {"QueueID": "deathmatch"},
                "Players": [
                    {
                        "Subject": "p_self",
                        "TeamID": "p_self",
                        "CharacterID": "cc8b64c8-4b25-4ff9-6e7f-37b4da43d235",
                        "PlayerIdentity": {"AccountLevel": 31, "Incognito": False},
                    }
                ],
            }
            all_pres = {"p_self": {"game_name": "dnnchzz", "game_tag": "31414", "competitive_tier": 12}}
            with patch.object(rc._remote_session, "request", side_effect=fake_pd_dm), patch(
                "asteria.riot_client.time.sleep"
            ):
                payload = rc._build_core_game_payload(dm_match, "p_self", "na", auth, all_pres["p_self"], all_pres)
            self.assertFalse(any("/match-history/" in u for u in called_urls))
            self.assertEqual(payload["lobby_players"][0]["riot_id"], "dnnchzz#31414")
            self.assertEqual(payload["lobby_players"][0]["agent"]["name"], "Deadlock")

    def test_stale_assets_cache_preserved_and_media_cache_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            # 1. Stale disk cache (>48h old) is still loaded immediately instead of discarded
            stale_payload = {
                "fetched_at": time.time() - 200000,
                "version": {"riotClientVersion": "release-99.01-shipping-1-1234567"},
                "tiers": {"tiers": []},
                "agents": [
                    {
                        "uuid": "cc8b64c8-4b25-4ff9-6e7f-37b4da43d235",
                        "displayName": "Deadlock",
                        "role": {"displayName": "Sentinel", "displayIcon": ""},
                        "displayIcon": "https://media.valorant-api.com/agents/cc8b64c8-4b25-4ff9-6e7f-37b4da43d235/displayicon.png",
                    }
                ],
                "maps": [],
                "seasons": [],
            }
            (cache_dir / "valorant_assets.json").write_text(json.dumps(stale_payload), encoding="utf-8")

            assets = AssetsService(cache_dir=cache_dir)
            with patch.object(assets, "_background_refresh_worker"):
                assets.ensure_loaded()
            self.assertTrue(assets.online_loaded)
            self.assertEqual(assets.client_version, "release-99.01-shipping-1-1234567")
            self.assertEqual(assets.get_agent("deadlock")["name"], "Deadlock")
            # Built-in fallback includes newer/complete roster (Deadlock, Brimstone, Chamber, Hush, Miks)
            for ag in ("Deadlock", "Brimstone", "Chamber", "Hush", "Miks", "KAY/O"):
                self.assertTrue(assets.get_agent(ag)["icon"].startswith("https://media.valorant-api.com/"))

            # 2. Media cache allowlist + disk cache hit + redirect fallback on offline
            deadlock_url = "https://media.valorant-api.com/agents/cc8b64c8-4b25-4ff9-6e7f-37b4da43d235/displayicon.png"
            self.assertEqual(assets.get_cached_media("https://evil.example/x.png")[2], "invalid")
            self.assertEqual(assets.get_cached_media("http://media.valorant-api.com/x.png")[2], "invalid")

            fake_png = b"\x89PNG\r\n\x1a\nFAKEPNGDATA"

            class _FakeImgResp:
                status_code = 200
                headers = {"Content-Type": "image/png"}
                content = fake_png

            with patch.object(assets._media_session, "get", return_value=_FakeImgResp()):
                data1, mime1, st1 = assets.get_cached_media(deadlock_url)
            self.assertEqual(st1, "fetched")
            self.assertEqual(mime1, "image/png")
            self.assertEqual(data1, fake_png)

            # Second request serves directly from disk cache with zero network calls
            with patch.object(assets._media_session, "get", side_effect=AssertionError("should not fetch")):
                data2, mime2, st2 = assets.get_cached_media(deadlock_url)
            self.assertEqual(st2, "hit")
            self.assertEqual(data2, fake_png)

            # HTTP server /api/media serves cached PNG (200) and rejects disallowed URLs (400)
            backend = AsteriaBackend(settings_path=cache_dir / "settings.json")
            backend.assets = assets
            server = AsteriaServer(backend=backend, port=0)
            server.start()
            try:
                from urllib.parse import quote as url_quote

                with urllib.request.urlopen(
                    f"{server.base_url}/api/media?url={url_quote(deadlock_url, safe='')}",
                    timeout=5,
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), fake_png)

                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(
                        f"{server.base_url}/api/media?url={url_quote('https://evil.example/a.png', safe='')}",
                        timeout=5,
                    )
                self.assertEqual(ctx.exception.code, 400)
            finally:
                server.stop()

    def test_efficient_hidden_name_disk_cache_friends_async_and_quota(self) -> None:
        from asteria.riot_client import LockfileInfo

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            assets = AssetsService(cache_dir=cache_dir)
            henrik = HenrikClient(assets)
            rc = RiotLocalClient(assets, henrik=henrik)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p_self"}
            lf = LockfileInfo("Riot Client", 1, 1234, "pwd", "https")

            # 1. Local /chat/v4/friends seeds incognito friends with 0 remote API calls
            with patch.object(
                rc,
                "_local_get",
                return_value={
                    "friends": [
                        {"puuid": "p_friend_incog", "game_name": "SecretFriend", "game_tag": "777"}
                    ]
                },
            ):
                rc._seed_names_from_friends(lf)
            self.assertEqual(rc._name_cache.get("p_friend_incog"), ("SecretFriend", "777"))

            # 2. Persistent disk cache survives across fresh RiotLocalClient instances (0ms, 0 API calls)
            self.assertTrue((cache_dir / "player_names.json").is_file())
            rc2 = RiotLocalClient(assets, henrik=henrik)
            self.assertEqual(rc2._name_cache.get("p_friend_incog"), ("SecretFriend", "777"))

            # 3. Async non-blocking Henrik fallback deduplicates in-flight lookups and patches match cache
            henrik_calls: list[str] = []
            release_ev = threading.Event()

            def slow_henrik(puuid: str, api_key: str):
                henrik_calls.append(puuid)
                release_ev.wait(timeout=2.0)
                return ("RevealedPro", "001")

            rc2._match_player_cache["m-async"] = {
                "p_hid": {
                    **extract_peak_tier(None),
                    "name": "Jugador",
                    "tag": "VAL",
                    "name_ok": False,
                    "mmr_ok": True,
                }
            }
            with patch.object(henrik, "lookup_name_by_puuid", side_effect=slow_henrik):
                t0 = time.monotonic()
                res1 = rc2._fetch_names_henrik(["p_hid"], "key1", match_id="m-async", wait_budget=0.05)
                dt = time.monotonic() - t0
                self.assertLess(dt, 0.4)
                self.assertNotIn("p_hid", res1)
                # Duplicate call while in-flight must NOT spawn a second request
                rc2._fetch_names_henrik(["p_hid"], "key1", match_id="m-async", wait_budget=0.02)
                self.assertEqual(henrik_calls, ["p_hid"])

                # Row reports incognito_resolving=True while background lookup is running
                row_inflight = rc2._build_player_row(
                    {"Subject": "p_hid", "PlayerIdentity": {"AccountLevel": 50, "Incognito": True}},
                    "p_self",
                    rc2._match_player_cache["m-async"],
                    {},
                    reveal_hidden_names=True,
                )
                self.assertTrue(row_inflight["incognito_resolving"])
                self.assertFalse(row_inflight["incognito_revealed"])

                # Release worker -> match cache and disk cache update automatically
                release_ev.set()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and "p_hid" not in rc2._name_cache:
                    time.sleep(0.02)

            self.assertEqual(rc2._name_cache.get("p_hid"), ("RevealedPro", "001"))
            self.assertEqual(rc2._match_player_cache["m-async"]["p_hid"]["name"], "RevealedPro")
            self.assertTrue(rc2._match_player_cache["m-async"]["p_hid"]["name_ok"])

            # 4. Henrik quota & negative cache (404 miss cache, 429 rate-limit pause, 401 key block)
            h2 = HenrikClient(assets)
            calls_404 = 0

            def fake_404(url, headers=None, timeout=None):
                nonlocal calls_404
                calls_404 += 1
                return _FakeResponse(404, {})

            with patch.object(h2._session, "get", side_effect=fake_404):
                self.assertIsNone(h2.lookup_name_by_puuid_smart("p-miss", "k1"))
                self.assertEqual(calls_404, 2)  # tried v2 + v1 once
                self.assertTrue(h2.is_puuid_known_miss("p-miss"))
                # Second call served from negative cache -> 0 HTTP requests
                self.assertIsNone(h2.lookup_name_by_puuid_smart("p-miss", "k1"))
                self.assertEqual(calls_404, 2)

            calls_429 = 0

            def fake_429(url, headers=None, timeout=None):
                nonlocal calls_429
                calls_429 += 1
                return _FakeResponse(429, {}, headers={"Retry-After": "45"})

            with patch.object(h2._session, "get", side_effect=fake_429):
                self.assertIsNone(h2.lookup_name_by_puuid_smart("p-a", "k1"))
                self.assertTrue(h2.is_puuid_lookup_in_cooldown("k1"))
                self.assertIsNone(h2.lookup_name_by_puuid_smart("p-b", "k1"))
                self.assertEqual(calls_429, 1)

            h2.clear_cache()
            calls_401 = 0

            def fake_401(url, headers=None, timeout=None):
                nonlocal calls_401
                calls_401 += 1
                return _FakeResponse(401, {})

            with patch.object(h2._session, "get", side_effect=fake_401):
                self.assertIsNone(h2.lookup_name_by_puuid_smart("p-a", "bad-key"))
                self.assertTrue(h2.is_puuid_lookup_in_cooldown("bad-key"))
                self.assertFalse(h2.is_puuid_lookup_in_cooldown("other-key"))
                self.assertIsNone(h2.lookup_name_by_puuid_smart("p-b", "bad-key"))
                self.assertEqual(calls_401, 1)


class TestPartyDetectionImprovements(unittest.TestCase):
    def test_fetch_own_party_refreshes_401_and_retries(self) -> None:
        from asteria.riot_client import LockfileInfo

        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            rc._active_lockfile = LockfileInfo("Riot Client", 1, 1234, "pwd", "https")
            auth = {"access_token": "expired-tok", "entitlement_token": "ent", "puuid": "p_self"}
            seen_auth: list[str] = []

            def fake_glz_get(url, headers=None, timeout=None):
                seen_auth.append((headers or {}).get("Authorization", ""))
                if len(seen_auth) == 1:
                    return _FakeResponse(401)
                if "/parties/v1/players/" in url:
                    return _FakeResponse(200, {"CurrentPartyID": "party-401-ok"})
                if "/parties/v1/parties/party-401-ok" in url:
                    return _FakeResponse(
                        200,
                        {"ID": "party-401-ok", "Members": [{"Subject": "p_self"}, {"Subject": "p_mate"}]},
                    )
                return _FakeResponse(404)

            with patch.object(
                rc,
                "get_local_auth",
                return_value={"access_token": "fresh-tok", "entitlement_token": "ent2", "puuid": "p_self"},
            ), patch.object(rc._remote_session, "get", side_effect=fake_glz_get):
                party = rc._fetch_own_party(
                    "https://glz-latam-1.na.a.pvp.net",
                    "p_self",
                    rc._riot_headers(auth),
                    auth=auth,
                )

            assert party is not None
            self.assertEqual(party["ID"], "party-401-ok")
            self.assertEqual([m["Subject"] for m in party["Members"]], ["p_self", "p_mate"])
            self.assertEqual(seen_auth[0], "Bearer expired-tok")
            self.assertEqual(seen_auth[1], "Bearer fresh-tok")
            self.assertEqual(auth["access_token"], "fresh-tok")

    def test_expanded_history_window_and_draw_zero_rr_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p1"}
            seen_urls: list[str] = []
            now_ms = int(time.time() * 1000)

            def fake_req(method, url, **kwargs):
                seen_urls.append(url)
                if "/competitiveupdates" in url:
                    return _FakeResponse(
                        200,
                        {
                            "Matches": [
                                {
                                    "MatchID": f"m-{i}",
                                    "RankedRatingEarned": 15 if i % 2 == 0 else -12,
                                    "MatchStartTime": now_ms - i * 3600 * 1000,
                                    "MapID": "/Game/Maps/Ascent/Ascent",
                                }
                                for i in range(20)
                            ]
                        },
                    )
                if "/mmr/v1/players/" in url:
                    return _FakeResponse(200, {})
                return _FakeResponse(404)

            with patch.object(rc._remote_session, "request", side_effect=fake_req):
                res = rc._fetch_player_mmr_and_form("na", auth, "p1")

            self.assertTrue(any("endIndex=20" in u for u in seen_urls if "/competitiveupdates" in u))
            self.assertEqual(len(res["recent_matches"]), 20)
            self.assertEqual(len(res["form"]), 5)
            self.assertEqual(res["recent_matches"][0]["queue"], "competitive")
            self.assertGreater(res["recent_matches"][0]["start_time"], 0)

            # Draw (+2 RR = W vs 0 RR = D) and demotion shield (-18 RR = L vs 0 RR = D) match; W vs L does not
            players = [
                {"Subject": "e0", "TeamID": "Red"},
                {"Subject": "e1", "TeamID": "Red"},
                {"Subject": "e2", "TeamID": "Red"},
                {"Subject": "e3", "TeamID": "Red"},
                {"Subject": "e4", "TeamID": "Red"},
                {"Subject": "e5", "TeamID": "Red"},
            ]
            enriched = {
                "e0": {"recent_matches": [{"match_id": "draw-1", "result": "W"}]},
                "e1": {"recent_matches": [{"match_id": "draw-1", "result": "D"}]},
                "e2": {"recent_matches": [{"match_id": "shield-1", "result": "L"}]},
                "e3": {"recent_matches": [{"match_id": "shield-1", "result": "D"}]},
                "e4": {"recent_matches": [{"match_id": "wl-1", "result": "W"}]},
                "e5": {"recent_matches": [{"match_id": "wl-1", "result": "L"}]},
            }
            groups = rc._assign_party_groups(players, {}, enriched=enriched, match_party_cache={}, known_premades={})
            self.assertEqual(groups["e0"]["group"], groups["e1"]["group"])
            self.assertEqual(groups["e2"]["group"], groups["e3"]["group"])
            self.assertNotIn("e4", groups)
            self.assertNotIn("e5", groups)

    def test_enrich_players_retries_upd_ok_false_without_repeating_mmr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "p1"}
            fake_clock = [200.0]
            mmr_calls: list[str] = []
            upd_calls: list[str] = []

            def fake_mmr(shard, auth_arg, puuid):
                mmr_calls.append(puuid)
                return {
                    **extract_peak_tier(None),
                    "current_tier": 20,
                    "peak_tier": 21,
                    "rr": 50,
                    "form": [],
                    "last_rr_change": 0,
                    "recent_matches": [],
                    "mmr_ok": True,
                    "upd_ok": False,
                    "history_ok": False,
                }

            def fake_upd_only(shard, auth_arg, puuid, *, fetch_history_for_parties=True):
                upd_calls.append(puuid)
                return {
                    "form": [{"result": "W", "rr_delta": 18, "map": "Ascent"}],
                    "last_rr_change": 18,
                    "recent_matches": [{"match_id": "m-recovered", "result": "W", "start_time": 123, "queue": "competitive"}],
                    "upd_ok": True,
                    "history_ok": False,
                    "rescue_tier": 0,
                    "rescue_rr": 0,
                }

            with patch("asteria.riot_client.time.monotonic", side_effect=lambda: fake_clock[0]), patch.object(
                rc, "_fetch_names", return_value={"p1": ("User1", "LAT")}
            ), patch.object(rc, "_fetch_player_mmr_and_form", side_effect=fake_mmr), patch.object(
                rc, "_fetch_player_updates_only", side_effect=fake_upd_only
            ):
                first = rc._enrich_players("m-upd-retry", ["p1"], "na", auth)
                self.assertTrue(first["p1"]["mmr_ok"])
                self.assertFalse(first["p1"]["upd_ok"])
                self.assertEqual(first["p1"]["recent_matches"], [])

                fake_clock[0] = 202.0
                rc._enrich_players("m-upd-retry", ["p1"], "na", auth)
                self.assertEqual(len(upd_calls), 0)

                fake_clock[0] = 206.0
                second = rc._enrich_players("m-upd-retry", ["p1"], "na", auth)
                self.assertEqual(len(mmr_calls), 1)
                self.assertEqual(len(upd_calls), 1)
                self.assertTrue(second["p1"]["upd_ok"])
                self.assertEqual(second["p1"]["current_tier"], 20)
                self.assertEqual(second["p1"]["recent_matches"][0]["match_id"], "m-recovered")

    def test_match_details_party_id_confirmation_rejection_and_trio_rescue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            now_ms = int(time.time() * 1000)

            # Confirm non-latest shared match as duo, reject false-positive latest shared match, rescue 3rd trio member
            rc._record_match_detail_parties({
                "matchInfo": {"matchId": "m-old-duo", "gameStartMillis": now_ms - 3600 * 1000, "queueID": "competitive"},
                "players": [
                    {"subject": "a0", "teamId": "Blue", "partyId": "pid-duo", "gameName": "OldA", "tagLine": "1"},
                    {"subject": "a1", "teamId": "Blue", "partyId": "pid-duo", "gameName": "OldB", "tagLine": "2"},
                ],
            })
            rc._record_match_detail_parties({
                "matchInfo": {"matchId": "m-random", "gameStartMillis": now_ms - 1800 * 1000, "queueID": "competitive"},
                "players": [
                    {"subject": "r0", "teamId": "Blue", "partyId": "pid-r0"},
                    {"subject": "r1", "teamId": "Blue", "partyId": "pid-r1"},
                ],
            })
            rc._record_match_detail_parties({
                "matchInfo": {"matchId": "m-trio", "gameStartMillis": now_ms - 900 * 1000, "queueID": "swiftplay"},
                "players": [
                    {"subject": "t0", "teamId": "Red", "partyId": "pid-trio"},
                    {"subject": "t1", "teamId": "Red", "partyId": "pid-trio"},
                    {"subject": "t2", "teamId": "Red", "partyId": "pid-trio"},
                ],
            })

            players = [
                {"Subject": "a0", "TeamID": "Blue"},
                {"Subject": "a1", "TeamID": "Blue"},
                {"Subject": "r0", "TeamID": "Blue"},
                {"Subject": "r1", "TeamID": "Blue"},
                {"Subject": "t0", "TeamID": "Red"},
                {"Subject": "t1", "TeamID": "Red"},
                {"Subject": "t2", "TeamID": "Red"},
            ]
            enriched = {
                "a0": {"recent_matches": [{"match_id": "x0"}, {"match_id": "x1"}, {"match_id": "x2"}, {"match_id": "m-old-duo"}]},
                "a1": {"recent_matches": [{"match_id": "y0"}, {"match_id": "m-old-duo"}]},
                "r0": {"recent_matches": [{"match_id": "m-random", "result": "W"}]},
                "r1": {"recent_matches": [{"match_id": "m-random", "result": "W"}]},
                "t0": {"recent_matches": [{"match_id": "m-trio"}]},
                "t1": {"recent_matches": [{"match_id": "m-trio"}]},
                "t2": {"recent_matches": []},
            }
            groups = rc._assign_party_groups(players, {}, enriched=enriched)

            self.assertEqual(groups["a0"]["group"], groups["a1"]["group"])
            self.assertEqual(groups["a0"]["confidence"], "confirmed")
            self.assertEqual(groups["a0"]["size"], 2)

            self.assertNotIn("r0", groups)
            self.assertNotIn("r1", groups)

            self.assertEqual(groups["t0"]["group"], groups["t1"]["group"])
            self.assertEqual(groups["t1"]["group"], groups["t2"]["group"])
            self.assertEqual(groups["t0"]["confidence"], "confirmed")
            self.assertEqual(groups["t0"]["size"], 3)

    def test_phase2_all_queue_history_and_persistent_known_premades(self) -> None:
        from asteria.riot_client import LockfileInfo

        with tempfile.TemporaryDirectory() as tmp:
            assets = AssetsService(cache_dir=tmp)
            rc = RiotLocalClient(assets)
            auth = {"access_token": "tok", "entitlement_token": "ent", "puuid": "self_p"}
            now_ms = int(time.time() * 1000)

            def fake_mmr(shard, auth_arg, puuid):
                return {
                    **extract_peak_tier(None),
                    "current_tier": 18,
                    "peak_tier": 19,
                    "rr": 40,
                    "form": [],
                    "last_rr_change": 10,
                    "recent_matches": [{"match_id": f"old-ranked-{puuid}", "result": "W", "start_time": now_ms - 86400 * 1000, "queue": "competitive"}],
                    "mmr_ok": True,
                    "upd_ok": True,
                    "history_ok": False,
                }

            def fake_hist(shard, auth_arg, puuid, end_index=20):
                if puuid in ("e0", "e1"):
                    return True, [{"match_id": "sw-shared-1", "result": "", "start_time": now_ms - 600 * 1000, "queue": "swiftplay"}]
                return True, []

            def fake_detail(mid, shard, headers, auth_arg=None):
                if mid == "sw-shared-1":
                    return {
                        "matchInfo": {"matchId": "sw-shared-1", "gameStartMillis": now_ms - 600 * 1000, "queueID": "swiftplay"},
                        "players": [
                            {"subject": "e0", "teamId": "Red", "partyId": "sw-party-9", "gameName": "SwA", "tagLine": "1"},
                            {"subject": "e1", "teamId": "Red", "partyId": "sw-party-9", "gameName": "SwB", "tagLine": "2"},
                        ],
                    }
                return None

            with patch.object(
                rc, "_fetch_names", return_value={"e0": ("SwA", "1"), "e1": ("SwB", "2")}
            ), patch.object(rc, "_fetch_player_mmr_and_form", side_effect=fake_mmr), patch.object(
                rc, "_fetch_player_match_history", side_effect=fake_hist
            ), patch.object(rc, "_get_cached_match_detail", side_effect=fake_detail):
                enr = rc._enrich_players(
                    "m-phase2",
                    ["e0", "e1"],
                    "na",
                    auth,
                    team_by_puuid={"e0": "Red", "e1": "Red"},
                    own_party_puuids=set(),
                )

            self.assertTrue(enr["e0"]["history_ok"])
            self.assertTrue(enr["e1"]["history_ok"])
            groups = rc._assign_party_groups(
                [{"Subject": "e0", "TeamID": "Red"}, {"Subject": "e1", "TeamID": "Red"}],
                {},
                enriched=enr,
            )
            self.assertEqual(groups["e0"]["group"], groups["e1"]["group"])
            self.assertEqual(groups["e0"]["confidence"], "confirmed")
            self.assertTrue((Path(tmp) / "known_premades.json").is_file())

            # Fresh instance reloads known_premades.json and detects returning duo with zero recent overlap
            rc2 = RiotLocalClient(assets)
            groups2 = rc2._assign_party_groups(
                [{"Subject": "e0", "TeamID": "Red"}, {"Subject": "e1", "TeamID": "Red"}],
                {},
                enriched={"e0": {"recent_matches": []}, "e1": {"recent_matches": []}},
            )
            self.assertEqual(groups2["e0"]["group"], groups2["e1"]["group"])
            self.assertEqual(groups2["e0"]["confidence"], "likely")

            # get_own_profile records match-details partyId pairs into known_premades
            own_detail = {
                "matchInfo": {"matchId": "own-m1", "gameStartMillis": now_ms - 1200 * 1000, "queueID": "competitive"},
                "players": [
                    {"subject": "self_p", "teamId": "Blue", "partyId": "own-pid-1", "gameName": "Me", "tagLine": "1"},
                    {"subject": "friend_p", "teamId": "Blue", "partyId": "own-pid-1", "gameName": "Fr", "tagLine": "2"},
                ],
            }

            def fake_profile_pd(method, url, auth_arg, **kwargs):
                if "/match-history/" in url:
                    return 200, {"History": [{"MatchID": "own-m1"}]}
                if "/competitiveupdates" in url:
                    return 200, {"Matches": []}
                return 200, {}

            with patch.object(rc2, "read_lockfile", return_value=LockfileInfo("Riot Client", 1, 1234, "pwd", "https")), patch.object(
                rc2, "get_local_auth", return_value=auth
            ), patch.object(rc2, "_get_local_self_identity", return_value=("Me", "1")), patch.object(
                rc2, "detect_region_shard", return_value=("latam", "na")
            ), patch.object(rc2, "_fetch_names", return_value={"self_p": ("Me", "1")}), patch.object(
                rc2, "_fetch_player_mmr_and_form", return_value={**extract_peak_tier(None), "form": [], "last_rr_change": 0, "recent_matches": [], "mmr_ok": True, "upd_ok": True}
            ), patch.object(rc2, "_pd_request_with_retry", side_effect=fake_profile_pd), patch.object(
                rc2, "_get_cached_match_detail", return_value=own_detail
            ):
                rc2.get_own_profile({"region": "auto"})

            self.assertIn(("friend_p", "self_p"), rc2._known_premades)

    def test_asteria_presence_connect_reuses_loop_fast_busy_pipe_and_read_output(self) -> None:
        import asyncio
        import struct
        from asteria.discord_rpc import (
            PipeClosed,
            RPC_PIPE_OPEN_TIMEOUT_SECONDS,
            ServerError,
            _AsteriaPresence,
        )

        if _AsteriaPresence is None:
            self.skipTest("pypresence is not installed")

        class _FakeWriter:
            def __init__(self) -> None:
                self.writes: list[bytes] = []
                self.closed = False

            def write(self, data: bytes) -> None:
                self.writes.append(data)

            def close(self) -> None:
                self.closed = True

        class _ChunkedReader:
            def __init__(self, chunks: list[bytes]) -> None:
                self._buf = bytearray()
                for c in chunks:
                    self._buf.extend(c)
                self._chunks = list(chunks)

            async def readexactly(self, n: int) -> bytes:
                if len(self._buf) < n:
                    raise asyncio.IncompleteReadError(bytes(self._buf), n)
                out = bytes(self._buf[:n])
                del self._buf[:n]
                return out

        pres = _AsteriaPresence("1234567890", connection_timeout=5, response_timeout=1)
        init_loop = pres.loop
        try:
            ready_body = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            ready_frame = struct.pack("<ii", 1, len(ready_body)) + ready_body
            attempted: list[str] = []

            async def fake_connect_rw(ipc_path: str) -> None:
                attempted.append(ipc_path)
                if ipc_path.endswith("-0"):
                    await asyncio.sleep(5.0)
                    return
                pres.sock_writer = _FakeWriter()
                pres.sock_reader = _ChunkedReader([ready_frame[:4], ready_frame[4:]])

            t0 = time.monotonic()
            with patch("asteria.discord_rpc.sys.platform", "win32"), patch.object(
                pres, "create_reader_writer", side_effect=fake_connect_rw
            ):
                pres.connect()
            elapsed = time.monotonic() - t0

            self.assertIs(pres.loop, init_loop)
            self.assertEqual(
                attempted,
                [r"\\.\pipe\discord-ipc-0", r"\\.\pipe\discord-ipc-1"],
            )
            self.assertEqual(pres._connected_ipc_path, r"\\.\pipe\discord-ipc-1")
            self.assertLess(elapsed, RPC_PIPE_OPEN_TIMEOUT_SECONDS + 1.25)

            # Frame split across header/body reads succeeds via readexactly
            ok_body = json.dumps({"cmd": "SET_ACTIVITY", "evt": None, "data": {"name": "Asteria Tracker"}}).encode("utf-8")
            ok_hdr = struct.pack("<II", 1, len(ok_body))
            pres.sock_reader = _ChunkedReader([ok_hdr, ok_body])
            out = pres.loop.run_until_complete(pres.read_output())
            self.assertEqual(out["cmd"], "SET_ACTIVITY")

            # Opcode-2 CLOSE frame without 'evt' raises PipeClosed cleanly instead of KeyError
            close_body = json.dumps({"code": 4000, "message": "close"}).encode("utf-8")
            pres.sock_reader = _ChunkedReader([struct.pack("<II", 2, len(close_body)) + close_body])
            with self.assertRaises(PipeClosed):
                pres.loop.run_until_complete(pres.read_output())

            # evt == 'ERROR' frame raises ServerError
            err_body = json.dumps({"evt": "ERROR", "data": {"code": 5000, "message": "bad payload"}}).encode("utf-8")
            pres.sock_reader = _ChunkedReader([struct.pack("<II", 1, len(err_body)) + err_body])
            with self.assertRaises(ServerError):
                pres.loop.run_until_complete(pres.read_output())
        finally:
            if pres.loop is not None and not pres.loop.is_closed():
                pres.loop.close()


if __name__ == "__main__":
    unittest.main()
