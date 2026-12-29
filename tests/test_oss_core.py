"""Core unit tests for open-source TriDock CLI, config, build params, plugins, and release integrity."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'scripts'))

from scripts import (
    app_cli,
    config,
    delivery,
    dist_cli,
    git_env,
    ios_cross,
    ios_project,
    ios_project_config,
    products,
    project_build,
    release_cli,
)


def _fake_macho64(filetype=2, platform_id=2):
    header = struct.pack('<IIIIIIII', 0xFEEDFACF, 0x0100000C, 0, filetype, 1, 24, 0, 0)
    cmd = struct.pack('<IIIIII', 0x32, 24, platform_id, 0x000F0000, 0x00120000, 0)
    return header + cmd


def _make_demo_xcodeproj(proj_dir: Path):
    xp = proj_dir / 'Portal.xcodeproj'
    xp.mkdir(parents=True, exist_ok=True)
    (xp / 'project.pbxproj').write_text("""// !$*UTF8*$!
{
  rootObject = R1;
  objects = {
    R1 = { isa = PBXProject; buildConfigurationList = L1; targets = (T1, T2); };
    L1 = { isa = XCConfigurationList; buildConfigurations = (C1, C2); defaultConfigurationName = Debug; };
    C1 = { isa = XCBuildConfiguration; name = Debug; buildSettings = { IPHONEOS_DEPLOYMENT_TARGET = 15.0; MARKETING_VERSION = 1.2.3; GCC_PREPROCESSOR_DEFINITIONS = ("BASE_DEF=1"); }; };
    C2 = { isa = XCBuildConfiguration; name = Release; buildSettings = { IPHONEOS_DEPLOYMENT_TARGET = 15.0; MARKETING_VERSION = 1.2.3; STRIP_INSTALLED_PRODUCT = YES; }; };
    T1 = { isa = PBXNativeTarget; name = Portal; productType = "com.apple.product-type.application"; buildConfigurationList = TL1; buildPhases = (); };
    TL1 = { isa = XCConfigurationList; buildConfigurations = (TC1, TC2); defaultConfigurationName = Debug; };
    TC1 = { isa = XCBuildConfiguration; name = Debug; buildSettings = { PRODUCT_BUNDLE_IDENTIFIER = dev.tridock.Portal; ASSETCATALOG_COMPILER_APPICON_NAME = AppIcon; GCC_PREPROCESSOR_DEFINITIONS = ("$(inherited)", "TARGET_DEF=1"); }; };
    TC2 = { isa = XCBuildConfiguration; name = Release; buildSettings = { PRODUCT_BUNDLE_IDENTIFIER = dev.tridock.Portal; ASSETCATALOG_COMPILER_APPICON_NAME = AppIcon; }; };
    T2 = { isa = PBXNativeTarget; name = WidgetExt; productType = "com.apple.product-type.app-extension"; buildConfigurationList = TL2; buildPhases = (); };
    TL2 = { isa = XCConfigurationList; buildConfigurations = (TE1, TE2); defaultConfigurationName = Debug; };
    TE1 = { isa = XCBuildConfiguration; name = Debug; buildSettings = { PRODUCT_BUNDLE_IDENTIFIER = dev.tridock.Portal.widget; }; };
    TE2 = { isa = XCBuildConfiguration; name = Release; buildSettings = { PRODUCT_BUNDLE_IDENTIFIER = dev.tridock.Portal.widget; }; };
  };
}
""")
    return xp


class OssCoreTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.base = Path(d.name)

    def test_layered_config_and_secret_rejection(self):
        home = self.base / 'home'
        proj = self.base / 'repo/sub'
        home.mkdir(parents=True)
        proj.mkdir(parents=True)
        (home / 'config.json').write_text(json.dumps({
            'version': 1, 'jobs': 2, 'mirrors': {'gh_proxy': 'https://proxy.example/'},
        }))
        (proj.parent / '.tridock.json').write_text(json.dumps({
            'version': 1, 'mirrors': {'npm': 'https://npm.example/'}, 'sdks': {'java11_home': '/opt/jdk11'},
        }))
        env = {'TRIDOCK_JOBS': '8'}
        res = config.apply_config_to_environ(home=home, cwd=proj, target_env=env)
        self.assertEqual(len(res['files']), 2)
        self.assertEqual(env['TRIDOCK_JOBS'], '8')
        self.assertEqual(env['GH_RELEASE_PROXY'], 'https://proxy.example/')
        self.assertEqual(env['TRIDOCK_NPM_REGISTRY'], 'https://npm.example/')
        self.assertEqual(env['TRIDOCK_JAVA11_HOME'], '/opt/jdk11')
        errs = config.validate_config_dict({'version': 1, 'env': {'MY_TOKEN': 'secret'}})
        self.assertTrue(errs)

    def test_git_env_uses_configurable_host(self):
        env = {'TRIDOCK_GIT_TOKEN': 'tok', 'TRIDOCK_GIT_USER': 'bot', 'TRIDOCK_GIT_HOST': 'git.example.org'}
        git_env.configure(env)
        self.assertEqual(env['GIT_CONFIG_KEY_0'], 'url.https://git.example.org/.insteadOf')
        self.assertEqual(env['GIT_CONFIG_VALUE_0'], 'git@git.example.org:')

    def test_cli_external_plugin_discovery(self):
        bin_dir = self.base / 'plugins'
        bin_dir.mkdir()
        plugin = bin_dir / 'tridock-demo'
        plugin.write_text('#!/bin/sh\necho "plugin-ok:$*"\n')
        plugin.chmod(0o755)
        env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
        out = subprocess.check_output(
            [sys.executable, '-E', '-S', str(ROOT / 'tridock'), 'demo', 'hello'],
            env=env, text=True,
        )
        self.assertEqual(out.strip(), 'plugin-ok:hello')

    def test_ios_build_settings_workspace_files_and_standard_pod(self):
        (self.base / 'Podfile').write_text("platform :ios, '15.0'\n")
        _make_demo_xcodeproj(self.base)
        res = project_build.build_ios_project(
            self.base, configuration='Debug', target='Portal', pod_mode='install',
            build_settings='ASSETCATALOG_COMPILER_APPICON_NAME=AppIconDev;GCC_PREPROCESSOR_DEFINITIONS=$(inherited) EXTRA=1',
            workspace_files={'ctx.txt': 'v=${MARKETING_VERSION}'},
            dry_run=True,
        )
        self.assertEqual(res['steps'][0]['cmd'], ['pod', 'install'])
        self.assertEqual(res['resolved_config']['app_icon'], 'AppIconDev')
        self.assertIn('-DEXTRA=1', res['resolved_config']['c_flags'])
        self.assertEqual(res['workspace_files'], {'ctx.txt': 'v=1.2.3'})
        self.assertFalse((self.base / 'ctx.txt').exists())

    def test_android_stale_jdk_override_and_module_scoping(self):
        and_dir = self.base / 'and'
        and_dir.mkdir()
        (and_dir / 'settings.gradle').write_text('rootProject.name = "demo"\n')
        (and_dir / 'gradlew').write_text('#!/bin/sh\n')
        (and_dir / 'gradle.properties').write_text(
            'org.gradle.jvmargs=-Xmx4g -XX:MaxPermSize=1024m\n'
            'org.gradle.java.home=/nonexistent/jdk-11.0.12\n'
        )
        jdk11 = self.base / 'jdk11'
        (jdk11 / 'bin').mkdir(parents=True)
        (jdk11 / 'bin/java').write_text('#!/bin/sh\n')
        with patch.dict(os.environ, {'TRIDOCK_JAVA11_HOME': str(jdk11)}, clear=False):
            res = project_build.build_android_project(
                and_dir, task='customAssembleDebug', module='app',
                gradle_properties={'flavor': 'oss'}, gradle_sys_props={'ARM64': 'true'}, dry_run=True,
            )
        self.assertEqual(res['gradle_sys_props']['org.gradle.java.home'], str(jdk11))
        self.assertIn('-Pflavor=oss', res['steps'][0]['cmd'])
        self.assertIn('-DARM64=true', res['steps'][0]['cmd'])

    def test_harmony_rc_staging_and_signed_twin_dedup(self):
        fake_home = self.base / 'hm_home'
        fake_home.mkdir()
        with project_build._staged_harmony_rc(
            fake_home, ohpm_reg='https://ohpm.example/', ohpm_args=['--all', '--strict_ssl', 'false'],
            npm_reg='https://npm.example/', dry_run=False,
        ):
            self.assertIn('strict_ssl=false', (fake_home / '.ohpm/.ohpmrc').read_text())
            self.assertIn('registry=https://npm.example/', (fake_home / '.npmrc').read_text())
        self.assertFalse((fake_home / '.ohpm/.ohpmrc').exists())
        self.assertFalse((fake_home / '.npmrc').exists())

        hm_dir = self.base / 'hm_proj'
        out_dir = hm_dir / 'entry/build/default/outputs/default'
        out_dir.mkdir(parents=True)
        (hm_dir / 'build-profile.json5').write_text('{}\n')

        def _mk_hap(p):
            with ZipFile(p, 'w') as z:
                z.writestr('module.json', json.dumps({'app': {'bundleName': 'dev.tridock.app'}, 'module': {'name': 'entry'}}))
                z.writestr('ets/modules.abc', b'PANDA\x00\x00\x00')
                z.writestr('resources.index', b'res')

        def _fake_run(cmd, cwd=None, env=None, check=True, stdout=None):
            if cmd and cmd[0] == 'hvigorw' and 'assembleHap' in cmd:
                _mk_hap(out_dir / 'entry-default-unsigned.hap')
                _mk_hap(out_dir / 'entry-default-signed.hap')
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(subprocess, 'run', side_effect=_fake_run):
            res = project_build.build_harmony_project(hm_dir, target='hap', module='entry', dry_run=False)
        self.assertEqual(len(res['artifacts']), 1)
        self.assertTrue(res['artifacts'][0].endswith('entry-default-signed.hap'))

    def test_appctl_plans_skill_links_and_standalone_tarball(self):
        # Verify skill frontmatter/meta version match & zero broken links
        skill_dir = ROOT / 'skills/tridock'
        sm = (skill_dir / 'SKILL.md').read_text(encoding='utf-8')
        my = (skill_dir / 'meta.yaml').read_text(encoding='utf-8')
        v1 = re.search(r'^version:\s*([0-9]+\.[0-9]+\.[0-9]+)', sm, re.M).group(1)
        v2 = re.search(r'^version:\s*([0-9]+\.[0-9]+\.[0-9]+)', my, re.M).group(1)
        self.assertEqual(v1, v2)
        self.assertEqual(v1, release_cli.read_package_meta()["version"])
        for page in ROOT.rglob('*.md'):
            if '.git' in page.parts:
                continue
            for ref in re.findall(r'\]\(([^)#\s]+)', page.read_text(encoding='utf-8')):
                if ':' not in ref:
                    target = (page.parent / ref).resolve()
                    self.assertTrue(target.is_relative_to(ROOT) and target.is_file(), (page, ref))

        # Verify all 3 sample appctl plans succeed without executing build tools
        cfg = ROOT / 'examples/apps.json'
        for prof, proj in (
            ('sample-ios', ROOT / 'samples/ios'),
            ('sample-android', ROOT / 'lab/android'),
            ('sample-harmony', ROOT / 'lab/harmony'),
        ):
            out = json.loads(subprocess.check_output(
                [sys.executable, '-E', '-S', str(ROOT / 'tridock'), 'appctl', 'plan',
                 '--config', str(cfg), '--profile', prof, '--project', str(proj)],
                text=True,
            ))
            self.assertEqual(out['stage'], 'plan')
            self.assertIs(out['compiled'], False)

        # Verify standalone tarball builds & audits cleanly
        manifest = release_cli.build_standalone_tarball(self.base / 'rel', root=ROOT)
        tgz = self.base / 'rel' / manifest['file']
        self.assertTrue(tgz.is_file())
        self.assertEqual(hashlib.sha256(tgz.read_bytes()).hexdigest(), manifest['sha256'])
        with tarfile.open(tgz, 'r:gz') as tf:
            self.assertEqual(release_cli.audit_pack_paths(tf.getnames()), [])

    def test_sdk_cli_linux_usb_install_and_visual_assets(self):
        # Verify brand & demo SVG assets exist and are valid XML
        for rel in ('assets/banner.svg', 'assets/demo-terminal.svg'):
            p = ROOT / rel
            self.assertTrue(p.is_file(), rel)
            self.assertIn('<svg', p.read_text(encoding='utf-8'))

        # Verify top-level tridock sdk --help
        help_out = subprocess.check_output(
            [sys.executable, '-E', '-S', str(ROOT / 'tridock'), 'sdk', '--help'],
            text=True,
        )
        self.assertIn('tridock sdk inspect', help_out)
        self.assertIn('tridock sdk pack', help_out)

        # Verify Linux USB iPhone install fallback via pymobiledevice3
        ipa = self.base / 'demo.ipa'
        ipa.write_bytes(b'PK\x03\x04')
        rec = {'identity': 'dev.tridock.app', 'versionName': '1.0.0', 'versionCode': '42'}
        calls = []

        def fake_which(name):
            return '/usr/bin/pymobiledevice3' if name == 'pymobiledevice3' else None

        def fake_run(cmd, timeout=None, capture_output=True, text=True):
            calls.append(list(cmd))
            if 'list' in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({'dev.tridock.app': {'CFBundleShortVersionString': '1.0.0', 'CFBundleVersion': '42'}}), stderr=''
                )
            return subprocess.CompletedProcess(cmd, 0, stdout='ok', stderr='')

        with patch.object(dist_cli.shutil, 'which', side_effect=fake_which), \
                patch.object(dist_cli.subprocess, 'run', side_effect=fake_run):
            dist_cli.install(ipa, '00008130-001A', rec, self.base)
        self.assertEqual(calls[0][:3], ['pymobiledevice3', 'apps', 'install'])
        self.assertEqual(calls[1][:3], ['pymobiledevice3', 'apps', 'list'])


    def test_workspace_template_validation_and_restoration_after_hook(self):
        for value in ('-----BEGIN ' + 'PRIVATE KEY-----', 'a' * 65537):
            with self.assertRaises(ValueError):
                project_build.render_workspace_files({'flag': '${INPUT}'}, {'INPUT': value})
        with self.assertRaises(ValueError):
            project_build.render_workspace_files({'flag': '${TRIDOCK_GIT_TOKEN}'}, {})
        with self.assertRaises(ValueError):
            project_build.validate_pre_build_scripts([['python3', '-c', 'pass']])
        external = self.base / 'external'
        flag = self.base / 'flag'
        external.write_text('untouched')
        flag.write_text('original')
        with project_build.staged_workspace_files(self.base, {'flag': 'temporary'}):
            flag.unlink()
            flag.symlink_to(external)
        self.assertEqual(flag.read_text(), 'original')
        self.assertEqual(external.read_text(), 'untouched')
        self.assertFalse(flag.is_symlink())

    def test_fetch_rejects_stale_output_and_unpinned_http(self):
        import io
        cfg = {'script_url': 'https://example.invalid/fetch.py', 'expected_output': 'abc.sql'}
        (self.base / 'abc.sql').write_bytes(b'old')
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'pass')):
            with self.assertRaisesRegex(RuntimeError, 'did not refresh'):
                project_build.run_pre_build_fetch(self.base, cfg, dict(os.environ, ENABLE_INNER='true'))
        with self.assertRaisesRegex(ValueError, 'script_sha256'):
            project_build.validate_pre_build_fetch(dict(cfg, script_url='http://example.invalid/fetch.py'))

    def test_old_outputs_survive_failed_repackage(self):
        import shutil
        (self.base / 'settings.gradle').touch()
        (self.base / 'build-profile.json5').touch()
        for android, name in [(True, 'app/build/outputs/apk/debug/app-debug.apk'),
                              (False, 'entry/build/default/outputs/default/demo.hap')]:
            path = self.base / name
            path.parent.mkdir(parents=True)
            path.write_bytes(b'old')
            def fail(cmd, *args, **kwargs):
                if 'install' in cmd:
                    return {}
                self.assertFalse(path.exists())
                shutil.rmtree(path.parent)
                raise RuntimeError('build failed')
            with patch.object(project_build, '_run_or_plan', side_effect=fail):
                with self.assertRaisesRegex(RuntimeError, 'build failed'):
                    if android:
                        project_build.build_android_project(self.base, env={'TRIDOCK_GRADLE_RERUN': '0'})
                    else:
                        project_build.build_harmony_project(self.base, target='hap')
            self.assertEqual(path.read_bytes(), b'old')

    def test_bundle_task_collects_only_validated_aab_and_checks_package(self):
        from zipfile import ZipFile
        (self.base / 'settings.gradle').touch()
        bundle = self.base / 'app/build/outputs/bundle/release/app-release.aab'
        def gradle(*args, **kwargs):
            bundle.parent.mkdir(parents=True)
            bundle.with_suffix('.apk').touch()
            with ZipFile(bundle, 'w') as z:
                z.writestr('BundleConfig.pb', b'config')
                z.writestr('base/manifest/AndroidManifest.xml', b'manifest')
            return {}
        with patch.object(project_build, '_run_or_plan', side_effect=gradle), \
             patch.object(subprocess, 'run') as validate, \
             patch.object(subprocess, 'check_output', return_value='demo.app') as dump:
            result = project_build.build_android_project(self.base, task=':app:bundleRelease')
            self.assertEqual(result['artifacts'], [str(bundle.resolve())])
            self.assertIn('validate', validate.call_args.args[0])
            self.assertIn('--xpath=/manifest/@package', dump.call_args.args[0])
            with self.assertRaisesRegex(ValueError, 'identity'):
                app_cli.inspect_product(dict(platform='android', identity='wrong.app'), bundle)

    def test_cli_home_is_configurable_until_explicitly_set(self):
        (self.base / '.tridock.json').write_text('{"home": "my-tools"}')
        plugin = self.base / 'tridock-print-home'
        plugin.write_text('#!/bin/sh\necho "$TRIDOCK_HOME"\n')
        plugin.chmod(0o755)
        env = {'PATH': str(self.base) + os.pathsep + os.environ['PATH'], 'HOME': str(self.base)}
        for selected in [None, 'explicit']:
            if selected:
                env['TRIDOCK_HOME'] = selected
            value = subprocess.check_output([sys.executable, '-E', '-S', ROOT / 'tridock', 'print-home'],
                                            text=True, cwd=self.base, env=env).strip()
            self.assertEqual(value, selected or str(self.base.resolve() / 'my-tools'))

    def test_linux_installer_verifies_identity_and_both_versions_together(self):
        import plistlib
        ipa = self.base / 'app.ipa'
        rec = dict(identity='dev.tridock.app', versionName='2.1', versionCode='42')
        entry = dict(CFBundleIdentifier=rec['identity'], CFBundleShortVersionString='2.1', CFBundleVersion='42')
        for legacy in [False, True]:
            help_text = '-l, --list-apps' if legacy else 'list --xml'
            def invoke(cmd, **kwargs):
                out = help_text if '--help' in cmd else plistlib.dumps(entries).decode()
                return subprocess.CompletedProcess(cmd, 0, stdout=out)
            with patch.object(dist_cli.sys, 'platform', 'linux'), \
                 patch.object(dist_cli.shutil, 'which', side_effect=lambda n: n if n in ('xcrun', 'ideviceinstaller') else None), \
                 patch.object(dist_cli.subprocess, 'run', side_effect=invoke) as run:
                entries = [dict(entry, CFBundleVersion='43'), dict(entry, CFBundleIdentifier=rec['identity']+'.beta')]
                with self.assertRaisesRegex(ValueError, 'version mismatch'):
                    dist_cli.install(ipa, 'unit-device', rec, self.base)
                entries = [entry]
                dist_cli.install(ipa, 'unit-device', rec, self.base)
                self.assertEqual(run.call_args_list[-2].args[0][3], '-i' if legacy else 'install')
                self.assertIn('xml' if legacy else '--xml', run.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
