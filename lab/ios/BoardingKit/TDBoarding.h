#import <Foundation/Foundation.h>

@interface TDBoarding : NSObject
+ (NSString *)statusAt:(NSInteger)now departure:(NSInteger)departure cancelled:(BOOL)cancelled;
@end
