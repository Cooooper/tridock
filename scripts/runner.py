"""TriDock: isolated Linux mobile build smoke tests. Python standard library only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import uuid
import sys
import xml.etree.ElementTree as ET
import zipfile

if __package__:
    from . import runtime_abi
else:
    import runtime_abi

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = {
    'ios': ('libFare.a', 'Portal.app/Portal'),
    'android': ('fare.aar', 'portal.apk'),
    'harmony': ('fare.har', 'portal-unsigned.hap'),
}
CASES = {'discount', 'floor', 'zero', 'invalid'}
KINDS = {'ios': 'isim XCTest (x86_64 simulator)', 'android': 'JVM', 'harmony': 'TypeScript on Node'}
HOME = Path(os.getenv('TRIDOCK_HOME', ROOT / '.tridock')).resolve()


def environment(backend=None):
    env = os.environ.copy()
    clt = HOME / 'harmony/command-line-tools'
    env.setdefault('ANDROID_HOME', str(HOME / 'android'))
    env.setdefault('DEVECO_SDK_HOME', str(clt / 'sdk'))
    env.setdefault('NODE_HOME', str(clt / 'tool/node'))
    env.setdefault('SDL_AUDIO_DRIVER', 'dummy')
    env['TRIDOCK_HOME'] = str(HOME)
    env['PATH'] = os.pathsep.join(str(p) for p in (
        *([] if backend == 'cross' else [HOME / 'isim/bin']), '/usr/lib/llvm-22/bin', Path(env['NODE_HOME']) / 'bin',
        clt / 'bin', clt / 'hvigor/bin', clt / 'ohpm/bin', env['PATH']))
    return env


def _probe_cache_path(env):
    return Path(env.get('TRIDOCK_HOME', HOME)) / '.probe-cache.json'


def _load_probe_cache(env):
    try:
        data = json.loads(_probe_cache_path(env).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_probe_cache(env, key, entry):
    path = _probe_cache_path(env)
    lock_path = path.parent / '.probe-cache.lock'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open('a+') as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                current = _load_probe_cache(env)
                current[key] = entry
                tid = os.gettid() if hasattr(os, 'gettid') else 0
                tmp = path.parent / f'.probe-cache-{os.getpid()}-{tid}.tmp'
                tmp.write_text(json.dumps(current, sort_keys=True))
                tmp.replace(path)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _cached_version_check(binary_path, args, pattern, env, use_cache=True):
    real = str(Path(binary_path).resolve())
    try:
        st = os.stat(real)
    except OSError:
        return False, False
    key = f'{platform.machine()}|{runtime_abi.glibc()}|{env.get("LD_LIBRARY_PATH", "")}|{real}|{" ".join(args)}|{pattern}'
    cache = _load_probe_cache(env) if use_cache else {}
    entry = cache.get(key)
    if (use_cache and isinstance(entry, dict)
            and entry.get('size') == st.st_size
            and entry.get('mtime_ns') == st.st_mtime_ns):
        return bool(entry.get('ok')), True
    try:
        out = subprocess.check_output([binary_path, *args], env=env, text=True, stderr=subprocess.STDOUT)
        ok = bool(re.search(pattern, out))
    except (OSError, subprocess.SubprocessError):
        ok = False
    if use_cache:
        _save_probe_cache(env, key, {'size': st.st_size, 'mtime_ns': st.st_mtime_ns, 'ok': ok})
    return ok, False


def doctor_detail(pf, env, backend=None, stage='all', use_cache=True, target_glibc=None, extra_tools=()):
    start = time.monotonic()
    selected_backend = backend or ('compat' if pf == 'ios' else 'native')
    host_missing = []
    slice_missing = []
    external_missing = []
    sdk_info = None
    cache_hits = 0

    allowed_hosts = {('Linux', 'x86_64')}
    if pf == 'ios' and selected_backend == 'cross':
        allowed_hosts.add(('Linux', 'aarch64'))
    if (platform.system(), platform.machine()) not in allowed_hosts:
        host_missing.append('Linux x86_64' if len(allowed_hosts) == 1 else 'Linux x86_64/aarch64')
    if sys.version_info < (3,10):
        host_missing.append('Python 3.10+ for Linux builds')
    commands = ['bash', 'curl', 'tar', 'sha256sum', 'unzip']
    slice_commands = []
    files = []
    version_probes = []

    if pf == 'ios':
        if selected_backend == 'cross':
            commands += ['clang', 'ld64.lld', 'llvm-ar']
            clang = shutil.which('clang', path=env['PATH'])
            if clang:
                version_probes.append((clang, ['--version'], r'clang version (2[1-9]|[3-9][0-9])\.', 'LLVM clang >= 21'))
            if __package__:
                from . import ios_cross
            else:
                import ios_cross
            sdk_info = ios_cross.inspect_sdk(ios_cross.resolve_sdk_path(env=env), env)
            external_missing += [f"ios-sdk:{sdk_info['path']}: {error}" for error in sdk_info['missing']]
        else:
            commands += ['clang', 'ld64.lld', 'llvm-ar', 'timeout']
            if stage != 'unit':
                commands.append('fc-list')
            slice_commands.append('isim')
            clang = shutil.which('clang', path=env['PATH'])
            if clang:
                version_probes.append((clang, ['--version'], r'clang version (2[1-9]|[3-9][0-9])\.', 'LLVM clang >= 21'))
    elif pf == 'android':
        commands += ['java', 'javac', 'jar', 'zip']
        sdk = Path(env['ANDROID_HOME'])
        if stage != 'unit':
            files += [sdk / 'platforms/android-35/android.jar']
            slice_commands += [str(sdk / 'build-tools/35.0.0' / x) for x in ('aapt2', 'd8', 'zipalign')]
    else:
        commands += ['java']
        slice_commands += ['node', 'ohpm', 'hvigorw']
        files += [Path(env['DEVECO_SDK_HOME']) / 'default/openharmony/ets/build-tools/ets-loader/node_modules/typescript/bin/tsc']
        if platform.system() == 'Linux':
            import ctypes
            try:
                ctypes.CDLL('libGL.so.1')
            except OSError:
                host_missing.append('libGL.so.1')

    if version_probes:
        with ThreadPoolExecutor(max_workers=len(version_probes)) as pool:
            futs = [pool.submit(_cached_version_check, b, a, pat, env, use_cache)
                    for b, a, pat, _ in version_probes]
            for (_, _, _, label), fut in zip(version_probes, futs):
                ok, hit = fut.result()
                cache_hits += int(hit)
                if not ok:
                    host_missing.append(label)

    host_missing += [tool for tool in commands if not shutil.which(tool, path=env['PATH'])]
    slice_missing += [tool for tool in slice_commands if not shutil.which(tool, path=env['PATH'])]
    slice_missing += [str(f) for f in files if not f.is_file()]
    runtime = None
    if platform.system() == 'Linux':
        extra = list(extra_tools)
        if pf == 'ios' and selected_backend == 'cross':
            extra += [env[k] for k in ('TRIDOCK_IOS_LD64','TRIDOCK_ACTOOL','TRIDOCK_METAL',
                                      'TRIDOCK_METALLIB','TRIDOCK_IBTOOL') if env.get(k)]
        host_missing += [x for x in extra if not shutil.which(x,path=env['PATH'])]
        tools = [sys.executable, *commands, *slice_commands, *extra]
        compat = pf == 'ios' and selected_backend == 'compat'
        runtime = runtime_abi.audit(tools,env,target_glibc,compat)
        host_missing += runtime['incompatible']
        if target_glibc and target_glibc != runtime['host_glibc']:
            host_missing += runtime_abi.audit(tools,env,None,compat)['incompatible']
    elif target_glibc or extra_tools:
        host_missing.append('ELF audit requires a Linux host')
    missing = host_missing + slice_missing + external_missing
    return dict(
        platform=pf, backend=selected_backend, stage=stage,
        scope='sample prerequisites only; project dependencies, signing and runtime are not tested',
        python=platform.python_version(),
        missing=missing, host_missing=host_missing,
        slice_missing=slice_missing, external_missing=external_missing,
        runtime=runtime, cache_hits=cache_hits, ready=not missing, sdk=sdk_info,
        ms=round((time.monotonic() - start) * 1000, 2),
    )


def doctor(pf, env, backend=None, stage='all', use_cache=True):
    return doctor_detail(pf, env, backend=backend, stage=stage, use_cache=use_cache)['missing']


def validate_tests(pf, log, out):
    if pf == 'ios':
        results = list((out / 'results').glob('*.junit.xml'))
        if len(results) != 1:
            raise ValueError('Expected one XCTest JUnit report')
        tree = ET.parse(results[0])
        rows = list(tree.iter('testcase'))
        if any(list(tree.iter(k)) for k in ['failure', 'error', 'skipped']):
            raise ValueError('Failed or skipped XCTest')
        for suite in list(tree.iter('testsuite')) + list(tree.iter('testsuites')):
            if any(int(suite.get(k, 0)) for k in ['failures', 'errors', 'skipped']):
                raise ValueError('Invalid XCTest totals')
        names = [r.get('name', '').split('.')[-1] for r in rows]
        expected = {'test' + case.capitalize() for case in CASES}
    else:
        names = [line[5:] for line in log.splitlines() if line.startswith('PASS ')]
        expected = CASES
    if len(names) != len(expected) or set(names) != expected:
        raise ValueError('Missing, duplicate or unexpected cases: ' + repr(names))
    return sorted(names)


def validate_product(pf, phase, out):
    path = out / ARTIFACTS[pf][int(phase == 'app')]
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError('Missing product ' + path.name)
    if pf == 'android' or (pf == 'harmony' and phase == 'app'):
        members = {'fare.aar': ['AndroidManifest.xml', 'classes.jar'],
                   'portal.apk': ['AndroidManifest.xml', 'classes.dex'],
                   'portal-unsigned.hap': ['module.json', 'ets/modules.abc']}
        with zipfile.ZipFile(path) as z:
            if z.testzip() or any(z.getinfo(x).file_size == 0 for x in members[path.name]):
                raise ValueError('Incomplete ' + path.name)
        if pf == 'harmony':
            with zipfile.ZipFile(out / 'portal-unsigned.app') as bundle:
                with zipfile.ZipFile(io.BytesIO(bundle.read('entry-default.hap'))) as nested:
                    if nested.getinfo('ets/modules.abc').file_size == 0:
                        raise ValueError('Missing bytecode in app package')
    elif pf == 'harmony':
        with tarfile.open(path) as t:
            if not any(x.name.endswith(('/Index.ets', '/Index.d.ets')) for x in t):
                raise ValueError('Missing HAR exports')
    else:
        expected = b'!<arch>\n' if phase == 'module' else bytes.fromhex('cffaedfe')
        with path.open('rb') as f:
            if f.read(len(expected)) != expected:
                raise ValueError('Invalid archive or Mach-O header')


def run(pf, action, env, headless, backend=None):
    if pf == 'ios' and backend == 'cross':
        if action not in ('module', 'app'):
            raise ValueError('arm64 device runtime tests require a connected physical device')
        cmd = [str(ROOT/'tridock'), 'project', 'ios', str(ROOT/'samples/ios'), '--target',
               'Fare' if action == 'module' else 'Portal', '--out', str(Path.cwd()/'out/ios'/uuid.uuid4().hex)]
        return subprocess.call(cmd, env=env) == 0
    if pf == 'ios' and action in ('test', 'verify') and not headless:
        raise ValueError('iOS runtime requires explicit --headless and an isolated Linux node')
    run_id = uuid.uuid4().hex
    out = Path.cwd() / 'out' / pf / run_id
    out.mkdir(parents=True)
    revision = ''
    if (ROOT / '.git').exists() and shutil.which('git'):
        revision = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], capture_output=True,
                                  text=True).stdout.strip()
    elif (ROOT / 'package.json').is_file():
        revision = json.loads((ROOT / 'package.json').read_text()).get('tridockRelease', {}).get('revision')
    report = dict(run=run_id, platform=pf, action=action, host=platform.platform(),
                  revision=revision or 'unversioned', kind=KINDS[pf], phases={})
    phases = ['module', 'test', 'app'] if action == 'verify' else ['module', action]
    phases = list(dict.fromkeys(phases))
    if pf == 'ios' and action == 'verify':
        phases.append('smoke')
    with tempfile.TemporaryDirectory(prefix='tridock-') as work:
        for phase in phases:
            status = report['phases'][phase] = {'state': 'failed'}
            start = time.monotonic()
            try:
                proc = subprocess.run(['bash', str(ROOT / 'scripts' / (pf + '.sh')), phase],
                                      env=dict(env, WORK=work, OUT=str(out)), cwd=ROOT,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, errors='replace', timeout=600)
                (out / (phase + '.log')).write_text(proc.stdout)
                print(proc.stdout, flush=True)
                proc.check_returncode()
                if phase == 'test':
                    status['passed'] = validate_tests(pf, proc.stdout, out)
                if phase in ('module', 'app'):
                    validate_product(pf, phase, out)
                status['state'] = 'passed'
            except (OSError, ValueError, subprocess.SubprocessError, ET.ParseError, KeyError,
                    zipfile.BadZipFile, tarfile.TarError) as exc:
                status['error'] = str(exc)
                print(pf, phase, str(exc), flush=True)
            status['seconds'] = round(time.monotonic() - start, 2)
            if phase == 'module' and status['state'] != 'passed':
                break
            if phase == 'app' and status['state'] != 'passed':
                break
    report['ok'] = all(report['phases'].get(k, {}).get('state') == 'passed' for k in phases)
    report['sha256'] = {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(out.rglob('*')) if p.is_file()}
    (out / 'report.json').write_text(json.dumps(report, indent=2))
    print('RESULT', out, report['phases'], flush=True)
    return report['ok']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['doctor', 'setup', 'module', 'test', 'app', 'verify'])
    parser.add_argument('platform', choices=['all', *ARTIFACTS])
    parser.add_argument('--headless', action='store_true', help='Allow isim in the isolated Linux worker')
    parser.add_argument('--backend', choices=['compat', 'cross'], default=None)
    parser.add_argument('--stage', choices=['unit', 'app', 'all'], default='all')
    parser.add_argument('--no-cache', action='store_true', help='Bypass binary version probe cache')
    parser.add_argument('--detail', action='store_true', help='Include categorized missing breakdown')
    parser.add_argument('--target-glibc', help='Check installed ELF imports against an additional glibc version')
    parser.add_argument('--tool', action='append', default=[], help='Also inspect an executable, e.g. swiftc or zsign')
    args = parser.parse_args()
    if args.target_glibc:
        try:
            runtime_abi.version(args.target_glibc)
        except ValueError as exc:
            parser.error(str(exc))
    args.tool = [str(Path(t).resolve()) if '/' in t else t for t in args.tool]
    env = environment(args.backend)
    ok = True
    for pf in (ARTIFACTS if args.platform == 'all' else [args.platform]):
        if args.action == 'setup':
            profile = pf
            if pf == 'ios' and args.backend in ('compat', 'cross'):
                profile = 'ios-' + args.backend
            if subprocess.call(['bash', str(ROOT/'scripts/setup.sh'), profile], env=env):
                ok = False
                continue
        info = doctor_detail(pf, env, backend=args.backend if pf == 'ios' else None,
                             stage=args.stage, use_cache=not args.no_cache,
                             target_glibc=args.target_glibc, extra_tools=args.tool)
        missing = info['missing']
        payload = info if args.detail else {
            'platform': pf, 'backend': info['backend'], 'stage': info['stage'],
            'scope': info['scope'], 'missing': missing, 'ready': info['ready'], 'ms': info['ms'],
        }
        print(json.dumps(payload), flush=True)
        if missing:
            ok = False
        elif args.action not in ('doctor', 'setup'):
            try:
                ok = run(pf, args.action, env, args.headless, info['backend']) and ok
            except ValueError as exc:
                print(exc)
                ok = False
    return int(not ok)
