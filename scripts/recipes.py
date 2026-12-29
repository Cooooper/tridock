"""Translate a build request into SDK slices, host prerequisites and project hooks."""
import argparse
import json
from pathlib import Path
import os
import sys

if __package__:
    from . import provision
else:
    import provision

TARGETS = {
    'sample': {'scope': 'generic', 'android': ('android', 'android'), 'jdk': 17},
    'lab': {'scope': 'generic', 'android': ('android-gradle7', 'android-gradle7'), 'jdk': 11},
}

IOS_BACKENDS = ('compat', 'cross')


def recipe(target, platform, stage, backend=None):
    info = TARGETS[target]
    host = ['Linux x86_64', 'Python 3.10+', 'Bash', 'curl', 'tar', 'unzip']
    extras = []
    selected_backend = backend or ('compat' if platform == 'ios' else 'native')
    if backend and platform != 'ios':
        raise ValueError('--backend only applies to iOS')
    if platform == 'android':
        host.append('JDK ' + str(info['jdk']))
        unit, app = info['android']
    elif platform == 'ios':
        if selected_backend not in IOS_BACKENDS:
            raise ValueError('unsupported iOS backend: ' + str(selected_backend))
        if selected_backend == 'cross':
            host[0] = 'Linux x86_64/aarch64'
            host += ['LLVM clang >= 21', 'ld64.lld', 'llvm-ar']
            unit = app = 'ios-cross'
            if stage != 'unit':
                extras += ['ios_cross.py vfs']
        else:
            host += ['glibc >= 2.35', 'LLVM 22']
            unit = app = 'ios'
    else:
        host += ['JDK 17', 'libGL.so.1']
        unit = app = 'harmony'
    profiles = {'unit': [unit], 'app': [app], 'all': [unit, app]}[stage]
    names = list(dict.fromkeys(name for profile in profiles for name in provision.PROFILES[profile]))
    hooks = []
    if platform == 'ios' and selected_backend == 'cross':
        hooks = ['arm64-apple-ios device Pod slices', 'Case-insensitive VFS overlay', 'sign separately after packaging']
    return dict(target=target, scope=info['scope'], platform=platform, stage=stage,
                backend=selected_backend,
                prerequisites=host, managed=names, additional_steps=extras, project_hooks=hooks)


def main(argv):
    if argv[:1] != ['plan'] and not any(arg.split('=')[0] in ('--target', '--stage', '--backend') for arg in argv):
        return provision.main(argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'check', 'apply'])
    parser.add_argument('platform', choices=['android', 'ios', 'harmony'])
    parser.add_argument('--target', choices=TARGETS, default='sample')
    parser.add_argument('--stage', choices=['unit', 'app', 'all'], default='all')
    parser.add_argument('--backend', choices=IOS_BACKENDS, default=None)
    args, rest = parser.parse_known_args(argv)
    if args.backend and args.platform != 'ios':
        parser.error('--backend only applies to iOS')
    result = recipe(args.target, args.platform, args.stage, args.backend)
    if args.action == 'plan':
        if rest:
            parser.error('unexpected options ' + str(rest))
        home = Path(os.getenv('TRIDOCK_HOME', Path.cwd() / '.tridock')).resolve()
        result['tools'] = provision.execute(home, result['managed'])
        print(json.dumps(result, indent=2))
        return 0
    if any(arg.split('=')[0] == '--only' for arg in rest):
        parser.error('choose either a recipe or individual tools')
    print('Checking managed SDKs only. See env plan for host prerequisites and project hooks.', file=sys.stderr)
    if not result['managed']:
        home = Path(os.getenv('TRIDOCK_HOME', Path.cwd() / '.tridock')).resolve()
        report = provision.execute(home, [], args.action == 'apply')
        print(json.dumps(report, indent=2))
        return int(not report['ok'])
    return provision.main([args.action, args.platform, '--only', *result['managed'], *rest])
