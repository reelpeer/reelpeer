# Reelpeer

**Website & Docs:** [reelpeer.github.io](https://reelpeer.github.io/) &middot; **Android & Android TV Client:** [reelpeer/reelpeer-android](https://github.com/reelpeer/reelpeer-android)

A self-hosted, mobile-first web app to browse movies, TV and anime, find torrents through **your own
indexers**, and stream them in the browser, the native [Android & Android TV app](https://github.com/reelpeer/reelpeer-android), or VLC from a RAM ring buffer without saving video files
to disk (with an optional disk-backed engine). It works well as an iPhone home-screen app.

**Reelpeer doesn't include any torrent sites.** You connect it to sources you choose: any
**Stremio-compatible stream addon** (`manifest.json` URL), a Torznab feed from your own
[Jackett](https://github.com/Jackett/Jackett) or [Prowlarr](https://github.com/Prowlarr/Prowlarr),
or an optional local Python plugin. Use it for content you have the right to download.

```mermaid
flowchart TB
    subgraph Clients["Clients"]
        direction LR
        Web["Web / Mobile PWA"]
        Android["Android & Android TV (Media3)"]
        VLC["VLC / External Player"]
    end

    subgraph Server["Reelpeer Server (:8772 · stdlib Python)"]
        direction LR
        API["API, Profiles & State"]
        Direct["/stream/... (Direct Range proxy)"]
        FFmpeg["/remux/... & /hls/... (Optional FFmpeg)"]
    end

    subgraph Backends["Metadata, Your Sources & Engine"]
        direction LR
        Cat["Catalogue: Cinemeta / TMDB + Kitsu"]
        Src["Your Sources: Stremio addons / Torznab / plugin"]
        Eng["Engine: TorrServer RAM (:8090) or rqbit Disk (:3030)"]
    end

    Web <-->|"UI & REST / SSE"| API
    Android <-->|"REST API"| API

    API --> Cat
    API --> Src
    API <-->|"Add / Status / Stop"| Eng

    Eng --> Direct
    Direct -->|"Raw MKV / HEVC / MP4"| Android
    Direct -->|"Raw stream"| VLC
    Direct -->|"MP4 direct"| Web
    Direct -->|"MKV in browser"| FFmpeg
    FFmpeg -->|"fMP4 + WebVTT / Safari HLS"| Web
```

## Screenshots

| Home (Desktop) | Focused Episode Sheet |
|---|---|
| ![Home](docs/screenshots/home.png) | ![Episode stream sheet](docs/screenshots/episode-sheet.png) |

| Custom Player + Subtitles & Tracks | Profiles & PIN Keypad |
|---|---|
| ![Desktop custom player](docs/screenshots/player.png) | ![Profiles and PIN keypad](docs/screenshots/profiles-pin.png) |

<details>
<summary>Mobile PWA view (390×844)</summary>

<p align="center">
  <img src="docs/screenshots/mobile.png" alt="Mobile Home view" width="320">
</p>

</details>

*Screenshots are generated automatically in isolated demo mode via `python3 scripts/screenshots.py`.*

## Features

- **Home**: Continue watching (with automatic **Up next** for finished episodes), My watchlist,
  popular / featured / new movies, popular TV, trending and top-rated anime.
- **Browse** Movies, TV shows and Anime by category and genre, with per-tab search, infinite scroll,
  four thumbnail styles (grid, large, list, wide), optional **TMDB** catalogue support (country &
  language filters and international age-rating badges), and custom **Stremio catalog addons**.
- **Title pages**: plot, rating, age certification, cast, trailer; seasons and episodes for TV and
  anime, with watched and progress marks.
- **Sources**: any number of **Stremio-compatible addons** (`manifest.json` URLs providing torrent
  `infoHash` streams, browseable catalogs, and/or metadata, with an optional **Admin profiles only**
  toggle) and/or **Torznab feeds** (Jackett / Prowlarr), all configured in Settings with a Test
  button (configured addon URLs and API keys stay server-side only). Results stream in progressively
  as each source answers and are cached for 5 minutes. Title pages ask by IMDb/Kitsu/addon id (and
  by name for Torznab/plugins); the Search tab uses Torznab/plugins for direct release search.
  Results from all sources are merged by infohash.
- **Auto-play**: a ▶ Play button picks the best release by your profile's preferences (quality, 4K,
  size limits, minimum seeds, HEVC, CAM, English, prefer MP4, preferred anime release groups), with
  Resume and Next Episode auto-advance.
- **Release list** with quality filters, Hide CAM, sorting, a recommended pick, and a season-pack
  file picker (`☰`).
- **Playback**: MP4 plays directly in the browser; on desktop, MKV is remuxed on the fly to
  fragmented MP4 (video copied, EAC3/AC3/DTS audio converted to AAC stereo) inside a unified custom
  player with full-length seeking, theater maximize (`T`), fullscreen (`F`), embedded audio/subtitle
  track switching, and local `.srt`/`.vtt` upload with sync nudge. On Safari/iPhone, MKV streams as
  on-the-fly HLS with optional WebVTT subtitles. Open in VLC works everywhere.
- **Pre-buffering** before the player opens, so playback starts smoothly.
- **RAM streaming (default) or disk-backed**: TorrServer streams through a bounded in-memory ring
  buffer (zero video files saved to disk) and clears idle streams automatically. The optional
  `rqbit` backend downloads to disk with auto-cleanup (`idle_hours`, `max_gb`) and a free-space
  guard. Stop removes immediately on either backend.
- **Profiles & household**: a "Who's watching?" screen where each profile has its own avatar,
  search history, playback preferences, active streams, Continue watching, and watchlist. Admins
  can set optional 4–8 digit PINs (with an on-screen keypad) and Kids/Teen age limits per profile.
- **Native Android & Android TV client**: companion app (`reelpeer-android`, Kotlin + Jetpack
  Compose + Media3) that connects to any Reelpeer `v0.5.0+` server and decodes
  MKV/HEVC/multi-audio/subtitles directly on-device with zero server-side ffmpeg required.

## Security

**Reelpeer is designed for trusted networks.** Optional profile PINs help keep household profiles
(such as admin settings or adult titles) separated on shared devices, but Reelpeer is not a hardened
internet-facing authentication system. Run it on a home network or behind a VPN (WireGuard,
Tailscale, …). Don't expose it directly to the internet; if you must, put it behind a reverse proxy
that requires authentication.

Torrenting shares data from your IP address with other peers. Downloading or sharing copyrighted
material may be illegal where you live. Consider running the engine behind a VPN.

## Run with Docker (recommended)

Two prebuilt multi-arch containers (`linux/amd64`, `linux/arm64`, `linux/arm/v7`):
- `ghcr.io/reelpeer/reelpeer:latest` — Alpine + Python + FFmpeg (~260 MB; use `:lite` for ~75 MB without FFmpeg)
- `ghcr.io/yourok/torrserver:MatriX.153` — RAM ring-buffer streaming engine (no video files saved to disk)

You don't even need to clone the repo — grab [docker-compose.yml](docker-compose.yml) and start it:

```bash
curl -O https://raw.githubusercontent.com/reelpeer/reelpeer/main/docker-compose.yml
docker compose up -d
```

Open `http://<server-ip>:8772`, go to **Settings → Sources**, and either:
- **Add Stremio addon**: paste any Stremio-compatible addon `manifest.json` URL (`https://…`
  or `stremio://…`) providing streams, catalogs, and/or metadata, press **Test**, then **Save
  settings**; or
- **Add Torznab feed**: paste a feed URL and API key from Jackett or Prowlarr (in Prowlarr: an
  indexer's *Copy Torznab URL*, the API key is under Settings → General), press **Test**, then
  **Save settings**.

### Optional: Unlock the full catalogue with a free TMDB API key

By default, Reelpeer uses Cinemeta (movies & TV) and Kitsu (anime) with zero setup. Adding your own
free [TMDB](https://www.themoviedb.org/) key unlocks:
- **Country & language browse filters** in Movies and TV shows (plus optional defaults in Settings)
- **International age-rating certifications** for Kids and Teen profile filtering across major
  regional rating boards
- **Richer metadata** (full cast, directors, trailers, and per-season episode guides)

How to get one (takes ~2 minutes, free & read-only):
1. Create or sign in to a free account at [themoviedb.org](https://www.themoviedb.org/signup).
2. Open [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api) and click **Create**
   (choose **Developer**, accept the terms, and fill in basic personal/non-commercial app info).
3. Copy the **API Read Access Token** (recommended — Reelpeer also accepts the shorter v3 **API Key**;
   both are read-only for public catalogue data).
4. In Reelpeer, open **Settings → Catalogue (TMDB)**, paste the token, click **Test**, enable
   **Use TMDB for Movies & TV**, optionally pick a default country/language, and click **Save
   settings**. Your token stays strictly on your server in `/data/state.json`.

Only tiny metadata/state lives in named volumes (`torrserver-config` and `data`); video data stays
in TorrServer's RAM cache. Only the web port and the torrent port (`TORRENT_PORT`, TCP+UDP) are
published; the engine API stays inside the compose network.

- **Small ARM boards (no FFmpeg):** set `REELPEER_TAG=lite` in `.env` (MKV plays in Android/TV or VLC) and enable `deploy/docker-compose.limits.yml` (64 MB cache, 2000 KB/s cap, 40 peers).
- **Optional disk-backed engine (`ikatson/rqbit`):** `docker compose -f deploy/docker-compose.rqbit.yml up -d`.
- **Build from source instead of pulling GHCR:** `docker compose -f docker-compose.yml -f deploy/docker-compose.build.yml up -d --build` (set `WITH_FFMPEG=0` for lite).
- **Logs:** `docker compose logs -f`.

## Install without Docker (systemd user services)

Needs Python 3.8+ (standard library only), [TorrServer](https://github.com/YouROK/TorrServer) (or
[rqbit](https://github.com/ikatson/rqbit) 9.x with `ENGINE=rqbit`), and optionally
`ffmpeg`/`ffprobe`. The bundled units in `deploy/systemd/` run the `rqbit` backend and expect the checkout
at `~/reelpeer`; adjust `ExecStart` (or add a drop-in override) if yours lives elsewhere.

```bash
git clone https://github.com/reelpeer/reelpeer ~/reelpeer && cd ~/reelpeer
ln -sf "$PWD/deploy/systemd/reelpeer-rqbit.service" "$PWD/deploy/systemd/reelpeer.service" ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now reelpeer-rqbit reelpeer
sudo loginctl enable-linger "$USER"   # headless box: keep running without a login session
```

| Setting (env) | Default | |
|---|---|---|
| `PORT` | `8772` | web UI port |
| `LISTEN` | `0.0.0.0` | bind address |
| `ENGINE` | `torrserver` | `torrserver` (RAM ring buffer) or `rqbit` (disk); auto-selects `rqbit` if only `RQBIT_URL` is set |
| `ENGINE_URL` | `http://127.0.0.1:8090` | engine HTTP API (`http://127.0.0.1:3030` for `rqbit`) |
| `TORRSERVER_CACHE_MB` | `64` | RAM ring-buffer size in MB (`128` in `docker-compose.yml`) |
| `TORRSERVER_RATE_KB` | `0` | download rate cap in KB/s (`0` = unlimited) |
| `TORRSERVER_PEERS` | `50` | max peer connections |
| `TORRSERVER_PORT` | `4240` | BitTorrent listen port configured on TorrServer |
| `TORRSERVER_DISCONNECT_S` | `60` | seconds after pause before TorrServer evicts the RAM buffer |
| `RQBIT_URL` | `http://127.0.0.1:3030` | rqbit API (optional `rqbit` backend) |
| `DOWNLOAD_DIR` | `~/Videos/reelpeer` | must match rqbit's output folder (`rqbit` mode only) |
| `RESERVE_GB` | `1` | disk space always kept free (`rqbit` mode only) |
| `HLS_DIR` | `~/.cache/reelpeer-hls` | temporary HLS files |
| `STATE_FILE` | `~/.local/share/reelpeer/state.json` | settings, watchlist, progress |
| `SOURCES_PLUGIN` | (none) | optional local sources plugin, see below |

## Sources plugin (optional)

Besides Torznab, Reelpeer can load one local Python file (`SOURCES_PLUGIN=/path/to/plugin.py`; with
Docker, mount it read-only and set the variable). The file defines `PROVIDERS`, a list of dicts:

```python
import sources as S   # helpers: S.get_json, S.magnet_for, S.parse_size, S.HASH_RE, S.TRACKERS

def my_search(q, kind=None):          # kind: "movie", "series", "anime" or None (Search tab)
    return [{"title": "...", "hash": "<40-hex infohash>", "magnet": "", "seeds": 0, "peers": 0,
             "bytes": 0, "provider": "My source"}]

def my_lookup(kind, imdb_or_kitsu_id, season, episode):   # optional, for title pages
    return None                                            # or a list like above

PROVIDERS = [{"id": "my-source", "label": "My source", "text_search": my_search,
              "id_search": my_lookup, "text_on_title_pages": True}]
```

Plugin providers appear in Settings with an on/off switch. Results may also carry `file_idx` (the
file inside a multi-file torrent), `exact` (found by id) and `mp4` (plays in the browser).

## Files

| Path | |
|---|---|
| `reelpeer/server.py` | HTTP server, stream proxy, pre-buffering, auto-cleanup |
| `reelpeer/engine.py` | torrent engine backends: TorrServer (RAM ring buffer, default) and rqbit (disk) |
| `reelpeer/sources.py` | Torznab client, plugin loading, merge by infohash |
| `reelpeer/catalog.py` | Cinemeta / optional TMDB + Kitsu catalogue/metadata, maturity filtering, episode matching |
| `reelpeer/hls.py` | on-the-fly HLS, desktop fMP4 audio remux, track probing, live sidecar WebVTT via ffmpeg |
| `reelpeer/state.py` | settings, profiles, watchlist, watch progress (one JSON file) |
| `web/` | single-page UI (`index.html`) and app icons |
| `tests/` | unit tests: `python -m unittest discover -s tests` (no network needed) |
| `Dockerfile`, `docker-compose.yml`, `.env.example` | default TorrServer container stack |
| `deploy/` | optional compose presets (`limits`, `build`, `rqbit`), `systemd/` units, and `release.sh` |
| `scripts/` | `screenshots.py` (automated demo-mode README screenshot generator) |
| `docs/screenshots/` | README screenshots |
| `VERSION`, `CHANGELOG.md`, `TODO.md` | version, release notes, roadmap |

## API

| Endpoint | Does |
|---|---|
| `GET /api/config` | app name, version, features |
| `GET /api/options` · `GET /api/catalog?type=&cat=&genre=&skip=&search=` · `GET /api/meta?type=&id=` | catalogue |
| `GET /api/search?q=` · `GET /api/search/live?q=` | text search across your sources (JSON or live SSE) |
| `GET /api/streams?…` · `GET /api/streams/live?…` | sources for a title or episode (JSON or live SSE) |
| `POST /api/play {magnet, file_idx?, file?, ctx?, season?, episode?, ep?, abs?}` | add a magnet or `.torrent` URL, select the video file, and prepare streaming |
| `GET /api/files?id=` · `POST /api/switch {id, idx?\|hint?, ctx?}` | list video files in a torrent and switch files in-place |
| `GET /api/media?id=&idx=` · `GET /api/sublive?sid=&off=` | probe duration/audio/subtitle tracks; poll live sidecar WebVTT cues |
| `POST /api/prebuffer {id}` · `GET /api/prebuffer?id=` | pre-buffering |
| `GET /api/now` · `POST /api/stop {id}` | active streams; stop removes from engine (and deletes files in `rqbit` mode) |
| `GET/POST /api/settings` · `POST /api/prefs` · `POST /api/addons/test` · `POST /api/sources/test` · `POST /api/tmdb/test` | admin settings, per-profile playback prefs, addon/feed/TMDB tests (secrets are never returned) |
| `GET /api/me` · `POST /api/me/avatar` · `GET /api/profiles` · `POST /api/session {id, pin?}` · `POST /api/session/end` | current profile, update own avatar, profile list, pick / leave a profile (cookie) |
| `GET/POST /api/users` · `POST /api/users/update` · `POST /api/users/delete` | manage profiles, roles, maturity limits, and optional PINs (admin) |
| `GET/POST /api/watchlist` · `GET/POST /api/progress` · `GET /api/upnext` · `GET /api/next` · `GET/POST /api/recent` | per-profile watchlist, watch progress, Up next, next episode, search history |
| `GET /stream/{hash}/{idx}/{name}` · `GET /remux/…` · `GET /hls/…` · `GET /hlss/…` | video (Range), desktop fMP4 remux (`?a=&s=&sid=`), HLS, HLS + subtitles |

## Running on a small ARM board

It runs on 32-bit ARM (`linux/arm/v7` multi-arch images for both Reelpeer and TorrServer). With the
default TorrServer engine, video streams through a bounded RAM ring buffer so nothing is written to
the SD card. Full-speed piece hashing can still saturate a weak CPU and make playback stall, so
enable `deploy/docker-compose.limits.yml` (`TORRSERVER_CACHE_MB=64`, `TORRSERVER_RATE_KB=2000`,
`TORRSERVER_PEERS=40`). Without ffmpeg, MKV plays in VLC only.

## Releases

Versions follow [Semantic Versioning](https://semver.org/); see [CHANGELOG.md](CHANGELOG.md). To
release: add a `## [x.y.z] - YYYY-MM-DD` section to `CHANGELOG.md`, then `./deploy/release.sh x.y.z`.

## License

AGPL-3.0, see [LICENSE](LICENSE).

Reelpeer interacts with third-party software and services in separate processes/containers under
their own licences:

- [TorrServer](https://github.com/YouROK/TorrServer) — GPL-3.0 (separate container, HTTP API)
- [rqbit](https://github.com/ikatson/rqbit) — Apache-2.0 (optional separate container, HTTP API)
- [FFmpeg](https://ffmpeg.org/) — GPL-3.0-or-later (optional Alpine Linux `ffmpeg` package built
  with `--enable-gpl --enable-version3` when built with `WITH_FFMPEG=1` / `:latest` image; exact
  package versions are recorded in the GHCR image SBOM and corresponding sources are available from
  [Alpine Linux aports](https://gitlab.alpinelinux.org/alpine/aports))
- Cinemeta, Kitsu, and whatever Torznab/plugin sources you configure.
