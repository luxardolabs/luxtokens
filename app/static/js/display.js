// The reader's display settings: theme pack, light/dark mode, density, text size, font, finish,
// motion and clock (12-hour or 24-hour). They are this browser's own (localStorage), like the
// host toggles. Loaded without `defer` in the head, so the root element carries the choice before the first paint and a reload never
// flashes another theme. The settings menu (the gear in the top bar) is wired once the document
// is parsed. Every choice is a data-* attribute on the root element; app/static/css/themes.css and app.css
// read them. A value this file does not list is dropped, so a stale or hand-edited entry
// falls back to its default.
(() => {
  const KEY = "luxtokens.display";
  // The first value of each list is its default. tests/test_theme_packs.py checks the theme list
  // against the packs in themes.css and the swatches in the menu.
  const OPTIONS = {
    theme: [
      "ember", "fjord", "solar", "velvet", "forest", "ocean", "sakura", "mono", "terminal", "contrast",
      "synthwave", "aurora", "sunset", "neon", "candy",
    ],
    mode: ["system", "dark", "light"],
    density: ["compact", "comfortable"],
    size: ["m", "s", "l", "xl"],
    font: ["sans", "mono"],
    finish: ["auto", "flat", "glow"],
    motion: ["system", "full", "reduced"],
    clock: ["12h", "24h"],
  };
  const root = document.documentElement;
  const prefersLight = window.matchMedia("(prefers-color-scheme: light)");
  const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)");

  function read() {
    let stored = {};
    try {
      const parsed = JSON.parse(localStorage.getItem(KEY) || "{}");
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        stored = parsed;
      }
    } catch {
      // Unreadable or refused storage: every setting takes its default.
    }
    const settings = {};
    for (const [name, values] of Object.entries(OPTIONS)) {
      settings[name] = values.includes(stored[name]) ? stored[name] : values[0];
    }
    return settings;
  }

  function write(settings) {
    try {
      localStorage.setItem(KEY, JSON.stringify(settings));
    } catch {
      // Storage refused (private window, blocked site data): the choice lasts until a reload.
    }
  }

  function scheme(settings) {
    if (settings.mode !== "system") {
      return settings.mode;
    }
    return prefersLight.matches ? "light" : "dark";
  }

  function motion(settings) {
    if (settings.motion !== "system") {
      return settings.motion;
    }
    return prefersReduced.matches ? "reduced" : "full";
  }

  // "auto" glows in a dark scheme, where the light reads as light; a light scheme stays flat.
  function finish(settings, resolvedScheme) {
    if (settings.finish !== "auto") {
      return settings.finish;
    }
    return resolvedScheme === "dark" ? "glow" : "flat";
  }

  let current = read();

  function apply() {
    const resolved = scheme(current);
    root.dataset.theme = current.theme;
    root.dataset.scheme = resolved;
    root.dataset.density = current.density;
    root.dataset.size = current.size;
    root.dataset.font = current.font;
    root.dataset.finish = finish(current, resolved);
    root.dataset.motion = motion(current);
    root.dataset.clock = current.clock;
    // Each swatch previews its pack in the scheme the page shows.
    for (const swatch of document.querySelectorAll(".swatch[data-theme]")) {
      swatch.dataset.scheme = resolved;
    }
    for (const button of document.querySelectorAll("[data-display]")) {
      const on = current[button.dataset.display] === button.dataset.value;
      button.classList.toggle("on", on);
      button.setAttribute("aria-pressed", String(on));
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta && document.body) {
      const bg = getComputedStyle(root).getPropertyValue("--bg").trim();
      if (bg) {
        meta.setAttribute("content", bg);
      }
    }
    document.dispatchEvent(new Event("luxtokens:layout"));
  }

  function choose(name, value) {
    if (!OPTIONS[name] || !OPTIONS[name].includes(value)) {
      return;
    }
    current = { ...current, [name]: value };
    // A short cross-fade between themes, unless motion is reduced.
    if (motion(current) === "full") {
      root.classList.add("theming");
      window.setTimeout(() => root.classList.remove("theming"), 400);
    }
    write(current);
    apply();
  }

  apply();

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-display]");
    if (button) {
      choose(button.dataset.display, button.dataset.value);
      return;
    }
    if (event.target.closest("[data-display-shuffle]")) {
      const others = OPTIONS.theme.filter((t) => t !== current.theme);
      choose("theme", others[Math.floor(Math.random() * others.length)]);
      return;
    }
    if (event.target.closest("[data-display-reset]")) {
      current = Object.fromEntries(
        Object.entries(OPTIONS).map(([name, values]) => [name, values[0]]),
      );
      write(current);
      apply();
      return;
    }
    // A click outside the open settings menu closes it.
    const menu = document.querySelector("details.settings[open]");
    if (menu && !menu.contains(event.target)) {
      menu.open = false;
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") {
      return;
    }
    const menu = document.querySelector("details.settings[open]");
    if (menu) {
      menu.open = false;
      menu.querySelector("summary")?.focus();
    }
  });

  // The system's light/dark or motion preference changed while the page is open.
  prefersLight.addEventListener("change", apply);
  prefersReduced.addEventListener("change", apply);

  // Another window of this page (the popped-out one) changed a setting.
  window.addEventListener("storage", (event) => {
    if (event.key === KEY) {
      current = read();
      apply();
    }
  });

  document.addEventListener("DOMContentLoaded", apply);
})();
