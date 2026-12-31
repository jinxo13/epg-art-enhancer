import tempfile
import unittest
from pathlib import Path

from epg_art_enhancer import clues
from epg_art_enhancer.artwork import REFRESH_SECONDS
from epg_art_enhancer.cache import DAY, Retention, Store, clear_files, touch
from tests.fakes import FakeTmdb, result
from tests.test_clues import programme


class StoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    async def test_an_older_snapshot_never_overwrites_a_newer(self):
        store = Store(self.folder)
        store.entries['a'] = {'title': 'old'}
        older = store._snapshot()
        store.entries['a'] = {'title': 'new'}
        store.save()
        store._write(*older)
        again = Store(self.folder)
        again.load()
        self.assertEqual(again.entries['a'], {'title': 'new'})
        await store.save_in_background()

    def test_unused_matches_go_but_choices_and_wanted_titles_stay(self):
        store = Store(self.folder)
        entry = {'source': 'search', 'tmdb': 'tv/1'}
        store.entries = {'old': dict(entry, last_used=0), 'miss': {'source': 'search', 'tmdb': None, 'last_used': 0},
                         'mine': {'source': 'user', 'tmdb': None, 'last_used': 0}, 'listed': dict(entry, last_used=0),
                         'unnoted': dict(entry), 'listed|tv/9': dict(entry),
                         'listed|tv/8': dict(entry)}
        store.entries['listed']['variants'] = {'ch': 'tv/9'}
        self.assertEqual(store.clear_entries({'listed'}, Retention(), 200 * DAY), 3)
        self.assertEqual(sorted(store.entries), ['listed', 'listed|tv/9', 'mine', 'unnoted'])

    def test_unused_files_go_and_used_ones_stay(self):
        for name in ('old.jpg', 'used.jpg', 'index.json'):
            (self.folder / name).write_bytes(b'x')
        later = (self.folder / 'old.jpg').stat().st_mtime + 100 * DAY
        touch(self.folder / 'used.jpg', lambda: later)
        touch(self.folder / 'missing.jpg')
        self.assertEqual(clear_files(self.folder, 90, later), 1)
        self.assertEqual(sorted(f.name for f in self.folder.iterdir()), ['index.json', 'used.jpg'])


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_changed_poster_is_fetched(self):
        tmdb = FakeTmdb()
        await tmdb.server.start_server()
        self.addAsyncCleanup(tmdb.server.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        now = [1_000_000.0]
        artwork = tmdb.artwork(Path(folder.name), clock=lambda: now[0])
        artwork.open()
        self.addAsyncCleanup(artwork.close)
        tmdb.results['Show'] = [result('tv', 1, 'Show')]
        found = clues.read([programme('Show')])
        await artwork.prepare(found)
        first = await artwork.image('Show', 'poster')
        tmdb.details['tv/1'] = {'id': 1, 'poster_path': '/newer.jpg'}
        now[0] += REFRESH_SECONDS + 1
        await artwork.prepare(found)
        second = await artwork.image('Show', 'poster')
        self.assertNotEqual(first, second)
        self.assertEqual(artwork.entry('Show')['poster_path'], '/newer.jpg')


if __name__ == '__main__':
    unittest.main()
