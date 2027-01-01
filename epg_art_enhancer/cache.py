"""The saved matches and the files beside them: reading, writing and clearing out what is no longer used"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict

logger = logging.getLogger(__name__)
DAY = 86400


class Entry(TypedDict):
    """One title's match, as saved in index.json"""
    title: str
    source: str  # 'search', or 'user' for a choice made on the artwork page
    checked: int
    tmdb: str | None  # 'tv/1234', 'movie/5678', 'tvmaze/9', or None: no picture
    matcher: NotRequired[int]
    name: NotRequired[str]
    year: NotRequired[str]
    poster_path: NotRequired[str | None]
    backdrop_path: NotRequired[str | None]
    clued: NotRequired[int]  # when the guide's clues were last weighed
    clues: NotRequired[str]
    variants: NotRequired[dict[str, str]]  # channel: reference
    last_used: NotRequired[int]
    refreshed: NotRequired[int]  # when the picture paths were last read from TMDB


@dataclass(frozen=True)
class Retention:
    """Days something unused is kept. A user's choices are kept for good."""
    matches: int = 180
    misses: int = 7  # titles without a match: looked up again if ever asked for
    files: int = 90  # pictures and details


class Store:
    def __init__(self, folder: Path):
        self.folder = folder
        self.path = folder / 'index.json'
        self.entries: dict[str, Entry] = {}
        self._lock = threading.Lock()
        self._taken = self._written = 0  # snapshots, so that an older one never overwrites a newer

    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        except OSError as error:
            logger.warning('Ignoring the artwork index %s: %s', self.path, error)
            return
        except ValueError:
            data = None
        if isinstance(data, dict):
            self.entries = {k: v for k, v in data.items() if isinstance(v, dict)}
            return
        aside = self.path.with_name(self.path.name + '.damaged')  # it can hold the user's choices: never write over it
        os.replace(self.path, aside)
        logger.warning('The artwork index is damaged. It was moved to %s, and a new one is made', aside)

    def _snapshot(self) -> tuple[int, dict]:
        self._taken += 1
        return self._taken, {key: dict(entry) for key, entry in self.entries.items()}

    def _write(self, number: int, entries: dict) -> None:
        with self._lock:
            if number < self._written:
                return
            self.folder.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps(entries, indent=1, sort_keys=True), encoding='utf-8')
            os.replace(temporary, self.path)
            self._written = number

    def save(self) -> None:
        self._write(*self._snapshot())

    async def save_in_background(self) -> None:
        """As save, without holding up other requests while it is written"""
        await asyncio.to_thread(self._write, *self._snapshot())

    def use(self, key: str, now: float) -> None:
        """Note that a title was wanted, to the nearest day"""
        entry = self.entries.get(key)
        if entry is not None and now - entry.get('last_used', 0) >= DAY:
            entry['last_used'] = int(now)

    def clear_entries(self, wanted: set[str], keep: Retention, now: float) -> int:
        """Drop automatic matches unused for too long, and variants no title refers to"""
        dropped = []
        for key, entry in self.entries.items():
            title, _, reference = key.partition('|')
            if reference:
                if reference not in (self.entries.get(title, {}).get('variants') or {}).values():
                    dropped.append(key)
                continue
            if key in wanted:
                self.use(key, now)
            last = entry.setdefault('last_used', int(now))  # one saved before this was noted starts now
            days = keep.matches if entry.get('tmdb') else keep.misses
            if entry.get('source') != 'user' and key not in wanted and now - last > days * DAY:
                dropped.append(key)
        for key in dropped:
            del self.entries[key]
        return len(dropped)


def touch(file: Path, clock: Callable = time.time) -> None:
    """Note that a file was used, to the nearest week (a newer time makes players fetch it again)"""
    try:
        if clock() - file.stat().st_mtime > 7 * DAY:
            os.utime(file, (clock(), clock()))
    except OSError:
        pass


def clear_files(folder: Path, days: int, now: float) -> int:
    """Delete pictures, details and part downloads unused for too long"""
    dropped = 0
    for file in folder.glob('*'):
        if file.name == 'index.json' or file.suffix not in ('.jpg', '.jpeg', '.png', '.webp', '.json', '.part', '.tmp'):
            continue
        try:
            if now - file.stat().st_mtime > days * DAY:
                file.unlink()
                dropped += 1
        except OSError as error:
            logger.warning('Could not delete %s: %s', file.name, error)
    return dropped
