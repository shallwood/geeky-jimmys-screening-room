"""Room-scoped WebVTT. Only the booth resolves media paths."""
import json
import sys
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler

CODES = dict(pair.split(':') for pair in (
    'en:eng ur:urd fr:fra es:spa de:deu it:ita pt:por ar:ara hi:hin pa:pan '
    'zh:zho ja:jpn ko:kor nl:nld ru:rus uk:ukr pl:pol tr:tur sv:swe da:dan '
    'fi:fin no:nor el:ell he:heb bn:ben ta:tam te:tel vi:vie th:tha id:ind '
    'fa:fas ro:ron cs:ces hu:hun tl:tgl ms:msa sw:swa mr:mar gu:guj kn:kan '
    'ml:mal ne:nep hr:hrv sk:slk sr:srp bg:bul ca:cat is:isl ga:gle cy:cym').split())
ALIASES = {v:k for k,v in CODES.items()}
ALIASES.update(fre='fr',ger='de',chi='zh',dut='nl',gre='el',per='fa',cze='cs',rum='ro')
LIMIT = 2*1024*1024
STAMP = re.compile(r'^(?:(\d{1,3}):)?([0-5]\d):([0-5]\d)\.(\d{3})$')


def language(tag, fallback):
    code = re.split(r'[-_. ]',tag.lower())[0]
    if code in ('','und','default','forced','sdh','cc'):
        return fallback
    return ALIASES.get(code,code if code in CODES else None)


def milliseconds(value):
    match=STAMP.fullmatch(value)
    if not match:
        raise ValueError('Invalid cue time')
    h,m,s,ms=match.groups()
    return ((int(h or 0)*60+int(m))*60+int(s))*1000+int(ms)


def validate(raw,duration):
    if len(raw)>LIMIT:
        raise ValueError('Large track')
    text=raw.decode('utf-8-sig').replace('\r','').strip()
    if not text.startswith('WEBVTT\n') or '\x00' in text:
        raise ValueError('Invalid track')
    last=-1
    for cue in re.split(r'\n\s*\n',text)[1:]:
        lines=cue.splitlines()
        if not lines or lines[0].startswith('NOTE'):
            continue
        i=0 if '-->' in lines[0] else 1
        if len(lines)<i+2:
            raise ValueError('Empty cue')
        a,b=lines[i].split('-->')
        start,end=milliseconds(a.strip()),milliseconds(b.split()[0])
        if start<last or end<=start or (duration and start>=duration*1000+1000):
            raise ValueError('Out of range cue')
        last=start
    if last<0:
        raise ValueError('No cues')
    return raw


def run(args):
    return subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,timeout=60,check=True).stdout


def extract(path,index,duration):
    fmt={'.vtt':'webvtt','.srt':'srt','.ass':'ass','.ssa':'ass'}.get(path.suffix.lower())
    demux=['-f',fmt] if fmt else []
    return validate(run(['ffmpeg','-nostdin','-v','error','-protocol_whitelist','file',
        *demux,'-i',str(path),'-map',f'0:{index}','-c:s','webvtt','-f','webvtt','pipe:1']),duration)


def sources(path,default):
    tracks={}
    for folder in [path.parent,path.parent/'Subs',path.parent/'Subtitles']:
        if folder.is_symlink() or not folder.is_dir():
            continue
        for side in sorted(folder.iterdir()):
            if side.suffix.lower() not in ('.vtt','.srt','.ass','.ssa') or side.is_symlink():
                continue
            stem=side.stem.casefold()
            base=path.stem.casefold()
            if stem!=base and not stem.startswith(base+'.'):
                continue
            code=language(stem[len(base):].strip('.'),default)
            if code and side.is_file() and 0<side.stat().st_size<=LIMIT:
                tracks.setdefault(code,[]).append((side,0))
    try:
        info=json.loads(run(['ffprobe','-v','error','-protocol_whitelist','file','-select_streams','s',
            '-show_entries','stream=index,codec_name:stream_tags=language','-of','json',str(path)]))
        for track in info.get('streams',[]):
            if track['codec_name'] in ('subrip','ass','ssa','mov_text','webvtt','text'):
                code=language(track.get('tags',{}).get('language',''),default)
                if code:
                    tracks.setdefault(code,[]).append((path,track['index']))
    except (ValueError,OSError,subprocess.SubprocessError):
        pass
    return tracks


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def fetch(url,title,code,duration):
    if urlsplit(url).scheme!='https':
        raise ValueError('HTTPS required')
    query=urlencode(dict(title=title,language=code))
    with build_opener(NoRedirect).open(url+'?'+query,timeout=10) as response:
        data=response.read(LIMIT+1)
    return validate(data,duration)


def failure_reason(exc):
    status=getattr(exc,'code',None)
    if status in (401,403):
        return 'Subtitle service denied access.'
    if status==406:
        return 'Subtitle download limit reached.'
    if status==429 or str(exc)=='Provider cooldown':
        return 'Subtitle service is temporarily rate limited.'
    if status:
        return f'Subtitle service returned HTTP {status}.'
    if type(exc) is LookupError:
        return 'No matching subtitles found.'
    if isinstance(exc,(URLError,TimeoutError,subprocess.TimeoutExpired)):
        return 'Subtitle request failed or timed out.'
    if isinstance(exc,(KeyError,IndexError,json.JSONDecodeError)):
        return 'Unexpected subtitle service response.'
    if isinstance(exc,(subprocess.CalledProcessError,ValueError)):
        return 'Subtitle file or download link failed validation.'
    return 'Subtitle lookup failed.'


class Subtitles:
    def __init__(self,db):
        db.execute('CREATE TABLE IF NOT EXISTS caption_settings(id INTEGER PRIMARY KEY, languages TEXT)')
        row=db.execute('SELECT languages FROM caption_settings WHERE id=1').fetchone()
        self.languages=json.loads(row[0]) if row else ['en']
        self.url=os.getenv('SUBTITLE_PROVIDER','')
        self.provider_status='Configured' if self.url else ''
        self.opensubs=None
        if not self.url and os.getenv('OPENSUBTITLES_API_KEY'):
            from opensubtitles_api import Provider
            self.opensubs=Provider()
            self.url='opensubtitles'
            self.provider_status='Configured · awaiting first lookup'
        self.lock=threading.Lock()
        self.entries={}
        self.jobs=[]
        self.running=False
        self.attempts=[]

    def configure(self,db,languages):
        if (not isinstance(languages,list) or not 1<=len(languages)<=4 or
            any(not isinstance(c,str) or c not in CODES for c in languages) or
            len(set(languages))!=len(languages)):
            return False
        with db:
            db.execute('INSERT OR REPLACE INTO caption_settings VALUES(1,?)',(json.dumps(languages),))
        self.languages=languages
        self.clear()
        return True

    def clear(self):
        with self.lock:
            self.entries.clear()
            self.jobs.clear()

    def prepare(self,path,duration=None,active=False):
        with self.lock:
            if path in self.entries:
                entry=self.entries[path]
                if duration:
                    entry['duration']=duration
                return
            if len(self.entries)>=8:
                if not active:
                    return
                self.entries.pop(next(iter(self.entries)))
            entry=dict(duration=duration,options={},state={},data={},reasons={},scanning=True)
            self.entries[path]=entry
            self.enqueue(path,entry,None)

    def enqueue(self,path,entry,code):
        self.jobs.append((path,entry,code))
        if not self.running:
            self.running=True
            threading.Thread(target=self.worker,daemon=True).start()

    def request(self,path,code):
        with self.lock:
            entry=self.entries.get(path)
            if not entry or code not in CODES:
                return False
            if code in entry['state']:
                return True
            if code not in entry['options'] and not self.url:
                return False
            now=time.monotonic()
            self.attempts=[t for t in self.attempts if now-t<60]
            if len(self.attempts)>=12:
                return False
            self.attempts.append(now)
            entry['state'][code]='preparing'
            self.enqueue(path,entry,code)
            return True

    def worker(self):
        while True:
            with self.lock:
                if not self.jobs:
                    self.running=False
                    return
                path,entry,code=self.jobs.pop(0)
                if self.entries.get(path) is not entry:
                    continue
            if code is None:
                try:
                    options=sources(path,self.languages[0])
                except Exception:
                    options={}
                with self.lock:
                    if self.entries.get(path) is entry:
                        entry.update(options=options,scanning=False)
                        for lang in self.languages:
                            if lang not in entry['state'] and (lang in options or self.url):
                                entry['state'][lang]='preparing'
                                self.enqueue(path,entry,lang)
                continue
            data=None
            reason="Could not read the local subtitle track."
            for src,index in entry['options'].get(code,[]):
                try:
                    data=extract(src,index,entry['duration'])
                    break
                except Exception:
                    continue
            if not data and self.url:
                try:
                    data=(self.opensubs.fetch(path,code,entry['duration']) if self.opensubs
                          else fetch(self.url,path.stem,code,entry['duration']))
                    try:
                        import caption_writer
                        caption_writer.send(path,code,data)
                        self.provider_status='Last download saved beside video'
                    except (OSError,ValueError) as exc:
                        self.provider_status='Last download in memory only · check share permissions and writer'
                        print('Downloaded subtitles available in memory only',type(exc).__name__,file=sys.stderr)
                except Exception as exc:
                    reason=failure_reason(exc)
                    self.provider_status=f'{code.upper()} · {reason}'
                    print('Subtitle provider',type(exc).__name__,getattr(exc,'code',''),code,reason,file=sys.stderr)
            with self.lock:
                if self.entries.get(path) is entry:
                    entry['state'][code]='ready' if data else 'unavailable'
                    if data:
                        entry['data'][code]=data
                    else:
                        entry['reasons'][code]=reason

    def status(self,path):
        with self.lock:
            item=self.entries.get(path,{})
            states=dict.fromkeys(item.get('options',{}),'available')
            states.update(item.get('state',{}))
            return dict(default=self.languages[0],states=states,reasons=dict(item.get('reasons',{})),scanning=item.get('scanning',False),
                        provider=bool(self.url),languages=list(CODES) if self.url else [])

    def get(self,path,code):
        with self.lock:
            return self.entries.get(path,{}).get('data',{}).get(code)
