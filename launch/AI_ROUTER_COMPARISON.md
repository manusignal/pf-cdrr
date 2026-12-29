# Draft: a router without training against published AI routers

*Not published. Check every number against `results/scratch/` before posting.*

Three recent papers route the same open-source KiCad boards: [PCBWorld](https://arxiv.org/abs/2607.05915), the benchmark; [CADET](https://arxiv.org/abs/2611.16913), a policy trained on 100,000 generated boards; and [PCBRouteAgent](https://arxiv.org/abs/2611.08175), a language model that plans while KiCad's router draws. We ran our router, which uses no training, on the same board lists. A board counts when every connection is made and KiCad reports no error.

| Boards | Ours | Freerouting 2.6, our run | CADET, one try | CADET, best of 3 | PCBRouteAgent, Claude Opus 5.5 |
|---|---|---|---|---|---|
| Small, 99 | **98** | 95 | 89.5% | 96.3% | 94 |
| Medium, 141 (CADET's test half) | **135** (95.7%) | 118 | 67.2% | 79.8% | not reported |
| Medium, 10 (PCBWorld's agent list) | **10** | 9 | not reported | not reported | **10** |
| Large, 10 (same list) | **9** | 6 | not reported | not reported | 4 |

## Read this before quoting it

- **We developed on these boards.** The others kept their test boards apart. On 205 new boards from CADET's own generator, which we patched to run on a newer engine, we finished 203 and Freerouting 190.
- Results of the other methods come from their papers, on other computers. We ran only Freerouting, a newer version than theirs, in two settings, and show the better one.
- Our router tries again inside its time limit: 45 seconds per board, 120 for large ones. Medium boards took 4.5 seconds on average. Without most of those retries it finishes 110 of the 141.
- On the 10 large boards we placed 43 vias on average, PCBRouteAgent 21 with six boards unfinished, and Freerouting 37.
- Ten boards are few. One board is ten points.
- Passing KiCad's check is not the same as a good layout. Differential pairs, return paths and noise are not judged here.

## What none of these papers measures

They start from an empty board. ManuRouter's main job is a finished board after a change: keep the good tracks, follow a written request, and let KiCad check the result. That test is in [the ECO article](ECO_BENCHMARK_POST.md).
