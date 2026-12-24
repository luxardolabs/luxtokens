// "needs a look" alerts (alert_list in macros/ui.html): each one can be snoozed in this browser
// until its figures change. A snooze keeps the alert's key (its title) and its mark (the figure
// whose change is a new problem: a failure, a stall, a slower slow run); the alert stays hidden
// while its mark is the one snoozed, and comes back, its snooze dropped, once the mark moves. The
// line under the list shows how many are snoozed and shows them all again. The choice is this
// browser's own (localStorage), like the host toggles, so it survives Today's 30 s panel swap and a
// reload. Re-applied after each htmx swap; delegated from the document because htmx replaces the
// panel.
const SNOOZE_KEY = "luxtokens.snoozed-alerts";

function readSnoozed() {
  try {
    const parsed = JSON.parse(localStorage.getItem(SNOOZE_KEY) || "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return {};
    }
    const snoozed = {};
    for (const [key, mark] of Object.entries(parsed)) {
      if (typeof mark === "string") {
        snoozed[key] = mark;
      }
    }
    return snoozed;
  } catch {
    return {};
  }
}

function writeSnoozed(snoozed) {
  try {
    localStorage.setItem(SNOOZE_KEY, JSON.stringify(snoozed));
  } catch {
    // Storage refused (private window, blocked site data): the snooze lasts until a reload.
  }
}

let snoozed = readSnoozed();

function adviceOf(row) {
  const advice = row.querySelector(".alert-advice");
  return advice ? advice.textContent : "";
}

// A run of alerts with the same advice says it once, under its last row shown: a row whose own
// advice the server left to a later row says it when every later row of its run is snoozed.
function sayAdviceOnce(list) {
  const shown = [...list.querySelectorAll(".alert[data-alert-key]")].filter((row) => !row.hidden);
  shown.forEach((row, i) => {
    const repeat = row.querySelector("[data-alert-repeat]");
    if (!repeat) {
      return;
    }
    const next = shown[i + 1];
    repeat.hidden = next !== undefined && adviceOf(next) === repeat.textContent;
    row.classList.toggle("terse", repeat.hidden);
  });
}

function applySnoozed() {
  let changed = false;
  for (const list of document.querySelectorAll(".alert-list")) {
    let hiddenHere = 0;
    for (const row of list.querySelectorAll(".alert[data-alert-key]")) {
      const key = row.dataset.alertKey;
      const mark = row.dataset.alertMark;
      if (key in snoozed && snoozed[key] !== mark) {
        // Its figures moved since it was snoozed: a new problem, shown again.
        delete snoozed[key];
        changed = true;
      }
      row.hidden = key in snoozed;
      if (row.hidden) {
        hiddenHere += 1;
      }
    }
    sayAdviceOnce(list);
    const line = list.nextElementSibling;
    if (line && line.matches("[data-alert-snoozed]")) {
      line.hidden = hiddenHere === 0;
      const count = line.querySelector("[data-alert-snoozed-count]");
      if (count) {
        count.textContent = String(hiddenHere);
      }
    }
  }
  if (changed) {
    writeSnoozed(snoozed);
  }
}

document.addEventListener("click", (event) => {
  const snooze = event.target.closest("[data-alert-snooze]");
  if (snooze) {
    const row = snooze.closest(".alert[data-alert-key]");
    if (row) {
      snoozed[row.dataset.alertKey] = row.dataset.alertMark || "";
      writeSnoozed(snoozed);
      applySnoozed();
    }
    return;
  }
  const unsnooze = event.target.closest("[data-alert-unsnooze]");
  if (unsnooze) {
    const line = unsnooze.closest("[data-alert-snoozed]");
    const list = line ? line.previousElementSibling : null;
    if (list) {
      for (const row of list.querySelectorAll(".alert[data-alert-key]")) {
        delete snoozed[row.dataset.alertKey];
      }
      writeSnoozed(snoozed);
      applySnoozed();
    }
  }
});

// Another window of the site (the popped-out panel) snoozed or showed one.
window.addEventListener("storage", (event) => {
  if (event.key === SNOOZE_KEY) {
    snoozed = readSnoozed();
    applySnoozed();
  }
});

document.addEventListener("DOMContentLoaded", applySnoozed);
document.addEventListener("htmx:afterSwap", applySnoozed);
