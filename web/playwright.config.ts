import { defineConfig } from "@playwright/test";

// Runs against the real servers: mock PayKart on 8481, the API on 8020 and this app on 3020.
// Start them first (see README) or set E2E_START=1 to have Playwright start them.
const start = process.env.E2E_START
  ? [
      { command: "uv run python -m api.cli mock-paykart", cwd: "..", port: 8481, reuseExistingServer: true },
      // The stories sign in more than 10 times, all from one address. A fast machine does that within a minute.
      { command: "uv run python -m api.cli serve", cwd: "..", port: 8020, reuseExistingServer: true, env: { RATE_LIMIT_LOGINS_PER_MINUTE: "60" } },
      { command: "pnpm start", port: 3020, reuseExistingServer: true },
    ]
  : undefined;

export default defineConfig({
  testDir: "e2e",
  globalSetup: "./e2e/setup.ts",
  workers: 1, // the stories share one demo database
  timeout: 60_000,
  expect: { timeout: 12_000 },
  reporter: [["list"]],
  webServer: start,
  use: {
    baseURL: "http://localhost:3020",
    channel: process.env.E2E_CHANNEL ?? (process.platform === "win32" ? "msedge" : undefined),
    viewport: { width: 1280, height: 860 },
    trace: process.env.CI ? "retain-on-failure" : "off", // tracing doubles the memory needed
    launchOptions: { args: ["--disable-gpu", "--renderer-process-limit=2", "--disable-extensions"] },
  },
});
