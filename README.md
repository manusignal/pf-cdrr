# PF-CDRR + OctiEngine: Breaking the 40% Irreversibility Wall in Engine-Grounded PCB Routing

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-teal.svg)](LICENSE)
[![PCBWorld-Bench D3](https://img.shields.io/badge/PCBWorld--Bench_D3-90.84%25_(615%2F677)-brightgreen.svg)](#headline-results-all-677-official-pcbworld-bench-d3-boards)
[![Zero-KiCad C++17](https://img.shields.io/badge/Zero--KiCad_C%2B%2B17-76.96%25_(521%2F677)-blue.svg)](#zero-kicad-apache-20-kernel-octi_engine-v3--240-kb-webassembly)
[![WebAssembly](https://img.shields.io/badge/WebAssembly-240_KB_Client--Side-purple.svg)](#live-240-kb-webassembly-browser-router)

**PF-CDRR + MACRO-MCTS + OctiEngine** is an Apache-2.0 multi-layer PCB autorouting suite combining:
1. **`PF-CDRR v3.2 + MACRO-MCTS`** — Three-tier reversible routing (C++17 PathFinder → 1-step Conflict-Directed Rip-Up → **multi-step non-monotonic UCB1 Tree Search over 6 reversible macro-actions & Topological Conflict Graphs**), achieving **`615/677 (90.84%)` Clean Pass** (`82.53%` on hard `D3-C`) across all 677 official `PCBWorld-Bench` boards with **`0` crashes**.
2. **`octi_engine v3` (`clean_core/octi_engine.cpp`)** — A **100% zero-KiCad, zero-GPLv3 Apache-2.0 C++17 continuous push-and-shove kernel** (6-deep spring-relaxation corridor shove, geometric T-junction-safe stub pruning, native coupled diff-pairs, in-memory 2-step Kempe swaps) achieving **`521/677 (76.96%)`** (`97.98%` `D3-A` in `20 ms`, `88.81%` `D3-B` in `1.59 s`, `58.22%` `D3-C` in `18.7 s`) — **beating every published 2026 baseline (`CADET@3`, `GPT-6 Astra`, `PPO@5`, `FreeRouting@5`) on every tier with zero KiCad!**
3. **240 KB Client-Side WebAssembly Router (`web_demo/`)** + **1-Click KiCad 8/9 Action Plugin (`kicad_pfcdrr_plugin/`)** + **Air-Gapped Specctra `.dsn → .ses` ECO Appliance (`appliance/`)** with `0 nm` bit-exact critical-net locking and natural-language ECO constraints.

---

### Real PCB Copper Breakthrough: Non-Monotonic Multi-Step Deadlock Rescue (`MACRO-MCTS`)

![MACRO-MCTS Multi-Step Non-Monotonic Deadlock Rescue on Real PCB Copper](visuals/fig_macro_mcts_copper_rescue.png)

| Uphill `1u → 2u → 1u → 0u` Rescue (`0455 STM32 LQFP-48`) | Greedy One-Pass vs Zero-KiCad C++17 (`0388`, `150 mm`) |
|---|---|
| ![MACRO-MCTS Uphill Rescue](visuals/macro_mcts_nonmonotonic_rescue_0455.gif) | ![Live Race 0388](visuals/race_0388_greedy_vs_zero_kicad.gif) |

| 4-Layer 450-Pad Live Routing (`0621_eeg`, 100% Clean Pass) | 110ms Zero-KiCad Routing (`0400_Chickadee`) |
|---|---|
| ![4L 0621 Live Routing](visuals/timelapse_0621_4L_pfcdrr.gif) | ![0400 Zero-KiCad 110ms](visuals/timelapse_0400_zero_kicad_110ms.gif) |

---

## Headline Results (All 677 Official `PCBWorld-Bench` `D3` Boards)

Evaluated from bare unrouted `.kicad_pcb` files under unmodified official KiCad 9.0.8 DRC (`eval.metrics.evaluate_one(..., reward_config_name="pcbworld_reward", check_angle=45)`). Strict Clean Pass = `routability >= 1.0` AND `drv_errors_and_promoted_count == 0` (promoted codes `{12, 13, 37}`). **`677/677 ok`, `0` crashes** for both `octi_engine v3` and `PF-CDRR + MACRO-MCTS`.

| Tier | Method | Cap | **Strict Clean Pass** | Mean Rout. | Mean WL | Mean Time | Speedup vs. PNS |
|---|---|---:|---:|---:|---:|---:|---:|
| **`D3-A` (99)** | `CADET@1 / @3` (2026) | — | `89.5% / 96.3%` | — | — | `4.2 / 12.3 s` | — |
| **`D3-A` (99)** | **Zero-KiCad `octi_engine v3` (Apache-2.0)** | 15 s | **`97/99 (97.98%)`** | **`100.0%`** | **`146.7 mm`** | **`0.020 s`** | **`21.2×`** |
| **`D3-A` (99)** | **`PF-CDRR v3.2` (KiCad PNS)** | 30 s | **`98/99 (98.99%)`** | `99.78%` | `149.0 mm` | `0.73 s` | `1.0×` |
| **`D3-B` (286)** | `GPT-6 Astra / CADET@3 / FR@5` (2026) | — | `56.0% / 79.8% / 76.5%` | — | — | `491.7 / 47.6 s / —` | — |
| **`D3-B` (286)** | **Zero-KiCad `octi_engine v3` (Apache-2.0)** | 25 s | **`254/286 (88.81%)`** | `99.43%` | **`475.6 mm`** | **`1.59 s`** | **`7.2×`** |
| **`D3-B` (286)** | **`PF-CDRR v3.2` (KiCad PNS)** | 45 s | **`276/286 (96.50%)`** | **`99.66%`** | `499.9 mm` | `4.16 s` | `1.0×` |
| **`D3-C` (292)** | `PPO@5 / KRT / FR@1 / FR@5` (2026) | 1,800 s | `2.0% / 8.2% / 28.5% / 48.4%` | — | — | `≤1,800 / 9,000 s` | — |
| **`D3-C` (292)** | **Zero-KiCad `octi_engine v3` (Apache-2.0)** | 45 s | **`170/292 (58.22%)`** | `96.21%` | **`1,484.7 mm`** | **`18.73 s`** | **`5.4×`** |
| **`D3-C` (292)** | **`PF-CDRR v3.2` (Single / Anytime)** | ≤420 s | `214 (73.29%) / 230 (78.77%)` | `97.74%` | `1,964.4 mm` | `49.3 / 105.6 s` | `1.0×` |
| **`D3-C` (292)** | **`PF-CDRR v3.2 + MACRO-MCTS` (Tier 3)** | +90 s | **`241/292 (82.53%)`** | **`97.92%`** | — | `+8.5 s avg` | — |
| **All `D3` (677)** | **Zero-KiCad `octi_engine v3` (677/677 ok)** | 15–45 s | **`521/677 (76.96%)`** | `98.12%` | — | **`8.75 s`** | **`5.4–21.2×`** |
| **All `D3` (677)** | **`PF-CDRR v3.2 + MACRO-MCTS` (677/677 ok)** | — | **`615/677 (90.84%)`** | **`98.93%`** | — | — | — |

---

## Live 240 KB WebAssembly Browser Router

Run our exact C++17 continuous push-and-shove engine **100% client-side in your browser** (zero server, zero KiCad):
```bash
cd web_demo && python3 -m http.server 8787
# Open http://127.0.0.1:8787/index.html -> Click "Route Live in WASM"!
```
To rebuild `octi_engine.wasm` from source (requires `emscripten`):
```bash
em++ -O3 -std=c++17 --bind clean_core/octi_wasm.cpp \
  -s WASM=1 -s ALLOW_MEMORY_GROWTH=1 -s MODULARIZE=1 -s EXPORT_NAME=OctiWasmModule \
  -s ENVIRONMENT=web,node -o web_demo/octi_engine.js
```

## 1-Click KiCad 8/9 Action Plugin

Copy `kicad_pfcdrr_plugin/` into your KiCad scripting plugins directory (`~/Documents/KiCad/9.0/scripting/plugins/` on macOS/Windows or `~/.local/share/kicad/9.0/scripting/plugins/` on Linux), set `PFCDRR_ROOT=<path-to-pf-cdrr>`, and click **PF-CDRR + OctiEngine Autorouter** right on KiCad's PCB Editor toolbar!

## Quick Start (CLI & Air-Gapped ECO Appliance)

```bash
# 1. Build C++17 Python extensions (pf_core + clean_core/octi_engine)
make build

# 2. One-command self-test (routes bundled 120-pad 0400_sample.dsn in ~1s with 0 KiCad)
./demo.sh

# 3. Standalone Zero-KiCad routing (.kicad_pcb or blind .dsn -> .ses)
python clean_router.py input.kicad_pcb output.kicad_pcb --project input.kicad_pro --out-ses output.ses
python specctra_eco.py --dsn design.dsn --out-ses routed.ses --engine clean --time-budget 30

# 4. Multi-step MACRO-MCTS deadlock rescue on stalled checkpoints
python macro_mcts.py stalled.kicad_pcb rescued.kicad_pcb --project board.kicad_pro --time-budget 90

# 5. Audited 0nm-locked Specctra ECO repair (KiCad / Altium / Allegro / OrCAD / PADS)
python specctra_eco.py --board routed_4L.kicad_pcb --project board.kicad_pro --out-ses eco.ses \
  --lock-net-pattern "GND|VCC|VDD|CLK|DDR" --eco-rip-net "/SPI_*" --verify-roundtrip
```

## Paper & Citation

Read the full 8-page paper in [`paper.pdf`](paper.pdf) (arXiv LaTeX sources in [`paper/arxiv/`](paper/arxiv/)).

```bibtex
@article{pfcdrr2026,
  title   = {Breaking the 40\% Irreversibility Wall in Engine-Grounded PCB Routing: Reversible Macro-Action Tree Search and a Fast Zero-KiCad C++17 Kernel},
  author  = {PF-CDRR Authors},
  journal = {arXiv preprint},
  year    = {2026}
}
```

## License & Clean-Room Boundary
All authored C++17, WebAssembly, Python, KiCad plugin, and appliance code is licensed under **Apache-2.0**. In zero-KiCad mode (`clean_router.py`, `--engine clean`, `web_demo/octi_engine.wasm`), there is **zero** GPLv3/KiCad runtime dependency.
