"""Local macOS worker. No mounted shares or inbound ports required."""
import hashlib
import http.client
import ipaddress
import json
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit

import telemetry
import prepare
from mac_worker import log
from workers import WAKE_GRACE, FORMATS, temp_free, space_needed, free_bytes

CHUNK=4*1024**2
RECONNECT_LIMIT=WAKE_GRACE+60


class Connection(http.client.HTTPSConnection):
    def __init__(self,config):
        url=urlsplit(config['url'])
        if url.scheme!='https' or url.path not in ('','/') or url.username or url.query or url.fragment:
            raise ValueError('Expected a private HTTPS origin')
        address=ipaddress.IPv4Address(url.hostname)
        if not any(address in ipaddress.ip_network(net) for net in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
            raise ValueError('Use a private LAN address')
        key=config['pair']
        if not re.fullmatch(r'[a-f0-9]{32}\.[A-Za-z0-9_-]{43}\.[a-f0-9]{64}',key):
            raise ValueError('Invalid pairing key')
        self.auth,self.pin=key.rsplit('.',1)
        # The out-of-band certificate digest authenticates the LAN endpoint
        # instead of a public CA. Verify every socket before writing HTTP.
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version=ssl.TLSVersion.TLSv1_2
        ctx.check_hostname=False
        ctx.verify_mode=ssl.CERT_NONE
        super().__init__(str(address),url.port or 9444,timeout=12,context=ctx)

    def connect(self):
        super().connect()
        if not secrets.compare_digest(hashlib.sha256(self.sock.getpeercert(True)).hexdigest(),self.pin):
            self.close()
            raise ssl.SSLError('Booth certificate changed. Verify booth and pair again.')

    def post(self,path,data=b''):
        self.request('POST',path,body=data,headers={'Authorization':'Bearer '+self.auth})
        reply=self.getresponse()
        body=reply.read(CHUNK+1)
        if len(body)>CHUNK:
            self.close()
            raise ValueError('Oversize response')
        if reply.status!=200:
            self.close()
        if reply.status==401:
            raise PermissionError('Worker key rejected. Pair again.')
        if reply.status==410:
            raise InterruptedError('Assignment ended')
        if reply.status!=200:
            raise OSError('Booth HTTP '+str(reply.status))
        return body


def exchange(client,path,body,job):
    until=time.monotonic()+RECONNECT_LIMIT
    while not job.get('cancelled'):
        try:
            return client.post(path,body)
        except (ssl.SSLError,InterruptedError,PermissionError):
            raise
        except (OSError,http.client.HTTPException):
            client.close()
            if time.monotonic()>=until:
                raise
            time.sleep(2)
    raise InterruptedError('Job cancelled')


def render(config,request,job):
    client=Connection(config)
    try:
        jid=request['job']
        size=request['size']
        ext=Path(request['name']).suffix.lower()
        if ext not in FORMATS or size<=0 or not re.fullmatch('[a-f0-9]{32}',jid):
            raise ValueError('Bad job')
        with tempfile.TemporaryDirectory(prefix='screening-') as tmp:
            source=Path(tmp)/('source'+ext)
            output=Path(tmp)/'ready.mp4'
            required=max(size+3*prepare.GIB,free_bytes(request.get('required')) or space_needed(size,True))
            free=shutil.disk_usage(tmp).free
            if free<required:
                job['space_error']=True
                raise OSError(f'Not enough temporary space · {free/prepare.GIB:.1f} GiB free, {required/prepare.GIB:.1f} GiB needed')
            job.update(stage='Downloading',percent=0)
            start=time.monotonic()
            with source.open('xb') as dst:
                while dst.tell()<size:
                    chunk=exchange(client,f'/source/{jid}/{dst.tell()}/0',b'',job)
                    if not chunk or len(chunk)>size-dst.tell():
                        raise OSError('Incomplete source')
                    dst.write(chunk)
                    job.update(percent=int(100*dst.tell()/size),performance=telemetry.transfer(dst.tell(),size,start))
            client.close()
            job.update(stage='Encoding',performance={},percent=0)
            log('Source received · starting conversion')
            job['quality']=request.get('quality')
            prepare.convert(source,output,job)
            source.unlink()
            total=output.stat().st_size
            job.update(stage='Uploading',performance={},percent=0)
            log('Uploading over HTTPS')
            start=time.monotonic()
            with output.open('rb') as src:
                while src.tell()<total:
                    offset=src.tell()
                    exchange(client,f'/upload/{jid}/{offset}/{total}',src.read(CHUNK),job)
                    job.update(percent=int(100*src.tell()/total),performance=telemetry.transfer(src.tell(),total,start))
            log('Upload complete · awaiting booth validation')
    except Exception as exc:
        job['failed']=True
        log('Job stopped · '+str(exc)[:180])
    finally:
        client.close()


def run(config):
    sampler=telemetry.Sampler()
    sampler.start()
    hardware=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=1280x720',
        '-frames:v','2','-c:v','h264_videotoolbox','-f','null','-'],
        stderr=subprocess.DEVNULL,timeout=20).returncode==0
    client=Connection(config)
    job={}
    task=None
    online=None
    last=0
    log('Connecting to '+config['url'])
    while True:
        try:
            status=dict(renditions=True,hardware=hardware,load=sampler.latest,temp_free=temp_free())
            if task:
                status.update({k:job[k] for k in ('job','percent','stage','failed','performance','space_error') if k in job})
            reply=json.loads(client.post('/poll',json.dumps(status).encode()))
            now=time.monotonic()
            if not online:
                log('HTTPS connected · '+('VideoToolbox' if hardware else 'CPU'))
            online=True
            contact=now
            if task:
                if reply.get('cancel'):
                    if not job.get('cancelled') and task.is_alive():
                        log('Assignment ended or reassigned · stopping local work')
                    job['cancelled']=True
                    proc=job.get('process')
                    if proc and proc.poll() is None:
                        try:
                            proc.terminate()
                        except ProcessLookupError:
                            pass
                if not task.is_alive() and (reply.get('cancel') or status.get('failed')):
                    task=None
                    log('Idle · waiting for HTTPS jobs')
                elif now-last>10:
                    log(f"{job.get('stage','Preparing')} · {job['percent']}%")
                    last=now
            elif reply.get('job'):
                job=dict(job=reply['job'],hardware=hardware,percent=0)
                log('Assigned · '+reply['name'])
                task=threading.Thread(target=render,args=(config,reply,job),daemon=True)
                task.start()
        except (OSError,http.client.HTTPException,ValueError) as exc:
            client.close()
            if online is not False:
                log('HTTPS offline · '+str(exc)[:180]+' · retrying')
            online=False
            if task and time.monotonic()-contact>RECONNECT_LIMIT:
                job['cancelled']=True
        time.sleep(2 if online else 5)
