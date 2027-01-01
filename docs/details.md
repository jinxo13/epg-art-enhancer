# Details

## Matching

Titles are looked up on [TMDB](https://www.themoviedb.org/) by name. The guide then gets a say:

1. A correction made on the `/artwork` page always wins.
2. An episode title or first air date found in a show's season, a film's year, or the feed's own TMDB id
   (if it gives it to one title only) proves a match.
3. Without proof, where several share a name, a description that clearly fits one overview picks it.
4. A film is dropped for numbered episodes. A show without any of the guide's seasons gives way to one of the
   same name that has them.
5. A series TMDB has no picture of is looked up on [TVmaze](https://www.tvmaze.com/).

Some channels carry one show and list only the episode's name as the title: "Harold's Gamble" on the channel "Hardcore
Pawn". When TMDB has a show with the channel's name, and enough of the channel's titles are that show's episodes or name
their guests (or are only "Episode 5", on a channel that lists the show itself too), the guide gives the show as the title and the episode as its sub-title. Such channels are remembered in
`show-channels.json` in the data folder.

The `/artwork` page lists each title with what your guide says of it: show or movie, how long it is on for, and a
description. **Search TMDB** shows more of its listings above the results, which have their length and seasons.

News, sport and shopping programmes get no artwork. Two channels showing different shows with one name each
get their own picture.

## Choosing the guide

The `/guide` page offers xmltv.net's Australian guides and takes the address of any other XMLTV guide. The new guide is
read first, and refused if it isn't one; then the guide is rebuilt, and players get the last one until that is done.
The choice is kept in the data folder and goes before `SOURCE_URL`; the page has a button to go back to that.
The page shows the addresses in use. It has no login, so these parts of an address are masked: a login before the server's name, a
parameter for a user name, password or key, and a long key. A short name or password in the path is not.

The page can also add the guide of your IPTV channels, such as the EPG address that Dispatcharr gives. A channel whose
id is a number also gets 1000 plus that as its number, to pair by in your player or PVR. Ids that don't change with the
numbers are safer: for Dispatcharr, add `?tvg_id_source=tvg_id` to the address. Changing the kind of ids breaks pairings
made by hand, so pair those again.

Both can be set in the environment instead, as `SOURCE_URL` and `IPTV_URL`.

Without a choice or `SOURCE_URL` it serves artwork and details, and no guide. A guide needs `PUBLIC_URL`.

## Requests

| Request | Answer |
|---|---|
| `/guide.xml` | The finished guide |
| `/health` | Counts from the last build, and its age |
| `/artwork/poster?title=…`, `/artwork/landscape?title=…` | A picture, or 404 |
| `/artwork/still?title=…&season=…&episode=…&subtitle=…&description=…` | A picture from that episode, or 404 |
| `/artwork/details?title=…` | What TMDB says about the show or movie, as JSON |
| `/artwork/person?id=…` | An actor's IMDb page (TMDB's if there is none), from a cast member's `id` |
| `/guide` | Choose the guide to build on |
| `/guide.json` | The guide in use and those offered. POST JSON to change it: `action` (`select`, `enter`, `setting`) with `guide` or `url` |
| `/artwork` | Correct wrong matches |
| `/details` | The last build, artwork counts and addresses (a tab beside the artwork page) |

The artwork requests also take `key` (which show of that name, as in the guide's picture links), `season` and
`episode`. Given an episode (`season`, `episode`, `subtitle`, `description`, any of them), the details have `episode_link` too
when TMDB has it. It is found by its title, else its description (TMDB's overview or a guest star's name), else its
numbers, as guides number some shows differently. The pages have no login: keep the server on a private network.

## Health

`/health` answers 503 when the guide is more than two days old, or has less than three hours of the main feed's
listings still to come. `degraded` is true when a build had to do without something: a feed (the last copy of the
main one is used) or the artwork. It also gives the age of the guide and of the main feed, and counts.

## Housekeeping

After each build, matches unused for 180 days, unmatched titles unused for 7 and pictures unused for 90 are
deleted (`KEEP_MATCH_DAYS`, `KEEP_MISS_DAYS`, `KEEP_FILE_DAYS`); they are looked up or fetched again if wanted.
Your own choices are never deleted. A matched show's picture is checked for changes monthly.

## Logs

`docker compose logs -f` shows each build, each match and each request: the caller's address, the request, the
answer, its size, the time taken and the program that asked. `LOG_LEVEL=WARNING` keeps only problems.

## Setting up by hand

```bash
cp .env.example .env
mkdir -p data
```

In `.env`, set `BIND_ADDRESS` (this computer's address on your network) and `TMDB_API_KEY`. If your user id is not 1000
(`id -u`), set `PUID` and `PGID` too. Then start it, and choose your guide at `http://<server>:5006/guide`:

```bash
docker compose up -d --build
```

## Tests

```bash
python3 -m unittest
```

GitHub runs them, Ruff and a container build on each push (`.github/workflows/ci.yml`).
