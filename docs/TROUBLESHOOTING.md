# Troubleshooting

Start in streaming-console. Run `sh booth ps -a` and inspect the affected service’s logs. Avoid posting raw output.

| Symptom | First checks |
| --- | --- |
| Proxy returns 502 | Check that both services are running. Test the two loopback endpoints below. Confirm the proxy can reach the Docker host. |
| Console rejects sign-in | Compare CONSOLE_ORIGIN with the exact browser origin. Retrieve the current key privately after a restart. |
| Join code fails | Verify a room exists and use its current six digits. End Session invalidates older links. Repeated failed attempts can temporarily limit joins. |
| Video will not play | Try a short H.264/AAC MP4. Check media readiness, available disk space, browser autoplay and proxy handling of byte ranges. |
| A title is missing | Check the Linux mount, permissions for UID 1000 and selected overlay. Finish copying the file, then rescan the catalogue. |
| Quality appears stuck | Check worker assignment and stage. The original feed stays active until the smaller file passes validation. Check source and temporary disk space. |
| Mac is offline | Check power, private network reachability and the worker log. After a certificate change, verify the booth identity before pairing again. |
| Subtitles unavailable | Check the exact basename, language tag and text format. Inspect provider results, quota and writer permissions. A search can succeed with no matching track. |
| GPU unavailable | Verify /dev/dri/renderD128 and run `sh booth gpu-test`. Hardware support varies by driver and codec. |
| Low disk space | Run `sh booth disk-usage`. Check both root and media storage. Review incomplete jobs and unwatched copies before removing anything. |

## Local checks

```sh
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:9390/join
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:9400/
sh booth logs --tail 50 screening-stream
```

Expect HTTP 200 for both pages at the default ports. If local pages work, check DNS, proxy targets, HTTPS certificates and origin settings. A working page still requires a separate playback test.

On a Mac, inspect `~/Library/Logs/ScreeningWorker.log`. A sleeping worker can resume if the assignment is still valid. If the booth has reassigned it, the original worker should stop its stale copy.

See [operations](OPERATIONS.md) before restarting services or changing storage.
