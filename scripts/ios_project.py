"""Build an iPhoneOS target and its declared PBX dependencies in a fresh directory."""
import json
import hashlib
import re
import os
import plistlib
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import ios_cross as cross, ios_project_config as config, products
else:
    import ios_cross as cross, ios_project_config as config, products


class Graph:
    def __init__(self, project, sdk, output):
        self.project = project
        self.base = project.parent
        self.sdk = sdk
        self.output = output
        pbx = config.parse_pbxproj(project / 'project.pbxproj')
        self.objects = pbx['objects']
        self.parents = {child: key for key, obj in self.objects.items() for child in obj.get('children', [])}
        self.targets = {self.objects[key]['name']: key for key in self.objects[pbx['rootObject']]['targets']}

    def path(self, key):
        entry = self.objects[key]
        rel = entry.get('path', '')
        tree = entry.get('sourceTree', '<group>')
        roots = {'SDKROOT':self.sdk, 'SOURCE_ROOT':self.base, 'BUILT_PRODUCTS_DIR':self.output,
                 '<absolute>':Path('/'), 'DEVELOPER_DIR':self.sdk}
        if tree == '<group>':
            root = self.path(self.parents[key]) if key in self.parents else self.base
        else:
            root = roots[tree]
        return root / rel

    def dependency(self, key, graphs):
        dep = self.objects[key]
        if 'target' in dep:
            return self, dep['target']
        proxy = self.objects[dep['targetProxy']]
        if str(proxy.get('proxyType')) != '1':
            raise ValueError('Expected PBX target proxy')
        project = self.path(proxy['containerPortal']).resolve()
        if project.suffix != '.xcodeproj':
            raise ValueError('Invalid PBX container ' + str(project))
        if project not in graphs:
            graphs[project] = Graph(project,self.sdk,self.output)
        other = graphs[project]
        tid = proxy['remoteGlobalIDString']
        if tid not in other.targets.values() or (dep.get('name') and dep['name'] != other.objects[tid]['name']):
            raise ValueError('Missing or mismatched target proxy in ' + str(project))
        return other, tid

    def inputs(self, target, completed=(), deferred=()):
        for key in target.get('buildPhases', []):
            phase = self.objects[key]
            if key in completed or key in deferred:
                continue
            kind = phase['isa']
            if kind == 'PBXShellScriptBuildPhase':
                if phase.get('name') not in ('[CP] Embed Pods Frameworks', '[CP] Copy Pods Resources',
                                              '[CP] Check Pods Manifest.lock', '[CP] Copy XCFrameworks'):
                    raise ValueError('Unsupported script phase in ' + target['name'] + ': ' + key)
            elif kind not in ('PBXSourcesBuildPhase','PBXFrameworksBuildPhase','PBXResourcesBuildPhase',
                               'PBXCopyFilesBuildPhase','PBXHeadersBuildPhase'):
                raise ValueError('Unsupported build phase ' + kind)
            for ref in phase.get('files', []):
                item = self.objects[ref]
                file_id = item['fileRef']
                entry = self.objects[file_id]
                if entry['isa'] == 'PBXVariantGroup':
                    for child in entry['children']:
                        yield kind, self.path(child), item.get('settings', {})
                else:
                    yield kind, self.path(file_id), item.get('settings', {})


def stage_xcframeworks(script, pods, output):
    """Use the generated installation list and the vendor's declared device slices."""
    selected = []
    for line in script.read_text().splitlines():
        if not line.strip().startswith('install_xcframework '):
            continue
        _, src, folder, kind, *variants = shlex.split(line)
        root = Path(src.replace('${PODS_ROOT}',str(pods))).resolve()
        if not root.is_relative_to(pods) or root.suffix != '.xcframework':
            raise ValueError('Invalid XCFramework root ' + src)
        if (not folder or Path(folder).is_absolute() or '..' in Path(folder).parts
                or not Path(folder).name or kind not in ('library','framework')):
            raise ValueError('Invalid XCFramework destination')
        plists = [p for p in root.iterdir() if p.name.lower() == 'info.plist']
        if len(plists) != 1:
            raise ValueError('Missing or duplicate XCFramework manifest in ' + str(root))
        libs = plistlib.loads(plists[0].read_bytes())['AvailableLibraries']
        matches = [lib for lib in libs if lib['SupportedPlatform']=='ios'
                   and not lib.get('SupportedPlatformVariant') and 'arm64' in lib['SupportedArchitectures']
                   and lib['LibraryIdentifier'] in variants]
        if len(matches)!=1:
            raise ValueError('Expected one iOS arm64 slice for ' + src)
        lib = matches[0]
        source = (root/lib['LibraryIdentifier']).resolve(strict=True)
        if source.parent != root or not lib.get('LibraryPath'):
            raise ValueError('Invalid XCFramework slice declaration')
        dest = output/'XCFrameworkIntermediates'/folder
        if dest.resolve() != dest.absolute():
            raise ValueError('XCFramework destination contains a symlink')
        dest.mkdir(parents=True,exist_ok=True)
        for field in ('LibraryPath','HeadersPath'):
            if field not in lib:
                continue
            rel = Path(lib[field])
            path = (source/rel).resolve(strict=True)
            if not path.is_relative_to(source) or rel.name != str(rel) or rel.name in ('','.','..'):
                raise ValueError('Invalid XCFramework slice path')
            if field=='HeadersPath':
                for header in path.rglob('*'):
                    if header.is_file():
                        target = dest/rel/header.relative_to(path)
                        if not header.resolve().is_relative_to(source) or target.parent.resolve() != target.parent.absolute():
                            raise ValueError('Unsafe XCFramework header path')
                        target.parent.mkdir(parents=True,exist_ok=True)
                        if target.exists() and target.read_bytes() != header.read_bytes():
                            raise ValueError('Conflicting XCFramework header: '+str(target))
                        if not target.exists():
                            target.symlink_to(header)
                continue
            if (kind=='framework') != (path.suffix=='.framework' and path.is_dir()):
                raise ValueError('XCFramework package type mismatch')
            target = dest/rel
            if target.exists() and target.resolve()!=path:
                raise ValueError('Conflicting XCFramework products: '+str(target))
            if not target.exists():
                target.symlink_to(path,target_is_directory=path.is_dir())
            selected.append(dict(source=str(path),staged=str(target)))
    if not selected:
        raise ValueError('No install_xcframework inputs in ' + str(script))
    return selected


def aggregate_script(phase, name, pods, output, configuration):
    """Run reviewed pod phases in an isolated source copy with no inherited credentials."""
    body = phase['shellScript']
    digest = hashlib.sha256(body.encode()).hexdigest()
    manifest = os.environ.get('TRIDOCK_IOS_APPROVED_PHASES')
    label = name + '/' + phase['name']
    if not manifest or json.loads(Path(manifest).read_text()).get(label) != digest:
        raise ValueError(f'Unapproved pod build phase {label} sha256={digest}')
    if (phase.get('shellPath') not in ('/bin/sh','/bin/bash') or
            any(phase.get(field) for field in ('inputFileListPaths','outputFileListPaths'))):
        raise ValueError('Unsupported script environment for ' + label)
    source = output / '.pod-sources' / name
    if not source.exists():
        shutil.copytree(pods/name,source)
    with tempfile.TemporaryDirectory(dir=output) as directory:
        env = dict(HOME=directory,PATH='/usr/bin:/bin',LANG='C.UTF-8',ARCHS='arm64',
                   CONFIGURATION=configuration,PLATFORM_NAME='iphoneos',TARGET_NAME=name,
                   EFFECTIVE_PLATFORM_NAME='-iphoneos',PODS_TARGET_SRCROOT=str(source),
                   TARGET_BUILD_DIR=str(output/name),BUILT_PRODUCTS_DIR=str(output))
        paths = script_paths(phase, 'PODS_TARGET_SRCROOT', source, env)
        (output/name).mkdir(exist_ok=True)
        subprocess.run([phase['shellPath'],'-ec',body],cwd=source,env=env,check=True,
                       stdout=sys.stderr)
    return dict(phase=label,sha256=digest,source=str(source),outputs=validate_outputs(paths))


def script_paths(phase, variable, root, env):
    outputs = []
    for field, kind in [('inputPaths','INPUT'),('outputPaths','OUTPUT')]:
        paths = phase.get(field, [])
        env[f'SCRIPT_{kind}_FILE_COUNT'] = str(len(paths))
        for index, raw in enumerate(paths):
            prefix = next((v for v in ('${'+variable+'}/', '$('+variable+')/') if raw.startswith(v)), None)
            if not prefix:
                raise ValueError('Script paths must be relative to ' + variable)
            rel = Path(raw[len(prefix):])
            if rel.is_absolute() or '..' in rel.parts or '$' in str(rel) or not rel.parts:
                raise ValueError('Unsafe script path')
            path = root / rel
            if path.resolve() != path.absolute():
                raise ValueError('Symlink in script path')
            if kind=='INPUT' and not path.is_file():
                raise FileNotFoundError(path)
            if kind=='OUTPUT':
                outputs.append(path)
            env[f'SCRIPT_{kind}_FILE_{index}'] = str(path)
    return outputs


def validate_outputs(paths):
    results = {}
    for path in paths:
        if path.resolve() != path.absolute() or not path.is_file():
            raise ValueError('Missing or unsafe script output ' + str(path))
        results[str(path)] = products.digest(path)
    return results


def resource_phases(graph, target, configuration, pods, work):
    """Evaluate approved app hooks on private copies. Preserve PBX ordering."""
    manifest = os.getenv('TRIDOCK_IOS_APPROVED_PHASES')
    rules = json.loads(Path(manifest).read_text()) if manifest else {}
    name = target['name']
    stages = target.get('buildPhases', [])
    copied = [i for i, key in enumerate(stages)
              if graph.objects[key].get('name') == '[CP] Copy Pods Resources']
    seen_sources = False
    completed = {}
    script = None
    for i, key in enumerate(stages):
        phase = graph.objects[key]
        kind = phase['isa']
        if kind == 'PBXSourcesBuildPhase':
            seen_sources = True
        if not seen_sources or kind != 'PBXShellScriptBuildPhase' or phase.get('name','').startswith('[CP] '):
            continue
        label = name + '/' + key
        body = phase['shellScript']
        digest = hashlib.sha256(body.encode()).hexdigest()
        rule = rules.get(label)
        if (not isinstance(rule, dict) or rule.get('sha256') != digest or
                phase.get('shellPath') != '/bin/sh' or any(phase.get(k) for k in
                ('inputPaths','outputPaths','inputFileListPaths','outputFileListPaths'))):
            raise ValueError(f'Unapproved app phase {label} sha256={digest}')
        action = rule.get('action')
        record = dict(phase=label, sha256=digest, action=action)
        folder = Path(tempfile.mkdtemp(dir=work))
        env = dict(HOME=str(folder), PATH='/usr/bin:/bin', LANG='C.UTF-8',
                   CONFIGURATION=configuration, PRODUCT_NAME=name, SRCROOT=str(folder))
        if action == 'filter-pod-resources':
            if script or len(copied) != 1 or copied[0] <= i or Path(name).name != name:
                raise ValueError('Invalid resource phase order for ' + label)
            rel = Path('Target Support Files') / ('Pods-' + name) / ('Pods-' + name + '-resources.sh')
            source = (pods / rel).resolve(strict=True)
            if not source.is_relative_to(pods.resolve()) or not source.is_file():
                raise ValueError('Unsafe resource manifest')
            script = folder / 'Pods' / rel
            script.parent.mkdir(parents=True)
            shutil.copyfile(source, script)
            record['input'] = products.digest(script)
            env['PODS_ROOT'] = str(folder / 'Pods')
        elif action == 'framework-resources':
            directory = rule.get('directory','')
            if (target.get('productType') != 'com.apple.product-type.framework' or
                    not re.fullmatch(r'[A-Za-z0-9_-]+',directory) or
                    directory.lower() in ('headers','privateheaders','modules',name.lower())):
                raise ValueError('Invalid framework resource rule ' + label)
            source = graph.base / directory
            if not source.is_dir() or source.is_symlink() or any(p.is_symlink() for p in source.rglob('*')):
                raise ValueError('Unsafe framework resources ' + label)
            shutil.copytree(source,folder/directory)
            env['BUILT_PRODUCTS_DIR'] = str(folder/'products')
            dest = folder/'products'/(name+'.framework')
            dest.mkdir(parents=True)
            record.update(directory=directory)
        elif action == 'conditional-hook':
            guard = rule.get('guard','')
            if (i != len(stages)-1 or not re.fullmatch('[A-Z_][A-Z0-9_]*',guard) or
                    not body.startswith('if [ $' + guard + ' ]; then\n') or not body.rstrip().endswith('\nfi')):
                raise ValueError('Unexpected conditional hook ' + label)
            if os.environ.get(guard):
                raise ValueError('Unsupported enabled hook ' + label)
            record.update(guard=guard, enabled=False)
        else:
            raise ValueError('Unsupported app phase ' + label)
        shell_bin = shutil.which('bash') or '/bin/sh'
        subprocess.run([shell_bin,'-ec',body], cwd=folder, env=env, check=True, stdout=sys.stderr)
        if action == 'filter-pod-resources':
            if script.is_symlink() or not script.is_file() or not script.stat().st_size:
                raise ValueError('Missing filtered resource script')
            record['output'] = products.digest(script)
        if action == 'framework-resources':
            if (dest.is_symlink() or list(dest.iterdir()) != [dest/directory] or
                    not (dest/directory).is_dir() or any(p.is_symlink() for p in dest.rglob('*'))):
                raise ValueError('Unexpected framework resources ' + label)
            record['output'] = str(dest/directory)
        completed[key] = record
    return script, completed


def generate_sources(graph, phase_id, name, configuration, output):
    """Run an explicitly approved source generator with pinned script and fresh outputs."""
    phase = graph.objects[phase_id]
    label = name + '/' + phase_id
    manifest = os.getenv('TRIDOCK_IOS_APPROVED_PHASES')
    rule = json.loads(Path(manifest).read_text()).get(label) if manifest else None
    body = phase['shellScript']
    digest = hashlib.sha256(body.encode()).hexdigest()
    if not isinstance(rule, dict) or rule.get('sha256') != digest:
        raise ValueError(f'Unapproved source generator {label} sha256={digest}')
    args = shlex.split(body)
    if (len(args)!=2 or args[0]!='ruby' or not args[1].startswith('${SRCROOT}/')
            or not phase.get('outputPaths') or any(phase.get(k) for k in
            ('inputFileListPaths','outputFileListPaths','inputPaths'))):
        raise ValueError('Unsupported source generator ' + label)
    script = (graph.base / args[1][len('${SRCROOT}/'):]).resolve(strict=True)
    if not script.is_relative_to(graph.base) or products.digest(script)!=rule.get('script_sha256'):
        raise ValueError('Unapproved generator file ' + label)
    source = output/'.generated'/name/phase_id
    source.mkdir(parents=True)
    env = dict(HOME=str(source),LANG='C.UTF-8',SRCROOT=str(source),PODS_ROOT=str(graph.base/'Pods'),
               TARGET_NAME=name,PRODUCT_NAME=name,CONFIGURATION=configuration,ARCHS='arm64',PLATFORM_NAME='iphoneos')
    paths = script_paths(phase, 'SRCROOT', source, env)
    if sorted(str(p.relative_to(source)) for p in paths)!=sorted(rule.get('outputs', [])):
        raise ValueError('Unexpected generator outputs ' + label)
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tools:
        nm = cross._find_llvm_tool('llvm-nm')
        ruby = shutil.which('ruby')
        if not nm or not ruby:
            raise ValueError('ruby and llvm-nm required for ' + label)
        (Path(tools)/'nm').symlink_to(Path(nm).resolve())
        env['PATH'] = tools + ':/usr/bin:/bin'
        subprocess.run([ruby, str(script)],check=True,cwd=source,env=env,stdout=sys.stderr)
    outputs = validate_outputs(paths)
    if any(not p.stat().st_size for p in paths):
        raise ValueError('Empty generated source for ' + label)
    return {graph.base / p.relative_to(source):p for p in paths}, dict(
        phase=label,sha256=digest,script_sha256=rule['script_sha256'],outputs=outputs)



def target_catalogs(catalogs, direct, work, cache, minimum, icon):
    """Include precompiled top-level catalogs instead of overwriting them."""
    catalogs = list(catalogs)
    incoming = [p for p in direct if p.name == 'Assets.car']
    imported = []
    for i, path in enumerate(incoming):
        folder = work / 'catalog-inputs' / f'catalog-{i}.xcassets'
        record = cross.import_jpeg_catalog(path,folder)
        if any(next(c.rglob(record['name']+'.imageset'),None) for c in catalogs):
            raise ValueError('Duplicate imported image name: ' + record['name'])
        catalogs.append(folder)
        imported.append(record)
    compiled = cross.compile_xcassets(catalogs,work/'assets',cache,minimum,icon)
    if not compiled['car']:
        raise ValueError('TRIDOCK_ACTOOL required for ' + str(catalogs))
    if imported:
        raw = Path(compiled['car']).read_bytes()
        for folder in catalogs[-len(imported):]:
            image, = (f for f in folder.rglob('*') if f.suffix.lower() in ('.jpg','.jpeg'))
            if raw.count(image.read_bytes())!=1:
                raise ValueError('Imported JPEG not uniquely preserved in compiled catalog')
    compiled['imported'] = imported
    return compiled, [p for p in direct if p not in incoming] + list(map(Path,compiled['artifacts']))


def resource_bundle(graph, target, cfg, output, sdk, report, sdk_version):
    product = graph.objects[target['productReference']]['path']
    if Path(product).name != product or not product.endswith('.bundle'):
        raise ValueError('Invalid bundle path')
    folder = output / graph.project.stem / product
    folder.mkdir(parents=True)
    plist = graph.base / cfg['info_plist']
    name = folder.stem
    identifier = cfg['bundle_id'].replace('${PRODUCT_NAME:rfc1034identifier}',re.sub('[^A-Za-z0-9.-]','-',name))
    data = cross._expand_plist_vars(plistlib.loads(plist.read_bytes()),dict(
        PRODUCT_BUNDLE_IDENTIFIER=identifier,PRODUCT_NAME=name))
    if data.get('CFBundlePackageType')!='BNDL' or not identifier or '$' in str(data):
        raise ValueError('Unresolved resource bundle identity ' + product)
    (folder/'Info.plist').write_bytes(plistlib.dumps(data,fmt=plistlib.FMT_BINARY))
    shaders = []
    for phase, path, _ in graph.inputs(target):
        if path.suffix=='.metal':
            shaders.append(path)
        elif phase!='PBXResourcesBuildPhase' or path.suffix in ('.xcassets','.storyboard','.xib','.xcstrings'):
            raise ValueError('Unsupported resource bundle input ' + str(path))
        elif path.is_dir():
            shutil.copytree(path,folder/path.name)
        else:
            if (folder/path.name).exists():
                raise ValueError('Duplicate resource ' + path.name)
            shutil.copyfile(path,folder/path.name)
    if shaders:
        metal,lib = os.getenv('TRIDOCK_METAL'),os.getenv('TRIDOCK_METALLIB')
        cache = os.environ.get('TRIDOCK_IOS_AIR_CACHE')
        manifest = os.environ.get('TRIDOCK_IOS_AIR_MANIFEST')
        if not metal and not lib and cache and manifest:
            if len(shaders)!=1 or not cfg.get('metal_fast_math') or cfg.get('metal_options'):
                raise ValueError('Unsupported Metal cache configuration for ' + name)
            if __package__:
                from .ios_metal import link_cached
            else:
                from ios_metal import link_cached
            report['metal'] = link_cached(Path(cache),Path(manifest),shaders[0],cfg['deployment_target'],
                                           sdk_version,folder/'default.metallib')
            return folder
        if not metal or not lib:
            raise ValueError('TRIDOCK_METAL and TRIDOCK_METALLIB or verified AIR cache required for ' + str(shaders[0]))
        with tempfile.TemporaryDirectory(dir=output) as temp:
            objects = []
            for index, source in enumerate(shaders):
                dest = Path(temp) / f'{index}.air'
                subprocess.run([metal,'-isysroot',sdk,'-target','air64-apple-ios'+cfg['deployment_target'],
                                '-c',source,'-o',dest],check=True)
                objects.append(dest)
            result = folder/'default.metallib'
            subprocess.run([lib,*objects,'-o',result],check=True)
            if result.read_bytes()[:4]!=b'MTLB':
                raise ValueError('Invalid compiled Metal library')
    return folder


def linker_flags(tokens, framework_dirs, output, classic=False):
    """Translate compiler-driver forwarding and locate copied Swift modules."""
    flags = []
    it = iter(tokens)
    for token in it:
        if token=='-Xlinker':
            value = next(it, None)
            if not value:
                raise ValueError('Missing -Xlinker argument')
            flags.append(value)
        # Clang's Darwin driver translates this option for the iOS libc++ ABI.
        elif token=='-lstdc++':
            flags.append('-lc++')
        elif token.startswith('-Wl,'):
            flags.extend(token[4:].split(','))
        else:
            flags.append(token)
    for i, flag in enumerate(flags):
        if not classic and flag=='-allow_dead_duplicates':
            flags[i] = '--dead-strip-duplicates'
        if flag=='-add_ast_path':
            if i+1 == len(flags):
                raise ValueError('Missing Swift module path')
            path = Path(flags[i+1])
            if not path.is_file() and path.is_relative_to(output):
                root = next((p for p in path.parents if p.suffix=='.framework'), None)
                if root and '..' not in path.parts:
                    rel = path.relative_to(root.parent)
                    matches = { (d/rel).resolve() for d in framework_dirs if (d/rel).is_file() }
                    if len(matches)>1:
                        raise ValueError('Ambiguous Swift module: ' + str(path))
                    if matches:
                        path = matches.pop()
            # Preserve debug AST requests even for vendors shipping only .swiftinterface.
            # Let the linker apply its normal missing-file diagnostics.
            if not path.is_file():
                print('Swift debug AST not found:', path, file=sys.stderr)
            flags[i+1] = str(path)
    return flags


def prepare_link_inputs(flags, framework_dirs, sdk, home, work, minimum):
    """Prepare selected device archives without modifying a vendor framework."""
    system = sdk / 'System/Library/Frameworks'
    names = {}
    for path in system.glob('*.framework'):
        names.setdefault(path.stem.casefold(), []).append(path.stem)
    roots = [system, sdk/'System/Library/SubFrameworks', *framework_dirs]
    available = {}
    for root in dict.fromkeys(roots):
        if root.is_dir():
            for p in root.glob('*.framework'):
                available.setdefault(p.stem, p)
    converted = []
    seen = set()
    overlay = work/'link-frameworks'
    for i, flag in enumerate(flags[:-1]):
        if flag not in ('-framework','-weak_framework'):
            continue
        name = flags[i+1]
        if name not in available and len(names.get(name.casefold(), []))==1:
            name = flags[i+1] = names[name.casefold()][0]
        if name in seen or name not in available:
            continue
        seen.add(name)
        framework = available[name]
        source = framework/name
        if not source.is_file() or (framework/(name+'.tbd')).exists():
            continue
        if not cross.archive_contains_bitcode(source):
            continue
        result = cross.materialize_bitcode_archive(source,home/'materialized',min_os=minimum)
        if not result['materialized']:
            raise ValueError('Failed to materialize ' + str(source))
        dest = overlay/framework.name
        dest.mkdir(parents=True)
        (dest/name).symlink_to(result['output'])
        converted.append(result)
    if converted:
        framework_dirs.insert(0,overlay)
    return converted


def run_targets(root, dependencies, compile_one, output, keep_going=False):
    """Visit each project/target pair once. Failed nodes never satisfy an edge."""
    visiting = set()
    products_by_target = {}
    failed = set()
    records = []

    def label(node):
        graph, tid = node
        return str(graph.project) + ':' + graph.objects[tid]['name']

    def visit(node):
        if node in products_by_target or node in failed:
            return
        if node in visiting:
            raise ValueError('Circular PBX dependency: ' + label(node))
        visiting.add(node)
        deps = list(dependencies(*node))
        for dep in deps:
            visit(dep)
        visiting.remove(node)
        blocked = [label(dep) for dep in deps if dep in failed]
        record = dict(target=label(node))
        records.append(record)
        if blocked:
            record.update(status='blocked', dependencies=blocked)
            failed.add(node)
            return
        try:
            product = compile_one(*node)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            if not keep_going:
                raise
            failed.add(node)
            # Do not serialize command lines, script bodies, or environment values.
            message = ('command exited ' + str(error.returncode)
                       if isinstance(error, subprocess.CalledProcessError) else str(error))
            record.update(status='failed', reason=message)
            print('Target failed:', record['target'], message, file=sys.stderr, flush=True)
        else:
            products_by_target[node] = product
            record.update(status='success', product=str(product) if product else None)

    visit(root)
    if failed:
        report = output / 'failures.json'
        report.write_text(json.dumps(records, indent=2))
        raise ValueError('Incomplete iOS build. See ' + str(report))
    return products_by_target[root]


def framework_headers(bundle, headers):
    """Stage exported headers before compilation so <Module/Name.h> resolves locally."""
    bundle.mkdir()
    seen = set()
    for path, attrs in headers:
        visibility = set(attrs) & {'Public','Private'}
        if not visibility:
            continue
        if len(visibility)!=1 or path.name.casefold() in seen or path.suffix not in ('.h','.hpp','.hh'):
            raise ValueError('Ambiguous or unsupported framework header: '+str(path))
        seen.add(path.name.casefold())
        dest = bundle / ('Headers' if 'Public' in visibility else 'PrivateHeaders')
        dest.mkdir(exist_ok=True)
        # Use the source identity during compilation: #import deduplicates by inode.
        (dest/path.name).symlink_to(path.resolve(strict=True))


def finish_framework(bundle, base, cfg, hooks):
    name = bundle.stem
    for folder in ('Headers','PrivateHeaders'):
        for link in (bundle/folder).glob('*'):
            source = link.resolve(strict=True)
            if not link.is_symlink() or not source.is_file():
                raise ValueError('Invalid staged header: '+str(link))
            link.unlink()
            shutil.copyfile(source,link)
    if cfg['defines_module']:
        mod = cfg['module_name']
        dest = bundle/'Modules'
        dest.mkdir()
        if cfg['module_map']:
            shutil.copyfile(base/cfg['module_map'],dest/'module.modulemap')
        elif re.fullmatch('[A-Za-z_][A-Za-z_0-9]*',mod) and (bundle/'Headers'/(mod+'.h')).is_file():
            (dest/'module.modulemap').write_text(
                'framework module '+mod+' {\n  umbrella header "'+mod+'.h"\n  export *\n  module * { export * }\n}\n')
        else:
            raise ValueError('Missing framework umbrella header or module map: '+mod)
    if cfg['info_plist']:
        raw = plistlib.loads((base/cfg['info_plist']).read_bytes())
        info = cross._expand_plist_vars(raw,dict(PRODUCT_NAME=name,EXECUTABLE_NAME=name,
            PRODUCT_BUNDLE_IDENTIFIER=cfg['bundle_id'],CURRENT_PROJECT_VERSION=cfg['current_project_version'],
            MARKETING_VERSION=cfg['marketing_version']))
        if re.search(r'\$[({]',json.dumps(info,default=str)):
            raise ValueError('Unresolved framework Info.plist setting')
        info.update(CFBundlePackageType='FMWK',CFBundleExecutable=name,
                    CFBundleSupportedPlatforms=['iPhoneOS'],MinimumOSVersion=cfg['deployment_target'])
        (bundle/'Info.plist').write_bytes(plistlib.dumps(info))
    for hook in hooks.values():
        if hook['action']=='framework-resources':
            shutil.copytree(hook['output'],bundle/hook['directory'])
    return {str(f.relative_to(bundle)):products.digest(f) for f in sorted(bundle.rglob('*')) if f.is_file()}


MAIN_TARGET_ONLY_SETTINGS = frozenset({
    'PRODUCT_BUNDLE_IDENTIFIER',
    'INFOPLIST_KEY_CFBundleDisplayName',
    'ASSETCATALOG_COMPILER_APPICON_NAME',
    'INFOPLIST_FILE',
    'CODE_SIGN_ENTITLEMENTS',
    'PRODUCT_NAME',
})


def _target_build_settings(base_overrides, is_main_target, custom_bundle_id=None, custom_display_name=None):
    merged = dict(base_overrides or {})
    if not is_main_target:
        for k in list(merged):
            if k.split('[', 1)[0].strip() in MAIN_TARGET_ONLY_SETTINGS:
                merged.pop(k, None)
        return merged
    if custom_bundle_id:
        merged['PRODUCT_BUNDLE_IDENTIFIER'] = str(custom_bundle_id)
    if custom_display_name:
        merged['INFOPLIST_KEY_CFBundleDisplayName'] = str(custom_display_name)
    return merged


def build(project, configuration, target_name, home, out=None, keep_going=False, link_only=False,
          build_settings=None, xcconfig_files=(), custom_bundle_id=None, custom_display_name=None,
          strip_framework_headers=True, strip_symbols=None):
    if sys.platform != 'linux':
        raise RuntimeError('Device builds require Linux')
    override_settings = config.parse_build_settings_override(build_settings)
    xcconfig_list = tuple(xcconfig_files or ())
    sdk = cross.resolve_sdk_path()
    sdk_info = cross.inspect_sdk(sdk)
    if not sdk_info['ready']:
        raise ValueError('SDK incomplete: ' + str(sdk_info['missing']))
    sdk_name = 'iphoneos' + sdk_info['version']
    base = project.parent
    root = Path(out or base / 'build/tridock').resolve()
    root.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix='iphoneos-', dir=root))
    app_graph = Graph(project,sdk,output)
    pods = base / 'Pods'
    pod_graph = None
    if (base / 'Podfile').exists():
        if (base / 'Podfile.lock').read_bytes() != (pods / 'Manifest.lock').read_bytes():
            raise ValueError('CocoaPods sandbox does not match Podfile.lock')
        pod_graph = Graph(pods / 'Pods.xcodeproj',sdk,output)
    link_sdk = sdk
    if sdk_info.get('nonstandard_tbd_arches'):
        link_sdk = Path(cross.prepare_tbd_compat_sysroot(sdk,home / 'tbd-compat' / cross.sdk_cache_key(sdk_info))['path'])
    overlay = cross.ensure_vfs_overlay([sdk/'usr/include',sdk/'System/Library/Frameworks'],
                                       home / 'vfs' / cross.sdk_cache_key(sdk_info) / 'project-sdk.yaml')['path']
    evidence = []
    graphs = {project.resolve():app_graph}
    if pod_graph:
        graphs[pod_graph.project.resolve()] = pod_graph
    deferred = []
    def dependencies(graph, tid):
        t = graph.objects[tid]
        if graph is app_graph and pod_graph and 'Pods-' + t['name'] in pod_graph.targets:
            yield pod_graph, pod_graph.targets['Pods-' + t['name']]
        for dep in t.get('dependencies', []):
            other, remote_id = graph.dependency(dep,graphs)
            remote = other.objects[remote_id]
            if link_only and remote.get('productType')=='com.apple.product-type.bundle':
                deferred.append(dict(target=remote['name'],kind='resource-bundle'))
            else:
                yield other, remote_id

    def compile_target(graph, tid):
        t = graph.objects[tid]
        name = t['name']
        if Path(name).name != name or name in ('','.','..'):
            raise ValueError('Invalid target name')
        staged = []
        scripts = []
        aggregate = t['isa']=='PBXAggregateTarget'
        for key in t.get('buildPhases',[]):
            phase = graph.objects[key]
            if phase.get('name')=='[CP] Copy XCFrameworks' and phase['isa']=='PBXShellScriptBuildPhase':
                tokens = shlex.split(phase['shellScript'])
                expected = pods/'Target Support Files'/name/(name+'-xcframeworks.sh')
                if len(tokens)!=1 or tokens[0].replace('${PODS_ROOT}',str(pods))!=str(expected):
                    raise ValueError('Unrecognized XCFramework copy phase for ' + name)
                staged.extend(stage_xcframeworks(expected,pods,output))
            elif aggregate:
                if phase.get('name','').startswith('[CP-User]') and phase['isa']=='PBXShellScriptBuildPhase':
                    scripts.append(aggregate_script(phase,name,pods,output,configuration))
                else:
                    raise ValueError(f'Unsupported aggregate phase {name}: {phase.get("name",key)}')
        if aggregate:
            evidence.append(dict(target=name,kind='aggregate',xcframeworks=staged,scripts=scripts))
            return None
        product_type = t.get('productType')
        if product_type=='com.apple.product-type.bundle' and graph is not app_graph:
            sub_settings = _target_build_settings(override_settings, False)
            cfg = config.resolve_ios_project_config(
                graph.project, configuration, name, pods, output, sdk_name=sdk_name,
                build_settings=sub_settings or None,
            )
            cross.check_deployment(sdk_info['version'], cfg['deployment_target'], cfg['sdkroot'])
            report = dict(target=name,kind='bundle')
            result = resource_bundle(graph,t,cfg,output,sdk,report,sdk_info['version'])
            report['product'] = str(result)
            evidence.append(report)
            return result
        framework = product_type=='com.apple.product-type.framework'
        if framework and link_only:
            raise ValueError('A static framework requires a full build')
        if not framework and product_type not in ('com.apple.product-type.library.static','com.apple.product-type.application',
                                'com.apple.product-type.app-extension'):
            raise ValueError(f'Unsupported target {name} ({product_type})')
        work = output / name
        work.mkdir(exist_ok=True)
        resource_script, hooks = (None, {})
        if not link_only:
            resource_script, hooks = resource_phases(graph,t,configuration,pods,work)
        is_main = (graph is app_graph and name == target_name)
        eff_settings = _target_build_settings(
            override_settings, is_main,
            custom_bundle_id=custom_bundle_id, custom_display_name=custom_display_name,
        )
        cfg = config.resolve_ios_project_config(
            graph.project, configuration, name, pods, output,
            resource_script=resource_script, sdk_name=sdk_name,
            xcconfig_files=xcconfig_list if is_main else (),
            build_settings=eff_settings or None,
        )
        cross.check_deployment(sdk_info['version'], cfg['deployment_target'], cfg['sdkroot'])
        report = dict(target=name,project=str(graph.project),xcframeworks=staged,source_files=[],configuration=configuration,settings=cfg)
        evidence.append(report)
        sources, swift, libraries, frameworks, resources, extensions = [], [], [], [], [], []
        def pod_path(path):
            # Honor generated files in the per-build copy, including deletions.
            if path.is_relative_to(pods) and '..' not in path.relative_to(pods).parts:
                rel = path.relative_to(pods)
                if rel.parts and (output/'.pod-sources'/rel.parts[0]).is_dir():
                    return output/'.pod-sources'/rel
            return path
        embed = [pod_path(Path(p)) for p in cfg['embed_frameworks']]
        resources.extend(pod_path(Path(p)) for p in cfg['resource_items'])
        exported = []
        generated = {}
        completed = set(hooks)
        if hooks:
            report['resource_phases'] = list(hooks.values())
        later = set()
        seen_sources = False
        for key in t.get('buildPhases', []):
            phase = graph.objects[key]
            kind = phase['isa']
            if kind=='PBXSourcesBuildPhase':
                seen_sources = True
            if kind=='PBXShellScriptBuildPhase' and not phase.get('name','').startswith('[CP] '):
                if not seen_sources:
                    mapping, result = generate_sources(graph,key,name,configuration,output)
                    if generated.keys() & mapping.keys():
                        raise ValueError('Conflicting generated outputs')
                    generated.update(mapping)
                    report.setdefault('generators',[]).append(result)
                    completed.add(key)
                elif link_only:
                    later.add(key)
                    deferred.append(dict(target=name,kind=kind,phase=key))
            elif link_only and kind in ('PBXResourcesBuildPhase','PBXCopyFilesBuildPhase'):
                later.add(key)
                deferred.append(dict(target=name,kind=kind,phase=key))
        for phase, path, settings in graph.inputs(t, completed, later):
            path = generated.get(path, pod_path(path))
            if phase == 'PBXSourcesBuildPhase':
                # Files of type sourcecode.c.h have no standalone object.
                # Only GCC_PREFIX_HEADER determines the implicit include.
                if path.suffix == '.pch':
                    report.setdefault('headers',[]).append(dict(path=str(path),sha256=products.digest(path)))
                    continue
                if path.name == 'Info.plist' and path.parent.suffix == '.xcframework' and any(
                        Path(lib['source']).parent.parent == path.resolve().parent for lib in staged):
                    report.setdefault('manifests',[]).append(dict(path=str(path),sha256=products.digest(path)))
                    continue
                if path.suffix not in ('.m','.mm','.c','.cc','.cpp','.swift','.cxx','.S','.s'):
                    raise ValueError(f'Unsupported source {path}')
                report['source_files'].append(dict(path=str(path),sha256=products.digest(path)))
                if path.suffix == '.swift':
                    swift.append(path)
                else:
                    sources.append((path,shlex.split(settings.get('COMPILER_FLAGS',''))))
            elif phase == 'PBXHeadersBuildPhase' and framework:
                exported.append((path,settings.get('ATTRIBUTES',[])))
            elif phase == 'PBXFrameworksBuildPhase':
                if path.suffix == '.framework':
                    if 'Weak' in settings.get('ATTRIBUTES', []):
                        report.setdefault('weak_frameworks', []).append(path.stem)
                    else:
                        frameworks.append(path.stem)
                elif path.suffix == '.tbd':
                    libraries.append(path)
                else:
                    libraries.append(path)
            elif phase == 'PBXResourcesBuildPhase':
                resources.append(path)
            elif phase == 'PBXCopyFilesBuildPhase':
                if path.suffix == '.appex':
                    extensions.append(path)
                elif path.suffix == '.framework':
                    embed.append(path)
                elif path.suffix == '.h':
                    dest = output / 'include' / name
                    dest.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(path,dest/path.name)
                else:
                    raise ValueError(f'Unsupported copy input {path}')
        def absolute(s):
            return pod_path((graph.base / s).resolve())
        inc = [absolute(p) for p in cfg['header_search_paths']] + [output / 'include']
        fw = [absolute(p) for p in cfg['framework_search_paths']]
        if framework:
            if cfg['mach_o_type']!='staticlib' or cfg['product_name']!=name:
                raise ValueError('Expected a static framework with matching product name: '+name)
            if swift or resources or embed or extensions:
                raise ValueError('Unsupported Swift, resource or embed phase in static framework: '+name)
            bundle = output/(name+'.framework')
            framework_headers(bundle,exported)
            fw.insert(0,output)
        common = dict(min_os=cfg['deployment_target'],framework_dirs=fw,include_dirs=inc,
                      vfs_overlay=overlay,obj_cache_dir=home / 'obj-cache')
        objects = []
        for path, flags in sources:
            cflags = list(cfg['c_flags'])
            if path.suffix in ('.mm','.cc','.cpp','.cxx'):
                if cfg['cxx_standard'] not in ('', 'compiler-default'):
                    cflags.append('-std=' + cfg['cxx_standard'])
                if cfg['cxx_library'] not in ('', 'compiler-default'):
                    cflags.append('-stdlib=' + cfg['cxx_library'])
            if path.suffix in ('.m', '.mm'):
                if not cfg['objc_arc']:
                    cflags.append('-fno-objc-arc')
                if cfg['clang_modules']:
                    cflags.extend(['-fmodules', '-fmodules-cache-path=' + str(home / 'clang-modules')])
                    if path.suffix == '.mm' and not cfg['cxx_modules']:
                        cflags.append('-fno-cxx-modules')
                    if not cfg['clang_autolink']:
                        cflags.append('-fno-autolink')
            if cfg['prefix_header'] and path.suffix not in ('.s','.S'):
                cflags.extend(['-include',str(absolute(cfg['prefix_header']))])
            result = cross.compile_objc_objects([path],sdk,work / 'objects',
                                                extra_flags=[*cflags,*flags],**common)
            objects.extend(result['objects'])
        if swift:
            bridge = cfg['bridging_header']
            result = cross.compile_swift_objects(swift,sdk,work / 'objects',name,
                      bridging_header=absolute(bridge) if bridge else None,
                      parse_as_library=not any(p.name == 'main.swift' for p in swift),
                      extra_flags=cfg['swift_flags'],module_cache_dir=home / 'swift-module-cache',**common)
            objects.extend(result['objects'])
        if not objects:
            raise ValueError('Empty source phase: ' + name)
        report['objects'] = objects
        if framework or product_type.endswith('library.static'):
            ref = graph.objects[t['productReference']]
            filename = Path(ref['path']).name
            archive = bundle/name if framework else output / filename
            ar = cross._find_llvm_tool('llvm-ar')
            if archive.exists() or not ar:
                raise ValueError('Missing llvm-ar or ambiguous archive: ' + filename)
            subprocess.run([ar,'rcs',str(archive),*objects],check=True)
            if framework:
                report['files'] = finish_framework(bundle,graph.base,cfg,hooks)
                product = bundle
            else:
                if graph is not app_graph:
                    shutil.copyfile(archive,work / filename)
                product = archive
        else:
            ext = product_type.endswith('app-extension')
            flags = ['-rpath','@executable_path/Frameworks']
            if ext:
                flags += ['-rpath','@executable_path/../../Frameworks']
            for weak in report.get('weak_frameworks', []):
                flags += ['-weak_framework', weak]
            for path in cfg['library_search_paths']:
                if path in ('${DT_TOOLCHAIN_DIR}/usr/lib/swift/iphoneos','$(DT_TOOLCHAIN_DIR)/usr/lib/swift/iphoneos','/usr/lib/swift'):
                    for directory in cross._link_swift_runtime_dirs(link_sdk):
                        flags.extend(['-L',directory])
                else:
                    flags.extend(['-L',str(absolute(path))])
            linker = cross._resolve_linker()[0]
            classic = 'lld' not in Path(linker).name.lower()
            report['linker'] = linker
            report['dtrace_dof_disabled'] = classic and os.getenv('TRIDOCK_IOS_DTRACE_DOF') == '0'
            flags.extend(linker_flags(cfg['ld_flags'], fw, output, classic))
            report['materialized'] = prepare_link_inputs(flags, fw, link_sdk, home, work, cfg['deployment_target'])
            (work/'archives.json').write_text(json.dumps(report['materialized'],indent=2))
            rsp = work / 'link.rsp'
            rsp.write_text('\n'.join(shlex.quote(token) for token in flags) + '\n')
            report['response'] = str(rsp)
            binary = cross.link_arm64_ios(objects,link_sdk,work/'bin'/name,min_os=cfg['deployment_target'],
                sdk_version=sdk_info['version'],framework_dirs=fw,libraries=libraries,uses_swift=bool(swift),
                frameworks=list(dict.fromkeys(['Foundation','UIKit',*frameworks])),is_extension=ext,
                extra_flags=['@'+str(rsp)], linker=linker)
            cross.validate_device_binary(binary,'execute')
            should_strip = (
                strip_symbols if strip_symbols is not None
                else (configuration.lower() == 'release' and cfg.get('strip_installed_product', False))
            )
            if should_strip and not link_only:
                report['strip'] = cross.strip_device_binary(binary, style=cfg.get('strip_style', 'non-global'))
            if link_only:
                report['product'] = str(binary)
                report['sha256'] = products.digest(binary)
                return binary
            direct, strings = [], []
            catalogs = []
            for r in dict.fromkeys(resources):
                if not r.exists():
                    raise FileNotFoundError(r)
                if r.suffix == '.xcassets':
                    catalogs.append(r)
                elif r.suffix in ('.storyboard','.xib'):
                    direct.append(cross.compile_interface(r,work/'interfaces',cfg['deployment_target']))
                elif r.suffix == '.xcstrings':
                    strings.append(r)
                else:
                    direct.append(r)
            partial = {}
            if catalogs:
                compiled, direct = target_catalogs(catalogs,direct,work,home/'asset-cache',
                                                    cfg['deployment_target'],cfg['app_icon'])
                report['catalog'] = compiled
                partial = compiled['partial_info']
            plist = absolute(cfg['info_plist']) if cfg['info_plist'] else None
            if ext:
                if embed or extensions:
                    raise ValueError('Nested extension frameworks must be embedded by the application')
                bundle = cross.assemble_extension_bundle(name,cfg['bundle_id'],binary,plist,output,
                    min_os=cfg['deployment_target'],extra_resources=direct)
                product = Path(bundle['appex'])
                for src in strings:
                    cross.compile_xcstrings(src,product)
            else:
                bundle = cross.assemble_app_bundle(name,cfg['bundle_id'],binary,output,
                    min_os=cfg['deployment_target'],version=cfg['marketing_version'] or '1.0',
                    build=cfg['current_project_version'] or '1',info_plist_src=plist,extra_plist=partial,xcstrings_files=strings,
                    extensions=extensions,embed_frameworks=embed,extra_resources=direct,package_ipa=True,
                    display_name=(custom_display_name if is_main else None) or cfg.get('display_name') or None,
                    strip_framework_headers=strip_framework_headers)
                product = Path(bundle['ipa'])
                report['verification'] = bundle['verification']
                report['stripped_framework_files'] = bundle.get('stripped_framework_files', 0)
        report['product'] = str(product)
        if product.is_file():
            report['sha256'] = products.digest(product)
        return product

    product = run_targets((app_graph,app_graph.targets[target_name]), dependencies,
                          compile_target, output, keep_going)
    result = dict(product=str(product),targets=evidence,host=sys.platform,sdk=sdk_info['version'],sdk_path=sdk_info['path'],
                  linker=cross._resolve_linker()[0],signed=False,
                  build_settings=override_settings,xcconfig_files=list(xcconfig_list),
                  custom_bundle_id=custom_bundle_id,custom_display_name=custom_display_name,
                  strip_framework_headers=strip_framework_headers,strip_symbols=strip_symbols)
    result.update(stage='link' if link_only else 'build',deferred=deferred)
    (output/'build.json').write_text(json.dumps(result,indent=2))
    return result
