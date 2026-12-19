import http.client
import json
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import engine
from screening import Handler, Session


def request(session, path, method="GET", management=False, body=b"", key="", byte_range="", location=False, subtitle=False, quality=False, viewer=""):
    client, peer = socket.socketpair()
    server = SimpleNamespace(session=session, management=management)

    def handle():
        with peer:
            Handler(peer, ("127.0.0.1", 1), server)

    worker = threading.Thread(target=handle)
    worker.start()
    with client:
        client.settimeout(10)
        extra = f"Range: bytes={byte_range}\r\n" if byte_range else ""
        if viewer:
            extra += f"X-Guest: {viewer}\r\nX-Playback: Playing\r\nX-Video-Height: 720\r\n"
        if quality:
            extra += "X-Quality: 1\r\n"
        if subtitle:
            extra += "X-Subtitle: 1\r\n"
        client.sendall((f"{method} {path} HTTP/1.0\r\nAuthorization: Bearer {key}\r\n"
                        f"{extra}Content-Length: {len(body)}\r\n\r\n").encode() + body)
        r = http.client.HTTPResponse(client, method=method)
        r.begin()
        data = r.read()
    worker.join()
    return r.status, r.getheader("Location") if location else data


class Host(unittest.TestCase):
    def test_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp, "clip.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=640x360:rate=24", "-f", "lavfi", "-i",
                            "sine=frequency=440", "-t", "3", "-c:v", "libx264",
                            "-c:a", "aac", str(file)], check=True)
            with self.assertRaises(ValueError):
                engine.source(tmp, "..")
            s = Session("Clip", engine.source(tmp, file.name), "https://example.invalid",
                        "http://localhost:9390")
            payload = b'{"action":"stream","title":"Clip"}'
            self.assertEqual(request(s, "/command", "POST", False, payload, s.admin)[0], 404)
            self.assertEqual(request(s, "/command", "POST", True, payload)[0], 403)
            code, raw = request(s, "/command", "POST", True, payload, s.admin)
            self.assertEqual(code, 200)
            link = urlsplit(json.loads(raw)["vlc"]).path
            self.assertEqual(s.command("stream", "Clip")[0], 409)
            self.assertEqual(request(s, link, "HEAD")[0], 200)
            self.assertEqual(request(s, "/fake/movie.ts")[0], 404)
            for ext in ["ts", "mp4"]:
                links = s.command("reset")[1]
                self.assertEqual(request(s, link)[0], 404)
                link = urlsplit(links["vlc"]).path
                if ext == "mp4":
                    watch = urlsplit(links["browser"]).path
                    self.assertIn(b"movie.mp4", request(s, watch)[1])
                    page = request(s, watch)[1]
                    for marker in (b"vlc", b"movie.ts", b"play.m3u"):
                        self.assertNotIn(marker, page.lower())
                    playlist = request(s, urlsplit(links["playlist"]).path)[1]
                    self.assertEqual(playlist.decode().splitlines()[1], links["vlc"])
                    status_path = watch.replace("watch", "status")
                    self.assertEqual(json.loads(request(s, status_path)[1])["active_requests"], 0)
                    link = watch.replace("watch", "movie.mp4")
                status, data = request(s, link)
                self.assertEqual(status, 200)
                self.assertEqual(s.state, "ready")
                self.assertEqual(request(s, link, "HEAD")[0], 200)
                if ext == "mp4":
                    self.assertEqual(data, file.read_bytes())
                    self.assertEqual(request(s, link, byte_range="0-1"), (206, data[:2]))
                    self.assertEqual(request(s, link, byte_range="-20"), (206, data[-20:]))
                    self.assertEqual(request(s, link, byte_range="9999999-")[0], 416)
                    self.assertEqual(request(s, link, byte_range="10-"), (206, data[10:]))
                print(ext, len(data), "bytes")
                subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(file) if ext == "mp4" else "pipe:0",
                                "-map", "0:v", "-map", "0:a", "-f", "null", "-"],
                               input=None if ext == "mp4" else data, check=True)
            s.command("stop")
            self.assertEqual(request(s, link)[0], 404)
            self.assertEqual(request(s, status_path)[0], 404)
            local = s.command("stream", "Clip", True)[1]
            self.assertNotIn("browser", local)
            self.assertEqual(request(s, urlsplit(local["vlc"]).path, "HEAD")[0], 200)
            s.command("stop")
            self.assertEqual(s.state, "idle")

            link = urlsplit(s.command("stream", "Clip")[1]["vlc"]).path
            client, peer = socket.socketpair()
            with client, peer:
                client.settimeout(5)
                t = threading.Thread(target=Handler, args=(peer, ("localhost", 1),
                                     SimpleNamespace(session=s, management=False)))
                t.start()
                client.sendall(f"GET {link} HTTP/1.0\r\n\r\n".encode())
                self.assertIn(b"200 OK", client.recv(4096))
                proc = s.active[peer][1]
                self.assertEqual(json.loads(request(s, link.replace("movie.ts", "status"))[1])["active_requests"], 1)
                browser = link.replace("movie.ts","movie.mp4")
                self.assertEqual(request(s, browser, byte_range="0-1"), (206, file.read_bytes()[:2]))
                self.assertEqual(s.state, "playing")
                self.assertEqual(request(s, link, "HEAD")[0], 200)
                new = s.command("reset")[1]
                t.join(5)
                self.assertFalse(t.is_alive())
                self.assertIsNotNone(proc.poll())
                self.assertEqual(request(s, link)[0], 404)
                self.assertEqual(request(s, urlsplit(new["vlc"]).path, "HEAD")[0], 200)
                s.command("stop")

    def test_current_vlc(self):
        from unittest.mock import patch
        s = Session("Clip", Path("test-media/sample.mp4"), "https://example.invalid")
        self.assertEqual(s.command("vlc")[0], 409)
        s.command("stream", "Clip", party=True)
        s.offset = 15
        s.command("resume")
        before = (s.token, s.host_key, s.anchor, s.offset, list(s.queue))
        links = s.command("vlc")[1]
        self.assertEqual(s.command("vlc")[1], links)
        url = urlsplit(links["vlc"]).path
        self.assertNotIn(s.token, url)
        self.assertNotIn(s.host_key, url)
        self.assertEqual(request(s, url.replace("movie.ts","watch"))[0], 404)
        playlist = request(s, urlsplit(links["playlist"]).path)[1]
        self.assertEqual(playlist.decode().splitlines()[1], links["vlc"])
        with patch("engine.remux", side_effect=OSError) as remux:
            self.assertEqual(request(s, url)[0], 503)
            self.assertGreaterEqual(remux.call_args.args[2], 15)
        self.assertEqual(before, (s.token, s.host_key, s.anchor, s.offset, s.queue))
        s.command("stop")
        self.assertEqual(request(s, url, "HEAD")[0], 404)

    def test_party(self):
        from unittest.mock import patch
        s = Session("Clip", Path("test-media/sample.mp4"), "https://example.invalid")
        with patch('screening.time.monotonic', return_value=100) as clock:
            code, links = s.command("stream", "Clip", party=True)
            self.assertEqual(code, 200)
            base = urlsplit(links['guest']).path.removesuffix("watch")
            key = urlsplit(links['host']).fragment.split('=')[1]
            self.assertNotIn(key, links['guest'])
            self.assertNotIn(key.encode(), request(s, base+'watch')[1])
            self.assertEqual(request(s, base+'resume', 'POST', key=s.token)[0], 403)
            self.assertEqual(request(s, base+'movie.ts')[0], 404)
            self.assertEqual(s.state, "paused")
            self.assertEqual(request(s, base+'resume', 'POST', key=key)[0], 200)
            clock.return_value = 115
            def status():
                return json.loads(request(s, base+'status')[1])
            self.assertEqual(status()['position'], 15)
            self.assertEqual(request(s, base+'movie.mp4', byte_range='0-1')[0], 206)
            self.assertEqual(request(s, base+'pause', 'POST')[0], 403)
            self.assertEqual(request(s, base+'pause', 'POST', key=key)[0], 200)
            clock.return_value = 180
            self.assertEqual(status()['position'], 15)
            self.assertEqual(s.command("resume")[0], 200)
            clock.return_value = 185
            self.assertEqual(status()['position'], 20)
            clock.return_value = 550
            self.assertEqual(status()['state'], 'ended')
            new = s.command("reset")[1]
            self.assertEqual(new['guest'], links['guest'])
            self.assertEqual(s.state, 'paused')
            self.assertEqual(request(s, base+'status')[0], 200)
            self.assertEqual(request(s, urlsplit(new['guest']).path.replace('watch','resume'), 'POST', key=key)[0],200)
            s.command("stop")
            self.assertEqual(s.state, 'idle')


    def test_party_queue(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            clips = {title: Path(tmp, f"{title}.mp4") for title in ("First", "Second", "Third")}
            for i, path in enumerate(clips.values()):
                path.write_bytes(bytes([i+1]) * 10)
            s = Session("First", clips["First"], "https://example.invalid", catalog=clips)
            with patch('screening.engine.duration', return_value=30), patch(
                    'screening.time.monotonic', return_value=100) as clock:
                code, links = s.command("stream", "First", party=True)
                self.assertEqual(code, 200)
                base = urlsplit(links["guest"]).path.removesuffix("watch")
                key = urlsplit(links["host"]).fragment.split("=")[1]

                def post(action, payload=None, credential=key):
                    return request(s, base+action, "POST", body=json.dumps(payload or {}).encode(),
                                   key=credential)

                def status():
                    return json.loads(request(s, base+"status")[1])

                self.assertEqual(post("queue", credential=s.token)[0], 403)
                self.assertEqual(post("queue-add", {"title": "Second"}, credential="")[0], 403)
                self.assertEqual(post("queue-add", {"title": "../not-configured.mp4"})[0], 400)
                self.assertEqual(request(s, base+"movie.mp4", byte_range="0-0"), (206, b"\x01"))
                self.assertEqual(post("queue-add", {"title": "Second"})[0], 200)
                self.assertEqual(post("queue-add", {"title": "Third"})[0], 200)
                data = json.loads(post("queue")[1])
                self.assertEqual(data["queue"], ["Second", "Third"])
                self.assertEqual(post("queue-remove", {"index": 1, "revision": 0})[0], 409)
                self.assertEqual(post("queue-remove", {"index": 1, "revision": data["queue_revision"]})[0], 200)
                self.assertEqual(post("queue-add", {"title": "Third"})[0], 200)
                self.assertEqual(status()["title"], "First")
                self.assertNotIn("queue", status())
                self.assertEqual(post("resume")[0], 200)
                clock.return_value = 131
                after = status()
                self.assertEqual((after["title"], after["position"], after["state"]), ("Second", 0, "playing"))
                self.assertEqual(request(s, base+"movie.mp4", byte_range="0-0")[0], 404)
                self.assertEqual(request(s, base+"movie.mp4?v=1", byte_range="0-0"), (206, b"\x02"))
                self.assertEqual(post("queue-next")[0], 200)
                self.assertEqual(status()["title"], "Third")
                self.assertEqual(request(s, base+"movie.mp4?v=1")[0], 404)
                self.assertEqual(request(s, base+"movie.mp4?v=2", byte_range="0-0"), (206, b"\x03"))
                clock.return_value = 162
                self.assertEqual(status()["state"], "ended")
                self.assertEqual(post("queue-next")[0], 409)
                self.assertEqual(s.command("stop")[0], 200)
                self.assertEqual(request(s, base+"watch")[0], 200)
                s.command("end-session")
                self.assertEqual(request(s, base+"watch")[0], 404)

    def test_room_lifetime(self):
        from unittest.mock import patch
        import booth
        def fresh():
            return Session("Clip", Path("test-media/sample.mp4"), "https://example.invalid")
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", BOOTH_CACHE=tmp):
            s=fresh()
            self.assertIn(b'No screening',request(s,'/join')[1])
            with patch('screening.secrets.randbelow',return_value=42):
                link=s.command('stream','Clip',party=True)[1]['guest']
            base=urlsplit(link).path.removesuffix('watch')
            self.assertEqual(booth.dispatch(s,dict(action='status'))[1]['join_code'],'000042')
            self.assertNotIn(b'000042',request(s,'/join')[1])
            self.assertNotIn('join_code',s.snapshot())
            self.assertEqual(request(s,'/join','POST',body=b'code=000042',location=True),(303,base+'watch'))
            self.assertEqual(request(s,'/join','POST',body=b'code=123456')[0],403)
            s.command('stop')
            for _ in range(2):
                self.assertEqual(json.loads(request(s,base+'status')[1]),{'state':'lobby'})
                self.assertEqual(request(s,base+'movie.mp4')[0],404)
                self.assertEqual(booth.dispatch(s,dict(action='invite'))[1]['url'],link)
                self.assertEqual(s.command('stream','Clip',party=True)[1]['guest'],link)
                s.history.db.close()
                s=fresh()
            for _ in range(20):
                self.assertEqual(request(s,'/join','POST',body=b'code=123456')[0],403)
            self.assertEqual(request(s,'/join','POST',body=b'code=123456')[0],429)
            self.assertEqual(booth.dispatch(s,dict(action='end-session'))[0],200)
            s=fresh()
            self.assertFalse(s.room)
            self.assertEqual(request(s,base+'watch')[0],404)
            self.assertNotEqual(s.command('stream','Clip',party=True)[1]['guest'],link)

    def test_guest_app(self):
        s=Session('Clip',Path('test-media/sample.mp4'),'https://example.invalid')
        for method in ('GET','HEAD'):
            self.assertEqual(request(s,'/?ignored=123',method,location=True),(302,'/join'))
        self.assertEqual(request(s,'/',management=True)[0],404)
        self.assertEqual(request(s,'/manifest.webmanifest',management=True)[0],404)
        self.assertEqual(request(s,'/','POST')[0],404)
        self.assertIn(b'manifest.webmanifest',request(s,'/join')[1])
        manifest=json.loads(request(s,'/manifest.webmanifest')[1])
        self.assertEqual(manifest['start_url'],'/join')
        self.assertEqual(manifest['display'],'standalone')
        for n in (180,192,512):
            code,data=request(s,f'/app-{n}.png')
            self.assertEqual(code,200)
            self.assertEqual(int.from_bytes(data[16:20],'big'),n)
        for path in ('/sw.js','/install.js'):
            self.assertEqual(request(s,path)[0],200)
