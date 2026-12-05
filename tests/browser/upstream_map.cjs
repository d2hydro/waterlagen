const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { SourceTextModule } = require("node:vm");
const { JSDOM } = require("jsdom");

const directory = path.resolve(__dirname, "../../tools/runscript_maken/web");
const read = name => fs.readFileSync(path.join(directory, name), "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));

async function testMapImagesDuringZoom() {
  const dom = new JSDOM(read("upstream.html"), { runScripts: "outside-only" });
  const window = dom.window;
  const get = id => window.document.getElementById(id);
  const timers = new Map();
  const requests = [];
  const blits = [];
  let paints = 0;
  let strokes = 0;
  let nextTimer = 0;
  let sourceWarning = "HyDAMO-bron van de run ontbreekt: hydamo.gpkg";
  window.setTimeout = callback => {
    timers.set(++nextTimer, callback);
    return nextTimer;
  };
  window.clearTimeout = id => timers.delete(id);
  window.ResizeObserver = class { observe() {} };
  window.requestAnimationFrame = () => 1;
  window.HTMLCanvasElement.prototype.getContext = function () {
    return this.id === "map"
      ? { drawImage: (...args) => blits.push(args) }
      : {
        setTransform() {}, beginPath() {}, moveTo() {}, lineTo() {}, closePath() {},
        fill() { paints++; }, stroke() { strokes++; },
      };
  };
  const square = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]];
  const response = result => ({ ok: true, json: async () => result });
  window.fetch = (url, init) => {
    if (url === "appearance.json") return Promise.resolve(response({ icons: {} }));
    if (url === "api/upstream-open") return Promise.resolve(response({
      path: "test/basis", source_warning: sourceWarning, bounds: [0, 0, 10, 10],
      lines: [], objects: [],
    }));
    if (url === "api/upstream-selection") return Promise.resolve(response({
      goals: [], classes: [], lines: [], route: [],
    }));
    if (url === "api/upstream-analysis-status") return Promise.resolve(response({
      state: "running",
      progress: { done: 50, total: 200, elapsed: "0:02:00", remaining: "0:06:00" },
    }));
    if (url !== "api/upstream-unit-boundaries") return Promise.resolve(response({}));
    return new Promise(resolve => requests.push({
      ...JSON.parse(init.body),
      finish: () => resolve(response({ polygons: [[square]], lines: [square] })),
    }));
  };

  async function flushTimers() {
    const pending = [...timers.values()];
    timers.clear();
    pending.forEach(callback => callback());
    await settle();
  }

  try {
    const context = dom.getInternalVMContext();
    const icons = new SourceTextModule(read("file_icon.js"), { context });
    await icons.link(() => {});
    const upstream = new SourceTextModule(
      read("upstream.js") + `
        width = 400;
        height = 300;
        map = { lines: [] };
        export function showReviews(points) {
          analysisArea = {groups: new Map(), appliedInlets: [], reviewPoints: points, inputsKnown: true};
          renderResultPanel();
        }
        export { drawUnits, drawWaterLines, view, watchAnalysis, zoom };
      `,
      { context },
    );
    await upstream.link(() => icons);
    await upstream.evaluate();
    const { drawUnits, drawWaterLines, view, zoom } = upstream.namespace;
    upstream.namespace.showReviews([
      {kind: "Inlaat", code: "254B", reason: "Geen passend kunstwerk gevonden."},
      {kind: "Uitlaat", code: "Test", reason: "Tegenstrijdige klassen."},
    ]);
    const review = get("result-inlet-review");
    assert.equal(review.querySelector("summary").textContent, "Niet toegepaste inlaten (1)");
    review.querySelector("summary").click();
    assert.equal(review.open, true);
    assert.equal(review.querySelector("strong").textContent, "254B");
    assert.equal(review.querySelector("small").textContent, "Geen passend kunstwerk gevonden.");
    assert.equal(get("result-other-review").hidden, false);
    upstream.namespace.showReviews([]);
    assert.equal(review.open, false);
    assert.equal(review.querySelector("summary").textContent, "Niet toegepaste inlaten (0)");
    assert.equal(get("result-other-review").hidden, true);

    const viewport = () => {
      const dx = 200 / view.scale, dy = 150 / view.scale;
      return [view.x - dx, view.y - dy, view.x + dx, view.y + dy];
    };
    const draw = () => drawUnits(viewport());

    get("show-units").checked = true;
    draw();
    await flushTimers();
    assert.equal(requests.length, 1);
    requests[0].finish();
    await settle();
    draw();
    assert.equal(paints, 1);
    const [image, left, , initialWidth] = blits.at(-1);

    view.x += 12;
    draw();
    await flushTimers();
    assert.equal(requests.length, 1, "Een kleine verschuiving valt binnen het kaartbeeld");
    assert.equal(blits.at(-1)[1], left - 12);

    for (let i = 0; i < 3; i++) {
      zoom(2);
      draw();
    }
    assert.equal(paints, 1, "Tijdens zoomen verschuift en schaalt alleen het kaartbeeld");
    assert.equal(blits.at(-1)[0], image);
    assert.equal(blits.at(-1)[3], initialWidth * 8);
    await flushTimers();
    assert.equal(requests.length, 2, "Snelle zoomstappen vragen samen één nieuwe uitsnede");
    assert.equal(requests[1].metres_per_pixel, 1 / 8);

    zoom(2);
    draw();
    await flushTimers();
    assert.equal(requests.length, 2, "Hooguit één aanvraag tegelijk");
    requests[1].finish();
    await settle();
    assert.equal(paints, 1, "Een oude reactie overschrijft het getoonde kaartbeeld niet");
    assert.equal(requests.length, 3);
    requests[2].finish();
    await settle();
    draw();
    assert.equal(paints, 2);
    assert.notEqual(blits.at(-1)[0], image);

    const drawWater = () => drawWaterLines(viewport(), false, "#0067bf", "#fff");
    drawWater();
    const [waterImage] = blits.at(-1);
    const waterStrokes = strokes;
    zoom(2);
    drawWater();
    assert.equal(blits.at(-1)[0], waterImage, "Waterlopen schalen mee tijdens het zoomen");
    assert.equal(strokes, waterStrokes, "Waterlopen worden tijdens het zoomen niet opnieuw getekend");
    await flushTimers();
    drawWater();
    assert.notEqual(blits.at(-1)[0], waterImage);
    assert.equal(strokes, waterStrokes + 2);

    get("open-run").click();
    await settle();
    assert.equal(get("source-warning").hidden, false);
    assert.equal(get("source-warning").title, sourceWarning);
    assert.equal(get("open-classes").disabled, true);
    assert.equal(get("choose-classes-on-map").disabled, true);
    assert.equal(get("calculate-weirs").disabled, true);
    assert.equal(get("choose-goals-on-map").disabled, false);
    assert.equal(get("open-scenario").hidden, false);
    assert.equal(get("open-scenario").disabled, false);
    sourceWarning = "";
    get("open-run").click();
    await settle();
    assert.equal(get("source-warning").hidden, true);
    assert.equal(get("open-classes").disabled, false);
    assert.equal(get("calculate-weirs").disabled, false);

    upstream.namespace.watchAnalysis("test");
    assert.equal(get("analysis-progress").hidden, false);
    assert.equal(get("analysis-progress-bar").hasAttribute("value"), false);
    assert.equal(get("analysis-progress-time").textContent, "0:00:00 verstreken");
    await flushTimers();
    assert.equal(get("analysis-progress-bar").value, 50);
    assert.equal(get("analysis-progress-bar").max, 200);
    assert.equal(get("analysis-progress-percent").textContent, "25%");
    assert.equal(get("analysis-progress-time").textContent, "0:02:00 verstreken · Nog ca. 0:06:00");
  } finally {
    window.close();
  }
}

testMapImagesDuringZoom().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
