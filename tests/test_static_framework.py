import plistlib
from pathlib import Path
import tempfile
import unittest
from scripts import ios_project as ios


class StaticFrameworkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bundle = self.root/'Example.framework'
        self.cfg = dict(defines_module=True, module_map='', module_name='Example', info_plist='Info.plist',
                        bundle_id='example.kit', current_project_version='2', marketing_version='1',
                        deployment_target='15.0')
        (self.root/'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier='$(PRODUCT_BUNDLE_IDENTIFIER)')))

    def test_staging_preserves_import_identity_then_exports_standalone_files(self):
        headers = []
        for label, attr in [('Example',['Public']), ('Hidden',['Private']), ('Local',[])]:
            path = self.root/(label+'.h')
            path.write_text(label)
            headers.append((path,attr))
        ios.framework_headers(self.bundle,headers)
        header = self.bundle/'Headers/Example.h'
        self.assertTrue(header.samefile(self.root/'Example.h'))
        assets = self.root/'Assets'
        assets.mkdir()
        (assets/'a').write_bytes(b'abc')
        report = ios.finish_framework(self.bundle,self.root,self.cfg,{'a':dict(
            action='framework-resources',directory='Assets',output=str(assets))})
        self.assertFalse(header.is_symlink())
        self.assertEqual(header.read_text(),'Example')
        self.assertIn('PrivateHeaders/Hidden.h', report)
        self.assertIn('Assets/a', report)
        self.assertNotIn('Headers/Local.h', report)
        self.assertIn('umbrella header "Example.h"',(self.bundle/'Modules/module.modulemap').read_text())
        self.assertEqual(plistlib.loads((self.bundle/'Info.plist').read_bytes())['CFBundlePackageType'],'FMWK')

    def test_duplicate_headers_are_ambiguous(self):
        h = self.root/'Example.h'
        h.touch()
        with self.assertRaisesRegex(ValueError,'Ambiguous'):
            ios.framework_headers(self.bundle,[(h,['Public']),(h,['Private'])])

    def test_no_umbrella_fails(self):
        ios.framework_headers(self.bundle,[])
        with self.assertRaisesRegex(ValueError,'umbrella'):
            ios.finish_framework(self.bundle,self.root,self.cfg,{})
