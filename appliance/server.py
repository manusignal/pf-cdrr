"""PF-CDRR Air-Gapped On-Prem Enterprise Pilot Server (Zero-Dependency Stdlib HTTP + REST API).

Endpoints:
  GET  /                         -> Minimal browser UI for drag-and-drop DSN/SES pilot runs
  GET  /health                   -> Liveness & engine version JSON
  POST /api/v1/route             -> Synchronous/JSON routing & ECO repair job
                                    JSON body: {
                                      "dsn_b64": "...",            # required (or board_b64)
                                      "dsn_name": "board.dsn",
                                      "engine": "clean" | "pns",   # "clean" = 100% Apache-2.0 zero-KiCad C++17; "pns" = PF-CDRR v4 + KiCad PNS
                                      "enable_highspeed": true,    # BGA radial dog-bone + diff-pair + serpentine skew tuning
                                      "allow_hdi_blind_vias": false,
                                      "in_ses_b64": "...",         # optional partial .ses
                                      "lock_nets": [...],          # optional exact net names
                                      "lock_patterns": [...],      # optional regexes (e.g. "CLK|DDR|GND")
                                      "eco_rip_nets": [...],       # optional ECO rip list
                                      "lock_existing": false,
                                      "time_budget_s": 120.0,
                                      "verify_roundtrip": true
                                    }
  GET  /api/v1/jobs/<id>         -> Fetch stored JSON audit certificate for a job
  GET  /api/v1/jobs/<id>/ses     -> Download generated Specctra `.ses` file
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import tempfile
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import eco_copilot  # noqa: E402
import specctra_eco  # noqa: E402

JOBS_DIR = Path(tempfile.gettempdir()) / "pfcdrr_appliance_jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}


INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>PF-CDRR Enterprise Specctra ECO Appliance</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 780px; margin: 40px auto; padding: 0 20px; color: #1b1f23; background: #f8faf9; }
  h1 { color: #0d5c43; margin-bottom: 4px; }
  .sub { color: #555; margin-top: 0; font-size: 14px; }
  .card { background: #fff; border: 1px solid #d9e2de; border-radius: 10px; padding: 20px 24px; margin-top: 18px; box-shadow: 0 2px 8px rgba(0,0,0,0.04); }
  label { display: block; font-weight: 600; margin-top: 12px; font-size: 13px; }
  input[type=text], input[type=number], input[type=file], select { width: 100%; box-sizing: border-box; padding: 8px 10px; margin-top: 4px; border: 1px solid #c5d1cc; border-radius: 6px; font-size: 14px; background: #fff; }
  button { margin-top: 18px; background: #1b7f5c; color: #fff; border: none; padding: 10px 20px; border-radius: 6px; font-size: 14px; font-weight: 600; cursor: pointer; }
  button:disabled { background: #9ab8ad; cursor: wait; }
  pre { background: #0f172a; color: #e2e8f0; padding: 14px; border-radius: 8px; overflow-x: auto; font-size: 12.5px; }
  a.dl { display: inline-block; margin-top: 12px; background: #0d5c43; color: #fff; text-decoration: none; padding: 8px 14px; border-radius: 6px; font-weight: 600; }
</style>
</head>
<body>
  <h1>PF-CDRR v4 — Specctra DSN/SES &amp; High-Speed ECO Appliance</h1>
  <p class="sub">Air-gapped on-prem router &amp; ECO repair engine — zero-training deterministic C++17 (Altium / Allegro / OrCAD / PADS / KiCad compatible)</p>
  <div class="card">
    <label>Specctra Design File (.dsn) *</label>
    <input id="dsnFile" type="file" accept=".dsn"/>
    <label>Natural-Language ECO &amp; Constraint Copilot (Optional — overrides fields below)</label>
    <input id="intentTxt" type="text" placeholder="e.g. Lock all power, ground, and clock nets; rip only SPI; use clean engine in 30s"/>
    <label>Routing Engine Backend</label>
    <select id="engineSel">
      <option value="clean">Clean-Room Zero-KiCad C++17 (Apache-2.0, 15x-100x faster, push-and-shove)</option>
      <option value="pns">PF-CDRR v4 + KiCad PNS (Max D3-C completion, BGA/Diff-Pair/Skew + 0nm ECO locks)</option>
    </select>
    <label>Optional Partial Session (.ses) for ECO / Finishing</label>
    <input id="sesFile" type="file" accept=".ses"/>
    <label>Lock Net Regex Pattern (e.g. GND|VCC|CLK|DDR — preserved bit-exact)</label>
    <input id="lockPat" type="text" placeholder="Optional regex, e.g. GND|VCC|CLK|USB"/>
    <label>ECO Rip-Up Nets (comma-separated, optional)</label>
    <input id="ripNets" type="text" placeholder="Optional, e.g. /BUS_D0, /BUS_D1"/>
    <label>Time Budget (seconds)</label>
    <input id="budget" type="number" value="60" min="5" max="600"/>
    <label><input id="hsMode" type="checkbox" checked/> Enable High-Speed BGA Dog-Bone, Coupled Diff-Pairs &amp; Serpentine Skew Matching (4L+)</label>
    <label><input id="hdiMode" type="checkbox"/> Enable HDI Blind/Buried Microvia Spans (clean engine, 4L+)</label>
    <label><input id="lockEx" type="checkbox"/> Lock all existing routed nets not in ECO rip list</label>
    <button id="runBtn" onclick="submitJob()">Run PF-CDRR &amp; Generate Audited .ses</button>
    <div id="dlBox"></div>
    <pre id="out">Ready. Upload a Specctra .dsn exported from Altium, Allegro, OrCAD, PADS, or KiCad.</pre>
  </div>
<script>
function toB64(file) {
  return new Promise((res, rej) => {
    const r = new FileReader();
    r.onload = () => res(r.result.split(',')[1]);
    r.onerror = rej;
    r.readAsDataURL(file);
  });
}
async function submitJob() {
  const f = document.getElementById('dsnFile').files[0];
  if (!f) { alert('Please select a .dsn file.'); return; }
  const btn = document.getElementById('runBtn');
  const out = document.getElementById('out');
  const dl = document.getElementById('dlBox');
  btn.disabled = true; dl.innerHTML = ''; out.textContent = 'Running PF-CDRR v4 + DRC verification...';
  try {
    const payload = {
      dsn_name: f.name,
      dsn_b64: await toB64(f),
      intent: document.getElementById('intentTxt').value.trim() || null,
      engine: document.getElementById('engineSel').value,
      enable_highspeed: document.getElementById('hsMode').checked,
      allow_hdi_blind_vias: document.getElementById('hdiMode').checked,
      lock_patterns: document.getElementById('lockPat').value.trim() ? [document.getElementById('lockPat').value.trim()] : [],
      eco_rip_nets: document.getElementById('ripNets').value.split(',').map(s => s.trim()).filter(Boolean),
      lock_existing: document.getElementById('lockEx').checked,
      time_budget_s: parseFloat(document.getElementById('budget').value) || 60.0,
      verify_roundtrip: true,
    };
    const sf = document.getElementById('sesFile').files[0];
    if (sf) payload.in_ses_b64 = await toB64(sf);
    const resp = await fetch('/api/v1/route', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) });
    const data = await resp.json();
    if (data.download_url) dl.innerHTML = `<a class="dl" href="${data.download_url}">Download Routed Specctra .ses</a>`;
    const view = Object.assign({}, data); delete view.ses_b64;
    out.textContent = JSON.stringify(view, null, 2);
  } catch (e) {
    out.textContent = 'Error: ' + e;
  } finally {
    btn.disabled = false;
  }
}
</script>
</body>
</html>
"""


class ApplianceHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"[pfcdrr-appliance] {self.address_string()} - {fmt % args}\n")

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(HTTPStatus.OK, {
                "status": "ok",
                "service": "pf-cdrr-specctra-eco-appliance",
                "version": "4.1",
                "air_gapped": True,
                "zero_ml_deterministic_core": True,
                "nl_eco_copilot": True,
                "engines": ["clean", "pns"],
                "highspeed_bga_diffpair": True,
                "hdi_blind_vias": True,
                "supported_inputs": ["specctra_dsn", "specctra_ses", "kicad_pcb"],
            })
            return
        if self.path == "/" or self.path == "/index.html":
            raw = INDEX_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path.startswith("/api/v1/jobs/"):
            parts = self.path.strip("/").split("/")
            job_id = parts[3] if len(parts) >= 4 else ""
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
            if not job:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "job not found"})
                return
            if len(parts) == 5 and parts[4] == "ses":
                ses_path = Path(job["out_ses_path"])
                if not ses_path.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "ses file missing"})
                    return
                raw = ses_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{ses_path.name}"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self._send_json(HTTPStatus.OK, job["audit"])
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path == "/api/v1/parse-intent":
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(clen).decode("utf-8"))
                prompt = str(body.get("intent") or body.get("prompt") or "").strip()
                if not prompt:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing intent/prompt"})
                    return
                board_nets = body.get("board_nets")
                if board_nets is None and (body.get("dsn_b64") or body.get("board_b64")):
                    with tempfile.TemporaryDirectory(prefix="pfcdrr_intent_") as td:
                        if body.get("dsn_b64"):
                            fp = Path(td) / "design.dsn"
                            fp.write_bytes(base64.b64decode(body["dsn_b64"]))
                        else:
                            fp = Path(td) / "board.kicad_pcb"
                            fp.write_bytes(base64.b64decode(body["board_b64"]))
                        board_nets = eco_copilot.extract_net_names_from_file(fp)
                plan = eco_copilot.parse_eco_intent(prompt, board_nets=board_nets)
                self._send_json(HTTPStatus.OK, plan)
            except Exception as e:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"intent parse failed: {e}"})
            return

        if self.path != "/api/v1/route":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            clen = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(clen).decode("utf-8"))
        except Exception as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"invalid JSON payload: {e}"})
            return

        job_id = uuid.uuid4().hex[:12]
        job_dir = JOBS_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()

        try:
            dsn_path = None
            board_path = None
            pro_path = None
            in_ses_path = None

            if body.get("dsn_b64"):
                dsn_name = Path(body.get("dsn_name", "design.dsn")).name
                dsn_path = job_dir / dsn_name
                dsn_path.write_bytes(base64.b64decode(body["dsn_b64"]))
            if body.get("board_b64"):
                board_name = Path(body.get("board_name", "board.kicad_pcb")).name
                board_path = job_dir / board_name
                board_path.write_bytes(base64.b64decode(body["board_b64"]))
            if body.get("project_b64"):
                pro_path = job_dir / "board.kicad_pro"
                pro_path.write_bytes(base64.b64decode(body["project_b64"]))
            if body.get("in_ses_b64"):
                in_ses_path = job_dir / "input_partial.ses"
                in_ses_path.write_bytes(base64.b64decode(body["in_ses_b64"]))

            if dsn_path is None and board_path is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "must provide dsn_b64 or board_b64"})
                return

            stem = (dsn_path or board_path).stem
            out_ses_path = job_dir / f"{stem}_pfcdrr.ses"

            # Optional Natural-Language ECO & Constraint Copilot compilation
            copilot_plan = None
            intent_str = str(body.get("intent") or "").strip()
            if intent_str:
                src_file = dsn_path or board_path
                b_nets = eco_copilot.extract_net_names_from_file(src_file) if src_file else None
                copilot_plan = eco_copilot.parse_eco_intent(intent_str, board_nets=b_nets)

            req_engine = str(
                (copilot_plan["engine"] if copilot_plan else None) or body.get("engine", "pns")
            ).lower()
            if req_engine not in ("pns", "clean"):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "engine must be 'pns' or 'clean'"})
                return

            eff_lock_nets = list(body.get("lock_nets") or [])
            eff_lock_pats = list(body.get("lock_patterns") or [])
            eff_rip_nets = list(body.get("eco_rip_nets") or [])
            eff_lock_ex = bool(body.get("lock_existing", False))
            eff_budget = float(body.get("time_budget_s", 120.0))
            eff_hs = bool(body.get("enable_highspeed", True))
            eff_hdi = bool(body.get("allow_hdi_blind_vias", False))
            if copilot_plan:
                for n in copilot_plan["lock_nets"]:
                    if n not in eff_lock_nets:
                        eff_lock_nets.append(n)
                for p in copilot_plan["lock_patterns"]:
                    if p not in eff_lock_pats:
                        eff_lock_pats.append(p)
                for n in copilot_plan["eco_rip_nets"]:
                    if n not in eff_rip_nets:
                        eff_rip_nets.append(n)
                eff_lock_ex = eff_lock_ex or bool(copilot_plan["lock_existing"])
                eff_budget = float(copilot_plan["time_budget_s"])
                eff_hs = bool(copilot_plan["enable_highspeed"])
                eff_hdi = bool(copilot_plan["allow_hdi_blind_vias"])

            audit = specctra_eco.run_specctra_eco(
                board_path,
                out_ses_path,
                project_path=pro_path,
                dsn_path=dsn_path,
                in_ses_path=in_ses_path,
                lock_nets=eff_lock_nets,
                lock_patterns=eff_lock_pats,
                eco_rip_nets=eff_rip_nets,
                lock_existing=eff_lock_ex,
                time_budget_s=min(eff_budget, 600.0),
                verify_roundtrip=bool(body.get("verify_roundtrip", True)),
                engine=req_engine,
                enable_highspeed=eff_hs,
                allow_hdi_blind_vias=eff_hdi,
            )
            if copilot_plan is not None:
                audit["copilot_plan"] = copilot_plan
            ses_b64 = base64.b64encode(out_ses_path.read_bytes()).decode("ascii")
            resp = {
                "job_id": job_id,
                "status": "completed",
                "download_url": f"/api/v1/jobs/{job_id}/ses",
                "audit_url": f"/api/v1/jobs/{job_id}",
                "wall_s": round(time.monotonic() - t0, 2),
                "audit": audit,
                "ses_b64": ses_b64,
            }
            with _JOBS_LOCK:
                _JOBS[job_id] = {"out_ses_path": str(out_ses_path), "audit": audit}
            self._send_json(HTTPStatus.OK, resp)
        except Exception as e:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"job_id": job_id, "error": str(e)})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()
    srv = ThreadingHTTPServer((args.host, args.port), ApplianceHandler)
    print(f"PF-CDRR Air-Gapped Enterprise Appliance listening on http://{args.host}:{args.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
