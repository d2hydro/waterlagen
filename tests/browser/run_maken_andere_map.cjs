const assert = require("node:assert/strict");
const path = require("node:path");
const {launchOfflineEdge} = require("./offline_edge.cjs");

async function checkImport() {
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 640}});
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/tiles/**", route => route.fulfill({status: 204}));
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", {value: {
        writeText: async value => { window.copiedPath = value; },
      }});
    });
    const button = name => page.getByRole("button", {name, exact: true});
    const label = page.locator("#run-label");
    const header = page.locator("#run-path");
    const status = page.locator("#run-status");
    const copy = page.locator("#copy-path");
    const save = button("Opslaan");
    const choose = button("Run uit andere map…");
    const menu = button("Wissel van run");
    const config = process.argv[4];
    const original = path.dirname(config);
    const copied = () => page.evaluate(() => window.copiedPath);
    await page.goto(process.argv[3]);
    await page.getByText("Geen opgeslagen runs gevonden.").waitFor();
    await button("Nieuwe run").click();
    await menu.click();
    await choose.click();
    await page.waitForFunction(() => !S.switching);
    assert.equal(await label.inputValue(), "");
    assert.match(await header.innerText(), /Nog geen runmap/);
    await menu.click();
    await choose.click();
    const banner = page.locator(".bfrom");
    await banner.waitFor();
    assert.match(await banner.innerText(), /Afwateringseenheden van voorbeeld/);
    assert.ok(await button("Aanpassen in een nieuwe run…").isHidden());
    assert.equal(await label.inputValue(), "voorbeeld");
    assert.equal(await header.innerText(), "Uit ..\\testgebied\\voorbeeld");
    assert.equal(await header.getAttribute("title"), config);
    assert.equal(await status.innerText(), "nog niet berekend");
    assert.ok(await page.locator("#run-origin").isVisible());
    assert.match(await page.locator(".bfrom .rpath").getAttribute("title"), /Berekend op 14-12-2026/);
    assert.ok(await page.evaluate(() => {
      const area = document.querySelector("#body");
      return area.scrollHeight <= area.clientHeight && document.documentElement.scrollWidth <= 1280;
    }));
    await menu.click();
    const pending = page.locator(".stored-run[aria-current]");
    await pending.getByText(/nog niet opgeslagen/).waitFor();
    await pending.click();
    await button("Pad van de afwateringseenheden kopiëren").click();
    assert.equal(await copied(), original);
    await copy.click();
    assert.equal(await copied(), original);
    await save.click();
    await page.locator("#run-origin").waitFor({state:"hidden"});
    assert.match(await banner.innerText(), /Worden niet opnieuw berekend/);
    assert.equal(await header.innerText(), "..\\testgebied\\voorbeeld");
    const local = await header.getAttribute("title");
    assert.notEqual(local, original);
    await copy.click();
    assert.equal(await copied(), local);
    await page.reload();
    await page.locator("[data-step='1'] .su").filter({hasText:"van voorbeeld"}).waitFor();
    await menu.click();
    await choose.click();
    await page.locator("#run-name-error").waitFor();
    assert.match(await page.locator("#run-name-error").innerText(), /voorbeeld bestaat al in Testgebied/);
    assert.ok(await label.evaluate(el => !el.readOnly && document.activeElement === el));
    assert.ok(await save.isDisabled());
    assert.equal(await save.getAttribute("title"), "Kies eerst een andere naam");
    await label.fill("tweede");
    assert.ok(await save.isEnabled());
    await label.press("Enter");
    await button("Zelf opnieuw berekenen").click();
    await page.locator('[data-open="area"]').waitFor();
    assert.ok(await banner.isHidden());
    assert.equal(await label.inputValue(), "tweede");
    assert.equal(await page.locator(".run-step.lock").count(), 4);
    assert.equal(await page.evaluate(() => S.run.basis), undefined);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
checkImport().catch(error => {console.error(error); process.exitCode = 1;});
