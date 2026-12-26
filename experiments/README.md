# Reproducing the routing experiments

## Audit the existing run

Run `python3 experiments/audit_results.py` from the repository root. The script reads committed JSON, checks that the three first-pass tiers cover the same IDs as OctiEngine and validates both retry cohorts against the published thresholds. A blank retry or search cell in the CSV means the board skipped that stage. Times are solver seconds for that stage. A one in a pass column means routability at least 1 and zero errors including promoted violations.

## Generate new runs

Use a fresh checkout. The runners reuse logs in existing output directories. Changing budgets or code while retaining logs can mix runs.

1. Build the native modules as in the root README. The review environment used Python 3.12.15, pybind11 3.0.3 and NumPy 2.2.6 on macOS.
2. Use [PCBWorld at the reviewed revision](https://github.com/LGAI-Research/PCBWorld/tree/30e94e84fbd2871489ec13ff98139726f68aa67b) and its separate KiCad 9.0.8 engine build. Follow the upstream instructions for dependencies, board access and preprocessing. Set `PCBWORLD_ROOT` to the absolute checkout path, or place it in `vendor/PCBWorld`. The runners expect `build_rl/pcbnew/python/rl`, the D3 configuration and `var/datasets/PCBench/{exacad_sorted,exacad_sorted_dsn}` with processed v9 guide v3 files. Use the Python environment that built the bindings.
3. From this repository's root, run the stages in order.

```sh
python3 experiments/benchmark_full_d3.py --tier easy --budget 30 --out-dir experiments/full_d3a_99_v32
python3 experiments/benchmark_full_d3.py --tier medium --budget 45 --out-dir experiments/full_d3b_286_v32
python3 experiments/benchmark_full_d3.py --tier hard --budget 120 --out-dir experiments/full_d3c_292_v32
python3 experiments/run_d3c_300s_escalation.py
python3 experiments/run_macro_mcts_d3c_38.py --budget 90 --max-depth 4 --max-nodes 48
python3 experiments/run_ablations.py
python3 experiments/benchmark_clean_room_full_d3.py --out-dir experiments/full_d3_677_clean_room_v3
```

The initial tiers cover the full D3 training lists. The named test sets are subsets. Retry hard failures at or above 85% routability, then search the latest checkpoints of failures at or above 95%. A fresh run can select different boards. Budget targets can overrun during a routing operation. Score all candidates through the KiCad evaluator with 45-degree checks. Preserve the original results directory for comparison.

The browser demo uses a separate WebAssembly loop. The learned policy comparison in the article is historical. See [its saved records](../results/macro_mcts_d3c_38_gnn_summary.json). The commands above reproduce the heuristic configuration only.

[The separate 0455 replay](../results/0455_replay.json) started from the saved retry checkpoint using a fresh build, a 90-second target, depth four and 48 nodes. It is excluded from aggregate scores. The paper describes both successful sequences.
