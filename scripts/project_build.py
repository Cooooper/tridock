#!/usr/bin/env python3
"""Unified real-project build driver for Android, HarmonyOS, and iOS on Linux.

Supported build paths, subject to project-specific phases and tool availability:
  - Android:   real `./gradlew <task>` (real Maven/Gradle dynamic dependency resolution)
  - HarmonyOS: real `ohpm install` + `hvigorw assembleApp|assembleHap|assembleHar`
  - iOS:       CocoaPods (`pod install|update` or custom pod_tool) -> Xcode pbxproj +
               Pods xcconfig/frameworks.sh/resources.sh resolution -> Linux cross-compile & link
"""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


import config as td_config
import products


def _home():
    return Path(os.getenv('TRIDOCK_HOME', Path.home() / '.tridock')).resolve()


def parse_kv_pairs(raw, label='pair'):
    """Parse KEY=VALUE strings or a dict into a validated string mapping."""
    if not raw:
        return {}
    out = {}
    if isinstance(raw, dict):
        items = raw.items()
    elif isinstance(raw, (list, tuple)):
        items = []
        for entry in raw:
            if not isinstance(entry, str) or '=' not in entry:
                raise ValueError(f'Expected KEY=VALUE for {label}, got: {entry!r}')
            k, v = entry.split('=', 1)
            items.append((k, v))
    else:
        raise ValueError(f'Expected dict or KEY=VALUE list for {label}')
    for k, v in items:
        ks = str(k).strip()
        if not ks or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', ks):
            raise ValueError(f'Invalid {label} key: {ks!r}')
        if isinstance(v, bool):
            out[ks] = 'true' if v else 'false'
        elif isinstance(v, (str, int, float)):
            out[ks] = str(v)
        else:
            raise ValueError(f'Invalid {label} value for {ks!r}: expected scalar')
    return out


def _merge_user_env(base_env, extra_env):
    parsed = parse_kv_pairs(extra_env, label='env')
    if not parsed:
        return {}
    for k, v in parsed.items():
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k):
            raise ValueError(f'Invalid environment variable name: {k!r}')
        base_env[k] = v
    return parsed


def validate_unset_env(raw):
    if not raw:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError('Expected string list for unset_env')
    out = []
    for item in raw:
        if not isinstance(item, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', item.strip()):
            raise ValueError(f'Invalid environment variable name in unset_env: {item!r}')
        out.append(item.strip())
    return out


def _apply_unset_env(proc_env, unset_env):
    keys = validate_unset_env(unset_env)
    for k in keys:
        proc_env.pop(k, None)
    return keys


ALLOWED_PRE_BUILD_RUNNERS = frozenset({'python3', 'python', 'bash', 'sh'})


def validate_pre_build_scripts(raw):
    """Validate declarative in-repo pre-build script invocations: [[runner, rel_script, ...args]]."""
    if not raw:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError('Expected array of script command arrays for pre_build_scripts')
    out = []
    for entry in raw:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2 or not all(isinstance(x, str) for x in entry):
            raise ValueError(f'pre_build_scripts entry must be [runner, rel_script, ...args], got: {entry!r}')
        runner = entry[0].strip()
        if runner not in ALLOWED_PRE_BUILD_RUNNERS:
            raise ValueError(f'Unsupported pre_build_scripts runner {runner!r} (allowed: {sorted(ALLOWED_PRE_BUILD_RUNNERS)})')
        rel = entry[1].strip()
        p = Path(rel)
        if not p.parts or p.parts[0].startswith('-') or p.is_absolute() or '..' in p.parts or any(part in ('', '.', '.git') for part in p.parts):
            raise ValueError(f'Unsafe relative pre_build script path: {rel!r}')
        out.append([runner, p.as_posix(), *[str(a) for a in entry[2:]]])
    return out


def _run_pre_build_scripts(proj, scripts, env, dry_run=False):
    proj = Path(proj).resolve()
    validated = validate_pre_build_scripts(scripts)
    records = []
    for cmd in validated:
        script_path = (proj / cmd[1]).resolve(strict=False)
        if not script_path.is_relative_to(proj) or script_path != proj / cmd[1]:
            raise ValueError(f'Pre-build script escapes project directory: {cmd[1]}')
        raw_path = proj / cmd[1]
        if raw_path.is_symlink():
            raise ValueError(f'Refusing to execute symlink pre-build script: {cmd[1]}')
        sha = None
        if raw_path.is_file():
            sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
        elif not dry_run:
            raise FileNotFoundError(f'Pre-build script not found: {raw_path}')
        expanded_cmd = [cmd[0], cmd[1], *[_expand_workspace_template(a, env) for a in cmd[2:]]]
        rec = {'action': 'pre_build_script', 'cmd': expanded_cmd, 'cwd': str(proj), 'script_sha256': sha}
        if not dry_run:
            subprocess.run(expanded_cmd, cwd=str(proj), env=env, check=True, stdout=sys.stderr)
        records.append(rec)
    return records


def validate_pre_build_fetch(raw):
    """Validate declarative pre-build resource fetch script configuration."""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError('pre_build_fetch must be a JSON object')
    allowed = {'script_url', 'expected_output', 'required', 'script_sha256', 'python', 'timeout'}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f'Unknown pre_build_fetch keys: {sorted(unknown)}')
    url = str(raw.get('script_url') or '').strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError(f'Invalid pre_build_fetch.script_url: {url!r}')
    expected = str(raw.get('expected_output') or '').strip()
    if expected:
        ep = Path(expected)
        if not ep.parts or ep.is_absolute() or '..' in ep.parts or any(part in ('', '.', '.git') for part in ep.parts):
            raise ValueError(f'Unsafe pre_build_fetch.expected_output: {expected!r}')
        expected = ep.as_posix()
    required = raw.get('required', True)
    if not isinstance(required, bool):
        raise ValueError('pre_build_fetch.required must be a boolean')
    sha = raw.get('script_sha256')
    if sha is not None:
        if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', sha.strip()):
            raise ValueError('pre_build_fetch.script_sha256 must be a 64-char hex sha256')
        sha = sha.strip().lower()
    if parsed.scheme != 'https' and not sha:
        raise ValueError('HTTP fetch scripts require script_sha256')
    py = str(raw.get('python') or 'python3').strip()
    if py not in ('python3', 'python'):
        raise ValueError(f'Unsupported pre_build_fetch.python runner: {py!r}')
    timeout = raw.get('timeout', 300)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ValueError('pre_build_fetch.timeout must be a positive integer')
    return {
        'script_url': url,
        'expected_output': expected,
        'required': required,
        'script_sha256': sha,
        'python': py,
        'timeout': timeout,
    }


def run_pre_build_fetch(proj, raw_cfg, env, dry_run=False):
    """Download and execute a declarative pre-build fetcher script and audit expected output."""
    proj = Path(proj).resolve()
    cfg = validate_pre_build_fetch(raw_cfg)
    if not cfg:
        return None
    rec = {
        'action': 'pre_build_fetch',
        'cmd': [cfg['python'], cfg['script_url']],
        'cwd': str(proj),
        'script_url': cfg['script_url'],
        'expected_output': cfg['expected_output'],
        'required': cfg['required'],
    }
    if str(env.get('ENABLE_INNER', 'true')).strip().lower() in ('0', 'false', 'no'):
        rec['skipped'] = 'ENABLE_INNER=false'
        return rec
    out_path = None
    previous = None
    if cfg['expected_output']:
        out_path = proj / cfg['expected_output']
        if out_path.resolve() != out_path or (out_path.exists() and not out_path.is_file()):
            raise ValueError('Expected a regular output file inside the project')
        if out_path.is_file():
            previous = products.fingerprint(out_path)
    if dry_run:
        return rec

    with urllib.request.urlopen(cfg['script_url'], timeout=60) as resp:
        if not cfg['script_sha256'] and urllib.parse.urlsplit(getattr(resp, 'url', cfg['script_url'])).scheme != 'https':
            raise ValueError('Refusing insecure fetch script redirect')
        payload = resp.read()
    if not payload or not payload.strip():
        raise RuntimeError(f"Downloaded empty pre_build_fetch script from {cfg['script_url']}")
    actual_sha = hashlib.sha256(payload).hexdigest()
    if cfg['script_sha256'] and actual_sha != cfg['script_sha256']:
        raise ValueError(f"pre_build_fetch script sha256 mismatch: expected {cfg['script_sha256']}, got {actual_sha}")
    rec['script_sha256'] = actual_sha

    with tempfile.NamedTemporaryFile(prefix='tridock-pre-fetch-', suffix='.py', delete=False) as tf:
        tf.write(payload)
        tmp_script = Path(tf.name)
    try:
        subprocess.run(
            [cfg['python'], str(tmp_script)],
            cwd=str(proj), env=env, check=True, stdout=sys.stderr, timeout=cfg['timeout'],
        )
    finally:
        tmp_script.unlink(missing_ok=True)

    if out_path is not None:
        if out_path.resolve() != out_path:
            raise ValueError('Expected a regular output file inside the project')
        if previous and out_path.is_file() and products.fingerprint(out_path) == previous:
            raise RuntimeError('Fetch script did not refresh expected output: ' + str(out_path))
        if out_path.is_file() and out_path.stat().st_size > 0:
            rec['verified_output'] = {
                'path': str(out_path),
                'bytes': out_path.stat().st_size,
                'sha256': products.digest(out_path),
            }
        elif cfg['required']:
            raise RuntimeError(
                f"pre_build_fetch completed but required output is missing or empty: {cfg['expected_output']}"
            )
        else:
            rec['verified_output'] = None
    return rec


MAX_WORKSPACE_FILE_BYTES = 65536
PRIVATE_KEY_RE = re.compile(r'BEGIN [A-Z0-9 ]*PRIVATE KEY')


def parse_workspace_files(raw):
    """Parse and validate declarative workspace context files (dict or PATH=CONTENT list)."""
    if not raw:
        return {}
    out = {}
    if isinstance(raw, dict):
        items = raw.items()
    elif isinstance(raw, (list, tuple)):
        items = []
        for entry in raw:
            if not isinstance(entry, str) or '=' not in entry:
                raise ValueError(f'Expected PATH=CONTENT for workspace_files, got: {entry!r}')
            k, v = entry.split('=', 1)
            items.append((k, v))
    else:
        raise ValueError('Expected dict or PATH=CONTENT list for workspace_files')

    for rel, content in items:
        if not isinstance(rel, str) or not rel.strip():
            raise ValueError(f'Invalid workspace file path: {rel!r}')
        rel_str = rel.strip()
        p = Path(rel_str)
        if not p.parts or p.is_absolute() or '..' in p.parts or any(part in ('', '.', '.git') for part in p.parts):
            raise ValueError(f'Unsafe relative workspace file path: {rel_str!r}')
        if not isinstance(content, str):
            raise ValueError(f'Workspace file content for {rel_str!r} must be a string')
        if len(content.encode('utf-8')) > MAX_WORKSPACE_FILE_BYTES:
            raise ValueError(f'Workspace file {rel_str!r} exceeds {MAX_WORKSPACE_FILE_BYTES} bytes')
        if PRIVATE_KEY_RE.search(content):
            raise ValueError(f'Workspace file {rel_str!r} must not contain private keys')
        out[p.as_posix()] = content
    return out


def _expand_workspace_template(text, variables):
    """Expand ${VAR} and ${VAR:-default} templates (supporting single-level nested defaults)."""
    def _lookup(expr):
        key = expr.split(':-', 1)[0].strip()
        if td_config.SECRET_KEY_RE.search(key) and not key.upper().endswith(('_FILE', '_ENV')):
            raise ValueError(f'Secret variable {key} cannot be expanded into build records')
        if ':-' in expr:
            name, default = expr.split(':-', 1)
            val = variables.get(name.strip(), '')
            if val:
                return str(val)
            return _expand_workspace_template(default, variables)
        return str(variables.get(expr.strip(), ''))

    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i:i + 2] == '${':
            depth = 1
            j = i + 2
            while j < n and depth > 0:
                if text[j:j + 2] == '${':
                    depth += 1
                    j += 2
                    continue
                if text[j] == '}':
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if depth == 0:
                out.append(_lookup(text[i + 2:j]))
                i = j + 1
                continue
        out.append(text[i])
        i += 1
    return ''.join(out)


def render_workspace_files(raw_files, variables):
    parsed = parse_workspace_files(raw_files)
    return parse_workspace_files({rel: _expand_workspace_template(content, variables) for rel, content in parsed.items()})


def _replace_file(path, data, mode):
    # Do not truncate hard-linked originals or follow a symlink left by a hook.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode & 0o777)
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


def _restore_files(backups, created_dirs):
    errors = []
    for target, prev_bytes, prev_mode in reversed(backups):
        try:
            if target.parent.resolve() != target.parent:
                raise ValueError('Workspace directory replaced with symlink')
            if prev_bytes is None:
                target.unlink(missing_ok=True)
            else:
                _replace_file(target, prev_bytes, prev_mode)
        except (ValueError, OSError) as exc:
            errors.append(f'{target}: {exc}')
    for folder in reversed(created_dirs):
        if folder.parent.resolve() == folder.parent:
            try:
                folder.rmdir()
            except OSError:
                pass  # Retain directories populated by the build.
    if errors:
        raise RuntimeError('Could not restore build files: ' + ', '.join(errors))


@contextmanager
def staged_workspace_files(project_dir, rendered_files, dry_run=False):
    """Temporarily stage declarative build-context files inside project_dir and restore on exit."""
    rendered_files = parse_workspace_files(rendered_files)
    if not rendered_files or dry_run:
        yield sorted(rendered_files)
        return
    proj = Path(project_dir).resolve()
    backups = []
    created_dirs = []
    try:
        for rel, content in rendered_files.items():
            target = proj / rel
            # Walk components to ensure no symlink traversal inside project_dir
            cur = proj
            for part in Path(rel).parts[:-1]:
                cur = cur / part
                if cur.is_symlink():
                    raise ValueError(f'Refusing to traverse symlink directory: {cur}')
                if not cur.exists():
                    cur.mkdir(mode=0o755)
                    created_dirs.append(cur)
            if target.is_symlink():
                raise ValueError(f'Refusing to overwrite symlink workspace file: {target}')
            if target.exists() and not target.is_file():
                raise ValueError(f'Workspace file target exists and is not a regular file: {target}')
            if not target.resolve(strict=False).is_relative_to(proj):
                raise ValueError(f'Workspace file escapes project directory: {rel}')
            if target.is_file():
                backups.append((target, target.read_bytes(), target.stat().st_mode))
            else:
                backups.append((target, None, None))
            _replace_file(target, content.encode(), backups[-1][2] or 0o600)
        yield sorted(rendered_files)
    finally:
        _restore_files(backups, created_dirs)


def _run_or_plan(cmd, cwd, env, dry_run=False):
    rec = {'cmd': [str(c) for c in cmd], 'cwd': str(cwd)}
    if dry_run:
        return rec
    subprocess.run([str(c) for c in cmd], cwd=str(cwd), env=env, check=True, stdout=sys.stderr)
    return rec


def _detect_android_java_home_override(proj, proc_env, sys_props):
    """Auto-override stale org.gradle.java.home in gradle.properties with a valid host JDK."""
    if 'org.gradle.java.home' in sys_props:
        return None
    gp = Path(proj) / 'gradle.properties'
    if not gp.is_file():
        return None
    configured_home = None
    jvmargs = ''
    try:
        for raw_line in gp.read_text(encoding='utf-8', errors='replace').splitlines():
            line = raw_line.strip()
            if not line or line.startswith(('#', '!')):
                continue
            if '=' in line:
                k, v = line.split('=', 1)
                k, v = k.strip(), v.strip()
                if k == 'org.gradle.java.home':
                    configured_home = v
                elif k == 'org.gradle.jvmargs':
                    jvmargs = v
    except OSError:
        return None
    if not configured_home or Path(configured_home).is_dir():
        return None

    prefer_jdk11 = (
        bool(re.search(r'(?:jdk|java)[-_.]?11\b', configured_home, re.IGNORECASE))
        or 'MaxPermSize' in jvmargs
    )
    candidates = []
    if prefer_jdk11:
        if proc_env.get('TRIDOCK_JAVA11_HOME'):
            candidates.append(Path(proc_env['TRIDOCK_JAVA11_HOME']))
        for base in (
            Path('/usr/lib/jvm/java-11-openjdk-amd64'),
            Path('/usr/lib/jvm/java-11-openjdk-arm64'),
            Path('/usr/lib/jvm/java-11-openjdk'),
        ):
            candidates.append(base)
        jvm_root = Path('/usr/lib/jvm')
        if jvm_root.is_dir():
            for p in sorted(jvm_root.glob('*11*')):
                if p.is_dir() and p not in candidates:
                    candidates.append(p)
    if proc_env.get('JAVA_HOME'):
        candidates.append(Path(proc_env['JAVA_HOME']))
    java_bin = shutil.which('java', path=proc_env.get('PATH'))
    if java_bin:
        jb = Path(java_bin).resolve()
        if jb.parent.name == 'bin':
            candidates.append(jb.parent.parent)
    for cand in candidates:
        if cand.is_dir() and (cand / 'bin' / 'java').is_file():
            return str(cand)
    return None


@contextmanager
def _staged_harmony_rc(home_dir, ohpm_reg=None, ohpm_args=(), npm_reg=None, dry_run=False):
    """Transactionally ensure ~/.ohpm/.ohpmrc and ~/.npmrc match configured registries for hvigorw."""
    if dry_run or not (ohpm_reg or npm_reg):
        yield
        return
    home_path = Path(home_dir).resolve()
    backups = []
    created_dirs = []

    def _stage_file(target, desired_text):
        parent = target.parent
        if parent.is_symlink() or target.is_symlink():
            raise ValueError(f'Refusing to replace linked registry config: {target}')
        if not parent.exists():
            parent.mkdir(parents=True, exist_ok=True)
            created_dirs.append(parent)
        prev = target.read_bytes() if target.is_file() else None
        prev_mode = target.stat().st_mode if target.is_file() else None
        if prev is not None and prev.decode('utf-8', errors='replace') == desired_text:
            return
        backups.append((target, prev, prev_mode))
        _replace_file(target, desired_text.encode(), 0o600)

    home_path.mkdir(parents=True, exist_ok=True)
    lock = os.open(home_path, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if ohpm_reg:
            strict_false = False
            args_list = [str(a) for a in ohpm_args]
            for idx, arg in enumerate(args_list):
                if arg == '--strict_ssl=false':
                    strict_false = True
                elif arg == '--strict_ssl' and idx + 1 < len(args_list) and args_list[idx + 1].lower() == 'false':
                    strict_false = True
            ohpmrc = home_path / '.ohpm' / '.ohpmrc'
            lines = []
            if ohpmrc.is_file() and not ohpmrc.is_symlink():
                for ln in ohpmrc.read_text(encoding='utf-8', errors='replace').splitlines():
                    key = ln.split('=', 1)[0].strip() if '=' in ln else ''
                    if key in ('registry', 'strict_ssl'):
                        continue
                    lines.append(ln)
            lines.append(f'registry={ohpm_reg}')
            if strict_false:
                lines.append('strict_ssl=false')
            _stage_file(ohpmrc, '\n'.join(lines).rstrip('\n') + '\n')

        if npm_reg:
            npmrc = home_path / '.npmrc'
            lines = []
            if npmrc.is_file() and not npmrc.is_symlink():
                for ln in npmrc.read_text(encoding='utf-8', errors='replace').splitlines():
                    key = ln.split('=', 1)[0].strip() if '=' in ln else ''
                    if key == 'registry':
                        continue
                    lines.append(ln)
            lines.insert(0, f'registry={npm_reg}')
            _stage_file(npmrc, '\n'.join(lines).rstrip('\n') + '\n')

        yield
    finally:
        try:
            _restore_files(backups, created_dirs)
        finally:
            os.close(lock)


@contextmanager
def _fresh_outputs(project, paths):
    """Keep previous products outside build/ while forcing a fresh package."""
    originals = products.snapshot(paths)
    if not originals:
        yield
        return
    backup_dir = Path(tempfile.mkdtemp(prefix='.tridock-previous-', dir=project))
    saved = {}
    success = False
    try:
        for path in originals:
            backup = backup_dir / str(len(saved))
            path.replace(backup)
            saved[path] = backup
        yield
        success = True
    finally:
        for path, backup in saved.items():
            if path.parent.resolve() != path.parent:
                raise ValueError(f'Output directory changed. Original retained at {backup}')
            if success and path.is_file() and not path.is_symlink():
                backup.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                backup.replace(path)
        backup_dir.rmdir()


def build_android_project(project_dir, task=':app:assembleDebug', module=None, gradle_args=(),
                          gradle_properties=None, gradle_sys_props=None, env=None,
                          unset_env=(), workspace_files=None, pre_build_scripts=(),
                          pre_build_fetch=None, dry_run=False):
    proj = Path(project_dir).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f'Android project directory not found: {proj}')
    if not any((proj / f).is_file() for f in ('settings.gradle', 'settings.gradle.kts', 'build.gradle', 'build.gradle.kts')):
        raise ValueError(f'Not a Gradle Android project (missing build.gradle/settings.gradle): {proj}')

    home = _home()
    proc_env = os.environ.copy()
    proc_env.setdefault('ANDROID_HOME', str(home / 'android'))
    proc_env.setdefault('ANDROID_SDK_ROOT', proc_env['ANDROID_HOME'])
    extra_env = _merge_user_env(proc_env, env)
    unset_keys = _apply_unset_env(proc_env, unset_env)
    props = parse_kv_pairs(gradle_properties, label='gradle_properties')
    sys_props = parse_kv_pairs(gradle_sys_props, label='gradle_sys_props')
    auto_java_home = _detect_android_java_home_override(proj, proc_env, sys_props)
    if auto_java_home:
        sys_props['org.gradle.java.home'] = auto_java_home

    gradlew = proj / 'gradlew'
    if gradlew.is_file():
        gradle_bin = str(gradlew)
    else:
        cands = sorted((home).glob('gradle-*/bin/gradle'), reverse=True)
        gradle_bin = str(cands[0]) if cands else 'gradle'

    # Support standard assemble<Variant>, custom <prefix>Assemble<Variant>, and bundle<Variant> tasks.
    match = re.fullmatch(
        r':?((?:[A-Za-z0-9_.-]+:)*)(?:[a-z][A-Za-z0-9_]*Assemble|assemble|bundle)([A-Z][A-Za-z0-9_]*)',
        task,
    )
    if not match:
        raise ValueError('Expected a Gradle build task ending in <Variant> (e.g. assembleDebug, middlewareAssembleRelease, bundleRelease)')
    raw_mod = match[1].rstrip(':')
    parts = raw_mod.split(':') if raw_mod else []
    if not parts and module:
        mod_clean = str(module).strip().strip(':')
        if not mod_clean or not re.fullmatch(r'[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)*', mod_clean):
            raise ValueError(f'Invalid Android module selector: {module!r}')
        parts = mod_clean.split(':')
    if any(m in ('.', '..') for m in parts):
        raise ValueError('Invalid module')
    variant = match[2].lower()
    want_suffixes = ('.aab',) if re.search(r'(?:^|:)bundle[A-Z]', task) else ('.apk', '.aar')

    def _output_roots():
        if parts:
            return [proj.joinpath(*parts, 'build', 'outputs')]
        roots = []
        root_out = proj / 'build' / 'outputs'
        if root_out.is_dir():
            roots.append(root_out)
        for cand in sorted(proj.glob('**/build/outputs')):
            try:
                resolved = cand.resolve()
                rel_parts = resolved.relative_to(proj).parts
            except ValueError:
                continue
            if not cand.is_dir() or 'buildSrc' in rel_parts or '.gradle' in rel_parts:
                continue
            if cand not in roots:
                roots.append(cand)
        return roots

    def candidates():
        for output in _output_roots():
            if output.resolve() != output:
                raise ValueError('Refusing linked Android output directory')
            for path in output.glob('**/*'):
                if path.suffix not in want_suffixes or path.resolve() != path:
                    continue
                dirs = path.relative_to(output).parts[1:-1]
                if (''.join(dirs).lower() == variant or
                        path.stem.lower().replace('-', '').endswith(variant) and path.suffix in ('.aar', '.aab')):
                    yield path

    rerun = proc_env.get('TRIDOCK_GRADLE_RERUN', '1').strip().lower() not in ('0', 'false', 'no')
    cmd = [gradle_bin, '--no-daemon', '--stacktrace']
    if rerun:
        cmd.append('--rerun-tasks')
    for k, v in sys_props.items():
        cmd.append(f'-D{k}={v}')
    for k, v in props.items():
        cmd.append(f'-P{k}={v}')
    cmd.extend([task, *gradle_args])
    rendered_ws = render_workspace_files(workspace_files, proc_env)
    steps = []
    with staged_workspace_files(proj, rendered_ws, dry_run=dry_run):
        fetch_step = run_pre_build_fetch(proj, pre_build_fetch, proc_env, dry_run=dry_run)
        if fetch_step:
            steps.append(fetch_step)
        steps.extend(_run_pre_build_scripts(proj, pre_build_scripts, proc_env, dry_run=dry_run))
        before = products.snapshot(candidates()) if rerun and not dry_run else {}
        with _fresh_outputs(proj, candidates() if not rerun and not dry_run else ()):
            steps.append(_run_or_plan(cmd, proj, proc_env, dry_run=dry_run))
            verified = [] if dry_run else products.collect(candidates(), before, task)

    return {
        'platform': 'android',
        'project': str(proj),
        'task': task,
        'gradle_properties': props,
        'gradle_sys_props': sys_props,
        'env_keys': sorted(extra_env),
        'unset_env': unset_keys,
        'workspace_files': rendered_ws,
        'pre_build_fetch': fetch_step,
        'dry_run': dry_run,
        'steps': steps,
        'artifacts': [row['path'] for row in verified],
        'products': verified,
    }


def build_harmony_project(project_dir, mode='debug', product='default',
                          target='app', module=None, registry=None, npm_registry=None,
                          ohpm_args=(), hvigor_sync=False,
                          hvigor_args=(), hvigor_props=None, env=None,
                          unset_env=(), workspace_files=None, pre_build_scripts=(),
                          pre_build_fetch=None, dry_run=False):
    proj = Path(project_dir).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f'HarmonyOS project directory not found: {proj}')
    if not (proj / 'build-profile.json5').is_file() and not (proj / 'oh-package.json5').is_file():
        raise ValueError(f'Not a HarmonyOS project (missing build-profile.json5/oh-package.json5): {proj}')
    if not isinstance(mode, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', mode):
        raise ValueError(f'Invalid Harmony build mode: {mode!r}')

    home = _home()
    clt = home / 'harmony/command-line-tools'
    proc_env = os.environ.copy()
    proc_env.setdefault('DEVECO_SDK_HOME', str(clt / 'sdk'))
    proc_env.setdefault('HOS_SDK_HOME', proc_env['DEVECO_SDK_HOME'])
    proc_env.setdefault('NODE_HOME', str(clt / 'tool/node'))
    proc_env.setdefault('NODE_OPTIONS', '--max-old-space-size=9216')
    proc_env['PATH'] = os.pathsep.join(str(p) for p in (
        Path(proc_env['NODE_HOME']) / 'bin', clt / 'bin', clt / 'hvigor/bin',
        clt / 'ohpm/bin', proc_env.get('PATH', ''),
    ))
    extra_env = _merge_user_env(proc_env, env)
    unset_keys = _apply_unset_env(proc_env, unset_env)
    props = parse_kv_pairs(hvigor_props, label='hvigor_props')

    ohpm_reg = registry or proc_env.get(
        'TRIDOCK_OHPM_REGISTRY',
        'https://ohpm.openharmony.cn/ohpm/',
    )
    effective_npm_reg = npm_registry or proc_env.get('TRIDOCK_NPM_REGISTRY') or None
    if effective_npm_reg:
        proc_env['npm_config_registry'] = effective_npm_reg
    steps = []
    rendered_ws = render_workspace_files(workspace_files, proc_env)
    rc_home = Path(proc_env.get('HOME', str(Path.home())))
    with staged_workspace_files(proj, rendered_ws, dry_run=dry_run), _staged_harmony_rc(
        rc_home,
        ohpm_reg=ohpm_reg if (registry or proc_env.get('TRIDOCK_OHPM_REGISTRY')) else None,
        ohpm_args=ohpm_args,
        npm_reg=effective_npm_reg,
        dry_run=dry_run,
    ):
        fetch_step = run_pre_build_fetch(proj, pre_build_fetch, proc_env, dry_run=dry_run)
        if fetch_step:
            steps.append(fetch_step)
        if hvigor_sync:
            steps.append(_run_or_plan(['hvigorw', '--no-daemon', '-s'], proj, proc_env, dry_run=dry_run))
        ohpm_cmd = ['ohpm', 'install', *ohpm_args, '--registry', ohpm_reg]
        steps.append(_run_or_plan(ohpm_cmd, proj, proc_env, dry_run=dry_run))
        steps.extend(_run_pre_build_scripts(proj, pre_build_scripts, proc_env, dry_run=dry_run))
        if hvigor_sync:
            steps.append(_run_or_plan(['hvigorw', '--no-daemon', '-s'], proj, proc_env, dry_run=dry_run))

        if target == 'har':
            if not module:
                raise ValueError('--module is required when --target har')
            hv_cmd = ['hvigorw', '--no-daemon', 'assembleHar', '--mode', 'module',
                      '-p', f'module={module}@{product}', '-p', f'buildMode={mode}', '--stacktrace']
        elif target == 'hsp':
            if not module:
                raise ValueError('--module is required when --target hsp')
            hv_cmd = ['hvigorw', '--no-daemon', 'assembleHsp', '--mode', 'module',
                      '-p', f'module={module}@{product}', '-p', f'buildMode={mode}', '--stacktrace']
        elif target == 'hap':
            mod_spec = f'{module or "entry"}@{product}'
            hv_cmd = ['hvigorw', '--no-daemon', 'assembleHap', '--mode', 'module',
                      '-p', f'module={mod_spec}', '-p', f'buildMode={mode}', '--stacktrace']
        else:
            hv_cmd = ['hvigorw', '--no-daemon', 'assembleApp', '--mode', 'project',
                      '-p', f'product={product}', '-p', f'buildMode={mode}', '--stacktrace']
        for k, v in props.items():
            hv_cmd.extend(['-p', f'{k}={v}'])
        hv_cmd.extend(hvigor_args)
        if target not in ('app', 'hap', 'har', 'hsp') or any(
                not re.fullmatch(r'[a-zA-Z0-9_-][a-zA-Z0-9_.-]*', part)
                for part in (product, module or 'entry')):
            raise ValueError('Invalid Harmony target, module or product')
        build = (proj if target == 'app' else proj / (module or 'entry')) / 'build'
        roots = [build / 'outputs' / product]
        if target != 'app':
            roots.append(build / product / 'outputs' / product)
        def candidates():
            return (p for output in roots for p in output.rglob('*.' + target)
                    if p.resolve() == p)
        with _fresh_outputs(proj, candidates() if not dry_run else ()):
            steps.append(_run_or_plan(hv_cmd, proj, proc_env, dry_run=dry_run))
            verified = [] if dry_run else products.collect(candidates(), {}, target)
            if target in ('hap', 'hsp') and any(row['module'] != (module or 'entry') for row in verified):
                raise ValueError(f'{target.upper()} module does not match requested target')
        if len(verified) > 1:
            # hvigor emits paired <stem>-unsigned.<ext> and <stem>-signed.<ext> when project signingConfigs
            # are configured; keep the signed artifact and drop only its paired unsigned twin.
            signed_keys = {
                (Path(r['path']).parent, Path(r['path']).stem[:-7], Path(r['path']).suffix)
                for r in verified
                if Path(r['path']).stem.endswith('-signed')
            }
            filtered = [
                r for r in verified
                if not (
                    Path(r['path']).stem.endswith('-unsigned')
                    and (Path(r['path']).parent, Path(r['path']).stem[:-9], Path(r['path']).suffix) in signed_keys
                )
            ]
            if filtered:
                verified = filtered

    return {
        'platform': 'harmony',
        'project': str(proj),
        'mode': mode,
        'product': product,
        'target': target,
        'ohpm_args': list(ohpm_args),
        'hvigor_sync': bool(hvigor_sync),
        'hvigor_props': props,
        'env_keys': sorted(extra_env),
        'unset_env': unset_keys,
        'workspace_files': rendered_ws,
        'pre_build_fetch': fetch_step,
        'dry_run': dry_run,
        'steps': steps,
        'artifacts': [row['path'] for row in verified],
        'products': verified,
    }


def _find_xcodeproj(proj_dir):
    projs = sorted(p for p in Path(proj_dir).glob('*.xcodeproj') if p.is_dir())
    if not projs:
        raise FileNotFoundError(f'No *.xcodeproj found in {proj_dir}')
    if len(projs) != 1:
        raise ValueError('Expected a single root project')
    return projs[0]


@contextmanager
def _ios_environment(env):
    """Scope in-process compiler tool lookup to the same environment used for planning."""
    changed = {k for k in os.environ.keys() | env.keys() if os.environ.get(k) != env.get(k)}
    previous = {k: os.environ.get(k) for k in changed}

    def apply(values):
        for key in changed:
            if values.get(key) is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = values[key]

    try:
        apply(env)
        yield
    finally:
        apply(previous)


def build_ios_project(project_dir, configuration='Debug', target=None,
                      pod_mode='install', release_type=None, fast_mode=True,
                      pod_args=(), build_settings=None, xcconfig_files=(), env=None,
                      unset_env=(), workspace_files=None, pre_build_scripts=(),
                      pre_build_fetch=None,
                      custom_bundle_id=None, custom_display_name=None,
                      strip_framework_headers=True, strip_symbols=None,
                      out=None, dry_run=False, keep_going=False, link_only=False, xcodeproj=None, pod_tool='auto'):
    proj = Path(project_dir).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f'iOS project directory not found: {proj}')
    if xcodeproj is None:
        xcodeproj = _find_xcodeproj(proj)
    else:
        xcodeproj = (proj / xcodeproj).resolve()
        if xcodeproj.parent != proj or xcodeproj.suffix != '.xcodeproj' or not (xcodeproj/'project.pbxproj').is_file():
            raise ValueError('Expected an existing root .xcodeproj')

    proc_env = os.environ.copy()
    proc_env.setdefault('TRIDOCK_HOME', str(_home()))
    extra_env = _merge_user_env(proc_env, env)
    unset_keys = _apply_unset_env(proc_env, unset_env)
    effective_release_type = (
        release_type
        or extra_env.get('RELEASE_TYPE')
        or ('release' if configuration.lower() == 'release' else 'debug')
    )
    proc_env['RELEASE_TYPE'] = effective_release_type

    steps = []
    podfile = proj / 'Podfile'
    if podfile.is_file() and pod_mode == 'skip':
        raise ValueError('Podfile requires pod install or update')
    import ios_cross
    from ios_project_config import parse_build_settings_override, resolve_ios_project_config
    sdk = ios_cross.resolve_sdk_path(env=proc_env)
    sdk_info = ios_cross.inspect_sdk(sdk, proc_env)
    # Planning without an SDK is supported. An explicit selection is a contract.
    if not sdk_info['ready'] and (not dry_run or proc_env.get('TRIDOCK_IOS_SDK') or proc_env.get('TRIDOCK_IOS_SDK_VERSION')):
        raise ValueError(f"Invalid iPhoneOS SDK at {sdk}: {sdk_info['missing']}")
    sdk_name = 'iphoneos' + (sdk_info['version'] or '')

    parsed_settings = parse_build_settings_override(build_settings)
    effective_settings = dict(parsed_settings)
    if custom_bundle_id:
        effective_settings['PRODUCT_BUNDLE_IDENTIFIER'] = str(custom_bundle_id)
    if custom_display_name:
        effective_settings['INFOPLIST_KEY_CFBundleDisplayName'] = str(custom_display_name)
    xcconfig_list = tuple(xcconfig_files or ())

    def settings():
        cfg = resolve_ios_project_config(
            xcodeproj, configuration, target, sdk_name=sdk_name,
            xcconfig_files=xcconfig_list, build_settings=effective_settings or None,
        )
        if sdk_info['ready']:
            ios_cross.check_deployment(sdk_info['version'], cfg['deployment_target'], cfg['sdkroot'])
        return cfg

    resolved = settings()
    tpl_vars = dict(proc_env)
    tpl_vars.setdefault('MARKETING_VERSION', resolved.get('marketing_version') or '')
    tpl_vars.setdefault('CURRENT_PROJECT_VERSION', resolved.get('current_project_version') or '')
    tpl_vars.setdefault('PRODUCT_BUNDLE_IDENTIFIER', resolved.get('bundle_id') or '')
    tpl_vars.setdefault('CONFIGURATION', resolved.get('configuration') or configuration)
    rendered_ws = render_workspace_files(workspace_files, tpl_vars)

    build = None
    fetch_step = None
    with staged_workspace_files(proj, rendered_ws, dry_run=dry_run):
        fetch_step = run_pre_build_fetch(proj, pre_build_fetch, proc_env, dry_run=dry_run)
        if fetch_step:
            steps.append(fetch_step)
        steps.extend(_run_pre_build_scripts(proj, pre_build_scripts, proc_env, dry_run=dry_run))
        if podfile.is_file():
            if not dry_run:
                proc_env['TRIDOCK_IOS_SDK'] = str(sdk)
            effective_pod_tool = 'pod' if pod_tool in ('auto', 'pod') else pod_tool
            if effective_pod_tool != 'pod':
                raise ValueError(f'Unsupported pod_tool: {pod_tool!r} (expected auto or pod)')
            subcmd = 'update' if pod_mode == 'update' else 'install'
            cmd = ['pod', subcmd, *pod_args]
            steps.append(_run_or_plan(cmd, proj, proc_env, dry_run=dry_run))

            if not dry_run:
                resolved = settings()  # CocoaPods may update xcconfig files.
        if not dry_run:
            import ios_project
            proc_env['TRIDOCK_IOS_SDK'] = str(sdk)
            with _ios_environment(proc_env):
                build = ios_project.build(
                    xcodeproj, configuration, resolved['target'], _home(), out,
                    keep_going=keep_going, link_only=link_only,
                    build_settings=parsed_settings or None, xcconfig_files=xcconfig_list,
                    custom_bundle_id=custom_bundle_id, custom_display_name=custom_display_name,
                    strip_framework_headers=strip_framework_headers, strip_symbols=strip_symbols,
                )
            steps.append({'action':'build','product':build['product']})
    return {
        'platform': 'ios', 'sdk': sdk_info, 'build': build, 'artifacts': [build['product']] if build else [],
        'project': str(proj),
        'xcodeproj': str(xcodeproj),
        'configuration': configuration,
        'release_type': effective_release_type,
        'fast_mode': bool(fast_mode),
        'pod_mode': pod_mode if podfile.is_file() else 'none',
        'build_settings': effective_settings,
        'xcconfig_files': list(xcconfig_list),
        'env_keys': sorted(extra_env),
        'unset_env': unset_keys,
        'workspace_files': rendered_ws,
        'pre_build_fetch': fetch_step,
        'custom_bundle_id': custom_bundle_id,
        'custom_display_name': custom_display_name,
        'strip_framework_headers': bool(strip_framework_headers),
        'strip_symbols': strip_symbols,
        'dry_run': dry_run,
        'steps': steps,
        'resolved_config': resolved,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog='tridock project',
        description='Build real Android / HarmonyOS / iOS projects on Linux',
    )
    sub = ap.add_subparsers(dest='platform', required=True)

    p_and = sub.add_parser('android', help='build a real Gradle Android project via ./gradlew')
    p_and.add_argument('project_dir', type=Path)
    p_and.add_argument('--task', default=':app:assembleDebug')
    p_and.add_argument('--module', default=None,
                       help='Optional Gradle module whose build/outputs is collected (e.g. app for root-level tasks)')
    p_and.add_argument('--gradle-arg', dest='gradle_args', action='append', default=[])
    p_and.add_argument('--gradle-prop', dest='gradle_props', action='append', default=[],
                       help='Gradle project property KEY=VAL (passed as -PKEY=VAL)')
    p_and.add_argument('--gradle-sys-prop', dest='gradle_sys_props', action='append', default=[],
                       help='Gradle JVM system property KEY=VAL (passed as -DKEY=VAL)')
    p_and.add_argument('--env', dest='env_pairs', action='append', default=[],
                       help='Extra build environment variable KEY=VAL')
    p_and.add_argument('--unset-env', dest='unset_env', action='append', default=[],
                       help='Unset an inherited environment variable (e.g. ANDROID_NDK_HOME)')
    p_and.add_argument('--workspace-file', dest='workspace_files', action='append', default=[],
                       help='Temporary relative build context file PATH=CONTENT (auto-cleaned)')
    p_and.add_argument('--pre-build-fetch-url', default=None,
                       help='Declarative pre-build fetcher script URL')
    p_and.add_argument('--pre-build-fetch-output', default='',
                       help='Expected pre-build fetch output path relative to project')
    p_and.add_argument('--dry-run', action='store_true')

    p_hm = sub.add_parser('harmony', help='build a real HarmonyOS project via ohpm + hvigorw')
    p_hm.add_argument('project_dir', type=Path)
    p_hm.add_argument('--mode', default='debug',
                      help='HarmonyOS buildMode (e.g. debug, release, debugWithSymbol, releaseWithSymbol)')
    p_hm.add_argument('--product', default='default')
    p_hm.add_argument('--target', choices=['app', 'hap', 'har', 'hsp'], default='app')
    p_hm.add_argument('--module', default=None)
    p_hm.add_argument('--registry', default=None)
    p_hm.add_argument('--npm-registry', default=None,
                      help='npm/pnpm registry for hvigorw plugin installation (also honors TRIDOCK_NPM_REGISTRY)')
    p_hm.add_argument('--ohpm-arg', dest='ohpm_args', action='append', default=[],
                      help='Extra argument passed to ohpm install (e.g. --all, --strict_ssl, false)')
    p_hm.add_argument('--hvigor-sync', action='store_true',
                      help='Run hvigorw -s sync around ohpm install')
    p_hm.add_argument('--hvigor-arg', dest='hvigor_args', action='append', default=[],
                      help='Extra raw argument passed to hvigorw')
    p_hm.add_argument('--hvigor-prop', dest='hvigor_props', action='append', default=[],
                      help='Extra hvigorw property KEY=VAL (passed as -p KEY=VAL)')
    p_hm.add_argument('--env', dest='env_pairs', action='append', default=[],
                      help='Extra build environment variable KEY=VAL')
    p_hm.add_argument('--unset-env', dest='unset_env', action='append', default=[],
                      help='Unset an inherited environment variable')
    p_hm.add_argument('--workspace-file', dest='workspace_files', action='append', default=[],
                      help='Temporary relative build context file PATH=CONTENT (auto-cleaned)')
    p_hm.add_argument('--pre-build-fetch-url', default=None,
                      help='Declarative pre-build fetcher script URL')
    p_hm.add_argument('--pre-build-fetch-output', default='',
                      help='Expected pre-build fetch output path relative to project')
    p_hm.add_argument('--dry-run', action='store_true')

    p_ios = sub.add_parser('ios', help='resolve CocoaPods dependencies and inspect/build an Xcode project on Linux')
    p_ios.add_argument('project_dir', type=Path)
    p_ios.add_argument('--configuration', default='Debug')
    p_ios.add_argument('--out',type=Path)
    p_ios.add_argument('--xcodeproj', help='Select one root Xcode project by name')
    p_ios.add_argument('--target', default=None)
    p_ios.add_argument('--pod-mode', choices=['install', 'update', 'skip'], default='install')
    p_ios.add_argument('--pod-tool', choices=['auto', 'pod'], default='auto',
                       help='CocoaPods runner (defaults to standard pod)')
    p_ios.add_argument('--release-type', choices=['debug', 'rc', 'release'], default=None)
    p_ios.add_argument('--fast-mode', dest='fast_mode', action='store_true', default=True,
                       help='enable fast dependency resolution when supported')
    p_ios.add_argument('--no-fast-mode', dest='fast_mode', action='store_false',
                       help='disable fast dependency resolution')
    p_ios.add_argument('--pod-arg', dest='pod_args', action='append', default=[])
    p_ios.add_argument('--build-setting', dest='build_settings', action='append', default=[],
                       help='Xcode build setting override KEY=VAL (also accepts ";"-delimited strings)')
    p_ios.add_argument('--xcconfig', dest='xcconfig_files', action='append', default=[],
                       help='Extra .xcconfig override file (repeatable)')
    p_ios.add_argument('--env', dest='env_pairs', action='append', default=[],
                       help='Extra build environment variable KEY=VAL')
    p_ios.add_argument('--unset-env', dest='unset_env', action='append', default=[],
                       help='Unset an inherited environment variable')
    p_ios.add_argument('--workspace-file', dest='workspace_files', action='append', default=[],
                       help='Temporary relative build context file PATH=CONTENT (auto-cleaned, supports ${VAR})')
    p_ios.add_argument('--custom-bundle-id', default=None,
                       help='Override main target PRODUCT_BUNDLE_IDENTIFIER')
    p_ios.add_argument('--custom-display-name', default=None,
                       help='Override main app CFBundleDisplayName')
    p_ios.add_argument('--no-strip-framework-headers', dest='strip_framework_headers',
                       action='store_false', default=True,
                       help='Keep Headers/PrivateHeaders/Modules inside embedded frameworks')
    p_ios.add_argument('--strip-symbols', dest='strip_symbols', action='store_true', default=None,
                       help='Strip local symbols from linked app binary via llvm-strip')
    p_ios.add_argument('--no-strip-symbols', dest='strip_symbols', action='store_false',
                       help='Disable symbol stripping even on Release')
    p_ios.add_argument('--link-only', action='store_true',
                       help='stop at the device executable, without packaging or signing')
    p_ios.add_argument('--keep-going', action='store_true',
                       help='build independent iOS targets after errors, fail the overall build')
    p_ios.add_argument('--dry-run', action='store_true')

    ns = ap.parse_args(argv)
    if ns.platform == 'android':
        fetch_cfg = (
            {'script_url': ns.pre_build_fetch_url, 'expected_output': ns.pre_build_fetch_output, 'required': True}
            if ns.pre_build_fetch_url else None
        )
        res = build_android_project(
            ns.project_dir, task=ns.task, module=ns.module, gradle_args=ns.gradle_args,
            gradle_properties=ns.gradle_props, gradle_sys_props=ns.gradle_sys_props,
            env=ns.env_pairs, unset_env=ns.unset_env,
            workspace_files=ns.workspace_files, pre_build_fetch=fetch_cfg, dry_run=ns.dry_run,
        )
    elif ns.platform == 'harmony':
        fetch_cfg = (
            {'script_url': ns.pre_build_fetch_url, 'expected_output': ns.pre_build_fetch_output, 'required': True}
            if ns.pre_build_fetch_url else None
        )
        res = build_harmony_project(
            ns.project_dir, mode=ns.mode, product=ns.product,
            target=ns.target, module=ns.module, registry=ns.registry, npm_registry=ns.npm_registry,
            ohpm_args=ns.ohpm_args, hvigor_sync=ns.hvigor_sync,
            hvigor_args=ns.hvigor_args, hvigor_props=ns.hvigor_props,
            env=ns.env_pairs, unset_env=ns.unset_env,
            workspace_files=ns.workspace_files, pre_build_fetch=fetch_cfg, dry_run=ns.dry_run,
        )
    else:
        res = build_ios_project(
            ns.project_dir, xcodeproj=ns.xcodeproj, configuration=ns.configuration, target=ns.target,
            pod_mode=ns.pod_mode, pod_tool=ns.pod_tool, release_type=ns.release_type, fast_mode=ns.fast_mode,
            pod_args=ns.pod_args, build_settings=ns.build_settings, xcconfig_files=ns.xcconfig_files,
            env=ns.env_pairs, unset_env=ns.unset_env, workspace_files=ns.workspace_files,
            custom_bundle_id=ns.custom_bundle_id,
            custom_display_name=ns.custom_display_name,
            strip_framework_headers=ns.strip_framework_headers, strip_symbols=ns.strip_symbols,
            out=ns.out, keep_going=ns.keep_going, link_only=ns.link_only,
            dry_run=ns.dry_run,
        )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
