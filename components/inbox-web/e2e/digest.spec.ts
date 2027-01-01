import { expect, test, type APIRequestContext } from "@playwright/test";
import { API_URL, INTERNAL_TOKEN } from "../playwright.config";
import { login, openItem, seedNotice, uniqueTitle } from "./helpers";

const PREFIX = "sayori-digest-cards: ";
const section = (rows: object[], more = {}) => ({ n: rows.length, rows, ...more });

const cards = {
  v: 1,
  day: "2027-01-12",
  since: "2027-01-11",
  missing: [],
  today: [
    { why: "today", title: "図を直す", due: "2027-01-12" },
    {
      why: "waiting",
      title: "絞り込みを覚えておく",
      who: "search-app",
      url: "https://claude.ai/code/x",
      decide: "端末ごとに残すか。",
      advice: "端末ごとに残す。表が増えないため。",
    },
  ],
  done: section([{ title: "合計を出す", who: "kakeibo #29" }], { merge: 1, task: 0, work: 0, more: false }),
  hope: section([{ title: "図の作り直し", who: "机のPC", tag: "answer", url: "https://claude.ai/code/y" }]),
  calm: section(
    [
      { title: "公開するか", who: "kakeibo #31", tag: "decide", decide: "mergeして公開するか。", advice: "mergeする。" },
      { title: "見出しから探す", tag: "doing" },
    ],
    { decide: 1 },
  ),
  wait: section([]),
  new: section([{ title: "資料を集める", start: "2027-01-12", due: "2027-01-20" }]),
  act: section([], { mail: true }),
  info: section([]),
  notes: [],
  left: { undated_tasks: 14 },
  usage: [],
};

async function add(request: APIRequestContext, id: number, records: string[]) {
  for (const body of records) {
    const response = await request.post(`${API_URL}/internal/items/${id}/comments`, {
      headers: { Authorization: `Bearer ${INTERNAL_TOKEN}` },
      data: { body },
    });
    expect(response.ok()).toBeTruthy();
  }
}

test.beforeEach(async ({ page }) => {
  await login(page);
});

test("朝のまとめがカードで出て、押すまでは件数だけを見せる", async ({ page, request }) => {
  const title = uniqueTitle("朝のまとめ");
  const { id } = await seedNotice(request, title, "## 今日決めること\n\n文章の形");
  const text = JSON.stringify(cards);
  // 長い中身は、いくつかの記録に分かれて届く。
  await add(request, id, [`${PREFIX}1/2 ${text.slice(0, 500)}`, `${PREFIX}2/2 ${text.slice(500)}`]);
  await openItem(page, title);

  const today = page.getByRole("region", { name: "今日やること" });
  await expect(today.getByRole("article")).toHaveCount(2);
  await expect(today.getByRole("link", { name: "答える" })).toBeVisible();
  await expect(page.getByText("決める 1", { exact: true })).toBeVisible();
  await expect(page.getByText("mergeして公開するか。")).toBeHidden();
  await expect(page.getByText("待つだけ")).toHaveCount(0);
  await expect(page.getByText(PREFIX)).toHaveCount(0);

  // 押す所は 44px 以上で、横にはみ出さない。
  const taps = page.locator("article summary:visible, article ul a:visible");
  for (const box of await Promise.all((await taps.all()).map((tap) => tap.boundingBox()))) {
    expect(box?.height).toBeGreaterThanOrEqual(44);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

  await page.getByText("急がない", { exact: true }).click();
  await page.locator("summary", { hasText: "公開するか" }).click();
  await expect(page.getByText("mergeして公開するか。")).toBeVisible();

  await page.getByText("出していない件と利用量").click();
  await page.getByText("文章で読む").click();
  await expect(page.getByText("文章の形")).toBeVisible();
});

test("カードの中身が欠けている時は、文章で出す", async ({ page, request }) => {
  const title = uniqueTitle("朝のまとめ");
  const { id } = await seedNotice(request, title, "## 今日決めること\n\n文章の形");
  await add(request, id, [`${PREFIX}1/2 {"v":1`]);
  await openItem(page, title);
  await expect(page.getByRole("region", { name: "本文" }).getByText("文章の形")).toBeVisible();
});
