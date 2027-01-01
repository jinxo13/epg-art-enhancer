"""Comparing titles: no network and no files"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz

SKIP_GENRES = frozenset({'news', 'sports', 'sport'})  # generic titles ("10 News", "NBL"): a match would be a guess
MOVIE_MINUTES = 75  # a programme this long without season or episode numbers is probably a movie
# British spellings TMDB usually has in American form; both sides of a comparison are spelt the American way
SPELLINGS = {'neighbour': 'neighbor', 'neighbours': 'neighbors', 'neighbourhood': 'neighborhood',
             'colour': 'color', 'colours': 'colors', 'favourite': 'favorite', 'favourites': 'favorites',
             'honour': 'honor', 'harbour': 'harbor', 'behaviour': 'behavior', 'humour': 'humor',
             'flavour': 'flavor', 'flavours': 'flavors', 'labour': 'labor', 'armour': 'armor', 'rumour': 'rumor',
             'rumours': 'rumors', 'parlour': 'parlor', 'centre': 'center', 'theatre': 'theater', 'metre': 'meter',
             'mum': 'mom', 'jewellery': 'jewelry', 'grey': 'gray', 'pyjamas': 'pajamas', 'defence': 'defense',
             'offence': 'offense', 'programme': 'program', 'travelling': 'traveling', 'traveller': 'traveler',
             'travellers': 'travelers'}
SHORTER_WORDS = (3, 2)  # the shorter forms: the title's first words
SHOPPING = re.compile(r'\b(home shopping|infomercials?|tv shop|global shop)\b')
# "Name (2015)", "Name AU": a feed's way of telling versions apart, not part of the show's name
SUFFIX = re.compile(r'\((?P<year>(?:19|20)\d\d)\)$| (?:AU|UK|US|NZ)$')
ACCENTS_END = '\u036f'  # Latin letters and the accents on them come before this
PREFIX_REST_WORDS = 3  # what is left after a possessive prefix must be this long to be looked up on its own


def _compared(character: str) -> str:
    """A character of a decomposed title as compared: letters and digits of any script, but no Latin accents"""
    if character.isascii():
        return character if character.isalnum() else ' '
    return character if character > ACCENTS_END and unicodedata.category(character)[0] in 'LMN' else ''


def normalise(title: str) -> str:
    """A title as compared: lower case, no accents or punctuation, '&' as 'and', single spaces"""
    text = unicodedata.normalize('NFKD', title or '').replace('&', ' and ')
    return ' '.join(unicodedata.normalize('NFC', ''.join(map(_compared, text))).casefold().split())


@dataclass(frozen=True)
class Hint:
    """What the guide or the recording says about a title"""
    genre: str = ''
    episodic: bool = False  # it has a season or an episode number
    minutes: int = 0

    @property
    def skipped(self) -> bool:
        return self.genre.casefold() in SKIP_GENRES

    @property
    def media(self) -> str | None:
        """'tv' or 'movie' when the details point one way, else None"""
        if self.episodic:
            return 'tv'
        if self.minutes >= MOVIE_MINUTES:
            return 'movie'
        return None

    def merge(self, other: Hint) -> Hint:
        return Hint(self.genre or other.genre, self.episodic or other.episodic, max(self.minutes, other.minutes))


def loose_words(title: str) -> list[str]:
    """A title's words as loosely compared: normalised, American spelling, no leading 'the'"""
    words = [SPELLINGS.get(word, word) for word in normalise(title).split()]
    if words[:1] == ['the'] and len(words) > 1:
        words = words[1:]
    return words


def loose(title: str) -> str:
    """A title as compared when nothing matches exactly: no leading 'the', American spelling, no spaces"""
    return ''.join(loose_words(title))


def likeness(query: str, name: str) -> int:
    """How well a TMDB name fits the words searched for, 0-100: the mean of a plain and a word-set comparison
    (a short name inside a long guide title still scores well, a longer name with the same words less), or the
    plain comparison without spaces ('Dangerman', 'Danger Man') if higher"""
    wanted, other = loose_words(query), loose_words(name)
    if not wanted or not other:
        return 0
    spaced, joined = ' '.join(wanted), ' '.join(other)
    mixed = (fuzz.ratio(spaced, joined) + fuzz.token_set_ratio(spaced, joined)) / 2
    return round(max(mixed, fuzz.ratio(''.join(wanted), ''.join(other))))


def _exactness(query: str, item: dict) -> int:
    """2 when a TMDB result's title is the query letter for letter (case, accents and punctuation aside), 1 when
    equal in the loose comparison, else 0: exact matches always come first in a search"""
    titles = _titles(item) - {''}
    if normalise(query) in titles:
        return 2
    return 1 if loose(query) in {loose(title) for title in titles} else 0


def shorter_queries(title: str) -> list[str]:
    """Shorter forms of a title to search for as well: without a possessive prefix, before a colon or dash, and
    its first few words"""
    text = (title or '').strip()
    forms = [without_prefix(text) or '', re.split(r':| - ', text, maxsplit=1)[0]]
    words = text.split()
    forms += [' '.join(words[:count]) for count in SHORTER_WORDS if len(words) > count]
    seen = {normalise(text)}
    shorter = []
    for form in forms:
        key = normalise(form)
        if key and key not in seen:
            seen.add(key)
            shorter.append(form.strip())
    return shorter


def without_prefix(title: str) -> str | None:
    """'Murder On The Orient Express' from "Agatha Christie's Murder On The Orient Express", if long enough"""
    text = (title or '').strip().replace('\u2019', "'")
    mark = text.find("'s ")
    if mark <= 0 or ':' in text[:mark] or "'" in text[:mark]:
        return None
    rest = text[mark + 3:].strip()
    return rest if len(normalise(rest).split()) >= PREFIX_REST_WORDS else None


def clean_title(title: str) -> tuple[str, str]:
    """The title to search for, and the year its suffix gave ('' if none)"""
    found = SUFFIX.search(title or '')
    if not found or not found.start():
        return (title or '').strip(), ''
    return title[:found.start()].strip(), found.group('year') or ''


def _year(item: dict) -> str:
    return (item.get('first_air_date') or item.get('release_date') or '')[:4]


def _titles(item: dict) -> set[str]:
    return {normalise(item.get(field) or '') for field in ('name', 'title', 'original_name', 'original_title')}


def choose(title: str, results: list[dict], hint: Hint) -> dict | None:
    """The search result that is this title: exact matches only, the hinted kind first, then the most popular"""
    shows = [r for r in results if r.get('media_type') in ('tv', 'movie')]
    wanted = normalise(title)
    if not wanted:
        return None
    matches = [r for r in shows if wanted in _titles(r)]
    if not matches:  # a loose match on a movie needs a programme that looks like one ('Common Cause', 1919)
        wanted = loose(title)
        matches = [r for r in shows if wanted in {loose(t) for t in _titles(r)}
                   and (r.get('media_type') == 'tv' or hint.media == 'movie')]
    if not matches and hint.media != 'tv' and ':' in title:
        # A film series TMDB leaves off the name ('Wallace & Gromit: A Close Shave' is 'A Close Shave'). The
        # results are of a search for the whole title, so TMDB itself ties the film to the series.
        subtitle = title.split(':', 1)[1]
        if len(normalise(subtitle).split()) >= 2:
            matches = [r for r in shows if r.get('media_type') == 'movie' and normalise(subtitle) in _titles(r)]
    if not matches:
        return None
    kind = hint.media
    return max(matches, key=lambda r: (r.get('media_type') == kind, bool(r.get('poster_path')),
                                       r.get('popularity') or 0))
