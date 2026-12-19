# Operations and recovery

Run the commands below from streaming-console on the Linux host. Use the same environment and overlays as the initial deployment.

## Routine checks

```sh
sh booth ps -a
sh booth logs --tail 50 screening-stream
sh booth logs --tail 50 screening-console
sh booth disk-usage
```

Review logs locally. The Storage panel distinguishes the root filesystem from the prepared media cache. Running containers alone do not prove playback. Test /join, a browser range request through normal playback and a host pause followed by a guest rejoin.

## Before an update

1. Let active screenings and conversions finish. Record the current commit and queue. Room credentials and play history persist, but an in-memory queue can be lost.
2. Back up the private configuration, original media and sidecars. Take a consistent backup of booth-cache including SQLite and worker identities, plus the booth-server and booth-client certificate volumes. Stop writers or use a consistent snapshot. Protect backups like the live credentials.
3. Review changes and check that the expected media filesystems are mounted. Validate the merged Compose configuration.
4. Run `sh booth up -d --build` and check `sh booth ps -a`. A recreated console needs a fresh login. Refresh open players after player changes.
5. If worker code changed, update each Mac after its job finishes using [the worker instructions](../remote-worker/README.md). Test with a short clip.

If an update fails, keep the persistent volumes. Restore the previous compatible code and configuration under the same Compose project. Restore a matching backup if the data format changed. Verify history and room access before inviting guests. Avoid `down -v` during routine updates.

## Cache lifecycle

Unlocked 480p and 720p copies are removed at normal title completion. Unlocked main and audio copies become eligible 72 hours after completion. Each manual lock is stored beside its cached file as a .mp4.lock marker. Preserve these markers when moving the cache. Unlocking restores the original expiry time. Skipping or stopping early does not start this countdown. Unwatched preparations can accumulate. A delayed cleanup pass may leave eligible files visible until the next check. Never delete the entire booth-cache volume to recover space.

The supplied migration helper assumes Linux, an existing booth-cache volume and a separate filesystem at /mnt/storage. Inspect `migrate-cache.sh` before using it. When idle and backed up, run `sudo sh booth migrate-cache`. It stops services, moves verified managed files, updates the overlay and starts services again. Confirm the cache points to /mnt/storage/streaming-cache. Do not run this helper against a different storage layout without adapting it.

## VLC links for the current video

From streaming-console, run `sh booth --vlc` (use sudo if required). This prints a direct VLC URL and an M3U playlist without changing the queue or playback. An idle booth reports no active video.

During a watch party, opening either link starts near the current room position at a video keyframe. VLC then plays independently of pause and seek. The link is private, permits playback only and expires on stop, restart or title change. Run the command again for the next title. Up to two VLC streams can run concurrently.

## Independent VLC playback

From streaming-console, list titles and start an independent stream with an exact catalogue title. This requires an idle booth with no open watch party.

```sh
sudo sh booth exec -T screening-stream screening list
sudo sh booth exec -T screening-stream screening --stream "TITLE"
```

Open the returned `vlc` URL in VLC as a network stream or use the `playlist` URL for M3U. Local-only mode returns just `vlc`. Keep these links private. Anyone with the URL can use it while active. In this mode VLC starts from the beginning. Synchronized parties use the browser players.

## Ubuntu booth GPU readings

On a systemd host with Intel graphics, install intel-gpu-tools and confirm that sudo intel_gpu_top shows engine activity. From streaming-console, run the following once when ready to restart playback services.

```sh
sudo sh booth gpu-monitor
sudo sh booth up -d --build
```

The first command installs and starts screening-gpu.service on the host. It samples intel_gpu_top every four seconds and writes only engine percentages to /var/lib/screening-gpu/load.json. The wrapper mounts that directory read-only into the booth on rebuild. Repeat the install command after collector changes. Mac workers need no changes.

The Ubuntu card shows system CPU and machine-wide Render, Video, Blitter and RC6 where available. RC6 is time in a low-power state. Idle refers to conversion assignments. Samples expire after 15 seconds, after which the card falls back to available process counters. Check `sudo journalctl -u screening-gpu -n 20` if readings disappear. To stop collection use `sudo systemctl disable --now screening-gpu.service`.

## Audio preparation

Ubuntu starts a separate 96 kbps stereo AAC job as each queued or manually prepared title enters conversion. Both Mac workers can continue video work. The booth runs one audio job at a time and reuses completed or ongoing audio preparation when playback starts. Video playback does not wait for the audio-only file. If preparation fails, activating the title can retry it. The 480p and 720p variants remain on demand.
