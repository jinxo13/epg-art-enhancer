"""Show and movie artwork from TMDB (TVmaze when TMDB has none), matched by title and checked against the guide.

A title is matched strictly: a TMDB show or movie of the same name, letter for letter once case, accents and
punctuation are set aside; failing that also a leading 'The', the spaces between words and British spellings.

The guide then gets a say, but only with proof: an episode title or an episode's first air date found in a show's
season, or a film's year. Proof changes the match. Without it, a film is dropped for numbered episodes (no picture
is better than a wrong one), and a show without any of the guide's seasons gives way to one of the same name that
has them. A user's correction on the /artwork page always wins.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from epg_art_enhancer.cache import Entry, Retention, Store, clear_files, touch
from epg_art_enhancer.clues import TitleClues
from epg_art_enhancer.matching import (
    SHOPPING,
    Hint,
    _exactness,
    _year,
    choose,
    clean_title,
    likeness,
    normalise,
    shorter_queries,
    without_prefix,
)
from epg_art_enhancer.proof import Proof
from epg_art_enhancer.tmdb import (
    LOOKUPS_AT_ONCE,
    TMDB_API,
    TMDB_IMAGES,
    TMDB_RETRY_SECONDS,
    ArtworkError,
    length,
    parse_reference,
    summarise,
)
from epg_art_enhancer.tvmaze import TvMaze, TvMazeError

logger = logging.getLogger(__name__)

LENGTHS_KEPT = 2000
KINDS = {'poster': ('poster_path', 'w500'), 'landscape': ('backdrop_path', 'w780')}
STILL_SIZE = 'w780'
THUMBNAIL_SIZE = 'w154'  # posters shown on the artwork page's search results
IMAGE_PATH = re.compile(r'/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)')
NOT_FOUND_RETRY_SECONDS = 30 * 86400  # look again for a title TMDB did not have
ERROR_RETRY_SECONDS = 3600  # after TMDB failed to answer, do not ask about that title again for this long
MATCHER = 4  # raised when matching improves: titles not found by an older matcher are looked up again
LIKELY_MATCH = 85  # a fuzzy score (0-100) this high needs no searches for shorter forms of the title
PROOF_RETRY_SECONDS = 30 * 86400  # look again for clues proving a match that none had proved
SAVE_EVERY = 50
SEASONS_KEPT = 200
SEASONS_SEARCHED = 40  # the most seasons looked through for an episode's title or description
SHORTEST_DESCRIPTION = 40  # less than this is too little to compare
SAME_DESCRIPTION = 85  # a likeness score (0-100)
APOSTROPHES = re.compile('[\'\u2019]')
NO_EPISODE_NAME = re.compile(r'(episode)?\d*')  # says nothing about which episode it is
MEDIA_PREFERENCE = 3  # added to the score of a result of the kind the guide's details point to, for ordering
DETAILS_MAX_AGE_SECONDS = 7 * 86400  # a show's details (seasons, rating) are fetched again after this long
REFRESH_SECONDS = 30 * 86400  # how often a matched title's picture paths are read again
REFRESH_EACH_BUILD = 100


def _plain(name: str) -> str:
    """An episode's title for comparing: "Zac's" may be written with either apostrophe, "Freefall" as "Free Fall" """
    return ''.join(word for word in normalise(APOSTROPHES.sub('', name)).split() if word != 'part')


def _told(episodes: list[dict], name: str, said: str, number: int | None, its_season: bool) -> dict | None:
    """The episode with the guide's title, else the one its description is of: it reads much as TMDB's overview does,
    or (within the guide's season) names a guest star of that episode alone. Of two with a title, the guide's number."""
    titled = [e for e in episodes if name and e['name'] == name]
    if titled:
        return next((e for e in titled if e['number'] == number), titled[0])
    if len(said) < SHORTEST_DESCRIPTION:
        return None
    alike = [e for e in episodes if len(e['overview']) >= SHORTEST_DESCRIPTION
             and likeness(said, e['overview']) >= SAME_DESCRIPTION]
    if alike:
        return max(alike, key=lambda e: likeness(said, e['overview']))
    guested = [e for e in episodes if its_season
               and any(' ' in guest and f' {guest} ' in f' {said} ' for guest in e['guests'])]
    return guested[0] if len(guested) == 1 else None


def _number(text: str) -> int | None:
    return int(text) if re.fullmatch(r'\d{1,5}', text, re.ASCII) else None


def _place(season: int, episode: dict) -> tuple[str, str]:
    """An episode's address below its show's, and its still's path"""
    return f"/season/{season}/episode/{episode['number']}", episode['still']


def _whole(details: dict) -> bool:
    """Whether kept details have all that is asked of TMDB now: the cast, with their ids and photos"""
    return 'cast' in details and all('profile' in person and 'id' in person for person in details['cast'])


class Artwork(Proof):
    """Looks titles up on TMDB and keeps the matches and images in a folder"""

    def __init__(self, api_key: str, folder: Path, clock=time.time, api_url: str = TMDB_API,
                 images_url: str = TMDB_IMAGES, tvmaze: TvMaze | None = None,
                 retry: tuple[float, ...] = TMDB_RETRY_SECONDS, retention: Retention | None = None):
        self._key = api_key
        self._api = api_url
        self._images = images_url
        self._folder = folder
        self._store = Store(folder)
        self._keep = retention or Retention()
        self._clock = clock
        self._http: aiohttp.ClientSession | None = None
        self._failed: dict[str, float] = {}  # title key: when TMDB last failed to answer about it
        self._locks: dict[str, asyncio.Lock] = {}
        self._calls = asyncio.Semaphore(LOOKUPS_AT_ONCE)
        self._lengths: dict[str, dict] = {}  # by reference, for the artwork page
        self._tvmaze = tvmaze or TvMaze()
        self._retry = retry
        self._batch = False
        self._unsaved = 0
        self._seasons: dict[str, dict] = {}  # TMDB answers shared by the titles of one prepare
        self._season_lists: dict[str, tuple[float, list]] = {}  # season: when asked for and its episodes
        self._people: dict[int, str] = {}  # TMDB's person id: their page
        self._failures = 0  # titles TMDB or TVmaze could not answer about in the last prepare
        self._store.load()

    def use_key(self, key: str) -> None:
        """Another TMDB key from now on: titles that could not be looked up are tried again"""
        self._key = key
        self._failed.clear()
        self._unanswered = 0

    def open(self) -> None:
        """Start the HTTP session (inside the event loop)"""
        self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()

    @property
    def _entries(self) -> dict[str, Entry]:
        return self._store.entries

    async def _save(self) -> None:
        """Write the matches; while the guide is prepared, only now and then"""
        if self._batch:
            self._unsaved += 1
            if self._unsaved < SAVE_EVERY:
                return
        self._unsaved = 0
        await self._store.save_in_background()

    def counts(self) -> dict[str, int]:
        entries = [e for k, e in self._entries.items() if '|' not in k]
        return {'artwork_titles': len(entries), 'artwork_matches': sum(1 for e in entries if e.get('poster_path')),
                'artwork_failures': self._failures}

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

    async def _found(self, title: str, hint: Hint | None, key: str) -> dict | None:
        """The entry of a title, or of the variant of it that key names, looked up first if needed; None for a title
        that gets no artwork"""
        name, hint = normalise(title), hint or Hint()
        default = self._entries.get(name)
        if not name or (hint.skipped and (default or {}).get('source') != 'user'):
            return None
        entry = self.lookup(title, key) if key else None
        return await self._match(name, title, hint) if entry is None or entry is default else entry

    async def image(self, title: str, kind: str, hint: Hint | None = None, key: str = '') -> Path | None:
        """The saved image file of a title ('poster' or 'landscape'), looking it up first if needed"""
        if kind not in KINDS:
            return None
        entry = await self._found(title, hint, key)
        path = (entry or {}).get(KINDS[kind][0])
        if not path:
            return None
        self._store.use(normalise(title), self._clock())
        file = self._image_file(entry, kind)
        touch(file, self._clock)
        if not file.exists():
            url = self._images + KINDS[kind][1] + path if path.startswith('/') else path  # TVmaze's are whole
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
        reference = (await self._found(title, hint, variant) or {}).get('tmdb')
        if not reference or reference.startswith('tvmaze/'):
            return None
        self._store.use(normalise(title), self._clock())
        file = self._details_file(reference)
        touch(file, self._clock)
        kept = self._read_details(file)
        if self._fresh(kept, reference):
            return kept
        async with self._locks.setdefault('details:' + reference, asyncio.Lock()):
            kept = self._read_details(file)
            if self._fresh(kept, reference):
                return kept  # another request fetched them meanwhile
            credit = 'aggregate_credits' if reference.startswith('tv/') else 'credits'
            try:
                item = await self._get(f'/{reference}', {'append_to_response': credit})
            except ArtworkError as error:
                logger.info('Could not fetch the details of %s: %s', title, error)
                return kept if kept and kept.get('tmdb') == reference else None
            details = {**summarise(reference, item), 'fetched': int(self._clock())}
            self._folder.mkdir(parents=True, exist_ok=True)
            temporary = file.with_suffix('.tmp')
            temporary.write_text(json.dumps(details, indent=1, sort_keys=True), encoding='utf-8')
            os.replace(temporary, file)
            return details

    def _fresh(self, kept: dict | None, reference: str) -> bool:
        """Whether kept details are this show's, complete and not too old"""
        return bool(kept) and kept.get('tmdb') == reference and _whole(kept) \
            and self._clock() - kept.get('fetched', 0) < DETAILS_MAX_AGE_SECONDS

    async def episode_link(self, details: dict, season: str, episode: str, subtitle: str = '',
                           description: str = '') -> str | None:
        """TMDB's page for the episode of the show in details that the guide means (see _episode)"""
        found = await self._episode(details, season, episode, subtitle, description)
        return details['link'] + found[0] if found else None

    async def still(self, title: str, season: str, episode: str, hint: Hint | None = None,
                    key: str = '', subtitle: str = '', description: str = '') -> Path | None:
        """The image file of TMDB's picture from an episode, found as episode_link does"""
        details = await self.details(title, hint, key)
        found = details and await self._episode(details, season, episode, subtitle, description)
        if not found or not IMAGE_PATH.fullmatch(found[1]):
            return None
        mark = hashlib.sha256(found[1].encode()).hexdigest()[:8]
        file = self._folder / f"{details['tmdb'].replace('/', '-')}-still-{mark}{Path(found[1]).suffix}"
        touch(file, self._clock)
        if not file.exists():
            try:
                await self._download(self._images + STILL_SIZE + found[1], file)
            except ArtworkError as error:
                logger.info('Could not fetch a still of %s: %s', title, error)
                return None
        return file

    async def _episode(self, details: dict, season: str, episode: str, subtitle: str,
                       description: str) -> tuple[str, str] | None:
        """(the episode's address below the show's, its still's path) of the episode the guide means: the one with
        its title, else its description, looking in its season first and then the others; failing both, the one with
        its season and episode numbers. Guides number some shows differently from TMDB, so what an episode is called
        and about says more than its number."""
        reference = details.get('tmdb') or ''
        if not reference.startswith('tv/'):
            return None
        season, episode = _number(season), _number(episode)
        name = _plain(subtitle)
        if NO_EPISODE_NAME.fullmatch(name):
            name = ''
        said = normalise(description)
        if name or len(said) >= SHORTEST_DESCRIPTION:
            others = list(range(1, min(details.get('seasons') or 0, SEASONS_SEARCHED) + 1))
            for where in dict.fromkeys(others if season is None else [season, *others]):
                found = _told(await self._season_episodes(reference, where), name, said, episode, where == season)
                if found:
                    return _place(where, found)
        if season is None or episode is None:
            return None
        listed = await self._season_episodes(reference, season)
        return next((_place(season, e) for e in listed if e['number'] == episode), None)

    async def person_link(self, person: int) -> str:
        """An actor's page on IMDb, or on TMDB when TMDB knows of none or cannot say"""
        link = self._people.get(person)
        if link:
            return link
        fallback = f'https://www.themoviedb.org/person/{person}'
        try:
            item = await self._get(f'/person/{person}/external_ids', {})
        except ArtworkError as error:
            logger.debug('No IMDb id for person %s: %s', person, error)
            return fallback
        imdb = str(item.get('imdb_id') or '')
        link = f'https://www.imdb.com/name/{imdb}/' if re.fullmatch(r'nm\d{1,10}', imdb, re.ASCII) else fallback
        self._people[person] = link
        return link

    async def _season_episodes(self, reference: str, season: int) -> list[dict]:
        """A season's episodes, kept in memory for a day"""
        path = f'/{reference}/season/{season}'
        asked, episodes = self._season_lists.get(path, (None, []))
        if asked is None or self._clock() - asked >= DETAILS_MAX_AGE_SECONDS:
            try:
                item = await self._get(path, {})
            except ArtworkError as error:  # TMDB may have no such season
                logger.debug('No season at %s: %s', path, error)
                return []
            episodes = [{'number': e.get('episode_number'), 'name': _plain(e.get('name') or ''),
                         'overview': normalise(e.get('overview') or ''), 'still': e.get('still_path') or '',
                         'guests': [normalise(g.get('name') or '') for g in e.get('guest_stars') or []]}
                        for e in item.get('episodes') or []]
            if len(self._season_lists) >= SEASONS_KEPT:
                self._season_lists.clear()
            self._season_lists[path] = (self._clock(), episodes)
        return episodes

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
                self._failures += 1
                return entry
            if self._entries.get(key) is not entry:  # corrected while TMDB was being asked: that stands
                return self._entries.get(key)
            self._entries[key] = self._entry(title, found, 'search')
            await self._save()
            logger.info('Artwork for %s: %s', title,
                        f"{self._entries[key]['tmdb']} ({self._entries[key]['name']})" if found else 'none on TMDB')
            return self._entries[key]

    # ---- the guide's say ----
    async def prepare(self, titles: Mapping[str, TitleClues]) -> None:
        """Match every title of the guide and check the matches against its clues"""
        self._batch = True
        self._failures = self._unanswered = 0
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
            await self._refresh(titles)
            self._clear_out(set(titles))
        finally:
            self._batch = False
            self._seasons.clear()
            await self._save()

    async def _refresh(self, titles: Mapping[str, TitleClues]) -> None:
        """Read again the picture paths of some of the guide's matches: TMDB changes a show's poster now and
        then"""
        now = self._clock()
        due = [k for k in titles if (e := self._entries.get(k)) and (e.get('tmdb') or '').startswith(('tv/', 'movie/'))
               and now - e.get('refreshed', e.get('checked', 0)) > REFRESH_SECONDS]
        for key in due[:REFRESH_EACH_BUILD]:
            entry = self._entries[key]
            try:
                item = await self._get(f"/{entry['tmdb']}", {})
            except ArtworkError as error:
                logger.info('Could not refresh %s: %s', entry.get('title'), error)
                continue
            if self._entries.get(key) is entry:  # not corrected meanwhile
                self._entries[key] = {**entry, 'refreshed': int(now),
                                      'poster_path': item.get('poster_path') or entry.get('poster_path'),
                                      'backdrop_path': item.get('backdrop_path') or entry.get('backdrop_path')}

    def _clear_out(self, wanted: set[str]) -> None:
        now = self._clock()
        matches = self._store.clear_entries(wanted, self._keep, now)
        for key in wanted:  # what the guide links to stays
            entry = self._entries.get(key) or {}
            for kind, (field, _) in KINDS.items():
                if entry.get(field):
                    touch(self._image_file(entry, kind), self._clock)
        files = clear_files(self._folder, self._keep.files, now)
        self._locks = {k: lock for k, lock in self._locks.items() if lock.locked()}
        self._failed = {k: at for k, at in self._failed.items() if now - at < ERROR_RETRY_SECONDS}
        if matches or files:
            logger.info('Cleared out %d unused matches and %d unused files', matches, files)

    def _image_file(self, entry: Entry, kind: str) -> Path:
        """Named for the picture as well as the show, so that a changed poster is fetched"""
        path = entry[KINDS[kind][0]]
        mark = hashlib.sha256(path.encode()).hexdigest()[:8]
        return self._folder / f"{entry['tmdb'].replace('/', '-')}-{kind}-{mark}{Path(path).suffix or '.jpg'}"

    async def _resolve_safely(self, key: str, clues: TitleClues) -> None:
        try:
            await self.resolve(key, clues)
        except (ArtworkError, TvMazeError) as error:  # checked again at the next build
            logger.info('Could not check %s: %s', clues.title, error)
            self._failures += 1
        except Exception:  # one title's trouble must not stop the others
            logger.warning('Could not check %s', clues.title, exc_info=True)
            self._failures += 1

    async def resolve(self, key: str, clues: TitleClues) -> None:
        if clues.hint.skipped:
            return
        entry = await self._match(key, clues.title, clues.hint)
        if entry is None or entry.get('source') == 'user' or self._weighed(entry, clues):
            return
        current = entry.get('tmdb')
        candidates = await self._candidates(clues, current)
        described, proven = await self._weigh(clues, candidates, current)
        decided = {**described, **proven}  # proof beats a description
        variants: dict[str, str] = {}
        if decided:
            chosen = decided[max(proven or described, key=lambda c: clues.channels[c].count)]
            result = entry
            if chosen != current and candidates[chosen].get('poster_path'):
                result = self._entry(clues.title, candidates[chosen], 'search')
            pictured = {ref for ref, item in candidates.items() if item.get('poster_path')} - {result.get('tmdb')}
            variants = {channel: ref for channel, ref in decided.items() if ref in pictured}
        else:
            result = await self._without_proof(entry, candidates, clues)
        if not result.get('poster_path') and clues.numbered:
            result = await self._from_tvmaze(clues) or result
        if self._entries.get(key) is not entry:  # corrected meanwhile: that stands
            return
        for ref in set(variants.values()):
            self._entries[f'{key}|{ref}'] = self._entry(clues.title, candidates[ref], 'search')
        self._entries[key] = {**result, 'clued': int(self._clock()), 'clues': clues.signature,
                              'variants': variants}
        if result.get('tmdb') != current:
            logger.info('Artwork for %s: %s instead of %s', clues.title, result.get('tmdb'), current)
        await self._save()

    def _weighed(self, entry: dict, clues: TitleClues) -> bool:
        """Whether a match was checked against these clues, or against others not long ago"""
        checked = entry.get('clued')
        return checked is not None and (entry.get('clues') == clues.signature
                                        or self._clock() - checked < PROOF_RETRY_SECONDS)

    async def _weigh(self, clues: TitleClues, candidates: dict[str, dict],
                     current: str | None) -> tuple[dict[str, str], dict[str, str]]:
        """By channel, the reference its descriptions point to, and the one its clues prove"""
        described, proven = {}, {}
        for channel, said in clues.channels.items():
            likely = self._described(candidates, said, current)
            if likely:
                described[channel] = likely
            scores = {ref: await self._proof(ref, item, said, clues) for ref, item in candidates.items()}
            best = max(scores, key=scores.get, default=None)
            if best and scores[best] > 0:
                proven[channel] = current if scores.get(current, 0) >= scores[best] else best
        return described, proven

    async def _without_proof(self, entry: dict, candidates: dict[str, dict], clues: TitleClues) -> dict:
        """The match when nothing proves one: the present one, unless the guide's episodes rule it out"""
        current = entry.get('tmdb') or ''
        if current.startswith('movie/') and any(c.episodes for c in clues.channels.values()):
            return self._entry(clues.title, None, 'search')  # a film cannot have numbered episodes
        other = await self._with_the_seasons(current, candidates, clues) if current.startswith('tv/') else None
        return self._entry(clues.title, candidates[other], 'search') if other else entry

    def variants(self, title: str) -> dict[str, str]:
        """For a title that means different shows on different channels: channel to reference"""
        entry = self.entry(title) or {}
        return {} if entry.get('source') == 'user' else entry.get('variants') or {}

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
        self._store.save()
        logger.info('Artwork for %s set by the user to %s/%d', title, media, number)
        return self._entries[normalise(title)]

    def set_none(self, title: str) -> None:
        """Show no picture for a title from now on"""
        if normalise(title):
            self._entries[normalise(title)] = self._entry(title, None, 'user')
            self._store.save()

    def forget(self, title: str) -> None:
        """Drop what is known about a title, so the next request searches again"""
        self._failed.pop(normalise(title), None)
        if self._entries.pop(normalise(title), None) is not None:
            self._store.save()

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

    async def lengths(self, references: list[str]) -> dict[str, dict]:
        """How long each of these shows and movies is (see length), leaving out any TMDB does not answer for"""
        async def look_up(reference: str) -> None:
            if reference not in self._lengths:
                try:
                    self._lengths[reference] = length(await self._get(f'/{reference}', {}))
                except ArtworkError as error:
                    logger.info('Could not fetch the length of %s: %s', reference, error)

        if len(self._lengths) > LENGTHS_KEPT:
            self._lengths.clear()
        await asyncio.gather(*(look_up(reference) for reference in set(references)))
        return {reference: self._lengths[reference] for reference in references if reference in self._lengths}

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
