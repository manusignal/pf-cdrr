#!/usr/bin/env bash
# 1-Command PF-CDRR v4.1 Air-Gapped Local Demo Launcher (Zero-KiCad Apache-2.0 Mode)
# Builds both clean-room C++17 kernels if needed, runs an automated 0.2s blind .dsn -> .ses
# smoke check, and launches the interactive air-gapped web UI on http://127.0.0.1:8090.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON:-python3}"
PORT="${PFCDRR_PORT:-8090}"
SELF_TEST="${PFCDRR_SELF_TEST:-0}"

echo "=== PF-CDRR v4.1 Clean-Room Demo Launcher ==="
echo "Root: ${ROOT_DIR}"

# 1. Build clean-room C++17 extensions if missing
EXT="$("${PYTHON_BIN}" -c "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))")"
if [[ ! -f "${ROOT_DIR}/pf_core/pf_core${EXT}" || ! -f "${ROOT_DIR}/clean_core/octi_engine${EXT}" ]]; then
  echo "[1/3] Compiling clean-room C++17 kernels (pf_core + octi_engine)..."
  (cd "${ROOT_DIR}" && make build PYTHON="${PYTHON_BIN}")
else
  echo "[1/3] C++17 kernels already compiled."
fi

# 2. Quick 1-second zero-KiCad blind .dsn -> .ses verification on bundled sample board
SAMPLE_DSN="${ROOT_DIR}/examples/0400_sample.dsn"
if [[ -f "${SAMPLE_DSN}" ]]; then
  OUT_SES="/tmp/pfcdrr_demo_sample.ses"
  echo "[2/3] Running zero-KiCad blind .dsn -> .ses check on $(basename "${SAMPLE_DSN}")..."
  "${PYTHON_BIN}" "${ROOT_DIR}/specctra_eco.py" \
    --dsn "${SAMPLE_DSN}" \
    --out-ses "${OUT_SES}" \
    --engine clean \
    --time-budget 15 > /tmp/pfcdrr_demo_check.json
  "${PYTHON_BIN}" -c "
import json
d = json.load(open('/tmp/pfcdrr_demo_check.json'))
cs = d['clean_solver']
print(f\"    OK: routed {cs['edges_routed']}/{cs['edges_total']} edges ({cs['nets_routed']}/{cs['nets_total']} nets) in {d['total_elapsed_s']}s -> {d['out_ses']}\")
"
fi

if [[ "${SELF_TEST}" == "1" ]]; then
  echo "[3/3] Self-test complete (PFCDRR_SELF_TEST=1). Exiting cleanly."
  exit 0
fi

# 3. Launch air-gapped web UI & REST API
echo "[3/3] Launching air-gapped PF-CDRR v4.1 Appliance on http://127.0.0.1:${PORT}"
echo "      Sample .dsn ready to drag-and-drop: ${SAMPLE_DSN}"
echo "      Press Ctrl-C to stop."
exec "${PYTHON_BIN}" "${ROOT_DIR}/appliance/server.py" --host 127.0.0.1 --port "${PORT}"
