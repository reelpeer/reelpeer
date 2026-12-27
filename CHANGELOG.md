# Changelog

All notable changes to Reelpeer. Versions follow [Semantic Versioning](https://semver.org/):
MAJOR for breaking changes, MINOR for new features, PATCH for fixes.

## [1.0.3] - 2026-12-27

### Mobile & UI Responsiveness
- Replaced full DOM teardown on tab switches with **keep-alive tab panes** (`Home`, `Movies`,
  `TV shows`, `Anime`, `Search`), preserving decoded poster bitmaps and exact scroll positions
  across tab switches and `← Back` navigation with zero refresh flicker.
- Added synchronous `history.pushState` routing, an iOS standalone Home Screen WebClip fast-tap
  handler (`touchstart`/`touchend`), `:active` press feedback, eager above-the-fold poster loading,
  and instant Hero card previews when tapping a title before `/api/meta` finishes loading.
- Removed `scroll-snap-type` on horizontal poster rows to eliminate iOS gesture contention.

### Docker & Compliance
- Attached SPDX **SBOM** attestations (`sbom: true`) to published multi-arch GHCR images and
  clarified Alpine FFmpeg's `GPL-3.0-or-later` notice with a link to Alpine `aports`.

## [1.0.2] - 2026-12-27

### UI & Performance
- Eliminated skeleton and empty-dropdown flashes when switching tabs or revisiting titles:
  normalized page-0 catalogue URLs (omitting `&skip=0`) so Home and Browse share the same cache,
  added synchronous cache painting (`catPeek`) for Home rows, Browse lists/searches, and Title
  pages, hid the genre dropdown until options load, and prefetched `/api/options` in the background.
- Added stale-while-revalidate caching for **Continue watching** and **My watchlist** on Home so
  returning to Home renders immediately with zero layout jump and only repaints when data changes.

## [1.0.1] - 2026-12-27

### Mobile & PWA Polish
- Fixed the `Reelpeer` header link getting a focus highlight ring on iOS Safari when navigating to
  `#home` (renamed colliding `id="home"` to `id="brand"`).
- Reduced iPhone Safari / Home Screen shortcut cold-start and scroll lag: parallelized boot API
  requests, added a 5-minute in-memory catalogue cache, lazy-loaded below-the-fold Home rows via
  `IntersectionObserver`, added `decoding="async"` on posters, switched skeletons to GPU-composited
  opacity pulses, and applied `touch-action: manipulation` across links and controls.

### Docker & CI
- Published multi-arch (`linux/amd64`, `linux/arm64`, `linux/arm/v7`) prebuilt images to
  `ghcr.io/reelpeer/reelpeer` (`:latest` with FFmpeg and `:lite` without FFmpeg) via GitHub Actions.
- Updated `docker-compose.yml` and `deploy/docker-compose.rqbit.yml` to pull prebuilt GHCR images
  directly with clean `container_name` defaults (`reelpeer`, `reelpeer-torrserver`,
  `reelpeer-rqbit`, overridable via `CONTAINER_PREFIX`); moved source builds to
  `deploy/docker-compose.build.yml`.
- Added GitHub Actions CI (`Tests & Smoke Build`) and consolidated agent instructions into
  `AGENTS.md` with `CLAUDE.md` and `GEMINI.md` shims.

## [1.0.0] - 2026-12-27

Initial 1.0.0 release.

### Browse & Discover
- Home screen with **Continue watching** (including automatic **Up next** for finished episodes),
  **My watchlist**, and curated rows for movies, TV shows, and anime.
- Movies, TV shows, and Anime tabs with categories, genres, per-tab search, infinite scroll, and
  four thumbnail styles (grid, large, list, wide).
- Title pages with plot, rating, age certification badges, cast, director, and trailer; seasons
  and episodes with watched and progress indicators.
- Built-in Cinemeta (movies/TV) and Kitsu (anime) catalogues, plus optional user-supplied **TMDB**
  API key / v4 Read Access Token support (stored server-side only, with a Test button).

### Sources (Bring Your Own)
- Ships zero hardcoded torrent sites. Add any number of Torznab feeds (Jackett, Prowlarr) in
  Settings with a Test button (API keys are never sent back to the browser), or load an optional
  local plugin via `SOURCES_PLUGIN`.
- Progressive live SSE search results (`/api/search/live`, `/api/streams/live`), 5-minute result
  caching, IMDb/Kitsu ID lookups merged by infohash, and magnet + `.torrent` URL support.

### Streaming & Playback
- **TorrServer** RAM ring-buffer streaming engine by default (`ghcr.io/yourok/torrserver:MatriX.153`,
  multi-arch including `linux/arm/v7`, zero video files written to disk), with optional disk-backed
  **rqbit** (`docker-compose.rqbit.yml`).
- Unified custom HTML5 desktop video player with full-length scrub bar, keyboard shortcuts
  (`Space`/`K`, `←`/`→`, `M`, `T` maximize, `F` fullscreen), on-the-fly fragmented-MP4 audio remux
  (`/remux/...`, video copy + EAC3/AC3/DTS → AAC stereo), and fast `-ss` input-level seek/resume.
- In-player **Subtitles & Audio track picker**: single-pass embedded MKV/MP4 audio & text subtitle
  selection (`/api/media`, `/api/sublive`), local `.srt`/`.vtt` upload with timing sync nudge, and
  Safari/iOS on-the-fly HLS with optional WebVTT subtitles.
- One-tap **Auto-play** scoring with Resume, **Next Episode** + 10-second auto-advance popup,
  pre-buffering, nested season-pack file picker (`/api/files`, `/api/switch`), Open in VLC, and
  compact Now Streaming drawer.

### Profiles & Household
- Multi-profile "Who's watching?" screen with per-profile search history, active streams,
  Continue watching, watchlist, and playback preferences (`POST /api/prefs`).
- Optional 4–8 digit profile PIN with a 3×4 numeric keypad (PBKDF2-SHA256 hash + cookie version
  invalidation) and Kids/Teen age limits.

### Deployment & Security
- Standard-library-only Python 3.8+ server with Alpine Docker image (`WITH_FFMPEG=1` or `0`),
  Docker Compose format 2.4 (`docker-compose.yml`, `docker-compose.limits.yml`,
  `docker-compose.rqbit.yml`), and systemd user units.
- `HttpOnly` session cookies, `Content-Type: application/json` CSRF enforcement on `POST` routes,
  `X-Forwarded-Proto: https` reverse-proxy support, and **AGPL-3.0** license.

[1.0.3]: ../../compare/v1.0.2...v1.0.3
[1.0.2]: ../../compare/v1.0.1...v1.0.2
[1.0.1]: ../../compare/v1.0.0...v1.0.1
[1.0.0]: ../../releases/tag/v1.0.0
