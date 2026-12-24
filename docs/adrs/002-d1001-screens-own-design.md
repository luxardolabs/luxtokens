# ADR-002: The D1001 desk display has its own design, apart from the web pages

- **Status:** Accepted
- **Date:** 2026-12-05
- **Deciders:** the owner
- **Supersedes:** —
- **Superseded by:** —
- **Related:** LUXTOKENS-37 (the desk display epic), LUXTOKENS-58 (its firmware) · [ADR-001](001-web-pages-one-shell-fleet-stack.md) (the web pages) · `firmware/d1001/DESIGN.md` (the display's grid and sizes)

## Context

The reTerminal D1001 is a 1280×800 panel on a desk, read from a distance and swiped between screens. A browser page is read close up, in a window of any size. The same figures appear on both, but the two are different media.

The owner set the display's rule on 2026-12-04:

- "why can't you have them fill side to side?"
- "use all of the space - period"
- "the pixels go right up to the edge"

and its consistency rule on 2026-12-05:

- "don't forget consistency"
- "think about the design of this page more (or pages) as a grounding"

The web pages' rule is the opposite: one narrow column (ADR-001). Each front end applying the other's rule is the mistake this ADR prevents.

## Decision

1. **The display fills its screen.** Charts, heatmaps and bars run edge to edge (x 0..1280, down to the page dots at y 800). Text keeps a small inset, the bezel is the frame, and there are no inner margins.
1. **One grid for every display screen,** written in `firmware/d1001/DESIGN.md`. It is the one home for the display's sizes, and is read before laying out any screen.
1. **What the two share:** the theme packs (the display takes a pack and a scheme from its settings), the colour keys the usage API sends (`m-1`.., `seg-1`..), and the figures. **What they do not share:** layout, sizes and density. A web rule (Today's column, the web's text sizes) is never applied to the display, and a display rule (edge to edge) never to the web.
1. **Who owns it:** the display's screens are the display agent's (`agent:display`). The web pages and the usage API it reads are the backend agent's.

## Consequences

- A change to the usage API's colour keys or theme pack names breaks the display. Those stay stable, and Tailwind's `m-1`..`m-5` utilities are blocked rather than the keys renamed (ADR-001).
- The display is checked on the device, or its screenshots, for empty bands; the web pages by pixel comparison with their last look.
