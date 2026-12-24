// Press again to confirm (docs/DESIGN.md §8; luxcapital's arm-then-fire, without Alpine): a
// button carrying `data-arm` arms on its first press, turning solid red and reading its
// `data-arm-label`, and submits its form on a second press within ARM_MS; otherwise it disarms.
// The form's hidden `confirmed` field is set only by the second press, so a form sent any other
// way (no script, a forged post) is refused by the server. A confirmed press fires once: every
// armed button on the page is disabled while its form goes.
(() => {
  const ARM_MS = 4000;

  const disarm = (btn) => {
    clearTimeout(btn._armTimer);
    btn.classList.remove("armed");
    btn.removeAttribute("aria-live");
    const text = btn.querySelector("[data-arm-text]");
    if (text) text.textContent = btn.dataset.armIdle;
  };

  const arm = (btn) => {
    document.querySelectorAll("button[data-arm].armed").forEach((other) => {
      if (other !== btn) disarm(other);
    });
    btn.classList.add("armed");
    btn.setAttribute("aria-live", "polite");
    const text = btn.querySelector("[data-arm-text]");
    if (text) text.textContent = btn.dataset.armLabel;
    btn._armTimer = setTimeout(() => disarm(btn), ARM_MS);
  };

  document.addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-arm]");
    if (!btn || btn.disabled) return;
    if (!btn.classList.contains("armed")) {
      event.preventDefault();
      arm(btn);
      return;
    }
    const form = btn.form;
    if (!form) return;
    event.preventDefault();
    clearTimeout(btn._armTimer);
    const field = form.querySelector('input[name="confirmed"]');
    if (field) field.value = "1";
    document.querySelectorAll("button[data-arm]").forEach((other) => {
      other.disabled = true;
    });
    form.submit();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    document.querySelectorAll("button[data-arm].armed").forEach(disarm);
  });
})();
