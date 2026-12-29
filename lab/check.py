"""Validate exactly the declared test cases and independently inspect app payloads."""
from pathlib import Path
from io import BytesIO
import json, sys, tarfile, re, plistlib, xml.etree.ElementTree as ET
from zipfile import ZipFile

root=Path(__file__).resolve().parent
sys.path.insert(0,str(root.parent/'scripts'))
from native_products import objects, dex_classes, verify, MACH_X86_64


def check(p,out):
    verify((out/'platform.txt').read_text().strip()=='Linux x86_64','unexpected host')
    contract=(root/'cases.json').read_bytes()
    verify(contract==(out/'contract.json').read_bytes(),'different cases')
    names=[c[0] for c in json.loads(contract)]
    for stage in ('module','unit','app'):
        verify((out/(stage+'.status')).read_text().strip()=='PASS','failed '+stage)
    if p!='harmony':
        expected=['test'+name[0].upper()+name[1:] for name in names]
        actual=[]
        for f in (out/'results').rglob('*.xml'):
            xml=ET.parse(f)
            for tag in ['error','failure','skipped']:
                verify(xml.find('.//'+tag) is None,'invalid JUnit result '+tag)
            actual.extend(c.get('name') for c in xml.iter('testcase'))
    else:
        expected=names
        actual=json.loads((out/'cases.json').read_text())
    verify(expected and sorted(expected)==sorted(actual), 'test name mismatch '+str(actual))
    if p=='android':
        with ZipFile(out/'boarding-debug.aar') as aar, ZipFile(BytesIO(aar.read('classes.jar'))) as jar:
            verify('dev/tridock/boarding/Boarding.class' in jar.namelist(),'missing AAR class')
        with ZipFile(out/'boarding.apk') as apk:
            classes={cls for name in apk.namelist() if re.fullmatch(r'classes[0-9]*\.dex',name)
                     for cls in dex_classes(apk.read(name))}
            verify({b'dev/tridock/boarding/Boarding',b'dev/tridock/pass/PassActivity'}<=classes,'missing DEX class')
    elif p=='ios':
        members=objects((out/'libBoardingKit.a').read_bytes())
        verify(any('TDBoarding' in f for f in members),'missing library member')
        app=out/'BoardingPass.app'
        code=(app/'BoardingPass').read_bytes()
        verify(code.startswith(MACH_X86_64) and b'TDBoarding' in code,'missing module in Mach-O')
        verify(plistlib.loads((app/'Info.plist').read_bytes())['CFBundleIdentifier']=='dev.tridock.BoardingPass','wrong app')
        verify((out/'boarding.png').read_bytes().startswith(b'\x89PNG'),'missing screenshot')
    elif p=='harmony':
        with tarfile.open(out/'boarding.har','r:*') as har:
            verify(har.extractfile('package/src/main/ts/Boarding.ts').read()==(root/'harmony/boarding/src/main/ts/Boarding.ts').read_bytes(),'HAR source drift')
        with ZipFile(out/'boarding.app') as package, ZipFile(BytesIO(package.read('entry-default.hap'))) as entry, ZipFile(out/'boarding.hap') as hap:
            for name in ('module.json','ets/modules.abc','resources.index'):
                verify(entry.read(name)==hap.read(name),'different nested payload '+name)
            verify(json.loads(hap.read('module.json'))['app']['bundleName']=='dev.tridock.boardingpass','wrong bundle')
            verify(b'BOARDING' in hap.read('ets/modules.abc'),'missing boarding logic')
    else:
        raise ValueError(p)
    return {'platform':p,'passed':len(actual),'revision':(out/'revision.txt').read_text().strip()}

if __name__=='__main__':
    print(json.dumps(check(sys.argv[1],Path(sys.argv[2]))))
