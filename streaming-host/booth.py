"""Private mTLS API and five-second container metrics."""
import csv
import io
import json
import os
import ssl
import threading
import time
import subtitles
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def counters():
    # Linux cgroup v2 CPU and memory, container network namespace.
    cg = Path("/sys/fs/cgroup")
    cpu = ram = rx = tx = None
    try:
        cpu = int(dict(row.split() for row in (cg/"cpu.stat").read_text().splitlines())["usage_usec"])
        ram = int((cg/"memory.current").read_text()) / 1048576
    except (OSError, KeyError, ValueError):
        pass
    try:
        rows = [r.split(':')[1].split() for r in Path('/proc/net/dev').read_text().splitlines()[2:]
                if r.split(':')[0].strip() != 'lo']
        rx = sum(int(r[0]) for r in rows)
        tx = sum(int(r[8]) for r in rows)
    except (OSError, ValueError, IndexError):
        pass
    return time.monotonic(), cpu, ram, rx, tx


class Monitor:
    fields = ['cpu', 'ram', 'inbound', 'outbound', 'guests', 'ffmpeg']

    def __init__(self):
        self.events = deque(maxlen=120)
        self.reset()

    def reset(self):
        self.started = time.monotonic()
        self.finished = None
        self.rows = deque(maxlen=17280)
        self.people = {}
        self.joined = self.buffers = self.restarts = self.played = 0
        self.prev = counters()
        self.rx = self.tx = 0
        self.totals = {k: [0, 0, 0] for k in self.fields}
        self.events.clear()

    def event(self, message):
        self.events.appendleft([now(), message])

    def heartbeat(self, key, state):
        if state not in ('Playing','Paused','Buffering','Waiting','Error','Ended'):
            return
        t = time.monotonic()
        if key not in self.people:
            if len(self.people) >= 128:
                return
            self.joined += 1
            label = f'Guest {self.joined:02d}'
            self.people[key] = [label, t, t, '']
            self.event(label + ' joined')
        p = self.people[key]
        if p[3] != state and state in ('Buffering','Error'):
            self.event(p[0] + ' · ' + state)
            self.buffers += int(state == 'Buffering')
        p[2:] = [t, state]

    def sample(self, session):
        if self.finished is not None:
            return
        t, c, ram, rx, tx = counters()
        old, cpu0, _, r0, t0 = self.prev
        elapsed = max(.001, t-old)
        self.prev = t,c,ram,rx,tx
        for k,p in list(self.people.items()):
            if t - p[2] > 15:
                self.event(p[0] + ' left')
                del self.people[k]
        def rate(a,b,scale):
            return None if a is None or b is None else round(max(0,a-b)*scale/elapsed,3)
        if rx is not None and r0 is not None:
            self.rx += max(0,rx-r0)
            self.tx += max(0,tx-t0)
        count = sum(proc is not None and proc.poll() is None for _,proc in session.active.values())
        count += int(session.library.prep.job.get("process") is not None)
        values = [rate(c,cpu0,.0001), None if ram is None else round(ram,2),
                  rate(rx,r0,.000008),rate(tx,t0,.000008),len(self.people),count]
        for key,val in zip(self.fields,values):
            if val is not None:
                agg = self.totals[key]
                agg[0] += val
                agg[1] += 1
                agg[2] = max(agg[2],val)
        self.rows.append(dict(zip(self.fields,values),time=now(),joined=self.joined,
                              buffering=self.buffers,restarts=self.restarts,rx=self.rx,tx=self.tx))

    def summary(self):
        d = dict(rx=self.rx, tx=self.tx, joined=self.joined, buffering=self.buffers,
                 restarts=self.restarts, played=self.played)
        for k,(total,n,peak) in self.totals.items():
            d[k+'_avg'] = round(total/n,3) if n else None
            d[k+'_peak'] = peak if n else None
        return d

    def report(self):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(['session_metric','value'])
        writer.writerows(self.summary().items())
        writer.writerow([])
        if self.rows:
            writer.writerow(self.rows[0].keys())
            writer.writerows(row.values() for row in self.rows)
        return buf.getvalue().encode()

    def view(self, s):
        t = self.finished or time.monotonic()
        return dict(s.snapshot(), title=s.title if s.token else '', party=bool(s.host_key), join_code=s.join_code, join_url=s.public+'/join',
                    subtitle_languages=s.captions.languages,subtitle_choices=list(subtitles.CODES),
                    subtitle_provider=bool(s.captions.url),
                    scan=s.library.snapshot(s),basic=s.basic,history_revision=s.history.revision,
                    saved_position=s.history.last[1] if s.history.last else None,
                    history_error=s.history.failed,
                    queue=[item[0] for item in s.queue], revision=s.queue_revision,
                    auto=s.auto, seconds=int(t-self.started) if s.token or self.finished else 0,
                    stats=self.summary(), rows=list(self.rows)[-60:], events=list(self.events)[:40],
                    guests=[dict(name=p[0],seconds=int(t-p[1]),state=p[3]) for p in self.people.values()])


def dispatch(s, obj):
    action = obj.get('action')
    with s.lock:
        s.advance()
        if action == 'status':
            return 200,s.monitor.view(s)
        if action=='subtitle-settings':
            if not s.captions.configure(s.history.db,obj.get('languages')):
                return 400,'Choose one default and up to three different additional languages'
            s.prepare_captions()
            return 200,s.monitor.view(s)
        if action=='remove-pending':
            if not s.library.prep.remove_pending(obj.get('index'),obj.get('pending_id')):
                return 409,'Queue changed. Try again.'
            s.monitor.event('Skipped pending title')
            return 200,s.monitor.view(s)
        if action in ('play-selection','queue-selection'):
            if obj.get('version')!=s.library.version:
                return 409,'Catalogue changed. Try again.'
            return s.library.prep.select(s,obj.get('indices'),action=='play-selection',obj.get('resume') is True)
        if action=='history':
            progress=s.history.progress()
            return 200,dict(recent=s.history.recent(),progress={title:progress[str(path)] for title,path in s.catalog.items() if str(path) in progress},revision=s.history.revision)
        if action in ('prepare','batch','prepare-selection'):
            if obj.get('version')!=s.library.version:
                return 409,'Catalogue changed. Refresh and retry.'
            return s.library.prep.start(s,action,obj.get('indices'))
        if s.basic and action in ('auto','restart'):
            return 409,'AVI supports play and pause only'
        if action=='check-media':
            return s.library.check_media(s,obj)
        if action=='stop-check':
            s.library.check_stop=True
            return 200,s.monitor.view(s)
        if action=='media-details':
            lib=s.library
            if obj.get('version')!=lib.version:
                return 409,'Catalogue changed'
            return 200,dict(revision=lib.detail_revision,items=[
                (i,lib.details.get(p,{}),p in lib.prep.ready)
                for i,row in enumerate(lib.records or []) for p in (s.catalog[row['title']],)
                if p in lib.details or p in lib.prep.ready])
        if action == 'catalogue':
            return 200,dict(items=s.library.items(s),version=s.library.version)
        if action=='login-scan':
            s.library.start(s)
            return 200,s.monitor.view(s)
        if action == 'scan':
            if not s.library.start(s):
                return 409,'Scan already running or no media mount'
            return 200,s.monitor.view(s)
        if action in ('start','queue-add') and obj.get('version',s.library.version)!=s.library.version:
            return 409,'Catalogue changed. Select the title again.'
        if action == 'report':
            return 200,s.monitor.report()
        if action == 'start':
            code,_ = s.command('stream',title=obj.get('title'),party=True)
        elif action in ('stop','end-session'):
            code,_ = s.command(action)
        elif action == 'invite' and s.room:
            return 200,{'url':s.public+'/'+s.room+'/watch'}
        elif not s.host_key:
            return 409,'No active watch party'
        elif action in ('pause','resume'):
            code,_ = s.control(action)
        elif action == 'auto' and type(obj.get('value')) is bool:
            s.auto = obj['value']
            s.monitor.event('Automatic playback ' + ('on' if s.auto else 'off'))
            code = 200
        elif action == 'restart':
            s.history.save(s,'restarted')
            s.disconnect_media()
            s.media_revision += 1
            s.offset,s.anchor = 0,time.monotonic()
            s.history.begin(s)
            s.monitor.event('Restarted '+s.title)
            code = 200
        elif action in ('queue-add','queue-remove','queue-next','queue-move'):
            if action != 'queue-add' and obj.get('revision') != s.queue_revision:
                return 409,'Queue changed. Try again.'
            code,result = s.party_queue(action,obj)
            if code != 200:
                s.monitor.event('Queue error · '+result)
                return code,result
        else:
            return 400,'Unknown command'
        if code != 200:
            s.monitor.event('Failed · '+str(action))
            return code,'Command failed. Check the selection and session.'
        return 200,s.monitor.view(s)


class API(BaseHTTPRequestHandler):
    timeout = 12
    def log_message(self,*args):
        pass

    def do_POST(self):
        try:
            n = int(self.headers.get('Content-Length','0'))
            if self.path != '/control' or not 0 < n <= 16384:
                raise ValueError
            data = json.loads(self.rfile.read(n))
            if not isinstance(data,dict):
                raise ValueError
            code,out = dispatch(self.server.session,data)
        except (ValueError,TypeError):
            code,out = 400,'Invalid request'
        binary = isinstance(out,bytes)
        body = out if binary else json.dumps(out).encode()
        self.send_response(code)
        self.send_header('Content-Type','text/csv' if binary else 'application/json')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(body)


def context(folder):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(folder+'/server.crt',folder+'/server.key')
    ctx.load_verify_locations(folder+'/ca.crt')
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class SecureServer(ThreadingHTTPServer):
    def finish_request(self, sock, addr):
        sock.settimeout(12)
        try:
            with self.ctx.wrap_socket(sock,server_side=True) as tls:
                super().finish_request(tls,addr)
        except OSError:
            pass


def start(s):
    folder = os.getenv('BOOTH_TLS')
    if not folder:
        return
    server = SecureServer(('0.0.0.0',9443),API)
    server.session,server.ctx = s,context(folder)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    def tick():
        last = time.monotonic()
        while True:
            time.sleep(.5)
            with s.lock:
                s.advance()
                if time.monotonic()-last >= 5:
                    s.monitor.sample(s)
                    last = time.monotonic()
    threading.Thread(target=tick,daemon=True).start()
