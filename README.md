<p align="center">
  <b>English</b> |
  <a href="README.zh-CN.md">简体中文</a> |
  <a href="README.ja.md">日本語</a> |
  <a href="README.fr.md">Français</a>
</p>

<p align="center">
  <img src="assets/icon.png" alt="TriDock Icon" width="112">
</p>

<p align="center">
  <img src="assets/banner.svg" alt="TriDock — Pure-Linux Mobile Build, Signing & Delivery Toolchain" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Cooooper/tridock/actions/workflows/ci.yml"><img src="https://github.com/Cooooper/tridock/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Cooooper/tridock/releases"><img src="https://img.shields.io/github/v/release/Cooooper/tridock?include_prereleases&color=38BDF8" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License"></a>
  <a href="docs/environment.md"><img src="https://img.shields.io/badge/Python-3.10%2B_stdlib_only-3776AB.svg" alt="Python stdlib only"></a>
  <a href="https://codespaces.new/Cooooper/tridock"><img src="https://img.shields.io/badge/Open_in-GitHub_Codespaces-24292F?logo=github" alt="Open in GitHub Codespaces"></a>
</p>

<h3 align="center">Build, cross-compile, sign, audit, and USB-install real iOS (<code>.xcodeproj</code> + CocoaPods), Android, and HarmonyOS apps on pure Linux — no Mac, no Xcode, zero Python dependencies.</h3>

<p align="center">
  <a href="#30-second-quick-start"><b>Quick Start</b></a> ·
  <a href="#why-tridock-vs-alternatives"><b>Comparison</b></a> ·
  <a href="#built-for-ai-coding-agents"><b>AI Agents</b></a> ·
  <a href="docs/apps.md"><b>Usage Guide</b></a> ·
  <a href="docs/ios-architecture.md"><b>iOS Cross-Compile</b></a> ·
  <a href="ROADMAP.md"><b>Roadmap</b></a> ·
  <a href="skills/tridock/SKILL.md"><b>Agent Skill</b></a>
</p>

---

<p align="center">
  <img src="assets/demo-terminal.svg" alt="TriDock Pure-Linux iOS Build, Sign & USB Install Demo" width="94%">
</p>

## Why TriDock?

Every mobile team and AI coding agent hits the same wall: **Android and HarmonyOS build cheaply on Linux, while iOS traps your CI on $0.08/min macOS runners (10× the cost of Linux) and locks Linux cloud agents completely out of mobile verification.**

Existing Linux iOS tools typically only compile greenfield SwiftPM apps. **TriDock is engineered for real-world production apps**: existing `.xcodeproj` workspaces, **400+ CocoaPods** (mixed Objective-C, C++, Swift, prebuilt static/dynamic frameworks, LLVM bitcode archives), Android multi-split Gradle apps, and HarmonyOS `hvigorw` HAP/APP builds — all orchestrated with a single **zero-dependency Python standard-library CLI (`python3 -E -S`)**.

### Production-Scale Numbers (Pure Linux `x86_64`)

| Metric | Production-Scale Verified Result on Standard Linux |
|---|---|
| **Large iOS App (`arm64-apple-ios`)** | **400+ CocoaPods** (ObjC / C++ / Swift) → ~230 MB signed IPA in **~6 min** on pure Linux (`ld64.lld` + `zsign`) |
| **Large Android App** | Multi-split Gradle build → ~225 MB signed APK in **~3.8 min** (`apksigner` + `zipalign` + DEX audit) |
| **Large HarmonyOS App** | `ohpm` + `hvigorw` build → ~400 MB signed HAP in **~6.6 min** (`hap-sign-tool` + PANDA bytecode audit) |
| **CI Runner Cost** | **~10× cheaper** than hosted macOS CI runners (standard Linux x86_64/arm64 containers, zero Mac hardware) |
| **Runtime Footprint** | **0 external pip packages** (`python3 -E -S` stdlib only across Python 3.9–3.14) |

---

## Why TriDock vs Alternatives

| Capability | **TriDock** | `xtool` | macOS Cloud Runners |
|---|---|---|---|
| **Runs 100% on Linux (No Mac / No Xcode)** | **Yes** (`x86_64` & `aarch64`) | Yes (SwiftPM apps) | No (macOS required) |
| **Existing `.xcodeproj` + CocoaPods + ObjC/C++/Swift** | **Yes** (4-layer `.xcconfig`, VFS, bitcode) | SwiftPM (`Package.swift`) only | Yes |
| **Android + HarmonyOS Unified Pipeline** | **Yes** (single CLI & receipt schema) | iOS only | Separate CI stack |
| **Isolated Build / Sign / Publish Security** | **Yes** (signing node holds zero build tools; `memfd` keys) | Single-host | Usually shared host |
| **Structural Binary Audit (Mach-O / DEX / HAP)** | **Yes** (fails closed; exit code 0 is never proof) | Basic | Manual |
| **Linux USB iPhone Install (No Mac)** | **Yes** (`pymobiledevice3` / `ideviceinstaller`) | Yes | `devicectl` (macOS) |
| **CI Compute Cost** | **1× (Standard Linux)** | 1× (Linux) | **~10× (macOS)** |

---

## Built for AI Coding Agents

AI coding agents (Claude Code, Codex, Cursor, OpenCode, Gemini CLI) overwhelmingly run inside **Linux containers and cloud sandboxes** — which means they can write mobile code, but cannot build, link, audit, or sign iOS/Android/HarmonyOS deliverables on their own.

TriDock removes that barrier:
- **Deterministic JSON interface**: `tridock appctl plan`, `doctor`, `build`, `sign`, and `publish` emit structured JSON receipts with SHA-256 digests and binary audit verdicts.
- **Self-healing diagnostics**: `tridock doctor --detail --no-cache` separates host prerequisites, managed SDK slices, and external SDK issues so agents fix the exact missing layer instead of guessing.
- **Zero dependency drift**: Runs under `python3 -E -S` — immune to broken virtualenvs or `pip` conflicts in ephemeral agent sandboxes.
- **Ready-to-load Agent Skill**: Ship with [skills/tridock/SKILL.md](skills/tridock/SKILL.md) and playbooks for immediate agent onboarding.

---

## 30-Second Quick Start

### Option 1 — Zero-Node Linux One-Liner

```bash
curl -fsSL https://raw.githubusercontent.com/Cooooper/tridock/main/install.sh | bash
tridock --version
```

### Option 2 — Docker Container (Zero Host Setup)

```bash
docker run --rm ghcr.io/cooooper/tridock:latest tridock --version
```

### Option 3 — 1-Click GitHub Codespaces

Click [![Open in GitHub Codespaces](https://img.shields.io/badge/Open_in-GitHub_Codespaces-24292F?logo=github)](https://codespaces.new/Cooooper/tridock) to launch a pre-configured Ubuntu 24.04 environment with `tridock` already on `PATH`.

### Option 4 — From Source

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

# Validate all 3 bundled sample plans (read-only, zero SDK downloads)
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

### Preparing an Authorized iPhoneOS SDK (`tridock sdk`)

TriDock never bundles Apple SDKs. Pack a minimal normalized sysroot once from your authorized Xcode SDK, then inspect and build anywhere on Linux:

```bash
# On a machine with your authorized iPhoneOS.sdk
tridock sdk pack --sdk /path/to/iPhoneOS.sdk --out iPhoneOS-min.tar.gz

# On any Linux build host
export TRIDOCK_IOS_SDK=/sdk/iPhoneOS.sdk
tridock sdk inspect --min-os 15.0
tridock doctor ios --backend cross --detail --no-cache
```

---

## Architecture Overview

```mermaid
flowchart LR
    A["apps.json + config.json<br/>Layered Config"] --> B["appctl plan<br/>Read-only Validation"]
    B --> C["appctl build<br/>Linux Build Node"]
    C --> D["Structural Audit<br/>Mach-O / DEX / HAP + SHA-256"]
    D --> E["appctl sign<br/>Isolated Signing Node"]
    E --> F["appctl publish / distribute<br/>Verified Readback & USB Install"]
```

---

## Three-Platform Core Capabilities

| Platform | Core Capabilities | Structural Audit |
|---|---|---|
| **iPhoneOS (`arm64-apple-ios`)** | `tridock sdk inspect\|pack`, `.tbd` normalization cache, case-insensitive Clang VFS overlay, 4-layer Xcode `buildSettings` / `.xcconfig` merge (`$(inherited)`), CocoaPods resolution, LLVM bitcode materialization, `ld64.lld` / `cctools ld64` linking, Fat framework thinning, pure-Python `.xcstrings`, optional AssetKit `Assets.car`, cached AIR Metal relinking, framework dev-header stripping, inside-out `zsign` signing | 64-bit Mach-O `arm64`, `platform=ios`, `minos`, `LC_CODE_SIGNATURE`, CMS & entitlements check |
| **Android** | Incremental Android SDK / Build Tools / Gradle slices, multi-split `module` output scoping, stale `org.gradle.java.home` auto-fallback (JDK 11 / `MaxPermSize` detection), `-P`/`-D` properties, `apksigner` + `zipalign` | Binary `AndroidManifest.xml`, primary & multi-DEX headers, `aapt2 dump badging`, non-`META-INF` byte parity |
| **HarmonyOS** | Managed HarmonyOS CLI tools, `ohpm` + `hvigorw` (`hap`/`app`/`hsp`/`har`), arbitrary `buildMode`, transactional `~/.ohpm/.ohpmrc` & `~/.npmrc` registry staging, `-signed`/`-unsigned` deduplication, `hap-sign-tool` signing | `module.json` `bundleName`, PANDA `ets/modules.abc`, `resources.index`, OpenSSL CMS `.p7b` validation |

---

## Layered Config, Per-Run Overrides & Isolated Signing

```bash
# Layered host/project config (secrets rejected by schema)
tridock config init --out "$TRIDOCK_HOME/config.json"
tridock config check

# Override build settings, env, props, or transactional workspace files without dirtying Git
tridock appctl build --config "$CFG" --profile "$PROFILE" --project "$PROJECT" \
  --set configuration=Release \
  --build-setting "ASSETCATALOG_COMPILER_APPICON_NAME=AppIconBeta" \
  --env APP_VERSION=1.0.0 \
  --workspace-file "build.flag=1" \
  --out "$OUT"

# Sign on an isolated node (no build tools, memfd key passing)
tridock appctl sign --config "$CFG" --profile "$PROFILE" \
  --receipt "$BUILD_RECEIPT" --receipt-sha256 "$BUILD_RECEIPT_SHA256" \
  --sha256 "$BUILD_SHA256" --signing /run/secrets/signing.json --out "$WORK/signed"

# Deliver & install directly from Linux to Android (adb), HarmonyOS (hdc), or iPhone (pymobiledevice3)
tridock distribute install --destination "$DEST_JSON" --receipt "$INSTALL_JSON" \
  --sha256 "$SIGNED_SHA256" --device "$DEVICE_ID"
```

- **Extensible Plugin Model**: Any unknown subcommand `tridock <plugin>` automatically dispatches to `tridock-<plugin>` on `PATH` — mount internal enterprise tooling without touching TriDock core.

---

## Documentation & Community

- **[Usage Guide](docs/apps.md)** · **[Architecture](docs/solution-overview.md)** · **[iPhoneOS Cross-Compilation](docs/ios-architecture.md)**
- **[Environment & glibc](docs/environment.md)** · **[Linux Signing](docs/signing.md)** · **[Distribution & USB Install](docs/distribution.md)** · **[Portable Logic](docs/portable.md)**
- **[Roadmap](ROADMAP.md)** · **[Contributing](CONTRIBUTING.md)** · **[Security Policy](SECURITY.md)**

```bash
# Run the full isolated test suite (zero site-packages, zero env leakage)
python3 -E -S -m unittest discover -s tests -v
python3 -E -S -m unittest discover -s portable -v
```

---

## License & Third-Party SDK Notice

TriDock is licensed under the [Apache License 2.0](LICENSE).

TriDock **does not bundle or redistribute** proprietary platform SDKs or signing credentials. Users must obtain Apple `iPhoneOS.sdk`, Android SDK components, HarmonyOS SDK tools, and signing certificates independently in compliance with each vendor's terms.

If TriDock saves your team Mac runner bills or unlocks Linux mobile workflows, consider giving it a **Star**!
