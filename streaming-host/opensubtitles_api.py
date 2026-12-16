"""OpenSubtitles REST adapter. Never forward API credentials to file links."""
import json
import os
import re
import struct
import sys
from urllib.error import HTTPError
import subprocess
import time
from urllib.parse import urlencode, urlsplit, urljoin
from urllib.request import Request, build_opener

from subtitles import LIMIT, NoRedirect, validate

AGENT='GeekyJimmysScreeningRoom v1.0'
BASE='https://api.opensubtitles.com/api/v1'


def movie_hash(path):
    with path.open('rb') as f:
        size=os.fstat(f.fileno()).st_size
        if size<131072:
            return None
        total=size
        for offset in (0,size-65536):
            f.seek(offset)
            total+=sum(struct.unpack('<8192Q',f.read(65536)))
        return f'{total & 0xffffffffffffffff:016x}'


def trusted_file(url):
    target=urlsplit(url)
    host=target.hostname or ''
    return (target.scheme=='https' and target.username is None and target.port in (None,443)
            and (host in ('opensubtitles.com','opensubtitles.org')
                 or host.endswith(('.opensubtitles.com','.opensubtitles.org'))))


def read(request):
    opener=build_opener(NoRedirect)
    api_call=request.has_header('Api-key')
    route=urlsplit(request.full_url).path.rstrip('/') if api_call else 'file'
    seen=set()
    for hop in range(4):
        seen.add(request.full_url)
        try:
            with opener.open(request,timeout=12) as response:
                raw=response.read(LIMIT+1)
            if len(raw)>LIMIT:
                raise ValueError('Oversize response')
            return raw
        except HTTPError as exc:
            with exc:
                if exc.code not in (301,302,303,307,308):
                    print('Subtitle provider',route,'HTTP',exc.code,file=sys.stderr)
                    raise
                url=urljoin(request.full_url,exc.headers.get('Location',''))
                target=urlsplit(url)
                allowed=trusted_file(url) and url not in seen and hop<3
                if api_call:
                    # Never replay credentials to a file server or another API operation.
                    allowed=allowed and target.hostname in ('api.opensubtitles.com','vip-api.opensubtitles.com') and target.path.rstrip('/')==route and exc.code!=303
                print('Subtitle provider',route,exc.code,'follow' if allowed else 'blocked',
                      ascii(target.hostname or '')[:100],file=sys.stderr)
                if not allowed:
                    raise
                if api_call:
                    request=Request(url,data=request.data,headers=dict(request.header_items()),
                                    method=request.get_method())
                else:
                    request=Request(url,headers={'User-Agent':AGENT})


def api(route,body=None,token=None):
    headers={'Api-Key':os.environ['OPENSUBTITLES_API_KEY'],'User-Agent':AGENT,
             'Accept':'application/json','Content-Type':'application/json'}
    if token:
        headers['Authorization']='Bearer '+token
    return json.loads(read(Request(BASE+route,headers=headers,
                                   data=json.dumps(body).encode() if body else None)))


def normalized(text):
    return ''.join(c for c in text.casefold() if c.isalnum())


def imdb_number(value):
    match=re.fullmatch(r'(?:tt)?([0-9]{1,10})',str(value).strip())
    return int(match[1]) or None if match else None


def movie_id(path,year):
    from media_info import read as read_nfo
    from workers import FORMATS
    doc=read_nfo(path.with_suffix('.nfo'))
    if doc is None:
        side=path.parent/'movie.nfo'
        try:
            if not side.is_file() or sum(p.suffix.lower() in FORMATS for p in path.parent.iterdir())!=1:
                return None
        except OSError:
            return None
        doc=read_nfo(side)
    if doc is None or doc.tag!='movie' or (year and doc.findtext('year') not in (None,'',year[1])):
        return None
    return imdb_number(doc.findtext('imdbid') or doc.findtext("uniqueid[@type='imdb']") or doc.findtext('id'))


def find(path,code):
    from catalogue import label
    name=label(path)
    episode=re.search(r'(?i)\bS(\d+)E(\d+)\b',name)
    year=re.search(r'\(((?:19|20)\d{2})\)$',name)
    title=name[:episode.start() if episode else year.start() if year else None].strip(' -')
    params=dict(query=title,languages=code)
    if episode:
        params.update(season_number=int(episode[1]),episode_number=int(episode[2]))
    elif year:
        params['year']=year[1]
    digest=movie_hash(path)
    if digest:
        params['moviehash']=digest
    ident=None if episode else movie_id(path,year)
    searches=[('title/hash',params)]
    if ident:
        searches.append(('IMDb',dict(imdb_id=ident,languages=code)))
    matches=[]
    for method,query in searches:
        rows=api('/subtitles?'+urlencode(query))['data']
        for row in rows:
            a=row['attributes']
            if a.get('language')!=code or len(a.get('files',[]))!=1:
                continue
            feature=a.get('feature_details') or {}
            returned=imdb_number(feature.get('imdb_id'))
            if ident and returned and returned!=ident:
                continue
            exact=bool(query.get('moviehash') and a.get('moviehash_match') is True)
            same_movie=bool(ident and returned==ident and str(feature.get('feature_type')).lower()=='movie')
            if not exact and not same_movie:
                if method=='IMDb' or not title or normalized(title)!=normalized(feature.get('parent_title' if episode else 'title') or ''):
                    continue
                if episode and any(str(feature.get(k))!=str(params[k]) for k in ('season_number','episode_number')):
                    continue
                if not episode and (str(feature.get('feature_type')).lower()!='movie' or (year and str(feature.get('year'))!=year[1])):
                    continue
            matches.append(((exact,same_movie),a['files'][0]['file_id']))
        print('Subtitle provider',code,method,'returned',len(rows),'accepted',len(matches),file=sys.stderr)
        if matches:
            break
    if not matches:
        raise LookupError('No matching track')
    return max(matches,key=lambda m:m[0])[1]


class Provider:
    def __init__(self):
        self.token=None
        self.expires=0
        self.next_request=0

    def fetch(self,path,code,duration):
        if time.monotonic()<self.next_request:
            raise RuntimeError('Provider cooldown')
        try:
            file_id=find(path,code)
            user=os.getenv('OPENSUBTITLES_USERNAME')
            password=os.getenv('OPENSUBTITLES_PASSWORD')
            if user and password and time.monotonic()>=self.expires:
                self.token=api('/login',dict(username=user,password=password))['token']
                self.expires=time.monotonic()+3600
            result=api('/download',dict(file_id=file_id,sub_format='srt'),self.token)
            url=result['link']
            if not trusted_file(url):
                raise ValueError('Invalid download host')
            raw=read(Request(url,headers={'User-Agent':AGENT}))
            converted=subprocess.run(['ffmpeg','-nostdin','-v','error','-protocol_whitelist','pipe',
                '-f','srt','-i','pipe:0','-f','webvtt','pipe:1'],input=raw,stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,check=True,timeout=15).stdout
            return validate(converted,duration)
        except Exception as exc:
            if getattr(exc,'code',None)==401:
                self.expires=0
            if getattr(exc,'code',None) in (406,429):
                self.next_request=time.monotonic()+900
            raise
        finally:
            time.sleep(.8)
