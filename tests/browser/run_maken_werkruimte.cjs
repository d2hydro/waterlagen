const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { launchOfflineEdge } = require("./offline_edge.cjs");

async function checkWorkspace() {
  const {default_output_root: outputRoot} = JSON.parse(await fs.readFile(process.argv[2], "utf8"));
  const browser = await launchOfflineEdge();
  try {
    const height = 460;
    const page = await browser.newPage({viewport: {width: 1280, height},deviceScaleFactor:1.5});
    page.setDefaultTimeout(7500);
    const tile = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNgYAAAAAMAASsJTYQAAAAASUVORK5CYII=", "base64");
    await page.route("**/tiles/**", route => route.fulfill({contentType: "image/png", body: tile}));
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const screenshot = async file => {
      const directory = process.env.RUNMAKER_SCREENSHOTS;
      if (directory) {
        await fs.mkdir(directory, {recursive: true});
        await page.screenshot({path: path.join(directory, file + ".png"), animations: "disabled"});
      }
    };
    const button = name => page.getByRole("button", {name, exact: true});
    const section = name => page.locator('[data-step]').filter({hasText:name});
    const modal = page.getByRole("dialog");
    const modalButton = name => modal.getByRole("button", {name, exact: true});
    const overview = async () => {
      if(await actions.locator('[data-go=home]').isVisible())return actions.locator('[data-go=home]').click();
      const detail=page.locator('button[data-open][aria-expanded=true]').first();
      if(await detail.isVisible())return detail.click();
      await page.locator(".sh[aria-expanded=true]").click();
    };
    const toolbar = page.locator("#run-toolbar");
    const actions = page.locator("#foot");
    const save = toolbar.getByRole("button", {name: "Opslaan", exact: true});
    const switchRun = button("Wissel van run");
    const start = actions.getByRole("button", {name: "Starten", exact: true});
    const exportRun = actions.getByRole("button", {name: "Runscript exporteren…", exact: true});
    const run = button("Runnen");
    const fitActions = async () => {
      assert.equal(await button("Terug").count(),0);
      if(await start.isVisible()){
        for(const control of await actions.getByRole("button").all()){
          const b=await control.boundingBox();
          assert.ok(b&&b.y>=0&&b.y+b.height<=height);
        }
      }else assert.ok(await switchRun.isVisible());
      assert.equal(await page.evaluate(()=>window.scrollY),0);
    };
    await page.goto(process.argv[3]);
    await page.getByRole("heading", {name: "Runs", exact: true}).waitFor();
    await page.goto(process.argv[3]);
    await page.getByRole("heading", {name: "Runs", exact: true}).waitFor();
    await page.getByText("Geen opgeslagen runs gevonden.").waitFor();
    assert.ok(await toolbar.isHidden());
    assert.ok(await page.locator("#mapwrap").isHidden());
    assert.ok(await button("Run uit andere map…").isVisible());
    assert.ok(await page.locator(".run-files small").first().isVisible());
    const icons = await page.locator(".run-files svg").evaluateAll(items =>
      items.map(item => item.getBoundingClientRect().top)
    );
    assert.equal(icons.length, 2);
    assert.equal(icons[0], icons[1]);
    await button("Nieuwe run").click();
    await toolbar.waitFor();
    assert.ok(await switchRun.isVisible());
    assert.ok(await button("Nieuwe run").isHidden() && await button("Run uit andere map…").isHidden());
    assert.deepEqual(await toolbar.locator(".acts button").allTextContents().then(labels=>labels.map(text=>text.trim())), ["Wissel van run", "Opslaan", "Runnen"]);
    assert.match(await page.locator("#run-path").innerText(),/Nog geen runmap/);
    const name=page.locator("#run-label");
    const rename=async value=>{
      await page.locator("#rename-run").click();
      await name.fill(value);
      await name.press("Enter");
    };
    assert.deepEqual(await page.locator(".run-step .ti").allTextContents(), [
      "Gebied en afwateringseenheden", "Scenario's", "Waterverdeling", "Afwateringsgebieden", "Stationaire afvoer",
    ]);
    assert.ok((await page.locator("#map").boundingBox()).x < (await toolbar.boundingBox()).x);
    assert.ok(await save.isDisabled() && await run.isDisabled());
    assert.equal(await page.locator(".lock .sh:disabled").count(), 4);
    await screenshot("A1-A5-geblokkeerd-overzicht");
    await page.locator("[data-open=area]").click();
    await fitActions();
    await page.locator("[data-act=wsdrop]").click();
    const waterBoard = page.locator("#authorities input").first();
    const boardName = (await page.locator("#authorities label").first().innerText()).trim();
    await page.locator("#authority-search").fill("onbekend waterschap");
    assert.equal(await page.locator("#authorities label:visible").count(),0);
    await page.locator("#authority-search").fill(boardName);
    await waterBoard.check();
    await page.waitForFunction(()=>areaConfirmed(S.run));
    assert.ok(await save.isDisabled());
    await rename("aaenmaas_metbgt");
    await page.locator("#rename-run").click();
    await name.fill("andere_naam");
    await name.press("Escape");
    assert.equal(await name.inputValue(),"aaenmaas_metbgt");
    assert.equal(await page.evaluate(()=>productionOptions(S.run).run_id),"aaenmaas_metbgt");
    assert.ok(await save.isEnabled());
    for (const select of ["nl", "waterschap", "eigen"]) {
      await page.locator(`[name="am"][value="${select}"]`).check();
    }
    await button("Rechthoek").click();
    assert.ok(await page.locator("#own-area").getByText(/sleep een rechthoek/).isVisible());
    await button("Bestand").click();
    await page.locator("[data-act=pickarea]").click();
    await page.getByText(/Eigen gebied.gpkg/).first().waitFor();
    await button("Tekenen").click();
    assert.ok(await run.isDisabled());
    // Teken het proefgebied rond de eigen waterloop en de drie kunstwerken.
    await page.evaluate(()=>{M.c=[5.41,51.8];M.z=11;drawMap();});
    const map = await page.locator("#map").boundingBox();
    const x = map.x + map.width/2, y = map.y + map.height/2;
    for (const [dx, dy] of [[-60, 75], [65, 75], [0, -30]]) {
      await page.mouse.click(x + dx, y + dy);
    }
    assert.ok(await run.isDisabled());
    await fs.access(path.join(outputRoot,"afwateringseenheden")).then(
      () => assert.fail("Er is al een resultatenmap vóór het sluiten van de polygoon"),
      error => assert.equal(error.code,"ENOENT"),
    );
    await page.locator("#own-area [data-act=drawclose]").press("Enter");
    await screenshot("A2-A4-gebied-bevestigen");
    await overview();
    await save.waitFor();
    await page.waitForFunction(() => !document.querySelector('[data-act="saverun"]').disabled);
    assert.equal(await page.locator(".lock .sh:disabled").count(),4);
    assert.ok(await section("Scenario's").isDisabled());
    assert.match(await page.locator('[data-open=area]').innerText(), /Getekend gebied/);
    await page.locator('[data-open=network]').click();
    await page.locator('[name=nw][value=eigen]').check();
    assert.equal(await page.locator(".map-layers").isVisible(),false);
    // Een nieuwe uitsnede mag niet alle verbindingen met de lokale server bezetten.
    const queued=await page.evaluate(()=>{
      const previous=M.z;
      M.z=previous>10?7:13;
      drawTiles();
      const first=document.querySelector("#tiles img");
      const loading=document.querySelectorAll("#tiles img[src]").length;
      const waiting=document.querySelectorAll("#tiles img:not([src])").length;
      drawTiles();
      const reused=first===document.querySelector("#tiles img");
      M.z=previous;
      drawTiles();
      return {loading,waiting,reused};
    });
    assert.ok(queued.loading>0&&queued.loading<=3&&queued.waiting>0&&queued.reused);
    await page.locator('[data-act=pickhydamo]').click();
    await page.locator(".hydamo-preview").waitFor();
    assert.match(await page.locator(".map-layers").textContent(),/Eigen HyDAMO · waterlopen/);
    assert.equal(await page.locator("#lyDirection").isVisible(),false);
    assert.equal(await page.locator("#lyPts").isVisible(),false);
    await page.evaluate(()=>{M.z=13;drawMap()});
    await page.waitForFunction(()=>sourcePreviews.get(S.run.network)?.works.length===3);
    assert.match(await page.locator(".map-layers").textContent(),/Eigen HyDAMO · kunstwerken/);
    await page.locator(".map-layers summary").click();
    await page.locator("#lyLines").uncheck();
    assert.equal(await page.locator(".hydamo-preview").count(),0);
    await page.locator("#lyLines").check();
    await page.locator(".hydamo-preview").waitFor();
    await page.locator('[data-act=clearhydamo].remove-file').click();
    assert.equal(await page.locator(".hydamo-preview").count(),0);
    await page.locator('[name=nw][value=gkw]').check();
    await page.locator('[data-open=brand]').click();
    await page.locator('[data-act=addownbrand]').click();
    await modalButton("Toevoegen").click();
    await page.locator(".vr.own").first().waitFor();
    assert.equal(await page.locator(".lcard .ldesc").count(),0);
    const checkOwnLayers=async count=>{
      await page.waitForFunction(n=>document.querySelectorAll("#ov .brand-preview").length===n,count);
      const column=await page.locator(".own-layers h4").last().boundingBox();
      for(const row of await page.locator(".vr.own").all()){
        const priority=await row.locator("[data-bprio]").boundingBox();
        const remove=await row.locator("[data-bdel]").boundingBox();
        assert.ok(Math.abs(column.x-priority.x)<1);
        assert.ok(remove.x>priority.x+priority.width);
      }
    };
    await checkOwnLayers(1);
    await page.locator('[data-act=addownbrand]').click();
    await modalButton("Toevoegen").click();
    await checkOwnLayers(2);
    const line=page.locator('.brand-preview[data-brand-index="1"] path').last();
    assert.equal(await line.getAttribute('fill'),'none');
    const drawn=await line.boundingBox();
    assert.ok(drawn.width>20 && drawn.x>=map.x && drawn.x+drawn.width<=map.x+map.width);
    await page.setViewportSize({width:1280,height:640});
    await checkOwnLayers(2);
    await screenshot("Eigen-lagen");
    // Kies een ander gebied bij dezelfde bestanden, zonder de kaart te verplaatsen.
    const original=await page.evaluate(()=>{
      const previous=S.run.area.draw;
      S.run.area.draw=previous.map(([x,y])=>[x+2000,y]);
      drawMap();
      return previous;
    });
    await page.waitForFunction(()=>S.run.brand.own.every(layer=>brandPreviews.get(layer)?.parts?.length===0));
    assert.equal(await page.locator(".brand-preview").count(),0);
    await page.evaluate(previous=>{S.run.area.draw=previous;drawMap();}, original);
    await checkOwnLayers(2);
    await page.setViewportSize({width:1280,height});
    await page.locator('[data-bon="o1"]').uncheck();
    await checkOwnLayers(1);
    await page.locator('[data-bon="o1"]').check();
    await checkOwnLayers(2);
    await page.locator('[data-open=brand]').click();
    await page.evaluate(()=>{M.c=[4.2,52.8];M.z=14;drawMap()});
    assert.equal(await page.locator(".brand-preview").count(),0);
    await page.locator('[data-open=brand]').click();
    await checkOwnLayers(2);
    assert.equal(await page.locator(".map-layers").isVisible(),false);
    await page.locator('[data-bzoom="0"]').click();
    await page.locator('[data-bdel="1"]').click();
    await checkOwnLayers(1);
    await fitActions();
    await overview();
    assert.equal(await page.locator('#step-1 input[type="radio"]').count(), 0);
    assert.equal(await button("Model openen…").count(), 0);
    assert.equal(await button("Runmap openen").count(), 0);
    assert.match(await page.locator('[data-open="brand"]').innerText(), /1 eigen/);
    const heightSource = page.locator('[name=ahn]:checked');
    await page.locator('[data-open=terrain]').click();
    assert.deepEqual(await page.locator('[name=ahn]').evaluateAll(options=>options.map(o=>o.value)), ["latest","4","5","6"]);
    assert.equal(await heightSource.inputValue(),"latest");
    assert.ok(!(await page.evaluate(() => productionOptions(S.run).extra_options.some(option => option.flag === "ahn-version"))));
    await page.locator('[name=ahn][value="4"]').check();
    await overview();
    await rename("Getekende_proef");
    await save.click();
    await page.getByText("Run opgeslagen.").waitFor();
    assert.ok(await save.isDisabled());
    assert.ok(await page.locator("#copy-path").isVisible());
    await rename("Onbewaarde_naam");
    assert.equal(await name.inputValue(),"Onbewaarde_naam");
    assert.equal(await button("Alle runs").count(),0);
    assert.ok(await save.evaluate(el=>el.classList.contains("dirty")));
    await switchRun.press("Enter");
    assert.equal(await page.locator("#run-search").count(),0);
    await button("Nieuwe run").click();
    await modal.getByRole("heading", {name: "Niet bewaarde wijzigingen"}).waitFor();
    await screenshot("A6-onbewaarde-wijzigingen");
    await modalButton("Annuleren").click();
    assert.equal(await name.inputValue(), "Onbewaarde_naam");
    await switchRun.click();
    const listed = page.locator(".stored-run");
    await listed.getByText("Getekende_proef",{exact:true}).waitFor();
    assert.equal(await listed.locator(".rmp").count(), 0);
    assert.equal(await listed.locator("span").count(), 2);
    assert.ok((await listed.boundingBox()).y < (await button("Nieuwe run").boundingBox()).y);
    const typography = await listed.evaluate(entry => {
      const base = getComputedStyle(entry);
      const label = getComputedStyle(entry.querySelector(".rmn"));
      const status = getComputedStyle(entry.querySelector(".rms"));
      return [label.fontWeight, status.fontWeight, ...[label, status].map(
        style => Math.round(100 * parseFloat(style.fontSize) / parseFloat(base.fontSize))
      )];
    });
    assert.deepEqual(typography, ["600", "400", 95, 80], "De runnaam blijft groter en zwaarder dan de status.");
    assert.ok(await button("Run uit andere map…").isVisible());
    assert.equal(await listed.count(), 1);
    await page.keyboard.press("Escape");
    assert.equal(await switchRun.getAttribute("aria-expanded"),"false");
    assert.equal(await name.inputValue(),"Onbewaarde_naam");
    await switchRun.click();
    await listed.click();
    await modalButton("Doorgaan zonder bewaren").click();
    await page.waitForFunction(()=>document.querySelector("#run-label").value==="Getekende_proef");
    assert.ok(await save.isDisabled());
    const originalDirectory = await page.evaluate(() => S.run.run_directory);
    const shortPath = ["..", ...originalDirectory.split(/[\\/]/).slice(-2)].join("\\");
    assert.equal(await page.locator("#run-path").innerText(), shortPath);
    assert.equal(await page.locator("#run-path").getAttribute("title"), originalDirectory);
    assert.equal(await page.locator("#run-status").innerText(), "nog niet berekend");
    assert.ok(await page.evaluate(() => {
      const bounds = selector => document.querySelector(selector).getBoundingClientRect();
      return Math.abs(bounds("#run-status").right - bounds("#run-toolbar .run").right) <= 1 &&
        bounds("#copy-path").right < bounds("#run-status").left;
    }));
    await rename("Hernoemde_proef");
    await switchRun.click();
    await button("Nieuwe run").click();
    await modalButton("Bewaren en doorgaan").click();
    await page.locator("[data-open=area]").waitFor();
    await switchRun.click();
    await listed.getByText("Hernoemde_proef",{exact:true}).waitFor();
    assert.equal(await listed.count(), 1);
    await listed.click();
    await page.waitForFunction(()=>document.querySelector("#run-label").value==="Hernoemde_proef");
    assert.equal(await page.evaluate(() => S.run.run_directory), originalDirectory.replace(/Getekende_proef$/, "Hernoemde_proef"));
    assert.equal(await page.locator("#run-path").innerText(), shortPath.replace(/Getekende_proef$/, "Hernoemde_proef"));
    assert.equal(await page.evaluate(() => S.run.name),"Hernoemde_proef");
    await rename("Getekende_proef");
    await save.click();
    await page.waitForFunction(() => document.querySelector('[data-act="saverun"]').disabled);
    assert.equal(await page.locator("#run-path").innerText(), shortPath);
    assert.equal(await page.locator("#run-path").getAttribute("title"), originalDirectory);
    await page.reload();
    await name.waitFor();
    assert.equal(await name.inputValue(),"Getekende_proef");
    await switchRun.click();
    await button("Run uit andere map…").click();
    await page.locator("#run-name-error").waitFor();
    assert.match(await page.locator("#run-name-error").innerText(), /bestaat al/);
    assert.ok(await save.isDisabled());
    await switchRun.click();
    await page.locator(".stored-run:not([aria-current])").click();
    await modalButton("Doorgaan zonder bewaren").click();
    await page.waitForFunction(() => S.run.run_file && !S.importedFrom);
    assert.equal(await page.locator('#step-1 input[type="radio"], #step-1 [data-act="pickbasis"]').count(), 0);
    assert.match(await page.locator('[data-open="brand"]').innerText(), /1 eigen/);
    await page.locator('[data-open="terrain"]').click();
    assert.equal(await heightSource.inputValue(), "4");
    assert.deepEqual(await page.evaluate(() => productionOptions(S.run).extra_options.filter(option => option.flag === "ahn-version")), [
      {layer: "afwateringseenheden", flag: "ahn-version", value: "4"},
    ]);
    await overview();
    await page.locator('[data-open="area"]').click();
    assert.match(await page.locator("#body").innerText(), /Getekend gebied/);
    await overview();
    await run.click();
    await fitActions();
    await page.getByText("Geen fouten gevonden.").waitFor();
    assert.equal(await page.locator(".run-check-item").filter({hasText: "Hoogtebron"}).locator("dd").innerText(), "AHN4");
    assert.match(await page.locator("#scriptText").textContent(), /--ahn-version 4/);
    assert.match(await page.locator("#scriptText").textContent(), /--run-id Getekende_proef\b/);
    await screenshot("A2-runcontrole-460px");
    const runHeading=page.locator(".run-check .screen-heading");
    assert.equal(await runHeading.locator(".hlp").count(),0);
    await runHeading.getByRole("button",{name:"Runnen sluiten"}).press("Enter");
    await page.waitForFunction(()=>S.view==="home");
    await run.click();
    await exportRun.click();
    await modal.getByRole("heading", {name: "Runscript geëxporteerd"}).waitFor();
    await modalButton("Sluiten").click();
    await start.click();
    await modal.getByRole("heading", {name: "Run gestart"}).waitFor();
    assert.equal(await button("Runmap openen").count(), 0);
    assert.ok((await modal.innerText()).includes(await page.evaluate(() => S.run.run_directory)));
    await modalButton("Sluiten").click();
    await overview();
    const stop=page.locator("#basis-stop");
    const stoppedStep=section("Gebied en afwateringseenheden");
    await stop.getByRole("heading",{name:/onderbroken$/}).waitFor();
    assert.ok(await stop.getByText("Gestopt om 10:05, tijdens het downloaden van HyDAMO.").isVisible());
    assert.match(await stoppedStep.innerText(),/Onderbroken · Hervatten/);
    await switchRun.click();
    await page.getByText(/berekening onderbroken/).waitFor();
    await switchRun.click();
    await stop.getByRole("button",{name:"Log openen",exact:true}).click();
    for(const height of [800,720]){
      await page.setViewportSize({width:1280,height});
      const layout=await stop.evaluate(el=>{
        const bounds=selector=>el.querySelector(selector).getBoundingClientRect();
        const card=el.getBoundingClientRect(), step=el.nextElementSibling.getBoundingClientRect();
        const title=bounds("h2"), text=bounds("p"), actions=bounds(".basis-stop-actions");
        const number=el.nextElementSibling.querySelector(".no").getBoundingClientRect();
        const icon=bounds(".basis-stop-icon");
        const lines=Array.from(el.querySelectorAll("h2,p"),part=>{
          const range=document.createRange();
          range.selectNodeContents(part);
          return range.getClientRects().length;
        }).reduce((sum,n)=>sum+n,0);
        return {card:card.x, step:step.x,right:card.right,stepRight:step.right,
          title:title.x,text:text.x,actions:actions.x,icon:icon.x,number:number.x,lines};
      });
      const aligned=(a,b)=>Math.abs(a-b)<1.1;
      assert.ok(aligned(layout.card,layout.step)&&aligned(layout.right,layout.stepRight),JSON.stringify(layout));
      assert.ok(aligned(layout.title,layout.text)&&aligned(layout.title,layout.actions),JSON.stringify(layout));
      assert.ok(aligned(layout.icon,layout.number),JSON.stringify(layout));
      assert.ok(layout.lines<=4,JSON.stringify(layout));
      await screenshot("basis-onderbroken-1280x"+height);
    }
    await page.context().grantPermissions(["clipboard-read","clipboard-write"]);
    await stop.getByRole("button",{name:"Pad van het productielog kopiëren"}).click();
    await page.waitForFunction(async()=> (await navigator.clipboard.readText()).endsWith("productie.log"));
    await page.setViewportSize({width:1280,height:640});
    const resume=async action=>{
      const started=page.waitForResponse(response=>response.url().endsWith("/drainage-design-start-run"));
      await action();
      const response=await started;
      assert.equal(response.request().postDataJSON().resume_basis,true);
      assert.ok(response.ok(),JSON.stringify(await response.json()));
    };
    await resume(()=>stop.getByRole("button",{name:"Hervatten",exact:true}).click());
    await stop.getByRole("heading",{name:/onderbroken$/}).waitFor();
    await resume(()=>stoppedStep.click());
    await stoppedStep.getByText("Mislukt · Bekijk de fout").waitFor();
    assert.ok(await stop.getByText("Synthetische rekenfout",{exact:true}).isVisible());
    await stoppedStep.click();
    assert.ok(await stop.evaluate(el=>document.activeElement===el));
    assert.ok(await page.locator("#rename-run").isVisible());
    await name.click();
    assert.ok(await name.evaluate(el=>!el.readOnly));
    await name.press("Escape");
    assert.ok(await page.locator(".copy-run").isHidden());
    await screenshot("A5-mislukte-basisberekening");

    await switchRun.click();
    await button("Run uit andere map…").click();
    await button("Ander model kiezen…").waitFor();
    assert.ok(await page.evaluate(()=>!payload().run.discharge.zip && !draftRun().discharge.zip));
    const missing = page.locator('#step-1 [role="alert"]');
    assert.equal(await missing.innerText(),"De afwateringseenheden komen uit run ontbrekende-run. Die map is niet gevonden.");
    assert.ok((await missing.getAttribute("title")).endsWith("ontbrekende-run"));
    assert.ok(await button("Zelf opnieuw berekenen").isHidden());
    assert.ok(await save.isDisabled());
    await button("Ander model kiezen…").click();
    await modal.getByText("Kies run.toml van de run").waitFor();
    await screenshot("A6-oud-model-opnieuw-berekenen");
    await modalButton("Sluiten").click();
    await button("Ander model kiezen…").click();
    await section("Gebied en afwateringseenheden").getByText(/van bronrun/).waitFor();
    assert.ok(await save.isEnabled());
    assert.equal(await page.locator('[data-open="area"],[data-go="network"],[data-open="brand"],[data-open="terrain"]').count(), 0);
    assert.match(await page.locator("#maptitle").innerText(), /testgebied/i);
    await page.locator("#map [data-work]").first().waitFor({state: "attached"});
    await page.setViewportSize({width:1280, height:800});
    const firstStep=page.locator('.sh[data-step="1"]');
    assert.ok(await missing.isHidden());
    assert.equal(await firstStep.getAttribute("aria-expanded"), "false");
    await firstStep.click();
    assert.ok(await page.locator("#step-1 .model-details").isVisible());
    const cross=await firstStep.locator(".chev2 path").getAttribute("d");
    await firstStep.locator(".chev2").click();
    assert.equal(await firstStep.getAttribute("aria-expanded"), "false");
    await page.locator('.sh[data-step="2"]').click();
    assert.equal(await page.locator('.sh[data-step="2"] .chev2 path').getAttribute("d"),cross);
    await firstStep.click();
    await screenshot("A3-zelfstandig-model");
    await page.setViewportSize({width:1280, height:640});
    const checkSteps = async () => {
      const headers = page.locator("[data-step]");
      assert.equal(await headers.count(), 5);
      assert.equal(await page.locator(".sh[aria-expanded=true]").count(), 1);
      assert.ok(await headers.evaluateAll(items => items.every(item => {
        const {top, bottom} = item.getBoundingClientRect();
        return top >= 0 && bottom <= window.innerHeight;
      })));
      assert.ok(await switchRun.isVisible() && await run.isVisible());
      assert.ok(await page.locator("#run-navigation").isHidden());
      assert.equal(await page.evaluate(() => window.scrollY), 0);
    };
    await section("Waterverdeling").click();
    await checkSteps();
    await page.locator("[data-wa=add]").first().click();
    await page.locator("[data-place=inlaat]").click();
    assert.equal(await page.evaluate(() => S.placing), "inlaat");
    await page.locator('[data-step="2"]').click();
    await checkSteps();
    assert.equal(await page.evaluate(() => S.placing), null);
    assert.match(await page.locator("#maphint").innerText(), /scenario/);
    await section("Afwateringsgebieden").click();
    await checkSteps();
    assert.ok(await page.locator("#step-3A #areas-enabled").isVisible());
    await page.getByRole("checkbox", { name: "Volledige afwateringsgebieden" }).check();
    await overview();
    assert.match(await section("Afwateringsgebieden").innerText(), /alle stuwen/);
    await section("Stationaire afvoer").click();
    await checkSteps();
    await page.setViewportSize({width:1280, height});
    await page.getByRole("checkbox", {name:"Bereken Alles open"}).check();
    const currentMapScenario=page.locator("#map-scenarios [aria-pressed=true]");
    assert.equal(await currentMapScenario.getAttribute("data-map-scenario"),"alles_open");
    await page.getByRole("button",{name:"Geen",exact:true}).click();
    assert.equal(await currentMapScenario.getAttribute("data-map-scenario"),"");
    await page.getByRole("button",{name:"Alles open",exact:true}).click();
    await run.click();
    await page.getByText("Geen fouten gevonden.").waitFor();
    await fitActions();
    const areaSummary = page.locator(".run-check-item").filter({has: page.getByText("Afwateringsgebieden", {exact: true})});
    assert.ok(await areaSummary.evaluate(row => {
      const label = document.createRange();
      label.selectNodeContents(row.querySelector("dt"));
      return label.getClientRects().length===1 &&
        label.getBoundingClientRect().right < row.querySelector("dd").getBoundingClientRect().left;
    }));
    assert.equal(await page.getByLabel("Overdrachts-ZIP maken").count(),0);
    await fitActions();
    await screenshot("A1-A3-analysecontrole");
    // Ook de eerste waarschuwing telt mee en staat alleen in de details.
    const preview="**/api/drainage-design-preview";
    const water=["inlaten_dicht · 104FCW · Inlaat niet eenduidig gekoppeld aan een gerichte passage.",
      ...Array.from({length:25},(_,i)=>"Waarschuwing "+(i+2))];
    const review="**/api/drainage-design-review-model";
    let finishWarnings;
    const pendingWarnings=new Promise(resolve=>{finishWarnings=resolve;});
    await page.route(preview,route=>route.fulfill({json:{steps:"proef"}}));
    await page.route(review,async route=>{
      await pendingWarnings;
      await route.fulfill({json:{model_checks:{water}}});
    });
    await page.route(preview,route=>route.fulfill({status:400,json:{
      error:"winter.gpkg is in gebruik. Sluit het bestand in QGIS of een ander programma en kies opnieuw Controle herhalen."
    }}),{times:1});
    await page.evaluate(()=>render());
    const retry=button("Controle herhalen");
    await retry.waitFor();
    assert.ok(await start.isDisabled() && await exportRun.isDisabled());
    await retry.click();
    const warning=page.locator("#run-checks .warn summary");
    await page.getByText("Koppelingen controleren…",{exact:true}).waitFor();
    assert.ok(await start.isDisabled());
    assert.equal(await warning.count(),0);
    assert.ok(await page.getByText("Koppelingen controleren…",{exact:true}).isVisible());
    assert.equal(await page.getByText("Geen fouten gevonden.",{exact:true}).count(),0);
    finishWarnings();
    await warning.waitFor();
    assert.equal(await warning.innerText(),"26 waarschuwingen");
    assert.ok(!(await page.locator("#run-checks").innerText()).includes("104FCW"));
    assert.ok(await start.isEnabled());
    await warning.click();
    assert.equal(await page.locator("#run-checks .warn li").count(),26);
    assert.ok((await page.locator("#run-checks").innerText()).includes("104FCW"));
    await fitActions();
    await page.unroute(preview);
    await page.unroute(review);
    await page.evaluate(()=>{S.modelChecks=null;});
    // Ook bij een lange lijst ongeldige percentages blijft de herstelknop in beeld.
    await page.evaluate(()=>{
      window.originalScenarios=S.run.scenarios;
      S.run.scenarios=[...S.run.scenarios,{...scenarioRow("proef"),available:true,calc:true,load:{type:"vast",mmd:1}}];
      S.run.points=Array.from({length:13},(_,index)=>
        pt("T"+index,"P"+(index+1),"doorlaat","verdelen","%","","","",100+index,100,{proef:{v:120}}));
      render();
    });
    assert.ok(await start.isDisabled() && await exportRun.isDisabled());
    const fixWater=page.getByRole("button",{name:"Waterverdeling openen",exact:true});
    await fixWater.scrollIntoViewIfNeeded();
    assert.ok(await fixWater.isVisible());
    await screenshot("Runnen-waterverdeling-herstellen");
    await page.getByText("Nog 12 meldingen",{exact:true}).click();
    assert.ok(await page.getByText(/P13, proef: percentage/).isVisible());
    await fixWater.click();
    assert.equal(await page.evaluate(()=>S.view),"points");
    const waterStep=page.locator('[data-step="water"].sh');
    const waterNumber=waterStep.locator(".no");
    assert.equal(await waterNumber.evaluate(el=>getComputedStyle(el).backgroundColor),"rgb(243, 180, 74)");
    assert.match(await waterStep.innerText(),/13 fouten/);
    await overview();
    assert.ok(await waterNumber.evaluate(el=>el.classList.contains("warn")));
    await screenshot("Waterverdeling-oranje");
    await waterStep.click();
    await page.evaluate(()=>{
      S.run.points.forEach(point=>point.vals={});
      markWaterverdelingDirty();
    });
    await page.waitForFunction(()=>!pointReviews.get(S.run)?.pending);
    assert.ok(await waterNumber.evaluate(el=>el.classList.contains("done")),await waterStep.innerText());
    assert.equal(await page.locator(".water-checks").count(),0);
    await page.evaluate(()=>{
      rememberModelChecks({water:["winter · P1 · Twee passende passages."]},modelReviewInput());
      render();
    });
    assert.match(await waterStep.innerText(),/1 aandachtspunt/);
    assert.equal(await page.locator(".water-checks summary").innerText(),"1 waarschuwing");
    assert.equal(await page.locator(".water-checks li:visible").count(),0);
    assert.ok(await waterNumber.evaluate(el=>el.classList.contains("warn")));
    await page.evaluate(()=>{S.run.scenarios=window.originalScenarios;S.run.points=[];S.modelChecks=null;});
    await overview();
    await section("Afwateringsgebieden").click();
    assert.ok(await page.locator("#step-3A #areas-enabled").isVisible());
    assert.equal(await button("Set toevoegen").count(),0);
    await page.locator("[data-set-source][value=puntenbestand]").check();
    // Opslaan op het controlescherm mag Annuleren niet blokkeren bij een invoerfout.
    await run.click();
    const cancelReview=actions.getByRole("button",{name:"Annuleren",exact:true});
    const fixInput=page.locator("#run-checks .bad button").first();
    await fixInput.waitFor();
    assert.equal(await fixInput.textContent(),"Afwateringsgebieden openen");
    await page.keyboard.press("Escape");
    await page.waitForFunction(()=>S.view==="home");
    assert.ok(await save.isEnabled());
    await run.click();
    await fixInput.waitFor();
    await save.click();
    await page.waitForFunction(()=>!S.saving && !!S.run.run_file && S.view==="script");
    assert.ok(await start.isDisabled() && await exportRun.isDisabled());
    assert.ok(await cancelReview.isEnabled(),"Annuleren blijft beschikbaar na opslaan bij een invoerfout");
    await cancelReview.click();
    await page.waitForFunction(()=>S.view==="home");
    await run.click();
    await fixInput.click();
    assert.ok(await page.locator("[data-set-source][value=puntenbestand]").isChecked());
    await button("Kies bestand…").click();
    await page.getByText(/Doelen buiten het model.gpkg/).first().waitFor();
    await page.locator("#maphint").filter({hasText:"1 afwateringsdoel"}).waitFor();
    await page.locator("#map .map-area-goal").waitFor();
    await screenshot("A1-doelen-op-de-kaart");
    await overview();
    await section("Gebied en afwateringseenheden").click();
    await page.evaluate(()=>{S.run.basisError="Verplaatste basis";render();});
    await button("Ander model kiezen…").click();
    await section("Gebied en afwateringseenheden").getByText(/van bronrun/).waitFor();
    await firstStep.click();
    await page.getByText(/Ander model.gpkg/).waitFor();
    await section("Afwateringsgebieden").click();
    await page.getByText(/1 van 1 doelen zonder eenduidige koppeling/).waitFor();
    await screenshot("A3-doelen-opnieuw-gecontroleerd");
    await section("Gebied en afwateringseenheden").click();
    await page.evaluate(()=>{S.run.basisError="Verplaatste basis";render();});
    await button("Model loskoppelen…").click();
    await modalButton("Doorgaan met een nieuwe run").click();
    await page.locator("[data-open=area]").waitFor();
    assert.ok(await save.isDisabled() && await run.isDisabled());
    assert.equal(await page.evaluate(() => S.run.status), "gewijzigd");
    assert.match(await page.evaluate(() => upstreamSummary(S.run)), /Doelen buiten het model/);
    await screenshot("A3-A5-gewijzigde-basis");
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

checkWorkspace().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
