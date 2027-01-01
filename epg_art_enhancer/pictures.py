"""Keeping the feed's pictures that work, and putting artwork where one is broken or missing"""
from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from epg_art_enhancer.feeds import DAY, USER_AGENT, is_web, write

KEEP = {True: 7 * DAY, False: DAY}  # recheck working pictures weekly, missing ones daily
FORGET = 14 * DAY
GIVE_UP = 5  # a server's pictures in a row without a clear answer: leave its others for the next build
AS_IT_IS = "%/:=&?~#+!$,;'@()*[]"  # of an address; spaces and other letters are quoted, as players do
BEFORE_ICON = {'title', 'sub-title', 'desc', 'credits', 'date', 'category', 'keyword', 'language',
               'orig-language', 'length'}  # XMLTV order: icon comes after these


def picture_works(url: str) -> bool | None:
    """True or False when the server gives a clear answer, None when it does not"""
    if not is_web(url):
        return False
    try:
        request = urllib.request.Request(urllib.parse.quote(url, safe=AS_IT_IS), headers={'User-Agent': USER_AGENT})
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.headers.get_content_type().startswith('image/') and bool(response.read(1))
    except urllib.error.HTTPError as error:
        error.close()
        return False if error.code in (403, 404, 410) else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _server(url: str) -> str:
    return url.split('/', 3)[2] if url.count('/') > 1 else ''


class Checker:
    """Remembers which pictures work, so each is asked for rarely"""

    def __init__(self, path: Path, check: Callable = picture_works, clock: Callable = time.time, workers: int = 4):
        self.path, self.check, self.clock, self.workers = Path(path), check, clock, workers
        try:
            self.known = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.known = {}

    def results(self, urls: set[str]) -> dict[str, bool | None]:
        now = self.clock()
        due = [u for u in sorted(urls)
               if u not in self.known or now - self.known[u][1] > KEEP[self.known[u][0]]]
        silent: dict[str, int] = {}  # server: how many times in a row it gave no clear answer

        def ask(url: str) -> bool | None:
            server = _server(url)
            if silent.get(server, 0) >= GIVE_UP:
                return None
            works = self.check(url)
            silent[server] = silent.get(server, 0) + 1 if works is None else 0
            return works

        with ThreadPoolExecutor(self.workers) as pool:
            for url, works in zip(due, pool.map(ask, due), strict=True):
                if works is not None:
                    self.known[url] = [works, now]
        return {u: self.known[u][0] if u in self.known else None for u in urls}

    def save(self) -> None:
        now = self.clock()
        self.known = {u: v for u, v in self.known.items() if now - v[1] < FORGET}
        write(self.path, json.dumps(self.known).encode())


def fill(tree: ET.Element, checker: Checker, artwork: Callable[[ET.Element], str | None]) -> dict[str, int]:
    """Put artwork(programme) where a programme has no picture or a broken one. A picture that could not be
    checked is left alone."""
    def source(programme):
        icon = programme.find('icon')
        return icon.get('src', '') if icon is not None else ''

    programmes = tree.findall('programme')
    works = checker.results({source(p) for p in programmes if source(p)})
    gaps = [p for p in programmes if not source(p) or works[source(p)] is False]
    filled = 0
    for programme in gaps:
        url = artwork(programme)
        if not url:
            continue
        icon = programme.find('icon')
        if icon is None:
            icon = ET.Element('icon')
            programme.insert(sum(child.tag in BEFORE_ICON for child in programme), icon)
        icon.attrib.clear()
        icon.set('src', url)
        filled += 1
    return {'programmes': len(programmes), 'without_picture': len(gaps), 'filled': filled,
            'unclear': sum(result is None for result in works.values())}
