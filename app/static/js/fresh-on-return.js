// A form that saves only what was changed on it (a display's edit page: its hidden fields hold
// what it was drawn with) is read again when the browser's Back shows the page it kept: kept as it
// was, a setting put back to the value it was drawn with would read as unchanged, and not be saved.
window.addEventListener("pageshow", (event) => {
  if (event.persisted) window.location.reload();
});
