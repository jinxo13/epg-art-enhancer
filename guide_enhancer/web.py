"""The web server: the guide, artwork by title and the page to correct matches"""
from __future__ import annotations

import asyncio
import html
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from aiohttp import web

from guide_enhancer.artwork import Artwork, ArtworkError, Hint, normalise, tmdb_link
from guide_enhancer.feeds import DAY
from guide_enhancer.guide import Guide
from guide_enhancer.tvmaze import PICTURES as TVMAZE_PICTURES

GUIDE = web.AppKey('guide', Guide)
ARTWORK = web.AppKey('artwork', Artwork)
ARTWORK_PAGE_ROWS = 100
ARTWORK_LETTERS = ('#', *'ABCDEFGHIJKLMNOPQRSTUVWXYZ')  # '#': titles that start with a digit
ARTWORK_PATH = '/artwork'
ARTWORK_SEARCH_ROWS = 20
ARTWORK_SCRIPT = Path(__file__).parent / 'static' / 'artwork.js'
TMDB_NOTICE = ('This product uses the TMDB API but is not endorsed or certified by TMDB. '
               'Some pictures come from TVmaze (tvmaze.com).')


# ---- the guide ----
async def guide_xml(request: web.Request) -> web.StreamResponse:
    guide = request.app[GUIDE]
    if not guide.path.exists():
        return web.Response(status=503, text='The guide is still being built\n')
    return web.FileResponse(guide.path, headers={'Content-Type': 'application/xml'})


async def health(request: web.Request) -> web.Response:
    guide = request.app[GUIDE]
    age = guide.age()
    good = age is not None and age < 2 * DAY
    body = dict(guide.status, healthy=good, age_seconds=None if age is None else int(age))
    return web.json_response(body, status=200 if good else 503)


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


async def artwork_details(request: web.Request) -> web.Response:
    """What TMDB says about a title's show or movie, as JSON (Artwork.details), or 404"""
    artwork, title = request.app.get(ARTWORK), request.query.get('title', '')
    details = None
    if artwork is not None and title:
        details = await artwork.details(title, _hint(request, title), request.query.get('key', ''))
    if details is None:
        raise web.HTTPNotFound()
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
    return _artwork_page(request, _view(request.query))


def _view(query) -> dict[str, str]:
    """What the page shows: the filter, the letter and the page number, each only if set"""
    return {name: query[name] for name in ('q', 'letter', 'page') if query.get(name)}


def _address(view: dict[str, str]) -> str:
    return ARTWORK_PATH + ('?' + urlencode(view) if view else '')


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
            return _artwork_page(request, shown, str(error), status=400)
    elif action == 'none':
        artwork.set_none(title)
    elif action == 'automatic':
        artwork.forget(title)
    else:
        raise web.HTTPBadRequest(text='Unknown action')
    raise web.HTTPSeeOther(_address(shown))


async def artwork_search(request: web.Request) -> web.Response:
    """TMDB's shows and movies for the dialog on the artwork page"""
    hint = request.app[GUIDE].hint(request.query.get('title', ''))
    try:
        results = await request.app[ARTWORK].search(request.query.get('q', ''), hint)
    except ArtworkError as error:
        return web.json_response({'error': str(error)}, status=502)
    return web.json_response({'results': results[:ARTWORK_SEARCH_ROWS]})


ARTWORK_STYLE = """<style>body{font-family:system-ui,sans-serif;margin:2rem;max-width:72rem}
table{border-collapse:collapse}
td,th{padding:.3rem .8rem;border-bottom:1px solid #ddd;text-align:left;vertical-align:top}
img{width:60px}input[type=text]{width:18rem}.error{color:#b00020}
dialog{width:min(48rem,90vw);height:85vh;padding:1rem 1.5rem}dialog[open]{display:flex;flex-direction:column}
dialog h2{margin-top:0}#results{list-style:none;padding:0;margin:.5rem 0;overflow:auto;flex:1}
#results li{display:flex;gap:1rem;align-items:flex-start;padding:.5rem 0;border-bottom:1px solid #ddd}
#results li img{width:70px;flex:none}#results li div{flex:1}#results p{margin:.2rem 0;color:#444}
nav{display:flex;flex-wrap:wrap;gap:.2rem;align-items:center;margin:.8rem 0}
nav a,nav span,nav b{padding:.2rem .55rem}nav a{border:1px solid #bbb;border-radius:.3rem;text-decoration:none}
nav span{color:#999}nav a[aria-current]{background:#eef6ee;font-weight:600}
#status:empty{display:none}.chosen{background:#eef6ee}.footer{display:flex;gap:.5rem;justify-content:flex-end}</style>"""



def _letter(entry: dict) -> str:
    first = entry['key'][:1]
    return '#' if first.isdigit() else first.upper()


def _page_number(text: str, pages: int) -> int:
    try:
        return min(max(int(text), 1), pages)
    except ValueError:
        return 1


def _letter_bar(letter: str, used: set[str]) -> str:
    links = [('All', '', True), *((name, name, name in used) for name in ARTWORK_LETTERS)]
    return '<nav aria-label="First letter">' + ''.join(
        f'<a href="{html.escape(_address({"letter": value} if value else {}))}"'
        f'{" aria-current=" + chr(34) + "page" + chr(34) if value == letter else ""}>{html.escape(name)}</a>'
        if usable else f'<span>{html.escape(name)}</span>'
        for name, value, usable in links) + '</nav>'


def _page_links(view: dict[str, str], page: int, pages: int) -> str:
    if pages < 2:
        return ''

    def link(number: int, text: str) -> str:
        if not 1 <= number <= pages or number == page:
            return f'<span>{text}</span>'
        return f'<a href="{html.escape(_address({**view, "page": str(number)}))}">{text}</a>'

    return (f'<nav aria-label="Pages">{link(1, "First")}{link(page - 1, "Previous")}<b>Page {page} of {pages}</b>'
            f'{link(page + 1, "Next")}{link(pages, "Last")}</nav>')


def _artwork_page(request: web.Request, view: dict[str, str], error: str = '', status: int = 200) -> web.Response:
    artwork = request.app[ARTWORK]
    entries = [e for e in artwork.entries() if '|' not in e['key']]  # variants follow their title
    query = view.get('q', '')
    wanted = normalise(query)
    letter = view.get('letter', '') if view.get('letter') in ARTWORK_LETTERS else ''
    found = [e for e in entries if wanted in e['key'] and (not letter or _letter(e) == letter)]
    pages = max(1, -(-len(found) // ARTWORK_PAGE_ROWS))
    page_number = _page_number(view.get('page', '1'), pages)
    start = (page_number - 1) * ARTWORK_PAGE_ROWS
    shown = found[start:start + ARTWORK_PAGE_ROWS]
    rows = ''.join(_artwork_row(e) for e in shown) or '<tr><td colspan="4">Nothing found</td></tr>'
    kept = {**({'q': query} if query else {}), **({'letter': letter} if letter else {})}
    here = html.escape(urlencode({**kept, **({'page': str(page_number)} if page_number > 1 else {})}))
    letters = _letter_bar(letter, {_letter(e) for e in entries})
    page_links = _page_links(kept, page_number, pages)
    message = f'<p class="error">{html.escape(error)}</p>' if error else ''
    filter_value = html.escape(query)
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Artwork</title>
{ARTWORK_STYLE}
<script src="{ARTWORK_PATH}/artwork.js" defer></script>
</head><body>
<h1>Artwork</h1>
<p>Pictures come from TMDB, matched by title the first time a client asks for one. If a picture is wrong, choose
<b>Search TMDB</b> and pick the right show or movie. Your choices are kept for good. Players keep their own
copies of pictures, so a change can take a while to show.</p>
{message}
<form method="get" action="{ARTWORK_PATH}"><input type="text" name="q" value="{filter_value}"
 placeholder="Filter titles"> <button>Filter</button> ({len(found)} of {len(entries)} titles)</form>
{letters}
{page_links}
<table><tr><th></th><th>Title</th><th>Picture from</th><th></th></tr>{rows}</table>
{page_links}
<dialog id="pick" aria-labelledby="pick-heading">
<h2 id="pick-heading">Search TMDB</h2>
<form id="search"><input type="text" name="q" aria-label="Search TMDB"> <button>Search</button></form>
<p id="status" role="status"></p>
<ul id="results"></ul>
<form method="post" action="{ARTWORK_PATH}" class="footer"><input type="hidden" name="title">
<input type="hidden" name="view" value="{here}">
<button name="action" value="automatic" id="automatic">Back to the automatic match</button>
<button name="action" value="none">No picture</button>
<button type="button" id="close">Close</button></form>
</dialog>
<p><small>{TMDB_NOTICE}</small></p>
</body></html>"""
    response = web.Response(text=page, content_type='text/html', status=status)
    response.headers['Content-Security-Policy'] = (
        f"default-src 'none'; style-src 'unsafe-inline'; img-src 'self' {artwork.images_origin} {TVMAZE_PICTURES}; "
        "script-src 'self'; connect-src 'self'; form-action 'self'")
    return response


def _artwork_row(entry: dict) -> str:
    title = entry.get('title', '')
    link = tmdb_link(entry)
    if link:
        year = f" ({html.escape(entry['year'])})" if entry.get('year') else ''
        match = f'<a href="{html.escape(link)}">{html.escape(entry.get("name", ""))}{year}</a>'
        picture = (f'<img loading="lazy" alt="" src="{ARTWORK_PATH}/poster?'
                   f'{html.escape(urlencode({"title": title, "v": entry["tmdb"]}))}">')
    else:
        match, picture = 'No picture', ''
    chosen = entry.get('source') == 'user'
    if chosen:
        match += ' <small>(your choice)</small>'
    button = (f'<button type="button" class="pick" data-title="{html.escape(title)}" '
              f'data-tmdb="{html.escape(entry.get("tmdb") or "")}" data-chosen="{"yes" if chosen else ""}">'
              'Search TMDB</button>')
    return f'<tr><td>{picture}</td><td>{html.escape(title)}</td><td>{match}</td><td>{button}</td></tr>'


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
                    web.get('/artwork/{kind:poster|landscape}', artwork_image),
                    web.get('/artwork/details', artwork_details)])
    if artwork is not None:
        app[ARTWORK] = artwork
        app.add_routes([web.get(ARTWORK_PATH, artwork_page), web.post(ARTWORK_PATH, artwork_change),
                        web.get(ARTWORK_PATH + '/search.json', artwork_search),
                        web.get(ARTWORK_PATH + '/artwork.js', artwork_script)])
    app.cleanup_ctx.append(lambda a: _running(a, hours))
    return app
