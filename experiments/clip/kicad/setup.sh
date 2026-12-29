#!/bin/bash
# Throwaway KiCad 10 with the packaged ManuRouter, for recording. Nothing touches the real KiCad settings.
set -e
T=${CLIP_TMP:-/tmp/manurouter_clip}; W=/private/tmp/routedemo; HERE="$(cd "$(dirname "$0")" && pwd)"
hdiutil attach -readonly -nobrowse -mountpoint $T/kicad/m10.0.9 $T/kicad/k10.0.9.dmg >/dev/null 2>&1 || true
rm -rf $W; mkdir -p $W/cfg $W/docs/KiCad/10.0 $W/project $W/ws; cp $T/intent_ws/project/RGB_Matrix_Move.kicad_{pcb,pro,dru} $W/project/; cp -R $T/dist/ManuRouter $W/ManuRouter
KICAD_DOCUMENTS_HOME=$W/docs $W/ManuRouter/install-plugin; P=$W/docs/KiCad/10.0/scripting/plugins
printf '#!/bin/sh\nexec "%s/ManuRouter/manurouter" --workspace %s/ws --port 8752\n' $W $W > $W/start; chmod +x $W/start; echo "{\"launcher\": \"$W/start\"}" > $P/manurouter/location.json
cp "$HERE/remote_plugin.py" $P/zz_remote.py; cp "$HERE/kicad_controls.py" $W/lib.py
