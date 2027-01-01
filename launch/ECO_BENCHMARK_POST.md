# We moved one part on 1,182 open-source boards and asked a tool to fix the routing

**Draft for review. Not published. Every number comes from `results/eco_pcbench_v2.json`, `results/eco_pcbench_v2_audit.json` and `results/eco_d3_routed_v2.json`.**

![A typed request, a drafted scope and verified repairs, recorded in real time](../visuals/manurouter_typed_request.gif)

Rerouting after a small change is a chore every board designer knows. A part moves two millimeters and the copper around it has to be repaired by hand. We wanted to know how often software can do that on real boards, change little, and have KiCad agree that nothing got worse.

## The test

We took PCBench, 1,182 open-source KiCad boards with their designers' own routing. On each board we moved one small component by 1 to 2 mm to a spot clear of other parts. The part and direction come from a seed derived from the board's name. ManuRouter then had to reconnect the board by editing only the nets the move broke.

KiCad 9's own design rule check judged each result. A repair counted only when

- no connection was left open and nothing was shorted,
- no rule violation appeared that the board did not already have on the same items,
- every track and via outside the edited nets was unchanged.

## What happened

| Outcome | Boards |
|---|---:|
| Repaired, verified by KiCad | 818 |
| Attempted, no acceptable repair found | 155 |
| Outside what the tool accepts, mostly boards without a closed outline | 126 |
| The move broke nothing | 83 |
| **Total** | **1,182** |

That is 818 of the 973 changes attempted, or 84%, and 69% of all boards.

| Pads on the board | Repaired |
|---|---:|
| Under 100 | 332 of 344 |
| 100 to 299 | 356 of 409 |
| 300 to 999 | 121 of 203 |
| 1,000 or more | 9 of 17 |

Four-layer boards did worse than two-layer ones, 63 of 100. All 136 boards that started with no rule violations were repaired.

## Is that good? We asked two other routers

We gave the same 973 repairs to Freerouting, the best-known open-source autorouter, and to a plain version of our own router with its conflict search switched off. Only the routing step changed. Each got our process around it: remove only what is broken, retry, and let KiCad judge.

| Router | Repaired |
|---|---:|
| ManuRouter | 817 (84%) |
| Plain version, no conflict search | 773 (79%) |
| Freerouting 2.6 | 735 (76%) |

This second run of ours repaired 817 instead of 818. Freerouting got a second try with the board edge rule, which KiCad's export leaves out. Its failures were not all the same boards as ours: it solved 13 that we did not. The main lesson for us is that the process around the router matters more than the router. Rerouting whole nets with our own engine had reached only 71%.

## Keeping the designer's track

Our first version rerouted every affected net from scratch. It repaired 694 of the same 973 changes, and a typical repair tore out 136 mm of good track to follow a 2 mm move. The current version removes only the track that is in the way and reconnects from what is left. On the boards both versions repaired, the median dropped to under 10 mm.

It also repaired more boards. Part of that comes from keeping good copper, part from fixing faults of our own that the failure log exposed.

## Most real boards do not pass DRC to begin with

898 of the 1,056 boards we could open in the first run reported errors before we touched them, most often edge clearance, courtyard overlap, pad clearance and solder mask bridges. A tool that demands a spotless board refuses nearly all of them. Ours compares the board before and after, violation by violation, and accepts a repair only when it adds nothing.

## We checked our own checker

We drew 20 repaired boards at random, ran them again and tested all 47 resulting candidates with a separate script. None had an open connection or a new violation, and protected copper was identical in all of them. On three boards the move itself had left a loose track end on a net that was still connected, and the tool did not point it out.

## What this does not show

- The changes are synthetic. Nobody recorded these moves in a real project, and no engineer judged whether the new routes are good ones. KiCad says they are legal, which is a lower bar.
- We improved the tool while looking at failures on these same boards, so this is not a score on unseen data. That also favors us over Freerouting.
- Results vary a little between runs. When we repeated 90 of the repaired boards, 88 were repaired again.
- This corpus has no copper pours and no custom rule files. On dense real boards with ground pours ManuRouter often finds no repair: 6 of 12 small moves on StickHub and 0 of 12 on One Air Max, two KiCad demo boards. Custom rule files work on our sample board and are untested at scale.
- The boards are two- and four-layer designs with straight tracks and through vias.
- On 677 boards routed by our own router instead of a person, the same test repaired 524 of 608 changes, or 86%.

## Tell us we are wrong

If you reroute KiCad boards after engineering changes and would spend two hours replaying a couple of your own, write to hello@manusignal.com. Please don't send files.
