// Every web page, signed in, at the three widths docs/DESIGN.md §13 names: a screenshot of what
// the window shows, one of the whole page, and a check that nothing passes the screen's edge, no
// text is cut, no text is drawn over other text and nothing is crowded (a wrapped row of links, a
// half-empty row of tiles, a list row lost to the window on a phone, a phone list that left out
// columns to fit and still scrolls, a heatmap label under 8 px). The phone is drawn by WebKit, the
// windows by Chromium. Run by `make screens` (scripts/screens/run.sh) in the pinned Playwright
// image, inside the throwaway stack's network namespace: the app is http://localhost:8000, and the
// browsers open it as https://localhost, every request answered from the app by this run.
//
//   node screens.js <out dir> <password file>
//
// Exits 1 when any page fails the check; report.json in <out dir> lists every page's findings.
const { chromium, webkit } = require("/usr/lib/node_modules/playwright");
const fs = require("fs");

// The app answers plain http on :8000. The browsers open it as https://localhost, answered by this
// run (answerFromApp), because the session cookie is `__Host-` prefixed and Secure, and WebKit
// keeps a Secure cookie only from an https page, localhost included.
const APP = "http://localhost:8000";
const BASE = "https://localhost";
const OUT = process.argv[2];
const FIRST_PASSWORD = fs.readFileSync(process.argv[3], "utf8").trim();
const PASSWORD = FIRST_PASSWORD + "-changed";
const PAGES = [
  "/", "/trends", "/trends?measure=tokens", "/breakdowns", "/breakdowns?by=repo&then=model",
  "/report", "/insights", "/admin/", "/admin/playlists", "/admin/playlists/new", "/admin/install",
  "/admin/devices/claim", "/admin/firmware", "/admin/database", "/admin/components",
  "/account/password", "/releases", "/docs", "/docs/today", "/docs/claude-code", "/docs/settings",
  "/docs/architecture",
];
// A phone is drawn by WebKit, Safari's engine on every iPhone, as an iPhone: once with the default
// display settings and once with the widest text the gear menu gives (mono, extra large), which is
// how a name outgrows its column. The windows are drawn by Chromium.
const IPHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 " +
  "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";
const WIDEST = { font: "mono", size: "xl" };
const SIZES = [
  { name: "phone", engine: webkit, width: 402, height: 874, mobile: true, scale: 3, ua: IPHONE_UA },
  { name: "phone-widest", engine: webkit, width: 402, height: 874, mobile: true, scale: 3, ua: IPHONE_UA, display: WIDEST },
  { name: "narrow", engine: chromium, width: 620, height: 1400, mobile: false, scale: 2 },
  { name: "desktop", engine: chromium, width: 1280, height: 900, mobile: false, scale: 2 },
];
// An identifier's tail is shortened on purpose (docs/DESIGN.md §13): a session id.
const SHORTENED_ON_PURPOSE = /^[0-9a-f]{4}···$/;

function slug(path) {
  return path.replace(/[^a-z0-9]+/gi, "-").replace(/^-|-$/g, "").replace(/-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/g, "-display") || "today";
}

// In the page: elements past the viewport's edge (unless a row of their own scrolls them), and
// text cut short by an ellipsis or hidden overflow.
function audit() {
  const width = document.documentElement.clientWidth;
  const out = { pageWidth: document.documentElement.scrollWidth, width, overflow: [], cut: [] };
  const scrolled = (el) => {
    for (let a = el.parentElement; a; a = a.parentElement) {
      const x = getComputedStyle(a).overflowX;
      if (x === "auto" || x === "scroll") return true;
    }
    return false;
  };
  // An account's email can be a value on a page: a finding names the element, never the address.
  // Masked whole, before any cut, so no part of an address survives; dotless and URL-encoded too.
  const masked = (text) => text.replace(/[^\s@<>"]*(?:@|%40)[^\s@<>"]+/gi, "<email>");
  const describe = (el) => {
    const cls = typeof el.className === "string" ? el.className.trim().split(/\s+/).slice(0, 3).join(".") : "";
    return `${el.tagName.toLowerCase()}${cls ? "." + cls : ""} "${masked(el.innerText || "").slice(0, 60).replace(/\s+/g, " ")}"`;
  };
  // A guide's table or block wider than its guide is clipped by the card around it, which cuts the
  // text with nothing to scroll: each one fits, or scrolls inside a box of the guide's own width.
  for (const guide of document.querySelectorAll(".markdown-content")) {
    const edge = guide.getBoundingClientRect().right + 1;
    for (const block of guide.children) {
      if (block.getBoundingClientRect().right > edge) out.cut.push({ text: "", where: `${describe(block)}: past its guide's edge` });
    }
  }
  // Crowding: a row of links that wrapped, a row of tiles left half empty, a list row blanked
  // because its section ran out of window, a heatmap label drawn smaller than 8 px.
  out.crowded = [];
  // A list that leaves out its `wide` columns on a phone does so to fit: it must not need to
  // scroll sideways there, or the figure the row is for (its cost) starts off the screen.
  for (const list of document.querySelectorAll(".rows")) {
    if (!list.querySelector(".wide") || list.scrollWidth <= list.clientWidth + 1) continue;
    out.crowded.push(`${describe(list).slice(0, 40)}: scrolls sideways (${list.scrollWidth} of ${list.clientWidth} px shown)`);
  }
  // Text drawn over text: two pieces of a page's own text (not a chart's) whose visible boxes
  // meet, as a name spilling into the next column. Each text's box is clipped by every ancestor
  // that hides its overflow, so an ellipsis cell or a scrolled-away cell counts only where it shows.
  out.overlap = [];
  const clip = (node, rect) => {
    let { left, right, top, bottom } = rect;
    for (let a = node.parentElement; a && a !== document.body; a = a.parentElement) {
      const s = getComputedStyle(a);
      if (s.overflowX === "visible" && s.overflowY === "visible") continue;
      const b = a.getBoundingClientRect();
      left = Math.max(left, b.left); right = Math.min(right, b.right);
      top = Math.max(top, b.top); bottom = Math.min(bottom, b.bottom);
    }
    return right - left > 1 && bottom - top > 1 ? { left, right, top, bottom } : null;
  };
  const texts = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const el = node.parentElement;
    if (!node.textContent.trim() || !el || el.closest("svg, script, style, template")) continue;
    // Only text the reader can see: a closed menu is laid out but transparent or hidden.
    if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) {
      const box = clip(node, r);
      if (box) texts.push({ el, box });
    }
  }
  texts.sort((a, b) => a.box.top - b.box.top);
  const seen = new Set();
  for (let i = 0; i < texts.length; i++) {
    for (let j = i + 1; j < texts.length && texts[j].box.top < texts[i].box.bottom - 1; j++) {
      const a = texts[i], b = texts[j];
      if (a.el === b.el || a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const w = Math.min(a.box.right, b.box.right) - Math.max(a.box.left, b.box.left);
      const h = Math.min(a.box.bottom, b.box.bottom) - Math.max(a.box.top, b.box.top);
      // Side by side on one line, two texts share their whole height. A text box is the font's
      // full ascent and descent, taller than its line for a large figure, so two lines stacked
      // close share a sliver of it where no glyph touches: that is no overlap.
      const lineHeight = Math.min(a.box.bottom - a.box.top, b.box.bottom - b.box.top);
      if (w <= 1 || h <= lineHeight / 2) continue;
      const found = `${describe(a.el)} over ${describe(b.el)}`;
      if (!seen.has(found)) { seen.add(found); out.overlap.push(found); }
    }
  }
  for (const bar of document.querySelectorAll(".appnav, .tabs")) {
    const tops = new Set([...bar.children].map((c) => Math.round(c.getBoundingClientRect().top)));
    if (tops.size > 1) out.crowded.push(`${bar.className}: its links wrap onto ${tops.size} lines`);
  }
  for (const grid of document.querySelectorAll(".cards, .tiles")) {
    const tiles = [...grid.children];
    // One row's tiles can sit a fraction of a pixel apart (a wrapped title shifts the layout's
    // sub-pixel rounding), so a tile within 2 px of the lowest top is on the last row.
    const last = Math.max(...tiles.map((t) => t.getBoundingClientRect().top));
    const used = tiles.filter((t) => t.getBoundingClientRect().top > last - 2)
      .reduce((sum, t) => sum + t.getBoundingClientRect().width, 0);
    if (used < grid.clientWidth * 0.9) out.crowded.push(`tiles: the last row fills ${Math.round(used)} of ${grid.clientWidth} px`);
  }
  if (width <= 480) {
    // The request ticker (the one `fill` section) shows its latest rows on purpose (§13).
    const blanked = [...document.querySelectorAll(".row.cut, .bar-row.cut")]
      .filter((row) => !row.closest(".section.fill")).length;
    if (blanked) out.crowded.push(`${blanked} list row(s) blanked for want of window on a phone`);
  }
  for (const svg of document.querySelectorAll(".heatmap svg")) {
    const drawn = svg.viewBox.baseVal.width;
    const label = svg.querySelector(".heat-label");
    if (!drawn || !label) continue;
    const px = parseFloat(getComputedStyle(label).fontSize) * svg.getBoundingClientRect().width / drawn;
    if (px < 8) out.crowded.push(`heatmap labels drawn at ${px.toFixed(1)} px`);
  }
  // A section that keeps its first rows (`data-keep-rows`, Today's "active now") shows them whole
  // at every width: the sections around it give way first.
  for (const section of document.querySelectorAll(".section[data-keep-rows]")) {
    const rows = [...section.querySelectorAll(":scope > .rows > .row:not(.head), :scope > .bars > .bar-row")];
    const want = Math.min(parseInt(section.dataset.keepRows, 10), rows.length);
    const shown = rows.slice(0, want).filter((r) => !r.classList.contains("cut")).length;
    if (shown < want) {
      const name = section.querySelector("h2")?.innerText.trim() || "a section";
      out.crowded.push(`${name}: ${shown} of its first ${want} row(s) shown`);
    }
  }
  for (const el of document.body.querySelectorAll("*")) {
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) continue;
    const style = getComputedStyle(el);
    if (style.visibility === "hidden" || style.display === "none") continue;
    if ((box.right > width + 1 || box.left < -1) && !scrolled(el)) out.overflow.push(describe(el));
    if (el.children.length === 0 && el.scrollWidth > el.clientWidth + 1 &&
        (style.overflow.includes("hidden") || style.textOverflow === "ellipsis")) {
      out.cut.push({ text: (el.innerText || "").trim(), where: describe(el) });
    }
  }
  return out;
}

// Every request the browser sends to BASE is answered here, not over the network: Playwright
// fetches it from the app, as it came (its cookies, its Origin, its Host), follows the app's
// redirects (a browser cannot be handed one), and gives the browser the page they end on. The
// cookies each answer sets go to the context's own store, which the browser reads.
async function answerFromApp(context) {
  await context.route(BASE + "/**", async (route) => {
    const asked = new URL(route.request().url());
    const fetchOnce = () => route.fetch({
      url: APP + asked.pathname + asked.search,
      headers: { ...route.request().headers(), host: asked.host },
    });
    // A dropped connection is tried once more, then that one request fails as a browser's would.
    // Its error is never printed: Playwright's carries the request's headers, the session with them.
    let response;
    try {
      response = await fetchOnce();
    } catch {
      try {
        response = await fetchOnce();
      } catch {
        await route.abort("failed");
        return;
      }
    }
    await route.fulfill({ response });
  });
}

// What the page shows: the sign-in form, the first sign-in's password change, or a signed-in page.
// A redirect does not move the browser here (answerFromApp follows it), so the page's own form
// says where the app sent it.
async function shown(page) {
  return page.evaluate(() => {
    if (document.querySelector("input[name=current_password]")) return "password-change";
    if (document.querySelector("input[name=password]")) return "sign-in";
    return "page";
  });
}

async function submitForm(page) {
  await Promise.all([page.waitForNavigation(), page.click("form:not(.sign-out) button[type=submit]")]);
}

// Sign in as the throwaway account's owner through the sign-in form. Answers what it then shows.
async function signIn(page, password) {
  await page.goto(BASE + "/login");
  await page.fill("input[name=login]", "owner");
  await page.fill("input[name=password]", password);
  await submitForm(page);
  if ((await page.content()).includes("Too many")) {
    await page.waitForTimeout(65000);
    return signIn(page, password);
  }
  return shown(page);
}

// The first sign-in of the throwaway account asks for a new password: give it one.
async function signInOrChange(page) {
  if ((await signIn(page, PASSWORD)) === "page") return;
  if ((await signIn(page, FIRST_PASSWORD)) !== "password-change") {
    throw new Error("cannot sign in as the throwaway owner: the sign-in form is still shown");
  }
  await page.fill("input[name=current_password]", FIRST_PASSWORD);
  await page.fill("input[name=new_password]", PASSWORD);
  await page.fill("input[name=new_password_confirm]", PASSWORD);
  await submitForm(page);
  if ((await signIn(page, PASSWORD)) !== "page") {
    throw new Error("cannot sign in after the password change: the sign-in form is still shown");
  }
}

// On a page whose column orders its sections (section-order.js): the first section's down arrow
// swaps it with the second, nothing else in the column moves, and the settings menu's reset puts
// them back. Answers what went wrong, or null.
async function movesItsSections(page) {
  const state = () => page.evaluate(() => {
    const column = document.querySelector("[data-section-order]");
    if (!column) return null;
    const keys = [...column.querySelectorAll("section[data-section]")].map((s) => s.dataset.section);
    const all = [...column.querySelectorAll(":scope > *, .insights-grid > *")]
      .map((el) => el.dataset.section || el.className);
    return { keys, all };
  });
  const before = await state();
  if (!before || before.keys.length < 2) return null;
  await page.click(`section[data-section="${before.keys[0]}"] [data-section-down]`);
  const after = await state();
  const want = [before.keys[1], before.keys[0], ...before.keys.slice(2)];
  // The column as it stood, with the two sections trading places and everything else unmoved.
  const [a, b] = before.keys;
  const column = before.all.map((x) => (x === a ? b : x === b ? a : x)).join("|");
  let wrong = null;
  if (after.keys.join() !== want.join()) {
    wrong = `moving "${a}" down gave ${after.keys.slice(0, 3).join(", ")}, not ${want.slice(0, 3).join(", ")}`;
  } else if (after.all.join("|") !== column) {
    wrong = `moving "${a}" down moved what stands between the sections`;
  }
  await page.evaluate(() => document.querySelector("[data-section-order-reset]").click());
  const reset = await state();
  if (!wrong && reset.keys.join() !== before.keys.join()) wrong = "Reset order did not put the sections back";
  return wrong;
}

(async () => {
  const browsers = new Map();
  const report = {};
  let failed = 0;
  for (const size of SIZES) {
    if (!browsers.has(size.engine)) browsers.set(size.engine, await size.engine.launch());
    const context = await browsers.get(size.engine).newContext({
      viewport: { width: size.width, height: size.height }, deviceScaleFactor: size.scale,
      isMobile: size.mobile, hasTouch: size.mobile, ...(size.ua ? { userAgent: size.ua } : {}),
    });
    // The reader's display settings, as display.js keeps them in this browser.
    if (size.display) {
      await context.addInitScript((settings) => {
        localStorage.setItem("luxtokens.display", JSON.stringify(settings));
      }, size.display);
    }
    await answerFromApp(context);
    const page = await context.newPage();
    await signInOrChange(page);
    // With a display (DAYS above 0), Admin draws its page: its edit page is drawn too.
    await page.goto(BASE + "/admin/", { waitUntil: "networkidle", timeout: 60000 });
    const edit = await page.evaluate(() => {
      const a = document.querySelector('a[href^="/admin/devices/"][href$="/edit"]');
      return a ? a.getAttribute("href") : null;
    });
    const paths = edit ? [...PAGES, edit] : PAGES;
    for (const path of paths) {
      const key = `${size.name}-${slug(path)}`;
      const response = await page.goto(BASE + path, { waitUntil: "networkidle", timeout: 60000 });
      await page.waitForTimeout(500);
      await page.screenshot({ path: `${OUT}/${key}.png` });
      const found = await page.evaluate(audit);
      found.cut = found.cut.filter((c) => !SHORTENED_ON_PURPOSE.test(c.text)).map((c) => c.where);
      found.status = response.status();
      // A page that sent the run to the sign-in form was never checked: that fails.
      if ((await shown(page)) === "sign-in") {
        found.crowded.push("not signed in: the app answered with the sign-in form");
      }
      const moved = await movesItsSections(page);
      if (moved) found.crowded.push(moved);
      // The whole page: the window made as tall as the page's scrolling column needs.
      const tall = await page.evaluate(() => {
        const column = document.querySelector(".page");
        const hidden = column ? column.scrollHeight - column.clientHeight : 0;
        return Math.max(document.documentElement.scrollHeight, window.innerHeight + hidden);
      });
      if (tall > size.height + 4) {
        await page.setViewportSize({ width: size.width, height: Math.min(tall + 20, 9000) });
        await page.waitForTimeout(300);
        await page.screenshot({ path: `${OUT}/${key}-full.png` });
        await page.setViewportSize({ width: size.width, height: size.height });
      }
      const bad = found.status !== 200 || found.pageWidth > found.width || found.overflow.length ||
        found.cut.length || found.crowded.length || found.overlap.length;
      if (bad) failed += 1;
      report[key] = found;
      console.log(`${bad ? "FAIL" : "ok  "} ${key}: ${found.status}, page ${found.pageWidth}/${found.width} px, ` +
        `${found.overflow.length} past the edge, ${found.cut.length} cut, ${found.crowded.length} crowded, ` +
        `${found.overlap.length} overlapping`);
      for (const f of [...found.overflow, ...found.cut, ...found.crowded, ...found.overlap].slice(0, 5)) console.log(`       ${f}`);
    }
    await context.close();
  }
  for (const browser of browsers.values()) await browser.close();
  fs.writeFileSync(`${OUT}/report.json`, JSON.stringify(report, null, 1));
  console.log(failed ? `${failed} page(s) fail docs/DESIGN.md §13` : "every page passes docs/DESIGN.md §13");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
