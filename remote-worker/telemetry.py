"""Best-effort machine counters. None means unavailable, including first deltas."""
import ctypes
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

LOAD=('cpu','gpu','render','video','encode','decode','temperature')
PROGRESS=('fps','speed','eta','mbps')
LIMITS={**dict.fromkeys(LOAD,100),'temperature':160,'fps':1e6,'speed':1e6,'eta':31536000,'mbps':1e6}


def number(value,maximum):
    try:
        n=float(value)
        if math.isfinite(n) and 0<=n<=maximum:
            return round(n,3)
    except (ValueError,TypeError,OverflowError):
        pass
    return None


def clean(data,fields):
    if not isinstance(data,dict):
        data={}
    return {key:number(data.get(key),LIMITS[key]) for key in fields}


def progress(block,seconds):
    fps=number(block.get('fps'),LIMITS['fps'])
    speed=number(str(block.get('speed','')).strip().rstrip('x'),LIMITS['speed'])
    done=number(block.get('out_time_us'),1e15)
    remaining=max(0,seconds-done/1e6) if done is not None else None
    return dict(fps=fps,speed=speed,eta=math.ceil(remaining/speed) if speed and remaining is not None else None)


def transfer(count,total,start):
    elapsed=time.monotonic()-start
    rate=count/elapsed if elapsed>=.5 else 0
    return dict(mbps=rate*8/1e6 if rate else None,eta=math.ceil((total-count)/rate) if rate else None)


def cpu_ticks():
    if sys.platform=='darwin':
        lib=ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        ticks=(ctypes.c_uint32*4)()
        length=ctypes.c_uint32(4)
        port=lib.mach_host_self()
        try:
            if lib.host_statistics(port,3,ticks,ctypes.byref(length))==0 and length.value==4:
                return sum(ticks),ticks[2]
        finally:
            lib.mach_port_deallocate(ctypes.c_uint.in_dll(lib,'mach_task_self_').value,port)
    elif sys.platform=='linux':
        values=list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
        return sum(values),sum(values[3:5])


def mac_gpu():
    text=subprocess.check_output(['/usr/sbin/ioreg','-r','-c','IOAccelerator','-l'],
                                 timeout=2,stderr=subprocess.DEVNULL,text=True,errors='replace')
    values={}
    for field,label in [('gpu','Device'),('encode','Video Encode'),('decode','Video Decode')]:
        matches=re.findall('"'+label+r' Utilization %"\s*=\s*(\d+)',text)
        if matches:
            values[field]=max(map(int,matches))
    return values


def intel_ticks(pid):
    # Deduplicate DRM file descriptors belonging to the same client.
    clients={}
    for fd in Path(f'/proc/{pid}/fdinfo').glob('[0-9]*'):
        try:
            text=fd.read_text()
        except OSError:
            continue
        match=re.search(r'drm-client-id:\s*(\d+)',text)
        if not match or not re.search(r'drm-driver:\s*(i915|xe)\b',text):
            continue
        for name,n in re.findall(r'drm-engine-(render|video):\s*(\d+) ns',text):
            clients[match[1],name]=int(n)
    return {k:sum(n for (_,engine),n in clients.items() if engine==k)
            for k in ('render','video') if any(engine==k for _,engine in clients)}


def linux_gpu():
    values={}
    device=Path('/sys/class/drm')/Path(os.getenv('BOOTH_VAAPI') or 'renderD128').name/'device'
    for key,pattern,scale in [('gpu','gpu_busy_percent',1),('temperature','hwmon/hwmon*/temp1_input',1000)]:
        try:
            values[key]=float(next(device.glob(pattern)).read_text())/scale
        except (OSError,ValueError,StopIteration):
            pass
    if shutil.which('nvidia-smi') and not os.getenv('BOOTH_VAAPI'):
        data=subprocess.check_output(['nvidia-smi','--query-gpu=utilization.gpu,utilization.encoder,utilization.decoder,temperature.gpu',
            '--format=csv,noheader,nounits'],timeout=2,stderr=subprocess.DEVNULL,text=True)
        values.update(zip(('gpu','encode','decode','temperature'),data.splitlines()[0].split(',')))
    return values


class Sampler:
    def __init__(self):
        self.cpu=self.engine=None
        self.latest=clean({},LOAD)

    def sample(self,pid=None):
        values={}
        try:
            ticks=cpu_ticks()
            if ticks and self.cpu and ticks[0]>self.cpu[0] and ticks[1]>=self.cpu[1]:
                values['cpu']=100*(1-(ticks[1]-self.cpu[1])/(ticks[0]-self.cpu[0]))
            self.cpu=ticks
        except (OSError,ValueError,AttributeError,IndexError):
            self.cpu=None
        try:
            values.update(mac_gpu() if sys.platform=='darwin' else linux_gpu())
        except (OSError,ValueError,subprocess.SubprocessError,IndexError):
            pass
        if pid and sys.platform=='linux':
            ticks=intel_ticks(pid)
            now=time.monotonic_ns()
            if self.engine and self.engine[0]==pid:
                _,before,old=self.engine
                for key,n in ticks.items():
                    if key in old and n>=old[key] and now>before:
                        values[key]=min(100,100*(n-old[key])/(now-before))
            self.engine=pid,now,ticks
        else:
            self.engine=None
        self.latest=clean(values,LOAD)
        return self.latest

    def start(self,process=lambda:None):
        def watch():
            while True:
                try:
                    self.sample(getattr(process(),'pid',None))
                except Exception:
                    self.latest=clean({},LOAD)
                time.sleep(4)
        threading.Thread(target=watch,name='load-monitor',daemon=True).start()
