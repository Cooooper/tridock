#!/usr/bin/env bash
# Optional Linux IPA/Mach-O signer (zsign). Installed on demand only when signing IPAs.
set -euo pipefail
home=${TRIDOCK_HOME:-"$PWD/.tridock"}
bin="$home/zsign-targets/bin/zsign"
revision=$(sha256sum "$(dirname "$0")/zsign_targets.py" | cut -d' ' -f1)
ready(){
  [[ -x $1 && -f $1.revision && $(cat "$1.revision") == "$revision" ]] && "$1" -v >/dev/null 2>&1
}
if ready "$bin"; then echo "zsign ready"; exit 0; fi
[[ ${1:-check} == apply ]] || exit 1
mkdir -p "$home"
exec 9>"$home/.lock-zsign"
flock 9
if ready "$bin"; then exit 0; fi
stage=$(mktemp -d "$home/.zsign.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
ver=0.7
url="${GH_RELEASE_PROXY:-}https://github.com/zhlynn/zsign/archive/refs/tags/v${ver}.tar.gz"
if [[ -n ${TRIDOCK_ZSIGN_SOURCE:-} ]]; then
  cp "$TRIDOCK_ZSIGN_SOURCE" "$stage/zsign.tar.gz"
else
  curl -fsSL --retry 2 --max-time 120 "$url" -o "$stage/zsign.tar.gz"
fi
echo "013b53ff4c5366c6f7f69288e0feff0bcb078968287525844cb855952448463c  $stage/zsign.tar.gz" | sha256sum -c -
mkdir -p "$stage/src" "$stage/out/bin"
tar xzf "$stage/zsign.tar.gz" -C "$stage/src" --strip-components=1
python3 -E -S "$(dirname "$0")/zsign_targets.py" "$stage/src"
(
  cd "$stage/src"
  g++ -O3 -std=c++11 -Wno-unused-result src/*.cpp src/common/*.cpp \
    -Isrc -Isrc/common -I/usr/include/minizip -lcrypto -lminizip -lz \
    -o "$stage/out/bin/zsign"
)
echo "$revision" >"$stage/out/bin/zsign.revision"
ready "$stage/out/bin/zsign"
mkdir -p "$home/zsign-targets"
rm -rf "$home/zsign-targets.old"
if [[ -e $home/zsign-targets/bin ]]; then mv "$home/zsign-targets/bin" "$home/zsign-targets.old"; fi
mv "$stage/out/bin" "$home/zsign-targets/bin"
rm -rf "$home/zsign-targets.old"
echo "zsign installed: $bin"
