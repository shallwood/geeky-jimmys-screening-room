# Contributing

Use a separate branch and small pull requests. Explain user-visible changes, include regression tests and report which platforms you tested. Keep guest and management privileges separated. Use synthetic fixtures only. Never submit credentials, private URLs, logs, real media, subtitle files or personal data.

Run sh test.sh at the repository root with Python 3.11+, OpenSSL, FFmpeg with libx264 and FFprobe. This creates a local five-minute synthetic test clip if absent, then runs both unittest suites. The Mac worker integration test requires macOS. Check Compose configuration with sh booth config -q from streaming-console after configuring a local environment.

Report sensitive issues privately to the maintainer before opening a public issue.
