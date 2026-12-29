import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import ios_cross as cross, ios_project as project


class DeviceBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def graph(self):
        g = project.Graph.__new__(project.Graph)
        g.project = self.root / 'Fixture.xcodeproj'
        g.base = self.root
        g.objects = {key: {'name':key} for key in ('root','left','right','common')}
        return g

    def test_keep_going_blocks_dependents_and_builds_shared_dependency_once(self):
        g = self.graph()
        order = []
        def deps(graph, key):
            children = dict(root=['left','right'],left=['common'],right=['common'])
            return [(graph,k) for k in children.get(key,[])]
        def build(graph, key):
            order.append(key)
            if key=='left':
                raise subprocess.CalledProcessError(1,['private-argument'])
            return self.root/key
        with self.assertRaisesRegex(ValueError,'Incomplete'):
            project.run_targets((g,'root'),deps,build,self.root,True)
        self.assertEqual(order,['common','left','right'])
        report=(self.root/'failures.json').read_text()
        self.assertNotIn('private-argument',report)
        self.assertEqual([r['status'] for r in json.loads(report)],['success','failed','success','blocked'])
        with self.assertRaises(subprocess.CalledProcessError):
            project.run_targets((g,'root'),deps,build,self.root)
        self.assertEqual(order[-2:],['common','left'])
        with self.assertRaisesRegex(ValueError,'Circular'):
            project.run_targets((g,'root'),lambda a,b:[(a,b)],build,self.root,True)

    def test_approved_script_paths_must_stay_under_target(self):
        root=self.root/'Kit'
        root.mkdir()
        (root/'input').write_text('payload')
        phase=dict(inputPaths=['${PODS_TARGET_SRCROOT}/input'],outputPaths=['$(PODS_TARGET_SRCROOT)/result'])
        env={}
        paths=project.script_paths(phase,'PODS_TARGET_SRCROOT',root,env)
        self.assertEqual(env['SCRIPT_INPUT_FILE_0'],str(root/'input'))
        self.assertEqual(paths,[root/'result'])
        with self.assertRaises(ValueError):
            project.validate_outputs(paths)
        (root/'result').symlink_to(root/'input')
        with self.assertRaises(ValueError):
            project.validate_outputs(paths)
        for bad in ('/tmp/anything','${PODS_TARGET_SRCROOT}/../anything','${PODS_TARGET_SRCROOT}/result'):
            phase['outputPaths']=[bad]
            with self.assertRaises(ValueError):
                project.script_paths(phase,'PODS_TARGET_SRCROOT',root,{})

    def test_generator_pins_both_phase_and_script(self):
        graph=self.graph()
        phase='ruby "${SRCROOT}/generator.rb"'
        graph.objects['id']=dict(shellScript=phase,outputPaths=['$(SRCROOT)/generated.m'])
        manifest=self.root/'manifest'
        (self.root/'generator.rb').write_text('changed')
        manifest.write_text(json.dumps({'App/id':dict(sha256=hashlib.sha256(phase.encode()).hexdigest(),
                                                        script_sha256='stale',outputs=['generated.m'])}))
        with patch.dict(os.environ,TRIDOCK_IOS_APPROVED_PHASES=str(manifest)):
            with self.assertRaisesRegex(ValueError,'Unapproved generator file'):
                project.generate_sources(graph,'id','App','Debug',self.root)
            graph.objects['id']['shellScript']+=' '
            with self.assertRaisesRegex(ValueError,'Unapproved source generator'):
                project.generate_sources(graph,'id','App','Debug',self.root)

    def test_linker_forwarding_and_unambiguous_swift_ast(self):
        path=Path('Kit.framework/Modules/Kit.swiftmodule/arm64-apple-ios.swiftmodule')
        file=self.root/'vendor'/path
        file.parent.mkdir(parents=True)
        file.write_bytes(b'module')
        flags=['-Xlinker','-add_ast_path','-Xlinker',str(self.root/'out/Kit'/path),
               '-Wl,-u,_required','-Xlinker','-allow_dead_duplicates','-lstdc++']
        self.assertEqual(project.linker_flags(flags,[self.root/'vendor'],self.root/'out'),
                         ['-add_ast_path',str(file),'-u','_required','--dead-strip-duplicates','-lc++'])
        self.assertIn('-allow_dead_duplicates',project.linker_flags(flags,[self.root/'vendor'],self.root/'out',True))
        with self.assertRaises(ValueError):
            project.linker_flags(['-Xlinker'],[],self.root)
        other=self.root/'other'/path
        other.parent.mkdir(parents=True)
        other.touch()
        with self.assertRaisesRegex(ValueError,'Ambiguous'):
            project.linker_flags(flags,[self.root/'vendor',self.root/'other'],self.root/'out')

    def test_archive_scan_checks_late_bitcode_member_and_declared_size(self):
        def member(data):
            return b'a.o'.ljust(48)+str(len(data)).encode().ljust(10)+b'`\n'+data
        file=self.root/'lib.a'
        thin=b'!<arch>\n'+member(b'data')*12
        file.write_bytes(thin)
        self.assertFalse(cross.archive_contains_bitcode(file))
        thin+=member(b'BC\xc0\xde')
        file.write_bytes(thin)
        self.assertTrue(cross.archive_contains_bitcode(file))
        fat=struct.pack('>7I',0xcafebabe,1,0x100000c,0,28,len(thin),0)+thin
        file.write_bytes(fat)
        self.assertTrue(cross.archive_contains_bitcode(file))
        file.write_bytes(fat[:-1])
        with self.assertRaises(ValueError):
            cross.archive_contains_bitcode(file)
        file.write_bytes(thin[:-1])
        with self.assertRaises(ValueError):
            cross.archive_contains_bitcode(file)

    def test_catalog_normalization_preserves_bytes_and_source(self):
        catalog=self.root/'Images.xcassets'
        icon=catalog/'Icon.appiconset'
        icon.mkdir(parents=True)
        payload=b'\x89PNG\r\n\x1a\nbytes'
        (icon/'item.jpg').write_bytes(payload)
        manifest=icon/'Contents.json'
        original=json.dumps(dict(images=[dict(idiom='iphone',size='20x20'),dict(filename='item.jpg')]))
        manifest.write_text(original)
        result,changes=cross.stage_catalog(catalog,self.root/'copy')
        self.assertEqual(len(changes),2)
        self.assertEqual(manifest.read_text(),original)
        self.assertEqual((result/icon.name/'item.png').read_bytes(),payload)
        self.assertEqual(json.loads((result/icon.name/'Contents.json').read_text())['images'],[dict(filename='item.png')])
        (icon/'item.png').touch()
        with self.assertRaisesRegex(ValueError,'Conflicting'):
            cross.stage_catalog(catalog,self.root/'other')

    def test_asset_header_alone_or_undersized_page_is_rejected(self):
        path=self.root/'Assets.car'
        path.write_bytes(b'BOMStore'+bytes(128))
        with self.assertRaises(ValueError):
            cross.catalog_renditions(path)
        def build(page_size):
            blocks=[b'',b'RATC',struct.pack('>4sIIIIB',b'tree',1,3,page_size,1,0),
                    struct.pack('>HH4I',1,1,0,0,4,5),b'value',b'key']
            table=struct.pack('>I',len(blocks))
            body=b''
            for b in blocks:
                table+=struct.pack('>II',32+len(body),len(b))
                body+=b
            names=struct.pack('>I',2)+struct.pack('>IB',1,9)+b'CARHEADER'+struct.pack('>IB',2,10)+b'RENDITIONS'
            header=struct.pack('>8s6I',b'BOMStore',1,6,32+len(body),len(table),32+len(body)+len(table),len(names))
            return header+body+table+names
        path.write_bytes(build(12))
        with self.assertRaisesRegex(ValueError,'cannot hold'):
            cross.catalog_renditions(path)
        path.write_bytes(build(20))
        self.assertEqual(cross.catalog_renditions(path),1)

    def test_filter_is_private_ordered_and_pinned(self):
        g = self.graph()
        body = ('f="$PODS_ROOT/Target Support Files/Pods-App/Pods-App-resources.sh"\n'
                'test -z "$TRIDOCK_GITLAB_TOKEN"\n'
                'cp "$f" "$f.bak"\nsed /Remove/d "$f.bak" > "$f"')
        g.objects.update(src=dict(isa='PBXSourcesBuildPhase'),
                         edit=dict(isa='PBXShellScriptBuildPhase',shellPath='/bin/sh',shellScript=body),
                         copy=dict(isa='PBXShellScriptBuildPhase',name='[CP] Copy Pods Resources'))
        target = dict(name='App',buildPhases=['src','edit','copy'])
        manifest = self.root/'approved'
        manifest.write_text(json.dumps({'App/edit':dict(action='filter-pod-resources',
                                                        sha256=hashlib.sha256(body.encode()).hexdigest())}))
        f = self.root/'Pods/Target Support Files/Pods-App/Pods-App-resources.sh'
        f.parent.mkdir(parents=True)
        f.write_text('install_resource "Remove"\ninstall_resource "Keep"\n')
        with patch.dict(os.environ, TRIDOCK_IOS_APPROVED_PHASES=str(manifest),TRIDOCK_GITLAB_TOKEN='test'):
            args = g,target,'Debug',self.root/'Pods',self.root
            script, hooks = project.resource_phases(*args)
            self.assertEqual(project.config.parse_pods_shell_script(script,'Debug',{}),['Keep'])
            self.assertEqual(hooks['edit']['input'],project.products.digest(f))
            self.assertNotEqual(hooks['edit']['input'],hooks['edit']['output'])
            target['buildPhases'] = ['src','copy','edit']
            with self.assertRaisesRegex(ValueError,'order'):
                project.resource_phases(*args)
            g.objects['edit']['shellScript'] += '\nexit 0'
            with self.assertRaisesRegex(ValueError,'Unapproved'):
                project.resource_phases(*args)

    def test_enabled_post_build_hook_cannot_be_silently_skipped(self):
        g = self.graph()
        body = 'if [ $ENABLE_REPORT ]; then\n  exit 9\nfi\n'
        g.objects.update(src=dict(isa='PBXSourcesBuildPhase'),
                         post=dict(isa='PBXShellScriptBuildPhase',shellPath='/bin/sh',shellScript=body))
        target = dict(name='App',buildPhases=['src','post'])
        manifest = self.root/'rules'
        manifest.write_text(json.dumps({'App/post':dict(action='conditional-hook',guard='ENABLE_REPORT',
                                                        sha256=hashlib.sha256(body.encode()).hexdigest())}))
        with patch.dict(os.environ,TRIDOCK_IOS_APPROVED_PHASES=str(manifest),ENABLE_REPORT=''):
            args = g,target,'Debug',self.root/'Pods',self.root
            self.assertFalse(project.resource_phases(*args)[1]['post']['enabled'])
            os.environ['ENABLE_REPORT']='1'
            with self.assertRaisesRegex(ValueError,'enabled hook'):
                project.resource_phases(*args)

    def test_localized_resources_preserve_language_and_merge_unrelated_keys(self):
        out=self.root/'output'
        out.mkdir()
        for pod,lang,key,value in [('P','en_US','greeting','Hello'),('Q','en_US','title','Home'),
                                   ('P','zh_CN','greeting','你好')]:
            f=self.root/pod/(lang+'.lproj')/'Localizable.strings'
            f.parent.mkdir(parents=True)
            f.write_text(f'"{key}" = "{value}";\n')
            cross.copy_bundle_resource(f,out)
        self.assertFalse((out/'Localizable.strings').exists())
        self.assertEqual(cross._string_entries(out/'en_US.lproj/Localizable.strings'),
                         {'greeting':'Hello','title':'Home'})
        f.write_text('"greeting" = "冲突";')
        with self.assertRaisesRegex(ValueError,'Conflicting'):
            cross.copy_bundle_resource(f,out)
        self.assertEqual(cross._string_entries(out/'zh_CN.lproj/Localizable.strings'),{'greeting':'你好'})

    def test_conflicting_binary_resources_cannot_be_overwritten(self):
        import plistlib
        out=self.root/'output'
        out.mkdir()
        a=self.root/'metadata.plist'
        a.write_bytes(plistlib.dumps({'k':1},fmt=plistlib.FMT_BINARY))
        cross.copy_bundle_resource(a,out)
        a.write_bytes(plistlib.dumps({'k':1}))
        cross.copy_bundle_resource(a,out)
        a.write_bytes(plistlib.dumps({'k':True}))
        with self.assertRaisesRegex(ValueError,'Conflicting'):
            cross.copy_bundle_resource(a,out)
        car=self.root/'Assets.car'
        car.write_bytes(b'catalog one')
        cross.copy_bundle_resource(car,out)
        car.write_bytes(b'catalog two')
        with self.assertRaisesRegex(ValueError,'Conflicting'):
            cross.copy_bundle_resource(car,out)
        self.assertEqual((out/car.name).read_bytes(),b'catalog one')
        with self.assertRaisesRegex(ValueError,'CoreUI'):
            cross.import_jpeg_catalog(car,out/'Other.xcassets')

    def test_strings_cache_verifies_payload_and_refuses_path_escape(self):
        src=self.root/'Test.xcstrings'
        out=self.root/'languages'
        src.write_text(json.dumps(dict(sourceLanguage='en',strings={'Hello':{}})))
        cross.compile_xcstrings(src,out)
        (out/'en.lproj/Test.strings').write_text('corrupt')
        self.assertFalse(cross.compile_xcstrings(src,out)['cached'])
        self.assertEqual(cross._string_entries(out/'en.lproj/Test.strings'),{'Hello':'Hello'})
        src.write_text(json.dumps(dict(sourceLanguage='../tmp',strings={'Hi':{}})))
        with self.assertRaisesRegex(ValueError,'localization'):
            cross.compile_xcstrings(src,out)
