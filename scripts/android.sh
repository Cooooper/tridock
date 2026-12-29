#!/usr/bin/env bash
set -euo pipefail
src="$PWD/samples/android"
bt="$ANDROID_HOME/build-tools/35.0.0"
sdk="$ANDROID_HOME/platforms/android-35/android.jar"
cd "$WORK"
case "$1" in
module)
  mkdir classes
  javac --release 8 -d classes "$src/core/Fare.java"
  jar cf classes.jar -C classes .
  zip -q "$OUT/fare.aar" classes.jar -j "$src/core/AndroidManifest.xml"
  ;;
test)
  unzip -p "$OUT/fare.aar" classes.jar > test-input.jar
  javac --release 8 -cp test-input.jar -d tests "$src/tests/FareTests.java"
  java -cp tests:test-input.jar FareTests
  ;;
app)
  unzip -p "$OUT/fare.aar" classes.jar > input.jar
  mkdir dex
  javac --release 8 -cp "input.jar:$sdk" -d app "$src/app/Portal.java"
  jar cf portal.jar -C app .
  "$bt/d8" --lib "$sdk" --min-api 24 --output dex input.jar portal.jar
  "$bt/aapt2" link -I "$sdk" --manifest "$src/app/AndroidManifest.xml" -o unsigned.apk
  zip -qj unsigned.apk dex/classes.dex
  "$bt/zipalign" -f 4 unsigned.apk aligned.apk
  cp aligned.apk "$OUT/portal.apk"
  "$bt/aapt2" dump badging "$OUT/portal.apk" | grep "^launchable-activity: name='dev.tridock.portal.Portal'"
  ;;
*) exit 2;;
esac
