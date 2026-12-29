# BoardingPass Three-Platform Lab

Minimal multi-module verification harness for Android, HarmonyOS, and iOS under Linux.

- `lab/android`: Gradle multi-module Android app + library + JUnit suite
- `lab/harmony`: HarmonyOS ArkTS/TS module + entry HAP + Node test suite
- `lab/ios`: Xcode project with static library target + app target + XCTest
- `lab/cases.json`: shared cross-platform test vectors verified by `lab/check.py`

Run planning with `tridock appctl plan` against `examples/apps.json` or execute per-platform scripts under `lab/ci/`.
