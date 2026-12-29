"""First-principles Linux-to-iOS (arm64-apple-ios) cross-compilation engine.

Python standard library only (compatible with python3 -E -S).
Never bundles, copies or redistributes Apple SDK files. Any Apple iPhoneOS.sdk
must be supplied externally via TRIDOCK_IOS_SDK / --sdk under enterprise compliance.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import time
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

CPU_NAMES = {0x0100000c: 'arm64', 0x01000007: 'x86_64', 12: 'armv7', 7: 'i386'}
FILETYPE_NAMES = {1: 'object', 2: 'execute', 6: 'dylib', 8: 'bundle'}
PLATFORM_NAMES = {
    1: 'macos', 2: 'ios', 3: 'tvos', 4: 'watchos', 5: 'bridgeos',
    6: 'maccatalyst', 7: 'ios-simulator', 8: 'tvos-simulator',
    9: 'watchos-simulator', 10: 'driverkit', 11: 'xros', 12: 'xros-simulator',
}
REQUIRED_SDK_TBDS = (
    'usr/lib/libSystem.tbd',
    'usr/lib/libobjc.tbd',
    'System/Library/Frameworks/Foundation.framework/Foundation.tbd',
    'System/Library/Frameworks/UIKit.framework/UIKit.tbd',
)
OPTIONAL_SDK_TBDS = (
    'System/Library/Frameworks/SwiftUI.framework/SwiftUI.tbd',
    'System/Library/Frameworks/SwiftUICore.framework/SwiftUICore.tbd',
    'System/Library/Frameworks/WidgetKit.framework/WidgetKit.tbd',
    'System/Library/Frameworks/UserNotifications.framework/UserNotifications.tbd',
    'System/Library/Frameworks/Intents.framework/Intents.tbd',
)


def _decode_version(word):
    return f'{(word >> 16) & 0xffff}.{(word >> 8) & 0xff}.{word & 0xff}'


def _parse_macho_slice(data, offset=0):
    if offset + 28 > len(data):
        raise ValueError('truncated Mach-O header')
    magic = data[offset:offset + 4]
    if magic == b'\xcf\xfa\xed\xfe':
        endian, is_64 = '<', True
    elif magic == b'\xfe\xed\xfa\xcf':
        endian, is_64 = '>', True
    elif magic == b'\xce\xfa\xed\xfe':
        endian, is_64 = '<', False
    elif magic == b'\xfe\xed\xfa\xce':
        endian, is_64 = '>', False
    else:
        raise ValueError('not a Mach-O binary')
    hdr_size = 32 if is_64 else 28
    if offset + hdr_size > len(data):
        raise ValueError('truncated Mach-O header')
    if is_64:
        _, cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags, _ = struct.unpack_from(
            endian + 'IIIIIIII', data, offset
        )
    else:
        _, cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags = struct.unpack_from(
            endian + 'IIIIIII', data, offset
        )
    pos = offset + hdr_size
    end = pos + sizeofcmds
    if end > len(data):
        raise ValueError("Truncated load commands")
    platforms = []
    dylibs = []
    weak = []
    rpaths = []
    code_signature = None
    for _ in range(ncmds):
        if pos + 8 > end:
            raise ValueError("Missing load command")
        cmd, cmdsize = struct.unpack_from(endian + 'II', data, pos)
        if cmdsize < 8 or pos + cmdsize > end:
            raise ValueError("Invalid load command")
        if cmd == 0x32 and cmdsize >= 24:  # LC_BUILD_VERSION
            plat, minos, sdk, _ = struct.unpack_from(endian + 'IIII', data, pos + 8)
            platforms.append({
                'platform_id': plat,
                'platform': PLATFORM_NAMES.get(plat, f'unknown-{plat}'),
                'minos': _decode_version(minos),
                'sdk': _decode_version(sdk),
            })
        elif cmd == 0x25 and cmdsize >= 16:  # LC_VERSION_MIN_IPHONEOS
            minos, sdk = struct.unpack_from(endian + 'II', data, pos + 8)
            platforms.append({
                'platform_id': 2,
                'platform': 'ios',
                'minos': _decode_version(minos),
                'sdk': _decode_version(sdk),
            })
        elif cmd in (0xc, 0x80000018, 0x18, 0x8000001f) and cmdsize >= 24:  # LC_LOAD*_DYLIB
            name_off = struct.unpack_from(endian + 'I', data, pos + 8)[0]
            if name_off < cmdsize:
                raw = data[pos + name_off:pos + cmdsize].split(b'\x00', 1)[0]
                (weak if cmd in (0x80000018,0x18) else dylibs).append(raw.decode('utf-8', errors='replace'))
        elif cmd == 0x8000001c and cmdsize >= 12:  # LC_RPATH
            name_off = struct.unpack_from(endian + 'I', data, pos + 8)[0]
            if name_off < cmdsize:
                raw = data[pos + name_off:pos + cmdsize].split(b'\x00', 1)[0]
                rpaths.append(raw.decode('utf-8', errors='replace'))
        elif cmd == 0x1d and cmdsize >= 16:  # LC_CODE_SIGNATURE
            dataoff, datasize = struct.unpack_from(endian + 'II', data, pos + 8)
            if dataoff + datasize > len(data) - offset or dataoff < end - offset:
                raise ValueError('Invalid code signature bounds')
            code_signature = {'offset': dataoff, 'size': datasize}
        pos += cmdsize
    return {
        'cpu': CPU_NAMES.get(cputype, hex(cputype)),
        'cputype': cputype,
        'cpusubtype': cpusubtype,
        'filetype': FILETYPE_NAMES.get(filetype, str(filetype)),
        'flags': hex(flags),
        'platforms': platforms,
        'dylibs': dylibs, 'weak_dylibs': weak,
        'rpaths': rpaths,
        'signed': bool(code_signature and code_signature['size'] > 0),
        'code_signature': code_signature,
    }


def inspect_macho(path):
    """Inspect a Mach-O 64-bit thin or universal binary without external tools."""
    data = Path(path).read_bytes()
    if len(data) < 8:
        raise ValueError('file too small for Mach-O')
    magic = data[:4]
    if magic in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
        nfat = struct.unpack_from('>I', data, 4)[0]
        if not 1 <= nfat <= 32:
            raise ValueError('invalid universal Mach-O header')
        slices = []
        stride = 20 if magic == b'\xca\xfe\xba\xbe' else 32
        for i in range(nfat):
            off_pos = 8 + i * stride + 8
            slice_off = struct.unpack_from('>I' if stride == 20 else '>Q', data, off_pos)[0]
            slices.append(_parse_macho_slice(data, slice_off))
        return {'universal': True, 'slices': slices}
    return {'universal': False, 'slices': [_parse_macho_slice(data, 0)]}


def resolve_sdk_path(sdk_arg=None, env=None):
    env = os.environ if env is None else env
    raw = sdk_arg or env.get('TRIDOCK_IOS_SDK', '').strip()
    if raw:
        return Path(raw).expanduser().resolve()
    home = Path(env.get('TRIDOCK_HOME', Path.cwd() / '.tridock')).resolve()
    return home / 'ios-sdk'


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,3}){0,2}', value):
        raise ValueError(f'Invalid iOS version: {value!r}')
    parts = [int(i) for i in value.split('.')]
    if not 0 < parts[0] <= 65535 or any(i > 255 for i in parts[1:]):
        raise ValueError(f'Invalid iOS version: {value!r}')
    return tuple(parts + [0] * (3 - len(parts)))


def sdk_settings(sdk, expected=None):
    """Identify a device SDK by metadata, independent of directory name and Xcode version."""
    found = None
    for name in ('SDKSettings.json', 'SDKSettings.plist'):
        path = Path(sdk) / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_bytes()) if name.endswith('json') else plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException) as exc:
            raise ValueError(f'Unreadable {name}') from exc
        if not isinstance(data, dict):
            raise ValueError(f'Invalid {name}')
        version = version_tuple(data.get('Version'))
        if found and version != version_tuple(found['Version']):
            raise ValueError('Conflicting SDKSettings versions')
        canonical = data.get('CanonicalName')
        props = data.get('DefaultProperties', {})
        targets = data.get('SupportedTargets', {})
        if not isinstance(props, dict) or not isinstance(targets, dict):
            raise ValueError(f'Invalid SDK metadata in {name}')
        if canonical:
            match = re.fullmatch(r'iphoneos([0-9.]+)?', str(canonical))
            if not match or (match[1] and version_tuple(match[1]) != version):
                raise ValueError(f'Expected iphoneos matching Version, got {canonical}')
        if props.get('PLATFORM_NAME', 'iphoneos') != 'iphoneos' or (targets and 'iphoneos' not in targets):
            raise ValueError('Expected iPhoneOS device platform')
        if not (canonical or props.get('PLATFORM_NAME') or targets):
            raise ValueError(f'Cannot establish iPhoneOS device platform from {name}')
        target = targets.get('iphoneos', {})
        if not isinstance(target, dict) or ('Archs' in target and
                (not isinstance(target['Archs'], list) or 'arm64' not in target['Archs'])):
            raise ValueError('SDK does not declare arm64 for iphoneos')
        found = found or data
    if not found:
        raise ValueError('Missing SDKSettings.json or SDKSettings.plist')
    if expected and version_tuple(expected) != version_tuple(found['Version']):
        raise ValueError(f"Expected iPhoneOS SDK {expected}, found {found['Version']}")
    return found


def check_deployment(sdk_version, minimum, sdkroot='iphoneos'):
    match = re.fullmatch(r'iphoneos([0-9.]+)?', sdkroot)
    if not match or (match[1] and version_tuple(match[1]) != version_tuple(sdk_version)):
        raise ValueError(f'SDKROOT={sdkroot} does not match iphoneos{sdk_version}')
    if version_tuple(minimum) > version_tuple(sdk_version):
        raise ValueError(f'iOS deployment target {minimum} exceeds SDK {sdk_version}')


def inspect_sdk(sdk_path, env=None):
    """Check baseline device SDK inputs. Optional frameworks depend on the target."""
    start = time.monotonic()
    sdk = Path(sdk_path).expanduser().resolve()
    expected = (os.environ if env is None else env).get('TRIDOCK_IOS_SDK_VERSION', '').strip()
    result = dict(path=str(sdk), exists=sdk.is_dir(), ready=False, version=None, expected_version=expected or None,
                  canonical_name=None, default_deployment_target=None, has_target_conditionals=False,
                  frameworks={}, missing=[], nonstandard_tbd_arches=[])
    if not sdk.is_dir():
        result['missing'].append('sdk directory not found')
        result['ms'] = round((time.monotonic() - start) * 1000, 2)
        return result
    try:
        settings = sdk_settings(sdk)
        result['version'] = settings['Version']
        result['canonical_name'] = settings.get('CanonicalName')
        result['default_deployment_target'] = (settings.get('DefaultProperties', {}).get('IPHONEOS_DEPLOYMENT_TARGET')
                                               or settings.get('DefaultDeploymentTarget'))
        if expected and version_tuple(expected) != version_tuple(result['version']):
            raise ValueError(f"Expected iPhoneOS SDK {expected}, found {result['version']}")
    except ValueError as exc:
        result['missing'].append(str(exc))

    tc = sdk / 'usr/include/TargetConditionals.h'
    result['has_target_conditionals'] = tc.is_file() and tc.stat().st_size > 0
    if not result['has_target_conditionals']:
        result['missing'].append('usr/include/TargetConditionals.h')

    for rel in REQUIRED_SDK_TBDS + OPTIONAL_SDK_TBDS:
        fw_name = Path(rel).stem
        present = (sdk / rel).is_file() and (sdk / rel).stat().st_size > 0
        result['frameworks'][fw_name] = present
        if not present and rel in REQUIRED_SDK_TBDS:
            result['missing'].append(rel)

    swift_dir = sdk / 'usr/lib/swift'
    result['has_swift_stdlib_tbd'] = any(swift_dir.glob('*.tbd'))
    # Detect newer Apple proprietary TAPI arch tokens (e.g. arm64e.x1-ios in Xcode 27+)
    # that upstream LLVM ld64.lld may need normalized in a non-destructive shim view.
    nonstandard_tbd_arches = set()
    tbd_probes = [
        sdk / 'usr/lib/libSystem.tbd',
        sdk / 'System/Library/Frameworks/Foundation.framework/Foundation.tbd',
        sdk / 'System/Library/Frameworks/UIKit.framework/UIKit.tbd',
    ]
    for tbd_p in tbd_probes:
        if tbd_p.is_file():
            text = tbd_p.read_text(errors='replace')
            nonstandard_tbd_arches.update(re.findall(r'\barm64e\.[A-Za-z0-9_]+-ios\b', text))
    result['nonstandard_tbd_arches'] = sorted(nonstandard_tbd_arches)
    result['ready'] = not result['missing']
    result['ms'] = round((time.monotonic() - start) * 1000, 2)
    return result


def sdk_cache_key(info):
    return hashlib.sha256(f"{info['path']}|{info['version']}".encode()).hexdigest()[:20]


def normalize_tbd_text(text):
    """Strip non-standard Apple sub-arch tokens (e.g. arm64e.x1-ios) for upstream ld64.lld."""
    cleaned = re.sub(r',\s*arm64e\.[A-Za-z0-9_]+-ios\b', '', text)
    cleaned = re.sub(r'\barm64e\.[A-Za-z0-9_]+-ios\s*,\s*', '', cleaned)
    return cleaned


def prepare_tbd_compat_sysroot(sdk_path, out_dir):
    """Build a lightweight symlink sysroot with normalized .tbd files only when needed.

    Leaves the source SDK 100% untouched. Uses fingerprint caching so warm calls take < 5 ms.
    """
    start = time.monotonic()
    sdk = Path(sdk_path).expanduser().resolve()
    info = inspect_sdk(sdk)
    if not info['ready']:
        raise ValueError('Invalid iPhoneOS SDK: ' + str(info['missing']))
    if not info['nonstandard_tbd_arches']:
        return {'path': str(sdk), 'normalized': False, 'files': 0, 'cached': True,
                'ms': round((time.monotonic() - start) * 1000, 2)}
    out = Path(out_dir).expanduser().resolve()
    fp = hashlib.sha256(f"{sdk}|{info['version']}|{info['nonstandard_tbd_arches']}".encode()).hexdigest()[:20]
    stamp = out / '.tbd-compat.fp'
    if stamp.is_file() and stamp.read_text().strip() == fp:
        return {'path': str(out), 'normalized': True, 'cached': True,
                'ms': round((time.monotonic() - start) * 1000, 2)}
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    count = 0
    for item in sdk.iterdir():
        if item.name not in ('usr', 'System'):
            (out / item.name).symlink_to(item)
    for rel_root in ('usr', 'System'):
        src_root = sdk / rel_root
        if not src_root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(src_root):
            rel_dir = Path(dirpath).relative_to(sdk)
            dst_dir = out / rel_dir
            dst_dir.mkdir(parents=True, exist_ok=True)
            for d in list(dirnames):
                src_d = Path(dirpath) / d
                if d in ('include', 'Headers', 'PrivateHeaders', 'Modules') or d.endswith('.swiftmodule'):
                    (dst_dir / d).symlink_to(src_d)
                    dirnames.remove(d)
            for f in filenames:
                src_f = Path(dirpath) / f
                dst_f = dst_dir / f
                if f.endswith('.tbd'):
                    raw = src_f.read_text(errors='replace')
                    patched = normalize_tbd_text(raw)
                    if patched != raw:
                        dst_f.write_text(patched, encoding='utf-8')
                        count += 1
                    else:
                        dst_f.symlink_to(src_f)
                else:
                    dst_f.symlink_to(src_f)
    stamp.write_text(fp + '\n', encoding='utf-8')
    return {'path': str(out), 'normalized': True, 'files': count, 'cached': False,
            'ms': round((time.monotonic() - start) * 1000, 2)}


def _tree_fingerprint(roots):
    sha = hashlib.sha256()
    for root in sorted(Path(r).resolve() for r in roots):
        sha.update(str(root).encode('utf-8'))
        if not root.is_dir():
            sha.update(b':MISSING\n')
            continue
        # Immutable Apple SDK trees have SDKSettings.{json,plist} within 3 ancestor levels;
        # fingerprint top-level entries + settings file to keep warm checks < 2 ms.
        settings = None
        for anc in (root, *list(root.parents)[:3]):
            for fname in ('SDKSettings.json', 'SDKSettings.plist'):
                cand = anc / fname
                if cand.is_file():
                    settings = cand
                    break
            if settings is not None:
                break
        if settings is not None:
            try:
                st_s = settings.stat()
                st_r = root.stat()
                entries = sorted(p.name for p in root.iterdir())
                sha.update(f'SDK|{settings}|{st_s.st_size}|{st_s.st_mtime_ns}|{st_r.st_mtime_ns}|{len(entries)}\n'.encode('utf-8'))
                continue
            except OSError:
                pass
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            try:
                st = os.stat(dirpath)
                sha.update(f'{dirpath}|{st.st_mtime_ns}|{len(dirnames)}|{len(filenames)}\n'.encode('utf-8'))
            except OSError:
                continue
    return sha.hexdigest()[:24]


def _vfs_dir_node(directory):
    contents = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError:
        return None
    for entry in entries:
        if entry.is_symlink():
            if entry.is_dir():
                sub = _vfs_dir_node(entry)
                if sub:
                    contents.append(sub)
            elif entry.is_file():
                contents.append({
                    'type': 'file',
                    'name': entry.name,
                    'external-contents': str(entry.resolve()),
                })
        elif entry.is_dir():
            sub = _vfs_dir_node(entry)
            if sub:
                contents.append(sub)
        elif entry.is_file():
            contents.append({
                'type': 'file',
                'name': entry.name,
                'external-contents': str(entry),
            })
    return {'type': 'directory', 'name': directory.name, 'contents': contents}


def ensure_vfs_overlay(roots, out_file):
    """Generate or incrementally reuse a case-insensitive Clang VFS overlay.

    Clang accepts JSON syntax as valid YAML 1.2 for -ivfsoverlay, which keeps
    serialization fast, unambiguous and free of third-party YAML packages.
    """
    start = time.monotonic()
    resolved = [Path(r).resolve() for r in roots if Path(r).is_dir()]
    out = Path(out_file).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    fp = _tree_fingerprint(resolved)
    fp_file = out.with_suffix(out.suffix + '.fp')
    if out.is_file() and out.stat().st_size > 0 and fp_file.is_file():
        if fp_file.read_text().strip() == fp:
            return {
                'path': str(out),
                'roots': [str(r) for r in resolved],
                'fingerprint': fp,
                'cached': True,
                'ms': round((time.monotonic() - start) * 1000, 2),
            }

    vfs_roots = []
    for root in resolved:
        node = _vfs_dir_node(root)
        if node:
            node['name'] = str(root)
            vfs_roots.append(node)
    payload = {
        'version': 0,
        'case-sensitive': False,
        'use-external-names': True,
        'roots': vfs_roots,
    }
    tmp = out.with_suffix(out.suffix + f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(payload, separators=(',', ':')) + '\n', encoding='utf-8')
    tmp.replace(out)
    fp_file.write_text(fp + '\n', encoding='utf-8')
    return {
        'path': str(out),
        'roots': [str(r) for r in resolved],
        'fingerprint': fp,
        'cached': False,
        'ms': round((time.monotonic() - start) * 1000, 2),
    }


def _escape_strings_text(text):
    return (
        text.replace('\\', '\\\\')
        .replace('"', '\\"')
        .replace('\n', '\\n')
        .replace('\r', '\\r')
        .replace('\t', '\\t')
    )


def compile_xcstrings(src_path, out_dir):
    """Compile an Apple .xcstrings catalog into .lproj/*.strings & .stringsdict."""
    start = time.monotonic()
    src = Path(src_path).resolve()
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    raw = src.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()[:24]
    bundle = next((d for d in (out, *out.parents) if d.suffix in ('.app','.appex','.bundle')), out)
    state = bundle.parent / '.tridock-strings' / hashlib.sha256(str(out).encode()).hexdigest()
    state.mkdir(parents=True, exist_ok=True)
    stamp = state / f'{src.stem}.sha'
    manifest = state / f'{src.stem}.json'
    if stamp.is_file() and manifest.is_file() and stamp.read_text().strip() == digest:
        prev = json.loads(manifest.read_text())
        if (prev.get('sha256') and set(prev['sha256']) == set(prev.get('files', []))
                and all(Path(rel).name in (src.stem+'.strings',src.stem+'.stringsdict')
                        and len(Path(rel).parts)==2 and Path(rel).parent.suffix=='.lproj'
                        and (out/rel).is_file() and (out/rel).resolve().is_relative_to(out)
                        and hashlib.sha256((out/rel).read_bytes()).hexdigest()==value
                        for rel,value in prev['sha256'].items())):
            prev['cached'] = True
            prev['ms'] = round((time.monotonic() - start) * 1000, 2)
            return prev

    data = json.loads(raw.decode('utf-8'))
    table = src.stem
    source_lang = data.get('sourceLanguage', 'en')
    strings_map = data.get('strings') or {}
    per_lang_strings = {}
    per_lang_plurals = {}

    for key, entry in strings_map.items():
        locs = (entry or {}).get('localizations') or {}
        if not locs:
            per_lang_strings.setdefault(source_lang, {})[key] = key
            continue
        for lang, loc in locs.items():
            if not isinstance(loc, dict):
                continue
            unit = loc.get('stringUnit')
            if isinstance(unit, dict) and isinstance(unit.get('value'), str):
                per_lang_strings.setdefault(lang, {})[key] = unit['value']
            variations = loc.get('variations') or {}
            plural = variations.get('plural')
            if isinstance(plural, dict):
                rule = {
                    'NSStringLocalizedFormatKey': '%#@value@',
                    'value': {'NSStringFormatSpecTypeKey': 'NSStringPluralRuleType',
                              'NSStringFormatValueTypeKey': 'd'},
                }
                for form, spec in plural.items():
                    val = ((spec or {}).get('stringUnit') or {}).get('value')
                    if isinstance(val, str):
                        rule['value'][form] = val
                if len(rule['value']) > 2:
                    per_lang_plurals.setdefault(lang, {})[key] = rule

    written = []
    for lang in set(per_lang_strings) | set(per_lang_plurals):
        if not re.fullmatch(r'[a-zA-Z0-9_-]+',lang) or (out / (lang+'.lproj')).is_symlink():
            raise ValueError('Invalid localization path')
    for lang, mapping in sorted(per_lang_strings.items()):
        lproj = out / f'{lang}.lproj'
        lproj.mkdir(parents=True, exist_ok=True)
        lines = [f'"{_escape_strings_text(k)}" = "{_escape_strings_text(v)}";'
                 for k, v in sorted(mapping.items())]
        target = lproj / f'{table}.strings'
        if target.is_symlink():
            raise ValueError('Invalid localization destination')
        target.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        written.append(target.relative_to(out).as_posix())
    for lang, mapping in sorted(per_lang_plurals.items()):
        lproj = out / f'{lang}.lproj'
        lproj.mkdir(parents=True, exist_ok=True)
        target = lproj / f'{table}.stringsdict'
        if target.is_symlink():
            raise ValueError('Invalid localization destination')
        target.write_bytes(plistlib.dumps(mapping, fmt=plistlib.FMT_BINARY))
        written.append(target.relative_to(out).as_posix())

    report = {
        'source': str(src),
        'table': table,
        'source_language': source_lang,
        'languages': sorted(set(per_lang_strings) | set(per_lang_plurals)),
        'files': sorted(written),
        'sha256': {rel:hashlib.sha256((out/rel).read_bytes()).hexdigest() for rel in written},
        'cached': False,
        'ms': round((time.monotonic() - start) * 1000, 2),
    }
    manifest.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    stamp.write_text(digest + '\n', encoding='utf-8')
    return report


def _find_llvm_tool(name):
    for cand in (
        f'/usr/lib/llvm-22/bin/{name}',
        shutil.which(f'{name}-22'),
        shutil.which(name),
    ):
        if cand and Path(cand).is_file():
            return str(cand)
    return None


def _nm_command():
    found = _find_llvm_tool('llvm-nm')
    if found:
        return [found]
    if shutil.which('xcrun'):
        return ['xcrun', 'nm']
    return ['nm']


def audit_swift_abi(sdk_path, binaries, arch='arm64', prefixes=('7SwiftUI', '11SwiftUICore', '9WidgetKit')):
    """Compare Swift framework symbol references against target SDK .tbd exports."""
    start = time.monotonic()
    sdk = Path(sdk_path).expanduser().resolve()
    nm = _nm_command()
    pat = re.compile(r'^_\$s(?:' + '|'.join(prefixes) + r')\S+', re.M)
    tbd_pat = re.compile(r'_\$s(?:' + '|'.join(prefixes) + r')[\w$]+')

    def read_syms(path, undef):
        if Path(nm[0]).name.startswith('llvm-nm'):
            cmd = [nm[0], f'--arch={arch}', '--extern-only', '--just-symbol-name',
                   '--undefined-only' if undef else '--defined-only', str(path)]
        else:
            cmd = [*nm, '-arch', arch, '-g', '-j', '-u' if undef else '-U', str(path)]
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.PIPE)
        return set(pat.findall(out))

    needed = set()
    defined = set()
    for b in binaries:
        needed.update(read_syms(b, True))
        defined.update(read_syms(b, False))
    required = needed - defined

    provided = set()
    exports = {}
    for fw in ('SwiftUI', 'SwiftUICore', 'WidgetKit'):
        for cand in (
            sdk / f'System/Library/Frameworks/{fw}.framework/{fw}.tbd',
            sdk / f'System/Library/PrivateFrameworks/{fw}.framework/{fw}.tbd',
            sdk / f'usr/lib/swift/libswift{fw}.tbd',
        ):
            if cand.is_file():
                found = set(tbd_pat.findall(cand.read_text(errors='replace')))
                exports[cand.relative_to(sdk).as_posix()] = len(found)
                provided.update(found)
    absent = sorted(required - provided)
    return {
        'sdk': str(sdk),
        'arch': arch,
        'required': len(required),
        'exports': exports,
        'absent': len(absent),
        'missing_symbols': absent,
        'ms': round((time.monotonic() - start) * 1000, 2),
    }


def _compiler_sig(compiler):
    try:
        out = subprocess.check_output([compiler, '--version'], text=True, stderr=subprocess.STDOUT)
        return out.splitlines()[0] if out else compiler
    except (OSError, subprocess.SubprocessError):
        return compiler


def _publish_file(path, dest):
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as fp:
        temp = Path(fp.name)
    try:
        shutil.copyfile(path, temp)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def compile_objc_objects(sources, sdk_path, out_dir, min_os='13.0', include_dirs=(),
                         framework_dirs=(), extra_flags=(), vfs_overlay=None,
                         obj_cache_dir=None, clang=None):
    """Compile C/ObjC/ObjC++ sources for arm64-apple-ios with content-hash caching."""
    compiler = clang or _find_llvm_tool('clang') or 'clang'
    sig = _compiler_sig(compiler)
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cache_dir = Path(obj_cache_dir).resolve() if obj_cache_dir else None
    if cache_dir:
        cache_dir.mkdir(parents=True, exist_ok=True)

    sdk_p = Path(sdk_path).resolve()
    base_flags = [
        '-target', f'arm64-apple-ios{min_os}',
        '-isysroot', str(sdk_p),
        '-fobjc-arc', '-fblocks',
    ]
    sub_fw = sdk_p / 'System/Library/SubFrameworks'
    if sub_fw.is_dir():
        base_flags += ['-F', str(sub_fw)]
    if vfs_overlay:
        base_flags += ['-ivfsoverlay', str(Path(vfs_overlay).resolve())]
    for d in include_dirs:
        base_flags += ['-I', str(Path(d).resolve())]
    for d in framework_dirs:
        base_flags += ['-F', str(Path(d).resolve())]
    base_flags += list(extra_flags)

    objects = []
    hits = 0
    compiled = 0
    for src in sources:
        src_p = Path(src).resolve()
        identity = hashlib.sha256(str(src_p).encode()).hexdigest()[:20]
        obj_p = out / f'{src_p.stem}-{identity}.o'
        cached_obj = None
        # The preprocessor sees headers, forced includes, line markers and __has_include.
        # Explicit modules/PCH have additional inputs. Leave those to the compiler.
        if cache_dir and not any(f.startswith(('-fmodule', '-include-pch', '@', '-g', '-Xclang'))
                                 for f in base_flags):
            pp = subprocess.check_output([compiler, *base_flags, '-E', '-dD', str(src_p)])
            h = hashlib.sha256(json.dumps([str(compiler), sig, base_flags, str(src_p)]).encode())
            h.update(pp)
            cached_obj = cache_dir / (h.hexdigest() + '.o')
        if cached_obj and cached_obj.is_file() and cached_obj.stat().st_size > 0:
            _publish_file(cached_obj, obj_p)
            hits += 1
        else:
            cmd = [compiler, *base_flags, '-c', str(src_p), '-o', str(obj_p)]
            subprocess.run(cmd, check=True)
            if cached_obj:
                _publish_file(obj_p, cached_obj)
            compiled += 1
        objects.append(obj_p)
    return {'objects': [str(p) for p in objects], 'cache_hits': hits, 'compiled': compiled}


def _lld_major_version(path):
    try:
        out = subprocess.check_output([str(path), '--version'], text=True, stderr=subprocess.STDOUT)
        m = re.search(r'LLD\s+(\d+)\.', out)
        return int(m.group(1)) if m else 0
    except (OSError, subprocess.SubprocessError):
        return 0


def _resolve_linker(linker=None):
    if linker:
        return [str(linker)]
    classic = os.getenv('TRIDOCK_IOS_LD64', '').strip()
    if classic:
        path = Path(classic).resolve(strict=True)
        version = subprocess.check_output([str(path), '-v'], stderr=subprocess.STDOUT, text=True)
        if 'PROJECT:ld64-' not in version or 'arm64' not in version or 'TAPI support' not in version:
            raise ValueError('Expected a Linux ld64 build with arm64 and TAPI support')
        return [str(path)]
    candidates = []
    llvm_lld = Path('/usr/lib/llvm-22/bin/ld64.lld')
    if llvm_lld.is_file():
        candidates.append(llvm_lld)
    found = shutil.which('ld64.lld')
    if found:
        candidates.append(Path(found))
    for cand in candidates:
        if _lld_major_version(cand) >= 21:
            return [str(cand)]
    raise FileNotFoundError('ld64.lld (>= 21) not found')


def _resolve_swiftc(swiftc=None):
    if swiftc:
        return str(swiftc)
    found = shutil.which('swiftc')
    if found:
        return found
    home = Path(os.getenv('TRIDOCK_HOME', Path.cwd() / '.tridock')).resolve()
    pref_ver = os.getenv('TRIDOCK_SWIFT_VERSION', '6.4.4').strip()
    pref = home / f'swift-{pref_ver}/usr/bin/swiftc'
    if pref.is_file():
        return str(pref)
    for cand in sorted(home.glob('swift-*/usr/bin/swiftc'), reverse=True):
        if cand.is_file():
            return str(cand)
    raise FileNotFoundError('swiftc not found')


def _ensure_darwin_swift_resource_dir(compiler, home_dir):
    """Build a Darwin-safe Swift resource-dir on Linux without corelibs header shadowing.

    Linux Swift toolchains ship host `os/`, `dispatch/`, `CoreFoundation/`, and `Block/`
    headers directly under `usr/lib/swift/`. When cross-compiling against Apple's
    iPhoneOS.sdk, those Linux headers shadow SDK headers (e.g. `os/object.h`).
    Symlinking only `clang`, `shims`, `host`, and `migrator` gives clean Apple SDK builds.
    """
    comp_p = Path(compiler).resolve()
    swift_lib = comp_p.parents[1] / 'lib/swift'
    if not (swift_lib / 'shims').is_dir():
        return None
    key = hashlib.sha256(str(swift_lib).encode('utf-8')).hexdigest()[:12]
    res_dir = Path(home_dir).resolve() / f'swift-darwin-res-{key}'
    res_dir.mkdir(parents=True, exist_ok=True)
    for sub in ('clang', 'shims', 'host', 'migrator'):
        src = swift_lib / sub
        dst = res_dir / sub
        if src.exists() and not dst.exists():
            os.symlink(src, dst)
    return res_dir


def compile_swift_objects(sources, sdk_path, out_dir, module_name, min_os='15.0',
                          framework_dirs=(), include_dirs=(), bridging_header=None,
                          extra_flags=(), vfs_overlay=None, obj_cache_dir=None,
                          module_cache_dir=None, swiftc=None, parse_as_library=True):
    """Cross-compile Swift sources for arm64-apple-ios with content-hash caching."""
    compiler = _resolve_swiftc(swiftc)
    sig = _compiler_sig(compiler)
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cache_dir = Path(obj_cache_dir).resolve() if obj_cache_dir else None
    if cache_dir:
        cache_dir.mkdir(parents=True, exist_ok=True)
    mod_cache = Path(module_cache_dir).resolve() if module_cache_dir else (out / 'module-cache')
    mod_cache.mkdir(parents=True, exist_ok=True)

    sdk_p = Path(sdk_path).resolve()
    base_flags = [
        '-target', f'arm64-apple-ios{min_os}',
        '-sdk', str(sdk_p),
        '-module-name', module_name,
        '-module-cache-path', str(mod_cache),
    ]
    if sys.platform.startswith('linux'):
        home = Path(os.getenv('TRIDOCK_HOME', Path.cwd() / '.tridock')).resolve()
        darwin_res = _ensure_darwin_swift_resource_dir(compiler, home)
        if darwin_res:
            base_flags += ['-resource-dir', str(darwin_res), '-I', str(darwin_res / 'shims')]
        macro_plugin = Path(__file__).resolve().parent / 'swift_macro_plugin.py'
        if macro_plugin.is_file():
            for mod in ('SwiftUIMacros', 'PreviewsMacros'):
                base_flags += ['-load-plugin-executable', f'{macro_plugin}#{mod}']
    sub_fw = sdk_p / 'System/Library/SubFrameworks'
    if sub_fw.is_dir():
        base_flags += ['-F', str(sub_fw)]
    if parse_as_library:
        base_flags.append('-parse-as-library')
    if len(sources) > 1:
        base_flags.append('-whole-module-optimization')
    if vfs_overlay:
        base_flags += ['-Xcc', '-ivfsoverlay', '-Xcc', str(Path(vfs_overlay).resolve())]
    for d in framework_dirs:
        base_flags += ['-F', str(Path(d).resolve())]
    for d in include_dirs:
        base_flags += ['-I', str(Path(d).resolve())]
    if bridging_header:
        base_flags += ['-import-objc-header', str(Path(bridging_header).resolve())]
    base_flags += list(extra_flags)

    src_paths = [Path(s).resolve() for s in sources]
    # Only swiftc can validate transitive Swift modules, plugins and bridging headers.
    obj_p = out / f'{module_name}.o'
    cmd = [compiler, *base_flags, '-emit-object', *[str(p) for p in src_paths], '-o', str(obj_p)]
    subprocess.run(cmd, check=True)
    return {'objects': [str(obj_p)], 'cache_hits': 0, 'compiled': 1, 'compiler': sig}


def _classify_framework_binary(bin_path):
    """Classify a framework binary as dylib, static-ar, llvm-bitcode, or macho-object."""
    try:
        head = Path(bin_path).read_bytes()[:4096]
    except OSError:
        return 'unknown'
    if head.startswith(b'!<arch>\n'):
        # Check first few members for LLVM bitcode wrapper (0x0b17c0de)
        offset = 8
        for _ in range(8):
            if offset + 60 > len(head):
                break
            hdr = head[offset:offset + 60]
            if hdr[-2:] != b'`\n':
                break
            try:
                n = int(hdr[48:58])
            except ValueError:
                break
            part = head[offset + 60:offset + 60 + n]
            if hdr.startswith(b'#1/'):
                try:
                    part = part[int(hdr[3:16]):]
                except ValueError:
                    pass
            if part[:4] in (b'\xde\xc0\x17\x0b', b'BC\xc0\xde'):
                return 'llvm-bitcode'
            offset += 60 + n + n % 2
        return 'static-ar'
    try:
        info = inspect_macho(bin_path)
        ft = info['slices'][0]['filetype'] if info['slices'] else 'unknown'
        return ft
    except ValueError:
        return 'unknown'


def resolve_device_frameworks(search_roots):
    """Resolve arm64-apple-ios device framework paths from Pod / XCFramework trees."""
    start = time.monotonic()
    framework_dirs = []
    seen_dirs = set()
    static_fws = []
    dynamic_fws = []
    bitcode_fws = []
    resource_bundles = []

    def add_fw(fw_dir):
        name = fw_dir.stem
        bin_path = fw_dir / name
        if not bin_path.is_file():
            return
        parent = str(fw_dir.parent.resolve())
        if parent not in seen_dirs:
            seen_dirs.add(parent)
            framework_dirs.append(parent)
        kind = _classify_framework_binary(bin_path)
        entry = {'name': name, 'path': str(fw_dir.resolve()), 'binary': str(bin_path.resolve()), 'kind': kind}
        if kind == 'dylib':
            dynamic_fws.append(entry)
        elif kind == 'llvm-bitcode':
            bitcode_fws.append(entry)
        else:
            static_fws.append(entry)

    for raw_root in search_roots:
        root = Path(raw_root).expanduser().resolve()
        if not root.is_dir():
            continue
        for dirpath, dirnames, _ in os.walk(root):
            dirnames.sort()
            dp = Path(dirpath)
            for d in list(dirnames):
                child = dp / d
                if d.endswith('.xcframework'):
                    info_p = child / 'Info.plist'
                    if info_p.is_file():
                        try:
                            libs = plistlib.loads(info_p.read_bytes()).get('AvailableLibraries', [])
                        except (OSError, ValueError, plistlib.InvalidFileException):
                            libs = []
                        for lib in libs:
                            if lib.get('SupportedPlatform') == 'ios' and not lib.get('SupportedPlatformVariant'):
                                fw = child / lib['LibraryIdentifier'] / lib['LibraryPath']
                                if fw.is_dir() and fw.suffix == '.framework':
                                    add_fw(fw)
                    dirnames.remove(d)
                elif d.endswith('.framework'):
                    add_fw(child)
                    dirnames.remove(d)
                elif d.endswith('.bundle'):
                    resource_bundles.append(str(child.resolve()))
                    dirnames.remove(d)

    return {
        'framework_dirs': framework_dirs,
        'static_frameworks': static_fws,
        'dynamic_frameworks': dynamic_fws,
        'bitcode_frameworks': bitcode_fws,
        'resource_bundles': sorted(set(resource_bundles)),
        'ms': round((time.monotonic() - start) * 1000, 2),
    }


def audit_bitcode_archive(archive_path, llvm_dis=None):
    """Inspect LLVM bitcode members inside a static library and optionally test llvm-dis."""
    start = time.monotonic()
    p = Path(archive_path).expanduser().resolve()
    raw = p.read_bytes()
    triples = sorted(set(m.decode() for m in re.findall(rb'(?:arm64|x86_64|aarch64)-apple-ios[0-9.]*', raw)))
    producers = sorted(set(
        m.decode(errors='replace')
        for m in re.findall(rb'Apple (?:clang|Swift) version [0-9.]+(?:\s*\([^)]+\))?', raw)
    ))
    bc_members = 0
    first_bc = None
    if raw.startswith(b'!<arch>\n'):
        offset = 8
        while offset + 60 <= len(raw):
            hdr = raw[offset:offset + 60]
            if hdr[-2:] != b'`\n':
                break
            n = int(hdr[48:58])
            part = raw[offset + 60:offset + 60 + n]
            if hdr.startswith(b'#1/'):
                part = part[int(hdr[3:16]):]
            if part[:4] in (b'\xde\xc0\x17\x0b', b'BC\xc0\xde'):
                bc_members += 1
                if first_bc is None:
                    first_bc = part
            offset += 60 + n + n % 2
    elif raw[:4] in (b'\xde\xc0\x17\x0b', b'BC\xc0\xde'):
        bc_members = 1
        first_bc = raw

    dis_ok = None
    dis_error = None
    dis_bin = llvm_dis if llvm_dis is not None else _find_llvm_tool('llvm-dis')
    if dis_bin == '':
        dis_bin = None
    if first_bc is not None and dis_bin:
        bc_payload = first_bc
        if first_bc[:4] == b'\xde\xc0\x17\x0b' and len(first_bc) >= 20:
            _, _, bc_off, bc_size, _ = struct.unpack_from('<IIIII', first_bc, 0)
            bc_payload = first_bc[bc_off:bc_off + bc_size]
        proc = subprocess.run([dis_bin, '-', '-o', '/dev/null'], input=bc_payload,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        dis_ok = proc.returncode == 0
        if not dis_ok:
            dis_error = proc.stderr.decode(errors='replace').strip()[:240]

    return {
        'path': str(p),
        'bitcode_members': bc_members,
        'triples': triples,
        'producers': producers,
        'llvm_dis': dis_bin,
        'llvm_dis_ok': dis_ok,
        'llvm_dis_error': dis_error,
        'ms': round((time.monotonic() - start) * 1000, 2),
    }


def archive_contains_bitcode(path):
    """Inspect every member header in a thin or fat arm64 archive without reading multi-GB payloads."""
    import mmap
    with Path(path).open('rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        if size < 8:
            return False
        with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            start, end = 0, size
            if data[:4] in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
                count = struct.unpack_from('>I',data,4)[0]
                stride = 20 if data[3]==0xbe else 32
                if count > (size-8)//stride:
                    raise ValueError('Invalid universal header: ' + str(path))
                for i in range(count):
                    frame = 8 + i*stride
                    if struct.unpack_from('>I',data,frame)[0]==0x0100000c:
                        start, length = struct.unpack_from('>II' if stride==20 else '>QQ',data,frame+8)
                        end = start + length
                        if end > size or start < 8 + count*stride:
                            raise ValueError('Invalid arm64 range: ' + str(path))
                        break
                else:
                    return False
            if data[start:start+8]!=b'!<arch>\n':
                return False
            pos = start + 8
            found = False
            while pos < end:
                hdr = data[pos:pos+60]
                if len(hdr)!=60 or hdr[58:]!=b'`\n':
                    raise ValueError('Invalid archive member header: ' + str(path))
                size = int(hdr[48:58])
                extra = int(hdr[3:16]) if hdr.startswith(b'#1/') else 0
                pos += 60
                if not 0 <= extra <= size or pos+size>end:
                    raise ValueError('Truncated archive member: ' + str(path))
                if size-extra>=4 and data[pos+extra:pos+extra+4] in (b'\xde\xc0\x17\x0b', b'BC\xc0\xde'):
                    found = True
                pos += size + size%2
            return found


def materialize_bitcode_archive(archive_path, cache_dir, min_os='15.0', jobs=4):
    """Materialize LLVM bitcode members in an archive into standard arm64 Mach-O .a.

    Uses mmap slicing + SHA256 content caching so multi-GB universal archives never load
    wholly into RAM and each bitcode archive is compiled once and reused in < 1 ms.
    """
    import mmap
    start = time.monotonic()
    src = Path(archive_path).expanduser().resolve()
    with src.open('rb') as stream:
        fsize = os.fstat(stream.fileno()).st_size
        if fsize < 8:
            return {'source': str(src), 'output': str(src), 'materialized': False, 'cached': True, 'ms': 0.0}
        with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            ar_start, ar_end = 0, fsize
            if mm[:4] in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
                nfat = struct.unpack_from('>I', mm, 4)[0]
                stride = 20 if mm[3] == 0xbe else 32
                for i in range(nfat):
                    cputype = struct.unpack_from('>I', mm, 8 + i * stride)[0]
                    if cputype == 0x0100000c:
                        off = struct.unpack_from('>I' if stride == 20 else '>Q', mm, 8 + i * stride + 8)[0]
                        sz = struct.unpack_from('>I' if stride == 20 else '>Q', mm, 8 + i * stride + (12 if stride == 20 else 16))[0]
                        ar_start, ar_end = off, off + sz
                        break
            if mm[ar_start:ar_start + 8] != b'!<arch>\n':
                return {'source': str(src), 'output': str(src), 'materialized': False, 'cached': True, 'ms': 0.0}

            member_spans = []
            offset = ar_start + 8
            idx = 0
            has_bc = False
            while offset + 60 <= ar_end:
                hdr = mm[offset:offset + 60]
                if hdr[-2:] != b'`\n':
                    break
                n = int(hdr[48:58])
                data_start = offset + 60
                data_end = data_start + n
                name = hdr[:16].decode('utf-8', errors='replace').strip()
                if hdr.startswith(b'#1/'):
                    nlen = int(hdr[3:16])
                    name = mm[data_start:data_start + nlen].rstrip(b'\x00').decode('utf-8', errors='replace')
                    data_start += nlen
                offset += 60 + n + n % 2
                if name.startswith('__.SYMDEF') or name in ('/', '//'):
                    continue
                if data_end - data_start >= 4 and mm[data_start:data_start + 4] in (b'\xde\xc0\x17\x0b', b'BC\xc0\xde'):
                    has_bc = True
                member_spans.append((idx, name, data_start, data_end))
                idx += 1

            if not has_bc:
                return {'source': str(src), 'output': str(src), 'materialized': False, 'cached': True, 'ms': 0.0}

            opt_bin = _find_llvm_tool('opt')
            llc_bin = _find_llvm_tool('llc')
            ar_bin = _find_llvm_tool('llvm-ar')
            if not (opt_bin and llc_bin and ar_bin):
                raise FileNotFoundError('opt, llc and llvm-ar (>= 21) are required to materialize bitcode')

            recipe = [min_os, 'verify-llc-O1-v2', *[(x, _compiler_sig(x)) for x in (opt_bin, llc_bin, ar_bin)]]
            h = hashlib.sha256(json.dumps(recipe).encode())
            chunk = 1024 * 1024
            pos = ar_start
            while pos < ar_end:
                nxt = min(pos + chunk, ar_end)
                h.update(mm[pos:nxt])
                pos = nxt
            key = h.hexdigest()
            cdir = Path(cache_dir).expanduser().resolve()
            cdir.mkdir(parents=True, exist_ok=True)
            out_a = cdir / f'{src.stem}-{key}.a'
            if out_a.is_file() and out_a.stat().st_size > 0:
                return {'source': str(src), 'output': str(out_a), 'materialized': True,
                        'cached': True, 'ms': round((time.monotonic() - start) * 1000, 2)}

            from concurrent.futures import ThreadPoolExecutor
            import tempfile

            with tempfile.TemporaryDirectory(prefix='tridock-bc-') as tmp:
                work = Path(tmp)

                def convert_one(item):
                    i, name, d_start, d_end = item
                    part = mm[d_start:d_end]
                    safe = re.sub(r'[^A-Za-z0-9._-]', '_', Path(name).name) or f'm{i}.o'
                    obj_p = work / f'{i:04d}_{safe}'
                    if part[:4] not in (b'\xde\xc0\x17\x0b', b'BC\xc0\xde'):
                        obj_p.write_bytes(part)
                        return str(obj_p)
                    bc_payload = part
                    if part[:4] == b'\xde\xc0\x17\x0b' and len(part) >= 20:
                        _, _, bc_off, bc_size, _ = struct.unpack_from('<IIIII', part, 0)
                        bc_payload = part[bc_off:bc_off + bc_size]
                    p_opt = subprocess.run(
                        [opt_bin, '--passes=verify', '-o', '-'],
                        input=bc_payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    )
                    if p_opt.returncode or not p_opt.stdout:
                        raise ValueError(f'{src}({name}) LLVM verification failed: {p_opt.stderr.decode(errors="replace")}')
                    ir_in = p_opt.stdout
                    subprocess.run(
                        [llc_bin, f'-mtriple=arm64-apple-ios{min_os}', '-O1', '-filetype=obj', '-', '-o', str(obj_p)],
                        input=ir_in, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
                    )
                    return str(obj_p)

                with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
                    obj_paths = list(pool.map(convert_one, member_spans))

                tmp_a = cdir / f'.{src.stem}-{key}.{os.getpid()}.a'
                try:
                    subprocess.run([ar_bin, 'rcs', str(tmp_a), *obj_paths], check=True)
                    tmp_a.replace(out_a)
                finally:
                    tmp_a.unlink(missing_ok=True)

            return {'source': str(src), 'output': str(out_a), 'materialized': True,
                    'cached': False, 'members': len(member_spans),
                    'ms': round((time.monotonic() - start) * 1000, 2)}


def _extract_thin_arm64_bytes(raw):
    """Return the arm64 slice bytes from a universal fat Mach-O/archive, or raw as-is."""
    if raw[:4] in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
        nfat = struct.unpack_from('>I', raw, 4)[0]
        stride = 20 if raw[3] == 0xbe else 32
        for i in range(nfat):
            cputype = struct.unpack_from('>I', raw, 8 + i * stride)[0]
            if cputype == 0x0100000c:
                off = struct.unpack_from('>I' if stride == 20 else '>Q', raw, 8 + i * stride + 8)[0]
                sz = struct.unpack_from('>I' if stride == 20 else '>Q', raw, 8 + i * stride + (12 if stride == 20 else 16))[0]
                return raw[off:off + sz], True
    return raw, False


def sanitize_legacy_archive(archive_path, cache_dir, localize_patterns=(), drop_members=(), member_localize=None):
    """Non-destructively sanitize legacy arm64 Mach-O objects or static archives.

    Supports:
    - Localizing leaked internal compiler/obfuscator labels (e.g. `l[0-9]*`) via
      `llvm-objcopy --wildcard --localize-symbol=...` so ld64.lld does not trip on
      duplicate local labels exported by legacy toolchains.
    - Dropping known duplicate object members from an archive via `llvm-ar d`.
    - Localizing specific colliding symbols inside specific archive `.o` members
      (`member_localize={member_name: [sym, ...]}`), preserving all other symbols
      in that member (matching Apple ld64 first-definition-wins semantics).

    Results are SHA256-cached in `cache_dir`; original Pod artifacts are never modified.
    """
    start = time.monotonic()
    src = Path(archive_path).expanduser().resolve()
    raw = src.read_bytes()
    thin, was_fat = _extract_thin_arm64_bytes(raw)
    patterns = tuple(sorted(set(localize_patterns)))
    drops = tuple(sorted(set(drop_members)))
    m_loc = {
        str(k): sorted(set(v))
        for k, v in sorted((member_localize or {}).items())
        if v
    }
    if not patterns and not drops and not m_loc:
        return {'source': str(src), 'output': str(src), 'sanitized': False, 'cached': True, 'ms': 0.0}

    sha = hashlib.sha256()
    sha.update(thin)
    sha.update(b'\0')
    sha.update(json.dumps({'p': patterns, 'd': drops, 'm': m_loc}, sort_keys=True).encode('utf-8'))
    key = sha.hexdigest()[:24]

    is_ar = thin.startswith(b'!<arch>\n')
    ext = '.a' if is_ar else '.o'
    cdir = Path(cache_dir).expanduser().resolve()
    cdir.mkdir(parents=True, exist_ok=True)
    out_p = cdir / f'{src.stem}-{key}{ext}'
    if out_p.is_file() and out_p.stat().st_size > 0:
        return {
            'source': str(src), 'output': str(out_p), 'sanitized': True,
            'cached': True, 'was_fat': was_fat,
            'ms': round((time.monotonic() - start) * 1000, 2),
        }

    tmp_in = cdir / f'.{src.stem}-{key}.{os.getpid()}.in{ext}'
    tmp_out = cdir / f'.{src.stem}-{key}.{os.getpid()}.out{ext}'
    work_dir = cdir / f'.{src.stem}-{key}.{os.getpid()}.work'
    try:
        tmp_in.write_bytes(thin)
        cur = tmp_in
        if patterns:
            objcopy = _find_llvm_tool('llvm-objcopy')
            if not objcopy:
                raise FileNotFoundError('llvm-objcopy is required to localize symbols')
            cmd = [objcopy, '--wildcard']
            for pat in patterns:
                cmd += [f'--localize-symbol={pat}']
            cmd += [str(cur), str(tmp_out)]
            subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            cur = tmp_out
        else:
            shutil.copyfile(cur, tmp_out)
            cur = tmp_out

        if drops and is_ar:
            ar_bin = _find_llvm_tool('llvm-ar')
            if not ar_bin:
                raise FileNotFoundError('llvm-ar is required to prune duplicate archive members')
            subprocess.run([ar_bin, 'd', str(cur), *drops], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        if m_loc and is_ar:
            ar_bin = _find_llvm_tool('llvm-ar')
            objcopy = _find_llvm_tool('llvm-objcopy')
            if not ar_bin or not objcopy:
                raise FileNotFoundError('llvm-ar and llvm-objcopy are required for member symbol localization')
            work_dir.mkdir(parents=True, exist_ok=True)
            for member, syms in m_loc.items():
                subprocess.run([ar_bin, 'x', str(cur), member], cwd=str(work_dir), check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                extracted = work_dir / member
                if not extracted.is_file():
                    continue
                patched = work_dir / f'.patched-{member}'
                cmd = [objcopy]
                for s in syms:
                    cmd += [f'--localize-symbol={s}']
                cmd += [str(extracted), str(patched)]
                subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                patched.replace(extracted)
                subprocess.run([ar_bin, 'r', str(cur), member], cwd=str(work_dir), check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                extracted.unlink(missing_ok=True)

        cur.replace(out_p)
    finally:
        tmp_in.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)

    return {
        'source': str(src), 'output': str(out_p), 'sanitized': True,
        'cached': False, 'was_fat': was_fat,
        'ms': round((time.monotonic() - start) * 1000, 2),
    }


def _hash_tree_contents(folder):
    sha = hashlib.sha256()
    root = Path(folder).resolve()
    for path in sorted(root.rglob('*')):
        if path.is_file():
            sha.update(path.relative_to(root).as_posix().encode('utf-8'))
            sha.update(b'\0')
            sha.update(path.read_bytes())
            sha.update(b'\n')
    return sha.hexdigest()[:24]


def stage_catalog(catalog, destination):
    """Use file signatures to correct mislabeled PNG/JPEG inputs in an isolated copy."""
    edits = []
    for manifest in catalog.rglob('Contents.json'):
        data = json.loads(manifest.read_bytes())
        changed = {}
        # Unassigned Xcode icon slots are editor placeholders. A named file is mandatory.
        empty_slots = []
        if manifest.parent.suffix=='.appiconset':
            empty_slots = [item for item in data.get('images', [])
                           if 'filename' not in item and set(item) <= {'idiom','size','scale','platform'}]
            if empty_slots:
                data['images'] = [item for item in data['images'] if item not in empty_slots]
                if not data['images']:
                    raise ValueError('No assigned icons in ' + str(manifest))
        for image in data.get('images', []):
            name = image.get('filename')
            if not name or Path(name).suffix.lower() not in ('.jpg','.jpeg','.png'):
                continue
            if Path(name).name != name:
                raise ValueError('Unsafe catalog filename: ' + name)
            path = manifest.parent / name
            if not path.resolve().is_relative_to(catalog.resolve()):
                raise ValueError('Asset outside catalog: ' + str(path))
            with path.open('rb') as stream:
                magic = stream.read(8)
            new = None
            if magic == b'\x89PNG\r\n\x1a\n' and path.suffix.lower()!='.png':
                new = path.with_suffix('.png')
            elif magic.startswith(b'\xff\xd8\xff') and path.suffix.lower()=='.png':
                new = path.with_suffix('.jpg')
            if new:
                if new.exists() or any(v==new and k!=path for k,v in changed.items()):
                    raise ValueError('Conflicting catalog filenames: ' + str(new))
                changed[path] = new
                image['filename'] = new.name
        if changed or empty_slots:
            edits.append((manifest, data, changed, empty_slots))
    if not edits:
        return catalog, []
    shutil.copytree(catalog, destination)
    corrected = []
    for manifest, data, changed, empty_slots in edits:
        if empty_slots:
            corrected.append(str(manifest) + ': ' + str(len(empty_slots)) + ' unassigned icon slots')
        (destination/manifest.relative_to(catalog)).write_text(json.dumps(data))
        for src, dst in changed.items():
            (destination/src.relative_to(catalog)).rename(destination/dst.relative_to(catalog))
            corrected.append(str(src))
    return destination, corrected


def catalog_renditions(path, *, _reader=None):
    """Check BOM block boundaries and the CoreUI RENDITIONS root before caching."""
    import mmap
    with Path(path).open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if len(data)<32 or data[:8]!=b'BOMStore':
            raise ValueError('Not a CoreUI BOM')
        index, size, variables, length = struct.unpack_from('>4I',data,16)
        if size<4 or index+size>len(data) or length<4 or variables+length>len(data):
            raise ValueError('Invalid BOM tables')
        count = struct.unpack_from('>I',data,index)[0]
        if count*8+4>size:
            raise ValueError('Truncated BOM index')

        def block(key):
            if not 0 < key < count:
                raise ValueError('Invalid BOM key')
            addr, n = struct.unpack_from('>II',data,index+4+8*key)
            if addr+n>len(data):
                raise ValueError('Truncated BOM block')
            return addr, n

        pos = variables+4
        roots = {}
        for _ in range(struct.unpack_from('>I',data,variables)[0]):
            if pos+5>variables+length:
                raise ValueError('Truncated BOM variable')
            key, n = struct.unpack_from('>IB',data,pos)
            pos += 5
            if pos+n>variables+length:
                raise ValueError('Truncated BOM name')
            name = data[pos:pos+n].rstrip(b'\0')
            if name in roots:
                raise ValueError('Duplicate BOM variable')
            roots[name] = key
            pos += n
        if not {b'CARHEADER',b'RENDITIONS'} <= roots.keys():
            raise ValueError('Missing CoreUI header or renditions')
        block(roots[b'CARHEADER'])
        header, n = block(roots[b'RENDITIONS'])
        if n<21 or data[header:header+4]!=b'tree':
            raise ValueError('Invalid rendition tree')
        root, page_size, entries = struct.unpack_from('>III',data,header+8)
        page, n = block(root)
        if n<12 or page_size>n:
            raise ValueError('Invalid rendition page')
        leaf, records = struct.unpack_from('>HH',data,page)
        if (leaf not in (0,1) or 12+8*records>page_size or
                (leaf and records!=entries) or not records):
            raise ValueError('Rendition page cannot hold its records')
        keys = set()
        for index_in_page in range(records):
            value, key = struct.unpack_from('>II',data,page+12+index_in_page*8)
            block(value)
            addr, width = block(key)
            if width>512:
                raise ValueError('Oversized rendition key')
            encoded = data[addr:addr+width]
            if encoded in keys:
                raise ValueError('Duplicate catalog rendition key')
            keys.add(encoded)
        return _reader(data, roots, block) if _reader else entries


def import_jpeg_catalog(path, destination):
    """Recover original JPEG bytes only for unambiguous universal image catalogs."""
    def extract(data, roots, block):
        def payload(key):
            addr, size = block(key)
            return data[addr:addr+size]
        def single(name):
            if name not in roots:
                raise ValueError('Missing image catalog tree')
            tree = payload(roots[name])
            if len(tree)<21 or tree[:4]!=b'tree' or struct.unpack_from('>I',tree,16)[0]!=1:
                raise ValueError('Only single-image catalog imports supported')
            page = payload(struct.unpack_from('>I',tree,8)[0])
            if len(page)<20 or struct.unpack_from('>HHII',page)!=(1,1,0,0):
                raise ValueError('Unsupported image catalog page')
            value,key = struct.unpack_from('>II',page,12)
            return payload(key),payload(value)
        name, facet = single(b'FACETKEYS')
        key, rendition = single(b'RENDITIONS')
        if not re.fullmatch(rb'[a-zA-Z0-9_-]+',name):
            raise ValueError('Unsafe or namespaced image name')
        if len(facet)!=18:
            raise ValueError("Unexpected facet attributes")
        ident = struct.unpack_from("<H",facet,16)[0]
        if (facet != struct.pack('<9H',0,0,3,1,85,2,181,17,ident)
                or b'KEYFORMAT' not in roots or
                payload(roots[b'KEYFORMAT']) != struct.pack('<4s9I',b'tmfk',0,7,12,15,16,17,1,2,10)
                or key != struct.pack('<7H',1,0,0,ident,85,181,0)):
            raise ValueError('Unsupported catalog facet or image modifiers')
        if (len(rendition)<196 or rendition[:4]!=b'ISTC' or rendition[24:28]!=b'GEPJ'
                or struct.unpack_from('<I',rendition,20)[0]!=100):
            raise ValueError('Expected a 1x JPEG rendition')
        metadata, count, offset, length = struct.unpack_from('<4I',rendition,168)
        body = rendition[184+metadata:]
        if (count!=1 or offset!=0 or len(body)!=length or length<16 or
                body[:12]!=struct.pack('<4sII',b'DWAR',0,len(body)-12) or
                body[12:15]!=b'\xff\xd8\xff' or body[-2:]!=b'\xff\xd9'):
            raise ValueError('Expected an uncompressed source JPEG')
        filename = rendition[40:168].split(b'\0')[0]
        if not re.fullmatch(rb'[a-zA-Z0-9_.-]+\.jpe?g', filename, re.I):
            raise ValueError('Unsupported rendition name')
        return name.decode(),filename.decode(),body[12:]
    name,filename,raw = catalog_renditions(path, _reader=extract)
    root = Path(destination) / (name+'.imageset')
    root.mkdir(parents=True,exist_ok=False)
    info = dict(author='tridock',version=1)
    (root.parent/'Contents.json').write_text(json.dumps(dict(info=info)))
    (root/'Contents.json').write_text(json.dumps(dict(info=info,
        images=[dict(filename=filename,idiom='universal',scale='1x')])))
    (root/filename).write_bytes(raw)
    return dict(name=name,source=str(path),sha256=hashlib.sha256(raw).hexdigest())


def compile_xcassets(xcassets_dir, out_dir, cache_dir=None, min_os='13.0', app_icon='AppIcon'):
    """Compile all catalogs for a single target together, including generated icons."""
    start = time.monotonic()
    inputs = xcassets_dir if isinstance(xcassets_dir,(list,tuple)) else [xcassets_dir]
    sources = [Path(x).expanduser().resolve() for x in inputs]
    if not sources or any(not src.is_dir() for src in sources):
        raise FileNotFoundError(str(sources))
    src = sources[0]
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    ext_actool = os.getenv('TRIDOCK_ACTOOL', '').strip()
    tool_id = hashlib.sha256(Path(ext_actool).read_bytes()).hexdigest() if ext_actool else None
    trees = [(s.name,_hash_tree_contents(s)) for s in sources]
    key = hashlib.sha256(json.dumps(["catalog-v2", trees, min_os, app_icon, tool_id]).encode()).hexdigest()
    cdir = Path(cache_dir).resolve() if cache_dir else None
    cached_entry = (cdir / key) if cdir else None
    cached_meta = (cached_entry / 'meta.json') if cached_entry else None
    def inventory(directory):
        return {f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in directory.iterdir()
                if f.is_file() and not f.is_symlink() and f.name != 'meta.json'}
    def valid(directory):
        path = directory / 'Assets.car'
        if not path.is_file() or path.is_symlink() or path.stat().st_size < 32:
            return False
        try:
            return catalog_renditions(path) > 0
        except (ValueError, OSError, struct.error):
            return False
    def collect(directory, mode, corrected):
        artifacts = []
        partial = {}
        for filename in sorted(inventory(directory)):
            path = directory / filename
            if filename == 'assetcatalog_generated_info.plist':
                partial = plistlib.loads(path.read_bytes())
            else:
                shutil.copyfile(path,out / filename)
                artifacts.append(str(out / filename))
        return dict(source=str(src),key=key,mode=mode,car=str(out/'Assets.car'),corrected=corrected,
                    renditions=catalog_renditions(out/'Assets.car'),
                    cached=mode=='cached-car',artifacts=artifacts,partial_info=partial,
                    ms=round((time.monotonic()-start)*1000,2))
    if cached_meta and cached_meta.is_file():
        meta = json.loads(cached_meta.read_text())
        if (meta.get('key') == key and valid(cached_entry)
                and inventory(cached_entry) == meta.get('sha256')):
            return collect(cached_entry,'cached-car',meta['corrected'])
    if ext_actool:
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            folder = Path(tmp)
            cmd = [ext_actool, '--compile', str(folder), '--platform', 'iphoneos',
                   '--minimum-deployment-target', min_os]
            if any((catalog / f'{app_icon}.appiconset').is_dir() for catalog in sources):
                cmd += ['--app-icon', app_icon, '--output-partial-info-plist',
                        str(folder / 'assetcatalog_generated_info.plist')]
            with tempfile.TemporaryDirectory(dir=out) as staging:
                staged, corrected = [], []
                for index, catalog in enumerate(sources):
                    path, changes = stage_catalog(catalog, Path(staging)/str(index)/catalog.name)
                    staged.append(str(path))
                    corrected.extend(changes)
                subprocess.run([*cmd,*staged], check=True, stdout=sys.stderr)
            if not valid(folder):
                raise ValueError('Asset compiler produced no valid Assets.car header')
            if cached_entry:
                cached_entry.mkdir(parents=True,exist_ok=True)
                for name in inventory(folder):
                    shutil.copyfile(folder/name,cached_entry/name)
                cached_meta.write_text(json.dumps(dict(key=key,sha256=inventory(folder),corrected=corrected)))
            return collect(folder,'compiled-car',corrected)
    else:
        imagesets = sorted(p.stem for s in sources for p in s.rglob('*.imageset') if p.is_dir())
        iconsets = sorted(p.stem for s in sources for p in s.rglob('*.appiconset') if p.is_dir())
        colorsets = sorted(p.stem for s in sources for p in s.rglob('*.colorset') if p.is_dir())
        return {
            'source': str(src), 'key': key, 'mode': 'audit-only-no-actool',
            'car': None, 'cached': False,
            'imagesets': len(imagesets), 'iconsets': iconsets, 'colorsets': len(colorsets),
            'ms': round((time.monotonic() - start) * 1000, 2),
        }

def compile_interface(path, output, minimum):
    """Use the built-in launch subset or an explicit Linux Interface Builder tool."""
    compiler = os.environ.get('TRIDOCK_IBTOOL')
    if not compiler and path.suffix=='.storyboard':
        if __package__:
            from .ios_storyboard import compile_launch_screen
        else:
            from ios_storyboard import compile_launch_screen
        return compile_launch_screen(path,output/(path.stem+'.storyboardc'))
    if not compiler:
        raise ValueError('TRIDOCK_IBTOOL required for ' + str(path))
    output.mkdir(parents=True,exist_ok=True)
    suffix = '.storyboardc' if path.suffix == '.storyboard' else '.nib'
    dest = output / (path.stem + suffix)
    subprocess.run([compiler,'--compile',dest,'--minimum-deployment-target',minimum,
                    '--target-device','iphone',path],check=True)
    if suffix == '.storyboardc':
        meta = plistlib.loads((dest/'Info.plist').read_bytes())
        if not meta or not any(dest.glob('*.nib')):
            raise ValueError('Incomplete storyboard: ' + str(dest))
    elif not dest.exists() or not dest.stat().st_size:
        raise ValueError('Empty compiled nib: ' + str(dest))
    return dest


def _expand_plist_vars(obj, mapping):
    if isinstance(obj, str):
        for k, v in mapping.items():
            obj = obj.replace(f'$({k})', v).replace(f'${{{k}}}', v)
        return obj
    if isinstance(obj, list):
        return [_expand_plist_vars(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: _expand_plist_vars(v, mapping) for k, v in obj.items()}
    return obj


def _string_entries(path):
    """Accept string plists or a sequence of literal UTF-8 OpenStep string pairs."""
    data = path.read_bytes()
    if data.startswith((b'bplist',b'<?xml')):
        values = plistlib.loads(data)
        if not isinstance(values,dict) or not all(isinstance(v,str) for v in values.values()):
            raise ValueError('Invalid strings plist: ' + str(path))
        return values
    text = data.decode('utf-8-sig')
    literal = r'"(?:[^"\\]|\\.)*"'
    pattern = re.compile(r'\s*(' + literal + r')\s*=\s*(' + literal + r')\s*;')
    result = {}
    pos = 0
    while text[pos:].strip():
        m = pattern.match(text,pos)
        if not m:
            raise ValueError('Unsupported .strings syntax in ' + str(path))
        key, value = map(json.loads, m.groups())
        if result.setdefault(key,value) != value:
            raise ValueError('Conflicting string in ' + str(path))
        pos = m.end()
    return result


def copy_bundle_resource(source, destination):
    """Preserve localization domains and refuse incompatible resource collisions."""
    source, destination = Path(source), Path(destination)
    if not source.exists():
        raise FileNotFoundError(source)
    if source.parent.suffix == '.lproj' and source.is_file():
        destination = destination / source.parent.name
        if destination.is_symlink():
            raise ValueError('Unsafe localization destination')
        destination.mkdir(exist_ok=True)

    def copy(src, dst):
        if dst.is_symlink() or src.is_symlink():
            raise ValueError('Unsupported resource symlink: ' + str(src))
        if src.is_dir():
            dst.mkdir(exist_ok=True)
            for child in sorted(src.iterdir()):
                copy(child, dst/child.name)
            return
        if not src.is_file():
            raise ValueError('Unsupported resource: ' + str(src))
        if not dst.exists():
            shutil.copy2(src,dst)
            return
        if dst.is_file() and src.stat().st_size==dst.stat().st_size and src.read_bytes()==dst.read_bytes():
            return
        if src.suffix == '.plist' and dst.is_file():
            # Equivalent binary/XML plists from distinct Pods are common.
            def canonical(f):
                return plistlib.dumps(plistlib.loads(f.read_bytes()),fmt=plistlib.FMT_BINARY)
            if canonical(src)==canonical(dst):
                return
        if src.suffix == '.strings' and dst.is_file():
            entries = _string_entries(dst)
            for k,v in _string_entries(src).items():
                if entries.setdefault(k,v) != v:
                    raise ValueError('Conflicting localized key in ' + str(dst))
            dst.write_bytes(plistlib.dumps(entries,fmt=plistlib.FMT_BINARY))
            return
        raise ValueError(f'Conflicting resources at {dst} from {src}')

    copy(source,destination/source.name)
    return source.name


def assemble_extension_bundle(name, bundle_id, executable, info_plist_src, out_dir,
                              min_os='15.0', version='1.0', build='1',
                              extra_resources=()):
    """Assemble an arm64-apple-ios .appex bundle with variable-expanded binary Info.plist."""
    out = Path(out_dir).resolve()
    appex = out / f'{name}.appex'
    if appex.exists():
        shutil.rmtree(appex)
    appex.mkdir(parents=True)

    exe_dest = appex / name
    shutil.copy2(executable, exe_dest)
    os.chmod(exe_dest, 0o755)

    raw_plist = plistlib.loads(Path(info_plist_src).read_bytes())
    mapping = {
        'DEVELOPMENT_LANGUAGE': 'zh-Hans',
        'EXECUTABLE_NAME': name,
        'PRODUCT_NAME': name,
        'PRODUCT_BUNDLE_IDENTIFIER': bundle_id,
        'PRODUCT_BUNDLE_PACKAGE_TYPE': 'XPC!',
    }
    plist = _expand_plist_vars(raw_plist, mapping)
    plist.setdefault('CFBundleExecutable', name)
    plist.setdefault('CFBundleIdentifier', bundle_id)
    plist['CFBundlePackageType'] = 'XPC!'
    plist.setdefault('CFBundleShortVersionString', version)
    plist.setdefault('CFBundleVersion', build)
    plist['CFBundleSupportedPlatforms'] = ['iPhoneOS']
    plist['DTPlatformName'] = 'iphoneos'
    plist['MinimumOSVersion'] = min_os
    plist.setdefault('UIDeviceFamily', [1, 2])
    (appex / 'Info.plist').write_bytes(plistlib.dumps(plist, fmt=plistlib.FMT_BINARY))

    for res in extra_resources:
        copy_bundle_resource(res, appex)

    macho = inspect_macho(exe_dest)
    return {
        'appex': str(appex),
        'bundle_id': bundle_id,
        'extension_point': (plist.get('NSExtension') or {}).get('NSExtensionPointIdentifier'),
        'macho': macho,
    }


def _link_swift_runtime_dirs(sdk_path, swiftc=None):
    dirs = []
    sdk_root = Path(sdk_path).resolve()
    for rel in ('usr/lib/tridock-rt', 'usr/lib/swift'):
        cand = sdk_root / rel
        if cand.is_dir() and str(cand) not in dirs:
            dirs.append(str(cand))
    comp = swiftc
    if not comp:
        comp = shutil.which('swiftc')
    if comp:
        tc_swift = Path(comp).resolve().parents[1] / 'lib/swift/iphoneos'
        if tc_swift.is_dir() and str(tc_swift) not in dirs:
            dirs.append(str(tc_swift))
    return dirs


def _find_clang_rt_ios(sdk_path=None, clang=None):
    if sdk_path:
        bundled = Path(sdk_path).resolve() / 'usr/lib/tridock-rt/libclang_rt.ios.a'
        if bundled.is_file():
            return str(bundled)
    comp = clang or shutil.which('clang')
    if not comp:
        return None
    try:
        res_dir = subprocess.check_output([comp, '--print-resource-dir'], text=True).strip()
        cand = Path(res_dir) / 'lib/darwin/libclang_rt.ios.a'
        if cand.is_file():
            return str(cand)
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def link_arm64_ios(objects, sdk_path, output_binary, min_os='13.0', sdk_version=None,
                   frameworks=('Foundation', 'UIKit'), framework_dirs=(), libraries=(),
                   extra_flags=(), is_extension=False, uses_swift=False, linker=None):
    """Link arm64-apple-ios Mach-O executable or appex using ld64.lld (or ld64 on macOS)."""
    sdk_version = sdk_settings(sdk_path, sdk_version or os.getenv('TRIDOCK_IOS_SDK_VERSION'))['Version']
    check_deployment(sdk_version, min_os)
    ld_cmd = _resolve_linker(linker)
    out_p = Path(output_binary).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    sdk = Path(sdk_path).resolve()
    cmd = [
        *ld_cmd,
        '-arch', 'arm64',
        '-platform_version', 'ios', str(min_os), str(sdk_version),
        '-syslibroot', str(sdk),
        '-L', str(sdk / 'usr/lib'),
        '-F', str(sdk / 'System/Library/Frameworks'),
        '-lSystem', '-lobjc',
    ]
    sub_fw = sdk / 'System/Library/SubFrameworks'
    if sub_fw.is_dir():
        cmd += ['-F', str(sub_fw)]
    rt_lib = _find_clang_rt_ios(sdk_path=sdk)
    if rt_lib:
        cmd.append(rt_lib)
    if uses_swift:
        for sdir in _link_swift_runtime_dirs(sdk):
            cmd += ['-L', sdir]
        cmd += ['-rpath', '/usr/lib/swift']
    if is_extension:
        cmd += ['-e', '_NSExtensionMain', '-application_extension']
    for d in framework_dirs:
        cmd += ['-F', str(Path(d).resolve())]
    for fw in frameworks:
        cmd += ['-framework', fw]
    for obj in objects:
        cmd.append(str(Path(obj).resolve()))
    for lib in libraries:
        cmd.append(str(Path(lib).resolve()))
    is_lld = any('lld' in Path(tok).name.lower() for tok in ld_cmd)
    if not is_lld and os.getenv('TRIDOCK_IOS_DTRACE_DOF') == '0':
        cmd.append('-no_dtrace_dof')
    for flag in extra_flags:
        if is_lld and flag == '-allow_dead_duplicates':
            cmd.append('--dead-strip-duplicates')
        else:
            cmd.append(flag)
    cmd += ['-o', str(out_p)]
    subprocess.run(cmd, check=True)
    slices = inspect_macho(out_p)['slices']
    platforms = slices[0]['platforms'] if len(slices) == 1 and slices[0]['cpu'] == 'arm64' else []
    if (len(platforms) != 1 or platforms[0]['platform'] != 'ios'
            or version_tuple(platforms[0]['sdk']) != version_tuple(sdk_version)
            or version_tuple(platforms[0]['minos']) != version_tuple(min_os)):
        raise ValueError(f'Unexpected linked platform or versions: {platforms}, expected iOS {min_os} SDK {sdk_version}')
    return out_p


def _audit_bundle_rpath_frameworks(app_dir, exe_name):
    """Verify every @rpath/*.framework referenced by main binary, appexes, and frameworks is embedded."""
    app = Path(app_dir)
    fw_dir = app / 'Frameworks'
    binaries = [app / exe_name]
    if fw_dir.is_dir():
        for fw in sorted(fw_dir.glob('*.framework')):
            b = fw / fw.stem
            if b.is_file():
                binaries.append(b)
    if (app / 'PlugIns').is_dir():
        for ext in sorted((app / 'PlugIns').glob('*.appex')):
            b = ext / ext.stem
            if b.is_file():
                binaries.append(b)

    missing = []
    checked = 0
    for b in binaries:
        if not b.is_file():
            continue
        checked += 1
        info = inspect_macho(b)
        for sl in info.get('slices', ()):
            for dep in sl.get('dylibs', ()):
                if not dep.startswith('@rpath/'):
                    continue
                rel = dep[len('@rpath/'):]
                if rel.startswith(('libswift', 'libclang_rt')):
                    continue
                if not (fw_dir / rel).is_file():
                    missing.append({'binary': b.relative_to(app).as_posix(), 'missing_dylib': dep})
    return {'checked_binaries': checked, 'missing': missing, 'ok': not missing}


def validate_device_binary(path, kind):
    info = _parse_macho_slice(path.read_bytes())
    if (info['cpu'] != 'arm64' or info['filetype'] != kind or
            [p['platform'] for p in info['platforms']] != ['ios']):
        raise ValueError(f'Invalid arm64 iOS {kind}: {path}')


def strip_device_binary(binary_path, style='non-global'):
    """Strip local/debug symbols from a linked iOS Mach-O executable safely via llvm-strip."""
    target = Path(binary_path).resolve()
    validate_device_binary(target, 'execute')
    strip_bin = _find_llvm_tool('llvm-strip') or shutil.which('strip')
    if not strip_bin:
        raise FileNotFoundError('llvm-strip is required when strip_symbols is enabled')
    flag_map = {
        'debugging': ['-S'],
        'non-global': ['-x'],
        'all': ['-x'],
    }
    if style not in flag_map:
        raise ValueError(f'Unsupported strip style {style!r} (expected debugging, non-global, or all)')
    before_bytes = target.stat().st_size
    tmp = target.with_name(f'.{target.name}.strip-{os.getpid()}')
    shutil.copy2(target, tmp)
    try:
        proc = subprocess.run([strip_bin, *flag_map[style], str(tmp)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f'llvm-strip failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()}')
        validate_device_binary(tmp, 'execute')
        os.chmod(tmp, 0o755)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    after_bytes = target.stat().st_size
    return {
        'tool': strip_bin,
        'style': style,
        'before_bytes': before_bytes,
        'after_bytes': after_bytes,
        'saved_bytes': max(0, before_bytes - after_bytes),
    }


def _strip_embedded_framework_dev_files(dest_fw):
    """Remove Xcode dev-only metadata (Headers/PrivateHeaders/Modules/*.tbd) from an embedded framework."""
    removed = 0
    for dirname in ('Headers', 'PrivateHeaders', 'Modules'):
        sub = dest_fw / dirname
        if sub.is_dir() and not sub.is_symlink():
            removed += sum(1 for p in sub.rglob('*') if p.is_file() or p.is_symlink())
            shutil.rmtree(sub)
        elif sub.is_symlink() or sub.is_file():
            sub.unlink()
            removed += 1
    for pattern in ('*.tbd', '*.modulemap', '*.bcsymbolmap'):
        for item in list(dest_fw.glob(pattern)):
            if item.is_file() or item.is_symlink():
                item.unlink()
                removed += 1
    return removed


def assemble_app_bundle(name, bundle_id, executable, out_dir, min_os='13.0',
                        version='1.0.0', build='1', extra_plist=None, info_plist_src=None,
                        xcstrings_files=(), extensions=(), embed_frameworks=(),
                        resource_bundles=(), extra_resources=(),
                        package_ipa=False, strict_rpath=True,
                        display_name=None, strip_framework_headers=True):
    """Assemble a device bundle. Signing is a separate operation on the IPA."""
    if not name or Path(name).name != name or not bundle_id:
        raise ValueError('Missing or invalid target identity')
    if not strict_rpath:
        raise ValueError('Disabling dependency validation is unsupported')
    validate_device_binary(Path(executable), 'execute')
    out = Path(out_dir).resolve()
    app = out / f'{name}.app'
    if app.exists():
        shutil.rmtree(app)
    app.mkdir(parents=True)

    exe_dest = app / name
    shutil.copy2(executable, exe_dest)
    os.chmod(exe_dest, 0o755)

    if info_plist_src:
        raw_plist = plistlib.loads(Path(info_plist_src).read_bytes())
        mapping = {
            'DEVELOPMENT_LANGUAGE': 'zh-Hans',
            'EXECUTABLE_NAME': name,
            'PRODUCT_NAME': name,
            'PRODUCT_BUNDLE_IDENTIFIER': bundle_id,
            'PRODUCT_BUNDLE_PACKAGE_TYPE': 'APPL',
            'MARKETING_VERSION': version,
            'CURRENT_PROJECT_VERSION': build,
        }
        plist = _expand_plist_vars(raw_plist, mapping)
        plist.setdefault('CFBundleExecutable', name)
        plist['CFBundleIdentifier'] = bundle_id
        plist.setdefault('CFBundleName', name)
        plist['CFBundlePackageType'] = 'APPL'
        plist.setdefault('CFBundleShortVersionString', version)
        plist.setdefault('CFBundleVersion', build)
        plist['CFBundleSupportedPlatforms'] = ['iPhoneOS']
        plist['DTPlatformName'] = 'iphoneos'
        plist['MinimumOSVersion'] = min_os
        plist.setdefault('UIDeviceFamily', [1, 2])
        plist.setdefault('LSRequiresIPhoneOS', True)
    else:
        plist = {
            'CFBundleExecutable': name,
            'CFBundleIdentifier': bundle_id,
            'CFBundleName': name,
            'CFBundlePackageType': 'APPL',
            'CFBundleShortVersionString': version,
            'CFBundleVersion': build,
            'CFBundleSupportedPlatforms': ['iPhoneOS'],
            'DTPlatformName': 'iphoneos',
            'MinimumOSVersion': min_os,
            'UIDeviceFamily': [1, 2],
            'LSRequiresIPhoneOS': True,
            'UILaunchScreen': {},
        }
    if extra_plist:
        plist.update(extra_plist)
    if display_name:
        plist['CFBundleDisplayName'] = str(display_name)
    (app / 'Info.plist').write_bytes(plistlib.dumps(plist, fmt=plistlib.FMT_BINARY))

    compiled_strings = []
    for xc in xcstrings_files:
        compiled_strings.append(compile_xcstrings(xc, app))

    copied_bundles = []
    for rb in resource_bundles:
        rb_p = Path(rb).resolve()
        if not rb_p.is_dir():
            raise FileNotFoundError(rb_p)
        copied_bundles.append(copy_bundle_resource(rb_p,app))

    copied_resources = [copy_bundle_resource(res,app) for res in extra_resources]

    def _copy_bundle_tree_safely(src_dir, dst_dir):
        """Copy framework/extension bundle dereferencing only safe internal relative symlinks."""
        src_root = Path(src_dir).resolve()
        for entry in src_root.rglob('*'):
            if entry.is_symlink():
                target = entry.resolve()
                if not target.exists() or not (target == src_root or src_root in target.parents):
                    raise ValueError(f'Unsafe symlink escaping bundle root: {entry} -> {os.readlink(entry)}')
        shutil.copytree(src_root, dst_dir, symlinks=False)

    embedded_fw_names = []
    stripped_framework_files = 0
    if embed_frameworks:
        fw_dir = app / 'Frameworks'
        fw_dir.mkdir(exist_ok=True)
        lipo = _find_llvm_tool('llvm-lipo')
        for fw in embed_frameworks:
            fw_p = Path(fw).resolve()
            dest_fw = fw_dir / fw_p.name
            _copy_bundle_tree_safely(fw_p, dest_fw)
            if strip_framework_headers:
                stripped_framework_files += _strip_embedded_framework_dev_files(dest_fw)
            embedded_fw_names.append(fw_p.name)
            fw_bin = dest_fw / fw_p.stem
            if fw_bin.is_file():
                os.chmod(fw_bin, 0o755)
                head = fw_bin.read_bytes()[:4]
                if head in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
                    if not lipo:
                        raise FileNotFoundError(
                            f'Universal fat Mach-O {fw_bin} requires llvm-lipo to thin for arm64-apple-ios'
                        )
                    thin_tmp = dest_fw / f'.{fw_p.stem}.arm64'
                    proc = subprocess.run([lipo, str(fw_bin), '-thin', 'arm64', '-output', str(thin_tmp)],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    if proc.returncode == 0 and thin_tmp.is_file():
                        thin_tmp.replace(fw_bin)
                        os.chmod(fw_bin, 0o755)
                    else:
                        thin_tmp.unlink(missing_ok=True)
                        raise RuntimeError(f"Could not thin {fw_bin}")
            validate_device_binary(fw_bin, "dylib")

    if extensions:
        plugins = app / 'PlugIns'
        plugins.mkdir(exist_ok=True)
        for ext_path in extensions:
            ext_p = Path(ext_path).resolve()
            validate_device_binary(ext_p / ext_p.stem, "execute")
            _copy_bundle_tree_safely(ext_p, plugins / ext_p.name)

    rpath_audit = _audit_bundle_rpath_frameworks(app, name)
    if strict_rpath and not rpath_audit['ok']:
        raise RuntimeError(
            'Missing embedded @rpath dynamic framework(s) required at iOS launch: '
            + json.dumps(rpath_audit['missing'])
        )

    ipa_path = out / f'{name}.ipa'
    verified = None
    if package_ipa:
        if __package__:
            from .ipa import verify
        else:
            from ipa import verify
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            staging = Path(tmp) / ipa_path.name
            with ZipFile(staging, 'w', compression=ZIP_DEFLATED) as z:
                for item in sorted(app.rglob('*')):
                    if item.is_symlink():
                        raise ValueError(f'Unresolved bundle symlink: {item}')
                    if item.is_file():
                        z.write(item, f'Payload/{app.name}/{item.relative_to(app).as_posix()}')
            verified = verify(staging)
            staging.replace(ipa_path)

    macho = inspect_macho(exe_dest)
    warnings = []
    if not (app / 'Assets.car').is_file():
        warnings.append('Assets.car not present in app bundle (precompiled xcassets cache needed if UI loads asset images)')
    if not (app / 'embedded.mobileprovision').is_file():
        warnings.append('embedded.mobileprovision not present (real iOS device installation requires a matching provisioning profile)')
    return {
        'app': str(app),
        'ipa': str(ipa_path) if package_ipa else None,
        'bundle_id': bundle_id,
        'display_name': plist.get('CFBundleDisplayName'),
        'embedded_frameworks': embedded_fw_names,
        'stripped_framework_files': stripped_framework_files,
        'rpath_audit': rpath_audit,
        'resource_bundles': len(copied_bundles),
        'extra_resources': copied_resources,
        'signed': False, 'verification': verified,
        'strings': compiled_strings,
        'warnings': warnings,
        'macho': macho,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)

    p_sdk = sub.add_parser('inspect-sdk', help='inspect iPhoneOS.sdk and check TRIDOCK_IOS_SDK_VERSION if set')
    p_sdk.add_argument('--sdk', type=Path, default=None, help='device SDK directory (overrides TRIDOCK_IOS_SDK)')
    p_sdk.add_argument('--min-os', help='also check the intended deployment target')

    p_vfs = sub.add_parser('vfs', help='build or reuse case-insensitive Clang VFS overlay')
    p_vfs.add_argument('--sdk', type=Path, default=None)
    p_vfs.add_argument('--extra', type=Path, nargs='*', default=[])
    p_vfs.add_argument('--out', type=Path, default=None)

    p_xcs = sub.add_parser('xcstrings', help='compile Apple .xcstrings to .lproj resources')
    p_xcs.add_argument('src', type=Path)
    p_xcs.add_argument('out_dir', type=Path)

    p_macho = sub.add_parser('inspect-macho', help='parse 64-bit Mach-O architecture and platform')
    p_macho.add_argument('binary', type=Path)

    p_abi = sub.add_parser('widget-abi', help='compare Swift binaries against target SDK TBDs')
    p_abi.add_argument('--sdk', type=Path, default=None)
    p_abi.add_argument('--arch', choices=['arm64', 'x86_64'], default='arm64')
    p_abi.add_argument('--bin', dest='binaries', type=Path, nargs='+', required=True)

    p_bc = sub.add_parser('audit-bitcode', help='inspect LLVM bitcode archive compatibility')
    p_bc.add_argument('archive', type=Path)

    p_fw = sub.add_parser('resolve-frameworks', help='resolve arm64 device frameworks from Pod trees')
    p_fw.add_argument('roots', type=Path, nargs='+')

    p_xca = sub.add_parser('xcassets', help='compile or cache-reuse Assets.car from .xcassets')
    p_xca.add_argument('src', type=Path)
    p_xca.add_argument('out_dir', type=Path)
    p_xca.add_argument('--min-os', default='13.0')
    p_xca.add_argument('--app-icon', default='AppIcon', help='AppIcon asset name (e.g. AppIconDev for Debug, AppIcon for Release)')

    p_proj = sub.add_parser('inspect-project', help='resolve Xcode project.pbxproj + CocoaPods xcconfig/frameworks/resources for Debug/Release')
    p_proj.add_argument('xcodeproj', type=Path)
    p_proj.add_argument('--configuration', default='Debug')
    p_proj.add_argument('--target', default=None)
    p_proj.add_argument('--pods-dir', type=Path, default=None)

    p_ext = sub.add_parser('build-extension', help='cross-compile and assemble an arm64-apple-ios .appex')
    p_ext.add_argument('--name', required=True)
    p_ext.add_argument('--bundle-id', required=True)
    p_ext.add_argument('--info-plist', type=Path, required=True)
    p_ext.add_argument('--sdk', type=Path, default=None)
    p_ext.add_argument('--src', dest='sources', type=Path, nargs='+', required=True)
    p_ext.add_argument('--out', type=Path, required=True)
    p_ext.add_argument('--min-os', default='15.0')
    p_ext.add_argument('--configuration', choices=['Debug', 'Release'], default='Debug')
    p_ext.add_argument('--framework', dest='frameworks', action='append', default=[])
    p_ext.add_argument('--framework-dir', dest='framework_dirs', type=Path, action='append', default=[])
    p_ext.add_argument('--include', dest='includes', type=Path, action='append', default=[])
    p_ext.add_argument('--library', dest='libraries', type=Path, action='append', default=[])
    p_ext.add_argument('--link-flag', dest='link_flags', action='append', default=[])
    p_ext.add_argument('--extra-res', dest='extra_resources', type=Path, action='append', default=[])

    p_build = sub.add_parser('build-app', help='cross-compile and assemble an arm64-apple-ios app')
    p_build.add_argument('--name', required=True)
    p_build.add_argument('--bundle-id', required=True)
    p_build.add_argument('--sdk', type=Path, default=None)
    p_build.add_argument('--src', dest='sources', type=Path, nargs='+', required=True)
    p_build.add_argument('--out', type=Path, required=True)
    p_build.add_argument('--min-os', default='13.0')
    p_build.add_argument('--configuration', choices=['Debug', 'Release'], default='Debug')
    p_build.add_argument('--framework', dest='frameworks', action='append', default=[])
    p_build.add_argument('--include', dest='includes', type=Path, action='append', default=[])
    p_build.add_argument('--xcstrings', dest='xcstrings', type=Path, action='append', default=[])
    p_build.add_argument('--ipa', action='store_true')
    p_build.add_argument('--framework-dir', dest='framework_dirs', type=Path, action='append', default=[])
    p_build.add_argument('--library', dest='libraries', type=Path, action='append', default=[])
    p_build.add_argument('--link-flag', dest='link_flags', action='append', default=[])

    p_fetch = sub.add_parser('fetch-pods', help='fetch missing/updated CocoaPods from Podfile.lock CDN/Git on Pure Linux')
    p_fetch.add_argument('lockfile', type=Path)
    p_fetch.add_argument('--cache', type=Path, default=None, help='Pod cache directory (default: $TRIDOCK_HOME/pods-cache)')
    p_fetch.add_argument('--specs-root', type=Path, default=None, help='Optional local specs repo root')
    p_fetch.add_argument('--cdn', dest='extra_cdns', action='append', default=[], help='Additional CocoaPods HTTP CDN URL')
    p_fetch.add_argument('--jobs', type=int, default=8)
    p_fetch.add_argument('--only', nargs='*', default=None, help='Fetch only specified root pod names')

    args = parser.parse_args(argv)
    if args.action == 'inspect-sdk':
        info = inspect_sdk(resolve_sdk_path(args.sdk))
        if info['ready'] and args.min_os:
            try:
                check_deployment(info['version'], args.min_os)
            except ValueError as exc:
                info['missing'].append(str(exc))
                info['ready'] = False
        print(json.dumps(info, indent=2))
        return int(not info['ready'])
    if args.action == 'vfs':
        sdk = resolve_sdk_path(args.sdk)
        home = Path(os.getenv('TRIDOCK_HOME', Path.cwd() / '.tridock')).resolve()
        out = args.out or (home / 'vfs' / sdk_cache_key(inspect_sdk(sdk)) / 'ios-sdk.yaml')
        roots = [sdk / 'usr/include', sdk / 'System/Library/Frameworks', *args.extra]
        info = ensure_vfs_overlay(roots, out)
        print(json.dumps(info, indent=2))
        return 0
    if args.action == 'xcstrings':
        info = compile_xcstrings(args.src, args.out_dir)
        print(json.dumps(info, indent=2))
        return 0
    if args.action == 'inspect-macho':
        info = inspect_macho(args.binary)
        print(json.dumps(info, indent=2))
        return 0
    if args.action == 'widget-abi':
        info = audit_swift_abi(resolve_sdk_path(args.sdk), args.binaries, arch=args.arch)
        print(json.dumps(info, indent=2))
        return int(info['absent'] > 0)
    if args.action == 'audit-bitcode':
        info = audit_bitcode_archive(args.archive)
        print(json.dumps(info, indent=2))
        return int(info['llvm_dis_ok'] is False)
    if args.action == 'resolve-frameworks':
        info = resolve_device_frameworks(args.roots)
        print(json.dumps(info, indent=2))
        return 0
    if args.action == 'xcassets':
        home = Path(os.getenv('TRIDOCK_HOME', Path.cwd() / '.tridock')).resolve()
        info = compile_xcassets(args.src, args.out_dir, cache_dir=home / 'asset-cache',
                                min_os=args.min_os, app_icon=args.app_icon)
        print(json.dumps(info, indent=2))
        return int(not info['car'])
    if args.action == 'inspect-project':
        if __package__:
            from .ios_project_config import resolve_ios_project_config
        else:
            from ios_project_config import resolve_ios_project_config
        info = resolve_ios_project_config(
            args.xcodeproj, configuration=args.configuration,
            target_name=args.target, pods_dir=args.pods_dir,
        )
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0
    if args.action in ('build-extension', 'build-app'):
        extension = args.action == 'build-extension'
        sdk = resolve_sdk_path(args.sdk)
        sdk_info = inspect_sdk(sdk)
        if not sdk_info['ready']:
            raise SystemExit('SDK incomplete: ' + json.dumps(sdk_info['missing']))
        home = Path(os.getenv('TRIDOCK_HOME', Path.cwd() / '.tridock')).resolve()
        check_deployment(sdk_info['version'], args.min_os)
        link_sdk = sdk
        ld_cmd = _resolve_linker()
        if sdk_info.get('nonstandard_tbd_arches') and Path(ld_cmd[0]).name == 'ld64.lld':
            compat = prepare_tbd_compat_sysroot(sdk, home / 'tbd-compat' / sdk_cache_key(sdk_info))
            link_sdk = Path(compat['path'])
        vfs = ensure_vfs_overlay(
            [sdk / 'usr/include', sdk / 'System/Library/Frameworks', *args.includes, *args.framework_dirs],
            home / 'vfs' / sdk_cache_key(sdk_info) / 'ios-sdk.yaml',
        )
        obj_dir = args.out / 'obj'
        swift_srcs = [s for s in args.sources if s.suffix == '.swift']
        objc_srcs = [s for s in args.sources if s.suffix != '.swift']
        all_objs = []
        compile_report = {}
        c_cfg_flags = ['-O0', '-DDEBUG=1'] if args.configuration == 'Debug' else ['-Os', '-DNDEBUG=1']
        s_cfg_flags = ['-Onone', '-D', 'DEBUG'] if args.configuration == 'Debug' else ['-O']
        if objc_srcs:
            c_rep = compile_objc_objects(
                objc_srcs, sdk, obj_dir, min_os=args.min_os,
                include_dirs=args.includes, framework_dirs=args.framework_dirs,
                extra_flags=c_cfg_flags,
                vfs_overlay=vfs['path'], obj_cache_dir=home / 'obj-cache',
            )
            all_objs.extend(c_rep['objects'])
            compile_report['objc'] = c_rep
        if swift_srcs:
            s_rep = compile_swift_objects(
                swift_srcs, sdk, obj_dir, module_name=args.name, min_os=args.min_os,
                framework_dirs=args.framework_dirs, include_dirs=args.includes,
                extra_flags=s_cfg_flags, parse_as_library=not any(p.name == "main.swift" for p in swift_srcs),
                vfs_overlay=vfs['path'], obj_cache_dir=home / 'obj-cache',
                module_cache_dir=home / 'swift-module-cache',
            )
            all_objs.extend(s_rep['objects'])
            compile_report['swift'] = s_rep
        exe = link_arm64_ios(
            all_objs, link_sdk, args.out / args.name,
            min_os=args.min_os, sdk_version=sdk_info['version'],
            frameworks=tuple(args.frameworks) or (('Foundation',) if extension else ('Foundation','UIKit')),
            framework_dirs=args.framework_dirs,
            libraries=args.libraries,
            extra_flags=args.link_flags,
            is_extension=extension,
            uses_swift=bool(swift_srcs),
        )
        if extension:
            bundle = assemble_extension_bundle(args.name, args.bundle_id, exe, args.info_plist, args.out,
                                               min_os=args.min_os, extra_resources=args.extra_resources)
        else:
            bundle = assemble_app_bundle(args.name, args.bundle_id, exe, args.out, min_os=args.min_os,
                                         xcstrings_files=args.xcstrings, package_ipa=args.ipa)
        print(json.dumps({'sdk': sdk_info, 'vfs': vfs, 'compile': compile_report, 'bundle': bundle}, indent=2))
        return 0
    if args.action == 'fetch-pods':
        if __package__:
            from .ios_cocoapods import fetch_pods_from_lock
        else:
            from ios_cocoapods import fetch_pods_from_lock
        home = Path(os.getenv('TRIDOCK_HOME', Path.home() / '.tridock')).resolve()
        cache_dir = args.cache.expanduser().resolve() if args.cache else (home / 'pods-cache')
        spec_repos = [p for p in args.specs_root.iterdir() if p.is_dir()] if (args.specs_root and args.specs_root.is_dir()) else []
        res = fetch_pods_from_lock(
            args.lockfile, cache_dir,
            local_spec_repos=spec_repos,
            extra_cdn_urls=args.extra_cdns,
            jobs=args.jobs,
            only_pods=args.only,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return int(bool(res['failed']))
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
