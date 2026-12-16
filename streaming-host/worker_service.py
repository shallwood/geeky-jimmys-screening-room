"""Per-user macOS screening worker. Install on each participating Mac."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import quote

LABEL='app.geekyjimmy.screening-worker'
FILES=('telemetry.py','https_client.py','mac_worker.py','workers.py','prepare.py','engine.py','worker_service.py')


def mounts():
    result={}
    for line in subprocess.check_output(['/sbin/mount'],text=True).splitlines():
        if ' (smbfs,' not in line:
            continue
        remote,_,path=line.partition(' on ')
        path=path.split(' (smbfs,')[0]
        if path in ('/Volumes/Storage','/Volumes/Movies','/Volumes/TV'):
            address=remote.removeprefix('//').split('@')[-1]
            if '/' in address and ':' not in address:
                result[path]='smb://'+quote(address,safe='/%.-_')
    return result


def reconnect(shares):
    while True:
        for path,url in shares.items():
            if os.path.ismount(path):
                continue
            try:
                subprocess.run(['/usr/bin/osascript','-e','on run argv','-e',
                    'mount volume (item 1 of argv)','-e','end run',url],
                    timeout=45,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            except (OSError,subprocess.SubprocessError):
                print('Waiting for',path,'· reconnect in Finder if prompted',flush=True)
        time.sleep(120)


def install(home,source,shares,config_https=None):
    local=home/'Library/Application Support/ScreeningWorker'
    plist=home/'Library/LaunchAgents'/(LABEL+'.plist')
    log=home/'Library/Logs/ScreeningWorker.log'
    for path in (local,plist.parent,log.parent):
        path.mkdir(parents=True,exist_ok=True)
    for name in FILES:
        tmp=local/(name+'.new')
        shutil.copyfile(source/name,tmp)
        tmp.replace(local/name)
    if config_https:
        target=local/'https.plist'
        with (local/'https.new').open('wb') as f:
            os.fchmod(f.fileno(),0o600)
            plistlib.dump(config_https,f)
        (local/'https.new').replace(target)
    else:
        (local/'https.plist').unlink(missing_ok=True)
        (local/'shares.plist').write_bytes(plistlib.dumps(shares))
    config=dict(Label=LABEL,ProgramArguments=[sys.executable,'-B','-u',str(local/'worker_service.py'),'run'],
                KeepAlive=True,RunAtLoad=True,ThrottleInterval=30,
                StandardOutPath=str(log),StandardErrorPath=str(log),
                EnvironmentVariables=dict(PATH=os.environ['PATH']))
    tmp=plist.with_suffix('.new')
    tmp.write_bytes(plistlib.dumps(config))
    tmp.replace(plist)
    return plist


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['install','remove','run','status'])
    parser.add_argument('--https',metavar='LAN_URL')
    options=parser.parse_args()
    action=options.action
    os.environ['PATH']+=':/opt/homebrew/bin:/usr/local/bin'
    home=Path.home()
    source=Path(__file__).resolve().parent
    domain='gui/'+str(os.getuid())
    target=domain+'/'+LABEL
    if action=='run':
        if (source/'https.plist').exists():
            import https_client
            https_client.run(plistlib.loads((source/'https.plist').read_bytes()))
            return
        shares=plistlib.loads((source/'shares.plist').read_bytes())
        threading.Thread(target=reconnect,args=(shares,),daemon=True).start()
        import runpy
        sys.argv=['mac_worker.py','--spool','/Volumes/Storage/streaming-workers']
        runpy.run_path(str(source/'mac_worker.py'),run_name='__main__')
        return
    if action=='status':
        sys.exit(subprocess.call(['launchctl','print',target]))
    if action=='remove':
        subprocess.run(['launchctl','bootout',target],check=False)
        (home/'Library/LaunchAgents'/(LABEL+'.plist')).unlink(missing_ok=True)
        return
    import mac_worker
    mac_worker.ensure_tools(parser)
    config_https=None
    shares={}
    saved=home/'Library/Application Support/ScreeningWorker/https.plist'
    if options.https:
        import getpass
        from https_client import Connection
        config_https=dict(url=options.https,pair=getpass.getpass('Private pairing key: ').strip())
        try:
            client=Connection(config_https)
            client.post('/verify')
            client.close()
        except Exception as exc:
            parser.error(str(exc))
    elif saved.exists():
        config_https=plistlib.loads(saved.read_bytes())
    else:
        shares=mounts()
        if len(shares)!=3:
            parser.error('Mount Storage, Movies and TV or specify --https URL.')
    plist=install(home,source,shares,config_https)
    if subprocess.call(['launchctl','print',target],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)==0:
        subprocess.run(['launchctl','bootout',target],check=True)
    subprocess.run(['launchctl','bootstrap',domain,str(plist)],check=True)
    print('Worker registered. Check ~/Library/Logs/ScreeningWorker.log')


if __name__=='__main__':
    main()
