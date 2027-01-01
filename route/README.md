# ManuRouter

Compare up to three verified KiCad repairs, inspect the copper diff and choose which revision to keep. See the [product queue](QUEUE.md) for planned work. The working board lives in a local SQLite database. Importing, generating, approving and rolling back never write to the source project. Writing a revision into the project is a separate, confirmed step.

## Use it from KiCad

A self-contained folder and a button for the KiCad 9 and 10 PCB editor are described in [packaging](../packaging/README.md). Set `ROUTE_KICAD_APP` to a KiCad.app to use that KiCad for everything except routing.

## Start a workspace

Set up [the native build and PCBWorld KiCad environment](../experiments/README.md) first. The development setup uses Python 3.12, KiCad 9.0.8 with PCBWorld bindings, and the compiled routing modules. From the repository root, run

```sh
PCBWORLD_ROOT=/path/to/PCBWorld PYTHON=/path/to/environment/bin/python ./route.sh
```

Open [ManuRouter](http://127.0.0.1:8740/). The launcher detects the local research environment when available. Use `--workspace /path/to/private/directory` to separate projects and `--port 8741` for a second instance. The default workspace is `.route-data/route.sqlite3`.

In the research checkout, `./route.sh --demo` seeds an empty workspace with the routed D3 0520 checkpoint and requests a proposal for /TCK, /TDI, /TDO, /TMS and /IRDA. The board and project are local research inputs and are excluded from this repository. Restarting preserves decisions. A failed solve leaves the imported board available for a new repair.

## Compare the same engineering change

Run `./route.sh --compare-demo` in the research checkout and open [the comparison workspace](http://127.0.0.1:8742/). This uses a separate database under `.route-data/comparison`. On first launch ManuRouter removes /TCK from a temporary copy of D3 0520, creating a disconnected clock. The original design stays untouched. The editable set contains /TCK, /IRDA and /TMS. Restarting keeps the saved review. Use `--workspace` with an empty directory to replay it.

In the saved comparison the input had 2 counted errors and 97.65% connectivity. Every candidate passed with zero counted errors and full connectivity. Measurements below are relative to the same input and can vary on reruns.

| Candidate | Changed nets | Removed track | Length change | Via change | Balanced cost |
|---|---|---:|---:|---:|---:|
| Minimal disruption | /TCK | 0 mm | +68.0 mm | +2 | 88.0 |
| Shortest routing | /TCK, /IRDA | 24.1 mm | +57.5 mm | +3 | 93.5 |
| Fewer vias | /TCK, /TMS | 39.4 mm | +94.3 mm | +1 | 114.2 |

The minimal repair preserves all existing track. Shortening the route saves 10.5 mm against that option but reroutes /IRDA and adds one more via. Saving one via instead adds 26.4 mm and changes /TMS.

## Work on a KiCad project

Choose **Open board** and enter the full path of a `.kicad_pcb` file. ManuRouter copies the board, the matching `.kicad_pro` and the `.kicad_dru` custom rule file, when present, into the workspace and records a SHA-256 of each. Uploading the files works as before and accepts an optional rule file. Uploaded boards can be exported but never written back.

Run `./route.sh --eco-demo` in the research checkout and open [the engineering change workspace](http://127.0.0.1:8744/). ManuRouter builds a project under `.route-data/eco/project` from a copy of D3 0520. It adds a ground pour on B.Cu, moves D1 by 2 mm and adds a rule requiring 0.3 mm clearance around /PHOTO. KiCad reports 7 errors and 1 open connection on this input. The nets involved are preselected.

**Custom rules.** Every board and candidate is checked by KiCad 9 command line DRC in a directory holding the unmodified project and rule file. KiCad exits normally with no custom violations when it rejects a rule file. ManuRouter therefore runs a probe first, with one extra rule that every track violates. A missing probe violation stops the import or repair. The probe detects syntax errors and unknown constraints. It cannot detect a condition that KiCad accepts and that never matches, such as a misspelled property.

The router reads net classes and never reads the rule file. Rules with the single condition `A.NetName == '…'` or `A.NetClass == '…'` and a minimum clearance are passed to it as net class clearances in a private project copy. All other rules are checked after routing only. **Details** lists both groups. A candidate that violates any rule is withheld.

**Zones.** Pours are refilled with the project rules before every check. The router works on a copy with cleared fills. Pads joined only by a pour look open there, so the router ignores open connections and dangling copper on pour nets it may not edit. KiCad decides after the refill whether those nets are still connected. With every B.Cu ground track removed from the sample, a /TMS repair passed with ground left untouched. Selecting a pour net for editing makes the router connect all of its pads with tracks. The selected copper is then placed on the original board, the pours are refilled and KiCad checks the result. Zone and keepout outlines, nets, layers and settings must be identical before and after. **Details** lists the filled area and island count of each pour before and after. The canvas shows the refilled pour in Diff and After, and outlines only in Before.

**Writing to the project.** After approval choose **Write to KiCad project**. ManuRouter compares the board, project and rule files on disk with what it read or last wrote and refuses when any of them differs or the rule file appeared or disappeared. It also refuses while KiCad holds the board lock file. The board is replaced in one step. Reopen it in KiCad to review. **Restore original** writes back the exact bytes first opened.

## Review a repair

1. Choose **Open board** and select a trusted `.kicad_pcb` and matching `.kicad_pro` with the same base name. ManuRouter accepts up to 35 MiB combined.
2. Choose **New repair** and select exact net names. Each selected net can be completely rerouted. Nets containing locked tracks or vias are disabled. Include every net with an open connection or a KiCad DRC error. Choose **Compare repairs**. Each search starts from a fresh copy and may leave some editable nets untouched.
3. Scroll or drag on one preview to zoom or pan all of them. The layer selector and Before, Diff and After controls apply to all candidates. **How we ranked** lists the scores and search outcomes. Open **Review** on any revision for a full board view. Compare **Before**, **Diff** and **After** there with keys 1, 2 and 3. Green shows additions and dashed coral shows removals. Select a net or click highlighted copper to isolate it. Filter by layer, scroll to zoom, drag to pan, press F to fit and Esc to clear the selection.
4. Check added and removed track length separately, plus the change in via count. A zero via delta can include moved or resized vias. Use the layer views and **Details** to examine overlaps. Even a clean candidate can introduce unwanted detours.
5. **Approve** promotes the selected revision and records its siblings as unselected. **Reject all** keeps the current board and records explicit rejections. Each action requires confirmation. Pending boards cannot be exported. The latest working board and original are available under **Export** with their matching project files. Download both into a clean directory and review the pair in KiCad.
6. **Roll back** restores the previous working file byte for byte. Repeat to step through earlier approvals. Resolve any pending proposal first. Files already downloaded remain as they were. **History** retains decisions and JSON reports, including rejected proposals.

## How a broken net is repaired

When the board has an open connection, a short or a violation on a selected net, the first search removes only the tracks and vias that take part in a violation. The router then connects the gaps from whatever copper remains and removes ends that are no longer used. Items it leaves alone keep their KiCad identifiers. Line optimization and via trimming are skipped, because they would redraw finished track. Later searches reroute whole nets, as alternatives or as a fallback. A short between two pads with no track involved is reported at once, since no routing can remove it.

## How ranking works

When a repair could keep the good copper, ManuRouter recommends the smallest change: fewest changed nets, then least removed track. A preference in a written request takes precedence. In other cases the balanced cost below decides.


Each comparison starts with the disconnected nets or a small editable net on a connected board. Additional searches can reroute another editable net for shortening or a via-heavy net, then try the full selection if needed. PathFinder uses lower via penalties to explore shorter paths and higher penalties to discourage layer changes. When KiCad rejects a result, the same search runs once more with the router steered away from the objection, and later searches on that board start that way. For a board with pours the pour connections are protected. For new solder mask bridges every net class clearance in the router's copy is raised just past the board's solder mask opening, because many older boards open the mask wider than their track clearance. The search stops at three distinct verified solutions or eight attempts. Failed, identical and unchanged results never count as alternatives.

Labels reflect measured outcomes. Minimal disruption prioritizes changed net count, then removed track and removed vias. The other objectives minimize total track length or total vias. Equal primary values use the other measurements to break ties. One route can win several goals. These are the best results found within the search budget.

The default cost is **length change in mm + 10 × via count change + 0.25 × removed track in mm**. Lower wins. The weights express an engineering preference and can be changed in `search.metrics`. A clean working board scores zero and wins ties. Failed connectivity or DRC excludes the input from the recommendation. The selected candidate still requires human approval.

## What gets checked

ManuRouter runs PF-CDRR with KiCad PNS, existing copper locked outside the selection, high-speed routing disabled and a 45-second solver budget per attempt. Setup and verification take additional time. The session must reimport successfully with full connectivity and preserved protected copper on the native and 100 nm session grids.

**Existing violations.** Boards in use carry DRC violations their designers accept. Of the first 24 PCBench boards, 21 reported KiCad errors before any change, mostly solder mask bridges, edge clearance and annular width. Requiring a spotless board would refuse them all. ManuRouter instead compares the finished board with its input, violation by violation, using KiCad's item identifiers.

- A repair may keep a violation only when the input had the same kind of violation on the same items. New copper has new identifiers, so any violation touching it is rejected.
- No open connection and no short may remain. Nets that have one must be in the selection.
- No violation may remain on a track or via of a selected net. Selecting a net means it comes out clean.
- No loose track end or via may remain on a selected net, although KiCad only lists it as a warning. The benchmark ran before this rule existed. In a rerun of 90 repaired boards no search was rejected for that reason alone, and 88 were repaired again. Routing results vary slightly between runs.
- With a clean input these rules reduce to zero errors, as before.

The comparison and **Details** state how many violations were carried over. The router's own evaluator applies the same idea by count.

Only selected copper is copied from the solver result onto a fresh copy of the input. This avoids persisting the solver's temporary locks. ManuRouter checks the final native file again, matches selected copper to the solver output, and compares protected tracks and through vias at integer nanometer precision. It checks placement, the recorded pad geometry, net names, locked net names, layers and outline polygons. The displayed diff compares the actual board pair. Reversed segments and equivalent splits on selected nets contribute no spurious length.

Approval checks the current revision, verification flags and displayed geometry against the stored scenes inside a transaction. A proposal stored before native DRC existed is checked from its saved bytes at approval. A stale tab cannot approve an obsolete repair. Failed verification creates no proposal. The database retains board contents, project files, rejected candidates and decision history on disk in plaintext. Run only on a trusted single-user machine. Use a private workspace directory outside source control, keep backups private and follow the project's retention agreement.

## Pilot scope

Use two- or four-layer boards with a closed outline, assigned straight tracks and through vias. Boards containing track arcs or blind vias are outside this preview. The canvas simplifies pad shapes and omits non-routing artwork. Check length constraints, signal integrity and fabrication requirements in the native project before using any export.

Known limits of the KiCad integration, all measured on D3 0520 variants.

- **Pour integrity is protected on a second try.** Moving Q1 instead of D1 leads the plain search through a ground pad's thermal spokes, and KiCad rejects the result. ManuRouter then repeats that search with a locked stand-in track over each of the 16 spokes it can place inside the current fill, which produced one verified candidate for each of two Q1 moves. The stand-ins exist only in the router's copy. Spokes at other angles than the pad axes, and pours cut into islands, are still found only by KiCad afterwards.
- **Whole nets are a fallback.** The first search keeps the good copper. On the D1 change it removes 28 mm across five nets, against 167 mm when they are rerouted whole. When it fails, or when a request prefers the shortest routing or fewest vias, the recommended repair can still redraw entire nets.
- **Loose ends on connected nets go unmentioned.** A move can leave a stub on a net that remains connected elsewhere. KiCad lists it as a warning. Select that net by hand.
- **Keepouts are enforced by KiCad DRC.** In one run with a keepout beside the moved part, one of three attempts passed with no new copper inside it. Router behavior around keepouts is otherwise unmeasured.
- The change has been verified by KiCad command line DRC and by reopening the written file through ManuRouter. The packaged button has also placed it on a board open in the KiCad 10 editor, where KiCad's own check found no errors.

## Guide the routing

**New repair** has a section to guide new track, by hand or from a written request.

- **Layers.** New track may use only the layers you leave checked. On the others, pieces up to 2 mm stay possible around the pads of the edited nets and the ends of track that remains.
- **Components to stay away from.** New track and vias keep 1 mm from the box around the pads of each component you name.
- **Marked areas.** Choose **Mark area** and drag on the board. New track and vias stay out, on every layer.

Guidance applies to every selected net. Track that is already there may stay when a broken net is reconnected, and only new copper is held to the guidance. A request that cannot be met, such as staying away from a component the net connects to, is refused at once.

The areas become KiCad rule areas on a private copy for the router. Afterwards KiCad checks a second copy that holds only the new copper and the areas. One track or via inside an area rejects the candidate. The board you get never contains these areas. [A 62-second video](../visuals/manurouter_guided.mp4) shows a written request moving /IRDA from the top to the bottom and away from C8.

`experiments/benchmark_guide.py` gave one net per board an instruction that its current route breaks. All other nets stayed fixed.

| Instruction | Followed | An ordinary reroute would have complied |
|---|---:|---:|
| Use only the other layer | 113 of 192 (59%) | 24 |
| Stay away from a component it passes | 150 of 192 (78%) | 39 |

Almost every miss is a net the router could not complete under the instruction. Some of those are impossible with all other nets fixed. The boards have two layers, so inner layers are untested. See [the runs](../results/guide_v1.json).

**When the layer cannot be kept.** If no route stays on the wanted layer, ManuRouter searches again and allows longer pieces on another one. At least 75% of the new track must still be where you asked, and the result states the share. On the 79 boards without a route this found 12 more, one of them entirely within the instruction. That makes 125 of 192 (65%). The mechanism was designed after seeing those failures. A search that finds nothing now takes longer, about three minutes at the median with six boards at once, and 8 of the 79 boards hit the time limit of the test. See [the reruns](../results/guide_v2.json).

## Differential pairs, curved tracks and pours

**Pairs.** ManuRouter routes the two nets of a pair one by one, and KiCad's standard check does not notice when they drift apart. Every result now measures each pair it touched, by KiCad's naming: the length difference and how much of the pair still runs side by side. It says **Check by hand** when the difference grows by more than 0.5 mm, more than a tenth of the shared run is lost, or only one net gained a via. Results that keep the pair are recommended first. In a test that moved the USB connector or another part on the pair by 1 mm, 7 of 10 repairs were flagged. Do not use it on pairs without looking.

**Curves.** Boards with curved tracks now open. The router works on a private copy with straight pieces within 0.4 micrometers of each curve. Curves outside the edited track stay exactly as they were. New track is always straight.

**Pours.** This is the weakest point. The large test above uses boards without pours. On StickHub, a KiCad demo with curves, pours and a dense layout, 6 of 12 moves were repaired, and on One Air Max none of 12. Selected nets with a pour are now left to the pour, and only pads it does not reach get a track.

## Start from a written request

This part is optional. Repairs, checks, ranking and the KiCad button use no language model. Without one the text box is hidden and the broken nets are preselected as usual.

Start ManuRouter with `--llm-url` pointing at an OpenAI-compatible endpoint, such as a local llama.cpp or Ollama server, and optionally `--llm-model`. Put a key in `ROUTE_LLM_KEY` when the endpoint needs one. **New repair** then accepts a sentence such as "I moved D1. Reroute its nets, keep GND as it is and add at most two vias." The net names and component names of the board are sent to that endpoint, without geometry. With a local endpoint nothing leaves the machine.

[An 84-second recording](../visuals/manurouter_typed_request.mp4) shows the whole flow in real time, with clicks highlighted and captions on the demo board. The draft appears after about 4 seconds and the verified repairs after a 20-second search.

The model only drafts. Code then checks the draft against the board and the words of the request. Use a small instruct model.

- A net stays in the draft only when the request spells its exact name, or names a component it connects to, or the net has an open connection or short. Anything else the model adds is left out and listed.
- Naming a component brings in its nets only when it has at most 8. For a larger part the nets must be named.
- The request must ask for routing work in words such as reroute, redo or fix. "Move U2" or "add a capacitor" is refused with the reason.
- An unknown name, a name in the wrong letter case, a net both editable and protected, a protected net that must be repaired or a malformed answer blocks the draft.
- The model may hold a draft with a question only about an unknown name, an ambiguous name or a contradiction, and only when the question quotes words the request uses. A question about a name that matches the board exactly is set aside and listed.
- A preference or a limit is kept only when the request states it in words or as that number.
- A ready draft preselects the nets with the reason for each. You can change the selection. The repair report keeps the request, the reasons, the model name and what you added or removed.
- A stated preference picks which candidate is recommended. Stated limits on added vias or added length withhold candidates that exceed them.

ManuRouter asks the server to hold the answer to the draft's JSON shape and to skip the model's reasoning pass, and falls back to a plain request when the server rejects those options.

**Which model.** Any server with an OpenAI-compatible address can be used, but not any model does the job. Another model, Gemma 4 12B, wrote 360 messages in 12 voices and five languages. They were scored once, after all changes:

| Model | Right by itself | Right after ManuRouter's checks |
|---|---:|---:|
| Qwen3.5 9B | 162 of 360 | 352 of 360 |
| Qwen3.5 4B | 327 of 360 | 348 of 360 |
| Gemma 4 E4B | 331 of 360 | 332 of 360 |
| Qwen3.5 2B | 86 of 360 | 128 of 360 |
| Rules, no model | 84 of 360 | 100 of 360 |

The checks look up nets, drop wishes and limits without words to support them, and stop unknown names. For wording or languages the checks do not know, the model must quote the request, and code looks for the quote. The remaining harm is mostly accepting a request for other work: 8 times with the 4B model and once with the 9B model. The 9B model also added one unwanted net. Cloud models are untested. See [the runs](../results/requests_by_another_model.json).

**Requests for other work.** Most of those messages said that no rerouting was wanted, which gives the answer away. A second set of 360, written the same way, has 144 requests for other work of ten kinds not used in development, half of them without that hint. The model now decides first whether routing is asked for at all:

| Model | Right, before | Right, after | Other work accepted, before | After |
|---|---:|---:|---:|---:|
| Qwen3.5 9B | 346 of 360 | 352 of 360 | 5 of 144 | 2 of 144 |
| Qwen3.5 4B | 341 of 360 | 344 of 360 | 14 of 144 | 7 of 144 |

All nine left were requests to pour copper. The prompt now names that too, which was checked on the same messages and is not an unseen result. See [the runs](../results/requests_non_routing.json).

**How the work is split.** Code finds the net and component names in the request and looks up the nets on each component. The model gets only those names and gives each one a role: reroute, keep, mentioned or unclear. It must answer for every name and quote the words it relied on. It never searches the board, so board size does not matter to it.

`experiments/bench_intent.py` builds requests on PCBench boards, one board per request, so the right answer is known. An untuned Qwen3.5 9B at UD-Q4_K_XL on an M4 Pro, against a control that uses name matching and cue words only:

| Set | Rules, no model | Model |
|---|---:|---:|
| First wording, used while building | 213 of 222 | 219 of 222 |
| Fresh wording, used for the redesign | 80 of 208 | 203 of 208 |
| Last wording, used once | 87 of 208 | 190 of 208 |

A draft took a median of 3.6 seconds. A further set of 200 requests with guidance, such as "Reroute SIG on the bottom, away from U3", scored 188 on wording used once. All 10 requests saying "on the component side" lost that instruction.

In the last set no net the engineer wanted kept was offered for rerouting. All 8 requests of the form "Connect A to B", which asks for a netlist change, were wrongly accepted, and all 8 with "the most direct route" lost that preference. The wordings are the developer's own, 26 in the last set, and not real change notes. Before the redesign the model swapped "reroute" and "keep" in some requests, which is why a person confirms the list. See [the runs](../results/intent_many_boards.json).

## Engineering change benchmark

`experiments/benchmark_eco.py` replays one synthetic change per board through the same code path as the product. It moves one small component by 1 to 2 mm, chosen by a seed derived from the board name so that it stays clear of other parts, selects the nets the move broke and asks for repairs. Every board is counted, including boards outside the scope and searches that find nothing. The move is synthetic. It is not a recorded engineering change, and no engineer judged the results.

| Corpus | Boards | Out of scope | Move broke nothing | Attempted | Repaired, whole nets | Repaired, now |
|---|---:|---:|---:|---:|---:|---:|
| PCBench, routed by their designers | 1,182 | 126 | 83 | 973 | 694 (71.3%) | 818 (84.1%) |
| D3, routed by PF-CDRR | 677 | 4 | 65 | 608 | 425 (69.9%) | 524 (86.2%) |

Both columns use the same moves. "Whole nets" ran at `bab27a8`, "now" at `d2d6138`. Among PCBench boards repaired both times the median removed track fell from 136 mm to 9.7 mm. One PCBench board that passed before no longer does. The gain combines reconnecting from good copper, two more search attempts, exact via sizes in the session file and accepting boards with zero-length segments. Their shares were not measured separately. The median search took 32 seconds on PCBench with nine boards running at once.

On PCBench the result by size is 332 of 344 under 100 pads, 356 of 409 from 100 to 299, 121 of 203 from 300 to 999 and 9 of 17 above that. Four-layer boards reached 63 of 100. 48 boards were run again at `8c1cb09` after a check of ours proved too broad, which changed two results. Neither corpus contains a pour or a custom rule file. Per-board records are in [the PCBench results](../results/eco_pcbench_v2.json) and [the D3 results](../results/eco_d3_routed_v2.json).

A [separate check](../results/eco_pcbench_v2_audit.json) of 20 repaired boards drawn at random found no open connection, no new violation and identical protected copper in all 47 candidates. On three of the boards the move had left a loose track end on a net that stayed connected. ManuRouter neither selected that net nor mentioned it.

### Against other routers

The same 973 moves, with only the routing step replaced. Everything else is ManuRouter's: which copper is removed, the retries, the fallback to whole nets, the KiCad checks and the acceptance rule.

| Router | Repaired | Median removed track, on 697 boards all three repaired |
|---|---:|---:|
| ManuRouter | 817 of 973 (84.0%) | 8.9 mm |
| The same engine with guidance, conflict search and restarts off | 773 of 973 (79.4%) | 9.4 mm |
| Freerouting 2.6.0, best of two tries | 735 of 973 (75.5%) | 11.7 mm |

The conflict search repaired 46 boards the plain pass did not, and lost 2. Freerouting repaired 13 that ManuRouter did not, and missed 95 that it did. It also used fewer vias. It received the edge rule that KiCad's export leaves out, exact joints with existing track and the same cleanup. Before those corrections it did visibly worse. Our router was developed on these boards and Freerouting was not. `experiments/routers.py` holds the adapters and [the comparison](../results/eco_router_comparison.json) every result.

## Pilot records

`./route.sh --workspace /private/dir --pilot-report` prints counts and times for every review in a workspace, with no names, paths or geometry. See the [pilot protocol](PILOT.md).

## Test notes

Run `python3 -m unittest discover -s tests -v` from the repository root. Set `ROUTE_TEST_BOARD` to the full path of the routed D3 0520 PCB to exercise /TMS repair, approval, native re-evaluation and rollback. The same variable enables the engineering change test. It opens a project with a pour, a moved part and a clearance rule, confirms that a board valid without the rule file is rejected with it and that a broken rule file stops the import, then approves a repair, writes it, reopens it from disk and restores the original bytes. Set `ECO_TEST_BOARD` to the routed 0400 PCB to include the existing ECO integration test. Both require the native environment.

In the saved five-net review the input and candidate both passed the evaluator. The proposal added 21.1 mm and one via while preserving 29 other routed nets. A separate run on the same selection reached 98.8% connectivity and failed the session check. ManuRouter withheld that result. This demo exercises review decisions on an already routed board. It does not measure repair success on customer projects.
