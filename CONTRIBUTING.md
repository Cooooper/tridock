# Contributing to TriDock

Thank you for your interest in contributing to **TriDock**!

## Core Engineering Principles

1. **Pure Linux end-to-end**: Never introduce macOS or Xcode remote-delegation workarounds for compilation, linking, packaging, or signing.
2. **Zero external Python dependencies**: All orchestration scripts under `scripts/` and `tests/` must run cleanly under `python3 -E -S` on **Python 3.9–3.14** using only the Python standard library.
3. **Never commit proprietary SDKs or secrets**: Do not commit Apple `iPhoneOS.sdk`, `.tbd`, `libclang_rt.ios.a`, `.p12`, `.mobileprovision`, `.jks`, `.p7b`, or tokens.
4. **Non-destructive processing**: Normalized `.tbd` stubs, LLVM bitcode caches, and transactional workspace/RC files must never leave permanent mutations in SDKs or target app repositories.
5. **Evidence over exit code**: Always add structural verification (Mach-O, DEX, HAP, SHA-256) and unit tests for new behavior.

## Local Development & Verification

```bash
git clone https://github.com/Cooooper/tridock.git
cd tridock

# 1. Isolated stdlib unit test suite
python3 -E -S -m unittest discover -s tests -v

# 2. Portable cross-platform logic contract tests
python3 -E -S -m unittest discover -s portable -v

# 3. Verify package whitelist and standalone tarball
npm pack --dry-run --json
python3 -E -S tridock release --pack-only --out-dir out/release
```

## Extending via External Plugins

If your feature is specific to an internal company registry, custom dependency manager, or proprietary release system, keep TriDock core generic and ship a `tridock-<plugin>` executable on `PATH` — `tridock <plugin>` discovers and delegates to it automatically.

## Submitting a Pull Request

- Keep PRs focused and include targeted unit tests under `tests/`.
- Update relevant guides in [docs/](docs/apps.md) and [skills/tridock/SKILL.md](skills/tridock/SKILL.md) when CLI options or config schemas change.
