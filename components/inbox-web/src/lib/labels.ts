import type { EventType, ItemEvent, Kind, Progress, State, UntilValue, WorkerCheck } from "./api";

export const kindLabel: Record<Kind, string> = {
  notice: "知らせ",
  approval: "GO 待ち",
  request: "頼んだ用件",
  worker_task: "作業",
  worker_ask: "作業役の質問",
};

export const stateLabel: Record<State, string> = {
  unread: "未読",
  read: "既読",
  awaiting_go: "GO 待ち",
  revising: "直し待ち",
  go_given: "GO 済み・処理待ち",
  sent: "Gmail の下書きに置いた",
  send_failed: "出せなかった",
  closed: "閉じた",
  requested: "受け付けた",
  done: "済んだ",
  failed: "できなかった",
  needs_answer: "答え待ち",
  undo_requested: "取り消し中",
  undone: "取り消した",
  running: "作業中",
  waiting: "続き待ち",
  answered: "答えた",
  resumed: "作業役に渡した",
};

const progressLabel: Record<Progress, string> = {
  preparing: "準備中",
  answer: "答え待ち",
  check: "確認の時刻待ち",
};

/** 状態の表示。澪 が入れた項目は、出したのが 澪 なので言い方を変える。 */
export function stateLabelOf(item: {
  state: State;
  source: string;
  kind?: Kind;
  check_late?: boolean;
  progress?: Progress | null;
}): string {
  if (item.check_late) {
    return "確認が抜けています";
  }
  if (item.progress) {
    return progressLabel[item.progress];
  }
  if (item.source === "muse" && item.state === "sent") {
    return "澪 が出した（報告）";
  }
  if (item.kind === "worker_task" && item.state === "closed") {
    return "取り消した";
  }
  if (item.kind === "request" && item.state === "go_given") {
    return "GO 済み・実行待ち";
  }
  return stateLabel[item.state];
}

/** 札の見た目。you：本人の番。run：動いている。bad：異常。wait：順番や時刻を待っている。 */
export type Look = "you" | "run" | "bad" | "wait";

const stateLook: Partial<Record<State, Look>> = {
  awaiting_go: "you",
  needs_answer: "you",
  running: "run",
  send_failed: "bad",
  failed: "bad",
  revising: "wait",
  go_given: "wait",
  requested: "wait",
  undo_requested: "wait",
  waiting: "wait",
  answered: "wait",
};

/** 状態の札の見た目。未読や済んだものなど、待つことも異常も無いものは、札にせず文字だけにする。 */
export function lookOf(item: {
  state: State;
  check_late?: boolean;
  progress?: Progress | null;
}): Look | undefined {
  // 作業の質問に答えていない間は、作業のほうも、本人が答えるまで進まない。
  if (item.check_late || item.progress === "answer") return "you";
  if (item.progress === "check") return "wait";
  return stateLook[item.state];
}

export const untilLabel: Record<UntilValue, string> = {
  report: "調べるだけ",
  change: "直すまで",
  pr: "Draft PRまで",
};

export const untilNote: Record<UntilValue, string> = {
  report: "直さずに、報告で終わる",
  change: "GitHub に出す前に聞く",
  pr: "聞かずに出す",
};

/** 1 行に収める一覧。3 つ目からは、数だけにする。 */
export const shortList = (names: string[]) =>
  names.slice(0, 2).join("、") + (names.length > 2 ? `、ほか ${names.length - 2} 件` : "");

export const checkLabel: Record<WorkerCheck["state"], string> = {
  scheduled: "予約",
  resumed: "作業役に渡した",
  done: "確かめた",
  closed: "やめた",
};

export const sourceLabel: Record<string, string> = {
  gmail: "Gmail",
  github: "GitHub",
  slack: "Slack",
  discord: "Discord",
  sayori: "SAYORI",
  manual: "手入力",
  muse: "澪",
};

/** どこから来たかと、いつか。中で始まったもの（SAYORI・手入力）は、時刻だけにする。 */
export function originOf(item: { source: string; created_at: string }): string {
  const time = formatShort(item.created_at);
  if (item.source === "sayori" || item.source === "manual") return time;
  return `${sourceLabel[item.source] ?? item.source}・${time}`;
}

const eventLabel: Record<EventType, string> = {
  created: "項目ができた",
  read: "読んだ",
  edited: "下書きを直接直した",
  returned: "差し戻した",
  revised: "直した版が届いた",
  go: "GO を出した",
  closed: "閉じた",
  sent: "Gmail の下書きに置いた",
  send_failed: "出せなかった",
  comment: "メモ",
  notified: "通知を送った",
  archived: "片付けた",
  unarchived: "受信箱に戻した",
  asked: "頼んだ",
  answered: "結果",
  undo: "取り消しを頼んだ",
};

export function describeEvent(event: ItemEvent, source?: string): string {
  // 作業役の質問では、answered は本人の答え（頼んだ用件では、SAYORI の結果）。
  if (event.type === "answered" && event.actor === "human") {
    return "答えた";
  }
  if (source === "muse" && event.type === "sent") {
    return "澪 が出した（報告）";
  }
  if (isStep(event)) {
    return "聞かずに続けた";
  }
  if (event.type === "comment" && event.body === "return cancelled") {
    return "差し戻しを取り消した";
  }
  if (event.type === "revised" && event.body !== null) {
    return "直した版が届いた（別案。現在の下書きは変えていない）";
  }
  // 画面より新しい API が、知らない種類の記録を返しても、空にしない。
  return eventLabel[event.type] ?? event.type;
}

/** 作業役が、答えた後に聞かずに続けた記録。中身は `worker.steps` に出る。 */
export function isStep(event: ItemEvent): boolean {
  return event.type === "comment" && (event.body ?? "").startsWith("聞かずに続けた：\n");
}

/** runner が項目に残す、機械が読むための記録（`sayori-` で始まる）。画面には出さない。 */
export function isInternalEvent(event: ItemEvent): boolean {
  return event.type === "comment" && (event.body ?? "").startsWith("sayori-");
}

/** 記録の本文として画面に出してよいもの（固定の英語の目印は出さない）。 */
export function eventBody(event: ItemEvent): string | null {
  if (event.type === "comment" && event.body === "return cancelled") {
    return null;
  }
  if (event.type === "closed" && event.body === "the task failed") {
    return "作業が終わったため";
  }
  return event.body;
}

const formatter = new Intl.DateTimeFormat("ja-JP", {
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

export function formatTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : formatter.format(date);
}

/** 秒で届く時刻（会話）を、ほかと同じ形にする。 */
export const fromSeconds = (seconds: number) => new Date(seconds * 1000).toISOString();

const clock = new Intl.DateTimeFormat("ja-JP", { hour: "2-digit", minute: "2-digit" });

/** 今日なら時刻だけ、ほかの日なら日付も付ける。 */
export const formatNear = (seconds: number) => shorten(new Date(seconds * 1000));

/** `formatNear` の、文字で届く時刻の版。 */
export function formatShort(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : shorten(date);
}

function shorten(date: Date): string {
  const today = date.toDateString() === new Date().toDateString();
  return (today ? clock : formatter).format(date);
}
