"""Version, self-update, package audit, and release packaging CLI for TriDock."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PKG_JSON = ROOT / 'package.json'
DEFAULT_REGISTRY = 'https://registry.npmjs.org'
SEMVER_RE = re.compile(r'^(\d+)\.(\d+)\.(\d+)$')

def package_files(root):
    root = Path(root).resolve()
    files = ['package.json', *json.loads((root / 'package.json').read_text())['files']]
    bad = audit_pack_paths(files)
    for name in files:
        src = root / name
        if not src.is_file() or src.resolve() != src or not src.is_relative_to(root):
            bad.append(name)
    if bad or len(set(files)) != len(files):
        raise ValueError(f'Invalid package manifest: {bad}')
    return files


def verify_archive(path, root=ROOT):
    files = set(package_files(root))
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(path) as tf:
        prefix = 'package' if str(path).endswith('.tgz') else 'tridock'
        entries = tf.getmembers()
        expected = {prefix + '/' + name for name in files}
        actual = {m.name for m in entries}
        if actual != expected or len(entries) != len(expected) or any(not m.isfile() for m in entries):
            raise ValueError(f'Archive content mismatch: {sorted(expected ^ actual)}')
        base = Path(tmp) / prefix
        for member in entries:
            dest = Path(tmp) / member.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tf.extractfile(member).read())
            dest.chmod(member.mode & 0o755)
        launcher = ['node', str(base / 'bin/tridock.js')] if prefix == 'package' else [str(base / 'tridock')]
        for sub in ['--version', 'appctl --help', 'sign --help', 'project android --help', 'project harmony --help', 'project ios --help',
                    'ios-cross inspect-project --help', 'sdk --help', 'config --help', 'distribute --help',
                    'env --help', 'inspect --help']:
            subprocess.run([*launcher, *sub.split()], cwd=tmp, stdout=subprocess.DEVNULL, check=True)
        for script in ('setup.sh', 'android.sh', 'ios.sh', 'harmony.sh'):
            subprocess.run(['bash', '-n', str(base / 'scripts' / script)], check=True)
        if not (base / 'samples/ios/Portal.xcodeproj/project.pbxproj').is_file():
            raise ValueError('Missing iOS project sample')
        subprocess.run([*launcher, 'ios-cross', 'inspect-project', str(base / 'samples/ios/Portal.xcodeproj')],
                       check=True, cwd=tmp, stdout=subprocess.DEVNULL)


FORBIDDEN_PACK_PATTERNS = (
    'iPhoneOS',
    '.tbd',
    '.p12', '.jks', '.keystore', '.p8', '.pem', '.pfx', '.p7b', '.cer', '.key',
    '.mobileprovision',
    'libclang_rt.ios.a',
    'libswiftCompatibility',
    '.tridock/',
    'out/',
)


def read_package_meta(root=ROOT):
    pkg = Path(root) / 'package.json'
    if not pkg.is_file():
        return {'name': 'tridock', 'version': '0.0.0', 'registry': DEFAULT_REGISTRY}
    data = json.loads(pkg.read_text(encoding='utf-8'))
    reg = (data.get('publishConfig') or {}).get('registry') or DEFAULT_REGISTRY
    return {
        'name': data.get('name', 'tridock'),
        'version': data.get('version', '0.0.0'),
        'registry': reg,
    }


def parse_semver(ver):
    m = SEMVER_RE.match(ver.strip())
    if not m:
        raise ValueError(f'Invalid semver: {ver!r}')
    return tuple(int(x) for x in m.groups())


def bump_semver(current, bump):
    if SEMVER_RE.match(bump):
        if parse_semver(bump) <= parse_semver(current):
            raise ValueError(f'Target version {bump} must be greater than current {current}')
        return bump
    major, minor, patch = parse_semver(current)
    if bump == 'major':
        return f'{major + 1}.0.0'
    if bump == 'minor':
        return f'{major}.{minor + 1}.0'
    if bump == 'patch':
        return f'{major}.{minor}.{patch + 1}'
    raise ValueError(f'Unsupported bump spec: {bump!r} (use patch|minor|major|<x.y.z>)')


def query_remote_version(pkg_name, registry=DEFAULT_REGISTRY):
    npm = shutil.which('npm')
    if npm:
        proc = subprocess.run(
            [npm, 'view', pkg_name, 'version', f'--registry={registry}'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
        if 'E404' in proc.stderr or '404' in proc.stderr:
            return None
    # Fallback pure stdlib registry query (works in zero-Node Linux containers)
    url = f"{registry.rstrip('/')}/{pkg_name.replace('/', '%2F')}/latest"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return json.loads(resp.read().decode('utf-8')).get('version')
    except Exception:
        return None


def audit_pack_paths(paths):
    """Ensure release archive contains no Apple SDK, secrets, or build artifacts."""
    bad = []
    for p in paths:
        norm = str(p).replace('\\', '/')
        for pat in FORBIDDEN_PACK_PATTERNS:
            if pat in norm:
                bad.append(f'{norm} (matches {pat})')
    return bad


def build_standalone_tarball(out_dir, root=ROOT):
    """Build a zero-Node standalone tridock-<ver>.tar.gz + latest.json for bare Linux CI."""
    meta = read_package_meta(root)
    ver = meta['version']
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    tgz = out / f'tridock-{ver}.tar.gz'

    included = []
    with tarfile.open(tgz, 'w:gz') as tf:
        for rel in package_files(root):
            src = Path(root) / rel
            if src.is_file():
                tf.add(src, arcname=f'tridock/{rel}')
                included.append(rel)
    bad = audit_pack_paths(included)
    if bad:
        tgz.unlink(missing_ok=True)
        raise ValueError('Forbidden files in tarball: ' + ', '.join(bad))

    verify_archive(tgz, root)
    sha = hashlib.sha256(tgz.read_bytes()).hexdigest()
    manifest = {
        'name': meta['name'],
        'version': ver,
        'file': tgz.name,
        'sha256': sha,
        'bytes': tgz.stat().st_size,
    }
    (out / 'latest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return manifest


def _sync_skill_version(new_ver, root=ROOT):
    skill_dir = Path(root) / 'skills/tridock'
    skill_md = skill_dir / 'SKILL.md'
    meta_yaml = skill_dir / 'meta.yaml'
    updated = []
    if skill_md.is_file():
        txt = skill_md.read_text(encoding='utf-8')
        new_txt, n = re.subn(r'^(version:\s*)[0-9]+\.[0-9]+\.[0-9]+', rf'\g<1>{new_ver}', txt, count=1, flags=re.M)
        if n:
            skill_md.write_text(new_txt, encoding='utf-8')
            updated.append('skills/tridock/SKILL.md')
    if meta_yaml.is_file():
        txt = meta_yaml.read_text(encoding='utf-8')
        new_txt, n = re.subn(r'^(version:\s*)[0-9]+\.[0-9]+\.[0-9]+', rf'\g<1>{new_ver}', txt, count=1, flags=re.M)
        if n:
            meta_yaml.write_text(new_txt, encoding='utf-8')
            updated.append('skills/tridock/meta.yaml')
    return updated


def cmd_version(_args):
    meta = read_package_meta()
    print(f"{meta['name']} {meta['version']}")
    return 0


def cmd_update(args):
    meta = read_package_meta()
    registry = args.registry or meta['registry']
    remote = query_remote_version(meta['name'], registry)
    info = {
        'package': meta['name'],
        'local': meta['version'],
        'remote': remote,
        'registry': registry,
    }
    if not remote:
        print(json.dumps({**info, 'status': 'unavailable'}, indent=2))
        return 1
    up_to_date = parse_semver(meta['version']) >= parse_semver(remote)
    if args.check or up_to_date:
        print(json.dumps({**info, 'status': 'up-to-date' if up_to_date else 'update-available'}, indent=2))
        return 0
    installer = shutil.which('tnpm') or shutil.which('npm')
    if not installer:
        print('Neither tnpm nor npm found; on bare Linux containers re-run install.sh', file=sys.stderr)
        return 1
    cmd = [installer, 'install', '-g', f"{meta['name']}@{remote}", f'--registry={registry}']
    subprocess.run(cmd, check=True)
    print(json.dumps({**info, 'status': 'updated'}, indent=2))
    return 0


def cmd_release(args):
    meta = read_package_meta()

    if args.pack_only:
        manifest = build_standalone_tarball(args.out_dir)
        print(json.dumps(manifest, indent=2))
        return 0

    # 1) Verify git branch & clean tree
    branch = subprocess.check_output(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], cwd=ROOT, text=True).strip()
    if branch != 'main' and (not args.allow_branch or not (args.no_push or args.dry_run)):
        raise SystemExit(f'Release must run on main branch (current: {branch})')
    dirty = subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT, text=True).strip()
    if dirty:
        raise SystemExit(f'Working tree is not clean. Commit or stash changes first:\n{dirty}')

    # Automatic patch releases are materialized in CI and may be ahead of Git.
    remote = query_remote_version(meta['name'], meta['registry'])
    if not remote:
        raise SystemExit('Cannot determine the published version. Check registry access.')
    current = max(meta['version'],remote,key=parse_semver)
    new_ver = bump_semver(current,args.bump)

    # 2) Run full isolated unit test suite
    subprocess.run([sys.executable, '-E', '-S', '-m', 'unittest', 'discover', '-s', 'tests', '-v'],
                   cwd=ROOT, check=True)

    # 3) Dry-run standalone tarball whitelist audit
    if args.dry_run:
        print(json.dumps({
            'dry_run': True,
            'package': meta['name'],
            'from': current,
            'to': new_ver,
            'branch': branch,
            'sync_skill': True,
        }, indent=2))
        return 0

    # 4) Keep the CLI and bundled Skill version floors aligned
    data = json.loads(PKG_JSON.read_text(encoding='utf-8'))
    data['version'] = new_ver
    PKG_JSON.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    changed = ['package.json']
    changed.extend(_sync_skill_version(new_ver))

    # 5) Verify npm pack dry-run contains no forbidden paths if npm exists
    if shutil.which('npm'):
        pack_out = subprocess.check_output(['npm', 'pack', '--dry-run', '--json'], cwd=ROOT, text=True)
        pack_info = json.loads(pack_out)
        files = [f['path'] for f in (pack_info[0].get('files') if isinstance(pack_info, list) else [])]
        bad = audit_pack_paths(files)
        if bad:
            subprocess.run(['git', 'checkout', '--', *changed], cwd=ROOT, check=False)
            raise SystemExit('Forbidden files detected in npm pack: ' + ', '.join(bad))

    # 6) Commit, tag, and push release
    subprocess.run(['git', 'add', *changed], cwd=ROOT, check=True)
    subprocess.run(['git', 'commit', '-m', f'chore(release): v{new_ver}'], cwd=ROOT, check=True)
    subprocess.run(['git', 'tag', '-a', f'v{new_ver}', '-m', f'Release {meta["name"]} v{new_ver}'], cwd=ROOT, check=True)
    if not args.no_push:
        subprocess.run(['git', 'push', 'origin', 'HEAD:refs/heads/'+branch, f'v{new_ver}'], cwd=ROOT, check=True)

    print(json.dumps({
        'version_committed': True,
        'package': meta['name'],
        'version': new_ver,
        'pushed': not args.no_push,
        'registry': meta['registry'],
        'note': 'Push tags/main to trigger CI release publication.',
    }, indent=2))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='tridock', description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)

    sub.add_parser('version', help='print installed TriDock version')

    p_upd = sub.add_parser('update', help='check or install latest @ali/tridock from anpm')
    p_upd.add_argument('--check', action='store_true', help='check only without installing')
    p_upd.add_argument('--registry', default=None)

    p_rel = sub.add_parser('release', help='bump version, run tests, tag and push release')
    p_rel.add_argument('bump', nargs='?', default='patch', help='patch | minor | major | X.Y.Z')
    p_rel.add_argument('--dry-run', action='store_true')
    p_rel.add_argument('--no-push', action='store_true')
    p_rel.add_argument('--allow-branch', action='store_true')
    p_rel.add_argument('--sync-skill', action='store_true', help='accepted for compatibility, Skill version always follows CLI')
    p_rel.add_argument('--pack-only', action='store_true', help='build standalone zero-Node Linux tarball only')
    p_rel.add_argument('--out-dir', type=Path, default=ROOT / 'out/release')

    args = parser.parse_args(argv)
    if args.cmd == 'version':
        return cmd_version(args)
    if args.cmd == 'update':
        return cmd_update(args)
    if args.cmd == 'release':
        return cmd_release(args)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
