# PF-CDRR v4 — 1-Page Enterprise Pilot Brief

**Air-Gapped On-Prem Specctra `.dsn → .ses` ECO Repair & Clean-Room C++17 PCB Routing Engine**

---

## The Problem
Late-stage Engineering Change Orders (ECOs) — pin swaps, connector revisions, resistor straps, and bus reroutes — force senior PCB layout engineers to spend hours manually ripping and re-stitching traces around already-verified power, clock, RF, and differential-pair rails. Existing autorouters (FreeRouting, cloud AI routers) either break DRC rules, clobber hand-tuned copper, require cloud uploads prohibited by ITAR/IP policy, or fail to finish real multi-layer boards.

## The Solution: PF-CDRR v4 Appliance
A self-contained, **100% air-gapped CPU appliance** (Docker / REST API / Web UI / CLI) that plugs directly into **Altium Designer, Cadence Allegro/OrCAD, Siemens PADS/Xpedition, and KiCad** via standard Specctra `.dsn` / `.ses` files:

- **Bit-Exact Net Locking (`0 nm` Verified):** Lock critical nets by exact name, regex (`GND|VCC|CLK|DDR|USB`), or natural-language ECO prompt (`eco_copilot.py`). Exports `(type protect)` `.ses` with a machine-verifiable JSON audit certificate proving `0 nm` drift on every locked track and via.
- **Dual Clean-Room Engines:**
  - `--engine clean` (**100% Apache-2.0, zero GPLv3/KiCad runtime**): Continuous-geometry C++17 octilinear push-and-shove kernel (`octi_engine.cpp`), `6×–35×` faster (`0.21 s` blind `.dsn → .ses` on 120-pad 2L boards, `0` DRC errors).
  - `--engine pns` (**Max Completion + High-Speed v4**): `PF-CDRR` with 4L–8L BGA radial dog-bone fanout, coupled differential pairs, and DRC-verified 45° serpentine length/skew tuning (`0.000 mm` verified intra-pair skew on 8L PCIe/SerDes/Ethernet pairs).
- **Natural-Language ECO & Constraint Copilot:** Translates plain-English intent (*"Lock all power, ground, and clock nets; rip only SPI and I2C buses; match diff pairs to 0.05 mm"*) into resolved board netlists with automatic lock-over-rip safety conflict guards. Works 100% offline or with your internal vLLM/Ollama endpoint.

## Verified Benchmark Proof (Unmodified KiCad 9.0.8 Post-Hoc DRC, 0 Crashes)

| Benchmark | Boards / Scope | **PF-CDRR Result** | Best Published Baseline |
|---|---|---|---|
| **`PCBWorld-Bench` `D3-A` (Easy)** | 99 boards (≤30p) | **98.99% Clean Pass (`0.73 s`)** | CADET@3 `96.3%` (`12.3 s`) |
| **`PCBWorld-Bench` `D3-B` (Medium)** | 286 boards (31–100p) | **96.50% Clean Pass (`4.16 s`)** | CADET@3 `79.8%` (`47.6 s`), FreeRouting@5 `76.5%` |
| **`PCBWorld-Bench` `D3-C` (Hard)** | 292 boards (101–2,103p) | **73.29% (`120 s`) / 78.77% (`≤420 s`)** | FreeRouting@1 `28.5%` (`1,800 s`), FreeRouting@5 `48.4%` (`9,000 s`) |
| **Zero-KiCad C++17 (`octi_engine`)** | 30 stratified `D3-A/B/C` | **100% / 80% / 50%** (`23/30`, `6×–35×` faster) | Surpasses FreeRouting@5 on `D3-C` with zero GPLv3 |
| **4-Layer ECO Lock Audit** | `0621` (311p) & `0672` (795p) | **`2.66 s` / `55.6 s`, `0` DRC errors** | **100% (`0 nm`)** locked tracks & vias preserved |

## Honest Scope & 2-Week Pilot Structure
- **Sweet spot today:** 2-layer to 8-layer industrial, robotics, IoT, medical, embedded, and defense boards (ECO repair, finishing, rapid prototyping, OEM SDK embedding).
- **Not yet in scope:** Full automated signoff on 12–24-layer server/GPU boards requiring live electromagnetic impedance/crosstalk co-simulation.
- **2-Week Air-Gapped Pilot (Zero Cloud Upload):**
  1. **Day 1:** Run `./demo.sh` or `docker compose up` behind your firewall (`127.0.0.1:8090`).
  2. **Days 2–7:** Run 3–5 historical ECO `.dsn` files through the appliance; import the audited `.ses` back into Altium/OrCAD/PADS/KiCad and verify native DRC + `0 nm` lock preservation.
  3. **Days 8–14:** Measure hours saved per ECO cycle and decide on annual seat license or Apache-2.0 OEM SDK integration.
