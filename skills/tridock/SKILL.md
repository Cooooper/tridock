---
name: tridock
version: 0.6.0
description: Pure-Linux mobile build, SDK provisioning, arm64-apple-ios cross-compilation, standalone signing, and signed app delivery guide for TriDock.
compatibility: Linux orchestration requires Python 3.10+. Android and HarmonyOS use x86_64. iPhoneOS cross supports Linux x86_64 and aarch64.
---

# TriDock Usage & Troubleshooting

Record the project, commit, target platform, application identity, build stage, execution host, and expected artifact first. Never print tokens, passwords, private keys, or credentialed URLs.

| Topic | Reference |
| --- | --- |
| Capabilities, boundaries & verification | [Capabilities](references/capabilities.md) |
| Node operations, offline cache & recovery | [Operations](references/operations.md) |
| iPhoneOS SDK selection & cross builds | [iPhoneOS Playbook](references/ios-cross-playbook.md) |
| Failure diagnosis by stage | [Self-Healing](references/self-healing.md) |

## 1. Locate CLI & Resources

```bash
TD=$(command -v tridock) &&
KIT=$("$TD" root) || exit 1
SCRIPTS_DIR="$KIT/scripts"
test -x "$TD" && test -f "$KIT/examples/apps.json" && test -d "$SCRIPTS_DIR"
"$TD" --version
"$TD" appctl --help
```

## 2. Check Target Environment

```bash
"$TD" config check
"$TD" env plan ios --backend cross
"$TD" doctor ios --backend cross --detail --no-cache
```

## 3. Plan, Build, Sign & Deliver

Verify the bundled sample plans first (`stage=plan`, `compiled=false`):

```bash
"$TD" appctl plan --config "$KIT/examples/apps.json" --profile sample-android --project "$KIT/lab/android"
"$TD" appctl plan --config "$KIT/examples/apps.json" --profile sample-harmony --project "$KIT/lab/harmony"
"$TD" appctl plan --config "$KIT/examples/apps.json" --profile sample-ios --project "$KIT/samples/ios"
```

Run real builds in a fresh output directory, then sign on an isolated signing node and deliver with readback verification:

```bash
"$TD" appctl build --config "$CFG" --profile "$PROFILE" --project "$PROJECT" --out "$OUT"
```

Use `--set`, `--build-setting`, `--xcconfig`, `--env`, `--unset-env`, `--prop`, `--sys-prop`, and `--workspace-file` for per-run overrides without editing `apps.json`.
