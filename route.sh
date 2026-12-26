#!/bin/sh
set -eu
cd "$(dirname "$0")"
root="$(pwd)"
lab="$(cd ../.. && pwd)"
if [ -z "${PCBWORLD_ROOT:-}" ] && [ -d "$lab/vendor/PCBWorld" ]; then
  export PCBWORLD_ROOT="$lab/vendor/PCBWorld"
fi
if [ -z "${PYTHON:-}" ] && [ -x "$lab/.tools/miniforge/envs/pcbworld/bin/python" ]; then
  PYTHON="$lab/.tools/miniforge/envs/pcbworld/bin/python"
fi
if [ "${1:-}" = "--demo" ] || [ "${1:-}" = "--compare-demo" ] || [ "${1:-}" = "--eco-demo" ]; then
  mode="$1"
  shift
  sample="$lab/experiments/full_d3c_292_v32/boards/0520_RGBMatrixPanelCPLD-PhotonBackpack_RGBMatrixPanel_CPLD_negative_pfcdrr.kicad_pcb"
  if [ ! -f "$sample" ]; then echo "Missing D3 0520 checkpoint. Start without --demo to import your board." >&2; exit 1; fi
  if [ "$mode" = "--eco-demo" ]; then
    set -- --workspace "$root/.route-data/eco" --port 8744 --sample "$sample" \
      --name RGB_Matrix_Move.kicad_pcb --demo-eco "$@"
  elif [ "$mode" = "--compare-demo" ]; then
    set -- --workspace "$root/.route-data/comparison" --port 8742 --sample "$sample" \
      --name RGB_Matrix_ECO.kicad_pcb --demo-gap --net /TCK --net /IRDA --net /TMS "$@"
  else
    set -- --sample "$sample" --name RGB_Matrix_Controller.kicad_pcb --net /TCK --net /TDI --net /TDO --net /TMS --net /IRDA "$@"
  fi
fi
exec "${PYTHON:-python3}" -B "$root/route/app.py" "$@"
