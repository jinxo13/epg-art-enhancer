"""What the review before version 1.0.0 found"""
import asyncio
import gzip
import http.client
import tempfile
import unittest
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from epg_art_enhancer import clues, feeds, pictures
from epg_art_enhancer.cache import Store
from epg_art_enhancer.guide import Guide
from epg_art_enhancer.matching import Hint, choose, normalise
from epg_art_enhancer.tmdb import GIVE_UP, ArtworkError
from epg_art_enhancer.tvmaze import TvMaze, TvMazeError
from tests.fakes import FakeTmdb, result
from tests.test_clues import programme
from tests.test_guide import FEED, IPTV, PUBLIC

SMALL = b'<tv><channel id="b"/><programme channel="b"><title>New</title></programme></tv>'


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)


class FeedTests(Folder):
    def serve(self, answer):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def do_GET(self):
                answer(self)
                self.close_connection = True

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}/'

    def test_an_answer_cut_short_is_an_error_that_the_last_copy_stands_in_for(self):
        def cut(handler):
            handler.send_response(200)
            handler.send_header('Transfer-Encoding', 'chunked')
            handler.end_headers()
            handler.wfile.write(b'ff\r\n<tv>')

        with self.assertRaises(OSError):
            feeds.fetch(self.serve(cut))
        with self.assertRaisesRegex(ValueError, '^The address is not valid$'):
            feeds.fetch('http://bob:secret@guide.example.lan:1x/')

    def test_compressed_guides(self):
        sent = [gzip.compress(FEED)]

        def send(handler):
            handler.send_response(200)
            handler.send_header('Content-Length', str(len(sent[0])))
            handler.end_headers()
            handler.wfile.write(sent[0])

        url = self.serve(send)
        self.assertEqual(feeds.fetch(url), FEED)
        with self.assertRaisesRegex(ValueError, 'too large'):
            feeds.fetch(url, limit=len(FEED) - 1)
        sent[0] = sent[0][:-20]
        with self.assertRaisesRegex(ValueError, 'damaged'):
            feeds.fetch(url)

    def test_a_copy_of_another_address_does_not_stand_in(self):
        copy = self.folder / 'source.xml'
        feeds.read('http://old', copy, lambda _: FEED)
        self.assertEqual(feeds.read('http://new', copy, lambda _: SMALL).findtext('programme/title'), 'New')
        with self.assertRaises(ValueError):
            feeds.read('http://third', copy, lambda _: b'<html/>')
        copy.with_name('source.xml.from').unlink()  # one saved before the address was noted
        self.assertEqual(feeds.read('http://new', copy, lambda _: b'<html/>').findtext('programme/title'), 'New')


class PictureTests(Folder):
    def test_an_odd_address_or_answer_does_not_stop_the_guide(self):
        with patch.object(pictures.urllib.request, 'urlopen', side_effect=http.client.BadStatusLine('x')) as asked:
            self.assertIsNone(pictures.picture_works('http://pics.example.lan/my show%20é.jpg?a=1&b=2'))
        self.assertEqual(asked.call_args[0][0].full_url, 'http://pics.example.lan/my%20show%20%C3%A9.jpg?a=1&b=2')

    def test_a_silent_server_is_left_alone(self):
        asked = []

        def check(url):
            asked.append(url)
            return None if 'silent' in url else True

        silent = {f'http://silent.example.lan/{n}' for n in range(50)}
        found = pictures.Checker(self.folder / 'p.json', check, workers=1).results(silent | {'http://ok.example.lan/1', 'odd'})
        self.assertEqual((len(asked), found['http://ok.example.lan/1']), (pictures.GIVE_UP + 2, True))
        self.assertEqual({found[url] for url in silent}, {None})


class TitleTests(unittest.TestCase):
    def test_titles_in_any_script(self):
        self.assertEqual(normalise('«Новости» — 24!'), 'новости 24')
        self.assertEqual(normalise('ΟΔΟΣ'), normalise('οδος'))
        self.assertTrue(normalise('進撃の巨人'))
        self.assertNotEqual(normalise('हिन्दी'), normalise('हन्द'))
        self.assertIsNone(choose('Новости 24', [result('tv', 1, '24')], Hint()))
        self.assertEqual(normalise('Bjørn’s Café'), 'bjrns cafe')  # as before: saved matches have these keys

    def test_times_without_a_zone_give_a_length(self):
        film = programme('Film', minutes=120)
        for name in ('start', 'stop'):
            film.set(name, film.get(name).removesuffix(' +0000'))
        self.assertEqual(clues.read([film])['film'].hint.media, 'movie')

    def test_onscreen_numbers_count_when_there_are_no_others(self):
        show = programme('Show', minutes=90)
        ET.SubElement(show, 'episode-num', system='onscreen').text = 'S2 E5'
        self.assertEqual(clues.episode_number(show), (2, 5))
        self.assertEqual(clues.read([show])['show'].hint.media, 'tv')
        ET.SubElement(show, 'episode-num', system='xmltv_ns').text = ' 3 . 6/10 . 0/1'
        self.assertEqual(clues.episode_number(show), (4, 7))


class IndexTests(Folder):
    def test_a_damaged_index_is_kept_aside(self):
        for damaged in ('{"mine": {"source": "us', '[]'):
            (self.folder / 'index.json').write_text(damaged)
            store = Store(self.folder)
            with self.assertLogs('epg_art_enhancer.cache', 'WARNING'):
                store.load()
            store.save()
            self.assertEqual((self.folder / 'index.json.damaged').read_text(), damaged)
            self.assertEqual((self.folder / 'index.json').read_text(), '{}')


class SilentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    async def test_the_guide_does_not_wait_for_a_silent_tmdb(self):
        tmdb = FakeTmdb()
        await tmdb.server.start_server()
        artwork = tmdb.artwork(self.folder / 'artwork')
        await tmdb.server.close()  # nothing answers any more
        artwork.open()
        self.addAsyncCleanup(artwork.close)
        rows = ''.join(f'<programme channel="a" start="1"><title>Show number {n}</title></programme>' for n in range(60))
        feed = {'main': f'<tv><channel id="a"/>{rows}</tv>'.encode()}
        guide = Guide(self.folder, 'main', PUBLIC, artwork, retrieve=feed.__getitem__)
        with patch.object(artwork._http, 'get', side_effect=artwork._http.get) as asked:
            await guide.build()
        self.assertLess(asked.call_count, GIVE_UP + 5)
        self.assertTrue(guide.status['artwork_problem'] and guide.path.exists())
        with self.assertRaises(ArtworkError):  # a person's own search still asks
            await artwork.search('Show')

    async def test_a_silent_tvmaze_is_left_alone(self):
        class Session:
            asked = 0

            def get(self, *_args, **_options):
                self.asked += 1
                raise TimeoutError

        session, maze = Session(), TvMaze(pause=0, retry=(0,))
        for _ in range(3):
            with self.assertRaises(TvMazeError):
                await maze.find(session, 'Show', normalise)
        self.assertEqual(session.asked, 2)

    async def test_an_iptv_guide_cut_short_leaves_the_main_one(self):
        def retrieve(url):
            if url == 'iptv':
                raise OSError('The answer was cut short')
            return FEED

        guide = Guide(self.folder, 'main', PUBLIC, None, iptv='iptv', retrieve=retrieve, check=lambda _: True)
        await guide.build()
        self.assertTrue(guide.status['iptv_problem'] and guide.path.exists())

    async def test_changing_the_guide_notes_its_address(self):
        feed = {'http://one.example.lan': FEED, 'http://two.example.lan': SMALL, 'http://tv.example.lan': IPTV}
        guide = Guide(self.folder, 'http://one.example.lan', PUBLIC, None, retrieve=feed.__getitem__, check=lambda _: True)
        await guide.build()
        await guide.change_source('http://two.example.lan')
        await guide.change_iptv('http://tv.example.lan')
        del feed['http://two.example.lan'], feed['http://tv.example.lan']

        def gone(url):
            raise OSError(url)

        guide.retrieve = gone
        await asyncio.wait_for(guide.build(), 10)  # from both copies
        titles = {p.findtext('title') for p in ET.parse(guide.path).iter('programme')}
        self.assertEqual(titles, {'New', 'Extra'})


if __name__ == '__main__':
    unittest.main()
