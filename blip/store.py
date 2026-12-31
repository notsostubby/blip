"""Where blip keeps things on disk, and a small store for downloaded data.

Nothing is kept in the project folder: settings go in the user's config directory and
downloaded data in the user's data directory.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Awaitable, Callable

import httpx


class UpstreamError(Exception):
    """A data service answered, but not with what was asked for."""


# What can go wrong fetching or storing data without it being a bug.
FETCH_ERRORS = (httpx.HTTPError, UpstreamError, ValueError, OSError)


def _base(windows_var: str, xdg_var: str, unix_default: str) -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get(windows_var) or Path.home() / "AppData")
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get(xdg_var) or Path.home() / unix_default)


def config_dir(app: str = "blip") -> Path:
    """~/.config/blip on Linux."""
    return _base("APPDATA", "XDG_CONFIG_HOME", ".config") / app


def data_dir() -> Path:
    """~/.local/share/blip on Linux."""
    return _base("LOCALAPPDATA", "XDG_DATA_HOME", ".local/share") / "blip"


def is_fresh(path: Path, lifetime_days: float) -> bool:
    return time.time() - path.stat().st_mtime < lifetime_days * 86400


async def stored_list(file_name: str, lifetime_days: float,
                      fetch: Callable[[], Awaitable[list]]) -> tuple[list, bool]:
    """A list kept as a JSON file and reused across runs.

    A copy older than the lifetime is fetched again, but stays in use if that fails.
    Returns the data and whether it is current (False = an out-of-date copy used as a fallback).
    """
    path = data_dir() / file_name
    stored = None
    if path.exists():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            stored = None                      # unreadable copy: fetch again
        if isinstance(stored, list) and is_fresh(path, lifetime_days):
            return stored, True
        if not isinstance(stored, list):
            stored = None

    try:
        fresh = await fetch()
    except FETCH_ERRORS:
        if stored is None:
            raise
        return stored, False

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fresh, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return fresh, True
