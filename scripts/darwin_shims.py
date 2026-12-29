#!/usr/bin/env python3
"""Darwin CLI compatibility shims for running Apple/CocoaPods tooling on Linux.

Provides faithful, dependency-free Python implementations of:
  - PlistBuddy (/usr/libexec/PlistBuddy): Print, Set, Add, Delete, Clear, Merge (-c, -x)
  - plutil: -convert (xml1/binary1/json), -lint, -p, -extract, -replace
  - xcode-select / xcodebuild / xcrun / sw_vers / lipo / otool / md5

Install into `$TRIDOCK_HOME/shims/bin` via `python3 scripts/darwin_shims.py install --shims-dir ...`.
"""

import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path


# ---------------------------------------------------------------------------
# PlistBuddy implementation
# ---------------------------------------------------------------------------

def _load_plist(path, allow_missing=False):
    p = Path(path)
    if not p.is_file():
        if allow_missing:
            return {}, plistlib.FMT_XML
        raise FileNotFoundError(f'File Doesn\'t Exist, Will Create: {path}')
    raw = p.read_bytes()
    if not raw.strip():
        return {}, plistlib.FMT_XML
    fmt = plistlib.FMT_BINARY if raw.startswith(b'bplist00') else plistlib.FMT_XML
    return plistlib.loads(raw), fmt


def _save_plist(path, data, fmt=plistlib.FMT_XML):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(plistlib.dumps(data, fmt=fmt, sort_keys=True))


def _split_keypath(keypath):
    """Split PlistBuddy keypath like ':CFBundleURLTypes:0:CFBundleURLSchemes:' into tokens.

    A trailing colon (e.g. ':arr:') is preserved as an empty string token '' meaning
    append to array.
    """
    if not keypath or keypath == ':':
        return []
    s = keypath[1:] if keypath.startswith(':') else keypath
    tokens = []
    buf = []
    escaped = False
    for ch in s:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == '\\':
            escaped = True
        elif ch == ':':
            tokens.append(''.join(buf))
            buf = []
        else:
            buf.append(ch)
    tokens.append(''.join(buf))
    return tokens


def _coerce_value(type_name, raw_val):
    t = type_name.lower()
    if t == 'string':
        return '' if raw_val is None else str(raw_val)
    if t == 'integer':
        return int(raw_val)
    if t == 'real':
        return float(raw_val)
    if t == 'bool':
        v = str(raw_val).strip().lower()
        return v in ('true', 'yes', '1')
    if t == 'array':
        return []
    if t == 'dict':
        return {}
    if t == 'data':
        return (raw_val or '').encode('utf-8')
    raise ValueError(f'Unsupported PlistBuddy type: {type_name}')


def _resolve_parent(root, tokens):
    cur = root
    for tok in tokens[:-1]:
        if isinstance(cur, list):
            idx = int(tok)
            cur = cur[idx]
        elif isinstance(cur, dict):
            if tok not in cur:
                raise KeyError(f'Entry, "{tok}", Does Not Exist')
            cur = cur[tok]
        else:
            raise KeyError(f'Cannot traverse into {type(cur).__name__} at "{tok}"')
    return cur, tokens[-1]


def _format_plist_text(val, indent=0):
    pad = ' ' * indent
    if isinstance(val, dict):
        lines = [f'{pad}Dict {{']
        for k, v in val.items():
            if isinstance(v, (dict, list)):
                lines.append(f'{pad}    {k} = {_format_plist_text(v, indent + 4).lstrip()}')
            else:
                lines.append(f'{pad}    {k} = {v}')
        lines.append(f'{pad}}}')
        return '\n'.join(lines)
    if isinstance(val, list):
        lines = [f'{pad}Array {{']
        for item in val:
            if isinstance(item, (dict, list)):
                lines.append(_format_plist_text(item, indent + 4))
            else:
                lines.append(f'{pad}    {item}')
        lines.append(f'{pad}}}')
        return '\n'.join(lines)
    if isinstance(val, bool):
        return 'true' if val else 'false'
    return str(val)


def _plistbuddy_exec(root, cmd_str, xml_out=False):
    parts = shlex.split(cmd_str)
    if not parts:
        return root, False, None
    op = parts[0].lower()

    if op == 'print':
        tokens = _split_keypath(parts[1]) if len(parts) > 1 else []
        cur = root
        for tok in tokens:
            if tok == '':
                continue
            if isinstance(cur, list):
                cur = cur[int(tok)]
            elif isinstance(cur, dict) and tok in cur:
                cur = cur[tok]
            else:
                raise KeyError(f'Print: Entry, ":{":".join(tokens)}", Does Not Exist')
        if xml_out:
            out = plistlib.dumps(cur, fmt=plistlib.FMT_XML).decode('utf-8')
        else:
            out = _format_plist_text(cur)
        return root, False, out

    if op == 'delete':
        if len(parts) < 2:
            raise ValueError('Delete requires an entry path')
        tokens = _split_keypath(parts[1])
        if not tokens:
            return {}, True, None
        parent, last = _resolve_parent(root, tokens)
        if isinstance(parent, list):
            idx = int(last)
            del parent[idx]
        elif isinstance(parent, dict):
            if last not in parent:
                raise KeyError(f'Delete: Entry, "{parts[1]}", Does Not Exist')
            del parent[last]
        else:
            raise KeyError(f'Delete: Entry, "{parts[1]}", Does Not Exist')
        return root, True, None

    if op == 'set':
        if len(parts) < 3:
            raise ValueError('Set requires entry path and value')
        tokens = _split_keypath(parts[1])
        raw_val = ' '.join(parts[2:])
        parent, last = _resolve_parent(root, tokens)
        if isinstance(parent, list):
            idx = int(last)
            existing = parent[idx]
            if isinstance(existing, bool):
                parent[idx] = raw_val.lower() in ('true', 'yes', '1')
            elif isinstance(existing, int):
                parent[idx] = int(raw_val)
            elif isinstance(existing, float):
                parent[idx] = float(raw_val)
            else:
                parent[idx] = raw_val
        elif isinstance(parent, dict):
            if last not in parent:
                raise KeyError(f'Set: Entry, "{parts[1]}", Does Not Exist')
            existing = parent[last]
            if isinstance(existing, bool):
                parent[last] = raw_val.lower() in ('true', 'yes', '1')
            elif isinstance(existing, int):
                parent[last] = int(raw_val)
            elif isinstance(existing, float):
                parent[last] = float(raw_val)
            else:
                parent[last] = raw_val
        else:
            raise KeyError(f'Set: Entry, "{parts[1]}", Does Not Exist')
        return root, True, None

    if op == 'add':
        if len(parts) < 3:
            raise ValueError('Add requires entry path and type')
        tokens = _split_keypath(parts[1])
        type_name = parts[2]
        raw_val = ' '.join(parts[3:]) if len(parts) > 3 else None
        val = _coerce_value(type_name, raw_val)
        if not tokens:
            return val, True, None
        parent, last = _resolve_parent(root, tokens)
        if isinstance(parent, list):
            if last == '':
                parent.append(val)
            else:
                idx = int(last)
                if idx >= len(parent):
                    parent.append(val)
                else:
                    parent.insert(idx, val)
        elif isinstance(parent, dict):
            if last in parent:
                raise KeyError(f'Add: "{parts[1]}" Entry Already Exists')
            parent[last] = val
        else:
            raise KeyError(f'Add: cannot add to {type(parent).__name__}')
        return root, True, None

    if op == 'clear':
        type_name = parts[1] if len(parts) > 1 else 'dict'
        return _coerce_value(type_name, None), True, None

    if op == 'merge':
        if len(parts) < 2:
            raise ValueError('Merge requires source file')
        src_data, _ = _load_plist(parts[1])
        tokens = _split_keypath(parts[2]) if len(parts) > 2 else []
        target = root
        for tok in tokens:
            target = target[int(tok)] if isinstance(target, list) else target[tok]
        if isinstance(target, dict) and isinstance(src_data, dict):
            target.update(src_data)
        elif isinstance(target, list) and isinstance(src_data, list):
            target.extend(src_data)
        return root, True, None

    if op in ('save', 'exit'):
        return root, True, None

    raise ValueError(f'Unsupported PlistBuddy command: {cmd_str}')


def run_plistbuddy(argv):
    xml_out = False
    commands = []
    plist_file = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == '-x':
            xml_out = True
        elif a == '-c' and i + 1 < len(argv):
            commands.append(argv[i + 1])
            i += 1
        elif a == '-h':
            print('PlistBuddy (TriDock Linux shim): -c <command> [-x] <file.plist>')
            return 0
        elif not a.startswith('-'):
            plist_file = a
        i += 1

    if not plist_file:
        sys.stderr.write('PlistBuddy: missing plist file\n')
        return 1

    allow_missing = any(c.strip().lower().startswith(('add ', 'clear')) for c in commands)
    try:
        data, fmt = _load_plist(plist_file, allow_missing=allow_missing)
    except FileNotFoundError as exc:
        sys.stderr.write(f'{exc}\n')
        return 1

    dirty = False
    rc = 0
    for cmd in commands:
        try:
            data, changed, out = _plistbuddy_exec(data, cmd, xml_out=xml_out)
            dirty = dirty or changed
            if out is not None:
                print(out)
        except Exception as exc:
            sys.stderr.write(f'{exc}\n')
            rc = 1

    if dirty:
        _save_plist(plist_file, data, fmt=fmt)
    return rc


# ---------------------------------------------------------------------------
# plutil implementation
# ---------------------------------------------------------------------------

def run_plutil(argv):
    if not argv:
        sys.stderr.write('plutil: missing command\n')
        return 1
    cmd = argv[0]
    if cmd == '-lint':
        rc = 0
        for p in argv[1:]:
            try:
                _load_plist(p)
                print(f'{p}: OK')
            except Exception as exc:
                sys.stderr.write(f'{p}: {exc}\n')
                rc = 1
        return rc

    if cmd == '-p':
        for p in argv[1:]:
            data, _ = _load_plist(p)
            print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
        return 0

    if cmd == '-convert':
        if len(argv) < 3:
            sys.stderr.write('plutil -convert <fmt> [-o <out>] <file>\n')
            return 1
        target_fmt = argv[1]
        out_path = None
        files = []
        i = 2
        while i < len(argv):
            if argv[i] == '-o' and i + 1 < len(argv):
                out_path = argv[i + 1]
                i += 2
            elif argv[i] == '-s':
                i += 1
            else:
                files.append(argv[i])
                i += 1
        for src in files:
            data, _ = _load_plist(src)
            dst = out_path or src
            if target_fmt == 'json':
                text = json.dumps(data, ensure_ascii=False, default=str)
                if dst == '-':
                    print(text)
                else:
                    Path(dst).write_text(text, encoding='utf-8')
            elif target_fmt == 'xml1':
                raw = plistlib.dumps(data, fmt=plistlib.FMT_XML)
                if dst == '-':
                    sys.stdout.buffer.write(raw)
                else:
                    Path(dst).write_bytes(raw)
            elif target_fmt == 'binary1':
                raw = plistlib.dumps(data, fmt=plistlib.FMT_BINARY)
                if dst == '-':
                    sys.stdout.buffer.write(raw)
                else:
                    Path(dst).write_bytes(raw)
            else:
                sys.stderr.write(f'plutil: unsupported format {target_fmt}\n')
                return 1
        return 0

    if cmd == '-extract' and len(argv) >= 4:
        keypath, fmt_name, src = argv[1], argv[2], argv[3]
        data, _ = _load_plist(src)
        cur = data
        for tok in keypath.split('.'):
            if not tok:
                continue
            cur = cur[int(tok)] if isinstance(cur, list) else cur[tok]
        if fmt_name == 'raw':
            print(cur)
        elif fmt_name == 'json':
            print(json.dumps(cur, ensure_ascii=False, default=str))
        else:
            sys.stdout.buffer.write(plistlib.dumps(cur, fmt=plistlib.FMT_XML))
        return 0

    sys.stderr.write(f'plutil: unsupported arguments: {argv}\n')
    return 1


# ---------------------------------------------------------------------------
# Xcode / Darwin toolchain shims installer
# ---------------------------------------------------------------------------

def _write_exe(path, content):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding='utf-8')
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


def install_shims(shims_root, sdk_path=None, install_system_plistbuddy=False):
    root = Path(shims_root).resolve()
    bin_dir = root / 'bin'
    dev_dir = root / 'Developer'
    sdk_link = dev_dir / 'Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS.sdk'
    bin_dir.mkdir(parents=True, exist_ok=True)
    sdk_link.parent.mkdir(parents=True, exist_ok=True)

    if __package__:
        from . import ios_cross
    else:
        import ios_cross
    selected = ios_cross.resolve_sdk_path(sdk_path)
    expected = os.getenv('TRIDOCK_IOS_SDK_VERSION', '').strip()
    sdk_ver = ''
    if sdk_path or expected or selected.is_dir():
        sdk_ver = ios_cross.sdk_settings(selected, expected)['Version']
    if sdk_link.is_symlink():
        sdk_link.unlink()
    if sdk_ver:
        os.symlink(str(selected), str(sdk_link))

    this_script = Path(__file__).resolve()
    # CocoaPods compatibility values are independent of the selected device SDK.
    xcode_ver = os.getenv('TRIDOCK_XCODE_VERSION', '16.2')
    xcode_build = os.getenv('TRIDOCK_XCODE_BUILD', '16C5032a')
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)*', xcode_ver) or not re.fullmatch(r'[A-Za-z0-9]+', xcode_build):
        raise ValueError('Invalid Xcode compatibility version')

    # PlistBuddy
    pb = _write_exe(
        bin_dir / 'PlistBuddy',
        f'#!/usr/bin/env bash\nexec python3 "{this_script}" plistbuddy "$@"\n',
    )

    # plutil
    _write_exe(
        bin_dir / 'plutil',
        f'#!/usr/bin/env bash\nexec python3 "{this_script}" plutil "$@"\n',
    )

    # xcode-select
    _write_exe(
        bin_dir / 'xcode-select',
        f"""#!/usr/bin/env bash
case "${{1:-}}" in
  -p|--print-path) echo "{dev_dir}" ;;
  -v|--version) echo "xcode-select version 2409." ;;
  *) echo "{dev_dir}" ;;
esac
""",
    )

    # xcodebuild
    _write_exe(
        bin_dir / 'xcodebuild',
        f"""#!/usr/bin/env bash
case "${{1:-}}" in
  -version)
    echo "Xcode {xcode_ver}"
    echo "Build version {xcode_build}"
    ;;
  -showsdks)
    echo "iOS SDKs:"
    [[ -n "{sdk_ver}" ]] && echo "    iOS {sdk_ver}   -sdk iphoneos{sdk_ver}"
    exit 0
    ;;
  *)
    echo "TriDock Linux shim: xcodebuild $* is handled by tridock ios-cross (not Apple xcodebuild)" >&2
    exit 1
    ;;
esac
""",
    )

    # sw_vers
    _write_exe(
        bin_dir / 'sw_vers',
        """#!/usr/bin/env bash
case "${1:-}" in
  -productName) echo "macOS" ;;
  -productVersion) echo "15.0" ;;
  -buildVersion) echo "24A335" ;;
  *)
    echo "ProductName:		macOS"
    echo "ProductVersion:		15.0"
    echo "BuildVersion:		24A335"
    ;;
esac
""",
    )

    # lipo -> llvm-lipo
    _write_exe(
        bin_dir / 'lipo',
        """#!/usr/bin/env bash
for cand in /usr/lib/llvm-22/bin/llvm-lipo /usr/lib/llvm-21/bin/llvm-lipo llvm-lipo-22 llvm-lipo-21 llvm-lipo; do
  if command -v "$cand" >/dev/null 2>&1; then
    exec "$cand" "$@"
  fi
done
echo "TriDock shim: llvm-lipo not found" >&2
exit 127
""",
    )

    # otool -> llvm-otool
    _write_exe(
        bin_dir / 'otool',
        """#!/usr/bin/env bash
for cand in /usr/lib/llvm-22/bin/llvm-otool /usr/lib/llvm-21/bin/llvm-otool llvm-otool-22 llvm-otool-21 llvm-otool; do
  if command -v "$cand" >/dev/null 2>&1; then
    exec "$cand" "$@"
  fi
done
echo "TriDock shim: llvm-otool not found" >&2
exit 127
""",
    )

    # xcrun
    _write_exe(
        bin_dir / 'xcrun',
        f"""#!/usr/bin/env bash
set -e
if [[ "${{1:-}}" == "xcode-select" ]]; then
  shift
  exec "{bin_dir}/xcode-select" "$@"
fi
if [[ "${{1:-}}" == "--find" && -n "${{2:-}}" ]]; then
  command -v "$2"
  exit $?
fi
if [[ "${{1:-}}" == "--sdk" ]]; then
  [[ -n "{sdk_ver}" && ( "${{2:-}}" == iphoneos || "${{2:-}}" == iphoneos{sdk_ver} ) ]] || exit 1
  shift 2
  if [[ "${{1:-}}" == "--show-sdk-path" ]]; then
    echo {shlex.quote(str(selected))}
    exit 0
  elif [[ "${{1:-}}" == "--show-sdk-version" ]]; then
    echo "{sdk_ver}"
    exit 0
  elif [[ "${{1:-}}" == "--find" && -n "${{2:-}}" ]]; then
    command -v "$2"
    exit $?
  fi
fi
if [[ $# -gt 0 ]]; then
  tool="$1"; shift
  exec "$tool" "$@"
fi
""",
    )

    # md5 (macOS md5 -q / -s compatibility)
    _write_exe(
        bin_dir / 'md5',
        """#!/usr/bin/env bash
if [[ "${1:-}" == "-q" && -n "${2:-}" ]]; then
  md5sum "$2" | awk '{print $1}'
elif [[ "${1:-}" == "-s" && -n "${2:-}" ]]; then
  printf '%s' "$2" | md5sum | awk '{print $1}'
else
  md5sum "$@"
fi
""",
    )

    # sh -> bash (on macOS /bin/sh is bash; Ubuntu/Debian dash fails on `set -o pipefail`
    # and bash arrays used by iOS Podfile pre_install/post_install hooks invoked via `sh script.sh`)
    _write_exe(
        bin_dir / 'sh',
        """#!/usr/bin/env bash
exec /bin/bash "$@"
""",
    )

    sys_pb_installed = False
    if install_system_plistbuddy and sys.platform.startswith('linux'):
        sys_pb = Path('/usr/libexec/PlistBuddy')
        try:
            sys_pb.parent.mkdir(parents=True, exist_ok=True)
            if sys_pb.is_symlink() or sys_pb.exists():
                if sys_pb.resolve() != pb.resolve():
                    raise ValueError(f"Refusing to overwrite {sys_pb}")
            else:
                os.symlink(str(pb), str(sys_pb))
            sys_pb_installed = True
        except OSError:
            sys_pb_installed = False

    return {
        'shims_bin': str(bin_dir),
        'developer_dir': str(dev_dir),
        'sdk_link': str(sdk_link),
        'xcode_version': xcode_ver, 'sdk_version': sdk_ver or None,
        'system_plistbuddy': sys_pb_installed,
    }


# ---------------------------------------------------------------------------
# Linux concurrent HTTP archive downloader
# ---------------------------------------------------------------------------

def run_archive_downloader(argv):
    """Concurrent HTTP downloader implementing downloads.json manifest protocol."""
    if not argv:
        sys.stderr.write('usage: archive-downloader <downloads.json>\n')
        return 2
    sheet_path = Path(argv[0])
    payload = json.loads(sheet_path.read_text(encoding='utf-8'))
    items = payload.get('data', []) or []
    headers = payload.get('headers', {}) or {}
    if not items:
        return 0

    root = os.environ.get('TRIDOCK_POD_ARCHIVES')
    manifest = os.environ.get('TRIDOCK_POD_ARCHIVE_MANIFEST')
    if bool(root)!=bool(manifest):
        raise ValueError('Both archive directory and manifest are required')
    pinned = {}
    if manifest:
        for entry in json.loads(Path(manifest).read_text()):
            digest = entry['sha256']
            if not re.fullmatch('[0-9a-f]{64}',digest) or entry['url'] in pinned:
                raise ValueError('Invalid Pod archive manifest')
            pinned[entry['url']] = entry

    def _fetch_one(item):
        url = str(item['url'])
        dst = Path(str(item['path']))
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + f'.part.{os.getpid()}')
        if url in pinned:
            entry = pinned[url]
            src = Path(root)/entry['sha256']
            data = src.read_bytes()
            if (len(data)!=entry['size'] or hashlib.sha256(data).hexdigest()!=entry['sha256']):
                raise ValueError('Pinned Pod archive failed verification')
            tmp.write_bytes(data)
            tmp.replace(dst)
            sys.stderr.write('[archive-downloader] verified archive '+entry['name']+'\n')
            return item.get('name',dst.name), None
        last_err = None
        for _ in range(3):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, 'wb') as out:
                    shutil.copyfileobj(resp, out, length=1024 * 1024)
                    size = resp.headers.get('Content-Length')
                    if not out.tell() or (size is not None and out.tell() != int(size)):
                        raise IOError('Incomplete download')
                tmp.replace(dst)
                return item.get('name', dst.name), None
            except Exception as exc:
                last_err = exc
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return item.get('name', dst.name), str(last_err)

    jobs = int(os.getenv('TRIDOCK_DOWNLOAD_JOBS', '16'))
    failures = []
    with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(items)))) as ex:
        futs = [ex.submit(_fetch_one, it) for it in items]
        for fut in as_completed(futs):
            name, err = fut.result()
            if err:
                failures.append((name, err))
                sys.stderr.write(f'[archive-downloader] failed {name}: {err}\n')
    return 1 if failures else 0


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        sys.stderr.write('usage: darwin_shims.py <plistbuddy|plutil|archive-downloader|install> ...\n')
        return 2
    cmd = args[0]
    if cmd == 'plistbuddy':
        return run_plistbuddy(args[1:])
    if cmd == 'plutil':
        return run_plutil(args[1:])
    if cmd == 'archive-downloader':
        return run_archive_downloader(args[1:])
    if cmd == 'install':
        p = argparse.ArgumentParser()
        p.add_argument('--shims-dir', required=True)
        p.add_argument('--sdk', default=os.getenv('TRIDOCK_IOS_SDK', ''))
        p.add_argument('--system-plistbuddy', action='store_true')
        ns = p.parse_args(args[1:])
        info = install_shims(ns.shims_dir, sdk_path=ns.sdk or None,
                             install_system_plistbuddy=ns.system_plistbuddy)
        print(json.dumps(info, indent=2))
        return 0
    sys.stderr.write(f'unknown subcommand: {cmd}\n')
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
