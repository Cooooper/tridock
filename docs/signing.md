# Standalone Linux Package Signing

[Usage Guide](apps.md) · [Distribution](distribution.md)

Signing runs on an isolated Linux signing node with no build tools or project checkout required. Credentials are passed via `0600` owner-only password files (`*File`), environment variable names (`*Env`), or anonymous stdin JSON (`--config -`).

```bash
tridock sign check --input "$PACKAGE" --sha256 "$DIGEST" --config /run/secrets/sign.json
tridock sign apply --input "$PACKAGE" --sha256 "$DIGEST" --config /run/secrets/sign.json --out "$OUT_PKG"
```

## Supported Platforms

- **Android APK**: Uses `apksigner` (with automatic `zipalign -p 4`), verifies signer certificate SHA-256 and v2/v3 signature scheme, and verifies every non-`META-INF` payload entry is byte-identical before and after signing.
- **HarmonyOS HAP / APP**: Uses `hap-sign-tool.jar` + OpenSSL CMS validation of `.p7b` profile validity, `bundleName`, optional device UDID, and certificate chain.
- **iOS IPA**: Uses Linux-built `zsign` (`bash "$KIT/scripts/zsign.sh" apply`) with private key passed via Linux `memfd`, signs inside-out across nested frameworks, extensions, and main binary, and verifies code directory hashes, CMS signer, embedded `.mobileprovision`, and entitlements.
