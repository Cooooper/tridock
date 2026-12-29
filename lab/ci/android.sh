#!/usr/bin/env bash
set -euo pipefail
cd "$WORK/android"
export ANDROID_HOME="$TRIDOCK_HOME/android" ANDROID_SDK_ROOT="$TRIDOCK_HOME/android"
if [[ $1 == module ]]; then
export TRIDOCK_GRADLE_MIRROR="${TRIDOCK_GRADLE_MIRROR:-}"
bash "$KIT/setup.sh" android-gradle7 --report "$OUT/setup.json"
echo "sdk.dir=$ANDROID_HOME" >local.properties
cat > "$WORK/mirrors.gradle" <<'GRADLE'
allprojects {
    def mirrors = { repos ->
        repos.google()
        repos.mavenCentral()
    }
    mirrors(buildscript.repositories)
    mirrors(repositories)
}
GRADLE
fi
gradle=("$TRIDOCK_HOME/gradle-7.6.4/bin/gradle" --no-daemon --max-workers=3 -I "$WORK/mirrors.gradle")
case "$1" in
module)
    "${gradle[@]}" :boarding:assembleDebug
    cp boarding/build/outputs/aar/boarding-debug.aar "$OUT/"
    ;;
unit)
    "${gradle[@]}" :boarding:testDebugUnitTest
    mkdir -p "$OUT/results"
    cp boarding/build/test-results/testDebugUnitTest/*.xml "$OUT/results/"
    ;;
app)
    "${gradle[@]}" -PbuiltAar="$OUT/boarding-debug.aar" :app:assembleDebug
    apk=app/build/outputs/apk/debug/app-debug-unsigned.apk
    cp "$apk" "$OUT/boarding.apk"
    bt="$ANDROID_HOME/build-tools/30.0.3"
    "$bt/zipalign" -c 4 "$apk"
    "$bt/aapt" dump badging "$apk" > "$WORK/manifest"
    grep "package: name='dev.tridock.pass'" "$WORK/manifest"
    grep "launchable-activity: name='dev.tridock.pass.PassActivity'" "$WORK/manifest"
    ;;
*) exit 2;;
esac
