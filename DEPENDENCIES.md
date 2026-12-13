# Runtime components

The application uses Python standard library modules and browser APIs. No pip or npm installation is needed. Docker builds fetch upstream images and distribution packages. No third-party binaries are checked into this repository.

| Component | Use | Licence considerations |
| --- | --- | --- |
| Python 3.13 slim and Debian packages | Container runtime | Python Software Foundation licence and individual Debian package terms |
| FFmpeg and FFprobe | Inspection, remux and conversion | Build-dependent LGPL or GPL terms. Check ffmpeg -L and ffmpeg -buildconf, especially for libx264. |
| OpenSSL | Internal certificate generation | Check the installed version and distribution copyright files. |
| Intel i965 VA-API driver | Optional hardware acceleration | Review the installed package copyright and device support. |
| Apple VideoToolbox | Optional local Mac conversion | System framework supplied by macOS, never bundled here. |

This inventory covers source distribution. Before distributing built images, check the actual package versions and licences under /usr/share/doc, source availability requirements and applicable codec rights. Keep private media and provider assets out of distributions.
