# Linux iPhoneOS Cross-Compilation Playbook

1. Provide a read-only authorized `iPhoneOS.sdk` via `TRIDOCK_IOS_SDK` (and optional `TRIDOCK_IOS_SDK_VERSION`).
2. Inspect SDK compatibility before building:

```bash
"$TD" ios-cross inspect-sdk --min-os "$MIN_IOS"
"$TD" env check ios --backend cross
```

3. Build with `project ios` or `appctl build`; audit `ios_targets`, Mach-O platform load commands, and embedded frameworks.
4. Sign separately on a signing node via `sign check` -> `sign apply` (install `zsign` with `bash "$SCRIPTS_DIR/zsign.sh" apply`).
