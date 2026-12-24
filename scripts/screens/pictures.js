// The docs' pictures of the web pages (`make docs-pictures`): each page in the default theme, Today
// in every theme pack, and Today on a phone, drawn from the throwaway stack's made-up usage.
//
//   node pictures.js <out dir> <password file>
const { chromium } = require("/usr/lib/node_modules/playwright");
const { BASE, answerFromApp, signInOrChange } = require("./app.js");

const OUT = process.argv[2];
const PAGES = {
  today: "/",
  trends: "/trends?range=30d",
  "trends-tokens": "/trends?range=30d&measure=tokens",
  breakdowns: "/breakdowns?by=repo&then=model",
  report: "/report",
  insights: "/insights",
};
const PACKS = [
  "ember", "fjord", "solar", "velvet", "forest", "ocean", "sakura", "mono", "terminal", "contrast",
  "synthwave", "aurora", "sunset", "neon", "candy",
];
// Today fits its rows to the window, so its window is a tall one.
const WINDOW = { width: 800, height: 1180 };
const PHONE = { width: 402, height: 874 };

(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: WINDOW, deviceScaleFactor: 2 });
  await answerFromApp(context);
  const page = await context.newPage();
  await signInOrChange(page);
  const shoot = async (name, path, display) => {
    await page.evaluate((s) => localStorage.setItem("luxtokens.display", JSON.stringify(s)), display);
    const response = await page.goto(BASE + path, { waitUntil: "networkidle", timeout: 60000 });
    if (response.status() !== 200) throw new Error(`${path} answered ${response.status()}`);
    await page.waitForTimeout(700);
    // A page shorter than the window ends its picture a little under its last line.
    const end = await page.evaluate(() => {
      const drawn = [...document.querySelectorAll("main.wrap *")].filter((e) => !e.childElementCount);
      return Math.ceil(Math.max(...drawn.map((e) => e.getBoundingClientRect().bottom))) + 16;
    });
    const { width, height } = page.viewportSize();
    const clip = { x: 0, y: 0, width, height: Math.min(height, end) };
    await page.screenshot({ path: `${OUT}/${name}.png`, clip });
  };
  const dark = { theme: "ember", mode: "dark", motion: "reduced" };
  for (const [name, path] of Object.entries(PAGES)) {
    await shoot(name, path, dark);
  }
  for (const theme of PACKS) {
    for (const mode of ["dark", "light"]) {
      await shoot(`theme-${theme}-${mode}`, "/", { theme, mode, motion: "reduced" });
    }
  }
  await page.setViewportSize(PHONE);
  await shoot("today-phone", "/", dark);
  await browser.close();
})().catch((error) => {
  console.error(error.message);
  process.exit(1);
});
