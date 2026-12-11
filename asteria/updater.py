"""GitHub Releases Auto-Updater for Asteria Tracker (single-EXE Windows safe).

Design & safety guarantees:
- Checks official GitHub Releases API (https://api.github.com/repos/<owner>/<repo>/releases/latest)
  on a background daemon thread without ever blocking WebView2 or Riot Client polling.
- Strict HTTPS host allowlist for release asset downloads (github.com / githubusercontent.com).
- Streams download with live progress tracking and verifies PE header ('MZ'), file size,
  and SHA-256 digest when provided by GitHub Releases before staging any binary.
- When running as a frozen PyInstaller one-file executable on Windows, launches a detached
  windowless self-deleting swap script with a sanitized environment (stripping _PYI_* and
  _MEIPASS* variables so the relaunched .exe unpacks cleanly), backs up the current .exe
  for rollback safety, replaces it atomically, and relaunches Asteria Tracker.
- Never overwrites python.exe when running from source (reports can_self_update=False).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests

from . import APP_NAME, GITHUB_RELEASES_URL, GITHUB_REPO, __version__
from .config import get_app_data_dir

ALLOWED_DOWNLOAD_HOSTS: frozenset[str] = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
})

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_VERSION_RE = re.compile(r"^\s*v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.\-]+))?(?:\+[0-9A-Za-z.\-]+)?\s*$")
_MIN_VALID_EXE_BYTES = 1_000_000


def parse_version(raw: str | None) -> tuple[tuple[int, ...], int, str]:
    """Parse a semantic/tag version string into a comparable tuple.

    Returns (numeric_parts, is_stable_flag, prerelease_str) where stable releases (1)
    sort strictly higher than prereleases (0) of the same numeric version.
    """
    text = str(raw or "").strip()
    m = _VERSION_RE.match(text)
    if not m:
        return (0, 0, 0), 0, ""
    nums = tuple(int(p) for p in m.group(1).split("."))
    pre = str(m.group(2) or "").strip().lower()
    is_stable = 0 if pre else 1
    return nums, is_stable, pre


def normalize_version_str(raw: str | None) -> str:
    text = str(raw or "").strip()
    if text.lower().startswith("v") and len(text) > 1 and text[1].isdigit():
        return text[1:]
    return text or "0.0.0"


def is_newer_version(candidate: str | None, current: str | None) -> bool:
    """Return True strictly when candidate version is newer than current version."""
    c_nums, c_stable, c_pre = parse_version(candidate)
    cur_nums, cur_stable, cur_pre = parse_version(current)

    max_len = max(len(c_nums), len(cur_nums))
    c_pad = c_nums + (0,) * (max_len - len(c_nums))
    cur_pad = cur_nums + (0,) * (max_len - len(cur_nums))

    if c_pad != cur_pad:
        return c_pad > cur_pad
    if c_stable != cur_stable:
        return c_stable > cur_stable
    if c_pre != cur_pre:
        return c_pre > cur_pre
    return False


def is_allowed_download_url(url: str | None) -> bool:
    """Verify release download URL uses HTTPS and an official GitHub download host."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_DOWNLOAD_HOSTS


def select_release_exe_asset(assets: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """Pick AsteriaTracker.exe (or fallback single .exe) from a GitHub release's assets."""
    if not isinstance(assets, list):
        return None
    exact: dict[str, Any] | None = None
    fallback_exe: dict[str, Any] | None = None
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("browser_download_url") or "").strip()
        if not name or not is_allowed_download_url(url):
            continue
        low = name.lower()
        if low == "asteriatracker.exe":
            exact = item
            break
        if low.endswith(".exe") and fallback_exe is None:
            fallback_exe = item
    return exact or fallback_exe


def extract_sha256_digest(asset: dict[str, Any] | None) -> str:
    """Extract lowercase 64-char SHA-256 hex digest from GitHub's asset.digest field if present."""
    if not isinstance(asset, dict):
        return ""
    raw = str(asset.get("digest") or "").strip().lower()
    if raw.startswith("sha256:"):
        raw = raw.split(":", 1)[1].strip()
    if len(raw) == 64 and all(ch in "0123456789abcdef" for ch in raw):
        return raw
    return ""


def sanitize_child_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Remove PyInstaller one-file internal env vars so a relaunched .exe unpacks freshly."""
    src = dict(os.environ if base_env is None else base_env)
    for key in list(src.keys()):
        upper = key.upper()
        if upper.startswith("_PYI_") or upper.startswith("_MEIPASS"):
            src.pop(key, None)
    return src


def _escape_cmd_value(value: str) -> str:
    """Escape percent signs so batch variable expansion cannot mangle file paths."""
    return str(value).replace("%", "%%")


def _query_process_image_path(pid: int) -> str:
    """Return full Win32 executable path for a PID, or empty string if unavailable."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ""


def _detect_pyinstaller_bootloader_pid(current_exe: Path) -> int:
    """Return parent PID when running under PyInstaller's one-file bootloader wrapper."""
    if sys.platform != "win32":
        return 0
    try:
        ppid = int(os.getppid())
        if ppid <= 0 or ppid == os.getpid():
            return 0
        parent_img = _query_process_image_path(ppid)
        if not parent_img:
            return 0
        if os.path.normcase(str(Path(parent_img).resolve())) == os.path.normcase(str(current_exe.resolve())):
            return ppid
    except Exception:
        pass
    return 0


def build_windows_update_script(
    current_exe: Path,
    staged_exe: Path,
    *,
    parent_pid: int,
    bootloader_pid: int = 0,
    log_path: Path | None = None,
) -> str:
    """Generate a resilient, rollback-safe, self-deleting Windows .cmd swap script."""
    resolved_target = current_exe.resolve()
    resolved_staged = staged_exe.resolve()
    target = _escape_cmd_value(str(resolved_target))
    target_dir = _escape_cmd_value(str(resolved_target.parent))
    staged = _escape_cmd_value(str(resolved_staged))
    backup = _escape_cmd_value(f"{resolved_target}.old")
    update_log = _escape_cmd_value(str((log_path or (resolved_staged.parent / "last_update_error.log")).resolve()))
    pid = max(0, int(parent_pid))
    boot_pid = max(0, int(bootloader_pid))
    if boot_pid == pid:
        boot_pid = 0
    return (
        "@echo off\r\n"
        "chcp 65001 >nul 2>&1\r\n"
        "setlocal EnableExtensions\r\n"
        f'set "TARGET={target}"\r\n'
        f'set "TARGET_DIR={target_dir}"\r\n'
        f'set "STAGED={staged}"\r\n'
        f'set "BACKUP={backup}"\r\n'
        f'set "UPDATE_LOG={update_log}"\r\n'
        'set "_PYI_APPLICATION_HOME_DIR="\r\n'
        'set "_PYI_ARCHIVE_FILE="\r\n'
        'set "_PYI_PARENT_PROCESS_LEVEL="\r\n'
        'set "_PYI_SPLASH_IPC="\r\n'
        'set "_MEIPASS="\r\n'
        'set "_MEIPASS2="\r\n'
        'set "PYINSTALLER_RESET_ENVIRONMENT=1"\r\n'
        f"set TARGET_PID={pid}\r\n"
        f"set BOOTLOADER_PID={boot_pid}\r\n"
        "set /a TRIES=0\r\n"
        "\r\n"
        ":wait_exit\r\n"
        "if %TARGET_PID% GTR 0 (\r\n"
        '  "%SystemRoot%\\System32\\tasklist.exe" /FI "PID eq %TARGET_PID%" /NH 2>nul | "%SystemRoot%\\System32\\find.exe" /I "%TARGET_PID%" >nul\r\n'
        "  if not errorlevel 1 (\r\n"
        "    set /a TRIES+=1\r\n"
        "    if %TRIES% GEQ 40 goto do_swap\r\n"
        '    "%SystemRoot%\\System32\\ping.exe" -n 2 127.0.0.1 >nul\r\n'
        "    goto wait_exit\r\n"
        "  )\r\n"
        ")\r\n"
        "if %BOOTLOADER_PID% GTR 0 (\r\n"
        '  "%SystemRoot%\\System32\\tasklist.exe" /FI "PID eq %BOOTLOADER_PID%" /NH 2>nul | "%SystemRoot%\\System32\\find.exe" /I "%BOOTLOADER_PID%" >nul\r\n'
        "  if not errorlevel 1 (\r\n"
        "    set /a TRIES+=1\r\n"
        "    if %TRIES% GEQ 40 goto do_swap\r\n"
        '    "%SystemRoot%\\System32\\ping.exe" -n 2 127.0.0.1 >nul\r\n'
        "    goto wait_exit\r\n"
        "  )\r\n"
        ")\r\n"
        "\r\n"
        ":do_swap\r\n"
        "set /a SWAP_TRIES=0\r\n"
        ":swap_loop\r\n"
        'if exist "%BACKUP%" del /f /q "%BACKUP%" >nul 2>&1\r\n'
        'if exist "%TARGET%" move /y "%TARGET%" "%BACKUP%" >nul 2>&1\r\n'
        'if exist "%TARGET%" (\r\n'
        "  set /a SWAP_TRIES+=1\r\n"
        "  if %SWAP_TRIES% GEQ 30 goto fail_restore\r\n"
        '  "%SystemRoot%\\System32\\ping.exe" -n 2 127.0.0.1 >nul\r\n'
        "  goto swap_loop\r\n"
        ")\r\n"
        'move /y "%STAGED%" "%TARGET%" >nul 2>&1\r\n'
        "if errorlevel 1 (\r\n"
        '  copy /y "%STAGED%" "%TARGET%" >nul 2>&1\r\n'
        "  if errorlevel 1 goto fail_restore\r\n"
        '  del /f /q "%STAGED%" >nul 2>&1\r\n'
        ")\r\n"
        'if not exist "%TARGET%" goto fail_restore\r\n'
        'if exist "%BACKUP%" del /f /q "%BACKUP%" >nul 2>&1\r\n'
        'if exist "%UPDATE_LOG%" del /f /q "%UPDATE_LOG%" >nul 2>&1\r\n'
        'cd /d "%TARGET_DIR%" >nul 2>&1\r\n'
        'set "ASTERIA_FORCE_SHOW=1"\r\n'
        'start "" "%TARGET%"\r\n'
        '(goto) 2>nul & del /f /q "%~f0" >nul 2>&1\r\n'
        "\r\n"
        ":fail_restore\r\n"
        '> "%UPDATE_LOG%" echo Update swap failed.\r\n'
        'if not exist "%TARGET%" if exist "%BACKUP%" move /y "%BACKUP%" "%TARGET%" >nul 2>&1\r\n'
        'cd /d "%TARGET_DIR%" >nul 2>&1\r\n'
        'set "ASTERIA_FORCE_SHOW=1"\r\n'
        'if exist "%TARGET%" start "" "%TARGET%"\r\n'
        '(goto) 2>nul & del /f /q "%~f0" >nul 2>&1\r\n'
    )


def _has_write_permission(directory: Path) -> bool:
    probe = directory / f".asteria_write_probe_{os.getpid()}.tmp"
    try:
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        return False


class UpdateManager:
    """Thread-safe GitHub Releases auto-updater controller for Asteria Tracker."""

    def __init__(
        self,
        *,
        repo: str = GITHUB_REPO,
        current_version: str = __version__,
        auto_check: bool = True,
        updates_dir: Path | str | None = None,
        is_frozen: bool | None = None,
        current_executable: Path | str | None = None,
        http_session: Any | None = None,
        on_request_exit: Callable[[], None] | None = None,
        min_valid_exe_bytes: int = _MIN_VALID_EXE_BYTES,
    ) -> None:
        self._repo = str(repo or GITHUB_REPO).strip()
        self._current_version = normalize_version_str(current_version)
        self._auto_check = bool(auto_check)
        self._updates_dir = Path(updates_dir) if updates_dir is not None else (get_app_data_dir() / "updates")
        self._is_frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
        self._current_exe = Path(current_executable or sys.executable).resolve()
        self._session = http_session or requests.Session()
        self._on_request_exit = on_request_exit
        self._min_valid_exe_bytes = max(16, int(min_valid_exe_bytes))

        self._lock = threading.RLock()
        self._status = "idle"
        self._latest_version = ""
        self._release_name = ""
        self._release_notes = ""
        self._release_url = f"https://github.com/{self._repo}/releases"
        self._published_at = ""
        self._asset_name = ""
        self._asset_size = 0
        self._asset_sha256 = ""
        self._download_url = ""
        self._downloaded_bytes = 0
        self._total_bytes = 0
        self._progress_pct = 0
        self._staged_path = ""
        self._error = ""
        self._last_checked_at = 0.0
        self._check_thread: threading.Thread | None = None
        self._download_thread: threading.Thread | None = None
        self._startup_timer: threading.Timer | None = None
        self._stopped = False

    def set_exit_handler(self, handler: Callable[[], None] | None) -> None:
        with self._lock:
            self._on_request_exit = handler

    def configure(self, *, auto_check: bool | None = None) -> dict[str, Any]:
        with self._lock:
            if auto_check is not None:
                self._auto_check = bool(auto_check)
        return self.get_status()

    def cleanup_old_artifacts(self) -> None:
        """Remove leftover update scripts, partial downloads, and old backups on boot."""
        try:
            if self._updates_dir.is_dir():
                for child in self._updates_dir.iterdir():
                    if child.is_file() and child.suffix.lower() in (".part", ".cmd", ".old", ".exe"):
                        try:
                            child.unlink()
                        except OSError:
                            pass
            if self._is_frozen:
                old_backup = Path(f"{self._current_exe}.old")
                if old_backup.is_file():
                    try:
                        old_backup.unlink()
                    except OSError:
                        pass
        except OSError:
            pass

    def start_background_check(self, delay_seconds: float = 3.5) -> None:
        """Clean up old update artifacts and optionally schedule one silent GitHub check."""
        self.cleanup_old_artifacts()
        with self._lock:
            if not self._auto_check or self._stopped:
                return
            if self._startup_timer is not None:
                return
            delay = max(0.0, float(delay_seconds))
            timer = threading.Timer(delay, self._run_startup_check)
            timer.daemon = True
            timer.name = "AsteriaUpdateStartupTimer"
            self._startup_timer = timer
            timer.start()

    def _run_startup_check(self) -> None:
        with self._lock:
            self._startup_timer = None
            if not self._auto_check or self._stopped:
                return
        self.check_for_updates(async_run=True, silent=True)

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            timer = self._startup_timer
            self._startup_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            update_available = bool(
                self._latest_version and is_newer_version(self._latest_version, self._current_version)
            )
            return {
                "status": self._status,
                "repo": self._repo,
                "current_version": self._current_version,
                "latest_version": self._latest_version,
                "update_available": update_available,
                "release_name": self._release_name,
                "release_notes": self._release_notes,
                "release_url": self._release_url,
                "published_at": self._published_at,
                "asset_name": self._asset_name,
                "asset_size": self._asset_size,
                "asset_sha256": self._asset_sha256,
                "download_url": self._download_url,
                "downloaded_bytes": self._downloaded_bytes,
                "total_bytes": self._total_bytes,
                "progress_pct": self._progress_pct,
                "staged_path": self._staged_path,
                "can_self_update": self._is_frozen and sys.platform == "win32",
                "auto_check_updates": self._auto_check,
                "error": self._error,
                "last_checked_at": self._last_checked_at,
            }

    def check_for_updates(self, *, async_run: bool = True, silent: bool = False) -> dict[str, Any]:
        """Query GitHub Releases latest endpoint without blocking UI."""
        with self._lock:
            if self._status in ("checking", "downloading", "installing"):
                return self.get_status()
            if self._status == "ready" and self._staged_path and Path(self._staged_path).is_file():
                # Keep already-downloaded verified update unless explicitly refreshed after error
                if silent:
                    return self.get_status()
            self._status = "checking"
            self._error = ""

        if async_run:
            t = threading.Thread(
                target=self._do_check_sync,
                kwargs={"silent": silent},
                daemon=True,
                name="AsteriaUpdateCheck",
            )
            with self._lock:
                self._check_thread = t
            t.start()
            return self.get_status()

        return self._do_check_sync(silent=silent)

    def _do_check_sync(self, *, silent: bool = False) -> dict[str, Any]:
        api_url = f"https://api.github.com/repos/{self._repo}/releases/latest"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"AsteriaTracker/{self._current_version}",
        }
        try:
            resp = self._session.get(api_url, headers=headers, timeout=10)
            if resp.status_code == 404:
                with self._lock:
                    self._status = "up_to_date"
                    self._latest_version = self._current_version
                    self._last_checked_at = time.time()
                    self._error = ""
                return self.get_status()
            if resp.status_code == 403:
                raise RuntimeError("Límite temporal de GitHub API alcanzado; intenta en unos minutos.")
            if resp.status_code >= 400:
                raise RuntimeError(f"GitHub respondió HTTP {resp.status_code}")

            data = resp.json()
            if not isinstance(data, dict):
                raise RuntimeError("Respuesta inválida de GitHub Releases")

            if data.get("draft") or data.get("prerelease"):
                with self._lock:
                    self._status = "up_to_date"
                    self._last_checked_at = time.time()
                    self._error = ""
                return self.get_status()

            tag_name = str(data.get("tag_name") or "").strip()
            latest_ver = normalize_version_str(tag_name)
            release_name = str(data.get("name") or tag_name or f"v{latest_ver}").strip()
            release_notes = str(data.get("body") or "").strip()
            release_url = str(data.get("html_url") or GITHUB_RELEASES_URL).strip()
            published_at = str(data.get("published_at") or "").strip()
            asset = select_release_exe_asset(data.get("assets"))

            newer = is_newer_version(latest_ver, self._current_version)
            with self._lock:
                self._latest_version = latest_ver
                self._release_name = release_name
                self._release_notes = release_notes
                self._release_url = release_url
                self._published_at = published_at
                self._last_checked_at = time.time()
                self._error = ""

                if asset is not None:
                    self._asset_name = str(asset.get("name") or "AsteriaTracker.exe")
                    self._asset_size = int(asset.get("size") or 0)
                    self._asset_sha256 = extract_sha256_digest(asset)
                    self._download_url = str(asset.get("browser_download_url") or "")
                else:
                    self._asset_name = ""
                    self._asset_size = 0
                    self._asset_sha256 = ""
                    self._download_url = ""

                if newer:
                    # Reuse staged file if we already downloaded & verified this exact version
                    expected_stage = self._updates_dir / f"AsteriaTracker-{latest_ver}.exe"
                    if self._staged_path and Path(self._staged_path) == expected_stage and expected_stage.is_file():
                        self._status = "ready"
                        self._progress_pct = 100
                    else:
                        self._status = "available"
                        self._staged_path = ""
                        self._downloaded_bytes = 0
                        self._total_bytes = self._asset_size
                        self._progress_pct = 0
                else:
                    self._status = "up_to_date"
                    self._staged_path = ""
                    self._downloaded_bytes = 0
                    self._total_bytes = 0
                    self._progress_pct = 0

            return self.get_status()
        except Exception as exc:
            with self._lock:
                self._last_checked_at = time.time()
                if silent:
                    # Keep startup silent if offline
                    self._status = "idle"
                    self._error = ""
                else:
                    self._status = "error"
                    self._error = str(exc) or "No se pudo consultar GitHub Releases."
            return self.get_status()

    def download_update(self, *, async_run: bool = True) -> dict[str, Any]:
        """Stream and cryptographically verify the latest release .exe in the background."""
        with self._lock:
            if self._status in ("downloading", "installing"):
                return self.get_status()
            if self._status == "ready" and self._staged_path and Path(self._staged_path).is_file():
                return self.get_status()
            if not self._latest_version or not is_newer_version(self._latest_version, self._current_version):
                return self.get_status()
            if not is_allowed_download_url(self._download_url):
                self._status = "error"
                self._error = "Esta versión no incluye un ejecutable AsteriaTracker.exe válido en GitHub."
                return self.get_status()

            self._status = "downloading"
            self._error = ""
            self._downloaded_bytes = 0
            self._total_bytes = self._asset_size
            self._progress_pct = 0
            self._staged_path = ""

        if async_run:
            t = threading.Thread(
                target=self._do_download_sync,
                daemon=True,
                name="AsteriaUpdateDownload",
            )
            with self._lock:
                self._download_thread = t
            t.start()
            return self.get_status()

        return self._do_download_sync()

    def _do_download_sync(self) -> dict[str, Any]:
        with self._lock:
            url = self._download_url
            target_ver = self._latest_version
            expected_size = self._asset_size
            expected_sha256 = self._asset_sha256

        self._updates_dir.mkdir(parents=True, exist_ok=True)
        final_path = self._updates_dir / f"AsteriaTracker-{target_ver}.exe"
        part_path = self._updates_dir / f"AsteriaTracker-{target_ver}.exe.part"

        try:
            headers = {"User-Agent": f"AsteriaTracker/{self._current_version}"}
            with self._session.get(url, headers=headers, stream=True, timeout=(10, 60), allow_redirects=True) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"Error al descargar actualización (HTTP {resp.status_code})")
                # Ensure redirects stayed on allowed GitHub hosts
                final_url = str(getattr(resp, "url", "") or url)
                if not is_allowed_download_url(final_url):
                    raise RuntimeError("Destino de descarga no autorizado.")

                content_len = 0
                try:
                    content_len = int(resp.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    content_len = 0
                total = content_len or expected_size
                with self._lock:
                    self._total_bytes = total

                hasher = hashlib.sha256()
                downloaded = 0
                first_chunk_checked = False
                with part_path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        if not first_chunk_checked:
                            first_chunk_checked = True
                            if len(chunk) < 2 or chunk[:2] != b"MZ":
                                raise RuntimeError("El archivo descargado no es un ejecutable de Windows válido.")
                        fh.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        pct = int(min(99, round((downloaded / total) * 100))) if total > 0 else 0
                        with self._lock:
                            self._downloaded_bytes = downloaded
                            self._progress_pct = pct

            if downloaded < self._min_valid_exe_bytes:
                raise RuntimeError("La descarga quedó incompleta o el ejecutable es demasiado pequeño.")
            if expected_size > 0 and downloaded != expected_size:
                raise RuntimeError("El tamaño del archivo descargado no coincide con GitHub Releases.")
            if expected_sha256:
                actual_sha = hasher.hexdigest().lower()
                if actual_sha != expected_sha256.lower():
                    raise RuntimeError("La verificación SHA-256 falló; descarga descartada por seguridad.")

            part_path.replace(final_path)
            with self._lock:
                self._staged_path = str(final_path.resolve())
                self._downloaded_bytes = downloaded
                self._total_bytes = total or downloaded
                self._progress_pct = 100
                self._status = "ready"
                self._error = ""
            return self.get_status()
        except Exception as exc:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            with self._lock:
                self._status = "error"
                self._error = str(exc) or "Error al descargar la actualización."
                self._staged_path = ""
                self._progress_pct = 0
            return self.get_status()

    def install_and_restart(self) -> dict[str, Any]:
        """Apply the staged .exe update and restart Asteria Tracker cleanly."""
        with self._lock:
            staged_str = self._staged_path
            release_url = self._release_url
            exit_cb = self._on_request_exit

        staged = Path(staged_str) if staged_str else None
        if staged is None or not staged.is_file():
            with self._lock:
                self._status = "error"
                self._error = "No hay una actualización descargada lista para instalar."
            return {"ok": False, "update": self.get_status()}

        # In development / Python source mode, never overwrite python.exe — open folder instead
        if not self._is_frozen or sys.platform != "win32":
            try:
                if sys.platform == "win32":
                    subprocess.Popen(["explorer", "/select,", str(staged)])
                else:
                    webbrowser.open(release_url)
            except Exception:
                pass
            return {
                "ok": True,
                "mode": "source_open_folder",
                "staged_path": str(staged),
                "update": self.get_status(),
            }

        # Frozen Windows .exe mode: write rollback-safe swap .cmd and launch windowless
        script_path = self._updates_dir / "apply_update.cmd"
        try:
            self._updates_dir.mkdir(parents=True, exist_ok=True)
            bootloader_pid = _detect_pyinstaller_bootloader_pid(self._current_exe)
            script_text = build_windows_update_script(
                self._current_exe,
                staged,
                parent_pid=os.getpid(),
                bootloader_pid=bootloader_pid,
                log_path=self._updates_dir / "last_update_error.log",
            )
            script_path.write_text(script_text, encoding="utf-8")

            clean_env = sanitize_child_env()
            can_write = _has_write_permission(self._current_exe.parent)

            if can_write:
                # Never combine DETACHED_PROCESS with CREATE_NO_WINDOW: on console=False GUI apps
                # DETACHED_PROCESS strips console/std handles and breaks cmd.exe pipes immediately.
                subprocess.Popen(
                    ["cmd.exe", "/d", "/c", "call", f".\\{script_path.name}"],
                    cwd=str(self._updates_dir),
                    env=clean_env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
                )
            else:
                # Elevate via UAC when AsteriaTracker.exe lives in a protected folder like Program Files
                ret = int(
                    ctypes.windll.shell32.ShellExecuteW(
                        None,
                        "runas",
                        "cmd.exe",
                        f'/d /c call "{script_path}"',
                        str(self._updates_dir),
                        0,  # SW_HIDE
                    )
                )
                if ret <= 32:
                    raise RuntimeError("Se canceló el permiso de administrador para reemplazar el ejecutable.")

            with self._lock:
                self._status = "installing"
                self._error = ""

            if exit_cb is not None:
                def _request_exit() -> None:
                    try:
                        exit_cb()
                    except Exception:
                        pass

                t_exit = threading.Timer(0.25, _request_exit)
                t_exit.daemon = True
                t_exit.name = "AsteriaUpdateExit"
                t_exit.start()

            return {"ok": True, "mode": "self_replace", "update": self.get_status()}
        except Exception as exc:
            try:
                script_path.unlink(missing_ok=True)
            except OSError:
                pass
            with self._lock:
                self._status = "error"
                self._error = str(exc) or "No se pudo iniciar el instalador de actualización."
            return {"ok": False, "update": self.get_status()}

    def open_release_page(self) -> bool:
        with self._lock:
            url = self._release_url or GITHUB_RELEASES_URL
        try:
            return bool(webbrowser.open(url))
        except Exception:
            return False
