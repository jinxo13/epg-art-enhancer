import json
import tempfile
import unittest
from pathlib import Path

from epg_art_enhancer.artwork import DETAILS_MAX_AGE_SECONDS, ERROR_RETRY_SECONDS, NOT_FOUND_RETRY_SECONDS
from epg_art_enhancer.matching import Hint, choose, likeness, loose, normalise, shorter_queries, without_prefix
from epg_art_enhancer.tmdb import ArtworkError, parse_reference, summarise, tmdb_link
from tests.fakes import KEY, TOKEN, FakeTmdb, result

SHOW_DETAILS = {'id': 82728, 'name': 'Bluey', 'first_air_date': '2018-10-01', 'last_air_date': '2024-04-14',
                'overview': 'A blue heeler puppy.', 'tagline': '', 'genres': [{'id': 16, 'name': 'Animation'},
                                                                              {'id': 10762, 'name': 'Kids'}],
                'vote_average': 8.64, 'vote_count': 900, 'episode_run_time': [7], 'number_of_seasons': 3,
                'number_of_episodes': 154, 'networks': [{'name': 'ABC Kids'}], 'status': 'Returning Series'}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


MOVIE_DETAILS = {'id': 12113, 'title': 'Body of Lies', 'release_date': '2008-10-10', 'runtime': 128,
                 'overview': 'A CIA agent.', 'genres': [{'id': 1, 'name': 'Thriller'}, {'id': 2, 'name': 'Drama'}]}


class MatchingTests(unittest.TestCase):
    def test_normalise(self):
        self.assertEqual(normalise('Kath & Kim'), 'kath and kim')
        self.assertEqual(normalise("  Grey's  Anatomy! "), 'grey s anatomy')
        self.assertEqual(normalise('Amélie'), 'amelie')
        self.assertEqual(normalise(''), '')

    def test_parse_reference(self):
        self.assertEqual(parse_reference('https://www.themoviedb.org/tv/1234-some-show?language=en'), ('tv', 1234))
        self.assertEqual(parse_reference('movie/55'), ('movie', 55))
        self.assertEqual(parse_reference('TV/7'), ('tv', 7))
        self.assertIsNone(parse_reference('https://example.lan/person/3'))
        self.assertIsNone(parse_reference(''))

    def test_choose_exact_matches_only(self):
        results = [result('tv', 1, 'Kath & Kim Again'), result('person', 2, 'Kath & Kim')]
        self.assertIsNone(choose('Kath & Kim', results, Hint()))
        self.assertEqual(choose('kath and kim', [*results, result('tv', 3, 'Kath & Kim')], Hint())['id'], 3)

    def test_loose_comparison(self):
        self.assertEqual(loose("Daniel Tiger's Neighbourhood"), loose("Daniel Tiger's Neighborhood"))
        self.assertEqual(loose('Big Fat Quiz Of The Year'), loose('The Big Fat Quiz of the Year'))
        self.assertEqual(loose('Dangerman'), loose('Danger Man'))
        self.assertEqual(loose('The'), 'the')
        self.assertNotEqual(loose('Four Corners'), loose('For Corners'))

    def test_choose_falls_back_to_the_loose_comparison(self):
        exact = result('tv', 1, 'Danger Man')
        self.assertEqual(choose('Dangerman', [exact], Hint())['id'], 1)
        results = [result('tv', 2, 'The Office', popularity=99), result('tv', 3, 'Office', popularity=1)]
        self.assertEqual(choose('Office', results, Hint())['id'], 3)  # an exact match beats a loose one
        self.assertIsNone(choose('', [result('tv', 4, '')], Hint()))
        old_film = [result('movie', 5, 'The Common Cause')]
        self.assertIsNone(choose('Common Cause', old_film, Hint(minutes=30)))
        self.assertEqual(choose('Common Cause', old_film, Hint(minutes=90))['id'], 5)

    def test_without_prefix(self):
        self.assertEqual(without_prefix("Agatha Christie's Murder On The Orient Express"),
                         'Murder On The Orient Express')
        self.assertEqual(without_prefix("Agatha Christie\u2019s Murder On The Orient Express"),
                         'Murder On The Orient Express')
        self.assertIsNone(without_prefix("Dan Snow's Greatest Discoveries"))  # too short to stand alone
        self.assertIsNone(without_prefix('Bluey'))
        self.assertIsNone(without_prefix("Doctor Who: The Doctor's Wife Returns Again"))  # not a prefix
        self.assertIsNone(without_prefix(''))

    def test_choose_follows_the_hint_then_pictures_then_popularity(self):
        results = [result('tv', 1, 'Rocketman', popularity=50), result('movie', 2, 'Rocketman', popularity=5)]
        self.assertEqual(choose('Rocketman', results, Hint(minutes=120))['id'], 2)
        self.assertEqual(choose('Rocketman', results, Hint(episodic=True, minutes=120))['id'], 1)
        self.assertEqual(choose('Rocketman', results, Hint())['id'], 1)
        results.append(result('tv', 3, 'Rocketman', popularity=99, poster=None))
        self.assertEqual(choose('Rocketman', results, Hint())['id'], 1)
        self.assertEqual(choose('Rocketman', [result('movie', 4, 'Other', year='1999') | {'original_title':
                                                                                           'Rocketman'}],
                                Hint())['id'], 4)

    def test_hints(self):
        self.assertTrue(Hint('News').skipped)
        self.assertFalse(Hint('Drama').skipped)
        self.assertEqual((Hint(episodic=True).media, Hint(minutes=90).media, Hint(minutes=30).media),
                         ('tv', 'movie', None))
        self.assertEqual(Hint('Drama', minutes=30).merge(Hint('', True, 60)), Hint('Drama', True, 60))

    def test_likeness(self):
        self.assertEqual(likeness('Friends', 'Friends'), 100)
        self.assertEqual(likeness('Neighbours', 'The Neighbors'), 100)  # the loose comparison's clean-up
        self.assertEqual(likeness('Dangerman', 'Danger Man'), 100)
        self.assertGreater(likeness('Friends', 'Best Friends'), likeness('Friends', 'Thomas & Friends'))
        self.assertGreater(likeness('Friends', 'Thomas & Friends'), likeness('Friends', 'Seinfeld'))
        long_title = 'Lego Masters Grand Masters of The Galaxy'
        self.assertGreater(likeness(long_title, 'LEGO Masters'), likeness(long_title, 'Masters of the Universe'))
        self.assertEqual(likeness('', 'Friends'), 0)
        self.assertEqual(likeness('Friends', '!!'), 0)

    def test_shorter_queries(self):
        self.assertEqual(shorter_queries('Lego Masters Grand Masters of The Galaxy'),
                         ['Lego Masters Grand', 'Lego Masters'])
        self.assertEqual(shorter_queries("Agatha Christie's Murder On The Orient Express"),
                         ['Murder On The Orient Express', "Agatha Christie's Murder", "Agatha Christie's"])
        self.assertEqual(shorter_queries('Star Trek: Discovery'), ['Star Trek'])
        self.assertEqual(shorter_queries('Bluey'), [])
        self.assertEqual(shorter_queries(''), [])

    def test_summarise_a_show_and_a_movie(self):
        show = summarise('tv/82728', SHOW_DETAILS)
        self.assertEqual(show, {
            'tmdb': 'tv/82728', 'link': 'https://www.themoviedb.org/tv/82728', 'media': 'tv', 'name': 'Bluey',
            'year': '2018', 'tagline': '', 'overview': 'A blue heeler puppy.', 'genres': ['Animation', 'Kids'],
            'rating': 8.6, 'votes': 900, 'runtime': 7, 'seasons': 3, 'episodes': 154, 'networks': ['ABC Kids'],
            'status': 'Returning Series', 'first_aired': '2018-10-01', 'last_aired': '2024-04-14', 'cast': []})
        movie = summarise('movie/12113', {'title': 'Body of Lies', 'release_date': '2008-10-10', 'runtime': 128,
                                          'vote_average': 6.7, 'vote_count': 0, 'genres': [{'name': 'Thriller'}, {}],
                                          'number_of_seasons': 9, 'networks': [{'name': 'x'}]})
        self.assertEqual((movie['name'], movie['year'], movie['runtime'], movie['genres']),
                         ('Body of Lies', '2008', 128, ['Thriller']))
        self.assertEqual((movie['rating'], movie['seasons'], movie['episodes'], movie['networks']),
                         (None, None, None, []), 'no rating without votes; seasons and networks are for shows')
        self.assertIsNone(summarise('tv/1', {})['runtime'])

    def test_tmdb_link(self):
        self.assertEqual(tmdb_link({'tmdb': 'tv/5'}), 'https://www.themoviedb.org/tv/5')
        self.assertIsNone(tmdb_link({'tmdb': None}))


class ArtworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmdb = FakeTmdb()
        await self.tmdb.server.start_server()
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / 'artwork'
        self.clock = Clock()
        self.art = self.tmdb.artwork(self.path, clock=self.clock)
        self.art.open()

    async def asyncTearDown(self):
        await self.art.close()
        await self.tmdb.server.close()
        self.folder.cleanup()

    async def test_looks_up_once_and_keeps_the_images(self):
        self.tmdb.results['Bluey'] = [result('tv', 82728, 'Bluey')]
        poster = await self.art.image('Bluey', 'poster', Hint(episodic=True))
        self.assertEqual(poster.read_bytes(), b'JPEGp.jpg')
        self.assertRegex(poster.name, r'^tv-82728-poster-[0-9a-f]{8}\.jpg$')
        landscape = await self.art.image('BLUEY!', 'landscape')
        self.assertEqual(landscape.read_bytes(), b'JPEGb.jpg')
        await self.art.image('Bluey', 'poster')
        self.assertEqual(self.tmdb.searches, ['Bluey'])
        self.assertEqual(self.tmdb.downloads, ['w500/p.jpg', 'w780/b.jpg'])
        self.assertEqual(self.tmdb.auth[0], (KEY, None))
        entry = self.art.entry('bluey')
        self.assertEqual((entry['tmdb'], entry['name'], entry['year'], entry['source']),
                         ('tv/82728', 'Bluey', '2001', 'search'))
        saved = json.loads((self.path / 'index.json').read_text())
        self.assertEqual(saved['bluey']['tmdb'], 'tv/82728')
        reloaded = self.tmdb.artwork(self.path)
        self.assertEqual(reloaded.entry('Bluey')['tmdb'], 'tv/82728')

    async def test_not_found_is_remembered_then_tried_again(self):
        self.assertIsNone(await self.art.image('Nothing Like It', 'poster'))
        self.assertIsNone(await self.art.image('Nothing Like It', 'poster'))
        self.assertEqual(len(self.tmdb.searches), 1)
        self.assertIsNone(self.art.entry('Nothing Like It')['tmdb'])
        self.clock.now += NOT_FOUND_RETRY_SECONDS
        self.tmdb.results['Nothing Like It'] = [result('movie', 9, 'Nothing Like It')]
        self.assertIsNotNone(await self.art.image('Nothing Like It', 'poster'))
        self.assertEqual(len(self.tmdb.searches), 2)

    async def test_a_possessive_prefix_is_tried_without(self):
        self.tmdb.results['Murder On The Orient Express'] = [result('movie', 392044, 'Murder on the Orient Express')]
        self.assertIsNotNone(await self.art.image("Agatha Christie's Murder On The Orient Express", 'poster'))
        self.assertEqual(self.tmdb.searches, ["Agatha Christie's Murder On The Orient Express",
                                              'Murder On The Orient Express'])

    async def test_titles_an_older_matcher_missed_are_looked_up_again(self):
        self.assertIsNone(await self.art.image('Dangerman', 'poster'))
        self.art.entry('Dangerman').pop('matcher')
        self.tmdb.results['Dangerman'] = [result('tv', 5, 'Danger Man')]
        self.assertIsNotNone(await self.art.image('Dangerman', 'poster'))
        self.assertEqual(self.tmdb.searches, ['Dangerman', 'Dangerman'])

    async def test_a_match_without_that_picture(self):
        self.tmdb.results['Plain'] = [result('tv', 3, 'Plain', backdrop=None)]
        self.assertIsNone(await self.art.image('Plain', 'landscape'))
        self.assertIsNotNone(await self.art.image('Plain', 'poster'))

    async def test_errors_wait_before_asking_again(self):
        self.tmdb.fail = True
        with self.assertLogs('epg_art_enhancer.artwork', 'INFO'):
            self.assertIsNone(await self.art.image('Bluey', 'poster'))
        self.assertIsNone(self.art.entry('Bluey'))
        self.tmdb.fail = False
        self.tmdb.results['Bluey'] = [result('tv', 1, 'Bluey')]
        self.assertIsNone(await self.art.image('Bluey', 'poster'))
        self.clock.now += ERROR_RETRY_SECONDS
        self.assertIsNotNone(await self.art.image('Bluey', 'poster'))

    async def test_skipped_and_empty_titles_are_not_looked_up(self):
        self.assertIsNone(await self.art.image('10 News', 'poster', Hint('News')))
        self.assertIsNone(await self.art.image('!!', 'poster'))
        self.assertIsNone(await self.art.image('Bluey', 'banner'))
        self.assertEqual(self.tmdb.searches, [])

    async def test_corrections(self):
        self.tmdb.results['Rocketman'] = [result('tv', 1, 'Rocketman')]
        await self.art.image('Rocketman', 'poster')
        self.tmdb.details['movie/2'] = result('movie', 2, 'Rocketman', poster='/r.jpg') | {'media_type': None}
        entry = await self.art.set_match('Rocketman', 'https://www.themoviedb.org/movie/2-rocketman')
        self.assertEqual((entry['tmdb'], entry['source']), ('movie/2', 'user'))
        self.assertEqual((await self.art.image('Rocketman', 'poster')).read_bytes(), b'JPEGr.jpg')
        self.art.set_none('Rocketman')
        self.assertIsNone(await self.art.image('Rocketman', 'poster'))
        self.clock.now += NOT_FOUND_RETRY_SECONDS * 2
        self.assertIsNone(await self.art.image('Rocketman', 'poster'))  # a choice of the user's never expires
        self.art.forget('Rocketman')
        self.assertIsNone(self.art.entry('Rocketman'))
        self.assertRegex((await self.art.image('Rocketman', 'poster')).name, r'^tv-1-poster-')
        self.assertEqual(len(self.tmdb.searches), 2)
        with self.assertRaises(ArtworkError):
            await self.art.set_match('Rocketman', 'not a link')
        with self.assertRaises(ArtworkError):
            await self.art.set_match('Rocketman', 'tv/999')  # TMDB does not have it
        self.art.forget('Never Seen')

    async def test_a_correction_overrides_a_skipped_genre(self):
        self.tmdb.details['tv/5'] = result('tv', 5, 'Speedweek')
        await self.art.set_match('Speedweek', 'tv/5')
        self.assertIsNotNone(await self.art.image('Speedweek', 'poster', Hint('Sports')))

    async def test_search_ranks_the_likeliest_first(self):
        self.tmdb.results['Friends'] = [result('tv', 1, 'Thomas & Friends', popularity=50),
                                        result('tv', 2, 'Friends', popularity=40),
                                        result('movie', 3, 'Friends', popularity=60),
                                        {**result('tv', 4, 'Amis', popularity=1), 'original_name': 'Friends'}]
        found = await self.art.search('Friends')
        self.assertEqual([(r['tmdb'], r['match']) for r in found][:3], [('movie/3', 100), ('tv/2', 100), ('tv/4', 100)])
        self.assertEqual(found[-1]['tmdb'], 'tv/1')
        self.assertNotIn('_popularity', found[0])
        found = await self.art.search('Friends', Hint(episodic=True))  # the guide says a show: shows first on a tie
        self.assertEqual([r['tmdb'] for r in found][:3], ['tv/2', 'tv/4', 'movie/3'])
        self.assertEqual(self.tmdb.searches, ['Friends', 'Friends'])  # a close match: no shorter searches

    async def test_exact_matches_stay_at_the_top(self):
        self.tmdb.results['Neighbours'] = [result('tv', 1, 'Bad Neighbours', popularity=90),
                                           result('tv', 2, 'The Neighbors', popularity=80),
                                           result('movie', 3, 'Neighbours', popularity=1),
                                           result('tv', 4, 'Neighbours!', popularity=5)]
        # the guide says a show, and the shows are more popular: the exact titles still come first, strict ones
        # before the loose one, then the rest
        found = await self.art.search('Neighbours', Hint(episodic=True))
        self.assertEqual([r['tmdb'] for r in found], ['tv/4', 'movie/3', 'tv/2', 'tv/1'])
        self.assertEqual([r['match'] for r in found][:3], [100, 100, 100])

    async def test_search_tries_shorter_forms_when_nothing_is_close(self):
        title = 'Lego Masters Grand Masters of The Galaxy'
        self.tmdb.results[title] = [result('tv', 9, 'Masters of the Universe')]
        self.tmdb.results['Lego Masters'] = [result('tv', 5, 'LEGO Masters'),
                                             result('tv', 9, 'Masters of the Universe')]
        found = await self.art.search(title)
        self.assertEqual(self.tmdb.searches, [title, 'Lego Masters Grand', 'Lego Masters'])
        self.assertEqual([r['tmdb'] for r in found], ['tv/5', 'tv/9'])  # merged, each once, the likeliest first

    async def test_a_read_access_token_is_sent_as_a_bearer(self):
        art = self.tmdb.artwork(Path(self.folder.name) / 'other', key=TOKEN)
        art.open()
        await art.image('Anything', 'poster')
        await art.close()
        self.assertEqual(self.tmdb.auth[-1], (None, f'Bearer {TOKEN}'))

    async def test_unreadable_index_is_ignored(self):
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / 'index.json').write_text('{not json')
        with self.assertLogs('epg_art_enhancer.cache', 'WARNING'):
            art = self.tmdb.artwork(self.path)
        self.assertEqual(art.entries(), [])

    async def test_details_are_fetched_once_and_kept_for_a_while(self):
        self.tmdb.results['Bluey'] = [result('tv', 82728, 'Bluey')]
        self.tmdb.details['tv/82728'] = SHOW_DETAILS
        details = await self.art.details('Bluey', Hint(episodic=True))
        self.assertEqual((details['name'], details['seasons'], details['rating']), ('Bluey', 3, 8.6))
        self.assertEqual(details['fetched'], int(self.clock.now))
        calls = len(self.tmdb.auth)
        self.assertEqual(await self.art.details('BLUEY'), details)
        self.assertEqual(len(self.tmdb.auth), calls, 'kept, not asked again')
        reloaded = self.tmdb.artwork(self.path, clock=self.clock)
        reloaded.open()
        self.addAsyncCleanup(reloaded.close)
        self.assertEqual(await reloaded.details('Bluey'), details, 'kept on disk')
        self.tmdb.details['tv/82728'] = {**SHOW_DETAILS, 'number_of_seasons': 4}
        self.clock.now += DETAILS_MAX_AGE_SECONDS
        self.assertEqual((await self.art.details('Bluey'))['seasons'], 4, 'fetched again once old')

    async def test_details_fall_back_to_the_kept_copy_when_tmdb_fails(self):
        self.tmdb.results['Bluey'] = [result('tv', 82728, 'Bluey')]
        self.tmdb.details['tv/82728'] = SHOW_DETAILS
        kept = await self.art.details('Bluey')
        self.clock.now += DETAILS_MAX_AGE_SECONDS
        self.tmdb.fail = True
        self.assertEqual(await self.art.details('Bluey'), kept)
        (self.path / 'tv-82728-details.json').unlink()
        self.assertIsNone(await self.art.details('Bluey'), 'nothing kept and no answer')

    async def test_details_follow_a_correction(self):
        self.tmdb.results['Bluey'] = [result('tv', 82728, 'Bluey')]
        self.tmdb.details['tv/82728'] = SHOW_DETAILS
        self.tmdb.details['tv/1'] = {'id': 1, 'name': 'Other Bluey'}
        await self.art.details('Bluey')
        await self.art.set_match('Bluey', 'tv/1')
        self.assertEqual((await self.art.details('Bluey'))['name'], 'Other Bluey')

    async def test_no_details_without_a_match(self):
        self.assertIsNone(await self.art.details('Nothing Like It'))
        self.assertIsNone(await self.art.details('  '))
        self.assertIsNone(await self.art.details('10 News', Hint(genre='News')))
        self.assertEqual(self.tmdb.searches, ['Nothing Like It'])

    async def test_unreadable_details_are_fetched_again(self):
        self.tmdb.results['Bluey'] = [result('tv', 82728, 'Bluey')]
        self.tmdb.details['tv/82728'] = SHOW_DETAILS
        await self.art.details('Bluey')
        (self.path / 'tv-82728-details.json').write_text('not json')
        self.assertEqual((await self.art.details('Bluey'))['name'], 'Bluey')

    async def test_not_open(self):
        art = self.tmdb.artwork(Path(self.folder.name) / 'closed')
        with self.assertLogs('epg_art_enhancer.artwork', 'INFO'):
            self.assertIsNone(await art.image('Bluey', 'poster'))


if __name__ == '__main__':
    unittest.main()
