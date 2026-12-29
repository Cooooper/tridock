"""Versioned, multi-application plans, validated products and independent delivery."""
import argparse
from contextlib import redirect_stdout
import hashlib
import io
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import config as td_config, delivery, ios_project_config, ipa, products, project_build, signing
else:
    import config as td_config, delivery, ios_project_config, ipa, products, project_build, signing

require = products.require
OPTIONS = {
    'ios': {
        'configuration', 'target', 'pod_mode', 'pod_tool', 'release_type', 'fast_mode',
        'pod_args', 'xcodeproj', 'build_settings', 'xcconfig_files', 'env',
        'unset_env', 'workspace_files', 'pre_build_scripts', 'pre_build_fetch',
        'custom_bundle_id', 'custom_display_name',
        'strip_framework_headers', 'strip_symbols',
    },
    'android': {
        'task', 'module', 'gradle_args', 'gradle_properties', 'gradle_sys_props',
        'env', 'unset_env', 'workspace_files', 'pre_build_scripts', 'pre_build_fetch',
    },
    'harmony': {
        'mode', 'product', 'target', 'module', 'registry', 'npm_registry', 'ohpm_args', 'hvigor_sync',
        'hvigor_args', 'hvigor_props', 'env', 'unset_env', 'workspace_files',
        'pre_build_scripts', 'pre_build_fetch',
    },
}
BOOL_OPTIONS = {'fast_mode', 'strip_framework_headers', 'strip_symbols', 'hvigor_sync'}
LIST_OPTIONS = {'pod_args', 'gradle_args', 'hvigor_args', 'ohpm_args', 'xcconfig_files', 'unset_env'}
DICT_OPTIONS = {'build_settings', 'env', 'gradle_properties', 'gradle_sys_props', 'hvigor_props', 'workspace_files', 'pre_build_fetch'}
FORMATS = {'ios':('.ipa',),'android':('.apk','.aab'),'harmony':('.app','.hap','.hsp')}


def _find_aapt2():
    if os.getenv('TRIDOCK_AAPT2'):
        return os.getenv('TRIDOCK_AAPT2')
    found = shutil.which('aapt2')
    if found:
        return found
    bt_root = Path(os.getenv('ANDROID_HOME', project_build._home() / 'android')) / 'build-tools'
    if bt_root.is_dir():
        def _ver_key(p):
            return tuple(int(x) if x.isdigit() else 0 for x in re.split(r'[.-]', p.parent.name))
        cands = sorted(bt_root.glob('*/aapt2'), key=_ver_key, reverse=True)
        for cand in cands:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    return str(bt_root / '35.0.0' / 'aapt2')


def _validate_options(pf, opts):
    delivery.fields(opts, (), OPTIONS[pf])
    for key, value in opts.items():
        if key == 'pre_build_scripts':
            project_build.validate_pre_build_scripts(value)
        elif key in LIST_OPTIONS:
            require(isinstance(value, list) and all(isinstance(s, str) for s in value),
                    f'Expected string array for {key}')
            if key == 'xcconfig_files':
                for entry in value:
                    p = Path(entry)
                    require(entry.strip() and not p.is_absolute() and '..' not in p.parts,
                            f'Invalid relative xcconfig path: {entry!r}')
            elif key == 'unset_env':
                project_build.validate_unset_env(value)
        elif key in BOOL_OPTIONS:
            require(isinstance(value, bool), f'Expected boolean for {key}')
        elif key in DICT_OPTIONS:
            require(isinstance(value, dict), f'Expected JSON object for {key}')
            if key == 'env':
                for ek, ev in value.items():
                    require(isinstance(ek, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', ek),
                            f'Invalid env key in profile: {ek!r}')
                    require(not (td_config.SECRET_KEY_RE.search(ek) and not ek.upper().endswith(('_ENV', '_FILE'))),
                            f'Secret env key {ek!r} must not be stored inline in profile config')
                    require(isinstance(ev, (str, int, float, bool)), f'Expected scalar for env.{ek}')
            elif key == 'build_settings':
                ios_project_config.parse_build_settings_override(value)
            elif key == 'workspace_files':
                project_build.parse_workspace_files(value)
            elif key == 'pre_build_fetch':
                project_build.validate_pre_build_fetch(value)
            else:
                project_build.parse_kv_pairs(value, label=key)
        else:
            require(isinstance(value, str) and value.strip(), 'Expected nonempty string: ' + key)
    for key, valid in {'pod_mode': ('install', 'update'), 'pod_tool': ('auto', 'pod'),
                       'release_type': ('debug', 'rc', 'release')}.items():
        if key in opts:
            require(opts[key] in valid, 'Invalid ' + key)
    if pf == 'harmony':
        if 'mode' in opts:
            require(re.fullmatch(r'[A-Za-z0-9_.-]+', opts['mode']), 'Invalid Harmony build mode')
        require(opts.get('target', 'app') in ('hap', 'app', 'hsp'), 'Select an app, hap or hsp target')
    if pf == 'android':
        require('task' in opts, 'Explicit Gradle assemble task required')
    if pf == 'ios':
        require('target' in opts, 'Explicit iOS application target required')


def profile(config, name):
    data = delivery.read(config)
    delivery.fields(data, ('version','profiles'))
    require(type(data['version']) is int and data['version']==1,'Unsupported application schema')
    require(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]*',name),'Invalid profile name')
    require(isinstance(data['profiles'],dict) and name in data['profiles'],'Unknown application profile')
    row = data['profiles'][name]
    delivery.fields(row, ('platform','identity','options'))
    pf, opts = row['platform'], row['options']
    require(pf in OPTIONS and re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]*',row['identity']),
            'Invalid platform or application identity')
    _validate_options(pf, opts)
    return dict(row,profile=name)


def apply_cli_overrides(row, *, set_opts=(), build_settings=(), xcconfig_files=(),
                        env_pairs=(), unset_env=(), extra_props=(), sys_props=(), workspace_files=()):
    """Apply explicit per-invocation CLI overrides on top of a validated profile."""
    if not any((set_opts, build_settings, xcconfig_files, env_pairs, unset_env, extra_props, sys_props, workspace_files)):
        return row
    pf = row['platform']
    opts = json.loads(json.dumps(row['options']))
    identity = row['identity']

    for expr in set_opts:
        require('=' in expr, f'Expected KEY=VALUE for --set, got {expr!r}')
        k, v = expr.split('=', 1)
        k = k.strip()
        require(k in OPTIONS[pf], f'Option {k!r} is not supported for platform {pf}')
        if k in BOOL_OPTIONS:
            low = v.strip().lower()
            require(low in ('true', 'false', '1', '0', 'yes', 'no'), f'Expected boolean for {k}: {v!r}')
            opts[k] = low in ('true', '1', 'yes')
        elif k in LIST_OPTIONS:
            opts[k] = [item for item in v.split(',') if item]
        elif k in DICT_OPTIONS:
            raise ValueError(f'Use dedicated flags (--build-setting/--env/--prop) for mapping option {k}')
        else:
            opts[k] = v.strip()

    if build_settings:
        require(pf == 'ios', '--build-setting is only supported for iOS profiles')
        merged_bs = dict(opts.get('build_settings') or {})
        merged_bs.update(ios_project_config.parse_build_settings_override(build_settings))
        opts['build_settings'] = merged_bs

    if xcconfig_files:
        require(pf == 'ios', '--xcconfig is only supported for iOS profiles')
        opts['xcconfig_files'] = list(opts.get('xcconfig_files') or []) + list(xcconfig_files)

    if env_pairs:
        require('env' in OPTIONS[pf], f'--env is not supported for platform {pf}')
        merged_env = dict(opts.get('env') or {})
        merged_env.update(project_build.parse_kv_pairs(env_pairs, label='env'))
        opts['env'] = merged_env

    if unset_env:
        require('unset_env' in OPTIONS[pf], f'--unset-env is not supported for platform {pf}')
        opts['unset_env'] = list(dict.fromkeys(list(opts.get('unset_env') or []) + list(unset_env)))

    if extra_props:
        prop_key = 'gradle_properties' if pf == 'android' else ('hvigor_props' if pf == 'harmony' else None)
        require(prop_key is not None, f'--prop is only supported for android/harmony profiles (got {pf})')
        merged_props = dict(opts.get(prop_key) or {})
        merged_props.update(project_build.parse_kv_pairs(extra_props, label=prop_key))
        opts[prop_key] = merged_props

    if sys_props:
        require(pf == 'android', '--sys-prop is only supported for android profiles')
        merged_sp = dict(opts.get('gradle_sys_props') or {})
        merged_sp.update(project_build.parse_kv_pairs(sys_props, label='gradle_sys_props'))
        opts['gradle_sys_props'] = merged_sp

    if workspace_files:
        require('workspace_files' in OPTIONS[pf], f'--workspace-file is not supported for platform {pf}')
        merged_ws = dict(opts.get('workspace_files') or {})
        merged_ws.update(project_build.parse_workspace_files(workspace_files))
        opts['workspace_files'] = merged_ws

    if pf == 'ios' and opts.get('custom_bundle_id'):
        identity = opts['custom_bundle_id']

    _validate_options(pf, opts)
    return dict(row, identity=identity, options=opts)


def plan_or_build(row, project, out=None):
    pf, opts = row['platform'], row['options']
    dry = out is None
    if pf=='ios':
        result = project_build.build_ios_project(project,out=out,dry_run=dry,**opts)
        if dry:
            cfg = result['resolved_config']
            require(cfg['bundle_id']==row['identity'],'Unexpected iOS bundle ID before build')
            pbx = ios_project_config.parse_pbxproj(Path(result['xcodeproj'])/'project.pbxproj')
            objects = pbx['objects']
            declared, hooks = {}, []
            for tid in objects[pbx['rootObject']]['targets']:
                target = objects[tid]
                if target.get('productType') not in ('com.apple.product-type.application','com.apple.product-type.app-extension'):
                    continue
                key = target['name']
                if key == cfg['target']:
                    declared[key] = cfg['bundle_id']
                else:
                    info = ios_project_config.resolve_ios_project_config(
                        result['xcodeproj'],cfg['configuration'],key,
                        sdk_name='iphoneos'+(result['sdk']['version'] or ''))
                    declared[key] = info['bundle_id']
                for ref in target['buildPhases']:
                    phase = objects[ref]
                    if phase['isa']=='PBXShellScriptBuildPhase':
                        hooks.append(dict(target=key,id=ref,name=phase.get('name',''),
                                          sha256=hashlib.sha256(phase['shellScript'].encode()).hexdigest()))
            return dict(target=cfg['target'],configuration=cfg['configuration'],sdk=result['sdk'],
                        sdkroot=cfg['sdkroot'],deployment_target=cfg['deployment_target'],
                        app_icon=cfg['app_icon'],display_name=cfg.get('display_name') or None,
                        release_type=result['release_type'],fast_mode=result['fast_mode'],
                        build_settings=result['build_settings'],xcconfig_files=result['xcconfig_files'],
                        env_keys=result['env_keys'],workspace_files=result.get('workspace_files', {}),
                        c_flags=cfg['c_flags'],swift_flags=cfg['swift_flags'],ld_flags=cfg['ld_flags'],
                        strip_framework_headers=result['strip_framework_headers'],
                        strip_symbols=result['strip_symbols'],
                        declared_targets=declared,declared_scripts=hooks,pod_mode=result['pod_mode'],
                        steps=result['steps'])
        require(result['build']['stage']=='build' and not result['build']['deferred'],'Incomplete iOS build')
    elif pf=='android':
        result = project_build.build_android_project(project,dry_run=dry,**opts)
    elif pf=='harmony':
        result = project_build.build_harmony_project(project,dry_run=dry,**opts)
    if dry:
        return dict(commands=[step['cmd'][0] for step in result['steps'] if step.get('cmd')],
                    steps=result['steps'],
                    options=sorted(opts),
                    env_keys=result.get('env_keys', []),
                    unset_env=result.get('unset_env', []),
                    workspace_files=result.get('workspace_files', {}),
                    pre_build_fetch=result.get('pre_build_fetch'))
    return [('native',Path(path),None) for path in result['artifacts']]


def inspect_product(row, path, record=None):
    pf = row['platform']
    require(path.suffix in FORMATS[pf] and path.is_file() and not path.is_symlink(),'Wrong application product')
    if pf=='ios':
        info = ipa.verify(path)
        ids = {info['bundle_id']}
    elif pf=='android' and path.suffix == '.aab':
        ids = {products.verify(path)['bundle']}
    elif pf=='android':
        products.verify(path)
        aapt = _find_aapt2()
        badging = subprocess.check_output([aapt,'dump','badging',path],text=True)
        ids = set(re.findall(r"(?m)^package: name='([^']+)'",badging))
    elif pf=='harmony':
        info = products.verify(path)
        ids = {v['bundle'] for v in info['haps'].values()} if 'haps' in info else {info['bundle']}
    require(ids=={row['identity']},'Artifact identity differs from profile')
    if pf == 'ios':
        return {name: binary['platforms'][0] for name,binary in info['binaries'].items()
                if binary['filetype'] == 'execute'}


def capture(row, src, out, label='native', record=None, sha=None):
    if sha is None:
        sha = products.digest(src)
    name = row['profile']+'-'+label+src.suffix
    target = out/name
    delivery.snapshot(src,target,sha)
    versions = inspect_product(row,target,record)
    receipt = dict(version=1,profile=row['profile'],identity=row['identity'],platform=row['platform'],
                stage='compiled' if record else 'collected',file=name,sha256=sha,bytes=target.stat().st_size)
    if versions:
        receipt['ios_targets'] = versions
    return receipt


def read_receipt(row, path, sha, receipt_sha):
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==receipt_sha,'Untrusted or modified receipt')
    rec = json.loads(raw,object_pairs_hook=delivery.unique)
    delivery.fields(rec,('version','profile','identity','platform','stage','file','sha256','bytes'),('input_sha256','ios_targets'))
    require(rec['version']==1 and all(rec[k]==row[k] for k in ('profile','identity','platform')),
            'Wrong application receipt')
    require(rec['stage'] in ('collected','signed'),
            'Wrong product stage')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*',rec['file']) and
            Path(rec['file']).suffix in FORMATS[row['platform']],'Invalid artifact name')
    src = path.parent/rec['file']
    require(not src.is_symlink() and src.is_file() and src.stat().st_size==rec['bytes'] and
            sha==rec['sha256']==products.digest(src),'Modified or unexpected product')
    return src, rec


def sign(row, src, rec, config, out):
    require(rec['stage']=='collected','Only native inputs can be signed')
    sign_cfg = delivery.read(config)
    require(isinstance(sign_cfg,dict) and sign_cfg.get('platform')==row['platform'],'Signing platform mismatch')
    require(sign_cfg.get('mode')!='ad-hoc','Use certificate signing for application delivery')
    target = out/(row['profile']+'-signed'+src.suffix)
    response = io.StringIO()
    with redirect_stdout(response):
        signing.main(['apply','--config',str(config),'--input',str(src),'--sha256',rec['sha256'],'--out',str(target)])
    proof = json.loads(response.getvalue())
    require(proof['output_sha256']==products.digest(target),'Signing output changed')
    return dict(rec,stage='signed',file=target.name,bytes=target.stat().st_size,
                input_sha256=rec['sha256'],sha256=proof['output_sha256'])


def execute(args):
    row = profile(args.config,args.profile)
    action = args.action
    if action in ('plan','build'):
        row = apply_cli_overrides(
            row,
            set_opts=getattr(args, 'set_opts', ()),
            build_settings=getattr(args, 'build_settings', ()),
            xcconfig_files=getattr(args, 'xcconfig_files', ()),
            env_pairs=getattr(args, 'env_pairs', ()),
            unset_env=getattr(args, 'unset_env', ()),
            extra_props=getattr(args, 'extra_props', ()),
            sys_props=getattr(args, 'sys_props', ()),
            workspace_files=getattr(args, 'workspace_files', ()),
        )
        plan = plan_or_build(row,args.project)
        if action=='plan':
            return dict(profile=args.profile,platform=row['platform'],identity=row['identity'],
                        stage='plan',compiled=False,details=plan)
    if action in ('sign','publish'):
        src, rec = read_receipt(row,args.receipt,args.sha256,args.receipt_sha256)
        if action=='publish':
            require(rec['stage']!='collected' or args.allow_unsigned,
                    'Native delivery requires a signing receipt or explicit --allow-unsigned')
            return delivery.deliver(src,rec,delivery.read(args.destination))
    out = args.out.resolve()
    require(not out.exists(),'Use a new output directory')
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        work = Path(tmp)
        staged = work/'release'
        staged.mkdir(mode=0o700)
        if action=='build':
            files = plan_or_build(row,args.project,work/'build')
            require(files and len(set(k for k,_,_ in files))==len(files),
                    'Expected one product per target; select a specific variant')
            receipts = [capture(row,p,staged,k,r) for k,p,r in files]
        elif action=='collect':
            receipts = [capture(row,args.input,staged,sha=args.sha256)]
        else:
            receipts = [sign(row,src,rec,args.signing,staged)]
        for rec in receipts:
            (staged/(rec['file']+'.json')).write_text(json.dumps(rec,indent=2)+'\n')
        staged.rename(out)
    return dict(out=str(out),artifacts=receipts,
                receipts={r['file']+'.json':products.digest(out/(r['file']+'.json')) for r in receipts})


def main(argv=None):
    ap = argparse.ArgumentParser(prog='tridock appctl',description=__doc__)
    actions = ap.add_subparsers(dest='action',required=True)
    for key in ('plan','build','collect','sign','publish'):
        p = actions.add_parser(key)
        p.add_argument('--config',type=Path,required=True)
        p.add_argument('--profile',required=True)
        if key in ('plan','build'):
            p.add_argument('--project',type=Path,required=True)
            p.add_argument('--set',dest='set_opts',action='append',default=[],
                           help='Override a profile option KEY=VAL (e.g. configuration=Release, fast_mode=false)')
            p.add_argument('--build-setting',dest='build_settings',action='append',default=[],
                           help='iOS Xcode build setting KEY=VAL (supports ";"-delimited strings)')
            p.add_argument('--xcconfig',dest='xcconfig_files',action='append',default=[],
                           help='iOS extra relative .xcconfig path')
            p.add_argument('--env',dest='env_pairs',action='append',default=[],
                           help='Extra build environment variable KEY=VAL')
            p.add_argument('--unset-env',dest='unset_env',action='append',default=[],
                           help='Unset an inherited environment variable (e.g. ANDROID_NDK_HOME)')
            p.add_argument('--prop',dest='extra_props',action='append',default=[],
                           help='Android Gradle (-P) or HarmonyOS hvigor (-p) property KEY=VAL')
            p.add_argument('--sys-prop',dest='sys_props',action='append',default=[],
                           help='Android Gradle JVM system property (-DKEY=VAL)')
            p.add_argument('--workspace-file',dest='workspace_files',action='append',default=[],
                           help='Temporary relative build context file PATH=CONTENT (auto-cleaned)')
        if key=='collect':
            p.add_argument('--input',type=Path,required=True)
        if key in ('sign','publish'):
            p.add_argument('--receipt',type=Path,required=True)
            p.add_argument('--receipt-sha256',required=True,help='Receipt digest from trusted preceding stage')
        if key not in ('plan','build'):
            p.add_argument('--sha256',required=True)
        if key not in ('plan','publish'):
            p.add_argument('--out',type=Path,required=True)
        if key=='sign':
            p.add_argument('--signing',type=Path,required=True)
        if key=='publish':
            p.add_argument('--destination',type=Path,required=True)
            p.add_argument('--allow-unsigned',action='store_true')
    try:
        print(json.dumps(execute(ap.parse_args(argv)),indent=2))
    except (KeyError,TypeError,ValueError,OSError,RuntimeError,http.client.HTTPException,subprocess.SubprocessError) as exc:
        if isinstance(exc, ValueError):
            ap.error(str(exc))
        detail = str(exc).strip().splitlines()[:2]
        msg = f'{type(exc).__name__} during application stage' + (': ' + ' | '.join(detail) if detail else '')
        ap.error(msg)
    return 0
