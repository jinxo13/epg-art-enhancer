"""Faults found in review: each stays fixed"""
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from epg_art_enhancer import clues, feeds
from epg_art_enhancer.guide import Guide
from tests.fakes import FakeTmdb, result
from tests.test_clues import programme


def stamp(hours):
    return time.strftime('%Y%m%d%H%M%S +0000', time.gmtime(time.time() + hours * 3600))


def guide_feed(hours_to_come):
    return (f'<tv><channel id="a"/><programme channel="a" start="{stamp(-1)}" stop="{stamp(hours_to_come)}">'
            '<title>Show</title></programme></tv>').encode()


class FeedRegressions(unittest.TestCase):
    def test_other_episode_numbers_are_kept_beside_the_new_ones(self):
        tree = ET.fromstring('<tv><programme><title>Demo S3 Ep. 4</title>'
                             '<episode-num system="dd_progid">EP123</episode-num></programme></tv>')
        feeds.number_episodes(tree)
        numbers = {e.get('system'): e.text for e in tree.iter('episode-num')}
        self.assertEqual(numbers, {'dd_progid': 'EP123', 'xmltv_ns': '2.3.', 'onscreen': 'S3E4'})

    def test_iptv_takes_only_current_listings_of_declared_channels(self):
        def listing(channel, start, stop, title):
            return (f'<programme channel="{channel}" start="{stamp(start)}" stop="{stamp(stop)}">'
                    f'<title>{title}</title></programme>')

        tree = ET.fromstring('<tv><channel id="iptv-2"/></tv>')
        iptv = ET.fromstring('<tv><channel id="1"/><channel id="2"/>' + listing(1, -50, -49, 'Old')
                             + listing(1, 0, 1, 'Now') + listing(1, 400, 401, 'Far') + listing(2, 0, 1, 'Taken')
                             + listing(3, 0, 1, 'Undeclared') + '</tv>')
        feeds.add_iptv(tree, iptv, time.time())
        self.assertEqual([p.findtext('title') for p in tree.findall('programme')], ['Now'])
        self.assertEqual([c.get('id') for c in tree.findall('channel')], ['iptv-2', 'iptv-1'])

    def test_iptv_ids_that_are_not_numbers_outlast_a_renumbering(self):
        def added(*channels):
            tree = ET.fromstring('<tv/>')
            feeds.add_iptv(tree, ET.fromstring('<tv>' + ''.join(
                f'<channel id="{key}"><display-name>{name}</display-name></channel>' for key, name in channels) + ''.join(
                f'<programme channel="{key}" start="{stamp(0)}" stop="{stamp(1)}"/>' for key, _ in channels) + '</tv>'),
                time.time())
            self.assertEqual([p.get('channel') for p in tree.findall('programme')],
                             [c.get('id') for c in tree.findall('channel')])
            return [(c.get('id'), c.findtext('display-name'), c.findtext('lcn')) for c in tree.findall('channel')]

        self.assertEqual(added(('demo-one', 'One'), ('7', 'Seven'), ('²', 'Odd'), ('', 'None')),
                         [('iptv-demo-one', 'One IPTV', None), ('iptv-7', 'Seven IPTV', '1007'),
                          ('iptv-²', 'Odd IPTV', None)])

    def test_channels_that_swap_shows_change_the_signature(self):
        def signature(first, second):
            return clues.read([programme('Show', first, ns='0.0.', subtitle='British'),
                               programme('Show', second, ns='0.0.', subtitle='American')])['show'].signature

        self.assertNotEqual(signature('a', 'b'), signature('b', 'a'))


class HealthRegressions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def guide(self, retrieve, artwork=None):
        return Guide(self.folder, 'main', 'http://guide.example.lan', artwork, retrieve=retrieve)

    async def test_a_dead_feed_degrades_and_then_fails_the_health_check(self):
        feed = guide_feed(48)
        await self.guide(lambda _: feed).build()

        def dead(_):
            raise OSError('unreachable')

        guide = self.guide(dead)
        await guide.build()
        self.assertEqual((guide.health()['healthy'], guide.health()['degraded']), (True, True))
        (self.folder / 'source.xml').write_bytes(guide_feed(1))  # days later: the copy has all but run out
        await guide.build()
        self.assertFalse(guide.health()['healthy'])
        self.assertFalse(self.guide(dead).health()['healthy'])  # and still so after a restart

    async def test_an_artwork_fault_does_not_stop_the_guide(self):
        class Broken:
            async def prepare(self, clues):
                raise RuntimeError('boom')

            def counts(self):
                return {}

            def variants(self, title):
                return {}

            def lookup(self, title, key):
                return None

            def entry(self, title):
                return None

        feed = guide_feed(48)
        guide = self.guide(lambda _: feed, Broken())
        with self.assertLogs('epg_art_enhancer.guide', 'WARNING'):
            await guide.build()
        self.assertTrue(guide.path.exists())
        self.assertTrue(guide.health()['degraded'])


class CorrectionRegressions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmdb = FakeTmdb()
        await self.tmdb.server.start_server()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.artwork = self.tmdb.artwork(self.folder)
        self.artwork.open()
        self.tmdb.results['Race'] = [result('tv', 1, 'Race')]

    async def asyncTearDown(self):
        await self.artwork.close()
        await self.tmdb.server.close()

    def correct_during(self, name):
        real = getattr(self.artwork, name)

        async def corrected(*args, **kwargs):
            answer = await real(*args, **kwargs)
            self.artwork.set_none('Race')
            return answer

        setattr(self.artwork, name, corrected)

    async def test_a_correction_made_during_the_first_lookup_stands(self):
        self.correct_during('_search')
        await self.artwork.prepare(clues.read([programme('Race')]))
        self.assertEqual(self.artwork.entry('Race')['source'], 'user')

    async def test_a_correction_made_while_clues_are_checked_stands(self):
        self.correct_during('_candidates')
        await self.artwork.prepare(clues.read([programme('Race')]))
        self.assertEqual(self.artwork.entry('Race')['source'], 'user')

    async def test_a_correction_is_written_at_once_even_during_a_build(self):
        self.artwork._batch = True
        self.artwork.set_none('Race')
        self.assertEqual(self.tmdb.artwork(self.folder).entry('Race')['source'], 'user')


if __name__ == '__main__':
    unittest.main()
