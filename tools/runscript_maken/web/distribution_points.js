export function initializePoints({root, geo, projection, api, fitProjectedBounds, mapPosition, svgElement, zoom, dragged, closeOptions, renderDrawingControls, scenarios}) {
  const el = id => document.getElementById(id);
  const panel = el("point-editor");
  const map = el("rm-map");
  const markers = svgElement("g", {}, geo);
  let file, active, placing = false, busy = false;
  const changes = new Map();
  const status = text => { el("point-status").textContent = text; };

  function redrawMarkers(fit = false) {
    markers.replaceChildren();
    if (panel.hidden || !file) return;
    const coords = [];
    for (const p of file.points) {
      const [x,y] = projection(p.xy);
      coords.push([x,y]);
      const mark = svgElement("circle", {cx:x, cy:y, r:5/zoom(), class:"distribution-point" + (p === active ? " active" : "")}, markers);
      mark.dataset.key = p.key;
      svgElement("title", {}, mark).textContent = p.code || "Nieuw punt";
    }
    if (fit && coords.length) {
      const xs = coords.map(p=>p[0]), ys = coords.map(p=>p[1]);
      fitProjectedBounds([[Math.min(...xs)-1,Math.min(...ys)-1],[Math.max(...xs)+1,Math.max(...ys)+1]]);
    }
  }

  function buttons() {
    el("points-save").disabled = busy || !file || (file.path && changes.size === 0);
    el("points-open").disabled = el("points-new").disabled = el("point-add").disabled = busy;
    el("points-back").disabled = busy;
  }
  function options() {
    el("point-codes").replaceChildren(...file.points.map(p => new Option(p.code, p.code)));
    el("point-search-label").hidden = !file.points.length;
  }
  function select(p) {
    active = p;
    placing = false;
    el("point-values").hidden = !p;
    el("point-search").value = p?.code || "";
    if (!p) { redrawMarkers(); return; }
    el("point-name").textContent = p.isNew ? "Nieuw verdeelpunt" : [p.code,p.kind].filter(Boolean).join(" · ");
    el("point-properties").hidden = !p.isNew;
    if (p.isNew) {
      for (const [k,v] of Object.entries({code:p.code,kind:p.kind,function:p.function,unit:p.unit})) el("point-"+k).value = v;
      el("point-unit").options[1].disabled = !["inlaten", "verdelen"].includes(p.function);
    }
    const rows = file.scenarios.map(s => {
      const cell = p.values[s], label = document.createElement("label");
      label.textContent = s + (cell.lock ? "" : " (" + (cell.unit || p.unit) + ")");
      if (cell.lock) {
        const txt = document.createElement("span");
        txt.textContent = [cell.lock, cell.value == null ? "" : cell.value + " " + cell.unit].filter(Boolean).join(" · ");
        label.append(txt);
      } else {
        const field = document.createElement("input");
        field.type="number"; field.min="0"; field.step="any";
        if ((cell.unit || p.unit) === "%") field.max="100";
        const edit = changes.get(p.key)?.edits[s];
        field.value = (edit ? edit.value : cell.value) ?? "";
        field.oninput = () => {
          if (!changes.has(p.key)) changes.set(p.key, {new:false,code:p.code,edits:{}});
          const draft=changes.get(p.key);
          draft.edits[s]={original:cell,value:field.value === "" && !field.validity.badInput ? null : field.valueAsNumber};
          if (!p.isNew && draft.edits[s].value === cell.value) delete draft.edits[s];
          if (!p.isNew && !Object.keys(draft.edits).length) changes.delete(p.key);
          buttons();
        };
        label.append(field);
      }
      return label;
    });
    el("point-scenarios").replaceChildren(...rows);
    redrawMarkers();
  }
  function use(next) {
    file = next;
    file.points.forEach((p,i)=>{p.key=String(i)});
    changes.clear();
    el("points-source").textContent = file.path ? file.path.split(/[\\/]/).pop() : "Nieuwe waterverdeling";
    el("points-source").title = file.path;
    el("points-choices").hidden = false;
    options(); select(null); redrawMarkers(true); buttons();
  }
  function mayReplace() {
    return !changes.size || window.confirm("De wijzigingen zijn nog niet opgeslagen. Andere invoer openen?");
  }
  el("rm-open-points").onclick = () => {
    closeOptions();

    el("production-panel").classList.add("editing-points");
    panel.hidden = false; renderDrawingControls();
    el("rm-header-tools").hidden = true;
    redrawMarkers(true); el("points-open").focus();
  };
  el("points-back").onclick = () => {
    panel.hidden = true; placing = false; renderDrawingControls();
    el("production-panel").classList.remove("editing-points");
    el("rm-header-tools").hidden = false;
    redrawMarkers(); el("rm-open-points").focus();
  };
  el("points-new").onclick = () => {
    if (!mayReplace()) return;
    use({path:"",scenarios,points:[]});
    status("Klik op Nieuw punt op de kaart.");
  };
  el("points-open").onclick = async () => {
    if (!mayReplace()) return;
    busy=true; buttons();
    try {
      const data = await api("distribution-points-open");
      if (!data.cancelled) { use(data); status("Kies een punt op de kaart of zoek op code."); }
    } catch (e) { status(e.message); } finally { busy=false; buttons(); }
  };
  el("point-search").oninput = e => {
    const p=file.points.find(p=>p.code && p.code.toLowerCase()===e.target.value.trim().toLowerCase());
    if(p){select(p);status("");}
  };
  el("point-add").onclick = () => { select(null); placing = true; status("Klik de locatie van het nieuwe punt op de kaart."); };
  map.addEventListener("click", e => {
    if(panel.hidden) return;
    e.stopImmediatePropagation();
    if(!file || dragged() || busy) return;
    if(placing){
      const xy=mapPosition(e);
      const p={key:"new-"+file.points.length,code:"",kind:"Inlaat",function:"inlaten",unit:"m³/s",
               xy:projection.invert([xy.x,xy.y]),values:{},isNew:true};
      for (const s of file.scenarios) p.values[s]={value:null,unit:"",lock:""};
      file.points.push(p);
      changes.set(p.key,{new:true,edits:{}});
      options();select(p);buttons();status("");el("point-code").focus();
    } else if(e.target.dataset.key!==undefined) {
      select(file.points.find(p=>p.key===e.target.dataset.key));status("");
    }
  },true);
  panel.addEventListener("change", e => {
    if(!active?.isNew || !el("point-properties").contains(e.target)) return;
    const key=e.target.id.slice("point-".length);
    active[key]=e.target.value.trim();
    if(key==="kind") active.function=active.kind==="Inlaat"?"inlaten":"verdelen";
    if(!["inlaten","verdelen"].includes(active.function)) active.unit="m³/s";
    options();select(active);buttons();
  });
  el("points-save").onclick = async () => {
    const edits=[];
    for (const p of file.points) {
      const change=changes.get(p.key);
      if(!change) continue;
      if (!p.code || file.points.filter(q=>q.code.toLowerCase()===p.code.toLowerCase()).length!==1) {
        select(p);status("Geef elk nieuw punt een unieke code.");return;
      }
      for(const [s,edit] of Object.entries(change.edits)){
        const n=edit.value,unit=p.values[s].unit||p.unit;
        if(n!==null && (!Number.isFinite(n)||n<0||(unit==="%"&&n>100))) {
          select(p);status(p.code+" · "+s+": vul een geldig "+(unit==="%"?"percentage van 0 tot 100":"debiet van minimaal 0")+" in.");return;
        }
      }
      edits.push({...change,code:p.code,kind:p.kind,function:p.function,unit:p.unit,xy:p.xy});
    }
    busy=true; panel.inert=true; buttons();status("Invoer opslaan…");
    try {
      const result=await api("distribution-points-save",{path:file.path,changes:edits});
      if(!result.cancelled){use(result);status("Opgeslagen in "+result.path);}
      else status("Opslaan geannuleerd.");
    } catch(e){status(e.message);} finally{busy=false;panel.inert=false;buttons();}
  };
  window.addEventListener("beforeunload",e=>{if(changes.size){e.preventDefault();e.returnValue="";}});
}
