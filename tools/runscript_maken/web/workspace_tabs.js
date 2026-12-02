const tabList = document.querySelector(".workspace-tabs");
const tabs = [...tabList.querySelectorAll('[role="tab"]')];
const analysisTab = document.getElementById("tab-upstream");
const production = document.getElementById("production-panel");
const analysis = document.getElementById("upstream-panel");
const productionTools = document.getElementById("rm-header-tools");
const analysisTools = document.getElementById("rm-analysis-tools");
let analysisLoad;

async function loadAnalysis() {
  const response = await fetch(analysisTab.href);
  if (!response.ok) throw new Error("De analysekaart kon niet worden geopend.");
  const documentSource = new DOMParser().parseFromString(await response.text(), "text/html");
  const app = documentSource.getElementById("upstream-app");
  analysisTools.replaceChildren(app.querySelector("#open-scenario"));
  app.querySelector(".top")?.remove();
  analysis.replaceChildren(app);
  await import("./upstream.js");
}

function activate(tab) {
  for (const other of tabs) {
    const selected = other === tab;
    other.setAttribute("aria-selected", String(selected));
    other.tabIndex = selected ? 0 : -1;
    document.getElementById(other.getAttribute("aria-controls")).hidden = !selected;
  }
  productionTools.hidden = tab === analysisTab;
  analysisTools.hidden = tab !== analysisTab;
  if (tab === analysisTab) {
    production.dispatchEvent(new Event("runmaker:leave-production"));
  }
  if (tab !== analysisTab || analysisLoad) return;
  const loading = document.createElement("p");
  loading.textContent = "Analysekaart openen…";
  loading.role = "status";
  analysis.replaceChildren(loading);
  analysisLoad = loadAnalysis().catch(() => {
    const fallback = document.createElement("a");
    fallback.href = analysisTab.href;
    fallback.textContent = "Open de analysekaart afzonderlijk";
    loading.replaceChildren("De analysekaart kon niet worden ingeladen. ", fallback);
    analysis.replaceChildren(loading);
  });
}

for (const tab of tabs) {
  tab.addEventListener("click", event => {
    event.preventDefault();
    activate(tab);
  });
}

tabList.addEventListener("keydown", event => {
  const index = tabs.indexOf(event.target);
  if (index < 0) return;
  const navigation = {
    ArrowLeft: tabs[(index - 1 + tabs.length) % tabs.length],
    ArrowRight: tabs[(index + 1) % tabs.length],
    Home: tabs[0],
    End: tabs.at(-1),
  };
  const next = navigation[event.key];
  if (!next) return;
  event.preventDefault();
  activate(next);
  next.focus();
});
