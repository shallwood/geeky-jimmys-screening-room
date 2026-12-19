# Screening Room architecture

The Linux booth owns one shared playback clock. Browsers fetch media independently and periodically align to that clock. A Mac can leave the network without taking an already prepared screening offline.

```mermaid
flowchart LR
  V[Host and guest browsers] -->|HTTPS| P[Reverse proxy]
  O[Operator browser] -->|HTTPS| P
  P -->|Stream 9390| B[Booth]
  P -->|Console 9400| C[Console]
  C -->|Mutual TLS 9443| B
  M[Mac workers] -->|LAN HTTPS 9444| B
  B -->|Read| L[Media library]
  B --> D[History and cache]
  B -->|Sidecar requests| W[Caption writer]
  W -->|NFO and SRT| L
```

## Services and trust

| Component | Responsibility |
| --- | --- |
| booth-keys | One-shot certificate initializer for the internal control channel |
| screening-console | Authenticates operators, serves the dashboard and forwards management requests |
| screening-stream | Hosts the catalogue, queue, room, byte-range media, subtitle tracks and worker assignments |
| caption-writer | Optional network-isolated service with writable library mounts and a shared IPC volume |
| remote-worker | Optional macOS process that polls for jobs and returns prepared files |

Only the two browser origins belong on the public proxy. The Mac initiates connections to the private booth endpoint. See [security](SECURITY.md).

## One playback request

1. Catalogue scanning finds media. A separate inspection pass uses FFprobe to identify stream compatibility.
2. The booth uses compatible MP4 directly, remuxes compatible tracks, or converts the streams that need work. Compatible 4K video stays intact. Newly encoded High video fits within 1920 × 1080.
3. The scheduler can offer a second title to a spare Mac. Only the ordered queue advances playback. A worker downloads its input, processes it locally, then uploads the result for validation.
4. The player fetches MP4 ranges and polls room status. A host can seek or pause everyone. A locally paused viewer rejoins at the current room position.
5. Audio-only preparation targets 96 kbps AAC. Requested 720p and 480p copies are shared per source and quality. Auto can step down during sustained buffering. This is whole-file preparation, so switching may take time.
6. Text captions are served as WebVTT. Client choices are independent. Downloaded sidecars remain with the original when the writer succeeds.

## Persistence and failure boundaries

SQLite history and room credentials live in booth-cache. A restart can interrupt playback and lose the in-memory queue. The operator can resume a saved title. End Session revokes room access. Console authentication is separate and resets on console restart.

The cache key includes source path, size and modification time. Completed titles lose their 480p and 720p copies immediately. High and audio copies become eligible after 72 hours. A periodic pass checks history and protects active work. See [storage and recovery](docs/OPERATIONS.md) and [worker recovery](streaming-host/HTTPS-WORKERS.md).

## Private screenings

The booth stores two independent viewer positions and bearer links in SQLite. Each title uses the shared manual preparation lane and audio queue. The private player reports its position every two seconds and on playback changes. A ten-second heartbeat timeout marks it disconnected. A restart revalidates catalogue fingerprints and media before serving saved links. The main room clock and queue remain separate.
