"""Show and movie artwork from TMDB (TVmaze when TMDB has none), matched by title and checked against the guide.

A title is matched strictly: a TMDB show or movie of the same name, letter for letter once case, accents and
punctuation are set aside; failing that also a leading 'The', the spaces between words and British spellings.

The guide then gets a say, but only with proof: an episode title or an episode's first air date found in a show's
season, or a film's year. Proof changes the match. Without it, a film is dropped for numbered episodes (no picture is better
than a wrong one), and a show without any of the guide's seasons gives way to one of the same name that has them. A user's
correction on the /artwork page always wins.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import aiohttp
from rapidfuzz import fuzz

from guide_enhancer.tvmaze import SITE as TVMAZE_SITE
from guide_enhancer.tvmaze import TvMaze, TvMazeError

if TYPE_CHECKING:
    from guide_enhancer.clues import Channel, TitleClues

logger = logging.getLogger(__name__)

TMDB_API = 'https://api.themoviedb.org/3'
TMDB_IMAGES = 'https://image.tmdb.org/t/p/'
TMDB_SITE = 'https://www.themoviedb.org'
KINDS = {'poster': ('poster_path', 'w500'), 'landscape': ('backdrop_path', 'w780')}
THUMBNAIL_SIZE = 'w154'  # posters shown on the artwork page's search results
IMAGE_PATH = re.compile(r'/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)')
SKIP_GENRES = frozenset({'news', 'sports', 'sport'})  # generic titles ("10 News", "NBL"): a match would be a guess
MOVIE_MINUTES = 75  # a programme this long without season or episode numbers is probably a movie
NOT_FOUND_RETRY_SECONDS = 30 * 86400  # look again for a title TMDB did not have
ERROR_RETRY_SECONDS = 3600  # after TMDB failed to answer, do not ask about that title again for this long
LOOKUPS_AT_ONCE = 4
MATCHER = 4  # raised when matching improves: titles not found by an older matcher are looked up again
# British spellings TMDB usually has in American form; both sides of a comparison are spelt the American way
SPELLINGS = {'neighbour': 'neighbor', 'neighbours': 'neighbors', 'neighbourhood': 'neighborhood',
             'colour': 'color', 'colours': 'colors', 'favourite': 'favorite', 'favourites': 'favorites',
             'honour': 'honor', 'harbour': 'harbor', 'behaviour': 'behavior', 'humour': 'humor',
             'flavour': 'flavor', 'flavours': 'flavors', 'labour': 'labor', 'armour': 'armor', 'rumour': 'rumor',
             'rumours': 'rumors', 'parlour': 'parlor', 'centre': 'center', 'theatre': 'theater', 'metre': 'meter',
             'mum': 'mom', 'jewellery': 'jewelry', 'grey': 'gray', 'pyjamas': 'pajamas', 'defence': 'defense',
             'offence': 'offense', 'programme': 'program', 'travelling': 'traveling', 'traveller': 'traveler',
             'travellers': 'travelers'}
LIKELY_MATCH = 85  # a fuzzy score (0-100) this high needs no searches for shorter forms of the title
SHORTER_WORDS = (3, 2)  # the shorter forms: the title's first words
SHOPPING = re.compile(r'\b(home shopping|infomercials?|tv shop|global shop)\b')
# "Name (2015)", "Name AU": a feed's way of telling versions apart, not part of the show's name
SUFFIX = re.compile(r'\s*\((?P<year>(?:19|20)\d\d)\)$| (?:AU|UK|US|NZ)$')
PROOF_RETRY_SECONDS = 30 * 86400  # look again for clues proving a match that none had proved
PROOF_CANDIDATES = 6
DESCRIPTION_WORDS = 3  # a description must share this many words with an overview to pick it,
DESCRIPTION_LEAD = 2  # and this many more than with any other show or movie of the name
SAVE_EVERY = 50
TMDB_RETRY_SECONDS = (2, 5)  # waits after TMDB says to slow down
MEDIA_PREFERENCE = 3  # added to the score of a result of the kind the guide's details point to, for ordering
PREFIX_REST_WORDS = 3  # what is left after a possessive prefix must be this long to be looked up on its own
DETAILS_MAX_AGE_SECONDS = 7 * 86400  # a show's details (seasons, rating) are fetched again after this long
REFERENCE = re.compile(r'(?:themoviedb\.org/)?(tv|movie)/(\d+)', re.IGNORECASE)


class ArtworkError(Exception):
    """TMDB could not be asked, or refused (the message never holds the API key)"""


def normalise(title: str) -> str:
    """A title as compared: lower case, no accents or punctuation, '&' as 'and', single spaces"""
    text = unicodedata.normalize('NFKD', title or '').encode('ascii', 'ignore').decode().casefold()
    text = text.replace('&', ' and ')
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', text).split())


@dataclass(frozen=True)
class Hint:
    """What the guide or the recording says about a title"""
    genre: str = ''
    episodic: bool = False  # it has a season or an episode number
    minutes: int = 0

    @property
    def skipped(self) -> bool:
        return self.genre.casefold() in SKIP_GENRES

    @property
    def media(self) -> str | None:
        """'tv' or 'movie' when the details point one way, else None"""
        if self.episodic:
            return 'tv'
        if self.minutes >= MOVIE_MINUTES:
            return 'movie'
        return None

    def merge(self, other: Hint) -> Hint:
        return Hint(self.genre or other.genre, self.episodic or other.episodic, max(self.minutes, other.minutes))


def loose_words(title: str) -> list[str]:
    """A title's words as loosely compared: normalised, American spelling, no leading 'the'"""
    words = [SPELLINGS.get(word, word) for word in normalise(title).split()]
    if words[:1] == ['the'] and len(words) > 1:
        words = words[1:]
    return words


def loose(title: str) -> str:
    """A title as compared when nothing matches exactly: no leading 'the', American spelling, no spaces"""
    return ''.join(loose_words(title))


def likeness(query: str, name: str) -> int:
    """How well a TMDB name fits the words searched for, 0-100: the mean of a plain and a word-set comparison
    (a short name inside a long guide title still scores well, a longer name with the same words less), or the
    plain comparison without spaces ('Dangerman', 'Danger Man') if higher"""
    wanted, other = loose_words(query), loose_words(name)
    if not wanted or not other:
        return 0
    spaced, joined = ' '.join(wanted), ' '.join(other)
    mixed = (fuzz.ratio(spaced, joined) + fuzz.token_set_ratio(spaced, joined)) / 2
    return round(max(mixed, fuzz.ratio(''.join(wanted), ''.join(other))))


def _exactness(query: str, item: dict) -> int:
    """2 when a TMDB result's title is the query letter for letter (case, accents and punctuation aside), 1 when
    equal in the loose comparison, else 0: exact matches always come first in a search"""
    titles = _titles(item) - {''}
    if normalise(query) in titles:
        return 2
    return 1 if loose(query) in {loose(title) for title in titles} else 0


def shorter_queries(title: str) -> list[str]:
    """Shorter forms of a title to search for as well: without a possessive prefix, before a colon or dash, and
    its first few words"""
    text = (title or '').strip()
    forms = [without_prefix(text) or '', re.split(r':| - ', text, maxsplit=1)[0]]
    words = text.split()
    forms += [' '.join(words[:count]) for count in SHORTER_WORDS if len(words) > count]
    seen = {normalise(text)}
    shorter = []
    for form in forms:
        key = normalise(form)
        if key and key not in seen:
            seen.add(key)
            shorter.append(form.strip())
    return shorter


def without_prefix(title: str) -> str | None:
    """'Murder On The Orient Express' from "Agatha Christie's Murder On The Orient Express", if long enough"""
    text = (title or '').strip().replace('\u2019', "'")
    mark = text.find("'s ")
    if mark <= 0 or ':' in text[:mark] or "'" in text[:mark]:
        return None
    rest = text[mark + 3:].strip()
    return rest if len(normalise(rest).split()) >= PREFIX_REST_WORDS else None


def clean_title(title: str) -> tuple[str, str]:
    """The title to search for, and the year its suffix gave ('' if none)"""
    found = SUFFIX.search(title or '')
    if not found or not found.start():
        return (title or '').strip(), ''
    return title[:found.start()].strip(), found.group('year') or ''


def parse_reference(text: str) -> tuple[str, int] | None:
    """('tv' or 'movie', id) from a TMDB link (https://www.themoviedb.org/tv/1234-name) or 'tv/1234'"""
    match = REFERENCE.search(text or '')
    return (match.group(1).lower(), int(match.group(2))) if match else None


def _year(item: dict) -> str:
    return (item.get('first_air_date') or item.get('release_date') or '')[:4]


def _titles(item: dict) -> set[str]:
    return {normalise(item.get(field) or '') for field in ('name', 'title', 'original_name', 'original_title')}


def choose(title: str, results: list[dict], hint: Hint) -> dict | None:
    """The search result that is this title: exact matches only, the hinted kind first, then the most popular"""
    shows = [r for r in results if r.get('media_type') in ('tv', 'movie')]
    wanted = normalise(title)
    if not wanted:
        return None
    matches = [r for r in shows if wanted in _titles(r)]
    if not matches:  # a loose match on a movie needs a programme that looks like one ('Common Cause', 1919)
        wanted = loose(title)
        matches = [r for r in shows if wanted in {loose(t) for t in _titles(r)}
                   and (r.get('media_type') == 'tv' or hint.media == 'movie')]
    if not matches and hint.media != 'tv' and ':' in title:
        # A film series TMDB leaves off the name ('Wallace & Gromit: A Close Shave' is 'A Close Shave'). The
        # results are of a search for the whole title, so TMDB itself ties the film to the series.
        subtitle = title.split(':', 1)[1]
        if len(normalise(subtitle).split()) >= 2:
            matches = [r for r in shows if r.get('media_type') == 'movie' and normalise(subtitle) in _titles(r)]
    if not matches:
        return None
    kind = hint.media
    return max(matches, key=lambda r: (r.get('media_type') == kind, bool(r.get('poster_path')),
                                       r.get('popularity') or 0))


class Artwork:
    """Looks titles up on TMDB and keeps the matches and images in a folder"""

    def __init__(self, api_key: str, folder: Path, clock=time.time, api_url: str = TMDB_API,
                 images_url: str = TMDB_IMAGES, tvmaze: TvMaze | None = None,
                 retry: tuple[float, ...] = TMDB_RETRY_SECONDS):
        self._key = api_key
        self._api = api_url
        self._images = images_url
        self._folder = folder
        self._index_path = folder / 'index.json'
        self._clock = clock
        self._http: aiohttp.ClientSession | None = None
        self._entries: dict[str, dict] = {}
        self._failed: dict[str, float] = {}  # title key: when TMDB last failed to answer about it
        self._locks: dict[str, asyncio.Lock] = {}
        self._calls = asyncio.Semaphore(LOOKUPS_AT_ONCE)
        self._details: dict[str, dict | None] = {}  # reference: the details kept on disk, as last read or written
        self._tvmaze = tvmaze or TvMaze()
        self._retry = retry
        self._batch = False
        self._unsaved = 0
        self._seasons: dict[str, dict] = {}  # TMDB answers shared by the titles of one prepare
        self._load()

    def open(self) -> None:
        """Start the HTTP session (inside the event loop)"""
        self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()

    # ---- the saved matches ----
    def _load(self) -> None:
        try:
            data = json.loads(self._index_path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            logger.warning('Ignoring the artwork index %s: %s', self._index_path, error)
            return
        if isinstance(data, dict):
            self._entries = {k: v for k, v in data.items() if isinstance(v, dict)}

    def _save(self) -> None:
        if self._batch:
            self._unsaved += 1
            if self._unsaved < SAVE_EVERY:
                return
        self._unsaved = 0
        self._folder.mkdir(parents=True, exist_ok=True)
        temporary = self._index_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(self._entries, indent=1, sort_keys=True), encoding='utf-8')
        os.replace(temporary, self._index_path)

    def entries(self) -> list[dict]:
        """Every title looked up or corrected, by title"""
        return sorted(({'key': key, **entry} for key, entry in self._entries.items()),
                      key=lambda e: normalise(e.get('title', '')))

    def entry(self, title: str) -> dict | None:
        return self._entries.get(normalise(title))

    # ---- images ----
    def lookup(self, title: str, key: str = '') -> dict | None:
        """The saved entry of a title, or of the variant of it that key names; a user's choice beats a variant"""
        default = self._entries.get(normalise(title))
        if key and not (default and default.get('source') == 'user'):
            return self._entries.get(f'{normalise(title)}|{key}') or default
        return default

    async def image(self, title: str, kind: str, hint: Hint | None = None, key: str = '') -> Path | None:
        """The saved image file of a title ('poster' or 'landscape'), looking it up first if needed"""
        name = normalise(title)
        hint = hint or Hint()
        if not name or kind not in KINDS:
            return None
        if hint.skipped and (self._entries.get(name) or {}).get('source') != 'user':
            return None
        entry = self.lookup(title, key) if key else None
        if entry is None or entry is self._entries.get(name):
            entry = await self._match(name, title, hint)
        path = (entry or {}).get(KINDS[kind][0])
        if not path:
            return None
        file = self._folder / f"{entry['tmdb'].replace('/', '-')}-{kind}{Path(path).suffix or '.jpg'}"
        if not file.exists():
            url = path if path.startswith(('http://', 'https://')) else self._images + KINDS[kind][1] + path
            try:
                await self._download(url, file)
            except ArtworkError as error:
                logger.info('Could not fetch the %s of %s: %s', kind, title, error)
                return None
        return file

    # ---- details ----
    async def details(self, title: str, hint: Hint | None = None, variant: str = '') -> dict | None:
        """What TMDB says about a title's show or movie (see summarise), kept for DETAILS_MAX_AGE_SECONDS; the
        last copy kept when TMDB does not answer, or None when the title has no match"""
        key = normalise(title)
        hint = hint or Hint()
        if not key or (hint.skipped and (self._entries.get(key) or {}).get('source') != 'user'):
            return None
        entry = self.lookup(title, variant) if variant else None
        if entry is None or entry is self._entries.get(key):
            entry = await self._match(key, title, hint)
        reference = (entry or {}).get('tmdb')
        if not reference or reference.startswith('tvmaze/'):
            return None
        file = self._details_file(reference)
        kept = self._read_details(file)
        if kept and kept.get('tmdb') == reference and self._clock() - kept.get('fetched', 0) < DETAILS_MAX_AGE_SECONDS:
            return kept
        async with self._locks.setdefault('details:' + reference, asyncio.Lock()):
            again = self._read_details(file)
            if again is not kept and again and self._clock() - again.get('fetched', 0) < DETAILS_MAX_AGE_SECONDS:
                return again  # another request fetched them meanwhile
            try:
                item = await self._get(f'/{reference}', {})
            except ArtworkError as error:
                logger.info('Could not fetch the details of %s: %s', title, error)
                return kept if kept and kept.get('tmdb') == reference else None
            details = {**summarise(reference, item), 'fetched': int(self._clock())}
            self._folder.mkdir(parents=True, exist_ok=True)
            temporary = file.with_suffix('.tmp')
            temporary.write_text(json.dumps(details, indent=1, sort_keys=True), encoding='utf-8')
            os.replace(temporary, file)
            self._details[reference] = details
            return details

    def _details_file(self, reference: str) -> Path:
        return self._folder / f"{reference.replace('/', '-')}-details.json"

    @staticmethod
    def _read_details(file: Path) -> dict | None:
        try:
            data = json.loads(file.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            logger.warning('Ignoring %s: %s', file, error)
            return None
        return data if isinstance(data, dict) else None

    async def _match(self, key: str, title: str, hint: Hint) -> dict | None:
        entry = self._entries.get(key)
        if entry is not None and (entry.get('tmdb') or entry.get('source') == 'user'
                                  or (self._clock() - entry.get('checked', 0) < NOT_FOUND_RETRY_SECONDS
                                      and entry.get('matcher', 1) >= MATCHER)):
            return entry
        if self._clock() - self._failed.get(key, -ERROR_RETRY_SECONDS) < ERROR_RETRY_SECONDS:
            return entry
        async with self._locks.setdefault(key, asyncio.Lock()):
            if self._entries.get(key) is not entry:  # another request looked it up meanwhile
                return self._entries.get(key)
            try:
                wanted = clean_title(title)[0]
                found = choose(wanted, await self._search(wanted), hint)
                shorter = None if found else without_prefix(wanted)
                if shorter:
                    found = choose(shorter, await self._search(shorter), hint)
            except ArtworkError as error:
                logger.info('Could not look up %s on TMDB: %s', title, error)
                self._failed[key] = self._clock()
                return entry
            self._entries[key] = self._entry(title, found, 'search')
            self._save()
            logger.info('Artwork for %s: %s', title,
                        f"{self._entries[key]['tmdb']} ({self._entries[key]['name']})" if found else 'none on TMDB')
            return self._entries[key]

    # ---- the guide's say ----
    async def prepare(self, titles: Mapping[str, TitleClues]) -> None:
        """Match every title of the guide and check the matches against its clues"""
        self._batch = True
        try:
            items = list(titles.items())
            for start in range(0, len(items), 40):
                await asyncio.gather(*(self._resolve_safely(k, c) for k, c in items[start:start + 40]))
            # Saved titles an older matcher did not find, though not in today's guide: the page lists them too
            stale = [(k, e['title']) for k, e in self._entries.items()
                     if not (e.get('tmdb') or e.get('source') == 'user' or k in titles or '|' in k
                             or e.get('matcher', 1) >= MATCHER or SHOPPING.search(e['title']))]
            for start in range(0, len(stale), 40):
                await asyncio.gather(*(self._match(k, t, Hint()) for k, t in stale[start:start + 40]))
        finally:
            self._batch = False
            self._seasons.clear()
            self._save()

    async def _resolve_safely(self, key: str, clues: TitleClues) -> None:
        try:
            await self.resolve(key, clues)
        except (ArtworkError, TvMazeError) as error:  # checked again at the next build
            logger.info('Could not check %s: %s', clues.title, error)

    async def resolve(self, key: str, clues: TitleClues) -> None:
        if clues.hint.skipped:
            return
        entry = await self._match(key, clues.title, clues.hint)
        if entry is None or entry.get('source') == 'user':
            return
        checked = entry.get('clued')
        if checked is not None and (entry.get('clues') == clues.signature
                                    or self._clock() - checked < PROOF_RETRY_SECONDS):
            return
        current = entry.get('tmdb')
        candidates = await self._candidates(clues, current)
        proven: dict[str, str] = {}  # channel: the reference its clues prove
        described: dict[str, str] = {}  # channel: the reference its descriptions point to, without proof
        for channel, said in clues.channels.items():
            likely = self._described(candidates, said, current)
            if likely:
                described[channel] = likely
            scores = {ref: await self._proof(ref, item, said, clues) for ref, item in candidates.items()}
            best = max(scores, key=scores.get, default=None)
            if best and scores[best] > 0:
                proven[channel] = current if scores.get(current, 0) >= scores[best] else best
        result, variants = entry, {}
        decided = {**described, **proven}  # proof beats a description
        if decided:
            main = max(proven or described, key=lambda c: clues.channels[c].count)
            chosen = decided[main]
            if chosen != current and candidates[chosen].get('poster_path'):
                result = self._entry(clues.title, candidates[chosen], 'search')
            for channel, ref in decided.items():
                if ref != result.get('tmdb') and candidates[ref].get('poster_path'):
                    variants[channel] = ref
                    self._entries[f'{key}|{ref}'] = self._entry(clues.title, candidates[ref], 'search')
        elif current and current.startswith('movie/') and any(c.episodes for c in clues.channels.values()):
            result = self._entry(clues.title, None, 'search')  # a film cannot have numbered episodes
        elif current and current.startswith('tv/'):
            other = await self._with_the_seasons(current, candidates, clues)
            if other:
                result = self._entry(clues.title, candidates[other], 'search')
        if not result.get('poster_path') and clues.numbered:
            result = await self._from_tvmaze(clues) or result
        self._entries[key] = {**result, 'clued': int(self._clock()), 'clues': clues.signature,
                              'variants': variants}
        if result.get('tmdb') != current:
            logger.info('Artwork for %s: %s instead of %s', clues.title, result.get('tmdb'), current)
        self._save()

    def variants(self, title: str) -> dict[str, str]:
        """For a title that means different shows on different channels: channel to reference"""
        entry = self.entry(title) or {}
        return {} if entry.get('source') == 'user' else entry.get('variants') or {}

    async def _candidates(self, clues: TitleClues, current: str | None) -> dict[str, dict]:
        """TMDB's shows and movies of this name, the most popular first, and the one the feed names"""
        title = clean_title(clues.title)[0]
        results = await self._search(title)
        if clues.numbered:
            found = await self._get('/search/tv', {'query': title})
            results = results + [{**item, 'media_type': 'tv'} for item in found.get('results') or []]
        same: dict[str, dict] = {}
        for item in results:
            if item.get('media_type') in ('tv', 'movie') and (
                    normalise(title) in _titles(item) or loose(title) in {loose(t) for t in _titles(item)}):
                same.setdefault(f"{item['media_type']}/{item['id']}", item)
        ranked = sorted(same, key=lambda ref: -(same[ref].get('popularity') or 0))[:PROOF_CANDIDATES]
        candidates = {ref: same[ref] for ref in ranked}
        if current in same:  # however unpopular, the present match is weighed with the rest
            candidates[current] = same[current]
        for ref in clues.tmdb_ids:
            item = same.get(ref) or await self._known(f'/{ref}')
            if item:
                candidates[ref] = {**item, 'media_type': ref.split('/')[0]}
        return candidates

    def _described(self, candidates: dict[str, dict], said: Channel, current: str | None) -> str | None:
        """Among several of the name, the one whose overview clearly fits a channel's descriptions best"""
        from guide_enhancer.clues import content_words  # imported late: clues imports this module
        fitting = {ref: item for ref, item in candidates.items() if not (said.numbered and ref.startswith('movie/'))}
        if len(candidates) < 2 or not fitting:
            return None
        shared = {ref: len(said.words & content_words(item.get('overview') or '')) for ref, item in fitting.items()}
        best = max(shared, key=shared.get)
        rest = max((n for ref, n in shared.items() if ref != best), default=0)
        if best == current or shared[best] < DESCRIPTION_WORDS or shared[best] - rest < DESCRIPTION_LEAD:
            return None
        return best

    async def _proof(self, ref: str, item: dict, said: Channel, clues: TitleClues) -> int:
        """How much a channel's programmes prove that they are this show or movie (0: not at all)"""
        score = 1 if ref in clues.tmdb_ids else 0
        if ref.startswith('movie/'):
            year = _year(item)
            if not said.numbered and year and any(abs(int(year) - int(y)) <= 1 for y in said.years):
                score += 2
            return score
        for episode in said.episodes[:3]:
            if not (episode.subtitle or episode.air_date):
                continue
            season = await self._known(f'/{ref}/season/{episode.season}')
            for listed in (season or {}).get('episodes') or []:
                if (episode.subtitle and normalise(listed.get('name') or '') == episode.subtitle) or (
                        episode.air_date and listed.get('air_date') == episode.air_date
                        and listed.get('episode_number') == episode.number):
                    score += 2
                    break
        return score

    async def _with_the_seasons(self, current: str, candidates: dict[str, dict], clues: TitleClues) -> str | None:
        """When the present show has none of the guide's seasons, another of its name that does. Feeds number
        seasons their own way, so with no such other show the present one stands."""
        seasons = {e.season for c in clues.channels.values() for e in c.episodes}
        if not seasons or await self._has_season(current, seasons) is not False:
            return None
        for ref, item in candidates.items():
            if ref != current and ref.startswith('tv/') and item.get('poster_path') \
                    and await self._has_season(ref, seasons):
                return ref
        return None

    async def _has_season(self, ref: str, seasons: set[int]) -> bool | None:
        """Whether a show has any of these seasons; None if TMDB does not say"""
        show = await self._known(f'/{ref}')
        listed = {s.get('season_number') for s in (show or {}).get('seasons') or []}
        return bool(seasons & listed) if listed else None

    async def _known(self, path: str) -> dict | None:
        """A TMDB answer, None if it has no such page; shared while the guide is prepared"""
        if path in self._seasons:
            return self._seasons[path]
        try:
            answer = await self._get(path, {})
        except ArtworkError as error:
            if 'HTTP 404' not in str(error):
                raise
            answer = None
        self._seasons[path] = answer
        return answer

    async def _from_tvmaze(self, clues: TitleClues) -> dict | None:
        show = await self._tvmaze.find(self._session(), clean_title(clues.title)[0], normalise)
        if not show:
            return None
        return {'title': clues.title, 'source': 'search', 'checked': int(self._clock()), 'matcher': MATCHER,
                'tmdb': f"tvmaze/{show['id']}", 'name': show['name'], 'year': show['year'],
                'poster_path': show['picture'], 'backdrop_path': None}

    def _entry(self, title: str, item: dict | None, source: str, media: str | None = None) -> dict:
        entry = {'title': title, 'source': source, 'checked': int(self._clock()), 'tmdb': None, 'matcher': MATCHER}
        if item:
            media = media or item.get('media_type')
            entry.update(tmdb=f"{media}/{item['id']}", name=item.get('name') or item.get('title') or '',
                         year=_year(item), poster_path=item.get('poster_path'), backdrop_path=item.get('backdrop_path'))
        return entry

    # ---- corrections ----
    async def set_match(self, title: str, reference: str) -> dict:
        """Use this TMDB show or movie for a title from now on"""
        parsed = parse_reference(reference)
        if not normalise(title) or parsed is None:
            raise ArtworkError('Give a TMDB link such as https://www.themoviedb.org/tv/1234 or tv/1234')
        media, number = parsed
        item = await self._get(f'/{media}/{number}', {})
        self._entries[normalise(title)] = self._entry(title, item, 'user', media)
        self._save()
        logger.info('Artwork for %s set by the user to %s/%d', title, media, number)
        return self._entries[normalise(title)]

    def set_none(self, title: str) -> None:
        """Show no picture for a title from now on"""
        if normalise(title):
            self._entries[normalise(title)] = self._entry(title, None, 'user')
            self._save()

    def forget(self, title: str) -> None:
        """Drop what is known about a title, so the next request searches again"""
        self._failed.pop(normalise(title), None)
        if self._entries.pop(normalise(title), None) is not None:
            self._save()

    async def search(self, query: str, hint: Hint | None = None) -> list[dict]:
        """TMDB's shows and movies for a search on the artwork page, the likeliest first, each with its score
        ('match', 0-100). When none is close, shorter forms of the query are searched too."""
        query = (query or '').strip()
        if not normalise(query):
            return []
        found: dict[str, dict] = {}
        self._add_results(found, query, await self._search(query))
        if max((item['match'] for item in found.values()), default=0) < LIKELY_MATCH:
            for shorter in shorter_queries(query):
                self._add_results(found, query, await self._search(shorter))
        kind = (hint or Hint()).media
        ranked = sorted(found.values(), reverse=True, key=lambda item: (
            item['_exact'], item['match'] + (MEDIA_PREFERENCE if item['media'] == kind else 0), item['_popularity']))
        for item in ranked:
            del item['_exact'], item['_popularity']
        return ranked

    def _add_results(self, found: dict[str, dict], query: str, results: list[dict]) -> None:
        for item in results:
            if item.get('media_type') not in ('tv', 'movie') or not isinstance(item.get('id'), int):
                continue
            reference = f"{item['media_type']}/{item['id']}"
            if reference in found:
                continue
            name = item.get('name') or item.get('title') or ''
            original = item.get('original_name') or item.get('original_title') or ''
            poster = item.get('poster_path')
            found[reference] = {'tmdb': reference, 'media': item['media_type'], 'name': name, 'year': _year(item),
                                'original': original, 'overview': item.get('overview') or '',
                                'thumbnail': self.thumbnail(poster) if poster else None,
                                'match': max(likeness(query, name), likeness(query, original) if original else 0),
                                '_exact': _exactness(query, item), '_popularity': item.get('popularity') or 0}

    def thumbnail(self, path: str) -> str | None:
        """The address of a small copy of a TMDB poster, for a browser to load"""
        return self._images + THUMBNAIL_SIZE + path if IMAGE_PATH.fullmatch(path or '') else None

    @property
    def images_origin(self) -> str:
        """Where TMDB's pictures are served from (for the page's Content-Security-Policy)"""
        parts = urlsplit(self._images)
        return f'{parts.scheme}://{parts.netloc}'

    # ---- TMDB ----
    async def _search(self, title: str) -> list[dict]:
        answer = await self._get('/search/multi', {'query': title, 'include_adult': 'false'})
        return answer.get('results') or []

    async def _get(self, path: str, params: dict) -> dict:
        headers = {'Accept': 'application/json'}
        if self._key.startswith('eyJ'):  # an API read access token
            headers['Authorization'] = f'Bearer {self._key}'
        else:  # an API key
            params = {**params, 'api_key': self._key}
        for wait in (*self._retry, None):
            async with self._calls:
                try:
                    async with self._session().get(self._api + path, params=params, headers=headers) as response:
                        if response.status == 200:
                            return await response.json()
                        if response.status != 429 or wait is None:
                            raise ArtworkError(f'TMDB answered HTTP {response.status}')
                except (TimeoutError, aiohttp.ClientError, ValueError) as error:
                    raise ArtworkError(f'TMDB did not answer ({type(error).__name__})') from None
            await asyncio.sleep(wait)
        raise ArtworkError('TMDB did not answer')

    async def _download(self, url: str, file: Path) -> None:
        async with self._calls:
            try:
                async with self._session().get(url) as response:
                    if response.status != 200:
                        raise ArtworkError(f'HTTP {response.status}')
                    data = await response.read()
            except (TimeoutError, aiohttp.ClientError) as error:
                raise ArtworkError(type(error).__name__) from None
        self._folder.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix('.part')
        temporary.write_bytes(data)
        os.replace(temporary, file)

    def _session(self) -> aiohttp.ClientSession:
        if self._http is None:
            raise ArtworkError('Artwork is not open')
        return self._http


def _names(item: dict, field: str) -> list[str]:
    return [x['name'] for x in item.get(field) or [] if isinstance(x, dict) and x.get('name')]


def _rating(item: dict) -> float | None:
    """TMDB's user score out of 10, or None when nobody has voted"""
    rating = item.get('vote_average')
    return round(float(rating), 1) if item.get('vote_count') and isinstance(rating, (int, float)) else None


def _show_parts(item: dict) -> dict:
    """What only a show has: seasons, episodes and its networks"""
    return {'seasons': item.get('number_of_seasons'), 'episodes': item.get('number_of_episodes'),
            'networks': _names(item, 'networks')}


def summarise(reference: str, item: dict) -> dict:
    """The parts of TMDB's page for a show or movie ('tv/1234', 'movie/5678') that a guide shows"""
    media = reference.split('/', 1)[0]
    run_times = item.get('episode_run_time') or [None]
    return {
        'tmdb': reference, 'link': f'{TMDB_SITE}/{reference}', 'media': media,
        'name': item.get('name') or item.get('title') or '', 'year': _year(item),
        'tagline': item.get('tagline') or '', 'overview': item.get('overview') or '',
        'genres': _names(item, 'genres'), 'rating': _rating(item), 'votes': item.get('vote_count') or 0,
        'runtime': item.get('runtime') or run_times[0],
        **(_show_parts(item) if media == 'tv' else {'seasons': None, 'episodes': None, 'networks': []}),
        'status': item.get('status') or '',
        'first_aired': item.get('first_air_date') or item.get('release_date') or '',
        'last_aired': item.get('last_air_date') or '',
    }


def tmdb_link(entry: dict) -> str | None:
    """The page of an entry's show or movie on TMDB, or on TVmaze"""
    reference = entry.get('tmdb')
    if not reference:
        return None
    if reference.startswith('tvmaze/'):
        return f"{TVMAZE_SITE}/{reference.split('/')[1]}"
    return f'{TMDB_SITE}/{reference}'
