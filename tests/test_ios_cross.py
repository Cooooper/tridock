"""Unit tests for Linux-to-iOS arm64 cross-compilation engine."""
import json
from pathlib import Path
import plistlib
import struct
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import ios_cocoapods, ios_cross, ios_sdk_pack, swift_macro_plugin


def _fake_macho64(cputype=0x0100000c, filetype=2, platform_id=2, minos=(13, 0, 0),
                  sdk=(18, 0, 0), dylib='/System/Library/Frameworks/UIKit.framework/UIKit',
                  signed=False):
    def enc_ver(v):
        return (v[0] << 16) | (v[1] << 8) | v[2]

    cmds = bytearray()
    # LC_BUILD_VERSION (0x32), size 24
    cmds += struct.pack('<IIIIII', 0x32, 24, platform_id, enc_ver(minos), enc_ver(sdk), 0)
    # LC_LOAD_DYLIB (0xc)
    name_bytes = dylib.encode('utf-8') + b'\x00'
    pad = (8 - (24 + len(name_bytes)) % 8) % 8
    dylib_size = 24 + len(name_bytes) + pad
    cmds += struct.pack('<IIIIII', 0xc, dylib_size, 24, 0, 0, 0) + name_bytes + (b'\x00' * pad)
    ncmds = 2
    if signed:
        cmds += struct.pack('<IIII', 0x1d, 16, 4096, 512)
        ncmds += 1
    hdr = struct.pack('<IIIIIIII', 0xfeedfacf, cputype, 0, filetype, ncmds, len(cmds), 0x200085, 0)
    return bytes(hdr + cmds) + (bytes(4608) if signed else b"")


class IosCrossTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _make_fake_sdk(self, extra_arch=''):
        sdk = self.root / 'iPhoneOS.sdk'
        (sdk / 'usr/include').mkdir(parents=True)
        (sdk / 'usr/lib/swift').mkdir(parents=True)
        (sdk / 'usr/include/TargetConditionals.h').write_text('#define TARGET_OS_IOS 1\n')
        targets = '[ arm64-ios, arm64e-ios' + (f', {extra_arch}' if extra_arch else '') + ' ]'
        (sdk / 'usr/lib/libSystem.tbd').write_text(f'--- !tapi-tbd\ntbd-version: 4\ntargets: {targets}\n...\n')
        for rel in ios_cross.REQUIRED_SDK_TBDS:
            p = sdk / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f'--- !tapi-tbd\ntbd-version: 4\ntargets: {targets}\n...\n')
        (sdk / 'SDKSettings.json').write_text(json.dumps({
            'Version': '27.3', 'CanonicalName': 'iphoneos27.3',
            'DefaultProperties': {'IPHONEOS_DEPLOYMENT_TARGET': '15.0'},
        }))
        return sdk

    def test_inspect_sdk_and_tbd_compat_sysroot(self):
        sdk = self._make_fake_sdk(extra_arch='arm64e.x1-ios')
        info = ios_cross.inspect_sdk(sdk)
        self.assertTrue(info['ready'])
        self.assertEqual(info['version'], '27.3')
        self.assertEqual(info['nonstandard_tbd_arches'], ['arm64e.x1-ios'])

        compat_dir = self.root / 'compat-sdk'
        first = ios_cross.prepare_tbd_compat_sysroot(sdk, compat_dir)
        self.assertTrue(first['normalized'])
        self.assertFalse(first['cached'])
        self.assertGreaterEqual(first['files'], 1)
        # Original SDK must remain untouched
        self.assertIn('arm64e.x1-ios', (sdk / 'usr/lib/libSystem.tbd').read_text())
        self.assertNotIn('arm64e.x1-ios', (compat_dir / 'usr/lib/libSystem.tbd').read_text())

        second = ios_cross.prepare_tbd_compat_sysroot(sdk, compat_dir)
        self.assertTrue(second['cached'])

    def test_older_sdk_optional_frameworks_and_explicit_pin(self):
        from scripts import provision, runner, project_build, ios_project_config
        sdk = self._make_fake_sdk()
        (sdk / 'SDKSettings.json').unlink()
        (sdk / 'SDKSettings.plist').write_bytes(plistlib.dumps({
            'Version':'17.4','CanonicalName':'iphoneos17.4',
            'SupportedTargets':{'iphoneos':{'Archs':['arm64']}}}))
        env = dict(TRIDOCK_IOS_SDK=str(sdk), TRIDOCK_IOS_SDK_VERSION='17.4.0')
        with patch.dict(ios_cross.os.environ, env):
            report = provision.execute(self.root, ['ios-sdk'], offline=True)
            self.assertTrue(report['ok'])
            self.assertFalse(report['components'][0]['sdk']['frameworks']['SwiftUICore'])
            plan = project_build.build_ios_project(Path(__file__).parents[1]/'samples/ios',dry_run=True)
            self.assertEqual(plan['sdk']['version'], '17.4')
            self.assertEqual(plan['resolved_config']['deployment_target'], '17.0')
            self.assertEqual(runner.doctor_detail('ios',runner.environment('cross'),backend='cross')['external_missing'], [])
        cfg = self.root / 'target.xcconfig'
        cfg.write_text('OTHER_LDFLAGS[sdk=iphoneos17.*] = -lOld\nOTHER_LDFLAGS[sdk=iphoneos27*] = -lNew\n')
        self.assertEqual(ios_project_config.parse_xcconfig(cfg, sdk_name='iphoneos17.4')['OTHER_LDFLAGS'], '-lOld')
        with patch.dict(ios_cross.os.environ, dict(env,TRIDOCK_IOS_SDK_VERSION='27.3')):
            self.assertFalse(provision.execute(self.root, ['ios-sdk'])['ok'])
            self.assertTrue(runner.doctor_detail('ios',runner.environment('cross'),backend='cross')['external_missing'])
            with self.assertRaisesRegex(ValueError,'Expected iPhoneOS SDK'):
                project_build.build_ios_project(Path(__file__).parents[1]/'samples/ios',dry_run=True)

    def test_reject_unidentified_conflicting_or_incompatible_sdk(self):
        sdk = self._make_fake_sdk()
        path = sdk/'SDKSettings.json'
        path.unlink()
        self.assertFalse(ios_cross.inspect_sdk(sdk)['ready'])
        for bad in ([], {}, {'Version':'27.3','CanonicalName':'iphonesimulator27.3'},
                    {'Version':'17.0','CanonicalName':'iphoneos18.0'},
                    {'Version':'27.3','SupportedTargets':{'iphoneos':{'Archs':['x86_64']}}}):
            path.write_text(json.dumps(bad))
            self.assertFalse(ios_cross.inspect_sdk(sdk)['ready'],bad)
        path.write_text('{"Version":"27.3","CanonicalName":"iphoneos27.3"}')
        (sdk/'SDKSettings.plist').write_bytes(plistlib.dumps({'Version':'17.0','CanonicalName':'iphoneos17.0'}))
        self.assertFalse(ios_cross.inspect_sdk(sdk)['ready'])
        ios_cross.check_deployment('17.4','15.0','iphoneos17.4')
        for minimum,root in [('18.0','iphoneos'),('15.0','iphonesimulator'),('15.0','iphoneos17.3')]:
            with self.assertRaises(ValueError):
                ios_cross.check_deployment('17.4',minimum,root)

    def test_mismatched_linked_sdk_fails_even_if_linker_exits_zero(self):
        sdk = self._make_fake_sdk()
        output = self.root/'binary'
        output.write_bytes(_fake_macho64(sdk=(18,0,0)))
        with patch.object(ios_cross,'_resolve_linker',return_value=['ld64.lld']), \
             patch.object(ios_cross,'_find_clang_rt_ios',return_value=None), \
             patch.object(ios_cross.subprocess,'run') as link:
            with self.assertRaisesRegex(ValueError,'Unexpected linked'):
                ios_cross.link_arm64_ios([],sdk,output)
            self.assertIn('27.3',link.call_args.args[0])

    def test_sdk_pack_rejects_another_toolchain(self):
        sdk = self._make_fake_sdk()
        with patch.object(ios_sdk_pack.sys, 'platform', 'darwin'), \
             patch.object(ios_sdk_pack.shutil, 'which', return_value='/usr/bin/xcrun'), \
             patch.object(ios_sdk_pack.subprocess, 'check_output', return_value='/different/sdk'):
            with self.assertRaisesRegex(ValueError,'DEVELOPER_DIR'):
                ios_sdk_pack.pack_sdk(sdk, self.root/'sdk.tgz')

    def test_sdk_pack_linux_uses_selected_sdk_and_never_writes_into_it(self):
        sdk = self._make_fake_sdk()
        archive = self.root / 'archive.tar.gz'
        with patch.object(ios_sdk_pack.sys, 'platform', 'linux'), \
             patch.dict(ios_sdk_pack.os.environ, TRIDOCK_IOS_SDK=str(sdk)), \
             patch.object(ios_sdk_pack.shutil, 'which', return_value=None), \
             patch.object(ios_sdk_pack.subprocess, 'check_output', side_effect=AssertionError), \
             patch('builtins.print'):
            self.assertEqual(ios_sdk_pack.main(['--out', str(archive)]), 0)
            with self.assertRaisesRegex(ValueError, 'outside'):
                ios_sdk_pack.pack_sdk(sdk, sdk / 'SDKSettings.json')
        with ios_sdk_pack.tarfile.open(archive) as tf:
            self.assertIn('ios-sdk/SDKSettings.json', tf.getnames())

    def test_vfs_overlay_incremental_reuse_and_invalidation(self):
        sdk = self._make_fake_sdk()
        extra = self.root / 'PodHeaders'
        extra.mkdir()
        (extra / 'MyHeader.h').write_text('#pragma once\n')
        out = self.root / 'vfs/ios.yaml'

        first = ios_cross.ensure_vfs_overlay([sdk / 'usr/include', extra], out)
        self.assertFalse(first['cached'])
        payload = json.loads(out.read_text())
        self.assertEqual(payload['version'], 0)
        self.assertFalse(payload['case-sensitive'])

        second = ios_cross.ensure_vfs_overlay([sdk / 'usr/include', extra], out)
        self.assertTrue(second['cached'])

        # Adding a file invalidates fingerprint and rebuilds overlay
        (extra / 'Added.h').write_text('#pragma once\n')
        third = ios_cross.ensure_vfs_overlay([sdk / 'usr/include', extra], out)
        self.assertFalse(third['cached'])
        self.assertNotEqual(first['fingerprint'], third['fingerprint'])

    def test_compile_xcstrings_and_plurals(self):
        src = self.root / 'Localizable.xcstrings'
        src.write_text(json.dumps({
            'sourceLanguage': 'zh-Hans',
            'strings': {
                'greeting': {
                    'localizations': {
                        'zh-Hans': {'stringUnit': {'state': 'translated', 'value': '你好 "TriDock"\n欢迎'}},
                        'en': {'stringUnit': {'state': 'translated', 'value': 'Hello "TriDock"'}},
                    }
                },
                'items_count': {
                    'localizations': {
                        'en': {
                            'variations': {
                                'plural': {
                                    'one': {'stringUnit': {'value': '%d item'}},
                                    'other': {'stringUnit': {'value': '%d items'}},
                                }
                            }
                        }
                    }
                },
            },
        }))
        out = self.root / 'res'
        first = ios_cross.compile_xcstrings(src, out)
        self.assertFalse(first['cached'])
        self.assertIn('zh-Hans.lproj/Localizable.strings', first['files'])
        self.assertIn('en.lproj/Localizable.stringsdict', first['files'])
        zh_text = (out / 'zh-Hans.lproj/Localizable.strings').read_text()
        self.assertIn('\\"TriDock\\"\\n欢迎', zh_text)
        sd = plistlib.loads((out / 'en.lproj/Localizable.stringsdict').read_bytes())
        self.assertEqual(sd['items_count']['value']['one'], '%d item')

        second = ios_cross.compile_xcstrings(src, out)
        self.assertTrue(second['cached'])

    def test_inspect_macho_distinguishes_device_and_simulator(self):
        dev = self.root / 'dev_bin'
        dev.write_bytes(_fake_macho64(cputype=0x0100000c, platform_id=2, signed=True))
        info = ios_cross.inspect_macho(dev)
        self.assertFalse(info['universal'])
        sl = info['slices'][0]
        self.assertEqual(sl['cpu'], 'arm64')
        self.assertEqual(sl['platforms'][0]['platform'], 'ios')
        self.assertEqual(sl['platforms'][0]['minos'], '13.0.0')
        self.assertTrue(sl['signed'])

        sim = self.root / 'sim_bin'
        sim.write_bytes(_fake_macho64(cputype=0x0100000c, platform_id=7, signed=False))
        sim_info = ios_cross.inspect_macho(sim)
        self.assertEqual(sim_info['slices'][0]['platforms'][0]['platform'], 'ios-simulator')
        self.assertFalse(sim_info['slices'][0]['signed'])

    def test_assemble_app_bundle_and_ipa(self):
        exe = self.root / 'DemoExe'
        exe.write_bytes(_fake_macho64(cputype=0x0100000c, platform_id=2))
        ext = self.root / 'Widget.appex'
        ext.mkdir()
        (ext / 'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleExecutable='Widget', CFBundleIdentifier='dev.tridock.demo.widget')))
        (ext / 'Widget').write_bytes(_fake_macho64(cputype=0x0100000c, platform_id=2))
        out = self.root / 'bundle_out'
        report = ios_cross.assemble_app_bundle(
            'Demo', 'dev.tridock.demo', exe, out,
            min_os='14.0', extensions=[ext], package_ipa=True,
        )
        self.assertEqual(report['bundle_id'], 'dev.tridock.demo')
        ipa = Path(report['ipa'])
        self.assertTrue(ipa.is_file())
        with ZipFile(ipa) as z:
            names = set(z.namelist())
            self.assertIn('Payload/Demo.app/Demo', names)
            self.assertIn('Payload/Demo.app/Info.plist', names)
            self.assertIn('Payload/Demo.app/PlugIns/Widget.appex/Widget', names)
            pl = plistlib.loads(z.read('Payload/Demo.app/Info.plist'))
            self.assertEqual(pl['DTPlatformName'], 'iphoneos')
            self.assertEqual(pl['CFBundleSupportedPlatforms'], ['iPhoneOS'])

    def test_resolve_device_frameworks_and_audit_bitcode(self):
        pods = self.root / 'Pods'
        # 1) XCFramework with device dylib + simulator slice
        xc = pods / 'DynKit.xcframework'
        for ident, variant in [('ios-arm64', None), ('ios-x86_64-simulator', 'simulator')]:
            fw = xc / ident / 'DynKit.framework'
            fw.mkdir(parents=True)
            (fw / 'DynKit').write_bytes(_fake_macho64(filetype=6, platform_id=2 if not variant else 7))
        libs = [
            {'LibraryIdentifier': 'ios-arm64', 'LibraryPath': 'DynKit.framework', 'SupportedPlatform': 'ios'},
            {'LibraryIdentifier': 'ios-x86_64-simulator', 'LibraryPath': 'DynKit.framework',
             'SupportedPlatform': 'ios', 'SupportedPlatformVariant': 'simulator'},
        ]
        (xc / 'Info.plist').write_bytes(plistlib.dumps({'AvailableLibraries': libs}))

        # 2) LLVM bitcode static framework
        bc_fw = pods / 'BitKit.framework'
        bc_fw.mkdir(parents=True)
        bc_body = (b'\xde\xc0\x17\x0b' + struct.pack('<IIII', 0, 20, 40, 0xffffffff)
                   + b'arm64-apple-ios12.2.0 Apple clang version 16.0.0 (clang-1600)')
        hdr = f'{"a.o":<16}{"0":<12}{"0":<6}{"0":<6}{"100644":<8}{len(bc_body):<10}`\n'.encode()
        (bc_fw / 'BitKit').write_bytes(b'!<arch>\n' + hdr + bc_body)

        # 3) Resource bundle
        (pods / 'Res.bundle').mkdir(parents=True)

        resolved = ios_cross.resolve_device_frameworks([pods])
        self.assertEqual([x['name'] for x in resolved['dynamic_frameworks']], ['DynKit'])
        self.assertEqual([x['name'] for x in resolved['bitcode_frameworks']], ['BitKit'])
        self.assertEqual(len(resolved['resource_bundles']), 1)

        bc_info = ios_cross.audit_bitcode_archive(bc_fw / 'BitKit', llvm_dis='')
        self.assertEqual(bc_info['bitcode_members'], 1)
        self.assertEqual(bc_info['triples'], ['arm64-apple-ios12.2.0'])
        self.assertTrue(any('Apple clang version 16.0.0' in p for p in bc_info['producers']))

    def test_assemble_extension_and_inside_out_signing_order(self):
        ext_bin = self.root / 'WidgetExe'
        ext_bin.write_bytes(_fake_macho64(cputype=0x0100000c, platform_id=2))
        plist_src = self.root / 'ExtInfo.plist'
        plist_src.write_bytes(plistlib.dumps({
            'CFBundleExecutable': '$(EXECUTABLE_NAME)',
            'CFBundleIdentifier': '$(PRODUCT_BUNDLE_IDENTIFIER)',
            'CFBundlePackageType': '$(PRODUCT_BUNDLE_PACKAGE_TYPE)',
            'NSExtension': {'NSExtensionPointIdentifier': 'com.apple.widgetkit-extension'},
        }))
        ext_rep = ios_cross.assemble_extension_bundle(
            'DemoWidgetExtension', 'dev.tridock.portal.widget',
            ext_bin, plist_src, self.root / 'ext_out', min_os='15.0',
        )
        self.assertEqual(ext_rep['extension_point'], 'com.apple.widgetkit-extension')
        ext_plist = plistlib.loads((Path(ext_rep['appex']) / 'Info.plist').read_bytes())
        self.assertEqual(ext_plist['CFBundlePackageType'], 'XPC!')
        self.assertEqual(ext_plist['CFBundleIdentifier'], 'dev.tridock.portal.widget')

        # Nested framework + extension inside-out signing check with mocked zsign
        fw = self.root / 'Embedded.framework'
        fw.mkdir()
        (fw / 'Embedded').write_bytes(_fake_macho64(filetype=6, platform_id=2))
        app_exe = self.root / 'PortalExe'
        app_exe.write_bytes(_fake_macho64(filetype=2, platform_id=2))
        rep = ios_cross.assemble_app_bundle(
            'Portal', 'dev.tridock.portal', app_exe, self.root / 'unsigned_out',
            extensions=[ext_rep['appex']], embed_frameworks=[fw], package_ipa=True)
        self.assertFalse(rep['signed'])
        self.assertEqual(len(rep['verification']['binaries']), 3)

    def test_xcassets_cache_reuse_and_no_actool_audit(self):
        assets = self.root / 'Media.xcassets'
        (assets / 'Logo.imageset').mkdir(parents=True)
        (assets / 'Logo.imageset/Contents.json').write_text('{"images":[]}')
        cache_dir = self.root / 'asset-cache'
        out = self.root / 'assets-out'
        with patch.dict(ios_cross.os.environ, {'TRIDOCK_ACTOOL': ''}), \
             patch.object(ios_cross.shutil, 'which', return_value=None):
            audit = ios_cross.compile_xcassets(assets, out, cache_dir=cache_dir)
        self.assertEqual(audit['mode'], 'audit-only-no-actool')
        self.assertEqual(audit['imagesets'], 1)
        # A filename or an unverified cache marker cannot satisfy a build.
        key_dir = cache_dir / audit['key']
        key_dir.mkdir(parents=True)
        (key_dir / 'Assets.car').write_bytes(b'BOMStore-fake-car')
        (key_dir / 'meta.json').write_text(json.dumps({'key': audit['key'], 'has_car': True}))
        with patch.object(ios_cross.shutil, 'which', return_value=None):
            hit = ios_cross.compile_xcassets(assets, out, cache_dir=cache_dir)
        self.assertFalse(hit['cached'])
        self.assertIsNone(hit['car'])
        self.assertFalse((out / 'Assets.car').exists())
        second = self.root/'Extra.xcassets'
        second.mkdir()
        other = ios_cross.compile_xcassets([assets, second],out,cache_dir=cache_dir)
        self.assertNotEqual(other['key'], audit['key'])

    def test_cocoapods_subspec_filtering_and_response_file(self):
        lock = self.root / 'Podfile.lock'
        lock.write_text(
            'PODS:\n'
            '  - MultiPod/Core (1.0.0)\n'
            'DEPENDENCIES:\n'
            '  - MultiPod/Core\n'
            'SPEC CHECKSUMS:\n'
            '  MultiPod: ' + 'a' * 40 + '\n'
        )
        specs = self.root / 'specs'
        spec_dir = specs / 'Specs/MultiPod/1.0.0'
        spec_dir.mkdir(parents=True)
        (spec_dir / 'MultiPod.podspec.json').write_text(json.dumps({
            'name': 'MultiPod',
            'version': '1.0.0',
            'subspecs': [
                {'name': 'Core', 'vendored_frameworks': ['Core.framework'], 'frameworks': ['WebKit']},
                {'name': 'Unused', 'vendored_frameworks': ['Unused.framework']},
            ],
        }))
        cache = self.root / 'Pods'
        pod_dir = cache / 'MultiPod/1.0.0-aaaaa'
        for fw in ('Core', 'Unused'):
            d = pod_dir / f'{fw}.framework'
            d.mkdir(parents=True)
            (d / fw).write_bytes(_fake_macho64(filetype=1, platform_id=2))

        plan = ios_cocoapods.build_link_plan(lock, cache, [specs])
        self.assertEqual(len(plan['static_binaries']), 1)
        self.assertTrue(plan['static_binaries'][0].endswith('Core.framework/Core'))
        self.assertIn('WebKit', plan['system_frameworks'])
        rsp = Path(ios_cocoapods.write_lld_response_file(plan, self.root / 'out.rsp'))
        self.assertIn('Core.framework/Core', rsp.read_text())
        self.assertNotIn('Unused.framework', rsp.read_text())

        # Unified -F staging emits -framework <Name> with a single -F dir (prevents LC_LINKER_OPTION double-load)
        staging = self.root / 'fw-staging'
        rsp_staged = Path(ios_cocoapods.write_lld_response_file(plan, self.root / 'out-staged.rsp', staging_dir=staging))
        staged_txt = rsp_staged.read_text()
        self.assertEqual(staged_txt.count('-F\n'), 1)
        self.assertIn('-framework\nCore\n', staged_txt)
        self.assertTrue((staging / 'Core.framework/Core').is_symlink())

    def test_write_lld_response_file_places_static_libs_before_frameworks(self):
        # Regression test: CocoaPods xcconfig links `-l"Toast"` BEFORE `-framework "CommonUIKit"`
        # so UIView(CustomToast) wins ObjC category load order over UIView(Toast).
        fw_a = self.root / 'CommonUIKit.framework/CommonUIKit'
        fw_b = self.root / 'AlphaKit.framework/AlphaKit'
        lib_toast = self.root / 'libToast.a'
        for p in (fw_a, fw_b, lib_toast):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'!<arch>\n')
        plan = {
            'dynamic_frameworks': {},
            'static_binaries': [str(fw_a), str(fw_b), str(lib_toast)],
            'framework_order': ['AlphaKit', 'CommonUIKit'],
            'system_frameworks': ['UIKit'],
            'weak_frameworks': [],
            'system_libraries': ['z'],
        }
        rsp = Path(ios_cocoapods.write_lld_response_file(plan, self.root / 'order.rsp', staging_dir=self.root / 'ord-stage'))
        txt = rsp.read_text()
        idx_toast = txt.index(str(lib_toast.resolve()))
        idx_alpha = txt.index('-framework\nAlphaKit\n')
        idx_common = txt.index('-framework\nCommonUIKit\n')
        self.assertLess(idx_toast, idx_alpha)
        self.assertLess(idx_alpha, idx_common)

    def test_sdk_pack_includes_cryptexes_and_normalizes_tbd(self):
        sdk = self._make_fake_sdk(extra_arch='arm64e.x1-ios')
        crypt = sdk / 'System/Cryptexes/OS/System/Library/Frameworks/WebKit.framework'
        crypt.mkdir(parents=True)
        (crypt / 'WebKit.tbd').write_text('--- !tapi-tbd\ntargets: [ arm64e-ios, arm64e.x1-ios ]\n...\n')
        out_tgz = self.root / 'out/ios-sdk.tar.gz'
        with patch.object(ios_sdk_pack.shutil, 'which', return_value=None):
            res = ios_sdk_pack.pack_sdk(sdk, out_tgz)
        self.assertTrue(out_tgz.is_file())
        self.assertGreaterEqual(res['stats']['tbd_normalized'], 2)
        import tarfile
        with tarfile.open(out_tgz, 'r:gz') as tf:
            names = tf.getnames()
            self.assertIn('ios-sdk/System/Cryptexes/OS/System/Library/Frameworks/WebKit.framework/WebKit.tbd', names)
            tbd_txt = tf.extractfile('ios-sdk/System/Cryptexes/OS/System/Library/Frameworks/WebKit.framework/WebKit.tbd').read().decode()
            self.assertNotIn('arm64e.x1-ios', tbd_txt)

    def test_sanitize_legacy_archive_caches_and_preserves_source(self):
        fake_obj = self.root / 'LegacySec'
        fake_obj.write_bytes(_fake_macho64(filetype=1, platform_id=2))
        cache = self.root / 'san-cache'
        calls = []

        def fake_run(cmd, check=False, stdout=None, stderr=None):
            calls.append(cmd)
            Path(cmd[-1]).write_bytes(Path(cmd[-2]).read_bytes() + b'OK')

        with patch.object(ios_cross, '_find_llvm_tool', return_value='/usr/bin/llvm-objcopy'), \
             patch.object(ios_cross.subprocess, 'run', side_effect=fake_run):
            first = ios_cross.sanitize_legacy_archive(fake_obj, cache, localize_patterns=['l[0-9]*'])
            second = ios_cross.sanitize_legacy_archive(fake_obj, cache, localize_patterns=['l[0-9]*'])
        self.assertTrue(first['sanitized'])
        self.assertFalse(first['cached'])
        self.assertTrue(second['cached'])
        self.assertEqual(first['output'], second['output'])
        self.assertEqual(len(calls), 1)
        self.assertIn('--localize-symbol=l[0-9]*', calls[0])

    def test_resolve_swiftc_prefers_configured_version(self):
        home = self.root / 'home'
        s62 = home / 'swift-6.2.4/usr/bin/swiftc'
        s64 = home / 'swift-6.4.4/usr/bin/swiftc'
        for p in (s62, s64):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('#!/bin/sh\n')
        with patch.object(ios_cross.shutil, 'which', return_value=None), \
             patch.dict(ios_cross.os.environ, {'TRIDOCK_HOME': str(home), 'TRIDOCK_SWIFT_VERSION': '6.4.4'}):
            self.assertEqual(ios_cross._resolve_swiftc(), str(s64.resolve()))

    def test_unsigned_bundle_and_info_plist_expansion(self):
        exe = self.root / 'PortalExe'
        exe.write_bytes(_fake_macho64(filetype=2, platform_id=2))
        plist_src = self.root / 'Portal-Info.plist'
        plist_src.write_bytes(plistlib.dumps({
            'CFBundleExecutable': '$(EXECUTABLE_NAME)',
            'CFBundleIdentifier': '$(PRODUCT_BUNDLE_IDENTIFIER)',
            'CFBundleDisplayName': 'TriDock Demo',
        }))
        rb = self.root / 'Demo.bundle'
        rb.mkdir()
        (rb / 'data.txt').write_text('ok')
        rep = ios_cross.assemble_app_bundle(
            'Portal', 'dev.tridock.portal', exe, self.root / 'out_adhoc',
            info_plist_src=plist_src, resource_bundles=[rb], package_ipa=True)
        self.assertFalse(rep['signed'])
        self.assertEqual(rep['resource_bundles'], 1)
        pl = plistlib.loads((Path(rep['app']) / 'Info.plist').read_bytes())
        self.assertEqual(pl['CFBundleIdentifier'], 'dev.tridock.portal')
        self.assertEqual(pl['CFBundleDisplayName'], 'TriDock Demo')

    def test_swift_macro_plugin_state_entry_and_previews(self):
        cap = swift_macro_plugin.handle_message({'getCapability': {}})
        self.assertEqual(cap['getCapabilityResult']['capability']['protocolVersion'], 7)

        prev = swift_macro_plugin.handle_message({
            'expandFreestandingMacro': {'macro': {'moduleName': 'PreviewsMacros', 'typeName': 'Common'}},
        })
        self.assertEqual(prev['expandMacroResult']['expandedSource'], '')

        # @State with generic/optional type and private visibility
        state_peer = swift_macro_plugin.handle_message({
            'expandAttachedMacro': {
                'macro': {'moduleName': 'SwiftUIMacros', 'typeName': 'StateMacro'},
                'macroRole': 'peer',
                'declSyntax': {'source': '@State private var items: [String: (Int, Bool)]?'},
            }
        })['expandMacroResult']['expandedSource']
        self.assertIn('private var _items: SwiftUICore.State<[String: (Int, Bool)]?> = SwiftUICore.State(wrappedValue: nil)', state_peer)
        self.assertIn('private var $items: SwiftUICore.Binding<[String: (Int, Bool)]?>', state_peer)

        state_acc = swift_macro_plugin.handle_message({
            'expandAttachedMacro': {
                'macro': {'moduleName': 'SwiftUIMacros', 'typeName': 'StateMacro'},
                'macroRole': 'accessor',
                'declSyntax': {'source': '@State var count = 0'},
            }
        })['expandMacroResult']['expandedSource']
        self.assertIn('@storageRestrictions(initializes: _count)', state_acc)
        self.assertIn('nonmutating set', state_acc)

        # @Entry in EnvironmentValues and Transaction
        entry_peer = swift_macro_plugin.handle_message({
            'expandAttachedMacro': {
                'macro': {'moduleName': 'SwiftUIMacros', 'typeName': 'EntryMacro'},
                'macroRole': 'peer',
                'declSyntax': {'source': '@Entry var themeColor: String = "blue"'},
                'lexicalContext': [{'source': 'extension EnvironmentValues'}],
            }
        })['expandMacroResult']['expandedSource']
        self.assertIn('private struct __Key_themeColor: SwiftUICore.EnvironmentKey', entry_peer)
        self.assertIn('static let defaultValue: Value = "blue"', entry_peer)

        tx_peer = swift_macro_plugin.handle_message({
            'expandAttachedMacro': {
                'macro': {'moduleName': 'SwiftUIMacros', 'typeName': 'EntryMacro'},
                'macroRole': 'peer',
                'declSyntax': {'source': '@Entry var animated: Bool = false'},
                'lexicalContext': [{'source': 'extension Transaction'}],
            }
        })['expandMacroResult']['expandedSource']
        self.assertIn('SwiftUICore.TransactionKey', tx_peer)

    def test_assemble_app_bundle_strict_rpath_audit_catches_missing_dylib(self):
        exe = self.root / 'PortalExe'
        exe.write_bytes(_fake_macho64(
            filetype=2, platform_id=2, dylib='@rpath/Tquic.framework/Tquic',
        ))
        with self.assertRaises(RuntimeError) as ctx:
            ios_cross.assemble_app_bundle(
                'Portal', 'dev.tridock.portal', exe, self.root / 'out_missing_fw',
            )
        self.assertIn('Tquic.framework', str(ctx.exception))

        # Providing Tquic.framework satisfies strict @rpath audit and populates UIDeviceFamily
        fw = self.root / 'Tquic.framework'
        fw.mkdir()
        (fw / 'Tquic').write_bytes(_fake_macho64(filetype=6, platform_id=2))
        rep = ios_cross.assemble_app_bundle(
            'Portal', 'dev.tridock.portal', exe, self.root / 'out_ok_fw',
            embed_frameworks=[fw],
        )
        self.assertTrue(rep['rpath_audit']['ok'])
        pl = plistlib.loads((Path(rep['app']) / 'Info.plist').read_bytes())
        self.assertEqual(pl['UIDeviceFamily'], [1, 2])
        self.assertEqual(pl['CFBundleSupportedPlatforms'], ['iPhoneOS'])

    def test_cocoapods_lock_full_parse_and_cdn_fetch_incremental(self):
        lock = self.root / 'Podfile.lock'
        lock.write_text(
            'PODS:\n'
            '  - DemoLib (1.2.3)\n'
            '  - LocalPod (0.1.0)\n'
            'DEPENDENCIES:\n'
            '  - DemoLib\n'
            'SPEC REPOS:\n'
            '  https://specs.example.org/specs/:\n'
            '    - DemoLib\n'
            'EXTERNAL SOURCES:\n'
            '  LocalPod:\n'
            '    :path: ./LocalPod\n'
            'SPEC CHECKSUMS:\n'
            '  DemoLib: 1234567890abcdef1234567890abcdef12345678\n'
        )
        (self.root / 'LocalPod').mkdir()
        full = ios_cocoapods.parse_podfile_lock_full(lock)
        self.assertEqual(full['pod_spec_repo']['DemoLib'], 'https://specs.example.org/specs/')
        self.assertEqual(full['external_sources']['LocalPod']['path'], './LocalPod')

        # Build a mock zip payload containing a static library and root resource
        mock_zip = self.root / 'DemoLib.zip'
        with ZipFile(mock_zip, 'w') as zf:
            zf.writestr('DemoLib/libDemoLib.a', b'!<arch>\n')
            zf.writestr('DemoLib/config.plist', b'<plist/>')
        spec_json = json.dumps({
            'name': 'DemoLib',
            'version': '1.2.3',
            'source': {'http': 'https://example.invalid/DemoLib.zip'},
            'vendored_libraries': 'libDemoLib.a',
            'resources': 'config.plist',
        }).encode('utf-8')

        def fake_dl_file(_url, dest_path, timeout=300):
            Path(dest_path).write_bytes(mock_zip.read_bytes())

        cache = self.root / 'pods-cache'
        with patch.object(ios_cocoapods, '_http_download_bytes', return_value=spec_json), \
             patch.object(ios_cocoapods, '_http_download_file', side_effect=fake_dl_file):
            first = ios_cocoapods.fetch_pods_from_lock(lock, cache, jobs=2)
            second = ios_cocoapods.fetch_pods_from_lock(lock, cache, jobs=2)
        self.assertEqual(first['fetched'], 1)
        self.assertEqual(first['local_path'], 1)
        self.assertEqual(first['failed'], [])
        self.assertEqual(second['cached'], 1)
        self.assertEqual(second['fetched'], 0)

        plan = ios_cocoapods.build_link_plan(lock, cache)
        self.assertEqual(len(plan['static_binaries']), 1)
        self.assertTrue(any(r.endswith('config.plist') for r in plan['resources']))

    def test_inspect_macho_handles_universal_armv7_plus_arm64(self):
        # 32-bit armv7 Mach-O slice (cputype=12) + 64-bit arm64 slice (cputype=0x0100000c)
        slice32 = struct.pack('<IIIIIII', 0xFEEDFACE, 12, 9, 6, 0, 0, 0)
        slice64 = _fake_macho64(filetype=6, platform_id=2)
        off0 = 8 + 2 * 20
        off1 = off0 + len(slice32)
        fat = (
            b'\xca\xfe\xba\xbe'
            + struct.pack('>I', 2)
            + struct.pack('>IIIII', 12, 9, off0, len(slice32), 0)
            + struct.pack('>IIIII', 0x0100000C, 0, off1, len(slice64), 0)
            + slice32
            + slice64
        )
        p = self.root / 'Tquic'
        p.write_bytes(fat)
        info = ios_cross.inspect_macho(p)
        self.assertTrue(info['universal'])
        self.assertEqual(len(info['slices']), 2)
        self.assertTrue(any(sl.get('cpu') == 'arm64' for sl in info['slices']))

    def test_scan_pod_handles_lowercase_xcframework_info_plist_and_symlink_a(self):
        pod = self.root / 'DemoPod'
        xcfw = pod / 'Demo.xcframework'
        fw = xcfw / 'ios-arm64/Demo.framework'
        fw.mkdir(parents=True)
        (fw / 'Demo').write_bytes(b'!<arch>\n')
        # Lowercase info.plist as shipped by several third-party Pods on Linux ext4
        (xcfw / 'info.plist').write_bytes(plistlib.dumps({
            'AvailableLibraries': [{
                'LibraryIdentifier': 'ios-arm64',
                'LibraryPath': 'Demo.framework',
                'SupportedArchitectures': ['arm64'],
                'SupportedPlatform': 'ios',
            }],
        }))
        real_a = self.root / 'real_libExtra.a'
        real_a.write_bytes(b'!<arch>\n')
        (pod / 'libExtra.a').symlink_to(real_a)
        art = ios_cocoapods._scan_pod_arm64_artifacts(pod)
        self.assertEqual([n for n, _ in art['static_frameworks']], ['Demo'])
        self.assertEqual(art['static_libs'], [str(real_a.resolve())])

    def test_sanitize_legacy_archive_member_localize_and_lld_flag_translation(self):
        fake_ar = self.root / 'libDup.a'
        fake_ar.write_bytes(b'!<arch>\nFAKEARCHIVE')
        cache = self.root / 'san-member-cache'
        seen = []

        def fake_run(cmd, check=False, cwd=None, stdout=None, stderr=None):
            seen.append(cmd)
            if cmd[0].endswith('llvm-ar') and cmd[1] == 'x':
                (Path(cwd) / cmd[3]).write_bytes(b'MEMBER')
            elif cmd[0].endswith('llvm-objcopy'):
                Path(cmd[-1]).write_bytes(b'LOCALIZED')

        with patch.object(ios_cross, '_find_llvm_tool', side_effect=lambda name: f'/usr/bin/{name}'), \
             patch.object(ios_cross.subprocess, 'run', side_effect=fake_run):
            res = ios_cross.sanitize_legacy_archive(
                fake_ar, cache, member_localize={'Dup.o': ['_dup_sym']},
            )
        self.assertTrue(res['sanitized'])
        self.assertTrue(any('--localize-symbol=_dup_sym' in c for c in seen))

        # Verify link_arm64_ios translates -allow_dead_duplicates -> --dead-strip-duplicates for lld
        sdk = self.root / 'iPhoneOS.sdk'
        (sdk / 'usr/lib').mkdir(parents=True)
        (sdk / 'System/Library/Frameworks').mkdir(parents=True)
        obj = self.root / 'a.o'
        obj.write_bytes(b'\x00')
        ld_cmds = []
        (sdk/'SDKSettings.json').write_text('{"Version":"18.0","CanonicalName":"iphoneos18.0"}')
        (self.root/'out_bin').write_bytes(_fake_macho64())
        with patch.object(ios_cross, '_resolve_linker', return_value=['/usr/lib/llvm-22/bin/ld64.lld']), \
             patch.object(ios_cross, '_find_clang_rt_ios', return_value=None), \
             patch.object(ios_cross.subprocess, 'run', side_effect=lambda c, check=False: ld_cmds.append(c)):
            ios_cross.link_arm64_ios([obj], sdk, self.root / 'out_bin', extra_flags=['-allow_dead_duplicates'])
        self.assertIn('--dead-strip-duplicates', ld_cmds[0])
        self.assertNotIn('-allow_dead_duplicates', ld_cmds[0])
