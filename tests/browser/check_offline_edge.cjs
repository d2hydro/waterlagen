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
      assert.equal(await page.evaluate(async () => (await fetch("/")).text()), "loopback");
      await assert.rejects(
        page.evaluate(url => fetch(url), "https://offline-probe.invalid/fetch"),
        /Failed to fetch/,
      );

      await page.route("https://offline-probe.invalid/mocked", route =>
        route.fulfill({ body: "mocked" }));
      const mocked = await page.goto("https://offline-probe.invalid/mocked");
      assert.equal(await mocked.text(), "mocked");

      await assert.rejects(page.goto("https://offline-probe.invalid/external"), /ERR_BLOCKED_BY_CLIENT/);
    } finally {
      await assert.rejects(browser.close(), error => {
        assert.match(error.message, /Offline tests prohibit external browser requests/);
        assert.match(error.message, /offline-probe\.invalid\/fetch/);
        return true;
      });
    }
  } finally {
    server.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
