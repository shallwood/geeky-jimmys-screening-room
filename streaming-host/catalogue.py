"""Read-only discovery. Do not open or probe every file on the NAS."""
from clean_titles import normalize
import prepare
import hashlib
import os
import re
import secrets
import threading
from pathlib import Path

from booth import now

from workers import FORMATS
IGNORE = {'trashbox','temporary items','@eadir','recycle bin','recycler','system volume information','lost+found','subs','subtitles'}


def label(path):
    name = normalize(path.stem, filename=True)
    name = re.sub(r'\s+((?:19|20)\d{2})$',r' (\1)',name)
    return name.strip() or path.stem


def discover(root, configured):
    found = {}
    def fail(error):
        raise error
    for folder,dirs,files in os.walk(root,onerror=fail,followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(('.', '#','$'))
                         and d.casefold() not in IGNORE and not (Path(folder)/d).is_symlink())
        for name in sorted(files):
            path = Path(folder)/name
            if (name.startswith('.') or path.suffix.lower() not in FORMATS or
                    path.is_symlink() or not path.is_file() or path.stat().st_size == 0):
                continue
            if not path.resolve(strict=True).is_relative_to(root):
                continue
            found[path] = label(path)
    mapping = {k:p for k,p in configured.items() if p in found}
    reserved = set(mapping.values())
    names = {k.casefold() for k in mapping}
    for path,display in found.items():
        if path in reserved:
            continue
        title = display
        if title.casefold() in names:
            suffix = hashlib.sha256(os.fsencode(path.relative_to(root))).hexdigest()[:8]
            title = f'{display} [{suffix}]'
            while title.casefold() in names:
                title += '+'
        names.add(title.casefold())
        mapping[title] = path
    return dict(sorted(mapping.items(),key=lambda item:item[0].casefold()))


class Catalogue:
    def __init__(self, configured):
        self.prep = prepare.Preparation()
        self.configured = configured.copy()
        self.root = self.tv = self.smb = self.smb_tv = None
        self.records = None
        self.details = {}
        self.detail_revision = 0
        self.checking = False
        self.check_list = []
        self.check_total = 0
        self.check_done = 0
        self.check_stop = False
        self.render_root = Path(os.environ['RENDER_ROOT']) if os.getenv('RENDER_ROOT') else None
        self.added = set()
        self.version = secrets.token_hex(8)
        self.info = dict(running=False, last=None, added=0, removed=0, error=None)

    def bump(self):
        self.version = secrets.token_hex(8)

    def snapshot(self, session):
        return dict(self.info,checking=self.checking,check_total=self.check_total,check_done=self.check_done,detail_revision=self.detail_revision,tv=bool(self.tv),smb=bool(self.smb),smb_tv=bool(self.smb_tv),job=self.prep.status(),version=self.version,total=len(session.catalog))

    def items(self, session):
        if self.records is not None:
            return [dict(row,**self.details.get(session.catalog[row['title']],{}),prepared=session.catalog[row['title']] in self.prep.ready) for row in self.records]
        return [dict(title=k, name=label(p), file=str(p.relative_to(self.root)) if self.root else p.name,
                     format=p.suffix[1:].upper(), fresh=p in self.added)
                for k,p in session.catalog.items()]

    def check_media(self,session,obj):
        if self.checking or self.info['running']:
            return 409,'Scan already running'
        if not self.records or obj.get('version')!=self.version:
            return 409,'Catalogue changed'
        indices=obj.get('indices')
        if obj.get('all') is True:
            indices=list(range(len(self.records)))
        elif not isinstance(indices,list) or not 1<=len(indices)<=1000 or any(
                type(i)!=int or not 0<=i<len(self.records) for i in indices):
            return 400,'Invalid selection'
        paths=dict.fromkeys(session.catalog[self.records[i]['title']] for i in indices)
        self.check_list=[(p,self.prep.keys.get(p)) for p in paths if
                         self.details.get(p,{}).get('requirement') in (None,'Check failed')]
        if not self.check_list:
            return 409,'These files have already been checked'
        self.check_list.reverse()
        self.check_total=len(self.check_list)
        self.check_done=0
        self.check_stop=False
        self.checking=True
        threading.Thread(target=self.check_page,args=(session,),daemon=True).start()
        return 200,session.monitor.view(session)

    def check_page(self,session):
        while True:
            with session.lock:
                if not self.check_list or self.check_stop:
                    self.check_list.clear()
                    self.checking=False
                    session.monitor.event('Media check stopped' if self.check_stop else 'Media check complete')
                    return
                path,key=self.check_list.pop()
            try:
                info={}
                if path.resolve(strict=True)!=path:
                    raise ValueError
                prepare.inspect(path,info)
            except Exception:
                info={'requirement':'Check failed'}
            with session.lock:
                if key==self.prep.keys.get(path) and not self.check_stop:
                    self.details[path]=info
                    self.detail_revision+=1
                self.check_done+=1

    def start(self, session):
        # Call with the session lock held. Keep directory traversal outside that lock.
        if self.root is None or self.info['running']:
            return False
        self.info.update(running=True,error=None)
        session.monitor.event('Catalogue scan started')
        threading.Thread(target=self.scan,args=(session,),daemon=True).start()
        return True

    def scan(self, session):
        try:
            roots = [(self.root,False)]
            if self.tv:
                roots.append((self.tv,True))
            if self.smb and self.smb not in (self.root,self.tv):
                roots.append((self.smb,False))
            if self.smb_tv and self.smb_tv not in (self.root,self.tv,self.smb):
                roots.append((self.smb_tv,True))
            new,records = index_files(roots,self.configured)
            for row in records:
                path=new[row['title']]
                if self.smb_tv and path.is_relative_to(self.smb_tv):
                    row['source']='SMB TV'
                elif self.smb and path.is_relative_to(self.smb):
                    row['source']='SMB'
            keys,ready = self.prep.lookup(new)
            if self.render_root and self.render_root.is_dir():
                base = self.render_root.resolve()
                for row in records:
                    p = new[row['title']]
                    if p.suffix.lower() not in ('.mkv','.avi'):
                        continue
                    kind = 'tv' if self.tv and p.is_relative_to(self.tv) else 'movies'
                    if self.smb_tv and p.is_relative_to(self.smb_tv):
                        kind='smb-tv'
                    elif self.smb and p.is_relative_to(self.smb):
                        kind='smb'
                    candidate = base/kind/(row['file']+'.mp4')
                    if (candidate.is_file() and candidate.resolve()==candidate
                            and candidate.stat().st_size and candidate.stat().st_mtime >= p.stat().st_mtime):
                        ready[p] = candidate
                        row['external'] = True
            if not new:
                raise OSError('empty mount')
            with session.lock:
                # A scan may overlap conversion. Never redirect a live or queued
                # title to another file when a duplicate appears or a mount drops.
                protected = {t for t,_ in self.prep.pending}
                protected.update(t for t,_,_ in session.queue)
                if session.token:
                    protected.add(session.title)
                if self.prep.job.get('busy') and not self.prep.job.get('automatic'):
                    protected.update(session.catalog)
                for title in protected:
                    source = session.catalog.get(title)
                    if source is None or new.get(title)!=source or self.prep.keys.get(source)!=keys.get(source):
                        self.info.update(running=False,error='Active or queued media changed. Previous catalogue retained. Retry after playback.')
                        session.monitor.event('Scan deferred · active media changed')
                        return
                # A job may have published its validated file after lookup().
                for source,dest in self.prep.ready.items():
                    if keys.get(source)==dest and source not in ready and dest.is_file():
                        ready[source]=dest
                before = set(session.catalog.values())
                after = set(new.values())
                self.added = after-before
                removed = before-after
                for row in records:
                    row['fresh'] = new[row['title']] in self.added
                self.details={p:d for p,d in self.details.items() if p in keys and keys[p]==self.prep.keys.get(p)
                              and d.get('requirement')!='Check failed'}
                self.detail_revision+=1
                self.prep.failed={t for t in self.prep.failed if t in new and new[t]==session.catalog.get(t)}
                self.prep.keys,self.prep.ready = keys,ready
                self.records = records
                session.catalog = new
                self.version = secrets.token_hex(8)
                self.info.update(last=now(),added=len(self.added),removed=len(removed),running=False,error=None)
                session.monitor.event(f'Catalogue · {len(new)} titles, {len(self.added)} added, {len(removed)} removed')
        except Exception as exc:
            with session.lock:
                self.info.update(running=False,error='Scan failed or folder empty. Check the media mount. Previous catalogue retained.')
                session.monitor.event('Catalogue scan failed · '+type(exc).__name__)

EP = re.compile(r'(?i)(?<![a-z0-9])(?:s(\d{1,2})[ ._-]*e|(\d{1,2})x)(\d{1,3})(?:[ ._-]*(?:e|\d{1,2}x)(\d{1,3}))?(?!\d)')
SEASON = re.compile(r'(?i)^(?:season[ ._-]*|s)(\d{1,2})\b')


def classify(path, root, tv, grouped):
    relative = path.relative_to(root)
    folders = relative.parts[:-1]
    name = label(path)
    match = EP.search(name)
    year = re.search(r'\b(?:19|20)\d{2}\b',name)
    season = next((int(m[1]) for f in folders if (m:=SEASON.match(f))),None)
    if tv or match or season is not None:
        show = folders[0] if folders and not SEASON.match(folders[0]) else name[:match.start()] if match else 'Other shows'
        show = normalize(show, series=True, filename=True) or 'Other shows'
        episode = end = None
        if match:
            season,episode = int(match[1] or match[2]),int(match[3])
            end = int(match[4]) if match[4] else None
            name = name[match.end():].strip(' -') or 'Episode '+str(episode)
        elif season is not None:
            number = re.search(r'(?i)^(?:episode[ ._-]*|e)?(\d{1,3})\b', name)
            if number:
                episode = int(number[1])
        return dict(kind='show',group=show,season=season,episode=episode,end=end,name=name)
    group = ''
    if folders and folders[0] in grouped:
        group = normalize(folders[0], filename=True)
        if group.lower().startswith('james bond film pack'):
            group = 'James Bond'
    if re.match(r'(?i)^(star wars|the empire strikes back|return of the jedi)\b',name):
        group = 'Star Wars'
    return dict(kind='movie',group=group,year=int(year[0]) if year else None,name=name)


def index_files(roots, configured):
    mapping = {}
    metadata = []
    for root,tv in roots:
        files = discover(root,{} if tv else configured)
        counts = {}
        for p in files.values():
            parts = p.relative_to(root).parts
            if len(parts)>1:
                counts[parts[0]] = counts.get(parts[0],0)+1
        grouped = {k for k,v in counts.items() if v>1}
        for title,p in files.items():
            info = classify(p,root,tv,grouped)
            if info['kind']=='show' and info['episode'] is not None and p not in configured.values():
                title = f"{info['group']} S{info['season']:02}E{info['episode']:02}"
                if info['end'] is not None:
                    title += f"-E{info['end']:02}"
                title += ' · '+info['name']
            if title in mapping:
                title += ' ['+hashlib.sha256(os.fsencode(p)).hexdigest()[:8]+']'
            while title in mapping:
                title += '+'
            mapping[title] = p
            metadata.append(dict(info,title=title,file=str(p.relative_to(root)),format=p.suffix[1:].upper()))
    # Match across shares only after all collection folders have been indexed.
    groups = {r['group'].casefold():r['group'] for r in metadata
              if r['kind']=='movie' and r['group'] and r['group'].casefold()!='public'}
    for row in metadata:
        if row['kind']=='movie' and row['group'].casefold() in ('','public'):
            base = re.sub(r'\s+\((?:19|20)\d{2}\)$','',row['name'])
            row['group'] = groups.get(base.casefold(),'')
    return mapping,metadata
