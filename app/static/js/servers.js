// The Servers page: a pin's own answer is the newest word on it. The 30 s refresh in flight when a
// pin is pressed is stopped, since what it carries was drawn before the pin was stored, and none
// starts until every pin pressed has its answer. Each pin is a request of its own, so two pressed
// one after the other both go through.
document.addEventListener("htmx:beforeRequest", (event) => {
  const asking = event.detail.elt;
  if (asking.matches(".server-pin")) {
    window.htmx.trigger("#panel", "htmx:abort");
  } else if (asking.id === "panel" && document.querySelector(".server-pin.htmx-request")) {
    event.preventDefault();
  }
});
