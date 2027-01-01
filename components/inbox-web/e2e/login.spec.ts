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

test("背景に本物の夜空が出る。画面を移っても 1 枚のままで、押すのを邪魔しない", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/login");
  const sky = page.locator("body > .sky");
  await expect(sky).toHaveCount(1);
  await expect(sky).toHaveAttribute("aria-hidden", "true");
  // 星が描かれていて、画面いっぱいに広がる。動きを減らす設定では、点滅しない。
  const drawn = await sky.evaluate((element) => {
    const canvas = element.querySelector("canvas")!;
    const pixels = canvas.getContext("2d")!.getImageData(0, 0, canvas.width, canvas.height).data;
    let stars = 0;
    for (let i = 3; i < pixels.length; i += 4) if (pixels[i] > 0) stars += 1;
    const blinking = element.querySelector("i");
    return { stars, width: canvas.clientWidth, height: canvas.clientHeight, moves: blinking && getComputedStyle(blinking).animationName };
  });
  expect(drawn.stars).toBeGreaterThan(300);
  expect(drawn).toMatchObject(await page.evaluate(() => ({ width: innerWidth, height: innerHeight })));
  expect(drawn.moves ?? "none").toBe("none");

  await login(page);
  await page.goto("/");
  await expect(page.getByRole("region", { name: "話す" })).toBeVisible();
  await page.getByRole("button", { name: "ログアウト" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(sky).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
});
