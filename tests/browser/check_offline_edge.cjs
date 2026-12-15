const assert = require("node:assert/strict");
const { once } = require("node:events");
const { createServer } = require("node:http");
const { launchOfflineEdge } = require("./offline_edge.cjs");

async function main() {
  const server = createServer((request, response) => response.end("loopback"));
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    const browser = await launchOfflineEdge();
    try {
      const page = await browser.newPage();
      const local = await page.goto("http://127.0.0.1:" + server.address().port);
      assert.equal(await local.text(), "loopback");

      await page.route("https://offline-probe.invalid/mocked", route =>
        route.fulfill({ body: "mocked" }));
      const mocked = await page.goto("https://offline-probe.invalid/mocked");
      assert.equal(await mocked.text(), "mocked");

      await assert.rejects(page.goto("https://offline-probe.invalid/external"), /ERR_BLOCKED_BY_CLIENT/);
    } finally {
      await assert.rejects(browser.close(), /Offline tests prohibit external browser requests/);
    }
  } finally {
    server.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
