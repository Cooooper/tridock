"""Validate task outputs independently of process exit status and previous builds."""
import hashlib
import io
import json
import os
import subprocess
import re
import sys
import tarfile
from pathlib import Path
from zipfile import ZipFile


def require(value, message):
    if not value:
        raise ValueError(message)


def fingerprint(path):
    s = path.stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def snapshot(paths):
    return {p: fingerprint(p) for p in paths if p.is_file() and not p.is_symlink()}


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _archive(z, kind):
    names = z.namelist()
    require(len(set(names)) == len(names) and z.testzip() is None, 'duplicate or corrupt ZIP entries')
    def prefix(name, size):
        with z.open(name) as f:
            return f.read(size)
    if kind == 'aab':
        require(all(name in names and z.getinfo(name).file_size for name in
                    ('BundleConfig.pb', 'base/manifest/AndroidManifest.xml')), 'Invalid AAB')
        return {}
    if kind == 'apk':
        require(prefix('AndroidManifest.xml', 4) == b'\x03\x00\x08\x00', 'invalid binary manifest')
        dex = [n for n in names if re.fullmatch(r'classes\d*\.dex', n)]
        require('classes.dex' in dex, 'missing primary DEX')
        for name in dex:
            header = prefix(name, 112)
            require(len(header) == 112 and header.startswith(b'dex\n') and
                    int.from_bytes(header[32:36], 'little') == z.getinfo(name).file_size, 'invalid DEX')
        return {'dex': len(dex)}
    if kind == 'aar':
        require(z.getinfo('AndroidManifest.xml').file_size, 'empty AAR manifest')
        with ZipFile(io.BytesIO(z.read('classes.jar'))) as jar:
            require(jar.testzip() is None and (any(n.endswith('.class') for n in jar.namelist())
                    or any(n.startswith(('jni/', 'assets/', 'res/')) for n in names)), 'empty AAR')
        return {}
    if kind == 'app':
        haps = [n for n in names if n.endswith('.hap')]
        require(haps, 'no HAP inside APP')
        result = {}
        for n in haps:
            blob = z.read(n)
            with ZipFile(io.BytesIO(blob)) as sub:
                result[n] = dict(_archive(sub, 'hap'), sha256=hashlib.sha256(blob).hexdigest())
        return {'haps': result}
    require(kind in ('hap', 'hsp'), 'unsupported archive type')
    meta = json.loads(z.read('module.json'))
    require(meta['app']['bundleName'] and meta['module']['name'], f'invalid {kind.upper()} identity')
    has_abc = 'ets/modules.abc' in names and prefix('ets/modules.abc', 5) == b'PANDA'
    has_res = 'resources.index' in names and z.getinfo('resources.index').file_size > 0
    if kind == 'hap':
        require(has_res and has_abc, 'invalid HAP')
    else:
        has_libs = any(n.startswith('libs/') and n.endswith('.so') for n in names)
        require(has_abc or has_res or has_libs, 'invalid HSP')
    return {'bundle': meta['app']['bundleName'], 'module': meta['module']['name']}


def verify(path):
    path = Path(path)
    before = fingerprint(path)
    if path.suffix == '.har':
        with tarfile.open(path, 'r:*') as tf:
            names = {m.name for m in tf if m.isfile() and m.size}
            require(any(Path(n).name == 'oh-package.json5' for n in names)
                    and any(n.endswith(('.ets', '.ts', '.abc', '.so', '.js')) for n in names), 'empty HAR')
        info = {}
    else:
        with ZipFile(path) as z:
            info = _archive(z, path.suffix[1:])
    if path.suffix == '.aab':
        # aapt2 badging expects an APK. Let bundletool validate the protobuf
        # manifests, splits and package name from the actual app bundle.
        tool = os.getenv('TRIDOCK_BUNDLETOOL') or 'bundletool'
        cmd = ['java', '-jar', tool] if tool.endswith('.jar') else [tool]
        bundle = '--bundle=' + str(path.resolve())
        subprocess.run([*cmd, 'validate', bundle], check=True, stdout=sys.stderr)
        identity = subprocess.check_output([*cmd, 'dump', 'manifest', bundle, '--module=base',
                                            '--xpath=/manifest/@package'], text=True).strip()
        require(re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*(?:[.][A-Za-z][A-Za-z0-9_]*)+', identity),
                'Invalid AAB package name')
        info['bundle'] = identity
    result = dict(info, path=str(path), bytes=before[2], sha256=digest(path))
    require(before == fingerprint(path), 'product changed during validation')
    return result


def collect(paths, before, task):
    products = [verify(p) for p, stat in sorted(snapshot(paths).items()) if before.get(p) != stat]
    require(products, f'{task} produced no new matching artifact')
    return products


if __name__ == '__main__':
    require(len(sys.argv) > 1, 'provide product paths')
    print(json.dumps([verify(p) for p in sys.argv[1:]], indent=2))
