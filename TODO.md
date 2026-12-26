# TODO

Planned work for upcoming releases:

## GitHub Actions & Container Publishing
- [ ] Add a tag-triggered (`v*`) GitHub Actions workflow (`ubuntu-latest`, Docker Buildx + QEMU) to build and push multi-arch images (`linux/amd64`, `linux/arm64`, `linux/arm/v7`) to `ghcr.io/reelpeer/reelpeer` (`WITH_FFMPEG=1`, Alpine GPL/LGPL ffmpeg).
  - Wait until the repo is public before pushing GHCR images so they stay free/unmetered (private GHCR counts toward the 500 MB free package storage cap).
- [ ] Publish a prebuilt-image `docker-compose.yml` quickstart so users can run `reelpeer` + `torrserver` with `docker compose up -d` (no local build needed).
- [ ] Add a PR/push CI workflow running `py_compile`, `unittest`, and JS syntax checks.

## Public Launch Prep
- [x] Add screenshots/GIFs to `README.md` (`python3 scripts/screenshots.py`).
- [ ] Add GitHub issue templates and contributing guide.
- [ ] Flip `reelpeer/reelpeer` to public once ready.
