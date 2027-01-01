"""Channels that carry a single show, and list each programme by its episode's name alone.

"Harold's Gamble" on the channel "Hardcore Pawn" becomes the show "Hardcore Pawn" with the episode "Harold's Gamble", so
that it is matched as the show and not as a film of the episode's name. The channel's name is not enough: TMDB must
have a show of that name whose episodes, or the guests in them, are in the channel's titles. Or the channel lists the
show itself as well, and most of its other titles are only numbers ("Episode 5").
"""
from __future__ import annotations

import json
import logging
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from epg_art_enhancer import feeds
from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.matching import normalise
from epg_art_enhancer.tmdb import ArtworkError

log = logging.getLogger(__name__)
FEWEST_TITLES = 5  # with fewer different titles there is too little to go by
RETRY_SECONDS = feeds.DAY  # look again at a channel that was not found to be a show


def _bare(programme: ET.Element) -> bool:
    """Whether a programme has a title and nothing else to say which episode it is"""
    return bool((programme.findtext('title') or '').strip()) and programme.find('sub-title') is None \
        and programme.find('episode-num') is None


class Shows:
    """Finds these channels and remembers them, so that a week's listings or a silent TMDB don't change the answer"""

    def __init__(self, folder: Path, artwork: Artwork, clock=time.time):
        self.path, self.artwork, self.clock = folder / 'show-channels.json', artwork, clock
        try:
            self.known = json.loads(self.path.read_text())
            if not isinstance(self.known, dict):
                raise TypeError('not an object')
        except FileNotFoundError:
            self.known = {}
        except (OSError, ValueError, TypeError) as error:
            log.warning('Ignoring %s: %s', self.path.name, error)
            self.known = {}

    async def name_episodes(self, tree: ET.Element) -> dict[str, str]:
        """Give these channels' programmes the show as title and the episode as sub-title. Returns each such show's
        normalised title and its TMDB reference."""
        listed: dict[str, list[ET.Element]] = {}
        for programme in tree.findall('programme'):
            listed.setdefault(programme.get('channel', ''), []).append(programme)
        shows: dict[str, str] = {}
        for channel in tree.findall('channel'):
            programmes = listed.get(channel.get('id', ''), [])
            bare = [p for p in programmes if _bare(p)]
            titles = list(dict.fromkeys(p.findtext('title').strip() for p in bare))
            if len(titles) < FEWEST_TITLES or len(bare) * 2 < len(programmes):
                continue
            name = (channel.findtext('display-name') or '').strip().removesuffix(feeds.IPTV_SUFFIX)
            itself = normalise(name) in {normalise(p.findtext('title') or '') for p in programmes}
            show = await self._show(name, titles, itself)
            if show:
                shows[normalise(show['name'])] = show['tmdb']
                for programme in bare:
                    self._name(programme, show['name'])
        feeds.write(self.path, json.dumps(self.known, indent=1, sort_keys=True).encode())
        return shows

    async def _show(self, name: str, titles: list[str], itself: bool) -> dict | None:
        key = normalise(name)
        known = self.known.get(key) or {}
        if key and not known.get('tmdb') and self.clock() - known.get('checked', 0) >= RETRY_SECONDS:
            try:
                found = await self.artwork.show_with_episodes(name, titles, itself)
            except ArtworkError as error:  # asked again at the next build
                log.info('Could not check whether the channel %s is a show: %s', name, error)
                return None
            known = self.known[key] = {**(found or {'tmdb': None}), 'checked': int(self.clock())}
            if found:
                log.info('The channel %s carries one show: %s', name, found['tmdb'])
        return known if known.get('tmdb') else None

    @staticmethod
    def _name(programme: ET.Element, show: str) -> None:
        title = programme.find('title')
        episode = title.text.strip()
        if f'{normalise(episode)} '.startswith(f'{normalise(show)} '):
            return  # the show itself, or another of its name
        title.text = show
        subtitle = ET.Element('sub-title', title.attrib)
        subtitle.text = episode
        programme.insert(max(i for i, child in enumerate(programme) if child.tag == 'title') + 1, subtitle)
