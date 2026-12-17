const assert=require("node:assert/strict");
const fs=require("node:fs/promises");
const path=require("node:path");
const {launchOfflineEdge}=require("./offline_edge.cjs");

async function checkPointLayout(page, screenshotDirectory){
  const water=page.locator("#step-water");
  const file=water.locator("[data-wa=file]");
  const add=water.locator("[data-wa=add]");
  const list=water.locator("#distribution-list");
  const tabs=water.locator(".ttabs");
  const tablebar=water.locator(".tbox");
  const bounds=selector=>water.locator(selector).boundingBox();
  const saved=await page.evaluate(()=>{
    const state={groups:S.run.groups,points:S.run.points};
    if(!S.run.groups.length){
      const {x,y}=S.run.points[0];
      S.run.groups=[{id:"layout",name:"Grote Pand",x,y,spot:true,ins:[],outs:[],rules:{},pos:{},skip:{}}];
    }
    render();
    return state;
  });
  await page.waitForFunction(()=>pointReviews.get(S.run)?.pending===false);
  assert.equal(await page.evaluate(()=>pointReviews.get(S.run).error),undefined);
  assert.equal(await tabs.locator("[data-wa=file],[data-wa=add]").count(),2);
  assert.equal(await water.locator("[data-wq]").getAttribute("placeholder"),"Zoek op code");
  const pick=water.locator("[data-wsel]").first();
  const timing=await page.evaluate(async()=>{
    const click=async selector=>{
      const start=performance.now();
      document.querySelector(selector).click();
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return performance.now()-start;
    };
    return {
      select:await click("#step-water [data-wsel]"),
      groups:await click("#step-water [data-wtab=vr]"),
      points:await click("#step-water [data-wtab=pt]"),
    };
  });
  assert.ok(Object.values(timing).every(ms=>ms<1000),JSON.stringify(timing));
  assert.ok(await pick.isChecked());
  const tabRow=await tabs.boundingBox(), notice=await bounds("[data-point-notice]");
  const bar=await tablebar.boundingBox(), table=await list.boundingBox();
  assert.ok(notice.height>0 && tabRow.y+tabRow.height<=notice.y+1);
  assert.ok(notice.y+notice.height<=bar.y+1);
  assert.ok(Math.abs((bar.y+bar.height)-table.y)<=1);
  assert.ok(await tablebar.locator(".selbar").isVisible());
  if(screenshotDirectory){
    await fs.mkdir(screenshotDirectory,{recursive:true});
    await page.screenshot({path:path.join(screenshotDirectory,"variant-b-puntenlijst.png"),animations:"disabled"});
    await fs.writeFile(path.join(screenshotDirectory,"variant-b-tijden.json"),JSON.stringify(timing));
  }
  await water.locator("[data-wa=edit]").click();
  assert.ok(await tablebar.locator(".wcalc").isVisible());
  assert.ok((await list.boundingBox()).height>40);
  await water.locator("[data-wa=edit]").click();
  await tabs.locator("[data-wtab=vr]").click();
  assert.ok(await tabs.locator("[data-wa=newvr]").isVisible());
  assert.ok(await water.locator(".vrintro").isVisible());
  await tabs.locator("[data-wtab=pt]").click();
  await water.locator("[data-wa=clearsel]").click();

  const checkMenu=async()=>{
    await add.click();
    const menu=water.locator(".point-add-menu");
    const trigger=await add.boundingBox(), box=await menu.boundingBox();
    assert.ok(box.y>=trigger.y+trigger.height-1);
    assert.ok(Math.abs(box.x+box.width-trigger.x-trigger.width)<=1);
    assert.ok(box.x>=0);
    await add.click();
  };
  await page.setViewportSize({width:680,height:640});
  const pane=await page.locator("#panel").boundingBox();
  assert.ok(pane.width<520,JSON.stringify(pane));
  assert.ok((await file.boundingBox()).x>=pane.x);
  await checkMenu();
  await page.evaluate(()=>{
    S.run.points=[];
    S.run.groups=[];
    render();
  });
  assert.equal(await water.locator(".emptyc .big1").count(),2);
  assert.equal(await tabs.count(),0);
  await checkMenu();
  await page.setViewportSize({width:1280,height:640});
  await page.evaluate(({groups,points})=>{
    S.run.points=points;
    S.run.groups=groups;
    render();
  },saved);
  console.log("Puntenlijst (ms)",JSON.stringify(timing));
}

async function assertLegendCounts(page){
  const counts=await page.evaluate(()=>{
    const markers={};
    for(const icon of document.querySelectorAll("#overlay [data-pt] .rule-symbol")){
      const key=icon.getAttribute("href").slice("#rule-".length);
      markers[key]=(markers[key]||0)+1;
    }
    const legend=Object.fromEntries(Array.from(document.querySelectorAll("#map-rule-legend:not([hidden]) [data-legend-rule]"),row=>[
      row.dataset.legendRule,Number(row.querySelector(".map-rule-count").textContent.replaceAll(".","")),
    ]));
    return {markers,legend};
  });
  assert.deepEqual(counts.legend,counts.markers);
}

async function checkIntakeIcons(page, screenshotDirectory, checkFixedInput){
  const scenario=code=>page.locator('[data-map-scenario="'+code+'"]');
  const original=await page.locator("#map-scenarios [aria-pressed=true]").getAttribute("data-map-scenario");
  const filter=page.locator("[data-wfilter]");
  const timings=await page.evaluate(async()=>{
    const choose=async(selector,value)=>{
      const start=performance.now(),control=document.querySelector(selector);
      if(control instanceof HTMLButtonElement)control.click();
      else{
        control.value=value;
        control.dispatchEvent(new Event("change",{bubbles:true}));
      }
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return performance.now()-start;
    };
    return {
      filter:await choose("[data-wfilter]","inlaat"),
      zomer:await choose('[data-map-scenario="zomer"]'),
      winter:await choose('[data-map-scenario="winter"]'),
    };
  });
  assert.ok(Object.values(timings).every(ms=>ms<1000),JSON.stringify(timings));
  const codes=await page.evaluate(()=>{
    const visible=new Set(Array.from(document.querySelectorAll("#distribution-list [data-sel]"),row=>row.dataset.sel));
    return {
      table:visible.size,
      wrong:Array.from(document.querySelectorAll("#overlay [data-pt]")).filter(marker=>
        marker.classList.contains("outside-rule")===visible.has(marker.dataset.pt)).map(marker=>marker.dataset.pt),
    };
  });
  assert.ok(codes.table>0);
  assert.deepEqual(codes.wrong,[]);
  const row=page.locator('tr[data-sel]').filter({has:page.locator('[data-wsel="108JCD"]')});
  const view=await page.evaluate(()=>({center:M.c,zoom:M.z}));
  if(checkFixedInput){
    await page.evaluate(()=>{
      const point=pointWithCode("108JCD");
      M.c=sch2ll(point.x,point.y);
      M.z=13;
      selectPoints([point.code]);
    });
  }
  for(const code of ["zomer","winter"]){
    await scenario(code).click();
    assert.deepEqual(await scenario(code).evaluate(button=>{
      const label=button.querySelector(".map-scenario-label");
      return [getComputedStyle(button).backgroundColor,getComputedStyle(label).webkitTextFillColor];
    }),["rgb(27, 61, 88)","rgb(255, 255, 255)"]);
    await assertLegendCounts(page);
    assert.deepEqual(await page.locator("th.map-scenario-column button").evaluateAll(
      items=>items.map(element=>element.dataset.wsort)),[code,code+"_r"]);
    if(checkFixedInput){
      const pointId=await row.getAttribute("data-sel");
      const rule=code==="zomer"?"#rule-altijd":"#rule-open";
      assert.equal(await row.locator('[data-check-rule='+code+'] .point-rule-icon use').getAttribute("href"),rule);
      assert.equal(await page.locator('#overlay [data-pt="'+pointId+'"] .rule-symbol').getAttribute("href"),rule);
      assert.equal(await page.getByText("Alleen inlaten",{exact:true}).count(),1);
      await row.scrollIntoViewIfNeeded();
      if(screenshotDirectory){
        await fs.mkdir(screenshotDirectory,{recursive:true});
        await page.screenshot({path:path.join(screenshotDirectory,"alleen-inlaten-"+code+".png"),animations:"disabled"});
      }
    }
  }
  if(checkFixedInput){
    assert.equal(await page.locator("#rule-altijd circle").getAttribute("fill"),"#ffea00");
    if(screenshotDirectory){
      await fs.writeFile(path.join(screenshotDirectory,"inlaten-tijden.json"),JSON.stringify(timings));
    }
  }
  await filter.selectOption("");
  assert.equal(await page.locator("#overlay [data-pt].outside-rule").count(),0);
  await scenario(original).click();
  if(checkFixedInput){
    await page.evaluate(({center,zoom})=>{
      M.c=center;
      M.z=zoom;
      selectPoints([]);
    },view);
  }
}

async function main(){
  const browser=await launchOfflineEdge();
  const dir=process.env.RUNMAKER_SCREENSHOTS;
  const data=JSON.parse(await fs.readFile(process.argv[4],"utf8"));
  try{
    const page=await browser.newPage({viewport:{width:1280,height:640}});
    const errors=[];
    page.on("pageerror",error=>errors.push(String(error)));
    page.setDefaultTimeout(7500);
    const tile=Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNgYAAAAAMAASsJTYQAAAAASUVORK5CYII=","base64");
    await page.route("**/tiles/**",route=>route.fulfill({contentType:"image/png",body:tile}));
    await page.goto(process.argv[3]);
    await page.getByRole("heading",{name:"Runs",exact:true}).waitFor();
    const shot=async label=>{
      const size=await page.evaluate(()=>Object.fromEntries(["body","panel","step-water","distribution-list"].map(id=>{
        const el=$(id);return [id,[el.clientWidth,el.scrollWidth,el.clientHeight,el.scrollHeight]];
      })));
      if(dir){
        await fs.mkdir(dir,{recursive:true});
        await page.screenshot({path:path.join(dir,label+".png"),animations:"disabled"});
        await fs.writeFile(path.join(dir,label+".json"),JSON.stringify(size));
      }
      assert.equal(await page.evaluate(()=>window.scrollY),0);
      assert.equal(size.body[2],size.body[3],label+" schuift door");
      assert.equal(size["distribution-list"][0],size["distribution-list"][1],label+" is te breed");
    };
    const settle=async()=>{
      await page.waitForFunction(()=>pointReviews.get(S.run)?.pending===false);
      assert.equal(await page.evaluate(()=>pointReviews.get(S.run).error),undefined);
    };
    await page.evaluate(async data=>{
      const network=await command("network",{path:data.basis,standalone:true,sha256:data.basis_sha256});
      applyNetwork(readNetwork(network));
      const r=S.run={...freshRun("new"),...data,status:"voltooid",name:"proef"};
      $("stored-runs").hidden=true;
      if(!data.points){
        const [x,y]=LINES[0].einde;
        r.scenarios=["winter","zomer"].map(code=>({...scenarioRow(code),available:true,calc:true,load:{type:"vast",mmd:1}}));
        const point=(code,kind,functie,vals,dx=0)=>pt(code,code,kind,functie,"m3/s","","","",x+dx,y,vals);
        r.points=[
          point("A","inlaat","inlaten",{zomer:{v:1.5}}),
          point("B","inlaat","inlaten",{zomer:{v:1}},3),
          point("C","doorlaat","verdelen",{zomer:{v:null,status:"te beoordelen"}},4),
          {...point("D","doorlaat","verdelen",{zomer:{v:1}},5),uit:true},
          point("E","inlaat","externe aanvoer",{zomer:{v:0.2}},6),
          point("F","doorlaat","aanvullen",{zomer:{v:1.2},winter:{v:0.5}},7)
        ];
        r.points[2].aansl="te beoordelen";
        r.points[5].van="d";r.points[5].naar="e";
        S.analysisProgress={status:"voltooid",opgeplust:{zomer:{F:{target:1.2,upstream:0.4,extra:0.8}},winter:{F:{target:0.5,upstream:0.7,extra:0}}}};
        M.c=sch2ll(x,y);M.z=15;
      }else{
        const focus=r.points.find(p=>p.code==="275ZKS")||r.points[0];
        M.c=sch2ll(focus.x,focus.y);M.z=14;
      }
      migrateSupplyPoints(r);
      rememberRunSetup();
      S.mapScen="winter";
      $("lyPts").checked=true;
      go("points");
    },data);
    await settle();
    await checkPointLayout(page,dir);
    await settle();
    await checkIntakeIcons(page,dir,Boolean(process.env.WATERLAGEN_CONTROLE_INVOER));
    for(const n of [1,26]){
      await page.evaluate(n=>{
        const messages=["inlaten_dicht · 104FCW · Inlaat niet eenduidig gekoppeld aan een gerichte passage.",
          ...Array.from({length:n-1},(_,i)=>"Punt "+i)];
        document.body.insertAdjacentHTML("beforeend",reviewIssue({target:"points",messages},"warn"));
      },n);
      const review=page.locator("body > .review-issue");
      assert.equal(await review.locator("summary").innerText(),n===1?"1 waarschuwing":"26 waarschuwingen");
      assert.equal(await review.locator("li:visible").count(),0);
      assert.ok(!(await review.innerText()).includes("104FCW"));
      await review.locator("summary").click();
      assert.equal(await review.locator("li:visible").count(),n);
      assert.match(await review.innerText(),/104FCW/);
      await review.evaluate(el=>el.remove());
    }
    for(const code of ["regel","sluitroute","winter_regel"]){
      assert.ok(await page.evaluate(name=>scenarioNameError(name),code), code);
    }
    const savedProgress=await page.evaluate(()=>{
      const previous=S.analysisProgress;
      const vervangingen={
        "afwateringsgebieden/eigen-naam.gpkg":{analyse:"bovenstrooms",scenario:"winter"},
        "afwateringsgebieden/tweede.gpkg":{analyse:"bovenstrooms",scenario:"zomer"},
        "stationaire_afvoer/a.gpkg":{analyse:"afvoerkaart",scenario:"alles_open"},
        "afwateringsdeelgebieden/controle.gpkg":{analyse:"afwateringsdeelgebieden",scenario:""},
        "afwateringsdeelgebieden/gebieden.gpkg":{analyse:"afwateringsdeelgebieden",scenario:""}
      };
      S.analysisProgress={status:"gewijzigd",vervangingen,bijwerken:[...Object.keys(vervangingen),"overig/test.gpkg"]};
      showRunWarnings(S.run);
      return previous;
    });
    assert.equal(await page.locator(".previous-analysis").count(),0);
    await page.evaluate(()=>go("script"));
    const info=page.locator("#run-replacements");
    assert.deepEqual(await info.locator(":scope > ul > li").allTextContents(),[
      "Afwateringsdeelgebieden","Afwateringsgebieden — Winter, Zomer",
      "Stationaire afvoer — Alles open","Overig — test.gpkg"]);
    assert.equal(await info.locator(".warn,.previous-analysis").count(),0);
    const details=info.locator("details");
    assert.equal(await details.locator("li:visible").count(),0);
    assert.equal(await details.locator("summary").innerText(),"6 bestanden");
    await details.locator("summary").click();
    assert.equal(await details.locator("li:visible").count(),6);
    await page.evaluate(()=>{S.analysisProgress.bijwerken=[];showReplacements(S.run);});
    assert.ok(await info.isHidden());
    await page.evaluate(value=>{S.analysisProgress=value;go("points");},savedProgress);
    const previous=await page.evaluate(()=>({c:M.c,z:M.z}));
    const coverage=await page.evaluate(()=>{
      const previousArea=AREA,wasFitted=M.fitted;
      AREA="M0,0 L20,0 L20,20 L0,20 Z";
      M.fitted=false;
      drawMap();
      const result={fit:M.fitted,outline:!!document.querySelector("#ov .area-preview")};
      AREA=previousArea;
      M.fitted=wasFitted;
      return result;
    });
    assert.deepEqual(coverage,{fit:true,outline:false});
    for(const [bg,level] of [["osm",19],["luchtfoto",21]]){
      const zoom=await page.evaluate(()=>{
        const at=[M.w/3,M.h/3],before=ps(...at);
        zoomAt(30,...at);
        const after=ps(...at);
        return {level:M.z,bg:M.bg,offset:Math.hypot(after[0]-before[0],after[1]-before[1]),
          tiles:Array.from($("tiles").children,i=>Number(i.dataset.tile.split("/")[2]))};
      });
      assert.equal(zoom.bg,bg);
      assert.equal(zoom.level,level+2);
      assert.ok(zoom.offset<1e-6);
      assert.ok(zoom.tiles.length&&zoom.tiles.every(z=>z===level));
      await page.locator("#map-background").click();
    }
    await page.evaluate(view=>{M.c=view.c;M.z=view.z;drawMap();},previous);
    const row=code=>page.locator('tr[data-sel]').filter({has:page.locator('[data-wsel="'+code+'"]')});
    const status=code=>row(code).locator(".point-status");
    if(data.points){
      await page.locator('[data-map-scenario="zomer"]').click();
      for(const [width,height] of [[1280,640],[1920,1080]]){
        await page.setViewportSize({width,height});
        await page.evaluate(()=>{M.c=[5.62,51.58];M.z=10;drawMap();});
        await shot("Symbolen-overzicht-"+width);
        assert.equal(await page.locator(".overview-label:visible").count(),0);
        const markers=page.locator("use.rule-symbol");
        const overview=await markers.evaluateAll(items=>items.map(el=>Number(el.getAttribute("width"))));
        assert.ok(overview.length && Math.min(...overview)>=16);
        await page.evaluate(()=>{
          const point=S.run.points.find(p=>mapRule(p,"zomer")==="altijd")||S.run.points[0];
          M.c=sch2ll(point.x,point.y);M.z=15;drawMap();
        });
        await shot("Symbolen-detail-"+width);
        assert.ok(await markers.evaluateAll(items=>items.every(el=>Number(el.getAttribute("width"))>16)));
      }
      await page.setViewportSize({width:1280,height:640});
      await page.locator('[data-map-scenario="winter"]').click();
      await page.evaluate(view=>{M.c=view.c;M.z=view.z;drawMap();},previous);
      const report=await page.evaluate(()=>Array.from(document.querySelectorAll("tr[data-sel]"),row=>{
        const code=row.querySelector("[data-wsel]").dataset.wsel;
        const issues=Array.from(row.querySelectorAll("td[data-check-rule]"))
          .filter(cell=>cell.querySelector(".rule-problem[title]")&&cell.textContent.includes("⚠"))
          .map(cell=>cell.dataset.checkRule);
        const statusCell=row.querySelector(".point-status");
        const status=statusCell.querySelector("button,span").textContent;
        if(statusCell.querySelector(".rule-problem[title]"))issues.push("inlaten_dicht");
        return {code,status,selectable:!!statusCell.querySelector("button"),reason:statusCell.querySelector("button,span").title,
          attention:!!statusCell.querySelector(".status-pick,.status-blocked")||!!issues.length,
          note:!!row.querySelector(".source-note[title]"),issues};
      }));
      if(dir){
        await fs.mkdir(dir,{recursive:true});
        await fs.writeFile(path.join(dir,"controle-tabel.json"),JSON.stringify(report));
      }
      await shot("Waterverdeling-Aa-en-Maas");
      assert.deepEqual(await page.evaluate(()=>waterReviewErrors(S.run)),[]);
      for(const point of report.filter(p=>p.issues.length)){
        for(const code of point.issues){
          if(code==="inlaten_dicht")continue;
          const cell=row(point.code).locator('td[data-check-rule="'+code+'"] .rule-problem');
          assert.ok(await cell.getAttribute("title"));
        }
      }
      await page.locator("[data-toggle-review]").click();
      assert.deepEqual((await page.locator("tr[data-sel] [data-wsel]").evaluateAll(
        cells=>cells.map(c=>c.dataset.wsel))).sort(),report.filter(p=>p.attention).map(p=>p.code).sort());
      await shot("Waterverdeling-aandacht");
      await page.locator("[data-wa=edit]").click();
      await shot("Waterverdeling-bewerken");
      await page.locator("[data-wa=edit]").click();
      await page.locator(".status-pick").filter({hasText:"kies waterloop"}).first().click();
      assert.ok(await page.locator("#drawbar .passage-help").isVisible());
      await shot("Waterverdeling-koppelen");
      const click=await page.evaluate(()=>{
        const bounds=$("map").getBoundingClientRect();
        for(const line of document.querySelectorAll("path[data-choice]")){
          for(let d=0;d<line.getTotalLength();d+=5){
            const pt=line.getPointAtLength(d),x=bounds.x+pt.x,y=bounds.y+pt.y;
            if(document.elementFromPoint(x,y)!==line)continue;
            const segment=LINES.find(l=>String(l.key)===line.dataset.choice).segment;
            const options=passageOptions(S.run.points.find(p=>p.id===S.selected))
              .filter(pair=>pair.source===segment||pair.target===segment);
            if(options.length===1)return [x,y,options[0].source,options[0].target];
          }
        }
      });
      assert.ok(click,"geen oranje lijn bereikbaar");
      await page.mouse.click(click[0],click[1]);
      await settle();
      // Een geldige kaartkeuze kan een afzonderlijk probleem met de verdeling onthullen.
      const linked=await page.evaluate(()=>{
        const p=S.run.points.find(p=>p.id===S.selected);
        const issues=Object.values(pointReviews.get(S.run).results).filter(rows=>rows[p.code]?.issue);
        return {code:p.code,passage:p.passage,status:pointState(p).status,hasIssue:issues.length>0};
      });
      assert.deepEqual(linked.passage,click.slice(2));
      assert.equal(linked.status,linked.hasIssue?"regelprobleem":"telt mee");
      if(linked.hasIssue)assert.ok(await row(linked.code).locator(".rule-problem").count()>0);
      const groupPoints=await page.evaluate(()=>S.run.points.filter(point=>
        point.aansl==="begin"&&S.run.groups.some(g=>g.outs.includes(point.code))
        &&pointState(point).scenario==="inlaten_dicht"&&pointState(point).status==="geen waterloop"
      ).map(p=>p.code));
      for(const code of groupPoints){
        const result=await page.evaluate(code=>{
          const p=pointWithCode(code);
          const original=[p.van,p.naar,p.aansl];
          const line=LINES.find(l=>l.source===(p.naar||p.van));
          if(!line)return null;
          choosePassage(p,line);
          return {original,after:[p.van,p.naar,p.aansl],route:p.sluitroute,expected:line.source};
        },code);
        if(!result)continue;
        assert.deepEqual(result.after,result.original);
        assert.equal(result.route.naar,result.expected);
        await settle();
      }
      assert.equal(report.length,data.points.length);
      assert.ok(report.filter(p=>p.attention).length>0);
      assert.deepEqual(errors,[]);
      return;
    }
    await shot("Waterverdeling-regels");
    const selector=code=>page.locator('[data-map-scenario="'+code+'"]');
    assert.equal(await selector("winter").getAttribute("aria-pressed"),"true");
    assert.equal(await page.evaluate(()=>{
      const previous=S.mapScen;
      S.mapScen=null;
      const fallback=pointMapScenario();
      S.mapScen=previous;
      return fallback;
    }),"zomer");
    await page.evaluate(()=>{
      S.run.scenarios.find(s=>s.code==="zomer").available=false;
      render();
    });
    assert.ok(await page.evaluate(()=>!availableScenarios(S.run).some(s=>s.code==="zomer")));
    await selector("zomer").click();
    assert.equal(await selector("zomer").getAttribute("aria-pressed"),"true");
    assert.equal(await page.locator(".map-layers").getAttribute("open"),null);
    await assertLegendCounts(page);
    await page.evaluate(()=>{S.run.scenarios.find(s=>s.code==="zomer").available=true;render();});
    const symbol=code=>page.locator('[data-pt="'+code+'"] use.rule-symbol');
    assert.equal(await symbol("A").getAttribute("href"),"#rule-debiet");
    const cup=page.locator("#rule-debiet path");
    assert.equal(await cup.count(),1);
    assert.equal(await cup.getAttribute("d"),"M6 6L7.5 19H16.5L18 6");
    assert.equal(await cup.getAttribute("stroke"),"white");
    assert.equal(await cup.getAttribute("fill"),"none");
    assert.equal(await page.locator("#rule-debiet circle").getAttribute("fill"),"#1f6fb2");
    assert.equal(await symbol("C").getAttribute("href"),"#rule-open");
    assert.equal(await symbol("D").count(),0);
    assert.equal(await symbol("E").getAttribute("href"),"#rule-extern");
    assert.equal(await symbol("F").getAttribute("href"),"#rule-altijd");
    for(const key of ["extern","altijd"]){
      assert.equal(await page.locator("#rule-"+key+" circle").getAttribute("fill"),"#ffea00");
    }
    assert.deepEqual(await page.evaluate(()=>[
      mapRule({...S.run.points[0],vals:{zomer:{v:0}}},"zomer"),
      mapRule({...S.run.points[0],vals:{zomer:{v:30,eenheid:"%"}}},"zomer"),
      mapRule({...S.run.points[0],vals:{zomer:{v:2,functie:"begrenzen"}}},"zomer"),
    ]),["dicht","pct","max"]);
    assert.equal(await page.locator("#work-S-in rect").count(),1);
    assert.equal(await page.locator("#work-S rect").count(),1);
    assert.equal(await selector("").count(),0);
    await page.locator(".map-layers summary").click();
    await page.locator("#lyPts").uncheck();
    assert.equal(await page.locator("#overlay use.rule-symbol").count(),0);
    assert.ok(await page.locator("#map-rule-legend").isHidden());
    await page.locator("#lyPts").check();
    await selector("winter").click();
    await assertLegendCounts(page);
    assert.equal(await status("A").innerText(),"kies waterloop");
    assert.equal(await status("B").innerText(),"geen waterloop");
    assert.equal(await status("C").innerText(),"telt mee");
    assert.equal(await status("D").innerText(),"uit");
    assert.equal(await status("E").innerText(),"geen waterloop");
    assert.match(await status("E").locator("button").getAttribute("title"),/Geen waterloop binnen .* m voor deze lozing/);
    const emptyLozing=row("E").locator('[data-check-rule=winter]');
    assert.equal(await emptyLozing.innerText(),"open");
    assert.equal(await emptyLozing.locator(".point-rule-icon use").getAttribute("href"),"#rule-open");
    assert.match(await row("C").locator(".source-note").getAttribute("title"),/Dit telt niet als fout/);
    assert.match(await row("C").innerText(),/open/);
    assert.equal(await row("E").locator(".rule-problem").count(),0);
    assert.ok(await page.locator(".review-ring").count()>=2);
    assert.equal(await page.locator("rect.lozing").count(),0,"Een lozing met een regelsymbool krijgt geen dubbele ruit");
    assert.match(await row("F").innerText(),/altijd · 0,8 opgeplust/);
    assert.match(await row("F").locator(".topup.warn").getAttribute("title"),/meer dan 0,5/);
    assert.match(await page.locator(".tfoot").innerText(),/altijd = tekort/);
    assert.match(await page.locator('[data-step="water"].sh').innerText(),/3 vragen aandacht/);
    await page.locator("[data-toggle-review]").click();
    assert.equal(await page.locator("[data-sel]").count(),3);
    await page.getByRole("button",{name:"Alles tonen",exact:true}).click();
    await page.locator("[data-wfilter]").selectOption("lozing");
    assert.equal(await page.locator("[data-sel]").count(),1);
    await page.locator("[data-wfilter]").selectOption("");
    await status("E").locator("button").click();
    await page.evaluate(()=>choosePassage(pointWithCode("E"),LINES.find(line=>line.source==="c")));
    await settle();
    assert.equal(await status("E").innerText(),"telt mee");
    await status("B").locator("button").click();
    assert.equal(await page.evaluate(()=>pickText()[1]),"klik op de goede waterloop");
    await page.locator('[data-act="pickcancel"]').click();
    assert.equal(await page.evaluate(()=>S.pickWl),null);
    await status("B").locator("button").click();
    await page.evaluate(()=>choosePassage(pointWithCode("B"),LINES.find(line=>line.source==="e")));
    await settle();
    assert.equal(await page.evaluate(()=>pointWithCode("B").naar),"e");
    await page.evaluate(()=>{changeSelector(pointWithCode("B"),"naar","");render();});
    await settle();
    await status("A").locator("button").click();
    assert.equal(await page.evaluate(()=>pickText()[1]),"klik op een oranje lijn");
    assert.match(await page.locator("#drawbar .passage-help").innerText(),/Bij A/);
    await page.evaluate(()=>{
      const point=pointWithCode("A");
      const edge=passageOptions(point).find(pair=>pair.van==="a");
      choosePassage(point,LINES.find(line=>line.segment===edge.source));
    });
    await settle();
    assert.equal(await status("A").innerText(),"telt mee");
    await page.locator("[data-wa=edit]").click();
    const types=row("E").locator("[data-wf=t]");
    assert.deepEqual(await row("E").locator('[data-wf=r]').first().locator("option").allTextContents(),["m³/s erbij","dicht"]);
    await types.selectOption("doorlaat");
    await settle();
    assert.equal(await page.evaluate(()=>pointRule(pointWithCode("E"),"zomer")),"");
    const control=row("B").locator("[data-wf=st]");
    assert.deepEqual(await control.locator("option").allTextContents(),["aan","uit"]);
    assert.equal(await control.getAttribute("title"),"Telt nog niet mee: geen waterloop");
    await control.selectOption("uit");
    await settle();
    await row("A").locator('[data-wf=v][data-k=zomer]').fill("2");
    await row("A").locator('[data-wf=v][data-k=zomer]').press("Enter");
    await settle();
    assert.equal(await page.evaluate(()=>pointWithCode("A").van),"a");
    await page.locator("[data-wa=add]").click();
    await page.locator('[data-place=lozing]').click();
    assert.equal(await page.evaluate(()=>S.placing),"lozing");
    await page.locator('[data-act="pickcancel"]').click();
    await page.evaluate(()=>{
      const point=pointWithCode("A");
      pointReviews.get(S.run).results.inlaten_dicht.A={status:"telt mee",issue:"Tegenstrijdige klassen bij dezelfde doorgang."};
      updateWaterStatus();
    });
    assert.match(await status("A").locator(".rule-problem").getAttribute("title"),/Inlaten dicht.*Tegenstrijdige/);
    await page.evaluate(()=>{
      const results=pointReviews.get(S.run).results;
      results.zomer.A=results.inlaten_dicht.A;
      updateWaterStatus();
    });
    await page.locator("[data-wa=edit]").click();
    const text=await status("A").locator("span").getAttribute("title");
    assert.equal(text.split("Tegenstrijdige").length,2);
    assert.match(text,/Zomer/i);
    assert.match(text,/Inlaten dicht/);
    await page.evaluate(()=>{
      const results=pointReviews.get(S.run).results;
      delete results.inlaten_dicht.A;
      delete results.zomer.A;
      updateWaterStatus();
    });
    assert.equal(await status("A").innerText(),"telt mee");
    const before=await page.evaluate(()=>S.run.points.length);
    await page.locator("[data-wa=add]").click();
    await page.locator("[data-place=lozing]").click();
    const [x,y]=await page.evaluate(()=>{
      const {begin,einde}=LINES[0];
      M.z=23;
      M.c=sch2ll((begin[0]+einde[0])/2,(begin[1]+einde[1])/2);
      drawMap();
      const bounds=$("map").getBoundingClientRect();
      return [bounds.x+bounds.width/2,bounds.y+bounds.height/2];
    });
    await page.mouse.click(x,y);
    await settle();
    assert.equal(await page.evaluate(()=>S.run.points.length),before+1);
    assert.deepEqual(await page.evaluate(()=>{
      const p=S.run.points.at(-1);
      return [p.klass,p.functie,p.eenheid];
    }),["lozing","externe aanvoer","m3/s"]);
    const newPoint=await page.evaluate(()=>S.run.points.at(-1).id);
    assert.equal(await symbol(newPoint).getAttribute("href"),"#rule-open");
    assert.equal(await page.locator('[data-pt="'+newPoint+'"] rect.lozing').count(),0);
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
