# Geeky Jimmy’s Screening Room

A self-hosted watch party for your own media. One booth keeps time. Each guest can pause locally and rejoin the shared position. The management console scans movies and TV, prepares compatible files, manages a queue and reports playback activity.

## Requirements

**Linux and Docker Engine with Compose v2 or newer** run the booth and console. Provide readable media storage and two HTTPS origins. Guests use a browser. A GPU, Mac workers and online subtitle services are optional.

Start with [installation](docs/INSTALLATION.md) and [the user guide](docs/USER-GUIDE.md).

## Documentation

- [Working on Screening Room](AGENTS.md)
- [Screening Room architecture](ARCHITECTURE.md)
- [Install on Linux](docs/INSTALLATION.md)
- [Configuration reference](docs/CONFIGURATION.md)
- [Security and privacy](SECURITY.md)
- [Public changelog](CHANGELOG.md)
- [Run a screening](docs/USER-GUIDE.md)
- [Operations and recovery](docs/OPERATIONS.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Hardware and capacity](docs/HARDWARE.md)
- [Roadmap](docs/ROADMAP.md)
- [Mac worker](remote-worker/README.md) and [HTTPS pairing](streaming-host/HTTPS-WORKERS.md)
- [Contributing](CONTRIBUTING.md), [dependencies](DEPENDENCIES.md) and [licence](LICENSE)

## Project folders

| Folder | Purpose |
| --- | --- |
| [streaming-host](streaming-host/) | Digital projection booth, media preparation and playback |
| [streaming-console](streaming-console/) | Management console and Compose launcher |
| [remote-worker](remote-worker/) | Standalone macOS conversion worker, including installer and shared modules |

See [HTTPS worker setup](streaming-host/HTTPS-WORKERS.md) to pair each Mac. The Mac only needs the remote-worker directory for HTTPS operation.

## Install on Linux

Use a recent Docker Engine with Compose v2 or newer, a reverse proxy on the same host and two HTTPS origins. Start with a small H.264/AAC MP4 you have permission to share. No movies, keys or subtitles are included.

1. From the repository root, run the following once.

```sh
mkdir -p streaming-workers streaming-rendered
cp -n streaming-host/.env.example streaming-host/.env
```

2. Edit streaming-host/.env. Set MEDIA_DIR to an absolute directory readable by UID 1000, MEDIA_FILE to an existing relative file inside it, TITLE to its display name, PUBLIC_URL to the stream HTTPS origin and CONSOLE_ORIGIN to the management HTTPS origin. Omit trailing slashes. The entire media directory is indexed. Use dedicated directories. Keep the worker folder private and writable by UID 1000 if using workers.

3. Forward the stream origin to http://127.0.0.1:9390 and the console origin to http://127.0.0.1:9400. Preserve range requests, disable caching and redact paths in proxy logs. Restrict the console to trusted operators. Keep ports 9391 and 9443 private. Review your provider's video delivery terms.

4. Start both services from streaming-console. Set optional TV_DIR and SMB_MOVIES_DIR in the shell before running the wrapper for extra read-only libraries. Use the same exports on every deployment. Set BOOTH_GPU=off to skip automatic Intel device mapping.

```sh
cd streaming-console
sh booth config -q
sh booth up -d --build
sh booth ps -a
sh booth exec -T screening-console cat /tmp/login-key
```

The key initializer exits after creating certificates. Sign in to the management origin with the private key printed above. Restarting the console rotates it. Select a title in Catalogue, then open the guest link in another browser or enter the six-digit code at /join on the stream origin. Check pause, resume and late joining. Browser autoplay may require a tap.

## Operations

Stop clears playback and the queue. End Session also revokes room access. Room credentials and playback history persist in the booth-cache volume. Protect it and its backups. Rebuilding interrupts playback. Use Play history to resume. Avoid down -v unless intentionally deleting persistent data. Monitor disk space for prepared media. Troubleshoot with sh booth logs --tail 50 screening-stream and sh booth ps -a. Never publish raw logs.

Optional Mac workers use Python 3.11+ and FFmpeg. For the alternative SMB workflow, provide a trusted writable shared job directory. Mount the same media trees read-only. Run python3 -B streaming-host/mac_worker.py --movies /Volumes/Movies --tv /Volumes/TV --spool /Volumes/Storage/streaming-workers with your actual paths. Review the Homebrew installation prompt before proceeding. For two movie shares, set PRIMARY_NAS and SECONDARY_NAS to the respective short SMB server names and use the default movie path.

## Architecture

The browser console forwards same-origin authenticated commands over mutual TLS to the booth. The booth holds a monotonic playback clock and serves media over HTTP range requests behind the HTTPS proxy. The player follows the clock with periodic status requests. FFprobe checks compatibility. FFmpeg copies compatible tracks or converts them on the booth or an available worker. Workers can transfer files over paired LAN HTTPS or use a shared job directory. Treat everyone with write access to that directory as trusted.

Only share media you have the rights to distribute. Anyone with a valid link or room code can join. The console shows temporary guest numbers, connection times and playback status. A reverse proxy may record network addresses. This beta does not include DRM or per-guest authentication.

See CONTRIBUTING.md for tests and DEPENDENCIES.md for runtime components.

## Licence

Application source is licensed under Apache-2.0. See LICENSE for the terms. Third-party components retain their own licences.

## Subtitles

Place Film.en.srt or Film.ur.vtt beside Film.mkv. Matching files in Subs or Subtitles also work. An untagged Film.srt uses the default language. The booth checks matching SRT, WebVTT, ASS and SSA files before embedded text streams, including MP4 timed text. Image-based tracks such as PGS require external OCR. Text is converted to WebVTT in the background. Off is the initial setting for every viewer.

In console Settings, select the default and up to three additional languages to prepare. Other local languages can be selected during playback. Each viewer chooses independently. The booth shares temporary tracks in memory and clears them on Stop, End Session or settings changes. The original files remain untouched.

Optional provider integration requires a compatible HTTPS endpoint. Leave SUBTITLE_PROVIDER empty for local-only operation. If enabled, use an endpoint without a query string, for example https://captions.example.org/track. The booth sends GET requests with title (the original filename stem) and language (two-letter code). The service should return UTF-8 WebVTT up to 2 MiB, or HTTP 404 if unavailable. Redirects are rejected. Only use a trusted service with permission to distribute its tracks. No provider account, credentials or subtitle content is supplied.
