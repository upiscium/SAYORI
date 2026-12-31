import { expect, test } from "@playwright/test";
import { API_URL, INTERNAL_TOKEN } from "../playwright.config";
import { login, uniqueTitle } from "./helpers";

// 会話は 1 つだけなので、ほかの試験がすべて終わった後に、1 回だけ通す（playwright.config.ts）。
test("話しかけると返事が出る。まだ読まれていない文は取り下げられる", async ({ page, request }) => {
  const role = async (method: "POST" | "PUT", path: string, data: Record<string, unknown> = {}) => {
    const headers = { Authorization: `Bearer ${INTERNAL_TOKEN}` };
    const response = await request.fetch(`${API_URL}/internal/talk${path}`, { method, headers, data });
    expect(response.ok()).toBeTruthy();
    return response.json();
  };
  await role("POST", "/take"); // 会話役が動いていることにする
  await login(page);
  await page.goto("/");
  const field = page.locator("textarea#talk");
  const text = uniqueTitle("おはよう");
  // 会話を読み込むまでは、送れない。
  await field.fill(text);
  await expect(page.getByRole("button", { name: "送る" })).toBeEnabled();
  await field.press("Control+Enter");
  await expect(page.getByText(text, { exact: true })).toBeVisible();
  const talk = page.getByRole("region", { name: "話す" });
  await expect(talk.getByText("未読")).toBeVisible();

  const { turn } = await role("POST", "/take");
  expect(turn).not.toBeNull();
  await role("PUT", "/live", { text: "書いている途中" });
  await expect(page.getByText("書いている途中", { exact: true })).toBeVisible();

  // 返事の途中で送った文は、読まれると、同じ返事の文になる。
  await expect(field).toHaveAttribute("placeholder", /途中でも/);
  const added = uniqueTitle("やっぱり夜に");
  await field.fill(added);
  await field.press("Control+Enter");
  await expect(talk.getByText("未読")).toBeVisible();
  const joined = await role("POST", "/join", { after: turn.messages.at(-1).id, model: "sonnet" });
  expect(joined.messages.map((m: { text: string }) => m.text)).toEqual([added]);
  await expect(talk.getByText("未読")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "取り下げる" })).toHaveCount(0);
  const session = await role("POST", "/sessions", { model: "sonnet", handover: "", why: "first" });
  const answer = uniqueTitle("おはようございます");
  const topic = uniqueTitle("あいさつ");
  const reply = { text: answer, topic, answers: [turn.messages.at(-1).id], did: [] };
  await role("POST", "/finish", { session_id: session.id, sdk_id: "e2e", model: "sonnet", context: 1, replies: [reply] });
  await expect(page.getByText(answer, { exact: true })).toBeVisible();

  // 話題を直すと、札だけが変わり、次の文と一緒に会話役に伝わる。
  await page.getByRole("button", { name: `話題：${topic}` }).click();
  const right = uniqueTitle("朝の話");
  await page.getByLabel("新しい話題の名前").fill(right);
  await page.getByRole("button", { name: "直す", exact: true }).click();
  await expect(page.getByRole("button", { name: `話題：${right}` })).toBeVisible();
  const next = uniqueTitle("次の話");
  await field.fill(next);
  await field.press("Control+Enter");
  await expect(talk.getByText("未読")).toBeVisible();
  expect((await role("POST", "/take")).turn.fixed).toEqual([
    expect.objectContaining({ was: topic, now: right }),
  ]);
  await role("POST", "/cut");

  await field.fill(uniqueTitle("やっぱりいい"));
  await field.press("Control+Enter");
  await page.getByRole("button", { name: "取り下げる" }).click();
  await expect(page.getByText("取り下げました。")).toBeVisible();
  expect((await role("POST", "/take")).turn).toBeNull();
});
