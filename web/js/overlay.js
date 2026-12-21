/**
 * Asteria Tracker · Lightweight External In-Game Overlay Renderer
 * Updates the DOM strictly on data diff pushed from Python via window.__asteriaOverlayPush.
 */
(function () {
  "use strict";

  const SPLIT_A_LOGO_SVG =
    '<svg viewBox="56 56 400 400" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
    '<g fill="#FFFFFF">' +
    '<path d="M 256 71.4 L 290.1 134.4 L 157.2 379.8 L 77.7 400.7 Z"/>' +
    '<path d="M 305.2 162.3 L 434.3 400.7 L 354.8 379.8 L 271.1 225.3 Z"/>' +
    "</g>" +
    '<path fill="var(--ov-accent, #DF4B50)" d="M 256 319.1 L 277.7 358.1 L 316.7 379.8 L 277.7 401.5 L 256 440.5 L 234.3 401.5 L 195.3 379.8 L 234.3 358.1 Z"/>' +
    "</svg>";

  const FALLBACK_IMG =
    "data:image/svg+xml;utf8," +
    encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="6" fill="#18181D"/></svg>'
    );

  function mediaImgUrl(rawUrl) {
    const clean = String(rawUrl || "").trim();
    if (!clean) return "";
    if (clean.startsWith("https://media.valorant-api.com/")) {
      return `/api/media?url=${encodeURIComponent(clean)}`;
    }
    return clean;
  }

  const SHORT_RANK_MAP = {
    "Sin rango": "Unr",
    Unranked: "Unr",
    Hierro: "Iron",
    Iron: "Iron",
    Bronce: "Brz",
    Bronze: "Brz",
    Plata: "Sil",
    Silver: "Sil",
    Oro: "Gld",
    Gold: "Gld",
    Platino: "Plat",
    Platinum: "Plat",
    Diamante: "Dia",
    Diamond: "Dia",
    Ascendente: "Asc",
    Ascendant: "Asc",
    Inmortal: "Imm",
    Immortal: "Imm",
    Radiante: "Rad",
    Radiant: "Rad",
  };

  let lastSignature = "";
  let lastLayoutKey = "";
  let lastReportedHeight = 0;
  let currentScale = 1.0;
  let isInteractive = false;
  let isUserResizing = false;
  let shellResizeObserver = null;
  let settleTimerId = 0;
  let measureRafId = 0;

  const RESIZE_CURSORS = {
    n: "ns-resize",
    s: "ns-resize",
    e: "ew-resize",
    w: "ew-resize",
    nw: "nwse-resize",
    se: "nwse-resize",
    ne: "nesw-resize",
    sw: "nesw-resize",
  };

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function i18n() {
    return window.AsteriaI18n || {
      t: (k) => k,
      localizeRankName: (n) => n || "Unranked",
      localizeMode: (_m, _l, fb) => fb || "Valorant",
      localizeSide: (s) => s || "",
    };
  }

  function formatCompactRank(rawName, lang) {
    const loc = i18n().localizeRankName(rawName, lang);
    const parts = String(loc || "").trim().split(/\s+/);
    if (!parts[0]) return "—";
    const abbr = SHORT_RANK_MAP[parts[0]] || parts[0].slice(0, 4);
    return parts.length > 1 ? `${abbr} ${parts[1]}` : abbr;
  }

  function computeLobbyAvgTier(live) {
    if (!live) return null;
    if (live.lobby_avg_tier && Number(live.lobby_avg_tier.tier || 0) > 0) return live.lobby_avg_tier;
    const a = live.ally_avg_tier;
    const e = live.enemy_avg_tier;
    const at = Number(a?.tier || 0);
    const et = Number(e?.tier || 0);
    if (at > 0 && et > 0) return et >= at ? e : a;
    return at > 0 ? a : et > 0 ? e : null;
  }

  function partyBarClass(p) {
    if (!p || !p.party_group) return "";
    const idx = p.is_own_party ? 0 : Math.max(1, Math.min(4, Number(p.party_color_idx || 1)));
    return `party-bar-${idx}`;
  }

  function partyShortTag(p, lang) {
    if (!p || !p.party_group) return "";
    const sz = Number(p.party_size || 2);
    if (sz === 2) return "DUO";
    if (sz === 3) return "TRIO";
    return `${sz}P`;
  }

  function renderPerfCells(p, lang) {
    if (p.kd != null && p.hs_pct != null) {
      return {
        top: `${Number(p.kd).toFixed(2)} KD`,
        sub: `${p.hs_pct}% HS`,
      };
    }
    if (p.kd != null) {
      return {
        top: `${Number(p.kd).toFixed(2)} KD`,
        sub: `${p.act_winrate ?? 0}% WR`,
      };
    }
    const games = Number(p.act_games || 0);
    if (games > 0) {
      return {
        top: `${p.act_winrate ?? 0}% WR`,
        sub: `${p.act_wins ?? 0}W-${p.act_losses ?? 0}L`,
      };
    }
    return {
      top: "—",
      sub: lang === "en" ? "No act" : "Sin acto",
    };
  }

  function renderPlayerRow(p, lang, isBoard) {
    const I = i18n();
    const isLobby = Boolean(p.in_lobby);
    const avatar = isLobby
      ? mediaImgUrl(p.player_card || p.current_tier?.small_icon) || FALLBACK_IMG
      : mediaImgUrl(p.agent?.icon) || FALLBACK_IMG;
    const rankIcon = mediaImgUrl(p.current_tier?.small_icon || p.current_tier?.large_icon) || FALLBACK_IMG;
    const peakIcon = mediaImgUrl(p.peak_tier?.small_icon || p.peak_tier?.large_icon) || "";
    const isSyncing = Boolean(p.rank_loading) && Number(p.current_tier?.tier || 0) === 0;
    const rankLabel = isSyncing
      ? "..."
      : isBoard
      ? I.localizeRankName(p.current_tier?.name, lang)
      : formatCompactRank(p.current_tier?.name, lang);
    const rrLabel = isSyncing ? "" : `${p.rr ?? 0} RR`;
    const perf = renderPerfCells(p, lang);
    const pTag = partyShortTag(p, lang);
    const youWord = lang === "en" ? "YOU" : "TÚ";
    const subText = isLobby
      ? `#${p.tag || ""}`
      : p.character_selection_state === "selected"
      ? `${p.agent?.name || ""} · ...`
      : p.agent?.name || "";

    const peakHtml = isBoard
      ? peakIcon && Number(p.peak_tier?.tier || 0) >= 3
        ? `<img class="ov-peak-img" src="${esc(peakIcon)}" alt="" onerror="this.style.visibility='hidden'" />`
        : '<span class="ov-peak-img"></span>'
      : "";

    return `
      <div class="ov-row ${p.is_self ? "is-self" : ""} ${partyBarClass(p)}">
        <img class="ov-agent-img" src="${esc(avatar)}" alt="" onerror="this.src='${FALLBACK_IMG}'" />
        <div class="ov-player-col">
          <div class="ov-name-line">
            <span class="ov-name">${esc(p.name || "Jugador")}</span>
            ${p.is_self ? `<span class="ov-you-tag">${esc(youWord)}</span>` : ""}
            ${pTag ? `<span class="ov-party-dot">${esc(pTag)}</span>` : ""}
          </div>
          <span class="ov-agent-sub">${esc(subText)}</span>
        </div>
        <div class="ov-rank-col">
          <img class="ov-rank-img" src="${esc(rankIcon)}" alt="" onerror="this.style.display='none'" />
          <div class="ov-rank-text">
            <span class="ov-rank-name">${esc(rankLabel)}</span>
            ${rrLabel ? `<span class="ov-rank-rr tabular-nums">${esc(rrLabel)}</span>` : ""}
          </div>
        </div>
        ${peakHtml}
        <div class="ov-stats-col tabular-nums">
          <span class="ov-stat-top">${esc(perf.top)}</span>
          <span class="ov-stat-sub">${esc(perf.sub)}</span>
        </div>
      </div>
    `;
  }

  function renderHeader(snapshot, live, lang) {
    const I = i18n();
    const state = String(live?.state || "OFFLINE").toUpperCase();
    const modeMeta = live?.mode_meta || {};
    const layout = String(modeMeta.layout || "rounds").toLowerCase();
    const isFfa = layout === "ffa" || String(live?.queue_id || "").toLowerCase() === "deathmatch";
    const isPractice = layout === "practice";
    const isPregame = state === "PREGAME";
    const isMenus = state === "MENUS";
    const isOffline = !live || state === "OFFLINE";

    const mapName = isOffline
      ? "Asteria Tracker"
      : isMenus
      ? lang === "en"
        ? "Lobby"
        : "Lobby"
      : live.map?.name || "Valorant";

    const modeName = isOffline
      ? lang === "en"
        ? "Waiting for match"
        : "Esperando partida"
      : isPregame
      ? lang === "en"
        ? "Agent Select"
        : "Selección"
      : I.localizeMode(live.queue_id || modeMeta.mode_id, lang, live.queue_label, Boolean(live.is_custom || modeMeta.is_custom));

    const previewBadge = snapshot.preview
      ? `<span class="ov-preview-tag">${esc(lang === "en" ? "Preview" : "Vista previa")}</span>`
      : "";

    let scoreHtml = "";
    if (!isOffline && !isMenus && !isPregame && !isFfa && !isPractice) {
      const a = Number(live.score?.ally ?? 0);
      const e = Number(live.score?.enemy ?? 0);
      scoreHtml = `
        <span class="ov-score-pill tabular-nums">
          <span class="ov-score-ally">${a}</span>
          <span class="ov-score-sep">:</span>
          <span class="ov-score-enemy">${e}</span>
        </span>
      `;
    } else if (isPregame) {
      scoreHtml = `<span class="ov-state-chip">${esc(lang === "en" ? "PREGAME" : "SELECCIÓN")}</span>`;
    } else if (isFfa) {
      scoreHtml = `<span class="ov-state-chip">FFA</span>`;
    }

    const avgTier = computeLobbyAvgTier(live);
    const avgHtml =
      avgTier && Number(avgTier.tier || 0) >= 3
        ? `
          <span class="ov-avg-chip">
            <img src="${esc(mediaImgUrl(avgTier.small_icon || avgTier.large_icon) || FALLBACK_IMG)}" alt="" onerror="this.style.display='none'" />
            <span>${esc(formatCompactRank(avgTier.name, lang))}</span>
          </span>
        `
        : "";

    return `
      <header class="ov-header">
        <div class="ov-head-left">
          <span class="ov-logo">${SPLIT_A_LOGO_SVG}</span>
          <div class="ov-title-wrap">
            <span class="ov-map-title">${esc(mapName)}</span>
            <span class="ov-mode-sep">·</span>
            <span class="ov-mode-label">${esc(modeName)}</span>
          </div>
          ${previewBadge}
        </div>
        <div class="ov-head-right">
          ${scoreHtml}
          ${avgHtml}
        </div>
      </header>
    `;
  }

  function renderCompactBody(snapshot, live, lang) {
    const I = i18n();
    const state = String(live?.state || "OFFLINE").toUpperCase();
    if (!live || state === "OFFLINE") {
      return `
        <div class="ov-empty-box">
          <span class="ov-empty-title">${esc(lang === "en" ? "Ready for Valorant" : "Listo para Valorant")}</span>
          <span class="ov-empty-sub">${esc(
            lang === "en"
              ? "Live team ranks will appear automatically during Agent Select and In Match."
              : "Los rangos aparecerán automáticamente en Selección de Agente y En Partida."
          )}</span>
        </div>
      `;
    }

    const modeMeta = live.mode_meta || {};
    const isFfa = String(modeMeta.layout || "").toLowerCase() === "ffa" || String(live.queue_id || "").toLowerCase() === "deathmatch";
    const allyList = Array.isArray(live.ally_team) ? live.ally_team : [];
    const enemyList = Array.isArray(live.enemy_team) ? live.enemy_team : [];
    const lobbyList = Array.isArray(live.lobby_players) && live.lobby_players.length ? live.lobby_players : allyList;

    if (!isFfa && state === "INGAME" && enemyList.length > 0 && allyList.length > 0) {
      const compactTeam =
        snapshot.compact_team === "ally" || snapshot.compact_team === "both" ? snapshot.compact_team : "enemy";
      const teamHk = snapshot.team_hotkey_label || "";
      const tabs = [
        { id: "enemy", label: lang === "en" ? "Enemies" : "Enemigos" },
        { id: "ally", label: lang === "en" ? "Allies" : "Aliados" },
        { id: "both", label: lang === "en" ? "Both" : "Ambos" },
      ];
      const tabsHtml = tabs
        .map(
          (tab) => `
            <button
              class="ov-team-tab ${tab.id} ${compactTeam === tab.id ? "is-active" : ""}"
              type="button"
              role="tab"
              aria-selected="${compactTeam === tab.id ? "true" : "false"}"
              data-compact-team="${esc(tab.id)}"
            >${esc(tab.label)}</button>
          `
        )
        .join("");

      const activeAvg = compactTeam === "ally" ? live.ally_avg_tier : live.enemy_avg_tier;
      const avgLabel =
        compactTeam !== "both" && activeAvg && Number(activeAvg.tier || 0) >= 3
          ? `${lang === "en" ? "Avg" : "Prom"} ${I.localizeRankName(activeAvg.name, lang)}`
          : "";

      const metaHtml = `
        <div class="ov-subbar-meta">
          ${avgLabel ? `<span>${esc(avgLabel)}</span>` : ""}
          ${teamHk ? `<span class="ov-hotkey-kbd" title="${esc(lang === "en" ? "Switch team" : "Cambiar equipo")}">${esc(teamHk)}</span>` : ""}
        </div>
      `;

      let rosterHtml = "";
      if (compactTeam === "both") {
        const allyAvgShort =
          live.ally_avg_tier && Number(live.ally_avg_tier.tier || 0) >= 3
            ? `${lang === "en" ? "Avg" : "Prom"} ${formatCompactRank(live.ally_avg_tier.name, lang)}`
            : "";
        const enemyAvgShort =
          live.enemy_avg_tier && Number(live.enemy_avg_tier.tier || 0) >= 3
            ? `${lang === "en" ? "Avg" : "Prom"} ${formatCompactRank(live.enemy_avg_tier.name, lang)}`
            : "";
        rosterHtml = `
          <div class="ov-roster-list is-both">
            <div class="ov-section-head ally">
              <span>${esc(lang === "en" ? "Your Team" : "Tu Equipo")}</span>
              ${allyAvgShort ? `<span class="ov-section-avg">${esc(allyAvgShort)}</span>` : ""}
            </div>
            ${allyList.slice(0, 5).map((p) => renderPlayerRow(p, lang, false)).join("")}
            <div class="ov-section-divider" aria-hidden="true"></div>
            <div class="ov-section-head enemy">
              <span>${esc(lang === "en" ? "Enemy Team" : "Equipo Enemigo")}</span>
              ${enemyAvgShort ? `<span class="ov-section-avg">${esc(enemyAvgShort)}</span>` : ""}
            </div>
            ${enemyList.slice(0, 5).map((p) => renderPlayerRow(p, lang, false)).join("")}
          </div>
        `;
      } else {
        const activeRows = compactTeam === "ally" ? allyList.slice(0, 5) : enemyList.slice(0, 5);
        rosterHtml = `
          <div class="ov-roster-list">
            ${activeRows.map((p) => renderPlayerRow(p, lang, false)).join("")}
          </div>
        `;
      }

      return `
        <div class="ov-compact-body">
          <div class="ov-subbar is-switchable">
            <div class="ov-team-tabs" role="tablist" aria-label="${esc(lang === "en" ? "Team view" : "Vista de equipo")}">
              ${tabsHtml}
            </div>
            ${metaHtml}
          </div>
          ${rosterHtml}
        </div>
      `;
    }

    let label = "";
    let teamCls = "enemy";
    let rows = [];
    let avgTier = null;

    if (isFfa) {
      label = `Deathmatch (${lobbyList.length})`;
      teamCls = "ally";
      rows = lobbyList.slice(0, 8);
      avgTier = live.lobby_avg_tier;
    } else if (state === "MENUS") {
      label = lang === "en" ? `Your Lobby (${lobbyList.length})` : `Tu Lobby (${lobbyList.length})`;
      teamCls = "ally";
      rows = lobbyList.slice(0, 5);
      avgTier = live.lobby_avg_tier || live.ally_avg_tier;
    } else {
      label = lang === "en" ? "Your Team" : "Tu Equipo";
      teamCls = "ally";
      rows = allyList.slice(0, 5);
      avgTier = live.ally_avg_tier;
    }

    const avgLabel =
      avgTier && Number(avgTier.tier || 0) >= 3
        ? `${lang === "en" ? "Avg" : "Prom"} ${I.localizeRankName(avgTier.name, lang)}`
        : "";

    return `
      <div class="ov-compact-body">
        <div class="ov-subbar">
          <span class="ov-subbar-team ${teamCls}">${esc(label)}</span>
          <span>${esc(avgLabel)}</span>
        </div>
        <div class="ov-roster-list">
          ${rows.map((p) => renderPlayerRow(p, lang, false)).join("")}
        </div>
      </div>
    `;
  }

  function renderTeamPanel(title, side, avgTier, players, kind, lang) {
    const I = i18n();
    const sideText = side ? I.localizeSide(side, lang) : "";
    const avgHtml =
      avgTier && Number(avgTier.tier || 0) >= 3
        ? `
          <span class="ov-team-avg">
            <img src="${esc(mediaImgUrl(avgTier.small_icon || avgTier.large_icon) || FALLBACK_IMG)}" alt="" onerror="this.style.display='none'" />
            <span>${esc(I.localizeRankName(avgTier.name, lang))}</span>
          </span>
        `
        : "";

    return `
      <section class="ov-team-panel">
        <div class="ov-team-head">
          <div class="ov-team-head-left">
            <span class="ov-team-accent-bar ${kind}"></span>
            <span class="ov-team-title">${esc(title)}</span>
            ${sideText ? `<span class="ov-side-pill">${esc(sideText)}</span>` : ""}
          </div>
          ${avgHtml}
        </div>
        <div class="ov-board-rows">
          ${players.map((p) => renderPlayerRow(p, lang, true)).join("")}
        </div>
      </section>
    `;
  }

  function renderBoardBody(live, lang) {
    const state = String(live?.state || "OFFLINE").toUpperCase();
    if (!live || state === "OFFLINE") {
      return `
        <div class="ov-board-body is-single-col">
          <div class="ov-team-panel">
            <div class="ov-empty-box">
              <span class="ov-empty-title">${esc(lang === "en" ? "No active Valorant match" : "Sin partida activa de Valorant")}</span>
              <span class="ov-empty-sub">${esc(
                lang === "en"
                  ? "Open Valorant or use Preview Overlay in Settings to inspect the Match Board layout."
                  : "Abre Valorant o usa Vista Previa en Ajustes para inspeccionar el tablero completo."
              )}</span>
            </div>
          </div>
        </div>
      `;
    }

    const modeMeta = live.mode_meta || {};
    const isFfa = String(modeMeta.layout || "").toLowerCase() === "ffa" || String(live.queue_id || "").toLowerCase() === "deathmatch";
    const allyList = Array.isArray(live.ally_team) ? live.ally_team : [];
    const enemyList = Array.isArray(live.enemy_team) ? live.enemy_team : [];
    const lobbyList = Array.isArray(live.lobby_players) && live.lobby_players.length ? live.lobby_players : allyList;

    if (isFfa) {
      const I = i18n();
      const avg = live.lobby_avg_tier;
      return `
        <div class="ov-board-body is-single-col">
          <section class="ov-team-panel">
            <div class="ov-team-head">
              <div class="ov-team-head-left">
                <span class="ov-team-accent-bar ally"></span>
                <span class="ov-team-title">${esc(lang === "en" ? `Deathmatch Lobby (${lobbyList.length})` : `Sala Deathmatch (${lobbyList.length})`)}</span>
              </div>
              ${
                avg && Number(avg.tier || 0) >= 3
                  ? `<span class="ov-team-avg"><img src="${esc(mediaImgUrl(avg.small_icon || avg.large_icon) || FALLBACK_IMG)}" alt="" onerror="this.style.display='none'" /><span>${esc(I.localizeRankName(avg.name, lang))}</span></span>`
                  : ""
              }
            </div>
            <div class="ov-ffa-grid">
              ${lobbyList.slice(0, 12).map((p) => renderPlayerRow(p, lang, false)).join("")}
            </div>
          </section>
        </div>
      `;
    }

    if (state === "MENUS") {
      return `
        <div class="ov-board-body is-single-col">
          ${renderTeamPanel(
            lang === "en" ? "Your Lobby" : "Tu Lobby",
            "",
            live.lobby_avg_tier || live.ally_avg_tier,
            lobbyList.slice(0, 5),
            "ally",
            lang
          )}
        </div>
      `;
    }

    const allyPanel = renderTeamPanel(
      lang === "en" ? "Your Team" : "Tu Equipo",
      modeMeta.has_sides ? live.ally_side : "",
      live.ally_avg_tier,
      allyList.slice(0, 5),
      "ally",
      lang
    );

    const enemyPanel =
      state === "PREGAME" || enemyList.length === 0
        ? `
          <section class="ov-team-panel">
            <div class="ov-team-head">
              <div class="ov-team-head-left">
                <span class="ov-team-accent-bar enemy"></span>
                <span class="ov-team-title">${esc(lang === "en" ? "Enemy Team" : "Equipo Enemigo")}</span>
              </div>
            </div>
            <div class="ov-empty-box">
              <span class="ov-empty-title">${esc(lang === "en" ? "Hidden during Agent Select" : "Oculto en Selección")}</span>
              <span class="ov-empty-sub">${esc(
                lang === "en"
                  ? "Rivals load automatically as soon as the map loading screen starts."
                  : "Los rivales aparecerán automáticamente al iniciar la carga del mapa."
              )}</span>
            </div>
          </section>
        `
        : renderTeamPanel(
            lang === "en" ? "Enemy Team" : "Equipo Enemigo",
            modeMeta.has_sides ? live.enemy_side : "",
            live.enemy_avg_tier,
            enemyList.slice(0, 5),
            "enemy",
            lang
          );

    return `<div class="ov-board-body">${allyPanel}${enemyPanel}</div>`;
  }

  function renderFooter(snapshot, lang) {
    const hk = snapshot.hotkey_label || "Alt + X";
    const teamHk = snapshot.team_hotkey_label || "";
    const live = snapshot.live;
    const isFfa =
      String(live?.mode_meta?.layout || "").toLowerCase() === "ffa" ||
      String(live?.queue_id || "").toLowerCase() === "deathmatch";
    const canSwitchTeam =
      snapshot.mode !== "board" &&
      Boolean(teamHk) &&
      !isFfa &&
      String(live?.state || "").toUpperCase() === "INGAME" &&
      Array.isArray(live?.ally_team) &&
      live.ally_team.length > 0 &&
      Array.isArray(live?.enemy_team) &&
      live.enemy_team.length > 0;

    let hint = "";
    if (snapshot.interactive) {
      hint =
        lang === "en"
          ? `Drag corner to resize · <span class="ov-hotkey-kbd">${esc(hk)}</span>`
          : `Arrastra esquina para ajustar · <span class="ov-hotkey-kbd">${esc(hk)}</span>`;
      if (canSwitchTeam) {
        hint += ` · <span class="ov-hotkey-kbd">${esc(teamHk)}</span> ${esc(lang === "en" ? "team" : "equipo")}`;
      }
    } else if (canSwitchTeam) {
      hint =
        lang === "en"
          ? `<span class="ov-hotkey-kbd">${esc(hk)}</span> hide · <span class="ov-hotkey-kbd">${esc(teamHk)}</span> team`
          : `<span class="ov-hotkey-kbd">${esc(hk)}</span> ocultar · <span class="ov-hotkey-kbd">${esc(teamHk)}</span> equipo`;
    } else {
      hint =
        lang === "en"
          ? `Press <span class="ov-hotkey-kbd">${esc(hk)}</span> to hide`
          : `Pulsa <span class="ov-hotkey-kbd">${esc(hk)}</span> para ocultar`;
    }
    const rightTag = snapshot.preview
      ? lang === "en"
        ? "Preview Mode"
        : "Vista Previa"
      : snapshot.mode === "board"
      ? "Match Board"
      : "Compact HUD";

    return `
      <footer class="ov-footer">
        <span>${hint}</span>
        <span>${esc(rightTag)}</span>
      </footer>
    `;
  }

  function computeLayoutKey(snapshot, mode, live, scale) {
    const state = String(live?.state || "OFFLINE").toUpperCase();
    const layout = String(live?.mode_meta?.layout || "rounds").toLowerCase();
    const allyLen = Array.isArray(live?.ally_team) ? live.ally_team.length : 0;
    const enemyLen = Array.isArray(live?.enemy_team) ? live.enemy_team.length : 0;
    const lobbyLen = Array.isArray(live?.lobby_players) ? live.lobby_players.length : 0;
    const compactTeam = mode === "compact" ? String(snapshot.compact_team || "enemy") : "";
    const scalePct = Math.round((Number(scale) || 1) * 100);
    return `${mode}|${compactTeam}|${state}|${layout}|${allyLen}|${enemyLen}|${lobbyLen}|${snapshot.preview ? 1 : 0}|${scalePct}`;
  }

  function applyScaleToShell(scale) {
    const clamped = Math.max(0.75, Math.min(1.55, Number(scale) || 1.0));
    currentScale = clamped;
    const shell = document.querySelector("#overlay-root > .ov-shell");
    if (shell) {
      shell.style.zoom = clamped === 1 ? "" : String(clamped);
    }
  }

  function measureContentHeight() {
    const root = document.getElementById("overlay-root");
    if (!root) return 0;
    const shell = root.firstElementChild;
    if (!shell) return 0;
    const rectH = shell.getBoundingClientRect().height;
    const scaledScrollH = shell.scrollHeight * currentScale;
    return Math.ceil(Math.max(rectH, scaledScrollH));
  }

  function reportHeightNow(force) {
    if (isUserResizing) return;
    const h = measureContentHeight();
    if (h < 110) return;
    const viewportMismatch = Math.abs(h - Math.round(window.innerHeight || 0)) >= 3;
    if (force || Math.abs(h - lastReportedHeight) >= 2 || viewportMismatch) {
      lastReportedHeight = h;
      if (window.pywebview?.api?.report_overlay_height) {
        try {
          window.pywebview.api.report_overlay_height(h);
        } catch (_) {}
      }
    }
  }

  function scheduleHeightSync(force) {
    if (isUserResizing) return;
    if (measureRafId && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(measureRafId);
      measureRafId = 0;
    }
    if (settleTimerId) {
      clearTimeout(settleTimerId);
      settleTimerId = 0;
    }
    if (typeof requestAnimationFrame === "function") {
      measureRafId = requestAnimationFrame(() => {
        measureRafId = 0;
        reportHeightNow(Boolean(force));
      });
    } else {
      reportHeightNow(Boolean(force));
    }
    settleTimerId = setTimeout(() => {
      settleTimerId = 0;
      reportHeightNow(false);
    }, 110);
  }

  function observeCurrentShell() {
    if (shellResizeObserver) {
      try {
        shellResizeObserver.disconnect();
      } catch (_) {}
      shellResizeObserver = null;
    }
    if (typeof ResizeObserver !== "function") return;
    const shell = document.querySelector("#overlay-root > .ov-shell");
    if (!shell) return;
    shellResizeObserver = new ResizeObserver(() => {
      if (!isUserResizing) {
        scheduleHeightSync(false);
      }
    });
    shellResizeObserver.observe(shell);
  }

  function renderSnapshot(snapshot) {
    if (!snapshot || typeof snapshot !== "object") return;
    const sig = JSON.stringify(snapshot);
    if (sig === lastSignature) return;
    lastSignature = sig;

    if (snapshot.accent_color && /^#[0-9a-fA-F]{3,6}$/.test(snapshot.accent_color)) {
      const resolvedAccent = snapshot.accent_color.toUpperCase() === "#5B8CFF" ? "#DF4B50" : snapshot.accent_color;
      document.documentElement.style.setProperty("--ov-accent", resolvedAccent);
      const rawHex = resolvedAccent.replace("#", "");
      const fullHex = rawHex.length === 3 ? rawHex.split("").map((c) => c + c).join("") : rawHex;
      const num = parseInt(fullHex, 16);
      if (!Number.isNaN(num)) {
        document.documentElement.style.setProperty(
          "--ov-accent-rgb",
          `${(num >> 16) & 255}, ${(num >> 8) & 255}, ${num & 255}`
        );
      }
    }

    const lang = snapshot.language === "en" ? "en" : "es";
    const mode = snapshot.mode === "board" ? "board" : "compact";
    const position = String(snapshot.position || "top-right").toLowerCase();
    const scale = Number(snapshot.scale || 1.0);
    const live = snapshot.live || null;

    isInteractive = Boolean(snapshot.interactive);
    document.body.classList.toggle("is-interactive", isInteractive);
    document.body.classList.toggle("is-browser-preview", !window.pywebview?.api);
    document.body.classList.toggle("pos-top-right", mode === "compact" && position === "top-right");

    const layoutKey = computeLayoutKey(snapshot, mode, live, scale);
    const layoutChanged = layoutKey !== lastLayoutKey;
    if (layoutChanged) {
      lastLayoutKey = layoutKey;
      lastReportedHeight = 0;
    }

    const root = document.getElementById("overlay-root");
    if (!root) return;

    root.innerHTML = `
      <div class="ov-shell mode-${mode}">
        ${renderHeader(snapshot, live, lang)}
        ${mode === "board" ? renderBoardBody(live, lang) : renderCompactBody(snapshot, live, lang)}
        ${renderFooter(snapshot, lang)}
      </div>
    `;

    applyScaleToShell(scale);
    observeCurrentShell();
    // Always measure asynchronously AFTER evaluate_js returns so Python never races with a stale cached height
    scheduleHeightSync(layoutChanged);
  }

  function wireOverlayResizeHandles() {
    const container = document.getElementById("ov-resize-handles");
    if (!container || container.dataset.wired === "1") return;
    container.dataset.wired = "1";

    let activeDir = "";
    let activePointerId = null;
    let activeEl = null;
    let startScreenX = 0;
    let startScreenY = 0;
    let latestDx = 0;
    let latestDy = 0;
    let inFlight = false;
    let dirty = false;
    let rafId = 0;

    function flushResize() {
      rafId = 0;
      if (!activeDir || inFlight || !dirty) return;
      const api = window.pywebview?.api;
      if (!api || typeof api.update_overlay_resize !== "function") return;
      dirty = false;
      inFlight = true;
      Promise.resolve(api.update_overlay_resize(latestDx, latestDy))
        .then((res) => {
          if (res && res.ok && typeof res.scale === "number") {
            applyScaleToShell(res.scale);
          }
        })
        .catch(() => {})
        .finally(() => {
          inFlight = false;
          if (dirty && activeDir && !rafId) {
            rafId = requestAnimationFrame(flushResize);
          }
        });
    }

    function finishResize() {
      if (!activeDir) return;
      const el = activeEl;
      const pid = activePointerId;
      activeDir = "";
      activePointerId = null;
      activeEl = null;
      dirty = false;
      isUserResizing = false;
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      document.body.classList.remove("is-resizing");
      document.documentElement.style.cursor = "";
      if (el && pid !== null) {
        try {
          if (el.hasPointerCapture(pid)) el.releasePointerCapture(pid);
        } catch (_) {}
      }
      window.removeEventListener("pointermove", onPointerMove, true);
      window.removeEventListener("pointerup", finishResize, true);
      window.removeEventListener("pointercancel", finishResize, true);
      window.removeEventListener("blur", finishResize);

      const api = window.pywebview?.api;
      if (api && typeof api.end_overlay_resize === "function") {
        Promise.resolve(api.end_overlay_resize())
          .then((res) => {
            if (res && typeof res.scale === "number") {
              applyScaleToShell(res.scale);
            }
            lastReportedHeight = 0;
            scheduleHeightSync(true);
          })
          .catch(() => {
            lastReportedHeight = 0;
            scheduleHeightSync(true);
          });
      }
    }

    function onPointerMove(e) {
      if (!activeDir || (activePointerId !== null && e.pointerId !== activePointerId)) return;
      latestDx = e.screenX - startScreenX;
      latestDy = e.screenY - startScreenY;
      dirty = true;
      if (!inFlight && !rafId) {
        rafId = requestAnimationFrame(flushResize);
      }
    }

    container.querySelectorAll("[data-resize-dir]").forEach((handle) => {
      handle.addEventListener("pointerdown", async (e) => {
        if (e.button !== 0 || !isInteractive) return;
        const api = window.pywebview?.api;
        if (!api || typeof api.begin_overlay_resize !== "function") return;
        const dir = handle.getAttribute("data-resize-dir") || "";
        if (!dir) return;
        e.preventDefault();
        e.stopPropagation();

        startScreenX = e.screenX;
        startScreenY = e.screenY;
        latestDx = 0;
        latestDy = 0;
        activeDir = dir;
        activePointerId = e.pointerId;
        activeEl = handle;
        isUserResizing = true;
        document.body.classList.add("is-resizing");
        document.documentElement.style.cursor = RESIZE_CURSORS[dir] || "";

        try {
          handle.setPointerCapture(e.pointerId);
        } catch (_) {}

        window.addEventListener("pointermove", onPointerMove, true);
        window.addEventListener("pointerup", finishResize, true);
        window.addEventListener("pointercancel", finishResize, true);
        window.addEventListener("blur", finishResize);

        try {
          const res = await api.begin_overlay_resize(dir);
          if (!res || !res.ok) {
            finishResize();
          }
        } catch (_) {
          finishResize();
        }
      });
    });
  }

  function wireCompactTeamTabs() {
    const root = document.getElementById("overlay-root");
    if (!root || root.dataset.wiredTabs === "1") return;
    root.dataset.wiredTabs = "1";
    root.addEventListener("click", async (e) => {
      const tab = e.target?.closest?.("[data-compact-team]");
      if (!tab) return;
      const nextTeam = tab.getAttribute("data-compact-team");
      if (!nextTeam) return;
      if (!isInteractive && window.pywebview?.api) return;
      try {
        if (window.pywebview?.api?.set_overlay_compact_team) {
          await window.pywebview.api.set_overlay_compact_team(nextTeam);
        } else {
          await fetch("/api/overlay/team", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ team: nextTeam }),
          });
          const qs = new URLSearchParams(window.location.search);
          const previewFlag = qs.get("preview") === "1" ? "?preview=1" : "";
          const res = await fetch(`/api/overlay/snapshot${previewFlag}`, { cache: "no-store" });
          if (res.ok) {
            const snap = await res.json();
            if (snap) renderSnapshot(snap);
          }
        }
      } catch (_) {}
    });
  }

  window.__asteriaOverlayPush = renderSnapshot;

  async function bootstrapOverlay() {
    wireCompactTeamTabs();
    wireOverlayResizeHandles();
    try {
      if (window.pywebview?.api?.get_initial_snapshot) {
        const snap = await window.pywebview.api.get_initial_snapshot();
        if (snap) renderSnapshot(snap);
        return;
      }
    } catch (_) {}

    // Browser / direct inspection fallback (e.g. /overlay.html?preview=1)
    try {
      const qs = new URLSearchParams(window.location.search);
      const previewFlag = qs.get("preview") === "1" ? "?preview=1" : "";
      const res = await fetch(`/api/overlay/snapshot${previewFlag}`, { cache: "no-store" });
      if (res.ok) {
        const snap = await res.json();
        renderSnapshot(snap);
      }
    } catch (_) {}
  }

  document.addEventListener("DOMContentLoaded", bootstrapOverlay);
  window.addEventListener("pywebviewready", bootstrapOverlay);
})();
