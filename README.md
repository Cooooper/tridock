# TriDock · Pure-Linux Mobile Build, Signing & Delivery Toolchain

TriDock is a zero-dependency Python standard-library (`python3 -E -S`) orchestration toolchain for building, testing, linking, packaging, signing, and distributing **Android, HarmonyOS, and iPhoneOS (`arm64-apple-ios`)** modules and full applications on **pure Linux** — without Mac hardware or Xcode.

**[Usage Guide](docs/apps.md)** · [Architecture](docs/solution-overview.md) · [iPhoneOS Cross-Compilation](docs/ios-architecture.md) · [Environment & glibc](docs/environment.md) · [Linux Signing](docs/signing.md) · [Distribution](docs/distribution.md) · [Portable Verification](docs/portable.md)

## Key Capabilities

- **Pure-Linux iPhoneOS (`arm64-apple-ios`) Cross-Compilation**: SDK inspection, `.tbd` normalization, case-insensitive VFS overlay, pure-Python `.xcstrings` compiler, Darwin-isolated Linux Swift, LLVM bitcode materialization, `ld64.lld` / `cctools ld64` linking, Fat framework thinning, inside-out `zsign` signing, and 64-bit Mach-O structural auditing.
- **Android & HarmonyOS Real-Project Builds**: Incremental SDK slice provisioning (`provision.py`), multi-split Gradle module scoping, stale `org.gradle.java.home` auto-fallback, HarmonyOS `ohpm` + `hvigorw` transactional `.npmrc`/`.ohpmrc` registry staging, and `-signed`/`-unsigned` artifact deduplication.
- **Strict Build / Sign / Deliver Separation**: Build nodes never hold signing keys or upload credentials. Every stage exchanges immutable artifacts + SHA-256 receipts (`appctl plan -> build -> sign -> publish`).
- **Declarative, Layered Configuration**: `$TRIDOCK_HOME/config.json` -> `.tridock.json` -> `$TRIDOCK_CONFIG` -> process env (`tridock config`), plus transactional `workspace_files` and CLI per-run overrides (`--set`, `--build-setting`, `--xcconfig`, `--env`, `--prop`, `--sys-prop`, `--workspace-file`).
- **Extensible Plugin Discovery**: Unknown subcommands `tridock <plugin>` automatically dispatch to `tridock-<plugin>` on `PATH`, keeping organization-specific adapters cleanly outside the open-source core.

## Quick Start

Requires Python 3.10+ (Linux) or Python 3.9+ (macOS for static planning/tests).

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock
export PATH="$PWD:$PATH"
KIT=$(tridock root)

tridock --version
tridock appctl --help
tridock env plan ios --backend cross
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

Run the isolated standard-library test suite:

```bash
python3 -E -S -m unittest discover -s tests -v
```

## Licensing & Third-Party SDKs

TriDock source code is licensed under the [Apache License 2.0](LICENSE).

TriDock **does not bundle or redistribute** proprietary platform SDKs or signing materials. Users must obtain Apple `iPhoneOS.sdk`, Android SDK components, HarmonyOS SDK tools, and code-signing certificates independently in compliance with each vendor's license terms.
