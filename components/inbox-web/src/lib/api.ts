// inbox-api の応答の形と、呼び出しの共通処理。

export type Kind = "notice" | "approval";
export type State =
  | "unread"
  | "read"
  | "awaiting_go"
  | "revising"
  | "go_given"
  | "sent"
  | "send_failed"
  | "closed";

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
  | "unarchived";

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

export interface Item extends ItemSummary {
  draft: Draft | null;
  events: ItemEvent[];
}

export interface ItemList {
  items: ItemSummary[];
  awaiting_go_count: number;
  unread_count: number;
  archived_count: number;
}

export interface BulkArchiveResult {
  archived: number[];
  skipped?: { id: number; reason: "not_found" | "not_archivable" }[];
}

/** アーカイブできるのは、知らせ（どの状態でも）と、送信済み・閉じた GO 待ちだけ。 */
export function isArchivable(item: Pick<ItemSummary, "kind" | "state">): boolean {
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
