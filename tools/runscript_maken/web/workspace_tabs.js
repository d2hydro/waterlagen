const title = document.getElementById("rm-workspace-title");
const production = document.getElementById("production-panel");
const analysis = document.getElementById("upstream-panel");
const discharge = document.getElementById("discharge-panel");
const productionTools = document.getElementById("rm-header-tools");
const analysisTools = document.getElementById("rm-analysis-tools");
let analysisLoad;

async function loadAnalysis(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("De analysekaart kon niet worden geopend.");
  const documentSource = new DOMParser().parseFromString(await response.text(), "text/html");
  const app = documentSource.getElementById("upstream-app");
  analysisTools.append(app.querySelector("#open-scenario"));
  app.querySelector(".top")?.remove();
  analysis.replaceChildren(app);
  await import("./upstream.js");
}

function showAnalysis(url) {
  production.dispatchEvent(new Event("runmaker:leave-production"));
  production.hidden = productionTools.hidden = true;
  discharge.hidden = true;
  analysis.hidden = analysisTools.hidden = false;
  title.textContent = "Bovenstrooms afvoergebied";
  title.focus();
  if (analysisLoad) return;
  const loading = document.createElement("p");
  loading.textContent = "Analysekaart openen…";
  loading.role = "status";
  analysis.replaceChildren(loading);
  analysisLoad = loadAnalysis(url).catch(() => {
    analysisLoad = undefined;
    analysisTools.querySelector("#open-scenario")?.remove();
    const fallback = document.createElement("a");
    fallback.href = url;
    fallback.textContent = "Open de analysekaart afzonderlijk";
    loading.replaceChildren("De analysekaart kon niet worden ingeladen. ", fallback);
    analysis.replaceChildren(loading);
  });
}

production.addEventListener("click", event => {
  if (event.target.closest("#rm-open-discharge")) {
    production.dispatchEvent(new Event("runmaker:leave-production"));
    production.hidden = productionTools.hidden = analysis.hidden = true;
    discharge.hidden = analysisTools.hidden = false;
    analysisTools.querySelector("#open-scenario")?.setAttribute("hidden", "");
    title.textContent = "Stationaire afvoerkaart";
    title.focus();
    return;
  }
  analysisTools.querySelector("#open-scenario")?.removeAttribute("hidden");
  const link = event.target.closest("#rm-open-upstream");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  showAnalysis(link.href);
});

document.getElementById("rm-back-to-layer-options").onclick = () => {
  analysis.hidden = analysisTools.hidden = discharge.hidden = true;
  production.hidden = productionTools.hidden = false;
  title.textContent = "Runmaker";
  production.dispatchEvent(new Event("runmaker:return-to-drainage-options"));
};
