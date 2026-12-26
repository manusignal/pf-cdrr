# Reversible PCB routing

**ManuSignal Research Team** · [Technical article](BLOG_POST.md) · [Paper](paper.pdf) · [Board records](site/research/pcb-routing/results.csv) · [Pilot](launch/ENTERPRISE_PILOT_BRIEF.md)

A router can free a blocked pin by disconnecting a neighbor, then fixing both. On STM32 board 0455 the number of open connections went from 1 to 2 to 1 to 0.

![Copper changes at four checkpoints on STM32 board 0455](visuals/macro_mcts_nonmonotonic_rescue_0455.gif)

## Try the research preview

From the repository root, run `python3 -m http.server 8787 --bind 127.0.0.1 --directory site`. Open [the local article](http://127.0.0.1:8787/research/pcb-routing/), choose **Try the browser router** and run the Piezo sample. The WebAssembly demo routes three bundled examples. The counter tracks successful attempts. It does not run KiCad DRC.

| Native routing experiment | Easy | Medium | Hard | Total |
|---|---:|---:|---:|---:|
| OctiEngine C++ | 97/99 | 254/286 | 170/292 | 521/677 (76.96%) |
| PF-CDRR with KiCad PNS | 98/99 | 276/286 | 214/292 | 588/677 (86.85%) |
| Including longer retries | 98/99 | 276/286 | 230/292 | 604/677 (89.22%) |
| Including MACRO-MCTS | 98/99 | 276/286 | 241/292 | 615/677 (90.84%) |

These are saved results on PCBWorld-Bench D3. We developed on this corpus. A pass requires full connectivity and zero counted errors including promoted violations. The runs used different compute budgets. These figures describe bare-board routing. They do not establish electrical signoff, ECO reliability or performance on new board families.

Run `python3 experiments/audit_results.py` to check board IDs, selection thresholds, pass counts and the article CSV. See [reproduction instructions](experiments/README.md) for routing from scratch.

## Build the native preview

Use a C++17 compiler, Make, Python 3.12 and pybind11. With the desired Python environment active, run

```sh
python3 -m pip install pybind11==3.0.3
make build
python3 specctra_eco.py --dsn examples/0400_sample.dsn --engine clean --out-ses candidate.ses --time-budget 15
python3 -m unittest discover -s tests -v
```

The clean engine accepts unrouted boards only. Its default output is an unverified preview. Existing traces, vias, partial sessions and ECO constraints require PNS. Round-trip verification requires the separate PCBWorld/KiCad build.

## Supervised KiCad repairs

[ManuSignal Route](route/README.md) compares verified repairs for minimal disruption, shortest routing and fewer vias. Review the recommendation and copper diff by layer, then approve, reject or roll back. Projects with custom rules and copper zones are checked by KiCad command line DRC, and an approved revision can be written back to an unchanged project. See the [product queue](route/QUEUE.md). With the native environment configured, run `./route.sh` and open [the local workspace](http://127.0.0.1:8740/). Your original file stays untouched.

Use a copy of an approved design. Review exact net names, set up the evaluator and follow [the local pilot instructions](appliance/PILOT_KIT.md). The plugin now creates a separate preview for bare boards and is pending GUI testing. The agent harness, placement code, HDI experiments and natural-language parser are research tools.

Interested in trying a repair? Send a short description to [hello@manusignal.com](mailto:hello@manusignal.com). Keep board files and confidential details out of email and public issues.

## Source and attribution

See [LICENSE](LICENSE) for the project license. The external [PCBWorld repository](https://github.com/LGAI-Research/PCBWorld), KiCad, board designs and other third-party materials retain their respective terms. The [manuscript source](paper/arxiv/main.tex) and [source archive](paper/pf_cdrr_arxiv_source.tar.gz) accompany the research preview.
