#!/usr/bin/env bash
# Cross-distro Linux system package bootstrap for TriDock containers/hosts.
# Supports Debian/Ubuntu (apt-get) and RHEL 9 / Rocky / AlmaLinux / Fedora (dnf/yum).
set -euo pipefail
[[ -r /etc/os-release ]] || { echo 'missing /etc/os-release' >&2; exit 2; }
# shellcheck disable=SC1091
. /etc/os-release
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

group=${1:-}
case "$group" in
  ios-unit|ios-swift|ios-pods|ios-cross|ios|android|harmony|all) ;;
  *) echo 'unknown package group' >&2; exit 2 ;;
esac

if command -v apt-get >/dev/null 2>&1; then
  if [[ -n ${UBUNTU_MIRROR:-} ]]; then
    if [[ -e /etc/apt/sources.list.d/ubuntu.sources ]]; then
      sed -i -E "s@(archive|security|ports).ubuntu.com@$UBUNTU_MIRROR@g" /etc/apt/sources.list.d/ubuntu.sources
    elif [[ -e /etc/apt/sources.list ]]; then
      sed -i -E "s@(archive|security|ports).ubuntu.com@$UBUNTU_MIRROR@g" /etc/apt/sources.list
    fi
  fi
  apt=(apt-get -o Acquire::Retries=2 -o Acquire::http::Timeout=25 -o Acquire::https::Timeout=35)
  updated=0
  ensure_packages() {
    local pkg
    local missing=()
    for pkg in "$@"; do
      if [[ $(dpkg-query -W -f='${db:Status-Status}' "$pkg" 2>/dev/null || :) != installed ]]; then
        missing+=("$pkg")
      fi
    done
    if ((${#missing[@]}==0)); then return; fi
    if ((updated==0)); then "${apt[@]}" update -qq; updated=1; fi
    echo "Installing ${missing[*]}"
    "${apt[@]}" install -y -qq --no-install-recommends "${missing[@]}" >/dev/null
  }
  ensure_llvm_apt() {
    local codename=${VERSION_CODENAME:-}
    if [[ $ID == ubuntu && $codename != resolute && ! -x /usr/lib/llvm-22/bin/clang ]]; then
      local key
      key=$(mktemp)
      curl -fSsL --retry 2 --max-time 60 https://apt.llvm.org/llvm-snapshot.gpg.key -o "$key"
      echo "8b2a587ffd672c4687e7581dad4b2f6c1bb2ad6b480cd9771ba2ff48e0b8c75d  $key" | sha256sum -c -
      install -m 644 "$key" /usr/share/keyrings/tridock-llvm.asc
      rm -f "$key"
      echo "deb [signed-by=/usr/share/keyrings/tridock-llvm.asc] https://apt.llvm.org/$codename/ llvm-toolchain-$codename-22 main" > /etc/apt/sources.list.d/tridock-llvm.list
      "${apt[@]}" update -qq
      updated=1
    elif [[ $ID == debian && -n $codename && ! -x /usr/lib/llvm-22/bin/clang ]]; then
      local key
      key=$(mktemp)
      curl -fSsL --retry 2 --max-time 60 https://apt.llvm.org/llvm-snapshot.gpg.key -o "$key"
      echo "8b2a587ffd672c4687e7581dad4b2f6c1bb2ad6b480cd9771ba2ff48e0b8c75d  $key" | sha256sum -c -
      install -m 644 "$key" /usr/share/keyrings/tridock-llvm.asc
      rm -f "$key"
      echo "deb [signed-by=/usr/share/keyrings/tridock-llvm.asc] https://apt.llvm.org/$codename/ llvm-toolchain-$codename-22 main" > /etc/apt/sources.list.d/tridock-llvm.list
      "${apt[@]}" update -qq
      updated=1
    fi
    ensure_packages clang-22 lld-22 llvm-22
  }
  case "$group" in
    ios-unit) ensure_packages libgnustep-base-dev make ruby ruby-minitest; exit ;;
    ios-swift)
      if ((updated==0)); then "${apt[@]}" update -qq; updated=1; fi
      curl_pkg=libcurl4
      apt-cache show libcurl4t64 >/dev/null 2>&1 && curl_pkg=libcurl4t64
      ensure_packages ruby gnupg libncurses6 libtinfo6 libsqlite3-0 libatomic1 "$curl_pkg" libxml2-dev
      exit ;;
    ios-pods)
      if ((updated==0)); then "${apt[@]}" update -qq; updated=1; fi
      curl_pkg=libcurl4
      curl_gnutls=libcurl3-gnutls
      apt-cache show libcurl4t64 >/dev/null 2>&1 && curl_pkg=libcurl4t64
      apt-cache show libcurl3t64-gnutls >/dev/null 2>&1 && curl_gnutls=libcurl3t64-gnutls
      ensure_packages curl ca-certificates python3 python3-pip python3-dev unzip zip git openssh-client pigz perl build-essential libffi-dev zlib1g-dev libyaml-dev "$curl_pkg" "$curl_gnutls"
      exit ;;
    ios-cross)
      if ((updated==0)); then "${apt[@]}" update -qq; updated=1; fi
      curl_pkg=libcurl4
      curl_gnutls=libcurl3-gnutls
      apt-cache show libcurl4t64 >/dev/null 2>&1 && curl_pkg=libcurl4t64
      apt-cache show libcurl3t64-gnutls >/dev/null 2>&1 && curl_gnutls=libcurl3t64-gnutls
      ensure_packages curl ca-certificates python3 python3-pip python3-dev unzip zip git openssh-client pigz zstd perl build-essential libffi-dev zlib1g-dev libyaml-dev libssl-dev libminizip-dev "$curl_pkg" "$curl_gnutls"
      ensure_llvm_apt
      exit ;;
  esac
  ensure_packages curl ca-certificates python3 python3-pip python3-dev unzip zip git pigz zstd
  if [[ $group == ios || $group == all ]]; then
    ensure_llvm_apt
    curl_pkg=libcurl4
    curl_gnutls=libcurl3-gnutls
    apt-cache show libcurl4t64 >/dev/null 2>&1 && curl_pkg=libcurl4t64
    apt-cache show libcurl3t64-gnutls >/dev/null 2>&1 && curl_gnutls=libcurl3t64-gnutls
    ensure_packages perl build-essential libffi-dev zlib1g-dev libyaml-dev libssl-dev libminizip-dev "$curl_pkg" "$curl_gnutls" fontconfig fonts-dejavu-core adwaita-icon-theme libcairo2 libpango-1.0-0 librsvg2-2 libsqlite3-0
  fi
  if [[ $group != ios ]]; then
    ensure_packages openjdk-17-jdk-headless libgl1 libx11-6
  fi
elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
  pm=$(command -v dnf || command -v yum)
  ensure_rpm_packages() {
    local pkg missing=()
    for pkg in "$@"; do
      rpm -q "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
    done
    if ((${#missing[@]}==0)); then return; fi
    echo "Installing ${missing[*]}"
    "$pm" install -y -q "${missing[@]}" >/dev/null
  }
  ensure_optional_rpm_packages() {
    local pkg
    for pkg in "$@"; do
      if rpm -q "$pkg" >/dev/null 2>&1; then continue; fi
      if "$pm" list --available "$pkg" >/dev/null 2>&1; then
        "$pm" install -y -q "$pkg" >/dev/null || true
      fi
    done
  }
  verify_rpm_llvm() {
    local ver=""
    if command -v clang >/dev/null 2>&1; then
      ver=$(clang --version 2>/dev/null | sed -nE 's/.*clang version ([0-9]+).*/\1/p' | head -n 1)
    fi
    if [[ -z $ver || $ver -lt 21 ]]; then
      echo "ERROR: iOS cross-compilation requires clang/lld >= 21, but system repository provides '${ver:-none}'." >&2
      echo "Hint: Provide LLVM 22 in PATH or run iOS cross builds inside an Ubuntu 24.04/26.04 container/runtime." >&2
      exit 3
    fi
  }
  case "$group" in
    ios-unit) ensure_rpm_packages make ruby; exit ;;
    ios-swift) ensure_rpm_packages ruby gnupg2 ncurses-libs sqlite-libs libatomic libcurl libxml2-devel; exit ;;
    ios-pods)
      ensure_rpm_packages curl ca-certificates python3 python3-pip python3-devel unzip zip git openssh-clients pigz perl gcc gcc-c++ make libffi-devel zlib-devel libyaml-devel libcurl openssl-devel
      exit ;;
    ios-cross)
      ensure_rpm_packages curl ca-certificates python3 python3-pip python3-devel unzip zip git openssh-clients pigz zstd clang lld llvm gcc gcc-c++ make libffi-devel zlib-devel libyaml-devel libcurl openssl-devel
      ensure_optional_rpm_packages minizip-devel minizip-compat-devel
      verify_rpm_llvm
      exit ;;
  esac
  ensure_rpm_packages curl ca-certificates python3 python3-pip python3-devel unzip zip git pigz zstd
  if [[ $group == ios || $group == all ]]; then
    ensure_rpm_packages clang lld llvm openssh-clients gcc gcc-c++ make libffi-devel zlib-devel libyaml-devel libcurl openssl-devel fontconfig dejavu-sans-fonts cairo pango librsvg2 sqlite-libs
    ensure_optional_rpm_packages minizip-devel minizip-compat-devel
    verify_rpm_llvm
  fi
  if [[ $group != ios ]]; then
    ensure_rpm_packages java-17-openjdk-headless mesa-libGL libX11
  fi
else
  echo "unsupported Linux package manager (need apt-get, dnf, or yum)" >&2
  exit 2
fi
