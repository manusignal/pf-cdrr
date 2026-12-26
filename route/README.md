# ManuSignal Route

Review a proposed KiCad reroute and decide whether to keep it. The working board lives in a local SQLite database. Importing, generating, approving and rolling back never write to the source project.

## Start a workspace

Set up [the native build and PCBWorld KiCad environment](../experiments/README.md) first. The development setup uses Python 3.12, KiCad 9.0.8 with PCBWorld bindings, and the compiled routing modules. From the repository root, run

```sh
PCBWORLD_ROOT=/path/to/PCBWorld PYTHON=/path/to/environment/bin/python ./route.sh
```

Open [ManuSignal Route](http://127.0.0.1:8740/). The launcher detects the local research environment when available. Use `--workspace /path/to/private/directory` to separate projects and `--port 8741` for a second instance. The default workspace is `.route-data/route.sqlite3`.

In the research checkout, `./route.sh --demo` seeds an empty workspace with the routed D3 0520 checkpoint and requests a proposal for /TCK, /TDI, /TDO, /TMS and /IRDA. The board and project are local research inputs and are excluded from this repository. Restarting preserves decisions. A failed solve leaves the imported board available for a new repair.

## Review a repair

1. Choose **Open board** and select a trusted `.kicad_pcb` and matching `.kicad_pro` with the same base name. Route accepts up to 35 MiB combined.
2. Choose **New repair** and select exact net names. Each selected net can be completely rerouted. Nets containing locked tracks or vias are disabled. Generation removes the selected copper on a temporary copy.
3. Compare **Before**, **Diff** and **After** with keys 1, 2 and 3. Green shows additions and dashed coral shows removals. Select a net or click highlighted copper to isolate it. Filter by layer, scroll to zoom, drag to pan, press F to fit and Esc to clear the selection.
4. Check added and removed track length separately, plus the change in via count. A zero via delta can include moved or resized vias. Use the layer views and **Details** to examine overlaps. Even a clean candidate can introduce unwanted detours.
5. **Approve repair** changes the working revision. **Reject** keeps the current board. Each action requires confirmation. Pending boards cannot be exported. The latest working board and original are available under **Export** with their matching project files. Download both into a clean directory and review the pair in KiCad.
6. **Roll back** restores the previous working file byte for byte. Repeat to step through earlier approvals. Resolve any pending proposal first. Files already downloaded remain as they were. **History** retains decisions and JSON reports, including rejected proposals.

## What gets checked

Route runs PF-CDRR with KiCad PNS, existing copper locked outside the selection, high-speed routing disabled and a 45-second solver budget. Setup and verification take additional time. The session must reimport successfully with full connectivity, zero counted errors including promoted violations, and preserved protected copper on the native and 100 nm session grids.

Only selected copper is copied from the solver result onto a fresh copy of the input. This avoids persisting the solver's temporary locks. Route checks the final native file again, matches selected copper to the solver output, and compares protected tracks and through vias at integer nanometer precision. It checks placement, the recorded pad geometry, net names, locked net names, layers and outline polygons. The displayed diff compares the actual board pair. Reversed segments and equivalent splits on selected nets contribute no spurious length.

Approval checks the current revision, verification flags and displayed geometry against the stored scenes inside a transaction. A stale tab cannot approve an obsolete repair. Failed verification creates no proposal. The database retains board contents, project files, rejected candidates and decision history on disk in plaintext. Run only on a trusted single-user machine. Use a private workspace directory outside source control, keep backups private and follow the project's retention agreement.

## Pilot scope

Use two- or four-layer boards with a closed outline, assigned straight tracks and through vias. Boards containing zones, keepouts, track arcs or blind vias are outside this preview. The canvas simplifies pad shapes and omits non-routing artwork. External `.kicad_dru` rules are not loaded. Check the full native project, custom rules, length constraints, signal integrity and fabrication requirements before using any export.

## Test notes

Run `python3 -m unittest discover -s tests -v` from the repository root. Set `ROUTE_TEST_BOARD` to the full path of the routed D3 0520 PCB to exercise /TMS repair, approval, native re-evaluation and rollback. Set `ECO_TEST_BOARD` to the routed 0400 PCB to include the existing ECO integration test. Both require the native environment.

In the saved five-net review the input and candidate both passed the evaluator. The proposal added 21.1 mm and one via while preserving 29 other routed nets. A separate run on the same selection reached 98.8% connectivity and failed the session check. Route withheld that result. This demo exercises review decisions on an already routed board. It does not measure repair success on customer projects.

## Next pilot

Start with a designer's real engineering change and record the manual baseline, solver time, review time, cleanup, acceptance and rejection reason. Compare the original against several independently verified alternatives, including a minimal-change option. Rank by constraint compliance first, then changed length, added vias and total length. Keep the existing board available whenever the alternatives add cost without solving the requested change.

Prioritize custom rules, zones and a KiCad handoff that detects edits since import. Add an opt-in feedback dataset before training a ranker. A language model can draft a net selection from the change request for the designer to confirm. Keep the solver, verifier and human approval in control of board changes.
