#!/usr/bin/env bash
# Optional compiler for Swift targets. Objective-C builds do not require it.
# Auto-detects Linux distribution from /etc/os-release (Ubuntu 22/24/26, Debian 12,
# RHEL 9 / Rocky / AlmaLinux -> ubi9, Fedora 41).
set -euo pipefail
os=$(uname -s)
arch=$(uname -m)
[[ $os == Linux && ($arch == x86_64 || $arch == aarch64) ]] || exit 2
home=${TRIDOCK_HOME:-"$PWD/.tridock"}
ver=${TRIDOCK_SWIFT_VERSION:-6.4.4}
root="$home/swift-$ver"

detect_swift_distro() {
  if [[ -n ${TRIDOCK_SWIFT_DISTRO:-} ]]; then
    if [[ $TRIDOCK_SWIFT_DISTRO == *:* ]]; then
      echo "$TRIDOCK_SWIFT_DISTRO"
    else
      echo "${TRIDOCK_SWIFT_DISTRO}:${TRIDOCK_SWIFT_DISTRO}"
    fi
    return
  fi
  local id="" version_id="" id_like=""
  if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    id=${ID:-}
    version_id=${VERSION_ID:-}
    id_like=${ID_LIKE:-}
  fi
  case "$id" in
    ubuntu)
      case "$version_id" in
        22.04*) echo "ubuntu2204:ubuntu22.04" ;;
        26.04*) echo "ubuntu2604:ubuntu26.04" ;;
        *)      echo "ubuntu2404:ubuntu24.04" ;;
      esac ;;
    debian)
      echo "debian12:debian12" ;;
    fedora)
      echo "fedora41:fedora41" ;;
    alinux|rhel|rocky|almalinux|centos|ol|anolis)
      echo "ubi9:ubi9" ;;
    *)
      if [[ "$id_like" == *debian* ]]; then
        echo "debian12:debian12"
      elif [[ "$id_like" == *rhel* || "$id_like" == *fedora* ]]; then
        echo "ubi9:ubi9"
      else
        echo "ubuntu2404:ubuntu24.04"
      fi ;;
  esac
}

ready(){
  [[ -x $1/usr/bin/swift-frontend && -x $1/usr/bin/swiftc ]] &&
    "$1/usr/bin/swift-frontend" --version 2>&1 | grep -F "Swift version $ver"
}
if ready "$root"; then echo "Swift $ver ready"; exit 0; fi
[[ ${1:-check} == apply ]] || exit 1
mkdir -p "$home"
exec 9>"$home/.lock-swift"
flock 9
if ready "$root"; then exit 0; fi
stage=$(mktemp -d "$home/.swift.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT

distro_pair=$(detect_swift_distro)
distro_dir=${distro_pair%%:*}
distro_suf=${distro_pair#*:}
# Verify host glibc compatibility before downloading ubi9/ubuntu2404+ binaries
host_glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null | awk '{print $2}' || true)
if [[ $distro_dir == ubi9 && -n $host_glibc ]]; then
  if python3 -c "import sys; v=tuple(int(x) for x in '$host_glibc'.split('.')[:2]); sys.exit(0 if v >= (2, 34) else 1)" 2>/dev/null; then
    :
  else
    echo "ERROR: Swift '$distro_dir' requires glibc >= 2.34, but this host has glibc $host_glibc." >&2
    echo "Hint: Run inside an Ubuntu 24.04/26.04 container/runtime or set TRIDOCK_SWIFT_DISTRO to a matching build." >&2
    exit 3
  fi
fi
if [[ $arch == aarch64 ]]; then
  rel="swift-$ver-RELEASE-${distro_suf}-aarch64"
  official_url="https://download.swift.org/swift-$ver-release/${distro_dir}-aarch64/swift-$ver-RELEASE/$rel.tar.gz"
else
  rel="swift-$ver-RELEASE-${distro_suf}"
  official_url="https://download.swift.org/swift-$ver-release/${distro_dir}/swift-$ver-RELEASE/$rel.tar.gz"
fi
url="$official_url"
if [[ -n ${TRIDOCK_SWIFT_MIRROR:-} ]]; then
  url="${TRIDOCK_SWIFT_MIRROR%/}/$rel.tar.gz"
fi
cache="$home/downloads"
mkdir -p "$cache"
tarball="$cache/$rel.tar.gz"
echo "Installing Swift $ver ($rel) from $url"
curl -fSL -C - --max-time 900 --retry 3 "$url" -o "$tarball"
if [[ -n ${TRIDOCK_SWIFT_SHA256:-} ]]; then
  echo "$TRIDOCK_SWIFT_SHA256  $tarball" | sha256sum -c -
else
  gpgv_bin=$(command -v gpgv || command -v gpgv2 || true)
  [[ -n $gpgv_bin ]] || { echo "ERROR: gpgv/gpgv2 is required to verify Swift signature (or provide TRIDOCK_SWIFT_SHA256)" >&2; exit 2; }
  curl -fsSL --max-time 30 --retry 2 "$official_url.sig" -o "$stage/swift.tar.gz.sig"
  curl -fsSL --compressed --max-time 30 --retry 2 https://www.swift.org/keys/all-keys.asc | gpg --dearmor >"$stage/keys.gpg"
  "$gpgv_bin" --keyring "$stage/keys.gpg" "$stage/swift.tar.gz.sig" "$tarball"
fi
mkdir "$stage/tool"
if command -v pigz >/dev/null 2>&1; then
  tar --use-compress-program=pigz -xf "$tarball" -C "$stage/tool" --strip-components=1
else
  tar xzf "$tarball" -C "$stage/tool" --strip-components=1
fi
ready "$stage/tool"
if [[ -e $root ]]; then mv "$root" "$stage/old"; fi
if ! mv "$stage/tool" "$root"; then
    if [[ -d $stage/old ]]; then mv "$stage/old" "$root"; fi
    exit 1
fi
