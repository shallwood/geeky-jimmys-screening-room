"""Explicit, serial preparation of browser media outside the read-only NAS."""
import functools
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import engine
import workers
import uuid

GIB = 1024**3


def inspect(source, details=None):
    probe = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format',
            '-of','json',str(source)],timeout=30))
    video = next(x for x in probe['streams'] if x['codec_type']=='video' and not x.get('disposition',{}).get('attached_pic'))
    audio = next((x for x in probe['streams'] if x['codec_type']=='audio'),None)
    copy = video['codec_name']=='h264' and video.get('pix_fmt') in ('yuv420p','yuvj420p')
    sound = not audio or (audio['codec_name']=='aac' and audio.get('channels',3)<=2 and audio.get('profile','LC')=='LC')
    if details is not None:
        fmt=probe.get('format',{})
        direct=source.suffix.lower()=='.mp4' and copy and sound
        details.update(requirement='Ready' if direct else 'Video conversion' if not copy else
                       'Audio conversion' if not sound else 'Remux',
                       video=video['codec_name'].upper(),audio=audio['codec_name'].upper() if audio else 'No audio',
                       width=video.get('width'),height=video.get('height'),size=source.stat().st_size,
                       seconds=int(float(fmt.get('duration') or 0)))
    return video['index'],copy,sound


def preparation_mode(plan):
    _,copy,sound=plan
    return ('Remuxing' if sound else 'Converting audio') if copy else 'Converting video'


def va_args(device):
    return ['-vaapi_device',device]


def va_encoder():
    return ['-vf','scale=trunc(iw/2)*2:trunc(ih/2)*2,format=nv12,hwupload',
            '-c:v','h264_vaapi','-profile:v','high','-b:v','6M']


@functools.lru_cache(maxsize=1)
def gpu_test(device):
    try:
        result=subprocess.run(['ffmpeg','-nostdin','-v','error',*va_args(device),
            '-f','lavfi','-i','testsrc2=size=1920x1080:rate=24','-frames:v','8',
            *va_encoder(),'-f','null','-'],timeout=15,stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE)
        if result.returncode:
            print('Intel VA-API unavailable:',result.stderr.decode(errors='replace')[-400:],flush=True)
        return result.returncode==0
    except (OSError,subprocess.TimeoutExpired):
        return False


def convert(source, dest, job, plan=None):
    index,copy,sound = plan or inspect(source)
    args = ['ffmpeg' ,'-nostdin','-v','error','-threads','2','-i',str(source),'-map',
            '0:'+str(index),'-map','0:a:0?','-map_metadata','-1','-map_chapters','-1']
    if not copy and job.get('vaapi'):
        args[1:1]=va_args(job['vaapi'])
        args+=va_encoder()
    elif not copy and job.get('hardware'):
        args += ['-c:v','h264_videotoolbox','-b:v','6M','-pix_fmt','yuv420p',
                 '-vf','scale=trunc(iw/2)*2:trunc(ih/2)*2']
    else:
        args += ['-c:v','copy'] if copy else ['-c:v','libx264','-threads','2','-preset','veryfast',
            '-crf','22','-pix_fmt','yuv420p','-vf','scale=trunc(iw/2)*2:trunc(ih/2)*2']
    args += ['-c:a','copy'] if sound else ['-c:a','aac','-ac','2','-b:a','160k']
    seconds = engine.duration(source)
    temp = dest.with_suffix('.partial.mp4')
    job['mode'] = preparation_mode((index,copy,sound))
    try:
        proc = subprocess.Popen(args+['-progress','pipe:1','-y',str(temp)],stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,text=True)
        job['process'] = proc
        try:
            for line in proc.stdout:
                if job.get('cancelled'):
                    raise InterruptedError
                if line.startswith('out_time_us='):
                    value = line.strip().partition('=')[2]
                    if value.isdigit():
                        job['percent'] = min(99,int(int(value)/10000/seconds))
                    if shutil.disk_usage(dest.parent).free < job.get('reserve',3*GIB):
                        raise OSError('cache full')
            if proc.wait()!=0 or abs(engine.duration(temp)-seconds)>max(3,seconds*.01):
                raise ValueError('conversion incomplete')
            temp.replace(dest)
        finally:
            engine.reap(proc)
            proc.stdout.close()
            job.pop('process',None)
    finally:
        temp.unlink(missing_ok=True)


def dispatch(source,dest,job,plan=None):
    plan=plan or inspect(source)
    if workers.pool() and workers.request(source,dest,job,mode=preparation_mode(plan)):
        return
    if job.get('cancelled'):
        raise InterruptedError
    job.update(percent=0,fallback=job.pop('assigned',None))
    device=os.getenv('BOOTH_VAAPI')
    if device and not plan[1]:
        job.update(assigned='Ubuntu · Intel VA-API',mode='Testing H.264 encoder')
        if gpu_test(device):
            if job.get('cancelled'):
                raise InterruptedError
            job['vaapi']=device
            try:
                convert(source,dest,job,plan)
                return
            except (ValueError,subprocess.SubprocessError):
                job.update(percent=0,fallback='Intel VA-API',retry_reason='GPU encode failed')
            finally:
                job.pop('vaapi',None)
        else:
            job.update(fallback='Intel VA-API',retry_reason='Hardware test failed')
    if job.get('cancelled'):
        raise InterruptedError
    job['assigned']='Ubuntu · '+('Stream copy' if all(plan[1:]) else 'CPU')
    convert(source,dest,job,plan)


class Preparation:
    def __init__(self):
        self.cache = Path(os.environ['BOOTH_CACHE']) if os.getenv('BOOTH_CACHE') else None
        self.ready = {}
        self.failed=set()
        self.job = {}
        self.keys = {}
        self.pending = []
        self.pending_id=uuid.uuid4().hex
        self.worker = None

    def lookup(self,mapping):
        keys,ready = {},{}
        if self.cache:
            for p in set(mapping.values()):
                stat = p.stat()
                tag = hashlib.sha256(os.fsencode(p)+f'/{stat.st_size}/{stat.st_mtime_ns}'.encode()).hexdigest()
                keys[p] = self.cache/(tag+'.mp4')
                if keys[p].is_file():
                    ready[p] = keys[p]
        return keys,ready

    def status(self):
        data = {k:self.job[k] for k in ('busy','mode','percent','title','error','step','automatic') if k in self.job}
        data['opening']=bool(self.job.get('opening'))
        data['failed']=list(self.failed)
        data['pending_id']=self.pending_id
        data['pending'] = [t for t,_ in self.pending]
        data['workers']=[dict(name=m['name'],busy=bool(m.get('busy')),age=m['age'],
                            roots=[r for r in ('movies','tv') if r in m['roots']]) for m in workers.available().values()]
        if data.get('busy') and data.get('mode')!='Waiting for next slot':
            data['assigned']=self.job.get('assigned') or 'Ubuntu booth'
            data['fallback']=self.job.get('fallback')
            if data['fallback']:
                data['retry_reason']=self.job.get('retry_reason')
            data['elapsed']=int(time.monotonic()-self.job.get('started',time.monotonic()))
        return data

    def start(self,s,action,indices):
        lib = s.library
        if self.job.get('busy') or lib.info['running']:
            return 409,'Wait for current job'
        if not lib.records or not isinstance(indices,list) or not 1<=len(indices)<=(1000 if action=='prepare-selection' else 50) or not all(
                type(i) is int and 0<=i<len(lib.records) for i in indices):
            return 400,'Invalid selection size or title'
        titles = [lib.records[i]['title'] for i in indices]
        paths = [s.catalog[t] for t in titles]
        if action=='prepare-selection':
            if self.pending or not self.cache:
                return 409,'Wait for queue preparation to finish'
            pairs=list({p:(t,p) for t,p in zip(titles,paths) if p not in self.ready and
                lib.details.get(p,{}).get('requirement')!='Ready'}.values())
            if not pairs:
                return 409,'Already ready'
            titles,paths=zip(*pairs)
        elif action=='prepare':
            if any(p not in self.keys or p in self.ready for p in paths):
                return 400,'Select unprepared MKV or AVI files'
        elif any(p.suffix.lower()=='.avi' or self.ready.get(p,p).suffix.lower()!='.mp4' for p in paths):
            return 400,'Prepare MKV titles before queuing. AVI is play/pause only.'
        elif (s.token and (not s.host_key or s.basic)) or len(s.queue)+len(paths)>50:
            return 409,'No managed party or queue capacity exceeded'
        self.job = dict(busy=True,percent=0,mode='Checking files')
        threading.Thread(target=self.work,args=(s,action,list(zip(titles,paths)),s.token),daemon=True).start()
        return 200,s.monitor.view(s)

    def work(self,s,action,items,token):
        try:
            batch = []
            for i,(title,p) in enumerate(items,1):
                self.job.update(started=time.monotonic(),assigned=None,fallback=None,mode='Checking media',title=title,step=f'{i}/{len(items)}',percent=0)
                if not p.is_file() or p.resolve()!=p:
                    raise ValueError
                s.captions.prepare(p)
                if action=='prepare-selection':
                    result=self.resolve(p)
                    with s.lock:
                        if result!=p:
                            self.ready[p]=result
                        self.failed.discard(title)
                        s.library.detail_revision+=1
                        s.monitor.event('Checked '+title)
                elif action=='prepare':
                    if shutil.disk_usage(self.cache).free < 3*GIB:
                        raise OSError
                    dispatch(p,self.keys[p],self.job)
                    with s.lock:
                        self.ready[p]=self.keys[p]
                        s.library.bump()
                        s.monitor.event('Prepared '+title)
                else:
                    path = self.ready.get(p,p)
                    batch.append((title,path,engine.duration(path)))
            if batch:
                with s.lock:
                    if s.token!=token or len(s.queue)+len(batch)>50:
                        raise ValueError
                    if not token:
                        title,_,_ = batch.pop(0)
                        if s.command('stream',title=title,party=True)[0]!=200:
                            raise ValueError
                    s.queue.extend(batch)
                    s.queue_revision += 1
                    s.monitor.event(f'Added {len(batch)} queued titles')
                    s.advance()
            self.job.update(percent=100,mode='Complete')
        except Exception as exc:
            if action=='prepare-selection':
                with s.lock:
                    self.failed.add(title)
            self.job['error']='Job failed. Check media, free space and active party.'
            with s.lock:
                s.monitor.event('Media job failed · '+type(exc).__name__)
        finally:
            self.job['busy']=False

    def remove_pending(self,index,revision):
        if revision!=self.pending_id or type(index) is not int or not 0<=index<len(self.pending):
            return False
        self.pending.pop(index)
        self.pending_id=uuid.uuid4().hex
        if index==0 and not self.job.get('opening'):
            self.resume_at=0
            self.job.update(cancelled=True,skip=True)
            proc=self.job.get('process')
            if proc and proc.poll() is None:
                proc.terminate()
        return True

    def cancel(self):
        self.job.pop('skip',None)
        self.pending_id=uuid.uuid4().hex
        self.pending.clear()
        if self.job.get('automatic') and self.job.get('busy'):
            self.job['cancelled'] = True
            proc = self.job.get('process')
            if proc and proc.poll() is None:
                proc.terminate()

    def select(self,s,indices,play,resume=False):
        lib=s.library
        if lib.info['running'] or (self.job.get('busy') and
                (not self.job.get('automatic') or self.job.get('cancelled'))):
            return 409,'Wait for the current job'
        if not lib.records or not isinstance(indices,list) or not 1<=len(indices)<=1000 or not all(
                type(i) is int and 0<=i<len(lib.records) for i in indices):
            return 400,'Select 1–1000 titles'
        if play != (not s.token and not self.pending) or (s.token and not s.host_key):
            return 409,'Session changed. Refresh the console.'
        if len(self.pending)+len(s.queue)+len(indices)>1000:
            return 409,'Queue limit is 1000'
        if resume and not play:
            return 409,'Resume is available when idle'
        if resume:
            self.resume_at=0
            progress=s.history.progress()
            previous=[progress.get(str(s.catalog[lib.records[i]['title']])) for i in indices]
            latest=max(range(len(previous)),key=lambda i: (previous[i] or {}).get('order',0))
            remembered=previous[latest]
            if remembered:
                if remembered['ended']:
                    if latest+1<len(indices):
                        indices=indices[latest+1:]
                else:
                    indices=indices[latest:]
                    self.resume_at=remembered['position']
        elif play:
            self.resume_at=0
        for i in indices:
            title=lib.records[i]['title']
            self.pending.append((title,s.catalog[title]))
        self.pending_id=uuid.uuid4().hex
        if not self.job.get('busy'):
            self.job=dict(automatic=True,busy=True,mode='Checking media',percent=0)
            self.worker=threading.Thread(target=self.run_queue,args=(s,),daemon=True)
            self.worker.start()
        return 200,s.monitor.view(s)

    def start_opening(self,s,title,p,plan,dest):
        if (p.suffix.lower()!='.mkv' or not all(plan[1:]) or self.resume_at or
                os.getenv('BOOTH_FAST_START','1')!='1'):
            return
        clip=dest.with_suffix('.opening.mp4')
        try:
            duration=engine.duration(p)
            if duration<180:
                return
            self.job.update(mode='Preparing opening',assigned='Ubuntu · Stream copy')
            args=['ffmpeg','-nostdin','-v','error','-i',str(p),'-map','0:'+str(plan[0]),
                  '-map','0:a:0?','-t','120','-c','copy','-map_metadata','-1','-map_chapters','-1',
                  '-movflags','+faststart','-y',str(clip)]
            with subprocess.Popen(args,stderr=subprocess.DEVNULL) as proc:
                self.job['process']=proc
                try:
                    if proc.wait(timeout=20):
                        return
                finally:
                    engine.reap(proc)
                    self.job.pop('process',None)
            length=engine.duration(clip)
            if not 117<=length<=124 or not all(inspect(clip)[1:]):
                return
            with s.lock:
                if self.job.get('cancelled') or s.token or s.catalog.get(title)!=p:
                    return
                # Only the initial party command sees the complete opening clip.
                self.ready[p]=clip
                try:
                    code,_=s.command('stream',title=title,party=True)
                finally:
                    self.ready.pop(p,None)
                if code!=200:
                    return
                s.duration=duration
                s.opening_limit=length-1
                self.job.update(opening=clip,opening_token=s.token,assigned=None)
                self.pending.pop(0)
                self.pending_id=uuid.uuid4().hex
                s.control('resume')
                s.monitor.event('Playing opening while remuxing '+title)
        except (OSError,ValueError,subprocess.SubprocessError,StopIteration):
            return
        finally:
            if not self.job.get('opening'):
                clip.unlink(missing_ok=True)

    def resolve(self,p,opening=None):
        if not p.is_file() or p.resolve()!=p:
            raise ValueError('Unavailable source')
        if p in self.ready and self.ready[p].is_file():
            return self.ready[p]
        plan=inspect(p)
        if p.suffix.lower()=='.mp4' and all(plan[1:]):
            return p
        if not self.cache or shutil.disk_usage(self.cache).free < 3*GIB:
            raise OSError('Insufficient cache')
        stat=p.stat()
        tag=hashlib.sha256(os.fsencode(p)+f'/{stat.st_size}/{stat.st_mtime_ns}'.encode()).hexdigest()
        dest=self.cache/(tag+'.mp4')
        if not dest.is_file():
            if self.job.get('cancelled'):
                raise InterruptedError
            if opening:
                self.start_opening(*opening,p,plan,dest)
                if self.job.get('cancelled'):
                    raise InterruptedError
            dispatch(p,dest,self.job,plan)
        return dest

    def run_queue(self,s):
        while True:
            with s.lock:
                if self.job.pop('skip',False):
                    self.job.pop('cancelled',None)
                    self.job.pop('error',None)
                if not self.pending or self.job.get('cancelled'):
                    self.job.update(busy=False,mode='Cancelled' if self.job.get('cancelled') else 'Ready',percent=100)
                    return
                waiting = bool(s.token and len(s.queue)>=2)
                title,p=self.pending[0]
                if waiting:
                    self.job.update(title=title,mode='Waiting for next slot',percent=0)
                else:
                    self.job.update(started=time.monotonic(),assigned=None,fallback=None,title=title,percent=0,mode='Checking media')
            if waiting:
                time.sleep(.5)
                continue
            try:
                s.captions.prepare(p)
                path=self.resolve(p) if s.token else self.resolve(p,(s,title))
                duration=engine.duration(path)
                with s.lock:
                    if self.job.get('cancelled'):
                        continue
                    self.failed.discard(title)
                    s.library.detail_revision+=1
                    if path!=p:
                        self.ready[p]=path
                    if self.job.get('opening'):
                        if s.token==self.job['opening_token'] and s.path==self.job['opening']:
                            s.offset=s.position()
                            if s.anchor is not None:
                                s.anchor=time.monotonic()
                            s.opening_limit=None
                            s.path=path
                            s.duration=duration
                            s.media_revision+=1
                            s.disconnect_media()
                            s.monitor.event('Full remux ready · '+title)
                        continue
                    if not s.token:
                        if s.command('stream',title=title,party=True)[0]!=200:
                            raise ValueError('Cannot start')
                        if 0 < self.resume_at < s.duration:
                            s.offset=self.resume_at
                        s.control('resume')
                    else:
                        s.queue.append((title,path,duration))
                        s.queue_revision+=1
                        s.monitor.event('Queued '+title)
                        s.advance()
                    self.pending.pop(0)
                    self.pending_id=uuid.uuid4().hex
            except Exception as exc:
                with s.lock:
                    if self.job.get('cancelled'):
                        continue
                    if self.job.get('opening'):
                        if s.token==self.job['opening_token'] and s.path==self.job['opening']:
                            s.clear()
                    else:
                        self.pending.pop(0)
                    self.pending_id=uuid.uuid4().hex
                    self.resume_at=0
                    self.failed.add(title)
                    self.job['error']='Skipped '+title+'. Check file, codecs and free space.'
                    s.monitor.event('Skipped '+title+' · '+type(exc).__name__)
            finally:
                with s.lock:
                    clip=self.job.pop('opening',None)
                    self.job.pop('opening_token',None)
                if clip:
                    try:
                        clip.unlink(missing_ok=True)
                    except OSError:
                        pass
