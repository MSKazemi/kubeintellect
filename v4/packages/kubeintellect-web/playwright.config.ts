import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.CONSOLE_E2E_PORT ?? 8765);

export default defineConfig({
  testDir: "e2e",
  testMatch: "**/*.e2e.ts",
  workers: 1,
  reporter: "list",
  use: { baseURL: `http://127.0.0.1:${port}`, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  // Serves the built console: run `npm run build` first.
  webServer: {
    command: `uv run --project ../.. python ../../scripts/console_e2e_server.py --port ${port}`,
    url: `http://127.0.0.1:${port}/healthz`,
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
