import http.client
import json
import os
import secrets
import ssl
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ORIGIN = os.getenv('CONSOLE_ORIGIN','https://console.example.org')
STATIC = {'/camera.svg':('camera.svg','image/svg+xml'),'/':('index.html','text/html; charset=utf-8'),'/style.css':('style.css','text/css'),
          '/dashboard.js':('dashboard.js','text/javascript')}
STATIC.update({
    '/manifest.webmanifest':('manifest.webmanifest','application/manifest+json'),
    '/install.js':('install.js','text/javascript'),
    '/sw.js':('sw.js','text/javascript'),
    **{f'/app-{n}.png':(f'app-{n}.png','image/png') for n in (180,192,512)}
})
LOCK = threading.Lock()
PASSWORD = secrets.token_urlsafe(32)
sessions = {}


def context(folder):
    ctx = ssl.create_default_context(cafile=folder+'/ca.crt')
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(folder+'/client.crt',folder+'/client.key')
    return ctx


def forward(ctx, body):
    conn = http.client.HTTPSConnection('screening-stream',9443,context=ctx,timeout=15)
    try:
        conn.request('POST','/control',body,{'Content-Type':'application/json'})
        r = conn.getresponse()
        return r.status,r.read(),r.getheader('Content-Type')
    finally:
        conn.close()


class Console(BaseHTTPRequestHandler):
    timeout = 15
    def log_message(self,*args):
        pass

    def reply(self, code, body=b'', mime='application/json', cookie=None):
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','private, no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        if cookie is not None:
            self.send_header('Set-Cookie','__Host-booth='+cookie+'; Secure; HttpOnly; Path=/; SameSite=Strict; Max-Age='+('28800' if cookie else '0'))
        if mime == 'text/csv':
            self.send_header('Content-Disposition','attachment; filename="screening-session.csv"')
        self.end_headers()
        if self.command!="HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if self.path not in STATIC:
            return self.reply(404)
        file,mime = STATIC[self.path]
        self.reply(200,Path(__file__).with_name(file).read_bytes(),mime)

    def do_POST(self):
        if self.path != '/api' or self.headers.get('Origin') != ORIGIN or self.headers.get_content_type() != 'application/json':
            return self.reply(403)
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0 < length <= 16384:
                raise ValueError
            body = self.rfile.read(length)
            obj = json.loads(body)
            action = obj['action']
        except (ValueError,TypeError,KeyError):
            return self.reply(400)
        jar = SimpleCookie(self.headers.get('Cookie',''))
        key = jar['__Host-booth'].value if '__Host-booth' in jar else ''
        with LOCK:
            t = time.monotonic()
            for old in list(sessions):
                if sessions[old] < t:
                    sessions.pop(old)
            valid = key in sessions
            if action == 'login':
                valid = secrets.compare_digest(str(obj.get('key','')).encode(),PASSWORD.encode())
                if valid:
                    if len(sessions) >= 16:
                        sessions.pop(next(iter(sessions)))
                    key = secrets.token_urlsafe(32)
                    sessions[key] = t+28800
            elif action == 'logout':
                sessions.pop(key,None)
        if not valid:
            return self.reply(401)
        if action in ('login','logout'):
            return self.reply(200,b'{}',cookie=key if action == 'login' else '')
        try:
            result = forward(self.server.ctx,body)
        except (OSError,http.client.HTTPException):
            return self.reply(502,b'"Secure booth connection unavailable"')
        self.reply(*result)


if __name__ == '__main__':
    if not ORIGIN.startswith('https://'):
        raise SystemExit('HTTPS console origin required')
    with open('/tmp/login-key','x',opener=lambda p,f: os.open(p,f,0o600)) as f:
        f.write(PASSWORD+'\n')
    with ThreadingHTTPServer(('0.0.0.0',9400),Console) as server:
        server.ctx = context('/tls')
        server.serve_forever()
