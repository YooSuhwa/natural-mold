import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import tailwind from "@tailwindcss/vite";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", ["MOLDY_", "PORTLESS_URL"]);
  const backend = env.MOLDY_API_ORIGIN || "http://localhost:8001";
  const frontend = env.MOLDY_WEB_ORIGIN || "http://localhost:3000";

  return {
    base: "/office/",
    define: { "process.env.NEXT_PUBLIC_API_BASE_URL": JSON.stringify("/") },
    plugins: [
      react(),
      tailwind(),
      {
        name: "moldy-office-dev",
        apply: "serve",
        configureServer(server) {
          server.middlewares.use((request, response, next) => {
            const url = request.url ?? "";
            if (url !== "/office" && !url.startsWith("/office?")) return next();
            response.writeHead(308, {
              Location: "/office/" + url.slice("/office".length),
            });
            response.end();
          });
        },
        hotUpdate({ file }) {
          if (
            this.environment.name === "client" &&
            file.includes("/src/messages/") &&
            file.endsWith(".json")
          ) {
            this.environment.hot.send({ type: "full-reload" });
            return [];
          }
        },
      },
    ],
    server: {
      proxy: {
        "^/(api|auth/callback|\\.well-known|v1|hooks)([/?]|$)": {
          target: backend,
          changeOrigin: !env.PORTLESS_URL,
        },
        "^/(?!office(?:/|$))": { target: frontend, ws: true },
      },
    },
  };
});
