"""Offline one-time move of prepared media only, with byte verification."""
from pathlib import Path
import os
import re
import shutil
import sys
import tempfile


def migrate(old,new,move):
    videos=[p for p in old.iterdir() if re.fullmatch(r'[0-9a-f]{64}\.mp4',p.name)
            and not p.is_symlink() and p.is_file()]
    with tempfile.TemporaryFile(dir=new) as probe:
        probe.write(b'test')
        probe.flush()
    needed=sum(p.stat().st_size for p in videos if not (new/p.name).exists())
    print(len(videos),'prepared files,',round(needed/1024**3,2),'GiB to copy',flush=True)
    if shutil.disk_usage(new).free < needed+3*1024**3:
        raise OSError('Insufficient Storage capacity including 3 GiB reserve')
    if not move:
        return
    for index,p in enumerate(videos,1):
        target=new/p.name
        if not target.exists():
            with tempfile.NamedTemporaryFile(dir=new,delete=False) as f:
                temp=Path(f.name)
                try:
                    with p.open('rb') as src:
                        shutil.copyfileobj(src,f,1024**2)
                    f.flush()
                    shutil.copystat(p,temp)
                    os.fsync(f.fileno())
                    os.link(temp,target)
                finally:
                    temp.unlink(missing_ok=True)
        if target.is_symlink() or not target.is_file():
            raise ValueError('Invalid target')
        with p.open('rb') as src,target.open('rb') as dst:
            while True:
                block=src.read(1024**2)
                if block!=dst.read(1024**2):
                    raise ValueError('Cache conflict, original retained')
                if not block:
                    break
        fd=os.open(new,os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        p.unlink()
        print('Verified and moved',index,'of',len(videos),flush=True)


if __name__=='__main__':
    migrate(Path('/old'),Path('/new'),sys.argv[1]=='move')
