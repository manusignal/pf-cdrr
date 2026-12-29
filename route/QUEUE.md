# ManuRouter product queue

The current local build compares up to three verified repairs on KiCad projects with custom rules and zones. The following items are queued in order. This file tracks planned work. It sends no invitations and starts no training or background jobs.

## 2 · KiCad integration — built

- [x] Open a project copy with the matching board, project settings and custom rule file. Capture the source revision and refuse to apply if the project changes during review.
- [x] Handle copper zones, keepouts and refill. Show the resulting zone changes, preserve protected copper and fail closed when the native verifier cannot load rules.
- [x] Exercise a real engineering change with a moved component, affected nets, an untouched ground pour and a rule requiring a larger clearance. Verify the candidate in KiCad, approve a new revision, reopen it and roll back.

**Exit check** — A board that is valid without the rule file fails native DRC with it, and the project is restored byte for byte. A founder approved a candidate, wrote it to the project and checked it in the KiCad editor.

Carried forward, in order of impact on real projects. See the [measured limits](README.md#pilot-scope).

- [x] Repair boards where a pour is the only connection for some pads. Tested on one board with one signal net.
- [x] Give the router pour integrity, starting with thermal spokes. Existing spokes along the pad axes are protected on a retry. Tested on two moves of one part.
- [x] Reroute only the connections affected by a move instead of the whole net. Median removed track on PCBench fell from 136 mm to 9.7 mm and repairs rose from 694 to 818 of 973.
- [ ] Offer nets where a move left a loose end although the net is still connected.
- [ ] Accept shorts drawn into a footprint, such as solder jumpers, if the reviewer agrees. Today they block every repair.
- [ ] Detect rule conditions that KiCad accepts and never matches.
- [ ] Measure router behavior around keepouts on more than one case.

## Install and KiCad button

- [x] Run on the official KiCad 9.0.8 and 10.0.9 applications. Only routing uses the bundled engine.
- [x] Build a folder without references to the build machine and run it with the development folders blocked.
- [x] Add a button that opens the board in ManuRouter and places an approved repair on the open board.
- [ ] Rebuild the engine for older macOS versions.
- [x] Release under GPL version 3 or later.
- [x] Install without an Apple Developer account, by a Terminal command.
- [x] Describe, search, compare and apply inside KiCad, with a choice of language model.
- [ ] Publish the engine source next to the first release.
- [ ] Install it on a second Mac.
- [ ] Try KiCad 10's demo projects. They have pours, and two have custom rule files, though those two exceed four layers.

## 3 · Three design partners — in preparation, nobody contacted

The [pilot protocol](PILOT.md) holds the qualification criteria, the agreement, the session steps, the record sheet, the closing questions and a draft first message. `--pilot-report` exports the measured part of each record.

- [ ] Recruit three teams that regularly reroute KiCad projects after engineering changes. Obtain permission for each board, agree on retention and work locally.
- [ ] For each change record the manual baseline and the time for setup, solving, review and cleanup. Record adoption, rejection reasons, rollback and any out-of-scope change.
- [ ] Ask who owns the budget, what they would pay for this workflow and whether they would agree to a paid follow-up.

**Exit check** — Record evidence from three independent teams, including net time saved per change and a concrete buying decision. Keep private project data out of this repository.

## 4 · ML ranking

- [ ] Ask separately for permission to use decision data. Keep explicit rejections, unchosen alternatives and rolled-back approvals distinct.
- [ ] Start with derived, consented measurements. Evaluate a simple ranker against the transparent score on held-out board families.
- [ ] Compare first-choice agreement, review time and rollback rate. Retain the deterministic fallback and native verification.

**Exit check** — Document whether held-out results justify adoption. Keep model recommendations advisory.

## 5 · Agentic routing

- [ ] Give the search loop explicit editable and protected nets, layer and via limits, and time and attempt budgets.
- [ ] Use prior verification failures to select the next routing strategy. Record each attempt and stop on budget exhaustion or repeated results.
- [ ] Compare equal-budget completion, disruption and verification rates against the current search.

**Exit check** — No candidate outside the approved scope reaches review. No agent can approve its own changes.

## 6 · LLM interface — built ahead of order

- [x] Translate a change request into a structured draft of editable nets, exclusions, objectives and limits. Resolve exact board names and flag ambiguity.
- [x] Show the draft for confirmation before routing. Keep approval of the actual repair separate.
- [x] Test unknown nets, conflicting constraints, ambiguous instructions and attempted scope expansion. Covered with stand-in model answers.
- [x] Score a real model on `experiments/eval_intent.py`. A local Qwen3.5 9B passed 15 of 16 requests it was run on once, at a median of 3.6 seconds per draft, and all 31 of the requests used while building.
- [x] Bring a draft under ten seconds.
- [x] Score a model on many boards. 190 of 208 on wording used once, against 87 for a control without a model.
- [ ] Score it on requests written by someone else. Tune a model only if real requests show errors that the design cannot fix.
- [ ] Refuse "Connect A to B", and recognize "direct" as a wish for short tracks.
- [x] Let the router follow guidance on layers, components to avoid and marked areas.
- [ ] Offer a softer form when strict guidance fails, and say how far the best route departs from it.
- [ ] Add width and spacing wishes. Test guidance on four-layer boards.
- [x] Stop a small model from blocking a valid request with a question about something ManuRouter does not need. Questions are typed and checked against the request.

**Exit check** — Ambiguous requests cannot modify copper. A reviewer can trace each approved constraint to the original request. Both hold in the tests. Group names such as "the JTAG signals" are not resolved to nets.

## Evidence on boards that are not ours

- [x] Run the engineering change benchmark on the 1,182 human-routed PCBench boards and on the 677 D3 boards routed by PF-CDRR. 694 of 973 and 425 of 608 attempted changes were repaired. Every status is in `results/`.
- [x] Find out why PCBench changes get no repair. Every attempt is now recorded. About half of the remaining failures are nets the router cannot complete.
- [ ] Add a corpus with pours. PCBench keeps the original files with zones as `raw.kicad_pcb` in older KiCad formats.
- [ ] Build a benchmark from recorded changes. Use two tagged revisions of an open hardware board, with the earlier copper and the later placement as input and the designer's reroute as the reference.
- [ ] Run projects that ship a `.kicad_dru` file. None of the local corpora has one.
