# Security Policy

## Security Architecture

TriDock is designed around strict least-privilege separation across mobile release stages:

- **Build / Sign / Deliver isolation**: Build nodes never require signing keys, keystores, provisioning credentials, or publishing tokens.
- **No inline secrets**: `tridock config` rejects `*_TOKEN`, `*_PASSWORD`, `*_SECRET`, and `*_PRIVATE_KEY` keys inside JSON config files.
- **Ephemeral signing material**: Signing passwords use `0600` files, environment variables, or stdin JSON; Linux `zsign` passes private keys via in-memory `memfd`.
- **Tamper-evident handoffs**: Every stage verifies input SHA-256 receipts, binary signatures, and full-byte readback after upload.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, use GitHub's Private Vulnerability Reporting on `https://github.com/Cooooper/tridock/security/advisories/new` with:
- Affected component and version (`tridock --version`)
- Reproduction steps and impact assessment
- Any suggested mitigation

We aim to acknowledge reports within 72 hours and coordinate a fix and advisory before public disclosure.
