/**
 * Framed Dark + Dynamic Accent Theme Engine for Asteria Tracker.
 * Preserves Monochrome / Accent color schemes and Dark / Light modes while
 * harmonizing all surfaces to the Framed Dark Mode architecture.
 */
(function (global) {
  "use strict";

  const PRESET_PALETTES = [
    { id: "monochrome", hex: "#5B8CFF", labelKey: "palette_monochrome", isMonochrome: true },
    { id: "indigo", hex: "#818CF8", labelKey: "palette_indigo" },
    { id: "lavender", hex: "#9A82DB", labelKey: "palette_lavender" },
    { id: "cyan", hex: "#2DD4BF", labelKey: "palette_cyan" },
    { id: "emerald", hex: "#34D399", labelKey: "palette_emerald" },
    { id: "crimson", hex: "#F43F5E", labelKey: "palette_crimson" },
    { id: "amber", hex: "#F59E0B", labelKey: "palette_amber" },
    { id: "coral", hex: "#FB7185", labelKey: "palette_coral" },
  ];

  function clamp(v, lo, hi) {
    return Math.min(hi, Math.max(lo, v));
  }

  function hexToRgb(hex) {
    let clean = String(hex || "#5B8CFF").replace("#", "").trim();
    if (clean.length === 3) {
      clean = clean.split("").map((c) => c + c).join("");
    }
    if (clean.length !== 6) {
      clean = "5B8CFF";
    }
    const num = parseInt(clean, 16);
    if (Number.isNaN(num)) {
      return { r: 91, g: 140, b: 255 };
    }
    return { r: (num >> 16) & 255, g: (num >> 8) & 255, b: num & 255 };
  }

  function rgbToHsl(r, g, b) {
    r /= 255;
    g /= 255;
    b /= 255;
    const max = Math.max(r, g, b);
    const min = Math.min(r, g, b);
    let h = 0;
    let s = 0;
    const l = (max + min) / 2;

    if (max !== min) {
      const d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      switch (max) {
        case r:
          h = (g - b) / d + (g < b ? 6 : 0);
          break;
        case g:
          h = (b - r) / d + 2;
          break;
        default:
          h = (r - g) / d + 4;
          break;
      }
      h *= 60;
    }
    return { h: (h + 360) % 360, s: s * 100, l: l * 100 };
  }

  function hslToHex(h, s, l) {
    const hue = ((h % 360) + 360) % 360;
    const sat = clamp(s, 0, 100) / 100;
    const lig = clamp(l, 0, 100) / 100;
    const c = (1 - Math.abs(2 * lig - 1)) * sat;
    const x = c * (1 - Math.abs(((hue / 60) % 2) - 1));
    const m = lig - c / 2;
    let r = 0, g = 0, b = 0;
    if (hue < 60) { r = c; g = x; }
    else if (hue < 120) { r = x; g = c; }
    else if (hue < 180) { g = c; b = x; }
    else if (hue < 240) { g = x; b = c; }
    else if (hue < 300) { r = x; b = c; }
    else { r = c; b = x; }

    const toByte = (v) => Math.round((v + m) * 255).toString(16).padStart(2, "0");
    return "#" + toByte(r) + toByte(g) + toByte(b);
  }

  function toneColor(hue, chromaSat, tone) {
    const satScale = tone > 85 ? 0.8 : (tone < 20 ? 0.72 : 1.0);
    return hslToHex(hue, clamp(chromaSat * satScale, 1, 92), clamp(tone, 2, 99));
  }

  function contrastOnAccent(hex) {
    const { r, g, b } = hexToRgb(hex);
    const luma = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
    return luma > 0.68 ? "#0B0B0E" : "#FFFFFF";
  }

  function buildMonochromeTokens(isDark) {
    if (isDark) {
      return {
        "--accent-blue": "#5B8CFF",
        "--accent-blue-rgb": "91, 140, 255",
        "--accent-on": "#FFFFFF",

        "--md-sys-color-primary": "#5B8CFF",
        "--md-sys-color-on-primary": "#FFFFFF",
        "--md-sys-color-primary-container": "rgba(91, 140, 255, 0.16)",
        "--md-sys-color-on-primary-container": "#DCE7FF",

        "--md-sys-color-secondary": "#C9C9D1",
        "--md-sys-color-on-secondary": "#121216",
        "--md-sys-color-secondary-container": "#1D1D23",
        "--md-sys-color-on-secondary-container": "#ECECF1",

        "--md-sys-color-tertiary": "#9B9BA6",
        "--md-sys-color-on-tertiary": "#121216",
        "--md-sys-color-tertiary-container": "#222229",
        "--md-sys-color-on-tertiary-container": "#DFDFE6",

        "--md-sys-color-surface": "#0B0B0E",
        "--md-sys-color-surface-dim": "#000000",
        "--md-sys-color-surface-container-lowest": "#08080B",
        "--md-sys-color-surface-container-low": "#111115",
        "--md-sys-color-surface-container": "#141418",
        "--md-sys-color-surface-container-high": "#18181D",
        "--md-sys-color-surface-container-highest": "#23232A",

        "--md-sys-color-on-surface": "#F4F4F5",
        "--md-sys-color-on-surface-variant": "#8E8E93",
        "--md-sys-color-outline": "#63636B",
        "--md-sys-color-outline-variant": "rgba(255, 255, 255, 0.06)",

        "--md-primary-rgb": "91, 140, 255",
        "--md-on-surface-rgb": "244, 244, 245",

        "--md-win": "#34D399",
        "--md-win-container": "rgba(52, 211, 153, 0.14)",
        "--md-on-win-container": "#86EFAC",
        "--md-loss": "#F87171",
        "--md-loss-container": "rgba(248, 113, 113, 0.14)",
        "--md-on-loss-container": "#FCA5A5",
        "--md-ally-tint": "rgba(45, 212, 191, 0.08)",
        "--md-ally-border": "rgba(45, 212, 191, 0.24)",
        "--md-ally-accent": "#2DD4BF",
        "--md-enemy-tint": "rgba(248, 113, 113, 0.08)",
        "--md-enemy-border": "rgba(248, 113, 113, 0.24)",
        "--md-enemy-accent": "#F87171",
      };
    }

    return {
      "--accent-blue": "#3B6EF5",
      "--accent-blue-rgb": "59, 110, 245",
      "--accent-on": "#FFFFFF",

      "--md-sys-color-primary": "#3B6EF5",
      "--md-sys-color-on-primary": "#FFFFFF",
      "--md-sys-color-primary-container": "rgba(59, 110, 245, 0.12)",
      "--md-sys-color-on-primary-container": "#1D44B8",

      "--md-sys-color-secondary": "#464854",
      "--md-sys-color-on-secondary": "#FFFFFF",
      "--md-sys-color-secondary-container": "#E9EBF1",
      "--md-sys-color-on-secondary-container": "#1A1C24",

      "--md-sys-color-tertiary": "#626575",
      "--md-sys-color-on-tertiary": "#FFFFFF",
      "--md-sys-color-tertiary-container": "#EFF0F5",
      "--md-sys-color-on-tertiary-container": "#222530",

      "--md-sys-color-surface": "#F6F7FA",
      "--md-sys-color-surface-dim": "#E7E8ED",
      "--md-sys-color-surface-container-lowest": "#FFFFFF",
      "--md-sys-color-surface-container-low": "#F0F1F6",
      "--md-sys-color-surface-container": "#FFFFFF",
      "--md-sys-color-surface-container-high": "#F3F4F8",
      "--md-sys-color-surface-container-highest": "#E5E7EE",

      "--md-sys-color-on-surface": "#111217",
      "--md-sys-color-on-surface-variant": "#5C5E6B",
      "--md-sys-color-outline": "#7C7F8E",
      "--md-sys-color-outline-variant": "rgba(15, 18, 28, 0.09)",

      "--md-primary-rgb": "59, 110, 245",
      "--md-on-surface-rgb": "17, 18, 23",

      "--md-win": "#0E8F5B",
      "--md-win-container": "rgba(14, 143, 91, 0.12)",
      "--md-on-win-container": "#085B39",
      "--md-loss": "#D13447",
      "--md-loss-container": "rgba(209, 52, 71, 0.12)",
      "--md-on-loss-container": "#8E1A2A",
      "--md-ally-tint": "rgba(15, 157, 143, 0.09)",
      "--md-ally-border": "rgba(15, 157, 143, 0.25)",
      "--md-ally-accent": "#0F9D8F",
      "--md-enemy-tint": "rgba(220, 62, 79, 0.08)",
      "--md-enemy-border": "rgba(220, 62, 79, 0.24)",
      "--md-enemy-accent": "#DC3E4F",
    };
  }

  function buildMaterialYouTokens(scheme, seedHex, mode) {
    const isDark = mode !== "light";
    const base = buildMonochromeTokens(isDark);
    if (scheme === "monochrome") {
      return base;
    }

    const { r, g, b } = hexToRgb(seedHex);
    const { h, s } = rgbToHsl(r, g, b);
    const pSat = clamp(Math.max(s, 54), 48, 92);
    const accentHex = isDark ? toneColor(h, pSat, 66) : toneColor(h, pSat, 48);
    const accentRgb = hexToRgb(accentHex);
    const onAccent = contrastOnAccent(accentHex);

    return {
      ...base,
      "--accent-blue": accentHex,
      "--accent-blue-rgb": `${accentRgb.r}, ${accentRgb.g}, ${accentRgb.b}`,
      "--accent-on": onAccent,
      "--md-sys-color-primary": accentHex,
      "--md-sys-color-on-primary": onAccent,
      "--md-sys-color-primary-container": `rgba(${accentRgb.r}, ${accentRgb.g}, ${accentRgb.b}, ${isDark ? "0.18" : "0.13"})`,
      "--md-sys-color-on-primary-container": isDark ? toneColor(h, pSat, 90) : toneColor(h, pSat, 24),
      "--md-primary-rgb": `${accentRgb.r}, ${accentRgb.g}, ${accentRgb.b}`,
    };
  }

  function applyMaterialYouTheme(schemeOrSeed, seedOrMode, maybeMode) {
    let scheme = "monochrome";
    let seedHex = "#5B8CFF";
    let mode = "dark";
    if (typeof maybeMode !== "undefined") {
      scheme = schemeOrSeed === "accent" ? "accent" : "monochrome";
      seedHex = seedOrMode || "#5B8CFF";
      mode = maybeMode === "light" ? "light" : "dark";
    } else {
      scheme = "accent";
      seedHex = schemeOrSeed || "#5B8CFF";
      mode = seedOrMode === "light" ? "light" : "dark";
    }

    const tokens = buildMaterialYouTokens(scheme, seedHex, mode);
    const root = document.documentElement;
    root.setAttribute("data-theme", mode);
    root.setAttribute("data-scheme", scheme);
    for (const [key, val] of Object.entries(tokens)) {
      root.style.setProperty(key, val);
    }
    return tokens;
  }

  global.AsteriaTheme = {
    PRESET_PALETTES,
    applyMaterialYouTheme,
  };
})(window);
