"""Run the server. Settings come from the environment: see .env.example"""
from __future__ import annotations

import logging
import os
import socket
from pathlib import Path

from aiohttp import web

from guide_enhancer import __version__
from guide_enhancer.artwork import Artwork
from guide_enhancer.feeds import NameCache
from guide_enhancer.guide import Guide
from guide_enhancer.web import RequestLog, create_app


def build_app(env=os.environ) -> web.Application:
    for name in ('SOURCE_URL', 'PUBLIC_URL'):
        if not env.get(name, '').strip():
            raise SystemExit(f'Set {name}')
    folder = Path(env.get('DATA_DIR', 'data'))
    key = env.get('TMDB_API_KEY', '').strip()
    artwork = Artwork(key, folder / 'artwork') if key else None
    guide = Guide(folder, env['SOURCE_URL'].strip(), env['PUBLIC_URL'].strip(), artwork,
                  iptv=env.get('IPTV_URL', '').strip())
    return create_app(guide, artwork, float(env.get('HOURS') or 6))


def main() -> None:
    logging.basicConfig(level=os.environ.get('LOG_LEVEL', 'INFO'),
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    socket.getaddrinfo = NameCache(socket.getaddrinfo)
    logging.getLogger(__name__).info('guide-enhancer %s', __version__)
    web.run_app(build_app(), port=int(os.environ.get('PORT') or 8080), access_log_class=RequestLog,
                access_log=logging.getLogger('guide_enhancer.requests'))


if __name__ == '__main__':
    main()
