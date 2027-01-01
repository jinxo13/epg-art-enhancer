"""The web server: the guide, artwork by title and the page to correct matches"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web
from aiohttp.abc import AbstractAccessLogger

from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.guide import Guide, SourceError
from epg_art_enhancer.matching import Hint, normalise
from epg_art_enhancer.pages import (
    ARTWORK,
    ARTWORK_PATH,
    DETAILS_PATH,
    GUIDE,
    GUIDE_PATH,
    address,
    artwork_html,
    details_page,
    guide_html,
)
from epg_art_enhancer.remote_setup import Pictures, authorised, set_key
from epg_art_enhancer.sources import GUIDES, host, name
from epg_art_enhancer.tmdb import TMDB_API, ArtworkError

log = logging.getLogger(__name__)
ARTWORK_SEARCH_ROWS = 20
ARTWORK_SCRIPT = Path(__file__).parent / 'static' / 'artwork.js'
TOKEN = web.AppKey('token', str)
READERS = web.AppKey('readers', dict)  # who has read the guide, by address: when
MAX_READERS = 20
READERS_FILE = 'readers.json'
SAVE_READERS_AFTER = 60  # seconds: a player that asks often is not written down each time


# ---- the request log ----
class RequestLog(AbstractAccessLogger):
    """One line for each request: who asked, what for, the answer, its size, the time taken and the program"""

    def log(self, request: web.BaseRequest, response: web.StreamResponse, time: float) -> None:
        # The container's own health check, once a minute, is logged only when it fails
        if request.path == '/health' and request.remote == '127.0.0.1' and response.status == 200:
            return
        self.logger.info('%s %s %s %d %d bytes %.0f ms %r', request.remote, request.method, request.path_qs,
                         response.status, response.content_length or 0, time * 1000,  # body_length misses files
                         request.headers.get('User-Agent', '')[:120])


# ---- the guide ----
async def guide_xml(request: web.Request) -> web.StreamResponse:
    guide = request.app[GUIDE]
    if not guide.source:
        return web.Response(status=404, text=f'There is no guide: choose one at {GUIDE_PATH}\n')
    if not guide.path.exists():
        return web.Response(status=503, text='The guide is still being built\n')
    if request.method == 'GET':
        _note_reader(guide.folder, request.app[READERS], request.remote)
    return web.FileResponse(guide.path, headers={'Content-Type': 'application/xml'})


def saved_readers(folder: Path) -> dict:
    """Who had read the guide before a restart, by address: when"""
    try:
        found = json.loads((folder / READERS_FILE).read_text())
        readers = sorted(((str(address), float(when)) for address, when in found.items()), key=lambda item: item[1])
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
    return dict(readers[-MAX_READERS:])


def _note_reader(folder: Path, readers: dict, address: str) -> None:
    """Keeps when each address last read the guide, over restarts too: a player may read it once a day"""
    now = time.time()
    before = readers.pop(address, 0)
    readers[address] = now
    while len(readers) > MAX_READERS:
        del readers[next(iter(readers))]  # the one longest ago
    saved = folder / READERS_FILE
    try:
        # by when it was last saved, not last read: one that reads often is still saved now and then
        if before and saved.exists() and now - saved.stat().st_mtime < SAVE_READERS_AFTER:
            return
        saved.write_text(json.dumps(readers))
    except OSError as error:
        log.warning('Who reads the guide could not be saved: %s', error)


async def guide_page(request: web.Request) -> web.Response:
    return guide_html(request)


async def guide_json(request: web.Request) -> web.Response:
    """The guide in use and those offered, for FetchTVWeb's settings; its address is never given: it can hold a login"""
    guide = request.app[GUIDE]
    # who reads the guide is told only to the Setup page
    readers = {'readers': {address: int(time.time() - when) for address, when in request.app[READERS].items()}} \
        if authorised(request, request.app[TOKEN]) else {}
    return web.json_response({
        **readers, 'iptv': host(guide.iptv) if guide.iptv else '',
        'guide': name(guide.source) if guide.source else '', 'chosen': bool(guide.source) and guide.source != guide.setting,
        'setting': name(guide.setting) if guide.setting else '', 'changing': guide.changing,
        'can_change': bool(guide.public_url), 'guides': list(GUIDES)}, headers={'Cache-Control': 'no-store'})


async def guide_json_change(request: web.Request) -> web.Response:
    """As the page's forms, from JSON: action, with guide or url"""
    try:
        form = await request.json() if request.content_type == 'application/json' else None
    except ValueError:
        form = None
    try:
        await _change(request.app[GUIDE], form if isinstance(form, dict) else {})
    except SourceError as error:
        return web.json_response({'error': str(error)}, status=400)
    return await guide_json(request)


def _wanted(guide: Guide, form) -> str:
    """The address asked for; '' for the guide in the settings"""
    action, offered = form.get('action'), form.get('guide')
    if action == 'select' and isinstance(offered, str) and offered in GUIDES:
        return GUIDES[offered]
    if action == 'enter':
        address = str(form.get('url', '')).strip()
        if not address:
            raise SourceError('Enter the address of a guide')
        return address
    if action == 'setting' and guide.setting:
        return ''
    raise SourceError('Unknown guide')


async def _change(guide: Guide, form) -> None:
    """Another guide, or the IPTV guide to add or no longer to"""
    if form.get('action') == 'iptv':
        address = str(form.get('url', '')).strip()
        if not address:
            raise SourceError('Enter the address of an IPTV guide')
        await guide.change_iptv(address)
    elif form.get('action') == 'iptv-none':
        await guide.change_iptv('')
    else:
        await guide.change_source(_wanted(guide, form))


async def guide_change(request: web.Request) -> web.StreamResponse:
    """The guide to build on: one of those offered, one entered by address, or the one in the settings. Or the IPTV guide
    to add to it, or no longer to."""
    try:
        await _change(request.app[GUIDE], await request.post())
    except SourceError as error:
        return guide_html(request, str(error), status=400)
    raise web.HTTPSeeOther(GUIDE_PATH)


async def health(request: web.Request) -> web.Response:
    guide = request.app[GUIDE]
    body = guide.health()
    return web.json_response(body, status=200 if body['healthy'] else 503)


# ---- artwork by title ----
def _hint(request: web.Request, title: str) -> Hint | None:
    """What the guide says about a title, else what the request does"""
    said = request.app[GUIDE].hint(title)
    if said:
        return said
    episodic = bool(request.query.get('season') or request.query.get('episode'))
    return Hint(episodic=True) if episodic else None


async def artwork_image(request: web.Request) -> web.StreamResponse:
    artwork, title = request.app[ARTWORK].current, request.query.get('title', '')
    if artwork is None or not title:
        raise web.HTTPNotFound()
    file = await artwork.image(title, request.match_info['kind'], _hint(request, title),
                               request.query.get('key', ''))
    if file is None:
        raise web.HTTPNotFound()
    return web.FileResponse(file, headers={'Cache-Control': 'max-age=86400'})


async def artwork_still(request: web.Request) -> web.StreamResponse:
    """A picture from the episode itself (Artwork.still), or 404"""
    artwork, title = request.app[ARTWORK].current, request.query.get('title', '')
    if artwork is None or not title:
        raise web.HTTPNotFound()
    file = await artwork.still(title, request.query.get('season', ''), request.query.get('episode', ''),
                               _hint(request, title), request.query.get('key', ''),
                               request.query.get('subtitle', ''), request.query.get('description', ''))
    if file is None:
        raise web.HTTPNotFound()
    return web.FileResponse(file, headers={'Cache-Control': 'max-age=86400'})


async def artwork_person(request: web.Request) -> web.Response:
    """Where to read about an actor (Artwork.person_link), by the id the details give, as JSON"""
    artwork, person = request.app[ARTWORK].current, request.query.get('id', '')
    if artwork is None or not re.fullmatch(r'\d{1,10}', person, re.ASCII):
        raise web.HTTPNotFound()
    return web.json_response({'link': await artwork.person_link(int(person))})


async def artwork_details(request: web.Request) -> web.Response:
    """What TMDB says about a title's show or movie, as JSON (Artwork.details), or 404"""
    artwork, title = request.app[ARTWORK].current, request.query.get('title', '')
    details = None
    if artwork is not None and title:
        details = await artwork.details(title, _hint(request, title), request.query.get('key', ''))
    if details is None:
        raise web.HTTPNotFound()
    link = await artwork.episode_link(details, *(request.query.get(name, '')
                                                 for name in ('season', 'episode', 'subtitle', 'description')))
    if link:
        details = {**details, 'episode_link': link}
    details = {**details, 'cast': [{'id': person['id'], 'name': person['name'], 'character': person['character'],
                                    'photo': artwork.thumbnail(person['profile'])}
                                   for person in details.get('cast') or []]}
    return web.json_response(details, headers={'Cache-Control': 'max-age=3600'})


# ---- the corrections page ----
@web.middleware
async def same_site(request: web.Request, handler):
    """The page has no login, so refuse changes that another site's page sends"""
    origin = request.headers.get('Origin')
    if request.method == 'POST' and origin and origin.split('://', 1)[-1] != request.host:
        raise web.HTTPForbidden(text='Refused: the request came from another site\n')
    return await handler(request)


async def artwork_script(_request: web.Request) -> web.Response:
    script = await asyncio.to_thread(ARTWORK_SCRIPT.read_bytes)
    return web.Response(body=script, content_type='text/javascript', charset='utf-8')


def _artwork(request: web.Request) -> Artwork:
    """For what cannot be done without it"""
    current = request.app[ARTWORK].current
    if current is None:
        raise web.HTTPNotFound(text='There is no artwork: a TMDB key is needed\n')
    return current


async def artwork_page(request: web.Request) -> web.Response:
    _artwork(request)
    return artwork_html(request, _view(request.query))


def _view(query) -> dict[str, str]:
    """What the page shows: the filter, the letter and the page number, each only if set"""
    return {name: query[name] for name in ('q', 'letter', 'page') if query.get(name)}


async def artwork_change(request: web.Request) -> web.StreamResponse:
    """A choice from the artwork page's dialog: a TMDB show or movie, no picture, or back to the automatic match"""
    form = await request.post()
    title, action = str(form.get('title', '')).strip(), form.get('action')
    shown = _view(dict(parse_qsl(str(form.get('view', '')))))  # kept after the change
    artwork = _artwork(request)
    if not normalise(title):
        raise web.HTTPBadRequest(text='No title')
    if action == 'set':
        try:
            await artwork.set_match(title, str(form.get('reference', '')))
        except ArtworkError as error:
            return artwork_html(request, shown, str(error), status=400)
    elif action == 'none':
        artwork.set_none(title)
    elif action == 'automatic':
        artwork.forget(title)
    else:
        raise web.HTTPBadRequest(text='Unknown action')
    log.info('Correction for %r: %s %r', title, action, str(form.get('reference', '')))
    raise web.HTTPSeeOther(address(shown))


async def artwork_search(request: web.Request) -> web.Response:
    """TMDB's shows and movies for the dialog on the artwork page"""
    hint = request.app[GUIDE].hint(request.query.get('title', ''))
    try:
        results = await _artwork(request).search(request.query.get('q', ''), hint)
    except ArtworkError as error:
        return web.json_response({'error': str(error)}, status=502)
    return web.json_response({'results': results[:ARTWORK_SEARCH_ROWS],
                              'guide': request.app[GUIDE].about(request.query.get('title', ''))})


async def artwork_lengths(request: web.Request) -> web.Response:
    """How long the shows and movies found are, asked for once they are shown: each takes a request to TMDB"""
    references = [r for r in request.query.get('tmdb', '').split(',') if re.fullmatch(r'(tv|movie)/\d{1,10}', r, re.ASCII)]
    return web.json_response(await _artwork(request).lengths(references[:ARTWORK_SEARCH_ROWS]))


async def _running(app: web.Application, hours: float):
    pictures = app[ARTWORK]
    if pictures.current is not None:
        pictures.current.open()
    task = asyncio.create_task(app[GUIDE].loop(hours)) if hours else None
    yield
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await pictures.close()


def create_app(guide: Guide, artwork: Artwork | None, hours: float = 0, token: str = '',
               make_artwork: Callable[[str], Artwork] | None = None, api_url: str = TMDB_API) -> web.Application:
    """hours: how often to rebuild the guide; 0 builds nothing (the caller does). token: lets the Setup page give a
    TMDB key, with make_artwork to start the artwork if there was none"""
    app = web.Application(middlewares=[same_site])
    app[GUIDE], app[TOKEN], app[READERS] = guide, token, saved_readers(guide.folder)
    app[ARTWORK] = pictures = Pictures(artwork, guide, make_artwork, api_url)
    app.add_routes([web.get('/guide.xml', guide_xml), web.get('/health', health),
                    web.get(DETAILS_PATH, details_page), web.get(GUIDE_PATH, guide_page),
                    web.post(GUIDE_PATH, guide_change),
                    web.get(GUIDE_PATH + '.json', guide_json), web.post(GUIDE_PATH + '.json', guide_json_change),
                    web.get('/artwork/{kind:poster|landscape}', artwork_image),
                    web.get('/artwork/still', artwork_still),
                    web.get('/artwork/details', artwork_details), web.get('/artwork/person', artwork_person)])
    app.add_routes([web.get(ARTWORK_PATH, artwork_page), web.post(ARTWORK_PATH, artwork_change),
                    web.get(ARTWORK_PATH + '/search.json', artwork_search),
                    web.get(ARTWORK_PATH + '/lengths.json', artwork_lengths),
                    web.get(ARTWORK_PATH + '/artwork.js', artwork_script)])
    if token and make_artwork:  # without a token there is nothing here to find
        app.add_routes([web.post('/setup/tmdb.json', partial(set_key, pictures=pictures, token=token))])
    app.cleanup_ctx.append(lambda a: _running(a, hours))
    return app
