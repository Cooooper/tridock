"""Read CocoaPods release cache matching Podfile.lock without running Podfile or installing Pods."""
from collections import Counter
import json
import plistlib
from pathlib import Path
import re
import struct

CPU = {0x100000c: 'arm64', 0x1000007: 'x86_64', 12: 'armv7', 7: 'i386'}


def archs(data):
    """Return Mach-O CPU type IDs contained in a Mach-O binary, fat universal binary, or static archive."""
    if data[:4] in (bytes.fromhex('cafebabe'), bytes.fromhex('cafebabf')):
        count = struct.unpack_from('>I', data, 4)[0]
        stride = 20 if data[3] == 190 else 32
        if not 1 <= count <= 32:
            raise ValueError('invalid universal header')
        return {struct.unpack_from('>I', data, 8 + i * stride)[0] for i in range(count)}
    if data.startswith(b'!<arch>\n'):
        result = set()
        offset = 8
        while offset < len(data):
            header = data[offset:offset + 60]
            if header[-2:] != b'`\n':
                raise ValueError('malformed archive')
            n = int(header[48:58])
            if n < 0 or offset + 60 + n > len(data):
                raise ValueError('invalid member length')
            part = data[offset + 60:offset + 60 + n]
            if header.startswith(b'#1/'):
                part = part[int(header[3:16]):]
            if not header.startswith(b'/') and not header.startswith(b'__.SYMDEF'):
                result.update(archs(part) if not part.startswith(b'!<arch>') else set())
            offset += 60 + n + n % 2
        return result
    if data[:4] in (bytes.fromhex('cffaedfe'), bytes.fromhex('cefaedfe')):
        return {struct.unpack_from('<I', data, 4)[0]}
    return set()


def binaries(folder):
    for path in folder.rglob('*'):
        if path.suffix != '.a' and path.parent.name != path.name+'.framework':
            continue
        if path.is_file() and not path.is_symlink() and folder.resolve() in path.resolve().parents:
            yield path


def match_xcframework_variant(path, variant='simulator'):
    for parent in path.parents:
        if parent.suffix != '.xcframework':
            continue
        info = parent/'Info.plist'
        if info.is_symlink():
            return None
        try:
            libraries = plistlib.loads(info.read_bytes())['AvailableLibraries']
            identifier = path.relative_to(parent).parts[0]
            entry, = [item for item in libraries if item['LibraryIdentifier']==identifier]
        except (OSError, ValueError, TypeError, KeyError, plistlib.InvalidFileException):
            return None
        if entry.get('SupportedPlatform') != 'ios':
            return False
        plat_variant = entry.get('SupportedPlatformVariant')
        if variant == 'device':
            return plat_variant is None
        return plat_variant == 'simulator'
    return True


def simulator_variant(path):
    return match_xcframework_variant(path, 'simulator')


def scan_assets(folder):
    has_swiftinterface = False
    has_swiftmodule = False
    xcassets = 0
    metal = 0
    interface_builder = 0
    for path in folder.rglob('*'):
        name = path.name
        if path.is_dir():
            if name.endswith('.xcassets'):
                xcassets += 1
        elif path.is_file():
            if name.endswith('.swiftinterface'):
                has_swiftinterface = True
            elif name.endswith('.swiftmodule'):
                has_swiftmodule = True
            elif name.endswith('.metal'):
                metal += 1
            elif name.endswith(('.storyboard', '.xib')):
                interface_builder += 1
    swift_abi = 'swiftinterface' if has_swiftinterface else ('swiftmodule_only' if has_swiftmodule else 'none')
    return dict(swift_abi=swift_abi, xcassets=xcassets, metal=metal, interface_builder=interface_builder)


BITCODE_MAGICS = (b'\xde\xc0\x17\x0b', b'BC\xc0\xde')


def _is_bitcode_archive(data):
    if data[:4] in BITCODE_MAGICS:
        return True
    if not data.startswith(b'!<arch>\n'):
        return False
    offset = 8
    checked = 0
    while offset + 60 <= len(data) and checked < 16:
        header = data[offset:offset + 60]
        if header[-2:] != b'`\n':
            break
        try:
            n = int(header[48:58])
        except ValueError:
            break
        if n < 0 or offset + 60 + n > len(data):
            break
        part = data[offset + 60:offset + 60 + n]
        if header.startswith(b'#1/'):
            try:
                part = part[int(header[3:16]):]
            except ValueError:
                pass
        if part[:4] in BITCODE_MAGICS:
            return True
        checked += 1
        offset += 60 + n + n % 2
    return False


def scan(lockfile, cache, cpu='x86_64', variant='simulator'):
    text = lockfile.read_text()
    pods = dict(re.findall(r'^  - ([\w.+-]+)(?:/[^ (]+)? \(([\w.+-]+)\)',
                           text.partition('DEPENDENCIES:')[0], re.M))
    checksums = dict(re.findall(r'^  ([\w.+-]+): ([0-9a-f]{40})$', text.partition('SPEC CHECKSUMS:')[2], re.M))
    if not pods or not checksums or not cache.is_dir():
        raise ValueError('need a CocoaPods lockfile with checksums and an existing Pods/Release directory')
    records = {}
    missing_label = 'no_device_variant' if variant == 'device' else 'no_simulator_variant'
    asset_totals = Counter()
    for name, version in pods.items():
        key = checksums.get(name, '')[:5]
        detail = records[name] = dict(version=version, status='uncached', files={})
        folder = cache / name / (version+'-'+key)
        if not key or name in ('.','..') or not folder.is_dir() or cache.resolve() not in folder.resolve().parents:
            continue
        assets = scan_assets(folder)
        detail['assets'] = assets
        if assets['swift_abi'] != 'none':
            asset_totals[assets['swift_abi']] += 1
        for field in ('xcassets', 'metal', 'interface_builder'):
            asset_totals[field] += assets[field]
        excluded = 0
        bitcode_files = 0
        for file in sorted(binaries(folder)):
            matched = match_xcframework_variant(file, variant)
            if matched is False:
                excluded += 1
                continue
            try:
                raw = file.read_bytes() if matched else b''
                arches = archs(raw) if matched else set()
            except (ValueError, struct.error, OSError):
                raw = b''
                arches = set()
            if not arches and matched and _is_bitcode_archive(raw):
                bitcode_files += 1
                detail['files'][file.relative_to(folder).as_posix()] = ['llvm-bitcode']
            else:
                detail['files'][file.relative_to(folder).as_posix()] = sorted(CPU.get(i,str(i)) for i in arches)
        if bitcode_files:
            asset_totals['llvm_bitcode_pods'] += 1
        found = list(detail['files'].values())
        if not found:
            detail['status'] = missing_label if excluded else 'no_binary'
        elif all(cpu in a for a in found):
            detail['status'] = 'present'
        elif any(a == ['llvm-bitcode'] for a in found) and all(a == ['llvm-bitcode'] or cpu in a for a in found):
            detail['status'] = 'llvm_bitcode'
        elif not all(found):
            detail['status'] = 'unidentified'
        elif any(cpu in a for a in found):
            detail['status'] = 'mixed'
        else:
            detail['status'] = 'missing'
    return dict(cpu=cpu, variant=variant, roots=len(records),
                files=sum(len(r['files']) for r in records.values()),
                counts=dict(Counter(r['status'] for r in records.values())),
                assets=dict(asset_totals), pods=records)


def run(args):
    variant = getattr(args, 'variant', 'simulator')
    info = scan(args.lockfile, args.cache, args.cpu, variant=variant)
    print(json.dumps(info, indent=2))
    return int(info['counts'].get('present',0)!=info['roots'])
