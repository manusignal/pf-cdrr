# Research launch drafts

Hold until the article, demo, paper and CSV are reachable in a signed-out browser. Confirm the canonical URL before posting. No release or arXiv identifier has been announced.

## Show HN

**Show HN: A PCB router that can undo a good trace to finish a board**

https://manusignal.com/research/pcb-routing/

On an STM32 board we had one connection left. The first move in a successful repair left us with two. We saved the copper at each step and wrote up how the search found its way back to zero.

The article includes a sample-board browser router, a four-page paper and board-level results. Our staged KiCad pipeline passed 615 of 677 PCBWorld designs. The separate C++ engine behind the browser demo passed 521 in native tests.

I’d love feedback from layout engineers. What would you check before accepting a repaired route?

## KiCad community

**Which changes make a DRC-clean reroute unacceptable?**

We’re testing local routing repair for two- and four-layer KiCad projects. Our research article shows a blocked STM32 pin, the intermediate copper and the final layout. You can try three examples in the browser.

https://manusignal.com/research/pcb-routing/

If a recent change forced you to redo a difficult section, what did you protect and how long did review take? For a supervised pilot, contact hello@manusignal.com with a description only. Please keep private designs out of public threads and email.
