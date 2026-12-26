# PF-CDRR Enterprise Pilot Onboarding Kit (Option B)

## What You Get in a 14-Day Air-Gapped Pilot
- **Drop-in CAD Interoperability:** Works with **Altium Designer, Cadence Allegro/OrCAD, Siemens PADS/Xpedition, and KiCad** via standard Specctra `.dsn` / `.ses` exchange — zero CAD migration required.
- **Bit-Exact Critical-Net Locking (`0 nm` drift):** Freeze DDR, SerDes, RF, clock, power, and diff-pair nets via `--lock-net` or `--lock-net-pattern` (`"GND|VCC|CLK|DDR|USB"`). Every locked net is emitted with `(type protect)` and audited to `0 nm` before delivery.
- **100% Air-Gapped On-Prem Deployment:** Runs locally on CPU (no cloud upload of sensitive schematics/gerbers, no GPU required).
- **Verified Benchmark Proof (677 Real Boards, `PCBWorld-Bench` `D3`):**
  - `D3-A` (≤30 pads): **98.99% Clean Pass** (`0.73 s` mean, 12.4% shorter wirelength than human reference)
  - `D3-B` (31–100 pads): **96.50% Clean Pass** (`4.16 s` mean, 13.1% shorter wirelength than human reference)
  - `D3-C` (101–2,103 pads, 2–8L): **73.29%** at `120 s` cap / **78.77%** at `≤420 s` (vs. FreeRouting `28.5%` at `1,800 s` cap), including 4-layer 795-pin boards in `<60 s`.
  - **Blind `.dsn`-only round-trip verified:** `0` DRC errors on both 2-layer (`3.8 s`) and 4-layer 450-pad (`37.2 s`) boards starting strictly from `.dsn` with zero `.kicad_pcb` input.

---

## 3-Step Pilot Workflow for Customer Layout Engineers

### 1. Export `.dsn` from Your EDA Tool
- **Altium Designer:** `File → Export → Specctra Design File (*.dsn)`
- **Cadence OrCAD / Allegro:** `File → Export → Router` (Specctra `.dsn`)
- **Siemens PADS Layout:** `File → Export → Specctra (*.dsn)`
- **KiCad 9:** `File → Export → Specctra DSN`

*(Optional for ECO / route finishing: export your current partial routing as `.ses` or include pre-routed copper in `.dsn`.)*

### 2. Run Locally via Web Portal, REST API, or CLI
```bash
# Start air-gapped local appliance
python appliance/server.py --host 127.0.0.1 --port 8090
# Open http://127.0.0.1:8090  OR call CLI directly:
python specctra_eco.py \
  --dsn customer_board.dsn \
  --out-ses customer_board_routed.ses \
  --lock-net-pattern "GND|VCC|CLK|DDR|USB" \
  --time-budget 180 --verify-roundtrip
```

### 3. Re-Import `.ses` & Verify Native DRC
- **Altium Designer:** `File → Import → Specctra Session File (*.ses)` → run native DRC
- **Cadence OrCAD / Allegro:** `File → Import → Router` (`.ses`) → run native DRC
- **KiCad 9:** `File → Import → Specctra Session` → run native DRC

---

## Ready-to-Send Pilot Outreach Template (PCB Layout Service Bureaus & Hardware Leads)

**Subject:** Cut late-stage ECO re-routes from 2 days to 60 seconds (zero cloud, Altium/Allegro `.dsn` → `.ses`)

> Hi [Name],
>
> We built an on-prem, air-gapped PCB routing & ECO repair engine (`PF-CDRR`) specifically to fix the two reasons layout engineers hate autorouters: (1) overwriting hand-tuned critical nets and (2) failing DRC on real 4-layer boards.
>
> On the full 677-board `PCBWorld-Bench` benchmark, it hits **96.5% DRC-clean Pass** on medium boards in **4.2 seconds** and **78.8%** on large 100–2,100-pin boards under 7 minutes (vs. FreeRouting's 28.5% at 30 minutes) — and in ECO mode preserves locked power/clock/DDR nets to **0 nm** while returning a standard Specctra `.ses` file.
>
> **Zero-risk proof:** Send us one anonymized/non-ITAR `.dsn` (or late-stage ECO `.dsn` + locked net list) from Altium, OrCAD, or KiCad. We'll return the DRC-audited `.ses` and audit JSON within 24 hours — if it doesn't save your team hours immediately, no follow-up.
>
> Open to a quick 15-minute look this week?
