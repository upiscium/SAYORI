// 朝のまとめをカードで出すための中身。runner が、まとめの項目に機械用の記録として添える
// （components/runner/sayori_runner/cards.py）。無い・欠けている・知らない形なら null を返し、画面は文章を出す。

import type { ItemEvent } from "./api";

const PART = /^sayori-digest-cards: (\d{1,2})\/(\d{1,2}) ([\s\S]*)$/;

/** answer：返事待ち。go：GO 待ち。unchecked：予約した確認が抜けている。decide：決める。doing：進行中のタスク。
    running・preparing・check・next：作業役が進めているか、時刻や順番を待っている。 */
export type Tag =
  | "answer"
  | "go"
  | "unchecked"
  | "decide"
  | "doing"
  | "running"
  | "preparing"
  | "check"
  | "next";

export interface Row {
  title: string;
  who?: string;
  tag?: string;
  url?: string;
  text?: string;
  decide?: string;
  advice?: string;
  weak?: string;
  /** この件で、ほかに決めることの数。 */
  others?: number;
  since?: string;
  start?: string;
  due?: string;
}

/** 今日やることに選んだ理由。 */
export type Why = "today" | "late" | "waiting" | "soon";

/** n は全部の件数。rows は、多い時には途中までになる。 */
export interface Section {
  n: number;
  rows: Row[];
}

export interface Digest {
  v: 1;
  day: string;
  /** 「昨日やったこと」の始まりの日。ふだんは前の日。 */
  since: string;
  missing: string[];
  today: (Row & { why: Why })[];
  done: Section & { merge: number; task: number; work: number; more: boolean };
  hope: Section;
  calm: Section & { decide: number };
  wait: Section;
  new: Section;
  act: Section & { mail: boolean };
  info: Section;
  notes: string[];
  left: Record<string, number>;
  usage: string[];
}

type Unknown = Record<string, unknown>;

const isObject = (value: unknown): value is Unknown =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const isCount = (value: unknown) => Number.isInteger(value) && (value as number) >= 0;
const isDay = (value: unknown) => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value);
const isTexts = (value: unknown) => Array.isArray(value) && value.every((v) => typeof v === "string");

/** 開けるのは、https と、受信箱の項目だけ。 */
const isPlace = (value: unknown) =>
  typeof value === "string" && ((value.startsWith("https://") && URL.canParse(value)) || /^\/\?item=\d+$/.test(value));

const WORDS = ["who", "tag", "text", "decide", "advice", "weak", "since"];

const isRow = (value: unknown): boolean =>
  isObject(value) &&
  typeof value.title === "string" &&
  WORDS.every((name) => value[name] === undefined || typeof value[name] === "string") &&
  (value.url === undefined || isPlace(value.url)) &&
  (value.others === undefined || isCount(value.others)) &&
  [value.start, value.due].every((day) => day === undefined || isDay(day));

const isSection = (value: unknown, counts: string[] = []): boolean =>
  isObject(value) &&
  Array.isArray(value.rows) &&
  value.rows.every(isRow) &&
  ["n", ...counts].every((name) => isCount(value[name]));

const WHYS = ["today", "late", "waiting", "soon"];

function isDigest(value: unknown): boolean {
  return (
    isObject(value) &&
    value.v === 1 &&
    isDay(value.day) &&
    isDay(value.since) &&
    Array.isArray(value.today) &&
    value.today.every((card) => isRow(card) && WHYS.includes((card as Unknown).why as string)) &&
    isSection(value.done, ["merge", "task", "work"]) &&
    isSection(value.calm, ["decide"]) &&
    ["hope", "wait", "new", "act", "info"].every((name) => isSection(value[name])) &&
    [value.missing, value.notes, value.usage].every(isTexts) &&
    isObject(value.left) &&
    Object.values(value.left).every(isCount)
  );
}

export function digestOf(events: ItemEvent[]): Digest | null {
  const parts = events.flatMap((event) => {
    const found = event.type === "comment" && event.actor === "sayori" && PART.exec(event.body ?? "");
    return found ? [{ n: Number(found[1]), of: Number(found[2]), text: found[3] }] : [];
  });
  const whole = parts.every((part, index) => part.n === index + 1 && part.of === parts.length);
  if (parts.length === 0 || !whole) return null;
  try {
    const value: unknown = JSON.parse(parts.map((part) => part.text).join(""));
    return isDigest(value) ? (value as Digest) : null;
  } catch {
    return null;
  }
}

/** `to` から見て何日前か（後なら負）。 */
export const daysBefore = (day: string, to: string) =>
  Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${day}T00:00:00Z`)) / 86_400_000);

/** 2027-01-05 → 1/5。年が違えば、年も付ける。 */
export function shortDay(day: string, today: string): string {
  const [year, month, date] = day.split("-").map(Number);
  return `${day.slice(0, 4) === today.slice(0, 4) ? "" : `${year}/`}${month}/${date}`;
}
