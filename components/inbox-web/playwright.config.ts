import { defineConfig, devices } from "@playwright/test";
import { scryptSync } from "node:crypto";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// 通し試験：本物の inbox-api（一時のデータベース）と、開発用に起動した画面を使う。
// 本番（受信箱 3400・ntfy 3401・API 8400）や、手元の確認用（3410 番台）と重ならない番号にする。
const API_PORT = 8491;
const WEB_PORT = 3491;
const db = join(mkdtempSync(join(tmpdir(), "sayori-e2e-")), "inbox.sqlite3");

export const API_URL = `http://127.0.0.1:${API_PORT}`;
const WEB_URL = `http://127.0.0.1:${WEB_PORT}`;

// 試験用の合言葉と、項目を作る側の鍵（この試験の中だけで使う値）。
export const PASSPHRASE = "e2e-passphrase";
export const INTERNAL_TOKEN = "e2e-internal-token";
// 画面の幅ごとに 1 台（報告は、そのホストの一覧を丸ごと置き換えるため）。
export const HOST_TOKENS = { pc: `e2e-${"p".repeat(32)}`, phone: `e2e-${"q".repeat(32)}` };

// inbox-api が読む形（scrypt:n:r:p:塩:ハッシュ）のハッシュを作る。
function passphraseHash(passphrase: string): string {
  const [n, r, p] = [2 ** 14, 8, 1];
  const salt = Buffer.from("00112233445566778899aabbccddeeff", "hex");
  const digest = scryptSync(passphrase, salt, 32, { N: n, r, p });
  return `scrypt:${n}:${r}:${p}:${salt.toString("hex")}:${digest.toString("hex")}`;
}

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  use: {
    baseURL: WEB_URL,
    locale: "ja-JP",
    timezoneId: "Asia/Tokyo",
    trace: "off",
  },
  projects: [
    {
      name: "pc",
      testIgnore: /zz-/,
      use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 } },
    },
    { name: "phone", testIgnore: /zz-/, use: { ...devices["Pixel 7"] } },
    // ほかの試験の項目に触る試験（zz-*）は、全部が終わった後に動かす。
    {
      name: "after-all",
      testMatch: /zz-/,
      dependencies: ["pc", "phone"],
      use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 } },
    },
  ],
  webServer: [
    {
      command: `uv run --locked uvicorn sayori_inbox.app:create_app --factory --host 127.0.0.1 --port ${API_PORT}`,
      cwd: "../inbox-api",
      url: `${API_URL}/healthz`,
      env: {
        SAYORI_INBOX_DB: db,
        SAYORI_INBOX_PASSPHRASE_HASH: passphraseHash(PASSPHRASE),
        SAYORI_INBOX_INTERNAL_TOKEN: INTERNAL_TOKEN,
        SAYORI_INBOX_ALLOWED_ORIGINS: WEB_URL,
        SAYORI_HOST_TOKENS: Object.entries(HOST_TOKENS)
          .map(([name, token]) => `${name}=${token}`)
          .join(","),
      },
      reuseExistingServer: false,
    },
    {
      command: `npm run dev -- --hostname 127.0.0.1 --port ${WEB_PORT}`,
      url: `${WEB_URL}/login`,
      env: { INBOX_API_URL: API_URL, NEXT_TELEMETRY_DISABLED: "1" },
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
