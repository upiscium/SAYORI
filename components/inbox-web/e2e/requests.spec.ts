import { expect, test, type Page } from "@playwright/test";
import { INBOX, deliverResult, login, uniqueTitle, withoutTalk } from "./helpers";

test.beforeEach(async ({ page }) => {
  await withoutTalk(page);
  await login(page);
});

/** 「頼む」欄に書いて送り、開いた項目の ID を返す。 */
async function ask(page: Page, text: string): Promise<number> {
  await page.getByLabel("頼む", { exact: true }).fill(text);
  await page.getByRole("button", { name: "頼む", exact: true }).click();
  await expect(page.getByRole("heading", { level: 2, name: text })).toBeVisible();
  await expect(page.getByText("結果を待っています")).toBeVisible();
  return Number(new URL(page.url()).searchParams.get("item"));
}

test("頼んだ用件に結果が返り、続きを書け、取り消せる", async ({ page, request }) => {
  const text = uniqueTitle("歯医者を入れて");
  const id = await ask(page, text);

  await deliverResult(request, id, "requested", "done", "12/29（火）15:00〜16:00 に入れました。", [
    { kind: "calendar_create", target: "ev-new", summary: "12/29（火）15:00〜16:00『歯医者』を入れた" },
  ]);
  await page.reload();
  await expect(page.getByText("12/29（火）15:00〜16:00 に入れました。").first()).toBeVisible();
  await expect(page.getByText("12/29（火）15:00〜16:00『歯医者』を入れた")).toBeVisible();

  await page.getByLabel("続きを書く").fill("16 時からにして");
  await page.getByRole("button", { name: "送る" }).click();
  await expect(page.getByText("結果を待っています")).toBeVisible();
  await expect(page.getByText("16 時からにして")).toBeVisible();
  await expect(page.getByLabel("続きを書く")).toBeHidden();

  await deliverResult(request, id, "requested", "done", "16:00〜17:00 に変えました。", [
    { kind: "calendar_update", target: "ev-new", summary: "『歯医者』を変えた", before: { event: {} } },
  ]);
  await page.reload();
  await page.getByRole("button", { name: "取り消す", exact: true }).click();
  await page.getByRole("button", { name: "行ったことを元に戻す" }).click();
  await expect(page.getByText("取り消しています")).toBeVisible();

  await deliverResult(request, id, "undo_requested", "undone", "取り消しました。");
  await page.reload();
  await expect(page.getByText("『歯医者』を変えた（取り消した）")).toBeVisible();
  await expect(page.getByRole("button", { name: "取り消す", exact: true })).toBeHidden();
  // 終わった用件は、片付けられる。
  await expect(page.getByRole("button", { name: "片付ける", exact: true })).toBeVisible();
});

test("消す用件は GO 待ちで止まり、GO で進む。閉じると何もしない", async ({ page, request }) => {
  const first = await ask(page, uniqueTitle("金曜の会議を消して"));
  const plan = [{ kind: "calendar_delete", target: "ev1", summary: "12/25（金）10:00〜11:00『定例会議』を消す", before: { event: {} } }];
  await deliverResult(request, first, "requested", "needs_go", "GO を出すと消します。", plan);
  await page.reload();
  await expect(page.getByRole("heading", { name: "GO を出すと行うこと" })).toBeVisible();
  await expect(page.getByText("12/25（金）10:00〜11:00『定例会議』を消す", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "片付ける", exact: true })).toBeHidden();
  await page.getByRole("button", { name: "GO", exact: true }).click();
  await page.getByRole("button", { name: "この内容で実行する" }).click();
  await expect(page.getByText("実行を待っています")).toBeVisible();
  await deliverResult(request, first, "go_given", "done", "消しました。");
  await page.reload();
  await expect(page.getByText("消しました。").first()).toBeVisible();

  await page.goto(INBOX);
  const second = await ask(page, uniqueTitle("土曜の予定も消して"));
  await deliverResult(request, second, "requested", "needs_go", "GO を出すと消します。", plan);
  await page.reload();
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  await page.getByRole("button", { name: "実行せずに閉じる" }).click();
  await expect(page.getByText("12/25（金）10:00〜11:00『定例会議』を消す（やめた）")).toBeVisible();
});

test("聞かれている用件と、できなかった用件には、続きを書ける", async ({ page, request }) => {
  const id = await ask(page, uniqueTitle("会議を後ろに"));
  await deliverResult(request, id, "requested", "needs_answer", "どちらですか。1. 定例会議 2. 臨時会議");
  await page.reload();
  await expect(page.getByText("どちらですか。1. 定例会議 2. 臨時会議").first()).toBeVisible();
  // 件数は一覧の上に出る（スマホでは、項目を開いている間は一覧が隠れるので、API で確かめる）。
  const list = await (await page.request.get("/api/items")).json();
  expect(list.needs_answer_count).toBeGreaterThan(0);
  await page.getByLabel("続きを書く").fill("1");
  await page.getByRole("button", { name: "送る" }).click();
  // 続きが受け付けられてから、結果を届ける（先に届けると、古い結果として扱われ、状態が変わらない）。
  await expect(page.getByText("結果を待っています")).toBeVisible();
  await deliverResult(request, id, "requested", "failed", "日付が分かりません。続けて書いてください。");
  await page.reload();
  await expect(page.getByText("日付が分かりません。続けて書いてください。").first()).toBeVisible();
  await expect(page.getByLabel("続きを書く")).toBeVisible();
});
