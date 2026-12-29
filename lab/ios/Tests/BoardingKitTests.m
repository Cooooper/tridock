#import <XCTest/XCTest.h>
#import "TDBoarding.h"

@interface BoardingKitTests : XCTestCase
@end
@implementation BoardingKitTests
- (void)testInvalidClock {
    XCTAssertEqualObjects([TDBoarding statusAt:-1 departure:100 cancelled:NO], @"INVALID");
}
- (void)testInvalidFlight {
    XCTAssertEqualObjects([TDBoarding statusAt:0 departure:0 cancelled:NO], @"INVALID");
}
- (void)testCancelled {
    XCTAssertEqualObjects([TDBoarding statusAt:85 departure:100 cancelled:YES], @"CANCELLED");
}
- (void)testScheduled {
    XCTAssertEqualObjects([TDBoarding statusAt:69 departure:100 cancelled:NO], @"SCHEDULED");
}
- (void)testOpenBoundary {
    XCTAssertEqualObjects([TDBoarding statusAt:70 departure:100 cancelled:NO], @"BOARDING");
}
- (void)testBoarding {
    XCTAssertEqualObjects([TDBoarding statusAt:80 departure:100 cancelled:NO], @"BOARDING");
}
- (void)testLastCall {
    XCTAssertEqualObjects([TDBoarding statusAt:89 departure:100 cancelled:NO], @"BOARDING");
}
- (void)testCloseBoundary {
    XCTAssertEqualObjects([TDBoarding statusAt:90 departure:100 cancelled:NO], @"CLOSED");
}
- (void)testDeparted {
    XCTAssertEqualObjects([TDBoarding statusAt:101 departure:100 cancelled:NO], @"CLOSED");
}
- (void)testCancelAfterClose {
    XCTAssertEqualObjects([TDBoarding statusAt:98 departure:100 cancelled:YES], @"CANCELLED");
}
@end
