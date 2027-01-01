"""TMDB: asking it, and reading what it answers"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

import aiohttp

from epg_art_enhancer.matching import _year
from epg_art_enhancer.tvmaze import SITE as TVMAZE_SITE

TMDB_API = 'https://api.themoviedb.org/3'
TMDB_IMAGES = 'https://image.tmdb.org/t/p/'
TMDB_SITE = 'https://www.themoviedb.org'
LOOKUPS_AT_ONCE = 4
TMDB_RETRY_SECONDS = (2, 5)  # waits after TMDB says to slow down
GIVE_UP = 8  # requests in a row without an answer: ask no more while the guide is being prepared
REFERENCE = re.compile(r'(?:themoviedb\.org/)?(tv|movie)/(\d+)', re.IGNORECASE)


class ArtworkError(Exception):
    """TMDB could not be asked, or refused (the message never holds the API key)"""


CAST_SHOWN = 8


def parse_reference(text: str) -> tuple[str, int] | None:
    """('tv' or 'movie', id) from a TMDB link (https://www.themoviedb.org/tv/1234-name) or 'tv/1234'"""
    match = REFERENCE.search(text or '')
    return (match.group(1).lower(), int(match.group(2))) if match else None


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


def _cast(item: dict) -> list[dict]:
    """The leading players, who they play and TMDB's path of their photo, from a show's aggregate_credits or a movie's credits"""
    listed = (item.get('aggregate_credits') or item.get('credits') or {}).get('cast') or []
    return [{'name': person['name'],
             'character': person.get('character') or next((r.get('character') for r in person.get('roles') or []), '')
             or '', 'profile': person.get('profile_path') or '', 'id': person.get('id')}
            for person in listed if person.get('name')][:CAST_SHOWN]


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
        'cast': _cast(item),
        'first_aired': item.get('first_air_date') or item.get('release_date') or '',
        'last_aired': item.get('last_air_date') or '',
    }


def length(item: dict) -> dict:
    """How long a show's episodes or a movie last, in minutes, and a show's seasons; None where TMDB does not say"""
    minutes = item.get('runtime') or next(iter(item.get('episode_run_time') or []), None) or (
        item.get('last_episode_to_air') or {}).get('runtime')
    return {'minutes': minutes or None, 'seasons': item.get('number_of_seasons')}


def tmdb_link(entry: dict) -> str | None:
    """The page of an entry's show or movie on TMDB, or on TVmaze"""
    reference = entry.get('tmdb')
    if not reference:
        return None
    if reference.startswith('tvmaze/'):
        return f"{TVMAZE_SITE}/{reference.split('/')[1]}"
    return f'{TMDB_SITE}/{reference}'


def credentials(key: str, params: dict) -> tuple[dict, dict]:
    """A request's parameters and headers, with the key where its kind goes"""
    headers = {'Accept': 'application/json'}
    if key.startswith('eyJ'):  # an API read access token
        headers['Authorization'] = f'Bearer {key}'
    else:  # an API key
        params = {**params, 'api_key': key}
    return params, headers


class Tmdb:
    """The requests. Whoever uses this sets _key, _api, _retry, _calls, _folder and _http"""
    _batch = False  # the guide is being prepared
    _unanswered = 0  # requests in a row

    @property
    def silent(self) -> bool:
        """Whether TMDB has stopped answering"""
        return self._unanswered >= GIVE_UP

    # ---- TMDB ----
    async def _search(self, title: str) -> list[dict]:
        answer = await self._get('/search/multi', {'query': title, 'include_adult': 'false'})
        return answer.get('results') or []

    async def _get(self, path: str, params: dict) -> dict:
        params, headers = credentials(self._key, params)
        for wait in (*self._retry, None):
            async with self._calls:
                if self._batch and self.silent:  # the guide must not wait for each title to time out
                    raise ArtworkError('TMDB does not answer')
                try:
                    async with self._session().get(self._api + path, params=params, headers=headers) as response:
                        self._unanswered = 0
                        if response.status == 200:
                            return await response.json()
                        if response.status != 429 or wait is None:
                            raise ArtworkError(f'TMDB answered HTTP {response.status}')
                except (TimeoutError, aiohttp.ClientError, ValueError) as error:
                    self._unanswered += 1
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
