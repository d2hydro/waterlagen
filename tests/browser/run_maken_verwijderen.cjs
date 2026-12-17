const assert = require("node:assert/strict");
const {launchOfflineEdge} = require("./offline_edge.cjs");

async function checkRemoval() {
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 800}, deviceScaleFactor: 1.5});
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/tiles/**", route => route.fulfill({status: 204}));
    const button = name => page.getByRole("button", {name, exact: true});
    await page.goto(process.argv[3]);
    await page.waitForFunction(() => document.getElementById("run-label").value === "proef");
    assert.equal(await page.locator("#run-label").inputValue(), "proef");
    assert.ok(await button("Run proef verwijderen").isHidden());
    const modal = page.locator("#dlg");
    for (const height of [800, 720]) {
      await page.setViewportSize({width: 1280, height});
      await button("Wissel van run").click();
      await button("Run proef verwijderen").waitFor();
      const entry = page.locator(".stored-run-row").filter({hasText: "andere"});
      assert.match(await entry.innerText(), /rekent nog/);
      assert.equal(await entry.locator(".stored-run-remove").count(), 0);
      await button("Run proef verwijderen").click();
      assert.equal(await modal.locator("button:focus").innerText(), "Annuleren");
      await page.getByText("De runmap met alle resultaten wordt verwijderd", {exact: false}).waitFor();
      assert.ok(await modal.evaluate(el => el.scrollHeight <= el.clientHeight));
      await button("Annuleren").click();
      assert.ok(await button("Run proef verwijderen").isVisible());
      await button("Wissel van run").click();
    }
    await page.route("**/api/drainage-design-remove-run", route => route.fulfill({
      status: 400,
      json: {error: "voorbeeld.qgz is in gebruik. Sluit het bestand in QGIS of een ander programma en kies opnieuw Verwijderen."},
    }), {times: 1});
    await button("Wissel van run").click();
    await button("Run proef verwijderen").click();
    await button("Verwijderen").click();
    await modal.getByText("Run blijft bewaard").waitFor();
    assert.match(await modal.innerText(), /Sluit het bestand in QGIS/);
    await modal.getByRole("button", {name: "Sluiten"}).click();
    if (await button("Run proef verwijderen").isHidden()) await button("Wissel van run").click();
    await button("Run proef verwijderen").click();
    await button("Verwijderen").click();
    await page.getByText("Run proef verwijderd", {exact: false}).waitFor();
    assert.ok(await page.locator("#stored-runs").isVisible());
    assert.equal(await page.locator(".stored-run").filter({hasText: "proef"}).count(), 0);
    await page.reload();
    await page.locator(".stored-run").filter({hasText: "andere"}).waitFor();
    assert.ok(await page.locator("#stored-runs").isVisible());
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

checkRemoval().catch(error => {console.error(error); process.exitCode = 1;});
