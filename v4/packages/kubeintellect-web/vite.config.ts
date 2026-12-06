import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  base: "/ui/",
  plugins: [react(), tailwindcss()],
  build: {
    outDir: "../kubeintellect-server/app/web_dist",
    emptyOutDir: true,
    // Never inline a file as a data: URI: the server's Content-Security-Policy refuses such fonts.
    assetsInlineLimit: 0,
  },
  server: { proxy: { "/v1": "http://localhost:8000", "/healthz": "http://localhost:8000" } },
  test: {
    environment: "jsdom",
    setupFiles: "./src/test-setup.ts",
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
