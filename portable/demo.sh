#!/usr/bin/env bash
# Compile unmodified portable sources with Linux toolchains. No SDK fetches.
set -euo pipefail
out=${1:-out}
mkdir -p "$out"
out=$(cd "$out" && pwd)
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
spec=example/cases.json
clang -I/usr/include/GNUstep -fconstant-string-class=NSConstantString -fobjc-exceptions -I"$(gcc -print-file-name=include)" \
  example/main.m example/TDFare.m -o "$work/fare" -lgnustep-base -lobjc
javac -d "$work" example/Fare.java example/Main.java
tsc --module commonjs --target es2017 --outDir "$work" example/Fare.ts
cp example/main.js "$work/"
rc=0
python3 contract.py "$spec" example/TDFare.m gnustep "$out/objc.json" "$work/fare" || rc=1
python3 contract.py "$spec" example/Fare.java jvm "$out/java.json" java -cp "$work" Main || rc=1
python3 contract.py "$spec" example/Fare.ts node "$out/ts.json" node "$work/main.js" || rc=1
python3 compare.py "$spec" "$out"/{objc,java,ts}.json --require gnustep jvm node
exit "$rc"
