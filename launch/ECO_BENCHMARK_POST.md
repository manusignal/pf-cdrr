# We moved one part on 1,182 open-source boards and asked a tool to fix the routing

**Draft for review. Not published. Every number comes from `results/eco_pcbench_v1.json` and `results/eco_d3_routed_v1.json`.**

Rerouting after a small change is a chore every board designer knows. A part moves two millimeters and an afternoon goes into repairing copper around it. We wanted to know how often software can do that repair on real boards and have KiCad agree that nothing got worse.

## The test

We took PCBench, 1,182 open-source KiCad boards with their designers' own routing. On each board we moved one small component by 1 to 2 mm to a spot clear of other parts. The part and direction come from a seed derived from the board's name. Then ManuSignal Route had to reconnect the board by rerouting only the nets the move broke, leaving every other track exactly as the designer drew it.

KiCad 9's own design rule check judged each result. A repair counted only when

- no connection was left open and nothing was shorted,
- no rule violation appeared that the board did not already have on the same items,
- every track and via outside the rerouted nets was unchanged.

## What happened

| Outcome | Boards |
|---|---:|
| Repaired, verified by KiCad | 694 |
| Attempted, no acceptable repair found | 279 |
| Outside what the tool accepts, mostly boards without a closed outline | 126 |
| The move broke nothing | 83 |
| **Total** | **1,182** |

That is 694 of the 973 changes attempted, or 71%, and 59% of all boards.

Size decides most of it.

| Pads on the board | Repaired |
|---|---:|
| Under 100 | 301 of 344 |
| 100 to 299 | 303 of 409 |
| 300 to 999 | 88 of 203 |
| 1,000 or more | 2 of 17 |

Four-layer boards did worse than two-layer ones, 41 of 100. Boards that started with no rule violations did best, 130 of 136.

A median repair took 15 seconds of search and rerouted 2 nets. In 373 of the 694 repairs the tool found one acceptable route. In the rest it offered two or three to choose from.

## Three things real boards taught us

**Most real boards do not pass DRC to begin with.** 898 of the 1,056 boards we could open reported errors before we touched them, most often edge clearance, courtyard overlap, pad clearance and solder mask bridges. A tool that demands a spotless board refuses nearly all of them. Ours now compares the board before and after, violation by violation, and accepts a repair only when it adds nothing. 567 of the 694 repairs carried over violations the designer had already accepted.

**KiCad's check catches what a router misses.** In 65 repairs KiCad rejected a route and a later attempt passed. One cause we traced is new track running through a pad's solder mask opening, which many older boards make wider than their track clearance.

**We checked our own checker.** We drew 12 repaired boards at random, ran them again and tested all 24 resulting routes with a separate script. All 24 had no open connection, no new violation and byte-identical protected copper.

## What this does not show

- The changes are synthetic. Nobody recorded these moves in a real project, and no engineer judged whether the new routes are good ones. KiCad says they are legal, which is a lower bar.
- The tool reroutes each affected net as a whole. A median repair removed 137 mm of existing track to follow a move of 1 to 2 mm.
- This corpus has no copper pours and no custom rule files. Both work on our own sample board and are untested at scale.
- The boards are two- and four-layer designs with straight tracks and through vias.
- On 677 boards routed by our own router instead of a person, the same test repaired 425 of 608 changes, or 70%.

## Try it or tell us we are wrong

The benchmark script, the per-board results and every failure are in the repository. If you reroute KiCad boards after engineering changes and would spend two hours replaying a couple of your own, write to hello@manusignal.com. Please don't send files.
