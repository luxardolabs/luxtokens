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
const { APP, BASE, answerFromApp, shown, signInOrChange } = require("./app.js");

const OUT = process.argv[2];
const PAGES = [
  "/", "/trends", "/trends?measure=tokens", "/servers", "/servers?open=build-01.example&sort=cpu", "/breakdowns", "/breakdowns?by=repo&then=model",
  "/report", "/insights", "/insights?range=30d", "/admin/", "/admin/playlists", "/admin/playlists/new", "/admin/install",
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
// `asked` is the window's width: a phone's browser widens its own to a page that overflows.
function audit(asked) {
  const width = asked;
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
  // The column a page scrolls in is as wide as what it holds: it would hide a block too wide for it
  // from the check of the page's edge, which passes what a row of its own scrolls.
  for (const column of document.querySelectorAll(".page")) {
    if (column.scrollWidth > column.clientWidth + 1) {
      out.overflow.push(`the page's column: ${column.scrollWidth} of ${column.clientWidth} px shown`);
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
    const tops = new Set([...bar.querySelectorAll("li")].map((c) => Math.round(c.getBoundingClientRect().top)));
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
    // Words for a screen reader alone (Tailwind's sr-only): a 1 px box, never drawn.
    if (style.position === "absolute" && box.width <= 1 && box.height <= 1) continue;
    if ((box.right > width + 1 || box.left < -1) && !scrolled(el)) out.overflow.push(describe(el));
    if (el.children.length === 0 && el.scrollWidth > el.clientWidth + 1 &&
        (style.overflow.includes("hidden") || style.textOverflow === "ellipsis")) {
      out.cut.push({ text: (el.innerText || "").trim(), where: describe(el) });
    }
  }
  return out;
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

// On the Servers page: a pin turns in place, one press each way, and the count beside the title
// follows; a name opens its charts in place. Answers what went wrong, or null.
async function pinsAServer(page) {
  const pin = page.locator("#pin-button-0");
  if (!(await pin.count())) return null;
  const state = async () => ({
    pressed: await pin.getAttribute("aria-pressed"), told: await page.locator("#servers-pinned").innerText(),
  });
  // Waited for by selector: the page's Content-Security-Policy refuses a script given as text.
  const turned = (to) => page.locator(`#pin-button-0[aria-pressed="${to}"]`).waitFor({ timeout: 5000 });
  const address = page.url();
  const before = await state();
  try {
    await pin.click();
    await turned(before.pressed === "true" ? "false" : "true");
    if ((await state()).told === before.told) return "a pin left the count beside the title as it was";
    await pin.click();
    await turned(before.pressed);
    if ((await state()).told !== before.told) return "unpinning again gave another count";
    if (page.url() !== address) return `a pin went to ${page.url()}`;
    const open = await page.locator("#server-0").getAttribute("aria-expanded");
    await page.locator("#server-0").click();
    await page.locator(`#server-0[aria-expanded="${open === "true" ? "false" : "true"}"]`).waitFor({ timeout: 5000 });
    if (page.url() === address) return "opening a server left the address as it was";
  } catch (e) {
    return `a pin or a name did not act in place: ${e.message.split("\n")[0]}`;
  }
  await page.goto(address, { waitUntil: "networkidle" });
  return null;
}

// The Servers page under its own refresh, every second here: typing goes on across one, Back after a
// search empties the box with the view, and a pin pressed while a refresh is out (drawn before the
// pin, arriving after it) stays pressed. Answers what went wrong, or null.
async function refreshLeavesTheReaderAlone(context) {
  const page = await context.newPage();
  let late = 0;
  await page.route(BASE + "/servers*", async (route) => {
    const headers = route.request().headers();
    const asked = new URL(route.request().url());
    const response = await route.fetch({
      url: APP + asked.pathname + asked.search, headers: { ...headers, host: asked.host },
    });
    const body = (await response.text()).replaceAll("every 30s", "every 1s");
    if (headers["hx-request"] && !headers["hx-boosted"]) await new Promise((done) => setTimeout(done, late));
    await route.fulfill({ response, body }).catch(() => {}); // a refresh the page stopped
  });
  const pressed = () => page.locator("#pin-button-0").getAttribute("aria-pressed");
  try {
    await page.goto(BASE + "/servers", { waitUntil: "networkidle", timeout: 5000 }).catch(() => {});
    await page.click("#server-q");
    await page.keyboard.type("bui");
    await page.waitForTimeout(1600);
    await page.keyboard.type("ld");
    const typed = await page.inputValue("#server-q");
    if (typed !== "build") return `a refresh cut the search being typed: "${typed}"`;
    await page.keyboard.press("Enter");
    await page.waitForURL("**/servers?q=build", { timeout: 5000 });
    await page.goBack();
    await page.waitForTimeout(700);
    const box = await page.inputValue("#server-q");
    if (box !== "") return `Back shows every server, and the search still says "${box}"`;
    const before = await pressed();
    late = 700;
    await page.waitForRequest((r) => r.url() === BASE + "/servers" && r.headers()["hx-request"] === "true", { timeout: 5000 });
    await page.click("#pin-button-0");
    await page.waitForTimeout(1000);
    if ((await pressed()) === before) return "a refresh drawn before a pin took the pin back";
    await page.click("#pin-button-0");
    await page.waitForTimeout(500);
  } catch (e) {
    return `the servers' refresh: ${e.message.split("\n")[0]}`;
  } finally {
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.close();
  }
  return null;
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
    // With displays (DAYS above 0), Admin lists them: one's own page and its edit page are drawn too.
    await page.goto(BASE + "/admin/", { waitUntil: "networkidle", timeout: 60000 });
    const edit = await page.evaluate(() => {
      const a = document.querySelector('a[href^="/admin/devices/"][href$="/edit"]');
      return a ? a.getAttribute("href") : null;
    });
    const paths = edit ? [...PAGES, edit.replace(/\/edit$/, ""), edit] : PAGES;
    for (const path of paths) {
      const key = `${size.name}-${slug(path)}`;
      const response = await page.goto(BASE + path, { waitUntil: "networkidle", timeout: 60000 });
      await page.waitForTimeout(500);
      await page.screenshot({ path: `${OUT}/${key}.png` });
      const found = await page.evaluate(audit, size.width);
      found.cut = found.cut.filter((c) => !SHORTENED_ON_PURPOSE.test(c.text)).map((c) => c.where);
      found.status = response.status();
      // A page that sent the run to the sign-in form was never checked: that fails.
      if ((await shown(page)) === "sign-in") {
        found.crowded.push("not signed in: the app answered with the sign-in form");
      }
      const moved = await movesItsSections(page);
      if (moved) found.crowded.push(moved);
      const pinned = await pinsAServer(page);
      if (pinned) found.crowded.push(pinned);
      const undone = path === "/servers" ? await refreshLeavesTheReaderAlone(context) : null;
      if (undone) found.crowded.push(undone);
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
