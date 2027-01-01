"""What FetchTVWeb's Setup page can do: give a TMDB key, and see who reads the guide"""
import logging
import os
import stat
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from epg_art_enhancer import remote_setup
from epg_art_enhancer.__main__ import build_app
from epg_art_enhancer.artwork import Artwork
from epg_art_enhancer.guide import Guide
from epg_art_enhancer.tmdb import credentials
from epg_art_enhancer.web import _note_reader, create_app

TOKEN = 'made-up-setup-token'
GOOD = '0123456789abcdef0123456789abcdef'
OTHER = 'fedcba9876543210fedcba9876543210'
AUTH = {'Authorization': f'Bearer {TOKEN}'}


def setUpModule():
    logging.disable(logging.CRITICAL)


def tearDownModule():
    logging.disable(logging.NOTSET)


async def configuration(request: web.Request) -> web.Response:
    key = request.query.get('api_key')
    return web.Response(status=200 if key in (GOOD, OTHER) else 503 if key == 'busy-busy-busy-busy' else 401)


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        tmdb = web.Application()
        tmdb.add_routes([web.get('/configuration', configuration)])
        self.tmdb = TestServer(tmdb)
        await self.tmdb.start_server()
        self.addAsyncCleanup(self.tmdb.close)
        self.api = str(self.tmdb.make_url('')).rstrip('/')
        self.guide = Guide(self.folder, '', 'http://192.0.2.10:5006', None)
        self.client = await self.serve(TOKEN)

    async def serve(self, token, artwork=None):
        app = create_app(self.guide, artwork, token=token, api_url=self.api,
                         make_artwork=lambda key: Artwork(key, self.folder / 'artwork', api_url=self.api))
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client


class KeyTests(Case):
    async def test_a_key_starts_the_pictures_without_a_restart(self):
        self.assertFalse((await (await self.client.get('/health')).json())['artwork'])
        self.assertEqual((await self.client.get('/artwork')).status, 404)
        self.assertNotIn('href="/artwork"', await (await self.client.get('/guide')).text())
        reply = await self.client.post('/setup/tmdb.json', json={'key': f' {GOOD} '}, headers=AUTH)
        self.assertEqual((reply.status, await reply.json()), (200, {'ok': True}))
        self.assertTrue((await (await self.client.get('/health')).json())['artwork'])
        self.assertEqual((await self.client.get('/artwork')).status, 200)
        self.assertIn('href="/artwork"', await (await self.client.get('/guide')).text())
        self.assertIsNotNone(self.guide.shows)
        self.assertEqual(remote_setup.saved_key(self.folder), GOOD)
        self.assertEqual(stat.S_IMODE((self.folder / remote_setup.KEY_FILE).stat().st_mode), 0o600)
        first = self.guide.artwork
        self.guide._wake.clear()
        await self.client.post('/setup/tmdb.json', json={'key': OTHER}, headers=AUTH)
        self.assertTrue(self.guide._wake.is_set())  # built again, with what the old key could not find
        self.assertIs(self.guide.artwork, first)  # the same artwork, with the new key
        self.assertEqual(first._key, OTHER)

    async def test_a_key_that_does_not_work_is_not_kept(self):
        for given, status in (('0' * 32, 422), ('busy-busy-busy-busy', 502), ('short', 400), ('a b' * 10, 400), (7, 400)):
            with self.subTest(given):
                reply = await self.client.post('/setup/tmdb.json', json={'key': given}, headers=AUTH)
                self.assertEqual(reply.status, status)
                self.assertNotIn(str(given), (await reply.json())['error'])
        self.assertEqual((await self.client.post('/setup/tmdb.json', data='key', headers=AUTH)).status, 400)
        self.assertEqual(remote_setup.saved_key(self.folder), '')
        self.assertIsNone(self.guide.artwork)

    async def test_only_the_token_may_give_one(self):
        for headers in ({}, {'Authorization': 'Bearer wrong'}, {'Authorization': TOKEN}):
            reply = await self.client.post('/setup/tmdb.json', json={'key': GOOD}, headers=headers)
            self.assertEqual(reply.status, 401)
        without = await self.serve('')
        self.assertEqual((await without.post('/setup/tmdb.json', json={'key': GOOD}, headers=AUTH)).status, 404)

    async def test_says_when_the_key_cannot_be_saved(self):
        (self.folder / remote_setup.KEY_FILE).mkdir()
        reply = await self.client.post('/setup/tmdb.json', json={'key': GOOD}, headers=AUTH)
        self.assertEqual(reply.status, 500)

    async def test_a_saved_key_goes_before_the_settings(self):
        remote_setup.save_key(self.folder, GOOD)
        app = build_app({'DATA_DIR': str(self.folder), 'TMDB_API_KEY': OTHER, 'SETUP_TOKEN': TOKEN})
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        self.assertTrue((await (await client.get('/health')).json())['artwork'])

    async def test_tmdb_that_cannot_be_reached(self):
        self.assertIsNone(await remote_setup.key_works(GOOD, 'http://127.0.0.1:1'))

    def test_a_key_that_is_not_one_is_not_read_back(self):
        (self.folder / remote_setup.KEY_FILE).write_text('{"key": "x"}')
        self.assertEqual(remote_setup.saved_key(self.folder), '')

    def test_both_kinds_of_key(self):
        self.assertEqual(credentials('abc', {})[0], {'api_key': 'abc'})
        self.assertEqual(credentials('eyJabc', {})[1]['Authorization'], 'Bearer eyJabc')


class ReaderTests(Case):
    async def test_says_who_read_the_guide_only_to_the_setup_page(self):
        self.guide.source = 'http://guide.example.lan/guide.xml'
        self.guide.path.write_text('<tv/>')
        await self.client.get('/guide.xml')
        await self.client.head('/guide.xml')
        plain = await (await self.client.get('/guide.json')).json()
        self.assertNotIn('readers', plain)
        self.assertEqual(plain['iptv'], '')
        told = await (await self.client.get('/guide.json', headers=AUTH)).json()
        self.assertEqual(list(told['readers']), ['127.0.0.1'])

    async def test_who_read_the_guide_is_kept_over_a_restart(self):
        self.guide.source = 'http://tv.example.lan/guide.xml'
        self.guide.path.write_text('<tv/>')
        self.assertEqual((await self.client.get('/guide.xml')).status, 200)
        again = await self.serve(TOKEN)
        found = await (await again.get('/guide.json', headers=AUTH)).json()
        self.assertEqual(list(found['readers']), ['127.0.0.1'])
        (self.folder / 'readers.json').write_text('[1]')
        found = await (await (await self.serve(TOKEN)).get('/guide.json', headers=AUTH)).json()
        self.assertEqual(found['readers'], {})

    def test_one_who_reads_often_is_still_saved_now_and_then(self):
        saved = self.folder / 'readers.json'
        readers = {}
        _note_reader(self.folder, readers, '192.0.2.20')
        first = saved.read_text()
        _note_reader(self.folder, readers, '192.0.2.20')  # again at once: nothing written
        self.assertEqual(saved.read_text(), first)
        os.utime(saved, (0, 0))  # saved long ago, though read a moment ago
        _note_reader(self.folder, readers, '192.0.2.20')
        self.assertNotEqual(saved.read_text(), first)

    async def test_the_iptv_guide_is_taken_as_json(self):
        reply = await self.client.post('/guide.json', json={'action': 'iptv', 'url': ''})
        self.assertEqual(reply.status, 400)
        self.assertIn('IPTV', (await reply.json())['error'])
        reply = await self.client.post('/guide.json', json={'action': 'iptv-none'})
        self.assertEqual((await reply.json())['iptv'], '')


if __name__ == '__main__':
    unittest.main()
