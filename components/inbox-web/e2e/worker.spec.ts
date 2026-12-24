import { expect, test, type APIRequestContext } from "@playwright/test";
import { fetchItem, login, openItem, uniqueTitle, worker } from "./helpers";

test.beforeEach(async ({ page }) => {
  await login(page);
});

async function task(request: APIRequestContext, text: string): Promise<number> {
  return (await worker(request, "POST", "/tasks", { text, project: "SAYORI" })).id;
}

async function ask(
  request: APIRequestContext,
  taskId: number,
  tool: string,
  input: Record<string, unknown>,
): Promise<number> {
  const call = `toolu_${uniqueTitle("x").replace(/[^A-Za-z0-9]/g, "_")}`;
  return (
    await worker(request, "POST", "/asks", { task_id: taskId, tool_use_id: call, tool, input })
  ).id;
}

test("作業役の質問に、選択と自由記述で答えられる", async ({ page, request }) => {
  const text = uniqueTitle("表示を直して");
  const first = uniqueTitle("どの形にしますか");
  const second = uniqueTitle("題は何にしますか");
  const third = uniqueTitle("どれを含めますか");
  const t = await task(request, text);
  const id = await ask(request, t, "AskUserQuestion", {
    questions: [
      { question: first, options: [{ label: "表", description: "行と列" }, { label: "箇条書き" }] },
      { question: second, options: [{ label: "A" }, { label: "B" }] },
      { question: third, multiSelect: true, options: [{ label: "日付" }, { label: "場所" }] },
    ],
  });

  await openItem(page, first);
  await expect(page.getByText("聞いています", { exact: true }).filter({ visible: true }).first()).toBeVisible();
  const button = page.getByRole("button", { name: "答える", exact: true });
  await expect(button).toBeDisabled();
  await page.getByRole("group", { name: first }).getByLabel("表").check();
  await page.getByRole("group", { name: second }).getByLabel(/自由に書く/).fill("自分で決めた題");
  await expect(button).toBeDisabled();
  await page.getByRole("group", { name: third }).getByLabel("日付").check();
  await page.getByRole("group", { name: third }).getByLabel("場所").check();
  await button.click();
  await expect(page.getByText("答えました。作業役が続きを始めるのを待っています")).toBeVisible();

  const item = await fetchItem(page, id);
  expect(item.worker.answered_via).toBe("browser");
  expect(item.worker.answer).toEqual({
    answers: { [first]: "表", [second]: "自分で決めた題", [third]: "日付, 場所" },
  });

  // 作業から質問へ、質問から作業へ移れる。終わると、結果が作業に出る。
  await worker(request, "POST", `/asks/${id}/resumed`);
  await worker(request, "POST", `/tasks/${t}/finish`, { outcome: "done", text: "直しました。" });
  await page.getByRole("link", { name: "この質問が出た作業を開く" }).click();
  await expect(page.getByRole("heading", { level: 2, name: text })).toBeVisible();
  await expect(page.getByText("直しました。").first()).toBeVisible();
  await expect(page.getByRole("link", { name: first })).toBeVisible();
  await expect(page.getByRole("button", { name: "アーカイブ", exact: true })).toBeVisible();
});

test("操作の全文を見て、許可か却下を選べる", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("公開して"));
  const mark = uniqueTitle("echo");
  const id = await ask(request, t, "Bash", {
    command: `${mark}\n<b>git push</b> origin main`,
    description: "状態を見るだけ",
    timeout: "\u202e001",
    dangerouslyDisableSandbox: true,
  });
  await page.goto(`/?item=${id}`);
  // 2 行目も、説明に無い値も、そのままの文字で見える。
  await expect(page.getByText("<b>git push</b> origin main")).toBeVisible();
  await expect(page.getByText('"dangerouslyDisableSandbox": true')).toBeVisible();
  // 文字の向きを変える文字は、番号で見える。
  await expect(page.getByText('"timeout": "\\u{202e}001"')).toBeVisible();
  await expect(page.getByText("作業役の説明：状態を見るだけ")).toBeVisible();

  await page.getByRole("button", { name: "許可する", exact: true }).click();
  expect((await fetchItem(page, id)).state).toBe("awaiting_go"); // 確かめの 1 段を挟む
  await page.getByRole("button", { name: "やめる" }).click();

  await page.getByRole("button", { name: "却下する", exact: true }).click();
  await page.getByLabel(/理由/).fill("まだ出さない");
  await page.getByRole("button", { name: "実行させない" }).click();
  await expect(page.getByText("却下しました。まだ出さない")).toBeVisible();
  expect((await fetchItem(page, id)).worker.answer).toEqual({ allow: false, reason: "まだ出さない" });

  const other = await ask(request, t, "Bash", { command: "ls" });
  await page.goto(`/?item=${other}`);
  await page.getByRole("button", { name: "許可する", exact: true }).click();
  await page.getByRole("button", { name: "この内容で 1 回だけ許可する" }).click();
  await expect(page.getByText("答えました。作業役が続きを始めるのを待っています")).toBeVisible();
  expect((await fetchItem(page, other)).worker.answer).toEqual({ allow: true });
});

test("先に別の場所で答えていたら、その答えを見せて知らせる", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("消して"));
  const id = await ask(request, t, "Bash", { command: "rm old.txt" });
  await page.goto(`/?item=${id}`);
  await page.getByRole("button", { name: "許可する", exact: true }).click();
  await worker(request, "POST", `/asks/${id}/answer`, { allow: false });
  await page.getByRole("button", { name: "この内容で 1 回だけ許可する" }).click();
  await expect(page.getByText("状態が変わっています")).toBeVisible();
  await expect(page.getByText("却下しました。", { exact: true })).toBeVisible();
  expect((await fetchItem(page, id)).worker.answer).toEqual({ allow: false });
});
