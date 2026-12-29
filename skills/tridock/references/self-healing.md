# Troubleshooting by Stage

| Symptom | Check First | Verification |
|---|---|---|
| Missing SDK or tool | Run `env plan` and `doctor --detail --no-cache` (`host_missing`, `slice_missing`, `external_missing`) | Fix only the missing layer and re-run `doctor` |
| Android stale `org.gradle.java.home` or `MaxPermSize` | Check host JDK 11 availability and `TRIDOCK_JAVA11_HOME` | Re-run with JDK 11 or `--sys-prop org.gradle.java.home=...` |
| Android multi-APK collision | Check whether root task emits dynamic-feature sub-APKs | Set `"module": "app"` in profile options |
| HarmonyOS `hvigorw` registry 404 / missing `.npmrc` | Configure `registry`, `npm_registry`, and `ohpm_args` | Confirm transactional RC staging succeeds and restores `$HOME` |
| iOS link or resource failure | Inspect `Manifest.lock`, device slices, `TRIDOCK_ACTOOL`, and approved shell phases | Re-run cleanly into a new output directory and verify Mach-O |
| Signing or readback failure | Compare input SHA-256, signer cert SHA-256, and receipt digests | Run `sign check`, re-sign, and verify readback bytes + SHA-256 |
