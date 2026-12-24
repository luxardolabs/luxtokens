// The history pages' figures count up to their value as the page opens, when motion is full
// (app/static/js/display.js sets data-motion on the root element). Each figure carries its
// value and unit (data-count, data-unit, from the stat_card and pulse_row macros); on the way up
// it is formatted the way the server formats it (app/web/template_filters.py: usd, compact),
// and the last frame puts back the server's own text, so the figure always ends exactly as
// rendered. It runs once per page load: the Today page's 30 s refresh never starts it again.
(() => {
  const DURATION_MS = 750;

  function usd(value) {
    return `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  function compact(value) {
    for (const [size, suffix] of [[1e15, "P"], [1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "k"]]) {
      const scaled = value / size;
      if (Math.abs(scaled) >= 0.9995) {
        return Math.round(Math.abs(scaled) * 10) / 10 < 100
          ? `${scaled.toFixed(1)}${suffix}`
          : `${scaled.toFixed(0)}${suffix}`;
      }
    }
    return value.toFixed(0);
  }

  function run() {
    if (document.documentElement.dataset.motion !== "full") {
      return;
    }
    const figures = [...document.querySelectorAll("[data-count]")]
      .map((el) => ({ el, to: Number(el.dataset.count), unit: el.dataset.unit, text: el.textContent }))
      .filter((f) => Number.isFinite(f.to) && f.to > 0);
    if (figures.length === 0) {
      return;
    }
    const start = performance.now();
    function frame(now) {
      const progress = Math.min(1, (now - start) / DURATION_MS);
      const eased = 1 - (1 - progress) ** 3;
      for (const f of figures) {
        if (progress >= 1) {
          f.el.textContent = f.text;
        } else {
          const value = f.to * eased;
          f.el.textContent =
            f.unit === "usd" ? usd(value) : f.unit === "percent" ? `${value.toFixed(1)}%` : compact(value);
        }
      }
      if (progress < 1) {
        window.requestAnimationFrame(frame);
      }
    }
    window.requestAnimationFrame(frame);
  }

  document.addEventListener("DOMContentLoaded", run);
})();
