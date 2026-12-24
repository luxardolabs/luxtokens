// The pop-out button: opens the page in a window of its own, sized for a screen corner, with no
// tabs or toolbar. Delegated from the document because htmx replaces the panel every 30 s.
// In that window (named POPOUT_NAME) the button hides itself, since it is already popped out.
const POPOUT_NAME = "luxtokens";
const POPOUT_FEATURES = "popup,width=440,height=900";

if (window.name === POPOUT_NAME) {
  document.documentElement.classList.add("popped-out");
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-popout]");
  if (!button) {
    return;
  }
  event.preventDefault();
  window.open(button.dataset.popout, POPOUT_NAME, POPOUT_FEATURES);
});
