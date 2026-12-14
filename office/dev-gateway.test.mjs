import { createServer as httpServer, request } from "node:http";
import { once } from "node:events";
import { createServer as viteServer } from "vite";
import { expect, test, vi } from "vitest";

test("Portless keeps the public host for API and OAuth redirects", async () => {
  const api = httpServer((req, res) => {
    const origin = req.headers["x-forwarded-proto"] + "://" + req.headers.host;
    res.writeHead(307, { Location: origin + req.url.replace(/\/(?=\?|$)/, "") });
    res.end();
  });
  api.listen(0, "127.0.0.1");
  await once(api, "listening");
  const target = "http://127.0.0.1:" + api.address().port;
  vi.stubEnv("MOLDY_API_ORIGIN", target);
  const host = "test.moldy.localhost:8443";
  const origin = "https://" + host;
  vi.stubEnv("PORTLESS_URL", origin);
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
    const get = async (path) => {
      const req = request({
        hostname: "127.0.0.1",
        port: server.address().port,
        path,
        headers: { Host: host, "X-Forwarded-Proto": "https" },
      });
      req.end();
      const [response] = await once(req, "response");
      response.resume();
      return response;
    };
    for (const path of [
      "/api/health",
      "/auth/callback/id",
      "/.well-known/test",
      "/v1/test",
      "/hooks/workflows/test/runs",
    ]) {
      const response = await get(path + "/?next=a%2Fb&room=one");
      expect(response.statusCode).toBe(307);
      expect(response.headers.location).toBe(origin + path + "?next=a%2Fb&room=one");
    }
    for (const prefix of ["/api", "/auth/callback", "/.well-known", "/v1", "/hooks"]) {
      const response = await get(prefix + "?state=a%2Fb");
      expect(response.statusCode).toBe(307);
      expect(response.headers.location).toBe(origin + prefix + "?state=a%2Fb");
    }
    const office = await get("/office?room=one");
    expect(office.statusCode).toBe(308);
    expect(office.headers.location).toBe("/office/?room=one");
  } finally {
    server?.close();
    api.close();
    await vite?.close();
    vi.unstubAllEnvs();
  }
});
