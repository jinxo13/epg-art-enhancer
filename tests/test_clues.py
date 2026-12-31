import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from epg_art_enhancer import clues
from epg_art_enhancer.artwork import PROOF_RETRY_SECONDS
from epg_art_enhancer.matching import clean_title
from epg_art_enhancer.tmdb import tmdb_link
from tests.fakes import FakeTmdb, result


def programme(title, channel='a', ns=None, subtitle='', date='', air='', desc='', genre='Drama', tmdb='',
              minutes=30):
    node = ET.Element('programme', channel=channel, start='20300101000000 +0000',
                      stop=f'20300101{minutes // 60:02d}{minutes % 60:02d}00 +0000')
    for tag, text in (('title', title), ('sub-title', subtitle), ('date', date), ('desc', desc), ('category', genre)):
        if text:
            ET.SubElement(node, tag).text = text
    for system, text in (('xmltv_ns', ns), ('original-air-date', air), ('themoviedb.org', tmdb)):
        if text:
            ET.SubElement(node, 'episode-num', system=system).text = text
    return node


class ReadTests(unittest.TestCase):
    def test_clean_title(self):
        self.assertEqual(clean_title('The Couple (2015)'), ('The Couple', '2015'))
        self.assertEqual(clean_title('Cooks AU'), ('Cooks', ''))
        self.assertEqual(clean_title('AU'), ('AU', ''))

    def test_clues_by_title_and_channel(self):
        found = clues.read([
            programme('Ghosts', 'a', ns='2.3.', subtitle='The Party!', air='2029-05-01', tmdb='series/5'),
            programme('Ghosts', 'b', date='2019', desc='A haunted mansion'),
            programme('Ghosts', 'b', ns='2025.3.'),
            programme('Other', tmdb='movie/9'), programme('Another', tmdb='movie/9'), programme(''),
            programme('Home Shopping'), programme('News Hour', genre='News'),
        ])
        ghosts = found['ghosts']
        self.assertEqual((ghosts.count, ghosts.numbered, ghosts.hint.media), (3, True, 'tv'))
        self.assertEqual(ghosts.channels['a'].episodes, [clues.Episode(3, 4, 'the party', '2029-05-01')])
        self.assertEqual((ghosts.channels['b'].episodes, ghosts.channels['b'].years), ([], {'2019'}))
        self.assertIn('mansion', ghosts.channels['b'].words)
        self.assertEqual(ghosts.tmdb_ids, {'tv/5'})
        self.assertEqual(found['other'].tmdb_ids, set())  # an id on two titles says nothing
        self.assertTrue(found['home shopping'].hint.skipped and found['news hour'].hint.skipped)


class ResolveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmdb = FakeTmdb()
        await self.tmdb.server.start_server()
        folder = tempfile.TemporaryDirectory()
        self.now = 1_000_000.0
        self.artwork = self.tmdb.artwork(Path(folder.name), clock=lambda: self.now)
        self.artwork.open()
        self.addCleanup(folder.cleanup)

    async def asyncTearDown(self):
        await self.artwork.close()
        await self.tmdb.server.close()

    async def prepare(self, *programmes):
        found = clues.read(programmes)
        await self.artwork.prepare(found)
        return found

    def shows(self, title, *items):
        self.tmdb.results[title] = list(items)

    def chosen(self, title):
        return self.artwork.entry(title)['tmdb']

    def season(self, show, number, *episodes):
        self.tmdb.details[f'tv/{show}/season/{number}'] = {'episodes': [
            {'name': name, 'air_date': date, 'episode_number': i} for i, (name, date) in enumerate(episodes, 1)]}

    async def test_an_episode_title_changes_the_match(self):
        self.shows('Ghosts', result('tv', 1, 'Ghosts', popularity=9), result('tv', 2, 'Ghosts'))
        self.season(2, 1, ('Pilot', '2021-01-01'))
        await self.prepare(programme('Ghosts', ns='0.0.', subtitle='Pilot'))
        self.assertEqual(self.chosen('Ghosts'), 'tv/2')

    async def test_an_air_date_changes_the_match(self):
        self.shows('Valley', result('tv', 1, 'Valley', popularity=9), result('tv', 2, 'Valley'))
        self.season(2, 4, ('x', '2029-05-01'))
        await self.prepare(programme('Valley', ns='3.0.', air='2029-05-01'))
        self.assertEqual(self.chosen('Valley'), 'tv/2')

    async def test_without_proof_the_match_stands(self):
        self.shows('Makeover', result('tv', 1, 'Makeover', popularity=9), result('tv', 2, 'Makeover'))
        self.tmdb.details['tv/1'] = {'seasons': [{'season_number': 1}]}
        await self.prepare(programme('Makeover', ns='0.0.'))
        self.assertEqual(self.chosen('Makeover'), 'tv/1')

    async def test_a_film_for_numbered_episodes_is_dropped(self):
        self.shows('Skippy', result('movie', 1, 'Skippy'))
        await self.prepare(programme('Skippy', ns='0.11.'))
        self.assertIsNone(self.chosen('Skippy'))

    async def test_a_missing_season_gives_way_to_a_show_that_has_it(self):
        self.shows('Book', result('tv', 1, 'Book', popularity=9), result('tv', 2, 'Book'))
        self.shows('Chef', result('tv', 3, 'Chef'))
        self.tmdb.details['tv/1'] = {'seasons': [{'season_number': 1}]}
        self.tmdb.details['tv/2'] = {'seasons': [{'season_number': 5}]}
        self.tmdb.details['tv/3'] = {'seasons': [{'season_number': 1}]}
        await self.prepare(programme('Book', ns='4.0.'), programme('Chef', ns='8.0.'))
        self.assertEqual(self.chosen('Book'), 'tv/2')
        self.assertEqual(self.chosen('Chef'), 'tv/3')  # feeds number seasons their own way

    async def test_a_year_picks_the_film(self):
        self.shows('Snake', result('movie', 1, 'Snake', popularity=9, year='2025'),
                   result('movie', 2, 'Snake', year='1997'))
        await self.prepare(programme('Snake', date='1997', minutes=90))
        self.assertEqual(self.chosen('Snake'), 'movie/2')

    async def test_a_description_picks_among_several(self):
        first = result('movie', 1, 'Messengers', popularity=9) | {'overview': 'A crash on a distant planet.'}
        farm = result('movie', 2, 'Messengers') | {'overview': 'A farm in Dakota is haunted by ominous darkness.'}
        self.shows('Messengers', first, farm)
        await self.prepare(programme('Messengers', desc='Ominous darkness invades a Dakota farm.', minutes=90))
        self.assertEqual(self.chosen('Messengers'), 'movie/2')

    async def test_a_slight_resemblance_changes_nothing(self):
        other = result('movie', 2, 'Tale') | {'overview': 'A farm.'}
        self.shows('Tale', result('movie', 1, 'Tale', popularity=9), other)
        await self.prepare(programme('Tale', desc='Life on the farm in Dakota.', minutes=90))
        self.assertEqual(self.chosen('Tale'), 'movie/1')

    async def test_a_film_listed_under_its_series(self):
        self.shows('Wallace & Gromit: A Close Shave', result('movie', 532, 'A Close Shave'))
        self.shows('Nature: Big Cats', result('tv', 1, 'Big Cats'))
        await self.prepare(programme('Wallace & Gromit: A Close Shave'), programme('Nature: Big Cats'))
        self.assertEqual(self.chosen('Wallace & Gromit: A Close Shave'), 'movie/532')
        self.assertIsNone(self.chosen('Nature: Big Cats'))

    async def test_saved_misses_outside_the_guide_are_tried_again(self):
        await self.prepare(programme('Later'))
        self.artwork.entry('Later')['matcher'] = 1
        self.shows('Later', result('tv', 3, 'Later'))
        await self.prepare()
        self.assertEqual(self.chosen('Later'), 'tv/3')

    async def test_two_shows_of_one_name_get_a_variant(self):
        self.shows('Office', result('tv', 1, 'Office', popularity=9), result('tv', 2, 'Office'))
        self.season(1, 1, ('British', ''))
        self.season(2, 1, ('American', ''))
        await self.prepare(programme('Office', 'uk', ns='0.0.', subtitle='British'),
                           programme('Office', 'uk', ns='0.1.'),
                           programme('Office', 'us', ns='0.0.', subtitle='American'))
        self.assertEqual(self.chosen('Office'), 'tv/1')
        self.assertEqual(self.artwork.variants('Office'), {'us': 'tv/2'})
        self.assertEqual(self.artwork.lookup('Office', 'tv/2')['tmdb'], 'tv/2')
        self.artwork.set_none('Office')  # the user's choice beats the variant
        self.assertIsNone(self.artwork.lookup('Office', 'tv/2')['tmdb'])
        self.assertEqual(self.artwork.variants('Office'), {})

    async def test_the_feeds_own_id_is_evidence(self):
        self.shows('Named', result('tv', 1, 'Named', popularity=9))
        self.tmdb.details['tv/7'] = {'id': 7, 'name': 'Named Again', 'poster_path': '/p.jpg'}
        await self.prepare(programme('Named', tmdb='series/7'))
        self.assertEqual(self.chosen('Named'), 'tv/7')

    async def test_tvmaze_for_a_series_tmdb_does_not_have(self):
        picture = str(self.tmdb.server.make_url('/img/medium/1.jpg'))
        self.tmdb.shows['Kitchen'] = [{'show': {'id': 5, 'name': 'Kitchen Sink', 'image': {'medium': picture}}},
                                      {'show': {'id': 6, 'name': 'Kitchen', 'premiered': '2016-01-01',
                                                'image': {'medium': picture}}}]
        await self.prepare(programme('Kitchen', ns='8.8.'))
        entry = self.artwork.entry('Kitchen')
        self.assertEqual((entry['tmdb'], entry['year']), ('tvmaze/6', '2016'))
        self.assertEqual(tmdb_link(entry), 'https://www.tvmaze.com/shows/6')
        self.assertTrue((await self.artwork.image('Kitchen', 'poster')).exists())
        self.assertIsNone(await self.artwork.image('Kitchen', 'landscape'))
        self.assertIsNone(await self.artwork.details('Kitchen'))

    async def test_checked_again_only_with_new_evidence_after_a_while(self):
        self.shows('Ghosts', result('tv', 1, 'Ghosts', popularity=9), result('tv', 2, 'Ghosts'))
        await self.prepare(programme('Ghosts', ns='0.0.'))
        self.season(2, 1, ('Pilot', ''))
        later = programme('Ghosts', ns='0.0.', subtitle='Pilot')
        await self.prepare(later)
        self.assertEqual(self.chosen('Ghosts'), 'tv/1')
        self.now += PROOF_RETRY_SECONDS + 1
        await self.prepare(later)
        self.assertEqual(self.chosen('Ghosts'), 'tv/2')

    async def test_a_failed_check_is_tried_again(self):
        self.shows('Ghosts', result('tv', 1, 'Ghosts'))
        self.tmdb.fail = True
        await self.prepare(programme('Ghosts', ns='0.0.'))
        self.assertIsNone(self.artwork.entry('Ghosts'))


if __name__ == '__main__':
    unittest.main()
