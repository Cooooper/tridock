#import "TDFare.h"
#include <stdlib.h>
int main(int argc, char **argv) {
    if (argc != 3) return 2;
    @autoreleasepool {
        printf("%ld\n", (long)[TDFare due:atol(argv[1]) coupon:atol(argv[2])]);
    }
    return 0;
}
