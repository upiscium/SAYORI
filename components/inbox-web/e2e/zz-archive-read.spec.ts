import { expect, test } from "@playwright/test";
import { INBOX, fetchItem, login, openItem, seedNotice, uniqueTitle } from "./helpers";

// 「既読をすべてアーカイブ」は、ほかの試験が作った項目も片付けてしまう。
// そのため、この試験だけは、ほかの試験がすべて終わった後に動かす（playwright.config.ts）。
test("既読はまとめて片付き、未読は残る", async ({ page, request }) => {
  await login(page);
  const read = uniqueTitle("読んだ知らせ");
  const unread = uniqueTitle("まだ読んでいない知らせ");
  const readItem = await seedNotice(request, read, "本文");
  const unreadItem = await seedNotice(request, unread, "本文");
  await openItem(page, read); // 開くと既読になる
  await expect(page.getByRole("region", { name: "記録" }).getByText("本人：読んだ")).toBeVisible();
  await page.goto(INBOX);

  await page.getByRole("button", { name: "既読をすべてアーカイブ" }).click();
  await page.getByRole("button", { name: /既読の \d+ 件をアーカイブする/ }).click();
  await expect(page.getByText(/\d+ 件をアーカイブしました。/)).toBeVisible();

  expect((await fetchItem(page, readItem.id)).archived_at).not.toBeNull();
  const still = await fetchItem(page, unreadItem.id);
  expect(still.archived_at).toBeNull();
  expect(still.state).toBe("unread");
});
