# Reelpeer web app. The torrent engine runs in its own container (TorrServer by default, or rqbit);
# see docker-compose.yml / deploy/docker-compose.rqbit.yml.
FROM python:3.12-alpine
ARG VERSION=dev
LABEL org.opencontainers.image.title="Reelpeer" \
      org.opencontainers.image.description="Self-hosted web app to browse, search and stream torrents" \
      org.opencontainers.image.url="https://github.com/reelpeer/reelpeer" \
      org.opencontainers.image.source="https://github.com/reelpeer/reelpeer" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

# ffmpeg/ffprobe: desktop fMP4 audio remux, embedded subtitle extraction, and Safari MKV -> HLS
# (--build-arg WITH_FFMPEG=0 gives a ~75 MB lite image instead of ~260 MB)
ARG WITH_FFMPEG=1
RUN if [ "$WITH_FFMPEG" = "1" ]; then \
      apk add --no-cache ffmpeg; \
    fi

# unprivileged user; /data holds settings/watchlist/progress, /downloads is used only in rqbit mode
RUN adduser -D -u 1000 reelpeer && mkdir -p /app /data /downloads && chown reelpeer:reelpeer /data
WORKDIR /app
COPY VERSION ./
COPY reelpeer/ ./reelpeer/
COPY web/ ./web/
# The official image ships no .pyc for the standard library and the app user can't write them, so every
# python start recompiles imports: seconds on small ARM boards. Precompile once at build time.
RUN python -m compileall -q /usr/local/lib/python3.12 /app/reelpeer

ENV PORT=8772 \
    LISTEN=0.0.0.0 \
    ENGINE=torrserver \
    ENGINE_URL=http://torrserver:8090 \
    DOWNLOAD_DIR=/downloads \
    STATE_FILE=/data/state.json \
    HLS_DIR=/tmp/reelpeer-hls \
    RESERVE_GB=1 \
    PYTHONUNBUFFERED=1

USER reelpeer
EXPOSE 8772
VOLUME ["/data"]
# busybox wget, not a new python process: cheap enough for slow boards
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD wget -q -T 4 -O /dev/null "http://127.0.0.1:${PORT}/api/config" || exit 1
CMD ["python3", "-I", "/app/reelpeer/server.py"]
