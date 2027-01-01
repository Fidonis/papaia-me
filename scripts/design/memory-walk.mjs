/*
 * A person walks through the memory pages with the keyboard, in a real browser.
 *
 * Part of the design check (scripts/design-check.sh): the area runs with the stand-ins of
 * tests/design_serve.py, playwright-core comes from .pk/. It checks what the rendered markup
 * alone cannot show: where the focus is after an answer, that every action works with the
 * keyboard and without script, and that no state of a page scrolls sideways at 320 px.
 *
 * Usage: node scripts/design/memory-walk.mjs BASE_URL STORAGE_STATE [SCREENSHOT_DIR]
 * Exit codes: 0 pass, 1 a finding, 2 usage.
 */
import { createRequire } from "node:module";
import { resolve } from "node:path";

const [, , base, state, shots] = process.argv;
if (!base || !state) {
  console.error("usage: node scripts/design/memory-walk.mjs BASE_URL STORAGE_STATE [SCREENSHOT_DIR]");
  process.exit(2);
}
const { chromium } = createRequire(resolve(".pk/node_modules/entry.js"))("playwright-core");

const TEAM = "/memory/teams/3f0c7a52-1111-4000-8000-000000000001";
const findings = [];
const check = (name, ok, seen = "") => {
  if (!ok) findings.push(`${name}${seen ? `: ${seen}` : ""}`);
};

const browser = await chromium.launch();

async function open(options) {
  const context = await browser.newContext({ storageState: state, ...options });
  const page = await context.newPage();
  page.setDefaultTimeout(10_000);
  const errors = [];
  page.on("console", (m) => m.type() === "error" && !/status of 4\d\d|status of 5\d\d/.test(m.text()) && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(e.message));
  return { context, page, errors };
}

/* The focused element as a person hears it: its id or its text. */
const focused = (page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    return el ? el.id || el.textContent.trim().replace(/\s+/g, " ") : "";
  });

/* Whether this gets the focus. The browser gives it to an `autofocus` element only with the next
   frame after the page is there, so a look at the very moment comes too early now and then. */
const lands = (page, wanted) =>
  page
    .waitForFunction((name) => {
      const el = document.activeElement;
      return el && (el.id || el.textContent.trim().replace(/\s+/g, " ")) === name;
    }, wanted, { timeout: 3_000 })
    .then(() => true, () => false);

/* Presses Tab until the element with this text or id has the focus. */
async function tabTo(page, wanted) {
  for (let i = 0; i < 150; i += 1) {
    await page.keyboard.press("Tab");
    const name = await focused(page);
    if (name === wanted || name.startsWith(`${wanted}:`)) {
      const ring = await page.evaluate(() => {
        const s = getComputedStyle(document.activeElement);
        return s.outlineStyle !== "none" && parseFloat(s.outlineWidth) >= 2;
      });
      check(`visible focus on "${wanted}"`, ring);
      return;
    }
  }
  throw new Error(`"${wanted}" is not reached with the keyboard on ${page.url()}`);
}

async function look(page, name) {
  const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  check(`no sideways scrolling: ${name}`, wide <= 0, `${wide}px`);
  const small = await page.evaluate(() =>
    [...document.querySelectorAll("#pk-main .pk-btn")]
      .map((b) => b.getBoundingClientRect())
      .filter((r) => r.width && (r.width < 24 || r.height < 24)).length,
  );
  check(`targets of at least 24 px: ${name}`, small === 0, `${small} smaller`);
  if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true });
}

/* The whole way with the keyboard only; `script` false is the same way without script. */
async function walk(script) {
  const tag = script ? "keyboard" : "no-script";
  const { context, page, errors } = await open({
    viewport: { width: 320, height: 640 },
    javaScriptEnabled: script,
    colorScheme: script ? "light" : "dark",
  });
  if (!script) {
    // Without script the page cannot be asked for its focus; forms and links still work.
    await page.goto(`${base}/memory/mine/new`);
    await page.locator("#text").fill("Ohne Skript geschrieben.");
    await page.locator('#pk-main form button[type="submit"]').click();
    check("without script: saved", (await page.locator("#notice").innerText()).includes("Gespeichert."));
    await page.locator('#notice button:has-text("Rückgängig")').click();
    check("without script: taken back", !(await page.locator("#pk-main").innerText()).includes("Ohne Skript"));
    await context.close();
    return;
  }
  await page.goto(`${base}/memory`);
  await tabTo(page, "Neuer Eintrag");
  await page.keyboard.press("Enter");
  await page.waitForURL("**/memory/mine/new");

  await tabTo(page, "text");
  await page.keyboard.type("Habe eine Krankheit.");
  await tabTo(page, "Speichern");
  await page.keyboard.press("Enter");
  await page.waitForSelector("#text-error");
  check(`${tag}: a refused text puts the focus on the summary`, await lands(page, "error-summary"));
  await look(page, "form-refused");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  check(`${tag}: the summary leads to the field`, await lands(page, "text"));
  check(`${tag}: the text is kept`, (await page.inputValue("#text")) === "Habe eine Krankheit.");
  await page.keyboard.press("ControlOrMeta+A");
  await page.keyboard.type("Trinkt Tee.");
  await tabTo(page, "Speichern");
  await page.keyboard.press("Enter");
  await page.waitForURL("**/memory/mine");
  check(`${tag}: the message has the focus`, await lands(page, "notice"));
  await look(page, "mine-saved");
  await tabTo(page, "Rückgängig");
  await page.keyboard.press("Enter");
  await page.waitForSelector("text=Rückgängig gemacht.");
  check(`${tag}: taken back`, !(await page.locator("[data-mine]").innerText()).includes("Trinkt Tee."));

  await page.goto(`${base}/memory/mine`);
  await tabTo(page, "Löschen");
  await page.keyboard.press("Enter");
  await page.waitForSelector("dialog[open]");
  check(`${tag}: the dialog starts on Abbrechen`, await lands(page, "Abbrechen"));
  await look(page, "delete-dialog");
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/memory\/mine\??$/);

  await page.goto(`${base}/memory/proposals`);
  const before = await page.locator("[data-proposal]").count();
  await tabTo(page, "Ablehnen");
  await page.keyboard.press("Enter");
  await page.waitForSelector("#notice");
  check(`${tag}: one step rejects`, (await page.locator("[data-proposal]").count()) === before - 1);
  await look(page, "proposal-rejected");
  await tabTo(page, "Doch behalten");
  await page.keyboard.press("Enter");
  await page.waitForSelector("text=Gemerkt.");

  await page.goto(`${base}/memory/settings`);
  await tabTo(page, "on_work");
  await page.keyboard.press("Space");
  await tabTo(page, "Speichern");
  await page.keyboard.press("Enter");
  await page.waitForSelector("text=Gespeichert.");
  await page.goto(`${base}/memory?view=work`);
  check(`${tag}: switched off here is said`, (await page.locator("[data-own-off]").count()) === 1);
  await look(page, "own-off");
  await page.goto(`${base}/memory/settings`);
  await page.locator("#on_work").check();
  await page.locator('#pk-main form button[type="submit"]').first().click();

  /* The states only an answer of the service brings, each at 320 px. */
  await page.goto(`${base}${TEAM}/new`);
  await page.locator("#text").fill("Bitte [[no-check]] beachten.");
  await page.locator('#pk-main form button[type="submit"]').click();
  check(`${tag}: a check that is not there is said`, await lands(page, "notice"));
  await look(page, "check-unavailable");
  await page.goto(`${base}/memory/mine`);
  const first = await page.locator('[data-mine] a:has-text("Ändern")').first().getAttribute("href");
  const other = await context.newPage();
  await page.goto(base + first);
  await other.goto(base + first);
  await other.locator("#text").fill("An anderer Stelle geändert.");
  await other.locator('#pk-main form button[type="submit"]').click();
  await page.locator("#text").fill("Meine eigene Fassung.");
  await page.locator('#pk-main form button[type="submit"]').click();
  check(`${tag}: the current version is beside hers`,
    (await page.locator("[data-current]").innerText()).includes("An anderer Stelle geändert.") &&
      (await page.inputValue("#text")) === "Meine eigene Fassung.");
  await look(page, "changed-elsewhere");
  for (const [path, name] of [
    [TEAM, "team"],
    ["/memory/shared", "shared"],
    ["/memory/mine/delete-all", "delete-all"],
    ["/memory/assistant", "assistant"],
  ]) {
    await page.goto(base + path);
    await look(page, name);
  }
  check(`${tag}: no script error`, errors.length === 0, errors.join(" | "));
  await context.close();
}

try {
  await walk(true);
  await walk(false);
} catch (error) {
  findings.push(error.message);
} finally {
  await browser.close();
}
for (const finding of findings) console.error(`memory-walk: ${finding}`);
console.log(`memory-walk: ${findings.length ? "fail" : "pass"}`);
process.exit(findings.length ? 1 : 0);
