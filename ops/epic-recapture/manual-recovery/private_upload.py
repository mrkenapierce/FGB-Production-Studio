"""One-time PRIVATE EPIC recovery uploads from verified media, never a failed-job retry."""
import fcntl, hashlib, json, os, re, stat, time, uuid
from pathlib import Path
import hmac
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler

TARGET='UCxtESG21aQASGiuQQzd87UA'
SERVICE='https://epiccontentcreatorgrants.org/api/public/channels/cruisenewstrivia/archive'
YT='https://www.googleapis.com/youtube/v3/'
ROOT=Path('/srv/cnt-archive/state/epic-episodes')
READY=Path('/srv/cnt-archive/state/epic-recovery-ready/20261207-replay')
LABELS={
'A':('14cec86250290553340ef027cf6d199134eff227e2c5e390df2c53ada08f1283','7a2bcacf4ce3001e2e89d545508baf135d638c2b786d54d872de936bbec9c3f6','494f96f35e72f1b89800dd14db3bdf9abf98cd93a5891b232ce2078299f47050',1230.636003),
'B':('4f250a74077cc0c52cc84072631a0435df58b0d111c23a5a74b6193e162c7fa0','f63943c46b708dd21aa92aa938cfbf94120cdd4ac1a3770401374fbaa66a11a6','fc62fdac25d34a558633601cd056f843ba922227b7ddbd3e9b72b49bca2c1959',967.363997),
}
ID=re.compile(r'[A-Za-z0-9_-]{11}')
CHUNK=8*1024*1024
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None
OPENER=build_opener(NoRedirect())

def request(url, method='GET', headers=None, data=None, timeout=45):
    r=Request(url,method=method,headers=headers or {},data=data)
    try:
        with OPENER.open(r,timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read(1024*1024)
    except HTTPError as e:
        with e:
            return e.code, e.headers, e.read(128*1024)

def encode(x):
    return json.dumps(x,separators=(',',':')).encode()
def digest(x):
    return hashlib.sha256(x.encode()).hexdigest()
def parse(raw):
    try:
        x=json.loads(raw)
        return x if isinstance(x,dict) else {}
    except (UnicodeError,ValueError):
        return {}
def authorize(x,secret):
    job,owner=x
    if not job or not owner or str(uuid.UUID(owner))!=owner:
        raise RuntimeError('original authorization provenance is missing')
    payload=encode({'action':'epic_episode_token','episodeId':job,'owner':owner})
    ts=str(int(time.time()))
    sig=hmac.new(secret,ts.encode()+b'.'+payload,hashlib.sha256).hexdigest()
    code,_,body=request(SERVICE,'POST',{'content-type':'application/json','x-cnt-timestamp':ts,'x-cnt-signature':sig},payload)
    auth=parse(body)
    if code!=200 or auth.get('ok') is not True or auth.get('targetChannelId')!=TARGET or not isinstance(auth.get('accessToken'),str) or not auth['accessToken']:
        raise RuntimeError('existing EPIC connection did not grant this exact operation')
    return {'Authorization':'Bearer '+auth['accessToken']}
def youtube(auth,resource,**args):
    code,_,body=request(YT+resource+'?'+urlencode(args),headers=auth)
    payload=parse(body)
    if code!=200 or not isinstance(payload.get('items'),list):
        raise RuntimeError('YouTube verification was not available')
    return payload
def identity(auth):
    v=youtube(auth,'channels',part='id,contentDetails',mine='true')['items']
    if len(v)!=1 or v[0].get('id')!=TARGET:
        raise RuntimeError('channel does not match EPIC')
    return v[0].get('contentDetails',{}).get('relatedPlaylists',{}).get('uploads')
def scan(auth, up, title):
    if not up: raise RuntimeError('uploads playlist is unavailable')
    token=None
    for _ in range(12):
        args={'part':'snippet','playlistId':up,'maxResults':50,'fields':'nextPageToken,items(snippet(title,resourceId(videoId)))'}
        if token: args['pageToken']=token
        result=youtube(auth,'playlistItems',**args)
        ids=[x.get('snippet',{}).get('resourceId',{}).get('videoId') for x in result['items'] if x.get('snippet',{}).get('title','').casefold()==title.casefold()]
        if ids: raise RuntimeError('title already present; reconcile before initiating')
        token=result.get('nextPageToken')
        if not token: return
    raise RuntimeError('could not scan all channel uploads')

def session_url(url):
    p=urlsplit(url)
    return p.scheme=='https' and p.hostname in ('www.googleapis.com','youtube.googleapis.com','upload.youtube.com') and p.username is None and p.password is None and p.port in (None,443) and p.path=='/upload/youtube/v3/videos' and bool(parse_qs(p.query).get('upload_id')) and not p.fragment
def jsonwrite(path,x):
    temp=path.with_suffix('.new')
    with temp.open('x') as f:
        f.write(json.dumps(x))
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp,path)
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)

def check_source(label):
    p=READY/(label+'.mp4')
    j=READY/(label+'.json')
    for f in (p,j):
        if not stat.S_ISREG(f.lstat().st_mode) or f.stat().st_uid!=0 or f.stat().st_mode&0o077:
            raise RuntimeError('unsupported staged media permissions')
    meta=json.loads(j.read_text())
    if p.stat().st_size!=meta.get('bytes') or not 10_000_000 <= meta['bytes'] <= 750_000_000 or abs(meta.get('seconds',0)-LABELS[label][3])>0.01:
        raise RuntimeError('staged media metadata mismatch')
    if len(meta.get('fingerprints',[]))!=3 or min(meta['fingerprints'])<167:
        raise RuntimeError('missing audio identity receipt')
    with p.open('rb') as f: actual=hashlib.file_digest(f,'sha256').hexdigest()
    if meta['sha256']!=actual: raise RuntimeError('staged media integrity mismatch')
    return p,meta
def local_run(label):
    key,title_sha,description_sha,_=LABELS[label]
    found=[p for p in ROOT.glob('*.json') if digest(p.stem)==key and p.is_file() and not p.is_symlink()]
    if len(found)!=1: raise RuntimeError('exact original publisher state not found')
    old=json.loads(found[0].read_text())
    if any(old.get(k) for k in ('videoId','sessionUrl','initiating','confirmed','uploadInitiated')):
        raise RuntimeError('original publisher state already has an upload receipt')
    if digest(old.get('title',''))!=title_sha or digest(old.get('description',''))!=description_sha:
        raise RuntimeError('original approved metadata changed')
    return (found[0].stem,old.get('owner')),old['title'],old['description']

def received(auth, url, size, offset):
    return request(url,'PUT',{**auth,'Content-Range':f'bytes */{size}','Content-Length':'0'},b'',60)
def done(code,body):
    if code in (200,201):
        v=parse(body).get('id')
        if isinstance(v,str) and ID.fullmatch(v): return v
        raise RuntimeError('YouTube sent an ambiguous completion receipt')
    return None
def offset_of(headers,total,last):
    m=re.fullmatch(r'bytes=0-(\d+)',headers.get('Range',''))
    offset=int(m.group(1))+1 if m else 0
    if not last<=offset<=total: raise RuntimeError('YouTube returned an invalid upload offset')
    return offset
def verify(auth,vid):
    result=youtube(auth,'videos',part='snippet,status,processingDetails,contentDetails',id=vid)['items']
    if len(result)!=1 or result[0].get('id')!=vid or result[0].get('snippet',{}).get('channelId')!=TARGET or result[0].get('status',{}).get('privacyStatus')!='private':
        raise RuntimeError('video ownership or private visibility is not verified')
    v=result[0]
    return v.get('contentDetails',{}).get('duration'),v.get('processingDetails',{}).get('processingStatus'),v.get('status',{}).get('uploadStatus')

def paced(block, limit=750_000):
    # Limit actual socket feed (~6 Mb/s), not merely the gap between PUTs.
    started=time.monotonic()
    view=memoryview(block)
    for begin in range(0,len(block),65536):
        wait=begin/limit-(time.monotonic()-started)
        if wait>0:
            time.sleep(wait)
        yield view[begin:begin+65536]
    
def upload(label,secret):
    p,m=check_source(label)
    owner,title,desc=local_run(label)
    auth=authorize(owner,secret)
    up=identity(auth)
    receipt=READY/(label+'.private-receipt.json')
    st=json.loads(receipt.read_text()) if receipt.exists() else {}
    total=m['bytes']
    if st and st.get('sha256')!=m['sha256']: raise RuntimeError('private upload receipt references different media')
    if st.get('videoId'):
        d,processing,upload=verify(auth,st['videoId'])
        print(f'{label}: private on EPIC; duration={d}; processing={processing}; upload={upload}',flush=True)
        return
    if st.get('initiating') and not st.get('url'):
        raise RuntimeError('previous initiation ambiguous; never create a duplicate')
    if not st.get('url'):
        scan(auth,up,title)
        st={'sha256':m['sha256'],'initiating':True}
        jsonwrite(receipt,st)
        meta={'snippet':{'title':title,'description':desc,'categoryId':'22'},'status':{'privacyStatus':'private','selfDeclaredMadeForKids':False}}
        code,headers,body=request('https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status&notifySubscribers=false','POST',{**auth,'Content-Type':'application/json','X-Upload-Content-Type':'video/mp4','X-Upload-Content-Length':str(total)},encode(meta))
        url=headers.get('Location','')
        if code not in (200,201) or not session_url(url):
            raise RuntimeError(f'private upload initiation did not return a verified session (HTTP {code})')
        st={'sha256':m['sha256'],'url':url}
        jsonwrite(receipt,st)
    url=st['url']
    if not session_url(url):
        raise RuntimeError('recorded resumable session endpoint is not YouTube')
    code,headers,body=received(auth,url,total,0)
    vid=done(code,body)
    if not vid and code!=308: raise RuntimeError(f'could not reconcile existing resumable upload (HTTP {code})')
    offset=offset_of(headers,total,0) if not vid else total
    failed=0
    with p.open('rb') as f:
        while not vid and offset<total:
            f.seek(offset)
            block=f.read(min(CHUNK,total-offset))
            try:
                c,h,b=request(url,'PUT',{**auth,'Content-Length':str(len(block)),'Content-Type':'video/mp4','Content-Range':f'bytes {offset}-{offset+len(block)-1}/{total}'},paced(block),120)
            except (OSError,TimeoutError):
                c,h,b=received(auth,url,total,offset)
            vid=done(c,b)
            if vid: break
            if c!=308: raise RuntimeError(f'YouTube private upload did not advance (HTTP {c})')
            nxt=offset_of(h,total,offset)
            failed=0 if nxt>offset else failed+1
            if failed>=3: raise RuntimeError('private upload retained resumable receipt but stopped advancing')
            offset=nxt
    if not vid: raise RuntimeError('private upload completion needs reconciliation')
    jsonwrite(receipt,{'sha256':m['sha256'],'videoId':vid})
    d,processing,upload=verify(auth,vid)
    print(f'{label}: private on EPIC; duration={d}; processing={processing}; upload={upload}',flush=True)

def main():
    os.umask(0o077)
    if READY.is_symlink() or not READY.is_dir() or READY.stat().st_uid!=0:
        raise RuntimeError('verified preparation directory not present')
    with (READY/'.manual-publish.lock').open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        secret=Path('/etc/epic-cnt/archive-hmac').read_bytes().strip()
        if not secret: raise RuntimeError('existing authorized EPIC signer unavailable')
        # Check both batches locally before initiating either video.
        for label in LABELS:
            check_source(label)
            local_run(label)
        for label in ('B','A'):
            try:
                upload(label,secret)
            except Exception as e:
                if isinstance(e,RuntimeError):
                    print(f'{label}: {e}',flush=True)
                else:
                    print(f'{label}: stopped safely; category={type(e).__name__}',flush=True)
                raise SystemExit(1)
    print('private_only_no_publication',flush=True)
if __name__=='__main__':
    main()
