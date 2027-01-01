"""Where the guide comes from: the guides offered on the Guide page, and the one chosen there"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from epg_art_enhancer import feeds

log = logging.getLogger(__name__)
MASK = '•••'
# parts of an address that can be a login: a parameter's name, or a long value with digits in it, like a key
SECRET_NAME = re.compile(r'user|login|e?mail|pass|pwd|pin|key|token|auth|secret|sig|session|code|^[up]$', re.IGNORECASE)
KEY_LIKE = re.compile(r'(?=.*\d)[\w.~+=-]{20,}')
XMLTV_NET = 'https://xmltv.net/xml_files/'
# Free guides by area: name, address. Any other is entered by its address.
PLACES = (  # the file has the same name, with _ for a space
    'Adelaide', 'Albany', 'Ballarat', 'Bendigo', 'Brisbane', 'Broken Hill', 'Bunbury', 'Cairns', 'Canberra',
    'Coffs Harbour', 'Darwin', 'Geelong', 'Gippsland', 'Griffith', 'Hobart', 'Jurien Bay', 'Launceston',
    'Lismore', 'Mackay', 'Mandurah', 'Melbourne', 'Newcastle', 'NT Regional', 'Perth', 'Port Augusta',
    'QLD Regional', 'Renmark', 'Riverland', 'Rockhampton', 'SA Regional', 'Shepparton', 'South East SA',
    'Spencer Gulf', 'Sunshine Coast', 'Sydney', 'Tamworth', 'TAS Regional', 'Toowoomba', 'Townsville',
    'WA Regional', 'Wagga Wagga', 'Wide Bay', 'Wollongong')
NAMED_OTHERWISE = {
    'Albury / Wodonga': 'Albury_Wodonga', 'Central Coast NSW': 'Central_Coast', 'Gold Coast': 'Goldcoast',
    'Mildura / Sunraysia': 'Mildura_Sunraysia', 'NSW Regional': 'Remote_Central',
    'Orange / Dubbo': 'Orange_Dubbo', 'South Coast NSW': 'South_Coast',
    'Taree / Port Macquarie': 'Taree_Port_Macquarie'}
GUIDES = {f'Australia: {place}': f'{XMLTV_NET}{file}.xml' for place, file in sorted(
    {**{place: place.replace(' ', '_') for place in PLACES}, **NAMED_OTHERWISE}.items())}


def valid(address: str) -> bool:
    try:
        parts = urlsplit(address)
        return parts.scheme in ('http', 'https') and bool(parts.hostname) and not any(c.isspace() for c in address)
    except ValueError:
        return False


def host(address: str) -> str:
    """A feed's server only: its path or query can hold a login"""
    return urlsplit(address).hostname or 'not set'


def shown(address: str) -> str:
    """A feed's full address, for a page without a login: any password, user name or key in it is masked"""
    parts = urlsplit(address)
    server = parts.netloc.rpartition('@')[2]
    path = '/'.join(_masked(part) for part in parts.path.split('/'))
    query = '&'.join(_masked_parameter(part) for part in parts.query.split('&')) if parts.query else ''
    return f"{parts.scheme}://{MASK + '@' if '@' in parts.netloc else ''}{server}{path}{'?' + query if query else ''}"


def _masked(text: str) -> str:
    stem, dot, ending = text.rpartition('.')  # a key can have '.xml' after it
    if dot and KEY_LIKE.fullmatch(unquote(stem)):
        return f'{MASK}.{ending}' if len(ending) <= 4 else MASK
    return MASK if KEY_LIKE.fullmatch(unquote(text)) else text


def _masked_parameter(text: str) -> str:
    key, equals, value = text.partition('=')
    if not equals:
        return _masked(text)
    return f'{key}={MASK if value and SECRET_NAME.search(unquote(key)) else _masked(value)}'


def name(address: str) -> str:
    """How a guide is shown: its name if it is one of those offered, else its server"""
    return next((name for name, offered in GUIDES.items() if offered == address), None) or host(address)


class Choice:
    """A guide chosen on the page, kept over restarts. It goes before the one in the settings."""

    def __init__(self, path: Path):
        self.path = path

    def read(self) -> str | None:
        """The address, '' for none at all, or None when nothing was chosen"""
        try:
            address = json.loads(self.path.read_text())['url']
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            address = None
        if isinstance(address, str) and (not address or valid(address)):
            return address
        log.warning('%s cannot be used, so the guide in the settings is', self.path.name)
        return None

    def save(self, address: str) -> None:
        feeds.write(self.path, json.dumps({'url': address}).encode())

    def forget(self) -> None:
        self.path.unlink(missing_ok=True)
