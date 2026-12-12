import { createServer as httpServer } from "node:http";
import { once } from "node:events";
import { createServer as viteServer } from "vite";
import { expect, test, vi } from "vitest";

test("Portless keeps the public host for API and OAuth redirects", async () => {
  const api = httpServer((req, res) => {
    res.end(req.headers.host + req.url);
  });
  api.listen(0, "127.0.0.1");
  await once(api, "listening");
  const target = "http://127.0.0.1:" + api.address().port;
  vi.stubEnv("MOLDY_API_ORIGIN", target);
  vi.stubEnv("PORTLESS_URL", "https://test.moldy.localhost");
  let vite;
  let server;
  try {
    vite = await viteServer({
      server: { middlewareMode: true, hmr: false, watch: null },
      optimizeDeps: { noDiscovery: true },
    });
    server = httpServer(vite.middlewares);
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    const host = "127.0.0.1:" + server.address().port;
    const origin = "http://" + host;
    for (const path of [
      "/api/health/",
      "/auth/callback/id",
      "/.well-known/test",
      "/v1/test",
    ]) {
      const response = await fetch(origin + path);
      expect(await response.text()).toBe(host + path);
    }
    const office = await fetch(origin + "/office?room=one", {
      redirect: "manual",
    });
    expect(office.status).toBe(308);
    expect(office.headers.get("location")).toBe("/office/?room=one");
  } finally {
    server?.close();
    api.close();
    await vite?.close();
    vi.unstubAllEnvs();
  }
});
