#import "TDFare.h"

@implementation TDFare
+ (NSInteger)due:(NSInteger)price coupon:(NSInteger)coupon {
    if (price < 0 || coupon < 0) return -1;
    return price > coupon ? price - coupon : 0;
}
@end
