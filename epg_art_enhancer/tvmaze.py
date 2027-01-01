"""TVmaze, for series TMDB has no picture of. Only a show with exactly the title counts."""
from __future__ import annotations

import asyncio
import time

import aiohttp

API = 'https://api.tvmaze.com'
PICTURES = 'https://static.tvmaze.com/'
SITE = 'https://www.tvmaze.com/shows'
PAUSE_SECONDS = 0.55  # TVmaze allows 20 requests in 10 seconds
RETRY_SECONDS = (5, 15)
LEAVE_SECONDS = 900  # once it has not answered at all, ask nothing for this long


class TvMazeError(Exception):
    """TVmaze could not be asked"""


class TvMaze:
    def __init__(self, api_url: str = API, pictures_url: str = PICTURES, pause: float = PAUSE_SECONDS,
                 retry: tuple[float, ...] = RETRY_SECONDS):
        self._api, self._pictures, self._pause, self._retry = api_url, pictures_url, pause, retry
        self._turn = asyncio.Lock()
        self._ask_from = 0.0

    async def find(self, session: aiohttp.ClientSession, title: str, normalise) -> dict | None:
        """The show called exactly this that has a picture, as {id, name, year, picture}, or None"""
        async with self._turn:
            if time.monotonic() < self._ask_from:
                raise TvMazeError('TVmaze did not answer a while ago')
            results = await self._ask(session, title)
        for result in results:
            show = result.get('show') or {}
            picture = (show.get('image') or {}).get('medium') or ''
            if normalise(show.get('name') or '') == normalise(title) and picture.startswith(self._pictures):
                return {'id': show['id'], 'name': show['name'], 'year': (show.get('premiered') or '')[:4],
                        'picture': picture}
        return None

    async def _ask(self, session: aiohttp.ClientSession, title: str) -> list[dict]:
        for wait in (*self._retry, None):
            await asyncio.sleep(self._pause)
            try:
                async with session.get(self._api + '/search/shows', params={'q': title}) as response:
                    if response.status != 200:
                        raise TvMazeError(f'TVmaze answered HTTP {response.status}')
                    return await response.json()
            except (TimeoutError, aiohttp.ClientError, ValueError, TvMazeError) as error:
                if wait is None:
                    self._ask_from = time.monotonic() + LEAVE_SECONDS
                    raise TvMazeError(f'TVmaze did not answer ({type(error).__name__})') from None
                await asyncio.sleep(wait)
        return []
