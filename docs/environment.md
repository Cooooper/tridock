# Linux Environment & Compatibility

[Usage Guide](apps.md) · [iPhoneOS Cross](ios-architecture.md) · [Signing](signing.md)

## Host Requirements

| Target | Linux Prerequisites | Managed Slices (`tridock env`) |
|---|---|---|
| Core CLI | Python 3.10+ (stdlib only), bash, curl, tar, unzip, sha256sum | — |
| Android | Linux x86_64, JDK 17 (and optional JDK 11 via `TRIDOCK_JAVA11_HOME`) | Android platforms 30/34/35, Build Tools 30.0.0/30.0.3/35.0.0, Gradle 6.9.1/7.6.4, JUnit |
| HarmonyOS | Linux x86_64, JDK 17, `libGL.so.1`, Node | HarmonyOS Command Line Tools (`ohpm`, `hvigorw`, SDK) |
| iPhoneOS cross | Linux x86_64 or aarch64, LLVM `clang >= 21`, `ld64.lld`, `llvm-ar`; optional Linux Swift 6.4.4 | External user-provided `TRIDOCK_IOS_SDK` |
| Legacy iOS compat | Linux x86_64, glibc >= 2.35, LLVM 22 | `isim` simulator compatibility runtime |

## Environment Inspection & Incremental Provisioning

```bash
tridock env list
tridock env plan android --stage app
tridock env plan ios --backend cross
tridock doctor ios --backend cross --detail --no-cache
tridock doctor ios --backend cross --detail --target-glibc 2.32 --tool swiftc
```

- `provision.py` caches SHA-256 verified archive metadata in `downloads/.verified.json` and accelerates `.tar.gz` extraction with `pigz` when available.
- `doctor` caches tool probe results in `.probe-cache.json` keyed by architecture, glibc version, binary path, and file stat (`--no-cache` forces live probing).
- Bootstrap system packages inside a clean Ubuntu container via `bash "$KIT/scripts/ubuntu.sh" ios-cross|android|harmony|all`.
