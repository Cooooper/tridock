"""Single-tenant immutable mobile test releases. No registry or signing credentials here."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import html
import json
import os
import plistlib
from zipfile import ZipFile
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import tempfile
import time

if __package__:
    from . import delivery, products, ipa, signing
else:
    import delivery, products, ipa, signing

require = products.require
NAME = r'[A-Za-z0-9][A-Za-z0-9_-]{0,99}'
GROUP = NAME + r'(?:\.' + NAME + r')*'
SHA = r'[a-f0-9]{64}'


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value)


PLATFORMS = {'apk':'Android','ipa':'iOS','hap':'HarmonyOS'}


def validate(spec):
    delivery.fields(spec, ('sha256','identity','certificate','ttl','requestId'),('kind',))
    require(spec.get('kind','apk') in PLATFORMS,'Unsupported release kind')
    require(matches(SHA, spec['sha256']) and matches(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',
            spec['requestId']), 'Invalid digest or request ID')
    require(matches(GROUP, spec['identity']) and matches(SHA, spec['certificate']),
            'Expected application ID and lowercase certificate SHA-256')
    require(type(spec['ttl']) is int and 60 <= spec['ttl'] <= 604800, 'TTL must be 60 to 604800 seconds')
    return ('' if spec.get('kind','apk')=='apk' else spec['kind']+':')+spec['identity']


def inspect_apk(path, spec):
    env = {k:os.environ[k] for k in ('HOME','PATH','JAVA_HOME','TMPDIR','LANG','LC_ALL') if k in os.environ}
    signer = os.environ.get('TRIDOCK_APKSIGNER','apksigner')
    proof = subprocess.check_output([signer,'verify','--print-certs',path], stderr=subprocess.PIPE,
                                    text=True, timeout=180, env=env)
    certs = re.findall(r'(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]+)$', proof)
    require([s.lower() for s in certs] == [spec['certificate']], 'Unexpected APK signer')
    data = subprocess.check_output([os.environ.get('TRIDOCK_AAPT2','aapt2'),'dump','badging',path],
                                   stderr=subprocess.PIPE, text=True, timeout=90, env=env)
    found = re.findall(r"(?m)^package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'", data)
    require(len(found)==1 and found[0][0]==spec['identity'], 'Unexpected APK identity or version')
    return dict(identity=spec['identity'], certificate=spec['certificate'],
                versionCode=found[0][1], versionName=found[0][2])


def inspect_ipa(path, spec, tmp):
    info = ipa.verify(path,signed=True,profiles=True)
    require(info['bundle_id']==spec['identity'],'Unexpected IPA bundle ID')
    profiles = {}
    with ZipFile(path) as z:
        for directory, target in info['targets'].items():
            file = tmp/'profile'
            file.write_bytes(z.read(directory+'/embedded.mobileprovision'))
            profile = signing.profile_info(file,target)
            profiles[directory] = profile
            certs = [c for c in profile['DeveloperCertificates']
                     if hashlib.sha256(c).hexdigest()==spec['certificate']]
            require(len(certs)==1,'Missing IPA signer in embedded profile')
            cert = certs[0]
            if target==info['bundle_id']:
                meta = plistlib.loads(z.read(directory+'/Info.plist'))
        signing.run(['openssl','x509','-inform','DER','-checkend','0','-noout'],cert)
        for name, binary in info['binaries'].items():
            directory = str(Path(name).parent)
            target = info['targets'].get(directory) if binary['filetype']=='execute' else None
            resources = {}
            if directory.endswith(('.app','.appex','.framework')):
                data = z.read(directory+'/Info.plist')
                if plistlib.loads(data).get('CFBundleExecutable')==Path(name).name:
                    resources = {1:data,3:z.read(directory+'/_CodeSignature/CodeResources')}
            signing.check_signature(z.read(name),binary,target,cert,resources=resources,
                                    profile=profiles.get(directory))
    return meta['CFBundleShortVersionString'],meta['CFBundleVersion']


def inspect_hap(path, spec, tmp):
    product = products.verify(path)
    require(product['bundle']==spec['identity'],'Unexpected HAP bundle name')
    tool = signing.material(os.environ.get('TRIDOCK_HAP_SIGN_TOOL',''))
    cert, profile = tmp/'chain.cer',tmp/'profile.p7b'
    subprocess.run([os.environ.get('TRIDOCK_JAVA','java'),'-jar',tool,'verify-app','-inFile',path,
                    '-outCertChain',cert,'-outProfile',profile],cwd=tmp,check=True,
                   timeout=180,capture_output=True)
    leaf = signing.harmony_profile({'certpath':str(cert)},product,profile)
    require(hashlib.sha256(leaf).hexdigest()==spec['certificate'],'Unexpected HAP signer')
    with ZipFile(path) as z:
        meta = json.loads(z.read('module.json'))['app']
    return meta['versionName'],meta['versionCode']


def inspect_package(path, spec):
    if path.suffix=='.apk':
        products.verify(path)
        return inspect_apk(path,spec)
    with tempfile.TemporaryDirectory() as folder:
        check = {'.ipa':inspect_ipa,'.hap':inspect_hap}[path.suffix]
        name, code = check(path.resolve(),spec,Path(folder))
        require(name and code and str(code).replace('.','').isdigit(),'Invalid app version')
        return dict(identity=spec['identity'],certificate=spec['certificate'],
                    versionName=str(name),versionCode=str(code))


def landing(r):
    kind = r['kind']
    platform = PLATFORMS[kind]
    tip = {'apk':'请核对应用和签名后在系统安装器中确认。若签名冲突，请联系构建者。',
           'ipa':'开发包需设备在描述文件授权范围内。请在已配对的 Mac 上用 TriDock 安装。',
           'hap':'调试包需要已授权的设备。请在连接设备的工作站用 TriDock 安装。'}[kind]
    expiry = datetime.fromtimestamp(r['expires'],timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    title = html.escape(r['identity'])
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · {platform} 内测</title>
<style>body{{background:#f3f6fa;color:#152842;margin:0;font:16px/1.55 system-ui}}
main{{max-width:30rem;margin:8vh auto;padding:1.6rem;overflow-wrap:anywhere}}
small{{letter-spacing:.1em;color:#246858}}h1{{font-size:1.55rem;margin:.6rem 0}}
a{{display:block;background:#176654;color:white;border-radius:12px;text-align:center;
padding:.85rem;margin:1.6rem 0;text-decoration:none;font-weight:600}}
p{{color:#475971}}code{{display:block;font-size:.84rem}}hr{{border:1px solid #e2e8ed}}</style>
<main><small>TRIDOCK · {platform.upper()} 内测</small><h1>{title}</h1>
{html.escape(r['versionName'])} ({r['versionCode']}) · {r['version']}
<a href="app.{kind}">下载已签名 {kind.upper()} · {r['bytes']/1048576:.2f} MB</a>
<p>有效期至 {expiry}。{tip}</p>
<hr>文件 SHA-256<code>{r['sha256']}</code><br>证书 SHA-256<code>{r['certificate']}</code>
</main></html>""".encode()


class Store:
    """Keep immutable blobs separate from the transactional visibility and version index."""
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS releases (
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL, seq INTEGER NOT NULL,
                    request TEXT NOT NULL, spec TEXT NOT NULL, result TEXT NOT NULL,
                    expires INTEGER, revoked INTEGER DEFAULT 0,
                    UNIQUE(scope, request), UNIQUE(scope, seq));
                CREATE TABLE IF NOT EXISTS tickets (
                    digest TEXT PRIMARY KEY, release TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS ticket_expiry ON tickets(expires);
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY, release TEXT NOT NULL, digest TEXT NOT NULL);
            """)

    def connect(self):
        db = sqlite3.connect(self.root/'index.sqlite',timeout=30)
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA busy_timeout=5000')
        return db

    def put(self, src, sha):
        # src belongs to our private staging directory on the same volume.
        target = self.root/sha
        try:
            os.link(src, target)
        except FileExistsError:
            pass
        require(not target.is_symlink() and products.digest(target)==sha,'Stored bytes differ from input')

    def publish(self, spec, stream, length):
        scope = validate(spec)
        require(0 < length <= 2**31, 'File size out of range')
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            kind = spec.get('kind','apk')
            path = Path(temp)/('app.'+kind)
            remaining = length
            with path.open('xb') as out:
                while remaining:
                    chunk = stream.read(min(remaining, 1024*1024))
                    require(chunk, 'Incomplete upload')
                    out.write(chunk)
                    remaining -= len(chunk)
            require(products.digest(path)==spec['sha256'], 'Wrong artifact SHA-256')
            info = inspect_package(path,spec)
            with closing(self.connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                prev = db.execute('SELECT spec,result,revoked,expires FROM releases WHERE scope=? AND request=?',
                                  (scope, spec['requestId'])).fetchone()
                now = int(time.time())
                if prev:
                    require(json.loads(prev[0])==spec,'Request ID already bound to a different release')
                    require(not prev[2] and (prev[3] is None or prev[3]>now),'Release revoked or expired')
                    return json.loads(prev[1])
                seq = db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM releases WHERE scope=?',(scope,)).fetchone()[0]
                rid = secrets.token_hex(24)
                result = dict(info, id=rid, kind=kind, requestId=spec['requestId'],
                              sha256=spec['sha256'], bytes=length, version='tridock.'+str(seq))
                prefix = '/install/'+rid+'/'
                result.update(path=prefix+'app.'+kind,metadata=prefix+'index.html',expires=now+spec['ttl'])
                data = landing(result)
                result.update(metadataSha256=hashlib.sha256(data).hexdigest(),metadataBytes=len(data))
                aux = Path(temp)/'metadata'
                aux.write_bytes(data)
                self.put(path,spec['sha256'])
                self.put(aux,result['metadataSha256'])
                db.execute('INSERT INTO releases(id,scope,seq,request,spec,result,expires) VALUES(?,?,?,?,?,?,?)',
                           (rid,scope,seq,spec['requestId'],json.dumps(spec),json.dumps(result),result.get('expires')))
                db.executemany('INSERT INTO files VALUES(?,?,?)',[
                    (result['path'],rid,result['sha256']), (result['metadata'],rid,result['metadataSha256'])])
                return result

    def revoke(self, rid):
        require(matches(r'[a-f0-9]{48}',rid), 'Expected release ID')
        with closing(self.connect()) as db, db:
            require(db.execute('UPDATE releases SET revoked=1 WHERE id=?',(rid,)).rowcount==1,'Unknown release')
        self.gc()
        return dict(id=rid, revoked=True)

    def gc(self, now=None):
        """Delete unreferenced blobs belonging solely to revoked or expired releases."""
        ts = int(time.time()) if now is None else int(now)
        with closing(self.connect()) as db, db:
            # Serialize the whole sweep against publish(), including blob creation.
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM tickets WHERE expires<=?', (ts,))
            active = {
                row[0] for row in db.execute(
                    'SELECT DISTINCT f.digest FROM files f JOIN releases r ON f.release = r.id '
                    'WHERE r.revoked = 0 AND (r.expires IS NULL OR r.expires > ?)',
                    (ts,),
                )
            }
            removed = 0
            reclaimed_bytes = 0
            for item in self.root.iterdir():
                if not item.is_file() or item.is_symlink():
                    continue
                if not matches(SHA, item.name):
                    continue
                if item.name not in active:
                    try:
                        sz = item.stat().st_size
                        item.unlink()
                        removed += 1
                        reclaimed_bytes += sz
                    except OSError:
                        pass
        return {'removed_blobs': removed, 'reclaimed_bytes': reclaimed_bytes, 'active_blobs': len(active)}

    def ticket(self, rid, kind='apk'):
        now = int(time.time())
        secret = secrets.token_hex(32)
        with closing(self.connect()) as db, db:
            db.execute('DELETE FROM tickets WHERE expires<=?',(now,))
            db.execute('INSERT INTO tickets VALUES(?,?,?)',
                       (hashlib.sha256(secret.encode()).hexdigest(),rid,now+300))
        return '/download/'+secret+'/app.'+kind

    def resolve_ticket(self, secret, kind='apk'):
        with closing(self.connect()) as db:
            row = db.execute('SELECT release FROM tickets WHERE digest=? AND expires>?',
                             (hashlib.sha256(secret.encode()).hexdigest(),int(time.time()))).fetchone()
        return '/install/'+row[0]+'/app.'+kind if row else None

    def lookup(self, path):
        with closing(self.connect()) as db:
            row = db.execute('SELECT digest,expires,revoked FROM files JOIN releases ON release=id WHERE path=?',
                             (path,)).fetchone()
        if not row:
            return 404,None
        if row[2] or (row[1] is not None and row[1] <= time.time()):
            return 410,None
        return 200,self.root/row[0]
