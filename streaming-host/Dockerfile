FROM python:3.13-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg i965-va-driver && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY subtitles.py workers.py history.py prepare.py catalogue.py booth.py screening.py engine.py watch.html party.html join.html ./
RUN printf '%s\n' '#!/bin/sh' 'exec python -B /app/screening.py "$@"' > /usr/local/bin/screening && chmod 755 /usr/local/bin/screening
RUN mkdir -p /booth-cache && chown 1000:1000 /booth-cache
USER 1000:1000
CMD ["screening", "serve"]
