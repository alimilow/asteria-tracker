<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/asteria-logo-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/images/asteria-logo-light.svg" />
    <img alt="Asteria Tracker logo" src="docs/images/asteria-logo-dark.svg" width="112" height="112" />
  </picture>

  <h1>Asteria Tracker</h1>

  <p>
    A standalone desktop companion and live match tracker for <strong>Valorant</strong>, built with
    <strong>Python + Edge WebView2 (<code>pywebview</code>) + Vanilla HTML/CSS/JS</strong>.
    Featuring a <strong>Matte Obsidian Nested-Bento</strong> interface (Dark &amp; Light themes + custom accents),
    fast progressive live lobby and match detection, efficient streamer-mode name resolution,
    a local offline-resilient icon cache, an external in-game overlay, Windows-native Discord Rich Presence,
    and built-in GitHub auto-updates.
  </p>
</div>

<p align="center">
  <img src="docs/images/preview-live-match.png" alt="Asteria Tracker — Live Match View" width="100%" />
</p>

## Preview

### My Stats & Analytics
![Asteria Tracker — My Stats & Analytics](docs/images/preview-my-stats.png)

### External In-Game Overlay (Match Board)
![Asteria Tracker — External In-Game Overlay](docs/images/preview-overlay-board.png)

## Features

- **Matte Obsidian Nested-Bento UI:** Quiet elevated dark-on-dark surfaces with `1px` specular hairlines, unified live scoreboard & round timeline panel, tight segmented mode/region filters, discrete segmented RR Progress and Hit Distribution micro-bars, frameless 8-way resizing, bilingual UI (**English / Spanish**), **Dark / Light** themes, customizable accent palettes, and a built-in Demo / Preview mode.
- **Fast Progressive Live Match Tracking:** Strictly read-only Riot Client sync across **Lobby / Queue**, **Agent Select**, **In Match**, **The Range / Practice**, and **all Valorant game modes** (Competitive, Unrated, Swiftplay, Spike Rush, Deathmatch, Team Deathmatch, Skirmish, Escalation, Replication, Snowball Fight, Retake, Knockout, Gauntlet, and Custom Games). Uses budgeted non-blocking enrichment, local identity fallbacks, shared `429` rate-limit backoff, automatic `401` token refresh, and self-healing retries.
- **Match, Party & Hidden-Name Resolution:** Current rank, Peak Rank, current act record, recent 5-match form, average team/lobby rank, premade party detection, and efficient **Streamer Mode (`#Hidden`)** name resolution backed by a persistent local disk cache (`player_names.json`), local Riot friends/presences, and a non-blocking deduplicated HenrikDev background worker with quota protection.
- **Offline-Resilient Assets & Local Icon Cache:** Complete 30-agent fallback metadata, stale-while-revalidate asset caching, a local disk-cached `/api/media` icon proxy with background prefetching, and automatic retry with clean monogram fallbacks if the Valorant media CDN hiccups.
- **My Stats & Player Search:** Unified performance KPIs (Winrate, K/D, ACS, ADR, HS%), 24-block hit distribution meter (head / body / legs), interactive RR trend chart with match tooltips, top agents table, best maps, and clickable match scoreboards filterable by game mode and act.
- **External In-Game Overlay:** Lightweight external click-through Edge WebView2 HUD with two modes (**Compact HUD** with live Enemies / Allies / Both switcher + dedicated shortcut `Alt + C`, and centered **Match Board**), recordable global toggle hotkey (`RegisterHotKey`), live opacity and position controls, automatic Lobby-to-Match height adjustment, interactive corner/edge resizing in Preview Mode, and automatic visibility in match.
- **Discord Rich Presence:** Non-blocking background integration with Windows multi-pipe IPC discovery (`\\.\pipe\discord-ipc-0..9`), Asteria Tracker branding, live game state (Lobby, Agent Select, In Match, optional live rank and round score), and automatic disconnect when Valorant is closed.
- **Background Mode & Custom Tray Menu:** Runs smoothly in the Windows system tray when closed or minimized with a custom Matte Obsidian popup menu (themed Dark/Light + accent switches, live match status header, and quick toggles), optional **Launch on Windows startup**, `--background` silent launch, and single-instance window reopening.
- **Built-in GitHub Auto-Updater:** Automatic startup update checks, streaming download with live progress, PE & `SHA-256` verification, and one-click update and restart from **Settings → About** or the bottom dock indicator.

## Getting Started

### Option 1: Portable Windows Executable (Recommended)
Download `AsteriaTracker.exe` from the **[Releases](https://github.com/alimilow/asteria-tracker/releases)** page and launch it directly on Windows 10/11 — no installation required.

### Option 2: Run from Source
Requirements: **Python 3.12** on Windows (with Microsoft Edge WebView2 Runtime).

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Included launchers:
- **No console window:** double-click `AsteriaTracker.vbs`.
- **With console or flags (`--background`, `--web`, `--check`):** run `AsteriaTracker.bat`.

## Building `.exe` & Running Tests

```powershell
# Run unit tests
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Build standalone executable at dist\AsteriaTracker.exe
.\build_exe.bat
```

## Optional: Free HenrikDev API Key

To search any player (`Name#TAG`), reveal streamer-mode hidden names locally, or inspect your stats while Valorant is closed:
1. Open **Settings → HenrikDev API**.
2. Request a free Basic Key on the official HenrikDev Discord (`discord.gg/X3GaVkX2YN`, `#get-a-key` channel, choose `VALORANT (Basic Key)`).
3. Paste your key into Asteria Tracker, then click **Test** and **Save**.

---

<sub>*Note: This project was developed with the assistance of AI tools.*</sub>
