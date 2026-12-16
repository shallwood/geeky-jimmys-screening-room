# Mac conversion worker

Copy this folder to each Mac. Use Python 3.11 or later and FFmpeg with ffprobe. The installer can offer to install FFmpeg through Homebrew.

Pair a different worker name on the booth for each Mac. See [HTTPS setup](../streaming-host/HTTPS-WORKERS.md). From this folder on the Mac, replace the example IP with your booth's private address.

```sh
python3 -B worker_service.py install --https https://192.168.1.10:9444
python3 -B worker_service.py status
```

Enter the pairing key at the private prompt. Keep the generated credentials on that Mac. To update an existing installation after current work finishes, run `python3 -B worker_service.py install` from this folder.

## Maintaining the copy

Edit the source in streaming-host. From the repository root, run `python3 sync-worker.py` before staging changes. The installer’s FILES list determines which Python modules are copied. Run `python3 sync-worker.py --check` to detect differences.
