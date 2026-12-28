# Design partner pilot

Working material for milestone 3 of the [product queue](QUEUE.md). Nobody has been contacted. Nothing here sends a message or uploads a file. Partner names, boards, filled record sheets and pilot reports stay in a private directory outside this repository.

## Who qualifies

A team qualifies when all of these hold.

1. They design in KiCad 9 and reroute after engineering changes at least monthly. Examples are a moved or replaced part, a pin swap or a new clearance rule.
2. They can replay two or more past changes on a two- or four-layer board with straight tracks and through vias.
3. One engineer can spend about two hours on a supervised session at their own machine.
4. Someone with budget authority will join a 20-minute closing conversation.

Three teams count as independent when they work at different organizations on unrelated products.

## What to tell a partner before they agree

State the measured limits plainly. All were measured on variants of one sample board.

- ManuRouter first reconnects broken nets from the copper that is still good. When that fails it reroutes whole nets. Median removed track was 10 mm for moves of 1 to 2 mm on open-source boards.
- Simple net-name and net-class clearance rules guide the router. Every other custom rule is checked by KiCad after routing, and candidates that fail are withheld.
- A rule condition that KiCad accepts and that never matches goes undetected.
- Pours are refilled and checked by KiCad. The router protects existing thermal spokes on a second try. It does not otherwise reason about pour shape.
- Track arcs, blind vias and boards with more than four copper layers are out of scope.
- A session can end with no acceptable candidate. That outcome is recorded like any other.

## Agreement before the session

Settle these in writing and keep the answers with the record sheet.

| Question | Default to propose |
|---|---|
| Where does the work run? | On the partner's machine, in a workspace directory they choose |
| What leaves that machine? | The pilot report and the record sheet, after the engineer reads both |
| Who may see them? | The ManuSignal founders |
| How long is the workspace kept? | Deleted by the engineer at the end of the session unless they choose to keep it |
| May results be quoted? | Only with separate written permission, and never with board or net names |
| May decisions train a ranking model? | Not asked in this pilot. Milestone 4 asks separately |

## Session

1. **Setup.** The engineer copies a project to a scratch directory and starts ManuRouter with `--workspace` pointing at a private directory. Note the time taken to get a first board open, including any installation.
2. **Baseline.** For each change, the engineer states how long the manual reroute and review took originally and how they know. A commit history or timesheet is stronger than memory. Record which.
3. **Replay.** Open the project as it was just after the change and before rerouting. Accept or adjust the preselected nets. Run the comparison. Record every run, including runs with no candidate.
4. **Review.** The engineer reviews as they would for production and approves, rejects or rolls back. Ask them to think aloud and note each objection in their words.
5. **KiCad check.** After an approval, write the revision to the scratch project, open it in the KiCad editor and run DRC there. Record any difference from ManuRouter's result.
6. **Cleanup.** Time any manual fixes the engineer makes before they would release the board. A candidate that needs cleanup still counts, with its cleanup time.
7. **Report.** Run `./route.sh --workspace /private/dir --pilot-report > report.json`. The engineer reads it before sharing.

## What the pilot report contains

`--pilot-report` prints counts and times for every review in a workspace. It holds board size as layer, pad, net, pour, keepout and rule counts, the input error counts, each search attempt with its outcome and duration, the decision, and for an approved repair the changed net count, length and via change, whether it was the recommended one, and whether it was written to the project or rolled back. It contains no file names, paths, net names, rule names or geometry.

`proposal_to_decision_s` is wall clock from proposal to decision and includes time the reviewer was away. Use the hand-timed review figure from the record sheet for time saved.

## Record sheet

One per change. Times in minutes.

| Field | Value |
|---|---|
| Partner code and change number | |
| Kind of change | moved part / replaced part / pin swap / rule change / other |
| Manual baseline, reroute plus review | |
| Source of the baseline | commit history / timesheet / memory |
| Setup time for this change | |
| Search time, all runs | from the pilot report |
| Hands-on review time | |
| Cleanup time before release | |
| Outcome | adopted as is / adopted after cleanup / rejected / no candidate |
| Chosen candidate was the recommended one | yes / no / not applicable |
| Reasons for rejection or cleanup, in the engineer's words | |
| Rolled back after approval, and why | |
| Anything ManuRouter changed that the engineer considered out of scope | |
| KiCad editor DRC matched ManuRouter | yes / no, with the difference |

**Net time saved** for a change is the manual baseline minus the sum of setup, search, hands-on review and cleanup. For a rejected change or one with no candidate, the time spent is added to the baseline, so the saving is negative. Report the per-change figures and the median per partner. Do not average across partners.

## Closing conversation

Ask the questions as written and record the answers verbatim.

1. Who decides whether your team pays for a tool like this, and who signs?
2. How often does a change like the ones we replayed happen?
3. What would have to be true for you to use this on the next real change?
4. What would you pay for this workflow as it worked today, and on what basis: per seat, per board or per year?
5. Would you agree now to a paid follow-up on a live project? If not, what is missing?

A concrete buying decision is a yes with a price and an owner, or a no with the reason. "Interested" is recorded as no decision.

## Exit check for the milestone

- Three record sets from independent teams, each with two or more changes.
- Net time saved per change for every change attempted, including failures.
- One recorded buying decision per team.
- No partner file, name or net name in this repository.

## First message

A draft for a founder to send from their own address to someone they know. Edit the bracketed parts.

> Subject: Two hours on a KiCad reroute you have already done
>
> [Name], you mentioned rerouting after [the kind of change]. We have built a local tool that takes a KiCad 9 project after an engineering change, proposes up to three repairs and shows the copper diff. Each proposal is checked by KiCad's own DRC with your custom rules and refilled pours before you see it. Nothing is written to your project unless you approve it, and the original can be restored exactly.
>
> It is early. It handles two- and four-layer boards with straight tracks and through vias, and so far it has been measured on synthetic part moves on open-source boards, not on real engineering changes. I would like to find out whether it saves time on yours.
>
> Could one of your engineers spend about two hours replaying two past changes on their own machine? Your files stay there. Afterwards we would share a short record of times and outcomes that the engineer reads first, and ask 20 minutes of whoever owns the tooling budget.
>
> If that sounds useful, reply with a couple of dates. Please don't send any files.
