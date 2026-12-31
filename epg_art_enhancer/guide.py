"""Building the guide: merge the feeds, match the titles, fix the pictures"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode

from epg_art_enhancer import clues as guide_clues
from epg_art_enhancer import feeds, pictures
from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.matching import Hint, normalise

log = logging.getLogger(__name__)
# the guide is unhealthy with less of the main feed than this still to come
MIN_COVER_SECONDS = 3 * 3600
MAX_GUIDE_AGE_SECONDS = 2 * feeds.DAY


class Guide:
    def __init__(self, folder: Path, source: str, public_url: str, artwork: Artwork | None,
                 iptv: str = '', retrieve: Callable = feeds.fetch, check: Callable = pictures.picture_works):
        self.path = folder / 'guide.xml'
        self.folder, self.source, self.iptv = folder, source, iptv
        self.public_url, self.artwork, self.retrieve = public_url.rstrip('/'), artwork, retrieve
        self.checker = pictures.Checker(folder / 'pictures.json', check)
        self.clues: dict[str, guide_clues.TitleClues] = {}
        self.status_path = folder / 'status.json'
        self.status: dict = self._last_status()
        self._cached: dict[str, bool] = {}
        self.hours: float = 0  # how often it is rebuilt

    def hint(self, title: str) -> Hint | None:
        found = self.clues.get(normalise(title))
        return found.hint if found else None

    def age(self) -> float | None:
        try:
            return time.time() - self.path.stat().st_mtime
        except OSError:
            return None

    def _last_status(self) -> dict:
        try:
            status = json.loads(self.status_path.read_text())
        except (OSError, ValueError):
            return {}
        return status if isinstance(status, dict) else {}

    def health(self) -> dict:
        """The last build's counts, with how fresh the guide and its feed are. Unhealthy: no recent guide, or
        hardly any listings still to come. Degraded: built, but without something it should have had."""
        if not self.source:  # artwork only: there is no guide to go stale
            return {'healthy': True, 'degraded': False, 'guide': False, **(self.artwork.counts() if self.artwork else {})}
        now, age = time.time(), self.age()
        covered = self.status.get('covered_until')
        try:
            source_age = int(now - (self.folder / 'source.xml').stat().st_mtime)  # written only when read anew
        except OSError:
            source_age = None
        healthy = (age is not None and age < MAX_GUIDE_AGE_SECONDS
                   and (covered is None or covered - now > MIN_COVER_SECONDS))
        degraded = any(self.status.get(k) for k in ('using_cached_source', 'iptv_problem', 'artwork_problem'))
        return dict(self.status, healthy=healthy, degraded=degraded, age_seconds=None if age is None else int(age),
                    source_age_seconds=source_age,
                    future_coverage_hours=None if covered is None else max(0, int((covered - now) // 3600)))

    def _merge(self) -> tuple[ET.Element, int]:
        cached = self._cached = {'using_cached_source': False, 'iptv_problem': False}
        tree = feeds.read(self.source, self.folder / 'source.xml', self.retrieve,
                          lambda: cached.update(using_cached_source=True))
        self._covered = feeds.covered_until(tree)  # of the main feed alone
        if self.iptv:
            try:
                iptv = feeds.read(self.iptv, self.folder / 'iptv.xml', self.retrieve,
                                  lambda: cached.update(iptv_problem=True))
                feeds.add_iptv(tree, iptv, time.time())
            except (OSError, ValueError, ET.ParseError) as error:  # the main guide still goes out
                log.warning('No IPTV listings: %s: %s', type(error).__name__, error)
                cached['iptv_problem'] = True
        return tree, feeds.number_episodes(tree)  # first, so that titles are matched by the series' name

    def picture_url(self, programme: ET.Element) -> str | None:
        """The address here of a programme's picture, wide if its title has one, else the poster; or None"""
        title = (programme.findtext('title') or '').strip()
        if not self.artwork or not title:
            return None
        found = self.clues.get(normalise(title))
        if found and found.hint.skipped and (self.artwork.entry(title) or {}).get('source') != 'user':
            return None
        variant = self.artwork.variants(title).get(programme.get('channel', ''), '')
        entry = self.artwork.lookup(title, variant) or {}
        kind = next((kind for kind, field in (('landscape', 'backdrop_path'), ('poster', 'poster_path'))
                     if entry.get(field)), None)
        if not kind:
            return None
        query = {'title': title, **({'key': variant} if variant else {})}
        return f'{self.public_url}/artwork/{kind}?{urlencode(query)}'

    def _finish(self, tree: ET.Element, numbered: int, extra: dict) -> None:
        counts = dict(pictures.fill(tree, self.checker, self.picture_url), numbered=numbered)
        data = ET.tostring(tree, encoding='utf-8', xml_declaration=True)
        if len(data) > feeds.MAX_XML:
            raise ValueError('The finished guide is too large')
        feeds.write(self.path, data)
        self.checker.save()
        self.status = dict(counts, channels=len(tree.findall('channel')), built=int(time.time()),
                           covered_until=self._covered, **self._cached, **extra)
        feeds.write(self.status_path, json.dumps(self.status).encode())
        log.info('Guide built: %s', counts)

    async def build(self) -> None:
        if not self.source:
            if self.artwork:
                await self.artwork.prepare({})  # still clears out matches and pictures long unused
            return
        started = time.monotonic()
        tree, numbered = await asyncio.to_thread(self._merge)
        self.clues = guide_clues.read(tree.findall('programme'))
        extra: dict = {'artwork_problem': False}
        if self.artwork:
            try:
                await self.artwork.prepare(self.clues)
            except Exception:  # posters are extra: the guide goes out with the matches there are
                log.warning('Artwork could not be prepared', exc_info=True)
                extra['artwork_problem'] = True
            extra.update(self.artwork.counts())
        extra['build_seconds'] = round(time.monotonic() - started)
        await asyncio.to_thread(self._finish, tree, numbered, extra)

    async def loop(self, hours: float, retry_seconds: float = 600) -> None:
        self.hours = hours
        while True:
            try:
                await self.build()
                # try again soon if many pictures could not be checked, for example while a site is down
                wait = retry_seconds if self.status.get('unclear', 0) > 20 else hours * 3600
            except Exception:  # keep serving the last good guide
                log.warning('Guide not rebuilt, trying again in %d seconds', retry_seconds, exc_info=True)
                wait = retry_seconds
            await asyncio.sleep(wait)
