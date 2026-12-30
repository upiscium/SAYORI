import { expect, type APIRequestContext, type Page } from "@playwright/test";
import { API_URL, INTERNAL_TOKEN, PASSPHRASE } from "../playwright.config";

let counter = 0;

/** ほかの試験と重ならない題を作る（データベースは全試験で共有する）。 */
export function uniqueTitle(label: string): string {
  counter += 1;
  return `${label} ${Date.now()}-${process.pid}-${counter}`;
}

const internal = { Authorization: `Bearer ${INTERNAL_TOKEN}` };

/** 項目を作る側として、inbox-api を直接呼ぶ。 */
export async function seed(request: APIRequestContext, data: Record<string, unknown>) {
  const response = await request.post(`${API_URL}/internal/items`, { headers: internal, data });
  expect(response.ok()).toBeTruthy();
  return (await response.json()) as { id: number };
}

export function seedNotice(request: APIRequestContext, title: string, body: string) {
  return seed(request, { kind: "notice", title, source: "manual", body });
}

export function seedApproval(request: APIRequestContext, title: string, draft: string) {
  return seed(request, {
    kind: "approval",
    title,
    source: "manual",
    body: "元の用件の要約です。",
    draft,
  });
}

/** 差し戻しへの新しい版を届ける。 */
export async function deliverRevision(
  request: APIRequestContext,
  id: number,
  baseVersion: number,
  body: string,
) {
  const response = await request.post(`${API_URL}/internal/items/${id}/revisions`, {
    headers: internal,
    data: { base_version: baseVersion, body },
  });
  expect(response.ok()).toBeTruthy();
}

/** GO の後、下書きを出せなかったことにする。 */
export async function failToSend(request: APIRequestContext, id: number, detail: string) {
  const response = await request.post(`${API_URL}/internal/items/${id}/send-failed`, {
    headers: internal,
    data: { detail },
  });
  expect(response.ok()).toBeTruthy();
}

/** 受信箱。何も付けない `/` は「話す」。 */
export const INBOX = "/?view=inbox";

/** 会話役を止めておく。「頼む」欄は、その間だけ「受信箱」に出る。 */
export async function withoutTalk(page: Page) {
  await page.route(/\/api\/talk(\?|$)/, async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), here: false } });
  });
}

/** ログインして、受信箱を開く。 */
export async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("合言葉").fill(PASSPHRASE);
  await page.getByRole("button", { name: "ログイン" }).click();
  // ほかの試験と並んで動くので、最初の読み込みには余裕を持たせる。
  await expect(page.getByRole("region", { name: "話す" })).toBeVisible({ timeout: 15_000 });
  await page.goto(INBOX);
}

/** ログイン済みのブラウザと同じ Cookie で、項目の今の状態を読む。 */
export async function fetchItem(page: Page, id: number) {
  const response = await page.request.get(`/api/items/${id}`);
  expect(response.ok()).toBeTruthy();
  return response.json();
}

/** 別の端末から直したことにする（同じ Cookie で、画面を通さずに下書きを直す）。 */
export async function editElsewhere(page: Page, id: number, baseVersion: number, body: string) {
  const origin = new URL(page.url()).origin;
  const response = await page.request.put(`/api/items/${id}/draft`, {
    headers: { Origin: origin },
    data: { base_version: baseVersion, body },
  });
  expect(response.ok()).toBeTruthy();
}

/** 一覧から題で項目を開く（PC は 2 列、スマホは一覧から項目へ切り替わる）。 */
/** 一覧の行（題で始まるボタン）。行の「片付ける」「戻す」のボタンは、名前が題で始まらない。 */
export function row(page: Page, title: string) {
  const escaped = title.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return page.getByRole("button", { name: new RegExp(`^${escaped}`) });
}

export async function openItem(page: Page, title: string) {
  await page.goto(INBOX);
  await row(page, title).click();
  await expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();
}

/** runner として、頼んだ用件に結果を届ける。 */
export async function deliverResult(
  request: APIRequestContext,
  id: number,
  expectedState: string,
  outcome: string,
  text: string,
  actions: Record<string, unknown>[] = [],
) {
  const response = await request.post(`${API_URL}/internal/requests/${id}/results`, {
    headers: internal,
    data: { expected_state: expectedState, outcome, text, actions },
  });
  expect(response.ok()).toBeTruthy();
  // 用件が待っている状態と違うと、結果は記録されるだけで状態が変わらない。試験では、それを失敗にする。
  expect((await response.json()).applied).toBe(true);
}

/** 作業役として、`/internal/worker/*` を呼ぶ。 */
export async function worker(
  request: APIRequestContext,
  method: "GET" | "POST" | "PUT",
  path: string,
  data?: Record<string, unknown>,
) {
  const response = await request.fetch(`${API_URL}/internal/worker${path}`, {
    method,
    headers: internal,
    data,
  });
  expect(response.ok()).toBeTruthy();
  return response.json();
}
