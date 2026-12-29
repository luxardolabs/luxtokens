# ADR-001: The web pages share one layout, one navigation and the fleet's front-end stack

- **Status:** Accepted
- **Date:** 2026-12-05
- **Deciders:** the owner
- **Supersedes:** —
- **Superseded by:** —
- **Related:** LUXTOKENS-74 (this change), LUXTOKENS-75 (the guard gap that let it drift) · [ADR-002](002-d1001-screens-own-design.md) (the desk display, a separate design) · luxcapital `app/services/views/layout_view_service.py`, `app/templates/web/macros/` (the source copied)

## Context

luxtokens has two front ends with two designs. The **web pages** (Today, Trends, the admin pages) are read in a browser. The **D1001 desk display** (`firmware/d1001/`) is a 1280×800 panel. This ADR is the web's; ADR-002 is the display's.

The web pages drifted:

- The admin pages had a second layout with no settings menu.
- Pages came in three widths: Today's column, a 900px page, and Trends at 1,400px.
- Each admin page had its own hand-written top-bar links.
- The CSS was written by hand, and a one-off macro library stood in for the fleet's Tailwind build and macros.

The fleet's other web apps (luxcapital, luxwx) share one shape:

- a layout service registers every page by route name, as the templates' context processor;
- one layout draws it;
- Tailwind is compiled in the image's css stage;
- the macro library is the fleet's (buttons, forms, tables, badges, icons).

The owner, 2026-12-05:

- "every one of our repos have a fucking nav framework"
- "I fucking use tailwind everywhere"
- "the Web pages need to be consistent"
- "I love our UI right now - is what you're doing going to destroy the look?"

## Decision

1. **One navigation registry.** `app/services/views/navigation_view_service.py` (luxarch's navigation-registry, since 0.392.0; before it, luxcapital's `layout_view_service.py`) lists the pages, the admin section's tabs and the gear menu's links by route name. It is wired as the templates' context processor, and the library's `nav_links` and `tabs` draw its groups. Adding, removing or reordering a page or a tab is an edit to `NAVIGATION` there, and a page draws no navigation of its own.

1. **One layout.** `layouts/base.html` draws, on every signed-in page:

   - the top bar: the pages, the admin's name, Sign out, and the settings gear;
   - the current section's tabs.

   `layouts/auth.html` is for the pages before signing in (sign-in, first setup) only.

1. **One width.** Every page is Today's column, and every page below the bar is one scrolling column (`.page`).

1. **The fleet's front-end stack.**

   - Tailwind compiles `app/static/css/input.css` to `app/static/css/app.css` in the image's css stage (`luxarch --emit css-stage`); the output is gitignored, and `make css-watch` rebuilds it locally.
   - Every button, field, menu and tab row comes from luxarch's macro library (`macros/library/`, since luxarch 0.392.0), unedited but for its skins; tables, badges and icons are luxcapital's.
   - Every macro is drawn live at `/admin/components` (`partials/components.html`, the catalogue `fw.component_registry` reads).

1. **luxtokens' look is kept.** Tailwind's colours are the theme packs' variables (`tailwind.config.js` maps `brand`, `surface`, `neutral`, `fg` and the fleet macros' red, emerald, amber, orange and purple onto them). So every fleet macro follows the reader's pack and scheme, and the 15 packs keep their contrast and colour-blind checks (`tests/test_theme_packs.py`).

   - Tailwind's preflight is on since luxarch 0.392.0, whose library is made over it; `input.css` puts back what the pages want of a browser (a dropdown's chevron, a link's line in text).
   - Today's and Trends' own components (`macros/ui.html` and the rules in `input.css`) are unchanged.
   - A change to the web stylesheet is checked by comparing screenshots of Today and Trends pixel for pixel.

## Consequences

- A luxtokens class name that is also a Tailwind utility is a collision. `m-1`..`m-5` are the model colours and the usage API's palette keys, so they are on Tailwind's `blocklist`. luxtokens' section class is `section`, because Tailwind's `block` is used by the fleet macros.
- The page policy (`script-src 'self'`) runs no Alpine, so the fleet library's arm-then-fire buttons are `arm_button` with a page script of its own (`static/js/arm.js`): a destructive action presses again to confirm ([DESIGN.md](../DESIGN.md) §8).
- What goes inside the shell (page tops, button placement, actions, fields, figures, narrow screens) is [DESIGN.md](../DESIGN.md), held by luxarch's `fw.design_*` rules and `tests/test_design_*.py`.
- The guard did not catch the drift (LUXTOKENS-75): the component rules accept any repo-local macro, and the design rules are opt-in.
