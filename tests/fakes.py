"""Stand-ins for TMDB and TVmaze"""
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.tvmaze import TvMaze

KEY = 'test-key'
TOKEN = 'eyJ.test-token'


def result(media, number, title, popularity=1.0, poster='/p.jpg', backdrop='/b.jpg', year='2001'):
    name, date = ('name', 'first_air_date') if media == 'tv' else ('title', 'release_date')
    return {'media_type': media, 'id': number, name: title, date: f'{year}-01-01', 'popularity': popularity,
            'poster_path': poster, 'backdrop_path': backdrop}


class FakeTmdb:
    """TMDB's search, details and image servers"""

    def __init__(self):
        self.results: dict[str, list[dict]] = {}
        self.details: dict[str, dict] = {}
        self.fail = False
        self.searches: list[str] = []
        self.auth: list[tuple[str | None, str | None]] = []
        self.downloads: list[str] = []
        self.shows: dict[str, list[dict]] = {}  # TVmaze search answers
        app = web.Application()
        app.router.add_get('/3/search/multi', self.search)
        app.router.add_get('/3/{media:tv|movie}/{id}', self.detail)
        app.router.add_get('/img/{size}/{name}', self.image)
        app.router.add_get('/3/person/{id}/external_ids', self.person)
        app.router.add_get('/3/search/tv', self.search_shows)
        app.router.add_get('/3/tv/{id}/season/{season}', self.season)
        app.router.add_get('/tvmaze/search/shows', self.tvmaze)
        self.server = TestServer(app)

    def _check(self, request: web.Request) -> None:
        self.auth.append((request.query.get('api_key'), request.headers.get('Authorization')))
        if self.fail:
            raise web.HTTPServiceUnavailable()

    async def search(self, request: web.Request) -> web.Response:
        self._check(request)
        self.searches.append(request.query['query'])
        return web.json_response({'results': self.results.get(request.query['query'], [])})

    async def search_shows(self, request: web.Request) -> web.Response:
        found = self.results.get(request.query['query'], [])
        return web.json_response({'results': [r for r in found if r.get('media_type') == 'tv']})

    async def season(self, request: web.Request) -> web.Response:
        item = self.details.get(f"tv/{request.match_info['id']}/season/{request.match_info['season']}")
        if item is None:
            raise web.HTTPNotFound()
        return web.json_response(item)

    async def tvmaze(self, request: web.Request) -> web.Response:
        return web.json_response(self.shows.get(request.query['q'], []))

    async def detail(self, request: web.Request) -> web.Response:
        self._check(request)
        item = self.details.get(f"{request.match_info['media']}/{request.match_info['id']}")
        if item is None:
            raise web.HTTPNotFound()
        return web.json_response(item)

    async def person(self, request: web.Request) -> web.Response:
        self._check(request)
        found = self.details.get('person/' + request.match_info['id'])
        if found is None:
            raise web.HTTPNotFound()
        return web.json_response(found)

    async def image(self, request: web.Request) -> web.Response:
        self.downloads.append(f"{request.match_info['size']}/{request.match_info['name']}")
        return web.Response(body=b'JPEG' + request.match_info['name'].encode(), content_type='image/jpeg')

    def artwork(self, folder: Path, key: str = KEY, clock=None) -> Artwork:
        options = {'clock': clock} if clock else {}
        shows = str(self.server.make_url('/tvmaze'))
        options.setdefault('tvmaze', TvMaze(shows, str(self.server.make_url('/img/')), pause=0, retry=(0,)))
        return Artwork(key, folder, api_url=str(self.server.make_url('/3')),
                       images_url=str(self.server.make_url('/img/')), retry=(0,), **options)
