"""Generate native XCTest/JUnit cases from the shared, independent expected values."""
from pathlib import Path
import sys,re,json
root=Path(__file__).resolve().parent
cases=json.loads((root/'cases.json').read_text())
objc=['#import <XCTest/XCTest.h>', '#import "TDBoarding.h"', '',
      '@interface BoardingKitTests : XCTestCase', '@end', '@implementation BoardingKitTests']
java=['package dev.tridock.boarding;', '', 'import org.junit.Test;', 'import static org.junit.Assert.assertEquals;',
      '', 'public class BoardingTest {']
assert cases and len({c[0] for c in cases})==len(cases)
for name,now,depart,cancel,expected in cases:
    assert re.fullmatch('[a-zA-Z]+',name) and re.fullmatch('[A-Z]+',expected)
    assert type(now)==type(depart)==int and cancel in (0,1)
    test='test'+name[0].upper()+name[1:]
    objc.extend(['- (void)'+test+' {',
        f'    XCTAssertEqualObjects([TDBoarding statusAt:{now} departure:{depart} cancelled:{"YES" if cancel else "NO"}], @"{expected}");','}'])
    java.extend(['    @Test public void '+test+'() {',
        f'        assertEquals("{expected}", Boarding.status({now}, {depart}, {"true" if cancel else "false"}));','    }'])
for file,lines in [(root/'ios/Tests/BoardingKitTests.m',objc+['@end']),
                   (root/'android/boarding/src/test/java/dev/tridock/boarding/BoardingTest.java',java+['}'])]:
    text='\n'.join(lines)+'\n'
    if '--check' in sys.argv:
        if file.read_text()!=text: raise SystemExit('regenerate '+str(file))
    else:
        file.write_text(text)
