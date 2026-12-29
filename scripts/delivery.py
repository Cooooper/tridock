"""Independent artifact delivery. Credentials and destinations are operator inputs."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

if __package__:
    from .products import digest, require
else:
    from products import digest, require


def fields(data, required, optional=()):
    require(isinstance(data,dict) and set(required) <= data.keys() <= set(required)|set(optional),
            'Missing or unknown configuration keys, expected '+', '.join(required))


def unique(pairs):
    result = {}
    for key, val in pairs:
        require(key not in result,'Duplicate JSON key')
        result[key] = val
    return result


def read(path):
    return json.loads(Path(path).read_text(),object_pairs_hook=unique)


def snapshot(src, dst, sha):
    require(re.fullmatch('[0-9a-f]{64}',sha), 'Expected a SHA-256 digest')
    require(src.is_file() and not src.is_symlink(), 'Expected a regular input')
    with src.open('rb') as inp, dst.open('xb') as out:
        shutil.copyfileobj(inp,out,1024*1024)
    require(digest(dst)==sha, 'Artifact digest mismatch')


def checked_url(url):
    require(isinstance(url,str) and url.isascii() and url.isprintable() and '?' not in url and '#' not in url,
            'Expected a clean HTTPS URL')
    parts = urlsplit(url)
    require(parts.scheme=='https' and parts.hostname and not parts.username and not parts.password
            and '@' not in parts.netloc and not parts.fragment and not parts.query
            and not any(c.isspace() or c=='\\' for c in url), 'Expected a clean HTTPS URL')
    return parts


def request(url, token_env, file=None, *, expected=None):
    parsed = checked_url(url)
    headers = {'Accept-Encoding':'identity'}
    if token_env:
        require(re.fullmatch('[A-Z_][A-Z0-9_]*',token_env), 'Invalid credential reference')
        token = os.getenv(token_env)
        require(token and not any(c.isspace() for c in token), 'Missing or invalid delivery credential')
        headers['Authorization'] = 'Bearer '+token
    con = http.client.HTTPSConnection(parsed.hostname,parsed.port,timeout=120)
    try:
        if file:
            headers.update({'Content-Length':str(file.stat().st_size),'If-None-Match':'*',
                            'Content-Type':'application/octet-stream'})
            with file.open('rb') as payload:
                con.request('PUT',parsed.path,body=payload,headers=headers)
        else:
            con.request('GET',parsed.path,headers=headers)
        response = con.getresponse()
        require(response.status in ((200,201,204) if file else (200,)),
                f'Delivery HTTP {response.status}; redirects are disabled')
        if not file:
            verify_stream(response,expected)
    finally:
        con.close()


def verify_stream(response, expected, sink=None):
    sha, size = hashlib.sha256(), 0
    while True:
        chunk = response.read(1024*1024)
        if not chunk:
            break
        size += len(chunk)
        require(size <= expected['bytes'], 'Unexpected remote length')
        sha.update(chunk)
        if sink is not None:
            sink.write(chunk)
    require(size==expected['bytes'] and sha.hexdigest()==expected['sha256'],
            'Remote artifact readback failed')


def put_local(file, root, key, expected):
    dest = root/key
    require(dest.parent.resolve().is_relative_to(root.resolve()),'Unsafe destination')
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        staged = Path(temp)/file.name
        snapshot(file,staged,expected['sha256'])
        try:
            os.link(staged,dest)
        except FileExistsError:
            pass
    require(not dest.is_symlink() and dest.is_file() and digest(dest)==expected['sha256'],
            'Refused to overwrite a different object')
    return str(dest)


def deliver(src, expected, cfg):
    """Copy once to private staging, then publish and independently re-read that object."""
    schemas = {
        'directory': (('type','root'), ()),
        'https-put': (('type','baseUrl'), ('tokenEnv',)),
        'adapter': (('type','executable','readHost'), ('passEnv','readTokenEnv')),
    }
    require(isinstance(cfg,dict) and isinstance(cfg.get('type'),str) and cfg['type'] in schemas,
            'Expected a directory, https-put or adapter destination')
    kind = cfg['type']
    fields(cfg,*schemas[kind])
    require(all(isinstance(v,str) and v.strip() for k,v in cfg.items() if k!='passEnv'),
            'Expected nonempty destination settings')
    names = cfg.get('passEnv',[])
    require(isinstance(names,list) and all(isinstance(v,str) for v in names),'Expected a passEnv array')
    if kind=='https-put':
        checked_url(cfg['baseUrl'])
    if kind=='adapter':
        require(checked_url('https://'+cfg['readHost']).netloc==cfg['readHost'],'Invalid readHost')
    for field in ('readTokenEnv','tokenEnv'):
        if field in cfg:
            require(re.fullmatch('[A-Z_][A-Z0-9_]*',cfg[field]) and os.getenv(cfg[field]),
                    'Missing or invalid credential reference')
    key = '/'.join((expected['profile'],expected['sha256'],expected['file']))
    require(all(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*',s)
                for s in (expected['profile'], expected['file'])), 'Invalid object name')
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp)/expected['file']
        snapshot(src,file,expected['sha256'])
        require(file.stat().st_size==expected['bytes'], 'Wrong receipt size')
        if kind=='directory':
            location = put_local(file,Path(cfg['root']).expanduser().resolve(),key,expected)
        elif kind=='https-put':
            location = cfg['baseUrl'].rstrip('/')+'/'+key
            request(location,cfg.get('tokenEnv'),file)
            request(location,cfg.get('tokenEnv'),expected=expected)
        else:
            exe = Path(cfg['executable'])
            require(exe.is_absolute() and exe.is_file() and os.access(exe,os.X_OK),'Expected absolute adapter executable')
            env = {'PATH':os.defpath,'HOME':tmp}
            for name in cfg.get('passEnv',[]):
                require(re.fullmatch('[A-Z_][A-Z0-9_]*',name) and name not in ('PATH','HOME'),
                        'Invalid adapter environment')
                env[name] = os.environ[name]
            message = json.dumps(dict(protocol=1,source=str(file),key=key,artifact=expected)).encode()
            proc = subprocess.run([str(exe)],input=message,capture_output=True,env=env,cwd=tmp,timeout=600)
            require(proc.returncode==0,'Delivery adapter failed')
            result = json.loads(proc.stdout,object_pairs_hook=unique)
            fields(result,('url',))
            location = result['url']
            url = checked_url(location)
            require(url.netloc==cfg.get('readHost'), 'Unapproved adapter readback host')
            request(location,cfg.get('readTokenEnv'),expected=expected)
    return dict(type=kind,location=location,sha256=expected['sha256'],verified=True)
