"""The web server: the guide, artwork by title and the page to correct matches"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web
from aiohttp.abc import AbstractAccessLogger

from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.guide import Guide
from epg_art_enhancer.matching import Hint, normalise
from epg_art_enhancer.pages import ARTWORK, ARTWORK_PATH, DETAILS_PATH, GUIDE, address, artwork_html, details_page
from epg_art_enhancer.tmdb import ArtworkError

log = logging.getLogger(__name__)
ARTWORK_SEARCH_ROWS = 20
ARTWORK_SCRIPT = Path(__file__).parent / 'static' / 'artwork.js'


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
        return web.Response(status=404, text='There is no guide: set SOURCE_URL\n')
    if not guide.path.exists():
        return web.Response(status=503, text='The guide is still being built\n')
    return web.FileResponse(guide.path, headers={'Content-Type': 'application/xml'})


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
    artwork, title = request.app.get(ARTWORK), request.query.get('title', '')
    if artwork is None or not title:
        raise web.HTTPNotFound()
    file = await artwork.image(title, request.match_info['kind'], _hint(request, title),
                               request.query.get('key', ''))
    if file is None:
        raise web.HTTPNotFound()
    return web.FileResponse(file, headers={'Cache-Control': 'max-age=86400'})


async def artwork_still(request: web.Request) -> web.StreamResponse:
    """A picture from the episode itself (Artwork.still), or 404"""
    artwork, title = request.app.get(ARTWORK), request.query.get('title', '')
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
    artwork, person = request.app.get(ARTWORK), request.query.get('id', '')
    if artwork is None or not re.fullmatch(r'[0-9]{1,10}', person):
        raise web.HTTPNotFound()
    return web.json_response({'link': await artwork.person_link(int(person))})


async def artwork_details(request: web.Request) -> web.Response:
    """What TMDB says about a title's show or movie, as JSON (Artwork.details), or 404"""
    artwork, title = request.app.get(ARTWORK), request.query.get('title', '')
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


async def artwork_page(request: web.Request) -> web.Response:
    return artwork_html(request, _view(request.query))


def _view(query) -> dict[str, str]:
    """What the page shows: the filter, the letter and the page number, each only if set"""
    return {name: query[name] for name in ('q', 'letter', 'page') if query.get(name)}


async def artwork_change(request: web.Request) -> web.StreamResponse:
    """A choice from the artwork page's dialog: a TMDB show or movie, no picture, or back to the automatic match"""
    form = await request.post()
    title, action = str(form.get('title', '')).strip(), form.get('action')
    shown = _view(dict(parse_qsl(str(form.get('view', '')))))  # kept after the change
    artwork = request.app[ARTWORK]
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
        results = await request.app[ARTWORK].search(request.query.get('q', ''), hint)
    except ArtworkError as error:
        return web.json_response({'error': str(error)}, status=502)
    return web.json_response({'results': results[:ARTWORK_SEARCH_ROWS]})


async def _running(app: web.Application, hours: float):
    artwork = app.get(ARTWORK)
    if artwork is not None:
        artwork.open()
    task = asyncio.create_task(app[GUIDE].loop(hours)) if hours else None
    yield
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    if artwork is not None:
        await artwork.close()


def create_app(guide: Guide, artwork: Artwork | None, hours: float = 0) -> web.Application:
    """hours: how often to rebuild the guide; 0 builds nothing (the caller does)"""
    app = web.Application(middlewares=[same_site])
    app[GUIDE] = guide
    app.add_routes([web.get('/guide.xml', guide_xml), web.get('/health', health),
                    web.get(DETAILS_PATH, details_page),
                    web.get('/artwork/{kind:poster|landscape}', artwork_image),
                    web.get('/artwork/still', artwork_still),
                    web.get('/artwork/details', artwork_details), web.get('/artwork/person', artwork_person)])
    if artwork is not None:
        app[ARTWORK] = artwork
        app.add_routes([web.get(ARTWORK_PATH, artwork_page), web.post(ARTWORK_PATH, artwork_change),
                        web.get(ARTWORK_PATH + '/search.json', artwork_search),
                        web.get(ARTWORK_PATH + '/artwork.js', artwork_script)])
    app.cleanup_ctx.append(lambda a: _running(a, hours))
    return app
