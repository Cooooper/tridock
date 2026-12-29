# Pure-Linux iPhoneOS (`arm64-apple-ios`) Cross-Compilation

[Usage Guide](apps.md) · [Environment](environment.md) · [Signing](signing.md)

## Selecting an Authorized iPhoneOS SDK

TriDock never distributes Apple SDKs. Provide a read-only authorized `iPhoneOS.sdk` via `TRIDOCK_IOS_SDK` (or archive via `TRIDOCK_IOS_SDK_URL` + `TRIDOCK_IOS_SDK_SHA256`), and optionally lock the SDK version via `TRIDOCK_IOS_SDK_VERSION`:

```bash
# Pack a minimal normalized sysroot once from your authorized Xcode SDK
tridock sdk pack --sdk /path/to/iPhoneOS.sdk --out iPhoneOS-min.tar.gz

# Inspect and verify on any Linux build host
export TRIDOCK_HOME="$HOME/.tridock"
export TRIDOCK_IOS_SDK=/sdk/iPhoneOS.sdk
tridock sdk inspect --min-os 15.0
tridock env check ios --backend cross
tridock doctor ios --backend cross --detail --no-cache
```

## Build Architecture

1. **SDK & VFS Layer (`ios_cross.py`)**: Normalizes `.tbd` stubs into a content-hashed cache, constructs a case-insensitive Clang VFS overlay for Linux filesystems, and isolates Darwin Swift resource directories.
2. **Project & CocoaPods Resolution (`ios_project_config.py`, `ios_cocoapods.py`)**: Merges build settings across 4 layers with `$(inherited)` expansion: `project.pbxproj` -> Pods `.xcconfig` -> custom `xcconfig_files` -> `build_settings` overrides. Main-target-only keys (`PRODUCT_BUNDLE_IDENTIFIER`, `ASSETCATALOG_COMPILER_APPICON_NAME`, `INFOPLIST_KEY_CFBundleDisplayName`) are isolated from sub-targets.
3. **Compilation, Bitcode & Linking (`ios_project.py`)**: Compiles C/ObjC/C++/Swift to `arm64-apple-ios`, materializes LLVM Bitcode (`0x0B17C0DE`) archives non-destructively, links via `ld64.lld` (or optional Linux `cctools ld64` installed via `scripts/ios-tools/install.sh ld64`), and thins Fat frameworks with `llvm-lipo`.
4. **Resources & Packaging**: Pure-Python `.xcstrings` compilation, optional Linux AssetKit (`scripts/ios-tools/install.sh assets`) for `Assets.car`, fixed-layout launch storyboard NIB generation (`ios_storyboard.py`), optional cached AIR Metal relinking (`ios_metal.py`), automatic stripping of embedded framework dev headers (`Headers`/`PrivateHeaders`/`Modules`/`.tbd`), and structural 64-bit Mach-O verification (`ipa.py`).

## Linux Resource Boundaries

- General Storyboard/XIB compilation requires a compatible Linux `TRIDOCK_IBTOOL`.
- Cold `.metal` shader compilation requires a compatible Linux `TRIDOCK_METAL` / `TRIDOCK_METALLIB`; pre-audited AIR objects can be relinked on Linux via `TRIDOCK_IOS_AIR_CACHE` + `TRIDOCK_IOS_AIR_MANIFEST`.
- Static Objective-C/C/C++ framework targets (`MACH_O_TYPE = staticlib`) are supported with public/private header export and module map verification.
