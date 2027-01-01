import { expect, test, type APIRequestContext } from "@playwright/test";
import { INBOX, fetchItem, login, openItem, row, seedNotice, uniqueTitle, worker, withoutTalk } from "./helpers";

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
      { question: first, options: [{ label: "表", description: "行と列", preview: "| a | b |" }, { label: "箇条書き" }] },
      { question: second, options: [{ label: "A" }, { label: "B" }] },
      { question: third, multiSelect: true, options: [{ label: "日付" }, { label: "場所" }] },
    ],
  });

  await openItem(page, first);
  await expect(page.getByText("答え待ち", { exact: true }).filter({ visible: true }).first()).toBeVisible();
  const button = page.getByRole("button", { name: "答える", exact: true });
  await expect(button).toBeDisabled();
  await expect(page.getByText("| a | b |")).toBeVisible();
  await page.getByRole("group", { name: first }).getByLabel("表").check();
  // 選択が使われないことは、選んだ上で書いたときだけ伝える。
  const unused = page.getByText("選んだものは使わず、書いた文だけを送ります。");
  const free = page.getByRole("group", { name: second }).getByLabel(/自由に書く/);
  await free.fill("自分で決めた題");
  await expect(unused).toBeHidden();
  await free.fill("");
  await page.getByRole("group", { name: second }).getByLabel("A").check();
  await expect(unused).toBeHidden();
  await free.fill("自分で決めた題");
  await expect(unused).toBeVisible();
  await expect(free).toHaveAccessibleDescription("選んだものは使わず、書いた文だけを送ります。");
  await expect(button).toBeDisabled();
  await page.getByRole("group", { name: third }).getByLabel("日付").check();
  await page.getByRole("group", { name: third }).getByLabel("場所").check();
  await button.click();
  await expect(page.getByText("続きが始まるのを待っています")).toBeVisible();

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
  const talk = page.getByRole("list", { name: "やりとり" });
  await expect(talk.getByText(first)).toBeVisible();
  await expect(talk.getByRole("link", { name: /これだけを開く/ }).first()).toHaveAttribute(
    "href",
    new RegExp(`item=${id}$`),
  );
  await expect(page.getByRole("button", { name: "片付ける", exact: true })).toBeVisible();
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
  await expect(page.getByText('"timeout": "⟦U+202E⟧001"')).toBeVisible();
  await expect(page.getByText('作業役の説明（正しいとは限りません）："状態を見るだけ"')).toBeVisible();

  await page.getByRole("button", { name: "許可する", exact: true }).click();
  expect((await fetchItem(page, id)).state).toBe("awaiting_go"); // 確かめの 1 段を挟む
  await page.getByRole("button", { name: "そのままにする" }).click();

  await page.getByRole("button", { name: "却下する", exact: true }).click();
  await page.getByLabel(/理由/).fill("まだ出さない");
  await page.getByRole("button", { name: "実行させない" }).click();
  await expect(page.getByText("却下しました。まだ出さない")).toBeVisible();
  expect((await fetchItem(page, id)).worker.answer).toEqual({ allow: false, reason: "まだ出さない" });

  const other = await ask(request, t, "Bash", { command: "ls" });
  await page.goto(`/?item=${other}`);
  await page.getByRole("button", { name: "許可する", exact: true }).click();
  await page.getByRole("button", { name: "この内容で 1 回だけ許可する" }).click();
  await expect(page.getByText("続きが始まるのを待っています")).toBeVisible();
  expect((await fetchItem(page, other)).worker.answer).toEqual({ allow: true });
});

test("先に別の場所で答えていたら、その答えを見せて知らせる", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("消して"));
  const id = await ask(request, t, "Bash", { command: "rm old.txt" });
  await page.goto(`/?item=${id}`);
  await page.getByRole("button", { name: "許可する", exact: true }).click();
  await worker(request, "POST", `/asks/${id}/answer`, { allow: false });
  await page.getByRole("button", { name: "この内容で 1 回だけ許可する" }).click();
  await expect(page.getByText("今の答えは使いません")).toBeVisible();
  await expect(page.getByText("却下しました。", { exact: true })).toBeVisible();
  expect((await fetchItem(page, id)).worker.answer).toEqual({ allow: false });
});

test("Bash 以外の道具は、渡す値を全部そのまま見せる", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("Issue を作って"));
  const id = await ask(request, t, "mcp__x__create", { title: "a", description: "外へ出る本文" });
  await page.goto(`/?item=${id}`);
  await expect(page.getByText('"description": "外へ出る本文"')).toBeVisible();
});

test("答えが入った後の読み直しに失敗しても、失敗とは見せない", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("公開して"));
  const id = await ask(request, t, "Bash", { command: "ls" });
  await page.goto(`/?item=${id}`);
  await page.getByRole("button", { name: "許可する", exact: true }).click();
  await page.route(`**/api/items/${id}`, (route) => route.abort());
  await page.getByRole("button", { name: "この内容で 1 回だけ許可する" }).click();
  await expect(page.getByText("許可しました。").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "許可する", exact: true })).toBeHidden();
  await expect(page.getByText(/を送れ(ませんでした|たか分かりません)/)).toBeHidden();
});

test("作業が失敗すると、残った質問は閉じ、片付けられる", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("調べて"));
  const id = await ask(request, t, "Bash", { command: "ls" });
  await worker(request, "POST", `/tasks/${t}/finish`, { outcome: "failed", text: "できなかった" });
  await page.goto(`/?item=${id}`);
  await expect(page.getByText("作業が終わったため、閉じました。")).toBeVisible();
  await expect(page.getByRole("button", { name: "許可する", exact: true })).toBeHidden();
  await expect(page.getByRole("button", { name: "片付ける", exact: true })).toBeVisible();
});

test("操作の中身が届いていなければ、許可できない", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("公開して"));
  const id = await ask(request, t, "Bash", { command: "ls" });
  await page.route(`**/api/items/${id}`, async (route) => {
    const response = await route.fetch();
    const item = await response.json();
    delete item.worker.shown;
    await route.fulfill({ response, json: item });
  });
  await page.goto(`/?item=${id}`);
  await expect(page.getByText("操作の中身を読めないので")).toBeVisible();
  await expect(page.getByRole("button", { name: "許可する", exact: true })).toBeDisabled();
});

test("時間を空けた確認の予定と、抜けたことが見える", async ({ page, request }) => {
  const text = uniqueTitle("CI を後で確かめて");
  const t = await task(request, text);
  const tool = "mcp__musubi__check_later";
  const command = "gh pr checks 1";
  const id = await ask(request, t, tool, { command, what: "CI の結果" });
  await page.goto(`/?item=${id}`);
  await expect(page.getByText("確認の時刻のたびに")).toBeVisible();
  await page.getByRole("button", { name: "許可する", exact: true }).click();
  await page.getByRole("button", { name: "この作業の確認に許可する" }).click();
  await expect(page.getByText("続きが始まるのを待っています")).toBeVisible();
  await worker(request, "POST", `/asks/${id}/resumed`);
  await worker(request, "POST", "/checks", {
    task_id: t,
    tool_use_id: `check_${t}`,
    after_minutes: 60,
    what: "CI の結果",
    done_when: "成功か失敗",
    command,
  });

  await openItem(page, text);
  await expect(page.getByText(/に続きを確かめます。/)).toBeVisible();
  await expect(page.getByText(/CI の結果（予約）/)).toBeVisible();
  await expect(page.getByText("確認が抜けています", { exact: true })).toBeHidden();

  // 時刻を過ぎたことにする（API の計算は inbox-api の試験で見る）。
  await page.route("**/api/items", async (route) => {
    const response = await route.fetch();
    const list = await response.json();
    for (const item of list.items) if (item.id === t) item.check_late = true;
    await route.fulfill({ response, json: list });
  });
  await page.route(`**/api/items/${t}`, async (route) => {
    const response = await route.fetch();
    const item = await response.json();
    item.worker.check_late = true;
    await route.fulfill({ response, json: item });
  });
  await page.goto(`/?item=${t}`);
  await expect(page.getByText(/予約した確認が抜けています/)).toBeVisible();
  await expect(
    page.getByText("確認が抜けています", { exact: true }).filter({ visible: true }).first(),
  ).toBeVisible();
});

test("結果の表が、狭い画面でも崩れずに読める", async ({ page, request }) => {
  const text = uniqueTitle("一覧を作って\n2 行目");
  const t = await task(request, text);
  const cell = "日本語の長い説明が入っていて、狭い画面では折り返して読む列";
  const result = [
    "**終わりました。**",
    "続きの行",
    "",
    "| 文書 | 中身 | 状態 | 次にすること |",
    "|---|---|---|---|",
    `| [設計](https://example.com/a) | ${cell} | 済み | \`npm test\` |`,
    "",
    "- [x] 確かめた",
    "",
    "<b id=raw>生の HTML</b> ![図](https://example.com/x.png)",
  ].join("\n");
  await worker(request, "POST", `/tasks/${t}/finish`, { outcome: "done", text: result });
  const outside: string[] = [];
  page.on("request", (r) => r.url().includes("example.com") && outside.push(r.url()));

  await page.goto(`/?item=${t}`);
  const shown = page.getByRole("region", { name: "結果", exact: true });
  await expect(shown.getByRole("cell", { name: cell })).toBeVisible();
  await expect(shown.locator("strong")).toHaveText("終わりました。");
  await expect(shown.getByRole("link", { name: "設計" })).toHaveAttribute("rel", /noreferrer/);
  // 生の HTML は文字のまま。画像は読み込まない。
  await expect(shown.getByText("<b id=raw>生の HTML</b> ［画像：図］")).toBeVisible();
  expect(outside).toEqual([]);

  // 列はつぶれず、はみ出す分は表だけが横に動く。画面そのものは横に動かない。
  const widths = await shown.getByRole("cell").evaluateAll((all) => all.map((c) => c.clientWidth));
  expect(Math.min(...widths)).toBeGreaterThan(80);
  const over = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(over).toBeLessThanOrEqual(0);
  if (process.env.SHOTS) {
    await shown.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${process.env.SHOTS}/${test.info().project.name}.png` });
  }
});

test("許可を求める操作は、Markdown として解釈しない", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("操作"));
  const command = "echo '**太字** | a | [x](https://example.com)'";
  const id = await ask(request, t, "Bash", { command });
  await page.goto(`/?item=${id}`);
  await expect(page.locator("pre").filter({ hasText: command })).toBeVisible();
});

test("頼む先を選んで、画面から作業を頼める", async ({ page, request }) => {
  await worker(request, "PUT", "/projects", { names: ["SAYORI"] });
  await withoutTalk(page);
  await page.goto(INBOX);
  const title = uniqueTitle("並びを新しい順にして");
  const note = page.getByText("1 行目は、スマホの通知に出ます。");
  await expect(note).toBeHidden();
  await page.getByLabel("頼む先").selectOption({ label: "作業：SAYORI" });
  await expect(note).toBeVisible();
  await page.getByLabel("頼む", { exact: true }).fill(`${title}\n一覧だけ`);
  await page.getByRole("button", { name: "頼む", exact: true }).click();
  await expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();
  await expect(page.getByText("1〜2 分で始まります。")).toBeVisible();
  const id = Number(new URL(page.url()).searchParams.get("item"));
  const item = await fetchItem(page, id);
  expect([item.kind, item.state, item.body]).toEqual(["worker_task", "requested", `${title}\n一覧だけ`]);

  await page.getByRole("button", { name: "作業を取り消す" }).click();
  await page.getByRole("button", { name: "始まる前に取り消す" }).click();
  await expect(page.getByText("取り消した", { exact: true }).filter({ visible: true }).first()).toBeVisible();
  expect((await fetchItem(page, id)).state).toBe("closed");

  // 次の用件が作業にならないよう、頼む先は戻っている。
  await page.goto(INBOX);
  await expect(page.getByLabel("頼む先")).toHaveValue("");
});

test("作業の様子が分かり、答えた後に次の質問へ移れる", async ({ page, request }) => {
  const text = uniqueTitle("様子を見る");
  const t = await task(request, text);
  const badge = (label: string) =>
    page.getByText(label, { exact: true }).filter({ visible: true }).first();
  await openItem(page, text);
  await expect(badge("準備中")).toBeVisible();
  await worker(request, "PUT", `/tasks/${t}/session`, { session_id: `s-${t}` });
  await worker(request, "POST", `/tasks/${t}/active`);
  await page.goto(`/?item=${t}`);
  await expect(page.getByText(/^最後に動いたのは .+/)).toBeVisible();

  const first = await ask(request, t, "Bash", { command: "a" });
  const other = await task(request, uniqueTitle("別の作業"));
  await ask(request, other, "Bash", { command: "b" });
  await page.goto(`/?item=${t}`);
  await expect(badge("答え待ち")).toBeVisible();
  await page.goto(`/?item=${first}`);
  await expect(page.getByText(text).filter({ visible: true }).first()).toBeVisible();
  await expect(page.getByRole("link", { name: /次の質問/ })).toBeHidden();
  await page.getByRole("button", { name: "許可する", exact: true }).click();
  await page.getByRole("button", { name: "この内容で 1 回だけ許可する" }).click();
  const next = page.getByRole("link", { name: /次の質問（あと \d+ 件）/ });
  await expect(next).toBeVisible();
  await next.click();
  await expect(page).not.toHaveURL(new RegExp(`item=${first}$`));
  await expect(page.getByRole("region", { name: "作業役の質問" })).toBeVisible();
});

test("一覧を、作業だけに絞れる", async ({ page, request }) => {
  const work = uniqueTitle("絞り込みの作業");
  const notice = uniqueTitle("絞り込みの知らせ");
  await task(request, work);
  await seedNotice(request, notice, "本文");
  await page.goto(INBOX);
  await expect(row(page, notice)).toBeVisible();
  await page.getByLabel("作業だけ").check();
  await expect(row(page, work)).toBeVisible();
  await expect(row(page, notice)).toBeHidden();
});

test("終わった作業の続きを頼める", async ({ page, request }) => {
  await worker(request, "PUT", "/projects", { names: ["SAYORI"] });
  const text = uniqueTitle("一覧を直して");
  const t = await task(request, text);
  await page.goto(`/?item=${t}`);
  await expect(page.getByRole("button", { name: "作業を取り消す" })).toBeVisible();
  await expect(page.getByLabel("続きを頼む")).toBeHidden();
  await worker(request, "POST", `/tasks/${t}/finish`, { outcome: "done", text: "直しました" });
  await page.goto(`/?item=${t}`);
  const more = uniqueTitle("ここも直して");
  await expect(page.getByText("1 行目は、スマホの通知に出ます。")).toBeVisible();
  await page.getByLabel("続きを頼む").fill(more);
  await page.getByRole("button", { name: "続きを頼む", exact: true }).click();
  await expect(page.getByRole("heading", { name: more, level: 2 })).toBeVisible();
  await expect(page).not.toHaveURL(new RegExp(`item=${t}$`));
  await expect(page.getByText("1〜2 分で始まります。")).toBeVisible();
  await page.getByRole("link", { name: text }).filter({ visible: true }).last().click();
  await expect(page).toHaveURL(new RegExp(`item=${t}$`));
});

test("動いている作業に文を送り、終わったらどうするかを選べる", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("並びを直して"));
  await page.goto(`/?item=${t}`);
  await expect(page.getByRole("button", { name: "作業を取り消す" })).toBeVisible();
  await expect(page.getByLabel("作業に送る")).toBeHidden(); // 作業役が始めるまで
  await worker(request, "PUT", `/tasks/${t}/end`, { ahead: true, choice: true });
  await page.goto(`/?item=${t}`);

  const field = page.getByLabel("作業に送る");
  const thread = page.getByRole("list", { name: "やりとり" });
  await field.fill("いらない文");
  await page.getByRole("button", { name: "送る", exact: true }).click();
  await expect(field).toHaveValue("");
  await thread.getByRole("button", { name: "取り下げる" }).click();
  await expect(thread.getByText("取り下げました。")).toBeVisible();
  await field.fill("幅が狭い時も見て");
  await field.press("Control+Enter");
  await expect(thread.getByText("未読")).toBeVisible();

  const end = page.getByRole("group", { name: "終わったら" });
  await expect(end.getByRole("button", { name: "Draft PRまで出す" })).toHaveAttribute("aria-pressed", "true");
  await end.getByRole("button", { name: "出す前に聞く" }).click();
  await expect(end.getByRole("button", { name: "出す前に聞く" })).toHaveAttribute("aria-pressed", "true");

  const { texts } = await worker(request, "POST", `/tasks/${t}/texts/take`, { close: false });
  expect(texts.map((one: { text: string }) => one.text)).toEqual(["幅が狭い時も見て"]);
  await page.reload();
  await expect(thread.getByText("幅が狭い時も見て")).toBeVisible();
  await expect(thread.getByText("未読")).toBeHidden();

  // 送る前に終わっても、書いた文は消えない。
  await field.fill("緑で");
  await worker(request, "POST", `/tasks/${t}/finish`, { outcome: "done", text: "直しました" });
  await page.getByRole("button", { name: "送る", exact: true }).click();
  await expect(page.getByText("作業が終わる所なので、送れませんでした。")).toBeVisible();
  await expect(page.getByLabel("続きを頼む")).toHaveValue("緑で");
});

test("どこまで任せるかを 3 つから選べて、聞かずに続けた所が見える", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("一覧が止まらないようにする"));
  await worker(request, "PUT", `/tasks/${t}/end`, { ahead: false, choice: true, until: "change" });
  await worker(request, "POST", `/tasks/${t}/steps`, { report: "原因は、読み直しの重なりでした。", next: ["重なりを防ぐ"] });
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto(`/?item=${t}`);
  const thread = page.getByRole("list", { name: "やりとり" });
  await expect(thread.getByText("原因は、読み直しの重なりでした。")).toBeVisible();
  await expect(thread.getByText("続けて：重なりを防ぐ")).toBeVisible();

  const far = page.getByRole("group", { name: "どこまで" });
  await expect(far.getByRole("button", { name: "直すまで" })).toHaveAttribute("aria-pressed", "true");
  const boxes = await Promise.all((await far.getByRole("button").all()).map((button) => button.boundingBox()));
  expect(new Set(boxes.map((box) => box?.y)).size).toBe(1); // 狭くても、1 行に並ぶ
  expect(Math.max(...boxes.map((box) => (box?.x ?? 0) + (box?.width ?? 0)))).toBeLessThanOrEqual(360);
  await far.getByRole("button", { name: "調べるだけ" }).click();
  await expect(far.getByRole("button", { name: "調べるだけ" })).toHaveAttribute("aria-pressed", "true");
  expect((await fetchItem(page, t)).worker.until).toBe("report");
});

test("GitHub に出すかを聞く所の最初に、聞かずに続けたことが出る", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("一覧が止まらないようにする"));
  const input = { title: "題", body: "本文です", files: "a.py", 聞かずに続けたこと: ["重なりを防ぐ"], 残り: ["説明を直す"] };
  const { id } = await worker(request, "POST", "/asks", { task_id: t, tool_use_id: `publish-${t}`, tool: "publish", input });
  await page.goto(`/?item=${id}`);
  await expect(page.getByText("聞かずに続けたこと", { exact: true })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: /^重なりを防ぐ$/ })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: /^説明を直す$/ })).toBeVisible();
  await expect(page.locator("pre")).toContainText(/^作業役の変更を GitHub に出す/);
});

test("「作業」で、本人の番・途中のもの・終わったものに分かれる", async ({ page, request }) => {
  await worker(request, "PUT", "/projects", { names: ["SAYORI"] });
  const running = uniqueTitle("動いている作業");
  const ended = uniqueTitle("終わった作業");
  const question = uniqueTitle("どちらにしますか");
  const notice = uniqueTitle("作業でない知らせ");
  const t = await task(request, running);
  await ask(request, t, "AskUserQuestion", {
    questions: [{ question, options: [{ label: "A" }, { label: "B" }] }],
  });
  const done = await task(request, ended);
  await worker(request, "POST", `/tasks/${done}/finish`, { outcome: "done", text: "直しました" });
  await seedNotice(request, notice, "本文");

  await page.goto(INBOX);
  await expect(row(page, notice)).toBeVisible();
  const tab = page.getByRole("navigation", { name: "画面" }).getByRole("link", { name: /^作業/ });
  await expect(tab).toHaveAccessibleName(/待っているもの \d+ 件/);
  await tab.click();
  await expect(tab).toHaveAttribute("aria-current", "page");
  const group = (name: string) => page.getByRole("region", { name, exact: true });
  const line = (name: string, title: string) =>
    group(name).getByRole("listitem").filter({ hasText: title });
  await expect(line("途中", running)).toContainText("答え待ち");
  await expect(line("終わった", ended)).toContainText("済んだ");
  await expect(line("あなたの番", question)).toContainText("答え待ち");
  await expect(page.getByText(notice)).toHaveCount(0);

  // 質問から作業へ移っても、戻る先は「作業」のまま。
  await line("あなたの番", question).getByRole("button").click();
  await page.getByRole("link", { name: "この質問が出た作業を開く" }).click();
  await expect(page.getByRole("heading", { level: 2, name: running })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`view=work&item=${t}$`));

  // 終わった作業は、ここからも片付けられる。
  await page.goto("/?view=work");
  await page.getByRole("button", { name: `片付ける：${ended}` }).click();
  await expect(line("終わった", ended)).toHaveCount(0);
});

test("動いている作業を、画面から止められる", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("途中で止める"));
  await worker(request, "PUT", `/tasks/${t}/session`, { session_id: `s-${t}` });
  await page.goto(`/?view=work&item=${t}`);
  await page.getByRole("button", { name: "作業を取り消す" }).click();
  await page.getByRole("button", { name: "途中で止める", exact: true }).click();
  await expect(page.getByText("取り消した", { exact: true }).filter({ visible: true }).first()).toBeVisible();
  expect((await fetchItem(page, t)).state).toBe("closed");
  // 「作業」には、文を書く欄を出さない。
  await page.goto("/?view=work");
  await expect(page.getByRole("region", { name: "あなたの番", exact: true })).toBeVisible();
  await expect(page.locator("textarea")).toHaveCount(0);
});

test("「作業」を読めないときは、作業が無いのと区別して出す", async ({ page }) => {
  await page.route("**/api/items", (r) => r.fulfill({ status: 500, body: "{}" }));
  await page.goto("/?view=work");
  await expect(page.getByText("一覧を読み込めませんでした。")).toBeVisible();
  await expect(page.getByRole("region", { name: "途中" })).toHaveCount(0);
});

test("作業のページで、頼んだことから結果までを 1 つのやりとりで見て、その場で答えられる", async ({
  page,
  request,
}) => {
  const text = uniqueTitle("やりとりの作業");
  const question = uniqueTitle("どこに残しますか");
  const command = uniqueTitle("git push");
  const t = await task(request, text);
  const first = await ask(request, t, "AskUserQuestion", {
    questions: [{ question, options: [{ label: "端末" }, { label: "サーバ" }] }],
  });
  await page.goto(`/?view=work&item=${t}`);
  const talk = page.getByRole("list", { name: "やりとり" });
  await page.getByRole("link", { name: "答え待ちの質問へ" }).click();
  await expect(talk.getByRole("group", { name: question })).toBeInViewport();
  await talk.getByLabel("端末").check();
  await talk.getByRole("button", { name: "答える" }).click();
  // 知らせの文は読み上げにだけ残る。目には、その場に出た自分の答えで分かる。
  await expect(page.getByRole("status").filter({ hasText: "答えを送りました。" })).toHaveCount(1);
  await expect(talk.getByText("端末", { exact: true })).toBeInViewport();
  await expect(page.getByText("続きが始まるのを待っています")).toBeVisible();
  expect((await fetchItem(page, first)).worker.answer).toEqual({ answers: { [question]: "端末" } });

  // 許可は、操作の全文を見せたうえで、確かめの 1 段を挟む。
  await worker(request, "POST", `/asks/${first}/resumed`);
  const second = await ask(request, t, "Bash", { command, description: "出す" });
  await page.goto(`/?view=work&item=${t}`);
  await expect(talk.locator("pre").filter({ hasText: command })).toBeVisible();
  await talk.getByRole("button", { name: "許可する", exact: true }).click();
  expect((await fetchItem(page, second)).state).toBe("awaiting_go");
  await talk.getByRole("button", { name: "この内容で 1 回だけ許可する" }).click();
  await expect(talk.getByText("許可しました。")).toBeVisible();
  // 終わった許可はたたむ。押せば、全文がまた見える。
  await expect(talk.locator("pre").filter({ hasText: command })).toBeHidden();
  await talk.locator("summary").click();
  await expect(talk.locator("pre").filter({ hasText: command })).toBeVisible();

  await worker(request, "POST", `/asks/${second}/resumed`);
  await worker(request, "POST", `/tasks/${t}/finish`, { outcome: "done", text: "残しました。" });
  await page.goto(`/?view=work&item=${t}`);
  await expect(talk.getByText("許可しました。")).toBeVisible();
  const said = await talk.getByRole("listitem").allInnerTexts();
  const order = [text, question, "端末", "許可しました。", "残しました。"].map((part) =>
    said.findIndex((one) => one.includes(part)),
  );
  expect(order).toEqual([0, 1, 2, 4, 5]);
});

test("作業のページで質問の中身を読めないときは、答えさせずに、そう出す", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("読めない質問の作業"));
  const id = await ask(request, t, "Bash", { command: "ls" });
  await page.route(`**/api/items/${id}`, (route) => route.abort());
  await page.goto(`/?view=work&item=${t}`);
  await expect(page.getByText("中身を読み込めませんでした。")).toBeVisible();
  await expect(page.getByRole("button", { name: "許可する", exact: true })).toHaveCount(0);
});

test("作業のページで答えた後の読み直しに失敗しても、失敗とは見せない", async ({ page, request }) => {
  const t = await task(request, uniqueTitle("読み直せない作業"));
  await ask(request, t, "Bash", { command: "ls" });
  await page.goto(`/?view=work&item=${t}`);
  await page.getByRole("button", { name: "許可する", exact: true }).click();
  await page.route(`**/api/items/${t}`, (route) => route.abort());
  await page.getByRole("button", { name: "この内容で 1 回だけ許可する" }).click();
  await expect(page.getByText("許可しました。").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "許可する", exact: true })).toBeHidden();
  await expect(page.getByText(/を送れ(ませんでした|たか分かりません)/)).toBeHidden();
});
