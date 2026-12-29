"""Explicit signed app distribution. Use a TLS reverse proxy in front of the private loopback listener."""
import argparse
import base64
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import plistlib
import shutil
import sys
from socketserver import ThreadingMixIn
from zipfile import ZipFile
import subprocess
import tempfile
from urllib.parse import urlsplit
from wsgiref.simple_server import make_server, WSGIRequestHandler, WSGIServer
from wsgiref.util import FileWrapper
from zipfile import BadZipFile

if __package__:
    from . import delivery, distribution as dist, products
else:
    import delivery, distribution as dist, products

require = products.require
ERRORS = (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, BadZipFile, sqlite3.Error, struct.error, plistlib.InvalidFileException, IndexError)


def credential(name):
    require(dist.matches(r'[A-Z_][A-Z0-9_]*',name),'Expected environment variable name')
    value = os.getenv(name,'')
    require(dist.matches(r'[!-~]{16,256}',value),'Missing or invalid distribution credential')
    return value


def download_link(page,kind):
    link = re.search(rb'href="(/download/[a-f0-9]{64}/app\.'+kind.encode()+rb')"',page)
    require(link,'Missing download ticket')
    return link[1]


def application(root, write, read):
    require(write != read, 'Use separate upload and download credentials')
    store = dist.Store(root)
    basic = 'Basic '+base64.b64encode(('tridock:'+read).encode()).decode()

    def handle(env, start):
        def respond(status, obj, extra=()):
            data = json.dumps(obj).encode()
            start(status, [('Content-Type','application/json'),('Cache-Control','no-store'),
                           ('Content-Length',str(len(data))), *extra])
            return [data]
        method, path = env['REQUEST_METHOD'], env['PATH_INFO']
        reading = method in ('HEAD','GET')
        auth = env.get('HTTP_AUTHORIZATION','').encode()
        ticket = re.fullmatch(r'/download/([a-f0-9]{64})/app\.(apk|ipa|hap)',path) if reading else None
        if ticket:
            path = store.resolve_ticket(ticket[1],ticket[2])
            if not path:
                return respond('410 Gone',{})
        elif not hmac.compare_digest(auth,(basic if reading else 'Bearer '+write).encode()):
            challenge = [('WWW-Authenticate','Basic realm="TriDock"')] if reading else []
            return respond('401 Unauthorized',{},challenge)
        try:
            if method=='PUT' and path in ('/apk','/ipa','/hap'):
                spec = json.loads(base64.b64decode(env['HTTP_X_TRIDOCK'],validate=True),
                                  object_pairs_hook=delivery.unique)
                require(path=='/'+spec.get('kind','apk'),'Wrong release kind')
                return respond('200 OK',store.publish(spec,env['wsgi.input'],int(env['CONTENT_LENGTH'])))
            if method=='DELETE' and re.fullmatch(r'/(?:apk|releases)/[a-f0-9]{48}',path):
                return respond('200 OK',store.revoke(path.split('/')[-1]))
            if reading:
                status, file = store.lookup(path)
                if status==410:
                    return respond('410 Gone',{})
                if file:
                    page = path.endswith('.html')
                    mime = 'application/vnd.android.package-archive' if path.endswith('.apk') else 'application/octet-stream'
                    if page:
                        mime = 'text/html; charset=utf-8'
                        data = file.read_bytes()
                        matched = re.search(rb'href="(app\.(apk|ipa|hap))"',data)
                        require(matched,'Invalid stored page')
                        link = store.ticket(path.split('/')[2],matched[2].decode()).encode()
                        data = data.replace(b'href="'+matched[1]+b'"',b'href="'+link+b'"')
                    size = len(data) if page else file.stat().st_size
                    headers = [('Content-Type',mime), ('Content-Length',str(size)),
                               ('X-Content-Type-Options','nosniff'),('Referrer-Policy','no-referrer'),
                               ('Cache-Control','no-store'),('Content-Security-Policy',
                                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")]
                    if not page:
                        headers.append(('Content-Disposition','attachment; filename="'+Path(path).name+'"'))
                    start('200 OK',headers)
                    if method=='HEAD':
                        return []
                    return [data] if page else FileWrapper(file.open('rb'),1024*256)
            return respond('404 Not Found',{})
        except ERRORS as exc:
            reason = str(exc) if type(exc) is ValueError else type(exc).__name__
            return respond('400 Bad Request',{'error':reason})
    return handle


class QuietHandler(WSGIRequestHandler):
    def log_request(self, code='-', size='-'):
        self.log_message('%s %s %s', self.command, code, size)


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


def origin(url):
    parsed = urlsplit(url)
    if parsed.scheme=='http':
        require(re.fullmatch(r'http://127\.0\.0\.1:[0-9]{1,5}',url), 'HTTP only allowed on USB loopback')
    else:
        parsed = delivery.checked_url(url)
    require(url==parsed.scheme+'://'+parsed.netloc and parsed.port!=0,'Expected server origin without path')
    return parsed


def call(base, auth, method, path, spec=None, file=None, expected=None, sink=None):
    parsed = origin(base)
    transport = http.client.HTTPConnection if parsed.scheme=='http' else http.client.HTTPSConnection
    con = transport(parsed.hostname,parsed.port,timeout=300)
    headers = {'Authorization':auth} if auth else {}
    try:
        if file:
            headers['X-Tridock'] = base64.b64encode(json.dumps(spec).encode()).decode()
            headers['Content-Length'] = str(file.stat().st_size)
            with file.open('rb') as stream:
                con.request(method,path,body=stream,headers=headers)
        else:
            con.request(method,path,headers=headers)
        res = con.getresponse()
        require(res.status==200, f'Distribution {method} HTTP {res.status}')
        if path.endswith('/index.html'):
            return res.read(65536)
        if expected:
            delivery.verify_stream(res,expected,sink)
        else:
            return json.loads(res.read(16384),object_pairs_hook=delivery.unique)
    finally:
        con.close()


def qr(url, path):
    png = subprocess.check_output(['qrencode','-t','PNG','-s','8','-o','-',url],timeout=30)
    require(png.startswith(b'\x89PNG\r\n\x1a\n'),'QR generation failed')
    with path.open('xb') as fd:
        fd.write(png)


def install(file, device, rec, tmp):
    require(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9:._-]{0,127}',device),'Invalid device ID')
    def invoke(*cmd):
        result = subprocess.run(cmd,timeout=420,capture_output=True,text=True)
        require(result.returncode==0,Path(cmd[0]).name+' failed to install or query device')
        return result.stdout
    ident = rec['identity']
    if file.suffix=='.apk':
        require('Success' in invoke('adb','-s',device,'install','-r',file),'Android install failed')
        dump = invoke('adb','-s',device,'shell','dumpsys','package',ident)
        require(('versionName='+rec['versionName']) in dump.split() and
                ('versionCode='+rec['versionCode']) in dump.split(),'Android version mismatch')
    elif file.suffix=='.hap':
        require('successfully' in invoke('hdc','-t',device,'install','-r',file).lower(),
                'Harmony install failed')
        dump = invoke('hdc','-t',device,'shell','bm','dump','-n',ident)
        for field in ('versionCode','versionName'):
            require(re.search('"'+field+r'"\s*:\s*"?'+re.escape(rec[field])+r'"?\s*[,}]',dump),
                    'Harmony version mismatch')
    else:
        if sys.platform == 'darwin' and shutil.which('xcrun'):
            # inspect_ipa has rejected traversal, duplicate names and symlinks.
            with ZipFile(file) as z:
                for member in z.infolist():
                    if member.filename.startswith('Payload/'):
                        dest = Path(z.extract(member,tmp))
                        if member.external_attr >> 16 & 0o111 and dest.is_file():
                            dest.chmod(0o755)
            app, = (tmp/'Payload').glob('*.app')
            output = tmp/'apps.json'
            invoke('xcrun','devicectl','device','install','app','--device',device,app)
            invoke('xcrun','devicectl','device','info','apps','--device',device,
                   '--bundle-id',ident,'--json-output',output)
            require(any((entry['bundleIdentifier'],entry['version'],entry['bundleVersion'])==
                        (ident,rec['versionName'],rec['versionCode'])
                        for entry in delivery.read(output)['result']['apps']),'iOS version mismatch')
        elif shutil.which('pymobiledevice3'):
            invoke('pymobiledevice3','apps','install','--udid',device,str(file))
            apps_json = json.loads(invoke('pymobiledevice3','apps','list','--udid',device,'--type','User','--no-color'))
            entry = apps_json.get(ident) if isinstance(apps_json,dict) else None
            require(isinstance(entry,dict) and
                    str(entry.get('CFBundleShortVersionString',''))==rec['versionName'] and
                    str(entry.get('CFBundleVersion',''))==rec['versionCode'],'iOS version mismatch')
        elif shutil.which('ideviceinstaller'):
            tool = ('ideviceinstaller', '-u', device)
            # Older distributions use -i/-l, current releases use subcommands.
            legacy = '-l, --list-apps' in invoke('ideviceinstaller', '--help')
            invoke(*tool, '-i' if legacy else 'install', str(file))
            query = ('-l', '-o', 'xml') if legacy else ('list', '--xml')
            listed = invoke(*tool, *query)
            start = listed.find('<?xml')
            require(start >= 0, 'Expected XML application list from ideviceinstaller')
            entries = plistlib.loads(listed[start:].encode())
            require(isinstance(entries, list) and any(
                isinstance(app, dict) and app.get('CFBundleIdentifier') == ident and
                str(app.get('CFBundleShortVersionString', '')) == rec['versionName'] and
                str(app.get('CFBundleVersion', '')) == rec['versionCode']
                for app in entries), 'iOS version mismatch')
        else:
            require(False,'iOS USB install requires xcrun devicectl (macOS) or pymobiledevice3/ideviceinstaller + usbmuxd (Linux)')


def consume(args, base, read):
    rec = delivery.read(args.receipt)
    kind = rec['kind']
    require(kind in dist.PLATFORMS and dist.matches(r'[a-f0-9]{48}',rec['id']) and
            dist.matches(dist.SHA,args.sha256) and args.sha256==rec['sha256'] and
            type(rec['bytes']) is int and 0<rec['bytes']<=2**31,'Invalid receipt or digest')
    page = '/install/'+rec['id']+'/index.html'
    require(rec['url']==base+page,'Receipt origin or path mismatch')
    if args.qr:
        decoded = subprocess.check_output(['zbarimg','--quiet','--raw',args.qr.resolve()],timeout=30)
        require(decoded==rec['url'].encode()+b'\n','QR does not match receipt')
    access = 'Basic '+base64.b64encode(('tridock:'+read).encode()).decode()
    link = download_link(call(base,access,'GET',page),kind)
    parent = args.out.resolve().parent if args.action=='fetch' else None
    with tempfile.TemporaryDirectory(dir=parent) as folder:
        tmp = Path(folder)
        file = tmp/('app.'+kind)
        with file.open('xb') as sink:
            call(base,None,'GET',link.decode(),expected=rec,sink=sink)
        info = dist.inspect_package(file,rec)
        require(dist.matches(dist.GROUP,rec['identity']) and all(rec[k]==v for k,v in info.items()),
                'Receipt does not match signed package')
        if args.action=='install':
            install(file,args.device,rec,tmp)
        else:
            require(args.out.suffix==file.suffix,'Unexpected output suffix')
            os.link(file,args.out)
    return dict(info,sha256=args.sha256,verified=True,qrChecked=bool(args.qr),
                installed=args.action=='install',device=getattr(args,'device',None))


def execute(args):
    if args.action=='gc':
        return dist.Store(args.root).gc()
    if args.action=='serve':
        app = application(args.root,credential('TRIDOCK_WRITE_TOKEN'),credential('TRIDOCK_READ_TOKEN'))
        with make_server(args.host,args.port,app,server_class=ThreadingWSGIServer,handler_class=QuietHandler) as server:
            print(json.dumps(dict(listening=server.server_port,host=args.host,threaded=True)),flush=True)
            server.serve_forever()
        return
    cfg = delivery.read(args.destination)
    delivery.fields(cfg,('baseUrl','writeTokenEnv','readTokenEnv'))
    base = cfg['baseUrl']
    origin(base)
    if args.action in ('install','fetch'):
        return consume(args,base,credential(cfg['readTokenEnv']))
    write = credential(cfg['writeTokenEnv'])
    if args.action=='revoke':
        require(dist.matches(r'[0-9a-f]{48}',args.id),'Invalid release ID')
        result = call(base,'Bearer '+write,'DELETE','/releases/'+args.id)
        require(result==dict(id=args.id,revoked=True),'Missing revocation confirmation')
        return result
    read = credential(cfg['readTokenEnv'])
    require(read!=write,'Use separate upload and download credentials')
    spec = dict(sha256=args.sha256,identity=args.identity,certificate=args.certificate_sha256,
                requestId=args.request_id,ttl=args.ttl)
    kind = args.action
    if kind!='apk':
        spec['kind'] = kind
    dist.validate(spec)
    require(args.input.suffix=='.'+kind,'Unexpected signed app file type')
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp)/('app.'+kind)
        delivery.snapshot(args.input,src,args.sha256)
        info = dist.inspect_package(src,spec)
        rec = call(base,'Bearer '+write,'PUT','/'+kind,spec,src)
        require(dist.matches(r'[0-9a-f]{48}',rec['id']) and rec['sha256']==args.sha256 and
                rec['kind']==kind and rec['bytes']==src.stat().st_size and rec['requestId']==args.request_id and
                all(rec[k]==v for k,v in info.items()), 'Wrong app receipt')
    prefix = '/install/'+rec['id']+'/'
    require(rec['path']==prefix+'app.'+kind and rec['metadata']==prefix+'index.html' and
            dist.matches(r'tridock\.[1-9][0-9]*',rec['version']), 'Unexpected install page')
    page = dist.landing(rec)
    access = 'Basic '+base64.b64encode(('tridock:'+read).encode()).decode()
    landing = call(base,access,'GET',rec['metadata'])
    link = download_link(landing,kind)
    require(landing == page.replace(b'href="app.'+kind.encode()+b'"',b'href="'+link+b'"'),
            'Unexpected installation page')
    # Phone download managers often do not share browser credentials.
    call(base,None,'GET',link.decode(),expected=rec)
    rec.update(url=base+rec['metadata'],verified=True)
    if args.qr:
        qr(rec['url'],args.qr)
    return rec


def main(argv):
    parser = argparse.ArgumentParser(prog='tridock distribute',description=__doc__)
    actions = parser.add_subparsers(dest='action',required=True)
    default_root = Path(os.environ['TRIDOCK_DISTRIBUTE_ROOT']) if os.environ.get('TRIDOCK_DISTRIBUTE_ROOT') else None
    default_host = os.environ.get('TRIDOCK_DISTRIBUTE_HOST', '127.0.0.1')
    default_port = int(os.environ.get('TRIDOCK_DISTRIBUTE_PORT', '8177'))
    serve = actions.add_parser('serve',help='Multi-threaded local receiver behind an authenticated TLS gateway')
    serve.add_argument('--root',type=Path,default=default_root,required=default_root is None)
    serve.add_argument('--host',default=default_host)
    serve.add_argument('--port',type=int,default=default_port)
    gc_cmd = actions.add_parser('gc',help='Reclaim unreferenced blobs from revoked or expired releases')
    gc_cmd.add_argument('--root',type=Path,default=default_root,required=default_root is None)
    revoke = actions.add_parser('revoke',help='Disable an install page and its download')
    revoke.add_argument('--destination',type=Path,required=True)
    revoke.add_argument('--id',required=True)
    for kind in dist.PLATFORMS:
        publish = actions.add_parser(kind,help='Verify, upload and read back a signed '+kind.upper())
        for key in ('input','destination'):
            publish.add_argument('--'+key,type=Path,required=True)
        for key in ('sha256','identity','certificate-sha256','request-id'):
            publish.add_argument('--'+key,required=True)
        publish.add_argument('--ttl',type=int,default=86400,help='Seconds from first upload, maximum 7 days')
        publish.add_argument('--qr',type=Path,help='New PNG file, requires qrencode')
    for action in ('fetch','install'):
        sub = actions.add_parser(action,help='Read and verify a published app using read access only')
        for key in ('destination','receipt'):
            sub.add_argument('--'+key,required=True,type=Path)
        sub.add_argument('--sha256',required=True,help='Trusted artifact digest from the producer')
        sub.add_argument('--qr',type=Path,help='Also verify the install QR with zbarimg')
        if action=='install':
            sub.add_argument('--device',required=True,help='Explicit serial or UDID')
        else:
            sub.add_argument('--out',type=Path,required=True)
    try:
        print(json.dumps(execute(parser.parse_args(argv)),indent=2))
    except ERRORS + (http.client.HTTPException,) as exc:
        if type(exc) is ValueError:
            parser.error(str(exc))
        detail = str(exc).strip().splitlines()[:1]
        parser.error(type(exc).__name__+' during distribution'+(': '+detail[0] if detail else ''))
    return 0
