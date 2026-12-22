/**
 * Asteria Tracker Frontend Application (Framed Dark Architecture)
 * Views: Live Match (live), My Stats (stats), Player Search (search), Settings (settings)
 */
(function () {
  "use strict";

  const ASTERIA_LOGO_PATHS_SVG =
    '<g class="logo-monogram" fill="var(--text-primary, #F4F4F6)">' +
    '<path d="M 256 71.4 L 290.1 134.4 L 157.2 379.8 L 77.7 400.7 Z"/>' +
    '<path d="M 305.2 162.3 L 434.3 400.7 L 354.8 379.8 L 271.1 225.3 Z"/>' +
    "</g>" +
    '<path class="logo-star" fill="var(--accent-blue, #DF4B50)" d="M 256 319.1 L 277.7 358.1 L 316.7 379.8 L 277.7 401.5 L 256 440.5 L 234.3 401.5 L 195.3 379.8 L 234.3 358.1 Z"/>';

  const FALLBACK_ICON_DATA =
    "data:image/svg+xml;utf8," +
    encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="56 56 400 400">${ASTERIA_LOGO_PATHS_SVG}</svg>`
    );

  const MONOGRAM_CACHE = new Map();

  function makeMonogramIconData(label) {
    const raw = String(label || "").replace(/[^A-Za-z0-9]/g, "").toUpperCase();
    const text = raw.slice(0, 2) || "?";
    if (MONOGRAM_CACHE.has(text)) return MONOGRAM_CACHE.get(text);
    const svg =
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">' +
      '<rect x="0.5" y="0.5" width="39" height="39" rx="9" fill="#1E1E21" stroke="rgba(255,255,255,0.09)" stroke-width="1"/>' +
      `<text x="20" y="25" text-anchor="middle" font-family="Inter,Segoe UI,sans-serif" font-size="14" font-weight="600" fill="#c8c8d0">${text}</text>` +
      "</svg>";
    const uri = "data:image/svg+xml;utf8," + encodeURIComponent(svg);
    MONOGRAM_CACHE.set(text, uri);
    return uri;
  }

  function mediaImgUrl(rawUrl) {
    const clean = String(rawUrl || "").trim();
    if (!clean) return "";
    if (clean.startsWith("https://media.valorant-api.com/")) {
      return `/api/media?url=${encodeURIComponent(clean)}`;
    }
    return clean;
  }

  window.__asteriaImgErr = (img, useBrandFallback) => {
    if (!img) return;
    const orig = img.getAttribute("data-orig-src") || "";
    const label = img.getAttribute("data-fallback-label") || img.getAttribute("alt") || "";
    const tried = img.getAttribute("data-retry-done") === "1";
    img.onerror = null;
    img.src = useBrandFallback ? FALLBACK_ICON_DATA : makeMonogramIconData(label);
    if (orig && !tried) {
      img.setAttribute("data-retry-done", "1");
      setTimeout(() => {
        if (!img.isConnected) return;
        const probe = new Image();
        probe.onload = () => {
          if (img.isConnected) img.src = orig;
        };
        probe.src = orig;
      }, 4500);
    }
  };

  function asteriaBrandMarkHtml(extraClass = "") {
    const cls = extraClass ? `asteria-brand-mark ${extraClass}` : "asteria-brand-mark";
    return `<span class="${cls}" aria-hidden="true"><svg viewBox="56 56 400 400" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">${ASTERIA_LOGO_PATHS_SVG}</svg></span>`;
  }

  const FILTER_MODE_IDS = [
    "all",
    "competitive",
    "unrated",
    "swiftplay",
    "spikerush",
    "deathmatch",
    "hurm",
    "skirmish",
    "custom",
    "premier",
  ];

  const VALID_SEARCH_REGIONS = new Set(["latam", "na", "br", "eu", "ap", "kr"]);

  function loadMatchesViewPref() {
    try {
      return window.localStorage?.getItem("asteria_matches_view") === "grid" ? "grid" : "list";
    } catch (_) {
      return "list";
    }
  }

  const STATE = {
    view: "live",
    matchesViewMode: loadMatchesViewPref(),
    history: ["live"],
    historyIndex: 0,
    lastNonSettingsView: "live",
    appVersion: "1.0.0",
    settings: null,
    diagnostics: null,
    discordRpc: { status: "disabled", enabled: false, show_rank_score: true, connected: false },
    overlay: {
      status: "disabled",
      enabled: false,
      visible: false,
      preview: false,
      mode: "compact",
      hotkey: "alt+x",
      hotkey_label: "Alt + X",
      hotkey_registered: false,
      position: "top-right",
      opacity: 88,
      only_when_focused: true,
      auto_show_in_match: true,
    },
    update: {
      status: "idle",
      current_version: "1.0.0",
      latest_version: "",
      update_available: false,
      release_name: "",
      release_notes: "",
      release_url: "",
      asset_size: 0,
      downloaded_bytes: 0,
      total_bytes: 0,
      progress_pct: 0,
      can_self_update: false,
      auto_check_updates: true,
      error: "",
    },
    background: {
      status: "ready",
      run_in_background: true,
      minimize_to_tray: false,
      start_with_windows: false,
      start_minimized: false,
      tray_active: false,
      tray_supported: false,
      startup_supported: false,
      window_hidden: false,
      can_hide: false,
      can_quit: false,
      startup_error: "",
    },
    settingsTab: "account",
    settingsQuery: "",
    liveData: null,
    liveSignature: "",
    lastSyncAt: null,
    profileData: null,
    profileMode: "all",
    profileAct: "latest",
    profileFilterBusy: false,
    searchQuery: "",
    searchRegion: "latam",
    searchMode: "all",
    searchAct: "latest",
    searchFilterBusy: false,
    searchResult: null,
    searchError: "",
    searchLoading: false,
    livePollInFlight: false,
    discordPollInFlight: false,
    overlayPollInFlight: false,
    backgroundPollInFlight: false,
    updatePollInFlight: false,
    updateManualCheckPending: false,
    overlayOpacityTimer: null,
    hotkeyRecording: false,
    hotkeyRecordingTarget: "",
    hotkeyRecorderCleanup: null,
    pollTimer: null,
    fastPollTimer: null,
    discordStatusTimer: null,
    overlayStatusTimer: null,
    updatePollTimer: null,
    snackTimer: null,
    isMaximized: false,
    windowHidden: false,
  };

  function splitRiotId(raw) {
    const clean = String(raw || "").trim();
    const hashIdx = clean.lastIndexOf("#");
    if (hashIdx <= 0) return { name: "", tag: "" };
    return {
      name: clean.slice(0, hashIdx).trim(),
      tag: clean.slice(hashIdx + 1).trim(),
    };
  }

  function isSearchablePlayer(pl) {
    if (!pl) return false;
    const name = String(pl.name || "").trim();
    const tag = String(pl.tag || "").trim();
    return Boolean(name && tag && name !== "Jugador" && tag !== "Oculto");
  }

  function lang() {
    return STATE.settings?.language === "en" ? "en" : "es";
  }

  function t(key, vars) {
    return window.AsteriaI18n.t(key, lang(), vars);
  }

  function escHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatSyncClock(dateObj) {
    if (!dateObj) return "";
    const hh = String(dateObj.getHours()).padStart(2, "0");
    const mm = String(dateObj.getMinutes()).padStart(2, "0");
    const ss = String(dateObj.getSeconds()).padStart(2, "0");
    return `${hh}:${mm}:${ss}`;
  }

  function showSnackbar(message) {
    const el = document.getElementById("snackbar");
    if (!el) return;
    el.textContent = message;
    el.classList.remove("hidden");
    clearTimeout(STATE.snackTimer);
    STATE.snackTimer = setTimeout(() => {
      el.classList.add("hidden");
    }, 3400);
  }

  // ==================== CUSTOM ASTERIA DROPDOWN SELECT ====================
  const ASTERIA_SELECT_CHEVRON_SVG =
    '<svg class="asteria-select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<polyline points="6 9 12 15 18 9"></polyline>' +
    "</svg>";

  const ASTERIA_SELECT_CHECK_SVG =
    '<svg class="asteria-select-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<polyline points="20 6 9 17 4 12"></polyline>' +
    "</svg>";

  let activeSelectMenu = null;

  function closeActiveAsteriaSelect(restoreFocus = false) {
    if (!activeSelectMenu) return;
    const { root, trigger, popover, cleanup } = activeSelectMenu;
    activeSelectMenu = null;
    if (typeof cleanup === "function") cleanup();
    root?.classList.remove("is-open");
    trigger?.setAttribute("aria-expanded", "false");
    popover?.remove();
    if (restoreFocus && trigger && document.body.contains(trigger)) {
      try {
        trigger.focus();
      } catch (_) {}
    }
  }

  function renderAsteriaSelectHtml({ id = "", className = "", value = "", align = "right", attrs = "", items = [] }) {
    const normVal = String(value ?? "");
    const active =
      items.find((it) => String(it.value).toLowerCase() === normVal.toLowerCase()) ||
      items[0] ||
      { value: normVal, label: normVal, meta: "", badge: "" };
    const encodedItems = escHtml(JSON.stringify(items));
    const triggerMeta = active.triggerMeta ?? (active.meta && active.badge ? `${active.meta} · ${active.badge}` : active.meta || "");

    return `
      <div
        ${id ? `id="${escHtml(id)}"` : ""}
        class="asteria-select ${escHtml(className)}"
        data-value="${escHtml(active.value)}"
        data-align="${escHtml(align)}"
        data-items="${encodedItems}"
        ${attrs}
      >
        <button type="button" class="asteria-select-trigger" role="combobox" aria-haspopup="listbox" aria-expanded="false">
          <span class="asteria-select-trigger-main">
            <span class="asteria-select-trigger-label">${escHtml(active.label)}</span>
            ${triggerMeta ? `<span class="asteria-select-trigger-meta tabular-nums">${escHtml(triggerMeta)}</span>` : ""}
          </span>
          ${ASTERIA_SELECT_CHEVRON_SVG}
        </button>
      </div>
    `;
  }

  function renderRegionSelectHtml(currentRegion) {
    const curLang = lang();
    const regionMeta = {
      auto: curLang === "en" ? "Auto-detect" : "Detectar",
      latam: "Latinoamérica",
      na: "North America",
      br: "Brasil",
      eu: "Europe",
      ap: "Asia-Pacific",
      kr: "Korea",
    };
    const items = ["auto", "latam", "na", "br", "eu", "ap", "kr"].map((code) => ({
      value: code,
      label: code === "auto" ? t("settings_region_auto") : code.toUpperCase(),
      meta: regionMeta[code] || "",
      triggerMeta: "",
      dividerAfter: code === "auto",
    }));
    return renderAsteriaSelectHtml({
      id: "sel-region",
      className: "settings-region-select",
      value: currentRegion || "auto",
      align: "right",
      items,
    });
  }

  function wireAsteriaSelects(scope) {
    if (!scope) return;
    scope.querySelectorAll(".asteria-select").forEach((root) => {
      if (root.dataset.wired === "1") return;
      root.dataset.wired = "1";

      let items = [];
      try {
        items = JSON.parse(root.getAttribute("data-items") || "[]");
      } catch (_) {
        items = [];
      }

      if (!Object.prototype.hasOwnProperty.call(root, "value")) {
        Object.defineProperty(root, "value", {
          configurable: true,
          get() {
            return root.getAttribute("data-value") || "";
          },
          set(nextVal) {
            setSelectValue(String(nextVal ?? ""), false);
          },
        });
      }

      const trigger = root.querySelector(".asteria-select-trigger");
      if (!trigger) return;

      function setSelectValue(nextVal, emitChange) {
        const match =
          items.find((it) => String(it.value).toLowerCase() === String(nextVal).toLowerCase()) ||
          items[0];
        if (!match) return;
        const prevVal = root.getAttribute("data-value") || "";
        root.setAttribute("data-value", String(match.value));
        const lblEl = trigger.querySelector(".asteria-select-trigger-label");
        if (lblEl) lblEl.textContent = match.label || "";
        const nextMeta = match.triggerMeta ?? (match.meta && match.badge ? `${match.meta} · ${match.badge}` : match.meta || "");
        let metaEl = trigger.querySelector(".asteria-select-trigger-meta");
        if (nextMeta) {
          if (!metaEl) {
            metaEl = document.createElement("span");
            metaEl.className = "asteria-select-trigger-meta tabular-nums";
            trigger.querySelector(".asteria-select-trigger-main")?.appendChild(metaEl);
          }
          metaEl.textContent = nextMeta;
        } else if (metaEl) {
          metaEl.remove();
        }
        if (emitChange && prevVal !== String(match.value)) {
          root.dispatchEvent(new Event("change", { bubbles: true }));
        }
      }

      function openMenu() {
        if (activeSelectMenu && activeSelectMenu.root === root) {
          closeActiveAsteriaSelect(false);
          return;
        }
        closeActiveAsteriaSelect(false);

        const curVal = String(root.getAttribute("data-value") || "").toLowerCase();
        const popover = document.createElement("div");
        popover.className = "asteria-select-popover";
        popover.setAttribute("role", "listbox");

        const optionEls = [];
        items.forEach((it, idx) => {
          const isSel = String(it.value).toLowerCase() === curVal;
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = `asteria-select-option${isSel ? " is-selected" : ""}`;
          btn.setAttribute("role", "option");
          btn.setAttribute("aria-selected", isSel ? "true" : "false");
          btn.dataset.optIndex = String(idx);

          const badgeCls =
            it.badgeTone === "win"
              ? " is-win"
              : it.badgeTone === "loss"
              ? " is-loss"
              : "";

          btn.innerHTML = `
            <span class="asteria-select-option-left">
              <span class="asteria-select-option-label">${escHtml(it.label)}</span>
            </span>
            <span class="asteria-select-option-right">
              ${it.meta ? `<span class="asteria-select-option-meta tabular-nums">${escHtml(it.meta)}</span>` : ""}
              ${it.badge ? `<span class="asteria-select-option-badge tabular-nums${badgeCls}">${escHtml(it.badge)}</span>` : ""}
              ${ASTERIA_SELECT_CHECK_SVG}
            </span>
          `;

          btn.addEventListener("click", (ev) => {
            ev.stopPropagation();
            setSelectValue(it.value, true);
            closeActiveAsteriaSelect(true);
          });
          popover.appendChild(btn);
          optionEls.push(btn);

          if (it.dividerAfter) {
            const sep = document.createElement("div");
            sep.className = "asteria-select-divider";
            popover.appendChild(sep);
          }
        });

        document.body.appendChild(popover);

        // Smart viewport-safe positioning (never clipped by parent cards or edges)
        const rect = trigger.getBoundingClientRect();
        const align = root.getAttribute("data-align") || "right";
        const minW = Math.max(Math.ceil(rect.width), 200);
        popover.style.minWidth = `${minW}px`;

        const popRect = popover.getBoundingClientRect();
        const vw = window.innerWidth;
        const vh = window.innerHeight;
        const gap = 6;
        const margin = 12;

        const spaceBelow = vh - rect.bottom - margin;
        const spaceAbove = rect.top - margin;
        const openAbove = spaceBelow < Math.min(popRect.height, 220) && spaceAbove > spaceBelow;

        if (openAbove) {
          popover.classList.add("is-above");
          const topPos = Math.max(margin, rect.top - popRect.height - gap);
          popover.style.top = `${Math.round(topPos)}px`;
        } else {
          const topPos = Math.min(vh - popRect.height - margin, rect.bottom + gap);
          popover.style.top = `${Math.max(margin, Math.round(topPos))}px`;
        }

        let leftPos = align === "right" ? rect.right - popRect.width : rect.left;
        leftPos = Math.max(margin, Math.min(vw - popRect.width - margin, leftPos));
        popover.style.left = `${Math.round(leftPos)}px`;

        root.classList.add("is-open");
        trigger.setAttribute("aria-expanded", "true");
        requestAnimationFrame(() => {
          popover.classList.add("is-visible");
        });

        let focusIdx = Math.max(
          0,
          items.findIndex((it) => String(it.value).toLowerCase() === curVal)
        );
        const scrollOptionIntoPopover = (optEl) => {
          if (!optEl) return;
          const top = optEl.offsetTop;
          const bottom = top + optEl.offsetHeight;
          if (top < popover.scrollTop) {
            popover.scrollTop = Math.max(0, top - 4);
          } else if (bottom > popover.scrollTop + popover.clientHeight) {
            popover.scrollTop = bottom - popover.clientHeight + 4;
          }
        };
        const setFocus = (nextIdx) => {
          if (!optionEls.length) return;
          focusIdx = (nextIdx + optionEls.length) % optionEls.length;
          optionEls.forEach((b, i) => b.classList.toggle("is-focused", i === focusIdx));
          scrollOptionIntoPopover(optionEls[focusIdx]);
        };
        if (optionEls[focusIdx]) {
          scrollOptionIntoPopover(optionEls[focusIdx]);
        }

        const onOutsideDown = (ev) => {
          if (popover.contains(ev.target) || root.contains(ev.target)) return;
          closeActiveAsteriaSelect(false);
        };
        const onKeyDown = (ev) => {
          if (ev.key === "Escape") {
            ev.preventDefault();
            ev.stopPropagation();
            closeActiveAsteriaSelect(true);
          } else if (ev.key === "ArrowDown") {
            ev.preventDefault();
            setFocus(focusIdx + 1);
          } else if (ev.key === "ArrowUp") {
            ev.preventDefault();
            setFocus(focusIdx - 1);
          } else if (ev.key === "Home") {
            ev.preventDefault();
            setFocus(0);
          } else if (ev.key === "End") {
            ev.preventDefault();
            setFocus(optionEls.length - 1);
          } else if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            const chosen = items[focusIdx];
            if (chosen) setSelectValue(chosen.value, true);
            closeActiveAsteriaSelect(true);
          } else if (ev.key === "Tab") {
            closeActiveAsteriaSelect(false);
          }
        };
        const onScrollOrResize = (ev) => {
          if (ev && ev.target && (ev.target === popover || popover.contains(ev.target))) return;
          closeActiveAsteriaSelect(false);
        };

        window.addEventListener("mousedown", onOutsideDown, true);
        window.addEventListener("keydown", onKeyDown, true);
        window.addEventListener("resize", onScrollOrResize);
        const scrollBindRaf = requestAnimationFrame(() => {
          if (activeSelectMenu && activeSelectMenu.popover === popover) {
            window.addEventListener("scroll", onScrollOrResize, true);
          }
        });

        activeSelectMenu = {
          root,
          trigger,
          popover,
          cleanup: () => {
            cancelAnimationFrame(scrollBindRaf);
            window.removeEventListener("mousedown", onOutsideDown, true);
            window.removeEventListener("keydown", onKeyDown, true);
            window.removeEventListener("resize", onScrollOrResize);
            window.removeEventListener("scroll", onScrollOrResize, true);
          },
        };
      }

      trigger.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        openMenu();
      });

      trigger.addEventListener("keydown", (ev) => {
        if (ev.key === "ArrowDown" || ev.key === "ArrowUp" || ev.key === "Enter" || ev.key === " ") {
          if (!activeSelectMenu || activeSelectMenu.root !== root) {
            ev.preventDefault();
            openMenu();
          }
        }
      });
    });
  }

  async function apiGet(url, timeoutMs = 25000) {
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    const timer = ctrl && timeoutMs > 0 ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
    try {
      const res = await fetch(url, { cache: "no-store", signal: ctrl ? ctrl.signal : undefined });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.error || `HTTP ${res.status}`);
      }
      return data;
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async function apiPost(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  // ==================== FRAMELESS WINDOW CONTROLS ====================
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

  function syncMaxButtonIcons() {
    const iconMax = document.getElementById("win-icon-max");
    const iconRestore = document.getElementById("win-icon-restore");
    const maxBtn = document.getElementById("btn-win-max");
    document.documentElement.classList.toggle("is-maximized", Boolean(STATE.isMaximized));
    if (iconMax && iconRestore) {
      iconMax.classList.toggle("hidden", STATE.isMaximized);
      iconRestore.classList.toggle("hidden", !STATE.isMaximized);
    }
    if (maxBtn) {
      const lbl = STATE.isMaximized ? t("win_restore") : t("win_maximize");
      maxBtn.title = lbl;
      maxBtn.setAttribute("aria-label", lbl);
    }
  }

  window.__asteriaWindowMaximized = (isMax) => {
    STATE.isMaximized = Boolean(isMax);
    syncMaxButtonIcons();
  };

  window.__asteriaWindowVisibilityChanged = (visible) => {
    STATE.windowHidden = !Boolean(visible);
    if (visible) {
      syncStateAfterTrayChange();
      if (STATE.view === "live") {
        pollLiveOnce();
      }
    }
  };

  window.__asteriaBackgroundSync = () => {
    syncStateAfterTrayChange();
  };

  function revealWindowControlsIfNative() {
    const box = document.getElementById("win-controls");
    const resizeHandles = document.getElementById("win-resize-handles");
    const hasApi = Boolean(window.pywebview && window.pywebview.api);
    if (box) box.classList.toggle("hidden", !hasApi);
    if (resizeHandles) resizeHandles.classList.toggle("hidden", !hasApi);
    if (hasApi && typeof window.pywebview.api.is_maximized === "function") {
      Promise.resolve(window.pywebview.api.is_maximized())
        .then((val) => {
          STATE.isMaximized = Boolean(val);
          syncMaxButtonIcons();
        })
        .catch(() => {});
    }
  }

  async function toggleNativeMaximize() {
    if (!window.pywebview?.api?.toggle_maximize) return;
    try {
      const next = await window.pywebview.api.toggle_maximize();
      STATE.isMaximized = Boolean(next);
      syncMaxButtonIcons();
    } catch (_) {}
  }

  function wireWindowResizeHandles() {
    const container = document.getElementById("win-resize-handles");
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
      if (!api || typeof api.update_resize !== "function") return;
      dirty = false;
      inFlight = true;
      Promise.resolve(api.update_resize(latestDx, latestDy))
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
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      document.documentElement.classList.remove("is-window-resizing");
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
      try {
        window.pywebview?.api?.end_resize?.();
      } catch (_) {}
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
        if (e.button !== 0 || STATE.isMaximized) return;
        const api = window.pywebview?.api;
        if (!api || typeof api.begin_resize !== "function") return;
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
        document.documentElement.classList.add("is-window-resizing");
        document.documentElement.style.cursor = RESIZE_CURSORS[dir] || "";

        try {
          handle.setPointerCapture(e.pointerId);
        } catch (_) {}

        window.addEventListener("pointermove", onPointerMove, true);
        window.addEventListener("pointerup", finishResize, true);
        window.addEventListener("pointercancel", finishResize, true);
        window.addEventListener("blur", finishResize);

        try {
          const res = await api.begin_resize(dir);
          if (!res || !res.ok) {
            finishResize();
          }
        } catch (_) {
          finishResize();
        }
      });
    });
  }

  function wireWindowControls() {
    revealWindowControlsIfNative();
    wireWindowResizeHandles();
    window.addEventListener("pywebviewready", revealWindowControlsIfNative);

    document.getElementById("btn-win-min")?.addEventListener("click", () => {
      window.pywebview?.api?.minimize?.();
    });
    document.getElementById("btn-win-max")?.addEventListener("click", toggleNativeMaximize);
    document.getElementById("btn-win-close")?.addEventListener("click", () => {
      window.pywebview?.api?.close?.();
    });
    document.getElementById("titlebar-drag-area")?.addEventListener("dblclick", toggleNativeMaximize);
  }

  // ==================== NAVIGATION HISTORY ====================
  function updateHistoryButtons() {
    const backBtn = document.getElementById("btn-nav-back");
    const fwdBtn = document.getElementById("btn-nav-forward");
    if (backBtn) {
      backBtn.disabled = STATE.historyIndex <= 0;
      backBtn.title = t("win_back");
    }
    if (fwdBtn) {
      fwdBtn.disabled = STATE.historyIndex >= STATE.history.length - 1;
      fwdBtn.title = t("win_forward");
    }
  }

  function goBack() {
    if (STATE.historyIndex <= 0) return;
    STATE.historyIndex -= 1;
    navigateTo(STATE.history[STATE.historyIndex], { pushHistory: false });
  }

  function goForward() {
    if (STATE.historyIndex >= STATE.history.length - 1) return;
    STATE.historyIndex += 1;
    navigateTo(STATE.history[STATE.historyIndex], { pushHistory: false });
  }

  function navigateToSettings(tabName) {
    if (tabName) {
      STATE.settingsTab = tabName;
      STATE.settingsQuery = "";
    }
    navigateTo("settings");
  }

  function openProfileInSearch(riotId, preferredRegion) {
    closeMatchModal();
    closePlayerModal();
    const cleanRegion = String(preferredRegion || "").toLowerCase();
    if (VALID_SEARCH_REGIONS.has(cleanRegion)) {
      STATE.searchRegion = cleanRegion;
    }
    const prevId = STATE.searchResult?.player?.riot_id || "";
    if (String(riotId || "").toLowerCase() !== prevId.toLowerCase()) {
      STATE.searchMode = "all";
      STATE.searchAct = "latest";
    }
    STATE.searchQuery = riotId;
    const vc = document.getElementById("view-container");
    if (vc) vc.scrollTop = 0;
    navigateTo("search");
    runPlayerSearch(riotId);
  }

  // ==================== THEME, LOCALIZATION & SHELL CHROME ====================
  function applyStaticLocalization() {
    const curLang = lang();
    document.documentElement.lang = curLang;

    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const k = el.getAttribute("data-i18n");
      if (k) el.textContent = t(k);
    });
    document.querySelectorAll("[data-i18n-title]").forEach((el) => {
      const k = el.getAttribute("data-i18n-title");
      if (k) {
        const text = t(k);
        el.title = text;
        el.setAttribute("aria-label", text);
      }
    });

    const langBtn = document.getElementById("btn-lang-toggle");
    if (langBtn) {
      langBtn.textContent = curLang.toUpperCase();
      langBtn.title = t("tooltip_lang");
    }
    const refreshBtn = document.getElementById("btn-refresh");
    if (refreshBtn) refreshBtn.title = t("tooltip_refresh");
    const themeBtn = document.getElementById("btn-theme-toggle");
    if (themeBtn) themeBtn.title = t("tooltip_theme");
    const railBtn = document.getElementById("rail-player-btn");
    if (railBtn) {
      railBtn.title = t("nav_stats");
      railBtn.setAttribute("aria-label", t("nav_stats"));
    }

    const minBtn = document.getElementById("btn-win-min");
    if (minBtn) minBtn.title = t("win_minimize");
    const closeBtn = document.getElementById("btn-win-close");
    if (closeBtn) {
      const bgClose = STATE.settings?.run_in_background !== false && STATE.background?.tray_active;
      const closeLbl = bgClose ? t("win_close_bg") : t("win_close");
      closeBtn.title = closeLbl;
      closeBtn.setAttribute("aria-label", closeLbl);
    }
    syncMaxButtonIcons();

    const playerEyebrow = document.getElementById("player-modal-eyebrow");
    if (playerEyebrow) playerEyebrow.textContent = t("player_modal_eyebrow");
    const matchEyebrow = document.getElementById("match-modal-eyebrow");
    if (matchEyebrow) matchEyebrow.textContent = t("match_modal_eyebrow");
    const loadingLbl = document.getElementById("loading-app-label");
    if (loadingLbl) loadingLbl.textContent = t("loading_app");

    updateDockOverlayPill();
    updateDockUpdatePill();
    updateHistoryButtons();
  }

  function applyCurrentTheme() {
    const s = STATE.settings || {};
    const scheme = s.color_scheme === "accent" ? "accent" : "monochrome";
    const mode = s.theme_mode === "light" ? "light" : "dark";
    const seed = s.seed_color || "#DF4B50";
    window.AsteriaTheme.applyAsteriaTheme(scheme, seed, mode);
    applyStaticLocalization();

    const sun = document.getElementById("theme-icon-sun");
    const moon = document.getElementById("theme-icon-moon");
    if (sun && moon) {
      if (mode === "dark") {
        sun.classList.remove("hidden");
        moon.classList.add("hidden");
      } else {
        sun.classList.add("hidden");
        moon.classList.remove("hidden");
      }
    }
  }

  function updateRailAndHeader() {
    const curLang = lang();
    const titleMap = {
      live: t("page_live"),
      stats: t("page_stats"),
      search: t("page_search"),
      settings: t("page_settings"),
    };
    const titleEl = document.getElementById("page-title");
    if (titleEl) titleEl.textContent = titleMap[STATE.view] || "Asteria Tracker";

    document.querySelectorAll("#main-nav .nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === STATE.view);
    });

    const pill = document.getElementById("connection-pill");
    const connText = document.getElementById("connection-text");
    const dot = pill?.querySelector(".status-dot");
    const railLiveDot = document.getElementById("rail-live-dot");
    let isConnected = false;

    if (pill && connText && dot) {
      const diag = STATE.diagnostics || {};
      const live = STATE.liveData || {};
      dot.classList.remove("live");
      if (live.source === "riot_local" && (live.state === "INGAME" || live.state === "PREGAME")) {
        dot.classList.add("live");
        isConnected = true;
        connText.textContent = t("conn_live");
      } else if (live.source === "riot_local" && live.state === "MENUS") {
        dot.classList.add("live");
        isConnected = true;
        connText.textContent = live.lobby_state === "MATCHMAKING" ? t("conn_queue") : t("conn_lobby");
      } else if (diag.riot_client_reachable) {
        dot.classList.add("live");
        isConnected = true;
        connText.textContent = t("conn_connected", { region: (diag.region || "LATAM").toUpperCase() });
      } else if (live.source === "demo") {
        connText.textContent = t("conn_demo");
      } else {
        connText.textContent = t("conn_waiting");
      }
    }
    if (railLiveDot) {
      railLiveDot.classList.toggle("live", isConnected);
    }

    const syncEl = document.getElementById("dock-last-sync");
    if (syncEl) {
      syncEl.textContent = STATE.lastSyncAt
        ? t("dock_synced_at", { time: formatSyncClock(STATE.lastSyncAt) })
        : "";
    }

    const pName = document.getElementById("rail-player-name");
    const pRank = document.getElementById("rail-player-rank");
    const pIcon = document.getElementById("rail-rank-icon");
    if (STATE.profileData && pName && pRank && pIcon) {
      const p = STATE.profileData.player;
      const r = STATE.profileData.rank;
      const rName = window.AsteriaI18n.localizeRankName(r.current_tier?.name, curLang);
      const iconUrl = mediaImgUrl(r.current_tier.small_icon || r.current_tier.large_icon) || FALLBACK_ICON_DATA;
      pName.textContent = p.riot_id || p.name;
      pRank.textContent = `${rName} · ${r.rr} RR`;
      pIcon.setAttribute("data-orig-src", iconUrl);
      pIcon.src = iconUrl;
      pIcon.onerror = () => window.__asteriaImgErr(pIcon, true);
    }

    updateDockOverlayPill();
    updateDockUpdatePill();
    updateHistoryButtons();
  }

  const HOTKEY_STANDALONE_TOKENS = new Set([
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "insert", "home", "end", "pageup", "pagedown", "pause", "scrolllock",
    "num0", "num1", "num2", "num3", "num4", "num5", "num6", "num7", "num8", "num9",
    "num*", "num+", "num-", "num.", "num/",
  ]);

  const HOTKEY_BLOCKED_COMBOS = new Set([
    "alt+f4", "alt+tab", "alt+shift+tab", "ctrl+alt+tab", "ctrl+alt+delete", "ctrl+shift+escape",
  ]);

  const HOTKEY_DISPLAY_MAP = {
    ctrl: "Ctrl",
    alt: "Alt",
    shift: "Shift",
    insert: "Insert",
    delete: "Delete",
    home: "Home",
    end: "End",
    pageup: "PgUp",
    pagedown: "PgDn",
    pause: "Pause",
    scrolllock: "ScrollLock",
    tab: "Tab",
    space: "Space",
    up: "Up",
    down: "Down",
    left: "Left",
    right: "Right",
    backquote: "`",
    minus: "-",
    equal: "=",
    bracketleft: "[",
    bracketright: "]",
    backslash: "\\",
    semicolon: ";",
    quote: "'",
    comma: ",",
    period: ".",
    slash: "/",
    "num*": "Num *",
    "num+": "Num +",
    "num-": "Num -",
    "num.": "Num .",
    "num/": "Num /",
  };

  function splitHotkeyTokens(raw) {
    const clean = String(raw || "alt+x").trim().toLowerCase();
    if (!clean) return ["alt", "x"];
    if (clean.endsWith("num+")) {
      const prefix = clean.slice(0, -4).replace(/\++$/, "");
      const head = prefix ? prefix.split("+").filter(Boolean) : [];
      return [...head, "num+"];
    }
    return clean.split("+").filter(Boolean);
  }

  function formatHotkeyTokenLabel(tok) {
    if (HOTKEY_DISPLAY_MAP[tok]) return HOTKEY_DISPLAY_MAP[tok];
    if (/^num[0-9]$/.test(tok)) return `Num ${tok.slice(3)}`;
    if (/^f([1-9]|1[0-2])$/.test(tok)) return tok.toUpperCase();
    if (tok.length === 1) return tok.toUpperCase();
    return tok.charAt(0).toUpperCase() + tok.slice(1);
  }

  function formatOverlayHotkeyLabel(raw) {
    return splitHotkeyTokens(raw).map(formatHotkeyTokenLabel).join(" + ");
  }

  function renderHotkeyKeycapsHtml(raw) {
    return splitHotkeyTokens(raw)
      .map((tok) => `<kbd class="hotkey-keycap">${escHtml(formatHotkeyTokenLabel(tok))}</kbd>`)
      .join('<span class="hotkey-plus">+</span>');
  }

  function codeToHotkeyToken(code) {
    if (!code) return null;
    if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
    if (/^Digit[0-9]$/.test(code)) return code.slice(5);
    if (/^F([1-9]|1[0-2])$/.test(code)) return code.toLowerCase();
    if (/^Numpad[0-9]$/.test(code)) return `num${code.slice(6)}`;
    const map = {
      NumpadMultiply: "num*",
      NumpadAdd: "num+",
      NumpadSubtract: "num-",
      NumpadDecimal: "num.",
      NumpadDivide: "num/",
      Insert: "insert",
      Delete: "delete",
      Home: "home",
      End: "end",
      PageUp: "pageup",
      PageDown: "pagedown",
      Pause: "pause",
      ScrollLock: "scrolllock",
      Tab: "tab",
      Space: "space",
      ArrowUp: "up",
      ArrowDown: "down",
      ArrowLeft: "left",
      ArrowRight: "right",
      Backquote: "backquote",
      Minus: "minus",
      Equal: "equal",
      BracketLeft: "bracketleft",
      BracketRight: "bracketright",
      Backslash: "backslash",
      Semicolon: "semicolon",
      Quote: "quote",
      Comma: "comma",
      Period: "period",
      Slash: "slash",
    };
    return map[code] || null;
  }

  async function notifyBackendHotkeyRecording(recording) {
    try {
      if (window.pywebview?.api?.set_overlay_recording) {
        await window.pywebview.api.set_overlay_recording(Boolean(recording));
      } else {
        await apiPost("/api/overlay/recording", { recording: Boolean(recording) });
      }
    } catch (_) {}
  }

  function stopHotkeyRecording(notifyBackend = true) {
    const wasRecording = Boolean(STATE.hotkeyRecording);
    STATE.hotkeyRecording = false;
    STATE.hotkeyRecordingTarget = "";
    if (typeof STATE.hotkeyRecorderCleanup === "function") {
      try {
        STATE.hotkeyRecorderCleanup();
      } catch (_) {}
      STATE.hotkeyRecorderCleanup = null;
    }
    const btnMain = document.getElementById("btn-overlay-hotkey-record");
    if (btnMain) {
      btnMain.classList.remove("is-recording");
      const curHk = String(STATE.settings?.overlay_hotkey || STATE.overlay?.hotkey || "alt+x");
      btnMain.innerHTML = renderHotkeyKeycapsHtml(curHk);
      btnMain.title = t("settings_overlay_hotkey_click");
    }
    const btnTeam = document.getElementById("btn-overlay-team-hotkey-record");
    if (btnTeam) {
      btnTeam.classList.remove("is-recording");
      const curTeamHk = String(STATE.settings?.overlay_team_hotkey || STATE.overlay?.team_hotkey || "alt+c");
      btnTeam.innerHTML = renderHotkeyKeycapsHtml(curTeamHk);
      btnTeam.title = t("settings_overlay_hotkey_click");
    }
    if (wasRecording && notifyBackend) {
      notifyBackendHotkeyRecording(false);
    }
  }

  function getOverlayHotkeyLabel() {
    const raw = String(STATE.settings?.overlay_hotkey || STATE.overlay?.hotkey || "alt+x").toLowerCase();
    return STATE.overlay?.hotkey_label || formatOverlayHotkeyLabel(raw);
  }

  function updateDockOverlayPill() {
    const btn = document.getElementById("btn-dock-overlay");
    const txt = document.getElementById("dock-overlay-text");
    if (!btn || !txt) return;
    const ov = STATE.overlay || {};
    const enabled = Boolean(STATE.settings?.overlay_enabled ?? ov.enabled);
    const preview = Boolean(ov.preview);
    const visible = Boolean(ov.visible);
    const hk = getOverlayHotkeyLabel();

    btn.classList.remove("is-enabled", "is-active");
    if (preview) {
      btn.classList.add("is-enabled");
      txt.textContent = t("dock_overlay_preview");
    } else if (enabled && visible) {
      btn.classList.add("is-active");
      txt.textContent = t("dock_overlay_ready", { hotkey: hk });
    } else if (enabled) {
      btn.classList.add("is-enabled");
      txt.textContent = t("dock_overlay_ready", { hotkey: hk });
    } else {
      txt.textContent = t("dock_overlay_off");
    }
    btn.title = `${t("settings_overlay_title")} (${hk})`;
  }

  function getOverlayPillModel() {
    const ov = STATE.overlay || {};
    const enabled = Boolean(STATE.settings?.overlay_enabled ?? ov.enabled);
    const hk = getOverlayHotkeyLabel();
    if (ov.preview || ov.status === "preview") {
      return {
        cls: "is-preview",
        showDot: true,
        text: t("settings_overlay_status_preview"),
      };
    }
    if (!enabled || ov.status === "disabled") {
      return {
        cls: "is-disabled",
        showDot: false,
        text: t("settings_overlay_status_disabled"),
      };
    }
    if (ov.visible || ov.status === "active") {
      return {
        cls: "is-connected",
        showDot: true,
        text: t("settings_overlay_status_active"),
      };
    }
    return {
      cls: "is-standby",
      showDot: true,
      text: t("settings_overlay_status_ready", { hotkey: hk }),
    };
  }

  function syncOverlayStatusDom() {
    updateDockOverlayPill();
    const pill = document.getElementById("overlay-status-pill");
    if (pill) {
      const model = getOverlayPillModel();
      pill.className = `discord-rpc-pill ${model.cls}`;
      pill.innerHTML = `${model.showDot ? '<span class="rpc-pill-dot" aria-hidden="true"></span>' : ""}<span>${escHtml(model.text)}</span>`;
    }
    const prevBtn = document.getElementById("btn-overlay-preview");
    if (prevBtn) {
      const isPrev = Boolean(STATE.overlay?.preview);
      prevBtn.textContent = isPrev ? t("settings_overlay_preview_stop") : t("settings_overlay_preview_btn");
      prevBtn.classList.toggle("primary", isPrev);
    }
    const warnEl = document.getElementById("overlay-hotkey-warn");
    if (warnEl) {
      const enabled = Boolean(STATE.settings?.overlay_enabled ?? STATE.overlay?.enabled);
      const showWarn = Boolean(
        enabled &&
        !STATE.hotkeyRecording &&
        !STATE.overlay?.recording_hotkey &&
        STATE.overlay?.window_attached &&
        STATE.overlay?.hotkey_registered === false
      );
      warnEl.classList.toggle("hidden", !showWarn);
    }
    const recBtn = document.getElementById("btn-overlay-hotkey-record");
    if (recBtn && STATE.hotkeyRecordingTarget !== "main") {
      const curHk = String(STATE.settings?.overlay_hotkey || STATE.overlay?.hotkey || "alt+x");
      recBtn.innerHTML = renderHotkeyKeycapsHtml(curHk);
    }
    const resetBtn = document.getElementById("btn-overlay-hotkey-reset");
    if (resetBtn) {
      const curHk = String(STATE.settings?.overlay_hotkey || STATE.overlay?.hotkey || "alt+x").toLowerCase();
      resetBtn.classList.toggle("hidden", curHk === "alt+x");
    }
    const teamWarnEl = document.getElementById("overlay-team-hotkey-warn");
    if (teamWarnEl) {
      const enabled = Boolean(STATE.settings?.overlay_enabled ?? STATE.overlay?.enabled);
      const ovModeNow = (STATE.overlay?.mode || STATE.settings?.overlay_mode || "compact") === "compact";
      const inMatchOrPrev = Boolean(STATE.overlay?.preview || STATE.live?.state === "INGAME");
      const showTeamWarn = Boolean(
        enabled &&
        ovModeNow &&
        inMatchOrPrev &&
        !STATE.hotkeyRecording &&
        !STATE.overlay?.recording_hotkey &&
        STATE.overlay?.window_attached &&
        STATE.overlay?.team_hotkey_registered === false
      );
      teamWarnEl.classList.toggle("hidden", !showTeamWarn);
    }
    const teamRecBtn = document.getElementById("btn-overlay-team-hotkey-record");
    if (teamRecBtn && STATE.hotkeyRecordingTarget !== "team") {
      const curTeamHk = String(STATE.settings?.overlay_team_hotkey || STATE.overlay?.team_hotkey || "alt+c");
      teamRecBtn.innerHTML = renderHotkeyKeycapsHtml(curTeamHk);
    }
    const teamResetBtn = document.getElementById("btn-overlay-team-hotkey-reset");
    if (teamResetBtn) {
      const curTeamHk = String(STATE.settings?.overlay_team_hotkey || STATE.overlay?.team_hotkey || "alt+c").toLowerCase();
      teamResetBtn.classList.toggle("hidden", curTeamHk === "alt+c");
    }
    const defTeam = STATE.overlay?.compact_team_default;
    if (defTeam === "enemy" || defTeam === "ally" || defTeam === "both") {
      if (STATE.settings) STATE.settings.overlay_compact_team = defTeam;
      document.querySelectorAll("[data-overlay-compact-team]").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.overlayCompactTeam === defTeam);
      });
    }
    const sizeLbl = document.getElementById("lbl-overlay-size");
    const sizeResetBtn = document.getElementById("btn-overlay-size-reset");
    if (sizeLbl || sizeResetBtn) {
      const ovMode = (STATE.overlay?.mode || STATE.settings?.overlay_mode) === "board" ? "board" : "compact";
      const defW = ovMode === "board" ? 784 : 364;
      const curW = Number(
        ovMode === "board"
          ? STATE.overlay?.board_width ?? STATE.settings?.overlay_board_width ?? defW
          : STATE.overlay?.compact_width ?? STATE.settings?.overlay_compact_width ?? defW
      );
      const scalePct = Math.round((curW / defW) * 100);
      if (sizeLbl) sizeLbl.textContent = `${scalePct}% · ${Math.round(curW)} px`;
      if (sizeResetBtn) sizeResetBtn.classList.toggle("hidden", Math.abs(curW - defW) < 2);
      if (STATE.settings) {
        if (STATE.overlay?.compact_width) STATE.settings.overlay_compact_width = STATE.overlay.compact_width;
        if (STATE.overlay?.board_width) STATE.settings.overlay_board_width = STATE.overlay.board_width;
      }
    }
  }

  async function pollOverlayStatus() {
    if (STATE.overlayPollInFlight) return;
    STATE.overlayPollInFlight = true;
    try {
      let data = null;
      if (window.pywebview?.api?.get_overlay_status) {
        data = await window.pywebview.api.get_overlay_status();
      } else {
        data = await apiGet("/api/overlay");
      }
      if (data && typeof data === "object") {
        STATE.overlay = data;
        syncOverlayStatusDom();
      }
    } catch (_) {
      // Tolerate transient status fetch hiccup
    } finally {
      STATE.overlayPollInFlight = false;
    }
  }

  async function syncOverlaySettings(patch, toastMsg) {
    try {
      let res = null;
      if (window.pywebview?.api?.set_overlay_settings) {
        res = await window.pywebview.api.set_overlay_settings(patch);
      } else {
        res = await apiPost("/api/settings", patch);
      }
      if (res?.settings) STATE.settings = res.settings;
      if (res?.diagnostics) STATE.diagnostics = res.diagnostics;
      if (res?.overlay) STATE.overlay = res.overlay;
      syncOverlayStatusDom();
      if (toastMsg) showSnackbar(toastMsg);
      return res;
    } catch (err) {
      showSnackbar(err?.message || String(err));
      return null;
    }
  }

  async function toggleOverlayPreview() {
    const nextActive = !Boolean(STATE.overlay?.preview);
    try {
      let res = null;
      if (window.pywebview?.api?.set_overlay_preview) {
        res = await window.pywebview.api.set_overlay_preview(nextActive);
      } else {
        res = await apiPost("/api/overlay/preview", { active: nextActive });
      }
      if (res?.overlay) STATE.overlay = res.overlay;
      syncOverlayStatusDom();
      showSnackbar(nextActive ? t("toast_overlay_preview_on") : t("toast_overlay_preview_off"));
      return res;
    } catch (err) {
      showSnackbar(err?.message || String(err));
      return null;
    }
  }

  // ==================== GITHUB AUTO-UPDATER ====================
  function formatMegabytes(bytes) {
    const num = Number(bytes || 0);
    if (num <= 0) return "0.0 MB";
    return `${(num / (1024 * 1024)).toFixed(1)} MB`;
  }

  function getUpdatePillModel() {
    const u = STATE.update || {};
    const st = String(u.status || "idle");
    const ver = u.latest_version || STATE.appVersion || "1.0.0";
    if (st === "checking") {
      return { cls: "is-waiting", showDot: true, text: t("settings_updates_status_checking") };
    }
    if (st === "up_to_date") {
      return { cls: "is-connected", showDot: true, text: t("settings_updates_status_up_to_date") };
    }
    if (st === "available") {
      return { cls: "is-standby", showDot: true, text: t("settings_updates_status_available", { ver }) };
    }
    if (st === "downloading") {
      return { cls: "is-waiting", showDot: true, text: t("settings_updates_status_downloading", { pct: u.progress_pct || 0 }) };
    }
    if (st === "ready") {
      return { cls: "is-connected", showDot: true, text: t("settings_updates_status_ready", { ver }) };
    }
    if (st === "installing") {
      return { cls: "is-waiting", showDot: true, text: t("settings_updates_status_installing") };
    }
    if (st === "error") {
      return { cls: "is-disabled", showDot: false, text: t("settings_updates_status_error") };
    }
    return { cls: "is-disabled", showDot: false, text: t("settings_updates_status_idle") };
  }

  function updateDockUpdatePill() {
    const btn = document.getElementById("btn-dock-update");
    const txt = document.getElementById("dock-update-text");
    if (!btn || !txt) return;
    const u = STATE.update || {};
    const st = String(u.status || "idle");
    const ver = u.latest_version || "";
    btn.classList.remove("is-ready");

    if (st === "available" && ver) {
      btn.classList.remove("hidden");
      txt.textContent = t("dock_update_available", { ver });
      btn.title = t("settings_updates_desc_available", { ver });
    } else if (st === "downloading") {
      btn.classList.remove("hidden");
      txt.textContent = t("dock_update_downloading", { pct: u.progress_pct || 0 });
      btn.title = t("settings_updates_desc_downloading");
    } else if (st === "ready" && ver) {
      btn.classList.remove("hidden");
      btn.classList.add("is-ready");
      txt.textContent = t("dock_update_ready", { ver });
      btn.title = t("settings_updates_desc_ready", { ver });
    } else {
      btn.classList.add("hidden");
    }
  }

  function stopUpdatePolling() {
    if (STATE.updatePollTimer) {
      clearInterval(STATE.updatePollTimer);
      STATE.updatePollTimer = null;
    }
  }

  function ensureUpdatePolling() {
    const st = String(STATE.update?.status || "idle");
    if (st === "checking" || st === "downloading" || st === "installing") {
      if (!STATE.updatePollTimer) {
        STATE.updatePollTimer = setInterval(pollUpdateStatus, 550);
      }
    } else {
      stopUpdatePolling();
    }
  }

  function syncUpdateProgressInPlace() {
    updateDockUpdatePill();
    const u = STATE.update || {};
    const pill = document.getElementById("update-status-pill");
    if (pill) {
      const m = getUpdatePillModel();
      pill.className = `discord-rpc-pill ${m.cls}`;
      pill.innerHTML = `${m.showDot ? '<span class="rpc-pill-dot" aria-hidden="true"></span>' : ""}<span>${escHtml(m.text)}</span>`;
    }
    const bar = document.getElementById("update-progress-fill");
    const metaPct = document.getElementById("update-progress-pct");
    const metaBytes = document.getElementById("update-progress-bytes");
    if (bar) bar.style.width = `${Math.max(0, Math.min(100, Number(u.progress_pct || 0)))}%`;
    if (metaPct) metaPct.textContent = `${Math.max(0, Math.min(100, Number(u.progress_pct || 0)))}%`;
    if (metaBytes) {
      const total = Number(u.total_bytes || u.asset_size || 0);
      metaBytes.textContent = total > 0
        ? `${formatMegabytes(u.downloaded_bytes)} / ${formatMegabytes(total)}`
        : formatMegabytes(u.downloaded_bytes);
    }
  }

  async function pollUpdateStatus() {
    if (STATE.updatePollInFlight) return;
    STATE.updatePollInFlight = true;
    try {
      let data = null;
      if (window.pywebview?.api?.get_update_status) {
        data = await window.pywebview.api.get_update_status();
      } else {
        data = await apiGet("/api/update");
      }
      if (!data || typeof data !== "object") return;
      const prevStatus = String(STATE.update?.status || "idle");
      const nextStatus = String(data.status || "idle");
      STATE.update = data;
      updateDockUpdatePill();
      ensureUpdatePolling();

      if (prevStatus !== nextStatus) {
        if (STATE.updateManualCheckPending && nextStatus !== "checking") {
          STATE.updateManualCheckPending = false;
          if (nextStatus === "up_to_date") {
            showSnackbar(t("toast_update_up_to_date"));
          } else if (nextStatus === "available") {
            showSnackbar(t("toast_update_available", { ver: data.latest_version }));
          } else if (nextStatus === "error" && data.error) {
            showSnackbar(data.error);
          }
        } else if (prevStatus === "downloading" && nextStatus === "ready") {
          showSnackbar(t("toast_update_ready", { ver: data.latest_version }));
        } else if (prevStatus === "downloading" && nextStatus === "error" && data.error) {
          showSnackbar(data.error);
        }
        if (STATE.view === "settings" && STATE.settingsTab === "about" && !STATE.settingsQuery.trim()) {
          renderSettingsView();
        }
      } else if (nextStatus === "downloading") {
        syncUpdateProgressInPlace();
      }
    } catch (_) {
      // Quietly tolerate transient polling error
    } finally {
      STATE.updatePollInFlight = false;
    }
  }

  async function triggerUpdateCheck() {
    STATE.updateManualCheckPending = true;
    try {
      let res = null;
      if (window.pywebview?.api?.check_for_updates) {
        res = await window.pywebview.api.check_for_updates();
      } else {
        res = await apiPost("/api/update/check", {});
      }
      if (res?.update) STATE.update = res.update;
      updateDockUpdatePill();
      ensureUpdatePolling();
      if (STATE.view === "settings" && STATE.settingsTab === "about") {
        renderSettingsView();
      }
      showSnackbar(t("toast_update_checking"));
    } catch (err) {
      STATE.updateManualCheckPending = false;
      showSnackbar(err?.message || String(err));
    }
  }

  async function triggerUpdateDownload() {
    try {
      let res = null;
      if (window.pywebview?.api?.download_update) {
        res = await window.pywebview.api.download_update();
      } else {
        res = await apiPost("/api/update/download", {});
      }
      if (res?.update) STATE.update = res.update;
      updateDockUpdatePill();
      ensureUpdatePolling();
      if (STATE.view === "settings" && STATE.settingsTab === "about") {
        renderSettingsView();
      }
    } catch (err) {
      showSnackbar(err?.message || String(err));
    }
  }

  async function triggerUpdateInstall() {
    try {
      let res = null;
      if (window.pywebview?.api?.install_update) {
        res = await window.pywebview.api.install_update();
      } else {
        res = await apiPost("/api/update/install", {});
      }
      if (res?.update) STATE.update = res.update;
      updateDockUpdatePill();
      if (res?.ok) {
        if (res.mode === "source_open_folder") {
          showSnackbar(t("toast_update_folder_opened"));
        } else {
          showSnackbar(t("toast_update_installing"));
        }
      } else if (res?.update?.error) {
        showSnackbar(res.update.error);
      }
      if (STATE.view === "settings" && STATE.settingsTab === "about") {
        renderSettingsView();
      }
    } catch (err) {
      showSnackbar(err?.message || String(err));
    }
  }

  async function openUpdateReleasePage() {
    try {
      if (window.pywebview?.api?.open_release_page) {
        await window.pywebview.api.open_release_page();
      } else {
        await apiPost("/api/update/open-release", {});
      }
    } catch (_) {}
  }

  function getDiscordRpcPillModel() {
    const rpc = STATE.discordRpc || {};
    const enabled = Boolean(STATE.settings?.discord_rpc_enabled ?? rpc.enabled);
    if (!enabled || rpc.status === "disabled") {
      return {
        cls: "is-disabled",
        showDot: false,
        text: t("settings_discord_status_disabled"),
      };
    }
    if (rpc.status === "waiting_valorant") {
      return {
        cls: "is-standby",
        showDot: true,
        text: t("settings_discord_status_waiting_valorant"),
      };
    }
    if (rpc.status === "connected" || rpc.connected) {
      return {
        cls: "is-connected",
        showDot: true,
        text: t("settings_discord_status_connected"),
      };
    }
    return {
      cls: "is-waiting",
      showDot: true,
      text: t("settings_discord_status_waiting"),
    };
  }

  function syncDiscordRpcPillDom() {
    const pill = document.getElementById("discord-rpc-status-pill");
    if (!pill) return;
    const model = getDiscordRpcPillModel();
    pill.className = `discord-rpc-pill ${model.cls}`;
    pill.innerHTML = `${model.showDot ? '<span class="rpc-pill-dot" aria-hidden="true"></span>' : ""}<span>${escHtml(model.text)}</span>`;
  }

  async function pollDiscordRpcStatus() {
    if (STATE.discordPollInFlight) return;
    STATE.discordPollInFlight = true;
    try {
      let data = null;
      if (window.pywebview?.api?.get_discord_rpc_status) {
        data = await window.pywebview.api.get_discord_rpc_status();
      } else {
        data = await apiGet("/api/discord-rpc");
      }
      if (data && typeof data === "object") {
        STATE.discordRpc = data;
        syncDiscordRpcPillDom();
      }
    } catch (_) {
      // Quietly tolerate transient status fetch hiccup
    } finally {
      STATE.discordPollInFlight = false;
    }
  }

  async function syncDiscordRpcSettings(enabled, showRankScore, toastMsg) {
    try {
      let res = null;
      if (window.pywebview?.api?.set_discord_rpc) {
        res = await window.pywebview.api.set_discord_rpc(Boolean(enabled), Boolean(showRankScore));
      } else {
        res = await apiPost("/api/settings", {
          discord_rpc_enabled: Boolean(enabled),
          discord_rpc_show_rank_score: Boolean(showRankScore),
        });
      }
      if (res?.settings) STATE.settings = res.settings;
      if (res?.diagnostics) STATE.diagnostics = res.diagnostics;
      if (res?.discord_rpc) STATE.discordRpc = res.discord_rpc;
      syncDiscordRpcPillDom();
      if (toastMsg) showSnackbar(toastMsg);
      return res;
    } catch (err) {
      showSnackbar(err?.message || String(err));
      return null;
    }
  }

  function getBackgroundPillModel() {
    const bg = STATE.background || {};
    const enabled = STATE.settings ? STATE.settings.run_in_background !== false : bg.run_in_background !== false;
    if (!enabled || bg.status === "disabled") {
      return {
        cls: "is-disabled",
        showDot: false,
        text: t("settings_bg_status_disabled"),
      };
    }
    if (bg.tray_active || bg.status === "active") {
      return {
        cls: "is-connected",
        showDot: true,
        text: t("settings_bg_status_active"),
      };
    }
    return {
      cls: "is-standby",
      showDot: true,
      text: t("settings_bg_status_ready"),
    };
  }

  function syncBackgroundStatusDom() {
    const pill = document.getElementById("background-status-pill");
    if (pill) {
      const model = getBackgroundPillModel();
      pill.className = `discord-rpc-pill ${model.cls}`;
      pill.innerHTML = `${model.showDot ? '<span class="rpc-pill-dot" aria-hidden="true"></span>' : ""}<span>${escHtml(model.text)}</span>`;
    }
    const closeBtn = document.getElementById("btn-win-close");
    if (closeBtn) {
      const bgClose = STATE.settings?.run_in_background !== false && STATE.background?.tray_active;
      const closeLbl = bgClose ? t("win_close_bg") : t("win_close");
      closeBtn.title = closeLbl;
      closeBtn.setAttribute("aria-label", closeLbl);
    }
  }

  async function pollBackgroundStatus() {
    if (STATE.backgroundPollInFlight) return;
    STATE.backgroundPollInFlight = true;
    try {
      let data = null;
      if (window.pywebview?.api?.get_background_status) {
        data = await window.pywebview.api.get_background_status();
      } else {
        data = await apiGet("/api/background");
      }
      if (data && typeof data === "object") {
        STATE.background = data;
        syncBackgroundStatusDom();
      }
    } catch (_) {
      // Quietly tolerate transient status fetch hiccup
    } finally {
      STATE.backgroundPollInFlight = false;
    }
  }

  async function syncBackgroundSettings(patch, toastMsg) {
    try {
      let res = null;
      if (window.pywebview?.api?.set_background_settings) {
        res = await window.pywebview.api.set_background_settings(patch);
      } else {
        res = await apiPost("/api/settings", patch);
      }
      if (res?.settings) STATE.settings = res.settings;
      if (res?.diagnostics) STATE.diagnostics = res.diagnostics;
      if (res?.background) STATE.background = res.background;
      if (res?.overlay) STATE.overlay = res.overlay;
      if (res?.discord_rpc) STATE.discordRpc = res.discord_rpc;
      syncBackgroundStatusDom();
      const errMsg = res?.background?.startup_error;
      if (errMsg) {
        showSnackbar(errMsg);
      } else if (toastMsg) {
        showSnackbar(toastMsg);
      }
      return res;
    } catch (err) {
      showSnackbar(err?.message || String(err));
      return null;
    }
  }

  async function syncStateAfterTrayChange() {
    try {
      const boot = await apiGet("/api/bootstrap");
      if (boot?.settings) STATE.settings = boot.settings;
      if (boot?.diagnostics) STATE.diagnostics = boot.diagnostics;
      if (boot?.discord_rpc) STATE.discordRpc = boot.discord_rpc;
      if (boot?.overlay) STATE.overlay = boot.overlay;
      if (boot?.background) STATE.background = boot.background;
      if (boot?.update) STATE.update = boot.update;
      syncDiscordRpcPillDom();
      syncOverlayStatusDom();
      syncBackgroundStatusDom();
      updateDockUpdatePill();
      if (STATE.view === "settings" && !STATE.settingsQuery.trim()) {
        renderSettingsView();
      }
    } catch (_) {}
  }

  async function triggerHideToBackground() {
    try {
      let res = null;
      if (window.pywebview?.api?.hide_to_background) {
        res = await window.pywebview.api.hide_to_background();
      } else {
        res = await apiPost("/api/background/hide", {});
      }
      if (res?.background) STATE.background = res.background;
      if (!res?.ok) {
        showSnackbar(t("toast_bg_unavailable"));
      }
    } catch (_) {
      showSnackbar(t("toast_bg_unavailable"));
    }
  }

  async function triggerQuitApp() {
    try {
      if (window.pywebview?.api?.quit_app) {
        await window.pywebview.api.quit_app();
      } else {
        const res = await apiPost("/api/background/quit", {});
        if (!res?.ok) showSnackbar(t("toast_bg_unavailable"));
      }
    } catch (_) {
      showSnackbar(t("toast_bg_unavailable"));
    }
  }

  async function saveSettingsPatch(patch, toastMsg) {
    try {
      const res = await apiPost("/api/settings", patch);
      STATE.settings = res.settings;
      STATE.diagnostics = res.diagnostics;
      if (res.discord_rpc) STATE.discordRpc = res.discord_rpc;
      if (res.overlay) STATE.overlay = res.overlay;
      if (res.background) STATE.background = res.background;
      applyCurrentTheme();
      updateRailAndHeader();
      syncDiscordRpcPillDom();
      syncOverlayStatusDom();
      syncBackgroundStatusDom();
      if (toastMsg) showSnackbar(toastMsg);
      return res;
    } catch (err) {
      showSnackbar(err.message);
      return null;
    }
  }

  // ==================== RENDER: LIVE VIEW ====================
  function renderLiveHeaderBar(data) {
    const curLang = lang();
    const I18n = window.AsteriaI18n;
    const showScen = Boolean(data && data.source === "demo");
    const curScen = data?.demo_scenario || STATE.settings?.demo_scenario || "ingame";
    const isLiveRiot = Boolean(data && data.source === "riot_local" && data.state && data.state !== "OFFLINE");
    const liveBadgeText = isLiveRiot
      ? curLang === "en" ? "Live" : "En vivo"
      : data?.source === "demo"
        ? t("status_preview_badge")
        : "";
    const metaParts = [];
    if (data?.map?.name && data.state !== "MENUS" && data.state !== "OFFLINE") {
      metaParts.push(data.map.name);
    }
    if (data?.queue_label || data?.queue_id) {
      const qLabel = I18n.localizeMode(data.queue_id || data.mode_meta?.mode_id, curLang, data.queue_label, Boolean(data.is_custom));
      if (qLabel && data.state !== "OFFLINE") metaParts.push(qLabel);
    }
    if (data?.server_label && data.state !== "OFFLINE") {
      metaParts.push(data.server_label);
    }

    const scenBarHtml = showScen
      ? `
        <div id="demo-scenario-bar" class="segmented-bar" role="group" aria-label="Preview scenarios">
          <button class="seg-btn ${curScen === "ingame" ? "active" : ""}" data-scenario="ingame" type="button">${escHtml(t("scen_ingame"))}</button>
          <button class="seg-btn ${curScen === "deathmatch" ? "active" : ""}" data-scenario="deathmatch" type="button">${escHtml(t("scen_deathmatch"))}</button>
          <button class="seg-btn ${curScen === "pregame" ? "active" : ""}" data-scenario="pregame" type="button">${escHtml(t("scen_pregame"))}</button>
          <button class="seg-btn ${curScen === "menus" ? "active" : ""}" data-scenario="menus" type="button">${escHtml(t("scen_menus"))}</button>
        </div>
      `
      : "";

    return `
      <div class="view-header-row">
        <div class="view-title-group">
          <h1 class="view-bicolor-title">${escHtml(t("hero_live_prefix"))} <span class="accent-word">${escHtml(t("hero_live_accent"))}</span></h1>
          ${liveBadgeText ? `<span class="view-live-badge ${isLiveRiot ? "is-live" : ""}"><span class="view-live-dot" aria-hidden="true"></span>${escHtml(liveBadgeText)}</span>` : ""}
          ${metaParts.length ? `<span class="view-inline-meta">${escHtml(metaParts.join(" · "))}</span>` : ""}
        </div>
        ${scenBarHtml}
      </div>
    `;
  }

  function wireScenarioButtons(container) {
    container.querySelectorAll("#demo-scenario-bar .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchDemoScenario(btn.dataset.scenario));
    });
  }

  function renderRoundTimeline(score, modeMeta) {
    if (modeMeta && modeMeta.has_rounds === false) return "";
    const rounds = score?.rounds || [];
    if (!rounds.length) return "";
    const halftime = Number(modeMeta?.halftime_round ?? 12);
    const maxReg = Number(modeMeta?.max_reg_rounds ?? 24);
    const totalSlots = Math.max(maxReg, rounds.length);
    const latestIdx = rounds.length - 1;
    const pips = [];
    for (let i = 0; i < totalSlots; i++) {
      if (halftime > 0 && i === halftime) {
        pips.push(`<span class="round-halftime" title="${escHtml(t("round_halftime", { round: halftime + 1 }))}"></span>`);
      }
      const r = rounds[i];
      if (r) {
        const label = r.winner === "ally" ? t("round_win") : t("round_loss");
        const latestCls = i === latestIdx ? "is-latest" : "";
        pips.push(`<span class="round-pip ${escHtml(r.winner)} ${latestCls}" title="${escHtml(t("round_tip", { round: r.round, label }))}"></span>`);
      } else {
        pips.push(`<span class="round-pip" title="${escHtml(t("round_pending"))}"></span>`);
      }
    }
    return `<div class="round-timeline" aria-label="Round timeline">${pips.join("")}</div>`;
  }

  function renderFormPips(form) {
    if (!form || !form.length) {
      return `<div class="form-strip"><span class="sub-muted">${escHtml(t("no_history"))}</span></div>`;
    }
    return `
      <div class="form-strip">
        ${form
          .slice(0, 5)
          .map((f) => {
            const sign = f.rr_delta > 0 ? `+${f.rr_delta}` : `${f.rr_delta}`;
            const lbl = f.result === "W" ? t("win_letter") : f.result === "L" ? t("loss_letter") : t("draw_letter");
            const word = f.result === "W" ? t("win_word") : f.result === "L" ? t("loss_word") : t("draw_word");
            const tip = t("form_tip", { result: word, sign, map: f.map || "" });
            return `<span class="form-pip ${escHtml(f.result)}" title="${escHtml(tip)}">${escHtml(lbl)}</span>`;
          })
          .join("")}
      </div>
    `;
  }

  function formatPartySizeLabel(size) {
    const n = Number(size || 2);
    if (n <= 2) return t("party_duo");
    if (n === 3) return t("party_trio");
    return t("party_stack", { n });
  }

  function renderPartyBadge(p) {
    if (!p || !p.party_group) return "";
    const sizeLabel = formatPartySizeLabel(p.party_size || 2);
    const isOwn = Boolean(p.is_own_party);
    const isLikely = p.party_confidence === "likely";
    const colorIdx = Number(p.party_color_idx ?? (isOwn ? 0 : 1 + ((p.party_group - 1) % 4)));
    const text = isOwn
      ? t("own_party_badge_size", { label: sizeLabel })
      : t("party_badge_size", { n: p.party_group, label: sizeLabel });
    const members = Array.isArray(p.party_members) && p.party_members.length ? p.party_members.join(", ") : "";
    const tip = members
      ? t(isLikely ? "party_likely_tip" : "party_with_tip", { members })
      : text;
    const cls = isOwn ? "own-party" : `p-${Math.max(1, Math.min(4, colorIdx || 1))}`;
    return `<span class="badge-party ${cls} ${isLikely ? "likely" : ""}" title="${escHtml(tip)}">${escHtml(text)}</span>`;
  }

  function renderTeamCard(title, side, avgTier, teamScore, players, teamKind) {
    const curLang = lang();
    const I18n = window.AsteriaI18n;
    const sideLabel = I18n.localizeSide(side, curLang);
    const avgRankName = I18n.localizeRankName(avgTier?.name, curLang);
    const headerKind = teamKind === "ffa" || teamKind === "lobby" ? "ally" : teamKind;
    const partyCount = new Set(players.filter((pl) => Number(pl.party_group || 0) > 0).map((pl) => pl.party_group)).size;
    const partiesPill =
      partyCount > 0 && teamKind !== "ffa" && teamKind !== "lobby"
        ? `<span class="team-side-pill">${escHtml(t(partyCount === 1 ? "team_parties_pill" : "team_parties_pill_plural", { n: partyCount }))}</span>`
        : "";

    const rowsHtml = players
      .map((p, idx) => {
        const isLobbyRow = Boolean(p.in_lobby);
        const agentFallbackLabel = isLobbyRow ? p.name : p.agent?.name || "";
        const agentIcon = mediaImgUrl(p.agent?.icon) || makeMonogramIconData(agentFallbackLabel);
        const currIcon = mediaImgUrl(p.current_tier?.small_icon || p.current_tier?.large_icon) || FALLBACK_ICON_DATA;
        const peakIcon = mediaImgUrl(p.peak_tier?.small_icon || p.peak_tier?.large_icon) || FALLBACK_ICON_DATA;
        const avatarImg = isLobbyRow ? mediaImgUrl(p.player_card) || currIcon || FALLBACK_ICON_DATA : agentIcon;
        const currRankName = I18n.localizeRankName(p.current_tier?.name, curLang);
        const peakRankName = I18n.localizeRankName(p.peak_tier?.name, curLang);
        const isMaskedHidden = Boolean(p.incognito && !p.is_self && !p.incognito_revealed);
        const displayTag = isMaskedHidden ? t("hidden_tag") : p.tag;
        const lockNote = !isLobbyRow && p.character_selection_state === "selected" ? t("selecting_suffix") : "";
        const partyBadge = renderPartyBadge(p);
        const youBadge = p.is_self ? `<span class="badge-you">${escHtml(t("you_badge"))}</span>` : "";
        const leaderBadge = isLobbyRow && p.is_party_leader
          ? `<span class="badge-leader">${escHtml(t("lobby_leader"))}</span>`
          : "";
        const hiddenBadge = p.incognito && !p.is_self && p.incognito_revealed
          ? `<span class="badge-hidden" title="${escHtml(t("incognito_revealed_tip"))}">${escHtml(t("incognito_badge"))}</span>`
          : "";
        const readyBadge = isLobbyRow
          ? `<span class="badge-ready ${p.is_ready !== false ? "ready" : ""}"><span class="badge-ready-dot"></span>${escHtml(p.is_ready !== false ? t("lobby_ready") : t("lobby_not_ready"))}</span>`
          : "";
        const partyBarClass = p.party_group
          ? `party-bar-${p.is_own_party ? 0 : Math.max(1, Math.min(4, Number(p.party_color_idx || 1)))}`
          : "";
        const perfTop = p.kd != null ? `${Number(p.kd).toFixed(2)} K/D` : t("wr_short", { wr: p.act_winrate });
        const perfSub = p.hs_pct != null ? `${p.hs_pct}% HS` : t(Number(p.act_games) === 1 ? "matches_count_one" : "matches_count", { n: p.act_games });
        const roleSub = isLobbyRow
          ? (Number(p.party_size || 1) > 1 ? t("lobby_role_party", { n: p.party_size }) : t("lobby_role_solo"))
          : `${p.agent?.name || ""}`;

        const isSyncingRank = Boolean(p.rank_loading) && Number(p.current_tier?.tier || 0) === 0;
        const currRankLabel = isSyncingRank ? t("rank_syncing") : currRankName;
        const currRrLabel = isSyncingRank ? t("rank_retrying") : `${p.rr ?? 0} RR`;

        return `
          <div class="roster-row ${p.is_self ? "is-self" : ""} ${partyBarClass}" data-team="${escHtml(teamKind)}" data-idx="${idx}" tabindex="0" role="button">
            <div class="player-cell">
              <div class="agent-avatar-wrap">
                <img src="${escHtml(avatarImg)}" data-orig-src="${escHtml(avatarImg)}" data-fallback-label="${escHtml(agentFallbackLabel)}" alt="${escHtml(agentFallbackLabel)}" onerror="window.__asteriaImgErr(this, false)" />
              </div>
              <div class="player-name-block">
                <div class="player-name-line">
                  <span class="player-name">${escHtml(p.name)}</span>
                  <span class="player-tag">#${escHtml(displayTag)}</span>
                  ${youBadge}
                  ${leaderBadge}
                  ${hiddenBadge}
                  ${partyBadge}
                  ${readyBadge}
                </div>
                <div class="player-subline">${escHtml(roleSub)} · ${escHtml(t("level_short", { lvl: p.level || "—" }))}${escHtml(lockNote)}</div>
              </div>
            </div>

            <div class="rank-cell">
              <img src="${escHtml(currIcon)}" data-orig-src="${escHtml(currIcon)}" alt="" onerror="window.__asteriaImgErr(this, true)" />
              <div class="rank-text-wrap">
                <span class="rank-name">${escHtml(currRankLabel)}</span>
                <span class="rank-rr">${escHtml(currRrLabel)}</span>
              </div>
            </div>

            <div class="rank-cell peak">
              <img src="${escHtml(peakIcon)}" data-orig-src="${escHtml(peakIcon)}" alt="" onerror="window.__asteriaImgErr(this, true)" />
              <div class="rank-text-wrap">
                <span class="rank-name">${escHtml(peakRankName)}</span>
                <span class="sub-muted">${escHtml(t("col_peak"))}</span>
              </div>
            </div>

            <div class="act-cell">
              <span class="mono-strong">${escHtml(p.act_wins)}-${escHtml(p.act_losses)}</span>
              <span class="sub-muted">${escHtml(t("wr_short", { wr: p.act_winrate }))}</span>
            </div>

            <div class="perf-cell">
              <span class="mono-strong">${escHtml(perfTop)}</span>
              <span class="sub-muted">${escHtml(perfSub)}</span>
            </div>

            <div>${renderFormPips(p.form)}</div>
          </div>
        `;
      })
      .join("");

    return `
      <section class="team-card">
        <div class="team-card-header ${escHtml(headerKind)}">
          <div class="team-header-left">
            <span class="team-title ${escHtml(headerKind)}">${escHtml(title)}</span>
            ${sideLabel ? `<span class="team-side-pill">${escHtml(sideLabel)}</span>` : ""}
            ${teamKind === "ffa" ? `<span class="team-side-pill">${escHtml(t("players_count", { count: players.length }))}</span>` : ""}
            ${teamKind === "lobby" ? `<span class="team-side-pill">${escHtml(t("lobby_slots", { n: players.length }))}</span>` : ""}
            ${partiesPill}
          </div>
          <div class="team-header-right">
            <span class="avg-rank-pill" title="${escHtml(t("avg_rank_title"))}">
              <img src="${escHtml(mediaImgUrl(avgTier?.small_icon || avgTier?.large_icon) || FALLBACK_ICON_DATA)}" alt="" onerror="this.src='${FALLBACK_ICON_DATA}'" />
              <span>${escHtml(t("avg_team", { rank: avgRankName }))}</span>
            </span>
            ${teamScore !== null ? `<span class="team-score-badge ${escHtml(headerKind)}">${escHtml(teamScore)}</span>` : ""}
          </div>
        </div>
        <div class="roster-grid-head">
          <span>${escHtml(t("col_player"))}</span>
          <span>${escHtml(t("col_current_rank"))}</span>
          <span>${escHtml(t("col_peak"))}</span>
          <span>${escHtml(t("col_act"))}</span>
          <span>${escHtml(t("col_performance"))}</span>
          <span style="text-align:right">${escHtml(t("col_form"))}</span>
        </div>
        <div>${rowsHtml}</div>
      </section>
    `;
  }

  function renderLiveView() {
    const curLang = lang();
    const I18n = window.AsteriaI18n;
    const container = document.getElementById("view-container");
    container.classList.remove("is-settings-view");
    const data = STATE.liveData;
    if (!data) {
      container.innerHTML = `<div class="loading-shell"><div class="asteria-spinner"></div><p>${escHtml(t("loading_live"))}</p></div>`;
      return;
    }

    const modeMeta = data.mode_meta || {
      layout: "rounds",
      has_sides: true,
      has_rounds: true,
      halftime_round: 12,
      max_reg_rounds: 24,
      objective_label: "",
    };
    const lobbyList = data.lobby_players && data.lobby_players.length ? data.lobby_players : data.ally_team || [];
    const lobbyAvg = data.lobby_avg_tier || data.ally_avg_tier;
    const isCustomMode = Boolean(data.is_custom || modeMeta.is_custom);
    const queueDisp = I18n.localizeMode(data.queue_id || modeMeta.mode_id, curLang, data.queue_label, isCustomMode);
    const liveHeaderHtml = renderLiveHeaderBar(data);

    if (data.state === "MENUS" && lobbyList.length > 0) {
      const lobbyState = String(data.lobby_state || "DEFAULT").toUpperCase();
      const statusChipText =
        lobbyState === "MATCHMAKING"
          ? t("lobby_status_queue")
          : lobbyState === "CUSTOM_GAME_SETUP"
            ? t("lobby_status_custom")
            : t("lobby_status_idle");
      const titleText =
        lobbyList.length >= 2 ? t("lobby_title_party", { n: lobbyList.length }) : t("lobby_title_solo");
      const subText =
        lobbyState === "MATCHMAKING"
          ? t("lobby_subtitle_queue", { queue: queueDisp })
          : t("lobby_subtitle_idle", { queue: queueDisp });
      const accessText = data.party_accessibility === "CLOSED" ? t("lobby_closed") : t("lobby_open");
      const avgLobbyName = I18n.localizeRankName(lobbyAvg?.name, curLang);

      container.innerHTML = `
        <div class="view-inner">
          ${liveHeaderHtml}

          <section class="lobby-hero-card">
            <div class="hero-dotmatrix" aria-hidden="true"></div>
            <div class="lobby-hero-left">
              <div class="lobby-hero-pills">
                <span class="asteria-chip chip-tonal">
                  <span class="status-dot live"></span>
                  ${escHtml(statusChipText)} · ${escHtml(queueDisp)}
                </span>
                <span class="asteria-chip chip-tonal">${escHtml(accessText)} · ${escHtml(t("lobby_slots", { n: lobbyList.length }))}</span>
                ${data.server_label ? `<span class="asteria-chip chip-tonal">${escHtml(data.server_label)}</span>` : ""}
                ${data.source === "demo" ? `<span class="asteria-chip chip-tonal">${escHtml(t("status_preview_badge"))}</span>` : ""}
              </div>
              <div>
                <h2 class="lobby-hero-title">${escHtml(titleText)}</h2>
                <div class="lobby-hero-sub">${escHtml(subText)}</div>
              </div>
            </div>
            <div class="lobby-hero-right">
              <span class="avg-rank-pill" title="${escHtml(t("avg_rank_title"))}">
                <img src="${escHtml(mediaImgUrl(lobbyAvg?.small_icon || lobbyAvg?.large_icon) || FALLBACK_ICON_DATA)}" alt="" onerror="this.src='${FALLBACK_ICON_DATA}'" />
                <span>${escHtml(t("avg_lobby", { rank: avgLobbyName }))}</span>
              </span>
            </div>
          </section>

          <div class="live-info-strip">
            <span>${escHtml(queueDisp)} ${data.server_label ? `· ${escHtml(data.server_label)}` : ""}</span>
            <span>${escHtml(t("live_hint_click"))}</span>
          </div>

          ${renderTeamCard(t("lobby_players_header"), "", lobbyAvg, null, lobbyList, "lobby")}
        </div>
      `;

      wireScenarioButtons(container);
      container.querySelectorAll(".roster-row").forEach((row) => {
        const openRow = () => {
          const player = lobbyList?.[Number(row.dataset.idx)];
          if (player) openPlayerModal(player);
        };
        row.addEventListener("click", openRow);
        row.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            openRow();
          }
        });
      });
      return;
    }

    if (data.state === "MENUS" || data.state === "OFFLINE") {
      container.innerHTML = `
        <div class="view-inner">
          ${liveHeaderHtml}

          <section class="standby-card">
            <div class="hero-dotmatrix" aria-hidden="true"></div>
            <div class="standby-brand-row">
              ${asteriaBrandMarkHtml("is-sm")}
              <span class="asteria-chip chip-tonal">
                <span class="status-dot ${data.state === "MENUS" ? "live" : ""}"></span>
                ${escHtml(data.state === "MENUS" ? t("standby_menus_chip") : t("standby_offline_chip"))}
              </span>
            </div>
            <h2 class="standby-title">${escHtml(t("standby_title"))}</h2>
            <p class="standby-desc">${escHtml(t("standby_desc_fallback"))}</p>
            <div class="standby-actions">
              <button class="asteria-btn asteria-btn-filled" id="btn-jump-stats" type="button">${escHtml(t("standby_btn_stats"))}</button>
              <button class="asteria-btn asteria-btn-outlined" id="btn-jump-settings" type="button">${escHtml(t("standby_btn_settings"))}</button>
            </div>
          </section>
        </div>
      `;
      wireScenarioButtons(container);
      document.getElementById("btn-jump-stats")?.addEventListener("click", () => navigateTo("stats"));
      document.getElementById("btn-jump-settings")?.addEventListener("click", () => navigateToSettings("tracker"));
      return;
    }

    const mapObj = data.map || {};
    const score = data.score || { ally: 0, enemy: 0, rounds: [] };
    const isPregame = data.state === "PREGAME";
    const isFfa = modeMeta.layout === "ffa" && !isPregame;
    const isTdm = modeMeta.layout === "tdm" && !isPregame;
    const isPractice = modeMeta.layout === "practice" && !isPregame;
    const isSoloCustom = isCustomMode && !isPregame && !isFfa && (data.enemy_team || []).length === 0;
    const allyScoreDisp = isPregame || isFfa || isPractice || isSoloCustom ? null : score.ally;
    const enemyScoreDisp = isPregame || isFfa || isPractice || isSoloCustom ? null : score.enemy;
    const objLabel = I18n.localizeObjective(modeMeta, curLang);

    const heroSubtitle =
      isFfa || isTdm || isPractice || isSoloCustom
        ? escHtml(objLabel || queueDisp)
        : data.ally_side
          ? `${escHtml(t("team_starts_on"))} <strong>${escHtml(I18n.localizeSide(data.ally_side, curLang))}</strong>${objLabel ? ` · ${escHtml(objLabel)}` : ""}`
          : escHtml(objLabel || t("loading_match"));

    let heroRightHtml = "";
    if (isPregame) {
      heroRightHtml = `<div class="hero-pill" style="font-size:13px; padding:8px 16px;">${escHtml(t("choosing_agents"))}</div>`;
    } else if (isPractice || isSoloCustom) {
      heroRightHtml = `<div class="hero-pill" style="font-size:13px; padding:8px 16px;">${escHtml(queueDisp)}</div>`;
    } else if (isFfa) {
      const avgLobbyName = I18n.localizeRankName(lobbyAvg?.name, curLang);
      heroRightHtml = `
        <div class="ffa-summary-cluster">
          <span class="ffa-count-badge">${escHtml(t("players_count", { count: lobbyList.length }))}</span>
          <span class="hero-pill">
            <img src="${escHtml(mediaImgUrl(lobbyAvg?.small_icon || lobbyAvg?.large_icon) || FALLBACK_ICON_DATA)}" alt="" style="width:17px; height:17px; object-fit:contain;" onerror="this.style.display='none'" />
            <span>${escHtml(t("avg_lobby", { rank: avgLobbyName }))}</span>
          </span>
        </div>
      `;
    } else {
      const allyNum = Number(score.ally ?? 0);
      const enemyNum = Number(score.enemy ?? 0);
      const totalScore = allyNum + enemyNum;
      const allyPct = totalScore > 0 ? Math.round((allyNum / totalScore) * 1000) / 10 : 0;
      const enemyPct = totalScore > 0 ? Math.max(0, Math.round((100 - allyPct) * 10) / 10) : 0;
      const roundsArr = Array.isArray(score.rounds) ? score.rounds : [];
      const maxReg = Number(modeMeta?.max_reg_rounds ?? 24);
      const roundBadgeText = roundsArr.length > 0
        ? roundsArr.length > maxReg
          ? t("round_overtime")
          : t("round_short", { n: roundsArr.length })
        : "";
      const timelineHtml = renderRoundTimeline(score, modeMeta);
      const allyLeadCls = allyNum > enemyNum ? "is-leading" : "";
      const enemyLeadCls = enemyNum > allyNum ? "is-leading" : "";

      heroRightHtml = `
        <div class="hero-scoreboard-panel ${timelineHtml ? "" : "no-timeline"}">
          <div class="hero-sb-main">
            <div class="hero-sb-team ally ${allyLeadCls}">
              <span class="hero-sb-label">
                <span class="hero-sb-dot ally" aria-hidden="true"></span>
                <span>${escHtml(t("ally_team"))}</span>
              </span>
              <span class="hero-sb-score tabular-nums">${escHtml(score.ally)}</span>
            </div>
            <div class="hero-sb-center">
              <span class="hero-sb-sep" aria-hidden="true">:</span>
              ${roundBadgeText ? `<span class="hero-sb-round tabular-nums">${escHtml(roundBadgeText)}</span>` : ""}
            </div>
            <div class="hero-sb-team enemy ${enemyLeadCls}">
              <span class="hero-sb-label">
                <span class="hero-sb-dot enemy" aria-hidden="true"></span>
                <span>${escHtml(t("enemy_team"))}</span>
              </span>
              <span class="hero-sb-score tabular-nums">${escHtml(score.enemy)}</span>
            </div>
          </div>
          <div class="hero-sb-momentum" aria-hidden="true">
            <span class="hero-sb-mom-ally" style="width:${allyPct}%"></span>
            <span class="hero-sb-mom-enemy" style="width:${enemyPct}%"></span>
          </div>
          ${timelineHtml}
        </div>
      `;
    }

    let rostersHtml = "";
    if (isFfa) {
      rostersHtml = renderTeamCard(t("dm_lobby_title"), "", lobbyAvg, null, lobbyList, "ffa");
    } else if (isPractice || isSoloCustom) {
      rostersHtml = renderTeamCard(t("ally_team"), "", data.ally_avg_tier, null, data.ally_team || [], "ally");
    } else {
      const allyCard = renderTeamCard(
        t("ally_team"),
        modeMeta.has_sides ? data.ally_side : "",
        data.ally_avg_tier,
        allyScoreDisp,
        data.ally_team || [],
        "ally"
      );
      const enemyCard = isPregame
        ? `
          <section class="asteria-card enemy-hidden-card">
            <div>
              <div style="font-family:var(--font-display); font-size:15.5px; font-weight:700; color:var(--enemy-coral);">${escHtml(t("enemy_hidden_title"))}</div>
              <div style="font-size:13px; color:var(--text-secondary); margin-top:4px;">${escHtml(t("enemy_hidden_desc"))}</div>
            </div>
            <span class="asteria-chip chip-tonal">${escHtml(t("waiting_start"))}</span>
          </section>
        `
        : renderTeamCard(
            t("enemy_team"),
            modeMeta.has_sides ? data.enemy_side : "",
            data.enemy_avg_tier,
            enemyScoreDisp,
            data.enemy_team || [],
            "enemy"
          );
      rostersHtml = `${allyCard}${enemyCard}`;
    }

    container.innerHTML = `
      <div class="view-inner">
        ${liveHeaderHtml}

        <section class="hero-match-banner">
          ${mapObj.splash ? `<img class="hero-bg-img" src="${escHtml(mapObj.splash)}" alt="${escHtml(mapObj.name)}" onerror="this.style.display='none'" />` : ""}
          <div class="hero-scrim"></div>
          <div class="hero-dotmatrix" aria-hidden="true"></div>
          <div class="hero-content">
            <div class="hero-left">
              <div class="hero-meta-pills">
                <span class="hero-pill">
                  <span class="status-dot live"></span>
                  ${escHtml(isPregame ? t("status_pregame") : t("status_ingame"))} · ${escHtml(queueDisp)}
                </span>
                ${data.server_label ? `<span class="hero-pill">${escHtml(data.server_label)}</span>` : ""}
                ${data.source === "demo" ? `<span class="hero-pill">${escHtml(t("status_preview_badge"))}</span>` : ""}
              </div>
              <div>
                <h2 class="hero-map-title">${escHtml(mapObj.name || "Map")}</h2>
                <div class="hero-subtitle">${heroSubtitle}</div>
              </div>
            </div>

            <div class="hero-right">${heroRightHtml}</div>
          </div>
        </section>

        <div class="live-info-strip">
          <span>${escHtml(queueDisp)} ${data.server_label ? `· ${escHtml(data.server_label)}` : ""}</span>
          <span>${escHtml(t("live_hint_click"))}</span>
        </div>

        ${rostersHtml}
      </div>
    `;

    wireScenarioButtons(container);
    container.querySelectorAll(".roster-row").forEach((row) => {
      const openRow = () => {
        const team = row.dataset.team === "enemy" ? data.enemy_team : row.dataset.team === "ffa" ? lobbyList : data.ally_team;
        const player = team?.[Number(row.dataset.idx)];
        if (player) openPlayerModal(player);
      };
      row.addEventListener("click", openRow);
      row.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openRow();
        }
      });
    });
  }

  // ==================== RENDER: PROFILE / STATS BENTO ====================
  function buildSmoothSplinePath(coords, minY, maxY) {
    if (!coords || !coords.length) return "";
    if (coords.length === 1) return `M ${coords[0].x.toFixed(1)} ${coords[0].y.toFixed(1)}`;
    if (coords.length === 2) {
      return `M ${coords[0].x.toFixed(1)} ${coords[0].y.toFixed(1)} L ${coords[1].x.toFixed(1)} ${coords[1].y.toFixed(1)}`;
    }
    const clampY = (y) => Math.max(minY, Math.min(maxY, y));
    let d = `M ${coords[0].x.toFixed(1)} ${coords[0].y.toFixed(1)}`;
    for (let i = 0; i < coords.length - 1; i++) {
      const p0 = coords[Math.max(0, i - 1)];
      const p1 = coords[i];
      const p2 = coords[i + 1];
      const p3 = coords[Math.min(coords.length - 1, i + 2)];
      const c1x = p1.x + (p2.x - p0.x) / 6;
      const c1y = clampY(p1.y + (p2.y - p0.y) / 6);
      const c2x = p2.x - (p3.x - p1.x) / 6;
      const c2y = clampY(p2.y - (p3.y - p1.y) / 6);
      d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
    }
    return d;
  }

  function computeRrChartGeometry(points) {
    const w = 520;
    const h = 220;
    const padLeft = 36;
    const padRight = 14;
    const padTop = 16;
    const padBottom = 18;
    const vals = points.map((p) => Number(p.rr || 0));
    const rawMin = Math.min(...vals);
    const rawMax = Math.max(...vals);
    const minV = rawMax > 100 ? Math.max(0, Math.floor((rawMin - 15) / 10) * 10) : Math.min(0, rawMin);
    const maxV =
      rawMax > 100
        ? Math.max(minV + 40, Math.ceil((rawMax + 15) / 10) * 10)
        : Math.max(minV + 20, 100);
    const midV = Math.round((minV + maxV) / 2);
    const span = Math.max(20, maxV - minV);
    const plotW = w - padLeft - padRight;
    const plotH = h - padTop - padBottom;
    const yFor = (v) => h - padBottom - ((v - minV) / span) * plotH;

    const coords = points.map((p, i) => {
      const x = points.length === 1 ? padLeft + plotW / 2 : padLeft + (i / (points.length - 1)) * plotW;
      const y = yFor(Number(p.rr || 0));
      return { x, y, p, i };
    });

    return { w, h, padLeft, padRight, padTop, padBottom, minV, midV, maxV, yFor, coords };
  }

  function renderRrTrendPanel(points, idPrefix = "main") {
    if (!points || points.length === 0) {
      return `<div class="rr-trend-empty-state"><p class="table-empty-cell">${escHtml(t("rr_trend_empty"))}</p></div>`;
    }

    const geom = computeRrChartGeometry(points);
    const { w, h, padLeft, padRight, minV, midV, maxV, yFor, coords } = geom;
    const gradId = `rrAreaGrad-${escHtml(idPrefix)}`;
    const yBottom = yFor(minV);
    const yMid = yFor(midV);
    const yTop = yFor(maxV);

    const linePath = buildSmoothSplinePath(coords, geom.padTop, yBottom);
    const areaPath =
      coords.length >= 2
        ? `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${yBottom.toFixed(1)} L ${coords[0].x.toFixed(1)} ${yBottom.toFixed(1)} Z`
        : "";

    const hitColsHtml = coords
      .map((c, i) => {
        const leftX = i === 0 ? padLeft - 12 : (coords[i - 1].x + c.x) / 2;
        const rightX = i === coords.length - 1 ? w - padRight + 12 : (c.x + coords[i + 1].x) / 2;
        const colW = Math.max(10, rightX - leftX);
        const mLabel = c.p.map && c.p.map !== "Desconocido" ? c.p.map : t("rr_unknown_map");
        const dSign = Number(c.p.delta || 0) > 0 ? `+${c.p.delta}` : `${c.p.delta ?? 0}`;
        return `<rect class="rr-hit-col" data-rr-idx="${i}" x="${leftX.toFixed(1)}" y="0" width="${colW.toFixed(1)}" height="${h}" tabindex="0" role="button" aria-label="${escHtml(mLabel + ": " + dSign + " RR")}" />`;
      })
      .join("");

    const deltas = points.map((p) => Number(p.delta || 0));
    const netDelta = deltas.reduce((a, b) => a + b, 0);
    const netText = netDelta > 0 ? `+${netDelta} RR` : `${netDelta} RR`;
    const netColor = netDelta > 0 ? "var(--win-green)" : netDelta < 0 ? "var(--enemy-coral)" : "inherit";
    const winsCount = deltas.filter((d) => d > 0).length;
    const lossesCount = deltas.filter((d) => d < 0).length;

    const gains = deltas.filter((d) => d > 0);
    const avgGain = gains.length ? `+${Math.round(gains.reduce((a, b) => a + b, 0) / gains.length)} RR` : "—";
    const bestGainSub = gains.length ? t("rr_best_gain", { n: Math.max(...gains) }) : t("rr_no_wins");

    const losses = deltas.filter((d) => d < 0);
    const avgLoss = losses.length ? `${Math.round(losses.reduce((a, b) => a + b, 0) / losses.length)} RR` : "—";
    const worstLossSub = losses.length ? t("rr_worst_loss", { n: Math.min(...losses) }) : t("rr_no_losses");

    const lastDelta = deltas[deltas.length - 1] ?? 0;
    let streakCount = 0;
    if (lastDelta !== 0) {
      const targetPositive = lastDelta > 0;
      for (let i = deltas.length - 1; i >= 0; i--) {
        if ((targetPositive && deltas[i] > 0) || (!targetPositive && deltas[i] < 0)) {
          streakCount++;
        } else {
          break;
        }
      }
    }
    const streakVal =
      lastDelta > 0
        ? t("rr_streak_win", { n: streakCount })
        : lastDelta < 0
          ? t("rr_streak_loss", { n: streakCount })
          : t("rr_streak_draw");
    const streakColor = lastDelta > 0 ? "var(--win-green)" : lastDelta < 0 ? "var(--enemy-coral)" : "inherit";
    const peakWindowRr = Math.max(...points.map((p) => Number(p.rr || 0)));

    const stripStart = Math.max(0, points.length - 5);
    const recentStripHtml = points
      .slice(stripStart)
      .map((p, offset) => {
        const idx = stripStart + offset;
        const d = Number(p.delta || 0);
        const sign = d > 0 ? `+${d}` : `${d}`;
        const mapShort = p.map && p.map !== "Desconocido" ? p.map : p.label || `P${idx + 1}`;
        return `
          <button class="rr-mini-pill" data-rr-idx="${idx}" type="button">
            <span>${escHtml(mapShort)}</span>
            <span class="rr-mini-delta ${d >= 0 ? "pos" : "neg"}">${escHtml(sign)}</span>
          </button>
        `;
      })
      .join("");

    return `
      <div class="analytics-card-body">
        <div class="rr-chart-wrap">
          <svg class="sparkline-svg" viewBox="0 0 ${w} ${h}">
            <defs>
              <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stop-color="var(--accent-blue)" stop-opacity="0.26" />
                <stop offset="100%" stop-color="var(--accent-blue)" stop-opacity="0.0" />
              </linearGradient>
            </defs>
            <text class="rr-axis-label" x="2" y="${(yTop + 4).toFixed(1)}">${escHtml(maxV)}</text>
            <text class="rr-axis-label" x="2" y="${(yMid + 4).toFixed(1)}">${escHtml(midV)}</text>
            <text class="rr-axis-label" x="2" y="${(yBottom + 4).toFixed(1)}">${escHtml(minV)}</text>
            <line x1="${padLeft}" y1="${yTop.toFixed(1)}" x2="${w - padRight}" y2="${yTop.toFixed(1)}" stroke="var(--border-hairline)" stroke-dasharray="3 4" />
            <line x1="${padLeft}" y1="${yMid.toFixed(1)}" x2="${w - padRight}" y2="${yMid.toFixed(1)}" stroke="var(--border-hairline)" stroke-dasharray="3 4" />
            <line x1="${padLeft}" y1="${yBottom.toFixed(1)}" x2="${w - padRight}" y2="${yBottom.toFixed(1)}" stroke="var(--border-subtle)" stroke-dasharray="3 4" />
            ${areaPath ? `<path d="${areaPath}" fill="url(#${gradId})" />` : ""}
            ${coords.length >= 2 ? `<path d="${linePath}" fill="none" stroke="var(--accent-blue)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />` : ""}
            <line class="rr-hover-guide" x1="0" y1="${geom.padTop}" x2="0" y2="${yBottom.toFixed(1)}" />
            ${coords
              .map(({ x, y, p, i }) => {
                const col = Number(p.delta || 0) >= 0 ? "var(--win-green)" : "var(--enemy-coral)";
                return `
                  <g>
                    <circle class="rr-dot-halo" data-rr-idx="${i}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="8.5" fill="${col}" />
                    <circle class="rr-dot" data-rr-idx="${i}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.8" fill="${col}" stroke="var(--card-bg)" stroke-width="1.8" />
                  </g>
                `;
              })
              .join("")}
            ${hitColsHtml}
          </svg>
          <div class="rr-tooltip" aria-hidden="true"></div>
        </div>
      </div>

      <div class="rr-summary-grid">
        <div class="rr-stat-tile">
          <span class="rr-stat-label">${escHtml(t("rr_net_label"))}</span>
          <span class="rr-stat-val" style="color:${netColor}">${escHtml(netText)}</span>
          <span class="rr-stat-sub">${escHtml(`${winsCount}${t("win_letter")} - ${lossesCount}${t("loss_letter")}`)}</span>
        </div>
        <div class="rr-stat-tile">
          <span class="rr-stat-label">${escHtml(t("rr_streak_label"))}</span>
          <span class="rr-stat-val" style="color:${streakColor}">${escHtml(streakVal)}</span>
          <span class="rr-stat-sub">${escHtml(t("rr_peak_window", { rr: peakWindowRr }))}</span>
        </div>
        <div class="rr-stat-tile">
          <span class="rr-stat-label">${escHtml(t("rr_avg_gain_label"))}</span>
          <span class="rr-stat-val" style="color:var(--win-green)">${escHtml(avgGain)}</span>
          <span class="rr-stat-sub">${escHtml(bestGainSub)}</span>
        </div>
        <div class="rr-stat-tile">
          <span class="rr-stat-label">${escHtml(t("rr_avg_loss_label"))}</span>
          <span class="rr-stat-val" style="color:var(--enemy-coral)">${escHtml(avgLoss)}</span>
          <span class="rr-stat-sub">${escHtml(worstLossSub)}</span>
        </div>
      </div>

      <div class="rr-recent-strip-wrap">
        <div class="rr-recent-strip-head">
          <span>${escHtml(t("rr_recent_strip_label"))}</span>
          <span>${escHtml(t("rr_hover_hint"))}</span>
        </div>
        <div class="rr-recent-strip">${recentStripHtml}</div>
      </div>
    `;
  }

  function wireRrChartInteractions(container, points) {
    if (!points || !points.length) return;
    const card = container.querySelector(".rr-trend-card");
    const wrap = card?.querySelector(".rr-chart-wrap");
    const svg = wrap?.querySelector(".sparkline-svg");
    const tooltip = wrap?.querySelector(".rr-tooltip");
    const guide = svg?.querySelector(".rr-hover-guide");
    if (!card || !wrap || !svg || !tooltip) return;

    const geom = computeRrChartGeometry(points);
    const { w, h, coords } = geom;
    const curLang = lang();
    const I18n = window.AsteriaI18n;

    function clearHighlight() {
      guide?.classList.remove("visible");
      tooltip.classList.remove("visible");
      card.querySelectorAll(".rr-dot").forEach((d) => d.setAttribute("r", "3.8"));
      card.querySelectorAll(".rr-dot-halo.visible").forEach((d) => d.classList.remove("visible"));
      card.querySelectorAll(".rr-mini-pill.active").forEach((b) => b.classList.remove("active"));
    }

    function activatePoint(idx) {
      const pt = coords[idx];
      if (!pt) return;

      card.querySelectorAll(".rr-dot").forEach((d) => {
        d.setAttribute("r", Number(d.dataset.rrIdx) === idx ? "5.5" : "3.8");
      });
      card.querySelectorAll(".rr-dot-halo").forEach((d) => {
        d.classList.toggle("visible", Number(d.dataset.rrIdx) === idx);
      });
      card.querySelectorAll(".rr-mini-pill").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.rrIdx) === idx);
      });

      if (guide) {
        guide.setAttribute("x1", pt.x.toFixed(1));
        guide.setAttribute("x2", pt.x.toFixed(1));
        guide.classList.add("visible");
      }

      const mapName = pt.p.map && pt.p.map !== "Desconocido" ? pt.p.map : t("rr_unknown_map");
      const scoreStr = pt.p.score ? String(pt.p.score) : "";
      const delta = Number(pt.p.delta || 0);
      const deltaSign = delta > 0 ? `+${delta}` : `${delta}`;
      const deltaCol = delta >= 0 ? "var(--win-green)" : "var(--enemy-coral)";
      const bonus = Number(pt.p.bonus || 0);
      const bonusHtml = bonus > 0 ? `<span class="sub-muted">${escHtml(t("rr_bonus_label", { n: bonus }))}</span>` : "";
      const rankName = pt.p.tier_name ? I18n.localizeRankName(pt.p.tier_name, curLang) : "";
      const rankIcon = pt.p.tier_icon || "";
      const rrText = `${pt.p.rr ?? 0} RR`;
      const metaParts = [pt.p.agent, pt.p.started_at].filter(Boolean);

      tooltip.innerHTML = `
        <div class="rr-tip-top">
          <span class="rr-tip-map">${escHtml(mapName)}</span>
          ${scoreStr ? `<span class="rr-tip-score">${escHtml(scoreStr)}</span>` : ""}
        </div>
        <div class="rr-tip-total-pill">
          <span class="rr-tip-delta-label">${escHtml(rrText)}</span>
          <span class="rr-tip-delta-val" style="color:${deltaCol}">${escHtml(deltaSign)} RR</span>
        </div>
        <div class="rr-tip-rank">
          <span class="rr-tip-rank-left">
            ${rankIcon ? `<img src="${escHtml(rankIcon)}" alt="" onerror="this.style.display='none'" />` : ""}
            <span>${escHtml(rankName || rrText)}</span>
          </span>
          ${bonusHtml}
        </div>
        ${metaParts.length ? `<div class="rr-tip-meta">${escHtml(metaParts.join(" · "))}</div>` : ""}
      `;
      tooltip.classList.add("visible");

      const svgRect = svg.getBoundingClientRect();
      const wrapRect = wrap.getBoundingClientRect();
      if (!svgRect.width || !svgRect.height) return;

      const pxX = svgRect.left - wrapRect.left + (pt.x / w) * svgRect.width;
      const pxY = svgRect.top - wrapRect.top + (pt.y / h) * svgRect.height;
      const tipW = tooltip.offsetWidth || 190;
      const tipH = tooltip.offsetHeight || 90;
      const wrapW = wrap.clientWidth || svgRect.width;
      const wrapH = wrap.clientHeight || svgRect.height;

      let left = pxX - tipW / 2;
      left = Math.max(4, Math.min(wrapW - tipW - 4, left));

      let top = pxY - tipH - 14;
      if (top < 4) {
        top = Math.min(wrapH - tipH - 4, pxY + 14);
      }
      tooltip.style.transform = `translate(${Math.round(left)}px, ${Math.round(Math.max(4, top))}px)`;
    }

    svg.querySelectorAll(".rr-hit-col").forEach((col) => {
      const idx = Number(col.dataset.rrIdx);
      col.addEventListener("mouseenter", () => activatePoint(idx));
      col.addEventListener("focus", () => activatePoint(idx));
    });

    card.querySelectorAll(".rr-mini-pill").forEach((pill) => {
      const idx = Number(pill.dataset.rrIdx);
      pill.addEventListener("mouseenter", () => activatePoint(idx));
      pill.addEventListener("focus", () => activatePoint(idx));
      pill.addEventListener("click", () => activatePoint(idx));
    });

    wrap.addEventListener("mouseleave", clearHighlight);
    card.querySelector(".rr-recent-strip")?.addEventListener("mouseleave", clearHighlight);
  }

  function kpiLabelIconSvg(kind) {
    const map = {
      winrate: '<path d="M12 3a9 9 0 1 0 9 9"></path><path d="M12 12 19 5"></path>',
      kd: '<circle cx="12" cy="12" r="8"></circle><line x1="12" y1="2" x2="12" y2="6"></line><line x1="12" y1="18" x2="12" y2="22"></line><line x1="2" y1="12" x2="6" y2="12"></line><line x1="18" y1="12" x2="22" y2="12"></line>',
      acs: '<line x1="6" y1="20" x2="6" y2="14"></line><line x1="12" y1="20" x2="12" y2="4"></line><line x1="18" y1="20" x2="18" y2="10"></line>',
      hs: '<circle cx="12" cy="12" r="9"></circle><circle cx="12" cy="12" r="4"></circle><circle cx="12" cy="12" r="1" fill="currentColor"></circle>',
    };
    return `<svg class="kpi-label-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${map[kind] || ""}</svg>`;
  }

  function renderHorseshoeGaugeHtml(rrVal, isTopTier, currRankName, rankIconUrl, idPrefix = "main") {
    const rawRr = Math.max(0, Number(rrVal || 0));
    const pct = isTopTier ? 100 : Math.min(100, rawRr);
    const arcLen = 307.88;
    const dashOffset = (arcLen * (1 - pct / 100)).toFixed(2);
    const glowId = `rrGaugeGlow-${escHtml(idPrefix)}`;
    const captionStrong = isTopTier ? t("rr_gauge_top_strong") : t("rr_gauge_caption_strong");
    const captionHtml = isTopTier
      ? `<strong>${escHtml(captionStrong)}</strong> · ${escHtml(t("top_leaderboard"))}`
      : `${escHtml(t("rr_gauge_caption_prefix"))} <strong>${escHtml(captionStrong)}</strong>`;

    return `
      <div class="rr-gauge-wrap">
        <div class="rr-gauge-visual">
          <svg class="rr-gauge-svg" viewBox="0 0 240 132" aria-hidden="true">
            <defs>
              <radialGradient id="${glowId}" cx="50%" cy="60%" r="55%">
                <stop offset="0%" stop-color="var(--accent-blue)" stop-opacity="0.18" />
                <stop offset="100%" stop-color="var(--accent-blue)" stop-opacity="0" />
              </radialGradient>
            </defs>
            <ellipse cx="120" cy="84" rx="88" ry="52" fill="url(#${glowId})" />
            <path
              d="M 38.9 125.7 A 84 84 0 1 1 201.1 125.7"
              fill="none"
              stroke="var(--surface-l5)"
              stroke-width="4.5"
              stroke-linecap="round"
            />
            <path
              d="M 38.9 125.7 A 84 84 0 1 1 201.1 125.7"
              fill="none"
              stroke="${isTopTier ? "var(--win-green)" : "var(--accent-blue)"}"
              stroke-width="4.5"
              stroke-linecap="round"
              stroke-dasharray="${arcLen}"
              stroke-dashoffset="${dashOffset}"
            />
          </svg>
          <div class="rr-gauge-center">
            <div class="rr-gauge-readout">
              <span class="rr-gauge-num">${escHtml(rawRr)}</span>
              <span class="rr-gauge-unit">RR</span>
            </div>
            <div class="rr-gauge-caption">${captionHtml}</div>
          </div>
        </div>
        <div class="rr-gauge-rank-pill">
          ${rankIconUrl ? `<img src="${escHtml(rankIconUrl)}" alt="" onerror="this.src='${FALLBACK_ICON_DATA}'" />` : ""}
          <span>${escHtml(currRankName)}</span>
        </div>
      </div>
    `;
  }

  function renderMiniRingSvg(pct, centerText) {
    const clamped = Math.min(100, Math.max(0, Number(pct || 0)));
    const circ = 103.67;
    const offset = (circ * (1 - clamped / 100)).toFixed(2);
    return `
      <div class="kpi-ring-badge" aria-hidden="true">
        <svg viewBox="0 0 42 42">
          <circle cx="21" cy="21" r="16.5" fill="none" stroke="var(--surface-l5)" stroke-width="2.6" />
          <circle
            cx="21"
            cy="21"
            r="16.5"
            fill="none"
            stroke="var(--accent-blue)"
            stroke-width="2.6"
            stroke-linecap="round"
            stroke-dasharray="${circ}"
            stroke-dashoffset="${offset}"
            transform="rotate(-90 21 21)"
          />
        </svg>
        <span class="kpi-ring-text">${escHtml(centerText)}</span>
      </div>
    `;
  }

  function renderSegmentedRrMeterHtml(rrVal, isTopTier) {
    const total = 20;
    const pct = isTopTier ? 100 : Math.min(100, Math.max(0, Number(rrVal || 0)));
    const filled = pct > 0 ? Math.max(1, Math.round((pct / 100) * total)) : 0;
    const fillCls = isTopTier ? "is-pos" : "is-accent";
    let cells = "";
    for (let i = 0; i < total; i++) {
      cells += `<span class="seg-meter-cell ${i < filled ? fillCls : ""}"></span>`;
    }
    return `<div class="seg-meter" style="--seg-count:${total};" role="progressbar" aria-valuenow="${Math.round(pct)}" aria-valuemin="0" aria-valuemax="100">${cells}</div>`;
  }

  function renderSegmentedHitMeterHtml(headPct, bodyPct, legPct, total = 24) {
    const count = Math.max(8, Number(total || 24));
    const h = Math.max(0, Number(headPct || 0));
    const b = Math.max(0, Number(bodyPct || 0));
    const l = Math.max(0, Number(legPct || 0));
    const sum = h + b + l;
    let hCount = 0;
    let bCount = 0;
    let lCount = 0;
    if (sum > 0) {
      hCount = h > 0 ? Math.max(1, Math.round((h / sum) * count)) : 0;
      lCount = l > 0 ? Math.max(1, Math.round((l / sum) * count)) : 0;
      bCount = Math.max(0, count - hCount - lCount);
      while (hCount + bCount + lCount > count) {
        if (bCount > 0) bCount--;
        else if (lCount > 1) lCount--;
        else hCount--;
      }
    }
    let cells = "";
    for (let i = 0; i < count; i++) {
      const cls =
        i < hCount
          ? "is-accent"
          : i < hCount + bCount
            ? "is-body"
            : i < hCount + bCount + lCount
              ? "is-leg"
              : "";
      cells += `<span class="seg-meter-cell ${cls}"></span>`;
    }
    return `<div class="seg-meter" style="--seg-count:${count};" aria-hidden="true">${cells}</div>`;
  }

  function renderMatchesBodyMarkup(profile, curLang, emptyMatchesMsg) {
    const I18n = window.AsteriaI18n;
    const matches = profile?.matches || [];
    if (!matches.length) {
      return `<p class="table-empty-cell" style="line-height:1.5;">${escHtml(emptyMatchesMsg)}</p>`;
    }

    if (STATE.matchesViewMode === "grid") {
      const cardsHtml = matches
        .map((m, idx) => {
          const resCls = m.result === "W" ? "is-win" : m.result === "L" ? "is-loss" : "";
          const resTxt = m.result === "W" ? t("win_word") : m.result === "L" ? t("loss_word") : t("draw_word");
          const qLabel = I18n.localizeMode(m.mode_id, curLang, m.queue, Boolean(m.is_custom));
          const subParts = [m.agent?.name, qLabel, m.started_at].filter(Boolean).join(" · ");
          const rrSign =
            m.rr_change !== null && m.rr_change !== undefined
              ? m.rr_change > 0
                ? `+${m.rr_change} RR`
                : `${m.rr_change} RR`
              : qLabel;
          const rrColor =
            m.rr_change !== null && m.rr_change !== undefined
              ? m.rr_change >= 0
                ? "var(--win-green)"
                : "var(--enemy-coral)"
              : "var(--text-secondary)";

          return `
            <article class="match-grid-card match-row-main" data-match-idx="${idx}" tabindex="0" role="button">
              <div class="match-grid-head">
                <div class="match-grid-identity">
                  <div class="agent-avatar-wrap">
                    <img src="${escHtml(mediaImgUrl(m.agent?.icon) || makeMonogramIconData(m.agent?.name))}" data-orig-src="${escHtml(mediaImgUrl(m.agent?.icon))}" data-fallback-label="${escHtml(m.agent?.name || "")}" alt="" onerror="window.__asteriaImgErr(this, false)" />
                  </div>
                  <div style="min-width:0;">
                    <div class="match-grid-title">${escHtml(m.map?.name || "Map")}</div>
                    <div class="match-grid-sub">${escHtml(subParts)}</div>
                  </div>
                </div>
                <span class="match-status-pill ${resCls}">
                  <span class="match-status-dot" aria-hidden="true"></span>
                  <span>${escHtml(resTxt)}</span>
                </span>
              </div>

              <div class="match-grid-well">
                <div class="match-grid-line">
                  <span class="match-grid-line-label">${escHtml(t("match_kda_label"))}</span>
                  <span class="match-grid-line-val">${escHtml(m.kills)} / ${escHtml(m.deaths)} / ${escHtml(m.assists)} (${Number(m.kd).toFixed(2)})</span>
                </div>
                <div class="match-grid-line">
                  <span class="match-grid-line-label">${escHtml(t("match_acs_label"))}</span>
                  <span class="match-grid-line-val">${escHtml(m.acs)} · ${escHtml(m.adr)}</span>
                </div>
                <div class="match-grid-line">
                  <span class="match-grid-line-label">${escHtml(t("match_hs_label"))}</span>
                  <span class="match-grid-line-val">${escHtml(m.hs_pct)}%</span>
                </div>
              </div>

              <div class="match-grid-footer">
                <div class="match-grid-foot-col">
                  <span class="match-grid-foot-label">${escHtml(t("match_score_label"))}</span>
                  <span class="match-grid-foot-val">${escHtml(m.score_ally)} - ${escHtml(m.score_enemy)}</span>
                </div>
                <div class="match-grid-foot-col">
                  <span class="match-grid-foot-label">${escHtml(t("match_rr_label"))}</span>
                  <span class="match-grid-foot-val" style="color:${rrColor}; font-size:${m.rr_change !== null && m.rr_change !== undefined ? "17px" : "13px"};">${escHtml(rrSign)}</span>
                </div>
              </div>
            </article>
          `;
        })
        .join("");

      return `<div class="matches-grid-view">${cardsHtml}</div>`;
    }

    const matchColMap = curLang === "en" ? "Match" : "Partida";
    const matchColRes = curLang === "en" ? "Result" : "Resultado";
    const rowsHtml = matches
      .map((m, idx) => {
        const cls = m.result === "W" ? "win" : m.result === "L" ? "loss" : "";
        const resTxt = m.result === "W" ? t("win_word") : m.result === "L" ? t("loss_word") : t("draw_word");
        const qLabel = I18n.localizeMode(m.mode_id, curLang, m.queue, Boolean(m.is_custom));
        const rrBadge =
          m.rr_change !== null && m.rr_change !== undefined
            ? `<span class="rr-delta ${m.rr_change >= 0 ? "pos" : "neg"}">${m.rr_change > 0 ? `+${m.rr_change}` : m.rr_change} RR</span>`
            : `<span class="sub-muted">${escHtml(qLabel)}</span>`;
        const subMeta = [m.agent?.name, qLabel, m.duration_label, m.started_at].filter(Boolean).join(" · ");

        return `
          <div class="match-row-card ${cls}">
            <div class="match-row-main" data-match-idx="${idx}" tabindex="0" role="button">
              <div class="player-cell">
                <div class="agent-avatar-wrap" style="width:32px; height:32px;">
                  <img src="${escHtml(mediaImgUrl(m.agent?.icon) || makeMonogramIconData(m.agent?.name))}" data-orig-src="${escHtml(mediaImgUrl(m.agent?.icon))}" data-fallback-label="${escHtml(m.agent?.name || "")}" alt="" onerror="window.__asteriaImgErr(this, false)" />
                </div>
                <div style="min-width:0;">
                  <div style="display:flex; align-items:center; gap:6px;">
                    <strong style="font-size:13px; font-weight:500;">${escHtml(m.map?.name || "Map")}</strong>
                    ${m.placement ? `<span class="mvp-chip">${escHtml(m.placement)}</span>` : ""}
                  </div>
                  <div class="sub-muted" style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escHtml(subMeta)}</div>
                </div>
              </div>

              <div>
                <div class="mono-strong" style="color:${m.result === "W" ? "var(--win-green)" : m.result === "L" ? "var(--enemy-coral)" : "inherit"}">${escHtml(resTxt)}</div>
                <div class="sub-muted">${escHtml(m.score_ally)} - ${escHtml(m.score_enemy)}</div>
              </div>

              <div>
                <div class="mono-strong">${escHtml(m.kills)} / ${escHtml(m.deaths)} / ${escHtml(m.assists)}</div>
                <div class="sub-muted tabular-nums">${Number(m.kd).toFixed(2)} K/D</div>
              </div>

              <div>
                <div class="mono-strong">${escHtml(m.acs)} ACS</div>
                <div class="sub-muted tabular-nums">${escHtml(m.adr)} ADR</div>
              </div>

              <div>
                <div class="mono-strong">${escHtml(m.hs_pct)}%</div>
                <div class="sub-muted">HS</div>
              </div>

              <div style="display:flex; justify-content:flex-end;">${rrBadge}</div>
            </div>
          </div>
        `;
      })
      .join("");

    return `
      <div class="matches-table-frame">
        <div class="matches-grid-head">
          <span>${escHtml(matchColMap)}</span>
          <span>${escHtml(matchColRes)}</span>
          <span>K / D / A</span>
          <span>ACS / ADR</span>
          <span>HS%</span>
          <span>RR</span>
        </div>
        <div class="matches-list">${rowsHtml}</div>
      </div>
    `;
  }

  function renderProfileMarkup(profile, idPrefix = "main") {
    const curLang = lang();
    const I18n = window.AsteriaI18n;
    const p = profile.player;
    const r = profile.rank;
    const kpis = profile.kpis;
    const filters = profile.filters || {
      mode: "all",
      mode_label: I18n.localizeMode("all", curLang),
      act: "all",
      act_label: t("all_acts"),
    };
    const acts = profile.acts || [];
    const isBusy = idPrefix === "search" ? STATE.searchFilterBusy : STATE.profileFilterBusy;
    const hits = kpis.hit_distribution || { head: 0, body: 0, leg: 0 };
    const lastDelta = Number(r.last_rr_change || 0);
    const lastDeltaSign = lastDelta > 0 ? `+${lastDelta}` : `${lastDelta}`;
    const lastDeltaLabel = lastDelta !== 0 ? t("last_rr_change", { sign: lastDeltaSign }) : "";

    const modeLabel = I18n.localizeMode(filters.mode, curLang, filters.mode_label);
    const actLabel = I18n.localizeSeasonLabel(filters.act_label || r.selected_act_label, curLang);
    const currRankName = I18n.localizeRankName(r.current_tier?.name, curLang);
    const peakRankName = I18n.localizeRankName(r.peak_tier?.name, curLang);
    const peakSeason = I18n.localizeSeasonLabel(r.peak_season, curLang);

    const modeChipsHtml = FILTER_MODE_IDS.map(
      (modeId) => `
        <button
          class="pill-choice mode-filter-btn ${filters.mode === modeId ? "active" : ""}"
          data-filter-prefix="${escHtml(idPrefix)}"
          data-mode="${escHtml(modeId)}"
          type="button"
        >${escHtml(I18n.localizeMode(modeId, curLang))}</button>
      `
    ).join("");

    const totalAllActsWins = acts.reduce((acc, a) => acc + Number(a.wins || 0), 0);
    const totalAllActsGames = acts.reduce((acc, a) => acc + Number(a.games || 0), 0);
    const totalAllActsLosses = Math.max(0, totalAllActsGames - totalAllActsWins);
    const totalAllActsWr = totalAllActsGames > 0 ? ((totalAllActsWins / totalAllActsGames) * 100).toFixed(1) : "0";
    const winChar = t("win_letter");
    const lossChar = t("loss_letter");
    const actSelectItems = [
      {
        value: "all",
        label: t("all_acts"),
        meta: totalAllActsGames > 0 ? `${totalAllActsWins}${winChar}-${totalAllActsLosses}${lossChar}` : "",
        badge: totalAllActsGames > 0 ? `${totalAllActsWr}%` : "",
        badgeTone: totalAllActsGames > 0 ? (Number(totalAllActsWr) >= 50 ? "win" : "loss") : "",
        dividerAfter: acts.length > 0,
      },
      ...acts.map((a) => ({
        value: String(a.id),
        label: I18n.localizeSeasonLabel(a.label, curLang),
        meta: `${a.wins}${winChar}-${a.losses}${lossChar}`,
        badge: `${a.winrate}%`,
        badgeTone: Number(a.winrate) >= 50 ? "win" : "loss",
      })),
    ];
    const actSelectHtml = renderAsteriaSelectHtml({
      id: `act-select-${idPrefix}`,
      className: "filter-select-act",
      value: filters.act || "all",
      align: "left",
      attrs: `data-filter-prefix="${escHtml(idPrefix)}"`,
      items: actSelectItems,
    });

    const selectedActTier = r.selected_act_tier || r.current_tier;
    const selectedActIcon = selectedActTier?.small_icon || selectedActTier?.large_icon || "";

    const winrateSub =
      filters.mode === "all" || filters.mode === "competitive"
        ? r.act_games > 0
          ? `${r.act_wins}${winChar} - ${r.act_losses}${lossChar}`
          : t("recent_matches_sub")
        : t(Number(kpis.matches_analyzed || 0) === 1 ? "matches_count_one" : "matches_count", { n: kpis.matches_analyzed || 0 });

    const emptyMatchesMsg =
      (kpis.total_matches_unfiltered_by_act || 0) > 0 && filters.act !== "all"
        ? t("empty_matches_act", { mode: modeLabel, act: actLabel })
        : t("empty_matches_mode", { mode: modeLabel });

    const agentsHtml = (profile.top_agents || [])
      .map(
        (a) => `
          <div class="agent-stat-tile">
            <div class="agent-cell-main">
              <img src="${escHtml(mediaImgUrl(a.icon) || makeMonogramIconData(a.name))}" data-orig-src="${escHtml(mediaImgUrl(a.icon))}" data-fallback-label="${escHtml(a.name)}" alt="${escHtml(a.name)}" onerror="window.__asteriaImgErr(this, false)" />
              <div class="agent-cell-copy">
                <span class="agent-cell-name">${escHtml(a.name)}</span>
                <span class="agent-cell-sub">${escHtml(I18n.localizeRole(a.role, curLang))} · ${escHtml(t(Number(a.matches) === 1 ? "matches_count_one" : "matches_count", { n: a.matches }))}</span>
              </div>
            </div>
            <span class="agent-metric-cell ${Number(a.winrate) >= 50 ? "is-pos" : "is-neg"}">${escHtml(a.winrate)}%</span>
            <span class="agent-metric-cell is-primary">${Number(a.kd).toFixed(2)}</span>
            <span class="agent-metric-cell">${escHtml(a.acs)}</span>
            <span class="agent-metric-cell">${escHtml(a.hs_pct)}%</span>
          </div>
        `
      )
      .join("");

    const mapsHtml = (profile.best_maps || [])
      .map(
        (m) => `
          <div class="map-stat-card">
            ${m.splash ? `<img src="${escHtml(m.splash)}" alt="${escHtml(m.name)}" onerror="this.style.display='none'" />` : ""}
            <div class="map-stat-overlay">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                <strong style="font-size:13.5px; font-weight:600; letter-spacing:-0.01em;">${escHtml(m.name)}</strong>
                <span class="asteria-chip map-stat-wr-chip">${escHtml(t("wr_short", { wr: m.winrate }))}</span>
              </div>
              <div class="tabular-nums" style="font-family:var(--font-mono); font-size:11px; color:rgba(244,244,246,0.78);">
                ${escHtml(m.wins)}${winChar}-${escHtml(Math.max(0, m.matches - m.wins))}${lossChar} · ${Number(m.kd).toFixed(2)} K/D
              </div>
            </div>
          </div>
        `
      )
      .join("");

    const wrNum = Number(kpis.winrate || 0);
    const kdNum = Number(kpis.kd || 0);
    const acsNum = Number(kpis.acs || 0);
    const hsNum = Number(kpis.hs_pct || 0);
    const wrToneStyle = (kpis.matches_analyzed || 0) > 0 || r.act_games > 0
      ? (wrNum >= 50 ? "color:var(--win-green)" : "color:var(--enemy-coral)")
      : "";
    const agentColLabel = curLang === "en" ? "Agent" : "Agente";
    const isGridView = STATE.matchesViewMode === "grid";

    return `
      <section class="profile-filter-bar" aria-label="Profile filters">
        <div class="filter-group">
          <span class="filter-label">${escHtml(t("filter_mode"))}</span>
          <div class="mode-segmented-group" role="group" aria-label="${escHtml(t("filter_mode"))}">
            ${modeChipsHtml}
          </div>
        </div>
        <div class="filter-group">
          <span class="filter-label">${escHtml(t("filter_act"))}</span>
          ${actSelectHtml}
          ${isBusy ? `<span class="filter-busy-pill">${escHtml(t("filter_updating"))}</span>` : ""}
        </div>
      </section>

      <section class="bento-tray bento-overview-tray">
        <div class="profile-identity-bar">
          <div class="profile-identity-left">
            <h2 class="profile-name-main">${escHtml(p.name)} <span class="profile-tag-inline">#${escHtml(p.tag)}</span></h2>
            <span class="bento-tray-sub">${escHtml(t("overview_title"))} · ${escHtml(actLabel)}</span>
          </div>
          <div class="profile-identity-right">
            ${lastDeltaLabel ? `<span class="asteria-chip chip-tonal tabular-nums">${escHtml(lastDeltaLabel)}</span>` : ""}
            <span class="asteria-chip chip-tonal">${escHtml(p.region || "LATAM")} · ${escHtml(t("level_label", { lvl: p.level || "—" }))}</span>
          </div>
        </div>

        <div class="bento-analytical-grid">
          <div class="asteria-card analytics-card rr-trend-card">
            <div class="section-header-row">
              <div class="section-sub-stack">
                <h3 class="section-title">${escHtml(t("rr_trend_title"))}</h3>
                <span class="sub-muted">${escHtml(t("rr_trend_sub", { n: (profile.rr_trend || []).length }))}</span>
              </div>
            </div>
            ${renderRrTrendPanel(profile.rr_trend || [], idPrefix)}
          </div>

          <div class="asteria-card rr-gauge-card">
            <div class="section-header-row">
              <div class="section-sub-stack">
                <h3 class="section-title">${escHtml(t("current_rank_label"))}</h3>
                <span class="sub-muted">${escHtml(t("perf_title", { n: kpis.matches_analyzed || 0, mode: modeLabel }))}</span>
              </div>
              <span class="asteria-chip chip-tonal tabular-nums">${escHtml(t("adr_avg_chip", { adr: kpis.adr || 0 }))}</span>
            </div>

            ${renderHorseshoeGaugeHtml(
              r.rr,
              r.current_tier?.tier === 27,
              currRankName,
              mediaImgUrl(r.current_tier?.large_icon || r.current_tier?.small_icon) || FALLBACK_ICON_DATA,
              idPrefix
            )}

            <div class="kpi-bento-grid">
              <div class="kpi-bento-tile">
                <div class="kpi-bento-top">
                  ${renderMiniRingSvg(wrNum, `${Math.round(wrNum)}%`)}
                </div>
                <div class="kpi-bento-bottom">
                  <span class="kpi-bento-label">${escHtml(t("kpi_winrate"))}</span>
                  <div class="kpi-bento-val-row">
                    <span class="kpi-bento-val" style="${wrToneStyle}">${escHtml(kpis.winrate)}<span class="kpi-unit">%</span></span>
                    <span class="kpi-bento-sub">${escHtml(winrateSub)}</span>
                  </div>
                </div>
              </div>

              <div class="kpi-bento-tile">
                <div class="kpi-bento-top">
                  ${renderMiniRingSvg(Math.min(100, (kdNum / 2) * 100), kdNum.toFixed(2))}
                </div>
                <div class="kpi-bento-bottom">
                  <span class="kpi-bento-label">${escHtml(t("kpi_kd"))}</span>
                  <div class="kpi-bento-val-row">
                    <span class="kpi-bento-val">${kdNum.toFixed(2)}</span>
                    <span class="kpi-bento-sub">${escHtml(t("kpi_kd_sub"))}</span>
                  </div>
                </div>
              </div>

              <div class="kpi-bento-tile">
                <div class="kpi-bento-top">
                  ${renderMiniRingSvg(Math.min(100, (acsNum / 350) * 100), String(Math.round(acsNum)))}
                </div>
                <div class="kpi-bento-bottom">
                  <span class="kpi-bento-label">${escHtml(t("kpi_acs"))}</span>
                  <div class="kpi-bento-val-row">
                    <span class="kpi-bento-val">${escHtml(kpis.acs)}</span>
                    <span class="kpi-bento-sub">${escHtml(t("kpi_acs_sub"))}</span>
                  </div>
                </div>
              </div>

              <div class="kpi-bento-tile">
                <div class="kpi-bento-top">
                  ${renderMiniRingSvg(Math.min(100, (hsNum / 50) * 100), `${Math.round(hsNum)}%`)}
                </div>
                <div class="kpi-bento-bottom">
                  <span class="kpi-bento-label">${escHtml(t("kpi_hs"))}</span>
                  <div class="kpi-bento-val-row">
                    <span class="kpi-bento-val">${escHtml(kpis.hs_pct)}<span class="kpi-unit">%</span></span>
                    <span class="kpi-bento-sub">${escHtml(t("kpi_hs_sub"))}</span>
                  </div>
                </div>
              </div>
            </div>

            <div class="peak-act-row">
              <div class="mini-stat-box">
                <img src="${escHtml(mediaImgUrl(r.peak_tier?.small_icon || r.peak_tier?.large_icon) || FALLBACK_ICON_DATA)}" alt="" onerror="this.src='${FALLBACK_ICON_DATA}'" />
                <div style="min-width:0;">
                  <div class="sub-muted">${escHtml(t("peak_rank"))}</div>
                  <div style="font-weight:600; font-size:13px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escHtml(peakRankName)}</div>
                  ${peakSeason ? `<div class="sub-muted">${escHtml(peakSeason)}</div>` : ""}
                </div>
              </div>
              <div class="mini-stat-box">
                ${selectedActIcon ? `<img src="${escHtml(selectedActIcon)}" alt="" onerror="this.style.display='none'" />` : ""}
                <div style="min-width:0;">
                  <div class="sub-muted">${escHtml(t("record_label", { act: actLabel }))}</div>
                  <div class="mono-strong" style="font-size:13.5px;">${escHtml(r.act_wins)}${winChar} - ${escHtml(r.act_losses)}${lossChar}</div>
                  <div class="sub-muted">${escHtml(t("record_sub", { wr: r.act_winrate, games: r.act_games }))}</div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="asteria-card hit-dist-card">
          <div class="hit-dist-head">
            <div class="hit-dist-title-group">
              <span class="hit-dist-title">${escHtml(t("hit_dist_title"))}</span>
              <span class="sub-muted">${escHtml(t("hit_dist_sub"))}</span>
            </div>
            <div class="hit-legend">
              <span><i class="legend-dot" style="background:var(--accent-blue)"></i>${escHtml(t("hit_head"))} ${escHtml(hits.head)}%</span>
              <span><i class="legend-dot" style="background:rgba(var(--text-primary-rgb),0.56)"></i>${escHtml(t("hit_body"))} ${escHtml(hits.body)}%</span>
              <span><i class="legend-dot" style="background:rgba(var(--text-primary-rgb),0.22)"></i>${escHtml(t("hit_leg"))} ${escHtml(hits.leg)}%</span>
            </div>
          </div>
          ${renderSegmentedHitMeterHtml(hits.head, hits.body, hits.leg, 40)}
        </div>
      </section>

      <section class="bento-mid">
        <div class="asteria-card analytics-card">
          <div class="section-header-row">
            <div class="section-sub-stack">
              <h3 class="section-title">${escHtml(t("top_agents_title"))}</h3>
              <span class="sub-muted">${escHtml(t("top_agents_sub"))}</span>
            </div>
          </div>
          <div class="agents-table">
            ${
              agentsHtml
                ? `
                  <div class="agents-grid-head">
                    <span>${escHtml(agentColLabel)}</span>
                    <span>WR</span>
                    <span>K/D</span>
                    <span>ACS</span>
                    <span>HS%</span>
                  </div>
                  <div class="agents-list">${agentsHtml}</div>
                `
                : `<p class="table-empty-cell">${escHtml(t("no_agents"))}</p>`
            }
          </div>
        </div>

        <div class="asteria-card analytics-card">
          <div class="section-header-row">
            <h3 class="section-title">${escHtml(t("best_maps_title"))}</h3>
          </div>
          ${mapsHtml ? `<div class="maps-grid">${mapsHtml}</div>` : `<p class="table-empty-cell">${escHtml(t("no_maps"))}</p>`}
        </div>
      </section>

      <section class="bento-tray matches-tray">
        <div class="bento-tray-head">
          <div>
            <h3 class="bento-tray-title">${escHtml(t("match_history_title"))}</h3>
            <div class="bento-tray-sub">${escHtml(t("match_history_sub"))}</div>
          </div>
          <div class="matches-tray-controls">
            <span class="asteria-chip chip-tonal">${escHtml(t("match_summary_badge", { n: kpis.matches_analyzed || 0, mode: modeLabel, act: actLabel }))}</span>
            <div class="view-toggle-group" role="group" aria-label="${escHtml(t("match_history_title"))}">
              <button class="view-toggle-btn ${isGridView ? "active" : ""}" data-matches-view="grid" type="button" title="${escHtml(t("matches_view_grid"))}" aria-label="${escHtml(t("matches_view_grid"))}" aria-pressed="${isGridView ? "true" : "false"}">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <rect x="3" y="3" width="7.5" height="7.5" rx="1.8"></rect>
                  <rect x="13.5" y="3" width="7.5" height="7.5" rx="1.8"></rect>
                  <rect x="3" y="13.5" width="7.5" height="7.5" rx="1.8"></rect>
                  <rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.8"></rect>
                </svg>
              </button>
              <button class="view-toggle-btn ${!isGridView ? "active" : ""}" data-matches-view="list" type="button" title="${escHtml(t("matches_view_list"))}" aria-label="${escHtml(t("matches_view_list"))}" aria-pressed="${!isGridView ? "true" : "false"}">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <line x1="4" y1="6" x2="20" y2="6"></line>
                  <line x1="4" y1="12" x2="20" y2="12"></line>
                  <line x1="4" y1="18" x2="20" y2="18"></line>
                </svg>
              </button>
            </div>
          </div>
        </div>
        <div class="matches-viewport" data-empty-msg="${escHtml(emptyMatchesMsg)}">
          ${renderMatchesBodyMarkup(profile, curLang, emptyMatchesMsg)}
        </div>
      </section>
    `;
  }

  function wireMatchViewToggle(container, profile) {
    const viewport = container.querySelector(".matches-viewport");
    if (!viewport) return;
    const buttons = container.querySelectorAll(".view-toggle-btn[data-matches-view]");
    if (!buttons.length) return;

    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMode = btn.dataset.matchesView === "grid" ? "grid" : "list";
        if (STATE.matchesViewMode === nextMode) return;
        STATE.matchesViewMode = nextMode;
        try {
          window.localStorage?.setItem("asteria_matches_view", nextMode);
        } catch (_) {}

        buttons.forEach((b) => {
          const active = b.dataset.matchesView === nextMode;
          b.classList.toggle("active", active);
          b.setAttribute("aria-pressed", active ? "true" : "false");
        });

        const emptyMsg = viewport.dataset.emptyMsg || "";
        viewport.classList.add("is-switching");
        setTimeout(() => {
          if (!viewport.isConnected) return;
          viewport.innerHTML = renderMatchesBodyMarkup(profile, lang(), emptyMsg);
          wireMatchOpeners(viewport, profile);
          viewport.classList.remove("is-switching");
        }, 110);
      });
    });
  }

  function wireMatchOpeners(container, profile) {
    const matches = profile?.matches || [];
    const profileRegion = profile?.player?.region || "";
    container.querySelectorAll(".match-row-main").forEach((el) => {
      const openHandler = () => {
        const m = matches[Number(el.dataset.matchIdx)];
        if (m) openMatchModal(m, profileRegion);
      };
      el.addEventListener("click", openHandler);
      el.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openHandler();
        }
      });
    });
  }

  async function reloadProfileFilters() {
    STATE.profileFilterBusy = true;
    if (STATE.view === "stats") renderStatsView();
    try {
      STATE.profileData = await apiGet(
        `/api/profile?mode=${encodeURIComponent(STATE.profileMode)}&act=${encodeURIComponent(STATE.profileAct)}`
      );
    } catch (err) {
      showSnackbar(err.message);
    } finally {
      STATE.profileFilterBusy = false;
      if (STATE.view === "stats") renderStatsView();
    }
  }

  async function reloadSearchFilters() {
    const { name, tag } = splitRiotId(STATE.searchQuery);
    if (!name || !tag) return;
    STATE.searchFilterBusy = true;
    if (STATE.view === "search") renderSearchView();
    try {
      STATE.searchResult = await apiGet(
        `/api/search?name=${encodeURIComponent(name)}&tag=${encodeURIComponent(tag)}&region=${encodeURIComponent(STATE.searchRegion)}&mode=${encodeURIComponent(STATE.searchMode)}&act=${encodeURIComponent(STATE.searchAct)}`
      );
      STATE.searchError = "";
    } catch (err) {
      showSnackbar(err.message);
    } finally {
      STATE.searchFilterBusy = false;
      if (STATE.view === "search") renderSearchView();
    }
  }

  function wireProfileFilterControls(container, idPrefix) {
    container.querySelectorAll(`.mode-filter-btn[data-filter-prefix="${idPrefix}"]`).forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMode = btn.dataset.mode || "all";
        if (idPrefix === "search") {
          if (STATE.searchMode === nextMode) return;
          STATE.searchMode = nextMode;
          reloadSearchFilters();
        } else {
          if (STATE.profileMode === nextMode) return;
          STATE.profileMode = nextMode;
          reloadProfileFilters();
        }
      });
    });

    wireAsteriaSelects(container);
    const actSelect = container.querySelector(`.filter-select-act[data-filter-prefix="${idPrefix}"]`);
    actSelect?.addEventListener("change", (e) => {
      const nextAct = e.target.value || "latest";
      if (idPrefix === "search") {
        STATE.searchAct = nextAct;
        reloadSearchFilters();
      } else {
        STATE.profileAct = nextAct;
        reloadProfileFilters();
      }
    });
  }

  function renderStatsView() {
    const container = document.getElementById("view-container");
    container.classList.remove("is-settings-view");
    if (!STATE.profileData) {
      container.innerHTML = `<div class="loading-shell"><div class="asteria-spinner"></div><p>${escHtml(t("loading_stats"))}</p></div>`;
      return;
    }
    const p = STATE.profileData.player || {};
    const statsMeta = [p.name && p.tag ? `${p.name}#${p.tag}` : "", p.region ? String(p.region).toUpperCase() : ""]
      .filter(Boolean)
      .join(" · ");
    container.innerHTML = `
      <div class="view-inner">
        <div class="view-header-row">
          <div class="view-title-group">
            <h1 class="view-bicolor-title">${escHtml(t("hero_stats_prefix"))} <span class="accent-word">${escHtml(t("hero_stats_accent"))}</span></h1>
            ${statsMeta ? `<span class="view-inline-meta">${escHtml(statsMeta)}</span>` : ""}
          </div>
        </div>
        ${renderProfileMarkup(STATE.profileData, "stats")}
      </div>
    `;
    wireMatchOpeners(container, STATE.profileData);
    wireMatchViewToggle(container, STATE.profileData);
    wireProfileFilterControls(container, "stats");
    wireRrChartInteractions(container, STATE.profileData.rr_trend || []);
  }

  // ==================== RENDER: SEARCH VIEW ====================
  async function runPlayerSearch(rawQuery, keepActFilter = false) {
    const clean = (rawQuery || STATE.searchQuery || "").trim();
    if (!clean.includes("#")) {
      STATE.searchError = t("search_format_err");
      renderSearchView();
      return;
    }
    const { name, tag } = splitRiotId(clean);
    if (!name || !tag) {
      STATE.searchError = t("search_missing_parts_err");
      renderSearchView();
      return;
    }

    const prevId = STATE.searchResult?.player?.riot_id || "";
    if (!keepActFilter && clean.toLowerCase() !== prevId.toLowerCase()) {
      STATE.searchAct = "latest";
    }

    STATE.searchQuery = clean;
    STATE.searchLoading = true;
    STATE.searchError = "";
    renderSearchView();

    try {
      const res = await apiGet(
        `/api/search?name=${encodeURIComponent(name)}&tag=${encodeURIComponent(tag)}&region=${encodeURIComponent(STATE.searchRegion)}&mode=${encodeURIComponent(STATE.searchMode)}&act=${encodeURIComponent(STATE.searchAct)}`
      );
      STATE.searchResult = res;
      const resolvedRegion = String(res?.player?.region || "").toLowerCase();
      if (VALID_SEARCH_REGIONS.has(resolvedRegion)) {
        STATE.searchRegion = resolvedRegion;
      }
      const boot = await apiGet("/api/bootstrap");
      STATE.settings = boot.settings;
    } catch (err) {
      STATE.searchError = err.message;
      STATE.searchResult = null;
    } finally {
      STATE.searchLoading = false;
      renderSearchView();
    }
  }

  function renderSearchView() {
    const container = document.getElementById("view-container");
    container.classList.remove("is-settings-view");
    const hasKey = Boolean(STATE.settings?.henrik_api_key);
    const recents = STATE.settings?.recent_searches || [];
    const regions = ["latam", "na", "br", "eu", "ap", "kr"];

    const recentHtml = recents.length
      ? `
        <div style="display:flex; align-items:center; flex-wrap:wrap; gap:7px;">
          <span class="sub-muted" style="font-weight:600;">${escHtml(t("search_recent"))}</span>
          ${recents
            .map(
              (r) => `
                <button class="pill-choice recent-search-btn" data-riotid="${escHtml(r.riot_id)}" data-region="${escHtml(r.region || "latam")}" type="button">
                  ${r.tier_icon ? `<img src="${escHtml(r.tier_icon)}" alt="" style="width:15px; height:15px;" />` : ""}
                  <span>${escHtml(r.riot_id)}</span>
                </button>
              `
            )
            .join("")}
        </div>
      `
      : "";

    const noticeHtml = !hasKey
      ? `
        <div class="live-info-strip">
          <span>${escHtml(t("search_no_key_notice"))}</span>
          <button class="asteria-pill-btn primary" id="btn-search-go-settings" type="button">${escHtml(t("search_setup_key_btn"))}</button>
        </div>
      `
      : "";

    let bodyHtml = "";
    if (STATE.searchLoading) {
      bodyHtml = `<div class="loading-shell"><div class="asteria-spinner"></div><p>${escHtml(t("loading_search"))}</p></div>`;
    } else if (STATE.searchError) {
      bodyHtml = `
        <div class="asteria-card" style="padding:18px 20px; border-color:rgba(248,113,113,0.4); background:var(--loss-red-soft); color:var(--loss-on-soft);">
          <strong>${escHtml(t("search_error_prefix"))}</strong> ${escHtml(STATE.searchError)}
        </div>
      `;
    } else if (STATE.searchResult) {
      bodyHtml = renderProfileMarkup(STATE.searchResult, "search");
    } else {
      bodyHtml = `
        <div class="asteria-card search-empty-card">
          ${asteriaBrandMarkHtml("is-md")}
          <p class="search-empty-text">${escHtml(t("search_empty_prompt"))}</p>
        </div>
      `;
    }

    container.innerHTML = `
      <div class="view-inner">
        <div class="view-header-row">
          <div class="view-title-group">
            <h1 class="view-bicolor-title">${escHtml(t("hero_search_prefix"))} <span class="accent-word">${escHtml(t("hero_search_accent"))}</span></h1>
          </div>
        </div>

        <section class="asteria-card search-hero-card">
          <div class="search-form-row">
            <input id="search-input" class="asteria-input search-input-main" type="text" placeholder="${escHtml(t("search_placeholder"))}" value="${escHtml(STATE.searchQuery)}" />
            <button id="search-submit-btn" class="asteria-btn asteria-btn-filled" type="button">${escHtml(t("search_btn"))}</button>
          </div>
          <div class="region-pills">
            ${regions
              .map(
                (reg) => `<button class="pill-choice region-btn ${STATE.searchRegion === reg ? "active" : ""}" data-region="${reg}" type="button">${reg.toUpperCase()}</button>`
              )
              .join("")}
          </div>
          ${recentHtml}
        </section>
        ${noticeHtml}
        ${bodyHtml}
      </div>
    `;

    wireMatchOpeners(container, STATE.searchResult);
    wireMatchViewToggle(container, STATE.searchResult);
    wireProfileFilterControls(container, "search");
    wireRrChartInteractions(container, STATE.searchResult?.rr_trend || []);

    const input = document.getElementById("search-input");
    input?.addEventListener("input", (e) => {
      STATE.searchQuery = e.target.value;
    });
    input?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") runPlayerSearch(input.value);
    });
    document.getElementById("search-submit-btn")?.addEventListener("click", () => runPlayerSearch(input?.value));
    document.getElementById("btn-search-go-settings")?.addEventListener("click", () => navigateToSettings("henrik"));

    container.querySelectorAll(".region-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        STATE.searchRegion = btn.dataset.region;
        renderSearchView();
      });
    });

    container.querySelectorAll(".recent-search-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        STATE.searchQuery = btn.dataset.riotid || "";
        STATE.searchRegion = (btn.dataset.region || "latam").toLowerCase();
        runPlayerSearch(STATE.searchQuery);
      });
    });
  }

  // ==================== RENDER: TWO-COLUMN SETTINGS ====================
  function settingsIconSvg(kind) {
    const map = {
      user: '<circle cx="12" cy="8" r="4"></circle><path d="M5 20a7 7 0 0 1 14 0"></path>',
      activity: '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"></polyline>',
      palette: '<circle cx="13.5" cy="6.5" r="0.5" fill="currentColor"></circle><circle cx="17.5" cy="10.5" r="0.5" fill="currentColor"></circle><circle cx="8.5" cy="7.5" r="0.5" fill="currentColor"></circle><circle cx="6.5" cy="12.5" r="0.5" fill="currentColor"></circle><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"></path>',
      overlay: '<rect x="3" y="3" width="7" height="7" rx="1.5"></rect><rect x="14" y="3" width="7" height="7" rx="1.5"></rect><rect x="14" y="14" width="7" height="7" rx="1.5"></rect><rect x="3" y="14" width="7" height="7" rx="1.5"></rect>',
      key: '<circle cx="7.5" cy="15.5" r="5.5"></circle><path d="m21 2-9.6 9.6"></path><path d="m15.5 7.5 3 3L22 7l-3-3"></path>',
      discord: '<path d="M9 12h.01"></path><path d="M15 12h.01"></path><path d="M7.5 7.5c3.5-1 5.5-1 9 0"></path><path d="M7 16.5c3.5 1 6.5 1 10 0"></path><path d="M15.5 17c0 1 1.5 3 2 3 1.5 0 2.833-1.667 3.5-3 .667-1.667.5-5.833-1.5-11.5-1.457-1.015-3-1.34-4.5-1.5l-1 2.5"></path><path d="M8.5 17c0 1-1.356 3-1.832 3-1.429 0-2.698-1.667-3.333-3-.635-1.667-.476-5.833 1.428-11.5C6.151 4.485 7.545 4.16 9 4l1 2.5"></path>',
      database: '<ellipse cx="12" cy="5" rx="9" ry="3"></ellipse><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"></path><path d="M3 12c0 1.66 4 3 9 3s9-1.34 9-3"></path>',
      info: '<circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line>',
      book: '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"></path><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"></path>',
      globe: '<circle cx="12" cy="12" r="10"></circle><line x1="2" y1="12" x2="22" y2="12"></line><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path>',
      eye: '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"></path><circle cx="12" cy="12" r="3"></circle>',
      play: '<polygon points="5 3 19 12 5 21 5 3"></polygon>',
      monitor: '<rect x="2" y="3" width="20" height="14" rx="2"></rect><line x1="8" y1="21" x2="16" y2="21"></line><line x1="12" y1="17" x2="12" y2="21"></line>',
      shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path>',
      sun: '<circle cx="12" cy="12" r="4"></circle><path d="M12 2v2"></path><path d="M12 20v2"></path><path d="m4.93 4.93 1.41 1.41"></path><path d="m17.66 17.66 1.41 1.41"></path><path d="M2 12h2"></path><path d="M20 12h2"></path><path d="m6.34 17.66-1.41 1.41"></path><path d="m19.07 4.93-1.41 1.41"></path>',
      refresh: '<polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path>',
      download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line>',
      background: '<rect x="3" y="4" width="18" height="12" rx="2"></rect><path d="M7 20h10"></path><path d="M12 16v4"></path><circle cx="17" cy="10" r="1.5" fill="currentColor"></circle>',
    };
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${map[kind] || map.info}</svg>`;
  }

  function renderSettingsPaneMarkup() {
    const s = STATE.settings || {};
    const diag = STATE.diagnostics || {};
    const curLang = lang();
    const I18n = window.AsteriaI18n;
    const curScheme = s.color_scheme === "accent" ? "accent" : "monochrome";
    const palettes = window.AsteriaTheme.PRESET_PALETTES;
    const profile = STATE.profileData;
    const pName = profile?.player?.riot_id || s.player_riot_id || "Asteria#VAL";
    const pRank = profile?.rank?.current_tier
      ? `${I18n.localizeRankName(profile.rank.current_tier.name, curLang)} · ${profile.rank.rr ?? 0} RR`
      : t("settings_account_local_profile");
    const pIcon = profile?.rank?.current_tier?.large_icon || profile?.rank?.current_tier?.small_icon || FALLBACK_ICON_DATA;
    const pRegion = (profile?.player?.region || diag.region || s.region || "latam").toUpperCase();
    const pLevel = profile?.player?.level ? t("level_label", { lvl: profile.player.level }) : t("settings_account_local_profile");
    const hasKey = Boolean(s.henrik_api_key);
    const isConnected = Boolean(diag.riot_client_reachable);

    const closeBtnHtml = `
      <button id="btn-settings-close" class="asteria-icon-btn" type="button" title="${escHtml(t("settings_close_tip"))}" aria-label="${escHtml(t("win_close"))}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round">
          <line x1="18" y1="6" x2="6" y2="18"></line>
          <line x1="6" y1="6" x2="18" y2="18"></line>
        </svg>
      </button>
    `;

    // Global live settings search across all tabs
    const rawQuery = STATE.settingsQuery.trim();
    if (rawQuery) {
      const q = rawQuery.toLowerCase();
      const index = [
        { tab: "account", icon: "user", title: t("settings_riot_id"), desc: t("settings_riot_id_desc"), keywords: "riot id name tag account cuenta perfil" },
        { tab: "account", icon: "globe", title: t("settings_default_region"), desc: t("settings_default_region_desc"), keywords: "region latam na eu br ap kr shard" },
        { tab: "account", icon: "monitor", title: t("settings_account_sec_client"), desc: t("diag_riot_api") + " · " + t("diag_lockfile"), keywords: "lockfile riot client status version diagnostics diagnostico" },
        { tab: "tracker", icon: "eye", title: t("settings_reveal_hidden_label"), desc: t("settings_reveal_hidden_desc"), keywords: "hidden incognito streamer nombre oculto reveal" },
        { tab: "tracker", icon: "play", title: t("settings_preview_title"), desc: t("settings_preview_desc"), keywords: "demo preview live simulation escenario scenario" },
        { tab: "appearance", icon: "sun", title: t("settings_theme_label"), desc: t("settings_theme_desc"), keywords: "dark light theme tema oscuro claro" },
        { tab: "appearance", icon: "globe", title: t("settings_lang_label"), desc: t("settings_lang_desc"), keywords: "language idioma english espanol es en" },
        { tab: "appearance", icon: "palette", title: t("settings_palette_label"), desc: t("settings_palette_desc"), keywords: "color palette accent cobalt monochrome personalizado" },
        { tab: "overlay", icon: "overlay", title: t("settings_overlay_row_main"), desc: t("settings_overlay_row_main_desc"), keywords: "overlay in-game hud hotkey opacity position compacto board vanguard allies aliados enemies enemigos team" },
        { tab: "henrik", icon: "key", title: t("settings_henrik_key"), desc: t("settings_henrik_key_desc"), keywords: "henrik api key clave token search" },
        { tab: "discord", icon: "discord", title: t("settings_discord_row_rpc"), desc: t("settings_discord_row_rpc_desc"), keywords: "discord rpc rich presence actividad estado" },
        { tab: "discord", icon: "activity", title: t("settings_discord_row_rank"), desc: t("settings_discord_row_rank_desc"), keywords: "discord rpc rank score rango marcador mapa" },
        { tab: "background", icon: "background", title: t("settings_bg_row_enabled"), desc: t("settings_bg_row_enabled_desc"), keywords: "segundo plano background tray bandeja cerrar minimizar close hide" },
        { tab: "background", icon: "monitor", title: t("settings_bg_row_startup"), desc: t("settings_bg_row_startup_desc"), keywords: "windows startup inicio automatico arrancar boot autostart" },
        { tab: "cache", icon: "refresh", title: t("settings_cache_clear_label"), desc: t("settings_cache_clear_desc"), keywords: "cache storage refresh limpiar actualizar datos" },
        { tab: "about", icon: "download", title: t("settings_updates_title"), desc: t("settings_updates_auto_desc"), keywords: "update auto updater github release version descargar actualizar" },
        { tab: "about", icon: "info", title: t("settings_about_title"), desc: `Asteria Tracker v${STATE.appVersion}`, keywords: "about version acerca webview2" },
        { tab: "help", icon: "book", title: t("settings_henrik_guide_q"), desc: t("settings_help_sub"), keywords: "help guide docs ayuda guia key" },
      ];
      const matches = index.filter((item) =>
        `${item.title} ${item.desc} ${item.keywords}`.toLowerCase().includes(q)
      );

      const rowsHtml = matches.length
        ? matches
            .map(
              (item) => `
                <div class="settings-item-row ${item.soon ? "is-soon" : ""}">
                  <div class="settings-item-left">
                    <span class="settings-icon-box">${settingsIconSvg(item.icon)}</span>
                    <div class="settings-item-copy">
                      <div class="settings-item-title-line">
                        <span class="setting-name">${escHtml(item.title)}</span>
                        ${item.soon ? `<span class="settings-status-pill soon">${escHtml(t("settings_coming_soon"))}</span>` : ""}
                      </div>
                      <span class="setting-desc">${escHtml(item.desc)}</span>
                    </div>
                  </div>
                  <div class="settings-item-right">
                    <button class="asteria-pill-btn" data-jump-settings-tab="${escHtml(item.tab)}" type="button">${escHtml(t("settings_account_open_api"))}</button>
                  </div>
                </div>
              `
            )
            .join("")
        : `<div class="settings-item-row"><span class="setting-desc">${escHtml(t("settings_search_empty", { query: rawQuery }))}</span></div>`;

      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <h2 class="settings-pane-title">${escHtml(t("settings_search_results_title"))}</h2>
              <p class="settings-pane-sub">${escHtml(t("settings_search_results_sub", { query: rawQuery }))}</p>
            </div>
            ${closeBtnHtml}
          </div>
          <div class="settings-group-card">${rowsHtml}</div>
        </div>
      `;
    }

    const tab = STATE.settingsTab || "account";

    if (tab === "account") {
      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <h2 class="settings-pane-title">${escHtml(t("settings_nav_account"))}</h2>
              <p class="settings-pane-sub">${escHtml(t("settings_account_sub"))}</p>
            </div>
            ${closeBtnHtml}
          </div>

          <div class="settings-account-hero">
            <div class="settings-hero-avatar-wrap">
              <img src="${escHtml(pIcon)}" alt="" onerror="this.src='${FALLBACK_ICON_DATA}'" />
              <span class="settings-hero-dot ${isConnected ? "live" : ""}"></span>
            </div>
            <div class="settings-hero-meta">
              <div class="settings-hero-name-row">
                <span class="settings-hero-name">${escHtml(pName)}</span>
                <span class="asteria-chip chip-tonal tabular-nums">${escHtml(pRank)}</span>
              </div>
              <div class="settings-hero-sub">${escHtml(pRegion)} · ${escHtml(pLevel)}</div>
            </div>
          </div>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_account_sec_identity"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row is-column">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("user")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_riot_id"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_riot_id_desc"))}</span>
                  </div>
                </div>
                <div class="settings-inline-form">
                  <input id="inp-riot-id" class="asteria-input" type="text" placeholder="Nombre#TAG" value="${escHtml(s.player_riot_id || "")}" />
                  <button id="btn-save-account-identity" class="asteria-pill-btn primary" type="button">${escHtml(t("settings_save_btn"))}</button>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("globe")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_default_region"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_default_region_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  ${renderRegionSelectHtml(s.region)}
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("key")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_henrik_title"))}</span>
                    <span class="setting-desc">${escHtml(hasKey ? t("settings_account_key_ok") : t("settings_account_key_missing"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <button class="asteria-pill-btn" data-jump-settings-tab="henrik" type="button">${escHtml(t("settings_account_open_api"))}</button>
                </div>
              </div>
            </div>
          </section>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_account_sec_client"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("monitor")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("diag_lockfile"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_riot_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill ${diag.lockfile_found ? "ok" : ""}">${escHtml(diag.lockfile_found ? t("diag_lockfile_yes") : t("diag_lockfile_no"))}</span>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("activity")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("diag_riot_api"))}</span>
                    <span class="setting-desc">${escHtml(t("diag_region_shard"))}: ${escHtml((diag.region || "latam").toUpperCase())} / ${escHtml((diag.shard || "na").toUpperCase())}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill ${diag.riot_client_reachable ? "ok" : ""}">${escHtml(diag.riot_client_reachable ? t("diag_riot_yes") : t("diag_riot_no"))}</span>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("info")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("diag_client_ver"))}</span>
                    <span class="setting-desc tabular-nums" style="font-family:var(--font-mono);">${escHtml(diag.client_version || "—")}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill ok">${escHtml(t("settings_riot_badge"))}</span>
                </div>
              </div>
            </div>
          </section>
        </div>
      `;
    }

    if (tab === "tracker") {
      const revealOn = s.reveal_hidden_names !== false;
      const curScen = s.demo_scenario || "ingame";
      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <h2 class="settings-pane-title">${escHtml(t("settings_tracker_title"))}</h2>
              <p class="settings-pane-sub">${escHtml(t("settings_tracker_sub"))}</p>
            </div>
            ${closeBtnHtml}
          </div>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_tracker_sec_live"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("activity")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_riot_title"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_riot_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill ok">${escHtml(t("settings_riot_badge"))}</span>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("eye")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_reveal_hidden_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_reveal_hidden_desc"))}</span>
                    ${revealOn && !hasKey ? `<span class="setting-hint-warn">${escHtml(t("settings_reveal_hidden_needs_key"))}</span>` : ""}
                  </div>
                </div>
                <div class="settings-item-right">
                  ${revealOn && !hasKey ? `<button class="asteria-pill-btn" data-jump-settings-tab="henrik" type="button">${escHtml(t("settings_account_open_api"))}</button>` : ""}
                  <label class="asteria-switch">
                    <input id="chk-reveal-hidden" type="checkbox" ${revealOn ? "checked" : ""} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>
            </div>
          </section>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_tracker_sec_preview"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("play")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_preview_title"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_preview_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <div class="segmented-bar">
                    <button class="seg-btn ${s.demo_mode === "auto" ? "active" : ""}" data-demo-mode="auto" type="button">${escHtml(t("demo_auto"))}</button>
                    <button class="seg-btn ${s.demo_mode === "demo" ? "active" : ""}" data-demo-mode="demo" type="button">${escHtml(t("demo_always"))}</button>
                    <button class="seg-btn ${s.demo_mode === "live_only" ? "active" : ""}" data-demo-mode="live_only" type="button">${escHtml(t("demo_live_only"))}</button>
                  </div>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("monitor")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_demo_scenario_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_demo_scenario_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <div class="segmented-bar">
                    <button class="seg-btn ${curScen === "ingame" ? "active" : ""}" data-set-scenario="ingame" type="button">${escHtml(t("scen_ingame"))}</button>
                    <button class="seg-btn ${curScen === "deathmatch" ? "active" : ""}" data-set-scenario="deathmatch" type="button">${escHtml(t("scen_deathmatch"))}</button>
                    <button class="seg-btn ${curScen === "pregame" ? "active" : ""}" data-set-scenario="pregame" type="button">${escHtml(t("scen_pregame"))}</button>
                    <button class="seg-btn ${curScen === "menus" ? "active" : ""}" data-set-scenario="menus" type="button">${escHtml(t("scen_menus"))}</button>
                  </div>
                </div>
              </div>
            </div>
          </section>
        </div>
      `;
    }

    if (tab === "appearance") {
      const paletteChipsHtml = palettes
        .map((p) => {
          const isActive = p.isMonochrome
            ? curScheme === "monochrome"
            : curScheme === "accent" && String(s.seed_color).toLowerCase() === p.hex.toLowerCase();
          const dotClass = p.isMonochrome ? "palette-dot mono" : "palette-dot";
          const dotStyle = p.isMonochrome ? "" : `style="background:${p.hex}"`;
          return `
            <button
              class="palette-chip ${isActive ? "active" : ""}"
              data-palette-id="${escHtml(p.id)}"
              data-palette-hex="${escHtml(p.hex)}"
              type="button"
            >
              <span class="${dotClass}" ${dotStyle}></span>
              <span>${escHtml(t(p.labelKey))}</span>
            </button>
          `;
        })
        .join("");

      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <h2 class="settings-pane-title">${escHtml(t("settings_appearance_title"))}</h2>
              <p class="settings-pane-sub">${escHtml(t("settings_appearance_sub"))}</p>
            </div>
            ${closeBtnHtml}
          </div>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_appearance_sec_general"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("sun")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_theme_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_theme_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <div class="segmented-bar">
                    <button class="seg-btn ${s.theme_mode === "dark" ? "active" : ""}" data-set-theme="dark" type="button">${escHtml(t("settings_theme_dark"))}</button>
                    <button class="seg-btn ${s.theme_mode === "light" ? "active" : ""}" data-set-theme="light" type="button">${escHtml(t("settings_theme_light"))}</button>
                  </div>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("globe")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_lang_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_lang_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <div class="segmented-bar">
                    <button class="seg-btn ${curLang === "es" ? "active" : ""}" data-set-lang="es" type="button">Español</button>
                    <button class="seg-btn ${curLang === "en" ? "active" : ""}" data-set-lang="en" type="button">English</button>
                  </div>
                </div>
              </div>
            </div>
          </section>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_appearance_sec_accent"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row is-column">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("palette")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_palette_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_palette_desc"))}</span>
                  </div>
                </div>
                <div class="palette-grid">
                  ${paletteChipsHtml}
                  <label class="palette-chip" title="${escHtml(t("settings_custom_color"))}">
                    <input id="custom-seed-picker" type="color" value="${escHtml(s.seed_color || "#DF4B50")}" style="width:18px; height:18px; border:none; background:none; padding:0; cursor:pointer;" />
                    <span>${escHtml(t("settings_custom_color"))}</span>
                  </label>
                </div>
              </div>
            </div>
          </section>
        </div>
      `;
    }

    if (tab === "overlay") {
      const ovEnabled = Boolean(s.overlay_enabled);
      const ovMode = s.overlay_mode === "board" ? "board" : "compact";
      const ovCompactTeam = s.overlay_compact_team === "ally" || s.overlay_compact_team === "both" ? s.overlay_compact_team : "enemy";
      const ovHotkey = String(s.overlay_hotkey || "alt+x").toLowerCase();
      const ovTeamHotkey = String(s.overlay_team_hotkey || "alt+c").toLowerCase();
      const ovPos = s.overlay_position === "top-left" ? "top-left" : "top-right";
      const ovOpacity = Math.max(50, Math.min(100, Number(s.overlay_opacity ?? 88)));
      const ovAutoShow = s.overlay_auto_show_in_match !== false;
      const ovOnlyFocus = s.overlay_only_when_focused !== false;
      const isPreviewing = Boolean(STATE.overlay?.preview);
      const pill = getOverlayPillModel();
      const showHkWarn = Boolean(ovEnabled && STATE.overlay?.window_attached && STATE.overlay?.hotkey_registered === false);
      const showTeamHkWarn = Boolean(
        ovEnabled &&
        ovMode === "compact" &&
        (isPreviewing || STATE.live?.state === "INGAME") &&
        STATE.overlay?.window_attached &&
        STATE.overlay?.team_hotkey_registered === false
      );
      const sliderPct = ((ovOpacity - 50) / 50) * 100;

      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <div class="settings-pane-title-row">
                <h2 class="settings-pane-title">${escHtml(t("settings_overlay_title"))}</h2>
                <span id="overlay-status-pill" class="discord-rpc-pill ${pill.cls}">
                  ${pill.showDot ? '<span class="rpc-pill-dot" aria-hidden="true"></span>' : ""}
                  <span>${escHtml(pill.text)}</span>
                </span>
              </div>
              <p class="settings-pane-sub">${escHtml(t("settings_overlay_sub"))}</p>
            </div>
            <div class="settings-pane-actions">
              <button id="btn-overlay-preview" class="asteria-pill-btn ${isPreviewing ? "primary" : ""}" type="button">
                ${escHtml(isPreviewing ? t("settings_overlay_preview_stop") : t("settings_overlay_preview_btn"))}
              </button>
              ${closeBtnHtml}
            </div>
          </div>

          <section class="settings-section">
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("overlay")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_overlay_row_main"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_overlay_row_main_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch">
                    <input id="chk-overlay-enabled" type="checkbox" ${ovEnabled ? "checked" : ""} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("monitor")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_overlay_row_mode"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_overlay_row_mode_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <div class="segmented-bar" role="group" aria-label="Overlay mode">
                    <button class="seg-btn ${ovMode === "compact" ? "active" : ""}" data-overlay-mode="compact" type="button">${escHtml(t("settings_overlay_mode_compact"))}</button>
                    <button class="seg-btn ${ovMode === "board" ? "active" : ""}" data-overlay-mode="board" type="button">${escHtml(t("settings_overlay_mode_board"))}</button>
                  </div>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("key")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_overlay_row_hotkey"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_overlay_row_hotkey_desc"))}</span>
                    <span id="overlay-hotkey-feedback" class="setting-hint-warn hidden"></span>
                    <span id="overlay-hotkey-warn" class="setting-hint-warn ${showHkWarn ? "" : "hidden"}">${escHtml(t("settings_overlay_hotkey_warn"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <div class="hotkey-recorder-group">
                    <button
                      id="btn-overlay-hotkey-record"
                      class="hotkey-recorder-btn"
                      type="button"
                      title="${escHtml(t("settings_overlay_hotkey_click"))}"
                    >${renderHotkeyKeycapsHtml(ovHotkey)}</button>
                    <button
                      id="btn-overlay-hotkey-reset"
                      class="hotkey-reset-btn ${ovHotkey === "alt+x" ? "hidden" : ""}"
                      type="button"
                      title="${escHtml(t("settings_overlay_hotkey_reset_tip"))}"
                      aria-label="${escHtml(t("settings_overlay_hotkey_reset_tip"))}"
                    >${settingsIconSvg("refresh")}</button>
                  </div>
                </div>
              </div>

              ${
                ovMode === "compact"
                  ? `
                    <div id="row-overlay-position" class="settings-item-row">
                      <div class="settings-item-left">
                        <span class="settings-icon-box">${settingsIconSvg("globe")}</span>
                        <div class="settings-item-copy">
                          <span class="setting-name">${escHtml(t("settings_overlay_row_position"))}</span>
                          <span class="setting-desc">${escHtml(t("settings_overlay_row_position_desc"))}</span>
                        </div>
                      </div>
                      <div class="settings-item-right">
                        <div class="segmented-bar" role="group" aria-label="Overlay position">
                          <button class="seg-btn ${ovPos === "top-left" ? "active" : ""}" data-overlay-pos="top-left" type="button">${escHtml(t("settings_overlay_pos_tl"))}</button>
                          <button class="seg-btn ${ovPos === "top-right" ? "active" : ""}" data-overlay-pos="top-right" type="button">${escHtml(t("settings_overlay_pos_tr"))}</button>
                        </div>
                      </div>
                    </div>

                    <div id="row-overlay-compact-team" class="settings-item-row">
                      <div class="settings-item-left">
                        <span class="settings-icon-box">${settingsIconSvg("user")}</span>
                        <div class="settings-item-copy">
                          <span class="setting-name">${escHtml(t("settings_overlay_row_compact_team"))}</span>
                          <span class="setting-desc">${escHtml(t("settings_overlay_row_compact_team_desc"))}</span>
                        </div>
                      </div>
                      <div class="settings-item-right">
                        <div class="segmented-bar" role="group" aria-label="${escHtml(t("settings_overlay_row_compact_team"))}">
                          <button class="seg-btn ${ovCompactTeam === "enemy" ? "active" : ""}" data-overlay-compact-team="enemy" type="button">${escHtml(t("settings_overlay_team_enemy"))}</button>
                          <button class="seg-btn ${ovCompactTeam === "ally" ? "active" : ""}" data-overlay-compact-team="ally" type="button">${escHtml(t("settings_overlay_team_ally"))}</button>
                          <button class="seg-btn ${ovCompactTeam === "both" ? "active" : ""}" data-overlay-compact-team="both" type="button">${escHtml(t("settings_overlay_team_both"))}</button>
                        </div>
                      </div>
                    </div>

                    <div id="row-overlay-team-hotkey" class="settings-item-row">
                      <div class="settings-item-left">
                        <span class="settings-icon-box">${settingsIconSvg("key")}</span>
                        <div class="settings-item-copy">
                          <span class="setting-name">${escHtml(t("settings_overlay_row_team_hotkey"))}</span>
                          <span class="setting-desc">${escHtml(t("settings_overlay_row_team_hotkey_desc"))}</span>
                          <span id="overlay-team-hotkey-feedback" class="setting-hint-warn hidden"></span>
                          <span id="overlay-team-hotkey-warn" class="setting-hint-warn ${showTeamHkWarn ? "" : "hidden"}">${escHtml(t("settings_overlay_hotkey_warn"))}</span>
                        </div>
                      </div>
                      <div class="settings-item-right">
                        <div class="hotkey-recorder-group">
                          <button
                            id="btn-overlay-team-hotkey-record"
                            class="hotkey-recorder-btn"
                            type="button"
                            title="${escHtml(t("settings_overlay_hotkey_click"))}"
                          >${renderHotkeyKeycapsHtml(ovTeamHotkey)}</button>
                          <button
                            id="btn-overlay-team-hotkey-reset"
                            class="hotkey-reset-btn ${ovTeamHotkey === "alt+c" ? "hidden" : ""}"
                            type="button"
                            title="${escHtml(t("settings_overlay_team_hotkey_reset_tip"))}"
                            aria-label="${escHtml(t("settings_overlay_team_hotkey_reset_tip"))}"
                          >${settingsIconSvg("refresh")}</button>
                        </div>
                      </div>
                    </div>
                  `
                  : ""
              }

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("eye")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_overlay_row_opacity"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_overlay_row_opacity_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <div class="overlay-slider-wrap">
                    <input
                      id="rng-overlay-opacity"
                      class="asteria-range"
                      type="range"
                      min="50"
                      max="100"
                      step="1"
                      value="${ovOpacity}"
                      style="background: linear-gradient(to right, var(--accent-blue) 0%, var(--accent-blue) ${sliderPct}%, var(--icon-box-bg) ${sliderPct}%, var(--icon-box-bg) 100%);"
                    />
                    <span id="lbl-overlay-opacity" class="overlay-opacity-val tabular-nums">${ovOpacity}%</span>
                  </div>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("monitor")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_overlay_row_size"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_overlay_row_size_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <div class="hotkey-recorder-group">
                    <span id="lbl-overlay-size" class="settings-status-pill tabular-nums" style="font-family:var(--font-mono);">${
                      (() => {
                        const defW = ovMode === "board" ? 784 : 364;
                        const curW = Number(ovMode === "board" ? s.overlay_board_width ?? defW : s.overlay_compact_width ?? defW);
                        return `${Math.round((curW / defW) * 100)}% · ${Math.round(curW)} px`;
                      })()
                    }</span>
                    <button
                      id="btn-overlay-size-reset"
                      class="asteria-pill-btn ${
                        (() => {
                          const defW = ovMode === "board" ? 784 : 364;
                          const curW = Number(ovMode === "board" ? s.overlay_board_width ?? defW : s.overlay_compact_width ?? defW);
                          return Math.abs(curW - defW) < 2 ? "hidden" : "";
                        })()
                      }"
                      type="button"
                    >${escHtml(t("settings_overlay_size_reset"))}</button>
                  </div>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("activity")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_overlay_row_autoshow"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_overlay_row_autoshow_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch">
                    <input id="chk-overlay-autoshow" type="checkbox" ${ovAutoShow ? "checked" : ""} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("shield")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_overlay_row_focus"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_overlay_row_focus_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch">
                    <input id="chk-overlay-only-focused" type="checkbox" ${ovOnlyFocus ? "checked" : ""} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>
            </div>
          </section>

          <div class="settings-info-banner">
            ${settingsIconSvg("info")}
            <span>${escHtml(t("settings_overlay_banner"))}</span>
          </div>
        </div>
      `;
    }

    if (tab === "henrik") {
      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <h2 class="settings-pane-title">${escHtml(t("settings_henrik_title"))}</h2>
              <p class="settings-pane-sub">${escHtml(t("settings_henrik_sub"))}</p>
            </div>
            ${closeBtnHtml}
          </div>

          <section class="settings-section">
            <div class="settings-group-card">
              <div class="settings-item-row is-column">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("key")}</span>
                  <div class="settings-item-copy">
                    <div class="settings-item-title-line">
                      <span class="setting-name">${escHtml(t("settings_henrik_key"))}</span>
                      <span class="settings-status-pill ${hasKey ? "ok" : ""}">${escHtml(hasKey ? t("settings_remote_badge") : t("diag_riot_no"))}</span>
                    </div>
                    <span class="setting-desc">${escHtml(t("settings_henrik_key_desc"))}</span>
                  </div>
                </div>
                <div class="settings-inline-form">
                  <input id="inp-henrik-key" class="asteria-input" type="password" placeholder="HDEV-..." value="${escHtml(s.henrik_api_key || "")}" />
                  <button id="btn-test-henrik" class="asteria-pill-btn" type="button">${escHtml(t("settings_test_btn"))}</button>
                  <button id="btn-save-api" class="asteria-pill-btn primary" type="button">${escHtml(t("settings_save_btn"))}</button>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("globe")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_default_region"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_default_region_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  ${renderRegionSelectHtml(s.region)}
                </div>
              </div>

              <div class="settings-item-row is-column">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("user")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_riot_id"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_riot_id_desc"))}</span>
                  </div>
                </div>
                <div class="settings-inline-form">
                  <input id="inp-riot-id" class="asteria-input" type="text" placeholder="Nombre#TAG" value="${escHtml(s.player_riot_id || "")}" />
                </div>
              </div>
            </div>
          </section>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_henrik_guide_q"))}</div>
            <div class="settings-note-box">
              <ol style="margin:0; padding-left:18px; display:flex; flex-direction:column; gap:6px;">
                <li>${escHtml(t("settings_henrik_s1"))}</li>
                <li>${escHtml(t("settings_henrik_s2"))}</li>
                <li>${escHtml(t("settings_henrik_s3"))}</li>
              </ol>
            </div>
          </section>
        </div>
      `;
    }

    if (tab === "discord") {
      const rpcEnabled = Boolean(s.discord_rpc_enabled);
      const showRankScore = s.discord_rpc_show_rank_score !== false;
      const pill = getDiscordRpcPillModel();
      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <div class="settings-pane-title-row">
                <h2 class="settings-pane-title">${escHtml(t("settings_discord_title"))}</h2>
                <span id="discord-rpc-status-pill" class="discord-rpc-pill ${pill.cls}">
                  ${pill.showDot ? '<span class="rpc-pill-dot" aria-hidden="true"></span>' : ""}
                  <span>${escHtml(pill.text)}</span>
                </span>
              </div>
              <p class="settings-pane-sub">${escHtml(t("settings_discord_sub"))}</p>
            </div>
            ${closeBtnHtml}
          </div>

          <section class="settings-section">
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("discord")}</span>
                  <div class="settings-item-copy">
                    <div class="settings-item-title-line">
                      <span class="setting-name">${escHtml(t("settings_discord_row_rpc"))}</span>
                    </div>
                    <span class="setting-desc">${escHtml(t("settings_discord_row_rpc_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch">
                    <input id="chk-discord-rpc-enabled" type="checkbox" ${rpcEnabled ? "checked" : ""} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>

              <div id="row-discord-rpc-rank" class="settings-item-row ${rpcEnabled ? "" : "is-dependent-disabled"}">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("activity")}</span>
                  <div class="settings-item-copy">
                    <div class="settings-item-title-line">
                      <span class="setting-name">${escHtml(t("settings_discord_row_rank"))}</span>
                    </div>
                    <span class="setting-desc">${escHtml(t("settings_discord_row_rank_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch ${rpcEnabled ? "" : "is-disabled"}">
                    <input id="chk-discord-rpc-rank" type="checkbox" ${showRankScore ? "checked" : ""} ${rpcEnabled ? "" : "disabled"} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>
            </div>
          </section>
        </div>
      `;
    }

    if (tab === "background") {
      const bgEnabled = s.run_in_background !== false;
      const minToTray = Boolean(s.minimize_to_tray);
      const startWithWin = Boolean(s.start_with_windows);
      const startMin = Boolean(s.start_minimized);
      const bgState = STATE.background || {};
      const bgPill = getBackgroundPillModel();
      const canHide = Boolean(bgEnabled && (bgState.can_hide || (bgState.tray_active && window.pywebview?.api?.hide_to_background)));
      const canQuit = Boolean(bgState.can_quit || window.pywebview?.api?.quit_app);
      const startupErr = bgState.startup_error ? `<span class="setting-hint-warn">${escHtml(bgState.startup_error)}</span>` : "";

      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <div class="settings-pane-title-row">
                <h2 class="settings-pane-title">${escHtml(t("settings_bg_title"))}</h2>
                <span id="background-status-pill" class="discord-rpc-pill ${bgPill.cls}">
                  ${bgPill.showDot ? '<span class="rpc-pill-dot" aria-hidden="true"></span>' : ""}
                  <span>${escHtml(bgPill.text)}</span>
                </span>
              </div>
              <p class="settings-pane-sub">${escHtml(t("settings_bg_sub"))}</p>
            </div>
            ${closeBtnHtml}
          </div>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_bg_sec_tray"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("background")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_bg_row_enabled"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_bg_row_enabled_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch">
                    <input id="chk-bg-enabled" type="checkbox" ${bgEnabled ? "checked" : ""} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>

              <div id="row-bg-minimize" class="settings-item-row ${bgEnabled ? "" : "is-dependent-disabled"}">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("monitor")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_bg_row_minimize"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_bg_row_minimize_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch ${bgEnabled ? "" : "is-disabled"}">
                    <input id="chk-bg-minimize-to-tray" type="checkbox" ${minToTray ? "checked" : ""} ${bgEnabled ? "" : "disabled"} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>
            </div>
          </section>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_bg_sec_startup"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("play")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_bg_row_startup"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_bg_row_startup_desc"))}</span>
                    ${startupErr}
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch">
                    <input id="chk-bg-start-windows" type="checkbox" ${startWithWin ? "checked" : ""} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>

              <div id="row-bg-start-min" class="settings-item-row ${bgEnabled ? "" : "is-dependent-disabled"}">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("eye")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_bg_row_start_min"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_bg_row_start_min_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch ${bgEnabled ? "" : "is-disabled"}">
                    <input id="chk-bg-start-minimized" type="checkbox" ${startMin ? "checked" : ""} ${bgEnabled ? "" : "disabled"} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>
            </div>
          </section>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_bg_sec_actions"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("shield")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_bg_row_controls"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_bg_row_controls_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <button id="btn-bg-hide-now" class="asteria-pill-btn primary" type="button" ${canHide ? "" : "disabled"}>${escHtml(t("settings_bg_hide_btn"))}</button>
                  <button id="btn-bg-quit-app" class="asteria-pill-btn danger" type="button" ${canQuit ? "" : "disabled"}>${escHtml(t("settings_bg_quit_btn"))}</button>
                </div>
              </div>
            </div>
          </section>

          <div class="settings-info-banner">
            ${settingsIconSvg("info")}
            <span>${escHtml(t("settings_bg_banner"))}</span>
          </div>
        </div>
      `;
    }

    if (tab === "cache") {
      const recentsCount = (s.recent_searches || []).length;
      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <h2 class="settings-pane-title">${escHtml(t("settings_cache_title"))}</h2>
              <p class="settings-pane-sub">${escHtml(t("settings_cache_sub"))}</p>
            </div>
            ${closeBtnHtml}
          </div>

          <section class="settings-section">
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("refresh")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_cache_clear_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_cache_clear_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <button id="btn-settings-clear-cache" class="asteria-pill-btn primary" type="button">${escHtml(t("settings_cache_clear_btn"))}</button>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("database")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_cache_recent_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_cache_recent_desc", { n: recentsCount }))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill tabular-nums">${escHtml(recentsCount)}</span>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("shield")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_cache_assets_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_cache_assets_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill ok">${escHtml(t("settings_cache_assets_ok"))}</span>
                </div>
              </div>
            </div>
          </section>
        </div>
      `;
    }

    if (tab === "about") {
      const u = STATE.update || {};
      const uStatus = String(u.status || "idle");
      const uVer = u.latest_version || STATE.appVersion || "1.0.0";
      const uPill = getUpdatePillModel();
      const autoCheck = s.auto_check_updates !== false;
      const pct = Math.max(0, Math.min(100, Number(u.progress_pct || 0)));
      const totalBytes = Number(u.total_bytes || u.asset_size || 0);

      let uDesc = t("settings_updates_desc_idle");
      if (uStatus === "up_to_date") uDesc = t("settings_updates_desc_up_to_date", { ver: STATE.appVersion });
      else if (uStatus === "available") uDesc = t("settings_updates_desc_available", { ver: uVer });
      else if (uStatus === "downloading") uDesc = t("settings_updates_desc_downloading");
      else if (uStatus === "ready") {
        uDesc = u.can_self_update
          ? t("settings_updates_desc_ready", { ver: uVer })
          : t("settings_updates_desc_ready_source", { ver: uVer });
      } else if (uStatus === "installing") uDesc = t("settings_updates_desc_installing");

      let actionButtonsHtml = "";
      if (uStatus === "checking") {
        actionButtonsHtml = `<button class="asteria-pill-btn" type="button" disabled>${escHtml(t("settings_updates_checking_btn"))}</button>`;
      } else if (uStatus === "available") {
        actionButtonsHtml = `
          <button id="btn-update-download" class="asteria-pill-btn primary" type="button">${escHtml(t("settings_updates_download_btn", { ver: uVer }))}</button>
          <button id="btn-update-github" class="asteria-pill-btn" type="button">${escHtml(t("settings_updates_github_btn"))}</button>
        `;
      } else if (uStatus === "downloading" || uStatus === "installing") {
        actionButtonsHtml = `<button id="btn-update-github" class="asteria-pill-btn" type="button">${escHtml(t("settings_updates_github_btn"))}</button>`;
      } else if (uStatus === "ready") {
        actionButtonsHtml = `
          <button id="btn-update-install" class="asteria-pill-btn primary" type="button">${escHtml(
            u.can_self_update ? t("settings_updates_install_btn") : t("settings_updates_open_folder_btn")
          )}</button>
          <button id="btn-update-github" class="asteria-pill-btn" type="button">${escHtml(t("settings_updates_github_btn"))}</button>
        `;
      } else {
        actionButtonsHtml = `
          <button id="btn-update-check" class="asteria-pill-btn primary" type="button">${escHtml(t("settings_updates_check_btn"))}</button>
          <button id="btn-update-github" class="asteria-pill-btn" type="button">${escHtml(t("settings_updates_github_btn"))}</button>
        `;
      }

      const progressHtml =
        uStatus === "downloading"
          ? `
            <div class="update-progress-wrap">
              <div class="update-progress-track">
                <div id="update-progress-fill" class="update-progress-fill" style="width:${pct}%;"></div>
              </div>
              <div class="update-progress-meta tabular-nums">
                <span id="update-progress-bytes">${escHtml(
                  totalBytes > 0 ? `${formatMegabytes(u.downloaded_bytes)} / ${formatMegabytes(totalBytes)}` : formatMegabytes(u.downloaded_bytes)
                )}</span>
                <span id="update-progress-pct">${pct}%</span>
              </div>
            </div>
          `
          : "";

      const notesHtml =
        (uStatus === "available" || uStatus === "downloading" || uStatus === "ready") && u.release_notes
          ? `<div class="update-notes-box">${escHtml(u.release_notes)}</div>`
          : "";

      const errHtml =
        uStatus === "error" && u.error
          ? `<span class="update-error-line">${escHtml(u.error)}</span>`
          : "";

      return `
        <div class="settings-pane-inner">
          <div class="settings-pane-head">
            <div>
              <div class="settings-pane-title-row">
                <h2 class="settings-pane-title">${escHtml(t("settings_about_title"))}</h2>
                <span id="update-status-pill" class="discord-rpc-pill ${uPill.cls}">
                  ${uPill.showDot ? '<span class="rpc-pill-dot" aria-hidden="true"></span>' : ""}
                  <span>${escHtml(uPill.text)}</span>
                </span>
              </div>
              <p class="settings-pane-sub">${escHtml(t("settings_about_sub"))}</p>
            </div>
            ${closeBtnHtml}
          </div>

          <div class="settings-about-hero">
            ${asteriaBrandMarkHtml("is-hero")}
            <div class="settings-about-meta">
              <div class="settings-about-title-row">
                <span class="settings-about-name">Asteria Tracker</span>
                <span class="settings-status-pill tabular-nums" style="font-family:var(--font-mono);">v${escHtml(STATE.appVersion)}</span>
              </div>
              <div class="settings-about-sub">Valorant Companion · ${escHtml(t("settings_about_mode_val"))}</div>
            </div>
          </div>

          <section class="settings-section">
            <div class="settings-section-label">${escHtml(t("settings_updates_sec"))}</div>
            <div class="settings-group-card">
              <div class="settings-item-row is-column">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("download")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_updates_title"))}</span>
                    <span class="setting-desc">${escHtml(uDesc)}</span>
                    ${errHtml}
                  </div>
                </div>
                ${progressHtml}
                ${notesHtml}
                <div class="update-actions-row">
                  ${actionButtonsHtml}
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("refresh")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_updates_auto_label"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_updates_auto_desc"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <label class="asteria-switch">
                    <input id="chk-auto-check-updates" type="checkbox" ${autoCheck ? "checked" : ""} />
                    <span class="asteria-switch-track"></span>
                  </label>
                </div>
              </div>
            </div>
          </section>

          <section class="settings-section">
            <div class="settings-group-card">
              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("info")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_about_version"))}</span>
                    <span class="setting-desc">Asteria Tracker</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill tabular-nums" style="font-family:var(--font-mono);">v${escHtml(STATE.appVersion)}</span>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("monitor")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_about_engine"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_about_engine_val"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill">${escHtml(t("settings_theme_badge"))}</span>
                </div>
              </div>

              <div class="settings-item-row">
                <div class="settings-item-left">
                  <span class="settings-icon-box">${settingsIconSvg("shield")}</span>
                  <div class="settings-item-copy">
                    <span class="setting-name">${escHtml(t("settings_about_mode"))}</span>
                    <span class="setting-desc">${escHtml(t("settings_about_mode_val"))}</span>
                  </div>
                </div>
                <div class="settings-item-right">
                  <span class="settings-status-pill ok">${escHtml(t("settings_riot_badge"))}</span>
                </div>
              </div>
            </div>
          </section>
        </div>
      `;
    }

    // Help & Guide tab
    return `
      <div class="settings-pane-inner">
        <div class="settings-pane-head">
          <div>
            <h2 class="settings-pane-title">${escHtml(t("settings_help_title"))}</h2>
            <p class="settings-pane-sub">${escHtml(t("settings_help_sub"))}</p>
          </div>
          ${closeBtnHtml}
        </div>

        <section class="settings-section">
          <div class="settings-section-label">${escHtml(t("settings_henrik_guide_q"))}</div>
          <div class="settings-note-box">
            <ol style="margin:0; padding-left:18px; display:flex; flex-direction:column; gap:6px;">
              <li>${escHtml(t("settings_henrik_s1"))}</li>
              <li>${escHtml(t("settings_henrik_s2"))}</li>
              <li>${escHtml(t("settings_henrik_s3"))}</li>
            </ol>
            <div style="margin-top:12px;">
              <button class="asteria-pill-btn primary" data-jump-settings-tab="henrik" type="button">${escHtml(t("settings_account_open_api"))}</button>
            </div>
          </div>
        </section>

        <section class="settings-section">
          <div class="settings-section-label">${escHtml(t("settings_account_sec_client"))}</div>
          <div class="settings-group-card">
            <div class="settings-item-row">
              <div class="settings-item-left">
                <span class="settings-icon-box">${settingsIconSvg("monitor")}</span>
                <div class="settings-item-copy">
                  <span class="setting-name">${escHtml(t("diag_lockfile"))}</span>
                  <span class="setting-desc">${escHtml(t("diag_riot_api"))}: ${escHtml(diag.riot_client_reachable ? t("diag_riot_yes") : t("diag_riot_no"))}</span>
                </div>
              </div>
              <div class="settings-item-right">
                <span class="settings-status-pill ${diag.lockfile_found ? "ok" : ""}">${escHtml(diag.lockfile_found ? t("diag_lockfile_yes") : t("diag_lockfile_no"))}</span>
              </div>
            </div>
          </div>
        </section>
      </div>
    `;
  }

  function wireSettingsPaneEvents(pane) {
    if (!pane) return;

    pane.querySelector("#btn-settings-close")?.addEventListener("click", () => {
      navigateTo(STATE.lastNonSettingsView || "live");
    });

    pane.querySelectorAll("[data-jump-settings-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        STATE.settingsTab = btn.dataset.jumpSettingsTab || "account";
        STATE.settingsQuery = "";
        renderSettingsView();
      });
    });

    pane.querySelectorAll("[data-set-theme]").forEach((b) => {
      b.addEventListener("click", async () => {
        const next = b.dataset.setTheme;
        await saveSettingsPatch({ theme_mode: next }, next === "light" ? t("toast_theme_light") : t("toast_theme_dark"));
        renderSettingsView();
      });
    });

    pane.querySelectorAll("[data-set-lang]").forEach((b) => {
      b.addEventListener("click", async () => {
        const nextLang = b.dataset.setLang === "en" ? "en" : "es";
        await saveSettingsPatch({ language: nextLang }, window.AsteriaI18n.t("toast_lang_changed", nextLang));
        renderSettingsView();
      });
    });

    pane.querySelectorAll("[data-palette-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.paletteId;
        const phex = btn.dataset.paletteHex;
        if (pid === "monochrome") {
          await saveSettingsPatch({ color_scheme: "monochrome" }, t("toast_palette_mono"));
        } else {
          await saveSettingsPatch({ color_scheme: "accent", seed_color: phex }, t("toast_palette_accent"));
        }
        renderSettingsView();
      });
    });

    pane.querySelector("#custom-seed-picker")?.addEventListener("change", async (e) => {
      await saveSettingsPatch({ color_scheme: "accent", seed_color: e.target.value }, t("toast_palette_accent"));
      renderSettingsView();
    });

    pane.querySelectorAll("[data-demo-mode]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await saveSettingsPatch({ demo_mode: btn.dataset.demoMode }, t("toast_preview_saved"));
        await refreshAllData(false);
        renderSettingsView();
      });
    });

    pane.querySelectorAll("[data-set-scenario]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await saveSettingsPatch({ demo_scenario: btn.dataset.setScenario }, t("toast_preview_saved"));
        await refreshAllData(false);
        renderSettingsView();
      });
    });

    pane.querySelector("#chk-reveal-hidden")?.addEventListener("change", async (e) => {
      const nextVal = Boolean(e.target.checked);
      await saveSettingsPatch(
        { reveal_hidden_names: nextVal },
        nextVal ? t("toast_reveal_hidden_on") : t("toast_reveal_hidden_off")
      );
      await refreshAllData(false);
      renderSettingsView();
    });

    const rpcMainChk = pane.querySelector("#chk-discord-rpc-enabled");
    const rpcRankChk = pane.querySelector("#chk-discord-rpc-rank");
    const rpcRankRow = pane.querySelector("#row-discord-rpc-rank");

    rpcMainChk?.addEventListener("change", async (e) => {
      const nextEnabled = Boolean(e.target.checked);
      const currentShowRank = rpcRankChk ? Boolean(rpcRankChk.checked) : (STATE.settings?.discord_rpc_show_rank_score !== false);
      if (rpcRankRow) rpcRankRow.classList.toggle("is-dependent-disabled", !nextEnabled);
      if (rpcRankChk) {
        rpcRankChk.disabled = !nextEnabled;
        rpcRankChk.closest(".asteria-switch")?.classList.toggle("is-disabled", !nextEnabled);
      }
      await syncDiscordRpcSettings(
        nextEnabled,
        currentShowRank,
        nextEnabled ? t("toast_discord_rpc_on") : t("toast_discord_rpc_off")
      );
    });

    rpcRankChk?.addEventListener("change", async (e) => {
      const nextShowRank = Boolean(e.target.checked);
      const currentEnabled = rpcMainChk ? Boolean(rpcMainChk.checked) : Boolean(STATE.settings?.discord_rpc_enabled);
      await syncDiscordRpcSettings(
        currentEnabled,
        nextShowRank,
        nextShowRank ? t("toast_discord_rank_on") : t("toast_discord_rank_off")
      );
    });

    if (STATE.settingsTab === "discord" && !STATE.settingsQuery.trim()) {
      pollDiscordRpcStatus();
    }

    // Overlay Settings handlers
    pane.querySelector("#btn-overlay-preview")?.addEventListener("click", async () => {
      await toggleOverlayPreview();
    });

    pane.querySelector("#chk-overlay-enabled")?.addEventListener("change", async (e) => {
      const nextVal = Boolean(e.target.checked);
      await syncOverlaySettings(
        { overlay_enabled: nextVal },
        nextVal ? t("toast_overlay_on") : t("toast_overlay_off")
      );
    });

    pane.querySelectorAll("[data-overlay-mode]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextMode = btn.dataset.overlayMode === "board" ? "board" : "compact";
        await syncOverlaySettings({ overlay_mode: nextMode }, t("toast_overlay_saved"));
        renderSettingsView();
      });
    });

    const wireHotkeyControl = ({
      recBtn,
      resetBtn,
      feedbackEl,
      targetId,
      defaultCombo,
      defaultLabel,
      settingKey,
      getOtherCombo,
    }) => {
      const setFeedback = (msg) => {
        if (!feedbackEl) return;
        if (msg) {
          feedbackEl.textContent = msg;
          feedbackEl.classList.remove("hidden");
        } else {
          feedbackEl.textContent = "";
          feedbackEl.classList.add("hidden");
        }
      };

      const startRecording = () => {
        if (!recBtn) return;
        if (STATE.hotkeyRecording && STATE.hotkeyRecordingTarget === targetId) {
          stopHotkeyRecording(true);
          setFeedback("");
          return;
        }
        if (STATE.hotkeyRecording) {
          stopHotkeyRecording(false);
        }
        STATE.hotkeyRecording = true;
        STATE.hotkeyRecordingTarget = targetId;
        setFeedback("");
        recBtn.classList.add("is-recording");
        const paintListening = (mods) => {
          if (!mods || !mods.length) {
            recBtn.innerHTML = `<span class="hotkey-rec-dot" aria-hidden="true"></span><span>${escHtml(t("settings_overlay_hotkey_listening"))}</span>`;
          } else {
            const caps = mods.map((m) => `<kbd class="hotkey-keycap">${escHtml(formatHotkeyTokenLabel(m))}</kbd>`).join('<span class="hotkey-plus">+</span>');
            recBtn.innerHTML = `<span class="hotkey-rec-dot" aria-hidden="true"></span>${caps}<span class="hotkey-plus">+</span><span>...</span>`;
          }
        };
        paintListening([]);
        notifyBackendHotkeyRecording(true);

        const getHeldMods = (ev) => {
          const list = [];
          if (ev.ctrlKey) list.push("ctrl");
          if (ev.altKey) list.push("alt");
          if (ev.shiftKey) list.push("shift");
          return list;
        };

        const isModCode = (c) =>
          c === "ControlLeft" || c === "ControlRight" ||
          c === "AltLeft" || c === "AltRight" ||
          c === "ShiftLeft" || c === "ShiftRight" ||
          c === "MetaLeft" || c === "MetaRight";

        const onKeyDown = async (ev) => {
          if (!STATE.hotkeyRecording || STATE.hotkeyRecordingTarget !== targetId) return;
          ev.preventDefault();
          ev.stopPropagation();
          if (ev.repeat) return;

          if (ev.code === "Escape") {
            stopHotkeyRecording(true);
            setFeedback("");
            return;
          }
          if (ev.metaKey || ev.code === "MetaLeft" || ev.code === "MetaRight") {
            setFeedback(t("settings_overlay_hotkey_blocked"));
            return;
          }

          const mods = getHeldMods(ev);
          if (isModCode(ev.code)) {
            paintListening(mods);
            return;
          }

          const keyTok = codeToHotkeyToken(ev.code);
          if (!keyTok) {
            setFeedback(t("settings_overlay_hotkey_unsupported"));
            return;
          }
          if (!mods.length && !HOTKEY_STANDALONE_TOKENS.has(keyTok)) {
            setFeedback(t("settings_overlay_hotkey_need_mod"));
            return;
          }

          const combo = [...mods, keyTok].join("+");
          if (HOTKEY_BLOCKED_COMBOS.has(combo)) {
            setFeedback(t("settings_overlay_hotkey_blocked"));
            return;
          }
          if (combo === String(getOtherCombo() || "").toLowerCase()) {
            setFeedback(t("settings_overlay_hotkey_duplicate"));
            return;
          }

          setFeedback("");
          stopHotkeyRecording(false);
          const label = formatOverlayHotkeyLabel(combo);
          await syncOverlaySettings({ [settingKey]: combo }, t("toast_overlay_hotkey_saved", { hotkey: label }));
        };

        const onKeyUp = (ev) => {
          if (!STATE.hotkeyRecording || STATE.hotkeyRecordingTarget !== targetId) return;
          paintListening(getHeldMods(ev));
        };

        const onPointerDown = (ev) => {
          if (!STATE.hotkeyRecording || STATE.hotkeyRecordingTarget !== targetId) return;
          if (recBtn.contains(ev.target)) return;
          stopHotkeyRecording(true);
          setFeedback("");
        };

        const onWindowBlur = () => {
          if (!STATE.hotkeyRecording || STATE.hotkeyRecordingTarget !== targetId) return;
          stopHotkeyRecording(true);
          setFeedback("");
        };

        window.addEventListener("keydown", onKeyDown, true);
        window.addEventListener("keyup", onKeyUp, true);
        window.addEventListener("mousedown", onPointerDown, true);
        window.addEventListener("blur", onWindowBlur);

        STATE.hotkeyRecorderCleanup = () => {
          window.removeEventListener("keydown", onKeyDown, true);
          window.removeEventListener("keyup", onKeyUp, true);
          window.removeEventListener("mousedown", onPointerDown, true);
          window.removeEventListener("blur", onWindowBlur);
        };
      };

      recBtn?.addEventListener("click", startRecording);
      resetBtn?.addEventListener("click", async () => {
        stopHotkeyRecording(false);
        if (defaultCombo === String(getOtherCombo() || "").toLowerCase()) {
          setFeedback(t("settings_overlay_hotkey_duplicate"));
          return;
        }
        setFeedback("");
        await syncOverlaySettings({ [settingKey]: defaultCombo }, t("toast_overlay_hotkey_saved", { hotkey: defaultLabel }));
      });
    };

    wireHotkeyControl({
      recBtn: pane.querySelector("#btn-overlay-hotkey-record"),
      resetBtn: pane.querySelector("#btn-overlay-hotkey-reset"),
      feedbackEl: pane.querySelector("#overlay-hotkey-feedback"),
      targetId: "main",
      defaultCombo: "alt+x",
      defaultLabel: "Alt + X",
      settingKey: "overlay_hotkey",
      getOtherCombo: () => STATE.settings?.overlay_team_hotkey || STATE.overlay?.team_hotkey || "alt+c",
    });

    wireHotkeyControl({
      recBtn: pane.querySelector("#btn-overlay-team-hotkey-record"),
      resetBtn: pane.querySelector("#btn-overlay-team-hotkey-reset"),
      feedbackEl: pane.querySelector("#overlay-team-hotkey-feedback"),
      targetId: "team",
      defaultCombo: "alt+c",
      defaultLabel: "Alt + C",
      settingKey: "overlay_team_hotkey",
      getOtherCombo: () => STATE.settings?.overlay_hotkey || STATE.overlay?.hotkey || "alt+x",
    });

    pane.querySelectorAll("[data-overlay-pos]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextPos = btn.dataset.overlayPos === "top-left" ? "top-left" : "top-right";
        await syncOverlaySettings({ overlay_position: nextPos }, t("toast_overlay_saved"));
        renderSettingsView();
      });
    });

    pane.querySelectorAll("[data-overlay-compact-team]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const raw = btn.dataset.overlayCompactTeam;
        const nextTeam = raw === "ally" || raw === "both" ? raw : "enemy";
        await syncOverlaySettings({ overlay_compact_team: nextTeam }, t("toast_overlay_saved"));
        renderSettingsView();
      });
    });

    const ovRange = pane.querySelector("#rng-overlay-opacity");
    const ovRangeLbl = pane.querySelector("#lbl-overlay-opacity");
    if (ovRange) {
      const paintSlider = (val) => {
        const pct = ((Number(val) - 50) / 50) * 100;
        ovRange.style.background = `linear-gradient(to right, var(--accent-blue) 0%, var(--accent-blue) ${pct}%, var(--icon-box-bg) ${pct}%, var(--icon-box-bg) 100%)`;
        if (ovRangeLbl) ovRangeLbl.textContent = `${val}%`;
      };
      ovRange.addEventListener("input", (e) => {
        const val = Math.max(50, Math.min(100, Number(e.target.value || 88)));
        paintSlider(val);
        clearTimeout(STATE.overlayOpacityTimer);
        STATE.overlayOpacityTimer = setTimeout(() => {
          syncOverlaySettings({ overlay_opacity: val }, "");
        }, 60);
      });
      ovRange.addEventListener("change", async (e) => {
        clearTimeout(STATE.overlayOpacityTimer);
        const val = Math.max(50, Math.min(100, Number(e.target.value || 88)));
        paintSlider(val);
        await syncOverlaySettings({ overlay_opacity: val }, "");
      });
    }

    pane.querySelector("#btn-overlay-size-reset")?.addEventListener("click", async () => {
      const ovMode = STATE.settings?.overlay_mode === "board" ? "board" : "compact";
      const patch = ovMode === "board" ? { overlay_board_width: 784 } : { overlay_compact_width: 364 };
      await syncOverlaySettings(patch, t("toast_overlay_size_reset"));
      renderSettingsView();
    });

    pane.querySelector("#chk-overlay-autoshow")?.addEventListener("change", async (e) => {
      await syncOverlaySettings({ overlay_auto_show_in_match: Boolean(e.target.checked) }, t("toast_overlay_saved"));
    });

    pane.querySelector("#chk-overlay-only-focused")?.addEventListener("change", async (e) => {
      await syncOverlaySettings({ overlay_only_when_focused: Boolean(e.target.checked) }, t("toast_overlay_saved"));
    });

    if (STATE.settingsTab === "overlay" && !STATE.settingsQuery.trim()) {
      pollOverlayStatus();
    }

    wireAsteriaSelects(pane);
    pane.querySelector("#sel-region")?.addEventListener("change", async (e) => {
      await saveSettingsPatch({ region: e.target.value || "auto" }, t("toast_settings_saved"));
      await refreshAllData(false);
      renderSettingsView();
    });

    pane.querySelector("#btn-save-account-identity")?.addEventListener("click", async () => {
      const riotId = pane.querySelector("#inp-riot-id")?.value || "";
      const region = pane.querySelector("#sel-region")?.value || STATE.settings?.region || "auto";
      await saveSettingsPatch({ player_riot_id: riotId, region }, t("toast_settings_saved"));
      await refreshAllData(false);
      renderSettingsView();
    });

    pane.querySelector("#inp-riot-id")?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        (pane.querySelector("#btn-save-account-identity") || pane.querySelector("#btn-save-api"))?.click();
      }
    });

    pane.querySelector("#inp-henrik-key")?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        pane.querySelector("#btn-save-api")?.click();
      }
    });

    pane.querySelector("#btn-save-api")?.addEventListener("click", async () => {
      const region = pane.querySelector("#sel-region")?.value || STATE.settings?.region || "auto";
      const riotId = pane.querySelector("#inp-riot-id")?.value ?? STATE.settings?.player_riot_id ?? "";
      const key = pane.querySelector("#inp-henrik-key")?.value || "";
      await saveSettingsPatch({ region, player_riot_id: riotId, henrik_api_key: key }, t("toast_settings_saved"));
      await refreshAllData(false);
      renderSettingsView();
    });

    pane.querySelector("#btn-test-henrik")?.addEventListener("click", async () => {
      const key = pane.querySelector("#inp-henrik-key")?.value || "";
      try {
        const res = await apiPost("/api/test-henrik", { api_key: key });
        showSnackbar(res.message);
      } catch (err) {
        showSnackbar(err.message);
      }
    });

    pane.querySelector("#btn-settings-clear-cache")?.addEventListener("click", async () => {
      await refreshAllData(true);
    });

    // Background & Startup handlers (Settings -> Background)
    pane.querySelector("#chk-bg-enabled")?.addEventListener("change", async (e) => {
      const nextVal = Boolean(e.target.checked);
      await syncBackgroundSettings(
        { run_in_background: nextVal },
        nextVal ? t("toast_bg_on") : t("toast_bg_off")
      );
      renderSettingsView();
    });

    pane.querySelector("#chk-bg-minimize-to-tray")?.addEventListener("change", async (e) => {
      const nextVal = Boolean(e.target.checked);
      await syncBackgroundSettings(
        { minimize_to_tray: nextVal },
        nextVal ? t("toast_bg_min_on") : t("toast_bg_min_off")
      );
    });

    pane.querySelector("#chk-bg-start-windows")?.addEventListener("change", async (e) => {
      const nextVal = Boolean(e.target.checked);
      await syncBackgroundSettings(
        { start_with_windows: nextVal },
        nextVal ? t("toast_bg_startup_on") : t("toast_bg_startup_off")
      );
      renderSettingsView();
    });

    pane.querySelector("#chk-bg-start-minimized")?.addEventListener("change", async (e) => {
      const nextVal = Boolean(e.target.checked);
      await syncBackgroundSettings(
        { start_minimized: nextVal },
        nextVal ? t("toast_bg_start_min_on") : t("toast_bg_start_min_off")
      );
    });

    pane.querySelector("#btn-bg-hide-now")?.addEventListener("click", triggerHideToBackground);
    pane.querySelector("#btn-bg-quit-app")?.addEventListener("click", triggerQuitApp);

    if (STATE.settingsTab === "background" && !STATE.settingsQuery.trim()) {
      pollBackgroundStatus();
    }

    // GitHub Auto-Updater handlers (Settings -> About)
    pane.querySelector("#btn-update-check")?.addEventListener("click", triggerUpdateCheck);
    pane.querySelector("#btn-update-download")?.addEventListener("click", triggerUpdateDownload);
    pane.querySelector("#btn-update-install")?.addEventListener("click", triggerUpdateInstall);
    pane.querySelector("#btn-update-github")?.addEventListener("click", openUpdateReleasePage);
    pane.querySelector("#chk-auto-check-updates")?.addEventListener("change", async (e) => {
      const nextVal = Boolean(e.target.checked);
      await saveSettingsPatch(
        { auto_check_updates: nextVal },
        nextVal ? t("toast_update_auto_on") : t("toast_update_auto_off")
      );
    });
    if (STATE.settingsTab === "about" && !STATE.settingsQuery.trim()) {
      pollUpdateStatus();
      ensureUpdatePolling();
    }
  }

  function renderSettingsView() {
    if (STATE.hotkeyRecording) stopHotkeyRecording(true);
    closeActiveAsteriaSelect(false);
    const container = document.getElementById("view-container");
    container.classList.add("is-settings-view");

    const groups = [
      {
        label: t("settings_grp_account"),
        items: [{ id: "account", label: t("settings_nav_account"), icon: "user" }],
      },
      {
        label: t("settings_grp_tracker"),
        items: [{ id: "tracker", label: t("settings_nav_tracker"), icon: "activity" }],
      },
      {
        label: t("settings_grp_interface"),
        items: [
          { id: "appearance", label: t("settings_nav_appearance"), icon: "palette" },
          { id: "overlay", label: t("settings_nav_overlay"), icon: "overlay" },
        ],
      },
      {
        label: t("settings_grp_integrations"),
        items: [
          { id: "henrik", label: t("settings_nav_henrik"), icon: "key" },
          { id: "discord", label: t("settings_nav_discord"), icon: "discord" },
        ],
      },
      {
        label: t("settings_grp_app"),
        items: [
          { id: "background", label: t("settings_nav_background"), icon: "background" },
          { id: "cache", label: t("settings_nav_cache"), icon: "database" },
          { id: "about", label: t("settings_nav_about"), icon: "info" },
        ],
      },
      {
        label: t("settings_grp_help"),
        items: [{ id: "help", label: t("settings_nav_help"), icon: "book" }],
      },
    ];

    const navHtml = groups
      .map(
        (grp) => `
          <div class="settings-nav-group">
            <div class="settings-nav-group-label">${escHtml(grp.label)}</div>
            ${grp.items
              .map(
                (it) => `
                  <button class="settings-nav-btn ${!STATE.settingsQuery.trim() && STATE.settingsTab === it.id ? "active" : ""}" data-settings-tab="${escHtml(it.id)}" type="button">
                    ${settingsIconSvg(it.icon)}
                    <span>${escHtml(it.label)}</span>
                    ${it.soon ? `<span class="settings-nav-soon-dot" title="${escHtml(t("settings_coming_soon"))}"></span>` : ""}
                  </button>
                `
              )
              .join("")}
          </div>
        `
      )
      .join("");

    container.innerHTML = `
      <div class="settings-shell">
        <aside class="settings-sidebar" aria-label="Settings navigation">
          <div class="settings-search-wrap">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="11" cy="11" r="8"></circle>
              <line x1="21" y1="21" x2="16.65" y2="16.65"></line>
            </svg>
            <input id="settings-search-input" class="settings-search-input" type="text" placeholder="${escHtml(t("settings_search_placeholder"))}" value="${escHtml(STATE.settingsQuery)}" />
          </div>

          <div class="settings-nav-scroll">
            ${navHtml}
          </div>
        </aside>

        <section class="settings-pane" id="settings-pane-content">
          ${renderSettingsPaneMarkup()}
        </section>
      </div>
    `;

    const pane = document.getElementById("settings-pane-content");
    wireSettingsPaneEvents(pane);

    container.querySelectorAll("[data-settings-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeActiveAsteriaSelect(false);
        STATE.settingsTab = btn.dataset.settingsTab || "account";
        STATE.settingsQuery = "";
        const searchInp = document.getElementById("settings-search-input");
        if (searchInp) searchInp.value = "";
        container.querySelectorAll("[data-settings-tab]").forEach((b) => {
          b.classList.toggle("active", b.dataset.settingsTab === STATE.settingsTab);
        });
        if (pane) {
          pane.innerHTML = renderSettingsPaneMarkup();
          pane.scrollTop = 0;
          wireSettingsPaneEvents(pane);
        }
      });
    });

    document.getElementById("settings-search-input")?.addEventListener("input", (e) => {
      STATE.settingsQuery = e.target.value;
      const hasQuery = Boolean(STATE.settingsQuery.trim());
      container.querySelectorAll("[data-settings-tab]").forEach((b) => {
        b.classList.toggle("active", !hasQuery && b.dataset.settingsTab === STATE.settingsTab);
      });
      if (pane) {
        pane.innerHTML = renderSettingsPaneMarkup();
        wireSettingsPaneEvents(pane);
      }
    });
  }

  // ==================== CENTERED PLAYER SUMMARY MODAL ====================
  function openPlayerModal(player) {
    const curLang = lang();
    const I18n = window.AsteriaI18n;
    const backdrop = document.getElementById("player-modal-backdrop");
    const modal = document.getElementById("player-detail-modal");
    const title = document.getElementById("player-modal-title");
    const body = document.getElementById("player-modal-body");
    if (!backdrop || !modal || !title || !body) return;

    const isMaskedHidden = Boolean(player.incognito && !player.is_self && !player.incognito_revealed);
    const displayTag = isMaskedHidden ? t("hidden_tag") : player.tag;
    title.textContent = `${player.name}#${displayTag}`;

    const currIcon = player.current_tier?.large_icon || player.current_tier?.small_icon || FALLBACK_ICON_DATA;
    const peakIcon = player.peak_tier?.large_icon || player.peak_tier?.small_icon || FALLBACK_ICON_DATA;
    const agentIcon = player.agent?.icon || FALLBACK_ICON_DATA;
    const modalAvatar = player.in_lobby ? player.player_card || currIcon : agentIcon;
    const currRankName = I18n.localizeRankName(player.current_tier?.name, curLang);
    const peakRankName = I18n.localizeRankName(player.peak_tier?.name, curLang);
    const roleName = I18n.localizeRole(player.agent?.role, curLang);
    const modalHeadTitle = player.in_lobby
      ? (Number(player.party_size || 1) > 1 ? t("lobby_role_party", { n: player.party_size }) : t("lobby_role_solo"))
      : (player.agent?.name || "");
    const modalSubText = player.in_lobby
      ? t("level_label", { lvl: player.level || "—" })
      : `${roleName} · ${t("level_label", { lvl: player.level || "—" })}`;
    const partyMembersList = Array.isArray(player.party_members) ? player.party_members : [];
    const partyBoxHtml =
      player.party_group && partyMembersList.length
        ? `
          <div class="party-modal-box">
            <div style="display:flex; align-items:center; justify-content:space-between; gap:8px;">
              <span class="setting-name">${escHtml(player.is_own_party ? t("party_modal_own") : t("party_modal_other"))}</span>
              ${renderPartyBadge(player)}
            </div>
            <div class="party-modal-members">
              ${partyMembersList.map((m) => `<span class="party-member-chip">${escHtml(m)}</span>`).join("")}
            </div>
            ${player.party_confidence === "likely" ? `<div class="sub-muted">${escHtml(t("party_modal_likely_note"))}</div>` : ""}
          </div>
        `
        : "";
    const winChar = t("win_letter");
    const lossChar = t("loss_letter");

    body.innerHTML = `
      <div class="mini-stat-box" style="padding:14px;">
        <img src="${escHtml(mediaImgUrl(modalAvatar) || makeMonogramIconData(player.agent?.name || player.name))}" data-orig-src="${escHtml(mediaImgUrl(modalAvatar))}" data-fallback-label="${escHtml(player.agent?.name || player.name || "")}" alt="" style="width:48px; height:48px; border-radius:12px;" onerror="window.__asteriaImgErr(this, false)" />
        <div style="flex:1; min-width:0;">
          <div style="display:flex; align-items:center; gap:7px; flex-wrap:wrap;">
            <span style="font-weight:700; font-size:15.5px;">${escHtml(modalHeadTitle)}</span>
            ${player.is_self ? `<span class="badge-you">${escHtml(t("you_badge"))}</span>` : ""}
            ${player.in_lobby && player.is_party_leader ? `<span class="badge-leader">${escHtml(t("lobby_leader"))}</span>` : ""}
            ${player.incognito && !player.is_self && player.incognito_revealed ? `<span class="badge-hidden" title="${escHtml(t("incognito_revealed_tip"))}">${escHtml(t("incognito_badge"))}</span>` : ""}
            ${renderPartyBadge(player)}
          </div>
          <div class="sub-muted">${escHtml(modalSubText)}</div>
        </div>
      </div>

      ${partyBoxHtml}

      <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px;">
        <div class="mini-stat-box">
          <img src="${escHtml(currIcon)}" alt="" onerror="this.src='${FALLBACK_ICON_DATA}'" />
          <div>
            <div class="sub-muted">${escHtml(t("col_current_rank"))}</div>
            <div style="font-weight:700;">${escHtml(currRankName)}</div>
            <div class="sub-muted tabular-nums">${escHtml(player.rr ?? 0)} RR</div>
          </div>
        </div>
        <div class="mini-stat-box">
          <img src="${escHtml(peakIcon)}" alt="" onerror="this.src='${FALLBACK_ICON_DATA}'" />
          <div>
            <div class="sub-muted">${escHtml(t("peak_rank"))}</div>
            <div style="font-weight:700;">${escHtml(peakRankName)}</div>
          </div>
        </div>
      </div>

      <div class="player-summary-kpis">
        <div class="kpi-tile" style="padding:11px 12px;">
          <span class="kpi-label">${escHtml(t("player_modal_act_wr"))}</span>
          <span class="kpi-val is-pos" style="font-size:18px;">${escHtml(player.act_winrate ?? 0)}<span class="kpi-unit">%</span></span>
        </div>
        <div class="kpi-tile" style="padding:11px 12px;">
          <span class="kpi-label">${escHtml(t("player_modal_act_rec"))}</span>
          <span class="kpi-val" style="font-size:18px;">${escHtml(player.act_wins ?? 0)}${winChar}-${escHtml(player.act_losses ?? 0)}${lossChar}</span>
        </div>
        <div class="kpi-tile" style="padding:11px 12px;">
          <span class="kpi-label">${escHtml(t("player_modal_kd"))}</span>
          <span class="kpi-val" style="font-size:18px;">${player.kd != null ? Number(player.kd).toFixed(2) : "—"}</span>
        </div>
        <div class="kpi-tile" style="padding:11px 12px;">
          <span class="kpi-label">${escHtml(t("player_modal_hs"))}</span>
          <span class="kpi-val" style="font-size:18px;">${player.hs_pct != null ? `${player.hs_pct}<span class="kpi-unit">%</span>` : "—"}</span>
        </div>
      </div>

      <div>
        <div class="setting-name" style="margin-bottom:8px;">${escHtml(t("player_modal_form"))}</div>
        <div style="display:flex; flex-direction:column; gap:6px;">
          ${
            (player.form || []).length
              ? player.form
                  .map((f) => {
                    const sign = f.rr_delta > 0 ? `+${f.rr_delta}` : f.rr_delta;
                    const resWord = f.result === "W" ? t("win_word") : f.result === "L" ? t("loss_word") : t("draw_word");
                    return `
                      <div class="setting-row" style="padding:8px 12px;">
                        <span>${escHtml(f.map || I18n.localizeMode("competitive", curLang))}</span>
                        <span class="rr-delta ${f.result === "W" ? "pos" : "neg"}">${escHtml(resWord)} · ${sign} RR</span>
                      </div>
                    `;
                  })
                  .join("")
              : `<span class="sub-muted">${escHtml(t("player_modal_no_form"))}</span>`
          }
        </div>
      </div>

      ${
        !isMaskedHidden && isSearchablePlayer(player)
          ? `<button id="player-modal-search-btn" class="asteria-btn asteria-btn-filled" type="button">${escHtml(t("player_modal_inspect"))}</button>`
          : `<div class="sub-muted">${escHtml(isMaskedHidden ? t("player_modal_hidden_note") : t("player_unsearchable"))}</div>`
      }
    `;

    backdrop.classList.remove("hidden");
    modal.classList.remove("hidden");
    body.scrollTop = 0;

    document.getElementById("player-modal-search-btn")?.addEventListener("click", () => {
      if (isSearchablePlayer(player)) {
        openProfileInSearch(`${player.name.trim()}#${player.tag.trim()}`, STATE.diagnostics?.region);
      } else {
        showSnackbar(t("player_unsearchable"));
      }
    });
  }

  function closePlayerModal() {
    document.getElementById("player-modal-backdrop")?.classList.add("hidden");
    document.getElementById("player-detail-modal")?.classList.add("hidden");
  }

  // ==================== MATCH SCOREBOARD MODAL ====================
  function renderScoreboardSection(title, players, kind) {
    const curLang = lang();
    const I18n = window.AsteriaI18n;
    const headerKind = kind === "ffa" ? "ally" : kind;
    const sbGroup = kind === "enemy" ? "enemy" : "ally";
    const rowsHtml = (players || [])
      .map((pl, idx) => {
        const agentIcon = mediaImgUrl(pl.agent?.icon) || makeMonogramIconData(pl.agent?.name);
        const tierIcon = mediaImgUrl(pl.tier?.small_icon || pl.tier?.large_icon) || FALLBACK_ICON_DATA;
        const rankName = I18n.localizeRankName(pl.tier?.name, curLang);
        const canSearch = isSearchablePlayer(pl);
        const riotIdLabel = canSearch ? `${pl.name.trim()}#${pl.tag.trim()}` : "";
        return `
          <div class="sb-row ${pl.is_target ? "is-target" : ""} ${canSearch ? "is-clickable" : ""}" data-sb-group="${sbGroup}" data-sb-idx="${idx}" tabindex="${canSearch ? "0" : "-1"}" role="button" title="${canSearch ? escHtml(t("match_modal_search_tip", { id: riotIdLabel })) : escHtml(t("player_unsearchable"))}">
            <div class="player-cell">
              <div class="agent-avatar-wrap" style="width:30px; height:30px;">
                <img src="${escHtml(agentIcon)}" data-orig-src="${escHtml(agentIcon)}" data-fallback-label="${escHtml(pl.agent?.name || "")}" alt="" onerror="window.__asteriaImgErr(this, false)" />
              </div>
              <div class="player-name-block">
                <div class="player-name-line">
                  <span class="player-name" style="font-size:13px;">${escHtml(pl.name)}</span>
                  <span class="player-tag">#${escHtml(pl.tag)}</span>
                  ${pl.placement ? `<span class="mvp-chip">${escHtml(pl.placement)}</span>` : ""}
                  ${canSearch ? `<span class="sb-row-chevron" aria-hidden="true">↗</span>` : ""}
                </div>
                <div class="player-subline">${escHtml(pl.agent?.name || "")}</div>
              </div>
            </div>

            <div class="rank-cell peak">
              <img src="${escHtml(tierIcon)}" alt="" onerror="this.src='${FALLBACK_ICON_DATA}'" />
              <span class="rank-name" style="font-size:12px;">${escHtml(rankName)}</span>
            </div>

            <div class="mono-strong">${escHtml(pl.acs)}</div>
            <div class="mono-strong">${escHtml(pl.kills)} / ${escHtml(pl.deaths)} / ${escHtml(pl.assists)}</div>
            <div class="mono-strong">${Number(pl.kd || 0).toFixed(2)}</div>
            <div class="mono-strong">${escHtml(pl.hs_pct)}%</div>
            <div class="mono-strong">${escHtml(pl.adr)}</div>
          </div>
        `;
      })
      .join("");

    return `
      <section class="sb-team-card">
        <div class="team-card-header ${escHtml(headerKind)}">
          <div class="team-header-left">
            <span class="team-title ${escHtml(headerKind)}">${escHtml(title)}</span>
          </div>
          <span class="sub-muted">${escHtml(t("players_count", { count: (players || []).length }))}</span>
        </div>
        <div class="sb-grid-head">
          <span>${escHtml(t("col_player"))}</span>
          <span>${escHtml(t("col_rank"))}</span>
          <span>ACS</span>
          <span>K / D / A</span>
          <span>K/D</span>
          <span>HS%</span>
          <span>ADR</span>
        </div>
        <div>${rowsHtml}</div>
      </section>
    `;
  }

  function openMatchModal(match, sourceRegion = "") {
    const curLang = lang();
    const I18n = window.AsteriaI18n;
    const backdrop = document.getElementById("match-modal-backdrop");
    const modal = document.getElementById("match-detail-modal");
    const title = document.getElementById("match-modal-title");
    const body = document.getElementById("match-modal-body");
    if (!backdrop || !modal || !title || !body) return;

    const mapObj = match.map || {};
    const sb = match.scoreboard || { layout: "teams", ally_players: [], enemy_players: [] };
    const isFfa = sb.layout === "ffa" || match.mode_id === "deathmatch";
    const resTxt = match.result === "W" ? t("win_word") : match.result === "L" ? t("loss_word") : t("draw_word");
    const qLabel = I18n.localizeMode(match.mode_id, curLang, match.queue, Boolean(match.is_custom));
    const sLabel = I18n.localizeSeasonLabel(match.season_label, curLang);
    const scoreText = isFfa ? t("match_modal_kills", { k: match.kills }) : `${match.score_ally} - ${match.score_enemy}`;
    const rrBadge =
      match.rr_change !== null && match.rr_change !== undefined
        ? `<span class="rr-delta ${match.rr_change >= 0 ? "pos" : "neg"}">${match.rr_change > 0 ? `+${match.rr_change}` : match.rr_change} RR</span>`
        : "";

    title.textContent = `${mapObj.name || "Map"} · ${qLabel}`;

    const boardsHtml = isFfa
      ? renderScoreboardSection(t("dm_scoreboard_title"), sb.ally_players, "ffa")
      : `
        ${renderScoreboardSection(t("ally_team"), sb.ally_players, "ally")}
        ${renderScoreboardSection(t("enemy_team"), sb.enemy_players, "enemy")}
      `;

    body.innerHTML = `
      <div class="match-modal-hero">
        ${mapObj.splash ? `<img class="hero-bg-img" src="${escHtml(mapObj.splash)}" alt="" onerror="this.style.display='none'" />` : ""}
        <div class="hero-scrim"></div>
        <div class="hero-dotmatrix" aria-hidden="true"></div>
        <div class="hero-content" style="padding:18px 22px;">
          <div>
            <div class="hero-meta-pills">
              <span class="hero-pill">${escHtml(qLabel)}</span>
              ${sLabel ? `<span class="hero-pill">${escHtml(sLabel)}</span>` : ""}
              ${match.duration_label ? `<span class="hero-pill">${escHtml(match.duration_label)}</span>` : ""}
              ${match.started_at ? `<span class="hero-pill">${escHtml(match.started_at)}</span>` : ""}
            </div>
            <h3 style="margin:9px 0 0; font-family:var(--font-display); font-size:26px; font-weight:800; color:#fff;">${escHtml(mapObj.name || "Map")}</h3>
          </div>
          <div style="display:flex; flex-direction:column; align-items:flex-end; gap:7px;">
            <div class="tabular-nums" style="font-family:var(--font-display); font-size:28px; font-weight:800; color:#fff;">${escHtml(scoreText)}</div>
            <div style="display:flex; align-items:center; gap:8px;">
              <span class="hero-pill ${match.result === "W" ? "is-win" : match.result === "L" ? "is-loss" : ""}">${escHtml(resTxt)}</span>
              ${rrBadge}
            </div>
          </div>
        </div>
      </div>
      ${boardsHtml}
      <div class="sub-muted" style="text-align:center;">${escHtml(t("match_modal_click_tip"))}</div>
    `;

    body.querySelectorAll(".sb-row").forEach((row) => {
      const openSbPlayer = () => {
        const groupList = row.dataset.sbGroup === "enemy" ? sb.enemy_players : sb.ally_players;
        const pl = groupList?.[Number(row.dataset.sbIdx)];
        if (isSearchablePlayer(pl)) {
          openProfileInSearch(`${pl.name.trim()}#${pl.tag.trim()}`, sourceRegion);
        } else {
          showSnackbar(t("player_unsearchable"));
        }
      };
      row.addEventListener("click", openSbPlayer);
      row.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openSbPlayer();
        }
      });
    });

    backdrop.classList.remove("hidden");
    modal.classList.remove("hidden");
    body.scrollTop = 0;
  }

  function closeMatchModal() {
    document.getElementById("match-modal-backdrop")?.classList.add("hidden");
    document.getElementById("match-detail-modal")?.classList.add("hidden");
  }

  // ==================== NAVIGATION & POLLING ====================
  function navigateTo(view, opts = {}) {
    if (STATE.hotkeyRecording) stopHotkeyRecording(true);
    closeActiveAsteriaSelect(false);
    const pushHistory = opts.pushHistory !== false;
    if (view !== "settings") {
      STATE.lastNonSettingsView = view;
    }
    if (pushHistory && STATE.history[STATE.historyIndex] !== view) {
      STATE.history = STATE.history.slice(0, STATE.historyIndex + 1);
      STATE.history.push(view);
      STATE.historyIndex = STATE.history.length - 1;
    }
    STATE.view = view;
    updateRailAndHeader();
    if (view === "live") renderLiveView();
    else if (view === "stats") renderStatsView();
    else if (view === "search") renderSearchView();
    else if (view === "settings") renderSettingsView();
  }

  async function switchDemoScenario(scen) {
    await saveSettingsPatch({ demo_scenario: scen });
    try {
      const data = await apiGet(`/api/live?scenario=${encodeURIComponent(scen)}`);
      STATE.liveData = data;
      STATE.liveSignature = JSON.stringify(data);
      STATE.lastSyncAt = new Date();
      applyCurrentTheme();
      updateRailAndHeader();
      if (STATE.view === "live") renderLiveView();
    } catch (err) {
      showSnackbar(err.message);
    }
  }

  function liveHasPendingPlayers(data) {
    if (!data || data.source !== "riot_local") return false;
    if (data.state !== "INGAME" && data.state !== "PREGAME") return false;
    const rows = [
      ...(Array.isArray(data.ally_team) ? data.ally_team : []),
      ...(Array.isArray(data.enemy_team) ? data.enemy_team : []),
      ...(Array.isArray(data.lobby_players) ? data.lobby_players : []),
    ];
    return rows.some((p) => {
      if (!p) return false;
      if (p.rank_loading || p.incognito_resolving) return true;
      if (!p.incognito && (!p.name || p.name === "Jugador")) return true;
      return false;
    });
  }

  function scheduleFastLivePollIfNeeded(data) {
    if (STATE.fastPollTimer) {
      clearTimeout(STATE.fastPollTimer);
      STATE.fastPollTimer = null;
    }
    if (!STATE.windowHidden && STATE.view === "live" && liveHasPendingPlayers(data)) {
      STATE.fastPollTimer = setTimeout(() => {
        STATE.fastPollTimer = null;
        if (!STATE.windowHidden && STATE.view === "live") pollLiveOnce();
      }, 2200);
    }
  }

  async function pollLiveOnce() {
    if (STATE.livePollInFlight) return;
    STATE.livePollInFlight = true;
    try {
      const data = await apiGet("/api/live", 20000);
      STATE.lastSyncAt = new Date();
      const sig = JSON.stringify(data);
      if (sig !== STATE.liveSignature) {
        STATE.liveSignature = sig;
        STATE.liveData = data;
        applyCurrentTheme();
        updateRailAndHeader();
        if (STATE.view === "live") renderLiveView();
      } else {
        const syncEl = document.getElementById("dock-last-sync");
        if (syncEl) {
          syncEl.textContent = t("dock_synced_at", { time: formatSyncClock(STATE.lastSyncAt) });
        }
      }
      scheduleFastLivePollIfNeeded(data);
    } catch (_) {
      // Quietly tolerate transient local fetch hiccup during polling
    } finally {
      STATE.livePollInFlight = false;
    }
  }

  async function refreshAllData(showToast) {
    const btn = document.getElementById("btn-refresh");
    btn?.classList.add("spinning");
    try {
      if (showToast) await apiPost("/api/refresh", {});
      const profileUrl = `/api/profile?mode=${encodeURIComponent(STATE.profileMode)}&act=${encodeURIComponent(STATE.profileAct)}`;
      const prioritizeStats = STATE.view === "stats";

      // Load bootstrap + active view's primary data first so Live Match never blocks on
      // 20 match-detail requests or competes simultaneously for Riot PD rate limits.
      const boot = await apiGet("/api/bootstrap", 15000);
      STATE.appVersion = boot.app?.version || "1.0.0";
      STATE.settings = boot.settings;
      STATE.diagnostics = boot.diagnostics;
      if (boot.discord_rpc) STATE.discordRpc = boot.discord_rpc;
      if (boot.overlay) STATE.overlay = boot.overlay;
      if (boot.background) {
        STATE.background = boot.background;
        STATE.windowHidden = Boolean(boot.background.window_hidden);
      }
      if (boot.update) STATE.update = boot.update;

      if (prioritizeStats) {
        const profile = await apiGet(profileUrl, 30000);
        STATE.profileData = profile;
        STATE.lastSyncAt = new Date();
        applyCurrentTheme();
        updateRailAndHeader();
        updateDockUpdatePill();
        ensureUpdatePolling();
        navigateTo(STATE.view, { pushHistory: false });

        try {
          const live = await apiGet("/api/live", 20000);
          STATE.liveData = live;
          STATE.liveSignature = JSON.stringify(live);
          STATE.lastSyncAt = new Date();
          applyCurrentTheme();
          updateRailAndHeader();
          if (STATE.view === "live") renderLiveView();
          scheduleFastLivePollIfNeeded(live);
        } catch (_) {}
      } else {
        const live = await apiGet("/api/live", 20000);
        STATE.liveData = live;
        STATE.liveSignature = JSON.stringify(live);
        STATE.lastSyncAt = new Date();
        applyCurrentTheme();
        updateRailAndHeader();
        updateDockUpdatePill();
        ensureUpdatePolling();
        navigateTo(STATE.view, { pushHistory: false });
        scheduleFastLivePollIfNeeded(live);

        try {
          const profile = await apiGet(profileUrl, 30000);
          STATE.profileData = profile;
          applyCurrentTheme();
          updateRailAndHeader();
          if (STATE.view === "stats") renderStatsView();
        } catch (_) {}
      }

      if (showToast) showSnackbar(t("toast_refreshed"));
    } catch (err) {
      showSnackbar(`Error: ${err.message}`);
    } finally {
      btn?.classList.remove("spinning");
    }
  }

  function wireGlobalEvents() {
    wireWindowControls();

    document.getElementById("btn-rail-brand")?.addEventListener("click", () => navigateTo("live"));
    document.getElementById("btn-nav-back")?.addEventListener("click", goBack);
    document.getElementById("btn-nav-forward")?.addEventListener("click", goForward);

    document.querySelectorAll("#main-nav .nav-item").forEach((btn) => {
      btn.addEventListener("click", () => navigateTo(btn.dataset.view));
    });

    const jumpStats = () => {
      const vc = document.getElementById("view-container");
      if (vc) vc.scrollTop = 0;
      navigateTo("stats");
    };
    document.getElementById("rail-player-btn")?.addEventListener("click", jumpStats);

    document.getElementById("btn-refresh")?.addEventListener("click", () => refreshAllData(true));
    document.getElementById("btn-dock-update")?.addEventListener("click", () => navigateToSettings("about"));
    document.getElementById("btn-dock-overlay")?.addEventListener("click", () => navigateToSettings("overlay"));

    document.getElementById("btn-lang-toggle")?.addEventListener("click", async () => {
      const nextLang = lang() === "en" ? "es" : "en";
      await saveSettingsPatch({ language: nextLang }, window.AsteriaI18n.t("toast_lang_changed", nextLang));
      navigateTo(STATE.view, { pushHistory: false });
    });

    document.getElementById("btn-theme-toggle")?.addEventListener("click", async () => {
      const nextMode = STATE.settings?.theme_mode === "light" ? "dark" : "light";
      await saveSettingsPatch({ theme_mode: nextMode }, nextMode === "light" ? t("toast_theme_light") : t("toast_theme_dark"));
      if (STATE.view === "settings") renderSettingsView();
    });

    document.getElementById("player-modal-close")?.addEventListener("click", closePlayerModal);
    document.getElementById("player-modal-backdrop")?.addEventListener("click", closePlayerModal);
    document.getElementById("match-modal-close")?.addEventListener("click", closeMatchModal);
    document.getElementById("match-modal-backdrop")?.addEventListener("click", closeMatchModal);

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeMatchModal();
        closePlayerModal();
      }
    });
  }

  async function init() {
    wireGlobalEvents();
    await refreshAllData(false);
    STATE.pollTimer = setInterval(() => {
      if (!STATE.windowHidden && STATE.view === "live") pollLiveOnce();
    }, 5000);
    STATE.discordStatusTimer = setInterval(() => {
      if (!STATE.windowHidden && STATE.view === "settings" && STATE.settingsTab === "discord" && !STATE.settingsQuery.trim()) {
        pollDiscordRpcStatus();
      }
    }, 3000);
    STATE.overlayStatusTimer = setInterval(() => {
      if (!STATE.windowHidden && STATE.view === "settings" && STATE.settingsTab === "overlay" && !STATE.settingsQuery.trim()) {
        pollOverlayStatus();
      }
    }, 2500);
    // Pick up the silent startup GitHub Releases check shortly after launch
    setTimeout(() => {
      pollUpdateStatus();
    }, 5500);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
