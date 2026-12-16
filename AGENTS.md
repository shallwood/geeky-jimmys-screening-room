# Working on Screening Room

Read [the architecture](ARCHITECTURE.md), [contribution guide](CONTRIBUTING.md) and [security notes](SECURITY.md) before changing the relevant component. This is a Linux Docker Compose application with optional Mac workers.

## Where to edit

- Change the room clock, media routes and player in `streaming-host/screening.py` and `party.html`. Check `booth.py` for management actions and telemetry.
- Change conversion and scheduling in `streaming-host/prepare.py` and `workers.py`. The HTTPS server and Mac client live in `worker_https.py` and `https_client.py`.
- Change the console in `streaming-console/`. The `booth` shell wrapper selects Compose overlays. Keep Dockerfile COPY lists and build allowlists in sync with new runtime files.
- Edit worker modules in streaming-host. Run `python3 sync-worker.py` and review the corresponding remote-worker changes. The installer’s FILES list controls the export.

## Behaviour to preserve

1. The booth owns playback position. A personal pause never changes the room clock. Maintain separate guest, host and operator permissions.
2. Resolve media from trusted catalogue entries. Never accept arbitrary filesystem paths from a viewer. Keep originals intact and restrict expiry to generated cache files.
3. Keep playback order independent of conversion completion order. Test duplicate requests, cancellation, disconnected workers and late results.
4. Keep credentials, local configuration, customer media, logs and personal hostnames out of examples and tests. Use synthetic clips and temporary directories.

## Before submitting

Run from the repository root in a development checkout.

```sh
python3 sync-worker.py --check
sh test.sh
git diff --check
git diff --cached --check
```

For deployment changes, validate with `cd streaming-console && sh booth config -q` using a test configuration. For viewer changes, exercise a host and a guest in separate browser sessions, including pause, rejoin, seek and a queue transition. Record what was tested and any hardware or browser gaps. Update the relevant guide and public changelog. Do not restart a live screening as part of testing.
