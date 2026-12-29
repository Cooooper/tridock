#import "TDBoarding.h"

@implementation TDBoarding
+ (NSString *)statusAt:(NSInteger)now departure:(NSInteger)departure cancelled:(BOOL)cancelled {
    if (now < 0 || departure <= 0) return @"INVALID";
    if (cancelled) return @"CANCELLED";
    NSInteger minutes = departure - now;
    if (minutes > 30) return @"SCHEDULED";
    return minutes > 10 ? @"BOARDING" : @"CLOSED";
}
@end
