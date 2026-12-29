#!/usr/bin/env bash
# Optional, isolated Linux backends for device linking and catalog compilation.
set -euo pipefail
[[ $(uname -s) == Linux ]] || { echo "Requires Linux" >&2; exit 1; }
base=$(cd "$(dirname "$0")" && pwd)
home="${TRIDOCK_HOME:-$HOME/.tridock}/ios-tools"
mkdir -p "$home"
home=$(cd "$home" && pwd)
temp=$(mktemp -d "$home/install-XXXXXXXX")
trap 'rm -rf "$temp"' EXIT
cd "$temp"
case "${1:-}" in
  ld64)
    lock="$base/$(uname -m).sha256"
    test -s "$lock"
    id=$(sha256sum "$lock" | cut -c1-16)
    prefix="$home/ld64-$id"
    binary=bin/arm64-apple-darwin20.0.0-ld
    if [[ ! -x $prefix/$binary ]]; then
      mkdir payload
      while read -r digest path; do
        file=${path##*/}
        curl --proto '=https' --proto-redir '=https' -fsSL --retry 2 --max-time 180 \
          "${TRIDOCK_CONDA_FORGE_URL:-https://conda.anaconda.org/conda-forge}/$path" -o "$file"
        echo "$digest  $file" | sha256sum -c - >&2
        unzip -p "$file" 'pkg-*.tar.zst' | tar --zstd -xf - -C payload
        mkdir -p "payload/notices/$file"
        unzip -p "$file" 'info-*.tar.zst' | tar --zstd -xf - -C "payload/notices/$file"
      done <"$lock"
      "payload/$binary" -v >&2
      mv -T payload "$prefix"
    fi
    "$prefix/$binary" -v >&2
    echo "$prefix/$binary"
    ;;
  assets)
    rev=9acfdf59eba308ab33d00417b7b2e42648e1c3b1
    id=$(cat "$base"/{Package.resolved,catalog-pages.patch} | sha256sum | cut -c1-16)
    binary="$home/xactool-$rev-$id"
    if [[ ! -x $binary ]]; then
      git init -q src
      cd src
      git fetch -q --depth=1 https://github.com/xtool-org/AssetKit.git "$rev"
      git checkout -q --detach "$rev"
      git apply --unidiff-zero "$base/catalog-pages.patch"
      cp "$base/Package.resolved" .
      swift build --disable-automatic-resolution -c release --product xactool -j "${TRIDOCK_JOBS:-2}" >&2
      install -m 755 .build/release/xactool "$temp/xactool"
      mv "$temp/xactool" "$binary"
    fi
    echo "$binary"
    ;;
  *) echo "usage: bash install.sh ld64|assets" >&2; exit 2 ;;
esac
