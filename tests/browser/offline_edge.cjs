const { isIP } = require("node:net");
const { chromium } = require(process.env.RUNMAKER_PLAYWRIGHT || "playwright-core");

function isLoopback(url) {
  const { hostname } = new URL(url);
  return hostname === "localhost" || hostname === "[::1]" ||
    (isIP(hostname) === 4 && hostname.startsWith("127."));
}

async function launchOfflineEdge() {
  const browser = await chromium.launch({
    channel: "msedge",
    headless: true,
    proxy: { server: "http://127.0.0.1:1", bypass: "localhost,127.0.0.0/8,[::1]" },
    args: ["--disable-quic"],
  });
  const blocked = new Set();
  return {
    async newPage(options) {
      const page = await browser.newPage({ ...options, serviceWorkers: "block" });
      page.on("requestfailed", request => {
        if (request.failure()?.errorText === "net::ERR_PROXY_CONNECTION_FAILED" &&
            !isLoopback(request.url())) blocked.add(request.url());
      });
      // Page-level test mocks are handled before this browser-context fallback.
      await page.context().route("**/*", route => {
        const url = route.request().url();
        if (isLoopback(url)) return route.continue();
        blocked.add(url);
        return route.abort("blockedbyclient");
      });
      await page.context().routeWebSocket("**/*", socket => {
        if (isLoopback(socket.url())) {
          socket.connectToServer();
        } else {
          blocked.add(socket.url());
          socket.close();
        }
      });
      return page;
    },
    async close() {
      await browser.close();
      if (blocked.size) {
        throw new Error("Offline tests prohibit external browser requests: " + [...blocked].join(", "));
      }
    },
  };
}

module.exports = { launchOfflineEdge };
