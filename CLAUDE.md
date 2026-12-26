# CLAUDE.md

Guidance for Claude Code (and other AI assistants) working in this repository.

## What this is

Reelpeer: a self-hosted, mobile-first web app to browse movies, TV and anime, find torrents through
the **user's own indexers** (Torznab feeds, or an optional local plugin), and stream them in the
browser or VLC. One Python process (standard library only) serves a single-page UI and talks to a
torrent engine over HTTP: [TorrServer](https://github.com/YouROK/TorrServer) by default (in-memory
ring buffer, zero video bytes on disk), or [rqbit](https://github.com/ikatson/rqbit) as an optional
disk-backed backend.

**Reelpeer ships no torrent sites, on purpose.** Never add site-specific sources, scrapers, URLs or
site names to this repo (code, tests, docs, UI text, commit messages). Sources come from Torznab
feeds configured in Settings or from a plugin file outside the repo (`SOURCES_PLUGIN`).

## Layout

| Path | Role |
|---|---|
| `reelpeer/server.py` | `ThreadingHTTPServer`: API routes, stream proxy with Range/HEAD, pre-buffering, auto-cleanup thread |
| `reelpeer/engine.py` | torrent engine backends (`TorrServerEngine` RAM ring buffer, `RqbitEngine` disk-backed) |
| `reelpeer/sources.py` | Torznab client (`parse_torznab`, `torznab_provider`), plugin loading (`plugin_providers`), 5-min search cache, `finalize()` merge by infohash, `text_search` / `id_search` + live generators `iter_text_search` / `iter_id_search` |
| `reelpeer/catalog.py` | Cinemeta or optional TMDB (movies/TV) + Kitsu (anime) catalogue/metadata with a 30-min cache; certifications & maturity filtering; episode matching & `next_episode()` |
| `reelpeer/hls.py` | on-the-fly HLS via ffmpeg (with `-ss` seek), desktop fMP4 audio remux (`remux_cmd`) with audio/subtitle selection & live sidecar WebVTT, track probing (`probe_info`); idle sessions reaped |
| `reelpeer/state.py` | one JSON file: settings (prefs, sources, cleanup, torznab, tmdb), profiles (optional PBKDF2 PIN + maturity), per-profile prefs/watchlist/progress/recent, torrent context |
| `web/` | the whole UI (`index.html`, vanilla JS, hash routes `#home`, `#search`, `#browse/...`, `#title/...`, `#settings`) + app icons |
| `tests/test_core.py` | unit tests, no network |
| `Dockerfile`, `docker-compose.yml` | Alpine image + `ghcr.io/yourok/torrserver` (default); compose **format 2.4** |
| `deploy/` | `docker-compose.limits.yml`, `docker-compose.rqbit.yml`, `systemd/` user units, and `release.sh` |
| `VERSION`, `CHANGELOG.md`, `TODO.md` | versioning, release notes, roadmap |

## Commands

```bash
python -m unittest discover -s tests                         # tests (stdlib only, no network)
python -m py_compile reelpeer/*.py tests/*.py                # syntax check
PORT=8772 ENGINE=torrserver ENGINE_URL=http://127.0.0.1:8090 python3 -I reelpeer/server.py
PORT=8772 ENGINE=rqbit RQBIT_URL=http://127.0.0.1:3030 python3 -I reelpeer/server.py
docker compose up -d --build                                 # TorrServer stack (default)
docker compose -f deploy/docker-compose.rqbit.yml up -d --build  # rqbit stack (disk-backed)
./deploy/release.sh x.y.z                                    # release (needs a "## [x.y.z] - date" CHANGELOG section)
```

CI-style run (read-only mount): `docker run --rm -v "$PWD:/src:ro" -w /src -e PYTHONDONTWRITEBYTECODE=1
-e PYTHONPYCACHEPREFIX=/tmp/pycache python:3.12-alpine sh -c 'find . -maxdepth 2 -name "*.py" -exec python -m py_compile {} + && python -m unittest discover -s tests'` (`py_compile` always writes `.pyc`, hence `PYTHONPYCACHEPREFIX`).

## Conventions

- **Standard library only** for the Python code; no new dependencies. Keep it compatible with
  **Python 3.8** (no `dict | dict`, no `match`).
- Modules are imported via `sys.path.insert(0, <script dir>)` in `server.py`, because the app is
  started with `python3 -I` (isolated mode skips the script directory).
- **Never send secrets to the browser**: Torznab API keys, TMDB keys, and profile PIN hashes are
  stored server-side only; `state.settings()` returns `apikey_set` only (`reveal=True` is for
  server use), and user endpoints return `has_pin` only. An empty key on save keeps the old one.
- Untrusted text (titles, plots, names from catalogues/indexers) goes into the DOM with
  `textContent` (the `el()` helper), never `innerHTML`. Image URLs pass `safeImg()` (https only).
- The UI is one file; new features that need server support are gated with `has("<feature>")`
  against `/api/config.features`, so a server without them degrades cleanly.
- Every new behaviour gets a unit test where it's pure logic (parsing, matching, settings validation).
- **Per-profile privacy**: anything personal (search history, downloads, progress, watchlist) is keyed by
  the profile from `self.need()` and never returned for another profile. Admin-only routes use
  `self.need(admin=True)`. Downloads record `owners`; `/api/now` lists only the caller's, and stopping a
  shared download only removes the caller unless they're the last owner.
- User-facing text: plain, short, sentence case; no site names.
- Compose files stay **format 2.4** (no top-level `name:`) so docker-compose 1.x reads them too.
  rqbit rejects empty env values (e.g. `RQBIT_PEER_LIMIT=`), which is why limits live in
  `docker-compose.limits.yml`.

## Gotchas

- `/api/play` accepts a magnet **or** an http(s) `.torrent` URL; the infohash is only known after
  the engine fetches metadata. On TorrServer, `file_stats` is sorted by path and 1-based (not raw
  metainfo order), so `/api/play` also accepts a `file` filename hint and matches by name/episode
  rather than trusting raw `file_idx`.
- TorrServer's `/stream` handler calls `url.QueryUnescape` a second time on `?link=`; `engine.py`
  pre-quotes the link once so `+`, `%`, and `&` inside magnet or `.torrent` URLs survive verbatim.
- Safari needs Range support and `206` answers for the 2-byte probe; the stream proxy forwards the
  engine's response (including `HEAD`).
- `navigator.clipboard` only exists in secure contexts (HTTPS/localhost); the UI falls back to
  `execCommand('copy')` and then a manual-copy box, because the app is usually on plain `http://<lan-ip>`.
- On small ARM boards: health checks must not spawn Python (seconds to start), hence busybox `wget`
  and a precompiled stdlib in the image; full-speed hashing stalls playback, hence the rate limit.
- Cinemeta/Kitsu text may contain HTML entities; `catalog._t()` unescapes them.

## Releases

Semantic versioning. A release = `CHANGELOG.md` section + `VERSION` + annotated tag `vX.Y.Z` +
GitHub Release (`release.sh` does all of it and builds the image).
