import { expect, test } from "@playwright/test";
import { HOST_TOKENS } from "../playwright.config";
import { login, uniqueTitle } from "./helpers";

// 報告はホストの一覧を丸ごと置き換えるので、画面の幅ごとに 1 台とし、1 つの試験で順に見る。
test("返事を待っているセッションが出て、答えると消える", async ({ page, request }) => {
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
  await login(page);
  const section = page.getByRole("region", { name: "Claude Code のセッション" });
  const link = section.getByRole("link", { name: asks });
  await expect(link).toHaveAttribute("href", "https://claude.ai/code/session_01Ab");
  await expect(link).toContainText("質問に答えるのを待っています");
  await expect(section.getByRole("listitem").filter({ hasText: works })).toContainText(
    "許可を待っています",
  );

  // 1 つに答え、もう 1 つは仕事を終えた。
  await report([
    { ...first, status: "busy" },
    { ...second, status: "idle" },
  ]);
  await page.reload();
  await section.getByText(/^終わったセッション/).click();
  await expect(section.getByRole("listitem").filter({ hasText: works })).toContainText("終わりました");
  await expect(section.getByText(asks)).toHaveCount(0);

  // ホストが一覧を読めないときは、そう出る。
  await report(null);
  await page.reload();
  await expect(section.getByText(`${host}：`, { exact: false }).first()).toContainText(
    "セッションの一覧を読めていません",
  );
  await expect(section.getByText("ありません。", { exact: true })).toHaveCount(0);

  // アーカイブ済みの一覧には出ない。
  await page.getByRole("button", { name: /^アーカイブ済み/ }).click();
  await expect(page.getByText(/^アーカイブ済み \d+ 件/)).toBeVisible();
  await expect(section).toHaveCount(0);
});

test("鍵が無いと報告できず、報告のほかの道は中継されない", async ({ request }) => {
  const body = { data: { sessions: [] } };
  expect((await request.post("/hosts/report", body)).status()).toBe(401);
  expect((await request.get("/hosts/waiting")).status()).toBe(404);
});
