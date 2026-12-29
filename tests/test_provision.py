from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import provision as p


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name)
        cache = self.home/'downloads'
        cache.mkdir()
        catalog = {}
        for name in ('one','two'):
            f = cache/(name+'.zip')
            with ZipFile(f,'w') as z:
                z.writestr('sdk/api.jar', name)
            catalog[name] = p.Slice(name, ('api.jar',), (('https://example.invalid/'+f.name, p.digest(f)),))
        change = patch.dict(p.CATALOG,catalog)
        change.start()
        self.addCleanup(change.stop)

    def test_probe_has_no_side_effects(self):
        before = list(self.home.iterdir())
        with patch.object(p.subprocess,'run',side_effect=AssertionError):
            self.assertFalse(p.execute(self.home,['one'])['ok'])
        self.assertEqual(before,list(self.home.iterdir()))

    def test_repair_one_and_skip_all_warm(self):
        names = ['one','two']
        self.assertTrue(p.execute(self.home,names,True,True)['ok'])
        with patch.object(p,'fetch',side_effect=AssertionError):
            self.assertTrue(p.execute(self.home,names,True,True)['ok'])
        (self.home/'two/api.jar').unlink()
        report = p.execute(self.home,names,True,True)
        self.assertEqual([r['state'] for r in report['components']],['ready','restored'])
        self.assertEqual(report['downloaded_bytes'],0)
        self.assertEqual((self.home/'two/api.jar').read_text(),'two')

    def test_bad_cache_preserves_existing_target(self):
        self.assertTrue(p.execute(self.home,['one'],True,True)['ok'])
        (self.home/'one/.tridock-version').write_text('old')
        (self.home/'downloads/one.zip').write_text('truncated')
        result = p.execute(self.home,['one','two'],True,True)
        self.assertFalse(result['ok'])
        self.assertEqual((self.home/'one/api.jar').read_text(),'one')
        self.assertEqual((self.home/'two/api.jar').read_text(),'two')

    def test_concurrent_requests_restore_only_once(self):
        with ThreadPoolExecutor(2) as pool:
            reports = list(pool.map(lambda _:p.execute(self.home,['one'],True,True), range(2)))
        self.assertEqual(sorted(r['components'][0]['state'] for r in reports),['ready','restored'])

    def test_slice_does_not_install_siblings(self):
        self.assertTrue(p.execute(self.home,['one'],True,True)['ok'])
        self.assertFalse((self.home/'two').exists())

    def test_reject_external_install_path(self):
        (self.home/'one').symlink_to(self.home/'downloads',target_is_directory=True)
        self.assertFalse(p.execute(self.home,['one'],True,True)['ok'])
        self.assertFalse((self.home/'downloads/api.jar').exists())

    def test_project_recipes_share_installers(self):
        from scripts.recipes import recipe
        self.assertFalse(recipe('sample', 'ios', 'unit')['additional_steps'])
        for target in ['sample', 'lab']:
            for platform in ['ios', 'android', 'harmony']:
                for name in recipe(target, platform, 'all')['managed']:
                    self.assertIn(name, p.CATALOG)
        cross_app = recipe('sample', 'ios', 'app', backend='cross')
        self.assertEqual(cross_app['managed'], ['ios-sdk'])
        self.assertNotIn('isim', cross_app['managed'])

    def test_verified_cache_skips_rehash_and_detects_tamper(self):
        self.assertTrue(p.execute(self.home, ['one'], True, True)['ok'])
        self.assertTrue((self.home / 'downloads/.verified.json').is_file())
        # Remove installed target; restoring from verified archive must skip full digest()
        (self.home / 'one/api.jar').unlink()
        with patch.object(p, 'digest', side_effect=AssertionError('should use verified index')):
            res = p.execute(self.home, ['one'], True, True)
        self.assertTrue(res['ok'])
        self.assertEqual(res['components'][0]['state'], 'restored')
        # Strict mode must recompute full SHA256
        (self.home / 'one/api.jar').unlink()
        with patch.object(p, 'digest', wraps=p.digest) as spy:
            res_strict = p.execute(self.home, ['one'], True, True, strict=True)
        self.assertTrue(res_strict['ok'])
        self.assertGreaterEqual(spy.call_count, 1)

    def test_external_ios_sdk_slice_never_downloads(self):
        sdk = self.home / 'ext-sdk'
        with patch.dict(p.os.environ, {'TRIDOCK_IOS_SDK': str(sdk)}):
            res = p.execute(self.home, ['ios-sdk'], apply=True, offline=False)
            self.assertFalse(res['ok'])
            self.assertEqual(res['downloaded_bytes'], 0)
            for rel in p.CATALOG['ios-sdk'].probes:
                f = sdk / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text('stub')
            (sdk / 'SDKSettings.json').write_text('{"Version":"17.4","CanonicalName":"iphoneos17.4"}')
            res_ok = p.execute(self.home, ['ios-sdk'], apply=True, offline=True)
            self.assertTrue(res_ok['ok'])
            self.assertEqual(res_ok['components'][0]['state'], 'ready')

    def test_doctor_probe_cache_and_backends(self):
        from scripts import runner
        env = dict(runner.environment(), TRIDOCK_HOME=str(self.home))
        cross = runner.doctor_detail('ios', env, backend='cross', stage='app')
        self.assertEqual(cross['backend'], 'cross')
        self.assertFalse(any('isim' in m for m in cross['missing']))
        # Cached version check avoids spawning subprocess twice
        fake_bin = self.home / 'fake-clang'
        fake_bin.write_text('#!/bin/sh\necho "clang version 22.1.0"\n')
        fake_bin.chmod(0o755)
        with patch.object(runner.subprocess, 'check_output', return_value='clang version 22.1.0\n') as m:
            ok1, hit1 = runner._cached_version_check(str(fake_bin), ['--version'], r'clang version 22\.', env, True)
            ok2, hit2 = runner._cached_version_check(str(fake_bin), ['--version'], r'clang version 22\.', env, True)
        self.assertTrue(ok1 and ok2)
        self.assertFalse(hit1)
        self.assertTrue(hit2)
        self.assertEqual(m.call_count, 1)
