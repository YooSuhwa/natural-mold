import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import tailwind from "@tailwindcss/vite";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "MOLDY_");
  const backend = env.MOLDY_API_ORIGIN || "http://localhost:8001";
  const frontend = env.MOLDY_WEB_ORIGIN || "http://localhost:3000";

  return {
    base: "/office/",
    define: { "process.env.NEXT_PUBLIC_API_BASE_URL": JSON.stringify("/") },
    plugins: [react(), tailwind()],
    server: {
      proxy: {
        "^/(api|auth/callback|\\.well-known|v1)(/|$)": backend,
        "^/(?!office(?:/|$))": { target: frontend, ws: true },
      },
    },
  };
});
