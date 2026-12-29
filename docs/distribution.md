# Signed App Distribution Server (`tridock distribute`)

[Usage Guide](apps.md) · [Signing](signing.md)

In addition to `appctl publish` (`directory`, `https-put`, `adapter`), TriDock provides a lightweight signed-package distribution server for internal testing (signed APK, IPA, or single HAP).

## Start the Loopback Server

Place behind your team's HTTPS reverse proxy. Use separate high-entropy (>=16 chars) write and read tokens:

```bash
umask 077
export TRIDOCK_WRITE_TOKEN="<write-token>"
export TRIDOCK_READ_TOKEN="<read-token>"
tridock distribute serve --root /srv/tridock/store --port 8177
```

## Upload, Fetch, Install & Revoke

```bash
# Upload signed package and optionally generate a QR code (requires qrencode)
tridock distribute apk --destination "$DEST_JSON" --input "$SIGNED_APK"   --sha256 "$SIGNED_SHA256" --certificate-sha256 "$CERT_SHA256"   --identity "com.example.app" --request-id "$REQ_ID" --ttl 86400   --qr "$WORK/install.png" > "$WORK/install.json"

# Fetch & verify on a workstation
tridock distribute fetch --destination "$DEST_JSON" --receipt "$WORK/install.json"   --sha256 "$SIGNED_SHA256" --out "$WORK/app.apk"

# Download, verify signature, and install to a specific connected device
# - Android: adb
# - HarmonyOS: hdc
# - iOS: pymobiledevice3 / ideviceinstaller + usbmuxd (Linux) or xcrun devicectl (macOS)
tridock distribute install --destination "$DEST_JSON" --receipt "$WORK/install.json"   --sha256 "$SIGNED_SHA256" --device "$SERIAL"

# Revoke release immediately (download tickets return 410 Gone)
tridock distribute revoke --destination "$DEST_JSON" --id "$RELEASE_ID"
```
