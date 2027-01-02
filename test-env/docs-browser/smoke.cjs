// Exercise the built site in real browsers. The workflow serves site/ locally.
const { chromium, webkit } = require("playwright");
const assert = require("node:assert/strict");

const origin = "http://127.0.0.1:8000";

async function smoke(browserType) {
  const browser = await browserType.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
    await page.addInitScript(() => {
      window.__copiedText = null;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        const write = navigator.clipboard.writeText.bind(navigator.clipboard);
        navigator.clipboard.writeText = async text => {
          await write(text);
          window.__copiedText = text;
        };
      }
      const exec = document.execCommand.bind(document);
      document.execCommand = (command, ...args) => {
        const active = document.activeElement;
        const text = active && active.tagName === "TEXTAREA"
          ? active.value.substring(active.selectionStart, active.selectionEnd)
          : window.getSelection().toString();
        const result = exec(command, ...args);
        if (command.toLowerCase() === "copy" && result) window.__copiedText = text;
        return result;
      };
    });
    // Only the local server: an outside request that stalls (the theme asks
    // api.github.com for repository facts) would keep "networkidle" from firing.
    await page.route(url => url.origin !== origin, route => route.abort());
    await page.goto(origin + "/", { waitUntil: "networkidle" });
    await page.locator("[data-rpt-open-search]").click();
    const search = page.locator(".md-search__input");
    await search.waitFor();
    assert.equal(await search.evaluate(el => el === document.activeElement), true);
    await search.fill("git");
    await page.keyboard.press("Escape");
    await page.locator(".rpt-home-actions a").filter({ hasText: "Quick start" }).click();
    await page.waitForURL("**/getting-started/quick-start/");
    const block = page.locator(".highlight:visible").first();
    const expected = await block.locator("pre code").textContent();
    assert.ok(expected);
    await block.locator("button.md-code__button, button.md-clipboard, button[data-clipboard-target]").first().click();
    await page.waitForFunction(() => window.__copiedText !== null);
    assert.equal((await page.evaluate(() => window.__copiedText)).trimEnd(), expected.trimEnd());
    const scheme = await page.locator("body").getAttribute("data-md-color-scheme");
    await page.locator('label[for="__palette_0"], label[for="__palette_1"]').filter({ visible: true }).first().click();
    await page.waitForFunction(old => document.body.getAttribute("data-md-color-scheme") !== old, scheme);
    const switched = await page.locator("body").getAttribute("data-md-color-scheme");
    await page.reload({ waitUntil: "networkidle" });
    assert.equal(await page.locator("body").getAttribute("data-md-color-scheme"), switched);
    await page.setViewportSize({ width: 375, height: 812 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true,
      "page overflows narrow viewport");
    console.log(browserType.name() + " passed");
  } finally {
    await browser.close();
  }
}

(async () => {
  const results = await Promise.allSettled([chromium, webkit].map(smoke));
  for (const result of results) {
    if (result.status === "rejected") {
      console.error(result.reason);
      process.exitCode = 1;
    }
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
