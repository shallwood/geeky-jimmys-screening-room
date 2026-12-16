"""Metadata for prepared titles only. Never follow URLs in sidecars."""
import hashlib
from clean_titles import normalize
from pathlib import Path
import re
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET

from workers import MEDIA_ROOTS, FORMATS

MAX_XML=1024*1024


def parse(raw):
    if len(raw)>MAX_XML or b'<!DOCTYPE' in raw.upper() or b'\0' in raw:
        raise ValueError('Invalid NFO')
    root=ET.fromstring(raw.decode('utf-8-sig'))
    if root.tag not in ('movie','episodedetails','tvshow'):
        raise ValueError('Unknown NFO')
    return root


def read(path):
    if path.is_symlink() or not path.is_file():
        return None
    try:
        with path.open('rb') as f:
            return parse(f.read(MAX_XML+1))
    except (OSError,ValueError,ET.ParseError):
        return None


def clean(text):
    return ' '.join((text or '').split())[:240]


def display(fields):
    title=fields['title']
    if fields.get('showtitle') or fields.get('episode'):
        numbers=''
        if fields.get('season','').isdigit() and fields.get('episode','').isdigit():
            numbers=f"S{int(fields['season']):02}E{int(fields['episode']):02}"
        return ' · '.join(filter(None,[fields.get('showtitle'),numbers,title]))
    year=fields.get('year','')
    if re.fullmatch(r'\d{4}',year) and title.endswith(' '+year):
        title=title[:-len(year)-1]
    return title+' ('+year+')' if re.fullmatch(r'\d{4}',year) and not title.endswith('('+year+')') else title


def artwork(folder,stems):
    for stem in stems:
        for ext in ('.jpg','.png','.jpeg','.webp'):
            p=folder/(stem+ext)
            if p.is_symlink() or not p.is_file():
                continue
            try:
                with p.open('rb') as f:
                    raw=f.read(12*1024*1024+1)
                if len(raw)>12*1024*1024:
                    continue
                data=subprocess.run(['ffmpeg','-nostdin','-v','error','-protocol_whitelist','pipe',
                    '-f','image2pipe','-i','pipe:0','-frames:v','1','-vf','scale=360:540:force_original_aspect_ratio=decrease',
                    '-map_metadata','-1','-f','mjpeg','pipe:1'],input=raw,stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,check=True,timeout=8).stdout
                if data.startswith(b'\xff\xd8') and len(data)<524288:
                    return data
            except (OSError,subprocess.SubprocessError):
                continue
    return None


def resolve(path):
    import catalogue
    from caption_writer import send
    kind,root=next(((k,r) for k,r in MEDIA_ROOTS.items() if path.is_relative_to(r)),('',path.parent))
    info=catalogue.classify(path,root,kind in ('tv','smb-tv'),set())
    folder=path.parent
    side=path.with_suffix('.nfo')
    doc=read(side)
    # Some imports put the release year in the episode field of a movie.
    year_as_episode = (info['kind']=='movie' and doc is not None and doc.tag=='episodedetails'
                       and info.get('year') and not clean(doc.findtext('season'))
                       and str(info['year'])==clean(doc.findtext('year'))==clean(doc.findtext('episode')))
    episode=info['kind']=='show' or (doc is not None and doc.tag=='episodedetails' and not year_as_episode)
    parent=folder.parent if catalogue.SEASON.match(folder.name) and folder!=root else folder
    if parent!=root and parent.is_symlink():
        parent=folder
    fields={}
    if episode:
        series=read(parent/'tvshow.nfo') if parent!=root else None
        fields['showtitle']=(clean(series.findtext('title')) if series is not None else '') or info.get('group','')
        for key in ('season','episode'):
            if info.get(key) is not None:
                fields[key]=str(info[key])
    elif doc is None and folder!=root:
        # A folder-level movie NFO is ambiguous in collections.
        if (folder/'movie.nfo').is_file() and sum(p.suffix.lower() in FORMATS for p in folder.iterdir())==1:
            doc=read(folder/'movie.nfo')
    title=info['name']
    year=re.search(r'\s+\(?((?:19|20)\d{2})\)?$',title)
    if year and not episode:
        fields['year']=year[1]
        title=title[:year.start()]
    fields['title']=clean(title) or 'Untitled'
    if doc is not None:
        for key in ('title','year','season','episode','showtitle'):
            if year_as_episode and key not in ('title','year'):
                continue
            value=clean(doc.findtext(key))
            if value:
                fields[key]=value
        if not fields.get('year'):
            fields['year']=clean(doc.findtext('premiered'))[:4]
    fields['title']=normalize(fields['title'])
    if fields.get('showtitle'):
        fields['showtitle']=normalize(fields['showtitle'], series=True)
    stems=[path.stem+'-thumb',path.stem+'-poster',path.stem]
    if doc is not None:
        # Only plain local image names are eligible.
        for tag in doc.findall('thumb'):
            name=clean(tag.text)
            if re.fullmatch(r'[^/\\:]+\.(jpg|jpeg|png|webp)',name):
                stems.append(Path(name).stem)
    if folder!=root:
        stems.extend(['poster','folder','cover','fanart'])
    art=artwork(folder,stems)
    if not art and episode and parent not in (root,folder):
        art=artwork(parent,['poster','folder','fanart'])
    if doc is None and not side.exists() and not side.is_symlink():
        xml=ET.Element('episodedetails' if episode else 'movie')
        for key,value in fields.items():
            ET.SubElement(xml,key).text=clean(value)
        try:
            send(path,'nfo',ET.tostring(xml,encoding='utf-8',xml_declaration=True))
        except OSError as exc:
            print('NFO unavailable for persistence',type(exc).__name__,file=sys.stderr)
    return display(fields),art


class Metadata:
    def __init__(self):
        self.lock=threading.Lock()
        self.cache={}
        self.pending=[]
        self.running=False

    def prepare(self,path,refresh=False):
        with self.lock:
            if path in self.pending or (not refresh and path in self.cache):
                return
            self.pending.append(path)
            if not self.running:
                self.running=True
                threading.Thread(target=self.worker,daemon=True).start()

    def worker(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.running=False
                    return
                path=self.pending[0]
            try:
                title,art=resolve(path)
                key=hashlib.sha256(art).hexdigest()[:24] if art else ''
                with self.lock:
                    self.cache[path]=(title,key,art)
                    if len(self.cache)>64:
                        self.cache.pop(next(iter(self.cache)))
            except Exception as exc:
                print('Metadata unavailable',type(exc).__name__,file=sys.stderr)
            finally:
                with self.lock:
                    self.pending.pop(0)

    def get(self,path):
        with self.lock:
            return self.cache.get(path,('','',None))
