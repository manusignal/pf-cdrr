# How disconnecting a second trace helped finish a PCB

**ManuSignal Research Team** · [Read the paper](paper.pdf) · [Download 677 board records](site/research/pcb-routing/results.csv)

An STM32 board had one connection left. Every promising path out of pin PB8 ran into copper we had already placed. The move that got us unstuck left **two** connections open.

![The open connection count on board 0455 goes from one to two, then one and zero](visuals/macro_mcts_nonmonotonic_rescue_0455.gif)

Our solver saved a checkpoint and cut a small patch around PB8. That first edit left eight dangling copper features. A second move narrowed a trace near the reset net. A third rerouted a group of nets around PC14. KiCad then reported full connectivity and zero counted violations.

A rule that accepts only immediate progress would have discarded the first move. We kept it because the target was clear, the newly blocked nets were different and we could restore the original layout if the next move failed.

## How we pick the next edit

We probe paths through a congested area, charging a penalty for crossing occupied space. A net that keeps appearing in the way is a candidate for repair. The solver can try a different layer, remove a patch of copper, exchange two routes or reconnect a group of neighboring nets. It scores the resulting board, remembers promising alternatives and revisits branches with a mix of good scores and unexplored actions.

We ran three configurations on the same 30 hard PCBWorld boards. Greedy KiCad routing passed 13. A global plan followed by one-pass routing passed 12. Allowing conflict-directed repair raised the count to 26. The latter two runs averaged 14.3 and 34.0 seconds respectively. We need an equal-time comparison to isolate the value of the extra search.

## What happened across 677 boards

The first KiCad-backed run passed 588 designs. Longer retries solved another 16 of 64 selected hard cases. Tree search then finished 11 of 38 remaining near misses, bringing the total to **615/677 (90.84%)**. Seven of those 11 recorded solutions used multiple actions. A learned policy solved eight of the same 38 cases, all covered by the heuristic. We kept the heuristic.

A separate native C++ engine, OctiEngine, passed **521/677 (76.96%)** under shorter budgets. Nine boards passed only with that engine. A useful next experiment is to test a policy that switches engines within a fixed total budget.

[Run the sample-board WebAssembly demo locally](README.md#try-the-research-preview). Its routing loop differs from the native runs and it does not certify the layout.

## Which boards still fail?

The staged method passed 219 of 256 two-layer hard boards, 22 of 35 four-layer boards and zero of one eight-layer board. We developed on this corpus. These results tell us little about dense eight-layer designs or the amount of manual review an engineer would need.

We are recruiting teams with a recent two- or four-layer KiCad revision. If a small change cost you hours of rerouting, [tell us about the change](mailto:hello@manusignal.com?subject=KiCad%20routing%20pilot). Please leave out confidential details and board files. We’ll agree on a local review process before looking at a design.
