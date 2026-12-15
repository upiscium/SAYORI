import { expect, type APIRequestContext, type Page } from "@playwright/test";
import { API_URL } from "../playwright.config";

let counter = 0;

/** ほかの試験と重ならない題を作る（データベースは全試験で共有する）。 */
export function uniqueTitle(label: string): string {
  counter += 1;
  return `${label} ${Date.now()}-${process.pid}-${counter}`;
}

export async function seedNotice(request: APIRequestContext, title: string, body: string) {
  const response = await request.post(`${API_URL}/internal/items`, {
    data: { kind: "notice", title, source: "manual", body },
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()) as { id: number };
}

export async function seedApproval(request: APIRequestContext, title: string, draft: string) {
  const response = await request.post(`${API_URL}/internal/items`, {
    data: {
      kind: "approval",
      title,
      source: "manual",
      body: "元の用件の要約です。",
      draft,
    },
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()) as { id: number };
}

/** 一覧から題で項目を開く（PC は 2 列、スマホは一覧から項目へ切り替わる）。 */
export async function openItem(page: Page, title: string) {
  await page.goto("/");
  await page.getByRole("button", { name: new RegExp(title) }).click();
  await expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();
}
