# TriDock Usage Guide

[Architecture](solution-overview.md) · [Environment](environment.md) · [iPhoneOS Cross](ios-architecture.md) · [Signing](signing.md) · [Distribution](distribution.md)

## 1. Install & Locate Resources

```bash
KIT=$(tridock root) || exit 1
tridock --version
tridock appctl --help
```

## 2. Layered Environment Configuration (`tridock config`)

Configuration is resolved from lowest to highest priority:
1. `$TRIDOCK_HOME/config.json` (node defaults)
2. `<project-or-ancestor>/.tridock.json` (project defaults)
3. `$TRIDOCK_CONFIG` (explicit file)
4. Process environment variables (always win)

Inline secrets (`*_TOKEN`, `*_PASSWORD`, `*_SECRET`, `*_PRIVATE_KEY`) are rejected by schema validation. See [examples/tridock-config.json](../examples/tridock-config.json).

```bash
tridock config init --out "$TRIDOCK_HOME/config.json"
tridock config check
tridock config show
```

## 3. Plan & Build Multi-App Profiles (`tridock appctl`)

Copy [examples/apps.json](../examples/apps.json) into your workspace and configure profiles:

| platform | identity | supported options |
|---|---|---|
| `ios` | Bundle ID | `target` (required), `configuration`, `xcodeproj`, `pod_mode` (`install`/`update`), `pod_tool` (`auto`/`pod`), `release_type`, `fast_mode`, `pod_args`, `build_settings`, `xcconfig_files`, `env`, `unset_env`, `workspace_files`, `pre_build_scripts`, `pre_build_fetch`, `custom_bundle_id`, `custom_display_name`, `strip_framework_headers`, `strip_symbols` |
| `android` | `applicationId` | `task` (required), `module` (e.g. `app` for multi-split root tasks), `gradle_args`, `gradle_properties` (`-P`), `gradle_sys_props` (`-D`), `env`, `unset_env`, `workspace_files`, `pre_build_scripts`, `pre_build_fetch` |
| `harmony` | `bundleName` | `target` (`hap`/`app`/`hsp`), `mode`, `module`, `product`, `registry`, `npm_registry`, `ohpm_args`, `hvigor_sync`, `hvigor_args`, `hvigor_props` (`-p`), `env`, `unset_env`, `workspace_files`, `pre_build_scripts`, `pre_build_fetch` |

For Android `bundle<Variant>` tasks, install `bundletool` on PATH or set `TRIDOCK_BUNDLETOOL` to its executable or standalone JAR. TriDock validates the AAB and the base manifest package. APK signing and device installation require an APK.

### Sample Plans

```bash
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
tridock appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
```

### Per-Invocation CLI Overrides

Override profile options without editing `apps.json`:

```bash
tridock appctl build --config "$CFG" --profile "$PROFILE" --project "$PROJECT"   --set configuration=Release --build-setting "ASSETCATALOG_COMPILER_APPICON_NAME=AppIconBeta"   --env APP_VERSION=1.0.0 --workspace-file "build.flag=1" --out "$OUT"
```

- **Android stale JDK auto-fallback**: If a project's `gradle.properties` hardcodes a non-existent `org.gradle.java.home`, TriDock automatically injects `-Dorg.gradle.java.home=<host JDK>` (preferring `TRIDOCK_JAVA11_HOME` / JDK 11 when `jdk-11` or `MaxPermSize` is detected).
- **HarmonyOS transactional RC staging & signed-twin dedup**: When `registry` / `npm_registry` is configured, TriDock transactionally stages `~/.ohpm/.ohpmrc` and `~/.npmrc` during the build and restores them on exit. When `hvigorw` emits paired `-signed` and `-unsigned` artifacts in the same directory, the signed artifact is selected automatically.

## 4. Independent Signing & Delivery

```bash
tridock appctl sign --config "$CFG" --profile "$PROFILE"   --receipt "$BUILD_RECEIPT" --receipt-sha256 "$BUILD_RECEIPT_SHA256"   --sha256 "$BUILD_SHA256" --signing /run/secrets/signing.json --out "$WORK/signed"

tridock appctl publish --config "$CFG" --profile "$PROFILE"   --receipt "$SIGNED_RECEIPT" --receipt-sha256 "$SIGNED_RECEIPT_SHA256"   --sha256 "$SIGNED_SHA256" --destination /run/config/destination.json
```

Supported delivery destinations: `directory` (atomic hardlink), `https-put` (with `If-None-Match: *` and readback verification), and `adapter` (executable plugin with JSON stdin/stdout protocol and independent HTTPS readback verification).
