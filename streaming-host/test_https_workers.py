import contextlib
import io
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import booth
import https_client
import worker_https
import workers
import prepare


class LocalSocket(socket.socket):
    def setsockopt(self,level,opt,*args):
        if level!=socket.IPPROTO_TCP:
            super().setsockopt(level,opt,*args)


class TestHTTPS(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        jobs=self.root/'https-jobs'
        jobs.mkdir()
        tls=self.root/'tls'
        tls.mkdir()
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
            '-subj','/CN=screening-stream','-keyout',str(tls/'server.key'),'-out',str(tls/'server.crt')],
            check=True,capture_output=True)
        self.ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(tls/'server.crt',tls/'server.key')
        for item in [patch.dict(os.environ,BOOTH_CACHE=str(self.root),WORKER_IP='192.168.1.1',
                         BOOTH_WORKERS=str(jobs),BOOTH_TLS=str(tls)),
                     patch.dict(worker_https.ROOTS,movies=self.root),
                     patch('socket.create_connection',self.dial)]:
            item.start()
            self.addCleanup(item.stop)
        self.config=self.pair('Mac1')
        self.client=https_client.Connection(self.config)
        self.addCleanup(self.client.close)

    def pair(self,name):
        buf=io.StringIO()
        with contextlib.redirect_stdout(buf):
            worker_https.provision('pair',name)
        return dict(url='https://192.168.1.1:9444',pair=buf.getvalue().strip())

    def dial(self,*args,**kwargs):
        a,b=socket.socketpair()
        server=booth.SecureServer.__new__(booth.SecureServer)
        server.ctx=self.ctx
        server.RequestHandlerClass=worker_https.API
        threading.Thread(target=server.finish_request,args=(b,('',0)),daemon=True).start()
        return LocalSocket(fileno=a.detach())

    def test_pin_auth_and_reconnect(self):
        self.client.post('/verify')
        self.client.close()
        self.client.post('/verify')
        bad=dict(self.config,pair=self.config['pair'][:-64]+'0'*64)
        with self.assertRaises(ssl.SSLError):
            https_client.Connection(bad).post('/verify')
        worker_https.provision('revoke','Mac1')
        with self.assertRaises(PermissionError):
            self.client.post('/verify')

    def test_offsets_and_revoked_lease(self):
        jid='f'*32
        folder=workers.pool()/jid
        folder.mkdir()
        (folder/'lease').touch()
        workers.publish(folder/'request.json',dict(worker=self.config['pair'][:32],size=10))
        path='/upload/'+jid
        self.client.post(path+'/0/6',b'abc')
        self.client.close()
        self.client.post(path+'/0/6',b'abc')
        with self.assertRaises(OSError):
            self.client.post(path+'/2/6',b'bad')
        self.client.post(path+'/3/6',b'def')
        self.assertEqual((folder/'result.mp4').read_bytes(),b'abcdef')
        (folder/'lease').unlink()
        with self.assertRaises(InterruptedError):
            self.client.post(path+'/3/6',b'def')

    def test_smb_tv_handoff(self):
        with patch.dict(worker_https.ROOTS,{'smb-tv':self.root,'movies':self.root/'missing'}):
            self.test_handoff()

    def test_quality_handoff(self):
        self.test_handoff('480')

    def test_handoff(self,quality=None):
        source=self.root/'test.avi'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=960x540:rate=10',
            '-t','2','-c:v','mpeg4',str(source)],check=True)
        dest=self.root/'ready.mp4'
        self.client.post('/poll',json.dumps(dict(renditions=bool(quality))).encode())
        status=dict(quality=quality)
        outcome=[]
        t=threading.Thread(target=lambda:outcome.append(workers.request(source,dest,status,self.root)),daemon=True)
        t.start()
        for _ in range(50):
            msg=json.loads(self.client.post('/poll',json.dumps(dict(renditions=bool(quality))).encode()))
            if msg:
                break
            time.sleep(.05)
        self.assertIn('job',msg)
        self.assertEqual(msg.get('quality'),quality)
        other=https_client.Connection(self.pair('Mac2'))
        with self.assertRaises(InterruptedError):
            other.post('/source/'+msg['job']+'/0/0')
        other.close()
        job=dict(job=msg['job'],percent=0,hardware=False)
        self.client.post('/poll',json.dumps(job).encode())
        with patch.object(worker_https,'CHUNK',8192),patch.object(https_client,'CHUNK',8192):
            https_client.render(self.config,msg,job)
        self.assertFalse(job.get('failed'))
        self.client.post('/poll',json.dumps(dict(job=msg['job'],percent=100)).encode())
        t.join(5)
        self.assertEqual(outcome,[True])
        info={}
        self.assertTrue(all(prepare.inspect(dest,info)[1:]))
        self.assertEqual(info['height'],480 if quality else 540)
        self.assertTrue(json.loads(self.client.post('/poll',json.dumps(dict(job=msg['job'])).encode()))['cancel'])

    def test_capacity_before_assignment(self):
        gib=workers.GIB
        source=self.root/'example.mkv'
        source.write_bytes(b'content')
        self.client.post('/poll',json.dumps(dict(temp_free=2*gib,hardware=True)).encode())
        reported=prepare.Preparation().status()['workers'][0]
        self.assertEqual(reported['temp_free'],2*gib)
        job={}
        with patch.object(workers,'publish') as publish:
            self.assertFalse(workers.request(source,self.root/'out.mp4',job,self.root,'Converting audio'))
            publish.assert_not_called()
        self.assertEqual(job['space_skips'][0]['required'],3*gib+14)
        self.assertEqual(workers.space_needed(24*gib,True),51*gib)
        self.assertEqual(workers.space_needed(24*gib,False),27*gib)
        self.assertEqual(workers.space_needed(24*gib,True,6000),27*gib+6000000000)
        for value in (True,-1,'100',None):
            self.assertIsNone(workers.free_bytes(value))

    def test_low_space_recheck_and_cleanup(self):
        job={}
        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile,'tempdir',tmp), patch.object(
                https_client.shutil,'disk_usage') as usage, patch.object(https_client,'exchange') as exchange:
            usage.return_value.free=4*workers.GIB
            https_client.render(self.config,dict(job='1'*32,size=workers.GIB,required=5*workers.GIB,name='movie.mkv'),job)
            self.assertTrue(job['failed'] and job['space_error'])
            exchange.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()),[])
