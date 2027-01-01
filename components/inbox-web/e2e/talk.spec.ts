import { expect, test, type Page } from "@playwright/test";
import { fetchItem, login, uniqueTitle, worker } from "./helpers";

// 会話は 1 つしか無く、並んで動く試験の間で分けられない。ここでは会話の中身だけを作り物にして、
// 画面の動きを見る。本物の受信箱とのやりとりは、zz-talk.spec.ts で 1 回だけ通す。
const now = Math.floor(Date.now() / 1000);
const said = (id: number, text: string, more = {}) => ({
  id, role: "human", text, state: "done", model: "sonnet", turn: id, created_at: now, decisions: [], did: [], ...more,
});
const answered = (id: number, turn: number, text: string) => ({ ...said(id, text), role: "claude", turn });
const empty = {
  messages: [] as ReturnType<typeof said>[], asks: [] as unknown[], more: false, model: "sonnet", live: "", here: true,
  limits: { five_hour: null, seven_day: null } as Record<string, unknown>,
};

/** 会話の中身を決めて、「話す」を開く。中身は、後から書き換えられる。 */
async function open(page: Page, state: typeof empty) {
  await page.route(/\/api\/talk(\?|$)/, (route) => route.fulfill({ json: state }));
  await login(page);
  await page.goto("/");
}
const field = (page: Page) => page.getByLabel("話す", { exact: true }).and(page.locator("textarea"));

test("書いた文は Ctrl+Enter で送る。書く欄は、切り替えの上に見えたままになる", async ({ page }) => {
  const long = Array.from({ length: 30 }, (_, i) => said(i + 1, `前の文 ${i + 1}`));
  await open(page, { ...empty, messages: long });
  await expect(page.getByText("前の文 30", { exact: true })).toBeInViewport();
  const send = page.getByRole("button", { name: "送る" });
  await expect(send).toBeInViewport({ ratio: 1 });
  const bar = (await page.getByRole("navigation", { name: "画面" }).boundingBox())!;
  const button = (await send.boundingBox())!;
  const apart = button.y + button.height <= bar.y || button.x >= bar.x + bar.width;
  expect(apart).toBe(true);
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);

  const posts: unknown[] = [];
  await page.route("**/api/talk/messages", (route) => {
    posts.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: { id: 99 } });
  });
  await field(page).fill("牛乳を買うって覚えといて");
  await field(page).press("Enter");
  expect(posts).toEqual([]);
  await page.getByLabel("モデル").selectOption("opus");
  await field(page).press("Control+Enter");
  await expect(field(page)).toHaveValue("");
  expect(posts).toEqual([expect.objectContaining({ text: "牛乳を買うって覚えといて", model: "opus" })]);
});

test("ほかの画面から戻っても、いちばん新しい回の先頭が見える", async ({ page }) => {
  const lines = Array.from({ length: 60 }, (_, i) => `${i + 1} 行目`).join("\n\n");
  const messages = Array.from({ length: 20 }, (_, i) => said(i + 1, `前の文 ${i + 1}`));
  messages.push(said(21, "いちばん新しい文"), answered(22, 21, `返事の始まり\n\n${lines}\n\n返事の終わり`));
  await open(page, { ...empty, messages });
  // ほかの画面では、本物と同じく、最後の 1 つ分だけが返る。
  await page.route(/\/api\/talk\?limit=1$/, (route) =>
    route.fulfill({ json: { ...empty, messages: messages.slice(-1), more: true } }),
  );
  const first = page.getByText("いちばん新しい文", { exact: true });
  const shows = async () => {
    await expect(first).toBeInViewport({ ratio: 1 });
    await expect(page.getByText("返事の始まり", { exact: true })).toBeInViewport();
    await expect(page.getByText("前の文 1", { exact: true })).not.toBeInViewport();
    await expect(page.getByText("返事の終わり", { exact: true })).not.toBeInViewport();
  };
  await shows();
  const tabs = page.getByRole("navigation", { name: "画面" });
  for (let i = 0; i < 2; i++) {
    await page.getByText("返事の終わり", { exact: true }).scrollIntoViewIfNeeded();
    await expect(first).not.toBeInViewport();
    const small = page.waitForResponse(/\/api\/talk\?limit=1$/);
    await tabs.getByRole("link", { name: "受信箱" }).click();
    await small;
    await tabs.getByRole("link", { name: "話す" }).click();
    await shows();
  }

  // 開いている間に増えた文は、今までどおり、いちばん下に見せる。
  messages.push(said(23, "後から増えた文"));
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange"))); // すぐに読み直させる
  await expect(page.getByText("後から増えた文", { exact: true })).toBeInViewport();
});

test("主なボタンは橙の枠で、下の縁だけ厚い。押しても高さが変わらず、周りの物を動かさない", async ({ page }) => {
  await open(page, empty);
  const send = page.getByRole("button", { name: "送る" });
  const model = page.getByLabel("モデル");
  await expect(send).toHaveCSS("border-bottom-width", "1px"); // 押せない間は、厚くしない
  const before = [await send.boundingBox(), await model.boundingBox()];
  await field(page).fill("牛乳を買う");
  await expect(send).toHaveCSS("border-bottom-width", "4px");
  await expect(send).toHaveCSS("color", "rgb(240, 135, 36)");
  await expect(send).toHaveCSS("background-color", "rgb(11, 6, 7)");
  expect([await send.boundingBox(), await model.boundingBox()]).toEqual(before);
  expect(before[0]!.height).toBeGreaterThanOrEqual(44);
  await send.hover();
  await page.mouse.down();
  await expect(send).toHaveCSS("border-bottom-width", "1px");
  expect([await send.boundingBox(), await model.boundingBox()]).toEqual(before);
  await page.mouse.move(0, 0); // 外で離せば、送らない
  await page.mouse.up();
  await expect(field(page)).toHaveValue("牛乳を買う");
});

test("したことが返事の下に出て、そこから取り消せる", async ({ page, request }) => {
  const text = uniqueTitle("話すから止める");
  const task = await worker(request, "POST", "/tasks", { text, project: "SAYORI" });
  const did = { id: task.id, kind: "worker_task", state: "running", title: text, what: [], undo: `/api/worker/tasks/${task.id}/cancel` };
  await open(page, { ...empty, messages: [said(1, "直して", { did: [did] }), answered(2, 1, "始めました。")] });
  const list = page.getByRole("list", { name: "したこと" });
  await expect(list.getByRole("link", { name: text })).toHaveAttribute("href", `/?view=talk&item=${task.id}`);
  await list.getByRole("button", { name: "取り消す" }).click();
  expect((await fetchItem(page, task.id)).state).not.toBe("closed"); // 1 回目では、まだ止めない
  await list.getByRole("button", { name: "作業を止める" }).click();
  await expect.poll(async () => (await fetchItem(page, task.id)).state).toBe("closed");
});

test("話題ごとに返事が分かれ、離れた返事には元の文が付く。話題は押して直せる", async ({ page }) => {
  const reply = (id: number, topic: string, answers: number[], text: string, more = {}) => ({
    ...answered(id, 1, text), topic, answers, new: false, ...more,
  });
  const decided = { decisions: [{ id: 5, text: "目次を付ける", dropped: false }] };
  const messages = [
    said(1, "ブログに目次を付けて", decided),
    said(2, "机の配線は？", { turn: 1 }),
    reply(3, "ブログ", [1], "付けます", { new: true }),
    reply(4, "ブログ", [2], "裏までです"),
  ];
  await open(page, { ...empty, messages });
  await page.route("**/api/talk/topics", (route) => route.fulfill({ json: ["ブログ", "机の配線"] }));
  const fixes: unknown[] = [];
  await page.route("**/api/talk/messages/4/topic", (route) => {
    fixes.push(route.request().postDataJSON());
    messages[3] = { ...messages[3], topic: "机の配線" } as (typeof messages)[number];
    return route.fulfill({ json: { topic: "机の配線" } });
  });
  const items = page.getByRole("list", { name: "やりとり" }).locator("> li");
  await expect(items).toHaveCount(5);
  await expect(items.nth(2).getByRole("button", { name: /^元の文：\s*ブログに目次を付けて$/ })).toBeVisible();
  await expect(items.nth(2).getByText("新しい話題")).toBeVisible();
  await expect(items.nth(3).getByText("決めたこと：目次を付ける")).toBeVisible();
  await expect(items.nth(4).getByRole("button", { name: /^元の文：\s*机の配線は？$/ })).toBeVisible();

  const label = items.nth(4).getByRole("button", { name: /^話題：/ });
  expect((await label.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await label.click();
  const menu = page.getByRole("dialog", { name: "話題を直す" });
  await expect(menu.getByLabel("新しい話題の名前")).not.toBeFocused(); // スマホのキーボードを出さない
  await expect(menu.getByRole("button", { name: "ブログ", exact: true })).toHaveCount(0); // 今の話題は出さない
  await menu.getByRole("button", { name: "机の配線", exact: true }).click();
  await expect(menu).toHaveCount(0);
  await expect(label).toBeFocused();
  await expect(label).toHaveAccessibleName(/^話題：机の配線/);
  expect(fixes).toEqual([{ name: "机の配線" }]);

  await label.click();
  const name = menu.getByLabel("新しい話題の名前");
  const right = menu.getByRole("button", { name: "直す", exact: true });
  await expect(right).toHaveCSS("border-top-width", "1px"); // 押せない間も、枠が見える
  await name.fill("配線");
  await expect(right).toHaveCSS("border-bottom-width", "4px");
  await name.press("Enter");
  expect(fixes).toHaveLength(1);
  await name.press("Control+Enter");
  await expect(menu).toHaveCount(0);
  expect(fixes[1]).toEqual({ name: "配線" });
});

test("途中で送った文と返事は、届いた順のまま並ぶ。切れた文は、文ごとに送り直せる", async ({ page }) => {
  const reply = (id: number, topic: string, answers: number[], text: string) => ({
    ...answered(id, 1, text), topic, answers, new: false,
  });
  const state = {
    ...empty,
    live: "続き",
    messages: [
      said(1, "資料を探して", { state: "working" }),
      reply(2, "面談", [1], "探します"),
      said(3, "牛乳も", { state: "working", turn: 1 }),
      reply(4, "買い物", [3], "足しました"),
      reply(5, "面談", [1], "見つけました"),
    ],
  };
  await open(page, state);
  const items = page.getByRole("list", { name: "やりとり" }).locator("> li");
  await expect(items).toHaveCount(6); // 最後は、書いている途中の返事
  for (const [n, text] of ["資料を探して", "探します", "牛乳も", "足しました", "見つけました"].entries()) {
    await expect(items.nth(n)).toContainText(text);
  }
  await expect(items.nth(4).getByRole("button", { name: /^元の文：\s*資料を探して$/ })).toBeVisible();

  const sent: { text: string }[] = [];
  await page.route("**/api/talk/messages", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: { id: 9 } });
  });
  for (const m of state.messages) if (m.state === "working") m.state = "cut";
  state.live = "";
  await page.reload();
  const milk = page.getByRole("group", { name: "牛乳も" });
  await milk.getByRole("button", { name: "もう一度送る" }).click();
  await milk.getByRole("button", { name: "同じ文を、もう一度送る" }).click();
  await expect.poll(() => sent.map((m) => m.text)).toEqual(["牛乳も"]);
});

test("どこまで任せたかが札で出て、押すと変えられる", async ({ page, request }) => {
  const text = uniqueTitle("一覧が止まらないようにする");
  const task = await worker(request, "POST", "/tasks", { text, project: "SAYORI" });
  await worker(request, "PUT", `/tasks/${task.id}/end`, { ahead: false, choice: true, until: "change" });
  const state = (until: string) => {
    const did = { id: task.id, kind: "worker_task", state: "running", title: text, what: [], undo: `/api/worker/tasks/${task.id}/cancel`, until, choice: true, open: true, goes_on: [] };
    return { ...empty, messages: [said(1, "調べて", { did: [did] }), answered(2, 1, "始めました。")] };
  };
  await open(page, state("change"));
  const list = page.getByRole("list", { name: "したこと" });
  await list.getByRole("button", { name: /^どこまで：直すまで/ }).click();
  const menu = page.getByRole("dialog", { name: "どこまで任せる？" });
  await expect(menu.getByRole("button", { name: /^直すまで/ })).toHaveAttribute("aria-pressed", "true");
  await page.route(/\/api\/talk(\?|$)/, (route) => route.fulfill({ json: state("report") }));
  await menu.getByRole("button", { name: /^調べるだけ/ }).click();
  await expect(menu).toBeHidden();
  await expect(list.getByRole("button", { name: /^どこまで：調べるだけ/ })).toBeFocused();
  expect((await fetchItem(page, task.id)).worker.until).toBe("report");
});

test("作業に伝えた文は、読まれる前だけ「取り下げる」で戻せる", async ({ page }) => {
  const did = (text: string) => ({
    id: 9001, kind: "worker_task", state: "running", title: "幅が狭い時も見て", what: [], text, undo: text === "unread" ? "/api/worker/texts/3/withdraw" : null,
  });
  const state = (text: string) => ({ ...empty, messages: [said(1, "幅が狭い時も見て", { did: [did(text)] }), answered(2, 1, "伝えました。")] });
  await open(page, state("unread"));
  await page.route("**/api/worker/texts/3/withdraw", async (route) => {
    await page.route(/\/api\/talk(\?|$)/, (next) => next.fulfill({ json: state("withdrawn") }));
    await route.fulfill({ json: {} });
  });
  const row = page.getByRole("list", { name: "したこと" }).getByRole("listitem");
  await expect(row).toContainText("未読");
  await row.getByRole("button", { name: "取り下げる" }).click();
  await row.getByRole("group").getByRole("button", { name: "取り下げる" }).click();
  await expect(row).toContainText("取り下げた");
  await expect(row.getByRole("button")).toHaveCount(0);
});

test("「取り消す」は、文の長さに関わらず、文の次の行に出る。確認が開いても、はみ出さない", async ({ page }) => {
  const long = "定例の予定を、来週の水曜の午後に移して、終わりの時刻も 30 分だけ遅らせて、場所も書き直す";
  const did = [1, 2].map((id) => ({
    id: 9000 + id, kind: "worker_task", state: "running", title: id === 1 ? "短い作業" : long, what: [], undo: `/api/worker/tasks/${9000 + id}/cancel`,
  }));
  const decisions = [{ id: 1, text: "夜は送らない", dropped: false }, { id: 2, text: long, dropped: false }];
  await open(page, { ...empty, messages: [said(1, "直して", { did, decisions }), answered(2, 1, "始めました。")] });
  const rows = page.getByRole("list", { name: "したこと" }).getByRole("listitem");
  await expect(rows).toHaveCount(4);
  for (const width of [1280, 390, 320]) {
    await page.setViewportSize({ width, height: 700 });
    for (const row of await rows.all()) {
      const text = (await row.getByRole("paragraph").boundingBox())!;
      const undo = (await row.getByRole("button", { name: "取り消す" }).boundingBox())!;
      expect(undo.y).toBeGreaterThanOrEqual(text.y + text.height - 1);
      expect(Math.abs(undo.x - text.x)).toBeLessThan(2);
      expect(undo.height).toBeGreaterThanOrEqual(44);
    }
    const first = rows.first();
    // 左の帯は 1 件ずつに付く。件の間は 1 行分空き、そこで帯が切れる。
    const above = (await first.boundingBox())!;
    const gap = (await rows.nth(1).boundingBox())!.y - (above.y + above.height);
    expect(gap).toBeGreaterThanOrEqual(24);
    expect(gap).toBeLessThanOrEqual(32);
    await first.getByRole("button", { name: "取り消す" }).click();
    const row = (await first.boundingBox())!;
    const asking = (await first.getByRole("group").boundingBox())!;
    expect(asking.x).toBeGreaterThanOrEqual(row.x);
    expect(asking.x + asking.width).toBeLessThanOrEqual(row.x + row.width + 1);
    expect(asking.y + asking.height).toBeLessThanOrEqual(row.y + row.height + 1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await first.getByRole("button", { name: "そのままにする" }).click();
  }
});

test("利用枠の残りを出す。押すと、いつの値かも出る。分からなければ「不明」", async ({ page }) => {
  const week = { used: 0.413, resets_at: now + 90_000, seen_at: now, state: "now" };
  await open(page, { ...empty, limits: { five_hour: null, seven_day: week } });
  const limits = page.getByRole("button", { name: /利用枠/ });
  await expect(limits).toHaveAccessibleName(/5 時間\s*不明\s*週\s*58%/);
  await limits.click();
  await expect(page.getByText(/^週は .+ に戻る（.+ 時点）$/)).toBeVisible();
});

test("古い利用枠は、時刻を付けて残す。戻る時刻を過ぎたら「リセット」", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  const five = { used: 0.23, resets_at: now + 3000, seen_at: now - 5000, state: "old" };
  const week = { used: 0.413, resets_at: now - 60, seen_at: now - 90_000, state: "reset" };
  await open(page, { ...empty, limits: { five_hour: five, seven_day: week } });
  const limits = page.getByRole("button", { name: /利用枠/ });
  await expect(limits).toHaveAccessibleName(/5 時間\s*77%\s*.+ 時点\s*週\s*リセット$/);
  // 折り返すと、数字や「リセット」が欄の左端から始まる。
  const indents = () => limits.locator("b").evaluateAll((all) => all.map((b) => b.getBoundingClientRect().left - b.parentElement!.getBoundingClientRect().left));
  for (const indent of await indents()) expect(indent).toBeGreaterThan(10);
  await limits.click();
  await expect(page.getByText(/^5 時間は .+ に戻る、週は .+ に戻った（.+ 時点）$/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

test("会話役が止まると、「受信箱」に「頼む」欄が出る。戻ると消える", async ({ page }) => {
  const state = { ...empty, here: false };
  await open(page, state);
  await expect(page.getByText("会話役が止まっています。")).toBeVisible();
  await field(page).fill("書きかけ");
  await expect(page.getByRole("button", { name: "送る" })).toBeDisabled();
  await page.getByRole("link", { name: "受信箱の「頼む」" }).click();
  await expect(page.getByLabel("頼む", { exact: true })).toBeVisible();
  state.here = true;
  await page.reload();
  await expect(page.getByLabel("作業だけ")).toBeVisible();
  await expect(page.getByLabel("頼む", { exact: true })).toHaveCount(0);
});

test("送っている間に書き足した文は、消えない", async ({ page }) => {
  await open(page, empty);
  let answer = () => {};
  const held = new Promise<void>((resolve) => (answer = resolve));
  await page.route("**/api/talk/messages", async (route) => {
    await held;
    await route.fulfill({ status: 201, json: { id: 99 } });
  });
  await field(page).fill("1 つ目");
  const sent = page.waitForResponse("**/api/talk/messages");
  await field(page).press("Control+Enter");
  await field(page).fill("1 つ目の続き");
  answer();
  await sent;
  await expect(page.getByRole("button", { name: "送る" })).toBeEnabled();
  await expect(field(page)).toHaveValue("1 つ目の続き");
});

test("送れたか分からない文は、ほかの画面から戻って送り直しても、同じ文として送る", async ({ page }) => {
  await open(page, empty);
  const keys: string[] = [];
  await page.route("**/api/talk/messages", (route) => {
    keys.push(route.request().postDataJSON().key);
    return keys.length === 1 ? route.abort() : route.fulfill({ status: 201, json: { id: 99 } });
  });
  await field(page).fill("届いたか分からない文");
  await field(page).press("Control+Enter");
  await expect(page.getByText(/送れたか分かりません/)).toBeVisible();
  const bar = page.getByRole("navigation", { name: "画面" });
  await bar.getByRole("link", { name: /受信箱/ }).click();
  await expect(field(page)).toHaveCount(0);
  await bar.getByRole("link", { name: /話す/ }).click();
  await expect(field(page)).toHaveValue("届いたか分からない文");
  await field(page).press("Control+Enter");
  await expect(field(page)).toHaveValue("");
  expect(keys).toHaveLength(2);
  expect(keys[1]).toBe(keys[0]);
});

test("読み直しが間隔より遅くても、返事が画面に出る", async ({ page }) => {
  const state = { ...empty, messages: [said(1, "聞きたい", { state: "working" })] };
  await open(page, state);
  await expect(page.getByText("考えています。")).toBeVisible();
  await page.unroute(/\/api\/talk(\?|$)/);
  await page.route(/\/api\/talk(\?|$)/, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 2_500));
    await route.fulfill({ json: { ...state, live: "遅れて届いた返事" } }).catch(() => {});
  });
  await expect(page.getByText("遅れて届いた返事")).toBeVisible({ timeout: 8_000 });
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
