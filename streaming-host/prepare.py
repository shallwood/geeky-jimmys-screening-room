"""Ordered playback with parallel preparation of browser media outside the read-only NAS."""
import telemetry
from collections import deque
import re
import sqlite3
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
import weakref

GIB = 1024**3


def fingerprint(source):
    stat=source.stat()
    return hashlib.sha256(os.fsencode(source)+f'/{stat.st_size}/{stat.st_mtime_ns}'.encode()).hexdigest()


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
    quality=job.get('quality')
    if quality=='audio':
        args=args[:args.index('-map')]+['-map','0:a:0','-vn','-map_metadata','-1','-map_chapters','-1']
    elif copy and not quality:
        args+=['-c:v','copy']
    else:
        width,height,rate={None:(1920,1080,'6M'),'720':(1280,720,'2500k'),
                           '480':(854,480,'1000k')}[quality]
        scale=(f"scale='min(iw,{width})':'min(ih,{height})':"
               "force_original_aspect_ratio=decrease:force_divisible_by=2")
        if job.get('vaapi'):
            args[1:1]=va_args(job['vaapi'])
            args+=['-vf',scale+',format=nv12,hwupload','-c:v','h264_vaapi','-profile:v','high']
        else:
            args+=['-vf',scale,'-pix_fmt','yuv420p']
            args+=['-c:v','h264_videotoolbox'] if job.get('hardware') else [
                '-c:v','libx264','-threads','2','-preset','veryfast']
        args+=['-b:v',rate,'-maxrate',rate,'-bufsize',str(width*5000)]
    args+=['-c:a','copy'] if sound and not quality and copy else ['-c:a','aac','-ac','2','-b:a','96k']
    args+=['-movflags','+faststart']
    seconds = engine.duration(source)
    temp = dest.with_suffix('.partial.mp4')
    job['mode'] = preparation_mode((index,copy,sound))
    try:
        proc = subprocess.Popen(args+['-progress','pipe:1','-y',str(temp)],stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,text=True)
        job['process'] = proc
        try:
            block={}
            for line in proc.stdout:
                key,_,value=line.strip().partition('=')
                block[key]=value
                if key=='progress':
                    job['performance']=telemetry.progress(block,seconds)
                    block={}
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


_local_video_lock=threading.Lock()


def dispatch(source,dest,job,plan=None):
    plan=plan or inspect(source)
    if job.get('quality') in ('480','720'):
        plan=(plan[0],False,False)
    # Recheck both remote workers and the local encoder while capacity is
    # exhausted. A busy local encoder must not strand a newly idle Mac.
    job['_attempted_workers']=set()
    try:
        while True:
            if job.get('cancelled'):
                raise InterruptedError
            if job.get('defer') and job['defer']():
                job.update(mode='Waiting for playback',assigned=None,percent=0)
                time.sleep(.25)
                continue
            if workers.pool() and workers.request(source,dest,job,mode=preparation_mode(plan)):
                return
            if plan[1]:
                workers.release_priority(job)
                return local_convert(source,dest,job,plan)
            if workers.claim_local(source,job,_local_video_lock):
                try:
                    return local_convert(source,dest,job,plan)
                finally:
                    _local_video_lock.release()
            job.update(mode='Waiting for worker',assigned=None,percent=0)
            time.sleep(.25)
    finally:
        job.pop('_attempted_workers',None)


def local_convert(source,dest,job,plan):
    if job.get('cancelled'):
        raise InterruptedError
    job.update(performance={},percent=0,fallback=job.pop('assigned',None))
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
                job.update(performance={},percent=0,fallback='Intel VA-API',retry_reason='GPU encode failed')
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
        self.load=telemetry.Sampler()
        folder=os.getenv('BOOTH_MEDIA_CACHE') or os.getenv('BOOTH_CACHE')
        self.cache=Path(folder) if folder else None
        self.private_jobs={}
        self.background={}
        self.background_jobs={}
        self.output_locks=weakref.WeakValueDictionary()
        self.private_sources=set()
        self.private_retention={}
        self.ready = {}
        self.cache_guard=threading.RLock()
        self.variants={}
        self.audio_queue=deque()
        self.audio_lock=threading.Lock()
        self.variant_locks={q:threading.Lock() for q in ('audio','480','720')}
        self.failed=set()
        self.job = {}
        self.keys = {}
        self.pending = []
        self.pending_id=uuid.uuid4().hex
        self.worker = None
        self.ahead = {}

    def output_lock(self,dest):
        # Never wait on a conversion while holding the session lock.
        with self.cache_guard:
            return self.output_locks.setdefault(dest,threading.Lock())

    def mark_ready(self,s,source,path):
        self.ready[source]=path
        if path==self.keys.get(source):
            s.history.note_copy(path)

    def lookup(self,mapping,copies=None):
        keys,ready = {},{}
        if self.cache:
            for p in set(mapping.values()):
                tag = fingerprint(p)
                keys[p] = self.cache/(tag+'.mp4')
                if copies is not None and keys[p].name not in copies:
                    continue
                if keys[p].is_file() and not keys[p].is_symlink():
                    ready[p] = keys[p]
        return keys,ready

    def variant_path(self,source,q):
        base=self.keys.get(source)
        if not base or q not in ('audio','480','720'):
            return None
        return base.with_suffix('.'+q+'.mp4')

    def variant_status(self,source):
        result={}
        for q in ('audio','480','720'):
            path=self.variant_path(source,q)
            if path and not path.is_symlink() and path.is_file():
                result[q]='ready'
            elif path in self.variants:
                job=self.variants[path]
                result[q]='failed' if job.get('failed') else str(job.get('percent',0))+'%'
        if 'audio' not in result:
            result['audio']='failed'
        return result

    def request_variant(self,source,q,title=None):
        # Entry points hold the room lock. Each quality owns its temporary file.
        path=self.variant_path(source,q)
        if not path or path.is_symlink():
            return False
        if path.is_file() or (path in self.variants and not self.variants[path].get('failed')):
            return True
        source_key=self.keys[source]
        job=self.variants[path]=dict(quality=q,percent=0,title=title,started=time.monotonic())
        def build():
            try:
                with self.variant_locks[q]:
                    if job.get('cancelled') or self.keys.get(source)!=source_key:
                        raise InterruptedError
                    if shutil.disk_usage(path.parent).free<3*GIB:
                        raise OSError('cache full')
                    if q=='audio':
                        job.update(assigned='Ubuntu · CPU',mode='Converting audio')
                        convert(source,path,job)
                    else:
                        try:
                            dispatch(source,path,job)
                        finally:
                            # A worker may publish just as the room clock reaches the end.
                            if job.get('discard'):
                                self.remove_low_copy(path)
            except Exception as exc:
                job['failed']=True
                if not isinstance(exc,InterruptedError):
                    print('Quality preparation failed',q,type(exc).__name__,flush=True)
            finally:
                job['finished']=True
        if q=='audio':
            # Bound CPU load and thread count even for a full season.
            with self.audio_lock:
                self.audio_queue.append(build)
                if len(self.audio_queue)==1:
                    threading.Thread(target=self.drain_audio,daemon=True,name='audio-only').start()
        else:
            threading.Thread(target=build,daemon=True).start()
        return True

    def drain_audio(self):
        while True:
            with self.audio_lock:
                build=self.audio_queue[0]
            build()
            with self.audio_lock:
                self.audio_queue.popleft()
                if not self.audio_queue:
                    return

    @staticmethod
    def locked(path):
        # A missing marker is the only positive indication that removal is safe.
        try:
            path.with_suffix('.mp4.lock').lstat()
        except FileNotFoundError:
            return False
        except OSError:
            pass
        return True

    def remove_low_copy(self,path):
        if not path or path.parent!=self.cache or not re.fullmatch(r'[0-9a-f]{64}\.(480|720)\.mp4',path.name):
            return False
        try:
            with self.cache_guard:
                if path.is_symlink() or not path.is_file() or self.locked(path):
                    return False
                path.unlink()
                return True
        except OSError:
            print('Low resolution cleanup deferred',flush=True)
            return False

    def finish_low_copies(self,source,private_done=False):
        if not private_done and source in self.private_sources:
            return 0
        removed=0
        for q in ('480','720'):
            path=self.variant_path(source,q)
            job=self.variants.pop(path,None)
            if job is not None:
                job.update(discard=True,cancelled=True)
            removed+=self.remove_low_copy(path)
        return removed

    def stop_variants(self,keep_audio=False):
        for path,job in list(self.variants.items()):
            if any(self.variant_path(src,job['quality'])==path for src in self.private_sources):
                continue
            if job['quality']=='audio' and (keep_audio or any(
                    self.variant_path(src,'audio')==path for src in self.background_jobs)):
                continue
            job['cancelled']=True
            self.variants.pop(path,None)

    def prepare_audio(self,source,title):
        if source in self.keys and source.is_file() and source.resolve()==source:
            self.request_variant(source,'audio',title)

    def completed_cache(self,s):
        """Shared retention policy for the dashboard and the cleanup pass."""
        protected={path for _,path,_ in s.queue}
        if s.active or (s.token and s.state!='ended'):
            protected.add(s.path)
        pending={src for _,src in self.pending} | self.private_sources | self.background.keys()
        played=dict(s.history.db.execute(
            "SELECT source, updated FROM plays WHERE state='ended' AND updated IS NOT NULL "
            'AND id IN (SELECT MAX(id) FROM plays GROUP BY source)'))
        for name,stamp in self.private_retention.items():
            played[name]=max(played.get(name,0),stamp)
        for name,ended in played.items():
            src=Path(name)
            base=self.keys.get(src)
            if not base or src in pending or src in protected or base in protected:
                continue
            for q in ('audio','480','720'):
                path=self.variant_path(src,q)
                try:
                    if path.is_file() and not path.is_symlink() and not self.locked(path) and int(path.stat().st_mtime)<=ended:
                        yield src,path,ended+(72*3600 if q=='audio' else 0),path.stat().st_size
                except OSError:
                    continue
        for src,path in list(self.ready.items()):
            if (src in pending or path in protected or path!=self.keys.get(src)
                    or path.parent!=self.cache or not re.fullmatch(r'[a-f0-9]{64}\.mp4',path.name)
                    or str(src) not in played):
                continue
            try:
                stat=path.stat()
                if path.is_symlink() or not path.is_file() or self.locked(path) or int(stat.st_mtime)>played[str(src)]:
                    continue
                yield src,path,played[str(src)]+72*3600,stat.st_size
            except OSError:
                continue

    def expire_watched(self,s):
        """Called under the session lock. Return seconds until the next check."""
        if not self.cache or s.library.info['running'] or self.job.get('busy') or s.history.failed:
            return 60


        try:
            candidates=list(self.completed_cache(s))
        except sqlite3.Error:
            s.monitor.event('Cache cleanup deferred because history is unavailable')
            return 300
        removed=errors=0
        for src,path,due,_ in candidates:
            if due>time.time():
                continue
            try:
                with self.cache_guard:
                    if self.locked(path):
                        continue
                    path.unlink()
            except OSError:
                errors+=1
                continue
            if self.ready.get(src)==path:
                del self.ready[src]
            s.history.note_copy(path,removed=True)
            self.variants.pop(path,None)
            removed+=1
        if removed:
            s.library.bump()
            s.library.detail_revision+=1
            s.monitor.event(f'Cleared {removed} expired playback copies')
        if errors:
            s.monitor.event(f'Could not clear {errors} expired conversions')
        return 3600

    def status(self):
        data = {k:self.job[k] for k in ('busy','mode','percent','title','error','step','automatic') if k in self.job}
        data['quality_waiting']=[j['quality'] for j in list(self.variants.values())
                                 if not j.get('assigned') and not j.get('finished')]
        data['quality_jobs']=[dict(quality=j['quality'],assigned=j['assigned'],title=j.get('title'),
            performance=telemetry.clean(j.get('performance'),telemetry.PROGRESS),
            elapsed=int(time.monotonic()-j.get('started',time.monotonic())),
            mode=j.get('mode','Preparing'),percent=j.get('percent',0))
            for j in list(self.variants.values()) if j.get('assigned') and not j.get('finished')]
        data['background']=[title for title,_ in self.background.values()]
        for name,jobs in (('private_jobs',self.private_jobs),('background_jobs',self.background_jobs)):
            data[name]=[]
            for task in jobs.values():
                info={k:task.get(k) for k in ('title','assigned','mode','percent')}
                info.update(elapsed=int(time.monotonic()-task['started']),
                            performance=telemetry.clean(task.get('performance'),telemetry.PROGRESS))
                data[name].append(info)
        if self.ahead and not self.ahead['done'].is_set() and not self.ahead.get('promoted') and not self.ahead.get('cancelled'):
            data['parallel_job']={k:self.ahead.get(k) for k in ('title','assigned','mode','percent')}
            data['parallel_job'].update(performance=telemetry.clean(self.ahead.get('performance'),telemetry.PROGRESS),
                                        elapsed=int(time.monotonic()-self.ahead.get('started',time.monotonic())))
        data['booth_load']=self.load.latest
        data['opening']=bool(self.job.get('opening'))
        data['failed']=list(self.failed)
        data['pending_id']=self.pending_id
        data['pending'] = [t for t,_ in self.pending]
        data['workers']=[dict(name=m['name'],temp_free=workers.free_bytes(m.get('temp_free')),load=telemetry.clean(m.get('load'),telemetry.LOAD),busy=bool(m.get('busy')),age=m['age'],
                            roots=[r for r in ('movies','smb','tv','smb-tv','extra') if r in m['roots']]) for m in workers.available().values()]
        if data.get('busy') and data.get('mode')!='Waiting for next slot':
            data['performance']=telemetry.clean(self.job.get('performance'),telemetry.PROGRESS)
            data['space_skips']=self.job.get('space_skips',[])
            data['retries']=self.job.get('retries',[])
            data['assigned']=self.job.get('assigned') or 'Ubuntu booth'
            data['fallback']=self.job.get('fallback')
            if data['fallback']:
                data['retry_reason']=self.job.get('retry_reason')
            data['elapsed']=int(time.monotonic()-self.job.get('started',time.monotonic()))
        return data

    def start(self,s,action,indices):
        lib = s.library
        if lib.info['running'] or (action!='prepare-selection' and self.job.get('busy')):
            return 409,'Wait for current job'
        if not lib.records or not isinstance(indices,list) or not 1<=len(indices)<=(1000 if action=='prepare-selection' else 50) or not all(
                type(i) is int and 0<=i<len(lib.records) for i in indices):
            return 400,'Invalid selection size or title'
        titles = [lib.records[i]['title'] for i in indices]
        paths = [s.catalog[t] for t in titles]
        if action=='prepare-selection':
            if not self.cache:
                return 409,'Media cache unavailable'
            additions={src:(title,self.keys.get(src)) for title,src in zip(titles,paths)
                       if src not in self.background and src not in self.private_jobs
                       and not (src in self.ready and self.ready[src].is_file())
                       and lib.details.get(src,{}).get('requirement')!='Ready'}
            if not additions:
                return 409,'Already ready or preparing'
            if len(self.background)+len(additions)>1000:
                return 409,'Background queue limit is 1000'
            self.background.update(additions)
            self.fill_background(s)
            return 200,s.monitor.view(s)
        elif action=='prepare':
            if any(p not in self.keys or p in self.ready for p in paths):
                return 400,'Select unprepared MKV or AVI files'
        elif any(p.suffix.lower()=='.avi' or self.ready.get(p,p).suffix.lower()!='.mp4' for p in paths):
            return 400,'Prepare MKV titles before queuing. AVI is play/pause only.'
        elif (s.token and (not s.host_key or s.basic)) or len(s.queue)+len(paths)>50:
            return 409,'No managed party or queue capacity exceeded'
        self.job = dict(busy=True,percent=0,mode='Checking files',manual=action!='batch')
        threading.Thread(target=self.work,args=(s,action,list(zip(titles,paths)),s.token),daemon=True).start()
        return 200,s.monitor.view(s)

    def defer_background(self,s,source):
        # A shared conversion serves the higher-priority viewer too. This
        # predicate also runs under the worker reservation lock, never take
        # the session lock here.
        if source in self.private_jobs:
            return False
        slots=max(0,2-len(s.queue)) if s.token else 2
        needed=self.pending[:slots]
        if not needed or source==needed[0][1]:
            return False
        # Spare capacity is usable once every required slot has a worker.
        assigned={task.get('source') for task in (self.job,self.ahead)
                  if task.get('assigned') and not task.get('cancelled')}
        return any(src not in assigned and src not in self.ready for _,src in needed)

    def fill_background(self,s):
        # Called under the session lock. Keep the source in the ordered map
        # until completion so repeated selections cannot launch duplicates.
        for source,(title,key) in self.background.items():
            if len(self.background_jobs)>=2:
                break
            if source in self.background_jobs:
                continue
            job=dict(title=title,source=source,started=time.monotonic(),mode='Waiting for playback',
                     percent=0,defer=lambda src=source:self.defer_background(s,src))
            self.background_jobs[source]=job
            threading.Thread(target=self.prepare_background,args=(s,job,key),
                             name='background-preparation',daemon=True).start()

    def prepare_background(self,s,job,key):
        src,title=job['source'],job['title']
        try:
            while job['defer']():
                time.sleep(.25)
            with s.lock:
                if s.catalog.get(title)!=src or self.keys.get(src)!=key:
                    raise ValueError('Source changed')
                job['mode']='Checking media'
                self.prepare_audio(src,title)
            s.metadata.prepare(src)
            s.captions.prepare(src)
            result=self.resolve(src,job=job)
            with s.lock:
                if s.catalog.get(title)!=src or self.keys.get(src)!=key:
                    raise ValueError('Source changed')
                if result!=src:
                    if key is not None and result!=key:
                        raise ValueError('Source changed')
                    self.mark_ready(s,src,result)
                self.failed.discard(title)
                s.library.detail_revision+=1
                s.monitor.event('Prepared in background · '+title)
        except Exception as exc:
            with s.lock:
                self.failed.add(title)
                s.monitor.event('Background preparation failed · '+title+' · '+type(exc).__name__)
        finally:
            with s.lock:
                self.background_jobs.pop(src,None)
                self.background.pop(src,None)
                self.fill_background(s)

    def offer_next(self,s,owner,remaining=None):
        # Reserve the first worker before offering one more title to the pool.
        with s.lock:
            if owner is not self.job or not owner.get('busy') or owner.get('cancelled'):
                return
            if self.ahead:
                if self.ahead.get('cancelled') and self.ahead['done'].is_set():
                    self.ahead={}
                else:
                    return
            if remaining is None:
                if not owner.get('automatic') or (s.token and len(s.queue)>=1):
                    return
                remaining=self.pending[0 if owner.get('opening') else 1:]
            if not remaining or not workers.pool():
                return
            title,src=remaining[0]
            dest=self.keys.get(src)
            if not dest or src==owner.get('source') or src in self.ready:
                return
            task=self.ahead=dict(title=title,source=src,started=time.monotonic(),done=threading.Event(),
                                 percent=0,mode='Checking media')
        def build():
            try:
                if task.get('cancelled') or not src.is_file() or src.resolve()!=src:
                    return
                plan=inspect(src)
                if src.suffix.lower()=='.mp4' and all(plan[1:]):
                    return
                if shutil.disk_usage(dest.parent).free<3*GIB:
                    return
                with s.lock:
                    if task.get('cancelled') or self.keys.get(src)!=dest:
                        return
                    self.prepare_audio(src,title)
                lock=self.output_lock(dest)
                if not lock.acquire(blocking=False):
                    return
                try:
                    complete=dest.is_file() or workers.request(src,dest,task,mode=preparation_mode(plan))
                finally:
                    lock.release()
                if complete:
                    with s.lock:
                        if not task.get('cancelled') and self.keys.get(src)==dest:
                            self.mark_ready(s,src,dest)
                            s.library.detail_revision+=1
                            s.monitor.event('Prepared ahead · '+title)
            except Exception as exc:
                # The ordered queue retries through its normal fallback path.
                if not task.get('cancelled'):
                    with s.lock:
                        s.monitor.event('Deferred preparation · '+title+' · '+type(exc).__name__)
            finally:
                task['done'].set()
        threading.Thread(target=build,daemon=True,name='prepare-ahead').start()

    def begin_item(self,s,p,remaining=None):
        owner=self.job
        with s.lock:
            self.prepare_audio(p,owner.get('title'))
            owner['source']=p
            owner['on_assignment']=lambda:self.offer_next(s,owner,remaining)
            task=self.ahead
            if not task:
                return
            if task['source']!=p:
                task['cancelled']=True
            task['promoted']=True
        # Only this thread advances playback, even when the second Mac wins.
        while not task['done'].wait(.2):
            if owner.get('cancelled'):
                task['cancelled']=True
            owner.update({k:task[k] for k in ('assigned','percent','mode','performance') if k in task})
        with s.lock:
            if self.ahead is task:
                self.ahead={}
            if owner.get('cancelled'):
                raise InterruptedError

    def work(self,s,action,items,token):
        try:
            batch = []
            for i,(title,p) in enumerate(items,1):
                self.job.update(started=time.monotonic(),performance={},retries=[],space_skips=[],assigned=None,fallback=None,mode='Checking media',title=title,step=f'{i}/{len(items)}',percent=0)
                if action!='batch':
                    self.begin_item(s,p,items[i:i+1])
                if not p.is_file() or p.resolve()!=p:
                    raise ValueError
                s.metadata.prepare(p)
                s.captions.prepare(p)
                if action=='prepare':
                    if shutil.disk_usage(self.cache).free < 3*GIB:
                        raise OSError
                    if p not in self.ready or not self.ready[p].is_file():
                        with self.output_lock(self.keys[p]):
                            if not self.keys[p].is_file():
                                dispatch(p,self.keys[p],self.job)
                    with s.lock:
                        self.mark_ready(s,p,self.keys[p])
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
            reason=type(exc).__name__
            if isinstance(exc,OSError):
                if str(exc) in ('Insufficient cache','cache full') or not exc.args:
                    reason='Less than 3 GiB free in the media cache'
                elif exc.errno:
                    reason=os.strerror(exc.errno)
            self.job['error']='Job failed · '+reason
            with s.lock:
                s.monitor.event('Media job failed · '+title+' · '+reason)
        finally:
            with s.lock:
                self.job['busy']=False
                if self.pending:
                    self.start_queue(s)

    def remove_pending(self,index,revision,session=None):
        if revision!=self.pending_id or type(index) is not int or not 0<=index<len(self.pending):
            return False
        _,removed=self.pending.pop(index)
        if self.ahead.get('source')==removed:
            self.ahead['cancelled']=True
        in_use=session and ((session.token and session.source_file()==removed) or
                           any(session.catalog.get(title,path)==removed for title,path,_ in session.queue))
        if removed not in self.private_sources and not in_use and not any(src==removed for _,src in self.pending):
            audio=self.variants.pop(self.variant_path(removed,'audio'),None)
            if audio:
                audio['cancelled']=True
        self.pending_id=uuid.uuid4().hex
        if index==0 and self.job.get('automatic') and not self.job.get('opening'):
            self.resume_at=0
            self.job.update(cancelled=True,skip=True)
            proc=self.job.get('process')
            if proc and proc.poll() is None:
                proc.terminate()
        return True

    def cancel(self):
        if self.job.get('automatic') and self.ahead:
            self.ahead['cancelled']=True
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
        busy = self.job.get('busy')
        manual = busy and self.job.get('manual')
        if lib.info['running'] or (busy and
                (not (manual or self.job.get('automatic')) or self.job.get('cancelled'))):
            return 409,'Wait for the current job'
        if not lib.records or not isinstance(indices,list) or not 1<=len(indices)<=1000 or not all(
                type(i) is int and 0<=i<len(lib.records) for i in indices):
            return 400,'Select 1–1000 titles'
        if play and not s.token and (manual or self.pending) and len(indices)==1:
            return self.play_ready(s,lib.records[indices[0]]['title'],resume)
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
            source=s.catalog[title]
            # Existing conversions can join an active room immediately.
            # Let the normal queue handle missing or unreadable copies.
            cached=self.ready.get(source)
            if s.token and cached and cached.is_file() and not cached.is_symlink():
                code,_=s.party_queue('queue-add',dict(title=title,catalog_version=lib.version))
                if code==200:
                    self.prepare_audio(source,title)
                    self.failed.discard(title)
                    continue
            self.pending.append((title,source))
        if not self.pending:
            return 200,s.monitor.view(s)
        self.pending_id=uuid.uuid4().hex
        if not self.job.get('busy'):
            self.start_queue(s)
        elif self.job.get('automatic') and self.job.get('assigned'):
            self.offer_next(s,self.job)
        return 200,s.monitor.view(s)

    def start_queue(self,s):
        self.job=dict(automatic=True,busy=True,mode='Checking media',percent=0)
        self.worker=threading.Thread(target=self.run_queue,args=(s,),daemon=True)
        self.worker.start()

    def play_ready(self,s,title,resume):
        # Called under the session lock. Never dispatch a second conversion
        # or replace the job that owns the pending queue.
        source=s.catalog[title]
        if any(p==source for _,p in self.pending):
            return 409,'Already queued. Choose a different ready title.'
        path=self.ready.get(source,source)
        try:
            playable=(path.suffix.lower()=='.mp4' and path.is_file() and
                      (path!=source or s.library.details.get(source,{}).get('requirement')=='Ready'
                       or all(inspect(source)[1:])))
        except (OSError,ValueError,KeyError,StopIteration,subprocess.SubprocessError):
            return 409,'Unable to check this title. Try another ready title.'
        if not playable:
            return 409,'This title needs preparation. Choose a ready title or wait for conversion.'
        saved=s.history.progress().get(str(source)) if resume else None
        code,result=s.command('stream',title=title,party=True)
        if code!=200:
            return code,result
        if saved and not saved['ended'] and 0<saved['position']<s.duration:
            s.offset=saved['position']
        s.control('resume')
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

    def resolve(self,p,opening=None,*,job=None):
        if job is None:
            job=self.job
        if not p.is_file() or p.resolve()!=p:
            raise ValueError('Unavailable source')
        if p in self.ready and self.ready[p].is_file():
            return self.ready[p]
        plan=inspect(p)
        if p.suffix.lower()=='.mp4' and all(plan[1:]):
            return p
        if not self.cache or shutil.disk_usage(self.cache).free < 3*GIB:
            raise OSError('Insufficient cache')
        tag=fingerprint(p)
        dest=self.cache/(tag+'.mp4')
        lock=self.output_lock(dest)
        while not lock.acquire(timeout=.25):
            if job.get('cancelled'):
                raise InterruptedError
            workers.release_priority(job)
            job['mode']='Waiting for shared conversion'
        try:
            if job.get('cancelled'):
                raise InterruptedError
            if not dest.is_file():
                if opening:
                    self.start_opening(*opening,p,plan,dest)
                    if job.get('cancelled'):
                        raise InterruptedError
                if job.get('private'):
                    workers.prioritize(job)
                dispatch(p,dest,job,plan)
            return dest
        finally:
            lock.release()

    def start_private(self,s,title,source):
        # The room keeps its own worker, pending list and cancellation state.
        dest=self.keys[source]
        if source in self.private_jobs:
            return self.private_jobs[source]
        job=self.private_jobs[source]=dict(private=True,busy=True,title=title,source=source,started=time.monotonic(),
                                  mode='Checking media',percent=0,performance={})
        workers.prioritize(job)
        self.prepare_audio(source,title)
        def build():
            try:
                s.metadata.prepare(source)
                result=self.resolve(source,job=job)
                duration=engine.duration(result)
                with s.lock:
                    if self.keys.get(source)!=dest or result not in (source,dest):
                        raise ValueError('Source changed')
                    if result!=source:
                        self.mark_ready(s,source,result)
                        s.library.detail_revision+=1
                    job['private_result']=(result,duration)
            except Exception as exc:
                with s.lock:
                    job['error']='Private preparation failed · '+type(exc).__name__
            finally:
                workers.release_priority(job)
                with s.lock:
                    self.private_jobs.pop(source,None)
                    job['busy']=False
        threading.Thread(target=build,daemon=True,name='private-preparation').start()
        return job

    def run_queue(self,s):
        owner=self.job
        while True:
            with s.lock:
                if self.job is not owner:
                    return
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
                    self.job.update(started=time.monotonic(),performance={},retries=[],space_skips=[],assigned=None,fallback=None,title=title,percent=0,mode='Checking media')
            if waiting:
                time.sleep(.5)
                continue
            try:
                self.begin_item(s,p)
                s.metadata.prepare(p)
                s.captions.prepare(p)
                path=self.resolve(p) if s.token else self.resolve(p,(s,title))
                duration=engine.duration(path)
                with s.lock:
                    if self.job.get('cancelled'):
                        continue
                    self.failed.discard(title)
                    s.library.detail_revision+=1
                    if path!=p:
                        self.mark_ready(s,p,path)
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
