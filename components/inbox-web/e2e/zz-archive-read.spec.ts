import { expect, test } from "@playwright/test";
import { INBOX, fetchItem, login, openItem, seedNotice, uniqueTitle } from "./helpers";

// 「済んだ物を片付ける」は、ほかの試験が作った項目も片付けてしまう。
// そのため、この試験だけは、ほかの試験がすべて終わった後に動かす（playwright.config.ts）。
test("既読はまとめて片付き、未読は残る", async ({ page, request }) => {
  await login(page);
  const read = uniqueTitle("読んだ知らせ");
  const unread = uniqueTitle("まだ読んでいない知らせ");
  const readItem = await seedNotice(request, read, "本文");
  const unreadItem = await seedNotice(request, unread, "本文");
  await openItem(page, read); // 開くと既読になる
  await page.getByText("記録", { exact: true }).click();
  await expect(page.getByText("本人：読んだ")).toBeVisible();
  await page.goto(INBOX);

  await page.getByRole("button", { name: "済んだ物を片付ける" }).click();
  await page.getByRole("button", { name: /読んだ知らせと終わった件、\d+ 件を片付ける/ }).click();
  await expect(page.getByText(/\d+ 件を片付けました。/)).toBeVisible();

  expect((await fetchItem(page, readItem.id)).archived_at).not.toBeNull();
  const still = await fetchItem(page, unreadItem.id);
  expect(still.archived_at).toBeNull();
  expect(still.state).toBe("unread");
});
