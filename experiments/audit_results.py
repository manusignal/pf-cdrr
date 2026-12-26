"""Rebuild the article CSV from the committed board records. No router required."""
import argparse
import csv
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSV = ROOT / "site/research/pcb-routing/results.csv"


def require(condition, description):
    if not condition:
        raise ValueError(description)


def read(name, expected):
    data = json.loads((ROOT / f"results/{name}_summary.json").read_text())["results"]
    by_id = {row["board_id"]: row for row in data}
    require(len(data) == len(by_id) == expected, f"Duplicate or missing boards in {name}")
    for key, row in by_id.items():
        ev = row.get("eval", row)
        cp = ev["routability"] >= 1 and ev["drv_ep"] == 0
        require(ev.get("clean_pass_ep", ev.get("clean_pass")) == cp, f"Pass flag mismatch on {key}")
    return by_id


def passed(row):
    return int(row["eval"]["clean_pass_ep"])


def eligible(rows, threshold):
    return {k for k, row in rows.items() if not passed(row) and row["eval"]["routability"] >= threshold}


def report():
    easy = read("d3a_99_v32", 99)
    medium = read("d3b_286_v32", 286)
    hard = read("d3c_292_v32", 292)
    base = {**easy, **medium, **hard}
    retry = read("d3c_300s_escalation", 64)
    search = read("macro_mcts_d3c_38", 38)
    octi = read("full_d3_677_clean_room_v3", 677)
    gnn = read("macro_mcts_d3c_38_gnn", 38)
    require(gnn.keys() == search.keys() and sum(map(passed, gnn.values())) == 8
            and all(not passed(gnn[k]) or passed(search[k]) for k in search), "GNN comparison mismatch")
    require(base.keys() == octi.keys(), "Cohorts differ")
    require(eligible(hard, .85) == retry.keys(), "Retry selection mismatch")
    require(eligible({**hard, **retry}, .95) == search.keys(), "Search selection mismatch")
    rows = io.StringIO()
    writer = csv.writer(rows, lineterminator="\n")
    writer.writerow(["board_id", "tier", "layers", "first_pass", "retry_pass", "search_pass",
                     "pipeline_pass", "octi_pass", "first_s", "retry_s", "search_s", "octi_s"])
    for key, row in sorted(base.items()):
        alt = octi[key]
        stages = [group[key] for group in (base, retry, search) if key in group]
        writer.writerow([key, alt["tier"], alt["layers"], passed(row),
                         passed(retry[key]) if key in retry else "",
                         passed(search[key]) if key in search else "",
                         max(map(passed, stages)), int(alt["clean_pass"]), row["elapsed_s"],
                         retry.get(key, {}).get("elapsed_s", ""), search.get(key, {}).get("elapsed_s", ""),
                         alt["clean_elapsed_s"]])
    totals = [sum(map(passed, group.values())) for group in (easy, medium, hard, retry, search)]
    native = sum(row["clean_pass"] for row in octi.values())
    require(totals == [98, 276, 214, 16, 11] and native == 521, "Article totals changed")
    print(f"Staged passes {totals} = {sum(totals)}/677. Native OctiEngine {native}/677.")
    return rows.getvalue()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--write", action="store_true", help="Update the site CSV")
    if ap.parse_args().write:
        CSV.write_text(report(), encoding="utf-8")
    else:
        require(CSV.read_text(encoding="utf-8") == report(), "Article CSV is stale")
