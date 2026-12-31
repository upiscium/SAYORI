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

test("利用枠の残りを出す。押すと、いつの値かも出る。分からなければ「不明」", async ({ page }) => {
  const week = { used: 0.413, resets_at: now + 90_000, seen_at: now };
  await open(page, { ...empty, limits: { five_hour: null, seven_day: week } });
  const limits = page.getByRole("button", { name: /利用枠/ });
  await expect(limits).toHaveAccessibleName(/5 時間\s*不明\s*週\s*58%/);
  await limits.click();
  await expect(page.getByText(/^週は .+ に戻る（.+ 時点）$/)).toBeVisible();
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
