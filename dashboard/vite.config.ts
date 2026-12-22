import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  base: "/dashboard/",
  plugins: [react()],
  // For npm run dev: the page comes from Vite, the data from the gateway in Docker.
  server: { proxy: { "/admin": "http://localhost:8000", "/demo/ask": "http://localhost:8000" } },
  // The gateway's security header refuses files that are written into the page itself.
  build: { assetsInlineLimit: 0, rolldownOptions: { input: ["index.html", "demo.html"] } },
  test: { environment: "jsdom" },
});
