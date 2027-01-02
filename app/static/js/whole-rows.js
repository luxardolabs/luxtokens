// Every height-limited list (the rows of a `fit` or `fill` section) ends on a whole row: a row the
// section cannot show in full is blanked (class `cut`), never drawn cut through. Blanking keeps
// the row's space, so no section changes size and one pass is exact. Runs on load, after each
// htmx swap (the panel is replaced every 30 s), when the window is resized and when a section
// moves or the display settings change.
const LISTS =
  ".section.fit > .rows, .section.fill > .rows, .section.fit > .bars, .section.fill > .bars, " +
  ".section.fit > .donut-by > .slices";
// Sub-pixel layout: a row whose bottom is within this of the list's edge counts as whole.
const SLACK_PX = 0.5;

function rowBottom(row) {
  let bottom = -Infinity;
  for (const cell of row.children) {
    bottom = Math.max(bottom, cell.getBoundingClientRect().bottom);
  }
  return bottom;
}

// A section marked `data-keep-rows="N"` (the `section` macro's keep_rows) is never shorter than its
// first N list rows (its column heads aside) need, so a tight window takes the room from the
// sections around it first. Each list starts at its section's top, so a row's bottom is the same
// at any section height: it is read where it is, and the floor is set before any row is cut.
function keepRows() {
  for (const section of document.querySelectorAll(".section[data-keep-rows]")) {
    const keep = parseInt(section.dataset.keepRows, 10);
    const rows = [
      ...section.querySelectorAll(":scope > .rows > .row:not(.head), :scope > .bars > .bar-row"),
    ];
    const last = keep > 0 ? rows[Math.min(keep, rows.length) - 1] : undefined;
    if (!last) {
      section.style.minHeight = "";
      continue;
    }
    const pad = parseFloat(getComputedStyle(section).paddingBottom) || 0;
    const floor = rowBottom(last) - section.getBoundingClientRect().top + pad;
    section.style.minHeight = `${Math.ceil(floor)}px`;
  }
}

function wholeRows() {
  keepRows();
  for (const list of document.querySelectorAll(LISTS)) {
    const edge = list.getBoundingClientRect().bottom + SLACK_PX;
    for (const row of list.children) {
      row.classList.toggle("cut", rowBottom(row) > edge);
    }
  }
}

let pending = 0;
function scheduleWholeRows() {
  cancelAnimationFrame(pending);
  pending = requestAnimationFrame(wholeRows);
}

document.addEventListener("DOMContentLoaded", scheduleWholeRows);
document.addEventListener("htmx:afterSettle", scheduleWholeRows);
window.addEventListener("resize", scheduleWholeRows);
// A moved section (section-order.js) or a new text size (display.js) moves every row below it.
document.addEventListener("luxtokens:layout", scheduleWholeRows);
