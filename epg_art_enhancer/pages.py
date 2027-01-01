"""The HTML of the tabs: Details, Guide and Artwork"""
from __future__ import annotations

import html
import time
from textwrap import shorten
from urllib.parse import urlencode

from aiohttp import web

from epg_art_enhancer import __version__, sources
from epg_art_enhancer.feeds import IPTV_NUMBERS
from epg_art_enhancer.guide import Guide
from epg_art_enhancer.matching import normalise
from epg_art_enhancer.remote_setup import Pictures
from epg_art_enhancer.tmdb import tmdb_link
from epg_art_enhancer.tvmaze import PICTURES as TVMAZE_PICTURES

GUIDE = web.AppKey('guide', Guide)
ARTWORK = web.AppKey('artwork', Pictures)
ARTWORK_PAGE_ROWS = 100
DESCRIPTION_SHOWN = 200  # characters, in the list of titles
ARTWORK_LETTERS = ('#', *'ABCDEFGHIJKLMNOPQRSTUVWXYZ')  # '#': titles that start with a digit
ARTWORK_PATH = '/artwork'
DETAILS_PATH = '/details'
GUIDE_PATH = '/guide'
HTML = 'text/html'
TMDB_NOTICE = ('This product uses the TMDB API but is not endorsed or certified by TMDB. '
               'Some pictures come from TVmaze (tvmaze.com).')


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
input[type=text],input[type=url],select{width:18rem;max-width:100%;font:inherit;padding:.4rem .7rem;border:1px solid var(--line);
border-radius:.5rem;background:var(--card);color:var(--text)}
button{font:inherit;padding:.4rem .9rem;border:1px solid var(--line);border-radius:.5rem;background:var(--card);
color:var(--text);cursor:pointer}button:hover{border-color:var(--accent);color:var(--accent)}
.choose{padding:.9rem 1rem}.choose p{margin:0 0 .7rem}.choose form+form{margin-top:.6rem}.choose form{display:flex;flex-wrap:wrap;gap:.5rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:.75rem;overflow:hidden;
box-shadow:0 1px 3px rgb(0 0 0/.06)}
.grid{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(24rem,100%),1fr));align-items:start}
table{border-collapse:collapse;width:100%}
td,th{padding:.55rem 1rem;border-bottom:1px solid var(--line);text-align:left;vertical-align:middle}
tr:last-child td,tr:last-child th{border-bottom:0}
.facts th{font-weight:400;color:var(--muted)}.facts td{font-weight:600;text-align:right;overflow-wrap:anywhere}
.address{display:block;font-weight:400}
.titles th{font-size:.8rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
.titles tr:hover td{background:var(--soft)}.titles td:first-child{width:5rem}.titles td:last-child{text-align:right}
.says{display:block;margin:.2rem 0 0;max-width:36rem;font-size:.85rem}p.says{color:var(--muted)}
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
#guide-says{flex:none;max-height:35%;overflow:auto;margin-bottom:.8rem;padding:.6rem .8rem;background:var(--bg);
border-radius:.5rem}#guide-says p{margin:.3rem 0}#guide-says[hidden]{display:none}
#status:empty{display:none}.chosen{background:var(--soft)}
.footer{display:flex;flex-wrap:wrap;gap:.5rem;justify-content:flex-end;padding-top:.5rem}
</style>"""


def _tabs(current: str, artwork: bool) -> str:
    pages = [(DETAILS_PATH, 'Details'), (GUIDE_PATH, 'Guide'), *([(ARTWORK_PATH, 'Artwork')] if artwork else [])]
    return '<header><div><strong>EPG-Art-Enhancer</strong><nav class="tabs">' + ''.join(
        f'<a href="{path}"{" aria-current=" + chr(34) + "page" + chr(34) if path == current else ""}>{name}</a>'
        for path, name in pages) + '</nav></div></header>'


def _rows(rows: list[tuple[str, str]]) -> str:
    cells = ''.join(f'<tr><th>{name}</th><td>{value}</td></tr>' for name, value in rows)
    return f'<table class="facts">{cells}</table>'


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
        f'<a href="{html.escape(address({"letter": value} if value else {}))}"'
        f'{" aria-current=" + chr(34) + "page" + chr(34) if value == letter else ""}>{html.escape(name)}</a>'
        if usable else f'<span>{html.escape(name)}</span>'
        for name, value, usable in links) + '</nav>'


def _page_links(view: dict[str, str], page: int, pages: int) -> str:
    if pages < 2:
        return ''

    def link(number: int, text: str) -> str:
        if not 1 <= number <= pages or number == page:
            return f'<span>{text}</span>'
        return f'<a href="{html.escape(address({**view, "page": str(number)}))}">{text}</a>'

    return (f'<nav aria-label="Pages">{link(1, "First")}{link(page - 1, "Previous")}<b>Page {page} of {pages}</b>'
            f'{link(page + 1, "Next")}{link(pages, "Last")}</nav>')


def artwork_html(request: web.Request, view: dict[str, str], error: str = '', status: int = 200) -> web.Response:
    artwork = request.app[ARTWORK].current
    entries = [e for e in artwork.entries() if '|' not in e['key']]  # variants follow their title
    query = view.get('q', '')
    wanted = normalise(query)
    letter = view.get('letter', '') if view.get('letter') in ARTWORK_LETTERS else ''
    found = [e for e in entries if wanted in e['key'] and (not letter or _letter(e) == letter)]
    pages = max(1, -(-len(found) // ARTWORK_PAGE_ROWS))
    page_number = _page_number(view.get('page', '1'), pages)
    start = (page_number - 1) * ARTWORK_PAGE_ROWS
    shown = found[start:start + ARTWORK_PAGE_ROWS]
    guide = request.app[GUIDE]
    rows = ''.join(_artwork_row(e, guide.about(e.get('title', '')), bool(guide.clues)) for e in shown) or '<tr><td colspan="4">Nothing found</td></tr>'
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
<section id="guide-says" hidden></section>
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
    response = web.Response(text=page, content_type=HTML, status=status)
    response.headers['Content-Security-Policy'] = (
        f"default-src 'none'; frame-ancestors 'none'; style-src 'unsafe-inline'; img-src 'self' {artwork.images_origin} {TVMAZE_PICTURES}; "
        "script-src 'self'; connect-src 'self'; form-action 'self'")
    return response


def _minutes(shortest: int, longest: int) -> str:
    if not longest:
        return ''
    return f'{longest} min' if shortest == longest else f'{shortest}–{longest} min'


def _guide_says(about: dict | None, built: bool) -> str:
    """What the guide says of a title, under it: show or movie, how long, where and when, and a description"""
    if not about:  # nothing is said while the first guide is being built
        return '' if not built else '<small class="says">Not in the guide now</small>'
    listing = next((item for item in about['listings'] if item['description']), None) or about['listings'][0]
    kind = {'tv': 'Show', 'movie': 'Probably a movie'}.get(about['media'], '')
    facts = [kind, about['genre'], _minutes(about['shortest'], about['longest']), listing['channel'], listing['year'], listing['episode'], listing['subtitle']]
    said = f'<small class="says">{html.escape(" · ".join(fact for fact in facts if fact))}</small>'
    if listing['description']:
        said += f'<p class="says">{html.escape(shorten(listing["description"], DESCRIPTION_SHOWN, placeholder="…"))}</p>'
    return said


def _artwork_row(entry: dict, about: dict | None, built: bool) -> str:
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
    return f'<tr><td>{picture}</td><td>{html.escape(title)}{_guide_says(about, built)}</td><td>{match}</td><td>{button}</td></tr>'


def _with_address(text: str, address: str) -> str:
    return f'{html.escape(text)}<small class="address">{html.escape(sources.shown(address))}</small>'


def guide_html(request: web.Request, error: str = '', status: int = 200) -> web.Response:
    """Which guide is used, and the ways to choose another. Addresses are shown with any login in them masked"""
    guide = request.app[GUIDE]
    rows = [('In use', _with_address(sources.name(guide.source), guide.source) if guide.source
             else 'None: only artwork is served')]
    if guide.source:
        rows.append(('Chosen', 'In the settings (SOURCE_URL)' if guide.source == guide.setting else 'On this page'))
    rows.append(('IPTV guide', _with_address(sources.host(guide.iptv), guide.iptv) if guide.iptv else 'None'))
    if guide.changing:
        rows.append(('State', 'Being rebuilt: players get the last guide until it is done'))
    options = ''.join(f'<option{" selected" if url == guide.source else ""}>{html.escape(name)}</option>'
                      for name, url in sources.GUIDES.items())
    back = f"""<section class="card"><h2>Go back to the settings</h2><div class="choose">
<p class="muted">Use SOURCE_URL again: {html.escape(sources.name(guide.setting))}</p>
<form method="post" action="{GUIDE_PATH}"><button name="action" value="setting">Use the settings</button></form>
</div></section>""" if guide.setting and guide.source != guide.setting else ''
    remove = (f'<form method="post" action="{GUIDE_PATH}"><button name="action" value="iptv-none">Stop using it</button></form>'
              if guide.iptv else '')
    message = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ''
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Guide</title>
{PAGE_STYLE}
</head><body>
{_tabs(GUIDE_PATH, request.app[ARTWORK].current is not None)}
<main>
<h1>Guide</h1>
<p>The XMLTV guide that pictures are added to. A new one is read before it is used, which can take a minute.</p>
{message}
<div class="grid">
<section class="card"><h2>Now</h2>{_rows(rows)}</section>
<section class="card"><h2>Select a guide</h2><div class="choose">
<p class="muted">Free guides from xmltv.net</p>
<form method="post" action="{GUIDE_PATH}"><select name="guide" aria-label="Guide">{options}</select>
<button name="action" value="select">Use this guide</button></form></div></section>
<section class="card"><h2>Enter an address</h2><div class="choose">
<p class="muted">Any other XMLTV guide</p>
<form method="post" action="{GUIDE_PATH}"><input type="url" name="url" required aria-label="Guide address"
 placeholder="http://guide.example.lan/guide.xml"> <button name="action" value="enter">Use this address</button></form>
</div></section>
<section class="card"><h2>Add IPTV channels (optional)</h2><div class="choose">
<p class="muted">The guide of your IPTV channels, such as Dispatcharr's: copy its EPG address and add
<code>?tvg_id_source=tvg_id</code>, so that a channel keeps its listings when its number changes. Channels whose ids are
numbers are numbered from {IPTV_NUMBERS} up.</p>
<form method="post" action="{GUIDE_PATH}"><input type="url" name="url" required aria-label="IPTV guide address"
 placeholder="http://dispatcharr.example.lan:9191/output/epg?tvg_id_source=tvg_id"> <button name="action" value="iptv">Add</button></form>
{remove}</div></section>
{back}
</div>
</main>
</body></html>"""
    return web.Response(text=page, content_type=HTML, status=status, headers={
        'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; style-src 'unsafe-inline'; form-action 'self'"})


def _state(guide: Guide, health: dict) -> str:
    if guide.age() is None:
        return 'Still being built'
    if guide.changing:
        return 'Being rebuilt'
    if not health['healthy']:
        return 'Out of date'
    return 'Degraded' if health['degraded'] else 'Up to date'


def _guide_rows(guide: Guide) -> list[tuple[str, str]]:
    """What is known of the guide's last build"""
    age, status, health = guide.age(), guide.status, guide.health()
    built = 'Not built yet' if age is None else time.strftime('%d %b %Y, %H:%M', time.localtime(time.time() - age))
    state = _state(guide, health)
    good = ' good' if state == 'Up to date' else ''
    rows = [('State', f'<span class="badge{good}">{state}</span>'), ('Last built', built)]
    if guide.hours:
        rows.append(('Rebuilt every', f'{guide.hours:g} hours'))
    if health.get('source_age_seconds') is not None:
        rows.append(('Main feed last read', f'{health["source_age_seconds"] // 3600:,} hours ago'))
    if health.get('future_coverage_hours') is not None:
        rows.append(('Listings still to come', f'{health["future_coverage_hours"]:,} hours'))
    problems = [text for name, text in (('using_cached_source', 'the main feed could not be read'),
                                        ('iptv_problem', 'the IPTV feed could not be read'),
                                        ('artwork_problem', 'artwork could not be prepared')) if health.get(name)]
    if problems:
        rows.append(('Problems', ', '.join(problems).capitalize()))
    if 'build_seconds' in status:
        rows.append(('Last build took', f'{status["build_seconds"]:,} seconds'))
    counts = [('channels', 'Channels'), ('programmes', 'Programmes'), ('without_picture', 'Without a working picture in the feed'),
              ('filled', 'Given TMDB artwork instead'), ('numbered', 'Episode numbers moved out of titles'),
              ('unclear', 'Pictures that could not be checked')]
    return rows + [(label, f'{status[name]:,}') for name, label in counts if name in status]


async def details_page(request: web.Request) -> web.Response:
    guide, artwork = request.app[GUIDE], request.app[ARTWORK].current
    sections = [('Guide', _guide_rows(guide) if guide.source else [
        ('State', f'No guide: <a href="{GUIDE_PATH}">choose one</a>')])]
    if artwork is not None:
        entries = [e for e in artwork.entries() if '|' not in e['key']]
        sections.append(('Artwork', [
            ('Titles', f'{len(entries):,}'),
            ('With a picture', f'{sum(1 for e in entries if e.get("poster_path")):,}'),
            ('Your choices', f'{sum(1 for e in entries if e.get("source") == "user"):,}')]))
    links = ['/guide.xml', '/health'] if guide.source else ['/health']
    sections.append(('Addresses', [(path, f'<a href="{path}">{html.escape(guide.public_url + path)}</a>')
                                   for path in links]))
    feeds_read = [('Main guide', html.escape(sources.name(guide.source)) if guide.source else 'None')]
    if guide.iptv:
        feeds_read.append(('IPTV guide', html.escape(sources.host(guide.iptv))))
    sections.append(('Feeds', feeds_read))
    body = ''.join(f'<section class="card"><h2>{name}</h2>{_rows(rows)}</section>' for name, rows in sections)
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>EPG-Art-Enhancer</title>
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
    return web.Response(text=page, content_type=HTML,
                        headers={'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; style-src 'unsafe-inline'"})


def address(view: dict[str, str]) -> str:
    return ARTWORK_PATH + ('?' + urlencode(view) if view else '')
