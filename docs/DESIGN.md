# Web design

The visual and layout decisions the web pages' macros carry (Today, Trends, Breakdowns, Report, Insights, the admin pages, sign-in). A macro implements one of these; a page never restates one with raw classes. Each rule names the published guidance it rests on, so a change to it is argued against that source, not against taste. ADR-001 decides the shell (one layout, one navigation registry, one column, the fleet stack); this is what goes inside it. Every button, field, menu and tab row is the fleet's macro library (`macros/library/`, luxarch's, unedited but for its skins); a control of our own calls it. The D1001 display has its own design (ADR-002, `firmware/d1001/DESIGN.md`).

The mechanical subset is held by luxarch's `fw.design_*` rules (`[design]` in `.luxarch.toml`, `luxarch --playbook design-decisions`) and by `tests/test_design_*.py`; the rest is held by review against this page.

## Sources

- **Material Design** (material.io): elevation shown by lighter surfaces, not shadows; a form's actions sit at its end, the primary one last; a destructive action asks for confirmation in place.
- **WCAG 2.2**: SC 1.4.3 contrast (4.5:1 for small text), SC 1.4.11 non-text contrast (3:1, a field's border and its focus mark), SC 1.4.1 use of colour (colour never the only signal), SC 1.4.10 reflow (a page works at 320 CSS px, 400% zoom, without scrolling in two directions, a data table excepted), SC 2.4.7 focus visible.
- **Stephen Few, _Information Dashboard Design_** (2nd ed., 2013): the most important figure is the most prominent; related measures are grouped; colour and decoration are spent only on meaning.
- **Edward Tufte, _The Visual Display of Quantitative Information_** (1983): data-ink, no chartjunk.
- **Wathan & Schoger, _Refactoring UI_** (2018): hierarchy from size, weight and contrast before colour; fewer borders; space before lines; actions aligned to where the eye ends.
- **Nielsen Norman Group**: "Confirmation Dialogs Can Prevent User Errors (If Not Overused)" (2018) and "Place Buttons Where Users Expect Them" (the primary action at the end of the reading path).
- **Apple Human Interface Guidelines, Layout**: content fits the device's width, scrolls in one direction, and keeps the controls people use most within reach at the top.

## 1. One neutral family, the reader's theme

Every colour is a theme pack's variable (`app/static/css/themes.css`, 15 packs, each dark and light; `tailwind.config.js` maps Tailwind's names onto them). The neutral steps are `neutral-*` (and the tokens `fg`, `fg-muted`, `fg-subtle`, `surface-*`); Tailwind's `slate`, `gray`, `zinc` and `stone` are not used: two neutral families read as two products. *(Material; Refactoring UI)*

The macro library draws with twelve names (`[color_tokens]` in `.luxarch.toml`, `--color-*` in `input.css`), the owner's choice of 2026-12-29 with `danger-text`, the same red, beside `danger`, so it follows the reader's theme too:

| Token                  | Is the pack's                                  | Why                                              |
| ---------------------- | ---------------------------------------------- | ------------------------------------------------ |
| `fg`, `fg-muted`       | text, dim                                      | dim is the quietest text allowed (§2)            |
| `surface`, `surface-2` | panel, a tenth of the text over the background | a card, and what is raised or hovered on it (§4) |
| `border`               | line                                           | every rule and card edge                         |
| `accent`, `accent-fg`  | accent, background                             | the primary action and the focus mark (§3)       |
| `success`, `warning`   | ok, accent                                     | §3's emerald and amber                           |
| `danger`, `danger-fg`  | warn, background                               | a destructive action (§3)                        |
| `danger-text`          | warn                                           | an error in words, the required mark (§3)        |

## 2. Text contrast

Body text is `text-fg` or `text-neutral-200`, labels and meta `text-fg-muted` (`text-fg-subtle`, `neutral-400`: the pack's `--dim`, held at 4.5:1 by `tests/test_theme_packs.py`). Nothing smaller than 18px is darker than `neutral-400`. Hierarchy between label and meta comes from size and weight, not a darker grey. *(WCAG 1.4.3; Refactoring UI)*

Words on a tint of their own colour (a badge, a note box) are a step brighter than it: a tenth of the colour behind, `text-<colour>-200` in front, 4.5:1 in every pack (`tests/test_text_on_tints.py`). Words never fade to draw the eye: the dot beside "live" breathes, the word does not. A link inside a sentence is underlined. *(WCAG 1.4.1, 1.4.3)*

## 3. Colour carries meaning, and only meaning

| Colour           | Means                                                             | Never                       |
| ---------------- | ----------------------------------------------------------------- | --------------------------- |
| `brand` (accent) | the primary action, the active page and tab, the brand mark       | a figure, a tile's identity |
| `emerald` (ok)   | an outcome that succeeded, a display online                       | a routine value             |
| `amber`          | something needs the admin's attention now (unclaimed, update due) | a date or a routine value   |
| `red` (warn)     | a destructive action, an error, a failure                         | —                           |
| neutral ink      | every figure, label and value                                     | —                           |

A badge, an `info_box` and a card's colour take a name from their vocabulary; an unknown name fails the render, so a state never silently turns grey or brand. *(Few; WCAG 1.4.1)*

## 4. Flat elevation

Cards are flat: no coloured `box-shadow`, no glow on anything that does not act. Elevation is the lighter surface. Hover, focus and pressed states exist only on things that act. *(Material; Tufte; Refactoring UI)*

## 5. Figures

One sans face for words and numbers. Columns of numbers are right-aligned and `tabular-nums`; standalone figures keep proportional digits. No monospace for a number; monospace is for identifiers (a MAC address, a build, a table name). *(Few; dataviz method)*

## 6. The top of a page

Every page starts with `page_header` (`macros/ui.html`), and nothing else draws a page title:

- the title on the left, lower-case, in the page header's one style;
- its subtitle on the same row, beside or under it, one short line saying what the page is for or what it is about;
- the page's own actions (Edit, Back, New playlist) on the right of that row, as buttons.

A page that is about one thing (a display, a playlist) puts its name in the title and the kind of thing in the subtitle. *(Refactoring UI: one hierarchy, repeated)*

## 7. Where buttons go

- **A form's actions end the form, right-aligned**, the primary action last (rightmost) and the cancel before it. A form that edits settings keeps them in one row at its foot. *(Material; NN/g)*
- **A single-column form in a narrow card** (sign-in, first setup, password, claim) ends with its primary action filling the card's width: the field column and the button are one block.
- **A card's own actions** (edit this card, swap this playlist) are icon buttons on the right of the card's header.
- **An action on a list's row** is a button at the end of the row.
- Never a centred button inside a wide card: the eye ends at the right edge, not in the middle.

## 8. Destructive and irreversible actions: press again to confirm

A destructive action (delete, a new key that cuts a display off, revoke) is one button that arms on the first press and acts on the second: the first press turns it solid red and reads "Press again to confirm"; a second press within 4 s submits; otherwise it disarms. A confirmed press fires once. No confirming checkbox, no browser `confirm()` dialog, no modal: the confirmation is in place, on the thing pressed, and costs one extra press only for what cannot be undone. (`arm_button` in `macros/buttons.html`, which calls the library's `button`; `app/static/js/arm.js`, a page script under `script-src 'self'`.) Without JavaScript the button submits on its first press with a hidden `confirmed` field set by the script only, so the server refuses it and says why. *(NN/g, confirmation in proportion to the cost)*

A reversible action (turn a display off and on) is a plain button: it asks for nothing.

## 9. Actions on one thing

The actions on one object (a display: turn off, new key, delete) are one **Actions** card at the foot of its page, one row per action: what it does on the left (a title and one line), its button on the right. Never one card per action: three cards each holding a sentence and a button spend a screen on three buttons. *(Refactoring UI; Few: group related controls)*

## 10. Fields and forms

- A field is the library's (`macros/library/forms.html`), its skin an outlined box with the label on its top line and the value inside with room on every side. Its border is `fg-muted`, 3:1 from its fill.
- Focus colours the box's border and label (a 2px border, the accent); it draws nothing outside the box, so a field never touches its neighbour or its card's edge at any zoom. *(WCAG 2.4.7, 1.4.11)*
- A card's body has 16px padding (`p-4`); fields in it are 16px apart.
- Fields that belong together sit in a row on a wide screen (`grid sm:grid-cols-2` or `lg:grid-cols-3`) and stack on a narrow one.
- A single-purpose page (sign-in, first setup, password, claim) is one card, at most 28rem wide, centred in the column; its title in the card's header.

## 11. Use the width

- A list of short facts (a display's settings, a build's details) is a grid of label-and-value pairs filling the card's width (`grid-cols-2 sm:grid-cols-3 lg:grid-cols-4`), not one column with the right half empty.
- Cards side by side only when each holds enough to fill its column; a card with one line and one button is a row in a card, not a card.
- A page's key figures are tiles in whole rows (§13 for narrow screens), not a sentence of figures under the title. *(Few)*

## 12. Hierarchy on a page

One headline figure per page, larger than the rest; related figures are grouped under what they belong to. *(Few)*

## 13. Narrow screens

The pages are read at three widths, and each is checked rendered (`make screens`): a **phone** (402 × 874, an iPhone 16 Pro), a **narrow window** (620 × 1400, a portrait second monitor) and the full column (760 px). In the stylesheet a phone is `max-width: 30rem` (480 px) and a narrow window `max-width: 40rem` (640 px, Tailwind's `sm`). Every page also works at 320 CSS px (400% zoom). *(WCAG 1.4.10; Apple HIG, Layout)*

- **Nothing passes the screen's edge.** The page never scrolls sideways; only a table, a heatmap or a row of links that cannot fit scrolls, inside its own row.
- **The top bar** keeps the brand and the buttons on its first row. On a phone the page links take a row of their own under them, in one line, spaced across the width, scrolling sideways only if they cannot fit; the signed-in name gives way. A section's tabs (the admin's) are one line too.
- **On a phone the page is one document.** Today does not share the window out between its sections: every section shows all its rows and the page scrolls; the request ticker shows its latest twenty or so. From a narrow window up, Today fills the window and each list ends on a whole row. However tight the window, "active now" keeps its first two agent rows in view (the `section` macro's `keep_rows`, held by `static/js/whole-rows.js`), and "today by" and the detail table give way first; `make screens` fails a page where it shows fewer.
- **Tiles fill whole rows.** Two to a row on a phone, three in a narrow window; in the full column up to six share one row and more go five to a row. When the count does not divide, the first tile (the headline, §12) widens to take what the last row would leave empty. No row holds a lone tile beside empty space.
- **Side by side only with room.** Two tables share a row only when each shows its names whole beside its figures (Insights' grid splits at 34rem a column); otherwise they stack.
- **Servers on Today** stand one to a row up to four pinned, two to a row from five, and one to a row on a phone at any number.
- **Names are never cut.** A label or a subtitle wraps instead of ending in an ellipsis. On a phone every list keeps its names whole (an agent, a repo in the request ticker, an MCP tool): a name column is never narrower than its longest name, so no name runs into the next column, and the list scrolls sideways inside its section when they need the room. Today's two widest lists instead leave columns out on a phone so the row's cost stays in view: "active now" shows host, repo, model, context and cost (seen and hooks are left out), and the request ticker shows time, model, repo and cost. A bar's name wraps there. A table wider than the screen scrolls sideways with its name column pinned at the left, so the figures move under the names; a name there wraps at a space or a pair's dot (`repo · model`), and inside a word only when that one word is wider than the column (16rem). Only an identifier's tail (a session id, `55bb···`) is shortened. Numbers never wrap.
- **Charts stay legible.** A heatmap keeps nine tenths of its drawn size (labels at least 8 px) and scrolls sideways in its row rather than shrinking; a calendar opens on its latest weeks.
- **Words get the width.** A guide's lists keep their markers inside the text column.

## 14. Charts

Charts are SVG built by `app/services/views/chart_view_service.py` and drawn by the `bar_chart`, `heatmap`, `context_chart` and `donut_chart` macros, in the pack's series colours (`--m1`… `--seg-*`). Axis labels are `fg-subtle`; a reference value is neutral ink; labels never clip. *(dataviz method; Tufte)*

Today's "today by" is the D1001's TODAY BY: a donut of the day's spend beside the ranked list of every value. The four largest take a slice each in `--m-1` to `--m-4` by rank, whatever the dimension, and every value after them one "other" slice in `--m-5`; the ring starts at twelve o'clock and runs clockwise, a gap of the page's colour between slices, and the day's total sits in its middle. Each row of the list carries its slice's swatch, and the list is the donut's height, ending on a whole row.

The charts of a page stand one height. A bar chart's plot is as tall as a heatmap draws (112 px: seven rows of cells under their labels), in either density, so Trends' bars per day, its hour map and its calendar read as one set. A heatmap's height follows from its cells, and the calendar's from a year of weeks across the column, so the bar chart matches them and not the other way round.
