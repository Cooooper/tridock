"""Read ELF version requirements without executing the inspected tools."""
import os
import platform
from pathlib import Path
import re
import shutil
import struct


def version(s):
    if not re.fullmatch(r'\d+\.\d+(?:\.\d+)?', s):
        raise ValueError('Expected a glibc version, for example 2.32')
    return tuple(map(int, s.split('.'))) + (0,)*(2-s.count('.'))


def glibc():
    try:
        libc, number = os.confstr('CS_GNU_LIBC_VERSION').split()
    except (AttributeError, OSError, ValueError):
        libc, number = platform.libc_ver()
    return number if libc == 'glibc' and number else None


def elf_needs(path):
    """Only GNU verneed (imports), never exported versions or arbitrary strings."""
    with Path(path).open('rb') as f:
        def read(pos, n):
            if n < 0 or n > 32*1024*1024:
                raise ValueError('invalid ELF size')
            f.seek(pos)
            data = f.read(n)
            if len(data) != n:
                raise ValueError('short ELF data')
            return data
        if f.read(4) != b'\x7fELF':
            return None
        if read(4,2) != b'\x02\x01':
            raise ValueError('expected a little-endian 64-bit ELF')
        machine, = struct.unpack('<H',read(18,2))
        off, = struct.unpack('<Q',read(40,8))
        width, count = struct.unpack('<HH',read(58,4))
        if not count or width != 64:
            raise ValueError('missing ELF sections')
        sections = list(struct.iter_unpack('<IIQQQQIIQQ',read(off,width*count)))
        versions = set()
        for sec in sections:
            if sec[1] != 0x6ffffffe:
                continue
            names = sections[sec[6]]
            strings = read(names[4],names[5])
            if sec[5] > 4*1024*1024:
                raise ValueError('oversized ELF verneed')
            data = read(sec[4],sec[5])
            pos = 0
            while True:
                _, num, _, aux, nxt = struct.unpack_from('<HHIII',data,pos)
                at = pos + aux
                for i in range(num):
                    _, _, _, idx, step = struct.unpack_from('<IHHII',data,at)
                    name = strings[idx:strings.index(b'\0',idx)]
                    if re.fullmatch(rb'GLIBC_\d+\.\d+(?:\.\d+)?',name):
                        versions.add(name[6:].decode())
                    if not step and i+1 < num:
                        raise ValueError('short ELF version list')
                    at += step
                if not nxt:
                    break
                pos += nxt
        return machine, max(versions,key=version,default=None)


def audit(tools, env, target=None, compat=False):
    actual = glibc()
    requested = target or actual
    arch = platform.machine()
    failures, rows = [], []
    if not requested:
        failures.append('GNU libc not detected')
    else:
        version(requested)
        if compat and version(requested) < version('2.35'):
            failures.append('glibc >= 2.35')
    seen = set()
    for name in tools:
        path = shutil.which(str(name), path=env.get('PATH'))
        if not path:
            continue  # Presence is reported by doctor in its owning category.
        real = Path(path).resolve()
        if real in seen:
            continue
        seen.add(real)
        row = dict(tool=str(name),path=str(real))
        rows.append(row)
        try:
            info = elf_needs(real)
            if info is None:
                row['status'] = 'non-ELF'
                continue
            machine, need = info
            row.update(machine={62:'x86_64',183:'aarch64'}.get(machine,str(machine)), glibc=need)
            if row['machine'] != arch:
                failures.append(f"{name}: {row['machine']} binary on {arch}")
            if need and requested and version(need)>version(requested):
                failures.append(f'{name}: GLIBC_{need} required, got {requested}')
        except (OSError, IndexError, ValueError, struct.error, OverflowError) as exc:
            failures.append(f'{name}: cannot inspect ELF ({exc})')
    return dict(host_glibc=actual, target_glibc=requested, arch=arch,
                scope='direct ELF imports only', tools=rows, incompatible=failures)
