import { expect, test } from "@playwright/test";
import { fetchItem, login, openItem, seedApproval, seedNotice, uniqueTitle } from "./helpers";

test.beforeEach(async ({ page }) => {
  await login(page);
});

const list = (page: import("@playwright/test").Page) =>
  page.getByRole("complementary", { name: "項目の一覧" });

test("項目を開いてアーカイブすると、受信箱から消え、アーカイブ済みから戻せる", async ({ page, request }) => {
  const title = uniqueTitle("片付ける知らせ");
  const { id } = await seedNotice(request, title, "本文です。");
  await openItem(page, title);

  await page.getByRole("button", { name: "アーカイブ", exact: true }).click();
  await expect(list(page).getByRole("button", { name: new RegExp(title) })).toBeHidden();
  expect((await fetchItem(page, id)).archived_at).not.toBeNull();

  await page.getByRole("button", { name: /^アーカイブ済み/ }).click();
  await expect(page.getByText(/アーカイブ済み \d+ 件/)).toBeVisible();
  await page.getByRole("button", { name: `受信箱に戻す：${title}` }).click();
  await expect(page.getByText("受信箱に戻しました。")).toBeVisible();
  expect((await fetchItem(page, id)).archived_at).toBeNull();

  await page.getByRole("button", { name: "← 受信箱へ" }).click();
  await expect(list(page).getByRole("button", { name: new RegExp(`^${title}`) })).toBeVisible();
});

test("一覧の行から、1 件ずつ片付けられる", async ({ page, request }) => {
  const title = uniqueTitle("行から片付ける");
  const { id } = await seedNotice(request, title, "本文です。");
  await page.goto("/");

  await page.getByRole("button", { name: `アーカイブ：${title}` }).click();
  await expect(page.getByText("アーカイブしました。")).toBeVisible();
  await expect(list(page).getByRole("button", { name: new RegExp(`^${title}`) })).toBeHidden();
  expect((await fetchItem(page, id)).archived_at).not.toBeNull();
});

test("GO を待っている項目は、片付けられない", async ({ page, request }) => {
  const title = uniqueTitle("送信待ちの下書き");
  await seedApproval(request, title, "まだ GO を出していません。");
  await page.goto("/");
  await expect(list(page).getByRole("button", { name: new RegExp(`^${title}`) })).toBeVisible();
  await expect(page.getByRole("button", { name: `アーカイブ：${title}` })).toBeHidden();

  await openItem(page, title);
  await expect(page.getByRole("button", { name: "アーカイブ", exact: true })).toBeHidden();

  // 閉じた後は、片付けられる。
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  await page.getByRole("button", { name: "出さずに閉じる" }).click();
  await expect(page.getByRole("button", { name: "アーカイブ", exact: true })).toBeVisible();
});

test("選んだものをまとめて片付けられる", async ({ page, request }) => {
  const first = uniqueTitle("選ぶ 1 件目");
  const second = uniqueTitle("選ぶ 2 件目");
  const keep = uniqueTitle("選ばない");
  const a = await seedNotice(request, first, "本文");
  const b = await seedNotice(request, second, "本文");
  const c = await seedNotice(request, keep, "本文");
  await page.goto("/");

  await page.getByRole("button", { name: "選んで片付ける" }).click();
  await expect(page.getByRole("button", { name: "選んだ 0 件をアーカイブ" })).toBeDisabled();
  await page.getByRole("checkbox", { name: `選ぶ：${first}` }).check();
  await page.getByRole("checkbox", { name: `選ぶ：${second}` }).check();
  await page.getByRole("button", { name: "選んだ 2 件をアーカイブ" }).click();

  await expect(page.getByText("2 件をアーカイブしました。")).toBeVisible();
  expect((await fetchItem(page, a.id)).archived_at).not.toBeNull();
  expect((await fetchItem(page, b.id)).archived_at).not.toBeNull();
  expect((await fetchItem(page, c.id)).archived_at).toBeNull();
  await expect(page.getByRole("checkbox", { name: `選ぶ：${keep}` })).toBeHidden();
});

// ほかの試験の項目も巻き込むので、この 1 件だけは最後に、単独で動かす。
test.describe("既読をすべて", () => {
  test.describe.configure({ mode: "serial" });

  test("既読はまとめて片付き、未読は残る", async ({ page, request }) => {
    const read = uniqueTitle("読んだ知らせ");
    const unread = uniqueTitle("まだ読んでいない知らせ");
    const readItem = await seedNotice(request, read, "本文");
    const unreadItem = await seedNotice(request, unread, "本文");
    await openItem(page, read); // 開くと既読になる
    await expect(page.getByRole("region", { name: "記録" }).getByText("本人：読んだ")).toBeVisible();
    await page.goto("/");

    await page.getByRole("button", { name: "既読をすべてアーカイブ" }).click();
    await page.getByRole("button", { name: /既読の \d+ 件をアーカイブする/ }).click();
    await expect(page.getByText(/\d+ 件をアーカイブしました。/)).toBeVisible();

    expect((await fetchItem(page, readItem.id)).archived_at).not.toBeNull();
    const still = await fetchItem(page, unreadItem.id);
    expect(still.archived_at).toBeNull();
    expect(still.state).toBe("unread");
  });
});
