"""Refresh or verify the standalone Mac worker from the booth installer manifest."""
import argparse
import ast
from pathlib import Path

root = Path(__file__).resolve().parent
src = root / 'streaming-host'
out = root / 'remote-worker'
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--check', action='store_true')
args = parser.parse_args()
manifest = ast.parse((src / 'worker_service.py').read_text())
files = next(ast.literal_eval(n.value) for n in manifest.body
             if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'FILES' for t in n.targets))
if out.is_symlink() or not files or any(Path(f).name != f or not f.endswith('.py') for f in files):
    raise SystemExit('Invalid worker manifest or destination')
if not args.check:
    out.mkdir(exist_ok=True)
changed = []
for name in files:
    source, target = src / name, out / name
    if source.is_symlink() or target.is_symlink():
        raise SystemExit('Refusing symlink ' + name)
    data = source.read_bytes()
    if not target.exists() or target.read_bytes() != data:
        changed.append(name)
        if not args.check:
            tmp = target.with_suffix('.py.new')
            with tmp.open('xb') as stream:
                stream.write(data)
            tmp.replace(target)
if args.check and changed:
    raise SystemExit('Run python3 sync-worker.py to refresh ' + ', '.join(changed))
print('Verified',len(files),'worker modules')
