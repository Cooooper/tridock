#import <XCTest/XCTest.h>
#import "TDFare.h"

@interface FareTests : XCTestCase
@end
@implementation FareTests
- (void)testDiscount { XCTAssertEqual([TDFare due:18000 coupon:1500], 16500); }
- (void)testFloor { XCTAssertEqual([TDFare due:100 coupon:200], 0); }
- (void)testZero { XCTAssertEqual([TDFare due:0 coupon:0], 0); }
- (void)testInvalid { XCTAssertEqual([TDFare due:1 coupon:-1], -1); }
@end
