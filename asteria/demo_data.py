"""Rich interactive demo & preview data using real valorant-api.com assets."""

from __future__ import annotations

import hashlib
from typing import Any

from .assets_service import (
    MODE_LABELS,
    AssetsService,
    compute_selected_act_summary,
    get_live_mode_meta,
    normalize_mode,
)


def _clamp_tier(tier: int) -> int:
    if tier <= 2:
        return 0
    return max(3, min(27, int(tier)))


def _make_demo_form(pattern: list[tuple[str, int, str]]) -> list[dict[str, Any]]:
    return [{"result": r, "rr_delta": d, "map": m} for r, d, m in pattern]


def get_demo_live(
    scenario: str,
    rank_tier: int,
    assets: AssetsService,
    reveal_hidden_names: bool = True,
) -> dict[str, Any]:
    """Build realistic demo Live Game payloads for 'ingame', 'deathmatch', 'pregame', or 'menus'."""
    scenario = (scenario or "ingame").lower()
    self_tier = _clamp_tier(rank_tier)

    # Generate balanced ranks around the chosen rank_tier so the lobby feels realistic
    def near_tier(offset: int) -> int:
        if self_tier == 0:
            return 15
        return max(3, min(27, self_tier + offset))

    def peak_from(t: int, boost: int) -> int:
        return min(27, max(t, t + boost))

    ally_specs = [
        ("Asteria", "VAL", True, 224, 1, "Fade", self_tier, 431 if self_tier == 27 else 78, peak_from(self_tier, 1), 41, 33, 1.26, 29,
         [("W", 22, "Corrode"), ("W", 19, "Haven"), ("L", -14, "Ascent"), ("W", 21, "Lotus"), ("W", 18, "Split")]),
        ("juno", "LAT", False, 212, 1, "Neon", near_tier(-1), 64, peak_from(self_tier, 1), 38, 35, 1.18, 26,
         [("W", 20, "Ascent"), ("L", -15, "Split"), ("W", 19, "Corrode"), ("W", 22, "Haven"), ("W", 18, "Lotus")]),
        ("lumen", "MX1", False, 236, 1, "Clove", near_tier(-1), 41, peak_from(self_tier, 1), 44, 40, 1.14, 24,
         [("W", 18, "Corrode"), ("W", 21, "Haven"), ("L", -17, "Bind"), ("L", -14, "Ascent"), ("W", 20, "Split")]),
        ("harrow", "LAS", False, 248, 0, "Vyse", near_tier(0), 88, peak_from(self_tier, 1), 47, 39, 1.21, 29,
         [("W", 24, "Lotus"), ("W", 17, "Ascent"), ("W", 19, "Haven"), ("L", -15, "Sunset"), ("L", -16, "Corrode")]),
        ("tilde", "VAL", False, 192, 0, "Reyna", near_tier(-2), 22, peak_from(self_tier, 0), 33, 34, 1.07, 23,
         [("L", -18, "Bind"), ("L", -15, "Abyss"), ("W", 21, "Corrode"), ("L", -16, "Split"), ("W", 19, "Ascent")]),
    ]

    enemy_specs = [
        ("kestrel", "999", False, 268, 2, "Fade", near_tier(0), 75, peak_from(self_tier, 1), 52, 47, 1.19, 27,
         [("W", 21, "Haven"), ("W", 18, "Corrode"), ("W", 19, "Abyss"), ("L", -17, "Split"), ("W", 20, "Ascent")]),
        ("mossy", "LAN", False, 176, 2, "Reyna", near_tier(-1), 18, peak_from(self_tier, 0), 29, 31, 1.04, 22,
         [("W", 20, "Corrode"), ("L", -18, "Lotus"), ("L", -16, "Bind"), ("L", -14, "Ascent"), ("W", 19, "Haven")]),
        ("oriel", "GG", False, 304, 0, "Clove", near_tier(1), 455 if near_tier(1) == 27 else 84, peak_from(self_tier, 1), 61, 52, 1.31, 31,
         [("W", 23, "Corrode"), ("W", 21, "Split"), ("L", -13, "Bind"), ("W", 19, "Haven"), ("W", 22, "Ascent")]),
        ("pax", "VAL", False, 204, 0, "Sage", near_tier(-1), 53, peak_from(self_tier, 0), 36, 36, 0.98, 21,
         [("L", -17, "Sunset"), ("W", 18, "Lotus"), ("W", 20, "Ascent"), ("L", -15, "Corrode"), ("L", -16, "Haven")]),
        ("zenith", "PRO", False, 255, 0, "Tejo", near_tier(0), 67, peak_from(self_tier, 1), 49, 41, 1.22, 28,
         [("W", 22, "Abyss"), ("L", -14, "Split"), ("W", 19, "Corrode"), ("W", 20, "Ascent"), ("L", -15, "Bind")]),
    ]

    def build_rows(specs: list[tuple[Any, ...]], lock_states: list[str], *, in_lobby: bool = False) -> list[dict[str, Any]]:
        by_group: dict[int, list[str]] = {}
        for s in specs:
            g = int(s[4] or 0)
            if g > 0:
                by_group.setdefault(g, []).append(f"{s[0]}#{s[1]}")

        out: list[dict[str, Any]] = []
        for idx, (spec, lock_state) in enumerate(zip(specs, lock_states)):
            name, tag, is_self, level, party_g, agent_name, c_tier, rr, p_tier, wins, losses, kd, hs, form = spec
            games = wins + losses
            members = [m for m in by_group.get(party_g, []) if m != f"{name}#{tag}"] if party_g else []
            p_size = len(by_group.get(party_g, [])) if party_g else 1
            is_own = party_g == 1
            incognito = name == "zenith"
            agent_info = assets.get_agent(agent_name)
            is_revealed = bool(incognito and reveal_hidden_names)
            row_name = name if (not incognito or is_revealed) else agent_info["name"]
            row_tag = tag if (not incognito or is_revealed) else "Oculto"
            out.append({
                "puuid": f"demo-{name.lower()}",
                "name": row_name,
                "tag": row_tag,
                "riot_id": f"{row_name}#{row_tag}",
                "is_self": is_self,
                "incognito": incognito,
                "incognito_revealed": is_revealed,
                "level": level,
                "party_group": party_g,
                "is_own_party": is_own,
                "party_size": p_size,
                "party_confidence": "confirmed" if party_g else "",
                "party_color_idx": 0 if is_own else (1 + ((party_g - 2) % 4) if party_g else 0),
                "party_members": members,
                "in_lobby": in_lobby,
                "is_party_leader": is_self if in_lobby else False,
                "is_ready": True if (in_lobby and idx < 2) else (False if in_lobby else True),
                "player_card": "",
                "character_selection_state": lock_state,
                "agent": agent_info,
                "current_tier": assets.get_tier(c_tier),
                "rr": rr,
                "peak_tier": assets.get_tier(p_tier),
                "act_wins": wins,
                "act_losses": losses,
                "act_games": games,
                "act_winrate": round((wins / games) * 100),
                "kd": kd,
                "hs_pct": hs,
                "form": _make_demo_form(form),
            })
        return out

    if scenario == "menus":
        lobby_specs = ally_specs[:3]
        lobby_players = build_rows(lobby_specs, ["locked"] * len(lobby_specs), in_lobby=True)
        lobby_avg = assets.get_tier(round(sum(r["current_tier"]["tier"] for r in lobby_players) / len(lobby_players)))
        return {
            "source": "demo",
            "state": "MENUS",
            "lobby_state": "DEFAULT",
            "party_accessibility": "OPEN",
            "party_size": len(lobby_players),
            "demo_scenario": "menus",
            "match_id": "demo-menus",
            "queue_id": "competitive",
            "queue_label": "Competitivo",
            "mode_meta": get_live_mode_meta("competitive"),
            "server_label": "Ciudad de México",
            "map": assets.get_map("Corrode"),
            "score": {"ally": 0, "enemy": 0, "rounds": []},
            "ally_side": "",
            "enemy_side": "",
            "ally_avg_tier": lobby_avg,
            "enemy_avg_tier": assets.get_tier(0),
            "lobby_avg_tier": lobby_avg,
            "ally_team": lobby_players,
            "enemy_team": [],
            "lobby_players": lobby_players,
            "self_tier": self_tier,
            "status_message": "Vista previa del Lobby · Abre Valorant para ver a tu party real antes de entrar a partida.",
        }

    if scenario == "deathmatch":
        dm_specs = [
            (n, t, is_s, lv, 0, ag, ct, rr, pt, w, l, kd, hs, fm)
            for (n, t, is_s, lv, _, ag, ct, rr, pt, w, l, kd, hs, fm) in (ally_specs + enemy_specs)
        ] + [
            ("nyx", "AIM", False, 188, 0, "Jett", near_tier(-2), 49, peak_from(self_tier, 0), 27, 29, 1.15, 34,
             [("W", 19, "Bind"), ("W", 21, "Ascent"), ("L", -16, "Lotus"), ("W", 18, "Haven"), ("L", -15, "Split")]),
            ("kael", "777", False, 145, 0, "Iso", near_tier(-4), 31, peak_from(self_tier, -2), 18, 22, 1.09, 29,
             [("L", -18, "Abyss"), ("W", 20, "Bind"), ("W", 17, "Sunset"), ("L", -16, "Corrode"), ("W", 22, "Ascent")]),
        ]
        lobby_players = build_rows(dm_specs, ["locked"] * len(dm_specs))
        lobby_players.sort(key=lambda r: (1 if r["is_self"] else 0, r["current_tier"]["tier"], r["rr"]), reverse=True)
        avg_lobby = assets.get_tier(round(sum(r["current_tier"]["tier"] for r in lobby_players) / len(lobby_players)))
        return {
            "source": "demo",
            "state": "INGAME",
            "demo_scenario": "deathmatch",
            "match_id": "demo-dm-bind",
            "queue_id": "deathmatch",
            "queue_label": "Deathmatch",
            "mode_meta": get_live_mode_meta("deathmatch"),
            "server_label": "Ciudad de México",
            "map": assets.get_map("Bind"),
            "score": {"ally": 0, "enemy": 0, "rounds": []},
            "ally_side": "",
            "enemy_side": "",
            "ally_avg_tier": avg_lobby,
            "enemy_avg_tier": assets.get_tier(0),
            "lobby_avg_tier": avg_lobby,
            "ally_team": lobby_players,
            "enemy_team": [],
            "lobby_players": lobby_players,
            "self_tier": self_tier,
            "status_message": "Vista previa Deathmatch · Todos contra todos sin equipos ni rondas.",
        }

    if scenario == "pregame":
        lock_states = ["locked", "locked", "locked", "selected", "locked"]
        ally_team = build_rows(ally_specs, lock_states)
        avg_a = round(sum(r["current_tier"]["tier"] for r in ally_team) / len(ally_team))
        return {
            "source": "demo",
            "state": "PREGAME",
            "demo_scenario": "pregame",
            "match_id": "demo-pregame-haven",
            "queue_id": "competitive",
            "queue_label": "Competitivo · Selección",
            "mode_meta": get_live_mode_meta("competitive"),
            "server_label": "Ciudad de México",
            "map": assets.get_map("Haven"),
            "score": {"ally": 0, "enemy": 0, "rounds": []},
            "ally_side": "Attack",
            "enemy_side": "Defense",
            "ally_avg_tier": assets.get_tier(avg_a),
            "enemy_avg_tier": assets.get_tier(0),
            "lobby_avg_tier": assets.get_tier(0),
            "ally_team": ally_team,
            "enemy_team": [],
            "lobby_players": [],
            "self_tier": self_tier,
            "status_message": "Vista previa de Selección de Agente. Tus aliados aparecen con su rango, peak y racha antes de entrar al mapa.",
        }

    ally_team = build_rows(ally_specs, ["locked"] * len(ally_specs))
    enemy_team = build_rows(enemy_specs, ["locked"] * len(enemy_specs))
    avg_a = round(sum(r["current_tier"]["tier"] for r in ally_team) / len(ally_team))
    avg_e = round(sum(r["current_tier"]["tier"] for r in enemy_team) / len(enemy_team))
    winners = [
        "ally", "ally", "enemy", "ally", "enemy", "ally", "ally", "ally",
        "enemy", "ally", "enemy", "enemy", "ally", "ally", "ally",
    ]
    rounds = [{"round": i + 1, "winner": w} for i, w in enumerate(winners)]

    return {
        "source": "demo",
        "state": "INGAME",
        "demo_scenario": "ingame",
        "match_id": "demo-ingame-corrode",
        "queue_id": "competitive",
        "queue_label": "Competitivo",
        "mode_meta": get_live_mode_meta("competitive"),
        "server_label": "Ciudad de México",
        "map": assets.get_map("Corrode"),
        "score": {"ally": 10, "enemy": 5, "rounds": rounds},
        "ally_side": "Attack",
        "enemy_side": "Defense",
        "ally_avg_tier": assets.get_tier(avg_a),
        "enemy_avg_tier": assets.get_tier(avg_e),
        "lobby_avg_tier": assets.get_tier(0),
        "ally_team": ally_team,
        "enemy_team": enemy_team,
        "lobby_players": [],
        "self_tier": self_tier,
        "status_message": "Vista previa interactiva · Abre Valorant para que Asteria detecte tus partidas reales automáticamente.",
    }


def _build_demo_scoreboard(
    target_name: str,
    target_tag: str,
    target_agent: str,
    target_tier: int,
    k: int,
    d: int,
    a: int,
    acs: int,
    hs: int,
    adr: int,
    plc: str,
    qid: str,
    assets: AssetsService,
) -> dict[str, Any]:
    is_dm = qid == "deathmatch"
    layout = "ffa" if is_dm else "teams"

    def near(off: int) -> int:
        return 0 if target_tier == 0 else max(3, min(27, target_tier + off))

    ally_peers = [
        ("juno", "LAT", "Neon", near(-1), max(6, k - 3), max(5, d + 1), a + 2, max(145, acs - 28), max(16, hs - 3), max(95, adr - 20)),
        ("lumen", "MX1", "Clove", near(-1), max(5, k - 5), max(5, d + 2), a + 4, max(135, acs - 42), max(15, hs - 5), max(90, adr - 28)),
        ("harrow", "LAS", "Vyse", near(0), max(5, k - 6), max(5, d + 1), a + 1, max(130, acs - 54), max(18, hs - 2), max(88, adr - 34)),
        ("tilde", "VAL", "Reyna", near(-2), max(4, k - 8), max(6, d + 3), max(1, a - 1), max(120, acs - 68), max(14, hs - 6), max(82, adr - 42)),
    ]
    enemy_peers = [
        ("oriel", "GG", "Clove", near(1), max(7, k - 1), max(5, d + 1), a + 1, max(160, acs - 12), max(18, hs - 1), max(105, adr - 10)),
        ("kestrel", "999", "Fade", near(0), max(6, k - 4), max(6, d + 2), a + 3, max(145, acs - 31), max(17, hs - 3), max(96, adr - 22)),
        ("zenith", "PRO", "Tejo", near(0), max(5, k - 6), max(6, d + 2), a + 2, max(135, acs - 48), max(16, hs - 4), max(92, adr - 30)),
        ("mossy", "LAN", "Reyna", near(-1), max(4, k - 7), max(7, d + 3), max(1, a), max(122, acs - 63), max(14, hs - 6), max(84, adr - 40)),
        ("pax", "VAL", "Sage", near(-1), max(4, k - 9), max(7, d + 3), a + 2, max(112, acs - 79), max(13, hs - 7), max(78, adr - 48)),
    ]

    def make_sb_row(n: str, tg: str, ag: str, tr: int, kk: int, dd: int, aa: int, sc: int, hh: int, ad: int, team: str, target: bool, pl: str) -> dict[str, Any]:
        return {
            "puuid": f"demo-{n.lower()}",
            "name": n,
            "tag": tg,
            "riot_id": f"{n}#{tg}",
            "is_target": target,
            "team": team,
            "agent": assets.get_agent(ag),
            "tier": assets.get_tier(tr),
            "kills": kk,
            "deaths": dd,
            "assists": aa,
            "kd": round(kk / max(1, dd), 2),
            "acs": sc,
            "hs_pct": hh,
            "adr": ad,
            "placement": pl,
        }

    target_row = make_sb_row(target_name, target_tag, target_agent, target_tier, k, d, a, acs, hs, adr, "Blue", True, plc)
    ally_rows = [target_row] + [make_sb_row(*p, "Blue", False, "") for p in ally_peers]
    enemy_rows = [make_sb_row(*p, "Red", False, "") for p in enemy_peers]

    if layout == "ffa":
        dm_extra = [
            make_sb_row("nyx", "AIM", "Jett", near(-2), max(10, k - 11), d + 3, 2, acs - 55, hs - 4, adr - 26, "", False, ""),
            make_sb_row("kael", "777", "Iso", near(-3), max(8, k - 14), d + 4, 1, acs - 72, hs - 6, adr - 34, "", False, ""),
        ]
        all_rows = ally_rows + enemy_rows + dm_extra
        all_rows.sort(key=lambda r: (r["kills"], r["acs"]), reverse=True)
        for idx, row in enumerate(all_rows, start=1):
            row["placement"] = "MVP" if idx == 1 else (f"{idx}º" if idx <= 3 else "")
        return {"layout": "ffa", "ally_players": all_rows, "enemy_players": []}

    all_10 = sorted(ally_rows + enemy_rows, key=lambda r: (r["acs"], r["kills"]), reverse=True)
    for idx, row in enumerate(all_10, start=1):
        if not row["placement"]:
            row["placement"] = "MVP" if idx == 1 else (f"{idx}º" if idx <= 3 else "")
    ally_rows.sort(key=lambda r: (r["acs"], r["kills"]), reverse=True)
    enemy_rows.sort(key=lambda r: (r["acs"], r["kills"]), reverse=True)
    return {"layout": "teams", "ally_players": ally_rows, "enemy_players": enemy_rows}


def get_demo_profile(
    rank_tier: int,
    assets: AssetsService,
    name: str = "Asteria",
    tag: str = "VAL",
    region: str = "LATAM",
    mode: str = "all",
    act: str = "latest",
    seed_offset: int = 0,
) -> dict[str, Any]:
    """Generate realistic personal stats profile matching `rank_tier`, `mode`, and `act`."""
    tier = _clamp_tier(rank_tier)
    peak = min(27, max(tier, tier + 1))
    norm_mode = normalize_mode(mode)
    curr_tier_obj = assets.get_tier(tier)

    act_vi_id = "d816f426-48ea-f052-117f-9697a155b319"
    act_v_id = "8102cd81-43a0-d0d7-bd59-47b8fe9bed1b"
    act_iv_id = "4f0864e2-40af-28a4-de2c-0e9e64e75f23"

    w6 = 41 + (seed_offset % 15)
    l6 = 33 + ((seed_offset * 3) % 12)
    w5 = 52 + ((seed_offset * 5) % 18)
    l5 = 44 + ((seed_offset * 7) % 16)
    w4 = 38 + ((seed_offset * 2) % 14)
    l4 = 42 + ((seed_offset * 4) % 15)

    acts = [
        {
            "id": act_vi_id,
            "short": "e11a6",
            "label": assets.get_season_label(act_vi_id, "e11a6") or "V26 · ACT VI",
            "wins": w6,
            "losses": l6,
            "games": w6 + l6,
            "winrate": round((w6 / (w6 + l6)) * 100, 1),
            "end_tier": tier,
            "end_rr": 431 if tier == 27 else 78,
        },
        {
            "id": act_v_id,
            "short": "e11a5",
            "label": assets.get_season_label(act_v_id, "e11a5") or "V26 · ACT V",
            "wins": w5,
            "losses": l5,
            "games": w5 + l5,
            "winrate": round((w5 / (w5 + l5)) * 100, 1),
            "end_tier": peak,
            "end_rr": 64,
        },
        {
            "id": act_iv_id,
            "short": "e11a4",
            "label": assets.get_season_label(act_iv_id, "e11a4") or "V26 · ACT IV",
            "wins": w4,
            "losses": l4,
            "games": w4 + l4,
            "winrate": round((w4 / (w4 + l4)) * 100, 1),
            "end_tier": max(3, tier - 1) if tier >= 3 else 0,
            "end_rr": 32,
        },
    ]

    act_summary = compute_selected_act_summary(acts, act, curr_tier_obj, assets)
    selected_act = act_summary["act"]
    selected_act_label = act_summary["act_label"]

    match_defs = [
        ("m1", "competitive", act_vi_id, "Corrode", "Fade", "W", 13, 8, 22, 14, 9, 274, 31, 176, 22, "MVP", "Hace 42 min"),
        ("m2", "competitive", act_vi_id, "Haven", "Clove", "W", 13, 10, 19, 15, 11, 241, 28, 158, 19, "2º", "Hace 2 h"),
        ("m3", "swiftplay", act_vi_id, "Sunset", "Jett", "W", 5, 3, 11, 6, 3, 295, 33, 188, None, "MVP", "Hace 3 h"),
        ("m4", "competitive", act_vi_id, "Ascent", "Fade", "L", 10, 13, 17, 16, 8, 218, 26, 142, -14, "", "Hace 4 h"),
        ("m5", "deathmatch", act_vi_id, "Bind", "Reyna", "W", 40, 34, 40, 21, 5, 312, 39, 194, None, "MVP", "Hace 5 h"),
        ("m6", "unrated", act_vi_id, "Lotus", "Vyse", "L", 11, 13, 18, 15, 7, 232, 27, 152, None, "2º", "Ayer"),
        ("m7", "competitive", act_vi_id, "Lotus", "Vyse", "W", 13, 6, 20, 11, 6, 262, 30, 169, 21, "MVP", "Ayer"),
        ("m8", "competitive", act_v_id, "Split", "Jett", "W", 13, 11, 25, 19, 4, 289, 29, 184, 18, "MVP", "Hace 2 días"),
        ("m9", "competitive", act_v_id, "Bind", "Clove", "L", 9, 13, 14, 17, 10, 196, 24, 131, -17, "", "Hace 3 días"),
        ("m10", "swiftplay", act_v_id, "Abyss", "Neon", "L", 3, 5, 8, 7, 2, 224, 25, 148, None, "", "Hace 4 días"),
        ("m11", "competitive", act_iv_id, "Abyss", "Fade", "W", 13, 7, 18, 12, 12, 249, 27, 161, 20, "2º", "Hace 6 días"),
        ("m12", "competitive", act_iv_id, "Sunset", "Jett", "L", 11, 13, 21, 18, 3, 253, 32, 165, -15, "3º", "Hace 7 días"),
    ]

    matches = []
    agent_agg: dict[str, dict[str, Any]] = {}
    map_agg: dict[str, dict[str, Any]] = {}
    total_k = total_d = total_score = total_hs = total_adr = total_wins = 0
    total_available_for_mode = 0

    for mid, qid, sid, mname, aname, res, sa, se, k, d, a, acs, hs, adr, rrc, plc, when in match_defs:
        if norm_mode != "all" and qid != norm_mode:
            continue
        total_available_for_mode += 1
        if selected_act != "all" and sid != selected_act:
            continue

        map_info = assets.get_map(mname)
        agent_info = assets.get_agent(aname)
        if res == "W":
            total_wins += 1
        total_k += k
        total_d += d
        total_score += acs
        total_hs += hs
        total_adr += adr

        au = agent_info["uuid"]
        ag = agent_agg.setdefault(au, {**agent_info, "matches": 0, "wins": 0, "kills": 0, "deaths": 0, "acs": 0, "hs": 0})
        ag["matches"] += 1
        ag["wins"] += 1 if res == "W" else 0
        ag["kills"] += k
        ag["deaths"] += d
        ag["acs"] += acs
        ag["hs"] += hs

        mu = map_info["uuid"]
        mp = map_agg.setdefault(mu, {**map_info, "matches": 0, "wins": 0, "kills": 0, "deaths": 0})
        mp["matches"] += 1
        mp["wins"] += 1 if res == "W" else 0
        mp["kills"] += k
        mp["deaths"] += d

        matches.append({
            "match_id": mid,
            "mode_id": qid,
            "queue": MODE_LABELS.get(qid, qid.title()),
            "season_id": sid,
            "season_label": assets.get_season_label(sid),
            "map": map_info,
            "agent": agent_info,
            "result": res,
            "score_ally": sa,
            "score_enemy": se,
            "kills": k,
            "deaths": d,
            "assists": a,
            "kd": round(k / max(1, d), 2),
            "acs": acs,
            "hs_pct": hs,
            "adr": adr,
            "rr_change": rrc,
            "started_at": when,
            "duration_label": "9m 14s" if qid == "deathmatch" else ("14m 40s" if qid == "swiftplay" else "34m 18s"),
            "placement": plc,
            "scoreboard": _build_demo_scoreboard(name, tag, aname, tier, k, d, a, acs, hs, adr, plc, qid, assets),
        })

    n_m = len(matches)
    avg_hs = round(total_hs / n_m, 1) if n_m else 28.4
    head_pct = max(12, min(48, round(avg_hs)))
    body_pct = max(42, 92 - head_pct)
    leg_pct = max(2, 100 - head_pct - body_pct)

    use_act_winrate = norm_mode in ("all", "competitive") and act_summary["act_games"] > 0
    if use_act_winrate:
        display_winrate = act_summary["act_winrate"]
        winrate_sub = f"{selected_act_label} ({act_summary['act_wins']}V - {act_summary['act_losses']}D)"
    else:
        display_winrate = round((total_wins / n_m) * 100, 1) if n_m else 0.0
        winrate_sub = f"{n_m} partidas ({MODE_LABELS.get(norm_mode, norm_mode)})"

    rr_points = [
        ("m11", 24, 18, act_iv_id, "Abyss", "13 - 7", "Hace 6 días"),
        ("m-d2", 42, 18, act_iv_id, "Bind", "13 - 9", "Hace 6 días"),
        ("m12", 27, -15, act_iv_id, "Sunset", "11 - 13", "Hace 7 días"),
        ("m-d4", 47, 20, act_v_id, "Lotus", "13 - 8", "Hace 3 días"),
        ("m9", 30, -17, act_v_id, "Bind", "9 - 13", "Hace 3 días"),
        ("m8", 48, 18, act_v_id, "Split", "13 - 11", "Hace 2 días"),
        ("m7", 69, 21, act_vi_id, "Lotus", "13 - 6", "Ayer"),
        ("m4", 55, -14, act_vi_id, "Ascent", "10 - 13", "Hace 4 h"),
        ("m2", 74, 19, act_vi_id, "Haven", "13 - 10", "Hace 2 h"),
        ("m1", 96 if tier < 27 else 431, 22, act_vi_id, "Corrode", "13 - 8", "Hace 42 min"),
    ]
    filt_rr = [p for p in rr_points if selected_act == "all" or p[3] == selected_act] or rr_points
    rr_trend = []
    for idx, (mid, rr, d, sid, map_name, score_str, started_at) in enumerate(filt_rr, start=1):
        m_info = assets.get_map(map_name)
        rr_trend.append({
            "label": f"P{idx}",
            "match_id": mid,
            "map": m_info["name"],
            "map_splash": m_info.get("splash", ""),
            "rr": rr,
            "delta": d,
            "bonus": 2 if d >= 21 else 0,
            "tier": tier,
            "tier_name": curr_tier_obj.get("name", ""),
            "tier_icon": curr_tier_obj.get("small_icon") or curr_tier_obj.get("large_icon") or "",
            "season_id": sid,
            "score": score_str,
            "started_at": started_at,
            "result": "W" if d > 0 else "L",
        })

    return {
        "source": "demo",
        "status_note": "Perfil de vista previa · Inicia Valorant o configura tu Riot ID + API Key en Ajustes para tus stats reales.",
        "filters": {
            "mode": norm_mode,
            "mode_label": MODE_LABELS.get(norm_mode, norm_mode.title()),
            "act": selected_act,
            "act_label": selected_act_label,
        },
        "acts": acts,
        "player": {
            "puuid": "demo-self",
            "name": name,
            "tag": tag,
            "riot_id": f"{name}#{tag}",
            "region": region.upper(),
            "level": 224,
            "card_small": "",
            "card_wide": "",
        },
        "rank": {
            "current_tier": curr_tier_obj,
            "rr": 431 if tier == 27 else 78,
            "last_rr_change": 22,
            "peak_tier": assets.get_tier(peak),
            "peak_season": assets.get_season_label(act_v_id, "e11a5") or "V26 · ACT V",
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
            "acs": round(total_score / n_m) if n_m else 0,
            "hs_pct": avg_hs if n_m else 0.0,
            "adr": round(total_adr / n_m) if n_m else 0,
            "dda_r": 21,
            "matches_analyzed": n_m,
            "total_matches_unfiltered_by_act": total_available_for_mode,
            "hit_distribution": {"head": head_pct, "body": body_pct, "leg": leg_pct} if n_m else {"head": 0, "body": 0, "leg": 0},
        },
        "rr_trend": rr_trend,
        "top_agents": [
            {
                "uuid": ag["uuid"], "name": ag["name"], "role": ag["role"], "icon": ag["icon"],
                "matches": ag["matches"], "wins": ag["wins"],
                "winrate": round((ag["wins"] / ag["matches"]) * 100),
                "kd": round(ag["kills"] / max(1, ag["deaths"]), 2),
                "acs": round(ag["acs"] / ag["matches"]),
                "hs_pct": round(ag["hs"] / ag["matches"]),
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
        "matches": matches,
    }


def get_demo_search_player(
    name: str,
    tag: str,
    region: str,
    assets: AssetsService,
    mode: str = "all",
    act: str = "latest",
) -> dict[str, Any]:
    """Deterministic demo search profile when user tests search without a HenrikDev key."""
    digest = hashlib.sha256(f"{name.lower()}#{tag.lower()}".encode("utf-8")).digest()
    tier = 12 + (digest[0] % 15)  # Gold 1 .. Immortal 3
    profile = get_demo_profile(
        tier,
        assets,
        name=name,
        tag=tag,
        region=region,
        mode=mode,
        act=act,
        seed_offset=digest[6],
    )
    profile["source"] = "demo"
    profile["status_note"] = (
        "Vista previa sin API Key · Configura tu API Key gratuita de HenrikDev en Ajustes para consultar datos reales de cualquier jugador."
    )
    profile["player"]["level"] = 120 + (digest[1] % 200)
    profile["rank"]["rr"] = 12 + (digest[2] % 85)
    return profile
