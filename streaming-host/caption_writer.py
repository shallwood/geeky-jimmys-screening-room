"""Local-only, create-only subtitle and NFO writer for mounted media libraries."""
import json
import os
from pathlib import Path
import socket
import stat
import sys

from workers import FORMATS
from subtitles import CODES, LIMIT, validate

ROOTS = ('/media','/tv','/smb-movies','/smb-tv','/libraries')
SOCKET = '/caption-ipc/write.sock'


def save(path, code, data, roots=ROOTS):
    if code=='nfo':
        from media_info import parse
        import xml.etree.ElementTree as ET
        doc=parse(data)
        if doc.tag not in ('movie','episodedetails') or not doc.findtext('title') or any(
                child.tag not in ('title','year','season','episode','showtitle') or len(child) or child.attrib for child in doc):
            raise ValueError('Invalid metadata')
        data=ET.tostring(doc,encoding='utf-8',xml_declaration=True)
    elif code in CODES:
        validate(data,None)
    else:
        raise ValueError('Unknown sidecar')
    if path.suffix.lower() not in FORMATS:
        raise ValueError('Unsupported media or language')
    root = next((Path(r) for r in roots if path.is_relative_to(r)),None)
    if root is None or '..' in path.parts:
        raise ValueError('Outside library')
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    folder = os.open(root,flags)
    try:
        for part in path.parent.relative_to(root).parts:
            child = os.open(part,flags,dir_fd=folder)
            os.close(folder)
            folder = child
        if not stat.S_ISREG(os.stat(path.name,dir_fd=folder,follow_symlinks=False).st_mode):
            raise ValueError('Invalid source')
        name = path.stem+('.nfo' if code=='nfo' else '.'+code+'.vtt')
        fd = os.open(name,os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_WRONLY,0o644,dir_fd=folder)
        try:
            with os.fdopen(fd,'wb') as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
        except OSError:
            os.unlink(name,dir_fd=folder)
            raise
    finally:
        os.close(folder)


def send(path,code,data):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(10)
        client.connect(SOCKET)
        client.sendall(json.dumps([str(path),code]).encode()+b'\n'+data)
        client.shutdown(socket.SHUT_WR)
        if client.recv(2)!=b'OK':
            raise OSError('Sidecar unavailable')


def handle(conn):
    conn.settimeout(10)
    with conn.makefile('rb') as stream:
        header=stream.readline(8192)
        if not header.endswith(b'\n'):
            raise ValueError('Invalid header')
        path,code=json.loads(header)
        save(Path(path),code,stream.read(LIMIT+1))
        conn.sendall(b'OK')


if __name__=='__main__':
    with socket.socket(socket.AF_UNIX) as server:
        Path(SOCKET).unlink(missing_ok=True)
        server.bind(SOCKET)
        server.listen(4)
        while True:
            with server.accept()[0] as conn:
                try:
                    handle(conn)
                except Exception as exc:
                    print('Sidecar write skipped',type(exc).__name__,file=sys.stderr)
