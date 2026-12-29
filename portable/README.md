# TriDock Portable

Run one behavior contract against independent implementations on Linux. The example compiles the same pricing rule in Objective-C, Java and TypeScript. Each executable receives the case arguments as strings and emits one JSON value. An independent expected value catches cases where every implementation makes the same mistake.

## Quick start

Run in a writable copy of the portable directory. From an installed CLI, run `KIT=$(tridock root)` then `work=$(mktemp -d) && cp -R "$KIT/portable" "$work/demo" && cd "$work/demo"`. An independent source export already contains this directory.

Use a disposable Ubuntu 22.04 x86-64 machine. The demo runs trusted source files with the host's privileges. It has no sandbox. The Python runner uses the standard library. The demo uses system packages and does not download a mobile SDK.

```sh
apt-get update
apt-get install -y python3 clang libgnustep-base-dev openjdk-17-jdk-headless nodejs node-typescript
python3 -m unittest discover -s .
bash demo.sh out
```

The demo compiles each source in a temporary directory. Reports are written to out/objc.json, out/java.json and out/ts.json. Each implementation runs four cases. Successful comparison prints an empty failures array and exits with zero.

## Add a backend

Write a JSON list matching example/cases.json. Every row needs a unique string id, an array of string args and an expected JSON value. Keep each case independent. Pass a trusted binary or interpreter and its fixed arguments after the report path. The runner appends the case arguments without shell expansion. Each case gets a fresh process with a ten-second timeout. Avoid confidential values in inputs or output.

```sh
python3 contract.py cases.json my_source.c my_backend result.json ./my_program
python3 compare.py cases.json result.json --require my_backend
```

Use multiple report paths before --require and list all required backend names after it. The comparison checks the case file digest, backend names, case IDs, order and actual values against the original contract. Numeric comparison is exact. Booleans are distinct from numbers. Source SHA-256 records the selected input file only. It cannot authenticate a build or cover generated code, headers or transitive dependencies.

## Scope

Use this for deterministic logic. GNUstep Base supplies Objective-C Foundation functionality. Java runs on the JVM. TypeScript compiles to JavaScript for Node.js. A pass describes these hosts only. Platform UI, signing, target ABI, permissions and application lifecycle require separate tests. A process per case also precludes testing shared state across cases.

This source snapshot is for review. No distribution license has been selected. No external runtime, SDK or binary is included.
