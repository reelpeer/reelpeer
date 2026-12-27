# Changelog

All notable changes to Reelpeer. Versions follow [Semantic Versioning](https://semver.org/):
MAJOR for breaking changes, MINOR for new features, PATCH for fixes.

## [1.4.0] - 2026-12-28

### Added
- **Country & language browse filters (TMDB):** filter Movies and TV shows by origin country and
  original language directly in Browse (when TMDB is enabled), with optional **Default country** and
  **Default language** controls in **Settings → Catalogue (TMDB)** and relaxed vote-count thresholds
  so regional **Featured** lists stay well-populated.
- **Stremio catalog & metadata addons:** Stremio-compatible addons providing `catalog` and/or `meta`
  resources (in addition to `stream`) now appear as Browse filter chips in Movies, TV shows, and
  Anime with genre dropdowns and pagination. Custom addon title IDs resolve metadata and streams
  seamlessly, and **Test** now reports detected capabilities (`streams`, catalog count, `meta`).
- **Admin-only addon visibility:** each Stremio addon in **Settings → Sources** now has an **Admin
  profiles only** toggle that hides its catalogs, metadata, and streams from non-admin profiles.

### Improved
- **International age-rating support & Kids filtering:** TMDB maturity filtering now matches
  `certification_country` to the active browse country across major international rating boards,
  normalizes regional rating codes into Kids / Teen / Adult tiers, and filters `Romance` out of
  Kids profiles while keeping age-appropriate `Romance` available for Teen profiles.

## [1.3.1] - 2026-12-28

### Fixed
- **Auto-play quality selection (`pickBest`):** strengthened the quality-match weight (`-35` per
  tier) and capped seed saturation (`min(log2(seeds + 1), 7) * 6`) so healthy `1080p` MKV streams
  reliably beat higher-seeded `720p` MP4 streams when `1080p` is preferred, while keeping MP4 as a
  tiebreaker within the same quality and falling back to healthy `720p` if `1080p` has no seeds.

## [1.3.0] - 2026-12-27

### Added
- **Stremio-compatible stream addons:** configure any Stremio-protocol stream addon URL
  (`manifest.json`, `stremio://`, or `/configure`) in **Settings → Sources** alongside Torznab
  feeds and local plugins, with a **Test** button (reporting exact offered resources when an addon
  provides catalogs or subtitles only) and server-side secret URL masking (`url_set` + `url_masked`).
- Routes movies, TV episodes (`tt…:S:E`), and Kitsu anime by ID prefix/capabilities, parses
  `infoHash`/`magnet:`, `fileIdx`, `behaviorHints.filename`/`videoSize`, seeds, size, flags, and
  trackers, merges results by infohash, and returns a clear Search-tab hint (`IdOnlySources`) when
  only ID-based addons are enabled.

### Fixed
- Fixed **Save settings** (and profile age-limit updates) clearing the active Settings pane along
  with cached Home/Browse panes (`clearPanes("sub")`).
- Fixed Settings source subheadings using an undefined `--text` CSS variable instead of `--ink`.
- Fixed infohash merging dropping `file_idx: 0` when a secondary source supplies the first file
  index of a multi-file torrent.

## [1.2.0] - 2026-12-27

### Added
- **Profile avatars:** pick from 17 built-in illustrated SVG gradient avatars (or keep the classic
  colored initial) per profile — editable by admins in **Settings → Profiles** (including when
  creating new profiles) and by non-admin members for their own profile via `POST /api/me/avatar`.
  Shown across the header button, "Who's watching?" screen, and Settings.
- **Branded splash / loading screen:** frame-0 inline Reelpeer launch screen (`/icon-512.png`,
  wordmark, ambient glow, and shimmer bar) with in-flight catalog request deduplication so the
  Featured Spotlight paints cleanly underneath before fading out.

### Fixed
- Fixed desktop **Maximize (`T`)** player mode being capped to `1180px × 76vh` by scoping desktop
  default player size limits with `:not(.max)`.
- Fixed per-tab searches in Movies, TV shows, and Anime staying stuck after switching tabs,
  clearing the search box, pressing `Escape`, or clicking outside (`blur`).

## [1.1.0] - 2026-12-27

### Desktop Widescreen & Visual Overhaul
- **Widescreen desktop layout:** expanded `.wrap` to `max-width: 1560px` (`>= 900px`), unified the
  desktop top bar with inline navigation tabs and a frosted glass sticky header
  (`backdrop-filter: blur(18px)` on desktop, lightweight opaque on mobile), and added an inline
  `Search… /` pill in the header (pressing `/` from any view jumps straight into Search).
- **Cinematic Featured Spotlight Billboard atop Home:** full-bleed HD rotating showcase of the top
  5 popular titles with directional cinema vignette, gold rating badge, glass genre pills, synopsis,
  **▶ Watch now** + live **+ Watchlist** quick-toggle, 5-dot carousel + hover `‹`/`›` controls,
  and 9-second auto-advance (zero extra API calls).
- **Larger desktop cards & hover polish:** scaled posters (`148px`–`164px`) and Continue Watching
  cards (`264px`–`296px`) on desktop with hover zoom + glowing `▶` play overlays, centered frosted
  `▶` badges + glowing progress bars on Continue Watching, locked 2-line poster titles, and
  mouse-hover `‹`/`›` horizontal row scroll buttons.
- **Upgraded Title Hero & widescreen grids:** directional Hero backdrop vignette, floating shadowed
  poster, glass genre pills, 2-column episode lists (`>= 1100px`) with hairline watch-progress bars,
  2-column List view (`>= 1024px`), wider player modal (`1180px`), and readable `920px` Settings.
- Refreshed README screenshots (`docs/screenshots/`) to match the new widescreen and Spotlight UI.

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

[1.2.0]: ../../compare/v1.1.0...v1.2.0
[1.1.0]: ../../compare/v1.0.3...v1.1.0
[1.0.3]: ../../compare/v1.0.2...v1.0.3
[1.0.2]: ../../compare/v1.0.1...v1.0.2
[1.0.1]: ../../compare/v1.0.0...v1.0.1
[1.0.0]: ../../releases/tag/v1.0.0
