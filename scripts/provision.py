"""Versioned Linux tool slices. No account, internal network or project dependency."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time

if __package__:
    from . import ios_cross
else:
    import ios_cross


@dataclass(frozen=True)
class Slice:
    target: str
    probes: tuple
    archives: tuple
    kind: str = 'zip'
    env_var: str = ''

    @property
    def key(self):
        return hashlib.sha256(repr(self).encode()).hexdigest()[:20]


def android(version, filename, digest, tools=False):
    base = 'https://dl.google.com/android/repository/'
    if tools:
        return Slice('android/build-tools/'+version, ('aapt', 'aapt2', 'd8', 'apksigner', 'zipalign'),
                     ((base+filename, digest),))
    return Slice('android/platforms/android-'+version, ('android.jar',), ((base+filename, digest),))


def gradle(version, digest):
    name = 'gradle-'+version
    return Slice(name, ('bin/gradle',), (('https://services.gradle.org/distributions/'+name+'-bin.zip',digest),))


OH = 'https://github.com/ErBWs/ohos-sdk/releases/download/6.0.0.858/ohos-sdk-linux-amd64.tar.gz.'
ISIM = 'https://github.com/kolabs-dev/isim/releases/download/v0.36.0/isim-0.36.0-linux-x86_64.tar.gz'
CATALOG = {
    'junit4': Slice('java/junit-4.13.2', ('junit.jar',),
                    (('https://repo.maven.apache.org/maven2/junit/junit/4.13.2/junit-4.13.2.jar',
                      '8e495b634469d64fb8acfa3495a065cbacc8a0fff55ce1e31007be4c16dc57d3'),),'file'),
    'hamcrest': Slice('java/hamcrest-core-1.3', ('hamcrest.jar',),
                      (('https://repo.maven.apache.org/maven2/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar',
                        '66fdef91e9739348df7a096aa384a5685f4e875584cce89386a7a47251c4d8e9'),),'file'),
    'api35': android('35','platform-35_r02.zip','0988cacad01b38a18a47bac14a0695f246bc76c1b06c0eeb8eb0dc825ab0c8e0'),
    'bt35': android('35.0.0','build-tools_r35_linux.zip','bd3a4966912eb8b30ed0d00b0cda6b6543b949d5ffe00bea54c04c81e1561d88',True),
    'api34': android('34','platform-34-ext7_r03.zip','16fdb74c55e59ae3ef52def135aec713508467bd56d7dabcd8c9be31fa8b20f3'),
    'bt30.3': android('30.0.3','build-tools_r30.0.3-linux.zip','24593500aa95d2f99fb4f10658aae7e65cb519be6cd33fa164f15f27f3c4a2d6',True),
    'api30': android('30','platform-30_r03.zip','f3f5b75744dbf6ee6ed3e8174a71e513bfee502d0bc3463ea97e517bff68d84e'),
    'bt30': android('30.0.0','build-tools_r30-linux.zip','ed3b7f9b2d15e90a12c2e739adb749d7d834e2f953e677380206bd14db135c6c',True),
    'gradle7': gradle('7.6.4','bed1da33cca0f557ab13691c77f38bb67388119e4794d113e051039b80af9bb1'),
    'gradle6': gradle('6.9.1','8c12154228a502b784f451179846e518733cf856efc7d45b2e6691012977b2fe'),
    'isim': Slice('isim',('bin/isim','bin/isim-runtime','sdk/usr/bin/xctest'),
                  ((ISIM,'d8c53a24daa9eddbad0bc8e51efe93d3854c9f2d868f3d7f452102aa34746520'),),'tar'),
    'ios-sdk': Slice('ios-sdk',
                     ('usr/include/TargetConditionals.h', *ios_cross.REQUIRED_SDK_TBDS),
                     (),'external','TRIDOCK_IOS_SDK'),
    'ohos': Slice('harmony/command-line-tools',('tool/node/bin/node','hvigor/bin/hvigorw|bin/hvigorw','ohpm/bin/ohpm|bin/ohpm',
                  'sdk/default/openharmony/ets/build-tools/ets-loader/node_modules/typescript/bin/tsc'),
                  ((OH+'aa','ce8e66b9b4a8c0f492e348595173cbccd685ed029e33eab4097d6affc184b4de'),
                   (OH+'ab','785590e57b730333fdc9b71167dd7a32cb9341d88a7625704960b52c6dc33a35')),'split'),
}
PROFILES = {'android': ['api35','bt35'], 'ios': ['isim'], 'harmony': ['ohos'],
            'ios-compat': ['isim'], 'ios-cross': ['ios-sdk'],
            'junit': ['junit4','hamcrest'],
            'android-gradle7': ['api34','bt30.3','gradle7'],
            'android-gradle6': ['api30','bt30','bt35','gradle6']}
PROFILES['all'] = PROFILES['android'] + PROFILES['ios'] + PROFILES['harmony']


def digest(path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):
            sha.update(chunk)
    return sha.hexdigest()


def _index_path(cache):
    return cache / '.verified.json'


def _load_verified(cache):
    path = _index_path(cache)
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _record_verified(cache, path, sha):
    try:
        st = path.stat()
    except OSError:
        return
    with (cache / '.lock-verified').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load_verified(cache)
        data[path.name] = {'size': st.st_size, 'mtime_ns': st.st_mtime_ns, 'sha256': sha}
        tmp = cache / ('.verified-' + str(os.getpid()) + '.tmp')
        try:
            tmp.write_text(json.dumps(data, sort_keys=True))
            tmp.replace(_index_path(cache))
        except OSError:
            tmp.unlink(missing_ok=True)


def _fast_verified(cache, path, sha, strict=False):
    if not path.is_file():
        return False
    if not strict:
        entry = _load_verified(cache).get(path.name)
        if isinstance(entry, dict) and entry.get('sha256') == sha:
            try:
                st = path.stat()
                if st.st_size == entry.get('size') and st.st_mtime_ns == entry.get('mtime_ns'):
                    return True
            except OSError:
                return False
    if digest(path) == sha:
        _record_verified(cache, path, sha)
        return True
    return False


def resolve_folder(home, spec):
    if spec.kind == 'external':
        override = os.getenv(spec.env_var, '').strip() if spec.env_var else ''
        if override:
            return Path(override).expanduser()
    return home / spec.target


def probe(folder, spec):
    absent = []
    if spec.kind == 'external' and not folder.is_dir():
        hint = f' (set {spec.env_var})' if spec.env_var else ''
        return [str(folder) + hint]
    if spec.target == 'ios-sdk':
        return ios_cross.inspect_sdk(folder)['missing']
    for rel in spec.probes:
        candidates = [folder/part for part in rel.split('|')]
        path = next((p for p in candidates if p.is_file() and os.access(p,os.X_OK)),candidates[0])
        if not path.is_file() or not path.stat().st_size:
            absent.append(rel)
        elif spec.kind != 'external' and not rel.endswith(('.jar','.h','.tbd','/tsc','/xctest')) and not os.access(path,os.X_OK):
            absent.append(rel+' (not executable)')
    return absent


def missing(home, spec):
    folder = resolve_folder(home, spec)
    reasons = probe(folder,spec)
    if spec.kind == 'external':
        if spec.env_var and not os.getenv(spec.env_var):
            url, sha = (os.getenv(spec.env_var + suffix,'').strip() for suffix in ('_URL','_SHA256'))
            if url and sha:
                return missing(home, Slice(spec.target,spec.probes,((url,sha),),'tar'))
            if url or sha:
                reasons.append('both URL and SHA256 are required')
        return reasons
    marker = folder/'.tridock-version'
    if not marker.is_file() or marker.read_text().strip()!=spec.key:
        reasons.append('version changed')
    return reasons


def fetch(url, sha, cache, offline, strict=False):
    name = url.rsplit('/',1)[1]
    dest = cache/(sha+'-'+name)
    if _fast_verified(cache, dest, sha, strict):
        return dest,0
    legacy = cache/name
    if _fast_verified(cache, legacy, sha, strict):
        return legacy,0
    if offline:
        raise ValueError('no verified offline cache: '+name)
    mirror = os.getenv('TRIDOCK_MIRROR')
    if url.startswith('https://services.gradle.org/'):
        mirror = os.getenv('TRIDOCK_GRADLE_MIRROR') or mirror
    if mirror:
        url = mirror.rstrip('/')+'/'+name
    elif url.startswith('https://repo.maven.apache.org/maven2/') and os.getenv('TRIDOCK_MAVEN_MIRROR'):
        url = os.environ['TRIDOCK_MAVEN_MIRROR'].rstrip('/')+'/'+url.split('/maven2/',1)[1]
    elif url.startswith('https://github.com/'):
        url = os.getenv('GH_RELEASE_PROXY','')+url
    with tempfile.NamedTemporaryFile(dir=cache,delete=False) as tmp:
        part = Path(tmp.name)
    try:
        subprocess.run(['curl','-fsSL','--retry','2','--max-time','720','--connect-timeout','20',
                        '-o',str(part),url],check=True)
        if digest(part)!=sha:
            raise ValueError('checksum mismatch: '+name)
        part.replace(dest)
        _record_verified(cache, dest, sha)
        return dest,dest.stat().st_size
    finally:
        part.unlink(missing_ok=True)


def _tar_gz_cmd():
    if shutil.which('pigz'):
        return ['tar', '--use-compress-program=pigz', '-xf']
    return ['tar', 'xzf']


def extract(spec, files, stage):
    if spec.kind=='file':
        shutil.copyfile(files[0],stage/spec.probes[0])
        return stage
    if spec.kind=='zip':
        subprocess.run(['unzip','-q',str(files[0]),'-d',str(stage)],check=True)
        roots = [p for p in stage.iterdir() if p.is_dir()]
        if len(roots)!=1:
            raise ValueError('unexpected ZIP layout')
        return roots[0]
    if spec.kind=='tar':
        subprocess.run([*_tar_gz_cmd(),str(files[0]),'--strip-components=1','-C',str(stage)],check=True)
        return stage
    if spec.kind!='split':
        raise ValueError('unknown installer')
    with subprocess.Popen(['cat',*map(str,files)],stdout=subprocess.PIPE) as stream:
        try:
            subprocess.run([*_tar_gz_cmd(),'-','-C',str(stage)],stdin=stream.stdout,check=True)
        finally:
            stream.stdout.close()
        if stream.wait():
            raise ValueError('incomplete split archive')
    return stage/'command-line-tools'


def install(home, spec, offline, strict=False):
    if spec.kind == 'external':
        reasons = missing(home, spec)
        if not reasons:
            return 'ready', 0
        url = os.getenv(spec.env_var + '_URL', '').strip() if spec.env_var else ''
        sha = os.getenv(spec.env_var + '_SHA256', '').strip() if spec.env_var else ''
        if url and sha and not os.getenv(spec.env_var, '').strip():
            dynamic = Slice(spec.target, spec.probes, ((url, sha),), 'tar')
            return install(home, dynamic, offline, strict)
        hint = f' Set {spec.env_var} or {spec.env_var}_URL + {spec.env_var}_SHA256.' if spec.env_var else ''
        raise ValueError('external asset missing: ' + ', '.join(reasons) + hint)
    cache = home/'downloads'
    cache.mkdir(parents=True,exist_ok=True)
    target = home/spec.target
    target.parent.mkdir(parents=True,exist_ok=True)
    if target.is_symlink() or home.resolve() not in target.resolve().parents:
        raise ValueError('unmanaged target '+str(target))
    with (home/('.lock-'+spec.target.replace('/','-'))).open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not missing(home,spec):
            return 'ready',0
        with ThreadPoolExecutor(max_workers=2) as pool:
            parts = list(pool.map(lambda pair:fetch(*pair,cache,offline,strict),spec.archives))
        size = sum(n for _,n in parts)
        with tempfile.TemporaryDirectory(dir=target.parent,prefix='.stage-') as work:
            stage = Path(work)/'new'
            stage.mkdir()
            tree = extract(spec,[p for p,_ in parts],stage)
            errors = probe(tree,spec)
            if errors:
                raise ValueError('incomplete install '+str(errors))
            (tree/'.tridock-version').write_text(spec.key)
            backup = Path(work)/'previous'
            if target.exists():
                if not (target/'.tridock-version').exists():
                    backup = target.parent/(target.name+'.previous-'+str(time.time_ns()))
                target.rename(backup)
            try:
                tree.rename(target)
            except BaseException:
                if backup.exists():
                    backup.rename(target)
                raise
        return ('downloaded' if size else 'restored'),size


def execute(home, names, apply=False, offline=False, jobs=2, strict=False):
    start = time.monotonic()
    unique = list(dict.fromkeys(names))
    def one(name):
        before = time.monotonic()
        spec = CATALOG[name]
        folder = resolve_folder(home, spec)
        row = dict(name=name, target=str(folder) if spec.kind == 'external' else spec.target,
                   downloaded_bytes=0)
        try:
            reasons = missing(home,spec)
            row.update(state='missing' if reasons else 'ready', missing=reasons)
            if reasons and apply:
                row['state'],row['downloaded_bytes'] = install(home,spec,offline,strict)
                if missing(home,spec):
                    raise ValueError('post-install check failed')
            if name == 'ios-sdk':
                row['sdk'] = ios_cross.inspect_sdk(folder)
        except (OSError,ValueError,subprocess.SubprocessError) as e:
            row.update(state='failed',error=str(e))
        row['ms'] = round(1000*(time.monotonic()-before),1)
        return row
    if not unique:
        rows = []
    else:
        with ThreadPoolExecutor(max_workers=min(jobs, len(unique))) as pool:
            rows = list(pool.map(one, unique))
    return dict(seconds=round(time.monotonic()-start,4),components=rows,
                downloaded_bytes=sum(r['downloaded_bytes'] for r in rows),
                ok=all(r['state'] not in ('missing','failed') for r in rows))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['list','check','apply'])
    parser.add_argument('profile',choices=PROFILES,nargs='?',default='all')
    parser.add_argument('--only',nargs='+',choices=CATALOG)
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--strict',action='store_true',help='recompute full SHA256 for cached archives')
    parser.add_argument('--jobs',type=int,choices=range(1,5),default=2)
    parser.add_argument('--budget',type=float,help='maximum wall seconds for this deployment')
    parser.add_argument('--report',type=Path)
    args = parser.parse_args(argv)
    if args.action=='list':
        print(json.dumps(dict(profiles=PROFILES,components={k:v.target for k,v in CATALOG.items()}),indent=2))
        return 0
    selected = args.only if args.only is not None else PROFILES[args.profile]
    needs_linux = any(CATALOG[n].kind != 'external' for n in selected)
    if args.action=='apply' and needs_linux and (platform.system(),platform.machine())!=('Linux','x86_64'):
        parser.error('apply requires Linux x86_64')
    home = Path(os.getenv('TRIDOCK_HOME',Path.cwd()/'.tridock')).resolve()
    result = execute(home,selected,args.action=='apply',args.offline,args.jobs,args.strict)
    if args.budget is not None:
        result['budget_seconds']=args.budget
        result['within_budget']=result['seconds']<=args.budget
        result['ok'] &= result['within_budget']
    text = json.dumps(result,indent=2)
    if args.report:
        args.report.parent.mkdir(exist_ok=True,parents=True)
        args.report.write_text(text+'\n')
    print(text)
    return int(not result['ok'])


if __name__=='__main__':
    raise SystemExit(main())
