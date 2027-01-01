"""What a guide says about each title, for telling apart shows that share a name.

Clues are kept per channel as well as per title: two channels can carry different shows with one title.
"""
from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, field

from epg_art_enhancer.feeds import when
from epg_art_enhancer.matching import SHOPPING, SKIP_GENRES, Hint, clean_title, normalise

EPISODES_KEPT = 4  # per channel: enough to prove a show without asking TMDB about every season
MAX_SEASON = 1900  # feeds number some daily programmes by year
WORDS_KEPT = 120
LISTINGS_KEPT = 3  # per title, to show whoever picks its match
DESCRIPTION_KEPT = 400
ONSCREEN = re.compile(r'\bS(\d{1,4}) ?E(\d{1,5})\b', re.IGNORECASE)  # 'S2E5', for a guide with no xmltv_ns numbers
# words too common to say which show a description is about
COMMON = frozenset('''about after again all also and are around back been before being best but can come comes day
down each episode even every family find finds first for from gets has have her here him his home how into its just
join life like live make makes man meet more most must new not now off old one only other our out over own series
she show some story take takes than that the their them then there these they this through time two until very way
week what when where which while who will with woman world year years you young'''.split())  # noqa: SIM905


@dataclass(frozen=True)
class Episode:
    season: int
    number: int
    subtitle: str = ''  # normalised
    air_date: str = ''  # YYYY-MM-DD


@dataclass
class Channel:
    """What one channel's programmes say about a title"""
    count: int = 0
    numbered: bool = False  # some programme has a season or episode number
    episodes: list[Episode] = field(default_factory=list)
    years: set[str] = field(default_factory=set)
    words: set[str] = field(default_factory=set)  # of its programmes' descriptions


@dataclass(frozen=True)
class Listing:
    """A programme as the guide lists it, for a person to read"""
    channel: str
    subtitle: str
    episode: str  # 'S2 E5', or ''
    year: str
    description: str
    minutes: int


@dataclass
class TitleClues:
    title: str
    hint: Hint
    channels: dict[str, Channel] = field(default_factory=dict)
    tmdb_ids: set[str] = field(default_factory=set)  # as the feed gives them, only if no other title has them
    listings: list[Listing] = field(default_factory=list)  # with different descriptions; no part of the signature
    shortest: int = 0  # minutes, of all its programmes that say; the longest is in the hint

    @property
    def count(self) -> int:
        return sum(c.count for c in self.channels.values())

    @property
    def numbered(self) -> bool:
        return any(c.numbered for c in self.channels.values())

    @property
    def signature(self) -> str:
        """Changes when there is new evidence, so that a title is looked at again: what each channel says, and which
        channels show it most"""
        evidence = [(name, c.numbered, sorted((e.season, e.number, e.subtitle, e.air_date) for e in c.episodes),
                     sorted(c.years), sorted(c.words)) for name, c in sorted(self.channels.items())]
        busiest = sorted(self.channels, key=lambda name: (-self.channels[name].count, name))[:1]
        return hashlib.sha256(repr((evidence, busiest, sorted(self.tmdb_ids))).encode()).hexdigest()[:16]


def content_words(text: str) -> set[str]:
    """The words of a description that can tell one show from another"""
    return {w for w in normalise(text).split() if len(w) > 2 and w not in COMMON}


def episode_number(programme: ET.Element) -> tuple[int | None, int | None]:
    for element in programme.findall('episode-num'):
        if element.get('system') == 'xmltv_ns':
            found = re.match(r'(\d+)(?:/\d+)?\.(\d+)', ''.join((element.text or '').split()))
            if found:
                return int(found[1]) + 1, int(found[2]) + 1
    found = ONSCREEN.search(_text_of(programme, 'onscreen'))
    return (int(found[1]), int(found[2])) if found else (None, None)


def _text_of(programme: ET.Element, system: str) -> str:
    return next(((e.text or '').strip() for e in programme.findall('episode-num') if e.get('system') == system), '')


def _minutes(programme: ET.Element) -> int:
    start, stop = (when(programme.get(name, '')) for name in ('start', 'stop'))
    return 0 if start is None or stop is None else max(0, int((stop - start) // 60))


def _listing(programme: ET.Element, channel: str, minutes: int) -> Listing:
    season, number = episode_number(programme)
    return Listing(channel, (programme.findtext('sub-title') or '').strip(),
                   '' if season is None else f'S{season} E{number}', (programme.findtext('date') or '').strip()[:4],
                   (programme.findtext('desc') or '').strip()[:DESCRIPTION_KEPT], minutes)


def _hint(programme: ET.Element, title: str) -> Hint:
    genres = [(c.text or '').strip() for c in programme.findall('category')]
    genre = next((g for g in genres if g.casefold() in SKIP_GENRES), genres[0] if genres else '')
    if SHOPPING.search(normalise(title)):
        genre = 'News'  # skipped, like news and sport
    season, number = episode_number(programme)
    return Hint(genre, bool(season or number), _minutes(programme))


def _given_id(programme: ET.Element) -> str | None:
    """The TMDB reference that the feed gives"""
    given = re.search(r'(movie|tv|series)/(\d+)', _text_of(programme, 'themoviedb.org'))
    if not given:
        return None
    return f"{given[1].replace('series', 'tv')}/{given[2]}"


def _hear(channel: Channel, programme: ET.Element, title: str) -> None:
    """Add what a programme says to its channel's clues"""
    channel.count += 1
    if len(channel.words) < WORDS_KEPT:
        channel.words |= content_words(programme.findtext('desc') or '') - set(normalise(title).split())
    season, number = episode_number(programme)
    channel.numbered |= season is not None
    if season is not None and season < MAX_SEASON and len(channel.episodes) < EPISODES_KEPT:
        episode = Episode(season, number, normalise(programme.findtext('sub-title') or ''),
                          _text_of(programme, 'original-air-date')[:10])
        if episode not in channel.episodes:
            channel.episodes.append(episode)
    year = (programme.findtext('date') or '')[:4] or clean_title(title)[1]
    if year.isdecimal():
        channel.years.add(year)


def _list(clues: TitleClues, programme: ET.Element, channel: str, minutes: int) -> None:
    """Add a programme to the listings shown for its title, and its length"""
    if minutes:
        clues.shortest = min(clues.shortest or minutes, minutes)
    if len(clues.listings) < LISTINGS_KEPT:
        listing = _listing(programme, channel, minutes)
        if listing.description not in {kept.description for kept in clues.listings}:
            clues.listings.append(listing)


def read(programmes: Iterable[ET.Element], names: dict[str, str] | None = None) -> dict[str, TitleClues]:
    """The clues of every title, by normalised title. names: the channels', by id"""
    found: dict[str, TitleClues] = {}
    ids: dict[str, set[str]] = {}  # reference: the titles the feed gives it to
    for programme in programmes:
        title = (programme.findtext('title') or '').strip()
        key = normalise(title)
        if not key:
            continue
        hint, channel = _hint(programme, title), programme.get('channel', '')
        clues = found.setdefault(key, TitleClues(title, hint))
        clues.hint = clues.hint.merge(hint)
        _list(clues, programme, (names or {}).get(channel, ''), hint.minutes)
        _hear(clues.channels.setdefault(channel, Channel()), programme, title)
        reference = _given_id(programme)
        if reference:
            ids.setdefault(reference, set()).add(key)
    for reference, titles in ids.items():
        if len(titles) == 1:
            found[next(iter(titles))].tmdb_ids.add(reference)
    return found
