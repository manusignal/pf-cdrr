# ManuRouter Launch & Promotion Playbook (Wave 1: 1,182-Board KiCad ECO Benchmark)

Every claim below matches saved files in `results/eco_pcbench_v2.json`, `results/eco_router_comparison.json`, `results/eco_pcbench_v2_audit.json`, `results/guide_v1.json`, and `results/requests_by_another_model.json`.

---

## 0. Deploy `manusignal.com/research/kicad-eco-routing` First (Vercel)

1. Push `release/pf-cdrr` to GitHub (`git push origin main`).
2. In your `manusignal.com` `vercel.json`, add two rewrites alongside `/research/pcb-routing`:

```json
{
  "rewrites": [
    { "source": "/research/pcb-routing", "destination": "https://pf-cdrr.vercel.app/research/pcb-routing/" },
    { "source": "/research/pcb-routing/:path*", "destination": "https://pf-cdrr.vercel.app/research/pcb-routing/:path*" },
    { "source": "/research/kicad-eco-routing", "destination": "https://pf-cdrr.vercel.app/research/kicad-eco-routing/" },
    { "source": "/research/kicad-eco-routing/:path*", "destination": "https://pf-cdrr.vercel.app/research/kicad-eco-routing/:path*" }
  ]
}
```

3. Verify both live URLs load cleanly and the two `<video>` clips play before posting.

---

## 1. Hacker News (Best window: Tue–Thu, 8:00–9:30 AM PT)

- **URL:** `https://manusignal.com/research/kicad-eco-routing`
- **Title (79 chars, no "AI" buzzwords):**
  `We moved one part on 1,182 open-source PCBs and asked a tool to fix the routing`

- **Founder Comment (post within 2 minutes of submitting):**

> Hi HN — author here. Instead of pitching "autoroute a 20-layer board from scratch," we focused on the routing chore people actually hate: moving a part by 1–2 mm late in a KiCad layout and fixing the copper around it without wrecking the rest of the board.
>
> Three things surprised us once we measured on 1,182 real open-source KiCad boards (PCBench):
>
> 1. **898 of 1,056 boards fail KiCad DRC before you touch them** (mostly edge clearance, solder mask bridges, and courtyard overlaps). Any tool that demands a zero-error board rejects almost every real project, so we had to diff violations by KiCad item UUID and reject only new errors, opens, shorts, or anything touching an edited net.
> 2. **Keeping surviving copper mattered more than the router algorithm.** Ripping up whole nets only repaired 694/973 (71.3%) and tore out a median of 136 mm of track. Removing only broken segments and reconnecting from good copper jumped to 818/973 (84.1%) and dropped median removed track to 9.7 mm.
> 3. **Fair comparison against Freerouting 2.6.0:** Inside our exact same good-copper + KiCad-DRC harness (plus giving Freerouting the board edge rule KiCad's export drops), Freerouting repaired 735/973 (75.5%) vs. 817/973 (84.0%) for ours—and it solved 13 boards ours missed with fewer vias.
>
> Honest caveats: these are synthetic 1–2 mm part moves (not recorded production ECOs), we fixed bugs while looking at failures on this corpus, pours and `.kicad_dru` custom rules work on our sample KiCad 9/10 projects but aren't in the 1,182-board set, and our packaged KiCad plugin is an early preview that needs a Mac with Apple silicon and macOS 26 (GPLv3 source is on GitHub: https://github.com/manusignal/pf-cdrr). If you're on Linux/Windows and just want to click something in the browser, there's also a 240 KB WebAssembly demo of the bare-board core linked from the article.
>
> If anyone has a public KiCad repo with a messy part move or ECO they want to see tested, drop the link in the comments and I'll run ManuRouter on it and post the KiCad-verified copper diff.

---

## 2. KiCad Official Forum (`forum.kicad.info` → External Plugins / Showcase) & `r/KiCad` + `r/PrintedCircuitBoard`

- **Attach natively:** `visuals/manurouter_in_kicad.mp4` (74 seconds, real KiCad 10.0.9 editor).
- **Title:**
  `ManuRouter (GPLv3): KiCad 9/10 plugin for verified ECO rerouting — tested on 1,182 open-source boards (looking for 3 testers)`

- **Body:**

> Hi everyone,
>
> I've been building **ManuRouter** (GPLv3), a local tool and KiCad 9/10 plugin for repairing routing after small engineering changes (moving a part, swapping pins, or tightening a clearance rule) without tearing up the rest of the board.
>
> The attached 74-second video shows it running inside KiCad 10.0.9: select broken nets (or optionally describe the change using a local Ollama/LM Studio model — no LLM required), compare up to 3 candidates verified by KiCad's own DRC + refilled pours + `.kicad_dru` rules, inspect the copper diff, and apply back to the open board with byte-for-byte rollback.
>
> **What we measured across 1,182 open-source KiCad boards (PCBench, synthetic 1–2 mm part moves):**
> - **818 / 973 (84.1%)** attempted changes repaired and verified by KiCad DRC (with **0 nm** change to untouched tracks/vias).
> - Reconnecting from surviving copper cut median removed track from **136 mm → 9.7 mm** compared to rerouting whole nets.
> - **898 / 1,056** real boards already have pre-existing DRC errors, so ManuRouter diffs violations by UUID and allows untouched pre-existing violations while rejecting any open net, short, or new violation.
> - Same harness with Freerouting 2.6.0: **735 / 973 (75.5%)** vs **817 / 973 (84.0%)** for ManuRouter (and Freerouting solved 13 boards ours missed).
>
> Full writeup (including everything that still fails): https://manusignal.com/research/kicad-eco-routing
> Source (GPLv3): https://github.com/manusignal/pf-cdrr
>
> **Honest limits today:** 2- and 4-layer boards with closed outlines, straight tracks, and through vias. The packaged plugin needs a Mac with Apple silicon and macOS 26 right now, and has not been tried on a second Mac yet (Linux/Windows packaging is next depending on demand).
>
> **Looking for 3 KiCad 9/10 users with a Mac on macOS 26:** If you regularly reroute after ECOs and would spend ~2 hours replaying 2 past changes locally on your own machine (nothing leaves your computer), reply here or email hello@manusignal.com — or drop a link to a public KiCad repo and I'll run a repair and share the diff.

---

## 3. X / Twitter & LinkedIn

- **Attach natively:** `visuals/manurouter_in_kicad.mp4` (or `visuals/manurouter_guided.mp4` for a follow-up post 2 days later).
- **Post 1 (Main Post):**

> We moved one component by 1–2 mm on 1,182 real open-source KiCad boards and tested whether software could repair the copper—judged strictly by KiCad's own DRC.
>
> Four things we actually found:
> • 898 of 1,056 real boards fail spotless DRC before you touch them
> • Keeping surviving copper cut median removed track from 136 mm → 9.7 mm (818/973 repaired, 84.1%)
> • Same repair harness with Freerouting 2.6.0: 735/973 (75.5%) — the process around the router mattered more than the router
> • 0 nm drift on untouched copper, checked by KiCad UUID
>
> Here is ManuRouter (GPLv3) running inside KiCad 10.0.9 (74s):

- **Reply 1 (Links + CTA):**

> Full honest writeup (including what failed, the synthetic-move caveats, and our audit): https://manusignal.com/research/kicad-eco-routing
>
> GPLv3 code: https://github.com/manusignal/pf-cdrr
> Zero-install 240 KB WebAssembly routing core in the browser: https://manusignal.com/research/pcb-routing
>
> Reply with any public KiCad repo + a part move and I'll run it and post the copper diff.

---

## 4. Keep Waves 2 & 3 Separate (Space 1–2 Weeks Apart)

- **Wave 2:** the whole-board comparison with CADET and PCBRouteAgent, for AI researchers. The draft and its caveats are in `launch/AI_ROUTER_COMPARISON.md`. Never quote the numbers without saying that we developed on these boards.
- **Wave 3:** *"Let code do everything except the part that needs language"*, the request reader, using `results/requests_by_another_model.json` and `results/requests_non_routing.json`. Do not lead with the 9B model's 162 to 352. The 4B model went from 327 to 348 and Gemma E4B from 331 to 332.
