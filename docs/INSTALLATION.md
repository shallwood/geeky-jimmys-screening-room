# Install on Linux

Use a Linux server with Docker Engine, Docker Compose v2 or newer, Git and a reverse proxy that can serve two HTTPS origins. A monitor, Mac worker and GPU are optional. See [hardware](HARDWARE.md).

## 1. Get the source

```sh
git clone https://github.com/shallwood/geeky-jimmys-screening-room.git
cd geeky-jimmys-screening-room
docker version
docker compose version
mkdir -p streaming-workers streaming-rendered
cp -n streaming-host/.env.example streaming-host/.env
```

Use an account allowed to run Docker. Ensure UID 1000 can read the media and traverse its parent directories. Give it write access to the private streaming-workers folder. Use a dedicated test folder for the first launch.

## 2. Configure media

Edit `streaming-host/.env`. Replace these examples with your own paths and origins. Supply an existing file. The repository does not ship a sample movie.

```dotenv
MEDIA_DIR=/srv/screening/media
MEDIA_FILE=Demo.mp4
TITLE=Demo
PUBLIC_URL=https://stream.example.org
CONSOLE_ORIGIN=https://console.example.org
LISTEN_IP=127.0.0.1
HOST_PORT=9390
```

Start with a short H.264/AAC MP4. The entire media directory is indexed. The booth reads the library through a read-only mount. By default a separate writer can create sidecars where permissions allow. Review [configuration](CONFIGURATION.md) before mounting a production library.

## 3. Route HTTPS

| External origin | Target on the Docker host |
| --- | --- |
| Stream | http://127.0.0.1:9390 |
| Console | http://127.0.0.1:9400 |

Configure DNS and TLS for both names. Preserve the browser Origin header and HTTP range requests. Disable caching and redact private paths in logs. Restrict console access to trusted operators. Keep the management and worker ports off the public proxy.

## 4. Start and verify

```sh
cd streaming-console
sh booth config -q
sh booth up -d --build
sh booth ps -a
```

Expect booth-keys to exit successfully and both screening services to run. The interactive build prints the console login key. Retrieve it again privately with `sh booth exec -T screening-console cat /tmp/login-key`.

Open the console origin, sign in, select Demo in Catalogue and start playback. Open the stream origin in another browser. It should redirect to /join. Enter the six-digit room code. Confirm that the guest can pause locally and rejoin without stopping the host. End Session and verify the old code no longer works.

Continue with [the operator guide](USER-GUIDE.md), [optional Mac workers](../streaming-host/HTTPS-WORKERS.md) or [troubleshooting](TROUBLESHOOTING.md).
