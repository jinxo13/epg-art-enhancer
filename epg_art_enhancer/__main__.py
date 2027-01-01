"""Run the server. Settings come from the environment: see .env.example"""
from __future__ import annotations

import logging
import os
import socket
import tempfile
from pathlib import Path

from aiohttp import web

from epg_art_enhancer import __version__, sources
from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.cache import Retention
from epg_art_enhancer.feeds import NameCache, is_web
from epg_art_enhancer.guide import Guide
from epg_art_enhancer.remote_setup import saved_key
from epg_art_enhancer.web import RequestLog, create_app

log = logging.getLogger(__name__)


def _number(env, name: str, default: float, low: float, high: float) -> float:
    text = (env.get(name) or '').strip()
    try:
        value = float(text) if text else default
    except ValueError:
        value = float('nan')
    if not low <= value <= high:  # also true of 'nan'
        raise SystemExit(f'{name} must be a number from {low:g} to {high:g}, not {text!r}')
    return value


def _address(env, name: str, required: bool = True) -> str:
    value = (env.get(name) or '').strip()
    if not value and not required:
        return ''
    if not is_web(value):
        raise SystemExit(f'Set {name} to an http or https address')
    return value


def build_app(env=os.environ) -> web.Application:
    """The application the settings describe; SystemExit says which setting is wrong"""
    source = _address(env, 'SOURCE_URL', required=False)  # without a guide, only artwork is served
    public = _address(env, 'PUBLIC_URL', required=False)
    iptv = _address(env, 'IPTV_URL', required=False)
    hours = _number(env, 'HOURS', 6, 0.1, 168)
    retention = Retention(matches=int(_number(env, 'KEEP_MATCH_DAYS', 180, 1, 3650)),
                          misses=int(_number(env, 'KEEP_MISS_DAYS', 7, 1, 3650)),
                          files=int(_number(env, 'KEEP_FILE_DAYS', 90, 1, 3650)))
    folder = Path(env.get('DATA_DIR') or 'data')
    try:
        folder.mkdir(parents=True, exist_ok=True)
        tempfile.TemporaryFile(dir=folder).close()
    except OSError as error:
        raise SystemExit(f'DATA_DIR {folder} cannot be written: {error}') from None
    key = saved_key(folder) or (env.get('TMDB_API_KEY') or '').strip()  # one given on the Setup page goes first

    def make_artwork(with_key: str) -> Artwork:
        return Artwork(with_key, folder / 'artwork', retention=retention)

    artwork = make_artwork(key) if key else None
    guide = Guide(folder, source, public, artwork, iptv=iptv)
    if guide.source and not source and not public:  # chosen on the page, before PUBLIC_URL was taken out
        log.error('The chosen guide needs PUBLIC_URL, for its picture links: serving artwork only until it is set')
        guide.source = ''
    if guide.source:
        _address(env, 'PUBLIC_URL')  # picture links in the guide start with it
        log.info('The guide comes from %s', sources.name(guide.source))
    else:
        log.info('No guide chosen and no SOURCE_URL, so there is no TV guide: serving artwork only')
    if not key:
        log.warning('No TMDB_API_KEY, so there is no artwork')
    return create_app(guide, artwork, hours, (env.get('SETUP_TOKEN') or '').strip(), make_artwork)


def main() -> None:
    logging.basicConfig(level=os.environ.get('LOG_LEVEL', 'INFO'),
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    socket.getaddrinfo = NameCache(socket.getaddrinfo)
    log.info('epg-art-enhancer %s', __version__)
    web.run_app(build_app(), port=int(_number(os.environ, 'PORT', 8080, 1, 65535)), access_log_class=RequestLog,
                access_log=logging.getLogger('epg_art_enhancer.requests'))


if __name__ == '__main__':
    main()
