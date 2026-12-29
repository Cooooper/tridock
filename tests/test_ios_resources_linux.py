import base64
import hashlib
import json
import os
from pathlib import Path
import plistlib
import struct
import tempfile
import unittest
from unittest.mock import patch

from scripts import darwin_shims, ios_metal as metal, ios_storyboard, signing


class LinuxInputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_pinned_archive_rejects_tampering_without_fallback(self):
        original = self.root/'origin'
        original.write_bytes(b'different')
        digest = hashlib.sha256(b'approved').hexdigest()
        cache = self.root/digest
        cache.write_bytes(b'approved')
        lock = self.root/'lock'
        lock.write_text(json.dumps([dict(name='lib',url=original.as_uri(),size=8,sha256=digest)]))
        target = self.root/'result'
        sheet = self.root/'sheet'
        sheet.write_text(json.dumps(dict(data=[dict(url=original.as_uri(),path=str(target))])))
        with patch.dict(os.environ, TRIDOCK_POD_ARCHIVES=str(self.root), TRIDOCK_POD_ARCHIVE_MANIFEST=str(lock)):
            self.assertEqual(darwin_shims.run_archive_downloader([str(sheet)]),0)
            self.assertEqual(target.read_bytes(),b'approved')
            cache.write_bytes(b'altered!')
            with self.assertRaisesRegex(ValueError,'failed verification'):
                darwin_shims.run_archive_downloader([str(sheet)])
            self.assertEqual(target.read_bytes(),b'approved')

    def test_air_round_trip_and_drift(self):
        src = self.root/'a.metal'
        src.write_text('#include <metal_stdlib>\nvertex float4 test() { return float4(0); }')
        air = bytes.fromhex('dec0170b')+bytes(16)+b'BC\xc0\xdeair64_v24-apple-ios13.0.0'
        row = [b'test\0',b'\0',struct.pack('<4H',2,4,2,4),struct.pack('<I',8)+b'ENDT',air]
        key = metal._key(src,'13.0','27.3')
        entry = self.root/(key['sha256']+'.json')
        entry.write_text(json.dumps(dict(input=key,origin='test',objects=[[base64.b64encode(e).decode() for e in row]])))
        lock = self.root/'lock'
        lock.write_text(json.dumps({entry.name:metal._sha(entry.read_bytes())}))
        output = self.root/'result'
        def link(sdk='27.3'):
            return metal.link_cached(self.root,lock,src,'13.0',sdk,output)
        self.assertEqual(link()['entry_points'],{'test':0})
        raw = output.read_bytes()
        self.assertEqual(metal._functions(raw,'13.0')[0][0],tuple(row))
        with self.assertRaisesRegex(ValueError,'digest mismatch'):
            metal._functions(raw[:-1]+b'x','13.0')
        with self.assertRaisesRegex(ValueError,'parameters'):
            link('26.0')
        entry.write_bytes(entry.read_bytes()+b' ')
        with self.assertRaisesRegex(ValueError,'untrusted'):
            link()
        src.write_text(src.read_text()+'\n')
        with self.assertRaisesRegex(ValueError,'no approved'):
            link()

    def test_launch_archive(self):
        source, dest = self.root/'a.storyboard', self.root/'a.storyboardc'
        view = '<rect key="frame" x="0" y="0" width="320" height="640"/><autoresizingMask key="autoresizingMask"/>'
        xml = f'''<document launchScreen="YES" targetRuntime="iOS.CocoaTouch" useAutolayout="YES"
          useTraitCollections="YES" initialViewController="VC"><scenes><scene><objects>
          <viewController id="VC"><layoutGuides><viewControllerLayoutGuide type="top"/>
          <viewControllerLayoutGuide type="bottom"/></layoutGuides>
          <view key="view" contentMode="scaleToFill" id="V">{view}<subviews>
          <imageView image="splash" clipsSubviews="YES" userInteractionEnabled="NO" contentMode="center"
          fixedFrame="YES" translatesAutoresizingMaskIntoConstraints="NO" horizontalHuggingPriority="251"
          verticalHuggingPriority="251">{view}</imageView></subviews>
          <color key="backgroundColor" customColorSpace="sRGB" colorSpace="custom" red="1" green="0.5"
          blue="0" alpha="1"/></view></viewController><placeholder placeholderIdentifier="IBFirstResponder"/>
          </objects></scene></scenes><resources><image name="splash"/></resources></document>'''
        source.write_text(xml)
        ios_storyboard.compile_launch_screen(source,dest)
        self.assertEqual(plistlib.loads((dest/'Info.plist').read_bytes())['UIStoryboardDesignatedEntryPointIdentifier'],
                         'UIViewController-VC')
        for name,token in [('UIViewController-VC',b'VC-view-V'),('VC-view-V',b'splash')]:
            data = (dest/(name+'.nib')).read_bytes()
            self.assertTrue(data.startswith(b'NIBArchive'))
            self.assertIn(token,data)
        for before,after in [('</view>','<label/></view>'),('id="V"','id="../X"'),('320','nan'),('splash" clips','missing" clips')]:
            source.write_text(xml.replace(before,after))
            with self.assertRaises(ValueError):
                ios_storyboard.compile_launch_screen(source,self.root/'invalid')

    def test_profile_scalar_grant_only_applies_to_domains(self):
        key = 'com.apple.developer.associated-domains'
        profile = dict(TeamIdentifier=['TEAM'],Entitlements={'application-identifier':'TEAM.*',key:'*','other':'*'})
        path = self.root/'grants'
        path.write_bytes(plistlib.dumps({key:['applinks:example.org']}))
        self.assertEqual(signing.entitlements(profile,'app',path)[key],['applinks:example.org'])
        for invalid in [{key:'*'},{key:['bad:entry']},{key:['applinks:']},{'other':['anything']}]:
            path.write_bytes(plistlib.dumps(invalid))
            with self.assertRaises(ValueError):
                signing.entitlements(profile,'app',path)

    def test_apple_hash_agility_requires_both_signer_attributes(self):
        oid = bytes.fromhex('2a864886f7636409')
        digest = hashlib.sha256(b'CodeDirectory').digest()
        def attrs(legacy,modern):
            plist = plistlib.dumps(dict(cdhashes=legacy),fmt=plistlib.FMT_BINARY)
            return {oid+b'\1':bytes([4,len(plist)])+plist,oid+b'\2':bytes.fromhex('302d06096086480165030402010420')+modern}
        hashes = [digest[:20]]
        signing.check_hash_attributes(attrs(hashes,digest),digest)
        for bad in [attrs(hashes,hashlib.sha256(b'').digest()),attrs(hashes*2,digest),{}]:
            with self.assertRaises(ValueError):
                signing.check_hash_attributes(bad,digest)
