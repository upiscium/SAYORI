import { expect, test } from "@playwright/test";
import {
  INBOX,
  fetchItem,
  login,
  openItem,
  row,
  seedApproval,
  seedNotice,
  uniqueTitle,
} from "./helpers";

test.beforeEach(async ({ page }) => {
  await login(page);
});

test("項目を開いて片付けると、受信箱から消え、「片付けた」から戻せる", async ({ page, request }) => {
  const title = uniqueTitle("片付ける知らせ");
  const { id } = await seedNotice(request, title, "本文です。");
  await openItem(page, title);

  await page.getByRole("button", { name: "片付ける", exact: true }).click();
  await expect(row(page, title)).toBeHidden();
  await expect.poll(async () => (await fetchItem(page, id)).archived_at).not.toBeNull();

  const lists = page.getByRole("group", { name: "一覧" });
  await lists.getByRole("button", { name: /^片付けた \d+$/ }).click();
  await expect(lists.getByRole("button", { name: /^片付けた/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: `受信箱に戻す：${title}` }).click();
  await expect(page.getByText("受信箱に戻しました。")).toBeVisible();
  expect((await fetchItem(page, id)).archived_at).toBeNull();

  await lists.getByRole("button", { name: "受信箱" }).click();
  await expect(row(page, title)).toBeVisible();
});

test("一覧の行から、1 件ずつ片付けられる", async ({ page, request }) => {
  const title = uniqueTitle("行から片付ける");
  const { id } = await seedNotice(request, title, "本文です。");
  await page.goto(INBOX);

  await page.getByRole("button", { name: `片付ける：${title}` }).click();
  await expect(page.getByText("片付けました。")).toBeVisible();
  await expect(row(page, title)).toBeHidden();
  expect((await fetchItem(page, id)).archived_at).not.toBeNull();
});

test("GO を待っている項目は、片付けられない", async ({ page, request }) => {
  const title = uniqueTitle("送信待ちの下書き");
  await seedApproval(request, title, "まだ GO を出していません。");
  await page.goto(INBOX);
  await expect(row(page, title)).toBeVisible();
  await expect(page.getByRole("button", { name: `片付ける：${title}` })).toBeHidden();

  await openItem(page, title);
  await expect(page.getByRole("button", { name: "片付ける", exact: true })).toBeHidden();

  // 閉じた後は、片付けられる。
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  await page.getByRole("button", { name: "出さずに閉じる" }).click();
  await expect(page.getByRole("button", { name: "片付ける", exact: true })).toBeVisible();
});

test("選んだものをまとめて片付けられる", async ({ page, request }) => {
  const first = uniqueTitle("選ぶ 1 件目");
  const second = uniqueTitle("選ぶ 2 件目");
  const keep = uniqueTitle("選ばない");
  const a = await seedNotice(request, first, "本文");
  const b = await seedNotice(request, second, "本文");
  const c = await seedNotice(request, keep, "本文");
  await page.goto(INBOX);

  await page.getByRole("button", { name: "選ぶ", exact: true }).click();
  await expect(page.getByRole("button", { name: "選んだ 0 件を片付ける" })).toBeDisabled();
  await page.getByRole("checkbox", { name: `選ぶ：${first}` }).check();
  await page.getByRole("checkbox", { name: `選ぶ：${second}` }).check();
  await page.getByRole("button", { name: "選んだ 2 件を片付ける" }).click();

  await expect(page.getByText("2 件を片付けました。")).toBeVisible();
  expect((await fetchItem(page, a.id)).archived_at).not.toBeNull();
  expect((await fetchItem(page, b.id)).archived_at).not.toBeNull();
  expect((await fetchItem(page, c.id)).archived_at).toBeNull();
  await expect(page.getByRole("checkbox", { name: `選ぶ：${keep}` })).toBeHidden();
});
