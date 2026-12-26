// The order of a page's sections (macros/ui.html section(..., move=key)), on every page whose
// column is marked `data-section-order="<page>"`: Today, Trends and Insights. Each movable
// section has an up and a down arrow, and the order the reader leaves them in is this browser's
// own (localStorage), one order per page. The sections themselves are moved, so the order read
// aloud and tabbed through is the order seen; they trade the places the page drew sections in, so
// what stands between them (Trends' figure cards, Insights' two-column grid) stays where it is.
// Re-applied after each htmx swap (Today's panel is replaced every 30 s), keeping the keyboard's
// focus on the button it was on; a section the page does not draw now (no alerts, no tokens view)
// keeps its place in the order for when it comes back, and one the order does not name stands
// after the section it follows on the page.
// "Reset order" in the settings menu forgets the order of the page shown and puts its sections
// back where the page draws them.
const ORDER_PREFIX = "luxtokens.section-order";

// Today's order is stored under the bare prefix, every other page's under prefix.<page>.
function orderKey(page) {
  return page === "today" ? ORDER_PREFIX : `${ORDER_PREFIX}.${page}`;
}

function readOrder(page) {
  try {
    const parsed = JSON.parse(localStorage.getItem(orderKey(page)) || "[]");
    return Array.isArray(parsed) ? parsed.filter((k) => typeof k === "string") : [];
  } catch {
    return [];
  }
}

function writeOrder(page, order) {
  try {
    if (order.length) {
      localStorage.setItem(orderKey(page), JSON.stringify(order));
    } else {
      localStorage.removeItem(orderKey(page));
    }
  } catch {
    // Storage refused (private window, blocked site data): the order lasts until a reload.
  }
}

function columns() {
  return [...document.querySelectorAll("[data-section-order]")];
}

// A column's movable sections, in the order they stand now (its own, not a nested column's).
function movable(column) {
  return [...column.querySelectorAll("section[data-section]")].filter(
    (section) => section.closest("[data-section-order]") === column,
  );
}

// `order` with each key of `all` it lacks put in: after the nearest one before it in `all` that
// `order` has, or first when none stands before it.
function merged(order, all) {
  const out = [...order];
  all.forEach((key, i) => {
    if (!out.includes(key)) {
      const before = all.slice(0, i).reverse().find((k) => out.includes(k));
      out.splice(before === undefined ? 0 : out.indexOf(before) + 1, 0, key);
    }
  });
  return out;
}

// The sections in the reader's order; each takes the next of the places the column's sections
// stand in. Sections already in order are left where they are.
function applyColumn(column) {
  const sections = movable(column);
  if (!sections.length) {
    return;
  }
  // Each section's place as the server drew it, kept on the element: a reset sorts back to it.
  sections.forEach((section, i) => {
    if (!("natural" in section.dataset)) {
      section.dataset.natural = String(i);
    }
  });
  const natural = [...sections].sort((a, b) => a.dataset.natural - b.dataset.natural);
  const order = readOrder(column.dataset.sectionOrder);
  const keys = natural.map((section) => section.dataset.section);
  const rank = new Map(merged(order, keys).map((key, i) => [key, i]));
  const sorted = natural.sort((a, b) => rank.get(a.dataset.section) - rank.get(b.dataset.section));
  if (sorted.some((section, i) => section !== sections[i])) {
    const focused = document.activeElement;
    const places = sections.map((section) => {
      const place = document.createComment("");
      section.parentNode.insertBefore(place, section);
      return place;
    });
    sorted.forEach((section, i) => places[i].parentNode.insertBefore(section, places[i]));
    places.forEach((place) => place.remove());
    // An element that is moved loses the focus.
    if (focused && focused !== document.activeElement && column.contains(focused)) {
      focused.focus({ preventScroll: true });
    }
  }
  sorted.forEach((section, i) => {
    const up = section.querySelector("[data-section-up]");
    const down = section.querySelector("[data-section-down]");
    if (up) up.disabled = i === 0;
    if (down) down.disabled = i === sorted.length - 1;
  });
}

function applyOrder() {
  const shown = columns();
  shown.forEach(applyColumn);
  if (shown.length) {
    document.dispatchEvent(new Event("luxtokens:layout"));
  }
}

// Move `key` one place among the column's sections shown now, and keep the hidden ones where they
// were.
function move(column, key, step) {
  const page = column.dataset.sectionOrder;
  const shown = movable(column).map((s) => s.dataset.section);
  const i = shown.indexOf(key);
  const j = i + step;
  if (i < 0 || j < 0 || j >= shown.length) {
    return;
  }
  [shown[i], shown[j]] = [shown[j], shown[i]];
  writeOrder(page, merged(shown, readOrder(page)));
  applyOrder();
}

document.addEventListener("click", (event) => {
  const up = event.target.closest("[data-section-up]");
  const down = event.target.closest("[data-section-down]");
  if (up || down) {
    const section = (up || down).closest("section[data-section]");
    const column = section ? section.closest("[data-section-order]") : null;
    if (column) {
      move(column, section.dataset.section, up ? -1 : 1);
      (up || down).focus();
    }
    return;
  }
  if (event.target.closest("[data-section-order-reset]")) {
    columns().forEach((column) => writeOrder(column.dataset.sectionOrder, []));
    applyOrder();
  }
});

window.addEventListener("storage", (event) => {
  if (event.key && event.key.startsWith(ORDER_PREFIX)) {
    applyOrder();
  }
});

document.addEventListener("DOMContentLoaded", applyOrder);
document.addEventListener("htmx:afterSwap", applyOrder);
// Settling gives each button with an id the server's attributes back: which arrows are off is set
// again.
document.addEventListener("htmx:afterSettle", applyOrder);
