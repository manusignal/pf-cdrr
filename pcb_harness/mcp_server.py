"""Track 2A (Case 1): Standards-Compliant MCP Server (JSON-RPC 2.0 over stdio) for Reversible PCB Routing.

Works out-of-the-box with Claude Code, Cursor, Antigravity, Gemini CLI, and OpenHands — zero
external MCP SDK dependency required (pure Python stdlib + our Apache-2.0 C++17 OctiEngine)!

Exposes 9 transactional reversible PCB tools:
  - `load_board`          : Load `.kicad_pcb` + `.kicad_pro` into continuous C++17 DRC.
  - `lock_nets`           : Lock critical nets immutable (0 nm drift).
  - `route_initial`       : Run C++17 PathFinder + continuous push-and-shove realization.
  - `inspect_state`       : Get routability, unrouted nets, wirelength, vias, segments.
  - `get_conflict_graph`  : Extract exact soft-A* min-cut Topological Conflict Graph G_c(s).
  - `checkpoint`          : Save lossless bit-exact transactional copper checkpoint.
  - `restore`             : Roll back instantaneously to any saved checkpoint id.
  - `apply_macro_action`  : Execute reversible macro-action (SWAP_CHAIN_STEP, LAYER_FLIP_BLOCKER,
                            CONFLICT_2HOP_SOLVE, LOCAL_PATCH_CARVE, SHOVE_RETRY).
  - `render_zoom`         : Render dark-substrate microscopic multi-layer copper PNG for VLMs.
  - `export_board`        : Prune dangling stubs, 135° miter corners, export `.kicad_pcb` & `.ses`.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pcb_harness.env import PCBReversibleHarness  # noqa: E402
from pcb_harness.floorplan_env import PCBFloorplanRouteHarness  # noqa: E402

SERVER_INFO = {"name": "pf-cdrr-pcb-harness", "version": "1.1.0"}
PROTOCOL_VERSION = "2024-11-05"

TOOLS_SPEC = [
    {
        "name": "load_board",
        "description": "Load a KiCad .kicad_pcb (and optional .kicad_pro) into the zero-KiCad C++17 continuous-DRC PCB harness.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pcb_path": {"type": "string"},
                "pro_path": {"type": "string"},
            },
            "required": ["pcb_path"],
        },
    },
    {
        "name": "lock_nets",
        "description": "Lock critical nets (e.g., GND, +3V3, CLK) so macro-actions never rip or modify them.",
        "inputSchema": {
            "type": "object",
            "properties": {"nets": {"type": "array", "items": {"type": "string"}}},
            "required": ["nets"],
        },
    },
    {
        "name": "route_initial",
        "description": "Run C++17 PathFinder + continuous octilinear push-and-shove routing (~20ms-2s).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "budget_s": {"type": "number", "default": 15.0},
                "allow_shove": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "inspect_state",
        "description": "Inspect current continuous-DRC board state: routability, unrouted nets, wirelength, vias, segments.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_conflict_graph",
        "description": "Extract exact Topological Conflict Graph G_c(s) (soft-A* min-cut blockers + spatial walls) for top stuck nets.",
        "inputSchema": {
            "type": "object",
            "properties": {"max_nets": {"type": "integer", "default": 4}},
        },
    },
    {
        "name": "checkpoint",
        "description": "Save a lossless transactional copper checkpoint and return its integer cp_id.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "restore",
        "description": "Roll back copper state bit-identically to a previously saved checkpoint cp_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"cp_id": {"type": "integer"}},
            "required": ["cp_id"],
        },
    },
    {
        "name": "apply_macro_action",
        "description": "Execute a transactionally reversible topological macro-action (SWAP_CHAIN_STEP, LAYER_FLIP_BLOCKER, CONFLICT_2HOP_SOLVE, LOCAL_PATCH_CARVE, SHOVE_RETRY).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["SWAP_CHAIN_STEP", "LAYER_FLIP_BLOCKER", "CONFLICT_2HOP_SOLVE", "LOCAL_PATCH_CARVE", "SHOVE_RETRY"]},
                "target_net": {"type": "string"},
                "aux_nets": {"type": "array", "items": {"type": "string"}},
                "auto_rollback_on_regress": {"type": "boolean", "default": False},
            },
            "required": ["kind", "target_net"],
        },
    },
    {
        "name": "render_zoom",
        "description": "Render a dark-substrate microscopic multi-layer copper PNG centered on target_net (or full board) for visual inspection.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "net_name": {"type": "string"},
                "out_png": {"type": "string"},
                "pad_mm": {"type": "number", "default": 8.0},
            },
            "required": ["out_png"],
        },
    },
    {
        "name": "export_board",
        "description": "Prune dangling stubs, 135-deg miter corners, and export DRC-clean .kicad_pcb (and optional Specctra .ses).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "out_pcb": {"type": "string"},
                "out_ses": {"type": "string"},
            },
            "required": ["out_pcb"],
        },
    },
    {
        "name": "load_floorplan",
        "description": "Load a .kicad_pcb into the Closed-Loop Floorplan + Routing Co-Design harness (parses movable vs fixed components and courtyards).",
        "inputSchema": {
            "type": "object",
            "properties": {"pcb_path": {"type": "string"}, "pro_path": {"type": "string"}},
            "required": ["pcb_path"],
        },
    },
    {
        "name": "attribute_component_blame",
        "description": "Route current floorplan in fast C++17 octi_engine, extract Conflict Graph G_c(s), and rank movable bottleneck components causing routing deadlocks.",
        "inputSchema": {
            "type": "object",
            "properties": {"budget_s": {"type": "number", "default": 6.0}},
        },
    },
    {
        "name": "move_component",
        "description": "Transactionally move a movable component by (dx_mm, dy_mm) with exact courtyard non-overlap and Edge.Cuts keep-in DRC.",
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string"}, "dx_mm": {"type": "number"}, "dy_mm": {"type": "number"}},
            "required": ["ref", "dx_mm", "dy_mm"],
        },
    },
    {
        "name": "rotate_component",
        "description": "Transactionally rotate a movable component by delta_deg (90/180/270) with courtyard DRC verification.",
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string"}, "delta_deg": {"type": "number"}},
            "required": ["ref", "delta_deg"],
        },
    },
    {
        "name": "solve_codesign",
        "description": "Run automated Closed-Loop Floorplan <-> Conflict-Graph <-> Continuous Routing Co-Design and write verified .kicad_pcb.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "out_pcb": {"type": "string"},
                "max_iters": {"type": "integer", "default": 8},
                "route_budget_s": {"type": "number", "default": 10.0},
            },
            "required": ["out_pcb"],
        },
    },
]


class MCPServer:
    def __init__(self) -> None:
        self.harness = PCBReversibleHarness()
        self.floorplan = PCBFloorplanRouteHarness()

    def dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        h = self.harness
        fp = self.floorplan
        if name == "load_board":
            return h.load_board(args["pcb_path"], args.get("pro_path"))
        if name == "lock_nets":
            return h.lock_nets(args.get("nets", []))
        if name == "route_initial":
            return h.route_initial(float(args.get("budget_s", 15.0)), bool(args.get("allow_shove", True)))
        if name == "inspect_state":
            return h.inspect_state()
        if name == "get_conflict_graph":
            return h.get_conflict_graph(int(args.get("max_nets", 4)))
        if name == "checkpoint":
            return {"cp_id": h.checkpoint()}
        if name == "restore":
            return h.restore(int(args["cp_id"]))
        if name == "apply_macro_action":
            return h.apply_macro_action(
                args["kind"],
                args["target_net"],
                args.get("aux_nets", []),
                auto_rollback_on_regress=bool(args.get("auto_rollback_on_regress", False)),
            )
        if name == "render_zoom":
            return h.render_zoom(args.get("net_name"), args["out_png"], float(args.get("pad_mm", 8.0)))
        if name == "export_board":
            return h.export_board(args["out_pcb"], args.get("out_ses"))
        if name == "load_floorplan":
            return fp.load_board(args["pcb_path"], args.get("pro_path"))
        if name == "attribute_component_blame":
            return {"blamed_components": fp.attribute_component_blame(float(args.get("budget_s", 6.0)))}
        if name == "move_component":
            return fp.move_component(args["ref"], float(args["dx_mm"]), float(args["dy_mm"]))
        if name == "rotate_component":
            return fp.rotate_component(args["ref"], float(args["delta_deg"]))
        if name == "solve_codesign":
            return fp.solve_codesign(
                Path(args["out_pcb"]),
                max_iters=int(args.get("max_iters", 8)),
                route_budget_s=float(args.get("route_budget_s", 10.0)),
            )
        raise ValueError(f"Unknown tool: {name}")

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method")
        req_id = req.get("id")
        if method == "notifications/initialized":
            return None
        try:
            if method == "initialize":
                res = {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                }
            elif method == "tools/list":
                res = {"tools": TOOLS_SPEC}
            elif method == "tools/call":
                params = req.get("params") or {}
                out = self.dispatch_tool(params["name"], params.get("arguments") or {})
                res = {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]}
            elif method == "ping":
                res = {}
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": str(exc), "data": traceback.format_exc()[-600:]},
            }

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                continue
            resp = self.handle_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    MCPServer().serve_stdio()
