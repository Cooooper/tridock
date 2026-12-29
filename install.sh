#!/usr/bin/env bash
set -euo pipefail
# Zero-Node standalone installer for TriDock on Linux/macOS.
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/Cooooper/tridock/main/install.sh | bash
# Optional env:
#   TRIDOCK_RELEASE_CDN  Base URL hosting latest.json and tridock-<version>.tar.gz
#   TRIDOCK_VERSION      Specific version to install (default: latest)
#   TRIDOCK_INSTALL_DIR  Install root (default: $HOME/.local/share/tridock)
#   TRIDOCK_BIN_DIR      Symlink target dir (default: $HOME/.local/bin)

CDN="${TRIDOCK_RELEASE_CDN:-https://github.com/Cooooper/tridock/releases/latest/download}"
INSTALL_DIR="${TRIDOCK_INSTALL_DIR:-$HOME/.local/share/tridock}"
BIN_DIR="${TRIDOCK_BIN_DIR:-$HOME/.local/bin}"
VER="${TRIDOCK_VERSION:-}"

if [[ -n "$VER" ]]; then
  [[ "$VER" =~ ^[0-9]+[.][0-9]+[.][0-9]+$ ]] || exit 1
  CDN="${TRIDOCK_RELEASE_CDN:-https://github.com/Cooooper/tridock/releases/download/v$VER}"
fi
mkdir -p "$INSTALL_DIR" "$BIN_DIR"
TMP=$(mktemp -d "$INSTALL_DIR/.install.XXXXXXXX")
trap 'rm -rf -- "$TMP"' EXIT
curl -fsSL "$CDN/latest.json" -o "$TMP/latest.json"
VER=$(python3 -E -S - "$TMP/latest.json" "$VER" <<'PYTHON'
import json, re, sys
with open(sys.argv[1]) as f:
    version = json.load(f)['version']
if not re.fullmatch(r'[0-9]+[.][0-9]+[.][0-9]+', version) or sys.argv[2] and version != sys.argv[2]:
    sys.exit('Invalid or mismatched TriDock release version')
print(version)
PYTHON
)
TAR="tridock-${VER}.tar.gz"
curl -fsSL "$CDN/$TAR" -o "$TMP/$TAR"
python3 -E -S - "$TMP" "$TAR" <<'PYTHON'
import hashlib, json, sys, tarfile
from pathlib import Path
tmp, name = Path(sys.argv[1]), sys.argv[2]
meta = json.loads((tmp / 'latest.json').read_text())
if meta['file'] != name or hashlib.sha256((tmp / name).read_bytes()).hexdigest() != meta['sha256']:
    sys.exit('TriDock archive checksum mismatch')
with tarfile.open(tmp / name) as archive:
    for member in archive:
        path = Path(member.name)
        if not member.isfile() or path.parts[:1] != ('tridock',) or '..' in path.parts:
            sys.exit('Invalid TriDock archive member')
        dest = tmp / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('xb') as out:
            out.write(archive.extractfile(member).read())
        dest.chmod(member.mode & 0o755)
PYTHON
[[ "$("$TMP/tridock/tridock" --version)" == "tridock $VER" ]]
if [[ -e "$INSTALL_DIR/current" || -L "$INSTALL_DIR/current" ]]; then
  test -f "$INSTALL_DIR/current/tridock" || exit 1
  mv "$INSTALL_DIR/current" "$TMP/previous"
fi
if ! mv "$TMP/tridock" "$INSTALL_DIR/current"; then
  if [[ -e "$TMP/previous" ]]; then mv "$TMP/previous" "$INSTALL_DIR/current"; fi
  exit 1
fi
ln -sf "$INSTALL_DIR/current/tridock" "$BIN_DIR/tridock"
echo "Installed TriDock $VER to $INSTALL_DIR/current -> $BIN_DIR/tridock"
