# ManuRouter — Verified KiCad ECO Repairs & Reversible PCB Routing

**ManuSignal** · [ECO Benchmark Article](launch/ECO_BENCHMARK_POST.md) · [ManuRouter Guide](route/README.md) · [KiCad Plugin & Packaging](packaging/README.md) · [Pilot Protocol](route/PILOT.md) · [Research Paper](paper.pdf)

**ManuRouter** repairs KiCad 9 and 10 boards after an engineering change (a moved part, swapped pins, or a tighter clearance rule). It keeps the designer's surviving copper wherever possible, compares up to three **KiCad-DRC-verified** copper diffs side by side, and never writes to your project until you approve—with byte-for-byte rollback.

![Typed request, drafted scope, and KiCad-verified copper repairs in real time](visuals/manurouter_typed_request.gif)

*Videos in `visuals/`: [74s inside KiCad 10.0.9](visuals/manurouter_in_kicad.mp4) · [62s guided layer & keep-away repair](visuals/manurouter_guided.mp4) · [84s typed request flow](visuals/manurouter_typed_request.mp4)*

---

## Measured on 1,182 open-source KiCad boards

Moving one small component by 1–2 mm on every board in **PCBench** (`1,182` human-routed KiCad boards; `973` moves that broke copper inside scope) and verifying every candidate with KiCad 9 DRC, custom rules, and integer-nanometer protected-copper checks:

| Router (exact same 973 repairs & verification harness) | Repaired | Median removed track (697 shared) |
|---|---:|---:|
| **ManuRouter (PF-CDRR + conflict search, keep good copper)** | **817 / 973 (84.0%)** | **8.9 mm** |
| Same engine, conflict search & restarts off | 773 / 973 (79.4%) | 9.4 mm |
| Freerouting 2.6.0 (best of two tries, board edge rule added) | 735 / 973 (75.5%) | 11.7 mm |
| Earlier ManuRouter baseline (rerouting whole nets) | 694 / 973 (71.3%) | 136.0 mm |

- **Real boards carry pre-existing DRC errors:** `898 / 1,056` PCBench boards fail spotless DRC before any change. ManuRouter diffs violations by KiCad item UUID so untouched pre-existing violations carry over while any open net, short, or new error rejects the candidate.
- **Optional local LLM request reader (`route/intent.py`):** Routing, checking, and the KiCad plugin need no language model. With a local OpenAI-compatible server (Ollama, LM Studio, or llama.cpp), code extracts exact board names and checks every model-assigned role and quote. Scored on **360 requests written by Gemma 4 12B across 12 voices and 5 languages**, checks lifted `Qwen3.5 9B` from `162/360` raw to **`352/360` (`97.8%`)** (`100/360` for rules alone).
- **Honest scope & current status:** 2- and 4-layer boards with closed outlines and through vias. **On dense real boards with ground pours it often finds no repair** (6 of 12 small moves on StickHub, 0 of 12 on One Air Max, both KiCad demos). The table above is from boards without pours. Differential pairs are routed one net at a time, with a warning when a pair was pulled apart. Custom `.kicad_dru` rules are untested at scale. The packaged KiCad 9/10 plugin needs a Mac with Apple silicon and macOS 26 (early preview, not yet tried on a second Mac); Linux and Windows packages are not built yet. Full details in [route/README.md](route/README.md) and [launch/ECO_BENCHMARK_POST.md](launch/ECO_BENCHMARK_POST.md).

### Looking for 3 KiCad 9/10 design partners
If you reroute KiCad boards after engineering changes and would spend two hours replaying two past changes locally on your machine (nothing leaves your computer), write to [hello@manusignal.com](mailto:hello@manusignal.com) (please do not attach private board files) or send a link to a public KiCad repo you want tested. See [route/PILOT.md](route/PILOT.md).

---

## Run ManuRouter or the KiCad 9/10 plugin

- **Install for KiCad 9 or 10** (Mac with Apple silicon and macOS 26, 96 MB, early preview):
  ```sh
  curl -fsSL https://github.com/manusignal/pf-cdrr/releases/download/v0.1.1/install.sh | sh
  ```
  Restart the PCB editor, open a board and press **ManuRouter**. It installs to `~/Applications/ManuRouter` and adds one plugin folder to KiCad. The [release page](https://github.com/manusignal/pf-cdrr/releases/tag/v0.1.1) has the matching source and checksums. How the button works: [packaging/README.md](packaging/README.md).
- **Local web workspace (development environment):**
  ```sh
  PCBWORLD_ROOT=/path/to/PCBWorld PYTHON=/path/to/environment/bin/python ./route.sh
  ```
  Open `http://127.0.0.1:8740/` (`./route.sh --eco-demo` opens a prebuilt KiCad project with a ground pour, moved part, and `.kicad_dru` clearance rule).
- **Run tests:** `python3 -m unittest discover -s tests -v`.

---

## Bare-board reversible routing & browser WebAssembly preview

ManuRouter's routing core builds on our reversible bare-board routing work (**PF-CDRR**, **MACRO-MCTS**, and the zero-KiCad C++17 **OctiEngine** compiled to a 240 KB WebAssembly demo).

To try the zero-install WebAssembly preview locally:
```sh
python3 -m http.server 8787 --bind 127.0.0.1 --directory site
# Open http://127.0.0.1:8787/research/pcb-routing/ (WASM demo)
#   or http://127.0.0.1:8787/research/kicad-eco-routing/ (ECO benchmark article)
```

| Bare-board native routing experiment (PCBWorld-Bench D3) | Easy | Medium | Hard | Total |
|---|---:|---:|---:|---:|
| OctiEngine C++ (zero KiCad) | 97/99 | 254/286 | 170/292 | 521/677 (76.96%) |
| PF-CDRR with KiCad PNS | 98/99 | 276/286 | 214/292 | 588/677 (86.85%) |
| Including longer retries | 98/99 | 276/286 | 230/292 | 604/677 (89.22%) |
| Including MACRO-MCTS | 98/99 | 276/286 | 241/292 | 615/677 (90.84%) |

Saved results were developed on PCBWorld-Bench D3 and use differing compute budgets; run `python3 experiments/audit_results.py` to audit board IDs and pass counts, or see [experiments/README.md](experiments/README.md) to build and reproduce from scratch.

---

## License & attribution

ManuRouter is free software under the **GNU General Public License v3.0 or later** — see [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md). Third-party components (KiCad 9.0.8 / PCBWorld Engine, PCBWorld, and open-source board corpora) retain their respective licenses. ManuRouter is not affiliated with or endorsed by the KiCad project.
