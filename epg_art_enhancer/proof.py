"""What the guide's clues prove about a title: which of TMDB's shows of the name it is"""
from __future__ import annotations

import re

from epg_art_enhancer.clues import Channel, Episode, TitleClues, content_words
from epg_art_enhancer.matching import _titles, _year, clean_title, loose, normalise
from epg_art_enhancer.tmdb import ArtworkError, Tmdb

PROOF_CANDIDATES = 6
DESCRIPTION_WORDS = 3  # a description must share this many words with an overview to pick it,
EPISODES_PROVING = 3  # a channel is a show's when this many of its titles are of that show's episodes,
EPISODES_SHARE = 0.1  # and at least this part of them
UNNAMED = re.compile(r'(episode|show|part)? ?\d*')  # a title that could be any show's
DESCRIPTION_LEAD = 2  # and this many more than with any other show or movie of the name


def _is_episode(listed: dict, episode: Episode) -> bool:
    """Whether an episode as TMDB lists it is the guide's: by its title, or by its first air date and number"""
    if episode.subtitle and normalise(listed.get('name') or '') == episode.subtitle:
        return True
    return bool(episode.air_date) and listed.get('air_date') == episode.air_date \
        and listed.get('episode_number') == episode.number


class Proof(Tmdb):
    """Weighs the candidates. Whoever uses this sets _seasons as well"""

    async def _candidates(self, clues: TitleClues, current: str | None) -> dict[str, dict]:
        """TMDB's shows and movies of this name, the most popular first, and the one the feed names"""
        title = clean_title(clues.title)[0]
        results = await self._search(title)
        if clues.numbered:
            found = await self._get('/search/tv', {'query': title})
            results = results + [{**item, 'media_type': 'tv'} for item in found.get('results') or []]
        same: dict[str, dict] = {}
        for item in results:
            if item.get('media_type') in ('tv', 'movie') and (
                    normalise(title) in _titles(item) or loose(title) in {loose(t) for t in _titles(item)}):
                same.setdefault(f"{item['media_type']}/{item['id']}", item)
        ranked = sorted(same, key=lambda ref: -(same[ref].get('popularity') or 0))[:PROOF_CANDIDATES]
        candidates = {ref: same[ref] for ref in ranked}
        if current in same:  # however unpopular, the present match is weighed with the rest
            candidates[current] = same[current]
        for ref in clues.tmdb_ids:
            item = same.get(ref) or await self._known(f'/{ref}')
            if item:
                candidates[ref] = {**item, 'media_type': ref.split('/')[0]}
        return candidates

    def _described(self, candidates: dict[str, dict], said: Channel, current: str | None) -> str | None:
        """Among several of the name, the one whose overview clearly fits a channel's descriptions best"""
        fitting = {ref: item for ref, item in candidates.items() if not (said.numbered and ref.startswith('movie/'))}
        if len(candidates) < 2 or not fitting:
            return None
        shared = {ref: len(said.words & content_words(item.get('overview') or '')) for ref, item in fitting.items()}
        best = max(shared, key=shared.get)
        rest = max((n for ref, n in shared.items() if ref != best), default=0)
        if best == current or shared[best] < DESCRIPTION_WORDS or shared[best] - rest < DESCRIPTION_LEAD:
            return None
        return best

    async def _proof(self, ref: str, item: dict, said: Channel, clues: TitleClues) -> int:
        """How much a channel's programmes prove that they are this show or movie (0: not at all)"""
        score = 1 if ref in clues.tmdb_ids else 0
        if ref.startswith('movie/'):
            year = _year(item)
            close = year and any(abs(int(year) - int(y)) <= 1 for y in said.years)
            return score + 2 if close and not said.numbered else score
        for episode in said.episodes[:3]:
            if episode.subtitle or episode.air_date:
                season = await self._known(f'/{ref}/season/{episode.season}')
                if any(_is_episode(listed, episode) for listed in (season or {}).get('episodes') or []):
                    score += 2
        return score

    async def show_with_episodes(self, name: str, titles: list[str], itself: bool = False) -> dict | None:
        """The show of exactly this name that these are episodes of ({'tmdb', 'name'}): enough of them are its episodes'
        names, or name a guest in one. Failing that, the most popular of the name if the channel also lists the show
        itself, and most of these say no more than "Episode 5"."""
        given = set(map(normalise, titles))
        wanted = {title for title in given if not UNNAMED.fullmatch(title)}
        only_numbers = itself and len(wanted) * 2 < len(given)
        needed = max(EPISODES_PROVING, len(wanted) * EPISODES_SHARE)
        if len(wanted) < needed and not only_numbers:
            return None
        found = (await self._get('/search/tv', {'query': name})).get('results') or []
        same = [item for item in found if normalise(name) in _titles(item) or loose(name) in map(loose, _titles(item))]
        ranked = sorted(same, key=lambda i: -(i.get('popularity') or 0))[:PROOF_CANDIDATES]
        for item in ranked:
            if await self._has_episodes(f"tv/{item['id']}", wanted, needed):
                return {'tmdb': f"tv/{item['id']}", 'name': item.get('name') or name}
        if ranked and only_numbers:
            return {'tmdb': f"tv/{ranked[0]['id']}", 'name': ranked[0].get('name') or name}
        return None

    async def _has_episodes(self, ref: str, wanted: set[str], needed: float) -> bool:
        """Whether enough of these titles are a show's episodes' names, or name a guest in one"""
        proven: set[str] = set()
        for season in (await self._known(f'/{ref}') or {}).get('seasons') or []:
            listed = await self._known(f"/{ref}/season/{season.get('season_number')}")
            for episode in (listed or {}).get('episodes') or []:
                guests = [f" {guest} " for g in episode.get('guest_stars') or []
                          if ' ' in (guest := normalise(g.get('name') or ''))]
                proven |= {t for t in wanted - proven if t == normalise(episode.get('name') or '')
                           or any(guest in f' {t} ' for guest in guests)}
            if len(proven) >= needed:
                return True
        return False

    async def _with_the_seasons(self, current: str, candidates: dict[str, dict], clues: TitleClues) -> str | None:
        """When the present show has none of the guide's seasons, another of its name that does. Feeds number
        seasons their own way, so with no such other show the present one stands."""
        seasons = {e.season for c in clues.channels.values() for e in c.episodes}
        if not seasons or await self._has_season(current, seasons) is not False:
            return None
        for ref, item in candidates.items():
            if ref != current and ref.startswith('tv/') and item.get('poster_path') \
                    and await self._has_season(ref, seasons):
                return ref
        return None

    async def _has_season(self, ref: str, seasons: set[int]) -> bool | None:
        """Whether a show has any of these seasons; None if TMDB does not say"""
        show = await self._known(f'/{ref}')
        listed = {s.get('season_number') for s in (show or {}).get('seasons') or []}
        return bool(seasons & listed) if listed else None

    async def _known(self, path: str) -> dict | None:
        """A TMDB answer, None if it has no such page; shared while the guide is prepared"""
        if path in self._seasons:
            return self._seasons[path]
        try:
            answer = await self._get(path, {})
        except ArtworkError as error:
            if 'HTTP 404' not in str(error):
                raise
            answer = None
        self._seasons[path] = answer
        return answer
