import { expect, test, type Locator, type Page } from "@playwright/test";
import { deliverResult, fetchItem, login, openItem, seedApproval, uniqueTitle, withoutTalk, worker } from "./helpers";

test.beforeEach(async ({ page }) => {
  await withoutTalk(page);
  await login(page);
});

const ask = (page: Page) => page.getByLabel("頼む", { exact: true });

/** 変換を確定する Enter。Chrome は変換中として届け、Safari は確定の後に keyCode 229 で届ける。 */
async function confirmConversion(field: Locator) {
  for (const init of [{ isComposing: true }, { keyCode: 229 }]) {
    for (const ctrlKey of [false, true]) {
      await field.dispatchEvent("keydown", { key: "Enter", bubbles: true, ctrlKey, ...init });
    }
  }
}

/** 送る操作（POST）を数える。 */
function countPosts(page: Page) {
  const sent: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST") sent.push(new URL(r.url()).pathname);
  });
  return sent;
}

test("「頼む」は Ctrl+Enter で送る。Enter は改行で、変換の確定でも送らない", async ({ page }) => {
  const sent = countPosts(page);
  const title = uniqueTitle("Enterで送らない");
  await ask(page).press("Control+Enter"); // 空の間は、何も起きない
  await ask(page).fill(title);
  await confirmConversion(ask(page));
  await ask(page).press("Enter");
  await ask(page).pressSequentially("2 行目");
  await expect(ask(page)).toHaveValue(`${title}\n2 行目`);
  expect(sent).toEqual([]);

  await ask(page).press("Control+Enter");
  await expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();
  expect(sent).toEqual(["/api/requests"]);
});

test("用件と作業の続きも、Ctrl+Enter だけで送る", async ({ page, request }) => {
  const title = uniqueTitle("続きの送り方");
  await ask(page).fill(title);
  await ask(page).press("Meta+Enter");
  await expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();
  const id = Number(new URL(page.url()).searchParams.get("item"));
  await deliverResult(request, id, "requested", "done", "入れました。");
  await page.reload();

  const sent = countPosts(page);
  const more = page.getByLabel("続きを書く");
  await more.fill("16 時から");
  await more.press("Enter");
  await expect(more).toHaveValue("16 時から\n");
  expect(sent).toEqual([]);
  await more.press("Control+Enter");
  await expect(page.getByText("受け付けました。結果が返るのを待っています")).toBeVisible();
  expect(sent).toEqual([`/api/items/${id}/followups`]);
});

test("質問の答えは、選択肢の上の Enter では送らない", async ({ page, request }) => {
  const question = uniqueTitle("どちらにしますか");
  const task = await worker(request, "POST", "/tasks", { text: "x", project: "SAYORI" });
  const { id } = await worker(request, "POST", "/asks", {
    task_id: task.id,
    tool_use_id: `toolu_${crypto.randomUUID()}`,
    tool: "AskUserQuestion",
    input: { questions: [{ question, options: [{ label: "表" }, { label: "箇条書き" }] }] },
  });
  await openItem(page, question);
  const sent = countPosts(page);
  const choice = page.getByRole("group", { name: question }).getByLabel("表");
  await choice.check();
  await choice.press("Enter");
  const free = page.getByLabel(/自由に書く/);
  await free.fill("どちらも");
  await free.press("Enter");
  await expect(free).toHaveValue("どちらも\n");
  expect(sent).toEqual([]);
  await free.press("Control+Enter");
  await expect(page.getByText("答えました。作業役が続きを始めるのを待っています")).toBeVisible();
  expect((await fetchItem(page, id)).worker.answer).toEqual({ answers: { [question]: "どちらも" } });
});

test("確かめの 1 段は、理由の欄の Ctrl+Enter では進まない", async ({ page, request }) => {
  const title = uniqueTitle("閉じる理由");
  const { id } = await seedApproval(request, title, "下書き");
  await openItem(page, title);
  const sent = countPosts(page);
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  await page.getByLabel("閉じる理由").fill("済んだ");
  await page.getByLabel("閉じる理由").press("Control+Enter");
  await expect(page.getByRole("button", { name: "出さずに閉じる" })).toBeVisible();
  await page.getByRole("button", { name: "やめる" }).click();
  await page.getByRole("button", { name: "差し戻す", exact: true }).click();
  await page.getByLabel("直してほしい点").fill("短く");
  await page.getByLabel("直してほしい点").press("Control+Enter");
  await expect(page.getByRole("button", { name: "この内容で差し戻す" })).toBeVisible();
  expect(sent).toEqual([]);
  expect((await fetchItem(page, id)).state).toBe("awaiting_go");
});
