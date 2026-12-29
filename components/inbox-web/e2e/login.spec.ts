import { expect, test } from "@playwright/test";
import { API_URL } from "../playwright.config";
import { login } from "./helpers";

test("ログインしていないと、受信箱はログインの画面に移る", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByLabel("合言葉")).toBeVisible();
});

test("ログインとログアウトができる", async ({ page }) => {
  await login(page);
  await page.goto("/"); // ふだんの入口は「話す」
  await expect(page.getByRole("region", { name: "話す" })).toBeVisible();

  await page.getByRole("button", { name: "ログアウト" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
});

test("項目を作る側の API は、鍵が無いと呼べない", async ({ request }) => {
  const response = await request.post(`${API_URL}/internal/items`, {
    data: { kind: "notice", title: "鍵なし", source: "manual", body: "本文" },
  });
  expect(response.status()).toBe(401);
});
