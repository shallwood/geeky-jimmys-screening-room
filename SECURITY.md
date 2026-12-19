# Security and privacy

## Access levels

| Credential | Grants | How to revoke |
| --- | --- | --- |
| Private screening link | Watch and seek one title, request captions and qualities | End that private session or wait for expiry |
| Guest link or six-digit code | Watch the room and control personal playback | End Session |
| Host viewer link | Control playback and the shared queue | End Session |
| Console key | Sign in as an operator | Restart screening-console to rotate the key and invalidate logins |
| Mac pairing credential | Accept private media jobs and return results | Run `sh booth worker-revoke NAME` from streaming-console |

Treat the complete host URL as a secret. Use the guest invitation control when sharing. Stop keeps the room open. End Session before changing audiences. Console sessions last up to eight hours. Sign out on shared devices.

## Deployment checklist

- Keep the web services on loopback behind HTTPS. Restrict the console at the proxy. Keep ports 9391 and 9443 private. Allow port 9444 only from trusted worker networks when enabled.
- Disable shared caching for media and session pages. Redact links, authorization headers, cookies, codes and filenames from logs and screenshots. Interactive builds can print the login key.
- Protect the booth-cache and certificate volumes, environment files, backups and Mac credential files. Workers receive full source files. Only pair machines you trust.
- Check permissions on every media mount. The caption writer has separate write access. It communicates through a Unix socket, with networking disabled.
- Test with synthetic media. Never commit private configurations, media, personal metadata or downloaded subtitles.

## What viewers disclose

Guests need no account. The console can display temporary viewer labels, connection time, playback state, resolution, transfer rate and bytes sent. Network intermediaries may observe addresses and traffic. A proxy terminating HTTPS can process the stream. External subtitle searches can disclose title information. Avoid promising complete anonymity.

## Reporting a problem

Contact the repository maintainer privately. Use GitHub private vulnerability reporting if enabled. Include the affected commit, deployment type, impact and a minimal reproduction using synthetic data. Remove secrets and personal information. If credentials were exposed, revoke or rotate them promptly and review relevant access records.
