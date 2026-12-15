const byId = id => document.getElementById(id);
const navigation = byId("rm-workspaces");
const production = byId("run-map-preview");
const publication = byId("rm-publication");
const form = byId("pub-form");
const fields = form.elements;
const status = byId("pub-status");
const start = byId("pub-start");
const save = byId("pub-save");
let productionApp, productionReady = false, defaults, activeProfile = "", manualVersion = false;
let previewTimer, previewRevision = 0, pending = false, running = false;
let shownJob;

async function api(action, values = {}) {
  const response = await fetch("api/" + action, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(values),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function showTab(name) {
  byId("rm-production-tab").toggleAttribute("aria-current", name === "production");
  byId("rm-publication-tab").toggleAttribute("aria-current", name === "publication");
  production.hidden = name !== "production" || !productionReady;
  publication.hidden = name !== "publication";
}

function setProfile(path) {
  activeProfile = path;
  const button = byId("pub-confirm-profile");
  button.hidden = !path;
  button.textContent = path ? `Gebruik actief profiel: ${path}` : "Gebruik het actieve profiel";
}

async function showProduction(selectProfile = true) {
  if (!productionApp) {
    if (selectProfile) {
      const selected = await api("production-profile");
      if (selected.cancelled) return null;
      setProfile(selected.profile);
    }
    byId("loading").hidden = false;
    productionApp = Promise.all([import("./app.js"), import("./workspace_tabs.js"), import("./discharge.js")]);
  }
  showTab("production");
  const [app] = await productionApp;
  productionReady = true;
  production.hidden = !publication.hidden;
  return app;
}

function getValues() {
  const opdracht = fields.opdracht.value;
  if (opdracht === "verifieer-publicatie") {
    return {opdracht, pakket: fields.pakket.value, intern: fields.controle.value === "intern", datastore: fields.verifieer_datastore.value};
  }
  return {
    opdracht, datastore: fields.maak_datastore.value, versie_gewijzigd: manualVersion,
    ...Object.fromEntries(["run", "config", "uitvoer", "versie", "datum", "toelichting"].map(key => [key, fields[key].value])),
  };
}

function chooseOperation() {
  const check = fields.opdracht.value === "verifieer-publicatie";
  byId("pub-create-fields").hidden = check;
  byId("pub-verify-fields").hidden = !check;
  byId("pub-internal-profile").hidden = fields.controle.value !== "intern";
}

function updateButtons(blocked) {
  start.disabled = save.disabled = blocked || running || pending;
}

function showNote(id, text) {
  const element = byId(id);
  element.textContent = text || "";
  element.hidden = !text;
}

function showPreview(preview) {
  const blockers = byId("pub-blockers");
  blockers.replaceChildren(...preview.blokkades.map(text => {
    const item = document.createElement("li");
    item.textContent = text;
    return item;
  }));
  blockers.hidden = !preview.blokkades.length;
  showNote("pub-layer", preview.laag ? "Laag: " + preview.laag : "");
  showNote("pub-destination", preview.bestemming ? "Bestemming: " + preview.bestemming : "");
  if (!manualVersion) fields.versie.value = preview.voorstel || "";
  updateButtons(Boolean(preview.blokkades.length));
}

function schedulePreview() {
  clearTimeout(previewTimer);
  const revision = ++previewRevision;
  updateButtons(true);
  previewTimer = setTimeout(async () => {
    try {
      const preview = await api("publication-preview", getValues());
      if (revision === previewRevision) showPreview(preview);
    } catch (error) {
      if (revision === previewRevision) status.textContent = error.message;
    }
  }, 100);
}

async function showPublication(loaded) {
  if (!defaults) {
    defaults = await api("publication-defaults");
    for (const [key, value] of Object.entries(defaults)) fields[key].value = value;
  }
  if (loaded) {
    fields.opdracht.value = loaded.opdracht;
    if (loaded.opdracht === "maak-publicatie") {
      for (const key of ["run", "config", "uitvoer", "versie", "datum", "toelichting"]) fields[key].value = loaded[key];
      fields.maak_datastore.value = loaded.datastore;
      manualVersion = true;
    } else {
      fields.pakket.value = loaded.pakket;
      fields.controle.value = loaded.intern ? "intern" : "openbaar";
      fields.verifieer_datastore.value = loaded.datastore || "";
    }
    status.textContent = "Runscript geopend.";
  }
  if (byId("loading")) byId("loading").hidden = true;
  chooseOperation();
  showTab("publication");
  byId("pub-title").focus();
  schedulePreview();
}

function publicVerification() {
  fields.controle.value = "openbaar";
  fields.verifieer_datastore.value = "";
}

form.addEventListener("input", event => {
  const input = event.target.name;
  if (input === "versie") manualVersion = true;
  if (input === "opdracht" && fields.opdracht.value === "verifieer-publicatie") publicVerification();
  if (input === "controle" && fields.controle.value === "openbaar") publicVerification();
  chooseOperation();
  schedulePreview();
});

form.addEventListener("click", async event => {
  const button = event.target.closest("[data-pub-choose]");
  if (!button) return;
  const field = button.dataset.pubChoose;
  const target = field === "datastore" ? (fields.opdracht.value === "maak-publicatie" ? "maak_datastore" : "verifieer_datastore") : field;
  try {
    const {path} = await api("publication-choose", {field});
    if (path) fields[target].value = path;
    schedulePreview();
  } catch (error) {
    status.textContent = error.message;
  }
});

byId("pub-confirm-profile").onclick = () => {
  fields.maak_datastore.value = activeProfile;
  schedulePreview();
};

function showResult(job, result) {
  byId("pub-result").hidden = false;
  byId("pub-result-title").textContent = `Oordeel: ${result.report.verdict}`;
  byId("pub-findings").replaceChildren(...result.report.findings.map(finding => {
    const item = document.createElement("li");
    item.textContent = `${finding.severity} · ${finding.status}: ${finding.message}`;
    if (finding.location) item.textContent += ` (${finding.location})`;
    if (finding.recovery) item.textContent += ` Herstel: ${finding.recovery}`;
    return item;
  }));
  byId("pub-reports").replaceChildren(...["html", "json"].map(kind => {
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = `reports/${job}/${kind}`;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = `${kind.toUpperCase()}-rapport`;
    item.append(link, ` · ${result[kind + "_report"]}`);
    return item;
  }));
}

async function monitor(job, verify) {
  if (job !== shownJob) return;
  try {
    const current = await api("publication-status", {job});
    showNote("pub-progress", current.lines.join("\n"));
    if (current.exitcode === null) {
      setTimeout(() => monitor(job, verify), 300);
      return;
    }
    if (current.result) showResult(job, current.result);
    status.textContent = current.result ? "Controle afgerond." : "Opdracht gestopt. Bekijk de uitvoer.";
  } catch (error) {
    status.textContent = error.message;
  }
  running = false;
  form.inert = false;
  if (verify) {
    publicVerification();
    chooseOperation();
  }
  schedulePreview();
}

async function submit(launch) {
  if (pending || running) return;
  pending = true;
  status.textContent = "Runscript opslaan…";
  updateButtons(true);
  try {
    const values = getValues();
    const result = await api("publication-save", {...values, start: launch});
    if (result.blokkades) showPreview(result);
    else if (result.path) {
      status.textContent = `${result.job ? "Opgeslagen en gestart" : "Opgeslagen"} · ${result.path}`;
      if (result.job) {
        running = true;
        form.inert = true;
        shownJob = result.job;
        byId("pub-result").hidden = true;
        showNote("pub-progress", "Publicatieopdracht gestart…");
        monitor(result.job, values.opdracht === "verifieer-publicatie");
      }
    } else status.textContent = "";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    pending = false;
    schedulePreview();
  }
}

form.onsubmit = event => { event.preventDefault(); submit(true); };
save.onclick = () => submit(false);
byId("pub-load").onclick = async () => {
  try {
    const run = await api("run_load");
    if (run.cancelled) return;
    if (run.publication) await showPublication(run.publication);
    else await (await showProduction(false)).applyRun(run);
  } catch (error) {
    status.textContent = error.message;
  }
};
byId("rm-publication-tab").onclick = () => showPublication().catch(error => { status.textContent = error.message; });
byId("rm-production-tab").onclick = () => showProduction().catch(error => { status.textContent = error.message; });
window.addEventListener("runmaker:load-publication", event => showPublication(event.detail.publication));

if (location.hash === "#publicatie") {
  navigation.hidden = false;
  setInterval(() => api("heartbeat").catch(() => {}), 15000);
  await showPublication();
} else {
  showProduction(false);
}
const workspaces = await api("workspaces").catch(() => ({publication: false}));
navigation.hidden = !workspaces.publication;
setProfile(workspaces.profile || "");
