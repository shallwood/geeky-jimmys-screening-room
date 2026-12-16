"""Private booth HTTPS transport. Only assigned media is addressable."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler

import engine
import telemetry
import workers

CHUNK=4*1024**2
ROOTS=workers.MEDIA_ROOTS
LOCK=threading.Lock()
HEX=r'[a-f0-9]{32}'


def credentials():
    return Path(os.environ['BOOTH_CACHE'])/'worker-keys'


def provision(action,name):
    if not os.environ.get('WORKER_IP') or not re.fullmatch(r'[A-Za-z0-9_-]{1,48}',name):
        raise SystemExit('Enable worker HTTPS first and supply a short worker name.')
    key=hashlib.sha256(name.lower().encode()).hexdigest()[:32]
    directory=credentials()
    directory.mkdir(mode=0o700,exist_ok=True)
    record=directory/key
    if action=='revoke':
        record.unlink(missing_ok=True)
        (workers.pool()/(key+'.mac')).unlink(missing_ok=True)
        return
    cert=Path(os.environ['BOOTH_TLS'])/'server.crt'
    pin=hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    token=secrets.token_urlsafe(32)
    tmp=directory/secrets.token_hex(20)
    with tmp.open('x') as f:
        os.fchmod(f.fileno(),0o600)
        json.dump(dict(name=name,digest=hashlib.sha256(token.encode()).hexdigest()),f)
    tmp.replace(record)
    print('.'.join((key,token,pin)))


def authorize(header):
    match=re.fullmatch(r'Bearer ('+HEX+r')\.([A-Za-z0-9_-]{43})',header)
    if match:
        key,secret=match.groups()
        data=workers.read(credentials()/key)
        if secrets.compare_digest(data.get('digest',''),hashlib.sha256(secret.encode()).hexdigest()):
            return key,data['name']
    return None


def assignment(key,ident):
    if not re.fullmatch(HEX,ident):
        return None
    folder=workers.pool()/ident
    req=workers.read(folder/'request.json')
    if req.get('worker')!=key or not (folder/'lease').is_file():
        return None
    return folder,req


def poll(key,name,info):
    jid=info.get('job','')
    label=name+' · HTTPS · '+('VideoToolbox' if info.get('hardware') else 'CPU')
    workers.publish(workers.pool()/(key+'.mac'),dict(name=label,renditions=info.get("renditions") is True,https=True,hardware=bool(info.get('hardware')),
            temp_free=workers.free_bytes(info.get('temp_free')),load=telemetry.clean(info.get("load"),telemetry.LOAD),roots=[k for k,p in ROOTS.items() if p.is_dir()],busy=bool(jid)))
    if jid:
        item=assignment(key,jid)
        if not item:
            return {'cancel':True}
        folder,_=item
        status=dict(performance=telemetry.clean(info.get("performance"),telemetry.PROGRESS),percent=max(0,min(100,int(info.get('percent',0)))))
        if info.get('stage') in ('Downloading','Uploading'):
            status['stage']=info['stage']
        if info.get('failed'):
            status['failed']=True
            if info.get('space_error') is True:
                status['space_error']=True
        if (folder/'result.mp4').is_file():
            status['done']=True
        workers.publish(folder/'status.json',status)
        return {'accepted':True}
    for folder in workers.pool().iterdir():
        item=assignment(key,folder.name)
        if item:
            _,req=item
            if (folder/'result.mp4').is_file() or workers.read(folder/'status.json').get('failed'):
                continue
            return dict(job=folder.name,quality=req.get('quality'),size=req['size'],required=req.get('required'),name=Path(req['file']).name)
    return {}


def transfer(key,ident,op,offset,total,body):
    item=assignment(key,ident)
    if not item:
        return 410,b''
    folder,req=item
    if op=='source':
        if offset>=req['size'] or body:
            return 400,b''
        path=engine.source(ROOTS[req['kind']],req['file'])
        if path.stat().st_size!=req['size']:
            return 409,b''
        with path.open('rb') as src:
            src.seek(offset)
            return 200,src.read(CHUNK)
    if not body or offset+len(body)>total or total>max(2**30,req['size']*20):
        return 400,b''
    with LOCK:
        temp=folder/'result.part'
        dest=folder/'result.mp4'
        if dest.exists():
            return (200 if dest.stat().st_size==total else 409),b''
        current=temp.stat().st_size if temp.exists() else 0
        if offset<current and offset+len(body)==current:
            with temp.open('rb') as f:
                f.seek(offset)
                return (200 if f.read(len(body))==body else 409),b''
        if offset!=current:
            return 409,b''
        if shutil.disk_usage(folder).free<total-offset+3*1024**3:
            return 507,b''
        with temp.open('ab') as f:
            f.write(body)
        if offset+len(body)==total:
            temp.replace(dest)
        return 200,b''


class API(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'

    def log_message(self,*args):
        pass

    def reply(self,code,body=b''):
        if code!=200:
            self.close_connection=True
        self.send_response(code)
        if self.close_connection:
            self.send_header('Connection','close')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        identity=authorize(self.headers.get('Authorization',''))
        if not identity:
            return self.reply(401)
        key,name=identity
        try:
            n=int(self.headers.get('Content-Length','0'))
            if self.headers.get('Transfer-Encoding') or not 0<=n<=(4096 if self.path=='/poll' else CHUNK):
                return self.reply(400)
            body=self.rfile.read(n)
            if len(body)!=n:
                return self.reply(400)
            if self.path=='/verify':
                return self.reply(200)
            if self.path=='/poll':
                data=json.loads(body)
                if not isinstance(data,dict) or not isinstance(data.get('job',''),str):
                    return self.reply(400)
                return self.reply(200,json.dumps(poll(key,name,data)).encode())
            match=re.fullmatch(r'/(source|upload)/('+HEX+r')/(\d{1,15})/(\d{1,15})',self.path)
            if not match:
                return self.reply(404)
            op,jid,offset,total=match.groups()
            return self.reply(*transfer(key,jid,op,int(offset),int(total),body))
        except (ValueError,TypeError,OverflowError,KeyError):
            self.reply(400)
        except OSError:
            self.reply(503)


def start(server_class,tls):
    if not os.getenv('WORKER_IP'):
        return
    root=workers.pool()
    if root!=Path(os.getenv('BOOTH_MEDIA_CACHE') or os.environ['BOOTH_CACHE'])/'https-jobs' or root.is_symlink():
        raise RuntimeError('Private job storage required')
    root.mkdir(mode=0o700,exist_ok=True)
    # A restarted booth has no live conversion leases.
    for item in root.iterdir():
        if re.fullmatch(HEX,item.name) and item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        elif re.fullmatch(HEX+r'\.mac',item.name):
            item.unlink()
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(tls+'/server.crt',tls+'/server.key')
    server=server_class(('0.0.0.0',9444),API)
    server.ctx=ctx
    threading.Thread(target=server.serve_forever,daemon=True).start()


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['pair','revoke'])
    parser.add_argument('name')
    opts=parser.parse_args()
    provision(opts.action,opts.name)
