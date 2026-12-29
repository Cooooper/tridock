"""Zero-Xcode CocoaPods dependency & arm64-apple-ios link-graph resolver for Linux.

Parses Podfile.lock + CocoaPods Specs (podspec.json) + local/cached Pod trees
in pure Python stdlib (compatible with python3 -E -S) and emits deterministic
clang/swiftc/ld64.lld response files without running Ruby CocoaPods or xcodebuild.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from zipfile import ZipFile

if __package__:
    from .ios_cross import (
        _classify_framework_binary,
        _find_llvm_tool,
        compile_objc_objects,
        compile_swift_objects,
        ensure_vfs_overlay,
    )
else:
    from ios_cross import (
        _classify_framework_binary,
        _find_llvm_tool,
        compile_objc_objects,
        compile_swift_objects,
        ensure_vfs_overlay,
    )

# Legacy/pod-provided library names that must not be passed as raw -l flags to modern iOS SDKs
IGNORED_SYS_LIBS = {'stdc++', 'stdc++.6', 'ssl', 'crypto'}
# Deprecated frameworks that should be weak-linked or omitted when absent from SDK
DEPRECATED_SYS_FRAMEWORKS = {'AssetsLibrary', 'AddressBook', 'AddressBookUI', 'Twitter', 'OpenGLES', 'GLKit'}


def _extract_lock_section(text, header):
    m = re.search(rf'^{re.escape(header)}:\s*\n', text, re.M)
    if not m:
        return ''
    rest = text[m.end():]
    nxt = re.search(r'^[A-Z][A-Z _]+:\s*$', rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def parse_podfile_lock_full(lockfile):
    """Parse PODS, SPEC REPOS, EXTERNAL SOURCES, CHECKOUT OPTIONS, and SPEC CHECKSUMS."""
    text = Path(lockfile).read_text(encoding='utf-8', errors='replace')
    pods_sec = _extract_lock_section(text, 'PODS')
    pods = {}
    subspecs = {}
    for line in pods_sec.splitlines():
        m = re.match(r'^  - ([\w.+-]+)(?:/([^ (]+))? \(([\w.+-]+)\)', line)
        if not m:
            continue
        root_name, sub_name, ver = m.groups()
        pods[root_name] = ver
        if sub_name:
            subspecs.setdefault(root_name, set()).add(sub_name)

    spec_repos_sec = _extract_lock_section(text, 'SPEC REPOS')
    pod_spec_repo = {}
    repo_urls = []
    cur_repo = None
    for line in spec_repos_sec.splitlines():
        m_repo = re.match(r'^  (\S.*):\s*$', line)
        if m_repo and not line.startswith('    '):
            cur_repo = m_repo.group(1).strip().strip('"').strip("'")
            if cur_repo not in repo_urls:
                repo_urls.append(cur_repo)
            continue
        m_pod = re.match(r'^    - ([\w.+-]+)\s*$', line)
        if m_pod and cur_repo:
            pod_spec_repo[m_pod.group(1)] = cur_repo

    def _parse_nested_map(sec_text):
        out = {}
        cur = None
        for line in sec_text.splitlines():
            m_k = re.match(r'^  ([\w.+-]+):\s*$', line)
            if m_k and not line.startswith('    '):
                cur = m_k.group(1)
                out[cur] = {}
                continue
            m_kv = re.match(r'^    :?([\w-]+):\s*(.+?)\s*$', line)
            if m_kv and cur:
                out[cur][m_kv.group(1)] = m_kv.group(2).strip().strip('"').strip("'")
        return out

    external_sources = _parse_nested_map(_extract_lock_section(text, 'EXTERNAL SOURCES'))
    checkout_options = _parse_nested_map(_extract_lock_section(text, 'CHECKOUT OPTIONS'))
    checksums_sec = _extract_lock_section(text, 'SPEC CHECKSUMS')
    checksums = dict(re.findall(r'^  ([\w.+-]+): ([0-9a-f]{40})$', checksums_sec, re.M))

    return {
        'pods': pods,
        'subspecs': subspecs,
        'checksums': checksums,
        'pod_spec_repo': pod_spec_repo,
        'repo_urls': repo_urls,
        'external_sources': external_sources,
        'checkout_options': checkout_options,
    }


def parse_podfile_lock(lockfile):
    full = parse_podfile_lock_full(lockfile)
    return full['pods'], full['subspecs'], full['checksums']


def _http_download_bytes(url, timeout=30):
    req = urllib.request.Request(url, headers={'User-Agent': 'TriDock/0.3'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _http_download_file(url, dest_path, timeout=300):
    curl = shutil.which('curl')
    if curl:
        subprocess.run(
            [curl, '-fsSL', '--retry', '3', '--max-time', str(timeout), url, '-o', str(dest_path)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        return
    req = urllib.request.Request(url, headers={'User-Agent': 'TriDock/0.3'})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest_path, 'wb') as out:
        shutil.copyfileobj(resp, out)


def fetch_podspec_json_remote(name, version, repo_urls, specs_cache_dir):
    """Fetch and cache `<Name>.podspec.json` from CocoaPods HTTP CDN spec repos."""
    h = hashlib.md5(name.encode('utf-8')).hexdigest()
    cached = Path(specs_cache_dir) / h[0] / h[1] / h[2] / name / version / f'{name}.podspec.json'
    if cached.is_file():
        return cached

    tried = set()
    candidates = list(repo_urls)
    env_cdn = os.getenv('TRIDOCK_POD_SPEC_CDN', '').strip()
    if env_cdn:
        candidates.insert(0, env_cdn)
    if 'https://cdn.cocoapods.org/' not in candidates and 'https://cdn.cocoapods.org' not in candidates:
        candidates.append('https://cdn.cocoapods.org/')

    for base in candidates:
        b = str(base).strip().rstrip('/')
        if not b.startswith(('http://', 'https://')) or b in tried:
            continue
        tried.add(b)
        for rel in (
            f'Specs/{h[0]}/{h[1]}/{h[2]}/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/{urllib.parse.quote(name)}.podspec.json',
            f'Specs/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/{urllib.parse.quote(name)}.podspec.json',
        ):
            url = f'{b}/{rel}'
            try:
                raw = _http_download_bytes(url, timeout=20)
                json.loads(raw.decode('utf-8'))
                cached.parent.mkdir(parents=True, exist_ok=True)
                tmp = cached.with_suffix(f'.tmp.{os.getpid()}')
                tmp.write_bytes(raw)
                tmp.replace(cached)
                return cached
            except (urllib.error.URLError, OSError, ValueError):
                continue
    return None


def _extract_archive_into(archive_path, dest_dir, flatten=False):
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    name_low = str(archive_path).lower()
    if name_low.endswith('.zip') or ZipFile.is_zipfile(archive_path) if hasattr(ZipFile, 'is_zipfile') else False:
        with ZipFile(archive_path, 'r') as zf:
            zf.extractall(dest)
    else:
        try:
            with ZipFile(archive_path, 'r') as zf:
                zf.extractall(dest)
        except Exception:
            with tarfile.open(archive_path, 'r:*') as tf:
                tf.extractall(dest)

    # Unwrap single top-level directory when archive wraps all files in one folder
    # (unless that single folder is itself a .framework / .xcframework / .bundle)
    entries = [p for p in dest.iterdir() if p.name != '__MACOSX']
    if len(entries) == 1 and entries[0].is_dir() and not entries[0].name.endswith(('.framework', '.xcframework', '.bundle')):
        wrapper = entries[0]
        if flatten or not any((dest / p.name).exists() for p in wrapper.iterdir() if p.name != wrapper.name):
            for child in list(wrapper.iterdir()):
                shutil.move(str(child), str(dest / child.name))
            shutil.rmtree(wrapper, ignore_errors=True)
    macosx = dest / '__MACOSX'
    if macosx.is_dir():
        shutil.rmtree(macosx, ignore_errors=True)


def _git_clone_pod(git_url, dest_dir, tag=None, branch=None, commit=None):
    env = os.environ.copy()
    if __package__:
        from .git_env import configure
    else:
        from git_env import configure
    configure(env)
    cmd = ['git', 'clone', '--quiet']
    if commit:
        cmd += [git_url, str(dest_dir)]
        subprocess.run(cmd, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        subprocess.run(['git', '-C', str(dest_dir), 'checkout', '--quiet', commit],
                       env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    else:
        cmd += ['--depth', '1']
        ref = tag or branch
        if ref:
            cmd += ['--branch', ref]
        cmd += [git_url, str(dest_dir)]
        subprocess.run(cmd, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def fetch_pods_from_lock(lockfile, cache_dir, local_spec_repos=(), extra_cdn_urls=(),
                         jobs=8, only_pods=None):
    """Incrementally fetch missing or updated Pods from Podfile.lock on Pure Linux (zero Mac/Ruby)."""
    start = time.monotonic()
    lock_p = Path(lockfile).expanduser().resolve()
    full = parse_podfile_lock_full(lock_p)
    pods = full['pods']
    checksums = full['checksums']
    pod_spec_repo = full['pod_spec_repo']
    repo_urls = list(extra_cdn_urls) + full['repo_urls']
    external_sources = full['external_sources']
    checkout_options = full['checkout_options']

    cache = Path(cache_dir).expanduser().resolve()
    specs_cache = cache / '.specs'
    cache.mkdir(parents=True, exist_ok=True)
    specs_cache.mkdir(parents=True, exist_ok=True)

    target_names = sorted(pods.keys())
    if only_pods:
        allow = set(only_pods)
        target_names = [n for n in target_names if n in allow]

    def fetch_one(name):
        ver = pods[name]
        chk = checksums.get(name, '')
        ext = external_sources.get(name) or {}
        if 'path' in ext:
            local_p = (lock_p.parent / ext['path']).resolve()
            return {'name': name, 'version': ver, 'status': 'local-path', 'path': str(local_p)}

        pod_dir, mode = _select_pod_dir(name, ver, chk, cache, allow_nearest=False)
        if pod_dir is not None:
            return {'name': name, 'version': ver, 'status': 'cached', 'path': str(pod_dir)}

        key = chk[:5] if chk else 'cdn'
        dest_dir = cache / name / f'{ver}-{key}'
        dest_dir.parent.mkdir(parents=True, exist_ok=True)

        # Resolve podspec.json (local repos first, then HTTP CDN)
        spec_p = find_podspec_json(name, ver, list(local_spec_repos) + [specs_cache])
        if not spec_p:
            per_pod_repos = []
            if name in pod_spec_repo:
                per_pod_repos.append(pod_spec_repo[name])
            per_pod_repos.extend(repo_urls)
            spec_p = fetch_podspec_json_remote(name, ver, per_pod_repos, specs_cache)

        spec_data = json.loads(spec_p.read_text(encoding='utf-8', errors='replace')) if spec_p else {}
        src = spec_data.get('source') or {}
        co = checkout_options.get(name) or {}

        stage = Path(tempfile.mkdtemp(prefix=f'.{name}-', dir=dest_dir.parent))
        try:
            if src.get('http'):
                http_url = src['http']
                suffix = Path(urllib.parse.urlparse(http_url).path).suffix or '.zip'
                arc = stage / f'download{suffix}'
                _http_download_file(http_url, arc)
                unpacked = stage / 'unpacked'
                _extract_archive_into(arc, unpacked, flatten=bool(src.get('flatten')))
                arc.unlink(missing_ok=True)
                content_dir = unpacked
            elif co.get('git') or src.get('git') or ext.get('git'):
                git_url = co.get('git') or src.get('git') or ext.get('git')
                content_dir = stage / 'repo'
                _git_clone_pod(
                    git_url, content_dir,
                    tag=co.get('tag') or src.get('tag') or ext.get('tag'),
                    branch=co.get('branch') or src.get('branch') or ext.get('branch'),
                    commit=co.get('commit') or src.get('commit') or ext.get('commit'),
                )
            else:
                raise RuntimeError(f'No downloadable http/git source found in podspec for {name} ({ver})')

            if spec_data:
                (content_dir / '.tridock-podspec.json').write_text(
                    json.dumps(spec_data, ensure_ascii=False) + '\n', encoding='utf-8'
                )
            if dest_dir.exists():
                shutil.rmtree(dest_dir)
            shutil.move(str(content_dir), str(dest_dir))
            return {'name': name, 'version': ver, 'status': 'fetched', 'path': str(dest_dir)}
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    results = {'cached': 0, 'fetched': 0, 'local_path': 0, 'failed': [], 'fetched_pods': []}
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futs = {pool.submit(fetch_one, name): name for name in target_names}
        for fut in as_completed(futs):
            name = futs[fut]
            try:
                r = fut.result()
                st = r['status']
                if st == 'cached':
                    results['cached'] += 1
                elif st == 'fetched':
                    results['fetched'] += 1
                    results['fetched_pods'].append(f"{r['name']}@{r['version']}")
                elif st == 'local-path':
                    results['local_path'] += 1
            except Exception as exc:
                results['failed'].append({'name': name, 'version': pods.get(name), 'error': str(exc)})

    results['total'] = len(target_names)
    results['cache_dir'] = str(cache)
    results['ms'] = round((time.monotonic() - start) * 1000, 2)
    return results


def find_podspec_json(name, version, spec_repos):
    h = hashlib.md5(name.encode('utf-8')).hexdigest()
    for repo in spec_repos:
        r = Path(repo)
        for cand in (
            r / 'Specs' / name / version / f'{name}.podspec.json',
            r / 'Specs' / h[0] / h[1] / h[2] / name / version / f'{name}.podspec.json',
            r / h[0] / h[1] / h[2] / name / version / f'{name}.podspec.json',
            r / name / version / f'{name}.podspec.json',
        ):
            if cand.is_file():
                return cand
    return None


# Common Apple frameworks implicitly auto-linked by Clang modules / Swift imports in iOS apps
AUTOLINK_SYS_FRAMEWORKS = {
    'ARKit', 'AVFoundation', 'AVKit', 'Accelerate', 'ActivityKit', 'AdServices', 'AdSupport',
    'AppTrackingTransparency', 'AudioToolbox', 'AuthenticationServices', 'CFNetwork',
    'CallKit', 'Combine', 'Contacts', 'ContactsUI', 'CoreAudio', 'CoreBluetooth',
    'CoreData', 'CoreFoundation', 'CoreGraphics', 'CoreHaptics', 'CoreImage',
    'CoreLocation', 'CoreML', 'CoreMedia', 'CoreMotion', 'CoreNFC', 'CoreServices',
    'CoreSpotlight', 'CoreTelephony', 'CoreText', 'CoreVideo', 'CryptoKit',
    'DeviceCheck', 'EventKit', 'EventKitUI', 'ExternalAccessory', 'Foundation',
    'ImageIO', 'Intents', 'JavaScriptCore', 'LinkPresentation', 'LocalAuthentication',
    'MapKit', 'MediaPlayer', 'MessageUI', 'Metal', 'MetalKit', 'MetalPerformanceShaders',
    'MetricKit', 'MobileCoreServices', 'Network', 'OSLog', 'PassKit', 'Photos',
    'PhotosUI', 'PushKit', 'QuartzCore', 'QuickLook', 'ReplayKit', 'SafariServices',
    'Security', 'SpriteKit', 'StoreKit', 'SwiftUI', 'SystemConfiguration', 'UIKit',
    'UniformTypeIdentifiers', 'UserNotifications', 'VideoToolbox', 'Vision',
    'WebKit', 'WidgetKit',
}


def _as_list(val):
    if isinstance(val, str):
        return [val]
    if isinstance(val, list):
        return [x for x in val if isinstance(x, str)]
    return []


def _active_subspecs(spec_data, locked_subs):
    """Return list of active spec dicts (root + selected subspecs only)."""
    result = [spec_data]
    all_subs = spec_data.get('subspecs') or []
    if not all_subs:
        return result
    by_name = {}

    def index_subs(parent, prefix=''):
        for sub in parent.get('subspecs') or []:
            nm = sub.get('name')
            if not nm:
                continue
            full = f'{prefix}/{nm}' if prefix else nm
            by_name[full] = sub
            index_subs(sub, full)

    index_subs(spec_data)
    if locked_subs:
        chosen = set(locked_subs)
        # Also include parent subspecs if a nested subspec like A/B is selected
        for s in list(chosen):
            parts = s.split('/')
            for i in range(1, len(parts)):
                chosen.add('/'.join(parts[:i]))
        for full, sub in by_name.items():
            if full in chosen:
                result.append(sub)
        return result

    defaults = _as_list(spec_data.get('default_subspecs'))
    if defaults:
        for d in defaults:
            if d in by_name:
                result.append(by_name[d])
    else:
        # CocoaPods default: if no default_subspecs and root itself is requested, all subspecs are active
        result.extend(by_name.values())
    return result


def _collect_spec_info(spec_data, locked_subs, sys_fws, weak_fws, sys_libs, ldflags):
    """Collect flags, vendored artifact globs, source globs, and root resource globs ONLY from active subspecs."""
    vendored_fws = []
    vendored_libs = []
    source_globs = []
    resource_globs = []
    active = _active_subspecs(spec_data, locked_subs)

    def pull(obj):
        if not isinstance(obj, dict):
            return
        for key, target in (
            ('frameworks', sys_fws), ('framework', sys_fws),
            ('weak_frameworks', weak_fws), ('weak_framework', weak_fws),
            ('libraries', sys_libs), ('library', sys_libs),
        ):
            target.update(_as_list(obj.get(key)))
        vendored_fws.extend(_as_list(obj.get('vendored_frameworks')))
        vendored_libs.extend(_as_list(obj.get('vendored_libraries')))
        source_globs.extend(_as_list(obj.get('source_files')))
        resource_globs.extend(_as_list(obj.get('resources')))
        resource_globs.extend(_as_list(obj.get('resource')))
        for cfg_key in ('pod_target_xcconfig', 'user_target_xcconfig', 'xcconfig'):
            cfg = obj.get(cfg_key)
            if isinstance(cfg, dict):
                raw = cfg.get('OTHER_LDFLAGS', '')
                if isinstance(raw, str) and raw.strip():
                    ldflags.append(raw.strip())
        ios = obj.get('ios')
        if isinstance(ios, dict):
            pull(ios)

    for node in active:
        pull(node)
    return vendored_fws, vendored_libs, source_globs, resource_globs


def _expand_pod_globs(folder, patterns):
    """Expand CocoaPods glob patterns (including multiple {a,b} braces) relative to folder."""
    root = Path(folder)
    matched = []
    seen = set()
    for pat in patterns:
        # Iteratively expand all {a,b} brace expressions (e.g. Classes/{Core,UI}/**/*.{h,m})
        expanded = [pat]
        for _ in range(16):
            next_expanded = []
            changed = False
            for cur in expanded:
                m = re.search(r'\{([^{}]+)\}', cur)
                if m:
                    changed = True
                    for opt in m.group(1).split(','):
                        next_expanded.append(cur[:m.start()] + opt + cur[m.end():])
                else:
                    next_expanded.append(cur)
            expanded = next_expanded
            if not changed:
                break
        for ep in expanded:
            ep = ep.lstrip('/')
            if not ep:
                continue
            for hit in sorted(root.glob(ep)):
                rp = str(hit.resolve())
                if rp not in seen:
                    seen.add(rp)
                    matched.append(hit)
    return matched


def _select_pod_dir(name, version, checksum, cache_dir, allow_nearest=False):
    pod_root = Path(cache_dir) / name
    if not pod_root.is_dir():
        return None, 'missing'
    key = checksum[:5] if checksum else ''
    if key:
        exact = pod_root / f'{version}-{key}'
        if exact.is_dir():
            return exact, 'exact'
        if not allow_nearest:
            return None, 'checksum-mismatch'
    ver_matches = sorted(p for p in pod_root.iterdir() if p.is_dir() and p.name.startswith(version + '-'))
    if ver_matches:
        return ver_matches[-1], 'version-match'
    if allow_nearest:
        any_dirs = sorted(p for p in pod_root.iterdir() if p.is_dir())
        if any_dirs:
            return any_dirs[-1], 'nearest-fallback'
    return None, 'uncached'


def _find_case_insensitive_file(directory, filename):
    direct = directory / filename
    if direct.is_file():
        return direct
    target = filename.lower()
    try:
        for child in directory.iterdir():
            if child.name.lower() == target and child.is_file():
                return child
    except OSError:
        pass
    return None


def _resolve_vendored_item(item, static_fws, dynamic_fws, static_libs, framework_dirs, header_dirs):
    if item.is_dir() and item.suffix == '.xcframework':
        info_p = _find_case_insensitive_file(item, 'Info.plist')
        if info_p is not None:
            try:
                libs = plistlib.loads(info_p.read_bytes()).get('AvailableLibraries', [])
            except (OSError, ValueError, plistlib.InvalidFileException):
                libs = []
            for lib in libs:
                arches = lib.get('SupportedArchitectures') or []
                if (
                    lib.get('SupportedPlatform') == 'ios'
                    and not lib.get('SupportedPlatformVariant')
                    and (not arches or 'arm64' in arches)
                ):
                    sub = item / lib['LibraryIdentifier'] / lib['LibraryPath']
                    _resolve_vendored_item(sub, static_fws, dynamic_fws, static_libs, framework_dirs, header_dirs)
                    hdr_path = lib.get('HeadersPath')
                    if hdr_path:
                        hp = item / lib['LibraryIdentifier'] / hdr_path
                        if hp.is_dir():
                            header_dirs.add(str(hp.resolve()))
    elif item.is_dir() and item.suffix == '.framework':
        b = item / item.stem
        if b.is_file():
            framework_dirs.add(str(item.parent.resolve()))
            kind = _classify_framework_binary(b)
            if kind == 'dylib':
                dynamic_fws.append((item.stem, str(item.resolve())))
            else:
                static_fws.append((item.stem, str(b.resolve())))
            if (item / 'Headers').is_dir():
                header_dirs.add(str((item / 'Headers').resolve()))
    elif item.is_file() and item.suffix == '.a':
        resolved = str(item.resolve())
        if resolved not in static_libs:
            static_libs.append(resolved)


def _scan_pod_arm64_artifacts(folder, vendored_fws=None, vendored_libs=None, resource_globs=None):
    static_fws = []
    dynamic_fws = []
    static_libs = []
    header_dirs = set()
    framework_dirs = set()
    bundles = []
    resources = []
    sources = []

    if resource_globs:
        for item in _expand_pod_globs(folder, resource_globs):
            if item.is_dir() and item.suffix == '.bundle':
                bundles.append(str(item.resolve()))
            elif item.exists() and not item.name.endswith(('.xcassets', '.xib', '.storyboard', '.m', '.mm', '.h', '.c', '.swift')):
                resources.append(str(item.resolve()))

    if vendored_fws or vendored_libs:
        for item in _expand_pod_globs(folder, list(vendored_fws or []) + list(vendored_libs or [])):
            _resolve_vendored_item(item, static_fws, dynamic_fws, static_libs, framework_dirs, header_dirs)
        # Still collect top-level resource bundles
        for b in sorted(Path(folder).rglob('*.bundle')):
            if b.is_dir() and not list(b.rglob('*.xcframework')):
                bundles.append(str(b.resolve()))
        if static_fws or dynamic_fws or static_libs:
            return {
                'static_frameworks': static_fws,
                'dynamic_frameworks': dynamic_fws,
                'static_libs': static_libs,
                'framework_dirs': sorted(framework_dirs),
                'header_dirs': sorted(header_dirs),
                'bundles': sorted(set(bundles)),
                'resources': sorted(set(resources)),
                'sources': sources,
            }

    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames.sort()
        dp = Path(dirpath)
        for d in list(dirnames):
            child = dp / d
            if d.endswith('.xcframework') or d.endswith('.framework'):
                _resolve_vendored_item(child, static_fws, dynamic_fws, static_libs, framework_dirs, header_dirs)
                dirnames.remove(d)
            elif d.endswith('.bundle'):
                nested_xc = list(child.rglob('*.xcframework'))
                if not nested_xc:
                    bundles.append(str(child.resolve()))
                    dirnames.remove(d)
            elif d in ('Tests', 'UnitTests', 'Example', 'Demo', '.git'):
                dirnames.remove(d)

        for f in sorted(filenames):
            fp = dp / f
            if f.endswith('.a') and fp.is_file():
                resolved = str(fp.resolve())
                if resolved not in static_libs:
                    static_libs.append(resolved)
            elif f.endswith('.h'):
                header_dirs.add(str(dp.resolve()))
            elif f.endswith(('.m', '.mm', '.c', '.cc', '.cpp', '.swift')):
                sources.append(str(fp.resolve()))

    return {
        'static_frameworks': static_fws,
        'dynamic_frameworks': dynamic_fws,
        'static_libs': static_libs,
        'framework_dirs': sorted(framework_dirs),
        'header_dirs': sorted(header_dirs),
        'bundles': sorted(set(bundles)),
        'resources': sorted(set(resources)),
        'sources': sources,
    }


def build_link_plan(lockfile, cache_dir, spec_repos=(), sdk_path=None,
                    allow_nearest=False, exclude_pods=()):
    start = time.monotonic()
    full = parse_podfile_lock_full(lockfile)
    pods, subspecs, checksums = full['pods'], full['subspecs'], full['checksums']
    external_sources = full['external_sources']
    lock_parent = Path(lockfile).expanduser().resolve().parent
    excluded = set(exclude_pods)
    sdk = Path(sdk_path).resolve() if sdk_path else None
    all_spec_repos = list(spec_repos)
    cached_specs = Path(cache_dir) / '.specs'
    if cached_specs.is_dir():
        all_spec_repos.append(cached_specs)

    sys_fws = set(AUTOLINK_SYS_FRAMEWORKS)
    weak_fws = set()
    sys_libs = {'z', 'c++', 'sqlite3', 'xml2', 'iconv', 'icucore', 'bz2', 'resolv'}
    raw_ldflags = []

    match_counts = {'exact': 0, 'version-match': 0, 'nearest-fallback': 0, 'local-path': 0, 'uncached': 0, 'missing': 0}
    unresolved_pods = []
    fallback_pods = {}

    framework_dirs = set()
    header_dirs = set()
    static_fw_by_name = {}
    static_lib_binaries = []
    dynamic_frameworks = {}
    bundles = []
    resources = []
    source_pods = {}

    for name, ver in sorted(pods.items()):
        if name in excluded:
            continue
        ext = external_sources.get(name) or {}
        if 'path' in ext:
            pod_dir = (lock_parent / ext['path']).resolve()
            mode = 'local-path' if pod_dir.is_dir() else 'missing'
            if mode == 'missing':
                pod_dir = None
        else:
            pod_dir, mode = _select_pod_dir(name, ver, checksums.get(name, ''), cache_dir, allow_nearest)
        match_counts[mode] += 1
        if mode == 'nearest-fallback':
            fallback_pods[name] = {'locked': ver, 'used': pod_dir.name}
        if not pod_dir:
            unresolved_pods.append({'name': name, 'version': ver})
            continue

        spec_p = pod_dir / '.tridock-podspec.json'
        if not spec_p.is_file():
            spec_p = find_podspec_json(name, ver, all_spec_repos)
        vendored_fws = []
        vendored_libs = []
        resource_globs = []
        source_globs = None
        if spec_p and spec_p.is_file():
            try:
                vendored_fws, vendored_libs, source_globs, resource_globs = _collect_spec_info(
                    json.loads(spec_p.read_text(errors='replace')),
                    subspecs.get(name, set()),
                    sys_fws, weak_fws, sys_libs, raw_ldflags,
                )
            except (OSError, ValueError) as exc:
                raise ValueError(f"Invalid specification: {spec_p}") from exc
        art = _scan_pod_arm64_artifacts(
            pod_dir, vendored_fws=vendored_fws, vendored_libs=vendored_libs, resource_globs=resource_globs,
        )
        framework_dirs.update(art['framework_dirs'])
        header_dirs.update(art['header_dirs'])
        for fw_name, bin_p in art['static_frameworks']:
            prev = static_fw_by_name.get(fw_name)
            if prev is None or (name == fw_name and prev[0] != fw_name):
                static_fw_by_name[fw_name] = (name, bin_p)
        for fw_name, fw_p in art['dynamic_frameworks']:
            dynamic_frameworks[fw_name] = fw_p
        static_lib_binaries.extend(art['static_libs'])
        bundles.extend(art['bundles'])
        resources.extend(art['resources'])
        if source_globs is not None:
            spec = json.loads(spec_p.read_text())
            exclude = []
            for part in _active_subspecs(spec, subspecs.get(name, set())):
                for node in (part, part.get('ios') or {}):
                    exclude.extend(_as_list(node.get('exclude_files')))
            excluded_paths = {path.resolve() for path in _expand_pod_globs(pod_dir, exclude)}
            art['sources'] = sorted({str(src.resolve()) for item in _expand_pod_globs(pod_dir, source_globs)
                                     for src in (item.rglob('*') if item.is_dir() else [item])
                                     if src.is_file() and src.suffix in ('.m','.mm','.c','.cc','.cpp','.swift')
                                     and not any(ex in (src.resolve(), *src.resolve().parents) for ex in excluded_paths)})
        if art['sources']:
            source_pods[name] = art['sources']

    static_binaries = [bp for _, bp in static_fw_by_name.values()] + static_lib_binaries

    # Filter system frameworks against target SDK if provided
    final_sys_fws = []
    final_weak_fws = []
    skipped_sys_fws = []
    for fw in sorted(sys_fws):
        if fw in dynamic_frameworks:
            continue
        if sdk:
            exists = ((sdk / f'System/Library/Frameworks/{fw}.framework').is_dir()
                      or (sdk / f'System/Library/SubFrameworks/{fw}.framework').is_dir())
            if not exists:
                skipped_sys_fws.append(fw)
                continue
        if fw in DEPRECATED_SYS_FRAMEWORKS or fw in weak_fws:
            final_weak_fws.append(fw)
        else:
            final_sys_fws.append(fw)
    for fw in sorted(weak_fws - sys_fws):
        if fw in dynamic_frameworks:
            continue
        if sdk and not (sdk / f'System/Library/Frameworks/{fw}.framework').is_dir():
            continue
        final_weak_fws.append(fw)

    final_sys_libs = []
    for lib in sorted(sys_libs):
        norm = lib[3:] if lib.startswith('lib') else lib
        if norm in IGNORED_SYS_LIBS:
            continue
        if sdk and not any((sdk / 'usr/lib').glob(f'lib{norm}.*')):
            continue
        final_sys_libs.append(norm)

    return {
        'raw_ldflags': raw_ldflags,
        'roots': len(pods),
        'match_counts': match_counts,
        'unresolved_pods': unresolved_pods,
        'fallback_pods': fallback_pods,
        'static_binaries': sorted(set(static_binaries)),
        'dynamic_frameworks': dynamic_frameworks,
        'framework_dirs': sorted(framework_dirs),
        'header_dirs': sorted(header_dirs),
        'system_frameworks': final_sys_fws,
        'weak_frameworks': sorted(set(final_weak_fws)),
        'skipped_system_frameworks': skipped_sys_fws,
        'system_libraries': final_sys_libs,
        'bundles': sorted(set(bundles)),
        'resources': sorted(set(resources)),
        'source_only_pods': source_pods,
        'ms': round((time.monotonic() - start) * 1000, 2),
    }


def compile_source_pods(plan, sdk_path, out_dir, min_os='15.0', home=None):
    """Compile source-only Pods (ObjC/C/C++/Swift) on Pure Linux into cached arm64 static archives."""
    start = time.monotonic()
    src_pods = plan.get('source_only_pods') or {}
    if not src_pods:
        return {'compiled': {}, 'failed': [], 'ms': 0.0}
    ar_bin = _find_llvm_tool('llvm-ar') or shutil.which('ar')
    if not ar_bin:
        raise FileNotFoundError('llvm-ar or ar is required to archive compiled source pods')

    sdk = Path(sdk_path).resolve()
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    h = Path(home).resolve() if home else Path(os.getenv('TRIDOCK_HOME', Path.home() / '.tridock')).resolve()
    vfs = ensure_vfs_overlay(
        [sdk / 'usr/include', sdk / 'System/Library/Frameworks', *plan.get('header_dirs', ()), *plan.get('framework_dirs', ())],
        h / 'vfs/ios-pods.yaml',
    )

    compiled = {}
    failed = []
    for pod_name, files in sorted(src_pods.items()):
        pod_out = out / pod_name
        pod_out.mkdir(parents=True, exist_ok=True)
        swift_srcs = [f for f in files if f.endswith('.swift')]
        objc_srcs = [f for f in files if not f.endswith('.swift')]
        objs = []
        try:
            if objc_srcs:
                rep = compile_objc_objects(
                    objc_srcs, sdk, pod_out / 'objc', min_os=min_os,
                    include_dirs=plan.get('header_dirs', ()),
                    framework_dirs=plan.get('framework_dirs', ()),
                    vfs_overlay=vfs['path'], obj_cache_dir=h / 'obj-cache',
                )
                objs.extend(rep['objects'])
            if swift_srcs:
                rep = compile_swift_objects(
                    swift_srcs, sdk, pod_out / 'swift', module_name=re.sub(r'[^A-Za-z0-9_]', '_', pod_name),
                    min_os=min_os, include_dirs=plan.get('header_dirs', ()),
                    framework_dirs=plan.get('framework_dirs', ()),
                    vfs_overlay=vfs['path'], obj_cache_dir=h / 'obj-cache',
                    module_cache_dir=h / 'swift-module-cache',
                )
                objs.extend(rep['objects'])
            if objs:
                lib_a = out / f'lib{pod_name}.a'
                lib_a.unlink(missing_ok=True)
                subprocess.run([ar_bin, 'rcs', str(lib_a), *objs], check=True)
                compiled[pod_name] = str(lib_a)
        except Exception as exc:
            failed.append({'pod': pod_name, 'error': str(exc)})
    return {'compiled': compiled, 'failed': failed, 'ms': round((time.monotonic() - start) * 1000, 2)}


def _infer_framework_name(path_str):
    p = Path(path_str)
    if p.parent.suffix == '.framework':
        return p.parent.stem
    if p.name.startswith('lib') and p.suffix == '.a':
        return None
    base = p.name
    for suffix in ('.clean.o', '.arm64.a', '.sanitized.a'):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
    if '-' in base and p.suffix in ('.a', '.o'):
        base = base.rsplit('-', 1)[0]
    if '.' in base:
        base = base.split('.', 1)[0]
    return base or None


def stage_unified_frameworks(plan, staging_dir, overrides=None):
    """Stage all dynamic and static frameworks into a single `-F` directory.

    Linking via a single `-F <staging_dir>` + `-framework <Name>` (instead of
    passing hundreds of `-F` dirs plus raw file paths) solves two linker hazards:
    1. Prevents `LC_LINKER_OPTION` autolink entries from double-loading static
       `.o` frameworks that were already passed as positional file paths.
    2. Eliminates `O(N*M)` framework-directory stat scans, reducing full-app
       `ld64.lld` link time on Linux from minutes to seconds.
    """
    staging = Path(staging_dir).expanduser().resolve()
    if staging.exists():
        import shutil
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    ovr = {str(Path(k).resolve()): str(Path(v).resolve()) for k, v in (overrides or {}).items()}
    staged_names = set()
    dynamic_names = []
    static_fw_names = []
    plain_libs = []

    for fw_name, fw_dir in sorted(plan['dynamic_frameworks'].items()):
        dst = staging / f'{fw_name}.framework'
        if not dst.exists():
            os.symlink(Path(fw_dir).resolve(), dst)
        staged_names.add(fw_name)
        dynamic_names.append(fw_name)

    for raw_bin in plan['static_binaries']:
        resolved = ovr.get(str(Path(raw_bin).resolve()), str(Path(raw_bin).resolve()))
        fw_name = _infer_framework_name(raw_bin)
        if fw_name:
            if fw_name in staged_names:
                continue
            fw_dir = staging / f'{fw_name}.framework'
            fw_dir.mkdir(exist_ok=True)
            os.symlink(resolved, fw_dir / fw_name)
            staged_names.add(fw_name)
            static_fw_names.append(fw_name)
        else:
            plain_libs.append(resolved)

    return {
        'staging_dir': str(staging),
        'dynamic_frameworks': dynamic_names,
        'static_frameworks': static_fw_names,
        'plain_static_libs': plain_libs,
    }


def write_lld_response_file(plan, out_rsp, staging_dir=None, overrides=None):
    """Write an ld64.lld @response file for linking all arm64 pod binaries.

    Preserves CocoaPods xcconfig OTHER_LDFLAGS link ordering:
      1. `-ObjC` + `-F <staging_dir>`
      2. Pod static `.a` archives (`plain_static_libs`, i.e. `-l<PodLib>`)
      3. Pod & system frameworks (`-framework ...`, ordered by `framework_order` if provided)
      4. Weak frameworks (`-weak_framework ...`) + system libraries (`-l...`)
      5. Extra ldflags (`-u`, `-force_load`, etc.)

    Keeping Pod static `.a` libraries BEFORE Pod frameworks matches Xcode's
    `Pods-*.xcconfig` (`-l"Toast"` before `-framework "CommonUIKit"`), which is
    critical for Objective-C category load order (`__DATA,__objc_catlist`, where
    later-linked categories override earlier categories on selector collisions).
    """
    lines = ['-ObjC']
    if staging_dir:
        staged = stage_unified_frameworks(plan, staging_dir, overrides=overrides)
        lines += ['-F', staged['staging_dir']]
        # Pod static `.a` archives FIRST (matching CocoaPods `-l"..."` before `-framework "..."`)
        lines.extend(staged['plain_static_libs'])

        fw_order = {name: idx for idx, name in enumerate(plan.get('framework_order') or ())}
        if fw_order:
            ordered_pod_fws = sorted(
                staged['dynamic_frameworks'] + staged['static_frameworks'],
                key=lambda n: (0, fw_order[n]) if n in fw_order else (1, n),
            )
            for fw in ordered_pod_fws:
                lines += ['-framework', fw]
        else:
            for fw in staged['dynamic_frameworks']:
                lines += ['-framework', fw]
            for fw in sorted(staged['static_frameworks']):
                lines += ['-framework', fw]

        for fw in plan['system_frameworks']:
            lines += ['-framework', fw]
        for fw in plan['weak_frameworks']:
            lines += ['-weak_framework', fw]
        for lib in plan['system_libraries']:
            lines.append(f'-l{lib}')
    else:
        for d in plan['framework_dirs']:
            lines += ['-F', d]
        plain_a = [sb for sb in plan['static_binaries'] if not _infer_framework_name(sb)]
        fw_bins = [sb for sb in plan['static_binaries'] if _infer_framework_name(sb)]
        lines.extend(plain_a)
        for fw_name in sorted(plan['dynamic_frameworks']):
            lines += ['-framework', fw_name]
        lines.extend(fw_bins)
        for fw in plan['system_frameworks']:
            lines += ['-framework', fw]
        for fw in plan['weak_frameworks']:
            lines += ['-weak_framework', fw]
        for lib in plan['system_libraries']:
            lines.append(f'-l{lib}')
    for raw in plan.get('raw_ldflags', []):
        lines.extend(token for token in shlex.split(raw) if token not in ('$(inherited)', '${inherited}'))
    out = Path(out_rsp).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return str(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lockfile', type=Path)
    parser.add_argument('--cache', type=Path, default=Path.home() / 'Library/Caches/CocoaPods/Pods/Release')
    parser.add_argument('--specs-root', type=Path, default=Path.home() / '.cocoapods/repos')
    parser.add_argument('--sdk', type=Path, default=None)
    parser.add_argument('--allow-nearest', action='store_true')
    parser.add_argument('--out-json', type=Path, default=None)
    parser.add_argument('--out-rsp', type=Path, default=None)
    args = parser.parse_args(argv)
    spec_repos = [p for p in args.specs_root.iterdir() if p.is_dir()] if args.specs_root.is_dir() else []
    plan = build_link_plan(args.lockfile, args.cache, spec_repos, args.sdk, args.allow_nearest)
    incomplete = bool(plan['unresolved_pods'] or plan['fallback_pods'] or plan['skipped_system_frameworks'])
    if args.out_rsp and not incomplete:
        plan['response_file'] = write_lld_response_file(plan, args.out_rsp)
    summary = {
        'roots': plan['roots'],
        'match_counts': plan['match_counts'],
        'unresolved_count': len(plan['unresolved_pods']),
        'fallback_count': len(plan['fallback_pods']),
        'static_binary_count': len(plan['static_binaries']),
        'dynamic_framework_count': len(plan['dynamic_frameworks']),
        'system_frameworks': len(plan['system_frameworks']),
        'weak_frameworks': len(plan['weak_frameworks']),
        'system_libraries': plan['system_libraries'],
        'source_only_pods': sorted(plan['source_only_pods'].keys()),
        'bundles': len(plan['bundles']),
        'response_file': plan.get('response_file'),
        'ms': plan['ms'],
    }
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(plan, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    return int(incomplete)


if __name__ == '__main__':
    raise SystemExit(main())
