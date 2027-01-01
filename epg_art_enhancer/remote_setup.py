"""Settings given by FetchTVWeb's Setup page: the TMDB key. Only a program with SETUP_TOKEN may give them."""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path

import aiohttp
from aiohttp import web

from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.guide import Guide
from epg_art_enhancer.tmdb import TMDB_API, credentials

log = logging.getLogger(__name__)
KEY_FILE = 'tmdb-key.json'
KEY = re.compile(r'[A-Za-z0-9._-]{16,2000}', re.ASCII)  # an API key, or an API read access token
TIMEOUT = aiohttp.ClientTimeout(total=15)


def saved_key(folder: Path) -> str:
    """The TMDB key given by the Setup page, or ''"""
    try:
        key = json.loads((folder / KEY_FILE).read_text())['key']
    except (OSError, ValueError, KeyError, TypeError):
        return ''
    return key if isinstance(key, str) and KEY.fullmatch(key) else ''


def save_key(folder: Path, key: str) -> None:
    """Keeps it over restarts, readable by this server's user only"""
    path = folder / KEY_FILE
    temporary = path.with_suffix('.tmp')
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as file:
        json.dump({'key': key}, file)
    temporary.replace(path)


class Pictures:
    """The artwork in use, which a key given later can bring into being"""

    def __init__(self, current: Artwork | None, guide: Guide, make: Callable[[str], Artwork] | None = None,
                 api_url: str = TMDB_API):
        self.current, self.guide, self.make, self.api_url = current, guide, make, api_url

    def use_key(self, key: str) -> None:
        if self.current is not None:
            self.current.use_key(key)
            self.guide.rebuild()  # what the old key could not find
            return
        artwork = self.make(key)
        artwork.open()
        self.current = artwork
        self.guide.use_artwork(artwork)

    async def close(self) -> None:
        if self.current is not None:
            await self.current.close()


async def key_works(key: str, api_url: str) -> bool | None:
    """Whether TMDB takes the key; None when it could not be asked"""
    params, headers = credentials(key, {})
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session, \
                session.get(api_url + '/configuration', params=params, headers=headers,
                            allow_redirects=False) as response:
            return {200: True, 401: False}.get(response.status)
    except (TimeoutError, aiohttp.ClientError) as error:
        log.warning('TMDB could not be asked about a key: %s', type(error).__name__)  # its words can hold the key
        return None


def authorised(request: web.Request, token: str) -> bool:
    given = request.headers.get('Authorization', '')
    return bool(token) and hmac.compare_digest(given.encode(), f'Bearer {token}'.encode())


async def set_key(request: web.Request, pictures: Pictures, token: str) -> web.Response:
    if not authorised(request, token):
        return web.json_response({'error': 'The setup token is not right'}, status=401)
    try:
        given = await request.json() if request.content_type == 'application/json' else None
    except ValueError:
        given = None
    key = given.get('key') if isinstance(given, dict) else None
    if not isinstance(key, str) or not KEY.fullmatch(key.strip()):
        return web.json_response({'error': 'That is not a TMDB key. Copy the API Key, or the API Read Access Token'},
                                 status=400)
    key = key.strip()
    works = await key_works(key, pictures.api_url)
    if works is None:
        return web.json_response({'error': 'TMDB could not be asked. Try again shortly'}, status=502)
    if not works:
        return web.json_response({'error': 'TMDB does not accept that key'}, status=422)
    try:
        save_key(pictures.guide.folder, key)
    except OSError as error:
        log.error('The TMDB key could not be saved: %s', error)
        return web.json_response({'error': 'The key could not be saved'}, status=500)
    pictures.use_key(key)
    log.info('A new TMDB key is in use')
    return web.json_response({'ok': True})
