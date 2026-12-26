// "needs a look" alerts (alert_list in macros/ui.html): each one can be snoozed in this browser
// until its problem happens again. A snooze keeps the alert's key (its title) and its mark: a JSON
// object of when each part of the problem last happened (a failure, a stall, the last day a hook was
// slow), and how slow a slow hook is, so it comes back slower or on a later day it is slow again.
// The alert stays hidden while every part of its mark is one snoozed and no newer; Today and each
// range of Insights count different spans of one problem, so a mark that is only older, or lacks a
// part, hides it too, and looking at one page never drops a snooze made on another. The line under
// the list shows how many are snoozed and shows them all again. The choice is this browser's own
// (localStorage), like the host toggles, so it survives Today's 30 s panel swap and a reload.
// Re-applied after each htmx swap; delegated from the document because htmx replaces the panel.
const SNOOZE_KEY = "luxtokens.snoozed-alerts";
// A mark's part that is a hook's slow run in seconds over one range ("Stop slow, today").
const SECONDS_PART = / slow, \w+$/;

function numbersOf(value) {
  const found = {};
  if (value && typeof value === "object" && !Array.isArray(value)) {
    for (const [part, at] of Object.entries(value)) {
      if (typeof at === "number") {
        found[part] = at;
      }
    }
  }
  return found;
}

function markOf(row) {
  try {
    return numbersOf(JSON.parse(row.dataset.alertMark || "{}"));
  } catch {
    return {};
  }
}

function stillSnoozed(kept, mark) {
  return Object.entries(mark).every(([part, at]) => part in kept && at <= kept[part]);
}

function readSnoozed() {
  try {
    const parsed = JSON.parse(localStorage.getItem(SNOOZE_KEY) || "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return {};
    }
    const snoozed = {};
    for (const [key, mark] of Object.entries(parsed)) {
      if (mark && typeof mark === "object") {
        snoozed[key] = numbersOf(mark);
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
  for (const list of document.querySelectorAll(".alert-list")) {
    let hiddenHere = 0;
    for (const row of list.querySelectorAll(".alert[data-alert-key]")) {
      const key = row.dataset.alertKey;
      row.hidden = key in snoozed && stillSnoozed(snoozed[key], markOf(row));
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
}

document.addEventListener("click", (event) => {
  const snooze = event.target.closest("[data-alert-snooze]");
  if (snooze) {
    const row = snooze.closest(".alert[data-alert-key]");
    if (row) {
      const kept = snoozed[row.dataset.alertKey] || {};
      for (const [part, at] of Object.entries(markOf(row))) {
        // How slow it is now, or the latest time: a slower run than this one is news again.
        kept[part] = SECONDS_PART.test(part) ? at : Math.max(at, kept[part] || 0);
      }
      snoozed[row.dataset.alertKey] = kept;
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
