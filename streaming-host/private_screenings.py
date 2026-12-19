"""Private bearer links. All session mutations run under the booth lock."""
import base64
import http.client
import json
import math
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import parse_qs

import engine

TTL = 72 * 3600


def mail_settings():
    return tuple(os.getenv(k) for k in
                 ('MAILJET_API_KEY', 'MAILJET_SECRET_KEY', 'MAILJET_FROM_EMAIL'))


def invite(address, link):
    key, secret, sender = mail_settings()
    if not all((key, secret, sender)):
        return 'Email not configured'
    auth = base64.b64encode(f'{key}:{secret}'.encode()).decode()
    body = json.dumps({'Messages': [{'From': {'Email': sender},
        'To': [{'Email': address}], 'Subject': 'Your private screening is ready',
        'TextPart': 'Watch or resume your private screening here. Keep this link private.\n'+link}]})
    conn = http.client.HTTPSConnection('api.mailjet.com', timeout=12)
    try:
        conn.request('POST', '/v3.1/send', body, {'Authorization': 'Basic '+auth,
                                                 'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status == 200 and json.load(response)['Messages'][0]['Status'] == 'success':
            return 'Email accepted by Mailjet'
    finally:
        conn.close()
    return 'Email failed'


class Screenings:
    def __init__(self, session):
        self.s = session
        self.prep = session.library.prep
        self.db = session.history.db
        self.db.execute('CREATE TABLE IF NOT EXISTS private_sessions(id TEXT PRIMARY KEY, data TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS private_retention(source TEXT PRIMARY KEY, updated INTEGER)')
        self.prep.private_retention = dict(self.db.execute('SELECT source,updated FROM private_retention'))
        self.rows = {}
        self.live = {}
        for key, data in self.db.execute('SELECT id,data FROM private_sessions'):
            row = json.loads(data)
            if row['mail'] == 'Sending':
                row['mail'] = 'Delivery unknown'
            self.rows[key] = row
            self.live[key] = {}
        self.protect()

    def protect(self):
        self.prep.private_sources = {Path(r['src']) for r in self.rows.values() if not r.get('error')}

    def save(self, row):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO private_sessions VALUES (?,?)',
                            (row['id'], json.dumps(row)))

    def drop(self, row):
        key = row['id']
        with self.db:
            stamp = int(row['expires']-TTL if row['completed'] or row['expires']<=time.time() else time.time())
            self.db.execute('INSERT INTO private_retention VALUES (?,?) ON CONFLICT(source) DO UPDATE SET updated=max(updated,excluded.updated)',(row['src'],stamp))
            self.db.execute('DELETE FROM private_sessions WHERE id=?', (key,))
        self.prep.private_retention[row['src']] = max(stamp,self.prep.private_retention.get(row['src'],0))
        self.rows.pop(key)
        self.live.pop(key)['closed'] = True
        self.protect()
        self.clean_low(Path(row['src']))

    def clean_low(self, src, completed=False):
        s = self.s
        if not (s.token and s.source_file() == src) and not s.active and not s.queue and not self.prep.pending:
            self.prep.finish_low_copies(src,private_done=completed)

    def link(self, row):
        return self.s.public+'/private/'+row['token']+'/watch'

    def manage(self, obj):
        action = obj['action']
        lib = self.s.library
        if action == 'private-create':
            if len(self.rows) >= 2:
                return 409, 'End a private session first.'
            title = obj.get('title')
            address = obj.get('email', '')
            if not isinstance(address, str) or len(address)>254 or (address and not re.fullmatch(r'[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+',address)):
                return 400, 'Check the email address.'
            if (lib.info['running'] or obj.get('version') != lib.version or not isinstance(title,str)
                    or title not in self.s.catalog or self.s.catalog[title] not in self.prep.keys):
                return 409, 'Refresh the catalogue and select a title.'
            src = self.s.catalog[title]
            key = secrets.token_hex(12)
            row = dict(id=key, token=secrets.token_urlsafe(32), title=title, src=str(src),
                       fingerprint=self.prep.keys[src].name, quiet=obj.get('quiet') is True,
                       email=address, mail='Pending' if address else '', position=0,
                       expires=time.time()+TTL, duration=0, completed=False)
            self.save(row)
            self.rows[key] = row
            self.live[key] = {}
            self.protect()
        elif action == 'private-end':
            row = self.rows.get(str(obj.get('id')))
            if not row:
                return 404, 'Session already ended.'
            self.drop(row)
        elif action != 'private-list':
            return 400, 'Unknown action'
        return 200, dict(mail_configured=all(mail_settings()),items=[self.view(r) for r in self.rows.values()])

    def view(self, row):
        live = self.live[row['id']]
        data = {k:row[k] for k in ('id','title','email','mail','position','duration','expires','quiet')}
        status = row.get('error') or live.get('stage','Waiting for booth')
        if live.get('path') and time.time()<row['expires']:
            data['url'] = self.link(row)
            online = time.time()-live.get('last',0)<10
            status = 'Completed' if row['completed'] else live['state'] if online else 'Paused' if row['position'] else 'Ready'
            data.update(connected=online, resolution=live.get('resolution',''), mbps=live.get('rate',0) if online else 0)
        return dict(data,status=status)

    def deliver(self, row):
        try:
            result = invite(row['email'],self.link(row))
        except Exception:
            result = 'Email failed'
        with self.s.lock:
            if row['id'] in self.rows:
                row['mail'] = result
                self.save(row)

    def tick(self):
        for row in list(self.rows.values()):
            if time.time() >= row['expires']:
                self.drop(row)
                continue
            live = self.live[row['id']]
            if live.get('dirty') and time.time()-live.get('saved',0)>=4:
                self.save(row)
                live.update(saved=time.time(),dirty=False)
            if row.get('error') or self.s.library.info['running']:
                continue
            src = Path(row['src'])
            base = self.prep.keys.get(src)
            if not base and not self.s.library.records and not self.s.library.info.get('error'):
                continue
            if not base or base.name != row['fingerprint']:
                row['error'] = 'Source changed or unavailable'
            elif live.get('path'):
                continue
            else:
                self.prepare(row, live, src)
            if row.get('error'):
                live['closed'] = True
                live.pop('path',None)
                self.save(row)
                self.protect()

    def prepare(self, row, live, src):
        p = self.prep
        if 'job' not in live and src in p.ready and not p.ready[src].is_file():
            p.ready.pop(src)
        if 'job' not in live:
            if p.job.get('busy') or p.pending:
                return
            # Use the manual preparation lane. Never enqueue private media in the room.
            p.job = live['job'] = dict(private=True, busy=True, manual=True, percent=0, mode='Checking files')
            threading.Thread(target=p.work,args=(self.s,'prepare-selection',[(row['title'],src)],None),
                             daemon=True).start()
            return
        job = live['job']
        if job['busy']:
            live['stage'] = f"{job['mode']} · {job['percent']}%"
            return
        if job.get('error') or not job.get('private_result'):
            row['error'] = job.get('error') or 'Preparation failed'
            return
        audio = p.variant_status(src)['audio']
        if audio == 'failed':
            row['error'] = 'Audio preparation failed'
            return
        if audio != 'ready':
            live['stage'] = 'Preparing audio · '+audio
            return
        path, duration = job['private_result']
        if not path.is_file() or path.is_symlink():
            row['error'] = 'Prepared video unavailable'
            return
        self.s.captions.prepare(src,duration,active=True)
        if not row['duration']:
            row['expires'] = time.time()+TTL
        row['duration'] = duration
        send = row['mail']=='Pending'
        if send:
            row['mail'] = 'Sending'
        self.save(row)
        live.update(path=path, bytes=0, stamp=time.monotonic())
        if send:
            threading.Thread(target=self.deliver,args=(row,),daemon=True).start()

    def progress(self, h, row, live):
        try:
            pos = float(h.headers['X-Position'])
            height = int(h.headers['X-Video-Height'])
            state = h.headers['X-Playback']
            if not math.isfinite(pos) or not 0<=pos<=row['duration']+2 or not 0<=height<=16384 or state not in ('Playing','Paused','Ended','Buffering','Waiting','Error'):
                raise ValueError
        except (ValueError,TypeError):
            return h.reply(400)
        now = time.time()
        # A paused page left on a second device must not overwrite a playing viewer.
        viewer = h.headers.get('X-Guest','')
        if live.get('viewer') != viewer and now-live.get('last',0)<10 and state!='Playing':
            return h.reply(204)
        live['viewer'] = viewer
        elapsed = time.monotonic()-live['stamp']
        if elapsed>=2:
            live.update(rate=round(live['bytes']*8/elapsed/1e6,2),bytes=0,stamp=time.monotonic())
        live.update(last=now,state=state,resolution='Audio' if h.headers.get('X-Audio-Only')=='1' else f'{height}p')
        done = state=='Ended' and pos>=row['duration']-2
        if row['completed'] and state!='Playing':
            return h.reply(204)
        if pos!=row['position'] or done!=row['completed']:
            row.update(position=min(pos,row['duration']),completed=done,expires=now+TTL)
            live['dirty']=True
        if live.get('dirty') and (done or state!='Playing' or now-live.get('saved',0)>=4):
            self.save(row)
            live.update(saved=now,dirty=False)
        if done:
            src=Path(row['src'])
            if all(r['completed'] for r in self.rows.values() if r['src']==str(src)):
                self.clean_low(src,completed=True)
        return h.reply(204)

    def serve(self,h,party):
        path,_,query=h.path.partition('?')
        parts=path.split('/')
        post=h.command=='POST'
        with self.s.lock:
            row=next((r for r in self.rows.values() if secrets.compare_digest(parts[2].encode(),r['token'].encode())),None)
            if not row or time.time()>=row['expires']:
                return h.reply(404)
            live=self.live[row['id']]
            if not live.get('path'):
                return h.reply(503 if row['duration'] and not row.get('error') else 404)
            src=Path(row['src'])
            route=parts[3:]
            p=self.prep
            if post:
                if route==['progress'] and h.headers.get('X-Screening')=='1':
                    return self.progress(h,row,live)
                if len(route)==3 and route[1]=='1':
                    if route[0]=='quality' and route[2] in ('480','720') and h.headers.get('X-Quality')=='1':
                        return h.reply(202 if p.request_variant(src,route[2],row['title']) else 409)
                    if route[0]=='subtitles' and h.headers.get('X-Subtitle')=='1':
                        return h.reply(202 if self.s.captions.request(src,route[2]) else 409)
                return h.reply(404)
            if route==['watch']:
                return h.reply(200,party,'text/html; charset=utf-8')
            if route==['status']:
                title,art,_=self.s.metadata.get(src)
                self.s.captions.prepare(src,row['duration'],active=True)
                data=dict(state='playing',media_revision=1,seek_revision=0,title=title or row['title'],
                          artwork=art,position=0 if row['completed'] else row['position'],
                          duration=row['duration'],quiet=row['quiet'],qualities=p.variant_status(src),
                          captions=self.s.captions.status(src))
                return h.reply(200,json.dumps(data).encode())
            if route==['artwork']:
                _,key,image=self.s.metadata.get(src)
                if image and query=='v='+key:
                    return h.reply(200,image,'image/jpeg')
            if len(route)==3 and route[:2]==['subtitles','1']:
                track=self.s.captions.get(src,route[2])
                if track:
                    return h.reply(200,track,'text/vtt; charset=utf-8')
            if route!=['movie.mp4']:
                return h.reply(404)
            q=parse_qs(query).get('q',['high'])[0]
            media=live['path'] if q=='high' else p.variant_path(src,q)
            if not media or media.is_symlink() or not media.is_file():
                return h.reply(404)
        class Meter:
            def add(self,count):
                if live.get('closed') or time.time()>=row['expires']:
                    raise ConnectionAbortedError
                live['bytes']+=count
        return h.send_mp4(media,Meter())
