#import <UIKit/UIKit.h>
#import "TDBoarding.h"

@interface Delegate : UIResponder <UIApplicationDelegate>
@property (strong, nonatomic) UIWindow *window;
@end

@implementation Delegate
- (BOOL)application:(UIApplication *)app didFinishLaunchingWithOptions:(NSDictionary *)options {
    self.window = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
    UIViewController *screen = [UIViewController new];
    UIView *view = screen.view;
    view.backgroundColor = [UIColor colorWithRed:0.055 green:0.11 blue:0.22 alpha:1];
    CGFloat width = UIScreen.mainScreen.bounds.size.width;
    NSString *status = [TDBoarding statusAt:80 departure:100 cancelled:NO];
    NSArray *lines = @[@"TRIDOCK    /    TD 218", @"HGH    →    HKG", @"GATE   A12       SEAT   8F", status];
    CGFloat sizes[] = {15, 35, 16, 23};
    for (NSInteger i=0; i<4; ++i) {
        UILabel *label = [[UILabel alloc] initWithFrame:CGRectMake(24, 195+i*75, width-48, 75)];
        label.text = lines[i];
        label.font = [UIFont boldSystemFontOfSize:sizes[i]];
        label.textAlignment = NSTextAlignmentCenter;
        label.textColor = i == 3 ? UIColor.blackColor : UIColor.whiteColor;
        if (i == 3) label.backgroundColor = [UIColor colorWithRed:1 green:0.78 blue:0.23 alpha:1];
        [view addSubview:label];
    }
    self.window.rootViewController = screen;
    [self.window makeKeyAndVisible];
    return YES;
}
@end

int main(int argc, char **argv) {
    @autoreleasepool { return UIApplicationMain(argc, argv, nil, NSStringFromClass(Delegate.class)); }
}
