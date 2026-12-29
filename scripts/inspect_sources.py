"""Scan explicit imports and ArkUI decorators across source trees without loading project code."""
import argparse
from collections import defaultdict, deque
import json
from pathlib import Path
import re

EXTENSIONS={'.h','.m','.mm','.swift','.java','.kt','.ts','.ets'}
IGNORE={'out','build','node_modules','oh_modules','Pods','DerivedData','vendor','dist'}
OBJC=re.compile(r'^\s*#\s*(?:import|include)\s*[<"]([^>"]+)[>"]',re.M)
PACKAGE=re.compile(r'^\s*package\s+([\w.]+)',re.M)
IMPORT=re.compile(r'^\s*import\s+(?:static\s+)?([\w.*]+)',re.M)
SCRIPT=re.compile(r"""(?:\bfrom\s*|^\s*import\s*|\brequire\(\s*)['"]([^'"]+)['"]""",re.M)
DEVICE={'UIKit','SwiftUI','WidgetKit','CoreMotion','CoreLocation','AVFoundation','MapKit','WebKit','UserNotifications'}


def scan(root):
    root=Path(root).resolve()
    content={}
    symbols=defaultdict(list)
    for path in sorted(root.rglob('*')):
        rel=path.relative_to(root)
        if any(p.startswith('.') or p in IGNORE for p in rel.parts) or path.is_symlink():
            continue
        if path.suffix not in EXTENSIONS or not path.is_file() or path.name.endswith('.d.ts'):
            continue
        src=path.read_text(errors='replace')
        content[rel]=src
        if path.suffix in {'.kt','.java'}:
            package=PACKAGE.search(src)
            if package:
                symbols[package[1]+'.'+path.stem].append(rel)
        elif path.suffix=='.h':
            symbols[path.name].append(rel)
    if not content:
        raise ValueError('No supported source inputs')
    edges=defaultdict(set)
    external=defaultdict(set)
    def resolve(file,ref):
        local=(file.parent/ref)
        if local in content:
            return local
        if ref.startswith('.'):
            candidate=(root/local).resolve()
            if root in candidate.parents:
                key=candidate.relative_to(root)
                for target in [key,Path(str(key)+'.ts'),Path(str(key)+'.ets'),key/'Index.ets']:
                    if target in content:return target
        if len(symbols.get(ref,[]))==1:
            return symbols[ref][0]
        return None
    for manifest in sorted(root.rglob('oh-package.json5')):
        if any(p.startswith('.') or p in IGNORE for p in manifest.relative_to(root).parts):
            continue
        if manifest.is_symlink() or not manifest.is_file():continue
        text=manifest.read_text(errors='replace')
        name=re.search(r"""["']name["']\s*:\s*["']([^'"]+)["']""",text)
        main=re.search(r"""["']main["']\s*:\s*["']([^'"]+)["']""",text)
        if name and main:
            file=manifest.parent.relative_to(root)/main[1]
            if file in content:symbols[name[1]].append(file)
    for f,src in content.items():
        if f.suffix in {'.m','.mm','.h'}:
            refs=OBJC.findall(src)
            if f.suffix=='.h':
                for suffix in ['.m','.mm']:
                    if f.with_suffix(suffix) in content:edges[f].add(f.with_suffix(suffix))
        elif f.suffix in {'.ts','.ets'}:
            refs=SCRIPT.findall(src)
            if f.suffix=='.ets' and re.search(r'^\s*@(Entry|ComponentV?2?)\b',src,re.M):
                refs.append('@kit.ArkUI')
        else:
            refs=IMPORT.findall(src)
        for ref in refs:
            target=resolve(f,ref)
            if target:
                edges[f].add(target)
            else:
                external[f].add(ref)
    def kind(ref):
        start=ref.split('/')[0].split('.')[0]
        if start in DEVICE or ref.startswith(('android.','androidx.','@ohos.','@kit.')):
            return 'platform'
        if start in {'Foundation','XCTest'} or ref.startswith(('java.','javax.','org.junit.','kotlin.')):
            return 'host_library'
        return 'unresolved'
    rows={}
    for f in sorted(content):
        paths={f:[str(f)]}
        queue=deque([f])
        deps={}
        while queue:
            node=queue.popleft()
            for ref in sorted(external[node]):
                if ref not in deps:
                    deps[ref]=dict(kind=kind(ref),path=paths[node]+[ref])
            for nxt in sorted(edges[node]):
                if nxt not in paths:
                    paths[nxt]=paths[node]+[str(nxt)]
                    queue.append(nxt)
        kinds={d['kind'] for d in deps.values()}
        status='platform' if 'platform' in kinds else 'unresolved' if 'unresolved' in kinds else 'host_candidate'
        rows[str(f)]=dict(classification=status,local=sorted(map(str,edges[f])),imports=deps)
    counts={k:sum(r['classification']==k for r in rows.values()) for k in ['platform','unresolved','host_candidate']}
    return dict(scope='static imports and ArkUI decorators',counts=counts,files=rows)


def main(argv):
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('source',type=Path)
    a.add_argument('--output',type=Path)
    args=a.parse_args(argv)
    report=scan(args.source)
    if args.output:
        args.output.write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report['counts']))
    else:
        print(json.dumps(report,indent=2))
    return 0
