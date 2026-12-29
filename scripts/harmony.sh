#!/usr/bin/env bash
set -euo pipefail
src="$PWD/samples/harmony"
case "$1" in
module)
  cp -R "$src" "$WORK/project"
  if [[ -n ${TRIDOCK_MODULE_RUN_ID:-} ]]; then
    python3 -E -S - "$WORK/project/fare/oh-package.json5" "$TRIDOCK_MODULE_RUN_ID" <<'PYVERSION'
import json,sys
from pathlib import Path
from types import SimpleNamespace
from scripts.module_publish import execute
p=Path(sys.argv[1])
spec=json.loads(p.read_text())
spec.update(execute(SimpleNamespace(action='version',base=spec['version'],run_id=sys.argv[2])))
p.write_text(json.dumps(spec))
PYVERSION
  fi
  cd "$WORK/project"
  ohpm install
  hvigorw --no-daemon assembleHar --mode module -p module=fare@default
  cp fare/build/default/outputs/default/fare.har "$OUT/fare.har"
  ;;
test)
  compiler="$DEVECO_SDK_HOME/default/openharmony/ets/build-tools/ets-loader/node_modules/typescript/bin/tsc"
  node "$compiler" --target ES2019 --module commonjs --skipLibCheck --outDir "$WORK/ts" "$src/fare/src/main/ts/Fare.ts"
  node "$src/tests/test.cjs" "$WORK/ts/Fare.js"
  ;;
app)
  cd "$WORK/project"
  hvigorw --no-daemon assembleApp --mode project -p product=default
  cp entry/build/default/outputs/default/entry-default-unsigned.hap "$OUT/portal-unsigned.hap"
  cp build/outputs/default/*-default-unsigned.app "$OUT/portal-unsigned.app"
  unzip -Z1 "$OUT/portal-unsigned.app" | grep '^entry-default.hap$'
  unzip -Z1 "$OUT/portal-unsigned.hap" | grep '^ets/modules.abc$'
  ;;
*) exit 2;;
esac
