// inbox-api の応答の形と、呼び出しの共通処理。

export type Kind = "notice" | "approval" | "request";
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
  | "undone";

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
}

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

export interface Item extends ItemSummary {
  draft: Draft | null;
  events: ItemEvent[];
  actions?: RequestAction[];
}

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

/** アーカイブできるのは、知らせ（どの状態でも）、送信済み・閉じた GO 待ち、終わった用件だけ。 */
export function isArchivable(item: Pick<ItemSummary, "kind" | "state">): boolean {
  if (item.kind === "request") return DONE_REQUEST.includes(item.state);
  return item.kind === "notice" || item.state === "sent" || item.state === "closed";
}

export class ApiError extends Error {
  constructor(public readonly status: number) {
    super(`API error ${status}`);
  }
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
