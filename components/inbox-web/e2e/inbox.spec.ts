import { expect, test } from "@playwright/test";
import {
  INBOX,
  deliverRevision,
  editElsewhere,
  failToSend,
  fetchItem,
  login,
  openItem,
  seedApproval,
  seedNotice,
  uniqueTitle,
} from "./helpers";

test.beforeEach(async ({ page }) => {
  await login(page);
});

test("一覧に件数と項目が出て、知らせは開くと既読になる", async ({ page, request }) => {
  const title = uniqueTitle("朝のまとめ");
  const { id } = await seedNotice(request, title, "## 要対応\n\n- 日程の返事\n\n## 知っておくこと\n\n- CI が通った");

  await page.goto(INBOX);
  await expect(page.getByText(/^未読 \d+$/)).toBeVisible();
  await openItem(page, title);

  // 本文の中の見出しは、項目の題（h2）より下の階層で出る。
  await expect(page.getByRole("heading", { level: 4, name: "要対応" })).toBeVisible();
  await expect(page.getByRole("region", { name: "本文" }).getByText("日程の返事")).toBeVisible();
  await page.getByText("記録", { exact: true }).click();
  await expect(page.getByText("本人：読んだ")).toBeVisible();

  expect((await fetchItem(page, id)).state).toBe("read");
});

test("下書きを直接直して保存すると、版が進む", async ({ page, request }) => {
  const title = uniqueTitle("返信の下書き");
  await seedApproval(request, title, "お世話になっております。最初の文面です。");
  await openItem(page, title);

  await page.getByRole("button", { name: "直接直す" }).click();
  await page.getByRole("textbox", { name: "下書きの編集" }).fill("お世話になっております。直した文面です。");
  await page.getByRole("button", { name: "保存する" }).click();

  await expect(page.getByText("下書きを保存しました。")).toBeVisible();
  await expect(page.getByRole("heading", { name: /第 2 版（本人が直した）/ })).toBeVisible();
  await expect(page.getByRole("region", { name: "下書き" }).getByText("直した文面です。")).toBeVisible();
});

test("差し戻すと直し待ちになり、取り消せる。届いた版が現在の版になる", async ({ page, request }) => {
  const title = uniqueTitle("差し戻す下書き");
  const { id } = await seedApproval(request, title, "長い文面です。");
  await openItem(page, title);

  // 直してほしい点の欄は、「差し戻す」を押した後にだけ出る。書くまで、確定できない。
  await expect(page.getByLabel("直してほしい点")).toBeHidden();
  await page.getByRole("button", { name: "差し戻す", exact: true }).click();
  await expect(page.getByRole("button", { name: "この内容で差し戻す" })).toBeDisabled();
  await page.getByLabel("直してほしい点").fill("もっと短く。");
  await page.getByRole("button", { name: "この内容で差し戻す" }).click();

  await expect(page.getByText("直した版が届くのを待っています")).toBeVisible();
  await expect(page.getByRole("button", { name: "GO", exact: true })).toBeHidden();
  await expect(page.getByRole("region", { name: "記録" }).getByText("もっと短く。")).toBeVisible();

  await deliverRevision(request, id, 1, "短い文面です。");
  // 待っている間は画面が自分で読み直すので、開いたままで新しい版が出る。
  await expect(page.getByRole("heading", { name: /第 2 版$/ })).toBeVisible({
    timeout: 20_000,
  });

  await page.getByRole("button", { name: "差し戻す", exact: true }).click();
  await page.getByLabel("直してほしい点").fill("やはり敬語を増やす。");
  await page.getByRole("button", { name: "この内容で差し戻す" }).click();
  await page.getByRole("button", { name: "差し戻しを取り消す" }).click();
  await expect(page.getByText("差し戻しを取り消しました。")).toBeVisible();
  await expect(page.getByRole("button", { name: "GO", exact: true })).toBeVisible();
});

test("下書きは、改行をそのまま見せ、記号を書式として解釈しない", async ({ page, request }) => {
  const title = uniqueTitle("改行のある下書き");
  await seedApproval(request, title, "田中さん\n\n# 見出しではない\n1 行目\n2 行目");
  await openItem(page, title);

  const draft = page.getByRole("region", { name: "下書き" });
  await expect(draft.getByText("# 見出しではない")).toBeVisible();
  await expect(draft.getByRole("heading", { name: "見出しではない" })).toBeHidden();
  const text = await draft.locator("p").first().innerText();
  expect(text).toBe("田中さん\n\n# 見出しではない\n1 行目\n2 行目");
});

test("GO は確かめの 1 段を挟み、そのままにすると何も起きない", async ({ page, request }) => {
  const title = uniqueTitle("GO を出す下書き");
  const { id } = await seedApproval(request, title, "この内容で送ります。");
  await openItem(page, title);

  await page.getByRole("button", { name: "GO", exact: true }).click();
  await page.getByRole("button", { name: "そのままにする" }).click();
  expect((await fetchItem(page, id)).state).toBe("awaiting_go");

  await page.getByRole("button", { name: "GO", exact: true }).click();
  await page.getByRole("button", { name: "第 1 版で出す" }).click();
  await expect(page.getByText("GO を出しました。", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "直接直す" })).toBeHidden();

  const item = await fetchItem(page, id);
  expect(item.state).toBe("go_given");
  expect(item.events.at(-1)).toMatchObject({ type: "go", draft_version: 1 });
});

test("出せなかったときは、もう一度 GO を出せることを伝え、出せる", async ({ page, request }) => {
  const title = uniqueTitle("返信の下書き");
  const { id } = await seedApproval(request, title, "本文です。");
  await openItem(page, title);
  const failed = page.getByText("第 1 版を出せませんでした（理由：届け先に繋がりません）。");
  const go = async () => {
    await page.getByRole("button", { name: "GO", exact: true }).click();
    await page.getByRole("button", { name: "第 1 版で出す" }).click();
    await expect.poll(async () => (await fetchItem(page, id)).state).toBe("go_given");
  };
  await expect(failed).toBeHidden();
  await go();
  await failToSend(request, id, "届け先に繋がりません");
  await page.goto(`/?item=${id}`);
  await expect(failed).toBeVisible();
  await go();
  await expect(failed).toBeHidden();
});

test("閉じると、理由つきで終わる", async ({ page, request }) => {
  const title = uniqueTitle("閉じる下書き");
  const { id } = await seedApproval(request, title, "返信は不要かもしれません。");
  await openItem(page, title);

  // 理由の欄は、「閉じる」を押した後の確かめの 1 段の中にだけ出る。
  await expect(page.getByLabel("閉じる理由")).toBeHidden();
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  await page.getByLabel("閉じる理由").fill("電話で済ませた");
  await page.getByRole("button", { name: "出さずに閉じる" }).click();

  await expect(page.getByText("閉じました。")).toBeVisible();
  await expect(page.getByRole("region", { name: "記録" }).getByText("電話で済ませた")).toBeVisible();
  expect((await fetchItem(page, id)).state).toBe("closed");
});

test("画面を開いた後に版が進んでいたら、GO は通らず、読み直して知らせる", async ({ page, request }) => {
  const title = uniqueTitle("版が食い違う下書き");
  const { id } = await seedApproval(request, title, "古い文面です。");
  await openItem(page, title);

  await editElsewhere(page, id, 1, "別の端末で直した文面です。");

  await page.getByRole("button", { name: "GO", exact: true }).click();
  await page.getByRole("button", { name: "第 1 版で出す" }).click();

  await expect(page.getByText(/別の版が届いているか、状態が変わっています/)).toBeVisible();
  await expect(page.getByRole("region", { name: "下書き" }).getByText("別の端末で直した文面です。")).toBeVisible();
  expect((await fetchItem(page, id)).state).toBe("awaiting_go");
});

test("スマホでは一覧と項目が切り替わり、一覧へ戻れる", async ({ page, request }, testInfo) => {
  test.skip(testInfo.project.name !== "phone", "スマホの画面幅だけで確かめる");
  const title = uniqueTitle("スマホの項目");
  await seedNotice(request, title, "本文です。");

  await openItem(page, title);
  await expect(page.getByRole("complementary", { name: "項目の一覧" })).toBeHidden();
  await page.getByRole("button", { name: "← 一覧へ" }).click();
  await expect(page.getByRole("complementary", { name: "項目の一覧" })).toBeVisible();
});

test("PC では一覧と項目が並ぶ", async ({ page, request }, testInfo) => {
  test.skip(testInfo.project.name !== "pc", "PC の画面幅だけで確かめる");
  const title = uniqueTitle("PC の項目");
  await seedNotice(request, title, "本文です。");

  await openItem(page, title);
  await expect(page.getByRole("complementary", { name: "項目の一覧" })).toBeVisible();
  await expect(page.getByRole("button", { name: "← 一覧へ" })).toBeHidden();
});

test("操作の返事が届かない時は、できなかったと言い切らず、今の状態を見せる", async ({ page, request }) => {
  const title = uniqueTitle("返事だけが失われる下書き");
  await seedApproval(request, title, "本文です。");
  await openItem(page, title);
  // 受け付けた後に、返事だけが届かなかったことにする。
  await page.route("**/api/items/*/go", async (route) => {
    await route.fetch();
    await route.abort();
  });
  await page.getByRole("button", { name: "GO", exact: true }).click();
  // 続けて Enter を押しても出さないよう、確定しない側に移っている。
  await expect(page.getByRole("button", { name: "そのままにする" })).toBeFocused();
  await page.getByRole("button", { name: "第 1 版で出す" }).click();
  await expect(page.getByText("GO を出せたか分かりません。")).toBeVisible();
  await expect(page.getByText("GO 済み・処理待ち").filter({ visible: true }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "GO", exact: true })).toBeHidden();
});
