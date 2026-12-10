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
    Designed with a clean <strong>Framed Dark / Light</strong> interface, official rank/agent/map artwork,
    live lobby and match detection, an external in-game overlay, Discord Rich Presence, and built-in GitHub auto-updates.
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

- **Live Match Tracking:** Automatic detection across **Lobby / Queue**, **Agent Select**, **In Match**, **The Range / Practice**, and **all Valorant game modes** (Competitive, Unrated, Swiftplay, Spike Rush, Deathmatch, Team Deathmatch, Skirmish, Escalation, Replication, Snowball Fight, Retake, Knockout, Gauntlet, and Custom Games).
- **Match & Party Analytics:** Current rank, Peak Rank, current act record, recent 5-match form, average team/lobby rank, and premade party detection.
- **My Stats & Player Search:** Performance KPIs (Winrate, K/D, ACS, ADR, HS%), hit distribution (head / body / legs), interactive RR trend chart, top agents and maps, and match history filterable by game mode and act.
- **External In-Game Overlay:** Lightweight external click-through Edge WebView2 HUD with two modes (**Compact HUD** and centered **Match Board**), recordable global toggle hotkey (`RegisterHotKey`), live opacity and position controls, automatic Lobby-to-Match height adjustment, interactive corner/edge resizing in Preview Mode, and automatic visibility in match.
- **Discord Rich Presence:** Non-blocking background integration with Asteria Tracker branding, live game state (Lobby, Agent Select, In Match, optional live rank and score), and automatic disconnect when Valorant is closed.
- **Background Mode & System Tray:** Runs smoothly in the Windows system tray when closed or minimized, keeping In-Game Overlay, Discord RPC, and Riot Client live detection active with quick tray toggles, optional **Launch on Windows startup**, `--background` silent launch, and single-instance window reopening.
- **Built-in GitHub Auto-Updater:** Automatic startup update checks, streaming download with live progress, PE & `SHA-256` verification, and one-click update and restart from **Settings → About** or the bottom dock indicator.
- **Refined Desktop Experience:** Frameless 8-way resizable window, custom styled dropdown menus, bilingual UI (**English / Spanish**), Dark and Light themes, customizable accent palettes, and a Demo / Preview mode.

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
