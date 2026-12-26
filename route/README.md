# ManuSignal Route

Compare up to three verified KiCad repairs, inspect the copper diff and choose which revision to keep. See the [product queue](QUEUE.md) for planned work. The working board lives in a local SQLite database. Importing, generating, approving and rolling back never write to the source project.

## Start a workspace

Set up [the native build and PCBWorld KiCad environment](../experiments/README.md) first. The development setup uses Python 3.12, KiCad 9.0.8 with PCBWorld bindings, and the compiled routing modules. From the repository root, run

```sh
PCBWORLD_ROOT=/path/to/PCBWorld PYTHON=/path/to/environment/bin/python ./route.sh
```

Open [ManuSignal Route](http://127.0.0.1:8740/). The launcher detects the local research environment when available. Use `--workspace /path/to/private/directory` to separate projects and `--port 8741` for a second instance. The default workspace is `.route-data/route.sqlite3`.

In the research checkout, `./route.sh --demo` seeds an empty workspace with the routed D3 0520 checkpoint and requests a proposal for /TCK, /TDI, /TDO, /TMS and /IRDA. The board and project are local research inputs and are excluded from this repository. Restarting preserves decisions. A failed solve leaves the imported board available for a new repair.

## Compare the same engineering change

Run `./route.sh --compare-demo` in the research checkout and open [the comparison workspace](http://127.0.0.1:8742/). This uses a separate database under `.route-data/comparison`. On first launch Route removes /TCK from a temporary copy of D3 0520, creating a disconnected clock. The original design stays untouched. The editable set contains /TCK, /IRDA and /TMS. Restarting keeps the saved review. Use `--workspace` with an empty directory to replay it.

In the saved comparison the input had 2 counted errors and 97.65% connectivity. Every candidate passed with zero counted errors and full connectivity. Measurements below are relative to the same input and can vary on reruns.

| Candidate | Changed nets | Removed track | Length change | Via change | Balanced cost |
|---|---|---:|---:|---:|---:|
| Minimal disruption | /TCK | 0 mm | +68.0 mm | +2 | 88.0 |
| Shortest routing | /TCK, /IRDA | 24.1 mm | +57.5 mm | +3 | 93.5 |
| Fewer vias | /TCK, /TMS | 39.4 mm | +94.3 mm | +1 | 114.2 |

The minimal repair preserves all existing track. Shortening the route saves 10.5 mm against that option but reroutes /IRDA and adds one more via. Saving one via instead adds 26.4 mm and changes /TMS.

## Review a repair

1. Choose **Open board** and select a trusted `.kicad_pcb` and matching `.kicad_pro` with the same base name. Route accepts up to 35 MiB combined.
2. Choose **New repair** and select exact net names. Each selected net can be completely rerouted. Nets containing locked tracks or vias are disabled. Include the disconnected nets. Choose **Compare repairs**. Each search starts from a fresh copy and may leave some editable nets untouched.
3. Scroll or drag on one preview to zoom or pan all of them. The layer selector and Before, Diff and After controls apply to all candidates. **How we ranked** lists the scores and search outcomes. Open **Review** on any revision for a full board view. Compare **Before**, **Diff** and **After** there with keys 1, 2 and 3. Green shows additions and dashed coral shows removals. Select a net or click highlighted copper to isolate it. Filter by layer, scroll to zoom, drag to pan, press F to fit and Esc to clear the selection.
4. Check added and removed track length separately, plus the change in via count. A zero via delta can include moved or resized vias. Use the layer views and **Details** to examine overlaps. Even a clean candidate can introduce unwanted detours.
5. **Approve** promotes the selected revision and records its siblings as unselected. **Reject all** keeps the current board and records explicit rejections. Each action requires confirmation. Pending boards cannot be exported. The latest working board and original are available under **Export** with their matching project files. Download both into a clean directory and review the pair in KiCad.
6. **Roll back** restores the previous working file byte for byte. Repeat to step through earlier approvals. Resolve any pending proposal first. Files already downloaded remain as they were. **History** retains decisions and JSON reports, including rejected proposals.

## How ranking works

Each comparison starts with the disconnected nets or a small editable net on a connected board. Additional searches can reroute another editable net for shortening or a via-heavy net, then try the full selection if needed. PathFinder uses lower via penalties to explore shorter paths and higher penalties to discourage layer changes. The search stops at three distinct verified solutions or six attempts. Failed, identical and unchanged results never count as alternatives.

Labels reflect measured outcomes. Minimal disruption prioritizes changed net count, then removed track and removed vias. The other objectives minimize total track length or total vias. Equal primary values use the other measurements to break ties. One route can win several goals. These are the best results found within the search budget.

The default cost is **length change in mm + 10 × via count change + 0.25 × removed track in mm**. Lower wins. The weights express an engineering preference and can be changed in `search.metrics`. A clean working board scores zero and wins ties. Failed connectivity or DRC excludes the input from the recommendation. The selected candidate still requires human approval.

## What gets checked

Route runs PF-CDRR with KiCad PNS, existing copper locked outside the selection, high-speed routing disabled and a 45-second solver budget per attempt. Setup and verification take additional time. The session must reimport successfully with full connectivity, zero counted errors including promoted violations, and preserved protected copper on the native and 100 nm session grids.

Only selected copper is copied from the solver result onto a fresh copy of the input. This avoids persisting the solver's temporary locks. Route checks the final native file again, matches selected copper to the solver output, and compares protected tracks and through vias at integer nanometer precision. It checks placement, the recorded pad geometry, net names, locked net names, layers and outline polygons. The displayed diff compares the actual board pair. Reversed segments and equivalent splits on selected nets contribute no spurious length.

Approval checks the current revision, verification flags and displayed geometry against the stored scenes inside a transaction. A stale tab cannot approve an obsolete repair. Failed verification creates no proposal. The database retains board contents, project files, rejected candidates and decision history on disk in plaintext. Run only on a trusted single-user machine. Use a private workspace directory outside source control, keep backups private and follow the project's retention agreement.

## Pilot scope

Use two- or four-layer boards with a closed outline, assigned straight tracks and through vias. Boards containing zones, keepouts, track arcs or blind vias are outside this preview. The canvas simplifies pad shapes and omits non-routing artwork. External `.kicad_dru` rules are not loaded. Check the full native project, custom rules, length constraints, signal integrity and fabrication requirements before using any export.

## Test notes

Run `python3 -m unittest discover -s tests -v` from the repository root. Set `ROUTE_TEST_BOARD` to the full path of the routed D3 0520 PCB to exercise /TMS repair, approval, native re-evaluation and rollback. Set `ECO_TEST_BOARD` to the routed 0400 PCB to include the existing ECO integration test. Both require the native environment.

In the saved five-net review the input and candidate both passed the evaluator. The proposal added 21.1 mm and one via while preserving 29 other routed nets. A separate run on the same selection reached 98.8% connectivity and failed the session check. Route withheld that result. This demo exercises review decisions on an already routed board. It does not measure repair success on customer projects.
