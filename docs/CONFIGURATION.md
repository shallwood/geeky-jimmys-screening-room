# Configuration reference

The launcher runs from streaming-console and reads the booth’s Compose files. Set persistent Compose values in `streaming-host/.env`. Shell switches used by the wrapper must also be present in the environment of the command that runs it. Repeat the same settings for maintenance commands.

## Base settings

| Variable | Meaning |
| --- | --- |
| MEDIA_DIR | Absolute host directory mounted at /media |
| MEDIA_FILE | Existing file relative to MEDIA_DIR |
| TITLE | Display title for the initial selection |
| PUBLIC_URL | HTTPS stream origin without a trailing slash |
| CONSOLE_ORIGIN | Exact HTTPS console origin without a trailing slash |
| LISTEN_IP, HOST_PORT | Stream binding, normally 127.0.0.1 and 9390 |
| LOCAL_URL | Optional local origin for independent playback |
| MEDIA_CATALOG | Optional JSON map of display titles to relative paths |
| BOOTH_FAST_START | Defaults to 1. Eligible remux jobs can start with an opening clip |
| WORKER_IP | Stable private IPv4 address of the Linux host. Enables the HTTPS worker overlay on 9444 |
| BOOTH_STORAGE_CACHE | Set to 1 in .env after configuring the separate media cache. See [operations](OPERATIONS.md) |

## Optional mounts and hardware

Export TV_DIR and SMB_MOVIES_DIR in the shell for additional libraries. SMB_TV_DIR can be exported or set in .env. Each points to a directory already mounted on Linux. The wrapper also checks common paths under /mnt/media. Set SMB_MOVIES_DIR=off to suppress its automatic selection. Check the selected library roots before launching.

```sh
export TV_DIR=/srv/screening/tv
export SMB_MOVIES_DIR=/srv/nas/movies
export SMB_TV_DIR=/srv/nas/tv
sh booth config -q
```

The wrapper detects /dev/dri/renderD128. Export BOOTH_GPU=off to skip automatic Intel mapping. Test the configured device with `sh booth gpu-test` after launch.

## Captions and metadata

Keep provider credentials outside Git in `/etc/screening-room/secrets.env`. Limit access to the deployment account. The wrapper loads this file if present. Do not paste resolved Compose output into support requests.

- OPENSUBTITLES_API_KEY enables OpenSubtitles lookup. OPENSUBTITLES_USERNAME and OPENSUBTITLES_PASSWORD enable account login when supplied together.
- SUBTITLE_PROVIDER selects a custom HTTPS WebVTT service in preference to OpenSubtitles. See the [provider contract](../README.md#subtitles).
- The wrapper enables the captions profile by default. Export BOOTH_WRITE_NFO=0 and leave provider settings unset to omit the writer on a fresh deployment. A configured provider can also enable the profile. Check running services after changing profiles.

The writer needs permission to create files in media directories. For strict read-only operation enforce read-only access on the underlying library. Browser playback does not require provider credentials.

## Additional media locations

The console imports the configured movie and TV mounts and stores changes in the booth history database. Mounts stay under the server operator’s control. Settings can select directories inside those mounts, without granting the console access to Docker or arbitrary host paths.

For another set of folders, mount the media on Linux under a dedicated directory such as `/mnt/media/libraries`. The booth wrapper detects that directory or accepts an absolute `LIBRARY_DIR` in the host .env file. Use separate, non-overlapping mounts. Only include media that the booth is allowed to serve. The booth mounts the directory at `/libraries` read-only. When enabled, the caption writer also mounts it for sidecar creation. Recreate services after adding or changing a host mount, then select the desired subfolders in Settings. The additional mount is available for selection but is not scanned by default. HTTPS workers receive files from the booth. Legacy shared-folder workers need their own path mapping or the booth will process the new source locally.

## Optional Mailjet invitations

Set MAILJET_API_KEY, MAILJET_SECRET_KEY and MAILJET_FROM_EMAIL in the operator secrets file at /etc/screening-room/secrets.env. Use a verified sender address. The Compose overlay also accepts MJ_APIKEY_PUBLIC, MJ_APIKEY_PRIVATE and MAILJET_FROM respectively, plus MAILJET_API_SECRET as a secret alias. Recreate the booth after changes. The console checks whether values are present. Check delivery with a test recipient.

An invitation sends a private bearer URL to Mailjet after preparation succeeds. Anyone holding it can play that title. The booth stores the address and link in its private database until session deletion. A failed or uncertain delivery is not automatically retried. Copy the link from the console instead.
