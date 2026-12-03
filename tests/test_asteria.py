"""Automated verification suite for Asteria Tracker."""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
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
                        "/styles/material-you.css",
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


if __name__ == "__main__":
    unittest.main()
