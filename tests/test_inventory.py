import plistlib
import tempfile
from pathlib import Path
import unittest
from scripts.pod_inventory import scan


class InventoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.lock = self.cache/'Podfile.lock'
        self.lock.write_text('PODS:\n  - Demo/Core (1.2.3)\nDEPENDENCIES:\n  - Demo\nSPEC CHECKSUMS:\n  Demo: '+'1'*40+'\n')
        self.release = self.cache/'Demo/1.2.3-11111'
        self.release.mkdir(parents=True)
        self.arm = bytes.fromhex('cffaedfe0c000001')
        self.x86 = bytes.fromhex('cffaedfe07000001')

    def status(self):
        return scan(self.lock, self.cache)['pods']['Demo']['status']

    def test_version_drift_and_invalid_header(self):
        self.assertEqual(self.status(), 'no_binary')
        lib = self.release/'libDemo.a'
        lib.write_bytes(b'bad')
        self.assertEqual(self.status(), 'unidentified')
        lib.write_bytes(self.arm)
        self.assertEqual(self.status(), 'missing')
        self.release.rename(self.release.with_name('1.2.3-22222'))
        self.assertEqual(self.status(), 'uncached')

    def test_select_simulator_slice(self):
        xc = self.release/'Demo.xcframework'
        slices = []
        for key,data in [('device',self.arm),('sim',self.x86)]:
            folder = xc/key/'Demo.framework'
            folder.mkdir(parents=True)
            (folder/'Demo').write_bytes(data)
            slices.append(dict(LibraryIdentifier=key, SupportedPlatform='ios'))
        self.assertEqual(self.status(), 'unidentified')
        info=xc/'Info.plist'
        info.write_bytes(plistlib.dumps(dict(AvailableLibraries=slices)))
        self.assertEqual(self.status(), 'no_simulator_variant')
        slices[-1]['SupportedPlatformVariant']='simulator'
        info.write_bytes(plistlib.dumps(dict(AvailableLibraries=slices)))
        self.assertEqual(self.status(), 'present')

        # Device variant selects the ios-arm64 slice
        dev = scan(self.lock, self.cache, cpu='arm64', variant='device')
        self.assertEqual(dev['pods']['Demo']['status'], 'present')

    def test_detect_llvm_bitcode_and_swift_assets(self):
        # Construct an ar archive containing an LLVM bitcode wrapper member
        body = b'\xde\xc0\x17\x0b' + b'\x00' * 16
        hdr = f'{"demo.o":<16}{"0":<12}{"0":<6}{"0":<6}{"100644":<8}{len(body):<10}`\n'.encode()
        (self.release / 'libDemo.a').write_bytes(b'!<arch>\n' + hdr + body)
        (self.release / 'Demo.swiftinterface').write_text('// swift-interface-format-version: 1.0\n')
        report = scan(self.lock, self.cache, cpu='arm64', variant='device')
        self.assertEqual(report['pods']['Demo']['status'], 'llvm_bitcode')
        self.assertEqual(report['assets']['llvm_bitcode_pods'], 1)
        self.assertEqual(report['assets']['swiftinterface'], 1)
