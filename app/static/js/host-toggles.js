// The host buttons at the top of the hosts section: each shows or hides one host's charts. The
// choice is this browser's own (localStorage), so it survives the 30 s panel swap and a reload.
// Re-applied after each htmx swap, in the same task as the swap, so a hidden host never flashes.
// Delegated from the document because htmx replaces the panel every 30 s.
const HIDDEN_KEY = "luxtokens.hidden-hosts";

function readHidden() {
  try {
    const parsed = JSON.parse(localStorage.getItem(HIDDEN_KEY) || "[]");
    return new Set(Array.isArray(parsed) ? parsed.filter((h) => typeof h === "string") : []);
  } catch {
    return new Set();
  }
}

function writeHidden(hidden) {
  try {
    localStorage.setItem(HIDDEN_KEY, JSON.stringify([...hidden]));
  } catch {
    // Storage refused (private window, blocked site data): the choice lasts until a reload.
  }
}

let hidden = readHidden();

function applyHidden() {
  for (const chart of document.querySelectorAll(".host[data-host]")) {
    chart.hidden = hidden.has(chart.dataset.host);
  }
  for (const button of document.querySelectorAll("[data-host-toggle]")) {
    const shown = !hidden.has(button.dataset.hostToggle);
    button.classList.toggle("on", shown);
    button.setAttribute("aria-pressed", String(shown));
  }
  document.dispatchEvent(new Event("luxtokens:layout"));
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-host-toggle]");
  if (!button) {
    return;
  }
  const name = button.dataset.hostToggle;
  if (hidden.has(name)) {
    hidden.delete(name);
  } else {
    hidden.add(name);
  }
  writeHidden(hidden);
  applyHidden();
});

// Another window of this page (the popped-out one) changed the choice.
window.addEventListener("storage", (event) => {
  if (event.key === HIDDEN_KEY) {
    hidden = readHidden();
    applyHidden();
  }
});

document.addEventListener("DOMContentLoaded", applyHidden);
document.addEventListener("htmx:afterSwap", applyHidden);
// Settling gives each button with an id the server's attributes back: its state is set again.
document.addEventListener("htmx:afterSettle", applyHidden);
