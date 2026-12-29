<p align="center">
  <b>English</b> |
  <a href="README.zh-CN.md">简体中文</a> |
  <a href="README.ja.md">日本語</a> |
  <a href="README.fr.md">Français</a>
</p>

# TriDock

**Pure-Linux Mobile Build, Cross-Compilation, Signing & Delivery Toolchain**

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B_stdlib_only-3776AB.svg)](docs/environment.md)
[![Platforms](https://img.shields.io/badge/Platforms-iOS_%7C_Android_%7C_HarmonyOS-2ea44f.svg)](docs/solution-overview.md)

TriDock is a zero-dependency Python standard-library (`python3 -E -S`) orchestration toolchain for building, testing, linking, packaging, signing, and distributing **iPhoneOS (`arm64-apple-ios`), Android, and HarmonyOS** modules and full applications on **pure Linux** — without Mac hardware or Xcode.

**[Usage Guide](docs/apps.md)** · [Architecture](docs/solution-overview.md) · [iPhoneOS Cross-Compilation](docs/ios-architecture.md) · [Environment & glibc](docs/environment.md) · [Linux Signing](docs/signing.md) · [Distribution](docs/distribution.md) · [Portable Verification](docs/portable.md) · [Agent Skill](skills/tridock/SKILL.md)

---

## Why TriDock

Mobile CI pipelines typically split across expensive macOS build farms for iOS and heterogeneous Linux runners for Android and HarmonyOS, often mixing build scripts, signing secrets, and release credentials on the same machine. TriDock unifies all three platforms on standard Linux hosts with strict security and audit boundaries:

- **No Mac / No Xcode required**: Full `arm64-apple-ios` compilation, linking, resource compilation, IPA packaging, and inside-out code signing on Linux (`x86_64` and `aarch64`).
- **Zero third-party Python dependencies**: Every orchestration script runs cleanly under `python3 -E -S` (no `pip`, no virtualenv drift).
- **Build / Sign / Deliver decoupling**: Build nodes never touch signing certificates or upload tokens. Stages hand off immutable artifacts paired with SHA-256 receipts.
- **Evidence over exit code**: Exit code `0` is never accepted as proof. Every output passes structural binary verification (64-bit Mach-O + `LC_CODE_SIGNATURE`, DEX + `aapt2`, `module.json` + PANDA bytecode).

---

## Architecture Overview

```mermaid
flowchart LR
    A["apps.json + config.json<br/>Layered Config"] --> B["appctl plan<br/>Read-only Validation"]
    B --> C["appctl build<br/>Linux Build Node"]
    C --> D["Structural Audit<br/>Mach-O / DEX / HAP + SHA-256"]
    D --> E["appctl sign<br/>Isolated Signing Node"]
    E --> F["appctl publish / distribute<br/>Verified Readback Delivery"]
```

---

## Platform Capabilities

| Platform | Core Capabilities | Structural Audit |
|---|---|---|
| **iPhoneOS (`arm64-apple-ios`)** | SDK inspection, `.tbd` normalization cache, case-insensitive Clang VFS overlay, 4-layer Xcode `buildSettings` / `.xcconfig` merge with `$(inherited)`, CocoaPods resolution, LLVM bitcode materialization, `ld64.lld` / `cctools ld64` linking, Fat framework thinning, pure-Python `.xcstrings`, optional AssetKit `Assets.car`, framework header stripping, inside-out `zsign` signing | 64-bit Mach-O `arm64`, `platform=ios`, `minos`, `LC_CODE_SIGNATURE`, CMS & entitlements check |
| **Android** | Incremental Android SDK / Build Tools / Gradle slice provisioning, multi-split `module` output scoping, stale `org.gradle.java.home` auto-fallback (JDK 11 detection), `-P`/`-D` properties, `apksigner` + `zipalign` | Binary `AndroidManifest.xml`, primary & multi-DEX headers, `aapt2 dump badging`, non-`META-INF` byte parity |
| **HarmonyOS** | Managed HarmonyOS CLI tools, `ohpm` + `hvigorw` (`hap`/`app`/`hsp`/`har`), arbitrary `buildMode`, transactional `~/.ohpm/.ohpmrc` & `~/.npmrc` registry staging, paired `-signed`/`-unsigned` deduplication, `hap-sign-tool` signing | `module.json` `bundleName`, PANDA `ets/modules.abc`, `resources.index`, OpenSSL CMS `.p7b` profile validation |

---

## Quick Start

Requires **Python 3.10+** on Linux (or Python 3.9+ on macOS for static planning and unit tests).

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

tridock --version
tridock appctl --help
tridock env plan ios --backend cross
```

Validate all three bundled sample plans (read-only, zero SDK downloads):

```bash
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

---

## Configuration & CLI Overrides

### Layered Configuration (`tridock config`)

Settings resolve from lowest to highest priority:
1. `$TRIDOCK_HOME/config.json` (node defaults)
2. `<project-or-ancestor>/.tridock.json` (repository defaults)
3. `$TRIDOCK_CONFIG` (explicit file)
4. Process environment variables (always win)

Inline secrets (`*_TOKEN`, `*_PASSWORD`, `*_SECRET`, `*_PRIVATE_KEY`) are rejected by schema validation. See [examples/tridock-config.json](examples/tridock-config.json).

```bash
tridock config init --out "$TRIDOCK_HOME/config.json"
tridock config check
tridock config show
```

### Per-Invocation Overrides & Transactional Context

Override any profile setting at invocation time without mutating `apps.json` or dirtying your repository:

```bash
tridock appctl build --config "$CFG" --profile "$PROFILE" --project "$PROJECT" \
  --set configuration=Release \
  --build-setting "ASSETCATALOG_COMPILER_APPICON_NAME=AppIconBeta" \
  --env APP_VERSION=1.0.0 \
  --prop channel=beta \
  --workspace-file "build.flag=1" \
  --out "$OUT"
```

Files declared via `workspace_files` / `--workspace-file` are transactionally staged during build execution and automatically removed or restored on exit.

---

## Independent Signing & Delivery

```bash
# 1. Sign on an isolated signing node (verify input digest & output signature)
tridock appctl sign --config "$CFG" --profile "$PROFILE" \
  --receipt "$BUILD_RECEIPT" --receipt-sha256 "$BUILD_RECEIPT_SHA256" \
  --sha256 "$BUILD_SHA256" --signing /run/secrets/signing.json --out "$WORK/signed"

# 2. Deliver to directory, HTTPS PUT, or custom adapter with full SHA-256 readback
tridock appctl publish --config "$CFG" --profile "$PROFILE" \
  --receipt "$SIGNED_RECEIPT" --receipt-sha256 "$SIGNED_RECEIPT_SHA256" \
  --sha256 "$SIGNED_SHA256" --destination /run/config/destination.json
```

For lightweight internal testing, `tridock distribute` also provides a loopback signed-package server (`serve`, `apk|ipa|hap`, `fetch`, `install`, `revoke`) with dual-side signature verification and short-lived download tickets. See [docs/distribution.md](docs/distribution.md).

---

## Extensible Plugin Model

To keep organization-specific tooling outside the open-source core, any unknown subcommand `tridock <plugin>` automatically dispatches to an executable named `tridock-<plugin>` on `PATH`.

---

## Testing

```bash
# Isolated core unit test suite (zero site-packages, zero env leakage)
python3 -E -S -m unittest discover -s tests -v

# Portable cross-platform logic contract tests
python3 -E -S -m unittest discover -s portable -v

# Verify npm package whitelist
npm pack --dry-run --json
```

---

## License & Third-Party SDKs

TriDock is licensed under the [Apache License 2.0](LICENSE).

TriDock **does not bundle or redistribute** proprietary platform SDKs or signing credentials. Users must obtain Apple `iPhoneOS.sdk`, Android SDK components, HarmonyOS SDK tools, and code-signing certificates independently in compliance with each vendor's terms.
