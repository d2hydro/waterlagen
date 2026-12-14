// Waterverdeling: puntenlijst, puntdetails en gedeelde regeleditor.
const pointLocationOpen = new WeakSet();
function placementLabel() {
  return `<span class="placement-label" id="placement-title"><svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M19 9c0 5-7 12-7 12S5 14 5 9a7 7 0 1 1 14 0Z"/><circle cx="12" cy="9" r="2.2"/></svg>Plaatsen op de kaart</span>`;
}

V.points = () => {
  const r = S.run;
  const canSaveAs = Boolean(r.source || r.points.length || r.groups.length || ruleScenarios(r).length);
  const file = r.source?.split(/[\\/]/).pop() || "Nog niet opgeslagen";
  $("body").innerHTML = `<section class="point-screen distribution-screen">
    ${screenHeader("points","Waterverdeling",{back:"home",badge:wvChip(r)})}
    <div class="point-files">
      <div class="point-filename" id="distribution-file" ${r.source ? `title="${esc(r.source)}"` : ""}>${canSaveAs ? esc(file) : "Voeg invoer toe om op te slaan."}</div>
      <div class="point-file-actions">
        <button type="button" class="btn${r.source ? "" : " primary"}" data-act="pickwv" title="Kies een Shapefile (.shp), FileGDB (.gdb) of GeoPackage (.gpkg)">${r.source ? "Ander bestand openen…" : "Bestand openen…"}</button>
        <button type="button" class="btn" data-act="savewvas" ${canSaveAs ? "" : 'disabled aria-describedby="distribution-file"'}>Opslaan als…</button>
      </div>
    </div>
    <div class="point-toolbar" role="group" aria-labelledby="placement-title">
      ${placementLabel()}<div class="placement-actions">
      ${Object.entries(KLASS).map(([kind, label]) => `<button type="button" class="btn" data-place="${kind}" aria-pressed="${S.placing === kind}">＋ ${label}</button>`).join("")}
    </div>
    </div>
    <div class="distribution-filters">
      <input id="distribution-search" type="search" aria-label="Zoek op naam of code" placeholder="Zoek op naam of code…" value="${esc(S.listQuery || "")}">
      <select id="distribution-type" aria-label="Filter op type">
        <option value="">Alle typen</option>
        ${Object.entries(KLASS).map(([kind, label]) => `<option value="${kind}" ${S.listType === kind ? "selected" : ""}>${label}</option>`).join("")}
      </select>
      <label class="review-filter"><input type="checkbox" id="distribution-review" ${S.listReview ? "checked" : ""}> Te beoordelen</label>
      <output id="distribution-count" aria-live="polite"></output>
    </div>
    <div id="distribution-list" class="distribution-table" style="--distribution-scenarios:${ruleScenarios(r).length}" tabindex="0" role="region" aria-label="Inlaten, doorlaten en uitlaten"></div>
    ${r.points.find(point => point.id === S.selected) ?
      listPointSettings(r.points.find(point => point.id === S.selected)) : ""}
    <section class="distribution-groups" aria-labelledby="distribution-groups-title">
      <div class="distribution-group-header">
        <h3 id="distribution-groups-title">Verdeelpunten</h3>
        <button type="button" class="btn" data-place="groep" aria-pressed="${S.placing === "groep"}">＋ Verdeelpunt</button>
      </div>
      ${r.groups.map(groupListRow).join("")}
    </section>
  </section>`;
  const host = $("distribution-list");
  drawDistributionList(host);
  const selected = r.points.find(point => point.id === S.selected);
  if (selected) bindPointForm(selected);
  $("distribution-search").oninput = event => {
    S.listQuery = event.target.value;
    drawDistributionList(host);
    host.scrollTop = 0;
  };
  $("distribution-type").onchange = event => {
    S.listType = event.target.value;
    drawDistributionList(host);
    host.scrollTop = 0;
  };
  $("distribution-review").onchange = event => {
    S.listReview = event.target.checked;
    drawDistributionList(host);
    host.scrollTop = 0;
  };
  host.onmouseover = event => hoverListRow(event, true);
  host.onmouseout = event => hoverListRow(event, false);
  if (S.listReturn) {
    S.listReturn = false;
    const row = host.querySelector(".list-selected");
    row?.classList.add("point-row-flash");
    if (row?.scrollIntoView) requestAnimationFrame(() => row.scrollIntoView({block: "nearest"}));
  }
  waterverdelingFooter("home", "Gereed");
};

const pointTableColumns = { name: "Naam of code", type: "Type" };
const pointSort = new Intl.Collator("nl", {numeric: true, sensitivity: "base"});

function pointNeedsReview(point) {
  return point.aansl === "te beoordelen" || ruleScenarios(S.run).some(({code}) => point.vals[code]?.status === "te beoordelen");
}

function drawDistributionList(host) {
  const {points} = S.run;
  const scenarios = ruleScenarios(S.run);
  const query = (S.listQuery || "").trim().toLowerCase();
  const sort = S.listSort || { column: "name", direction: 1 };
  const rows = points.filter(point =>
    (!S.listType || point.klass === S.listType) && matchesPoint(point, query) && (!S.listReview || pointNeedsReview(point)))
    .map(point => ({
      point, name: point.naam || point.code, type: KLASS[point.klass] || "",
    }));
  rows.sort((a, b) => sort.direction * pointSort.compare(a[sort.column], b[sort.column])
    || pointSort.compare(a.point.code, b.point.code));
  $("distribution-count").textContent = rows.length + (rows.length === 1 ? " resultaat" : " resultaten");
  const headings = Object.entries(pointTableColumns).map(([column, label]) => {
    const active = sort.column === column;
    const direction = sort.direction === 1 ? "ascending" : "descending";
    return `<th scope="col" ${active ? `aria-sort="${direction}"` : ""}><button type="button" data-point-sort="${column}">
      <span>${label}</span><span aria-hidden="true">${active ? (sort.direction === 1 ? "↑" : "↓") : "↕"}</span></button></th>`;
  }).join("");
  host.innerHTML = `<table class="pts point-list-table" aria-label="Waterverdeling">
    <thead><tr>${headings}${scenarios.map(s => `<th scope="col" title="${esc(s.code)}">${esc(s.code)}</th>`).join("")}<th class="point-remove-col" scope="col" aria-label="Punt verwijderen"></th></tr></thead>
    <tbody>${rows.length ? rows.map(row => pointListRow(row.point)).join("")
      : `<tr><td class="point-empty" colspan="${3 + scenarios.length}">${points.length ? "Geen resultaten." : "Nog geen punten."}</td></tr>`}</tbody>
  </table>`;
  for (const button of host.querySelectorAll("[data-point-sort]")) {
    button.onclick = () => {
      const column = button.dataset.pointSort;
      S.listSort = {column, direction: column === sort.column ? -sort.direction : 1};
      drawDistributionList(host);
      host.scrollTop = 0;
      host.querySelector(`[data-point-sort="${column}"]`).focus({preventScroll:true});
    };
  }
  for (const select of host.querySelectorAll("[data-list-kind]")) {
    select.onchange = () => {
      const id = select.dataset.listKind;
      const scroll = host.scrollTop;
      const point = points.find(item => item.id === id);
      if (S.listType && S.listType !== select.value) S.listType = "";
      changePointKind(point, select.value);
      $("distribution-list").scrollTop = scroll;
      [...$("distribution-list").querySelectorAll("[data-list-kind]")]
        .find(item => item.dataset.listKind === id)?.focus({preventScroll:true});
    };
  }
  for (const button of host.querySelectorAll("[data-clear-point-value]")) {
    button.onclick = event => {
      event.stopPropagation();
      const point = points.find(item => item.id === button.closest("[data-sel]").dataset.sel);
      setPointRule(point, button.dataset.clearPointValue, "", null);
      markWaterverdelingDirty();
      render();
    };
  }
  const values = new Map([["pct", new Set()], ["flow", new Set()]]);
  for (const point of points) {
    for (const [scenario, entry] of Object.entries(point.vals)) {
      if (Number.isFinite(entry?.v)) values.get(pointRule(point, scenario) === "pct" ? "pct" : "flow").add(entry.v);
    }
  }
  for (const [unit, numbers] of values) {
    const list = document.createElement("datalist");
    list.id = "point-values-" + unit;
    for (const number of [...numbers].sort((a, b) => a - b)) list.append(new Option(nl(number)));
    host.append(list);
  }
  const byId = new Map(points.map(point => [point.id, point]));
  for (const button of host.querySelectorAll("[data-remove-point]")) {
    button.onclick = event => {
      event.stopPropagation();
      confirmPointRemoval(byId.get(button.dataset.removePoint));
    };
  }
  for (const cell of host.querySelectorAll("[data-point-cell]")) {
    bindPointValue(cell, byId.get(cell.dataset.pointCell), cell.dataset.scenario);
  }
}

function matchesPoint(point, query) {
  return [point.code, point.naam].some(value => value?.toLowerCase().includes(query));
}

function pointListRow(point) {
  const selected = S.listSelection?.id === point.id;
  const title = [point.anker ? "Punt op een waterloop" : KLASS[point.klass], point.workType].filter(Boolean).join(" · ");
  return `<tr data-sel="${esc(point.id)}" tabindex="0" aria-selected="${selected}" title="${esc(title)}"
    class="editable-row${selected ? " list-selected" : ""}"><td title="${esc(point.naam || point.code)}"><div class="point-row-name"><span class="point-row-code">${esc(point.code || point.naam)}</span>
      ${issueMarker(point.aansl === "te beoordelen" ? ["Dit punt telt niet mee. Controleer Ligging en code."] : [])}</div></td>
    <td>${point.anker ? "Ankerpunt" : `<select data-list-kind="${esc(point.id)}" aria-label="Type van ${esc(point.code)}">
      ${Object.entries(KLASS).map(([kind, label]) => `<option value="${kind}" ${point.klass === kind ? "selected" : ""}>${label}</option>`).join("")}</select>`}</td>
    ${ruleScenarios(S.run).map(s => {
      const code = s.code;
      if (linkOf(point, code)) return `<td class="point-cell">${linkCell(point, code)}
        ${pointActive(point, code) ? `<button type="button" class="rule-link" data-clear-point-value="${esc(code)}" title="Wis de eigen waarde bij dit verdeelpunt">Wis eigen waarde</button>` : ""}</td>`;
      return pointValueCell(point, code);
    }).join("")}<td class="point-remove-col"><button type="button" class="point-remove" data-remove-point="${esc(point.id)}"
      aria-label="${esc(point.code)} verwijderen" title="${esc(point.code)} verwijderen">×</button></td></tr>`;
}

function groupListRow(group) {
  const selected = S.listSelection?.id === group.id;
  const count = group.outs.length;
  const issues = [...groupSteps(group), ...ruleScenarios(S.run).flatMap(s => groupErrors(group, s.code))];
  return `<button type="button" class="distribution-group${selected?" group-selected":""}" data-grpsel="${esc(group.id)}">
    <span class="distribution-group-name">${esc(group.name)}</span>${issueMarker(issues)}
    <span class="point-section-count">${count} bestemming${count===1?"":"en"}</span>
    <span class="group-open-arrow" aria-hidden="true">›</span>
  </button>`;
}

const pointRuleLabels = {pct: "%", debiet: "m³/s vast", max: "m³/s max", extern: "m³/s extern"};

function pointValueCell(point, scenario) {
  const entry = point.vals[scenario];
  const rule = pointRule(point, scenario);
  const number = entry?.status === "dicht" ? 0 : entry?.v;
  const label = esc(point.code + " · " + scenario);
  return `<td class="point-cell" data-point-cell="${esc(point.id)}" data-scenario="${esc(scenario)}">
    <div class="point-fields">
      <input type="text" inputmode="decimal" list="point-values-${rule === "pct" ? "pct" : "flow"}"
        aria-label="Waarde ${label}" value="${number == null ? "" : esc(nl(number))}">
      <select aria-label="Regel ${label}"><option value="">Geen regel</option>
        ${Object.entries(pointRuleLabels).filter(([key]) => key !== "extern" || point.klass !== "uitlaat" || key === rule)
          .map(([key, text]) => `<option value="${key}" ${key === rule ? "selected" : ""}>${text}</option>`).join("")}</select>
    </div><span class="point-value-status">${pointStatusLabel(entry?.status, scenario)}</span>
    <span class="err" role="alert">${esc(pointErrors(point, scenario).join(". "))}</span></td>`;
}

function pointStatusLabel(status, scenario) {
  if (status === "onbekend") {
    return '<span class="chip" title="In het bestand staat ‘onbekend’: hier gaat water door, maar de hoeveelheid is niet bekend.">onbekend</span>';
  }
  if (status === "te beoordelen") {
    return `<span class="chip warn" title="Telt in ${esc(scenario)} niet mee. Vul een waarde in om het weer mee te nemen.">te beoordelen</span>`;
  }
  return status === "dicht" ? '<span class="sub">dicht</span>' : "";
}

function readPointNumber(text) {
  const value = text.trim().replace(",", ".");
  return /^-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$/.test(value) ? Number(value) : NaN;
}

function pointNumberError(rule, value) {
  if (!Number.isFinite(value)) return "Vul een getal in.";
  if (value < 0) return "Gebruik 0 of meer.";
  if (rule === "pct" && value > 100) return "Een percentage is hoogstens 100.";
  return "";
}

function setPointRule(point, scenario, rule, value) {
  const prior = point.vals[scenario];
  if (!rule || value === null) {
    if (prior && (prior.v != null || prior.status || prior.functie || prior.eenheid)) {
      delete point.vals[scenario];
      point.rulesChanged = true;
    }
    return;
  }
  if (pointRule(point, scenario) === rule && ((prior?.status === "dicht" && value === 0) ||
      (prior?.v === value && !prior.status && value !== 0))) return;
  let functie = point.klass === "inlaat" ? "inlaten" : "verdelen";
  if (rule === "max") functie = "begrenzen";
  if (rule === "extern") functie = "externe aanvoer";
  point.vals[scenario] = {functie, eenheid: rule === "pct" ? "%" : "m3/s", v: value,
    status: value === 0 ? "dicht" : ""};
  point.rulesChanged = true;
}

function bindPointValue(cell, point, scenario) {
  const amount = cell.querySelector("input"), kind = cell.querySelector("select");
  const status = cell.querySelector(".point-value-status"), message = cell.querySelector(".err");
  const commit = event => {
    const entry = point.vals[scenario];
    const text = amount.value.trim();
    const clearing = event.target === kind && !kind.value;
    if (clearing) amount.value = "";
    if (!clearing && text && !kind.value) kind.value = "debiet";
    amount.setAttribute("list", "point-values-" + (kind.value === "pct" ? "pct" : "flow"));
    const value = readPointNumber(text);
    const error = clearing ? "" : !text && kind.value ? "Vul een waarde in." :
      text ? pointNumberError(kind.value, value) : "";
    if (error) {
      // Keep the stored rule visible when a value cannot be applied.
      if (entry) {
        kind.value = pointRule(point, scenario);
        amount.value = entry.status === "dicht" ? "0" : entry.v == null ? "" : nl(entry.v);
        amount.setAttribute("list", "point-values-" + (kind.value === "pct" ? "pct" : "flow"));
      }
      message.textContent = error;
      return;
    }
    message.textContent = "";
    setPointRule(point, scenario, kind.value, kind.value ? value : null);
    status.innerHTML = pointStatusLabel(point.vals[scenario]?.status, scenario);
    if (point.vals[scenario] !== entry) {
      updatePointSaveState();
      if (S.listReview && !pointNeedsReview(point)) drawDistributionList($("distribution-list"));
    }
  };
  amount.onchange = kind.onchange = commit;
  amount.onkeydown = event => {
    if (event.key === "Enter") amount.blur();
  };
}

function focusListCell(id, scenario) {
  const cell = [...document.querySelectorAll("[data-point-cell]")].find(item =>
    item.dataset.pointCell === id && item.dataset.scenario === scenario);
  cell?.querySelector("input").focus({preventScroll:true});
}

function listPointSettings(point) {
  return `<div class="list-point-settings">
    ${pointLocationForm(point)}
    ${point.aansl === "te beoordelen" ?
      '<button id="pf-include" type="button" class="btn small" title="Dit punt telt niet mee">Toch meenemen</button>' : ""}

  </div>`;
}

function pointWaterwayName(source) {
  const name = waterwayName(source);
  if (name === source && source.includes(":")) {
    const number = source.split(".").at(-1);
    return /^\d+$/.test(number) ? "Waterloop " + number : "waterloop zonder naam";
  }
  return /^[{]?[0-9a-f]{8}(?:-?[0-9a-f]{4}){3}-?[0-9a-f]{12}[}]?$/i.test(name)
    ? "waterloop zonder naam" : name;
}

function pointLocationForm(p) {
  return `<details class="point-location" ${pointLocationOpen.has(p) || S.pickWl ? "open" : ""}><summary>Ligging en code</summary>
    <div class="field"><label class="l" for="pf-code">Code</label><input id="pf-code" type="text" value="${esc(p.code)}"></div>
    ${p.waterloop ? `<div class="field"><label class="l" for="pf-bron">Bron-ID waterloop</label><input id="pf-bron" type="text" readonly value="${esc(p.waterloop)}"></div>` : ""}
    <div class="field"><label class="l">Waterweg door dit kunstwerk</label>
      <div class="point-waterways">
      <input type="text" id="pf-van" aria-label="Van waterloop" placeholder="van waterloop" value="${esc(p.van)}">
      <button class="btn small${S.pickWl === "van" ? " primary" : ""}" data-pickwl="van" aria-label="Kies van-waterloop op de kaart">⌖</button>
      <span>→</span>
      <input type="text" id="pf-naar" aria-label="Naar waterloop" placeholder="naar waterloop" value="${esc(p.naar)}">
      <button class="btn small${S.pickWl === "naar" ? " primary" : ""}" data-pickwl="naar" aria-label="Kies naar-waterloop op de kaart">⌖</button></div>
      ${p.van || p.naar ? `<div class="h">${esc(pointWaterwayName(p.van))} → ${esc(pointWaterwayName(p.naar))}</div>` : ""}
      <div class="h">Meestal leeg laten: Waterlagen zoekt zelf de waterloop. Alleen nodig als er meer waterlopen vlak bij liggen.</div>
    </div></details>`;
}

function bindPointForm(point) {
  const location = $("body").querySelector(".point-location");
  location.ontoggle = () => {
    if (location.open) pointLocationOpen.add(point);
    else pointLocationOpen.delete(point);
  };
  bindPointFields(point, () => selectAttributeRow(point.id));
}

function bindPointFields(point, afterRename) {
  const repaint = () => { S.run.wvSaved = false; render(); };
  $("pf-include")?.addEventListener("click", () => { point.aansl = ""; repaint(); });
  $("pf-code").onchange = event => {
    if (!renamePoint(point, event.target.value)) {
      event.target.value = point.code;
      return;
    }
    afterRename();
    repaint();
  };
  for (const direction of ["van", "naar"]) {
    $("pf-" + direction).onchange = event => {
      point[direction] = event.target.value.trim();
      updatePointSaveState();
    };
  }

}

function updatePointSaveState() {
  markWaterverdelingDirty();
  const save = $("foot").querySelector("[data-act=savewv]");
  if (save) save.disabled = false;
}

function confirmPointRemoval(point) {
  dialog(`<h2>${esc(point.code)} verwijderen?</h2><p>Dit verwijdert het punt uit Waterverdeling en uit alle verdeelpunten. Pas na Bewaren is het uit het bestand.</p>`, [
    ["Annuleren", ""],
    ["Verwijderen", "primary", () => {
      const run = S.run;
      run.points = run.points.filter(item => item !== point);
      const history = removedPoints.get(run) || [];
      history.push({point});
      removedPoints.set(run, history);
      for (const group of run.groups) {
        if (group.ins.includes(point.code) || group.outs.includes(point.code)) removeConnection(group, point.code, false);
      }
      S.selected = null;
      S.listSelection = null;
      run.wvSaved = false;
      go("points");
    }],
  ]);
}

ACT.wvuitleg = () => dialog(`<h2>Hoe werkt de waterverdeling?</h2>
  <ul><li>Bij een inlaat, doorlaat of uitlaat kies je per scenario een vast debiet, percentage, maximaal debiet of aanvoer van buiten. Het overschot gaat bij de eerste splitsing bovenstrooms naar andere open takken.</li>
  <li>Bij een verdeelpunt komt water op één plek binnen. Bestemmingen krijgen een percentage, vast debiet of het restant.</li>
  <li>Als een verdeelpunt in een scenario gebruikt wordt, stel je de waarden van de aangesloten punten daar in.</li>
  <li>Elk scenario kan een eigen afvoerkaart krijgen.</li></ul>`, [["Sluiten", "primary"]]);
