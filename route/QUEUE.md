# ManuSignal Route product queue

The current local build compares up to three verified repairs. The following items are queued in order. This file tracks planned work. It sends no invitations and starts no training or background jobs.

## 2 · KiCad integration — next

- [ ] Open a project copy with the matching board, project settings and custom rule file. Capture the source revision and refuse to apply if the project changes during review.
- [ ] Handle copper zones, keepouts and refill. Show the resulting zone changes, preserve protected copper and fail closed when the native verifier cannot load rules.
- [ ] Exercise a real engineering change with a moved component, affected nets, an untouched ground pour and a rule requiring a larger clearance. Verify the candidate in KiCad, approve a new revision, reopen it and roll back.

**Exit check** — An engineer can review the full change in KiCad. A deliberately invalid candidate fails native DRC and the original project can be restored byte for byte.

## 3 · Three design partners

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

## 6 · LLM interface

- [ ] Translate a change request into a structured draft of editable nets, exclusions, objectives and limits. Resolve exact board names and flag ambiguity.
- [ ] Show the draft for confirmation before routing. Keep approval of the actual repair separate.
- [ ] Test unknown nets, conflicting constraints, ambiguous instructions and attempted scope expansion.

**Exit check** — Ambiguous requests cannot modify copper. A reviewer can trace each approved constraint to the original request.
