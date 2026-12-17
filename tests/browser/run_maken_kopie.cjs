const assert = require("node:assert/strict");
const {launchOfflineEdge} = require("./offline_edge.cjs");

async function checkCopy() {
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 640}, deviceScaleFactor: 1.5});
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/tiles/**", route => route.fulfill({status: 204}));
    const button = name => page.getByRole("button", {name, exact: true});
    const label = page.locator("#run-label");
    const step = page.locator("[data-step='1']");
    const hint = page.locator(".copy-hint");
    const save = button("Opslaan");
    const copy = button("Aanpassen in een nieuwe run…");
    const fits = () => page.evaluate(() => {
      const body = document.getElementById("body");
      return body.scrollHeight <= body.clientHeight && document.documentElement.scrollWidth <= 1280;
    });
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    let finish;
    const checking = new Promise(resolve => { finish = resolve; });
    await page.route("**/api/drainage-design-analysis-progress", async route => {
      await checking;
      await route.fulfill({json:{status:"gewijzigd", eerdere_resultaten:["vorige.gpkg"]}});
    }, {times:1});
    await page.route("**/api/drainage-design-open-run", async route => {
      assert.equal(route.request().postDataJSON().defer_results,true);
      await pending;
      await route.continue();
    }, {times:1});
    await page.goto(process.argv[3]);
    const spinner = page.locator("#startup .startup-spinner");
    await spinner.waitFor();
    await page.getByText(/^Run openen ·/).waitFor();
    assert.equal(await page.locator("main button:visible").count(),0);
    assert.ok(await page.locator("main").evaluate(el=>el.inert));
    assert.equal(await spinner.evaluate(el=>getComputedStyle(el).animationPlayState),"running");
    if (process.env.RUNMAKER_SCREENSHOTS) await page.screenshot({path:require("node:path").join(process.env.RUNMAKER_SCREENSHOTS,"opstarten.png")});
    release();
    await spinner.waitFor({state:"hidden"});
    assert.equal(await page.locator("main").evaluate(el=>el.inert),false);
    assert.equal(await page.locator("#run-status").innerText(),"Resultaten controleren…");
    await step.click();
    const explanation = page.locator(".copy-run span");
    assert.equal(await explanation.innerText(),
      "De afwateringseenheden liggen vast, want de deelgebieden en de afvoerkaart van deze run zijn erop gebaseerd. Wil je ze anders? Maak een nieuwe run. Deze run blijft bewaard.");
    const assertLayout = async (sideBySide) => {
      const layout = await explanation.evaluate(element => {
        const range = document.createRange();
        range.selectNodeContents(element);
        return {
          lines: range.getClientRects().length,
          alignment: getComputedStyle(element).textAlign,
        };
      });
      const paragraph = await explanation.boundingBox();
      const action = await copy.boundingBox();
      assert.equal(layout.alignment, "left");
      assert.ok(layout.lines <= 2, `De uitleg staat op ${layout.lines} regels`);
      if (sideBySide) {
        assert.ok(action.x >= paragraph.x + paragraph.width);
      } else {
        assert.ok(action.y >= paragraph.y + paragraph.height);
        assert.ok(Math.abs(action.x + action.width - paragraph.x - paragraph.width) < 1);
      }
    };
    for (const height of [800, 720]) {
      await page.setViewportSize({width: 1280, height});
      await assertLayout(false);
      if (process.env.RUNMAKER_SCREENSHOTS) await page.screenshot({
        path:require("node:path").join(process.env.RUNMAKER_SCREENSHOTS,`slot-basis-1280x${height}.png`),
      });
    }
    await page.setViewportSize({width: 1440, height: 900});
    await page.waitForFunction(() => document.body.classList.contains("big"));
    await assertLayout(true);
    await page.setViewportSize({width: 1280, height: 640});
    await page.waitForFunction(() => !document.body.classList.contains("big"));
    assert.equal(await page.locator(".model-details dt").count(), 5);
    assert.equal(await page.locator("#step-1 :is(input,select,[data-open])").count(), 0);
    assert.ok(await fits());
    assert.ok(await copy.getAttribute("title"));
    const switcher=button("Wissel van run");
    let finishNetwork;
    const pendingNetwork=new Promise(resolve=>{finishNetwork=resolve;});
    let requested;
    const requestSeen=new Promise(resolve=>{requested=resolve;});
    await page.route("**/api/drainage-design-network",async route=>{
      requested();
      await pendingNetwork;
      await route.continue();
    },{times:1});
    await switcher.click();
    await page.locator(".stored-run").filter({hasText:"proef_tweede"}).click();
    await requestSeen;
    await page.waitForFunction(()=>document.querySelector("#run-label").value==="proef_tweede");
    assert.equal(await page.locator("#run-status").innerText(),"Waternetwerk laden…");
    assert.ok(await button("Runnen").isEnabled());
    await switcher.click();
    await page.locator(".stored-run").filter({hasText:/^proef\s/}).click();
    await page.waitForFunction(()=>document.querySelector("#run-label").value==="proef");
    const oldRequest=page.waitForResponse(response=>response.url().endsWith("/drainage-design-network"));
    finishNetwork();
    await oldRequest;
    assert.equal(await label.inputValue(),"proef");
    await step.click();
    const listNames=page.waitForRequest(req=>req.url().endsWith("/drainage-design-listed-runs"));
    await copy.click();
    assert.equal((await listNames).postDataJSON().summary,true);
    await hint.waitFor();
    const finished=page.waitForEvent("requestfinished",req=>req.url().endsWith("/drainage-design-analysis-progress"));
    finish();
    await finished;
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(resolve)));
    assert.equal(await page.locator(".previous-analysis").count(),0);
    assert.ok(!await page.evaluate(()=>S.analysisProgress));
    assert.equal(await label.inputValue(), "proef_2");
    assert.ok(await label.evaluate(el => document.activeElement === el &&
      el.selectionStart === 0 && el.selectionEnd === el.value.length));
    assert.equal(await page.locator("#run-path").innerText(), "Gebaseerd op proef");
    assert.equal(await page.locator("#run-origin").innerText(), "· nog niet opgeslagen");
    assert.equal(await page.locator("#run-status").innerText(), "nog niet berekend");
    assert.equal(await page.locator(".run-step.lock").count(), 4);
    assert.ok(await page.locator("#copy-path").isHidden());
    assert.ok(await fits());
    const draft = await page.evaluate(() => S.run);
    for (const key of ["basis", "basis_sha256", "run_file", "name_locked", "outputRoot"]) {
      assert.equal(draft[key], undefined);
    }
    assert.equal(draft.settings.ahn, "4");
    assert.equal(draft.settings.workers, 7);
    assert.equal(draft.scenarios.find(s => s.code === "winter").load.mmd, 2);
    assert.equal(draft.points[0].vals.winter.v, 50);
    await button("Meer workers").click();
    await save.click();
    await page.waitForFunction(() => !S.saving);
    assert.ok(await hint.isHidden(), await page.locator("#dlg").innerText());
    assert.ok(await page.locator("#run-origin").isHidden());
    assert.equal(await page.locator("#run-path").innerText(), "..\\waterschap_38\\proef_2");
    await page.reload();
    await page.waitForFunction(() => S.run?.name === "proef_2");
    assert.equal(await page.evaluate(() => S.run.points[0].vals.winter.v), 50);
    await page.route("**/api/drainage-design-analysis-progress", route =>
      route.fulfill({status:400,json:{error:"Testfout bij controle"}}), {times:1});
    await button("Wissel van run").click();
    await page.locator(".stored-run").filter({has: page.getByText("proef", {exact: true})}).click();
    await page.getByText(/Eerdere resultaten controleren is mislukt/).waitFor();
    assert.equal(await page.evaluate(()=>S.analysisProgress.status),"mislukt");
    assert.doesNotMatch(await page.locator("#run-status").innerText(),/controleren/);
    await step.click();
    await copy.click();
    await hint.waitFor();
    assert.equal(await label.inputValue(), "proef_3");
    await label.fill("proef_2");
    assert.ok(await save.isDisabled());
    assert.match(await page.locator("#run-name-error").innerText(), /bestaat al/);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
checkCopy().catch(error => {console.error(error); process.exitCode = 1;});
