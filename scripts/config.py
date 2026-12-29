"""Unified layered configuration for TriDock engineering deployments.

Discovery order (lowest to highest priority):
  1. $TRIDOCK_HOME/config.json  (node / host default)
  2. <project-or-cwd>/.tridock.json (nearest ancestor with .tridock.json)
  3. $TRIDOCK_CONFIG            (explicit config path)
  4. Process environment variables (always win; never overwritten by config)

Secrets (tokens, passwords, private keys) must never be stored inline in config.json.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys

SECRET_KEY_RE = re.compile(r'(?:^|_)(?:TOKEN|PASSWORD|PASSWD|SECRET|PRIVATE_KEY)(?:$|_)', re.I)

# (section, key, env_var, kind) where kind in ('str', 'int', 'bool', 'json', 'path')
ENV_MAPPINGS = (
    (None, 'home', 'TRIDOCK_HOME', 'path'),
    (None, 'jobs', 'TRIDOCK_JOBS', 'int'),
    ('mirrors', 'gh_proxy', 'GH_RELEASE_PROXY', 'str'),
    ('mirrors', 'cdn', 'TRIDOCK_CDN_BASE', 'str'),
    ('mirrors', 'tridock_mirror', 'TRIDOCK_MIRROR', 'str'),
    ('mirrors', 'swift', 'TRIDOCK_SWIFT_MIRROR', 'str'),
    ('mirrors', 'conda_forge', 'TRIDOCK_CONDA_FORGE_URL', 'str'),
    ('mirrors', 'flutter_storage', 'FLUTTER_STORAGE_BASE_URL', 'str'),
    ('mirrors', 'pub_hosted', 'PUB_HOSTED_URL', 'str'),
    ('mirrors', 'ohpm', 'TRIDOCK_OHPM_REGISTRY', 'str'),
    ('mirrors', 'npm', 'TRIDOCK_NPM_REGISTRY', 'str'),
    ('mirrors', 'gems', 'TRIDOCK_GEMS_MIRROR', 'str'),
    ('sdks', 'android_home', 'ANDROID_HOME', 'path'),
    ('sdks', 'java_home', 'JAVA_HOME', 'path'),
    ('sdks', 'java11_home', 'TRIDOCK_JAVA11_HOME', 'path'),
    ('sdks', 'harmony_home', 'TRIDOCK_HARMONY_HOME', 'path'),
    ('sdks', 'ios_sdk', 'TRIDOCK_IOS_SDK', 'path'),
    ('sdks', 'ios_sdk_url', 'TRIDOCK_IOS_SDK_URL', 'str'),
    ('sdks', 'ios_sdk_sha256', 'TRIDOCK_IOS_SDK_SHA256', 'str'),
    ('sdks', 'ios_ld64', 'TRIDOCK_IOS_LD64', 'path'),
    ('sdks', 'ios_actool', 'TRIDOCK_ACTOOL', 'path'),
    ('sdks', 'swift_version', 'TRIDOCK_SWIFT_VERSION', 'str'),
    ('sdks', 'swift_sha256', 'TRIDOCK_SWIFT_SHA256', 'str'),
    ('build', 'gradle_rerun', 'TRIDOCK_GRADLE_RERUN', 'bool'),
    ('build', 'ios_dtrace_dof', 'TRIDOCK_IOS_DTRACE_DOF', 'bool'),
    ('build', 'ios_approved_phases', 'TRIDOCK_IOS_APPROVED_PHASES', 'path'),
    ('build', 'ios_air_cache', 'TRIDOCK_IOS_AIR_CACHE', 'path'),
    ('build', 'ios_air_manifest', 'TRIDOCK_IOS_AIR_MANIFEST', 'path'),
    ('build', 'pod_archives', 'TRIDOCK_POD_ARCHIVES', 'path'),
    ('build', 'pod_archive_manifest', 'TRIDOCK_POD_ARCHIVE_MANIFEST', 'path'),
    ('distribute', 'host', 'TRIDOCK_DISTRIBUTE_HOST', 'str'),
    ('distribute', 'port', 'TRIDOCK_DISTRIBUTE_PORT', 'int'),
    ('distribute', 'root', 'TRIDOCK_DISTRIBUTE_ROOT', 'path'),
)

KNOWN_SECTIONS = {'version', 'home', 'jobs', 'mirrors', 'sdks', 'build', 'distribute', 'env'}


def _deep_merge(base, override):
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _resolve_path_value(val, base_dir):
    p = Path(str(val)).expanduser()
    if not p.is_absolute() and base_dir is not None:
        p = (Path(base_dir) / p).resolve()
    return str(p)


def discover_config_files(home=None, cwd=None, explicit=None):
    files = []
    if home:
        cand = Path(home).expanduser() / 'config.json'
        if cand.is_file():
            files.append(cand.resolve())
    start = Path(cwd or os.getcwd()).resolve()
    for d in (start, *list(start.parents)):
        cand = d / '.tridock.json'
        if cand.is_file():
            res = cand.resolve()
            if res not in files:
                files.append(res)
            break
    exp = explicit or os.environ.get('TRIDOCK_CONFIG')
    if exp:
        p = Path(exp).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f'TRIDOCK_CONFIG not found: {p}')
        if p not in files:
            files.append(p)
    return files


def validate_config_dict(data, source='<memory>'):
    errors = []
    if not isinstance(data, dict):
        return [f'{source}: root must be a JSON object']
    unknown = set(data.keys()) - KNOWN_SECTIONS
    if unknown:
        errors.append(f'{source}: unknown top-level keys: {sorted(unknown)}')
    if 'version' in data and data['version'] != 1:
        errors.append(f'{source}: unsupported config version {data["version"]!r} (expected 1)')

    for sec, key, _env_var, kind in ENV_MAPPINGS:
        if sec is None:
            if key not in data or data[key] is None:
                continue
            val = data[key]
            loc = key
        else:
            block = data.get(sec)
            if block is None:
                continue
            if not isinstance(block, dict):
                errors.append(f'{source}: section {sec!r} must be an object')
                continue
            if key not in block or block[key] is None:
                continue
            val = block[key]
            loc = f'{sec}.{key}'
        if kind == 'int' and (isinstance(val, bool) or not isinstance(val, int) or val <= 0):
            errors.append(f'{source}: {loc} must be a positive integer')
        elif kind == 'bool' and not isinstance(val, bool):
            errors.append(f'{source}: {loc} must be a boolean')
        elif kind == 'json' and not isinstance(val, (dict, list, str)):
            errors.append(f'{source}: {loc} must be a JSON object/array/string')
        elif kind in ('str', 'path') and not isinstance(val, str):
            errors.append(f'{source}: {loc} must be a string')

    extra_env = data.get('env')
    if extra_env is not None:
        if not isinstance(extra_env, dict):
            errors.append(f'{source}: section "env" must be an object')
        else:
            for k, v in extra_env.items():
                if not isinstance(k, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k):
                    errors.append(f'{source}: invalid env key {k!r}')
                elif SECRET_KEY_RE.search(k) and not k.upper().endswith(('_ENV', '_FILE')):
                    errors.append(f'{source}: secret env key {k!r} must not be stored inline in config.json')
                elif not isinstance(v, (str, int, float, bool)):
                    errors.append(f'{source}: env.{k} must be a scalar value')
    return errors


def load_layered_config(home=None, cwd=None, explicit=None):
    files = discover_config_files(home=home, cwd=cwd, explicit=explicit)
    merged = {}
    origins = {}
    for fp in files:
        raw = json.loads(fp.read_text(encoding='utf-8'))
        errs = validate_config_dict(raw, source=str(fp))
        if errs:
            raise ValueError('; '.join(errs))
        # Resolve relative path fields against the file that declared them
        resolved = json.loads(json.dumps(raw))
        for sec, key, _env_var, kind in ENV_MAPPINGS:
            if kind != 'path':
                continue
            if sec is None and key in resolved and isinstance(resolved[key], str) and resolved[key].strip():
                resolved[key] = _resolve_path_value(resolved[key], fp.parent)
            elif sec and isinstance(resolved.get(sec), dict) and key in resolved[sec]:
                v = resolved[sec][key]
                if isinstance(v, str) and v.strip():
                    resolved[sec][key] = _resolve_path_value(v, fp.parent)
        merged = _deep_merge(merged, resolved)
        origins[str(fp)] = sorted(raw.keys())
    return {'files': [str(f) for f in files], 'config': merged, 'origins': origins}


def config_to_env(cfg):
    env_out = {}
    for sec, key, env_var, kind in ENV_MAPPINGS:
        val = cfg.get(key) if sec is None else (cfg.get(sec) or {}).get(key)
        if val is None:
            continue
        if kind == 'bool':
            env_out[env_var] = '1' if val else '0'
        elif kind == 'json':
            env_out[env_var] = val if isinstance(val, str) else json.dumps(val, separators=(',', ':'))
        else:
            s = str(val).strip()
            if s:
                env_out[env_var] = s
    if 'ANDROID_HOME' in env_out:
        env_out.setdefault('ANDROID_SDK_ROOT', env_out['ANDROID_HOME'])
    extra = cfg.get('env')
    if isinstance(extra, dict):
        for k, v in extra.items():
            env_out[k] = '1' if v is True else ('0' if v is False else str(v))
    return env_out


def apply_config_to_environ(home=None, cwd=None, explicit=None, target_env=None):
    """Apply discovered config values as defaults into target_env (never overriding existing vars)."""
    env = os.environ if target_env is None else target_env
    loaded = load_layered_config(home=home, cwd=cwd, explicit=explicit)
    derived = config_to_env(loaded['config'])
    applied = {}
    for k, v in derived.items():
        if k not in env or not env[k]:
            env[k] = v
            applied[k] = v
    return {'files': loaded['files'], 'applied': applied, 'derived': derived, 'config': loaded['config']}


def detect_default_config(home=None):
    base = Path(home or os.environ.get('TRIDOCK_HOME') or (Path.home() / '.tridock')).expanduser().resolve()
    sdks = {}
    if (base / 'android').is_dir():
        sdks['android_home'] = str(base / 'android')
    elif os.environ.get('ANDROID_HOME'):
        sdks['android_home'] = os.environ['ANDROID_HOME']
    if os.environ.get('JAVA_HOME'):
        sdks['java_home'] = os.environ['JAVA_HOME']
    elif shutil.which('java'):
        java_p = Path(shutil.which('java')).resolve()
        if java_p.parent.name == 'bin':
            sdks['java_home'] = str(java_p.parent.parent)
    if (base / 'harmony').is_dir():
        sdks['harmony_home'] = str(base / 'harmony')
    if (base / 'ios-sdk').is_dir():
        sdks['ios_sdk'] = str(base / 'ios-sdk')
    elif os.environ.get('TRIDOCK_IOS_SDK'):
        sdks['ios_sdk'] = os.environ['TRIDOCK_IOS_SDK']
    ld64_cand = base / 'ios-tools/ld64/bin/arm64-apple-darwin20.0.0-ld'
    if ld64_cand.is_file():
        sdks['ios_ld64'] = str(ld64_cand)
    elif os.environ.get('TRIDOCK_IOS_LD64'):
        sdks['ios_ld64'] = os.environ['TRIDOCK_IOS_LD64']
    actool_cand = base / 'ios-tools/assets/xactool'
    if actool_cand.is_file():
        sdks['ios_actool'] = str(actool_cand)
    elif os.environ.get('TRIDOCK_ACTOOL'):
        sdks['ios_actool'] = os.environ['TRIDOCK_ACTOOL']

    cfg = {
        'version': 1,
        'home': str(base),
        'jobs': int(os.environ.get('TRIDOCK_JOBS', '4')),
        'mirrors': {
            k: os.environ[env_k]
            for sec, k, env_k, _ in ENV_MAPPINGS
            if sec == 'mirrors' and os.environ.get(env_k)
        },
        'sdks': sdks,
        'build': {
            'gradle_rerun': True,
            'ios_dtrace_dof': False,
        },
        'distribute': {
            'host': '127.0.0.1',
            'port': 8177,
        },
    }
    return cfg


def check_config_paths(cfg):
    missing = []
    for sec, key, _env_var, kind in ENV_MAPPINGS:
        if kind != 'path':
            continue
        val = cfg.get(key) if sec is None else (cfg.get(sec) or {}).get(key)
        if not val:
            continue
        p = Path(val).expanduser()
        # 'home' and 'distribute.root' and 'baseline_snapshot' may be created on demand
        if (sec, key) in ((None, 'home'), ('distribute', 'root')):
            continue
        if not p.exists():
            loc = key if sec is None else f'{sec}.{key}'
            missing.append({'key': loc, 'path': str(p)})
    return missing


def main(argv=None):
    parser = argparse.ArgumentParser(prog='tridock config', description='Manage TriDock layered environment configuration')
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_show = sub.add_parser('show', help='Show discovered config files and merged settings')
    p_show.add_argument('--config', help='Explicit config JSON path')
    p_show.add_argument('--effective', action='store_true', help='Include derived environment variables')

    p_check = sub.add_parser('check', help='Validate config schema, secret hygiene, and local SDK paths')
    p_check.add_argument('--config', help='Explicit config JSON path')
    p_check.add_argument('--strict-paths', action='store_true', help='Fail if configured local SDK/tool paths do not exist')

    p_init = sub.add_parser('init', help='Generate a starter config.json auto-populated from current host')
    p_init.add_argument('--out', help='Destination file (default: $TRIDOCK_HOME/config.json)')
    p_init.add_argument('--force', action='store_true', help='Overwrite existing file')

    p_env = sub.add_parser('env', help='Print shell export statements for discovered configuration')
    p_env.add_argument('--config', help='Explicit config JSON path')

    ns = parser.parse_args(argv)
    home = os.environ.get('TRIDOCK_HOME')

    if ns.cmd == 'init':
        target = Path(ns.out).expanduser() if ns.out else (Path(home or (Path.home() / '.tridock')) / 'config.json')
        if target.exists() and not ns.force:
            print(f'Config already exists: {target} (use --force to overwrite)', file=sys.stderr)
            return 2
        cfg = detect_default_config(home=home)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        print(json.dumps({'written': str(target.resolve()), 'config': cfg}, indent=2, ensure_ascii=False))
        return 0

    try:
        loaded = load_layered_config(home=home, explicit=getattr(ns, 'config', None))
    except (OSError, ValueError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, indent=2, ensure_ascii=False), file=sys.stderr)
        return 1

    derived = config_to_env(loaded['config'])
    if ns.cmd == 'env':
        for k in sorted(derived):
            print(f'export {k}={shlex.quote(derived[k])}')
        return 0

    if ns.cmd == 'check':
        missing_paths = check_config_paths(loaded['config'])
        ok = not (ns.strict_paths and missing_paths)
        print(json.dumps({
            'ok': ok,
            'files': loaded['files'],
            'env_count': len(derived),
            'missing_paths': missing_paths,
        }, indent=2, ensure_ascii=False))
        return 0 if ok else 1

    out = {'files': loaded['files'], 'config': loaded['config']}
    if ns.effective:
        out['env'] = derived
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
