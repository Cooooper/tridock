#!/usr/bin/env bash
set -euo pipefail
cd "$WORK/harmony"
case "$1" in
module)
    ohpm install
    hvigorw --no-daemon assembleHar --mode module -p module=boarding@default
    cp boarding/build/default/outputs/default/boarding.har "$OUT/"
    ;;
unit)
    compiler="$DEVECO_SDK_HOME/default/openharmony/ets/build-tools/ets-loader/node_modules/typescript/bin/tsc"
    tar -tf "$OUT/boarding.har" | head -40
    tar -xOf "$OUT/boarding.har" package/src/main/ts/Boarding.ts > "$WORK/Boarding.ts"
    cmp "$WORK/Boarding.ts" boarding/src/main/ts/Boarding.ts
    node "$compiler" --target ES2019 --module commonjs --skipLibCheck --outDir "$WORK/ts" "$WORK/Boarding.ts"
    node tests/test.cjs "$WORK/ts/Boarding.js" "$OUT/cases.json"
    ;;
app)
    # No source project in the consumer checkout. Only the HAR may satisfy the import.
    mkdir -p "$WORK/consumer"
    cp -R AppScope entry hvigor hvigorfile.ts oh-package.json5 build-profile.json5 "$WORK/consumer/"
    cd "$WORK/consumer"
    rm -rf entry/oh_modules entry/oh-package-lock.json5 entry/build
    cp "$OUT/boarding.har" .
    python3 - <<'PY'
import json,pathlib
p=pathlib.Path('build-profile.json5')
cfg=json.loads(p.read_text())
cfg['modules']=[m for m in cfg['modules'] if m['name']=='entry']
p.write_text(json.dumps(cfg))
p=pathlib.Path('entry/oh-package.json5')
p.write_text(p.read_text().replace('file:../boarding','file:../boarding.har'))
PY
    ohpm install
    hvigorw --no-daemon assembleApp --mode project -p product=default
    cp entry/build/default/outputs/default/entry-default-unsigned.hap "$OUT/boarding.hap"
    cp build/outputs/default/*-default-unsigned.app "$OUT/boarding.app"
    ;;
*) exit 2;;
esac
