# guide-enhancer

Makes one XMLTV guide from a main feed and an optional IPTV feed, with pictures that work, and serves show
artwork by title to other apps.

- IPTV channels (numeric ids) are added as `iptv-<id>`, numbered 1000 plus the id, for a week ahead.
- Titles such as "Name S3 Ep. 4" become "Name", with the season and episode in their own fields.
- A feed picture that works is kept. A broken or missing one is replaced with the show's wide picture, or its
  poster when there is no wide one.

## Matching

Titles are looked up on [TMDB](https://www.themoviedb.org/) by name. The guide then gets a say:

1. A correction made on the `/artwork` page always wins.
2. An episode title or first air date found in a show's season, a film's year, or the feed's own TMDB id
   (if it gives it to one title only) proves a match.
3. Without proof, where several share a name, a description that clearly fits one overview picks it.
4. A film is dropped for numbered episodes. A show without any of the guide's seasons gives way to one of the
   same name that has them.
5. A series TMDB has no picture of is looked up on [TVmaze](https://www.tvmaze.com/).

News, sport and shopping programmes get no artwork. Two channels showing different shows with one name each
get their own picture.

## Run

```bash
cp .env.example .env
```

Fill in `.env`, then:

```bash
docker compose up -d --build
```

The first build looks up every title and takes several minutes; `/health` answers 503 until it is done.

| Request | Answer |
|---|---|
| `/guide.xml` | The finished guide |
| `/health` | Counts from the last build, and its age |
| `/artwork/poster?title=…`, `/artwork/landscape?title=…` | A picture, or 404 |
| `/artwork/still?title=…&season=…&episode=…&subtitle=…&description=…` | A picture from that episode, or 404 |
| `/artwork/details?title=…` | What TMDB says about the show or movie, as JSON |
| `/artwork/person?id=…` | An actor's IMDb page (TMDB's if there is none), from a cast member's `id` |
| `/artwork` | Correct wrong matches |
| `/details` | The last build, artwork counts and addresses (a tab beside the artwork page) |

The artwork requests also take `key` (which show of that name, as in the guide's picture links), `season` and
`episode`. Given an episode (`season`, `episode`, `subtitle`, `description`, any of them), the details have `episode_link` too
when TMDB has it. It is found by its title, else its description (TMDB's overview or a guest star's name), else its
numbers, as guides number some shows differently. The corrections page has no login: keep the server on a private network.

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

## Tests

```bash
python3 -m unittest
```

`.forgejo/workflows/ci.yml` runs them, Ruff and a container build on each push, given a Forgejo Actions runner.

This product uses the TMDB API but is not endorsed or certified by TMDB. TVmaze data is licensed CC BY-SA.
