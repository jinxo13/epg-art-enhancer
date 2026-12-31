"""Building the guide: merge the feeds, match the titles, fix the pictures"""
from __future__ import annotations

import asyncio
import logging
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode

from guide_enhancer import clues as guide_clues
from guide_enhancer import feeds, pictures
from guide_enhancer.artwork import Artwork, Hint, normalise

log = logging.getLogger(__name__)


class Guide:
    def __init__(self, folder: Path, source: str, public_url: str, artwork: Artwork | None,
                 iptv: str = '', retrieve: Callable = feeds.fetch, check: Callable = pictures.picture_works):
        self.path = folder / 'guide.xml'
        self.folder, self.source, self.iptv = folder, source, iptv
        self.public_url, self.artwork, self.retrieve = public_url.rstrip('/'), artwork, retrieve
        self.checker = pictures.Checker(folder / 'pictures.json', check)
        self.clues: dict[str, guide_clues.TitleClues] = {}
        self.status: dict = {}
        self.hours: float = 0  # how often it is rebuilt

    def hint(self, title: str) -> Hint | None:
        found = self.clues.get(normalise(title))
        return found.hint if found else None

    def age(self) -> float | None:
        try:
            return time.time() - self.path.stat().st_mtime
        except OSError:
            return None

    def _merge(self) -> tuple[ET.Element, int]:
        tree = feeds.read(self.source, self.folder / 'source.xml', self.retrieve)
        if self.iptv:
            try:
                feeds.add_iptv(tree, feeds.read(self.iptv, self.folder / 'iptv.xml', self.retrieve), time.time())
            except (OSError, ValueError, ET.ParseError) as error:  # the main guide still goes out
                log.warning('No IPTV listings: %s: %s', type(error).__name__, error)
        return tree, feeds.number_episodes(tree)  # first, so that titles are matched by the series' name

    def poster_url(self, programme: ET.Element) -> str | None:
        """The address of a programme's poster here, or None if its title has none"""
        title = (programme.findtext('title') or '').strip()
        if not self.artwork or not title:
            return None
        found = self.clues.get(normalise(title))
        if found and found.hint.skipped and (self.artwork.entry(title) or {}).get('source') != 'user':
            return None
        variant = self.artwork.variants(title).get(programme.get('channel', ''), '')
        if not (self.artwork.lookup(title, variant) or {}).get('poster_path'):
            return None
        query = {'title': title, **({'key': variant} if variant else {})}
        return f'{self.public_url}/artwork/poster?{urlencode(query)}'

    def _finish(self, tree: ET.Element, numbered: int) -> None:
        counts = dict(pictures.fill(tree, self.checker, self.poster_url), numbered=numbered)
        data = ET.tostring(tree, encoding='utf-8', xml_declaration=True)
        if len(data) > feeds.MAX_XML:
            raise ValueError('The finished guide is too large')
        feeds.write(self.path, data)
        self.checker.save()
        self.status = dict(counts, built=int(time.time()))
        log.info('Guide built: %s', counts)

    async def build(self) -> None:
        tree, numbered = await asyncio.to_thread(self._merge)
        self.clues = guide_clues.read(tree.findall('programme'))
        if self.artwork:
            await self.artwork.prepare(self.clues)
        await asyncio.to_thread(self._finish, tree, numbered)

    async def loop(self, hours: float, retry_seconds: float = 600) -> None:
        self.hours = hours
        while True:
            try:
                await self.build()
                # try again soon if many pictures could not be checked, for example while a site is down
                wait = retry_seconds if self.status['unclear'] > 20 else hours * 3600
            except Exception:  # keep serving the last good guide
                log.warning('Guide not rebuilt, trying again in %d seconds', retry_seconds, exc_info=True)
                wait = retry_seconds
            await asyncio.sleep(wait)
