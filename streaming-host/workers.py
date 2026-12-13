"""Trusted shared spool. Only the booth can advance playback."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid

import engine

FORMATS = {'.mp4','.mkv','.mov','.m4v','.avi','.ts','.m2ts','.webm','.mpg','.mpeg','.wmv','.flv','.ogv'}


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


def request(source, dest, job, movies=Path("/media"),mode="Converting video"):
    kind = 'tv' if source.is_relative_to('/tv') else 'movies'
    base = Path('/tv') if kind=='tv' else movies
    if source.is_relative_to('/smb-movies'):
        kind,base='smb',Path('/smb-movies')
    if not source.is_relative_to(base):
        return False
    def priority(item):
        name=item[1]['name'].lower()
        return ('videotoolbox' not in name, 'macbook' not in name, name)
    for key, mac in sorted(available().items(),key=priority):
        if job.get('cancelled'):
            raise InterruptedError
        if mac.get('busy') or kind not in mac['roots']:
            continue
        folder = pool()/uuid.uuid4().hex
        try:
            folder.mkdir()
            stat = source.stat()
            (folder/"lease").touch()
            publish(folder/'request.json', dict(worker=key,kind=kind,size=stat.st_size,
                    file=str(source.relative_to(base))))
            job.update(assigned=mac['name'],mode='Contacting worker',percent=0)
            start = time.monotonic()
            last,deadline=None,start+15
            job['retry_reason']='Worker time limit reached'
            while time.monotonic()-start < 6*3600:
                if job.get('cancelled'):
                    raise InterruptedError
                status,last,deadline=poll_status(folder,last,deadline)
                if time.monotonic()>=deadline:
                    job['retry_reason']='Worker stopped reporting' if last is not None else 'Worker did not accept job'
                    break
                if status.get('failed'):
                    job['retry_reason']='Worker reported failure'
                    break
                if status.get('done'):
                    job['retry_reason']='Output validation failed'
                    output = folder/'result.mp4'
                    if output.is_symlink() or not output.is_file():
                        break
                    if output.stat().st_size + 3*1024**3 > shutil.disk_usage(dest.parent).free:
                        break
                    temp = dest.with_suffix('.incoming.mp4')
                    try:
                        job['mode']='Checking output from '+mac['name']
                        shutil.copyfile(output,temp)
                        from prepare import inspect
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
                    job.update(mode=mode+' · '+mac['name'],percent=int(status.get('percent',0)))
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
            shutil.rmtree(folder,ignore_errors=True)
    return False
