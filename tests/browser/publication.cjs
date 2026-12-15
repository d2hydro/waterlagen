const assert = require("node:assert/strict");
const { launchOfflineEdge } = require("./offline_edge.cjs");

async function main() {
  const url = process.argv[2];
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage();
    const errors = [], requests = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", request => requests.push(request.url()));
    await page.route("**/tiles/**", route => route.abort());
    await page.goto(url + "#publicatie");
    await page.locator("#pub-title").waitFor();
    assert(!requests.some(request => request.includes("/bootstrap")), "Directe publicatie laadt geen kaart");
    for (const field of ["run", "datastore", "config", "uitvoer"]) {
      await page.locator(`#pub-create-fields [data-pub-choose=${field}]`).click();
    }
    await page.locator('[name=datum]').fill("2026-12-14");
    await page.waitForFunction(() => document.querySelector('[name=versie]').value === "2026.12.3");
    assert.match(await page.locator("#pub-layer").textContent(), /HydroDEM/);
    await page.locator('[name=datum]').fill("2027-01-05");
    await page.waitForFunction(() => document.querySelector('[name=versie]').value === "2027.01.0");
    await page.locator('[name=versie]').fill("2026.12.1");
    await page.locator('[name=datum]').fill("2026-12-14");
    await page.locator('[name=toelichting]').fill('Legenda & "water" 100%');
    await page.locator("#pub-save").click();
    await page.getByText(/^Opgeslagen · /).waitFor();
    await page.locator('[name=datum]').fill("2027-01-05");
    await page.locator("#pub-load").click();
    await page.getByText("Runscript geopend.", {exact: true}).waitFor();
    assert.equal(await page.locator('[name=datum]').inputValue(), "2026-12-14");
    assert.equal(await page.locator('[name=versie]').inputValue(), "2026.12.1");
    await page.locator('[name=versie]').fill("2026.12.2");
    await page.getByText(/^Versie bestaat al:/).waitFor();
    assert(await page.locator("#pub-start").isDisabled());

    await Promise.all([
      page.waitForResponse(response => response.url().endsWith("/production-profile")),
      page.locator("#rm-production-tab").click(),
    ]);
    assert(await page.locator("#pub-title").isVisible());
    await page.locator("#rm-production-tab").click();
    await page.locator("#rm-run-name").fill("kaartconcept");
    await page.locator("#rm-publication-tab").click();
    assert.equal(await page.locator('[name=toelichting]').inputValue(), 'Legenda & "water" 100%');
    await page.locator("#rm-production-tab").click();
    assert.equal(await page.locator("#rm-run-name").inputValue(), "kaartconcept");
    await page.locator("#rm-load").click();
    await page.locator("#pub-title").waitFor();
    assert(await page.locator('[name=controle][value=intern]').isChecked());
    assert.match(await page.locator('[name=verifieer_datastore]').inputValue(), /ontbreekt.datastore$/);
    await page.getByText("Kies een leesbaar intern datastoreprofiel.").waitFor();
    await page.locator('[name=controle][value=openbaar]').check();
    assert.equal(await page.locator('[name=verifieer_datastore]').inputValue(), "");
    await page.locator("#pub-start").click();
    await page.getByRole("heading", {name: "Oordeel: geldig"}).waitFor({timeout: 20000});
    assert.match(await page.locator("#pub-findings").textContent(), /niet controleerbaar/);
    const html = await page.getByRole("link", {name: "HTML-rapport"}).getAttribute("href");
    const json = await page.getByRole("link", {name: "JSON-rapport"}).getAttribute("href");
    const fetchReport = address => page.evaluate(async path => {
      const response = await fetch(path);
      return { status: response.status, text: await response.text() };
    }, address);
    assert.match((await fetchReport(url + html)).text, /Publicatiecontrole: geldig/);
    assert.equal(JSON.parse((await fetchReport(url + json)).text).verdict, "geldig");
    assert.equal((await fetchReport(url + "reports/" + "0".repeat(32) + "/html")).status, 404);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
