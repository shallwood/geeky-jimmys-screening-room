# Public changelog

This log summarizes repository milestones. Commit references identify source snapshots. No numbered release is implied.

## Unreleased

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
