"""Trusted shared spool. Only the booth can advance playback."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import tempfile
import threading
import uuid

import engine

MEDIA_ROOTS={'movies':Path('/media'),'tv':Path('/tv'),'smb':Path('/smb-movies'),'smb-tv':Path('/smb-tv'),'extra':Path('/libraries')}

FORMATS = {'.mp4','.mkv','.mov','.m4v','.avi','.ts','.m2ts','.webm','.mpg','.mpeg','.wmv','.flv','.ogv'}


GIB=1024**3
WAKE_GRACE=600


def free_bytes(value):
    return value if type(value) is int and 0<=value<2**63 else None


def temp_free():
    try:
        return shutil.disk_usage(tempfile.gettempdir()).free
    except OSError:
        return None


def space_needed(size, https, video_seconds=None):
    # Stream copy and audio conversion retain the original video bitrate.
    # Allow 8 Mbps for the 6 Mbps VideoToolbox target plus audio and overhead.
    output=int(video_seconds*1_000_000) if video_seconds else size
    return (size if https else 0)+output+3*GIB


def publish(path, data):
    if path.suffix=='.mac' or path.name=='status.json':
        # Single-writer telemetry only. SMB can reject replacing a file that
        # another client has open. Pad shorter records so no truncate is needed.
        payload=json.dumps(data).encode('ascii')
        if len(payload)>=16384:
            raise ValueError('Oversize status')
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            size=os.fstat(fd).st_size
            if size>=16384:
                raise ValueError('Invalid status file')
            record=payload.ljust(max(size,256))
            if os.write(fd,record)!=len(record):
                raise OSError('Short status write')
        finally:
            os.close(fd)
        return
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def read(path):
    try:
        if not path.is_symlink() and path.stat().st_size < 16384:
            data = json.loads(path.read_text())
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def pool():
    if os.getenv('WORKER_IP') and os.getenv('BOOTH_MEDIA_CACHE'):
        return Path(os.environ['BOOTH_MEDIA_CACHE'])/'https-jobs'
    return Path(os.environ['BOOTH_WORKERS']) if os.getenv('BOOTH_WORKERS') else None


def available():
    root = pool()
    result = {}
    if root:
        try:
            for path in root.glob('*.mac'):
                info = read(path)
                if (re.fullmatch('[a-f0-9]{32}', path.stem) and
                        abs(time.time()-path.stat().st_mtime)<15 and
                        isinstance(info.get('name'),str) and isinstance(info.get('roots'),list)):
                    info['age']=int(abs(time.time()-path.stat().st_mtime))
                    result[path.stem] = info
        except OSError:
            pass
    return result


def poll_status(folder, last, deadline):
    """Retain the last good progress across transient SMB read/rename gaps."""
    path=folder/'status.json'
    status=read(path)
    if status:
        try:
            modified=path.stat().st_mtime
        except OSError:
            pass
        else:
            if modified!=last:
                last=modified
                deadline=time.monotonic()+45
            return status,last,deadline
    return {},last,deadline


# Primary and per-viewer preparations can select the same idle beacon.
_reservations=set()
_reservation_lock=threading.Lock()


# Registered before probing so standard jobs cannot claim the next free slot
# while a private request is starting. Running jobs keep their reservations.
_private_waiters={}


def prioritize(job):
    with _reservation_lock:
        _private_waiters[id(job)]=job


def release_priority(job):
    with _reservation_lock:
        _private_waiters.pop(id(job),None)


def private_first(source,job,mac=None):
    # Called under _reservation_lock. A standard conversion of the same
    # source is also serving the private viewer.
    if job.get('private') or any(j['source']==source for j in _private_waiters.values()):
        return False
    if job.get('defer') and job['defer']():
        return True
    for other in _private_waiters.values():
        if mac is None or any(kind in mac['roots'] and other['source'].is_relative_to(root)
                              for kind,root in MEDIA_ROOTS.items()):
            return True
    return False


def claim_local(source,job,lock):
    with _reservation_lock:
        if private_first(source,job) or not lock.acquire(blocking=False):
            return False
        _private_waiters.pop(id(job),None)
        return True


def request(source, dest, job, movies=Path("/media"),mode="Converting video"):
    kind,base='movies',movies
    for name,root in MEDIA_ROOTS.items():
        if name!='movies' and source.is_relative_to(root):
            kind,base=name,root
            break
    if not source.is_relative_to(base):
        return False
    def priority(item):
        name=item[1]['name'].lower()
        return (free_bytes(item[1].get('temp_free')) is None, 'videotoolbox' not in name, 'macbook' not in name, name)
    seconds=None
    job['space_skips']=[]
    attempted=job.get('_attempted_workers',set())

    def reserve(replacement=False):
        nonlocal seconds
        waiting=False
        for key,mac in sorted(available().items(),key=priority):
            if key in attempted or kind not in mac['roots'] or (job.get('quality') and not mac.get('renditions')):
                continue
            if replacement:
                free=free_bytes(mac.get('temp_free'))
                if mode=='Converting video' and mac.get('hardware') and seconds is None:
                    try:
                        seconds=engine.duration(source)
                    except (OSError,ValueError,subprocess.SubprocessError):
                        seconds=0
                need=space_needed(stat.st_size,mac.get('https',False),seconds if mac.get('hardware') else None)
                if free is not None and free<need:
                    continue
            with _reservation_lock:
                if key in _reservations or mac.get('busy') or private_first(source,job,mac):
                    waiting=True
                    continue
                _reservations.add(key)
            attempted.add(key)
            return (key,mac),waiting
        return None,waiting

    replacement=None
    def candidates():
        nonlocal replacement
        while True:
            if replacement:
                candidate,replacement=replacement,None
            else:
                if job.get('cancelled'):
                    raise InterruptedError
                candidate,waiting=reserve()
                if not candidate:
                    if not waiting or not job.get('quality'):
                        return
                    job.pop('assigned',None)
                    job.update(mode='Waiting for worker',percent=0)
                    time.sleep(1)
                    continue
            yield candidate

    for key,mac in candidates():
        folder = pool()/uuid.uuid4().hex
        try:
            if job.get('cancelled'):
                raise InterruptedError
            stat = source.stat()
            free=free_bytes(mac.get('temp_free'))
            if mode=='Converting video' and mac.get('hardware') and seconds is None:
                try:
                    seconds=engine.duration(source)
                except (OSError,ValueError,subprocess.SubprocessError):
                    seconds=0
            required=space_needed(stat.st_size, mac.get('https',False),
                                  seconds if mac.get('hardware') else None)
            if free is not None and free<required:
                job['space_skips'].append(dict(name=mac['name'],free=free,required=required))
                continue
            folder.mkdir()
            (folder/"lease").touch()
            publish(folder/'request.json', dict(worker=key,kind=kind,quality=job.get("quality"),size=stat.st_size,required=required,
                    file=str(source.relative_to(base))))
            release_priority(job)
            job.update(performance={},assigned=mac['name'],mode='Contacting worker',percent=0)
            if job.get('on_assignment'):
                job['on_assignment']()
            start = time.monotonic()
            last,deadline=None,start+15
            job['retry_reason']='Worker time limit reached'
            while time.monotonic()-start < 6*3600:
                if job.get('cancelled'):
                    raise InterruptedError
                status,last,deadline=poll_status(folder,last,deadline)
                if time.monotonic()>=deadline:
                    # Preserve the live lease while no other Mac can take over.
                    if last is not None and mac.get('https') and time.monotonic()<deadline+WAKE_GRACE:
                        replacement,_=reserve(replacement=True)
                        if not replacement:
                            job['mode']='Waiting for reconnect · '+mac['name']
                            (folder/'lease').touch()
                            time.sleep(1)
                            continue
                        # Revoke before publishing a fresh job ID for the replacement.
                        (folder/'lease').unlink(missing_ok=True)
                    job['retry_reason']='Worker stopped reporting' if last is not None else 'Worker did not accept job'
                    break
                if status.get('failed'):
                    job['retry_reason']='Not enough temporary space' if status.get('space_error') else 'Worker reported failure'
                    break
                if status.get('done'):
                    job['retry_reason']='Output validation failed'
                    output = folder/'result.mp4'
                    if output.is_symlink() or not output.is_file():
                        break
                    private=os.getenv('WORKER_IP') and output.stat().st_dev==dest.parent.stat().st_dev
                    if not private and output.stat().st_size + 3*1024**3 > shutil.disk_usage(dest.parent).free:
                        break
                    temp = dest.with_suffix('.incoming.mp4')
                    try:
                        job['performance']={}
                        job['mode']='Checking output from '+mac['name']
                        if private:
                            output.replace(temp)
                        else:
                            shutil.copyfile(output,temp)
                        from prepare import inspect
                        if mode=='Converting video':
                            info={}
                            inspect(temp,info)
                            w,h={'720':(1280,720),'480':(854,480)}.get(job.get('quality'),(1920,1080))
                            if info['width']>w or info['height']>h:
                                break
                        duration = engine.duration(source)
                        if (source.stat().st_mtime_ns!=stat.st_mtime_ns or
                                abs(engine.duration(temp)-duration)>max(3,duration*.01)
                                or not all(inspect(temp)[1:])):
                            break
                        if job.get('cancelled'):
                            raise InterruptedError
                        temp.replace(dest)
                        job.pop('retry_reason',None)
                        return True
                    finally:
                        temp.unlink(missing_ok=True)
                if status:
                    job.update(performance=status.get('performance'),mode=(status.get('stage') or mode)+' · '+mac['name'],percent=int(status.get('percent',0)))
                try:
                    (folder/'lease').touch()
                except OSError:
                    if not folder.is_dir():
                        raise
                time.sleep(1)
        except InterruptedError:
            raise
        except (OSError,ValueError,TypeError,subprocess.SubprocessError,StopIteration) as exc:
            job['retry_reason']='Worker handoff error · '+type(exc).__name__
        finally:
            if job.get('private') and job.get('retry_reason') and not job.get('cancelled'):
                prioritize(job)
            shutil.rmtree(folder,ignore_errors=True)
            with _reservation_lock:
                _reservations.discard(key)
        if job.get('retry_reason'):
            job.setdefault('retries',[]).append(mac['name']+' · '+job['retry_reason'])
    return False
