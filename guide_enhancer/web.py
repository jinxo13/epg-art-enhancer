"""The web server: the guide, artwork by title and the page to correct matches"""
from __future__ import annotations

import asyncio
import html
import logging
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from aiohttp import web
from aiohttp.abc import AbstractAccessLogger

from guide_enhancer import __version__
from guide_enhancer.artwork import Artwork, ArtworkError, Hint, normalise, tmdb_link
from guide_enhancer.feeds import DAY
from guide_enhancer.guide import Guide
from guide_enhancer.tvmaze import PICTURES as TVMAZE_PICTURES

log = logging.getLogger(__name__)
GUIDE = web.AppKey('guide', Guide)
ARTWORK = web.AppKey('artwork', Artwork)
ARTWORK_PAGE_ROWS = 100
ARTWORK_LETTERS = ('#', *'ABCDEFGHIJKLMNOPQRSTUVWXYZ')  # '#': titles that start with a digit
ARTWORK_PATH = '/artwork'
DETAILS_PATH = '/details'
ARTWORK_SEARCH_ROWS = 20
ARTWORK_SCRIPT = Path(__file__).parent / 'static' / 'artwork.js'
TMDB_NOTICE = ('This product uses the TMDB API but is not endorsed or certified by TMDB. '
               'Some pictures come from TVmaze (tvmaze.com).')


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
    if not guide.path.exists():
        return web.Response(status=503, text='The guide is still being built\n')
    return web.FileResponse(guide.path, headers={'Content-Type': 'application/xml'})


async def health(request: web.Request) -> web.Response:
    guide = request.app[GUIDE]
    age = guide.age()
    good = age is not None and age < 2 * DAY
    body = dict(guide.status, healthy=good, age_seconds=None if age is None else int(age))
    return web.json_response(body, status=200 if good else 503)


# ---- the tabs and the details page ----
def _tabs(current: str, artwork: bool) -> str:
    pages = [(DETAILS_PATH, 'Details'), *([(ARTWORK_PATH, 'Artwork')] if artwork else [])]
    return '<header><div><strong>Guide Enhancer</strong><nav class="tabs">' + ''.join(
        f'<a href="{path}"{" aria-current=" + chr(34) + "page" + chr(34) if path == current else ""}>{name}</a>'
        for path, name in pages) + '</nav></div></header>'


def _host(address: str) -> str:
    """A feed's server only: its path or query can hold a login"""
    return urlsplit(address).hostname or 'not set'


def _rows(rows: list[tuple[str, str]]) -> str:
    cells = ''.join(f'<tr><th>{name}</th><td>{value}</td></tr>' for name, value in rows)
    return f'<table class="facts">{cells}</table>'


async def details_page(request: web.Request) -> web.Response:
    guide, artwork = request.app[GUIDE], request.app.get(ARTWORK)
    age, status = guide.age(), guide.status
    built = 'Not built yet' if age is None else time.strftime('%d %b %Y, %H:%M', time.localtime(time.time() - age))
    state = 'Still being built' if age is None else 'Up to date' if age < 2 * DAY else 'Out of date'
    badge = f'<span class="badge{" good" if state == "Up to date" else ""}">{state}</span>'
    guide_rows = [('State', badge), ('Last built', built)]
    if guide.hours:
        guide_rows.append(('Rebuilt every', f'{guide.hours:g} hours'))
    counts = [('programmes', 'Programmes'), ('without_picture', 'Without a working picture in the feed'),
              ('filled', 'Given a poster instead'), ('numbered', 'Episode numbers moved out of titles'),
              ('unclear', 'Pictures that could not be checked')]
    guide_rows += [(label, f'{status[name]:,}') for name, label in counts if name in status]
    sections = [('Guide', guide_rows)]
    if artwork is not None:
        entries = [e for e in artwork.entries() if '|' not in e['key']]
        sections.append(('Artwork', [
            ('Titles', f'{len(entries):,}'),
            ('With a picture', f'{sum(1 for e in entries if e.get("poster_path")):,}'),
            ('Your choices', f'{sum(1 for e in entries if e.get("source") == "user"):,}')]))
    links = ['/guide.xml', '/health']
    sections.append(('Addresses', [(path, f'<a href="{path}">{html.escape(guide.public_url + path)}</a>')
                                   for path in links]))
    feeds_read = [('Main guide', html.escape(_host(guide.source)))]
    if guide.iptv:
        feeds_read.append(('IPTV guide', html.escape(_host(guide.iptv))))
    sections.append(('Feeds', feeds_read))
    body = ''.join(f'<section class="card"><h2>{name}</h2>{_rows(rows)}</section>' for name, rows in sections)
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Guide Enhancer</title>
{PAGE_STYLE}
</head><body>
{_tabs(DETAILS_PATH, artwork is not None)}
<main>
<h1>Details</h1>
<p class="muted">Version {__version__}</p>
<div class="grid">{body}</div>
<p><small>{TMDB_NOTICE}</small></p>
</main>
</body></html>"""
    return web.Response(text=page, content_type='text/html',
                        headers={'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'"})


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
    log.info('Correction for %r: %s %r', title, action, str(form.get('reference', '')))
    raise web.HTTPSeeOther(_address(shown))


async def artwork_search(request: web.Request) -> web.Response:
    """TMDB's shows and movies for the dialog on the artwork page"""
    hint = request.app[GUIDE].hint(request.query.get('title', ''))
    try:
        results = await request.app[ARTWORK].search(request.query.get('q', ''), hint)
    except ArtworkError as error:
        return web.json_response({'error': str(error)}, status=502)
    return web.json_response({'results': results[:ARTWORK_SEARCH_ROWS]})


PAGE_STYLE = """<style>
:root{color-scheme:light dark;--bg:#f4f5f7;--card:#fff;--text:#1d2330;--muted:#687083;--line:#e3e6ec;
--accent:#2f6fde;--soft:#e8f0fd;--good:#1d7a46;--good-bg:#e2f4e9;--warn:#8a5a00;--warn-bg:#fdf0d2}
@media (prefers-color-scheme:dark){:root{--bg:#12151c;--card:#1b202a;--text:#e6e9f0;--muted:#98a1b3;--line:#2c3341;
--accent:#77a7ff;--soft:#22304a;--good:#7fd6a2;--good-bg:#173424;--warn:#f0c668;--warn-bg:#3a2e12}}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;background:var(--bg);color:var(--text);
line-height:1.45}
a{color:var(--accent)}
header{background:var(--card);border-bottom:1px solid var(--line)}
header div,main{max-width:72rem;margin:0 auto;padding:0 1.25rem}
header div{display:flex;flex-wrap:wrap;gap:.5rem 2rem;align-items:flex-end}
header strong{font-size:1.15rem;padding:.9rem 0}
main{padding-top:1.5rem;padding-bottom:2rem}
h1{font-size:1.6rem;margin:0 0 .5rem}h2{font-size:.95rem;margin:0;padding:.8rem 1rem;border-bottom:1px solid var(--line)}
.muted,small{color:var(--muted)}.error{color:#c62828}
input[type=text]{width:18rem;max-width:100%;font:inherit;padding:.4rem .7rem;border:1px solid var(--line);
border-radius:.5rem;background:var(--card);color:var(--text)}
button{font:inherit;padding:.4rem .9rem;border:1px solid var(--line);border-radius:.5rem;background:var(--card);
color:var(--text);cursor:pointer}button:hover{border-color:var(--accent);color:var(--accent)}
.card{background:var(--card);border:1px solid var(--line);border-radius:.75rem;overflow:hidden;
box-shadow:0 1px 3px rgb(0 0 0/.06)}
.grid{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(24rem,100%),1fr));align-items:start}
table{border-collapse:collapse;width:100%}
td,th{padding:.55rem 1rem;border-bottom:1px solid var(--line);text-align:left;vertical-align:middle}
tr:last-child td,tr:last-child th{border-bottom:0}
.facts th{font-weight:400;color:var(--muted)}.facts td{font-weight:600;text-align:right;overflow-wrap:anywhere}
.titles th{font-size:.8rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
.titles tr:hover td{background:var(--soft)}.titles td:first-child{width:5rem}.titles td:last-child{text-align:right}
.titles button{white-space:nowrap}
.titles img,.blank{display:block;width:52px;border-radius:.35rem}
.blank{height:78px;background:var(--line)}
.badge{display:inline-block;padding:.1rem .7rem;border-radius:1rem;background:var(--warn-bg);color:var(--warn)}
.badge.good{background:var(--good-bg);color:var(--good)}
nav{display:flex;flex-wrap:wrap;gap:.25rem;align-items:center;margin:.9rem 0}
nav a,nav span,nav b{padding:.25rem .6rem;border-radius:.5rem}
nav a{text-decoration:none;background:var(--card);border:1px solid var(--line)}nav a:hover{border-color:var(--accent)}
nav span{color:var(--muted);opacity:.55}nav b{font-weight:600}
nav a[aria-current]{background:var(--accent);border-color:var(--accent);color:var(--card);font-weight:600}
nav.tabs{margin:0;gap:.5rem}
nav.tabs a,nav.tabs a[aria-current]{background:none;border:0;border-bottom:3px solid transparent;border-radius:0;
padding:.9rem .4rem .7rem;color:var(--muted)}
nav.tabs a[aria-current]{border-bottom-color:var(--accent);color:var(--text)}
dialog{width:min(48rem,92vw);height:85vh;padding:1.25rem 1.5rem;border:1px solid var(--line);border-radius:.9rem;
background:var(--card);color:var(--text);box-shadow:0 1rem 3rem rgb(0 0 0/.3)}dialog[open]{display:flex;flex-direction:column}
dialog::backdrop{background:rgb(10 14 22/.55)}
dialog h2{margin:0 0 .8rem;padding:0 2.5rem 0 0;border:0;font-size:1.25rem}
#close{position:absolute;top:.6rem;right:.7rem;border:0;background:none;color:var(--muted);font-size:1.8rem;
line-height:1;padding:.2rem .5rem}
#results{list-style:none;padding:0;margin:.5rem 0;overflow:auto;flex:1}
#results li{display:flex;gap:1rem;align-items:flex-start;padding:.7rem .4rem;border-bottom:1px solid var(--line)}
#results li img{width:70px;flex:none;border-radius:.35rem}#results li div{flex:1}
#results p{margin:.2rem 0;color:var(--muted)}
#status:empty{display:none}.chosen{background:var(--soft)}
.footer{display:flex;flex-wrap:wrap;gap:.5rem;justify-content:flex-end;padding-top:.5rem}
</style>"""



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
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Artwork</title>
{PAGE_STYLE}
<script src="{ARTWORK_PATH}/artwork.js" defer></script>
</head><body>
{_tabs(ARTWORK_PATH, True)}
<main>
<h1>Artwork</h1>
<p>Pictures come from TMDB, matched by title the first time a client asks for one. If a picture is wrong, choose
<b>Search TMDB</b> and pick the right show or movie. Your choices are kept for good. Players keep their own
copies of pictures, so a change can take a while to show.</p>
{message}
<form method="get" action="{ARTWORK_PATH}"><input type="text" name="q" value="{filter_value}"
 placeholder="Filter titles"> <button>Filter</button> ({len(found)} of {len(entries)} titles)</form>
{letters}
{page_links}
<div class="card"><table class="titles"><tr><th></th><th>Title</th><th>Picture from</th><th></th></tr>{rows}</table></div>
{page_links}
<dialog id="pick" aria-labelledby="pick-heading">
<button type="button" id="close" aria-label="Close" title="Close">&times;</button>
<h2 id="pick-heading">Search TMDB</h2>
<form id="search"><input type="text" name="q" aria-label="Search TMDB"> <button>Search</button></form>
<p id="status" role="status"></p>
<ul id="results"></ul>
<form method="post" action="{ARTWORK_PATH}" class="footer"><input type="hidden" name="title">
<input type="hidden" name="view" value="{here}">
<button name="action" value="automatic" id="automatic">Back to the automatic match</button>
<button name="action" value="none">No picture</button></form>
</dialog>
<p><small>{TMDB_NOTICE}</small></p>
</main>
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
        match, picture = '<span class="muted">No picture</span>', '<div class="blank"></div>'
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
                    web.get(DETAILS_PATH, details_page),
                    web.get('/artwork/{kind:poster|landscape}', artwork_image),
                    web.get('/artwork/details', artwork_details)])
    if artwork is not None:
        app[ARTWORK] = artwork
        app.add_routes([web.get(ARTWORK_PATH, artwork_page), web.post(ARTWORK_PATH, artwork_change),
                        web.get(ARTWORK_PATH + '/search.json', artwork_search),
                        web.get(ARTWORK_PATH + '/artwork.js', artwork_script)])
    app.cleanup_ctx.append(lambda a: _running(a, hours))
    return app
