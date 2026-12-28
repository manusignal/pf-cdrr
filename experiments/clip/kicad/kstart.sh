W=/private/tmp/routedemo; A=/Users/manusignal/Work/floor/tmp/kicad/m10.0.9/KiCad/KiCad.app; rm -f $W/project/*.lck $W/project/~*
(env HOME=$W KICAD_CONFIG_HOME=$W/cfg KICAD_DOCUMENTS_HOME=$W/docs ROUTE_ADDRESS=http://127.0.0.1:8752 $A/Contents/Applications/pcbnew.app/Contents/MacOS/pcbnew $W/project/RGB_Matrix_Move.kicad_pcb > $W/kicad.log 2>&1 &)
