// inbox-api の応答の形と、呼び出しの共通処理。

export type Kind = "notice" | "approval" | "request" | "worker_task" | "worker_ask";
export type State =
  | "unread"
  | "read"
  | "awaiting_go"
  | "revising"
  | "go_given"
  | "sent"
  | "send_failed"
  | "closed"
  // 頼んだ用件（request）の状態
  | "requested"
  | "done"
  | "failed"
  | "needs_answer"
  | "undo_requested"
  | "undone"
  // 作業役の作業（worker_task）と質問・承認（worker_ask）の状態
  | "running"
  | "waiting"
  | "answered"
  | "resumed";

export type EventType =
  | "created"
  | "read"
  | "edited"
  | "returned"
  | "revised"
  | "go"
  | "closed"
  | "sent"
  | "send_failed"
  | "comment"
  | "notified"
  | "archived"
  | "unarchived"
  | "asked"
  | "answered"
  | "undo";

export interface ItemSummary {
  id: number;
  kind: Kind;
  state: State;
  title: string;
  source: string;
  source_ref: string | null;
  body: string;
  draft_version: number | null;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
  /** 作業役の作業で、予約した確認が抜けている。 */
  check_late?: boolean;
  /** 動いている作業の、状態だけでは分からない様子。 */
  progress?: Progress | null;
}

export type Progress = "preparing" | "answer" | "check";

export interface Draft {
  version: number;
  body: string;
  author: "human" | "sayori";
  created_at: string;
}

export interface ItemEvent {
  type: EventType;
  actor: "human" | "sayori";
  body: string | null;
  draft_version: number | null;
  created_at: string;
}

/** 頼んだ用件で、実際に行った（または GO を待っている）操作。 */
export interface RequestAction {
  seq: number;
  kind: string;
  summary: string;
  state: "done" | "pending" | "undone" | "cancelled";
}

export interface WorkerQuestion {
  question: string;
  header?: string;
  multiSelect?: boolean;
  options?: { label: string; description?: string; preview?: string }[];
}

/** 作業役が「後で確かめる」と予約したこと。 */
export interface WorkerCheck {
  id: number;
  due_at: string;
  what: string;
  command: string | null;
  state: "scheduled" | "resumed" | "done" | "closed";
}

/** 作業に、どこまで任せたか。report：調べて報告する。change：直す。pr：聞かずに Draft PR を出す。 */
export type UntilValue = "report" | "change" | "pr";

/** 選べるもの。「Draft PRまで」を使わない設定なら、ほかの 2 つ。 */
export const untilsFor = (now: UntilValue, choice: boolean): UntilValue[] =>
  (["report", "change", "pr"] as const).filter((one) => one !== "pr" || choice || now === "pr");

/** 作業役の項目に付く値。作業には asks、質問・承認には tool から下が入る。 */
/** 動いている作業に、本人が書いた文か、押した「終わったら」。 */
export interface WorkerText {
  id: number;
  text: string | null;
  ahead: boolean | null;
  until?: UntilValue | null;
  created_at: string;
  /** 作業役のプログラムが受け取った時刻。ここからは取り下げられない。 */
  given_at: string | null;
  withdrawn_at: string | null;
}

export interface WorkerDetails {
  project: string;
  texts?: WorkerText[];
  /** 終わったらどうするか。作業役が始めて言うまで null。前の版の API には無い。 */
  end?: {
    ahead: boolean;
    /** 画面で選べるか。 */
    choice: boolean;
    /** もう文を読まない。 */
    closed: boolean;
    /** GitHub に出すかを聞いたか、出した。もう選べない。 */
    settled: boolean;
    /** どこまで任せたか。聞かずに続けない設定なら null。 */
    until?: UntilValue | null;
  } | null;
  /** 作業役が、答えた後に聞かずに続けた所。そこまでの報告と、次にすること。 */
  steps?: { at: string; report: string; next: string[] }[];
  asks?: Pick<ItemSummary, "id" | "state" | "title" | "created_at">[];
  checks?: WorkerCheck[];
  check_late?: boolean;
  progress?: Progress | null;
  /** 作業役が最後に動いた時刻。 */
  active_at?: string | null;
  /** 続きの作業なら、元の作業。 */
  after?: { id: number; title: string } | null;
  task_id?: number;
  task_title?: string;
  task_text?: string;
  tool?: string;
  /** 許可を求めている操作の全文。見えない文字は、inbox-api が番号に直してある。 */
  shown?: string | null;
  input?: Record<string, unknown>;
  answer?: { answers?: Record<string, string>; allow?: boolean; ahead?: boolean; reason?: string } | null;
}

export interface Item extends ItemSummary {
  worker?: WorkerDetails;
  draft: Draft | null;
  events: ItemEvent[];
  actions?: RequestAction[];
}

/** どれかのホストで動いている Claude Code のセッション。 */
export interface HostSession {
  host: string;
  id: string;
  name: string;
  folder: string;
  state: "question" | "permission" | "reply" | "finished" | "failed";
  since: string;
  /** Claude の画面で開くためのリンク。無いセッションもある。 */
  url: string | null;
  /** 名前を、本人がここで付けた。 */
  given: boolean;
  /** 名前が自動の物で見分けられない時の、作業の名前か次の一手。分からなければ null。 */
  about: string | null;
}

export interface HostReport {
  host: string;
  /** new：まだ一度も報告が無い。silent：報告が途切れた。unreadable：ホストが一覧を読めない。 */
  trouble: "new" | "silent" | "unreadable" | null;
  reported_at: string | null;
  list_at: string | null;
}

export interface WaitingSessions {
  hosts: HostReport[];
  waiting: HostSession[];
  ended: HostSession[];
  /** 終わった物のうち、本人が片付けた物。 */
  put_away: HostSession[];
}

/** セッションに付ける名前の長さの上限。inbox-api と同じ。 */
export const SESSION_NAME_MAX = 60;

export interface ItemList {
  items: ItemSummary[];
  awaiting_go_count: number;
  unread_count: number;
  archived_count: number;
  needs_answer_count?: number;
}

export interface BulkArchiveResult {
  archived: number[];
  skipped?: { id: number; reason: "not_found" | "not_archivable" }[];
}

const DONE_REQUEST: State[] = ["done", "failed", "undone", "closed"];

/** アーカイブできるのは、知らせ（どの状態でも）、送信済み・閉じた GO 待ち、終わった用件・作業・質問だけ。 */
export function isArchivable(item: Pick<ItemSummary, "kind" | "state">): boolean {
  if (item.kind === "request") return DONE_REQUEST.includes(item.state);
  if (item.kind === "worker_task") return DONE_REQUEST.includes(item.state);
  if (item.kind === "worker_ask") return item.state === "resumed" || item.state === "closed";
  return item.kind === "notice" || item.state === "sent" || item.state === "closed";
}

export class ApiError extends Error {
  constructor(public readonly status: number) {
    super(`API error ${status}`);
  }
}

/**
 * 失敗した操作の知らせ。`could` は「片付けられ」のように、「ませんでした」と「たか分かりません」の両方が続く形。
 * 断られた時だけ「できなかった」と言い切る。返事が届かない時は、入っているかもしれない。
 * 押すボタンが残っていて「もう一度」が見て分かるので、それは書かない。
 */
export function failure(error: unknown, could: string) {
  const refused = error instanceof ApiError && error.status < 500;
  return `${could}${refused ? "ませんでした" : "たか分かりません"}。`;
}

export async function api<T>(path: string, init?: { method?: string; json?: unknown }): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method: init?.method ?? "GET",
    headers: init?.json === undefined ? undefined : { "Content-Type": "application/json" },
    body: init?.json === undefined ? undefined : JSON.stringify(init.json),
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) {
    throw new ApiError(response.status);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

/** 作業を頼む文の長さの上限。 */
export const TASK_MAX = 4000;

/** 送り直しても作業が 2 つにならないよう、書いた文ごとに 1 つ持つ値。 */
export const newKey = () => `${Date.now()}-${Math.random().toString(36).slice(2)}`;

/** 会話の 1 つの文（docs/talk/DESIGN.md）。時刻は秒。 */
export interface TalkMessage {
  id: number;
  role: "human" | "claude";
  text: string;
  /** queued：まだ読まれていない。working：返事を書いている。cut：途中で切れた。withdrawn：取り下げた。 */
  state: "queued" | "working" | "done" | "cut" | "withdrawn";
  /** どの回の文か。まだ読まれていなければ null。 */
  turn: number | null;
  created_at: number;
  decisions: { id: number; text: string; dropped: boolean }[];
  /** 返事には、その返事が伝えている分が付く。どの返事にも入らない分は、その回の最初の文に付く。 */
  did: TalkDid[];
  /** 返事の話題。まだ何も付いていなければ空の文。話題を付ける前の版の返事は null。下の 2 つと一緒に、前の版の API には無い。 */
  topic?: string | null;
  /** その話題の、最初の返事。 */
  new?: boolean;
  /** どの文への返事か。 */
  answers?: number[];
}

/** 会話役が始めたこと。 */
export interface TalkDid {
  id: number;
  kind: Kind;
  state: State;
  title: string;
  /** 行ったこと。まだ何もしていなければ空。 */
  what: string[];
  /** 作業に伝えた文なら、読まれたか。 */
  text?: "unread" | "read" | "withdrawn";
  /** 取り消すときに POST する先。取り消せなければ null。 */
  undo: string | null;
  /** 作業に、どこまで任せたか。聞かずに続けない作業には無い。 */
  until?: UntilValue;
  /** 「Draft PRまで」を選べるか。 */
  choice?: boolean;
  /** `until` をまだ変えられるか。 */
  open?: boolean;
  /** 動いている作業が、聞かずに続けていること。 */
  goes_on?: string[];
}

/** Claude の利用枠の 1 つ。`used` は使った割合（1 で全部）。`reset` は、戻った後の値がまだ無い。 */
export interface Limit {
  used: number;
  resets_at: number;
  seen_at: number;
  state: "now" | "old" | "reset";
}

export interface TalkPage {
  messages: TalkMessage[];
  asks: Pick<ItemSummary, "id" | "state" | "title" | "created_at">[];
  more: boolean;
  /** 今のセッションのモデル。まだ無ければ null。 */
  model: string | null;
  live: string;
  here: boolean;
  limits: { five_hour: Limit | null; seven_day: Limit | null };
}
