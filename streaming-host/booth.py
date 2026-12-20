"""Private mTLS API and five-second container metrics."""
import re
import hashlib
import subprocess
import queue
import stat
import shutil
import sqlite3
import weakref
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


def disk_status(path):
    if not path:
        return None
    try:
        total,used,free=shutil.disk_usage(path)
    except OSError:
        return None
    if not total:
        return None
    level='critical' if free<3*1024**3 else 'low' if free<10*1024**3 or free<total*.1 else 'ok'
    return dict(total=total,used=used,free=free,level=level)


CACHE_FILE = re.compile(r'([a-f0-9]{64})(?:\.(audio|480|720))?\.mp4')


class CacheDimensions:
    """Probe at most one cached video at a time, outside the session lock."""
    def __init__(self,session):
        self.session=weakref.ref(session)
        try:
            self.values={r[0]:r[1] for r in session.history.db.execute(
                'SELECT signature,resolution FROM media_copies WHERE resolution IS NOT NULL')}
        except sqlite3.Error:
            self.values={}
        self.jobs=queue.Queue(maxsize=128)
        threading.Thread(target=self.run,daemon=True,name='cache-dimensions').start()

    def get(self,key,path):
        if key not in self.values and not self.jobs.full():
            self.values[key]=None
            self.jobs.put_nowait((key,path))
        return self.values.get(key)

    def run(self):
        while True:
            key,path=self.jobs.get()
            value=None
            try:
                if path.is_file() and not path.is_symlink():
                    raw=subprocess.check_output(['ffprobe','-v','error','-protocol_whitelist','file',
                        '-select_streams','V:0','-show_entries','stream=width,height',
                        '-of','csv=p=0:s=x',str(path)],timeout=6,stderr=subprocess.DEVNULL)
                    match=re.fullmatch(rb'([1-9]\d*)x([1-9]\d*)',raw.strip())
                    if match:
                        value='×'.join(n.decode() for n in match.groups())
            except (OSError,subprocess.SubprocessError):
                pass
            self.values[key]=value
            session=self.session()
            if value and session is not None:
                try:
                    with session.lock,session.history.db as db:
                        if path.is_file() and not path.is_symlink():
                            db.execute('INSERT OR REPLACE INTO media_copies(name,signature,resolution) VALUES(?,?,?)',
                                       (path.name,key,value))
                except sqlite3.Error:
                    pass
            del session
            self.jobs.task_done()


def cache_inventory(s, target_id=None, lock=None):
    """Under the room lock, resolve opaque IDs only from completed cache files."""
    lib=s.library
    prep=lib.prep
    cache=prep.cache
    if not cache or not cache.is_dir() or cache.is_symlink():
        return 409,'Media cache unavailable'
    if not hasattr(s.monitor,'dimensions'):
        s.monitor.dimensions=CacheDimensions(s)
    records={row['title']:row for row in lib.records or []}
    sources={p:t for t,p in s.catalog.items()}
    keys={path.stem:src for src,path in prep.keys.items() if path.parent==cache}
    queued={p for _,p in prep.pending}
    for title,path,_ in s.queue:
        queued.update((path,s.catalog.get(title)))
    working=set()
    working.update(prep.private_jobs)
    working.update(prep.background_jobs)
    if prep.job.get('busy'):
        working.update((prep.job.get('source'),s.catalog.get(prep.job.get('title'))))
    if prep.ahead and not prep.ahead['done'].is_set():
        working.add(prep.ahead['source'])
    busy_keys={p.name[:64] for p,j in prep.variants.items() if not j.get('finished')}
    active={s.path,s.source_file()} if s.token or s.active else set()
    active.update(prep.private_sources)
    quiet_keys={r['fingerprint'] for r in s.private.rows.values()
                if r['quiet'] and not r.get('error') and r['expires']>time.time()}
    items=[]
    names=set()
    for path in cache.iterdir():
        match=CACHE_FILE.fullmatch(path.name)
        if not match:
            continue
        try:
            st=path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or path in sources:
            continue
        names.add(path.name)
        key,q=match.groups()
        src=keys.get(key)
        title=sources.get(src)
        info=records.get(title,{})
        label=title or 'Unmatched copy · '+key[:12]
        group=info.get('group') or 'Standalone movies'
        if not title:
            group='Outside current catalogue'
        elif info.get('kind')=='show':
            season=info.get('season')
            group=(info.get('group') or 'TV')+(' · Season '+str(season) if season is not None else ' · Unknown season')
        base=cache/(key+'.mp4')
        related={path,base}
        if src is not None:
            related.add(src)
        reason=''
        if lib.info['running']:
            reason='Scanning'
        elif related & active:
            reason='In use'
        elif related & working or key in busy_keys:
            reason='Preparing'
        elif related & queued:
            reason='Queued'
        elif not title and (not lib.records or prep.job.get('busy')):
            reason='Waiting for catalogue or preparation'
        fingerprint=(path.name,st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns,label)
        uid=hashlib.sha256(repr(fingerprint).encode()).hexdigest()
        if target_id is not None:
            if target_id!=uid:
                continue
            with prep.cache_guard:
                fresh=path.lstat()
                if fresh!=st or fresh.st_ctime_ns!=st.st_ctime_ns:
                    return 409,'Copy changed. Refresh Storage.'
                locked=prep.locked(path)
                if lock is not None:
                    marker=path.with_suffix('.mp4.lock')
                    if lock and not locked:
                        with marker.open('xb'):
                            pass
                    elif not lock and locked:
                        marker.unlink()
                    s.monitor.event(('Locked' if lock else 'Unlocked')+' cached copy · '+label+' · '+(q or 'Main'))
                    return 200,dict(locked=lock)
                if locked or reason:
                    return 409,'Protected copy · '+(reason or 'Locked')
                path.unlink()
            s.history.note_copy(path,removed=True)
            s.monitor.dimensions.values.pop(uid,None)
            if src is not None and prep.ready.get(src)==path:
                prep.ready.pop(src)
            prep.variants.pop(path,None)
            lib.bump()
            lib.detail_revision+=1
            s.monitor.event('Removed cached copy · '+label+' · '+(q or 'Main'))
            return 200,dict(removed=st.st_size)
        resolution=None if q=='audio' else s.monitor.dimensions.get(uid,path)
        items.append(dict(id=uid,title=label,group=group,resolution=resolution,source=info.get('source',''),
                          quiet_session=q!='audio' and base.name in quiet_keys,
                          quality=q or 'main',size=st.st_size,locked=prep.locked(path),protected=reason))
    if target_id is not None:
        return 409,'Copy changed or already removed. Refresh Storage.'
    try:
        s.history.sync_copies(names)
    except sqlite3.Error:
        s.monitor.event('Could not save cache inventory')
    missing=[src for src,path in prep.ready.items() if path==prep.keys.get(src)
             and path.name not in names and not path.is_file()]
    if missing:
        for src in missing:
            prep.ready.pop(src,None)
        lib.bump()
        lib.detail_revision+=1
    return 200,dict(items=items)


def storage_snapshot(s):
    prep=s.library.prep
    cache=prep.cache
    root=os.getenv('BOOTH_CACHE')
    report=dict(sampled=int(time.time()),root=disk_status(root),media=disk_status(cache),
                migrated=bool(os.getenv('BOOTH_MEDIA_CACHE')),count=None,size=None,
                next_due=None,due_count=0,due_size=0)
    if cache:
        try:
            sizes=[p.stat().st_size for p in cache.iterdir()
                   if re.fullmatch(r'[0-9a-f]{64}(?:\.(?:audio|480|720))?\.mp4',p.name) and not p.is_symlink() and p.is_file()]
            report.update(count=len(sizes),size=sum(sizes))
        except OSError:
            pass
    with s.lock:
        report['deferred']=bool(prep.job.get('busy') or s.library.info['running'])
        report['history_ok']=not s.history.failed
        if cache and report['history_ok']:
            try:
                for _,_,due,size in prep.completed_cache(s):
                    if report['next_due'] is None or due<report['next_due']:
                        report['next_due']=due
                    if due<=report['sampled']:
                        report['due_count']+=1
                        report['due_size']+=size
            except sqlite3.Error:
                report['history_ok']=False
    return report


class Guest:
    """One anonymous player tab. Overlapping range requests share this meter."""
    def __init__(self,name,t):
        self.name=name
        self.joined=self.seen=self.sampled=t
        self.state=''
        self.height=self.mbps=None
        self.sent=self.previous=0
        self.lock=threading.Lock()
        self.metered=False
        self.host=self.audio=False

    def add(self,count):
        with self.lock:
            self.sent+=count
            self.metered=True

    def sample(self,t):
        with self.lock:
            if self.metered and t>self.sampled:
                self.mbps=round((self.sent-self.previous)*8e-6/(t-self.sampled),3)
            self.previous,self.sampled=self.sent,t

    def view(self,t):
        with self.lock:
            return dict(name=self.name,audio=self.audio,seconds=int(t-self.joined),state=self.state,
                        height=self.height,mbps=self.mbps,sent=self.sent if self.metered else None)


class Monitor:
    fields = ['cpu', 'ram', 'inbound', 'outbound', 'guests', 'ffmpeg']

    def __init__(self):
        self.storage=None
        self.cleanup_at=None
        self.events = deque(maxlen=120)
        self.reset()

    def reset(self):
        self.started = time.monotonic()
        self.finished = None
        self.rows = deque(maxlen=17280)
        self.people = {}
        self.host_joined=0
        self.joined = self.buffers = self.restarts = self.played = 0
        self.prev = counters()
        self.rx = self.tx = 0
        self.totals = {k: [0, 0, 0] for k in self.fields}
        self.events.clear()

    def event(self, message):
        self.events.appendleft([now(), message])

    def heartbeat(self, key, state, height="",host=False,audio=False):
        if state not in ('Playing','Paused','Buffering','Waiting','Error','Ended'):
            return
        t = time.monotonic()
        if host:
            key='host:'+key
        if key not in self.people:
            if len(self.people) >= 128:
                return
            if host:
                self.host_joined+=1
                label=f'Host {self.host_joined:02d}'
            else:
                self.joined += 1
                label = f'Guest {self.joined:02d}'
            self.people[key] = Guest(label,t)
            self.people[key].host=host
            self.event(label + ' joined')
        p = self.people[key]
        if p.state != state and state in ('Buffering','Error'):
            self.event(p.name + ' · ' + state)
            self.buffers += int(state == 'Buffering')
        p.seen,p.state,p.audio=t,state,audio
        p.height=int(height) if re.fullmatch(r'[1-9][0-9]{0,3}',height) else None

    def sample(self, session):
        if self.finished is not None:
            return
        t, c, ram, rx, tx = counters()
        old, cpu0, _, r0, t0 = self.prev
        elapsed = max(.001, t-old)
        self.prev = t,c,ram,rx,tx
        for k,p in list(self.people.items()):
            if t - p.seen > 15:
                self.event(p.name + ' left')
                del self.people[k]
            else:
                p.sample(t)
        def rate(a,b,scale):
            return None if a is None or b is None else round(max(0,a-b)*scale/elapsed,3)
        if rx is not None and r0 is not None:
            self.rx += max(0,rx-r0)
            self.tx += max(0,tx-t0)
        count = sum(proc is not None and proc.poll() is None for _,proc in session.active.values())
        count += int(session.library.prep.job.get("process") is not None)
        count += sum(job.get('process') is not None for job in list(session.library.prep.variants.values()))
        values = [rate(c,cpu0,.0001), None if ram is None else round(ram,2),
                  rate(rx,r0,.000008),rate(tx,t0,.000008),sum(not p.host for p in self.people.values()),count]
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
        return dict(s.snapshot(), storage=self.storage,cleanup_at=self.cleanup_at,title=s.title if s.token else '', party=bool(s.host_key), join_code=s.join_code, join_url=s.public+"/join",
                    subtitle_languages=s.captions.languages,subtitle_choices=list(subtitles.CODES),
                    subtitle_provider=bool(s.captions.url),
                    subtitle_service='OpenSubtitles' if s.captions.opensubs else 'HTTPS provider',
                    subtitle_result=s.captions.provider_status,
                    scan=s.library.snapshot(s),basic=s.basic,history_revision=s.history.revision,
                    saved_position=s.history.last[1] if s.history.last else None,
                    history_error=s.history.failed,
                    queue=[item[0] for item in s.queue], revision=s.queue_revision,
                    auto=s.auto, seconds=int(t-self.started) if s.token or self.finished else 0,
                    stats=self.summary(), rows=list(self.rows)[-60:], events=list(self.events)[:40],
                    hosts=[p.view(t) for p in self.people.values() if p.host],
                    guests=[p.view(t) for p in self.people.values() if not p.host])


def dispatch(s, obj):
    action = obj.get('action')
    if action=='library-folders':
        try:
            return 200,dict(folders=s.library.folders(obj.get('mount'),obj.get('folder')))
        except (ValueError,OSError,RuntimeError):
            return 400,'Cannot browse this folder. Check the mount.'
    with s.lock:
        if action in ('private-list','private-create','private-end'):
            return s.private.manage(obj)
        if action=='library-save':
            lib=s.library
            if obj.get('revision')!=lib.location_revision:
                return 409,'Locations changed. Reload Settings.'
            rows=obj.get('locations')
            try:
                lib.validate_locations(rows)
            except ValueError as exc:
                return 400,str(exc)
            if not lib.start(s,rows):
                return 409,'Wait for the current scan to finish.'
            return 200,s.monitor.view(s)
        s.advance()
        if action in ('cache-list','cache-delete','cache-lock'):
            lock=obj.get('locked') if action=='cache-lock' else None
            if action=='cache-lock' and type(lock) is not bool:
                return 400,'Choose lock or unlock'
            uid=obj.get('id') if action!='cache-list' else None
            if action!='cache-list' and (not isinstance(uid,str) or not re.fullmatch('[a-f0-9]{64}',uid)):
                return 400,'Invalid cache selection'
            try:
                code,result=cache_inventory(s,uid,lock)
            except OSError:
                return 409,'Cache unavailable or changed. Refresh Storage.'
            if uid and code==200:
                try:
                    s.monitor.storage=storage_snapshot(s)
                except OSError:
                    s.monitor.storage=None
            return code,result
        if action=='artwork':
            _,key,image=s.metadata.get(s.source_file())
            if s.token and image and key==obj.get('key'):
                return 200,image
            return 404,'Artwork unavailable'
        if action == 'status':
            return 200,s.monitor.view(s)
        if action=='subtitle-settings':
            if not s.captions.configure(s.history.db,obj.get('languages')):
                return 400,'Choose one default and up to three different additional languages'
            s.prepare_captions()
            return 200,s.monitor.view(s)
        if action=='remove-pending':
            if not s.library.prep.remove_pending(obj.get('index'),obj.get('pending_id'),s):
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
        elif action == 'host-view' and s.room and s.room_host:
            return 200,{'url':s.public+'/'+s.room+'/watch#host='+s.room_host}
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
        self.send_header('Content-Type',('image/jpeg' if data.get('action')=='artwork' else 'text/csv') if binary else 'application/json')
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
    import worker_https
    s.library.prep.load.start(lambda:s.library.prep.job.get("process"))
    worker_https.start(SecureServer,folder)
    server = SecureServer(('0.0.0.0',9443),API)
    server.session,server.ctx = s,context(folder)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    def disks():
        while True:
            try:
                s.monitor.storage=storage_snapshot(s)
            except Exception as exc:
                s.monitor.storage=None
                print('Storage readings unavailable',type(exc).__name__,flush=True)
            time.sleep(30)
    threading.Thread(target=disks,daemon=True,name='booth-disk-usage').start()
    def tick():
        last = time.monotonic()
        cleanup = last+60
        s.monitor.cleanup_at=int(time.time())+60
        while True:
            time.sleep(.5)
            with s.lock:
                s.advance()
                try:
                    s.private.tick()
                except Exception as exc:
                    print('Private screening update failed',type(exc).__name__,flush=True)
                if time.monotonic()>=cleanup:
                    delay=s.library.prep.expire_watched(s)
                    cleanup=time.monotonic()+delay
                    s.monitor.cleanup_at=int(time.time())+delay
                if time.monotonic()-last >= 5:
                    s.monitor.sample(s)
                    last = time.monotonic()
    threading.Thread(target=tick,daemon=True).start()
