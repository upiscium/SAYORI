import { defineConfig, devices } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// 通し試験：本物の inbox-api（一時のデータベース）と、開発用に起動した画面を使う。
const API_PORT = 8401;
const WEB_PORT = 3401;
const db = join(mkdtempSync(join(tmpdir(), "sayori-e2e-")), "inbox.sqlite3");

export const API_URL = `http://127.0.0.1:${API_PORT}`;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  use: {
    baseURL: `http://127.0.0.1:${WEB_PORT}`,
    locale: "ja-JP",
    timezoneId: "Asia/Tokyo",
    trace: "off",
  },
  projects: [
    { name: "pc", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 } } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
  ],
  webServer: [
    {
      command: `uv run --locked uvicorn sayori_inbox.app:create_app --factory --host 127.0.0.1 --port ${API_PORT}`,
      cwd: "../inbox-api",
      url: `${API_URL}/healthz`,
      env: { SAYORI_INBOX_DB: db },
      reuseExistingServer: false,
    },
    {
      command: `npm run dev -- --hostname 127.0.0.1 --port ${WEB_PORT}`,
      url: `http://127.0.0.1:${WEB_PORT}/login`,
      env: { INBOX_API_URL: API_URL, NEXT_TELEMETRY_DISABLED: "1" },
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
