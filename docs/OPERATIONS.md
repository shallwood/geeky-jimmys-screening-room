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

480p and 720p copies are removed at normal title completion. High and audio copies become eligible 72 hours after completion. Skipping or stopping early does not start this countdown. Unwatched preparations can accumulate. A delayed cleanup pass may leave eligible files visible until the next check. Never delete the entire booth-cache volume to recover space.

The supplied migration helper assumes Linux, an existing booth-cache volume and a separate filesystem at /mnt/storage. Inspect `migrate-cache.sh` before using it. When idle and backed up, run `sudo sh booth migrate-cache`. It stops services, moves verified managed files, updates the overlay and starts services again. Confirm the cache points to /mnt/storage/streaming-cache. Do not run this helper against a different storage layout without adapting it.
