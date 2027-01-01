import json
import tempfile
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
from pathlib import Path

from epg_art_enhancer.guide import Guide
from epg_art_enhancer.shows import RETRY_SECONDS, Shows
from epg_art_enhancer.tmdb import ArtworkError
from tests.fakes import FakeTmdb, result

NAMES = ['Back In Action', 'The Big Sale', "Sam's Gamble", 'Lost And Found', 'Episode 5', 'Not On TMDB']


def guide(channel, titles, extra=''):
    listed = ''.join(f'<programme channel="1" start="{i}"><title lang="en">{t}</title><desc>d</desc>{extra}</programme>'
                     for i, t in enumerate(titles))
    return ET.fromstring(f'<tv><channel id="1"><display-name>{channel}</display-name></channel>{listed}</tv>')


def told(tree):
    return [(p.findtext('title'), p.findtext('sub-title')) for p in tree.findall('programme')]


class ShowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmdb = FakeTmdb()
        await self.tmdb.server.start_server()
        self.addAsyncCleanup(self.tmdb.server.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.now = Path(folder.name), 10 * RETRY_SECONDS
        self.artwork = self.tmdb.artwork(self.folder / 'artwork')
        self.artwork.open()
        self.addAsyncCleanup(self.artwork.close)
        self.tmdb.results['pawn-stop'] = [result('tv', 1, 'Pawn Stop', 9), result('tv', 2, 'Pawn Stop', 1),
                                          result('tv', 3, 'Pawn Stop Extra', 99)]
        self.tmdb.details.update({
            'tv/1': {'seasons': [{'season_number': 1}]}, 'tv/1/season/1': {'episodes': [{'name': 'Another'}]},
            'tv/2': {'seasons': [{'season_number': 1}, {'season_number': 2}]},
            'tv/2/season/2': {'episodes': [{'name': n} for n in NAMES[:4]]}})

    def shows(self):
        return Shows(self.folder, self.artwork, lambda: self.now)

    async def test_episodes_get_their_show(self):
        tree = guide('pawn-stop IPTV', [*NAMES, 'Pawn Stop', 'Pawn Stop: Best Of'])
        self.assertEqual(await self.shows().name_episodes(tree), {'pawn stop': 'tv/2'})
        self.assertEqual(told(tree), [('Pawn Stop', n) for n in NAMES] + [('Pawn Stop', None), ('Pawn Stop: Best Of', None)])
        self.assertEqual([c.tag for c in tree.find('programme')], ['title', 'sub-title', 'desc'])
        self.tmdb.fail = True  # remembered, whatever is on and whether or not TMDB answers
        tree = guide('pawn-stop IPTV', ['a', 'b', 'c', 'd', 'e'])
        await self.shows().name_episodes(tree)
        self.assertEqual(told(tree)[0], ('Pawn Stop', 'a'))

    async def test_guests_prove_a_show(self):
        names = ['Ann Example', 'Bo Sample', 'Cy Instance']
        self.tmdb.results['Chat'] = [result('tv', 4, 'Chat')]
        self.tmdb.details.update({'tv/4': {'seasons': [{'season_number': 1}]}, 'tv/4/season/1': {'episodes': [
            {'name': 'x', 'guest_stars': [{'name': n}, {'name': 'Series'}]} for n in names]}})
        tree = guide('Chat', [f'Series 1 Ep {i} with {n}' for i, n in enumerate([*names, 'Di Other', 'Ed Other'])])
        self.assertEqual(await self.shows().name_episodes(tree), {'chat': 'tv/4'})

    async def test_numbers_alone_need_the_show_itself(self):
        numbers = [*(f'Episode {i}' for i in range(6)), 'Show 2', 'Special', 'Xmas']
        tree = guide('pawn-stop', [*numbers, 'Pawn Stop'])
        self.assertEqual(await self.shows().name_episodes(tree), {'pawn stop': 'tv/1'}, 'the most popular')
        self.assertEqual(told(tree)[0], ('Pawn Stop', 'Episode 0'))

    async def test_other_channels_are_left_alone(self):
        for tree in (guide('pawn-stop', ['One', 'Two', 'Three', 'Four', 'Back In Action']),  # one chance match
                     guide('pawn-stop', NAMES, '<episode-num system="xmltv_ns">0.1.</episode-num>'),
                     guide('pawn-stop', NAMES[:4]), guide('Pawn Channel', NAMES), guide('', NAMES),
                     guide('pawn-stop', ['One', 'Two', 'Three', 'Four', 'Episode 5', 'Pawn Stop']),
                     guide('pawn-stop', [f'Episode {i}' for i in range(9)])):
            (self.folder / 'show-channels.json').unlink(missing_ok=True)
            before = told(tree)
            self.assertEqual(await self.shows().name_episodes(tree), {})
            self.assertEqual(told(tree), before)

    async def test_a_channel_is_looked_at_again(self):
        self.tmdb.results, kept = {}, self.tmdb.results
        shows = self.shows()
        self.assertEqual(await shows.name_episodes(guide('pawn-stop', NAMES)), {})
        self.tmdb.results = kept
        self.assertEqual(await shows.name_episodes(guide('pawn-stop', NAMES)), {}, 'not at once')
        self.now += RETRY_SECONDS
        self.assertEqual(await shows.name_episodes(guide('pawn-stop', NAMES)), {'pawn stop': 'tv/2'})

    async def test_trouble_changes_nothing(self):
        path = self.folder / 'show-channels.json'
        for damaged in ('[]', '{'):
            path.write_text(damaged)
            with self.assertLogs('epg_art_enhancer.shows', 'WARNING'):
                shows = self.shows()
        with unittest.mock.patch.object(self.artwork, '_get', side_effect=ArtworkError('no answer')):
            self.assertEqual(await shows.name_episodes(guide('pawn-stop', NAMES)), {})
        self.assertEqual(json.loads(path.read_text()), {}, 'asked again at the next build')

    async def test_the_guide_matches_the_proven_show(self):
        self.tmdb.results['Pawn Stop'] = self.tmdb.results['pawn-stop']
        self.tmdb.results['Back In Action'] = [result('movie', 9, 'Back In Action')]
        data = ET.tostring(guide('pawn-stop', NAMES))
        built = Guide(self.folder, 'main', 'http://guide.example.lan', self.artwork, retrieve=lambda _: data)
        await built.build()
        self.assertEqual(self.artwork.entry('Pawn Stop')['tmdb'], 'tv/2', 'not the more popular of the name')
        self.assertIsNone(self.artwork.entry('Back In Action'))
        self.assertIn('title=Pawn+Stop', ET.parse(built.path).find('programme/icon').get('src'))
        with unittest.mock.patch.object(built.shows, 'name_episodes', side_effect=RuntimeError), self.assertLogs(level='WARNING'):
            await built.build()
        self.assertEqual(told(ET.parse(built.path).getroot())[0], ('Back In Action', None))
