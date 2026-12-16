"""Offline title normalization and opt-in repairs for Screening Room."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from xml.sax.saxutils import escape

TECH = re.compile(r'(?i)[ ._\[(\-]+(?:2160p|1080[pi]|720p|480p|360p|bluray|blu[ .-]ray|'
                  r'web[ .-]?(?:rip|dl)|[xh][ .]?26[45]|uhd|bdrip|hdrip|dvdrip|hdtv|remux)(?![a-z0-9])')
PACK = re.compile(r'(?i)[ ._-]+(?:complete[ ._-]+)?(?:s|seasons?[ ._-]*)\d{1,2}'
                  r'(?:[ ._]*[-–][ ._]*s?\d{1,2})?(?:[ ._-]+complete)?$')
EPISODE = re.compile(r'(?i)(?<![a-z0-9])s\d{1,2}e\d{1,3}(?:-e\d{1,3})?(?!\d)')


def normalize(value, *, series=False, filename=False):
    if len(value) > 1024 or re.search(r'(?i)\b(?:kbps|fps|mbps)\b', value):
        return value
    marker = TECH.search(value)
    name = value[:marker.start()].rstrip(' _-') if marker else value
    if series:
        name = PACK.sub('', name)
    if filename or (name != value and ('_' in name or ' ' not in name)):
        name = re.sub(r'[._]+', ' ', name).strip(' -')
        name = ' '.join(name.split())
    return name or value


def history_title(value):
    base, _, tail = value.rpartition(' [') if re.search(r' \[[0-9a-f]{8}\]\+*$', value) else (value,'','')
    match = EPISODE.search(base)
    if match:
        prefix = base[:match.start()].rstrip()
        suffix = base[match.end():]
        result = normalize(prefix, series=True) + base[len(prefix):match.end()] + normalize(suffix)
    else:
        result = normalize(base)
    return result + (' [' + tail if tail else '')


def history(path, apply):
    db = sqlite3.connect(path.as_uri() + ('?mode=rw' if apply else '?mode=ro'), uri=True)
    try:
        with db:
            if apply:
                db.execute('BEGIN IMMEDIATE')
            changes = []
            for key, old in db.execute('SELECT id,title FROM plays WHERE title IS NOT NULL'):
                new = history_title(old)
                if old != new:
                    print(f'Play {key}: {old!r} → {new!r}')
                    changes.append((new,key,old))
            if apply and changes:
                with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix='titles-', suffix='.json', delete=False) as f:
                    json.dump([dict(id=k, before=o, after=n) for n,k,o in changes], f)
                    f.flush()
                    os.fsync(f.fileno())
                    print('Backup', f.name)
                db.executemany('UPDATE plays SET title=? WHERE id=? AND title=?', changes)
            return len(changes)
    finally:
        db.close()


def repair(path, apply):
    import media_info
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        return False
    with path.open('rb') as f:
        raw = f.read(media_info.MAX_XML+1)
    doc = media_info.parse(raw)
    updated = raw
    for field in ('title','showtitle'):
        nodes = doc.findall(field)
        if len(nodes) != 1 or len(nodes[0]) or not nodes[0].text:
            continue
        old = nodes[0].text
        new = normalize(old, series=field=='showtitle' or doc.tag=='tvshow')
        if new == old:
            continue
        # Only patch a unique plain text element. Preserve all surrounding XML.
        matches = list(re.finditer(b'<' + field.encode() + b'>([^<]*)</' + field.encode() + b'>', updated))
        if len(matches) != 1:
            continue
        start,end = matches[0].span(1)
        candidate = updated[:start] + escape(new).encode() + updated[end:]
        if media_info.parse(candidate).findtext(field) != new:
            continue
        print(f'{path} {field}: {old!r} → {new!r}')
        updated = candidate
    if updated == raw:
        return False
    if apply:
        stat = path.stat()
        with path.with_name(path.name+'.bak').open('xb') as backup:
            backup.write(raw)
            backup.flush()
            os.fsync(backup.fileno())
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            temp = Path(tmp.name)
        try:
            temp.write_bytes(updated)
            temp.chmod(stat.st_mode & 0o777)
            current = path.lstat()
            if (not os.path.samestat(current, stat) or current.st_mtime_ns != stat.st_mtime_ns
                    or current.st_size != len(raw) or path.read_bytes() != raw):
                raise OSError('NFO changed during cleanup')
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    return True


def main():
    import xml.etree.ElementTree as ET
    from workers import MEDIA_ROOTS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=['history','nfo'])
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--verbose', action='store_true', help='List individual NFO skips')
    args = parser.parse_args()
    skipped = Counter()
    def skip(path, reason):
        skipped[reason] += 1
        if args.verbose:
            print('Skipped', path, reason)
    count = errors = 0
    def report(exc):
        nonlocal errors
        errors += 1
        print('Skipped', exc)
    if args.target == 'history':
        count = history(Path(os.environ['BOOTH_CACHE'])/'history.sqlite', args.apply)
    else:
        for root in MEDIA_ROOTS.values():
            if not root.is_dir() or root.is_symlink():
                continue
            for folder,dirs,files in os.walk(root, onerror=report):
                dirs[:] = [d for d in dirs if not d.startswith(('.','#','$','@'))]
                for name in files:
                    if name.startswith('.') or not name.lower().endswith('.nfo'):
                        continue
                    path = Path(folder)/name
                    if path.parent == root and name.lower() in ('movie.nfo','tvshow.nfo'):
                        skip(path, 'ambiguous library-level metadata')
                        continue
                    try:
                        count += repair(path, args.apply)
                    except (ValueError, ET.ParseError) as exc:
                        skip(path, 'unsupported XML type' if str(exc)=='Unknown NFO'
                             else 'unrecognized or invalid NFO')
                    except OSError as exc:
                        report(f'{path}: {exc}')
    for reason, total in skipped.items():
        print('Skipped', total, reason)
    print(args.target, 'changed' if args.apply else 'would change', count, 'errors', errors)
    return int(bool(errors))


if __name__ == '__main__':
    raise SystemExit(main())
