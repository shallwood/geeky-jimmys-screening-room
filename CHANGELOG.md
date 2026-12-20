# Public changelog

This log summarizes repository milestones. Commit references identify source snapshots. No numbered release is implied.

## Unreleased

- Each library reads its own .screeningignore on every scan. Edit file, folder or word rules to hide samples and other extras. Display title overrides keep original filenames intact.

- Catalogue entries show Last played in the browser’s local time zone when watch-party history exists. Shows and collections display the most recent play among their listed titles.

- Media checks and converted video resolutions now survive restarts and rebuilds that retain the booth database. Library scans reuse checks for unchanged files and clear stale entries. Removing a converted copy preserves the original’s media details.

- Use Prepare on a movie or episode, or Prepare season, to convert titles in the background without adding them to playback. Private screenings get first choice of workers, followed by the two upcoming playback slots. Background jobs use spare capacity and show separate progress in the console.

- Cached movies added to an active room now join the playback queue in selection order without waiting for an ongoing conversion. Missing copies stay in the preparation queue.

- Waiting private screenings get priority on the next compatible worker. Running jobs finish normally and the watch party continues on available workers. A new series can start on an available worker while a private movie converts. Requests for the same title share the completed file. The console shows private conversion progress separately.

- Storage identifies cached videos associated with a Quiet Light session. The brightness filter stays in the private player.

- Added catalogue jumps across pages for numbers, symbols and A–Z. Unavailable initials are greyed out.

- Added independent private screenings with resumable links, optional Mailjet invitations, Quiet Light, captions and selectable quality.

- Added library location settings with automatic mount import, folder browsing, separate movie and TV locations, and scan validation before saving.

- Added persistent per-file cache locks for manual deletion, immediate low-resolution cleanup and the 72-hour sweep.

- Added searchable Storage groups by movie collection and TV season, collapsed by default, with file sizes, measured dimensions and protected per-copy deletion.

- Show on-demand and parallel conversions in the activity summary and update mobile console rows in place during polling.

- Ubuntu prepares 96 kbps stereo AAC audio-only copies alongside main and ahead-of-queue video conversions.

- Reserved space for the iPad fullscreen close control and added Picture in Picture for supported host and guest browsers.

- Grouped host and guest actions inside playback above Storage. Added optional Intel engine readings to the Ubuntu booth worker card.

- Added `sh booth --vlc` to print playback links for an active party or independent stream. Browser players no longer offer VLC controls.

- Added contributor instructions, architecture, deployment, security, user, maintenance, troubleshooting, hardware and roadmap documentation.

## 2a0cf45 — Console and remote workers

- Added a standalone Mac worker copy and a verification script for shared modules.
- Added LAN HTTPS transfers, worker capacity checks, parallel preparation and recovery after a missed heartbeat.
- Added per-viewer quality selection, 96 kbps audio-only preparation and on-demand lower resolutions.
- Added host and guest traffic measurements, persistent console controls, storage reporting and cache cleanup.
- Expanded library, metadata, subtitle and browser player support.

## 09cf147 — Subtitles

- Added multilingual WebVTT playback, local track preparation and an optional HTTPS provider.

## 25e3983 — Initial application

- Added the streaming booth, management console, worker code, documentation and tests.
