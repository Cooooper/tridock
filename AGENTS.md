# TriDock · Agent Collaboration & Engineering Guide

## 1. Core Principles

TriDock is a pure-Linux mobile build, cross-compilation, signing, and delivery toolchain for **Android, HarmonyOS, and iOS (`arm64-apple-ios`)** — without Mac hardware and without Xcode.

Follow four non-negotiable engineering boundaries:
1. **Pure Linux end-to-end**: Never introduce Mac/Xcode remote delegation workarounds for iOS compilation, linking, packaging, or signing.
2. **Strict layer separation**: Keep host bootstrap (`scripts/ubuntu.sh`), managed SDK provisioning (`scripts/provision.py`), external compliant assets (`TRIDOCK_IOS_SDK`), and sample/app adapters strictly separated. Never hardcode private hosts, bundle IDs, or credentials in generic core scripts.
3. **Never commit proprietary SDKs or credentials**: Never commit Apple `iPhoneOS.sdk`, `.tbd`, `libclang_rt.ios.a`, `libswiftCompatibility*.a`, `.p12`, `.mobileprovision`, tokens, `.tridock/`, or build output artifacts.
4. **Evidence over assumption**: Exit code 0 is not proof. Verify output binaries structurally (`inspect_macho` for iOS thin `arm64` + `platform=ios` + `LC_CODE_SIGNATURE`, APK/HAP archive checks) and clearly distinguish unit tests, local Linux builds, and CI runs.

## 2. Python Runtime & Code Hygiene

- All orchestration and test code under `scripts/` and `tests/` MUST run cleanly under `python3 -E -S` (Python 3.9+ on macOS, 3.10–3.14 on Linux) using **standard library only** — zero third-party `pip` dependencies in core modules.
- Any SDK `.tbd` normalization, LLVM bitcode materialization, or legacy archive localization MUST write to content-hashed cache directories — never mutate original SDKs or user repositories.
- Keep `skills/tridock/SKILL.md` frontmatter `version` aligned with `skills/tridock/meta.yaml` and verify zero broken relative links.

## 3. Verification Gates (Run Before Every Push)

```bash
# 1. Isolated stdlib unit tests
python3 -E -S -m unittest discover -s tests -v

# 2. Check package contents & open-source export cleanliness
npm pack --dry-run --json
```
