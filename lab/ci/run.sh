#!/usr/bin/env bash
set -euo pipefail
[[ $(uname -sm) == "Linux x86_64" ]] || exit 2
export KIT="$PWD/scripts" TRIDOCK_HOME="$PWD/.tridock" WORK="$PWD/.tridock/boarding" OUT="$PWD/out/$1"
export GH_RELEASE_PROXY="${GH_RELEASE_PROXY:-}"
mkdir -p "$WORK" "$OUT"
case "$1" in
ios)
    export PATH="$TRIDOCK_HOME/isim/bin:/usr/lib/llvm-22/bin:$PATH"
    bash scripts/setup.sh ios
    ;;
harmony)
    bash scripts/ubuntu.sh harmony
    export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
    bash scripts/setup.sh harmony
    clt="$TRIDOCK_HOME/harmony/command-line-tools"
    export NODE_HOME="$clt/tool/node" DEVECO_SDK_HOME="$clt/sdk"
    export PATH="$NODE_HOME/bin:$clt/bin:$clt/hvigor/bin:$clt/ohpm/bin:$PATH"
    ;;
android) ;;
*) exit 2;;
esac
git -c safe.directory="$PWD" rev-parse HEAD |tee "$OUT/revision.txt"
uname -sm > "$OUT/platform.txt"
python3 lab/generate.py --check
cp -R "lab/$1" lab/cases.json "$WORK/"
cp lab/cases.json "$OUT/contract.json"
source native/gate.sh
for phase in module unit app; do
    stage "$phase" bash "lab/ci/$1.sh" "$phase"
done
stage audit python3 lab/check.py "$1" "$OUT"
(cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
