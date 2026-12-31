# EPG-Art-Enhancer

Takes your XMLTV TV guide and gives it working pictures from [TMDB](https://www.themoviedb.org/). It also serves
artwork, ratings and cast to [FetchTVWeb](https://github.com/jinxo13/FetchTVWeb).

## Quick start

You need Docker with Compose, an XMLTV guide, and a free [TMDB API key](https://www.themoviedb.org/settings/api).

```bash
cp .env.example .env
mkdir -p data
```

In `.env`, set `SOURCE_URL` (your guide), `PUBLIC_URL` and `BIND_ADDRESS` (this computer's address) and
`TMDB_API_KEY`. Then:

```bash
docker compose up -d --build
```

The first build takes several minutes.

## Use it

- **TV guide:** `http://<server>:5006/guide.xml`, for any XMLTV player, including
  [Phoenix](https://github.com/jinxo13/FetchTVWeb/blob/main/docs/phoenix.md).
- **Fix a wrong picture:** `http://<server>:5006/artwork`
- **FetchTVWeb:** set `EPG_ART_ENHANCER_URL=http://<server>:5006` in its `.env`.

There is no login, so keep it on your home network.

## More

[Details](docs/details.md): matching, requests, health, logs and tests.

This product uses the TMDB API but is not endorsed or certified by TMDB. TVmaze data is licensed CC BY-SA.
