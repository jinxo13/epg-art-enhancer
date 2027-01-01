"""The XMLTV feeds: reading them, adding the IPTV channels and tidying episode titles"""
from __future__ import annotations

import logging
import re
import socket
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

MAX_XML = 30 * 1024 * 1024  # some players refuse more than 32 MiB
DAY = 86400
USER_AGENT = 'epg-art-enhancer'
IPTV_SUFFIX = ' IPTV'  # tells an IPTV channel from the aerial one of its name
IPTV_NUMBERS = 1000  # IPTV channels are numbered 1000 plus their own number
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


def fetch(url: str, limit: int = MAX_XML, timeout: float = 60) -> bytes:
    if not url.startswith(('http://', 'https://')):
        raise ValueError('A feed address must be http or https')
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Response is too large')
    return data


def write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_bytes(data)
    temporary.replace(path)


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
    old = copy.read_bytes() if copy.exists() else b''
    try:
        data = retrieve(url)
        tree = parse(data)
        if len(data) * 2 < len(old) and time.time() - copy.stat().st_mtime < 2 * DAY:
            raise ValueError('The feed is much smaller than before')
        write(copy, data)
        return tree
    except (OSError, ValueError, ET.ParseError) as error:
        if not old:
            raise
        log.warning('Using the last copy of %s: %s: %s', copy.name, type(error).__name__, error)
        fell_back()
        return parse(old)


def number_episodes(tree: ET.Element) -> int:
    """Give each episode of a series the same title, with the season and episode in their own fields"""
    numbered = 0
    for programme in tree.findall('programme'):
        title = programme.find('title')
        text = (title.text or '').strip() if title is not None else ''
        found = next(filter(None, (pattern.search(text) for pattern in NUMBERED)), None)
        if not found or not found.start():
            continue
        title.text = text[:found.start()]
        numbered += 1
        systems = {e.get('system') for e in programme.findall('episode-num')}  # other numberings are kept
        season, episode = int(found[1]), int(found[2])
        at = next((i for i, child in enumerate(programme) if child.tag in AFTER_NUMBER), len(programme))
        for system, value in (('xmltv_ns', f"{season - 1 if season else ''}.{episode - 1 if episode else ''}."),
                              ('onscreen', f'S{season}E{episode}')):
            if system in systems:
                continue
            element = ET.Element('episode-num', system=system)
            element.text = value
            programme.insert(at, element)
            at += 1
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


def has_numbered_channels(tree: ET.Element) -> bool:
    """Whether add_iptv can take anything from this guide: it goes by channel ids that are numbers"""
    return any((channel.get('id') or '').isdigit() for channel in tree.findall('channel'))


def add_iptv(tree: ET.Element, iptv: ET.Element, now: float) -> None:
    """Add the IPTV listings from just finished to a week ahead, numbered as on the PVR so that it pairs them by
    number. Only programmes of a channel the feed declares are taken."""
    taken = {c.get('id') for c in tree.findall('channel')}
    names = {c.get('id', ''): c for c in iptv.findall('channel')}
    programmes = []
    for programme in iptv.findall('programme'):
        key = programme.get('channel') or ''
        start = when(programme.get('start') or '')
        if key not in names or not key.isdigit() or 'iptv-' + key in taken or start is None:
            continue
        stop = when(programme.get('stop') or '') or start + DAY
        if start < now + 7 * DAY and stop > now - IPTV_PAST_SECONDS:
            programmes.append(programme)
    listed = {p.get('channel') for p in programmes}
    at = len(tree.findall('channel'))
    for key, channel in names.items():
        if key not in listed:
            continue
        entry = ET.Element('channel', id='iptv-' + key)
        ET.SubElement(entry, 'display-name').text = (channel.findtext('display-name') or key) + IPTV_SUFFIX
        ET.SubElement(entry, 'lcn').text = str(IPTV_NUMBERS + int(key))
        tree.insert(at, entry)
        at += 1
    for programme in programmes:
        programme.set('channel', 'iptv-' + programme.get('channel'))
        tree.append(programme)
