// The throwaway stack's app, as screens.js and pictures.js open it in a browser: its address, and the
// sign-in as its owner. The password file is each script's second argument.
const fs = require("fs");

// The app answers plain http on :8000. The browsers open it as https://localhost, answered by this
// run (answerFromApp), because the session cookie is `__Host-` prefixed and Secure, and WebKit
// keeps a Secure cookie only from an https page, localhost included.
const APP = "http://localhost:8000";
const BASE = "https://localhost";
const FIRST_PASSWORD = fs.readFileSync(process.argv[3], "utf8").trim();
const PASSWORD = FIRST_PASSWORD + "-changed";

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
  await Promise.all([page.waitForNavigation(), page.click("form:not(.sign-out form) button[type=submit]")]);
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

module.exports = { APP, BASE, answerFromApp, shown, signInOrChange };
