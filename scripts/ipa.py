"""Validate the packaged product, including every embedded executable."""
from pathlib import PurePosixPath, Path
import hashlib
import plistlib
import posixpath
from zipfile import ZipFile

if __package__:
    from .ios_cross import _parse_macho_slice
else:
    from ios_cross import _parse_macho_slice


def check(value, label):
    if not value:
        raise ValueError(label)


def verify(path, signed=False, profiles=False):
    with ZipFile(path) as z:
        files = set(z.namelist())
        check(len(files) == len(z.namelist()) and z.testzip() is None, 'Invalid IPA archive')
        for n in files:
            item = PurePosixPath(n)
            check(not item.is_absolute() and '..' not in item.parts and '\\' not in n and
                  item.as_posix() == n.rstrip('/') and (z.getinfo(n).external_attr >> 28) != 10,
                  f'Unsafe IPA member {n}')
            check(not n.endswith(('.xcstrings.json', '.xcstrings.sha')), 'Leaked build metadata')
        roots = {n.split('/')[1] for n in files if n.startswith('Payload/') and n.split('/')[1].endswith('.app')}
        check(len(roots) == 1, 'Expected exactly one app')
        root = 'Payload/' + roots.pop()
        targets = {root}
        for n in files:
            targets.update(str(d) for d in PurePosixPath(n).parents if d.suffix in ('.app', '.appex', '.framework'))
        binaries = {}
        identifiers = {}
        for d in sorted(targets):
            check(d == root or d.startswith(root + '/'), 'Unexpected bundle path')
            key = d + '/Info.plist'
            fw = d.endswith('.framework')
            pl = plistlib.loads(z.read(key)) if key in files else {}
            name = pl.get('CFBundleExecutable') or PurePosixPath(d).stem
            check(name and '/' not in name and name not in ('.','..'), 'Invalid executable name')
            if not fw:
                check(pl.get('CFBundleIdentifier') and pl.get('CFBundleExecutable'), 'Missing executable identity: ' + d)
                identifiers[d] = pl['CFBundleIdentifier']
                if profiles:
                    check(d + '/embedded.mobileprovision' in files, 'Missing profile for ' + d)
            launch = pl.get('UILaunchStoryboardName')
            if launch:
                check(any(n.startswith(d + '/') and '/' + launch + '.storyboardc/' in n for n in files),
                      'Missing launch storyboard: ' + launch)
            if pl.get('CFBundleIcons', {}).get('CFBundlePrimaryIcon', {}).get('CFBundleIconName'):
                check(d + '/Assets.car' in files, 'Missing Assets.car')
            binaries[d + '/' + name] = 'dylib' if fw else 'execute'
        check(len(set(identifiers.values())) == len(identifiers), 'Duplicate bundle identifier')
        binaries.update({n: 'dylib' for n in files if n.startswith(root + '/') and n.endswith('.dylib')})
        machos = {}
        for name, kind in binaries.items():
            check(name in files, 'Missing executable: ' + name)
            data = z.read(name)
            m = _parse_macho_slice(data)
            check(m['cpu'] == 'arm64' and m['filetype'] == kind and
                  [p['platform'] for p in m['platforms']] == ['ios'], 'Wrong Mach-O target: ' + name)
            if signed:
                check(m['signed'], 'Missing code signature: ' + name)
            m['sha256'] = hashlib.sha256(data).hexdigest()
            machos[name] = m
        for n, m in machos.items():
            loader = posixpath.dirname(n)
            exe = next((t for t in targets if t.endswith('.appex') and n.startswith(t + '/')), root)
            def expand(token):
                return posixpath.normpath(token.replace('@executable_path', exe).replace('@loader_path', loader))
            for dep in m['dylibs']:
                if dep.startswith(('/usr/lib/', '/System/Library/', '@rpath/libswift')):
                    continue
                paths = [expand(dep)]
                if dep.startswith('@rpath/'):
                    rpaths = list(m['rpaths'])
                    if m['filetype'] == 'dylib':
                        rpaths += [p for b, obj in machos.items() if posixpath.dirname(b) == exe for p in obj['rpaths']]
                    paths = [expand(p + '/' + dep[7:]) for p in rpaths]
                check(any(p in machos for p in paths), f'Unresolved dependency {n}: {dep}')
        return dict(bundle_id=identifiers[root], targets=identifiers, binaries=machos,
                    sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest() if isinstance(path,(str,Path)) else None)
