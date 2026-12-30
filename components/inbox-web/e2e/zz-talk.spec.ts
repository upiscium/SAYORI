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
  await field.fill(text);
  await field.press("Control+Enter");
  await expect(page.getByText(text, { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "話す" }).getByText("未読")).toBeVisible();

  expect((await role("POST", "/take")).turn).not.toBeNull();
  await role("PUT", "/live", { text: "書いている途中" });
  await expect(page.getByText("書いている途中", { exact: true })).toBeVisible();
  const session = await role("POST", "/sessions", { model: "sonnet", handover: "", why: "first" });
  const answer = uniqueTitle("おはようございます");
  await role("POST", "/finish", { session_id: session.id, sdk_id: "e2e", model: "sonnet", context: 1, text: answer });
  await expect(page.getByText(answer, { exact: true })).toBeVisible();

  await field.fill(uniqueTitle("やっぱりいい"));
  await field.press("Control+Enter");
  await page.getByRole("button", { name: "取り下げる" }).click();
  await expect(page.getByText("取り下げました。")).toBeVisible();
  expect((await role("POST", "/take")).turn).toBeNull();
});
