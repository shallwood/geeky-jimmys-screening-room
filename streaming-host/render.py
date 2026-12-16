"""Render on a local workstation. Publish only complete MP4s to the shared folder."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import sys

import prepare


def render(source,root,output,kind):
    source = source.resolve(strict=True)
    relative = source.relative_to(root.resolve(strict=True))
    if source.suffix.lower() not in ('.mkv','.avi') or not source.is_file():
        raise ValueError('Choose an MKV or AVI')
    dest = output/kind/relative.parent/(source.name+'.mp4')
    dest.parent.mkdir(parents=True,exist_ok=True)
    if not dest.parent.resolve().is_relative_to(output.resolve()) or dest.is_symlink():
        raise ValueError('Invalid output folder')
    if dest.exists() and dest.stat().st_size and dest.stat().st_mtime >= source.stat().st_mtime:
        print('Already rendered:',dest)
        return
    with TemporaryDirectory() as folder:
        local = Path(folder)/'ready.mp4'
        print('Rendering',source.name,flush=True)
        prepare.convert(source,local,{})
        if shutil.disk_usage(dest.parent).free < local.stat().st_size+3*prepare.GIB:
            raise OSError('Insufficient shared disk space')
        pending = dest.with_name('.'+dest.name+'.'+os.urandom(6).hex()+'.partial')
        try:
            shutil.copyfile(local,pending)
            pending.replace(dest)
        finally:
            pending.unlink(missing_ok=True)
    print('Ready for scan:',dest)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('files',type=Path,nargs='+')
    parser.add_argument('--movies',type=Path,default=Path('/Volumes/Movies'))
    parser.add_argument('--tv',type=Path,default=Path('/Volumes/TV'))
    parser.add_argument('--smb-tv',type=Path)
    parser.add_argument('--output',type=Path,default=Path(__file__).resolve().parents[1]/'streaming-rendered')
    args=parser.parse_args()
    for f in args.files:
        for kind,root in [('smb-tv',args.smb_tv),('movies',args.movies),('tv',args.tv)]:
            if root and f.resolve().is_relative_to(root.resolve()):
                render(f,root,args.output,kind)
                break
        else:
            sys.exit('Source must be under the selected movie or TV root')
