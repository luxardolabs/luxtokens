// Today's "live" says the figures are new. htmx leaves the panel as it is when a refresh or a
// toggle's click gets no answer (the server gone, an error, or the panel's 20 s timeout), so the
// panel then says "stale" itself; the next answer replaces the panel, with its own word for it.
function markStale(event) {
  const target = event.detail.target;
  if (!target || target.id !== "panel") {
    return;
  }
  const live = document.querySelector("#panel .live.ok");
  if (!live) {
    return;
  }
  live.classList.replace("ok", "stale");
  // The word is the first text; the clock after it keeps its two forms.
  live.firstChild.textContent = live.firstChild.textContent.replace("live", "stale");
}

for (const name of ["htmx:sendError", "htmx:responseError", "htmx:timeout"]) {
  document.addEventListener(name, markStale);
}
