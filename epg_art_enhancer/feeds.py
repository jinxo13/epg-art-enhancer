"""The XMLTV feeds: reading them, adding the IPTV channels and tidying episode titles"""
from __future__ import annotations

import gzip
import hashlib
import http.client
import io
import logging
import re
import socket
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

MAX_XML = 30 * 1024 * 1024  # some players refuse more than 32 MiB
DAY = 86400
USER_AGENT = 'epg-art-enhancer'
GZIP = b'\x1f\x8b'  # how a gzip file starts
IPTV_SUFFIX = ' IPTV'  # tells an IPTV channel from the aerial one of its name
IPTV_PREFIX = 'iptv-'  # before its id
IPTV_NUMBERS = 1000  # an IPTV channel whose id is a number gets 1000 plus that
IPTV_PAST_SECONDS = 2 * 3600  # how long a finished IPTV programme stays listed
# titles that end with the episode: "Name S3 Ep. 4" or "Name: Season 3 Episode 4"
NUMBERED = (re.compile(r' S(\d{1,4}) Ep\. (\d{1,5})$'), re.compile(r': Season (\d{1,4}) Episode (\d{1,5})$'))
# XMLTV elements that come after episode-num
AFTER_NUMBER = {'video', 'audio', 'previously-shown', 'premiere', 'last-chance', 'new', 'subtitles', 'rating',
                'star-rating', 'review', 'image'}
log = logging.getLogger(__name__)


class NameCache:
    """Look each host name up once in a while, not once per request (some resolvers limit queries per minute)"""

    def __init__(self, lookup=socket.getaddrinfo, clock=time.monotonic, keep=300):
        self.lookup, self.clock, self.keep = lookup, clock, keep
        self.lock, self.answers = threading.Lock(), {}

    def __call__(self, *args, **kwargs):
        key = args, tuple(sorted(kwargs.items()))
        with self.lock:
            found = self.answers.get(key)
            if found is None or self.clock() - found[0] > self.keep:
                found = self.answers[key] = self.clock(), self.lookup(*args, **kwargs)
            return found[1]


def is_web(url: str) -> bool:
    """Whether an address is one of a web server, and not of a file, for example"""
    return url.partition('://')[0] in ('http', 'https') and '://' in url


def fetch(url: str, limit: int = MAX_XML, timeout: float = 60) -> bytes:
    if not is_web(url):
        raise ValueError('A feed address must be http or https')
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(limit + 1)
    except http.client.InvalidURL:  # its own words repeat the address, which can hold a login
        raise ValueError('The address is not valid') from None
    except http.client.HTTPException as error:
        raise OSError(f'The answer was cut short ({type(error).__name__})') from None
    if data.startswith(GZIP):  # a .xml.gz file
        try:
            data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(limit + 1)
        except (EOFError, zlib.error):
            raise ValueError('The compressed file is damaged') from None
    if len(data) > limit:
        raise ValueError('Response is too large')
    return data


def write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_bytes(data)
    temporary.replace(path)


def _origin(copy: Path) -> Path:
    return copy.with_name(copy.name + '.from')


def _mark(url: str) -> bytes:
    return hashlib.sha256(url.encode()).hexdigest().encode()  # not the address itself, which can hold a login


def keep(copy: Path, url: str, data: bytes) -> None:
    """Save a feed's copy, and which address it is of"""
    write(copy, data)
    write(_origin(copy), _mark(url))


def _kept(copy: Path, url: str) -> bytes:
    """The copy of the feed at this address, or nothing: one of another address must not stand in for it"""
    if not copy.exists():
        return b''
    origin = _origin(copy)
    return copy.read_bytes() if not origin.exists() or origin.read_bytes() == _mark(url) else b''


def parse(data: bytes) -> ET.Element:
    if b'<!ENTITY' in data.replace(b'\0', b'').upper():
        raise ValueError('XML entities are not supported')
    tree = ET.fromstring(data)
    if tree.tag != 'tv' or tree.find('channel') is None or tree.find('programme') is None:
        raise ValueError('Not a guide with channels and programmes')
    return tree


def read(url: str, copy: Path, retrieve: Callable[[str], bytes] = fetch,
         fell_back: Callable[[], None] = lambda: None) -> ET.Element:
    """The feed, or its last good copy (fell_back is then called) if it can't be read or has shrunk to a fragment"""
    old = _kept(copy, url)
    try:
        data = retrieve(url)
        tree = parse(data)
        if len(data) * 2 < len(old) and time.time() - copy.stat().st_mtime < 2 * DAY:
            raise ValueError('The feed is much smaller than before')
        keep(copy, url, data)
        return tree
    except (OSError, ValueError, ET.ParseError) as error:
        if not old:
            raise
        log.warning('Using the last copy of %s: %s: %s', copy.name, type(error).__name__, error)
        fell_back()
        return parse(old)


def _numbered(text: str) -> tuple[str, int, int] | None:
    """(the series' name, season, episode) of a title that ends with its episode's number"""
    found = next(filter(None, (pattern.search(text) for pattern in NUMBERED)), None)
    return (text[:found.start()], int(found[1]), int(found[2])) if found and found.start() else None


def _add_number(programme: ET.Element, season: int, episode: int) -> None:
    """Put the numbers in their own fields; those a programme has in some system already are kept"""
    systems = {e.get('system') for e in programme.findall('episode-num')}
    at = next((i for i, child in enumerate(programme) if child.tag in AFTER_NUMBER), len(programme))
    for system, value in (('xmltv_ns', f"{season - 1 if season else ''}.{episode - 1 if episode else ''}."),
                          ('onscreen', f'S{season}E{episode}')):
        if system not in systems:
            element = ET.Element('episode-num', system=system)
            element.text = value
            programme.insert(at, element)
            at += 1


def number_episodes(tree: ET.Element) -> int:
    """Give each episode of a series the same title, with the season and episode in their own fields"""
    numbered = 0
    for programme in tree.findall('programme'):
        title = programme.find('title')
        found = _numbered((title.text or '').strip()) if title is not None else None
        if found:
            title.text, season, episode = found
            _add_number(programme, season, episode)
            numbered += 1
    return numbered


def when(text: str) -> float | None:
    """An XMLTV time ('20300101093000 +1000', without a zone UTC) as seconds since 1970, or None"""
    for layout, value in (('%Y%m%d%H%M%S %z', text), ('%Y%m%d%H%M%S %z', text[:14] + ' +0000')):
        try:
            return datetime.strptime(value, layout).timestamp()
        except ValueError:
            continue
    return None


def covered_until(tree: ET.Element) -> float | None:
    """When the last programme of a guide ends (or starts, if no end is given)"""
    times = (when(p.get('stop') or p.get('start') or '') for p in tree.findall('programme'))
    return max((t for t in times if t is not None), default=None)


def _soon(programme: ET.Element, now: float) -> bool:
    """Whether a programme is on from just finished to a week ahead"""
    start = when(programme.get('start') or '')
    if start is None:
        return False
    stop = when(programme.get('stop') or '') or start + DAY
    return start < now + 7 * DAY and stop > now - IPTV_PAST_SECONDS


def _iptv_channel(key: str, channel: ET.Element) -> ET.Element:
    entry = ET.Element('channel', id=IPTV_PREFIX + key)
    ET.SubElement(entry, 'display-name').text = (channel.findtext('display-name') or key) + IPTV_SUFFIX
    if re.fullmatch(r'\d+', key, re.ASCII):
        ET.SubElement(entry, 'lcn').text = str(IPTV_NUMBERS + int(key))
    return entry


def add_iptv(tree: ET.Element, iptv: ET.Element, now: float) -> None:
    """Add the IPTV listings from just finished to a week ahead. Only programmes of a channel the feed declares are
    taken. An id that is a number also gives the channel its number, for a PVR that pairs them by number."""
    taken = {c.get('id') for c in tree.findall('channel')}
    channels = {key: c for c in iptv.findall('channel') if (key := c.get('id')) and IPTV_PREFIX + key not in taken}
    programmes = [p for p in iptv.findall('programme') if p.get('channel') in channels and _soon(p, now)]
    listed = {p.get('channel') for p in programmes}
    entries = [_iptv_channel(key, channel) for key, channel in channels.items() if key in listed]
    for at, entry in enumerate(entries, len(tree.findall('channel'))):
        tree.insert(at, entry)
    for programme in programmes:
        programme.set('channel', IPTV_PREFIX + programme.get('channel'))
        tree.append(programme)
