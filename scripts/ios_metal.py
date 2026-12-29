"""Source-bound AIR object cache and Linux linker for ordinary Metal 2.4 device libraries.

The cache is an explicit builder input. Import requires a trusted development
library containing the exact source. It does not compile new Metal source.
"""
import argparse
import base64
import bz2
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import tarfile


def _require(ok, message):
    if not ok:
        raise ValueError('Metal: ' + message)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _version(value):
    parts = tuple(map(int, value.split('.')))
    _require(1<=len(parts)<=3, 'invalid deployment version')
    return parts+(0,)*(3-len(parts))


def _block(data, pos, size):
    _require(0<=pos<=len(data) and 0<=size<=len(data)-pos,'out of bounds')
    return data[pos:pos+size]


def _tags(data):
    result = {}
    offset = 0
    while offset<len(data):
        key = _block(data,offset,4)
        offset += 4
        if key==b'ENDT':
            _require(offset==len(data),'trailing tag data')
            return result
        _require(key not in result,'duplicate tag')
        n = int.from_bytes(_block(data,offset,2),'little')
        offset += 2
        result[key] = _block(data,offset,n)
        offset += n
    raise ValueError('Metal: missing tag terminator')


def _functions(raw, minimum):
    _require(len(raw)>=92 and raw[:12]==bytes.fromhex('4d544c42 0100 0200 0600 0082'),
             'expected Metal device library v2.6 for iOS')
    _require(struct.unpack_from('<HBB',raw,12)==_version(minimum),'deployment mismatch')
    total,table,n,public,pub_size,private,priv_size,start,size = struct.unpack_from('<9Q',raw,16)
    _require(total==len(raw) and table==88 and table+n+4<=public and
             public+pub_size==private and private+priv_size==start and start+size<=total,
             'invalid section table')
    data = _block(raw,table+4,n)
    count = struct.unpack_from('<I',raw,table)[0]
    _require(0<count<=4096,'invalid number of functions')
    offset = 0
    names = set()
    records = []
    for _ in range(count):
        length = int.from_bytes(_block(data,offset,4),'little')
        tags = _tags(_block(data,offset+4,length-4))
        offset += length
        required = {b'NAME',b'TYPE',b'HASH',b'VERS',b'OFFT',b'MDSZ'}
        _require(required<=tags.keys()<=required|{b'SOFF'},'unsupported function record')
        name = tags[b'NAME']
        _require(re.fullmatch(rb'[A-Za-z_][A-Za-z0-9_]*\0',name) and name not in names,
                 'duplicate or unsupported entry point')
        names.add(name)
        _require(tags[b'TYPE'] in (b'\0',b'\1',b'\2') and tags[b'VERS']==struct.pack('<4H',2,4,2,4),
                 'unsupported shader stage or language')
        u,v,w = struct.unpack('<QQQ',tags[b'OFFT'])
        size_air, = struct.unpack('<Q',tags[b'MDSZ'])
        _require(u+4<=pub_size and v+4<=priv_size and w+size_air<=size,'bad function offsets')
        n_public = struct.unpack_from('<I',raw,public+u)[0]
        _require(8<=n_public<=pub_size-u,'bad reflection size')
        reflection = _block(raw,public+u,n_public)
        _tags(reflection[4:])
        air = _block(raw,start+w,size_air)
        _require(hashlib.sha256(air).digest()==tags[b'HASH'],'AIR digest mismatch')
        _require(air[:4]==b'\xde\xc0\x17\x0b' and air[20:24]==b'BC\xc0\xde' and
                 b'air64_v24-apple-ios'+'.'.join(map(str,_version(minimum))).encode() in air,
                 'invalid device bitcode or deployment target')
        records.append((name,tags[b'TYPE'],tags[b'VERS'],reflection,air))
    _require(offset==n,'truncated function table')
    return records,raw[table+n+4:public],start+size


def _source(raw, extension, end, source, sdk, minimum):
    tags = _tags(extension)
    _require(b'HSRD' in tags,'development library with recorded sources required')
    start,n = struct.unpack('<QQ',tags[b'HSRD'])
    _require(start==end and start+n==len(raw),'invalid source archive')
    data = _block(raw,start,n)
    marker = data.find(b'SARC')
    _require(marker>4 and b'-platform_version ios ' in data[:marker],'missing linker options')
    match = re.search(rb'-platform_version ios ([\d.]+) ([\d.]+) ',data[:marker])
    _require(match and _version(match[1].decode())==_version(minimum) and
             _version(match[2].decode())==_version(sdk),'SDK or iOS target mismatch')
    size = struct.unpack_from('<I',data,marker+4)[0]
    payload = _block(data,marker+8,size)
    _require(payload[:2]==b'0\0' and payload[2:5]==b'BZh','unsupported source archive')
    reader = bz2.BZ2Decompressor()
    expanded = reader.decompress(payload[2:],max_length=16*1024*1024)
    _require(reader.eof and not reader.unused_data,'oversize or truncated source archive')
    with tarfile.open(fileobj=io.BytesIO(expanded),mode='r:') as archive:
        entries = archive.getmembers()
        _require(all(i.isfile() and i.size<=len(expanded) for i in entries),'unsupported archive members')
        actual = [i for i in entries if i.name.endswith('.metal')]
        _require(len(actual)==1 and Path(actual[0].name).name==source.name and
                 archive.extractfile(actual[0]).read()==source.read_bytes(),'source mismatch')
        options = archive.extractfile('metal-options.txt').read().decode().split()
        _require('-fmetal-math-mode=fast' in options and '-fmetal-math-fp32-functions=fast' in options
                 and not any(s.startswith(('-D','-U','-include','-std=')) for s in options),
                 'unexpected shader options')
    _require(data.count(b'SARC')==2,'only a single source and standard library supported')


def _declarations(source):
    text = re.sub(r'//[^\n]*|/\*.*?\*/','',source.read_text(),flags=re.S)
    directives = [s.strip() for s in text.splitlines() if s.lstrip().startswith('#')]
    _require(directives==['#include <metal_stdlib>'],'only standalone sources with metal_stdlib supported')
    items = re.findall(r'\b(vertex|fragment|kernel)\s+\w+\s+(\w+)\s*\(',text)
    _require(items and len(set(n for _,n in items))==len(items),'missing or duplicate shader declaration')
    return {n:['vertex','fragment','kernel'].index(k) for k,n in items}


def _validate(records, source):
    stages = {name[:-1].decode():stage[0] for name,stage,*_ in records}
    _require(stages==_declarations(source),'shader declarations do not match library')
    return stages


def _key(source, minimum, sdk):
    return dict(format=1,source=source.name,sha256=_sha(source.read_bytes()),minimum=minimum,
                sdk=sdk,platform='iphoneos',math='fast',language='2.4')


def prepare(library, source, minimum, sdk, dest):
    raw = library.read_bytes()
    records, extra, end = _functions(raw,minimum)
    _source(raw,extra,end,source,sdk,minimum)
    stages = _validate(records,source)
    key = _key(source,minimum,sdk)
    # Only AIR objects and public reflection enter the cache. No Apple headers,
    # absolute build paths, compiler executables, or source archives are copied.
    objects = [[base64.b64encode(v).decode() for v in row] for row in records]
    doc = dict(input=key,objects=objects,origin=_sha(raw))
    dest.mkdir(parents=True,exist_ok=True)
    path = dest/(key['sha256']+'.json')
    path.write_text(json.dumps(doc,sort_keys=True,separators=(',',':')))
    return dict(source=source.name,entry_points=stages,cache=path.name,sha256=_sha(path.read_bytes()))


def _tag(key, data):
    return key+struct.pack('<H',len(data))+data


def _link(records, minimum):
    table, public, private, bitcode = (bytearray() for _ in range(4))
    for name,stage,version,reflection,air in records:
        offsets = struct.pack('<QQQ',len(public),len(private),len(bitcode))
        body = (_tag(b'NAME',name)+_tag(b'TYPE',stage)+_tag(b'HASH',hashlib.sha256(air).digest())+
                _tag(b'OFFT',offsets)+_tag(b'VERS',version)+_tag(b'MDSZ',struct.pack('<Q',len(air)))+b'ENDT')
        table.extend(struct.pack('<I',4+len(body))+body)
        public.extend(reflection)
        private.extend(struct.pack('<I',8)+b'ENDT')
        bitcode.extend(air)
    a = 92+len(table)
    b = a+len(public)
    c = b+len(private)
    header = struct.pack('<4sHHHBBHBB9QI',b'MTLB',1,2,6,0,130,*_version(minimum),
                         c+len(bitcode),88,len(table),a,len(public),b,len(private),c,len(bitcode),len(records))
    return header+table+public+private+bitcode


def link_cached(cache, manifest, source, minimum, sdk, dest):
    key = _key(source,minimum,sdk)
    path = cache/(key['sha256']+'.json')
    trusted = json.loads(manifest.read_text())
    _require(path.is_file() and path.name in trusted,'no approved AIR objects for '+source.name)
    raw = path.read_bytes()
    _require(_sha(raw)==trusted[path.name],'untrusted AIR cache contents')
    doc = json.loads(raw)
    _require(doc['input']==key,'cache parameters differ')
    records = [tuple(base64.b64decode(v,validate=True) for v in row) for row in doc['objects']]
    binary = _link(records,minimum)
    check,_,_ = _functions(binary,minimum)
    _require(records==check,'relinked AIR or reflection differs')
    stages = _validate(check,source)
    dest.write_bytes(binary)
    return dict(mode='cached-air-linux-link',input=key,entry_points=stages,origin=doc['origin'],
                sha256=_sha(binary),cache_sha256=_sha(raw),private_debug_info=False)


if __name__=='__main__':
    ap = argparse.ArgumentParser(description='Import verified Metal device AIR into a private cache')
    ap.add_argument('library',type=Path)
    ap.add_argument('source',type=Path)
    ap.add_argument('dest',type=Path)
    ap.add_argument('--minimum',required=True)
    ap.add_argument('--sdk',required=True)
    args = ap.parse_args()
    print(json.dumps(prepare(args.library,args.source,args.minimum,args.sdk,args.dest)))
