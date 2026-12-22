"""Starts the daemon at login through a macOS LaunchAgent, and restarts it if it dies.

Once installed, launchd owns the daemon: `daemon start`, `stop` and `restart` go
through it. A LaunchAgent serves one cache directory, recorded in its environment;
a process pointed at another one (TICKER_WATCH_CACHE_DIR) leaves it alone.
"""

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

from ticker_watch.cache import cache_dir_path, log_file_path
from ticker_watch.config import config_dir_path

LABEL = "com.ticker-watch.daemon"
UNLOAD_TIMEOUT_SECONDS = 5.0


class AutostartError(RuntimeError):
    pass


def is_supported() -> bool:
    return sys.platform == "darwin"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def is_installed() -> bool:
    """True when a LaunchAgent runs the daemon for the cache directory in use."""
    if not is_supported():
        return False
    try:
        data = plistlib.loads(plist_path().read_bytes())
        return data["EnvironmentVariables"]["TICKER_WATCH_CACHE_DIR"] == _absolute(cache_dir_path())
    except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        return False


def write_plist() -> Path:
    log = _absolute(log_file_path())
    data = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-m", "ticker_watch.cli", "daemon", "run"],
        "EnvironmentVariables": {
            "TICKER_WATCH_CONFIG_DIR": _absolute(config_dir_path()),
            "TICKER_WATCH_CACHE_DIR": _absolute(cache_dir_path()),
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }
    cache_dir_path().mkdir(parents=True, exist_ok=True)
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(data))
    return path


def remove_plist() -> None:
    plist_path().unlink(missing_ok=True)


def is_loaded() -> bool:
    return _launchctl("print", _target()).returncode == 0


def load() -> None:
    """Have launchd start the daemon now."""
    if is_loaded():
        result = _launchctl("kickstart", _target())
    else:
        result = _launchctl("bootstrap", _domain(), str(plist_path()))
    if result.returncode != 0:
        raise AutostartError((result.stderr or result.stdout).strip() or "launchctl failed")


def unload() -> bool:
    """Stop the daemon and keep launchd from restarting it until the next login. False if it was not loaded."""
    if not is_loaded():
        return False
    _launchctl("bootout", _target())
    # launchd finishes this in the background, and refuses to load again before it has.
    deadline = time.monotonic() + UNLOAD_TIMEOUT_SECONDS
    while is_loaded():
        if time.monotonic() >= deadline:
            raise AutostartError("launchd did not stop the daemon")
        time.sleep(0.1)
    return True


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _target() -> str:
    return f"{_domain()}/{LABEL}"


def _absolute(path: Path) -> str:
    return str(path.expanduser().absolute())


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AutostartError(f"launchctl: {exc}") from exc
