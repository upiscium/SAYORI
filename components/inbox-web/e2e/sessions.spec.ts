import { expect, test } from "@playwright/test";
import { HOST_TOKENS } from "../playwright.config";
import { login, row, seedNotice, uniqueTitle } from "./helpers";

// 報告はホストの一覧を丸ごと置き換えるので、画面の幅ごとに 1 台とし、1 つの試験で順に見る。
test("返事を待っているセッションが「セッション」に出て、答えると消える", async ({
  page,
  request,
}) => {
  const host = test.info().project.name as keyof typeof HOST_TOKENS;
  const asks = uniqueTitle("設計");
  const works = uniqueTitle("作業");
  // ブラウザが開くのと同じ入口（inbox-web の中継）に、ホストとして送る。
  const report = async (sessions: Record<string, unknown>[] | null) => {
    const response = await request.post("/hosts/report", {
      headers: { Authorization: `Bearer ${HOST_TOKENS[host]}` },
      data: { sessions },
    });
    expect(response.status()).toBe(200);
  };
  const first = { id: "a", name: asks, folder: "SAYORI", remote_id: "session_01Ab" };
  const second = { id: "b", name: works, folder: "SAYORI" };

  await report([
    { ...first, status: "waiting", waiting_for: "input needed" },
    { ...second, status: "waiting", waiting_for: "permission prompt" },
  ]);
  const notice = uniqueTitle("知らせ");
  await seedNotice(request, notice, "本文");
  await login(page);

  // 受信箱には 1 行だけ出て、押すと「セッション」に移る。項目の一覧は今までどおり。
  await expect(row(page, notice)).toBeVisible();
  await expect(page.getByText(asks)).toHaveCount(0);
  const tabs = page.getByRole("navigation", { name: "画面" });
  const sessionsTab = tabs.getByRole("link", { name: /^セッション/ });
  await expect(sessionsTab).toHaveAccessibleName(/待っているもの \d+ 件/);
  await page.getByRole("link", { name: /^返事待ちのセッション \d+/ }).click();
  await expect(page).toHaveURL(/view=sessions/);
  await expect(sessionsTab).toHaveAttribute("aria-current", "page");

  const yours = page.getByRole("region", { name: "あなたの番" });
  const ended = page.getByRole("region", { name: /^終わった/ });
  const hosts = page.getByRole("region", { name: "ホストの報告" });
  const link = yours.getByRole("link", { name: asks });
  await expect(link).toHaveAttribute("href", "https://claude.ai/code/session_01Ab");
  await expect(link).toContainText("質問待ち");
  await expect(yours.getByRole("listitem").filter({ hasText: works })).toContainText("許可待ち");
  await expect(hosts.getByRole("listitem").filter({ hasText: host })).toContainText("に報告");

  // 1 つに答え、もう 1 つは仕事を終えた。
  await report([
    { ...first, status: "busy" },
    { ...second, status: "idle" },
  ]);
  await page.reload();
  await expect(ended.getByRole("listitem").filter({ hasText: works })).toContainText("終わった");
  await expect(page.getByText(asks)).toHaveCount(0);

  // 名前を付けると、その名前で出る。行のリンクとは別のボタン。
  const given = uniqueTitle("付けた名前");
  await ended.getByRole("button", { name: `名前を付ける：${works}` }).click();
  const naming = page.getByRole("dialog");
  const field = naming.getByRole("textbox", { name: "セッションの名前" });
  await expect(field).toBeFocused();
  await expect(naming.getByRole("button", { name: "付ける" })).toBeDisabled();
  await field.fill(given);
  await field.press("Enter");
  await expect(naming).toBeVisible();
  await field.press("Control+Enter");
  await expect(naming).toBeHidden();
  await expect(ended.getByRole("listitem").filter({ hasText: given })).toBeVisible();

  // 終わった物は片付けられる。次の報告でも戻らず、「片付けた」から戻せる。
  await ended.getByRole("button", { name: `一覧から片付ける：${given}` }).click();
  await expect(ended.getByText(given)).toHaveCount(0);
  await report([
    { ...first, status: "busy" },
    { ...second, status: "idle" },
  ]);
  await page.reload();
  const away = page.locator("details").filter({ hasText: "片付けた" });
  await away.locator("summary").click();
  await expect(away.getByText(given)).toBeVisible();
  await away.getByRole("button", { name: `一覧に戻す：${given}` }).click();
  await expect(ended.getByText(given)).toBeVisible();

  // 片付けた物が本人を待つと、「あなたの番」に出る。待っている物は片付けられない。
  await ended.getByRole("button", { name: `一覧から片付ける：${given}` }).click();
  await expect(ended.getByText(given)).toHaveCount(0);
  await report([
    { ...first, status: "busy" },
    { ...second, status: "waiting", waiting_for: "input needed" },
  ]);
  await page.reload();
  await expect(yours.getByRole("listitem").filter({ hasText: given })).toContainText("質問待ち");
  await expect(yours.getByRole("button", { name: `一覧から片付ける：${given}` })).toHaveCount(0);

  // ホストが一覧を読めないときは、そう出て、「無い」とは言い切らない。
  await report(null);
  await page.reload();
  await expect(hosts.getByRole("listitem").filter({ hasText: host })).toContainText(
    "セッションの一覧を読めていません",
  );
  await expect(page.getByText("ありません。", { exact: true })).toHaveCount(0);

  // 受信箱に戻ると、項目を開ける。「片付けた」からも「セッション」に移れる。
  await tabs.getByRole("link", { name: /^受信箱/ }).click();
  await expect(page.getByRole("link", { name: /報告が途切れたホスト \d+/ })).toBeVisible();
  await row(page, notice).click();
  await expect(page.getByRole("heading", { level: 2, name: notice })).toBeVisible();
  await page.goto("/?view=archived");
  await expect(page.getByRole("button", { name: /^片付けた \d+$/ })).toBeVisible();
  await sessionsTab.click();
  await expect(yours).toBeVisible();
});

test("様子を読めないときは、待ちが無いのと区別して出す", async ({ page }) => {
  await page.route("**/api/hosts/waiting", (route) => route.fulfill({ status: 500, body: "{}" }));
  await login(page);
  await page.getByRole("link", { name: /^セッションの様子を読み込めませんでした/ }).click();
  await expect(page.getByRole("status")).toHaveText("セッションの様子を読み込めませんでした。自動で読み直します。");
});

test("知らせるホストも作業役も無ければ、切り替えは「話す」と「受信箱」だけ", async ({ page }) => {
  await page.route("**/api/hosts/waiting", (route) =>
    route.fulfill({ json: { hosts: [], waiting: [], ended: [] } }),
  );
  await page.route("**/api/worker/projects", (route) => route.fulfill({ json: [] }));
  // ほかの試験が作った作業を除く（データベースは全試験で共有する）。
  await page.route("**/api/items", async (route) => {
    const response = await route.fetch();
    const list = await response.json();
    const items = list.items.filter((i: { kind: string }) => !i.kind.startsWith("worker_"));
    await route.fulfill({ response, json: { ...list, items } });
  });
  await login(page);
  const tabs = page.getByRole("navigation", { name: "画面" }).getByRole("link");
  await expect(tabs).toHaveText([/^話す/, /^受信箱/]);
  // 読み直しの途中で試験が終わると、ほかの試験の失敗として出る。
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("鍵が無いと報告できず、報告のほかの道は中継されない", async ({ request }) => {
  const body = { data: { sessions: [] } };
  expect((await request.post("/hosts/report", body)).status()).toBe(401);
  expect((await request.get("/hosts/waiting")).status()).toBe(404);
});
