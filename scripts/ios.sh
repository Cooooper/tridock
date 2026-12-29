#!/usr/bin/env bash
set -euo pipefail
src="$PWD/samples/ios"
export ISIM_HEADLESS=1 ISIM_DATA="$WORK/device" ISIM_TEST_TIMEOUT=100
cd "$WORK"
case "$1" in
module)
  cp -R "$src" project
  cd project
  isim build -project Portal.xcodeproj -target Fare
  cp build/libFare.a "$OUT/"
  llvm-ar t "$OUT/libFare.a" | grep -i fare
  ;;
test)
  cd project
  timeout 180 isim test -project Portal.xcodeproj -scheme Portal -resultBundlePath "$OUT/results"
  ;;
app)
  cd project
  isim build -project Portal.xcodeproj -scheme Portal
  cp -R build/Portal.app "$OUT/"
  test -s "$OUT/Portal.app/Portal"
  ;;
smoke)
  timeout 90 isim run "$OUT/Portal.app" --headless --script "wait 2; dump; shot $OUT/portal.png; quit" 2>&1 | tee "$WORK/launch.log"
  grep -F 'TriDock | Due 16500 cents' "$WORK/launch.log"
  test -s "$OUT/portal.png"
  ;;
*) exit 2;;
esac
