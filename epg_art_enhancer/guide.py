"""Building the guide: merge the feeds, match the titles, fix the pictures"""
from __future__ import annotations

import asyncio
import http.client
import json
import logging
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlencode

from epg_art_enhancer import clues as guide_clues
from epg_art_enhancer import feeds, pictures, sources
from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.matching import Hint, normalise
from epg_art_enhancer.shows import Shows

log = logging.getLogger(__name__)
# the guide is unhealthy with less of the main feed than this still to come
MIN_COVER_SECONDS = 3 * 3600
SOURCE_COPY = 'source.xml'  # the main feed as last read
MAX_GUIDE_AGE_SECONDS = 2 * feeds.DAY


class SourceError(Exception):
    """Why a guide can't be used, in words for the page"""


class Guide:
    def __init__(self, folder: Path, source: str, public_url: str, artwork: Artwork | None,
                 iptv: str = '', retrieve: Callable = feeds.fetch, check: Callable = pictures.picture_works):
        self.path = folder / 'guide.xml'
        self.folder = folder
        self.setting, self.choice = source, sources.Choice(folder / 'chosen-guide.json')  # the settings', the page's
        self.source = self.choice.read() or source
        self.iptv_choice = sources.Choice(folder / 'chosen-iptv-guide.json')
        chosen = self.iptv_choice.read()
        self.iptv = iptv if chosen is None else chosen
        self.changing = False  # another guide was chosen and is not built yet
        self._reading = asyncio.Lock()  # held while the feeds and their copies are read or replaced
        self._wake = asyncio.Event()  # rebuild now
        self.public_url, self.artwork, self.retrieve = public_url.rstrip('/'), artwork, retrieve
        self.shows = Shows(folder, artwork) if artwork else None
        self.checker = pictures.Checker(folder / 'pictures.json', check)
        self.clues: dict[str, guide_clues.TitleClues] = {}
        self.status_path = folder / 'status.json'
        self.status: dict = self._last_status()
        self._cached: dict[str, bool] = {}
        self.hours: float = 0  # how often it is rebuilt

    def use_artwork(self, artwork: Artwork) -> None:
        """Pictures from now on, and build the guide again with them"""
        self.artwork, self.shows = artwork, Shows(self.folder, artwork)
        self.rebuild()

    def rebuild(self) -> None:
        """Build the guide again now"""
        self.changing = bool(self.source)
        self._wake.set()

    def hint(self, title: str) -> Hint | None:
        found = self.clues.get(normalise(title))
        return found.hint if found else None

    def about(self, title: str) -> dict | None:
        """What the guide says of a title, for a person to pick its match by: show or movie if that is clear, how many
        minutes its programmes last (with any advertisements), and some of them"""
        found = self.clues.get(normalise(title))
        if found is None:
            return None
        return {'media': found.hint.media, 'genre': found.hint.genre, 'shortest': found.shortest,
                'longest': found.hint.minutes, 'times': found.count,
                'listings': [asdict(listing) for listing in found.listings]}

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
            return {'healthy': True, 'degraded': False, 'guide': False, 'artwork': bool(self.artwork),
                    **(self.artwork.counts() if self.artwork else {})}
        now, age = time.time(), self.age()
        covered = self.status.get('covered_until')
        try:
            source_age = int(now - (self.folder / SOURCE_COPY).stat().st_mtime)  # written only when read anew
        except OSError:
            source_age = None
        healthy = (age is not None and age < MAX_GUIDE_AGE_SECONDS
                   and (covered is None or covered - now > MIN_COVER_SECONDS))
        degraded = any(self.status.get(k) for k in ('using_cached_source', 'iptv_problem', 'artwork_problem'))
        return dict(self.status, healthy=healthy, degraded=degraded, artwork=bool(self.artwork),
                    age_seconds=None if age is None else int(age),
                    source_age_seconds=source_age,
                    future_coverage_hours=None if covered is None else max(0, int((covered - now) // 3600)))

    async def change_source(self, address: str) -> None:
        """Build on the guide at this address from now on ('' for the one in the settings), once it has been read"""
        wanted = address or self.setting
        if not sources.valid(wanted):
            raise SourceError('Enter the full http or https address of a guide')
        if not self.public_url:
            raise SourceError('Set PUBLIC_URL first: the guide needs it for its picture links')
        data, _ = await self._try(wanted)
        async with self._reading:
            # the old guide's copy must not stand in for this one, or be compared with it
            await asyncio.to_thread(feeds.keep, self.folder / SOURCE_COPY, wanted, data)
            if address:
                self.choice.save(address)
            else:
                self.choice.forget()
            self.source, self.changing = wanted, True
        log.info('The guide now comes from %s', sources.name(wanted))
        self._wake.set()

    async def change_iptv(self, address: str) -> None:
        """Add the IPTV channels of the guide at this address from now on, once it has been read; '' for none"""
        data = b''
        if address:
            if not sources.valid(address):
                raise SourceError('Enter the full http or https address of an IPTV guide')
            data, _ = await self._try(address)
        async with self._reading:
            if data:
                await asyncio.to_thread(feeds.keep, self.folder / 'iptv.xml', address, data)
            self.iptv_choice.save(address)
            self.iptv, self.changing = address, bool(self.source)
        log.info('The IPTV guide now comes from %s', sources.host(address) if address else 'nowhere')
        self._wake.set()

    async def _try(self, address: str) -> tuple[bytes, ET.Element]:
        """The guide at an address, or why it can't be used"""
        try:
            data = await asyncio.to_thread(self.retrieve, address)
            return data, await asyncio.to_thread(feeds.parse, data)
        except ET.ParseError:
            raise SourceError(f'{sources.name(address)} did not send an XMLTV guide') from None
        except (OSError, ValueError, http.client.HTTPException) as error:
            # not the error's own words for a bad address: they can repeat a login in it
            reason = 'the address is not valid' if isinstance(error, http.client.InvalidURL) else str(error)
            raise SourceError(f'{sources.name(address)} could not be used: {reason}') from None

    def _merge(self) -> tuple[ET.Element, int]:
        cached = self._cached = {'using_cached_source': False, 'iptv_problem': False}
        tree = feeds.read(self.source, self.folder / SOURCE_COPY, self.retrieve,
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
        async with self._reading:
            used = self.source, self.iptv
            tree, numbered = await asyncio.to_thread(self._merge)
        shows: dict[str, str] = {}
        if self.shows:
            try:
                shows = await self.shows.name_episodes(tree)
            except Exception:  # those channels keep their titles as they were given
                log.warning('Single-show channels could not be checked', exc_info=True)
        self.clues = guide_clues.read(
            tree.findall('programme'),
            {c.get('id', ''): (c.findtext('display-name') or '').strip() for c in tree.findall('channel')})
        for title, reference in shows.items():
            if title in self.clues:
                self.clues[title].tmdb_ids.add(reference)
        extra: dict = {'artwork_problem': False}
        if self.artwork:
            try:
                await self.artwork.prepare(self.clues)
                extra['artwork_problem'] = self.artwork.silent
            except Exception:  # posters are extra: the guide goes out with the matches there are
                log.warning('Artwork could not be prepared', exc_info=True)
                extra['artwork_problem'] = True
            extra.update(self.artwork.counts())
        extra['build_seconds'] = round(time.monotonic() - started)
        await asyncio.to_thread(self._finish, tree, numbered, extra)
        if used == (self.source, self.iptv):
            self.changing = False

    async def loop(self, hours: float, retry_seconds: float = 600) -> None:
        self.hours = hours
        while True:
            self._wake.clear()
            try:
                await self.build()
                # try again soon if many pictures could not be checked, for example while a site is down
                wait = retry_seconds if self.status.get('unclear', 0) > 20 else hours * 3600
            except Exception:  # keep serving the last good guide
                log.warning('Guide not rebuilt, trying again in %d seconds', retry_seconds, exc_info=True)
                wait = retry_seconds
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
            except TimeoutError:
                pass
