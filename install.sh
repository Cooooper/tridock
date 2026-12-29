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

if [ -z "$VER" ]; then
  VER=$(curl -fsSL "$CDN/latest.json" | python3 -c "import json,sys; print(json.load(sys.stdin)['version'])")
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
TAR="tridock-${VER}.tar.gz"
curl -fsSL "$CDN/$TAR" -o "$TMP/$TAR"
mkdir -p "$INSTALL_DIR" "$BIN_DIR"
rm -rf "$INSTALL_DIR/current"
tar -xzf "$TMP/$TAR" -C "$TMP"
mv "$TMP/tridock" "$INSTALL_DIR/current"
chmod +x "$INSTALL_DIR/current/tridock"
ln -sf "$INSTALL_DIR/current/tridock" "$BIN_DIR/tridock"
echo "Installed TriDock $VER to $INSTALL_DIR/current -> $BIN_DIR/tridock"
