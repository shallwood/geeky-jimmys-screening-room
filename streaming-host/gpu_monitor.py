"""Collect Intel system-wide engine counters outside Docker."""
import json
import math
from pathlib import Path
import subprocess
import time


def samples(lines):
    # intel_gpu_top versions emit a JSON array or successive JSON objects.
    buf = ''
    for line in lines:
        if not buf:
            line = line.lstrip(' [,\t\r\n')
            if not line.startswith('{'):
                continue
        buf += line
        if len(buf) > 4194304:
            raise ValueError('GPU sample too large')
        if line.rstrip().rstrip(',').rstrip().endswith('}'):
            try:
                obj = json.loads(buf.strip().rstrip(','))
            except ValueError:
                continue
            buf = ''
            yield obj


def readings(obj):
    result = {}
    for name, values in obj.get('engines', {}).items():
        engine = name.split('/')[0].strip().lower()
        if engine in ('render','video','blitter'):
            result[engine] = values.get('busy')
    result['rc6'] = obj.get('rc6', {}).get('value')
    return {k:round(v,2) for k,v in result.items()
            if type(v) in (float,int) and math.isfinite(v) and 0 <= v <= 100}


def latest(path=Path('/var/lib/screening-gpu/load.json')):
    try:
        if not 0 <= time.time()-path.stat().st_mtime <= 15:
            return None
        data = json.loads(path.read_text())
        return {k:v for k,v in data.items() if k in ('render','video','blitter','rc6')
                and type(v) in (float,int) and 0 <= v <= 100} or None
    except (OSError, ValueError, AttributeError):
        return None


if __name__ == '__main__':
    target = Path('/var/lib/screening-gpu/load.json')
    with subprocess.Popen(['/usr/bin/intel_gpu_top','-J','-s','4000'],
                          stdout=subprocess.PIPE,text=True) as proc:
        for obj in samples(proc.stdout):
            load = readings(obj)
            if any(k in load for k in ('render','video','blitter')):
                tmp = target.with_suffix('.tmp')
                tmp.write_text(json.dumps(load))
                tmp.replace(target)
