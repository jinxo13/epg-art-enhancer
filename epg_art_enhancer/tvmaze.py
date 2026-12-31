"""TVmaze, for series TMDB has no picture of. Only a show with exactly the title counts."""
from __future__ import annotations

import asyncio

import aiohttp

API = 'https://api.tvmaze.com'
PICTURES = 'https://static.tvmaze.com/'
SITE = 'https://www.tvmaze.com/shows'
PAUSE_SECONDS = 0.55  # TVmaze allows 20 requests in 10 seconds
RETRY_SECONDS = (5, 15)


class TvMazeError(Exception):
    """TVmaze could not be asked"""


class TvMaze:
    def __init__(self, api_url: str = API, pictures_url: str = PICTURES, pause: float = PAUSE_SECONDS,
                 retry: tuple[float, ...] = RETRY_SECONDS):
        self._api, self._pictures, self._pause, self._retry = api_url, pictures_url, pause, retry
        self._turn = asyncio.Lock()

    async def find(self, session: aiohttp.ClientSession, title: str, normalise) -> dict | None:
        """The show called exactly this that has a picture, as {id, name, year, picture}, or None"""
        async with self._turn:
            for wait in (*self._retry, None):
                await asyncio.sleep(self._pause)
                try:
                    async with session.get(self._api + '/search/shows', params={'q': title}) as response:
                        if response.status != 200:
                            raise TvMazeError(f'TVmaze answered HTTP {response.status}')
                        results = await response.json()
                    break
                except (TimeoutError, aiohttp.ClientError, ValueError, TvMazeError) as error:
                    if wait is None:
                        raise TvMazeError(f'TVmaze did not answer ({type(error).__name__})') from None
                    await asyncio.sleep(wait)
        for result in results:
            show = result.get('show') or {}
            picture = (show.get('image') or {}).get('medium') or ''
            if normalise(show.get('name') or '') == normalise(title) and picture.startswith(self._pictures):
                return {'id': show['id'], 'name': show['name'], 'year': (show.get('premiered') or '')[:4],
                        'picture': picture}
        return None
