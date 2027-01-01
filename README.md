# EPG-Art-Enhancer

Takes an XMLTV TV guide that you choose and gives it working pictures from [TMDB](https://www.themoviedb.org/). It
also serves artwork, ratings and cast to [FetchTVWeb](https://github.com/jinxo13/FetchTVWeb).

## Quick start

You need Docker with Compose and a free [TMDB API key](https://www.themoviedb.org/settings/api).

```bash
cp .env.example .env
mkdir -p data
```

In `.env`, set `BIND_ADDRESS` (this computer's address on your network) and `TMDB_API_KEY`. Then:

```bash
docker compose up -d --build
```

**Then choose your TV guide** at `http://<server>:5006/guide`. There is no default: until you choose, there is artwork
but no guide. Pick your area in Australia, or enter the address of any other XMLTV guide. FetchTVWeb can pick it for
you, when your box makes the area clear. The first build takes several minutes.

If you have IPTV channels, for example from [Dispatcharr](https://github.com/Dispatcharr/Dispatcharr), you can add their
guide on the same page.

## Use it

- **TV guide:** `http://<server>:5006/guide.xml`, for any XMLTV player, including
  [Phoenix](https://github.com/jinxo13/FetchTVWeb/blob/main/docs/phoenix.md).
- **Change the guide:** `http://<server>:5006/guide`
- **Fix a wrong picture:** `http://<server>:5006/artwork`
- **FetchTVWeb:** set `EPG_ART_ENHANCER_URL=http://<server>:5006` in its `.env`.

There is no login, so keep it on your home network.

## More

[Details](docs/details.md): matching, requests, health, logs and tests.

This product uses the TMDB API but is not endorsed or certified by TMDB. TVmaze data is licensed CC BY-SA.
