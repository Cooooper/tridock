"""Standalone whole-package signing. No build tools or project checkout required."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

if __package__:
    from . import ipa, products
else:
    import ipa, products


def require(ok, message):
    if not ok:
        raise ValueError(message)


def tool(name):
    path = shutil.which(name)
    require(path, 'Signing tool unavailable: ' + name)
    return str(Path(path).resolve())


def material(value):
    p = Path(value).expanduser().resolve(strict=True)
    require(p.is_file() and p.stat().st_size, 'Expected a nonempty signing file')
    return p


def _redact_diagnostic(text):
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.search(r'(?:pass|pwd|token|secret|key|auth)', line, re.I):
            continue
        lines.append(line[:200])
    return ' | '.join(lines[-2:])


def run(argv, data=None, **options):
    result = subprocess.run(list(map(str, argv)), input=data, capture_output=True, **options)
    if result.returncode:
        hint = _redact_diagnostic(result.stderr.decode('utf-8', errors='replace'))
        msg = f'{Path(argv[0]).name} failed with exit {result.returncode}'
        if hint:
            msg += f' ({hint})'
        raise ValueError(msg)
    return result.stdout


def password(config, name, *aliases):
    names = (name, *aliases)
    choices = [k for n in names for k in (n, n + 'Env', n + 'File') if k in config]
    require(len(choices) <= 1, 'Ambiguous password source for ' + name)
    for n in names:
        if n + 'Env' in config:
            return os.environ[config[n + 'Env']]
        if n + 'File' in config:
            path = material(config[n + 'File'])
            require(not (path.stat().st_mode & 0o077), 'Password file must be owner-only')
            return path.read_text().rstrip('\r\n')
        if config.get('_stdin') and n in config:
            return config[n]
    require(False, f'Missing {name}Env or {name}File')


def _find_zipalign(apksigner_path):
    cand = Path(apksigner_path).resolve().parent / 'zipalign'
    if cand.is_file() and os.access(cand, os.X_OK):
        return str(cand)
    return shutil.which('zipalign')


def android(c, src, dst, tmp):
    products.verify(src)
    name = c.get('tool', 'apksigner')
    signer = [tool(c.get('java', 'java')), '-jar', material(name)] if name.endswith('.jar') else [tool(name)]
    run([*signer, 'version'])
    store = material(c['storeFile'])
    env = dict(os.environ, TD_STORE=password(c,'storePassword'), TD_KEY=password(c,'keyPwd','keyPassword'))
    cert = run([tool(c.get('keytool', 'keytool')), '-exportcert', '-keystore', store, '-alias', c['keyAlias'],
         '-storepass:env','TD_STORE'], env=env)
    fingerprint = hashlib.sha256(cert).hexdigest()
    run(['openssl','x509','-inform','DER','-checkend','0','-noout'], cert)
    aligned = False
    if dst:
        sign_src = src
        zipalign = None if name.endswith('.jar') else _find_zipalign(signer[0])
        if zipalign and c.get('autoZipalign', True):
            chk = subprocess.run([zipalign, '-c', '-p', '4', str(src)], capture_output=True)
            if chk.returncode != 0:
                aligned_apk = tmp / 'aligned.apk'
                run([zipalign, '-f', '-p', '4', src, aligned_apk])
                sign_src = aligned_apk
            aligned = True
        run([*signer, 'sign', '--ks', store, '--ks-key-alias', c['keyAlias'], '--ks-pass', 'env:TD_STORE',
             '--key-pass', 'env:TD_KEY', '--v4-signing-enabled', 'false', '--out', dst, sign_src], env=env)
        result = run([*signer,'verify','--verbose','--print-certs',dst]).decode()
        products.verify(dst)
        actual = re.findall(r'(?m)^Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]+)$', result)
        require([x.lower() for x in actual] == [fingerprint], 'Unexpected APK signer')
        require('Verified using v2 scheme (APK Signature Scheme v2): true' in result
                or 'Verified using v3 scheme (APK Signature Scheme v3): true' in result,
                'APK missing v2/v3 signature scheme')
        compare_payload(src, dst, lambda n: re.fullmatch(
            r'META-INF/(?:MANIFEST\.MF|[^/]+\.(?:SF|RSA|DSA|EC))', n, re.I))
    out = {'certificate_sha256': fingerprint}
    if dst and aligned:
        out['zipaligned'] = True
    return out


def compare_payload(src, dst, exclude):
    def inventory(path):
        entries = {}
        with ZipFile(path) as z:
            for entry in z.infolist():
                if entry.is_dir() or exclude(entry.filename):
                    continue
                h = hashlib.sha256()
                with z.open(entry) as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        h.update(chunk)
                entries[entry.filename] = h.digest()
        return entries
    require(inventory(src) == inventory(dst), 'Unexpected payload change during signing')


def harmony_profile(c, product, profile):
    data = json.loads(run(['openssl','cms','-verify','-inform','DER','-noverify','-in',profile]))
    validity = data['validity']
    require(validity['not-before'] <= time.time() <= validity['not-after'], 'Profile outside validity')
    bundle = data['bundle-info']
    modules = product['haps'].values() if 'haps' in product else [product]
    require(all(m['bundle'] == bundle['bundle-name'] for m in modules), 'Harmony bundle mismatch')
    debug = data['type'] == 'debug'
    if debug and c.get('device'):
        require(c['device'] in data['debug-info']['device-ids'], 'Device not provisioned')
    expected = bundle['development-certificate' if debug else 'distribution-certificate'].encode()
    run(['openssl','x509','-noout','-checkend','0'],expected)
    leaf = run(['openssl','x509','-outform','DER'],expected)
    check_chain(material(c['certpath']), leaf)
    return leaf


def check_chain(path, leaf):
    blocks = re.findall(rb'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----',path.read_bytes(), re.S)
    require(leaf in [run(['openssl','x509','-outform','DER'],x) for x in blocks]
            or path.read_bytes() == leaf, 'Unexpected Harmony certificate')


def harmony(c, src, dst, tmp):
    product = products.verify(src)
    java = tool(c.get('java', 'java'))
    jar = material(c['tool'])
    profile = material(c['profile'])
    leaf = harmony_profile(c, product, profile)
    proof = {'profile_sha256': products.digest(profile), 'certificate_sha256': hashlib.sha256(leaf).hexdigest()}
    require('compatibleVersion' in c, 'Missing compatibleVersion in HarmonyOS signing config')
    args = ['-mode','localSign','-keyAlias',c['keyAlias'],'-appCertFile',material(c['certpath']),
            '-profileFile',profile,'-keystoreFile',material(c['storeFile']),'-keystorePwd',
            password(c,'storePassword'),'-keyPwd',password(c,'keyPwd','keyPassword'),
            '-signAlg',c.get('signAlg','SHA256withECDSA'),'-compatibleVersion',int(c['compatibleVersion'])]
    jv = subprocess.run([java, '-version'], capture_output=True, text=True)
    require(jv.returncode == 0, 'Java runtime check failed')
    j_ver_m = re.search(r'version "(\d+)(?:\.(\d+))?', (jv.stderr or '') + (jv.stdout or ''))
    if j_ver_m:
        j_major = int(j_ver_m.group(1))
        if j_major == 1 and j_ver_m.group(2):
            j_major = int(j_ver_m.group(2))
        require(j_major >= 9, f'HarmonyOS signing requires Java 9+ for @/dev/stdin (found Java {j_major})')
    if not dst:
        return proof

    def invoke(*params):
        # Java 9+ launcher argument file, via pipe. Never expose passwords in argv.
        data = ''.join(json.dumps(str(x), ensure_ascii=False) + '\n' for x in ('-jar',jar,*params))
        return run([java,'@/dev/stdin'], data.encode(), cwd=tmp)

    def sign_one(source, dest, outer=False):
        invoke('sign-app', *args, '-signCode', '0' if outer else '1', '-inFile',source,'-outFile',dest)
        cert = tmp / 'verified.cer'
        embedded = tmp / 'verified.p7b'
        cert.unlink(missing_ok=True)
        embedded.unlink(missing_ok=True)
        invoke('verify-app','-inFile',dest,'-outCertChain',cert,'-outProfile',embedded)
        require(cert.stat().st_size and products.digest(embedded) == products.digest(profile),
                'Signature verification returned a different profile')
        check_chain(cert, leaf)
        # sign-app can generate page hashes for a code-signed module. For
        # the outer APP compare against our reassembled, signed modules.
        compare_payload(source, dest, lambda n: not outer and n == '.pages.info')

    if src.suffix in ('.hap', '.hsp'):
        sign_one(src,dst)
    else:
        packed = tmp / 'assembled.app'
        with ZipFile(src) as reader, ZipFile(packed, 'w') as writer:
            for i, info in enumerate(reader.infolist()):
                data = reader.read(info)
                ext = Path(info.filename).suffix
                if ext in ('.hap','.hsp'):
                    module = tmp / f'module-{i}{ext}'
                    module.write_bytes(data)
                    signed = tmp / f'signed-{i}{ext}'
                    sign_one(module, signed)
                    data = signed.read_bytes()
                writer.writestr(info, data)
        sign_one(packed,dst,outer=True)
    products.verify(dst)
    return proof


def profile_info(file, bundle_id, device=None):
    payload = run(['openssl','cms','-verify','-inform','DER','-in',file,'-noverify'])
    profile = plistlib.loads(payload)
    require(profile['ExpirationDate'].replace(tzinfo=timezone.utc) > datetime.now(timezone.utc), 'Expired profile')
    ent = profile['Entitlements']
    prefix, pattern = ent['application-identifier'].split('.',1)
    require(prefix in profile['ApplicationIdentifierPrefix'] and permitted(bundle_id,pattern),
            f'Profile does not authorize {bundle_id}')
    if device and not profile.get('ProvisionsAllDevices'):
        require(device in profile.get('ProvisionedDevices', []), 'Device absent from provisioning profile')
    return profile


def permitted(value, grant):
    if type(grant) is not type(value):
        return False
    if isinstance(value, str):
        return value == grant or (grant.endswith('*') and value.startswith(grant[:-1]))
    if isinstance(value, list):
        return all(any(permitted(v, x) for x in grant) for v in value)
    if isinstance(value, dict):
        return all(k in grant and permitted(v, grant[k]) for k,v in value.items())
    return value == grant


def entitlements(profile, bundle, path, *, actual=None):
    allowed = profile['Entitlements']
    prefix = allowed['application-identifier'].split('.',1)[0]
    appid = prefix + '.' + bundle
    team = profile['TeamIdentifier'][0]
    requested = plistlib.loads(material(path).read_bytes()) if path else {}
    if actual is not None:
        requested = dict(actual)
    requested.setdefault('application-identifier', appid)
    if 'com.apple.developer.team-identifier' in allowed:
        requested.setdefault('com.apple.developer.team-identifier',team)
    if 'get-task-allow' in allowed:
        requested.setdefault('get-task-allow',allowed['get-task-allow'])
    if 'keychain-access-groups' in allowed:
        requested.setdefault('keychain-access-groups',[appid])
    # Development profiles can grant associated domains with a scalar wildcard.
    # The signed entitlement must still be an array of concrete service entries.
    domains = 'com.apple.developer.associated-domains'
    if domains in requested and allowed.get(domains) == '*':
        values = requested[domains]
        require(isinstance(values,list) and all(isinstance(x,str) and ':' in x and
                x.split(':',1)[0] in ('applinks','webcredentials','activitycontinuation','appclips')
                and x.split(':',1)[1] and not any(ch.isspace() for ch in x) for x in values),
                'Invalid associated domain entries')
        allowed = {**allowed, domains:['*']}
    require(requested['application-identifier'] == appid and
            requested.get('com.apple.developer.team-identifier',team) == team and
            permitted(requested, allowed), 'Invalid or unprovisioned entitlements for ' + bundle)
    return requested


def _der_items(data):
    """Read one level of definite-length DER from our Linux OpenSSL signer."""
    i = 0
    while i < len(data):
        require(i+2 <= len(data), 'Truncated CMS field')
        tag, size = data[i:i+2]
        i += 2
        if size & 128:
            n = size & 127
            require(1 <= n <= 4 and i+n <= len(data), 'Invalid CMS length')
            size = int.from_bytes(data[i:i+n], 'big')
            i += n
        require(i+size <= len(data), 'Truncated CMS value')
        yield tag, data[i:i+size]
        i += size


def _only(data, tag):
    matches = [v for t, v in _der_items(data) if t == tag]
    require(len(matches) == 1, 'Expected a unique CMS field')
    return matches[0]


def check_agility(cms, directory):
    """Check both Apple signed attributes against the single SHA-256 CodeDirectory."""
    content = _only(_only(cms, 0x30), 0xa0)
    signed = _only(content, 0x30)
    sets = [v for t, v in _der_items(signed) if t == 0x31]
    require(len(sets) == 2, 'Invalid CMS SignedData')
    signer = _only(sets[-1], 0x30)
    attrs = {}
    for tag, data in _der_items(_only(signer, 0xa0)):
        require(tag == 0x30, 'Invalid signed attribute')
        oid = _only(data, 6)
        require(oid not in attrs, 'Duplicate signed attribute')
        attrs[oid] = _only(data, 0x31)
    check_hash_attributes(attrs, hashlib.sha256(directory).digest())


def check_hash_attributes(attrs, digest):
    prefix = bytes.fromhex('2a864886f7636409')  # Apple 1.2.840.113635.100.9
    legacy = _only(attrs.get(prefix+b'\x01', b''), 4)
    require(plistlib.loads(legacy) == {'cdhashes':[digest[:20]]}, 'Incorrect CMS cdhashes')
    modern = _only(attrs.get(prefix+b'\x02', b''), 0x30)
    require(list(_der_items(modern)) == [(6, bytes.fromhex('608648016503040201')), (4, digest)],
            'Incorrect CMS SHA-256 CodeDirectory hash')


def check_signature(blob, info, target, cert=None, expected=None, resources=None, profile=None):
    sig = info['code_signature']
    part = blob[sig['offset']:sig['offset'] + sig['size']]
    magic, size, count = struct.unpack_from('>III',part)
    require(magic == 0xfade0cc0 and 12 + count*8 <= size <= len(part), 'Invalid signature container')
    slots = {}
    for i in range(count):
        kind, offset = struct.unpack_from('>II', part,12+8*i)
        _, length = struct.unpack_from('>II',part,offset)
        require(8 <= length <= size-offset, 'Truncated signature')
        require(kind not in slots, "Duplicate signature slot")
        slots[kind] = part[offset:offset+length]
    cd = slots[0]
    hashes, _, specials, pages, limit = struct.unpack_from('>IIIII',cd,16)
    width, typ, _, shift = struct.unpack_from('BBBB',cd,36)
    alg = {1:'sha1',2:'sha256',3:'sha256',4:'sha384'}[typ]
    block = 1 << shift
    require(limit == sig['offset'] and pages == (limit+block-1)//block and width > 0, 'Invalid code directory')
    for i in range(pages):
        digest = hashlib.new(alg,blob[i*block:min(limit,(i+1)*block)]).digest()[:width]
        require(cd[hashes+i*width:hashes+(i+1)*width] == digest, 'Invalid signed code page')
    for kind in (2,5,7):
        if kind in slots:
            start = hashes - kind*width
            require(kind <= specials and start >= 0 and
                    cd[start:start+width] == hashlib.new(alg, slots[kind]).digest()[:width],
                    'Signed special slot mismatch')
    if cert:
        require(0x10000 in slots, 'Missing CMS signature. Check the signing certificate chain')
        require(typ == 2 and width == 32 and not any(0x1000 <= k < 0x10000 for k in slots),
                'Certificate signing requires one SHA-256 CodeDirectory')
        check_agility(slots[0x10000][8:], cd)
        for k, data in (resources or {}).items():
            i = hashes-k*width
            require(k <= specials and i >= 0 and cd[i:i+width] == hashlib.sha256(data).digest(),
                    'Invalid signed Info.plist or resource seal')
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / 'directory'
            directory.write_bytes(cd)
            signer = Path(folder) / 'signer'
            run(['openssl','cms','-verify','-binary','-inform','DER','-content',directory,
                 '-noverify','-signer',signer], slots[0x10000][8:])
            require(run(['openssl','x509','-in',signer,'-outform','DER']) == cert, 'Unexpected code signer')
        if target:
            ent = plistlib.loads(slots[5][8:])
            if profile:
                expected = entitlements(profile,target,None,actual=ent)
            require(ent == expected, 'Unexpected entitlement set for ' + target)
            require(ent['application-identifier'].split('.',1)[1] == target,
                    f'Signed application identifier differs from {target}')


def ios(c, src, dst, tmp):
    require(sys.platform.startswith('linux'), 'IPA signing requires Linux')
    result = ipa.verify(src)
    home = Path(os.getenv('TRIDOCK_HOME', Path.home() / '.tridock'))
    zsign = tool(c.get('tool') or str(home / 'zsign-targets/bin/zsign'))
    run([zsign, '-v'])
    adhoc = c.get('mode') == 'ad-hoc'
    require(adhoc or c.get('mode','certificate') == 'certificate', 'Invalid iOS signing mode')
    cert = None
    profiles = {}
    grants = {}
    main = next(iter(result['targets']))
    entitlement_dir = tmp / 'entitlements'
    team = None
    signer_env = {k:v for k,v in os.environ.items() if k not in (
        'TRIDOCK_SIGN_ISSUER','TRIDOCK_SIGN_ROOT','TRIDOCK_ENTITLEMENTS_DIR')}
    if not adhoc:
        key = material(c['p12'])
        secret = (password(c,'password') + '\n').encode()
        args = ['openssl','pkcs12','-in',key,'-nodes','-clcerts','-passin','stdin']
        if c.get('legacyP12'):
            args.append('-legacy')
        pem = run(args, secret)
        run(['openssl','x509','-checkend','0','-noout'],pem)
        cert = run(['openssl','x509','-outform','DER'],pem)
        require(run(['openssl','x509','-pubkey','-noout'],pem) == run(['openssl','pkey','-pubout'],pem),
                'P12 key does not match the signing certificate')
        require(set(c.get('entitlements', {})).issubset(result['targets'].values()), 'Unknown entitlement target')
        (tmp / 'cert.pem').write_bytes(run(['openssl','x509'],pem))
        if 'issuer' in c or 'root' in c:
            issuer, ca = material(c['issuer']), material(c['root'])
            run(['openssl','verify','-CAfile',ca,'-untrusted',issuer,tmp/'cert.pem'])
            signer_env.update(TRIDOCK_SIGN_ISSUER=str(issuer),TRIDOCK_SIGN_ROOT=str(ca))
        for d, identifier in result['targets'].items():
            require(identifier in c['profiles'], f'Explicit profile required for {identifier}')
            path = material(c['profiles'][identifier])
            profile = profile_info(path, identifier, c.get('device'))
            require(cert in profile['DeveloperCertificates'], 'Certificate not allowed by profile')
            team = team or profile['TeamIdentifier'][0]
            require(profile['TeamIdentifier'][0] == team, 'Mixed provisioning teams')
            grants[d] = entitlements(profile, identifier, c.get('entitlements',{}).get(identifier))
            profiles[d] = path
    if not dst:
        return {'targets': result['targets']}
    with ZipFile(src) as reader:
        reader.extractall(tmp)
        for member in reader.infolist():
            if not member.is_dir():
                (tmp / member.filename).chmod((member.external_attr >> 16) & 0o777 or 0o644)
    app = tmp / main
    for name in result['binaries']:
        (tmp / name).chmod(0o755)
    if adhoc:
        for path in app.rglob('embedded.mobileprovision'):
            path.unlink()
        run([zsign,'-f','-a','-q',app], cwd=tmp,env=signer_env)
    else:
        # An anonymous Linux file descriptor keeps the decrypted key off disk and argv.
        fd = os.memfd_create('signing-key')
        try:
            os.write(fd, run(['openssl','pkey'],pem))
            for d, profile in profiles.items():
                (tmp / d / 'embedded.mobileprovision').write_bytes(profile.read_bytes())
                name = 'main' if d == main else str(Path(d).relative_to(main))
                file = entitlement_dir / (name + '.plist')
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(plistlib.dumps(grants[d]))
            os.lseek(fd,0,0)
            run([zsign,'-f','-2','-q','-k',f'/proc/self/fd/{fd}','-c',tmp/'cert.pem',
                 '-m',profiles[main],'-e',entitlement_dir/'main.plist',app],
                pass_fds=(fd,),cwd=tmp,env=dict(signer_env,TRIDOCK_ENTITLEMENTS_DIR=str(entitlement_dir)))
        finally:
            os.close(fd)
    with ZipFile(dst,'w',compression=ZIP_DEFLATED) as writer:
        with ZipFile(src) as original:
            for member in original.infolist():
                if not member.filename.startswith('Payload/'):
                    writer.writestr(member, original.read(member))
        for path in sorted((tmp / 'Payload').rglob('*')):
            if path.is_file():
                writer.write(path,path.relative_to(tmp))
    after = ipa.verify(dst,signed=True,profiles=not adhoc)
    require(after['targets'] == result['targets'] and after['binaries'].keys() == result['binaries'].keys(),
            'Signing changed bundle graph')
    with ZipFile(dst) as z:
        for d, f in profiles.items():
            require(z.read(d + '/embedded.mobileprovision') == f.read_bytes(), 'Embedded profile changed')
        for name, info in after['binaries'].items():
            directory = str(Path(name).parent)
            target = after['targets'].get(directory) if info['filetype'] == 'execute' else None
            resources = {}
            if cert and directory.endswith(('.app','.appex','.framework')):
                plist_entry = directory + '/Info.plist'
                if plist_entry in z.namelist():
                    plist = z.read(plist_entry)
                    if plistlib.loads(plist).get('CFBundleExecutable') == Path(name).name:
                        resources = {1:plist, 3:z.read(directory+'/_CodeSignature/CodeResources')}
                else:
                    require(directory.endswith('.framework'), 'Missing Info.plist for ' + directory)
            check_signature(z.read(name),info,target,cert,grants.get(directory),resources)
    compare_payload(src, dst, lambda n: n in after['binaries'] or '/_CodeSignature/' in n or
                    n.endswith('/embedded.mobileprovision'))
    return {'mode':'ad-hoc' if adhoc else 'certificate','targets':after['targets'],
            'verified_binaries':len(after['binaries'])}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='tridock sign',description=__doc__)
    parser.add_argument('action', choices=['check','apply'])
    parser.add_argument('--config', required=True, help='External JSON path or - for stdin')
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--sha256',help='Expected original product digest')
    ns = parser.parse_args(argv)
    config = json.load(sys.stdin) if ns.config == '-' else json.loads(Path(ns.config).read_text())
    config['_stdin'] = ns.config == '-'
    src = material(ns.input)
    kind_map = {'.ipa':'ios','.apk':'android','.hap':'harmony','.hsp':'harmony','.app':'harmony'}
    require(src.suffix in kind_map, f'Unsupported signing package extension: {src.suffix}')
    kind = kind_map[src.suffix]
    require(isinstance(config, dict) and config.get('platform') == kind, 'Platform does not match package')
    sha = products.digest(src)
    require(ns.sha256 is None or sha == ns.sha256.lower(), 'Unexpected input digest')
    apply = ns.action == 'apply'
    require(apply == bool(ns.out), 'Provide --out only for apply')
    if apply:
        require(ns.out.suffix == src.suffix and not ns.out.exists(), 'Provide a new output filename with matching extension')
        ns.out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ns.out.resolve().parent if apply else None) as work:
        tmp = Path(work)
        dst = tmp / ('signed' + src.suffix) if apply else None
        info = {'ios':ios,'android':android,'harmony':harmony}[kind](config,src,dst,tmp)
        require(sha == products.digest(src), 'Input changed during signing')
        if apply:
            os.link(dst,ns.out)
            info.pop('product',None)
            info.update(output_sha256=products.digest(ns.out), output=str(ns.out))
    print(json.dumps(dict(action=ns.action,platform=kind,input_sha256=sha,**info),indent=2))
    return 0
