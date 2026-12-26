# PF-CDRR: Overcoming Irreversibility and Scale in Engine-Grounded PCB Routing via PathFinder-Guided Conflict-Directed Rip-Up

## Abstract

Recent engine-grounded printed circuit board (PCB) routing benchmarks (`PCBWorld`, `CADET`, `PW-MCTS`) expose two persistent failure modes of sequential learning and classical autorouters on real multi-layer industrial designs: (1) **irreversibility**, where early greedy or RL routing decisions trap later nets behind topological cut-sets, causing sequential policies such as PPO (`2.0%` Clean Pass on `D3-C`) and `CADET` to saturate on medium-to-large boards; and (2) **search and realization cost**, where fine-grained Monte Carlo Tree Search (`PW-MCTS`) incurs `17.9×` wall-clock overhead and classical autorouters (`FreeRouting`) require up to `1,800 s` per pass yet achieve only `28.5%` single-pass (`48.4%` pass@5) Clean Pass on large real designs (`D3-C`).

We present **PF-CDRR**, a standalone, zero-training, 4-stage hybrid router coupling a fast clean-room C++17 2.5D Negotiated-Congestion PathFinder kernel (`pf_core`) with native gridless Push-and-Shove (PNS) realization in KiCad 9.0.8 and closed-loop **Conflict-Directed Rip-Up & Localized Re-Solve (CD-RR)**. Instead of emitting DRC-violating grid geometry or searching segment-by-segment from step zero, PF-CDRR plans globally in `<1 s`, executes gridless octilinear copper natively with incremental copper synchronization and two-phase fine-pitch pad escape, and concentrates search compute selectively at the unrouted failure frontier using soft-obstacle min-cut blocker attribution, deferred-DRC candidate filtering, surgical local segment rip-up for large power nets, and localized multi-net PathFinder re-negotiation.

Evaluated across **all 677 official `PCBWorld-Bench` `D3` boards** under the exact post-hoc KiCad 9.0.8 evaluator (`45°` octilinear check, promoted dangling-copper checks, `0` crashes), a single frozen PF-CDRR binary achieves **`98.99%` (`98/99`)** Clean Pass on `D3-A` in `0.73 s`/board (`149.0 mm` mean wirelength vs. `170 mm` human reference), **`96.50%` (`276/286`)** on `D3-B` in `4.16 s`/board (`499.9 mm` vs. `575 mm` human reference, beating `CADET@3` `79.8%` by `+16.7 pp` at `11.4×` lower latency), and **`73.29%` (`214/292`)** on `D3-C` at a `120 s` budget (`49.26 s` mean — escalating to **`78.77%` (`230/292`)** under a `120 s → 300 s` anytime cap `≤420 s`, beating `FreeRouting@1` `28.5%` at `1,800 s` by `+50.3 pp` and `FreeRouting@5` `48.4%` at `5×1,800 s` by `+30.4 pp`, and reaching **`604/677 = 89.22%`** across all `D3` boards), solving up to **795-pin 4-layer boards** in under 1 minute. A 30-board causal ablation confirms that one-pass routing plateaus at `40.0%–43.3%` even with exact PNS and global PathFinder planning, while closed-loop CD-RR provides a **`+46.7 pp`** Clean Pass leap to `86.7%`. Finally, we demonstrate bit-exact (`0 nm`) critical-net locking and DRC-clean Specctra `.ses` round-trip ECO repair on 4-layer 311-pin and 795-pin designs.

---

## 1. Introduction

Real-world PCB routing is governed by exact continuous geometry, per-net design rule classes (varying track widths, clearances, and via diameters across power, analog, and fine-pitch digital nets), multi-layer via keepouts, and strict post-layout Design Rule Checks (DRC). Recent benchmarks from LG AI Research (`PCBWorld`, 2026; `CADET`, 2026) made a decisive methodological leap by grounding routing directly inside KiCad 9's C++ Push-and-Shove (PNS) engine rather than simplified synthetic grids.

However, empirical results on `PCBWorld-Bench` reveal a stark gap between small/medium boards (`D3-A`/`D3-B`, `≤100` pads) and large real-world multi-layer boards (`D3-C`, `101–2,103` pads, `2–8` copper layers):
1. **Grid-only routers fail geometric realization:** Our falsification experiment running the Rust grid router `KRT` directly on timed-out `D3-C` boards yielded only `25%–75%` routability with `36–407` DRC violations per board because grid cells cannot faithfully represent arbitrary pad orientations, netclass clearances, or tear-drop/via keepouts.
2. **Sequential RL & LLM agents suffer from irreversibility:** Without structured rip-up and re-routing, a single early trace across a TQFP breakout corridor permanently seals off subsequent pins. On `D3-C`, PPO@5 achieves `2.0%` Clean Pass.
3. **Unselective tree search is prohibitively slow:** `PW-MCTS` improves routability via MCTS over routing actions, but incurs `17.9×` wall-clock overhead by branching across already-easy segments rather than targeting topological bottlenecks.
4. **Classical Specctra autorouters (`FreeRouting`) struggle under practical time budgets:** Even with a `1,800 s` timeout per attempt, `FreeRouting` reaches only `28.5%` Clean Pass at pass@1 (`48.4%` at pass@5 = `9,000 s` compute/board) on `D3-C`.

We ask: **Can a clean-room, zero-training algorithm combine classical VLSI negotiated-congestion planning with exact gridless CAD engine execution and frontier-selective conflict-directed rip-up to shatter the `D3-B` and `D3-C` Clean Pass barriers at an order-of-magnitude lower runtime?**

---

## 2. Method: The PF-CDRR Architecture

PF-CDRR decouples *topological congestion planning* (fast on a coarse 2.5D grid in C++) from *exact geometric realization* (gridless octilinear Push-and-Shove in KiCad 9.0.8), closing the loop between them whenever PNS rejects a corridor.

### 2.1 Stage 1: Clean-Room C++17 2.5D Negotiated-Congestion PathFinder (`pf_core`)
We discretize the board bounding box onto an adaptive 2.5D grid (`step ∈ [0.16, 0.40] mm`, capped at `~260×260` per copper layer) populated with static SMD/thru-hole pads and via keepout masks. All initial ratsnest edges are routed simultaneously for up to 22 PathFinder iterations with multiplicative present-sharing penalty `p_fac` and persistent historical congestion `h(c)`. Same-net cell sharing receives a `0.4×` discount, naturally inducing Steiner-like topologies. Stage 1 completes in `4–650 ms` even on 795-pin boards and outputs:
- Globally de-congested multi-layer waypoint corridors per edge;
- Bottleneck-first net ordering (ranked by peak/summed historical congestion `h(c)`), with **wide-net priority promotion** for non-giant power/analog netclasses (`track_width > 1.45× default` or `via_dia > 1.45× default`, `≤25` edges) so wide copper routes before fine-pitch signals narrow available channels.

### 2.2 Stage 2: Fast Pass-1 Native KiCad PNS Realization
Stage 2 executes Stage 1 corridors inside KiCad's gridless PNS engine using exact committed-head coordinate tracking (re-anchoring after every committed via/segment rather than quantized grid centers):
- **O(new) Incremental Copper Synchronization (`CopperSyncer`):** Instead of re-rasterizing thousands of tracks after every edge, only newly committed track/via UUIDs are incrementally added to the C++ occupancy map (`add_committed_copper`).
- **Per-Net Grid Inflation:** Every `route_cluster_astar` query dynamically inflates track and via footprint radii (`extra_track_r`, `extra_via_r`) from the net's KiCad `NetClassInfo` clearance, track width, and via diameter, plus adaptive endpoint pad-clearing radii (`endpoint_clear_mm`).
- **Hotspot-Free PNS Execution:** We eliminate `engine.finish()` from Pass-1/rip-up inner loops (profiling revealed `finish()` consumed `44%` of total wall-clock at `28.9 ms/call`) and restrict unverified Pass-1 routing to DRC-safe Walkaround/Shove modes, skipping per-edge DRC checks until Pass-1 completion.
- **Closed-Loop Congestion Feedback:** Whenever KiCad PNS fails to realize a guided corridor, PF-CDRR injects a localized historical penalty (`add_failure_penalty`) at the failure midpoint so subsequent A* queries detour around true continuous-geometry pinch points.

### 2.3 Stage 3: Frontier-Selective Conflict-Directed Rip-Up & Localized Re-Solve
Compute is spent exclusively on the small remaining unrouted frontier:
1. **Two-Phase Fine-Pitch Pad Escape:** On 0.4–0.5 mm pitch QFP/QFN packages, dropping a breakout via immediately inside a pin row fails. Phase A pulls a **track-only escape stub** on the pad's own layer aligned with the pad's long axis, then runs multi-source cluster A* from the actual stub tip (allowing either same-layer routing or open-space via placement). Phase B falls back to stub + breakout via when surrounded on-layer.
2. **Soft-Obstacle Min-Cut Blocker Attribution:** Running C++ cluster A* with `allow_soft=True` and `allow_pad_escape=True` finds the minimum-cost blocking net set `B` weighted by `(net_track_count + 12 × rip_history[net])` to avoid thrashing. Small/medium blockers (`≤45` segments) undergo full net rip-up; large power/ground planes (`>45` segments) undergo **surgical local segment deletion** within radius `max(4.2 mm, 2.5·via_dia + 2.0 mm)` around exact conflict coordinates.
3. **Deferred-DRC Candidate Filtering (`5×–10×` Speedup):** Rip-up branches are first gated by `build_connectivity()` (`~0.5 ms`); non-improving branches (`u_cand >= u_before`) are immediately discarded without invoking `cleanup_tracks` or incremental DRC (`~30–150 ms`).
4. **DRC-Verified Wide-Net Neck-Down:** When a wide power netclass physically cannot exit a tight SMD pad at full netclass width, Stage 3 attempts a fallback session via `set_track_width` / `set_via_diameter` strictly guarded by incremental KiCad DRC.
5. **Localized Multi-Net PathFinder Re-Solve & Closed-Loop Multi-Restart:** On multi-net deadlocks, up to 10 local tangle nets are stripped and co-re-planned by `pf_core`. If Stage 3 stalls early with `≥22 s` remaining, failure coordinates are permanently accumulated into `h(c)`, stuck nets are promoted to the front of `net_order`, and a global restart executes with perturbed via cost (`14.0 → 8.5 → 22.0`), preserving the best checkpoint monotonically.

### 2.4 Stage 4: Cleanup, Multi-Pass Dangling Repair & Via Polish
Checkpoint-guarded KiCad track cleanup, 2-pass PNS line optimization, 2-pass dangling-stub / pad-graze repair (cleaning or re-routing nets triggering promoted DRC codes `{12, 13}`), and post-Clean-Pass high-via net trimming.

---

## 3. Experimental Evaluation

### 3.1 Setup & Scoring Protocol
We evaluate on **all 677 official boards** of `PCBWorld-Bench` `D3` (`configs/datasets/d3.json`: `99` `D3-A`, `286` `D3-B`, `292` `D3-C`, 2–8 copper layers, 6–2,103 pads). Every board runs in an isolated fresh subprocess (`KICAD_ENGINE_IPC=0`) on an Apple Silicon 12-core workstation (8 parallel workers, CPU-only, zero GPU). Every output board is scored by PCBWorld's unmodified post-hoc KiCad 9.0.8 evaluator (`eval.metrics.evaluate_one(..., reward_config_name="pcbworld_reward", check_angle=45)`). Strict Clean Pass requires `routability == 1.0` AND `drv_errors_and_promoted_count == 0`. Every timeout or error counts as `0` in the denominator.

### 3.2 Full 677-Board Unified Benchmark Results (`PF-CDRR v3.2`)

| Tier | Boards | Budget | OK | **Clean Pass (Strict)** | **Official Test Split** | Mean Rout. | Mean WL (mm) | Mean Vias | Mean Time |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`D3-A`** | 99 | 30 s | 99/99 | **98/99 (`98.99%`)** | **98/99 (`98.99%`)** | `99.78%` | **149.0** | 1.27 | **0.73 s** |
| **`D3-B`** | 286 | 45 s | 286/286 | **276/286 (`96.50%`)** | **10/10 (`100.0%`)** | `99.66%` | **499.9** | 8.08 | **4.16 s** |
| **`D3-C`** | 292 | 120 s | 292/292 | **214/292 (`73.29%`)** | **9/10 (`90.0%`)** | `97.40%` | 1,964.4 | 55.47 | **49.26 s** |
| **Total `D3`** | **677** | — | **677/677** | **588/677 (`86.85%`)** | **117/119 (`98.32%`)** | **`98.70%`** | — | — | **23.11 s** |

**Comparison with Published 2026 Baselines (`PCBWorld` Table 30 & `CADET` Table 1):**
- On **`D3-A`**: PF-CDRR (`98.99%`, `0.73 s`, `149.0 mm` WL) outperforms `CADET@3` (`96.3%`, `12.3 s`), matches/exceeds `FreeRouting@5` (`98.8%`), and beats human reference wirelength (`170 mm`) by `-12.4%`.
- On **`D3-B`**: PF-CDRR (`96.50%`, `4.16 s`, `499.9 mm` WL) beats `CADET@1` (`67.2%`, `15.5 s`) by **`+29.3 pp`**, `CADET@3` (`79.8%`, `47.6 s`) by **`+16.7 pp`** at **`11.4×` lower latency**, `FreeRouting@5` (`76.5%`) by **`+20.0 pp`**, `GPT-6 Astra` (`56.0%`, `491.7 s`) by **`+40.5 pp`**, and beats human reference wirelength (`575 mm`) by `-13.1%`.
- On **`D3-C`**: At a `120 s` cap (`49.26 s` mean — **`15×` below FreeRouting's `1,800 s` cap**), PF-CDRR (`73.29%`) outperforms `PPO@5` (`2.0%`, `+71.3 pp`), `KRT` (`8.2%`, `+65.1 pp`), `FreeRouting@1` (`28.5%`, `+44.8 pp`), and `FreeRouting@5` (`48.4%` at `9,000 s` compute, `+24.9 pp`). By layer count, PF-CDRR reaches **`76.17%` (`195/256`)** on 2-layer `D3-C` and **`54.29%` (`19/35`)** on 4-layer `D3-C`, solving flagship 4-layer boards up to **795 pins** (`0672_DAC-ADAU1966` in `51.2 s`).

### 3.3 Causal Ablation Study (30-Board Stratified `D3-C`, 120 s Cap)
On a deterministic 30-board `D3-C` split (all 10 official `D3-C` test boards + 20 evenly stratified `D3-C` boards spanning 2L and 4L):

| Configuration | Clean Pass | Δ vs. Greedy | Mean Rout. | Mean Vias | Mean WL | Mean Time |
|---|---:|---:|---:|---:|---:|---:|
| `greedy_pns` (no Stage 1 PF, no Stage 3 CD-RR) | 13/30 (`43.3%`) | — | `98.30%` | 39.0 | 1,576.9 mm | 9.8 s |
| `pf_plus_pns` (Stage 1 PF + Stage 2 PNS only) | 12/30 (`40.0%`) | `-3.3 pp` | `97.73%` | 42.6 | 1,594.2 mm | 14.3 s |
| `pf_cdrr_no_restart` (+ Stage 3 CD-RR) | **26/30 (`86.7%`)** | **`+43.4 pp`** | **`99.45%`** | 47.8 | 1,649.1 mm | 33.8 s |
| `pf_cdrr_v32_full` (+ Closed-Loop Restarts) | **26/30 (`86.7%`)** | **`+43.4 pp`** | **`99.43%`** | 48.2 | 1,651.8 mm | 34.0 s |

Across the full 292-board `D3-C` corpus, the v2 → v3.2 engineering upgrades (per-net inflation, wide-net priority, two-phase pad escape, deferred-DRC rip-up, closed-loop restarts, and `finish()` hotspot removal) boosted Clean Pass from **`61.99%` (`181/292`, `64.14 s`)** to **`73.29%` (`214/292`, `49.26 s`)** — **`+11.30 pp`** while simultaneously cutting mean solve time by **`23.2%`**.

### 3.4 Anytime Budget Scaling (`120 s → 300 s` Escalation)
Because `48` of the `78` unresolved `D3-C` boards at `120 s` already exceeded `95%` routability when the timer expired, we evaluate a strictly monotonic two-stage anytime schedule: unresolved boards with `routability ≥ 0.85` after the `120 s` pass (`64` boards) are escalated to a `300 s` pass (combined total budget `≤ 420 s` — still **`4.3×` shorter** than FreeRouting's single-pass `1,800 s` timeout and **`21.4×` shorter** than FreeRouting@5's `9,000 s` compute).

| `D3-C` Budget Schedule | Strict Clean Pass (`292` boards) | 2-Layer (`256`) | 4-Layer (`35`) | Mean Routability | Mean Combined Time |
|---|---:|---:|---:|---:|---:|
| Single-Pass `120 s` | 214/292 (`73.29%`) | 195/256 (`76.17%`) | 19/35 (`54.29%`) | `97.40%` | `49.26 s` |
| **Anytime `120 s → 300 s` (`≤420 s`)** | **230/292 (`78.77%`, `+16`)** | **210/256 (`82.03%`)** | **20/35 (`57.14%`)** | **`97.74%`** | **`105.63 s`** |

Across the entire 677-board `PCBWorld-Bench` `D3` suite, this anytime schedule reaches **`604 / 677 (89.22%)` Strict Clean Pass** (`0` crashes). Even on the 900+ pin 4-layer `0675_DSP-ADAU1452` audio DSP, PF-CDRR reaches `99.6%` routability (only 3 edges remaining) at `300 s`.

### 3.5 Enterprise Workflow: Bit-Exact Locked-Net ECO Repair & Specctra `.ses` Round-Trip
Unlike monolithic autorouters that overwrite carefully hand-tuned critical nets, PF-CDRR supports `--lock-net` / `--lock-net-pattern` / `--lock-existing` ECO repair and exports standard Specctra Session (`.ses`) files with `(type protect)` directives. Re-importing generated `.ses` files into clean unrouted boards via `pcbnew.ImportSpecctraSES` and auditing against official KiCad 9.0.8 DRC yields:

| 4-Layer Board | Pins | ECO Nets Ripped | Locked Nets | Solve Time | `.ses` Round-Trip Clean Pass | Locked Tracks Preserved (`0 nm`) | Locked Vias Preserved (`0 nm`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `0621_eeg_brainboardv0` | 311 | 8 signal nets | 62 (all other) | **2.66 s** | **Yes (`r=1.0`, 0 DRV)** | **786 / 786 (100%)** | **57 / 57 (100%)** |
| `0672_DAC-ADAU1966` | 795 | 9 audio bus nets | 9 critical power/clk | **55.60 s** | **Yes (`r=1.0`, 0 DRV)** | **621 / 621 (100%)** | **50 / 50 (100%)** |

### 3.6 Flagship Visual Outputs
- 4-Layer 795-pin Audio DAC (`0672_DAC-ADAU1966`): `figures/0672_DAC_ADAU1966_4L_795pin.svg` (`51.2 s`, Clean Pass, 0 DRC violations).
- 4-Layer 311-pin EEG BrainBoard (`0621_eeg_brainboardv0`): `figures/0621_eeg_brainboard_4L_311pin.svg` (`44.9 s`, Clean Pass, 0 DRC violations).

---

## 4. Limitations & Future Work
1. **Ultra-large 1,000–2,100-pin boards (`13/292` boards `<80%` routed at `120 s`):** On boards with 1,000+ edges (`0677_glasgow` 1,118p, `0679_Aleste-520EX` 2,103p), serial single-threaded KiCad PNS calls still saturate a `120 s` wall-clock cap. Regional decomposition and multi-threaded PNS execution are natural next steps.
2. **Differential pairs & length matching:** Current constraints enforce exact KiCad DRC clearances, track widths, via sizes, and `45°` geometry; extending Stage 1/2 to coupled differential-pair routing and serpentine delay tuning is straightforward using KiCad PNS's native diff-pair primitives.
3. **Standalone non-KiCad `.dsn` loader:** Coupling `pf_core` with a commercial-license gridless octilinear realization kernel removes the GPLv3 KiCad process dependency entirely for air-gapped enterprise Altium/Allegro/Xpedition deployments.

---

## 5. Conclusion
PF-CDRR demonstrates that coupling fast C++ negotiated-congestion planning with exact gridless CAD engine realization and frontier-selective conflict-directed rip-up solves the irreversibility and scale bottlenecks identified in 2026 PCB routing benchmarks — delivering **86.85% Clean Pass across all 677 `PCBWorld-Bench` `D3` boards** at single-pass `120 s` (`98.99%` `D3-A`, `96.50%` `D3-B`, `73.29%` `D3-C`) and **`89.22%` (`604/677`, `78.77%` on `D3-C`)** under a `≤420 s` anytime escalation — with zero ML training and `0 nm`-verified locked-net Specctra ECO interoperability.
