"""Run on a Mac with trusted, mounted Storage and media shares."""
import argparse
import os
from pathlib import Path
import shutil
import socket
import sys
import subprocess
import tempfile
import threading
import time
import uuid

import engine
import prepare
from workers import publish, read, FORMATS, temp_free, free_bytes, space_needed


def log(message):
    print(time.strftime('%H:%M:%S'),message,flush=True)


def render(folder, req, roots, job):
    try:
        path = engine.source(roots[req['kind']],req['file'])
        if path.suffix.lower() not in FORMATS or path.stat().st_size!=req['size']:
            raise ValueError('Source mismatch')
        with tempfile.TemporaryDirectory() as tmp:
            required=free_bytes(req.get('required')) or space_needed(req['size'],False)
            if shutil.disk_usage(tmp).free<required:
                job['space_error']=True
                raise OSError('Not enough temporary space')
            local = Path(tmp)/'ready.mp4'
            job['quality']=req.get('quality')
            prepare.convert(path,local,job)
            job['uploading']=True
            log('Uploading to booth · '+path.name)
            if shutil.disk_usage(folder).free < local.stat().st_size+3*prepare.GIB:
                raise OSError('Storage full')
            with local.open('rb') as src, (folder/'upload').open('xb') as dst:
                while chunk:=src.read(1024**2):
                    if job.get('cancelled'):
                        raise InterruptedError
                    dst.write(chunk)
            (folder/'upload').replace(folder/'result.mp4')
        log('Upload complete · awaiting booth validation · '+path.name)
        job['done']=True
    except Exception as exc:
        log('Cancelled by booth or lease expired' if job.get('cancelled') else
            'Conversion failed · '+type(exc).__name__+' · '+str(exc))
        job['failed']=True


def lease_active(folder,job,now):
    try:
        modified=(folder/'lease').stat().st_mtime_ns
    except OSError:
        return now-job['seen']<10
    if modified!=job.get('lease'):
        job.update(lease=modified,seen=now)
    return now-job['seen']<50


def movie_mounts():
    # Finder can swap Movies and movies-1 when the shares reconnect.
    result={}
    for line in subprocess.check_output(['/sbin/mount'],text=True).splitlines():
        if ' (smbfs,' not in line:
            continue
        remote,_,local=line.partition(' on ')
        server,_,share=remote.split('@')[-1].lstrip('/').lower().partition('/')
        if share!='movies':
            continue
        kind={os.getenv('SECONDARY_NAS','secondary').lower():'smb',os.getenv('PRIMARY_NAS','primary').lower():'movies'}.get(server.split('.')[0])
        if kind:
            result[kind]=Path(local.split(' (smbfs,')[0])
    return result


def serve(root,roots,name,hardware,refresh_movies=False):
    refresh_at=0
    key=uuid.uuid4().hex
    beacon=root/(key+'.mac')
    task=None
    job={}
    previous=None
    try:
        while True:
            try:
                if refresh_movies and not task and time.monotonic()>=refresh_at:
                    mounted_movies=movie_mounts()
                    roots={'tv':roots['tv'],**mounted_movies}
                    refresh_at=time.monotonic()+10
                mounted=[k for k,v in roots.items() if v.is_dir()]
                try:
                    publish(beacon,dict(name=name,renditions=True,roots=mounted,busy=bool(task),hardware=hardware,temp_free=temp_free()))
                except OSError as exc:
                    if not task:
                        raise
                    if not job.get('beacon_warning'):
                        log(f'Heartbeat unavailable · keeping active job · {exc}')
                        job['beacon_warning']=True
                state=(mounted,bool(task))
                if state!=previous:
                    if not task:
                        log('Idle · waiting for video jobs · '+', '.join(mounted) if mounted else 'Unavailable · no media mounted')
                        for kind,path in roots.items():
                            if kind not in mounted:
                                log(f'Missing {kind} · mount {path} or set --{kind}')
                    previous=state
                if not task:
                    for request in root.glob('*/request.json'):
                        req=read(request)
                        if req.get('worker')!=key or request.parent.is_symlink():
                            continue
                        folder=request.parent
                        if (folder/'status.json').exists() or time.time()-request.stat().st_mtime>15:
                            continue
                        job={'hardware':hardware,'percent':0}
                        started=time.monotonic()
                        job['seen']=started
                        last_report=started-10
                        title=Path(str(req.get('file',''))).name
                        log(f'Assigned · {name} · {title}')
                        previous=None
                        task=threading.Thread(target=render,args=(folder,req,roots,job),daemon=True)
                        task.start()
                        break
                if task:
                    if not lease_active(folder,job,time.monotonic()) or time.monotonic()-started>21600:
                        job['cancelled']=True
                    finished=not task.is_alive()
                    now=time.monotonic()
                    if not finished and not job.get('uploading') and now-last_report>=10:
                        proc=job.get('process')
                        stage=job.get('mode','Encoding') if proc and proc.poll() is None else 'Preparing or checking output'
                        log(f"{stage} · {name} · {job['percent']}% · {int(now-started)}s · {title}")
                        last_report=now
                    if folder.is_dir():
                        publish(folder/'status.json',{k:job[k] for k in ('percent','done','failed','space_error') if k in job})
                    job.pop('error_since',None)
                    if finished:
                        task=None
            except OSError as exc:
                if previous!='offline':
                    log(f'Cannot access shared job files in {root} · {exc} · retrying')
                    previous='offline'
                if task:
                    if time.monotonic()-job.setdefault('error_since',time.monotonic())>=40:
                        job['cancelled']=True
                    if job.get('cancelled') and not task.is_alive():
                        task=None
                time.sleep(3)
            time.sleep(2)
    finally:
        job['cancelled']=True
        if job.get('process'):
            job['process'].terminate()
        beacon.unlink(missing_ok=True)


def ensure_tools(parser):
    def missing():
        return [name for name in ('ffmpeg','ffprobe') if not shutil.which(name)]
    if not missing():
        return
    brew=shutil.which('brew')
    if not brew:
        parser.error('Install Homebrew from https://brew.sh and run this worker again.')
    if not sys.stdin.isatty() or input('Missing '+', '.join(missing())+'. Install FFmpeg and FFprobe via Homebrew? [y/N] ').strip().lower() not in ('y','yes'):
        parser.error('Run brew install ffmpeg before starting the worker.')
    if subprocess.run([brew,'install','ffmpeg']).returncode or missing():
        parser.error('FFmpeg setup incomplete. Check the Homebrew output and PATH.')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--name',default=socket.gethostname().split('.')[0])
    parser.add_argument('--movies',type=Path,default=Path('/Volumes/Movies'))
    parser.add_argument('--tv',type=Path,default=Path('/Volumes/TV'))
    parser.add_argument('--spool',type=Path,default=Path(__file__).resolve().parents[1]/'streaming-workers')
    args=parser.parse_args()
    os.environ['PATH']=os.pathsep.join([os.environ.get('PATH',os.defpath),'/opt/homebrew/bin','/usr/local/bin'])
    ensure_tools(parser)
    hardware=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=1280x720',
                             '-frames:v','2','-c:v','h264_videotoolbox','-f','null','-'],
                             stderr=subprocess.DEVNULL,timeout=20).returncode==0
    args.name+=' · VideoToolbox' if hardware else ' · CPU'
    print('Watching',args.spool,'as',args.name,flush=True)
    try:
        roots=dict(movies=args.movies,tv=args.tv)
        auto=sys.platform=='darwin' and bool(os.getenv('PRIMARY_NAS')) and args.movies==Path('/Volumes/Movies')
        serve(args.spool,roots,args.name,hardware,refresh_movies=auto)
    except KeyboardInterrupt:
        pass
