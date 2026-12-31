import asyncio
import json
import logging
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from epg_art_enhancer import feeds, pictures
from epg_art_enhancer.__main__ import build_app
from epg_art_enhancer.guide import Guide
from epg_art_enhancer.web import RequestLog, create_app
from tests.fakes import FakeTmdb, result

PUBLIC = 'http://guide.example.lan'


def soon(hours):
    return time.strftime('%Y%m%d%H%M%S', time.gmtime(time.time() + hours * 3600))


FEED = b'''<tv><channel id="a"><display-name>A</display-name></channel>
<programme channel="a" start="1" stop="2"><title>Good</title><icon src="http://x/good"/></programme>
<programme channel="a" start="2" stop="3"><title>Gone S2 Ep. 3</title><icon src="http://x/gone"/></programme>
<programme channel="a" start="3" stop="4"><title>Unlisted</title><icon src="http://x/gone"/></programme>
<programme channel="a" start="4" stop="5"><title>Unsure</title><icon src="http://x/timeout"/></programme>
<programme channel="a" start="5" stop="6"><title>Bare</title><desc>d</desc></programme></tv>'''
IPTV = '''<tv><channel id="7"><display-name>Seven</display-name></channel><channel id="x"/>
<programme channel="7" start="{START} +0000" stop="{STOP} +0000"><title>Extra</title></programme></tv>'''.replace('{START}', soon(1)).replace('{STOP}', soon(2)).encode()
ANSWERS = {'http://x/good': True, 'http://x/gone': False, 'http://x/timeout': None}


class FeedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.copy = Path(folder.name) / 'copy.xml'

    def test_parse_refuses_entities_and_other_documents(self):
        for data in (b'<!ENTITY a "b"><tv/>', b'<tv/>', b'<html/>'):
            with self.assertRaises(ValueError):
                feeds.parse(data)

    def test_the_last_copy_stands_in(self):
        with self.assertRaises(ValueError):
            feeds.read('u', self.copy, lambda _: b'<html/>')
        feeds.read('u', self.copy, lambda _: FEED)
        for bad in (b'<html/>', b'<tv><channel/><programme/></tv>'):
            self.assertEqual(len(feeds.read('u', self.copy, lambda _, bad=bad: bad).findall('programme')), 5)

    def test_fetch_wants_http(self):
        with self.assertRaises(ValueError):
            feeds.fetch('file:///etc/hostname')

    def test_names_are_looked_up_once_in_a_while(self):
        now, asked = [0], []
        cache = feeds.NameCache(lambda *a: asked.append(a), lambda: now[0], keep=10)
        for now[0] in (0, 5, 20):
            cache('host', 80)
        self.assertEqual(len(asked), 2)

    def test_fetch_and_picture_answers_over_http(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                code = int(self.path[1:])
                self.send_response(code)
                self.send_header('Content-Type', 'image/png')
                self.end_headers()
                self.wfile.write(b'data')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/'
        self.assertEqual(feeds.fetch(url + '200'), b'data')
        with self.assertRaises(ValueError):
            feeds.fetch(url + '200', limit=2)
        self.assertEqual([pictures.picture_works(url + c) for c in ('200', '404', '500')], [True, False, None])
        self.assertFalse(pictures.picture_works('file:///x'))

    def test_checker_remembers(self):
        now, asked = [0], []

        def check(url):
            asked.append(url)
            return ANSWERS[url]

        checker = pictures.Checker(self.copy, check, lambda: now[0])
        checker.results(set(ANSWERS))
        asked.clear()
        now[0] = 2 * feeds.DAY
        checker.results(set(ANSWERS))
        self.assertEqual(sorted(asked), ['http://x/gone', 'http://x/timeout'])
        checker.save()
        self.assertIn('http://x/good', pictures.Checker(self.copy).known)


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmdb = FakeTmdb()
        await self.tmdb.server.start_server()
        for title in ('Gone', 'Bare', 'Extra'):
            self.tmdb.results[title] = [result('tv', len(title), title, backdrop=None if title == 'Extra' else '/b.jpg')]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.artwork = self.tmdb.artwork(Path(folder.name) / 'artwork')
        feed = {'main': FEED, 'iptv': IPTV}
        self.guide = Guide(Path(folder.name), 'main', PUBLIC, self.artwork, iptv='iptv',
                           retrieve=feed.__getitem__, check=ANSWERS.get)
        self.client = TestClient(TestServer(create_app(self.guide, self.artwork)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.tmdb.server.close()

    async def test_the_guide(self):
        self.assertEqual((await self.client.get('/guide.xml')).status, 503)
        self.assertEqual((await self.client.get('/health')).status, 503)
        await self.guide.build()
        tree = ET.fromstring(await (await self.client.get('/guide.xml')).read())
        icons = {p.findtext('title'): i.get('src') if (i := p.find('icon')) is not None else None
                 for p in tree.findall('programme')}
        self.assertEqual(icons, {'Good': 'http://x/good', 'Gone': PUBLIC + '/artwork/landscape?title=Gone',
                                 'Unlisted': 'http://x/gone', 'Unsure': 'http://x/timeout',
                                 'Bare': PUBLIC + '/artwork/landscape?title=Bare', 'Extra': PUBLIC + '/artwork/poster?title=Extra'})
        health = await (await self.client.get('/health')).json()
        self.assertEqual((health['filled'], health['healthy'], health['numbered']), (3, True, 1))

    async def test_artwork_by_title(self):
        response = await self.client.get('/artwork/poster', params={'title': 'Gone', 'season': '1'})
        self.assertEqual((response.status, response.content_type), (200, 'image/jpeg'))
        self.tmdb.details['tv/4'] = {'name': 'Gone', 'aggregate_credits': {'cast': [
            {'id': 7, 'name': 'Ada Example', 'roles': [{'character': 'Captain'}], 'profile_path': '/ada.jpg'}, {'name': 'Bo Sample'}]}}
        details = await (await self.client.get('/artwork/details?title=Gone')).json()
        self.assertEqual(details['tmdb'], 'tv/4')
        self.assertTrue(details['cast'][0].pop('photo').endswith('/ada.jpg'))
        self.assertEqual(details['cast'], [{'id': 7, 'name': 'Ada Example', 'character': 'Captain'},
                                           {'id': None, 'name': 'Bo Sample', 'character': '', 'photo': None}])
        for url in ('/artwork/poster?title=Nothing', '/artwork/details?title=Nothing', '/artwork/poster'):
            self.assertEqual((await self.client.get(url)).status, 404)

    async def test_details_kept_without_a_cast_are_fetched_again(self):
        self.tmdb.details['tv/4'] = {'name': 'Gone'}
        await self.client.get('/artwork/details?title=Gone')
        kept = self.artwork._details_file('tv/4')
        old = json.loads(kept.read_text())
        del old['cast']
        kept.write_text(json.dumps(old))
        self.tmdb.details['tv/4'] = {'name': 'Gone', 'aggregate_credits': {'cast': [{'name': 'Ada Example'}]}}
        details = await (await self.client.get('/artwork/details?title=Gone')).json()
        self.assertEqual([p['name'] for p in details['cast']], ['Ada Example'])

    async def test_episode_links(self):
        self.tmdb.details['tv/4'] = {'name': 'Gone', 'number_of_seasons': 2}
        self.tmdb.details['tv/4/season/1'] = {'episodes': [
            {'episode_number': 9, 'name': 'The Visit', 'still_path': '/v.jpg', 'guest_stars': [{'name': 'Ada Example'}],
             'overview': 'A long lost cousin arrives and turns the whole household upside down for a week.'}]}
        self.tmdb.details['tv/4/season/2'] = {'episodes': [
            {'episode_number': 5, 'name': 'Sam\u2019s Day: Part 1', 'still_path': '/s.jpg'},
            {'episode_number': 6, 'name': 'Another', 'still_path': '/a.jpg'}]}
        show = 'https://www.themoviedb.org/tv/4/season/'

        async def link(**episode):
            answer = await self.client.get('/artwork/details', params={'title': 'Gone', **episode})
            return (await answer.json()).get('episode_link')

        # the title decides, whatever the numbers say, and is looked for in other seasons too
        self.assertEqual(await link(season='2', episode='6', subtitle="Sam'sDay (1)"), show + '2/episode/5')
        self.assertEqual(await link(season='2', episode='6', subtitle='The Visit'), show + '1/episode/9')
        self.assertEqual(await link(subtitle='The Visit'), show + '1/episode/9')
        # then the description
        for said in ('Liz (guest star Ada Example) visits the family at home.',
                     'A long-lost cousin arrives, and turns the household upside down for a week'):
            self.assertEqual(await link(season='1', episode='1', description=said), show + '1/episode/9', said)
        # then the numbers
        self.assertEqual(await link(season='2', episode='6', subtitle='Unknown'), show + '2/episode/6')
        self.assertEqual(await link(season='2', episode='5'), show + '2/episode/5')
        for other in ({}, {'subtitle': 'Episode 5'}, {'season': '2', 'episode': '7'}, {'season': 'x', 'episode': '5'},
                      {'season': '../1', 'episode': '9'}, {'description': 'Too short'}):
            self.assertIsNone(await link(**other), other)

        async def still(**episode):
            return await self.client.get('/artwork/still', params={'title': 'Gone', **episode})

        answer = await still(subtitle='The Visit')
        self.assertEqual((answer.status, await answer.read()), (200, b'JPEGv.jpg'))
        self.assertEqual((await still(season='2', episode='7')).status, 404)

    async def test_an_actor_links_to_imdb_else_tmdb(self):
        self.tmdb.details['person/7'] = {'imdb_id': 'nm0000007'}
        self.tmdb.details['person/8'] = {'imdb_id': 'javascript:x'}

        async def link(person):
            return (await (await self.client.get('/artwork/person', params={'id': person})).json())['link']

        self.assertEqual(await link('7'), 'https://www.imdb.com/name/nm0000007/')
        self.assertEqual(await link('7'), 'https://www.imdb.com/name/nm0000007/')
        for person in ('8', '9'):
            self.assertEqual(await link(person), 'https://www.themoviedb.org/person/' + person)
        self.assertEqual((await self.client.get('/artwork/person?id=../1')).status, 404)

    async def test_corrections(self):
        await self.guide.build()
        page = await (await self.client.get('/artwork')).text()
        self.assertIn('Gone', page)
        script = await self.client.get('/artwork/artwork.js')
        self.assertEqual(script.content_type, 'text/javascript')
        found = await (await self.client.get('/artwork/search.json?q=Gone&title=Gone')).json()
        self.assertEqual(found['results'][0]['tmdb'], 'tv/4')
        data = {'title': 'Gone', 'action': 'none'}
        foreign = await self.client.post('/artwork', data=data, headers={'Origin': 'http://evil.example'})
        self.assertEqual(foreign.status, 403)
        self.assertEqual((await self.client.post('/artwork', data=data, allow_redirects=False)).status, 303)
        self.assertIsNone(self.artwork.entry('Gone')['tmdb'])
        await self.client.post('/artwork', data={'title': 'Gone', 'action': 'automatic'}, allow_redirects=False)
        self.assertIsNone(self.artwork.entry('Gone'))
        for data in ({'title': 'Gone', 'action': 'set', 'reference': 'x'}, {'title': '', 'action': 'none'},
                     {'title': 'Gone', 'action': 'what'}):
            self.assertEqual((await self.client.post('/artwork', data=data)).status, 400)

    async def test_letters_and_pages(self):
        for number in range(105):
            self.artwork.set_none(f'Apple {number:03}')
        self.artwork.set_none('Banana')
        self.artwork.set_none('24 Hours')

        async def page(query):
            return await (await self.client.get('/artwork' + query)).text()

        first = await page('')
        self.assertIn('Page 1 of 2', first)
        self.assertNotIn('Banana', first)
        self.assertIn('Banana', await page('?page=2'))
        self.assertIn('Page 2 of 2', await page('?page=99'))
        self.assertIn('Page 1 of 2', await page('?page=x'))
        letter_b = await page('?letter=B')
        self.assertIn('Banana', letter_b)
        self.assertNotIn('Apple 001', letter_b)
        self.assertIn('24 Hours', await page('?letter=%23'))
        self.assertIn('<span>Z</span>', letter_b)
        self.assertIn('name="view" value="letter=A&amp;page=2"', await page('?letter=A&page=2'))
        response = await self.client.post('/artwork', allow_redirects=False,
                                          data={'title': 'Banana', 'action': 'none', 'view': 'letter=B&evil=1'})
        self.assertEqual(response.headers['Location'], '/artwork?letter=B')

    async def test_details_tab(self):
        page = await (await self.client.get('/details')).text()
        self.assertIn('Still being built', page)
        self.guide.source, self.guide.iptv = 'http://user:secret@feed.example.lan/x?token=abc', ''
        self.guide.retrieve, self.guide.hours = {self.guide.source: FEED}.__getitem__, 6
        await self.guide.build()
        page = await (await self.client.get('/details')).text()
        for text in ('Up to date', '6 hours', 'Given TMDB artwork instead', 'With a picture', 'feed.example.lan',
                     PUBLIC + '/guide.xml'):
            self.assertIn(text, page)
        self.assertNotIn('secret', page)
        self.assertNotIn('token', page)
        self.assertIn('href="/details"', await (await self.client.get('/artwork')).text())

    async def test_the_loop_keeps_going_after_an_error(self):
        self.guide.source = 'missing'
        task = asyncio.create_task(self.guide.loop(1, retry_seconds=0.01))
        await asyncio.sleep(0.05)
        self.assertFalse(self.guide.path.exists())
        self.guide.source = 'main'
        for _ in range(200):
            if self.guide.path.exists():
                break
            await asyncio.sleep(0.01)
        task.cancel()
        self.assertTrue(self.guide.path.exists())


class RequestLogTests(unittest.TestCase):
    def line(self, path, remote='192.0.2.10', status=200):
        request = make_mocked_request('GET', path, headers={'User-Agent': 'Player/1\tx'}).clone(remote=remote)
        response = web.Response(status=status)
        with self.assertLogs('requests', 'INFO') as logs:
            RequestLog(logging.getLogger('requests'), '').log(request, response, 0.012)
            logging.getLogger('requests').info('end')
        return logs.output[:-1]

    def test_one_line_a_request(self):
        line, = self.line('/artwork/poster?title=Ghosts')
        for text in ('192.0.2.10 GET /artwork/poster?title=Ghosts 200', '12 ms', "'Player/1\\tx'"):
            self.assertIn(text, line)

    def test_only_a_failed_health_check_of_its_own_is_logged(self):
        self.assertEqual(self.line('/health', '127.0.0.1'), [])
        self.assertTrue(self.line('/health', '127.0.0.1', 503))
        self.assertTrue(self.line('/health'))


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = {'SOURCE_URL': 'http://x', 'PUBLIC_URL': PUBLIC, 'DATA_DIR': folder.name}

    def test_a_guide_needs_a_public_address(self):
        with self.assertRaisesRegex(SystemExit, 'PUBLIC_URL'):
            build_app({**self.settings, 'PUBLIC_URL': ''})

    async def test_without_a_source_only_artwork_is_served(self):
        app = build_app({'DATA_DIR': self.settings['DATA_DIR']})
        async with TestClient(TestServer(app)) as client:
            health = await client.get('/health')
            self.assertEqual((health.status, (await health.json())['guide']), (200, False))
            self.assertEqual((await client.get('/guide.xml')).status, 404)
            self.assertEqual((await client.get('/details')).status, 200)

    def test_wrong_settings_are_named(self):
        for name, value in (('HOURS', '-1'), ('HOURS', '0'), ('HOURS', 'nan'), ('HOURS', 'often'),
                            ('PUBLIC_URL', 'guide'), ('IPTV_URL', 'x'), ('KEEP_MISS_DAYS', '0'),
                            ('DATA_DIR', '/dev/null/x')):
            with self.subTest(name=name, value=value), self.assertRaisesRegex(SystemExit, name):
                build_app({**self.settings, name: value})

    def test_without_a_key_there_is_no_artwork(self):
        app = build_app({**self.settings, 'HOURS': '1'})
        self.assertNotIn('/artwork', {r.canonical for r in app.router.resources()})


if __name__ == '__main__':
    unittest.main()
