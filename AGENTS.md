# AGENTS.md

Instructions for coding agents (Antigravity, Gemini CLI, Claude Code, Codex, Cursor, Copilot, and
others) working in `reelpeer/reelpeer`. Humans should start with [README.md](README.md).

## What this is

Reelpeer is a self-hosted, mobile-first web app (AGPL-3.0) to browse movies, TV, and anime, find
torrents through **the user's own sources** (Stremio-compatible stream addons, Torznab feeds, or an
optional local plugin), and stream them in the browser, Android/Android TV client
(`reelpeer-android`), or VLC.

One standard-library-only Python 3.8+ process serves a single-page UI and talks to a torrent engine
over HTTP:
- **TorrServer** (default): bounded in-memory ring buffer (`UseDisk: false`), zero video bytes on disk.
- **rqbit** (optional): disk-backed downloads with auto-cleanup and free-space guard.

**Reelpeer ships no torrent sites, on purpose.** Never add site-specific sources, scrapers, URLs,
site names, or personal infrastructure details (usernames, LAN/Tailscale IPs, hostnames, secrets)
to this repo (code, tests, docs, UI text, screenshots, or commit messages).

## Layout

| Path | Role |
|---|---|
| `reelpeer/server.py` | `ThreadingHTTPServer`: API routes, stream proxy (`Range`/`HEAD`), pre-buffering, auto-cleanup, CSRF & cookie auth |
| `reelpeer/engine.py` | Torrent engine backends (`TorrServerEngine` RAM ring buffer, `RqbitEngine` disk-backed) |
| `reelpeer/sources.py` | Stremio-compatible stream addon client (`stremio_manifest`, `parse_stremio_streams`, `stremio_provider`), Torznab client (`parse_torznab`, `torznab_provider`), `SOURCES_PLUGIN` loader, 5-min search cache, `finalize()` merge by infohash, live SSE generators (`iter_text_search`, `iter_id_search`) |
| `reelpeer/catalog.py` | Cinemeta or optional TMDB (movies/TV) + Kitsu (anime) catalogue/metadata (30-min cache), certifications & Kids/Teen maturity filtering, episode matching & `next_episode()` |
| `reelpeer/hls.py` | On-the-fly HLS via ffmpeg (`-ss` seek), desktop fMP4 audio remux (`remux_cmd`) with audio/subtitle selection & live sidecar WebVTT, track probing (`probe_info`), idle reaper |
| `reelpeer/state.py` | Single JSON state file: settings (prefs, sources, cleanup, addons, torznab, tmdb), profiles (optional PBKDF2-SHA256 PIN + `pin_ver`, maturity), per-profile prefs/watchlist/progress/recent, torrent context |
| `web/` | Single-page UI (`index.html`, vanilla JS, hash routes `#home`, `#search`, `#browse/...`, `#title/...`, `#settings`, `#profiles`) + SVG/PNG icons |
| `tests/test_core.py` | Unit tests (stdlib only, no network) |
| `scripts/screenshots.py` | Zero-dependency headless Chromium CDP screenshot generator (isolated demo mode) |
| `docs/screenshots/` | README screenshots (`home`, `episode-sheet`, `player`, `profiles-pin`, `mobile`) |
| `Dockerfile`, `docker-compose.yml` | Multi-arch Alpine image (`WITH_FFMPEG=1` full / `0` lite) + prebuilt GHCR quickstart (`ghcr.io/reelpeer/reelpeer:latest` / `:lite`); compose **format 2.4** |
| `deploy/` | `docker-compose.build.yml` (source builds), `docker-compose.limits.yml` (small ARM boards), `docker-compose.rqbit.yml` (disk engine), `systemd/` units, `release.sh` |
| `.github/workflows/` | `ci.yml` (`Tests & Smoke Build` on push/PR) and `docker.yml` (multi-arch GHCR `:latest` + `:lite` on `v*` tags / dispatch) |
| `VERSION`, `CHANGELOG.md`, `TODO.md` | SemVer version, Keep-a-Changelog notes, roadmap |

## Commands

```bash
# Tests & syntax checks (no network)
python3 -m py_compile reelpeer/*.py tests/*.py scripts/*.py
python3 -m unittest discover -s tests -v

# Check inline JS syntax in web/index.html
python3 -c 'import re, subprocess, tempfile; h=open("web/index.html").read(); f=tempfile.NamedTemporaryFile("w", suffix=".js"); f.write("\n".join(re.findall(r"<script[^>]*>(.*?)</script>", h, re.S))); f.flush(); subprocess.run(["node", "--check", f.name], check=True)'

# Run directly
PORT=8772 ENGINE=torrserver ENGINE_URL=http://127.0.0.1:8090 python3 -I reelpeer/server.py
PORT=8772 ENGINE=rqbit RQBIT_URL=http://127.0.0.1:3030 python3 -I reelpeer/server.py

# Docker stacks
docker compose up -d                                                               # prebuilt GHCR (default)
docker compose -f docker-compose.yml -f deploy/docker-compose.build.yml up -d --build  # build from source
docker compose -f deploy/docker-compose.rqbit.yml up -d                            # rqbit disk-backed

# Refresh README screenshots (isolated demo mode; needs Chromium + ffmpeg)
python3 scripts/screenshots.py

# Release (requires a "## [x.y.z] - YYYY-MM-DD" section in CHANGELOG.md)
./deploy/release.sh x.y.z
```

CI-style read-only Alpine test run:
```bash
docker run --rm -v "$PWD:/src:ro" -w /src -e PYTHONDONTWRITEBYTECODE=1 \
  -e PYTHONPYCACHEPREFIX=/tmp/pycache python:3.12-alpine \
  sh -c 'find . -maxdepth 2 -name "*.py" -exec python -m py_compile {} + && python -m unittest discover -s tests'
```

## Conventions

- **Standard library only** for Python code; no third-party dependencies. Keep compatible with
  **Python 3.8+** (no `dict | dict`, no `match`).
- Modules are imported via `sys.path.insert(0, <script dir>)` in `reelpeer/server.py`, because the
  app runs under `python3 -I` (isolated mode skips the script directory).
- **Never send secrets to the browser:** configured Stremio addon URLs, Torznab API keys, TMDB
  keys, and profile PIN hashes stay server-side only (`state.settings()` returns `url_set` +
  `url_masked`, `apikey_set`, and `tmdb_key_set` booleans; user routes return `has_pin` only;
  saving an empty URL/key keeps the existing secret).
- **XSS & URL safety:** untrusted text (titles, plots, indexer names) goes into the DOM via
  `textContent` (`el()` helper), never `innerHTML`. Image URLs pass `safeImg()` (`https:` only).
  State-changing `POST` endpoints enforce `Content-Type: application/json`.
- **Feature gating:** new UI features requiring server support are gated with `has("<feature>")`
  against `/api/config.features` so older servers degrade cleanly.
- **Per-profile privacy:** personal state (search history, active streams, progress, watchlist,
  playback prefs) is keyed by the caller's profile from `self.need()`. Admin routes use
  `self.need(admin=True)`. Shared streams only remove the caller on Stop unless they are the last
  owner (or an admin).
- **Tests:** add pure-logic unit tests in `tests/test_core.py` for new parsing, matching, scoring,
  filtering, or state/settings behaviour.
- **Compose files stay format 2.4** (no top-level `name:`) so legacy `docker-compose 1.x` on small
  ARM boards can parse them. Use `${CONTAINER_PREFIX:-reelpeer}` for `container_name` (never
  `COMPOSE_PROJECT_NAME`, which Compose v2 defaults to the compose file's parent directory name
  such as `deploy`).
- **User-facing copy:** plain, short, sentence case; no torrent site names.

## Gotchas

- `/api/play` accepts a magnet **or** an `http(s)` `.torrent` URL; the infohash is only known after
  the engine fetches metadata. On TorrServer, `file_stats` is sorted by path (1-based, not raw
  metainfo order), so clients also pass a `file` filename hint and `pick_video()` matches by
  filename/episode rather than trusting raw `file_idx`.
- TorrServer's `/stream` handler calls `url.QueryUnescape` twice on `?link=`; `engine.py`
  pre-quotes once so `+`, `%`, and `&` inside magnets/URLs survive verbatim.
- TorrServer `_ensure_configured()` skips `POST /settings {"action":"set"}` when active `BTSets`
  already match, avoiding BT listen-port rebind errors on restart.
- Embedded MKV subtitles use single-pass dual-output `ffmpeg` in `hls.remux_cmd()` (fMP4 on
  `pipe:1` + flushed WebVTT sidecar polled via `GET /api/sublive?sid=&off=`), keeping local
  uploaded cues (`localCues`) separate from embedded cues (`embCues`).
- Safari needs `Range` + `206` answers for the 2-byte probe; the stream proxy forwards engine
  headers including `HEAD`.
- `navigator.clipboard` only exists in secure contexts (HTTPS/localhost); the UI falls back to
  `execCommand('copy')` and a manual-copy box for plain `http://<lan-ip>`.
- On small ARM boards: Docker `HEALTHCHECK` uses busybox `wget` (not Python) and stdlib `.pyc` is
  precompiled in `Dockerfile`; full-speed hashing stalls playback, hence `deploy/docker-compose.limits.yml`.
- Cinemeta/Kitsu text can contain HTML entities; `catalog._t()` unescapes them.

## CI & Releases

- `main` is protected by GitHub rulesets (no force-push/deletion; PR + `Tests & Smoke Build`
  required for non-admins). Published `v*` tags cannot be deleted or overwritten.
- Semantic versioning: add a `## [x.y.z] - YYYY-MM-DD` section to `CHANGELOG.md`, then run
  `./deploy/release.sh x.y.z` (updates `VERSION`, commits, tags `vX.Y.Z`, pushes, and creates the
  GitHub Release). Pushing the `v*` tag automatically triggers `.github/workflows/docker.yml` to
  build and push multi-arch (`linux/amd64`, `linux/arm64`, `linux/arm/v7`) `:latest` and `:lite`
  images to `ghcr.io/reelpeer/reelpeer`.
