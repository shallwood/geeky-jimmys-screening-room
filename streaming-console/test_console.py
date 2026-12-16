import http.client
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import console
ROOT = Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT.parent/'streaming-host'))
import screening
import booth


class LocalSocket(socket.socket):
    def setsockopt(self,level,opt,*args):
        if level != socket.IPPROTO_TCP:
            super().setsockopt(level,opt,*args)


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.sdir,cls.cdir = [os.path.join(cls.tmp.name,d) for d in ('server','client')]
        for d in (cls.sdir,cls.cdir):
            os.mkdir(d)
        subprocess.run(['sh',str(ROOT/'certs.sh')],check=True,capture_output=True,
                       env=dict(os.environ,SERVER_DIR=cls.sdir,CLIENT_DIR=cls.cdir))
        cls.ctx = booth.context(cls.sdir)
        cls.client = console.context(cls.cdir)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        path = ROOT.parent/'streaming-host/test-media/sample.mp4'
        self.s = screening.Session('Sample',path,'https://example.invalid',catalog={'B':path,'C':path})
        self.cookie = ''

    def dial(self,*args,**kwargs):
        a,b = socket.socketpair()
        a.settimeout(5)
        server = booth.SecureServer.__new__(booth.SecureServer)
        server.ctx,server.session,server.RequestHandlerClass = self.ctx,self.s,booth.API
        threading.Thread(target=booth.SecureServer.finish_request,args=(server,b,('',0)),daemon=True).start()
        return LocalSocket(fileno=a.detach())

    def submit(self, action, origin=console.ORIGIN, **data):
        a,b = socket.socketpair()
        server = SimpleNamespace(ctx=self.client)
        def handle():
            with b:
                console.Console(b,('localhost',0),server)
        worker = threading.Thread(target=handle)
        worker.start()
        with a,patch('socket.create_connection',self.dial):
            a.settimeout(10)
            body=json.dumps(dict(action=action,**data))
            a.sendall((f'POST /api HTTP/1.0\r\nOrigin: {origin}\r\nCookie: {self.cookie}\r\n'
                       f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'+body).encode())
            r=http.client.HTTPResponse(a)
            r.begin()
            result=r.read()
            if r.getheader('Set-Cookie'):
                self.cookie=r.getheader('Set-Cookie').split(';')[0]
        worker.join()
        return r.status,result

    def command(self,action,**data):
        code,body=self.submit(action,**data)
        self.assertEqual(code,200,body)
        return json.loads(body)

    def test_tls(self):
        with patch('socket.create_connection',self.dial):
            no_cert=ssl.create_default_context(cafile=self.cdir+'/ca.crt')
            with self.assertRaises((OSError,http.client.HTTPException)):
                console.forward(no_cert,b'{"action":"status"}')
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.client.wrap_socket(self.dial(),server_hostname='other.invalid')
            self.assertEqual(console.forward(self.client,b'{"action":"status"}')[0],200)

    def test_session(self):
        self.assertEqual(self.submit('host-view')[0],401)
        self.assertEqual(self.submit('status')[0],401)
        self.assertEqual(self.submit('login',key='invalid')[0],401)
        self.command('login',key=console.PASSWORD)
        self.assertEqual(self.submit('start',origin='https://other.invalid')[0],403)
        self.assertEqual(self.command('start',title='Sample')['state'],'paused')
        guest=self.command('invite')
        host=self.command('host-view')
        self.assertEqual(host['url'],guest['url']+'#host='+self.s.host_key)
        self.assertNotIn(self.s.host_key,json.dumps(self.command('status')))
        self.assertNotIn('#',guest['url'])
        self.command('resume')
        self.command('queue-add',title='B')
        d=self.command('queue-add',title='C')
        d=self.command('queue-move',index=1,to=0,revision=d['revision'])
        self.assertEqual(d['queue'],['C','B'])
        self.assertEqual(self.submit('queue-remove',index=1,revision=0)[0],409)
        self.command('auto',value=False)
        self.s.offset=self.s.duration
        self.assertEqual(self.command('status')['state'],'ended')
        self.command('auto',value=True)
        d=self.command('status')
        self.assertEqual(d['title'],'C')
        self.command('queue-next',revision=d['revision'])
        self.assertEqual(self.command('invite'),guest)
        self.command('pause')
        self.assertEqual(self.command('restart')['state'],'playing')
        self.s.monitor.heartbeat('abc','Buffering')
        self.s.monitor.heartbeat('abc','Playing')
        self.s.monitor.sample(self.s)
        self.assertEqual(self.command('status')['guests'][0]['state'],'Playing')
        self.s.monitor.people['abc'].seen-=20
        self.s.monitor.sample(self.s)
        self.assertFalse(self.command('status')['guests'])
        self.command('stop')
        report=self.submit('report')[1]
        self.assertIn(b'buffering,1',report)
        self.assertIn(b'cpu_avg',report)
        self.assertNotIn(guest['url'].encode(),report)
        self.command('logout')
        self.assertEqual(self.submit('status')[0],401)


class ConsoleApp(unittest.TestCase):
    def test_app_assets(self):
        def get(path):
            a,b=socket.socketpair()
            def handle():
                with b:
                    console.Console(b,('localhost',0),SimpleNamespace())
            worker=threading.Thread(target=handle)
            worker.start()
            with a:
                a.sendall(f'GET {path} HTTP/1.0\r\n\r\n'.encode())
                r=http.client.HTTPResponse(a)
                r.begin()
                data=r.read()
            worker.join()
            self.assertEqual(r.status,200)
            return data
        self.assertIn(b'manifest.webmanifest',get('/'))
        manifest=json.loads(get('/manifest.webmanifest'))
        self.assertEqual(manifest['start_url'],'/')
        for n in (180,192,512):
            self.assertEqual(int.from_bytes(get(f'/app-{n}.png')[16:20],'big'),n)
        for path in ('/sw.js','/install.js'):
            self.assertTrue(get(path))
