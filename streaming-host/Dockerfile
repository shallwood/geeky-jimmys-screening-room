FROM python:3.13-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg i965-va-driver && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY private_screenings.py gpu_monitor.py clean_titles.py media_info.py opensubtitles_api.py caption_writer.py telemetry.py manifest.webmanifest install.js sw.js app-180.png app-192.png app-512.png worker_https.py subtitles.py workers.py history.py prepare.py catalogue.py booth.py screening.py engine.py watch.html party.html join.html ./
RUN printf '%s\n' '#!/bin/sh' 'exec python -B /app/screening.py "$@"' > /usr/local/bin/screening && chmod 755 /usr/local/bin/screening
RUN mkdir -p /booth-cache /caption-ipc && chown 1000:1000 /booth-cache /caption-ipc
USER 1000:1000
CMD ["screening", "serve"]
