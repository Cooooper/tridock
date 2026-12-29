"""Package a minimal, normalized iPhoneOS cross-compilation sysroot for Linux hosts.

Extracts only static declarations (.h, .modulemap, .tbd, .swiftinterface,
.swiftdoc, .swiftmodule, SDKSettings) plus libclang_rt.ios.a and
libswiftCompatibility*.a. Strips non-standard Apple TAPI sub-arch tokens
(e.g. arm64e.x1-ios) so upstream Linux LLVM ld64.lld consumes TBDs directly
with zero runtime patching.

Never commits or embeds Apple files into source repositories.
"""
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
import time

if __package__:
    from .ios_cross import inspect_sdk, normalize_tbd_text, resolve_sdk_path
else:
    from ios_cross import inspect_sdk, normalize_tbd_text, resolve_sdk_path


def _sha256_file(path):
    sha = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(chunk)
    return sha.hexdigest()


def pack_sdk(sdk_path, out_archive, include_swiftmodule_bin=False):
    """Create a compressed minimal arm64-apple-ios sysroot tarball for Linux."""
    start = time.monotonic()
    sdk = Path(sdk_path).expanduser().resolve()
    info = inspect_sdk(sdk)
    if not info['ready']:
        raise ValueError('Invalid iPhoneOS SDK: ' + str(info['missing']))
    out = Path(out_archive).expanduser().resolve()
    if out.is_relative_to(sdk):
        raise ValueError('SDK archive must be outside the source SDK')
    out.parent.mkdir(parents=True, exist_ok=True)

    # Locate Apple toolchain runtime archives (libclang_rt.ios.a + libswiftCompatibility*.a)
    rt_ios = None
    swift_compat_files = []
    if sys.platform == 'darwin' and shutil.which('xcrun'):
        active = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
        if not active or Path(active).resolve() != sdk:
            raise ValueError('xcrun selects another SDK. Set DEVELOPER_DIR to the matching Xcode before packing.')
        try:
            clang_res = Path(subprocess.check_output(['xcrun', 'clang', '--print-resource-dir'], text=True).strip())
            cand = clang_res / 'lib/darwin/libclang_rt.ios.a'
            if cand.is_file():
                rt_ios = cand
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            swift_bin = Path(subprocess.check_output(['xcrun', '--find', 'swiftc'], text=True).strip())
            compat_dir = swift_bin.parents[1] / 'lib/swift/iphoneos'
            if compat_dir.is_dir():
                swift_compat_files = sorted(compat_dir.glob('libswiftCompatibility*.a'))
        except (OSError, subprocess.SubprocessError):
            pass

    stats = {'files': 0, 'symlinks': 0, 'tbd_normalized': 0, 'skipped': 0}

    with tempfile.TemporaryDirectory(prefix='tridock-sdk-pack-') as tmp:
        stage = Path(tmp) / 'ios-sdk'
        stage.mkdir()

        for fname in ('SDKSettings.json', 'SDKSettings.plist', 'SystemVersion.plist'):
            src = sdk / fname
            if src.is_file():
                shutil.copy2(src, stage / fname)
                stats['files'] += 1

        # Copy usr/include, usr/lib, System/Library/{Frameworks,SubFrameworks,CoreServices}
        # and System/Cryptexes (WebKit, JavaScriptCore, AuthenticationServices, SafariServices)
        keep_roots = (
            'usr/include',
            'usr/lib',
            'System/Library/Frameworks',
            'System/Library/SubFrameworks',
            'System/Library/CoreServices',
            'System/Cryptexes',
        )
        skip_suffixes = ('.docc', '.swiftdoc', '.swiftsourceinfo', '.abi.json')
        if not include_swiftmodule_bin:
            skip_suffixes = skip_suffixes + ('.swiftmodule',)

        for rel_root in keep_roots:
            src_root = sdk / rel_root
            if not src_root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(src_root):
                rel_dir = Path(dirpath).relative_to(sdk)
                dst_dir = stage / rel_dir
                dst_dir.mkdir(parents=True, exist_ok=True)
                # Preserve directory symlinks (e.g. Framework/Versions/Current)
                for d in list(dirnames):
                    sp = Path(dirpath) / d
                    if sp.is_symlink():
                        os.symlink(os.readlink(sp), dst_dir / d)
                        stats['symlinks'] += 1
                        dirnames.remove(d)
                    elif d in ('Documentation', '_CodeSignature'):
                        dirnames.remove(d)
                for f in filenames:
                    sp = Path(dirpath) / f
                    dp = dst_dir / f
                    if sp.is_symlink():
                        os.symlink(os.readlink(sp), dp)
                        stats['symlinks'] += 1
                        continue
                    if f.endswith(skip_suffixes) and sp.parent.suffix != '.framework':
                        stats['skipped'] += 1
                        continue
                    if f.endswith('.tbd'):
                        raw = sp.read_text(errors='replace')
                        patched = normalize_tbd_text(raw)
                        if patched != raw:
                            stats['tbd_normalized'] += 1
                        dp.write_text(patched, encoding='utf-8')
                        stats['files'] += 1
                    else:
                        shutil.copy2(sp, dp)
                        stats['files'] += 1

        # Embed toolchain helper archives in usr/lib/tridock-rt for Linux ld64.lld
        rt_dir = stage / 'usr/lib/tridock-rt'
        rt_dir.mkdir(parents=True, exist_ok=True)
        rt_included = []
        if rt_ios:
            shutil.copy2(rt_ios, rt_dir / rt_ios.name)
            rt_included.append(rt_ios.name)
            stats['files'] += 1
        for cf in swift_compat_files:
            shutil.copy2(cf, rt_dir / cf.name)
            rt_included.append(cf.name)
            stats['files'] += 1

        # Pack with pigz if available for speed
        tmp_out = out.with_suffix(out.suffix + f'.{os.getpid()}.tmp')
        if shutil.which('pigz'):
            subprocess.run(
                ['tar', '--use-compress-program=pigz', '-cf', str(tmp_out), '-C', tmp, 'ios-sdk'],
                check=True,
            )
        else:
            with tarfile.open(tmp_out, 'w:gz', compresslevel=6) as tf:
                tf.add(stage, arcname='ios-sdk')
        tmp_out.replace(out)

    sha = _sha256_file(out)
    return {
        'archive': str(out), 'sdk_version': info['version'],
        'bytes': out.stat().st_size,
        'mb': round(out.stat().st_size / 1024 / 1024, 2),
        'sha256': sha,
        'runtime_archives': rt_included,
        'stats': stats,
        'seconds': round(time.monotonic() - start, 2),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, default=None, help='Path to iPhoneOS.sdk (defaults to TRIDOCK_IOS_SDK or the managed SDK)')
    parser.add_argument('--out', type=Path, required=True, help='Output .tar.gz path')
    parser.add_argument('--include-swiftmodule-bin', action='store_true')
    args = parser.parse_args(argv)
    sdk = resolve_sdk_path(args.sdk)
    if not (args.sdk or os.getenv('TRIDOCK_IOS_SDK') or sdk.is_dir()):
        if sys.platform != 'darwin' or not shutil.which('xcrun'):
            parser.error('Provide --sdk or TRIDOCK_IOS_SDK')
        sdk = Path(subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip())
    info = pack_sdk(sdk, args.out, include_swiftmodule_bin=args.include_swiftmodule_bin)
    print(json.dumps(info, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
