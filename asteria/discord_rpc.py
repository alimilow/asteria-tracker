"""Non-blocking Discord Rich Presence manager for Asteria Tracker.

Runs all pypresence IPC calls on a dedicated daemon worker thread with
automatic reconnection, state diffing, 15-second Discord rate-limit throttling,
strict branding asset enforcement, and clean shutdown (clear + close).
"""

from __future__ import annotations

import asyncio
import json
import struct
import sys
import threading
import time
from typing import Any, Callable

from . import APP_NAME

try:
    from pypresence import Presence as _PyPresence
    from pypresence.exceptions import (
        ConnectionTimeout,
        DiscordError,
        DiscordNotFound,
        InvalidID,
        InvalidPipe,
        PipeClosed,
        PyPresenceException,
        ResponseTimeout,
        ServerError,
    )
except ImportError:  # pragma: no cover - fallback when pypresence is not installed
    _PyPresence = None  # type: ignore[assignment]

    class PyPresenceException(Exception):  # type: ignore[no-redef]
        pass

    class DiscordNotFound(PyPresenceException):  # type: ignore[no-redef]
        pass

    class InvalidPipe(PyPresenceException):  # type: ignore[no-redef]
        pass

    class PipeClosed(PyPresenceException):  # type: ignore[no-redef]
        pass

    class InvalidID(PyPresenceException):  # type: ignore[no-redef]
        pass

    class DiscordError(PyPresenceException):  # type: ignore[no-redef]
        pass

    class ConnectionTimeout(PyPresenceException):  # type: ignore[no-redef]
        pass

    class ResponseTimeout(PyPresenceException):  # type: ignore[no-redef]
        pass

    class ServerError(PyPresenceException):  # type: ignore[no-redef]
        pass


DISCORD_CLIENT_ID = "1577875289344708839"
DISCORD_LOGO_ASSET = "asteria_logo"
DISCORD_LARGE_TEXT = APP_NAME

RPC_UPDATE_COOLDOWN_SECONDS = 15.0
RPC_KEEPALIVE_INTERVAL_SECONDS = 45.0
RPC_RECONNECT_INTERVAL_SECONDS = 6.0
RPC_FAST_RECONNECT_SECONDS = 3.0
RPC_BACKGROUND_POLL_INTERVAL_SECONDS = 12.0
RPC_VALORANT_POLL_INTERVAL_SECONDS = 5.0
RPC_OFFLINE_GRACE_POLLS = 3
RPC_PIPE_OPEN_TIMEOUT_SECONDS = 0.75


def discover_windows_discord_pipes(pipe: int | None = None) -> list[str]:
    """Return candidate Windows Discord IPC named pipes (0..9 or explicit slot).

    Avoids pypresence's broken `os.path.exists(\\\\?\\pipe\\...)` / read-only `open()`
    probe on Python 3.12+ Windows, which always returns False / EINVAL.
    """
    if pipe is not None:
        return [rf"\\.\pipe\discord-ipc-{pipe}"]
    return [rf"\\.\pipe\discord-ipc-{idx}" for idx in range(10)]


if _PyPresence is not None:

    class _AsteriaPresence(_PyPresence):
        """Windows-safe pypresence Presence subclass with multi-pipe probing and timed handshakes."""

        def __init__(self, client_id: str, **kwargs: Any) -> None:
            if sys.platform == "win32" and kwargs.get("loop") is None:
                kwargs["loop"] = asyncio.ProactorEventLoop()
            super().__init__(client_id, **kwargs)
            self._connected_ipc_path: str = ""

        def _cleanup_partial_transport(self) -> None:
            writer = getattr(self, "sock_writer", None)
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
            self.sock_writer = None
            self.sock_reader = None

        def connect(self) -> None:
            loop = getattr(self, "loop", None)
            if loop is None or loop.is_closed():
                loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
            self.update_event_loop(loop)
            self.loop.run_until_complete(self.handshake())

        async def read_output(self) -> dict[str, Any]:
            if self.sock_reader is None:
                raise PipeClosed
            try:
                preamble = await asyncio.wait_for(
                    self.sock_reader.readexactly(8),
                    self.response_timeout,
                )
                opcode, length = struct.unpack("<II", preamble)
                if length <= 0 or length > 1_048_576:
                    raise PipeClosed
                data = await asyncio.wait_for(
                    self.sock_reader.readexactly(length),
                    self.response_timeout,
                )
                payload = json.loads(data.decode("utf-8"))
            except asyncio.TimeoutError:
                raise ResponseTimeout
            except (
                asyncio.IncompleteReadError,
                BrokenPipeError,
                ConnectionError,
                OSError,
                struct.error,
                ValueError,
            ):
                raise PipeClosed
            if not isinstance(payload, dict) or opcode == 2:
                raise PipeClosed
            if payload.get("evt") == "ERROR":
                err_data = payload.get("data")
                msg = err_data.get("message", "Discord RPC error") if isinstance(err_data, dict) else "Discord RPC error"
                raise ServerError(msg)
            return payload

        async def handshake(self) -> None:
            if sys.platform != "win32":
                await super().handshake()
                return

            pipe_open_timeout = (
                min(float(self.connection_timeout or 5.0), RPC_PIPE_OPEN_TIMEOUT_SECONDS)
                if self.pipe is None
                else float(self.connection_timeout or 5.0)
            )
            last_err: Exception | None = None
            for ipc_path in discover_windows_discord_pipes(self.pipe):
                try:
                    await asyncio.wait_for(
                        self.create_reader_writer(ipc_path),
                        pipe_open_timeout,
                    )
                except (
                    InvalidPipe,
                    ConnectionTimeout,
                    FileNotFoundError,
                    OSError,
                    asyncio.TimeoutError,
                ) as exc:
                    self._cleanup_partial_transport()
                    last_err = exc
                    continue

                try:
                    self.send_data(0, {"v": 1, "client_id": self.client_id})
                    preamble = await asyncio.wait_for(
                        self.sock_reader.readexactly(8),
                        self.response_timeout,
                    )
                    _, length = struct.unpack("<ii", preamble)
                    if length <= 0 or length > 1_048_576:
                        raise InvalidPipe
                    raw = await asyncio.wait_for(
                        self.sock_reader.readexactly(length),
                        self.response_timeout,
                    )
                    data = json.loads(raw.decode("utf-8"))
                    if "code" in data:
                        self._cleanup_partial_transport()
                        if data.get("message") == "Invalid Client ID":
                            raise InvalidID
                        raise DiscordError(data["code"], data.get("message", "Discord IPC error"))
                    if self._events_on:
                        self.sock_reader.feed_data = self.on_event
                    self._connected_ipc_path = ipc_path
                    return
                except (InvalidID, DiscordError):
                    raise
                except (
                    InvalidPipe,
                    PipeClosed,
                    ResponseTimeout,
                    ConnectionError,
                    OSError,
                    ValueError,
                    struct.error,
                    asyncio.IncompleteReadError,
                    asyncio.TimeoutError,
                ) as exc:
                    self._cleanup_partial_transport()
                    last_err = exc
                    continue

            raise DiscordNotFound()
else:
    _AsteriaPresence = None  # type: ignore[assignment]

_RPC_MODE_NAMES: dict[str, str] = {
    "competitive": "Competitive",
    "unrated": "Unrated",
    "swiftplay": "Swiftplay",
    "spikerush": "Spike Rush",
    "quickbomb": "Spike Rush",
    "deathmatch": "Deathmatch",
    "hurm": "Team Deathmatch",
    "teamdeathmatch": "Team Deathmatch",
    "skirmish": "Skirmish",
    "premier": "Premier",
    "custom": "Custom",
    "ggteam": "Escalation",
    "onefa": "Replication",
    "snowball": "Snowball Fight",
    "aros": "All Random One Site",
    "retake": "Retake",
    "knockout": "Knockout",
    "gauntlet": "Gauntlet",
    "newmap": "New Map",
    "shootingrange": "The Range",
    "botmatch": "Training",
}

_RPC_DIVISIONS: tuple[str, ...] = (
    "Iron",
    "Bronze",
    "Silver",
    "Gold",
    "Platinum",
    "Diamond",
    "Ascendant",
    "Immortal",
)

_UNRATED_QUEUES: frozenset[str] = frozenset({
    "unrated",
    "swiftplay",
    "spikerush",
    "quickbomb",
    "hurm",
    "teamdeathmatch",
    "skirmish",
    "custom",
    "ggteam",
    "onefa",
    "snowball",
    "aros",
    "retake",
    "knockout",
    "gauntlet",
    "newmap",
    "shootingrange",
    "botmatch",
})

_INVALID_MAP_NAMES: frozenset[str] = frozenset({"", "desconocido", "unknown", "mapa", "map"})
_INVALID_AGENT_NAMES: frozenset[str] = frozenset({"", "por elegir", "unknown", "agente", "agent"})


def _clip_rpc_text(text: str, max_len: int = 128) -> str:
    clean = str(text or "").strip()
    if len(clean) > max_len:
        return clean[: max_len - 1].rstrip() + "…"
    return clean


def format_rpc_mode_name(
    queue_id: str | None,
    mode_meta: dict[str, Any] | None = None,
    fallback: str = "Valorant",
) -> str:
    """Return a clean English Valorant mode label for Discord Rich Presence."""
    meta_mode = str((mode_meta or {}).get("mode_id") or "").strip().lower()
    raw_q = str(queue_id or "").strip().lower()
    for key in (meta_mode, raw_q):
        if key and key in _RPC_MODE_NAMES:
            return _RPC_MODE_NAMES[key]
    if raw_q and raw_q not in ("all", "todos"):
        return raw_q.replace("_", " ").replace("-", " ").title()
    return fallback


def format_rpc_rank_name(tier_info: dict[str, Any] | None) -> str:
    """Return an English Valorant rank name (e.g. 'Platinum 3', 'Radiant') or '' if unranked."""
    if not isinstance(tier_info, dict):
        return ""
    try:
        tier_id = int(tier_info.get("tier", 0) or 0)
    except (TypeError, ValueError):
        tier_id = 0
    if tier_id < 3:
        return ""
    if tier_id >= 27:
        return "Radiant"
    offset = tier_id - 3
    div_idx = offset // 3
    sub_tier = (offset % 3) + 1
    if 0 <= div_idx < len(_RPC_DIVISIONS):
        return f"{_RPC_DIVISIONS[div_idx]} {sub_tier}"
    return str(tier_info.get("name") or "").strip()


def extract_self_player(live_data: dict[str, Any] | None) -> dict[str, Any] | None:
    """Locate the local player's row inside a live payload."""
    if not isinstance(live_data, dict):
        return None
    for key in ("ally_team", "lobby_players", "enemy_team"):
        rows = live_data.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict) and row.get("is_self"):
                return row
    return None


def _extract_valid_map_name(live_data: dict[str, Any]) -> str:
    map_obj = live_data.get("map")
    name = str(map_obj.get("name") or "").strip() if isinstance(map_obj, dict) else ""
    return "" if name.lower() in _INVALID_MAP_NAMES else name


def _extract_valid_agent_name(self_row: dict[str, Any] | None) -> str:
    if not isinstance(self_row, dict):
        return ""
    agent_obj = self_row.get("agent")
    name = str(agent_obj.get("name") or "").strip() if isinstance(agent_obj, dict) else ""
    return "" if name.lower() in _INVALID_AGENT_NAMES else name


def _extract_rank_details(
    live_data: dict[str, Any],
    self_row: dict[str, Any] | None,
) -> tuple[str, int, str]:
    """Return (rank_name, rr, https_icon_url) for the local player when ranked."""
    tier_info = (self_row or {}).get("current_tier") if isinstance(self_row, dict) else None
    rank_name = format_rpc_rank_name(tier_info)
    if not rank_name:
        return "", 0, ""
    try:
        rr = int((self_row or {}).get("rr", 0) or 0)
    except (TypeError, ValueError):
        rr = 0
    rr = max(0, rr)
    icon_url = ""
    if isinstance(tier_info, dict):
        cand = str(tier_info.get("small_icon") or tier_info.get("large_icon") or "").strip()
        if cand.startswith("https://"):
            icon_url = cand
    return rank_name, rr, icon_url


def build_presence_payload(
    live_data: dict[str, Any] | None,
    show_rank_score: bool,
    match_start_ts: int | None = None,
) -> dict[str, Any] | None:
    """Map Asteria's live Valorant snapshot into pypresence.Presence.update() kwargs.

    Returns None when Riot Client is disconnected/offline so the caller clears
    Discord presence cleanly without leaving a ghost status.
    """
    if not isinstance(live_data, dict):
        return None
    # Never broadcast synthetic demo/preview matches to the user's real Discord profile
    if str(live_data.get("source") or "") != "riot_local":
        return None

    state_key = str(live_data.get("state") or "").upper()
    if state_key not in ("INGAME", "PREGAME", "MENUS"):
        return None

    self_row = extract_self_player(live_data)
    rank_name, rr, rank_icon_url = _extract_rank_details(live_data, self_row)
    map_name = _extract_valid_map_name(live_data)
    agent_name = _extract_valid_agent_name(self_row)
    mode_meta = live_data.get("mode_meta") if isinstance(live_data.get("mode_meta"), dict) else {}
    queue_id = str(live_data.get("queue_id") or mode_meta.get("mode_id") or "").strip().lower()
    is_custom = bool(live_data.get("is_custom") or mode_meta.get("is_custom"))
    base_mode_name = format_rpc_mode_name(queue_id, mode_meta)
    mode_name = f"Custom {base_mode_name}" if (is_custom and queue_id and queue_id != "custom") else base_mode_name

    # Strict branding rule: large_image is ALWAYS the fixed Asteria Tracker asset key
    payload: dict[str, Any] = {
        "large_image": DISCORD_LOGO_ASSET,
        "large_text": DISCORD_LARGE_TEXT,
    }

    if show_rank_score and rank_name and rank_icon_url:
        payload["small_image"] = rank_icon_url
        payload["small_text"] = _clip_rpc_text(f"{rank_name} · {rr} RR")

    if state_key == "INGAME":
        layout = str(mode_meta.get("layout") or "").lower()
        is_ffa = queue_id == "deathmatch" or layout == "ffa"
        is_practice = layout == "practice" or queue_id in ("shootingrange", "botmatch")
        score_obj = live_data.get("score") if isinstance(live_data.get("score"), dict) else {}
        try:
            ally_score = int(score_obj.get("ally", 0) or 0)
            enemy_score = int(score_obj.get("enemy", 0) or 0)
        except (TypeError, ValueError):
            ally_score, enemy_score = 0, 0

        if is_practice:
            details = base_mode_name
            state_text = "Practicing Aim" if queue_id == "shootingrange" else "In Training"
        elif show_rank_score:
            details = f"{mode_name} · {map_name}" if map_name else mode_name
            if is_ffa:
                state_text = f"{rank_name} ({rr} RR)" if rank_name else "Free-For-All"
            elif rank_name and not is_custom and queue_id not in _UNRATED_QUEUES:
                state_text = f"{ally_score} - {enemy_score} · {rank_name} ({rr} RR)"
            else:
                state_text = f"{ally_score} - {enemy_score}"
        else:
            details = f"In Match · {mode_name}"
            state_text = f"Playing {agent_name}" if agent_name else "Playing Valorant"

        payload["details"] = _clip_rpc_text(details)
        payload["state"] = _clip_rpc_text(state_text)
        if match_start_ts is not None:
            payload["start"] = int(match_start_ts)
        return payload

    if state_key == "PREGAME":
        details = f"Agent Select · {map_name}" if (show_rank_score and map_name) else "Agent Select"
        sel_state = str((self_row or {}).get("character_selection_state") or "").strip().lower()
        if agent_name:
            if sel_state == "selected":
                state_text = f"Selecting {agent_name}"
            else:
                state_text = f"Locked {agent_name}"
        else:
            state_text = "Choosing an agent..."
        payload["details"] = _clip_rpc_text(details)
        payload["state"] = _clip_rpc_text(state_text)
        return payload

    # state_key == "MENUS"
    lobby_state = str(live_data.get("lobby_state") or "").strip().upper()
    in_queue = lobby_state == "MATCHMAKING" or "QUEUE" in lobby_state
    in_custom_lobby = is_custom or lobby_state in ("CUSTOM_GAME_SETUP", "CUSTOM_GAME_STARTING")
    if in_queue:
        details = "In Queue"
    elif in_custom_lobby:
        details = f"Custom Lobby · {base_mode_name}" if (show_rank_score and queue_id and queue_id != "custom") else "Custom Lobby"
    else:
        details = "In Lobby"
    if show_rank_score and rank_name:
        state_text = f"{rank_name} · {rr} RR"
    else:
        state_text = "Idle in Menus"
    payload["details"] = _clip_rpc_text(details)
    payload["state"] = _clip_rpc_text(state_text)
    return payload


class DiscordRPCManager:
    """Thread-safe, non-blocking controller for Discord Desktop Rich Presence."""

    def __init__(
        self,
        client_id: str = DISCORD_CLIENT_ID,
        *,
        enabled: bool = False,
        show_rank_score: bool = True,
        update_cooldown: float = RPC_UPDATE_COOLDOWN_SECONDS,
        keepalive_interval: float = RPC_KEEPALIVE_INTERVAL_SECONDS,
        reconnect_interval: float = RPC_RECONNECT_INTERVAL_SECONDS,
        background_poll_interval: float = RPC_BACKGROUND_POLL_INTERVAL_SECONDS,
        valorant_poll_interval: float = RPC_VALORANT_POLL_INTERVAL_SECONDS,
        offline_grace_polls: int = RPC_OFFLINE_GRACE_POLLS,
        live_poller: Callable[[], dict[str, Any] | None] | None = None,
        is_valorant_running: Callable[[], bool] | None = None,
        is_riot_running: Callable[[], bool] | None = None,
        presence_factory: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.client_id = str(client_id or "").strip()
        self.update_cooldown = max(0.0, float(update_cooldown))
        self.keepalive_interval = max(self.update_cooldown, float(keepalive_interval)) if keepalive_interval > 0 else 0.0
        self.reconnect_interval = max(0.5, float(reconnect_interval))
        self.background_poll_interval = max(1.0, float(background_poll_interval))
        self.valorant_poll_interval = max(1.0, float(valorant_poll_interval))
        self.offline_grace_polls = max(1, int(offline_grace_polls))
        self._live_poller = live_poller
        self._is_valorant_running = is_valorant_running if is_valorant_running is not None else is_riot_running
        self._presence_factory = presence_factory
        self._clock = clock
        self._wall_clock = wall_clock

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._wakeup = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._enabled = bool(enabled)
        self._show_rank_score = bool(show_rank_score)
        self._connected = False
        self._valorant_running = self._is_valorant_running is None
        self._presence_active = False
        self._presence_cleared = True
        self._last_error = ""

        self._rpc: Any = None
        self._last_live_data: dict[str, Any] | None = None
        self._has_live_snapshot = False
        self._last_live_push_at = 0.0
        self._consecutive_none_polls = 0
        self._last_sent_payload: dict[str, Any] | None = None
        self._last_update_at = 0.0
        self._next_reconnect_at = 0.0
        self._force_reconnect = False
        self._active_match_key = ""
        self._active_match_start: int | None = None

        self._requested_gen = 0
        self._completed_gen = 0

    def start(self) -> None:
        """Start the background daemon worker thread (idempotent)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                daemon=True,
                name="AsteriaDiscordRPC",
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the worker thread and cleanly clear/close any active Discord IPC session."""
        with self._lock:
            self._stop_event.set()
            self._wakeup.set()
            thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lock:
            if self._rpc is not None:
                self._disconnect_locked()
            self._thread = None

    def configure(
        self,
        *,
        enabled: bool | None = None,
        show_rank_score: bool | None = None,
        wait_timeout: float = 0.0,
    ) -> dict[str, Any]:
        """Update RPC toggles immediately and wake the worker thread without blocking UI."""
        target_gen = 0
        with self._lock:
            was_enabled = self._enabled
            if enabled is not None:
                self._enabled = bool(enabled)
            if show_rank_score is not None:
                self._show_rank_score = bool(show_rank_score)
            if self._enabled and not was_enabled:
                self._force_reconnect = True
                self._next_reconnect_at = 0.0
            self._requested_gen += 1
            target_gen = self._requested_gen
            should_start = self._enabled and (self._thread is None or not self._thread.is_alive())
            if not self._enabled and self._thread is None:
                self._connected = False
                self._presence_active = False
                self._last_error = ""
                self._completed_gen = target_gen

        if should_start:
            self.start()

        self._wakeup.set()

        if wait_timeout > 0.0:
            self._wait_for_generation(target_gen, wait_timeout)

        return self.get_status()

    def _check_valorant_running(self) -> bool:
        """Check whether Valorant is currently open without holding internal locks."""
        checker = self._is_valorant_running
        if checker is None:
            return True
        try:
            return bool(checker())
        except Exception:
            return False

    def _ingest_live_snapshot_locked(
        self,
        live_data: dict[str, Any] | None,
        now: float,
        *,
        valorant_alive: bool | None = None,
    ) -> None:
        """Apply a new live snapshot while guarding against single-poll transient API blips."""
        self._has_live_snapshot = True
        self._last_live_push_at = now
        is_valid_active = (
            isinstance(live_data, dict)
            and str(live_data.get("source") or "") == "riot_local"
            and str(live_data.get("state") or "").upper() in ("INGAME", "PREGAME", "MENUS")
        )
        if is_valid_active:
            self._valorant_running = True
            self._consecutive_none_polls = 0
            self._last_live_data = dict(live_data)  # type: ignore[arg-type]
            self._update_match_timer_locked(self._last_live_data)
            return

        # None / OFFLINE: clear immediately when Valorant is actually closed,
        # otherwise require consecutive misses before wiping an active presence.
        if valorant_alive is True and self._last_live_data is not None:
            self._consecutive_none_polls += 1
            if self._consecutive_none_polls < self.offline_grace_polls:
                return

        self._consecutive_none_polls = 0
        self._last_live_data = dict(live_data) if isinstance(live_data, dict) else None
        self._update_match_timer_locked(self._last_live_data)

    def update_from_live(self, live_data: dict[str, Any] | None) -> None:
        """Push the latest real Valorant live snapshot to the worker thread (non-blocking)."""
        now = self._clock()
        is_valid_active = (
            isinstance(live_data, dict)
            and str(live_data.get("source") or "") == "riot_local"
            and str(live_data.get("state") or "").upper() in ("INGAME", "PREGAME", "MENUS")
        )
        valorant_alive: bool | None = None
        if not is_valid_active and self._is_valorant_running is not None:
            with self._lock:
                had_live = self._last_live_data is not None
            if had_live:
                valorant_alive = self._check_valorant_running()

        with self._lock:
            if valorant_alive is False:
                self._valorant_running = False
            self._ingest_live_snapshot_locked(live_data, now, valorant_alive=valorant_alive)
            should_wake = self._enabled
        if should_wake:
            self._wakeup.set()

    def get_status(self) -> dict[str, Any]:
        """Return thread-safe Discord RPC state for Settings UI pill & diagnostics."""
        with self._lock:
            if not self._enabled:
                status = "disabled"
            elif self._is_valorant_running is not None and not self._valorant_running:
                status = "waiting_valorant"
            elif self._connected:
                status = "connected"
            else:
                status = "waiting_discord"
            return {
                "status": status,
                "enabled": self._enabled,
                "show_rank_score": self._show_rank_score,
                "connected": self._connected,
                "valorant_running": self._valorant_running if self._is_valorant_running is not None else True,
                "client_id_configured": bool(self.client_id),
                "presence_active": self._presence_active,
                "last_error": self._last_error,
            }

    def _wait_for_generation(self, target_gen: int, timeout: float) -> None:
        deadline = self._clock() + timeout
        with self._cond:
            while self._completed_gen < target_gen and not self._stop_event.is_set():
                rem = deadline - self._clock()
                if rem <= 0.0:
                    break
                self._cond.wait(timeout=rem)

    def _mark_generation_done(self, gen: int) -> None:
        with self._cond:
            if gen > self._completed_gen:
                self._completed_gen = gen
            self._cond.notify_all()

    def _update_match_timer_locked(self, live_data: dict[str, Any] | None) -> None:
        """Keep a single Unix start timestamp per active match without resetting on rounds."""
        if (
            not isinstance(live_data, dict)
            or str(live_data.get("source") or "") != "riot_local"
            or str(live_data.get("state") or "").upper() != "INGAME"
        ):
            self._active_match_key = ""
            self._active_match_start = None
            return

        match_id = str(live_data.get("match_id") or "").strip()
        if not match_id:
            map_name = _extract_valid_map_name(live_data)
            queue_id = str(live_data.get("queue_id") or "")
            match_id = f"live:{queue_id}:{map_name}"

        if match_id != self._active_match_key or self._active_match_start is None:
            self._active_match_key = match_id
            self._active_match_start = int(self._wall_clock())

    def _create_presence_client(self) -> Any:
        if self._presence_factory is not None:
            return self._presence_factory(self.client_id)
        if _AsteriaPresence is None:
            raise DiscordNotFound()
        return _AsteriaPresence(
            self.client_id,
            connection_timeout=5,
            response_timeout=5,
        )

    @staticmethod
    def _close_client_safe(rpc: Any) -> None:
        if rpc is None:
            return
        try:
            rpc.close()
        except Exception:
            pass
        finally:
            writer = getattr(rpc, "sock_writer", None)
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
            loop = getattr(rpc, "loop", None)
            if loop is not None and not getattr(loop, "is_closed", lambda: True)():
                try:
                    loop.close()
                except Exception:
                    pass

    def _disconnect_locked(self) -> None:
        rpc = self._rpc
        was_connected = self._connected
        self._rpc = None
        self._connected = False
        self._presence_active = False
        self._last_sent_payload = None
        self._last_update_at = 0.0
        self._presence_cleared = True

        if rpc is not None:
            if was_connected:
                try:
                    rpc.clear()
                except Exception:
                    pass
            self._close_client_safe(rpc)

    def _handle_ipc_error_locked(self, exc: Exception, *, fast_retry: bool = True) -> float:
        self._last_error = exc.__class__.__name__
        rpc = self._rpc
        was_connected = self._connected
        self._rpc = None
        self._connected = False
        self._presence_active = False
        self._last_sent_payload = None
        self._last_update_at = 0.0
        self._presence_cleared = True
        delay = min(self.reconnect_interval, RPC_FAST_RECONNECT_SECONDS) if (fast_retry and was_connected) else self.reconnect_interval
        self._next_reconnect_at = self._clock() + delay
        self._close_client_safe(rpc)
        return delay

    def _step_once(self) -> float:
        """Run one non-blocking state-machine cycle and return seconds to wait before next tick."""
        with self._lock:
            gen = self._requested_gen
            enabled = self._enabled
            show_rank_score = self._show_rank_score
            connected = self._connected
            force_reconnect = self._force_reconnect
            next_reconnect_at = self._next_reconnect_at
            has_live = self._has_live_snapshot
            last_live_push = self._last_live_push_at

        if not enabled:
            with self._lock:
                self._disconnect_locked()
                self._valorant_running = self._is_valorant_running is None
                self._last_error = ""
            self._mark_generation_done(gen)
            return 60.0

        if not self.client_id:
            with self._lock:
                self._disconnect_locked()
                self._last_error = "MissingClientID"
            self._mark_generation_done(gen)
            return self.reconnect_interval

        # Automatically shut down Discord RPC whenever Valorant itself is not open
        if self._is_valorant_running is not None:
            valorant_open = self._check_valorant_running()
            if not valorant_open:
                with self._lock:
                    self._valorant_running = False
                    self._consecutive_none_polls = 0
                    self._last_live_data = None
                    self._has_live_snapshot = False
                    self._active_match_key = ""
                    self._active_match_start = None
                    self._last_error = ""
                    self._next_reconnect_at = 0.0
                    self._disconnect_locked()
                self._mark_generation_done(gen)
                return self.valorant_poll_interval
            with self._lock:
                self._valorant_running = True

        now = self._clock()
        reconnect_sleep = (
            min(self.reconnect_interval, self.valorant_poll_interval)
            if self._is_valorant_running is not None
            else self.reconnect_interval
        )

        if not connected:
            if force_reconnect or now >= next_reconnect_at:
                with self._lock:
                    self._force_reconnect = False
                client = None
                try:
                    client = self._create_presence_client()
                    client.connect()
                except (
                    DiscordNotFound,
                    InvalidPipe,
                    PipeClosed,
                    PyPresenceException,
                    ConnectionError,
                    OSError,
                    TimeoutError,
                    RuntimeError,
                    ValueError,
                ) as exc:
                    self._close_client_safe(client)
                    with self._lock:
                        self._connected = False
                        self._presence_active = False
                        self._last_error = exc.__class__.__name__
                        self._next_reconnect_at = self._clock() + self.reconnect_interval
                    self._mark_generation_done(gen)
                    return reconnect_sleep
                except Exception as exc:
                    self._close_client_safe(client)
                    with self._lock:
                        self._connected = False
                        self._presence_active = False
                        self._last_error = exc.__class__.__name__
                        self._next_reconnect_at = self._clock() + self.reconnect_interval
                    self._mark_generation_done(gen)
                    return reconnect_sleep

                with self._lock:
                    if not self._enabled or self._stop_event.is_set():
                        self._close_client_safe(client)
                        self._mark_generation_done(gen)
                        return 1.0
                    self._rpc = client
                    self._connected = True
                    self._last_error = ""
                    self._last_sent_payload = None
                    self._presence_cleared = False
                    self._last_update_at = 0.0
                connected = True
            else:
                wait_reconnect = max(0.25, next_reconnect_at - now)
                if self._is_valorant_running is not None:
                    wait_reconnect = min(wait_reconnect, self.valorant_poll_interval)
                self._mark_generation_done(gen)
                return wait_reconnect

        # Pull fresh real Riot state in the background when UI is on another tab or occluded
        now = self._clock()
        if self._live_poller is not None and (not has_live or (now - last_live_push) >= self.background_poll_interval):
            poll_ok = True
            polled: dict[str, Any] | None = None
            try:
                polled = self._live_poller()
            except Exception:
                poll_ok = False
            if poll_ok:
                with self._lock:
                    self._ingest_live_snapshot_locked(
                        polled,
                        self._clock(),
                        valorant_alive=(True if self._is_valorant_running is not None else None),
                    )

        with self._lock:
            if not self._enabled or not self._connected or self._rpc is None:
                self._mark_generation_done(gen)
                return reconnect_sleep
            live_copy = dict(self._last_live_data) if isinstance(self._last_live_data, dict) else None
            show_rank_score = self._show_rank_score
            match_start_ts = self._active_match_start
            last_sent = dict(self._last_sent_payload) if isinstance(self._last_sent_payload, dict) else None
            was_cleared = self._presence_cleared
            last_update_at = self._last_update_at
            rpc = self._rpc

        desired = build_presence_payload(live_copy, show_rank_score, match_start_ts=match_start_ts)
        now = self._clock()
        poll_wait = self.background_poll_interval if self._live_poller is not None else 30.0
        if self._is_valorant_running is not None:
            poll_wait = min(poll_wait, self.valorant_poll_interval)

        if desired is None:
            if not was_cleared:
                try:
                    rpc.clear()
                    with self._lock:
                        self._presence_cleared = True
                        self._presence_active = False
                        self._last_sent_payload = None
                        self._last_update_at = 0.0
                        self._last_error = ""
                except Exception as exc:
                    with self._lock:
                        retry_delay = self._handle_ipc_error_locked(exc)
                    self._mark_generation_done(gen)
                    return retry_delay
            self._mark_generation_done(gen)
            return poll_wait

        # State diffing + periodic keepalive heartbeat (every 45s) so Discord never expires
        # an idle presence and broken pipes are detected & healed automatically.
        if desired == last_sent:
            if self.keepalive_interval > 0.0 and last_update_at > 0.0:
                keepalive_rem = self.keepalive_interval - (now - last_update_at)
                if keepalive_rem > 0.0:
                    self._mark_generation_done(gen)
                    return max(0.25, min(keepalive_rem, poll_wait))
                # Keepalive due -> fall through and refresh rpc.update(**desired)
            else:
                self._mark_generation_done(gen)
                return poll_wait

        # Enforce Discord's 15-second minimum cooldown between update() calls
        if last_update_at > 0.0:
            elapsed = now - last_update_at
            remaining = self.update_cooldown - elapsed
            if remaining > 0.0:
                self._mark_generation_done(gen)
                return max(0.2, min(remaining, poll_wait))

        try:
            rpc.update(**desired)
            with self._lock:
                self._last_sent_payload = dict(desired)
                self._presence_cleared = False
                self._presence_active = True
                self._last_update_at = self._clock()
                self._last_error = ""
        except Exception as exc:
            with self._lock:
                retry_delay = self._handle_ipc_error_locked(exc)
            self._mark_generation_done(gen)
            return retry_delay

        self._mark_generation_done(gen)
        if self.keepalive_interval > 0.0:
            return max(0.25, min(self.keepalive_interval, poll_wait))
        return poll_wait

    def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                self._wakeup.clear()
                wait_sec = self._step_once()
                if self._stop_event.is_set():
                    break
                self._wakeup.wait(timeout=max(0.1, wait_sec))
        finally:
            with self._lock:
                self._disconnect_locked()
