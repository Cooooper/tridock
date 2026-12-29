#!/usr/bin/env bash
set -euo pipefail
cd "$WORK/ios"
export ISIM_HEADLESS=1 ISIM_DATA="$WORK/device" ISIM_TEST_TIMEOUT=100 SDL_AUDIO_DRIVER=dummy
case "$1" in
module)
    isim build -project BoardingPass.xcodeproj -target BoardingKit
    cp build/libBoardingKit.a "$OUT/"
    llvm-ar t "$OUT/libBoardingKit.a" | grep -i TDBoarding
    ;;
unit)
    timeout 180 isim test -project BoardingPass.xcodeproj -scheme BoardingPass -resultBundlePath "$OUT/results"
    ;;
app)
    isim build -project BoardingPass.xcodeproj -scheme BoardingPass
    cp -R build/BoardingPass.app "$OUT/"
    test -s "$OUT/BoardingPass.app/BoardingPass"
    timeout 90 isim run "$OUT/BoardingPass.app" --headless --script "wait 2; dump; shot $OUT/boarding.png; quit" 2>&1 | tee "$WORK/flight.log"
    grep -F 'text=BOARDING' "$WORK/flight.log"
    test -s "$OUT/boarding.png"
    ;;
*) exit 2;;
esac
