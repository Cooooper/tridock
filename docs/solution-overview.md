# TriDock Architecture Overview

[Usage Guide](apps.md) · [Environment](environment.md) · [iPhoneOS Cross](ios-architecture.md) · [Signing](signing.md) · [Distribution](distribution.md)

## Layered Pipeline

```mermaid
flowchart TD
    P["1. Application Profile<br/>apps.json + CLI overrides"] --> Q["2. Read-only Plan<br/>appctl plan"]
    H["Linux Host / Container<br/>config.json + env -> doctor"] --> B["3. Build Stage<br/>appctl build"]
    Q --> B
    B --> A["Android (Gradle) -> APK / AAB"]
    B --> O["HarmonyOS (ohpm + hvigorw) -> HAP / APP"]
    B --> I["iPhoneOS (cross) -> arm64 IPA"]
    A --> C["4. Structural Audit & SHA-256 Receipt"]
    O --> C
    I --> C
    X["Prebuilt Artifact + Digest"] --> Y["appctl collect"] --> C
    C --> S["5. Isolated Signing Node<br/>sign check -> appctl sign"]
    S --> U["6. Verified Delivery<br/>appctl publish / distribute"]
```

## Design Principles

1. **Zero external Python dependencies**: All orchestration runs under `python3 -E -S` using only the Python standard library.
2. **Non-destructive build context**: Declarative `workspace_files`, `.ohpmrc`/`.npmrc` registry staging, `.tbd` normalization, and bitcode caches write either to content-hashed caches or transactionally restore modified files on exit.
3. **Evidence over exit code**: Every artifact is structurally validated (`inspect_macho` for iOS, DEX + `aapt2` for Android, `module.json` + PANDA `ets/modules.abc` for HarmonyOS) before emitting a receipt.
4. **Core vs plugin separation**: Keep generic mobile build/sign/deliver engines in TriDock core; mount enterprise-specific dependency managers or publishing adapters as external `tridock-<plugin>` executables on `PATH`.
