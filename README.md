# EPG-Art-Enhancer

Takes an XMLTV TV guide that you choose and gives it working pictures from [TMDB](https://www.themoviedb.org/). It
also serves artwork, ratings and cast to [FetchTVWeb](https://github.com/jinxo13/FetchTVWeb), and can add your IPTV channels to
the guide.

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

## IPTV channels

To have your IPTV channels in the same guide, enter their guide's address on the `/guide` page, under **Add IPTV
channels**. For [Dispatcharr](https://github.com/Dispatcharr/Dispatcharr), that is its EPG address, such as
`http://<dispatcharr>:9191/output/epg?tvg_id_source=tvg_id`.

- Each channel has "IPTV" after its name, and `iptv-` before its id.
- `tvg_id_source=tvg_id` gives each channel an id that stays the same when Dispatcharr renumbers its channels. Pair the
  channels by name or by hand in your player or PVR.
- Without it, the ids are Dispatcharr's channel numbers, and each channel is also numbered 1000 plus that. A PVR can
  then pair them by number, but shows the wrong listings after a renumbering.
- A channel that carries one show, and lists only episode names, is matched as that show: "Harold's Gamble" on the
  channel "Hardcore Pawn" becomes the show "Hardcore Pawn", with that episode.
- This adds the listings only. Add the channels themselves in your player or PVR.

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
