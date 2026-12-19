import argparse
import time
import subprocess
import http.client
import json
import os
import secrets
import sqlite3
import signal
import socket
import sys
import threading
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import engine
import booth
import private_screenings
import catalogue
import history
import subtitles
import media_info

KEY = Path("/tmp/screening-admin")
PWA = {
    '/manifest.webmanifest':('manifest.webmanifest','application/manifest+json'),
    '/install.js':('install.js','text/javascript'),
    '/sw.js':('sw.js','text/javascript'),
    **{f'/app-{n}.png':(f'app-{n}.png','image/png') for n in (180,192,512)}
}
JOIN = Path(__file__).with_name("join.html").read_bytes()
PARTY = Path(__file__).with_name("party.html").read_bytes()
WATCH = Path(__file__).with_name("watch.html").read_bytes()
ADMIN = ("127.0.0.1", 9391)


class Session:
    def __init__(self, title, path, public, local="", catalog=None):
        for url, scheme in [(public, "https"), (local, "http")]:
            if not url and scheme == "http":
                continue
            u = urlsplit(url)
            if (u.scheme != scheme or not u.hostname or u.username is not None
                    or u.path.strip("/") or u.query or u.fragment):
                raise ValueError("expected a bare origin")
        if not title:
            raise ValueError("invalid title")
        self.title, self.path = title, path
        self.public, self.local = public.rstrip("/"), local.rstrip("/")
        self.lock = threading.RLock()
        self.monitor = booth.Monitor()
        self.auto = True
        self.token = ""
        self.active = {}
        self.vlc_token = ""
        self.host_key = ""
        self.admin = secrets.token_urlsafe(32)
        self.catalog = {**(catalog or {}), title: path}
        self.history = history.History()
        self.metadata = media_info.Metadata()
        self.captions = subtitles.Subtitles(self.history.db)
        room = self.history.db.execute("SELECT guest,host,code FROM room").fetchone()
        self.room, self.room_host, self.join_code = tuple(room) if room else ("","","")
        self.join_failures = []
        self.basic = False
        self.opening_limit = None
        self.library = catalogue.Catalogue(self.catalog)
        self.history.db.execute('CREATE TABLE IF NOT EXISTS library_settings(id INTEGER PRIMARY KEY CHECK(id=1), locations TEXT NOT NULL)')
        saved=self.history.db.execute('SELECT locations FROM library_settings WHERE id=1').fetchone()
        if saved:
            self.library.locations=json.loads(saved[0])
        self.private = private_screenings.Screenings(self)
        self.queue = []
        self.media_revision = 0
        self.seek_revision = 0
        self.queue_revision = 0

    @property
    def state(self):
        if not self.token:
            return "idle"
        if self.host_key:
            if self.position() >= self.duration:
                return "ended"
            return "paused" if self.anchor is None else "playing"
        return "playing" if self.active else "ready"

    def position(self):
        elapsed = 0 if self.anchor is None else time.monotonic() - self.anchor
        return min(self.opening_limit or self.duration, self.offset + elapsed)

    def source_file(self):
        return self.catalog.get(self.title,self.path)

    def prepare_captions(self):
        if self.host_key:
            self.library.prep.request_variant(self.source_file(),'audio',self.title)
            self.metadata.prepare(self.source_file(),refresh=True)
            self.captions.prepare(self.source_file(),self.duration,active=True)

    def snapshot(self):
        data = {"state": self.state, "active_requests": len(self.active)}
        if self.token:
            display,art,_=self.metadata.get(self.source_file())
            data.update(display_title=display,artwork=art)
        if self.host_key:
            if self.opening_limit:
                data['opening']=True
                data['waiting_for_media']=self.position()>=self.opening_limit
            data['qualities']=self.library.prep.variant_status(self.source_file())
            data['captions']=self.captions.status(self.source_file())
            data.update(position=self.position(), duration=self.duration,
                        title=self.title, media_revision=self.media_revision, seek_revision=self.seek_revision)
        return data

    def party_queue(self, action, payload):
        if not self.host_key or (self.basic and action=="queue-next"):
            return 409, "no managed watch party"
        prep=self.library.prep
        if action=="queue-scan":
            if not self.library.start(self):
                return 409,'Scan already running or no media mount'
        elif action=="queue-cancel":
            if not prep.remove_pending(payload.get('index'),payload.get('pending_id'),self):
                return 409,'Queue changed. Please try again.'
        elif action=="queue-dismiss":
            title=payload.get('title')
            if not isinstance(title,str) or title not in prep.failed:
                return 409,'Failure already cleared'
            prep.failed.discard(title)
        elif action=="queue-add" and payload.get('prepare') and self.library.records:
            if payload.get('catalog_version')!=self.library.version:
                return 409,'Catalogue changed. Select again.'
            index=next((i for i,row in enumerate(self.library.records) if row['title']==payload.get('title')),None)
            if index is None:
                return 400,'Unknown title'
            code,result=prep.select(self,[index],False)
            if code!=200:
                return code,result
        elif action == "queue-add":
            title = payload.get("title")
            if not isinstance(title, str) or title not in self.catalog:
                return 400, "unknown title"
            if len(self.queue) >= 50:
                return 409, "queue is full"
            path = self.catalog[title]
            if path.suffix.lower()!=".avi":
                path = self.library.prep.ready.get(path,path)
            if path.suffix.lower() != ".mp4":
                return 400, "watch party requires MP4"
            try:
                # Validate at enqueue, not at the end of the current movie.
                duration = engine.duration(path)
            except (OSError, ValueError, subprocess.SubprocessError):
                return 422, "could not determine movie duration"
            self.monitor.event("Queued "+title)
            self.metadata.prepare(self.catalog[title])
            self.captions.prepare(self.catalog[title],duration)
            self.queue.append((title, path, duration))
            self.queue_revision+=1
            self.advance()
        elif action == "queue-remove":
            index = payload.get("index")
            if type(index) is not int or not 0 <= index < len(self.queue):
                return 400, "invalid queue position"
            expected = payload.get("revision")
            if expected != self.queue_revision:
                return 409, "queue changed"
            self.monitor.event("Removed "+self.queue.pop(index)[0])
        elif action == "queue-move":
            i,j = payload.get("index"),payload.get("to")
            if not all(type(x) is int and 0 <= x < len(self.queue) for x in (i,j)):
                return 400, "invalid queue position"
            self.queue.insert(j,self.queue.pop(i))
            self.queue_revision += 1
            self.monitor.event("Moved "+self.queue[j][0]+" to "+str(j+1))
        elif action == "queue-next":
            if payload.get('revision',self.queue_revision)!=self.queue_revision:
                return 409,'Queue changed. Please try again.'
            if not self.queue:
                return 409, "queue is empty"
            self.advance(force=True)
        if action=="queue-remove":
            self.queue_revision += 1
        extended=payload.get('extended') is True
        extra={}
        if extended:
            pending=[title for title,_ in prep.pending]
            job=prep.job
            working=bool(pending and job.get('automatic') and job.get('busy') and not job.get('cancelled')
                         and not job.get('opening') and job.get('title')==pending[0]
                         and job.get('mode')!='Waiting for next slot')
            extra=dict(basic=self.basic,scanning=self.library.info['running'],added=len(self.library.added),
                       scan_error=self.library.info.get('error'),pending=pending,pending_id=prep.pending_id,failed=sorted(prep.failed),
                       stage=job.get('mode','').split(' · ')[0] if working else '',
                       percent=job.get('percent',0) if working else 0)
        catalog=None
        if payload.get('catalog_version')!=self.library.version:
            if extended and self.library.records:
                catalog=[row['title'] for row in self.library.records]
                extra['fresh']=[i for i,row in enumerate(self.library.records) if row.get('fresh')]
            else:
                catalog=[t for t,p in self.catalog.items() if p.suffix.lower()=='.mp4' or
                         (p.suffix.lower()=='.mkv' and p in prep.ready)]
        return 200,dict(self.snapshot(),queue=[item[0] for item in self.queue],
                        catalog_version=self.library.version,catalog=catalog,
                        queue_revision=self.queue_revision,**extra)

    def advance(self, force=False):
        if self.host_key and self.state=='ended':
            self.history.save(self)
        if not self.host_key or not self.queue or (not force and (not self.auto or self.state != "ended")):
            return
        self.history.save(self,"skipped")
        self.library.prep.stop_variants(keep_audio=True)
        self.disconnect_media()
        self.opening_limit=None
        self.title, self.path, self.duration = self.queue.pop(0)
        self.basic = self.catalog.get(self.title,self.path).suffix.lower()==".avi"
        self.monitor.played += 1
        self.monitor.event("Now playing · "+self.title)
        self.media_revision += 1
        self.queue_revision += 1
        self.offset, self.anchor = 0.0, time.monotonic()
        self.history.begin(self)
        self.prepare_captions()

    def seek(self, payload):
        if not self.host_key:
            return 403, 'Host required'
        rev = payload.get('revision')
        if type(rev) is not int or rev != self.media_revision:
            return 409, 'The title changed. Try again.'
        seconds = payload.get('position')
        if type(seconds) not in (int,float) or not 0 <= seconds < self.duration:
            return 400, 'Choose a position within the movie.'
        if self.opening_limit is not None and seconds > self.opening_limit:
            return 409, 'Wait for the full movie to finish preparing.'
        playing = self.state == 'playing'
        self.offset = float(seconds)
        self.anchor = time.monotonic() if playing else None
        self.seek_revision += 1
        self.history.save(self)
        self.monitor.event(f'Host moved playback to {int(seconds)}s')
        return 200, self.snapshot()

    def control(self, action):
        if not self.host_key or action not in ("pause", "resume"):
            return 409, "no party or invalid action"
        if action == "pause":
            self.offset = self.position()
            self.anchor = None
        elif self.anchor is None and self.offset < self.duration:
            self.anchor = time.monotonic()
        self.history.save(self)
        self.monitor.event("Playback · "+self.state)
        return 200, self.snapshot()

    def clear(self,keep_audio=False):
        self.history.save(self,"stopped")
        self.library.prep.stop_variants(keep_audio=keep_audio)
        self.history.active = self.history.last = None
        self.basic = False
        self.opening_limit=None
        self.host_key = ""
        self.token = ""
        self.queue.clear()
        self.queue_revision = 0
        self.media_revision = 0
        self.seek_revision = 0
        self.disconnect_media()

    def disconnect_media(self):
        self.vlc_token = ""
        for conn, (_, proc) in self.active.items():
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            if proc:
                engine.reap(proc)
        self.active.clear()

    def command(self, action, title=None, local=False, party=False):
        with self.lock:
            if action in ("pause", "resume"):
                return self.control(action)
            if action == "vlc":
                if not self.token or self.state == "ended":
                    return 409, "No active video"
                if self.host_key and not self.vlc_token:
                    self.vlc_token = secrets.token_urlsafe(32)
                base = (self.local if self.local_only else self.public) + "/" + (self.vlc_token or self.token)
                links = {"vlc": base + "/movie.ts"}
                if not self.local_only:
                    links["playlist"] = base + "/play.m3u"
                return 200, links
            if action == "list":
                return 200, list(self.catalog)
            if action == "status":
                return 200, self.snapshot()
            if action in ("stop","end-session"):
                if action == "end-session":
                    try:
                        with self.history.db:
                            self.history.db.execute("DELETE FROM room")
                    except sqlite3.Error:
                        return 503, "Cannot close room. Try again."
                    self.room = self.room_host = self.join_code = ""
                    self.join_failures.clear()
                self.library.prep.cancel()
                if not self.library.prep.private_sources:
                    self.captions.clear()
                if self.token:
                    self.monitor.sample(self)
                    self.monitor.event("Playback stopped" if self.room else "Session ended")
                    self.monitor.finished = time.monotonic()
                    self.monitor.people.clear()
                self.clear()
                return 200, self.snapshot()
            if action == "reset":
                if self.opening_limit:
                    return 409, "Stop or wait for remux before resetting"
                if self.state == "idle":
                    return 409, "no selection"
                self.library.prep.cancel()
                local = self.local_only
                party = bool(self.host_key)
            elif action == "stream":
                if not isinstance(title, str) or title not in self.catalog or type(local) is not bool or (local and not self.local):
                    return 400, "unknown title or unavailable mode"
                if self.token:
                    return 409, "stop or reset first"
            else:
                return 400, "unknown command"
            if self.room and not party:
                return 409, "End the watch party before independent streaming"
            path = self.path if action == "reset" else self.catalog[title]
            basic = self.basic if action=="reset" else path.suffix.lower()==".avi"
            if party:
                path = self.library.prep.ready.get(path,path)
            if type(party) is not bool or (party and (local or path.suffix.lower() != ".mp4")):
                return 400, "party requires HTTPS and MP4"
            if party and action == "stream":
                try:
                    self.duration = engine.duration(path)
                except (OSError, ValueError, subprocess.SubprocessError):
                    return 422, "could not determine movie duration"
            reuse = bool(self.room)
            if party and not reuse:
                room = (secrets.token_urlsafe(32), secrets.token_urlsafe(32),
                        f"{secrets.randbelow(1000000):06d}")
                try:
                    with self.history.db:
                        self.history.db.execute("INSERT INTO room VALUES(1,?,?,?)",room)
                except sqlite3.Error:
                    return 503, "Could not save room"
                self.room,self.room_host,self.join_code = room
            self.clear(keep_audio=action=="stream" and party)
            if action == "stream":
                self.title, self.path = title, path
            self.auto = True
            self.monitor.reset()
            self.monitor.played = 1
            self.monitor.event("Session opened · "+self.title)
            self.basic = basic and party
            self.local_only = local
            self.token = self.room or secrets.token_urlsafe(32)
            base = (self.local if local else self.public) + "/" + self.token
            if party:
                self.host_key = self.room_host
                if reuse:
                    self.media_revision = 1 + secrets.randbelow(2**48)
                self.offset, self.anchor = 0.0, None
                self.prepare_captions()
                return 200, {"guest": base + "/watch", "host": base + "/watch#host=" + self.host_key}
            links = {"vlc": base + "/movie.ts"}
            if not local:
                self.metadata.prepare(self.source_file(),refresh=True)
                links["browser"] = base + "/watch"
                links["playlist"] = base + "/play.m3u"
            return 200, links


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass

    def headers_for(self, code, mime, size=None, ranges=False, span=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex")
        self.send_header("Accept-Ranges", "bytes" if ranges else "none")
        if span:
            self.send_header("Content-Range", span)
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.end_headers()

    def reply(self, code, body=b"", mime="application/json"):
        self.headers_for(code, mime, len(body))
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def join(self, submit=False):
        s = self.server.session
        form = b""
        if submit:
            try:
                size = int(self.headers.get("Content-Length","0"))
                if not 0 < size <= 64:
                    return self.reply(400)
                form = self.rfile.read(size)
            except ValueError:
                return self.reply(400)
        with s.lock:
            active = bool(s.room)
            status = 200
            message = b"" if active else b"No screening room is open."
            if active and submit:
                now = time.monotonic()
                s.join_failures[:] = [t for t in s.join_failures if now-t < 60]
                if len(s.join_failures) >= 20:
                    status,message = 429,b"Too many attempts. Try again in a minute."
                elif secrets.compare_digest(form,b"code="+s.join_code.encode()):
                    self.send_response(303)
                    self.send_header("Location","/"+s.room+"/watch")
                    self.send_header("Cache-Control","private, no-store")
                    self.send_header("Referrer-Policy","no-referrer")
                    self.end_headers()
                    return
                else:
                    s.join_failures.append(now)
                    status,message = 403,b"Incorrect code. Please try again."
        page = JOIN.replace(b"MESSAGE",message).replace(b"ACTIVE",b"" if active else b"hidden")
        return self.reply(status,page.replace(b"REFRESH",b"hidden" if active else b""),"text/html; charset=utf-8")

    def do_POST(self):
        s = self.server.session
        if not self.server.management:
            if self.path.startswith('/private/'):
                return s.private.serve(self,PARTY)
            if self.path in ("/join","/join/"):
                return self.join(True)
            parts = self.path.split("/")
            if len(parts)==5 and parts[2]=='quality':
                with s.lock:
                    if (not s.host_key or not secrets.compare_digest(parts[1].encode(),s.token.encode())
                            or parts[3]!=str(s.media_revision) or self.headers.get('X-Quality')!='1'
                            or s.state=='ended' or parts[4] not in ('480','720')):
                        return self.reply(404)
                    ok=s.library.prep.request_variant(s.source_file(),parts[4],s.title)
                return self.reply(202 if ok else 409)
            if len(parts)==5 and parts[2]=='subtitles':
                with s.lock:
                    if (not s.host_key or not secrets.compare_digest(parts[1].encode(),s.token.encode())
                            or parts[3]!=str(s.media_revision) or not self.headers.get('X-Subtitle')=='1'):
                        return self.reply(404)
                    ok=s.captions.request(s.source_file(),parts[4])
                return self.reply(202 if ok else 409)
            if len(parts) != 3 or parts[2] not in ("pause", "resume", "seek", "queue", "queue-add", "queue-remove", "queue-next", "queue-cancel", "queue-dismiss", "queue-scan"):
                return self.reply(404)
            action = parts[2]
            payload = {}
            if action.startswith("queue") or action == "seek":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= length <= 4096:
                        raise ValueError
                    payload = json.loads(self.rfile.read(length)) if length else {}
                    if not isinstance(payload, dict):
                        raise ValueError
                except ValueError:
                    return self.reply(400)
            with s.lock:
                if (not s.host_key
                        or not secrets.compare_digest(parts[1].encode(), s.token.encode())
                        or not secrets.compare_digest(self.headers.get("Authorization", "").encode(),
                                                      ("Bearer " + s.host_key).encode())):
                    return self.reply(403)
                if action == "seek":
                    code, data = s.seek(payload)
                elif action.startswith("queue"):
                    code, data = s.party_queue(action, payload)
                else:
                    code, data = s.control(action)
            return self.reply(code, json.dumps(data).encode())
        if self.path != "/command":
            return self.reply(404)
        if not secrets.compare_digest(self.headers.get("Authorization", "").encode(),
                                      ("Bearer " + s.admin).encode()):
            return self.reply(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError
            obj = json.loads(self.rfile.read(length))
            code, result = s.command(**obj)
        except (ValueError, TypeError):
            return self.reply(400)
        self.reply(code, json.dumps(result).encode())

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        s = self.server.session
        if not self.server.management and self.path.startswith('/private/'):
            return s.private.serve(self,PARTY)
        path_only, _, query = self.path.partition("?")
        if not self.server.management and path_only=="/":
            self.send_response(302)
            self.send_header("Location","/join")
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length","0")
            self.end_headers()
            return
        if not self.server.management and path_only in PWA:
            file,mime=PWA[path_only]
            return self.reply(200,Path(__file__).with_name(file).read_bytes(),mime)
        if not self.server.management and path_only in ("/join","/join/"):
            return self.join()
        parts = path_only.split("/")
        if not self.server.management and len(parts)==5 and parts[2]=='subtitles':
            with s.lock:
                if (not s.host_key or not secrets.compare_digest(parts[1].encode(),s.token.encode())
                        or parts[3]!=str(s.media_revision)):
                    return self.reply(404)
                track=s.captions.get(s.source_file(),parts[4])
            if not track:
                return self.reply(404)
            return self.reply(200,track,"text/vtt; charset=utf-8")
        if self.server.management or len(parts) != 3:
            return self.reply(404)
        _, token, name = parts
        browser = name == "movie.mp4"
        mime = "video/mp4" if browser else "video/mp2t"
        with s.lock:
            if not s.token and s.room and secrets.compare_digest(token.encode(),s.room.encode()):
                if name == "watch":
                    return self.reply(200,PARTY,"text/html; charset=utf-8")
                if name == "status":
                    return self.reply(200,b'{"state":"lobby"}')
            party_vlc = (s.host_key and s.vlc_token and name in ("movie.ts", "play.m3u")
                         and secrets.compare_digest(token.encode(), s.vlc_token.encode()))
            if party_vlc and s.state == "ended":
                return self.reply(404)
            if not party_vlc and (not s.token or not secrets.compare_digest(token.encode(), s.token.encode())
                    or name not in ("artwork","movie.ts", "movie.mp4", "watch", "status", "play.m3u")
                    or (s.host_key and name in ("movie.ts", "play.m3u"))
                    or (s.local_only and name != "movie.ts")):
                return self.reply(404)
            if name == 'artwork':
                _,key,image=s.metadata.get(s.source_file())
                if not image or query!='v='+key:
                    return self.reply(404)
                return self.reply(200,image,'image/jpeg')
            if name == "watch":
                return self.reply(200, PARTY if s.host_key else WATCH, "text/html; charset=utf-8")
            if name == "status":
                guest = self.headers.get("X-Guest", "")
                if s.host_key and self.command == "GET" and re.fullmatch("[a-f0-9]{24}", guest):
                    host=secrets.compare_digest(self.headers.get("Authorization","").encode(),
                                                ("Bearer "+s.host_key).encode())
                    s.monitor.heartbeat(guest,self.headers.get("X-Playback",""),self.headers.get("X-Video-Height",""),
                                        host=host,audio=self.headers.get("X-Audio-Only")=="1")
                s.advance()
                return self.reply(200, json.dumps(s.snapshot()).encode())
            if name == "play.m3u":
                playlist = f"#EXTM3U\n{s.public}/{token}/movie.ts\n".encode()
                return self.reply(200, playlist, "audio/x-mpegurl")
            quality=None
            meter=None
            if s.host_key and browser:
                tagged=re.fullmatch(r'(v=[0-9]+(?:&q=(?:audio|480|720))?)&([gh])=([a-f0-9]{24})',query)
                if tagged:
                    query=tagged[1]
                    meter=s.monitor.people.get(('host:' if tagged[2]=='h' else '')+tagged[3])
                alternate=re.fullmatch(r'(v=[0-9]+)&q=(audio|480|720)',query)
                if alternate:
                    query,quality=alternate.groups()
            if s.host_key and browser and ((query and query != f"v={s.media_revision}")
                                          or (not query and s.media_revision != 0)):
                return self.reply(404)
            path = s.path
            if quality:
                path=s.library.prep.variant_path(s.source_file(),quality)
                if not path or not path.is_file() or path.is_symlink():
                    return self.reply(404)
            direct = browser and path.suffix.lower() == ".mp4"
            if self.command == "HEAD" and not direct:
                return self.headers_for(200, mime)
            # Browsers can overlap probes and range reads. Reserve VLC capacity.
            if sum(kind == browser for kind, _ in s.active.values()) >= (2 if not browser else 24 if s.host_key else 4):
                return self.reply(429)
            try:
                proc = None if direct else engine.remux(path, browser, s.position() if party_vlc else 0)
            except OSError:
                return self.reply(503)
            s.active[self.connection] = (browser, proc)
        if direct:
            try:
                self.send_mp4(path,meter)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            finally:
                with s.lock:
                    s.active.pop(self.connection, None)
            return
        outcome = "disconnected"
        try:
            with proc.stdout as output:
                block = output.read(65536)
                if not block:
                    outcome = "failed"
                    return self.reply(502)
                self.headers_for(200, mime)
                while block:
                    self.wfile.write(block)
                    block = output.read(65536)
                outcome = "finished" if proc.wait() == 0 else "failed"
        except OSError:
            pass
        finally:
            with s.lock:
                if s.active.pop(self.connection, None):
                    engine.reap(proc)
                    print("stream", outcome, flush=True)

    def send_mp4(self, path, meter=None):
        mime="audio/mp4" if path.name.endswith(".audio.mp4") else "video/mp4"
        try:
            media = path.open("rb")
        except OSError:
            return self.reply(503)
        with media:
            size = os.fstat(media.fileno()).st_size
            start, end = 0, size - 1
            span = None
            value = self.headers.get("Range", "") if self.command == "GET" else ""
            match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", value)
            if match:
                first, last = match.groups()
                if first:
                    start = int(first)
                    if last:
                        end = min(end, int(last))
                elif last:
                    start = max(0, size - int(last))
                else:
                    start = size
                if start > end:
                    return self.headers_for(416, "video/mp4", 0, True, f"bytes */{size}")
                span = f"bytes {start}-{end}/{size}"
            remaining = end - start + 1
            self.headers_for(206 if span else 200, mime, remaining, True, span)
            if self.command == "HEAD":
                return
            media.seek(start)
            while remaining:
                block = media.read(min(65536, remaining))
                if not block:
                    break
                self.wfile.write(block)
                if meter is not None:
                    meter.add(len(block))
                remaining -= len(block)


def serve():
    env = os.environ
    root = env.get("MEDIA_ROOT", "/media")
    entries = json.loads(env.get("MEDIA_CATALOG") or "{}")
    if not isinstance(entries, dict) or any(not title.strip() or not isinstance(path, str)
                                            for title, path in entries.items()):
        raise ValueError("MEDIA_CATALOG must be a JSON object of titles and relative file paths")
    catalog = {title: engine.source(root, path) for title, path in entries.items()}
    session = Session(env["TITLE"], engine.source(root, env["MEDIA_FILE"]),
                      env["PUBLIC_URL"], env.get("LOCAL_URL", ""), catalog)
    with ThreadingHTTPServer(ADMIN, Handler) as admin, ThreadingHTTPServer(
            (env.get("BIND", "127.0.0.1"), int(env.get("PORT", "9390"))), Handler) as media:
        session.library.root = Path(root).resolve(strict=True)
        if env.get("EXTRA_LIBRARY_ROOT"):
            session.library.extra=Path(env["EXTRA_LIBRARY_ROOT"]).resolve(strict=True)
        if env.get("SMB_MOVIES_ROOT"):
            session.library.smb = Path(env["SMB_MOVIES_ROOT"]).resolve(strict=True)
        if env.get("SMB_TV_ROOT"):
            session.library.smb_tv = Path(env["SMB_TV_ROOT"]).resolve(strict=True)
        if env.get("TV_ROOT"):
            session.library.tv = Path(env["TV_ROOT"]).resolve(strict=True)
        with session.lock:
            session.library.start(session)
        checkpoints = session.history.start(session)
        booth.start(session)
        admin.management, media.management = True, False
        admin.session = media.session = session
        KEY.unlink(missing_ok=True)
        with open(KEY, "x", opener=lambda p, f: os.open(p, f, 0o600)) as f:
            f.write(session.admin)
        threading.Thread(target=admin.serve_forever, daemon=True).start()
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            media.serve_forever()
        finally:
            checkpoints.set()
            with session.lock:
                if session.host_key:
                    session.control("pause")
            admin.shutdown()
            session.command("stop")
            KEY.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", choices=["serve", "vlc", "list", "status", "stop", "end-session", "reset", "pause", "resume"])
    parser.add_argument("--stream")
    parser.add_argument("--party", action="store_true")
    parser.add_argument("--local", action="store_true")
    args = parser.parse_args()
    if bool(args.action) == bool(args.stream) or ((args.local or args.party) and not args.stream):
        parser.error("choose a command or --stream TITLE [--local | --party]")
    if args.action == "serve":
        return serve()
    client = http.client.HTTPConnection(*ADMIN, timeout=10)
    client.request("POST", "/command", json.dumps(dict(action=args.action or "stream",
                   title=args.stream, local=args.local, party=args.party)), {"Authorization": "Bearer " + KEY.read_text()})
    response = client.getresponse()
    print(json.dumps(json.loads(response.read()), indent=2))
    return int(response.status != 200)


if __name__ == "__main__":
    sys.exit(main())
