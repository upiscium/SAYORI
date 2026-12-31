"use client";

import { useState } from "react";
import { api, type EventType, type Item } from "@/lib/api";
import { describeEvent } from "@/lib/labels";
import { ConfirmButton } from "./ConfirmButton";
import { Prose } from "./Prose";
import { SendForm, SendText } from "./SendForm";
import { Message, Thread } from "./Thread";
import styles from "./inbox.module.css";

interface Props {
  item: Item;
  busy: boolean;
  act: (run: () => Promise<Item>, done: string, could: string) => Promise<boolean>;
}

const WAITING: Partial<Record<Item["state"], string>> = {
  requested: "結果を待っています（1〜2 分）。",
  go_given: "実行を待っています（1〜2 分）。",
  undo_requested: "取り消しています（1〜2 分）。",
};

/** やりとりに並べる記録。ほかの記録（通知・片付けなど）は、下の「記録」にだけ出す。 */
const TALK: EventType[] = ["asked", "answered", "go", "undo", "closed"];

/** 頼んだ用件の操作：続きを書く・取り消す・GO・閉じる。頼んだことと結果は、時刻の順に並べる。 */
export function RequestPanel({ item, busy, act }: Props) {
  const [text, setText] = useState("");
  const actions = item.actions ?? [];
  const pending = actions.filter((action) => action.state === "pending");
  const planned = actions.length > 0 && pending.length === actions.length;
  const done = actions.filter((action) => action.state === "done");
  const canFollow =
    item.archived_at === null &&
    (item.state === "done" || item.state === "failed" || item.state === "needs_answer");
  const waiting = WAITING[item.state];
  const ready = text.trim() !== "" && !busy;
  const talk = item.events.filter((event) => TALK.includes(event.type));

  const follow = async () => {
    const ok = await act(
      () => api<Item>(`/items/${item.id}/followups`, { method: "POST", json: { text: text.trim() } }),
      "送りました。",
      "続きを送れ",
    );
    if (ok) setText("");
  };

  return (
    <section className={styles.decide} aria-label="頼んだ用件">
      <Thread>
        {talk.map((event, index) => (
          <Message
            key={index}
            from={event.actor === "human" ? "あなた" : "SAYORI"}
            at={event.created_at}
            open={item.state === "needs_answer" && index === talk.length - 1}
          >
            {event.type === "answered" && event.body ? (
              <Prose label="結果" breaks>
                {event.body}
              </Prose>
            ) : (
              <p className={styles.draftText}>{event.body ?? describeEvent(event, item.source)}</p>
            )}
          </Message>
        ))}
      </Thread>
      {waiting && <p className={styles.waiting}>{waiting}</p>}

      {actions.length > 0 && (
        <>
          {/* GO を待つ間は、まだ何もしていない。行ったことに見せない。 */}
          <h3 className={styles.sectionTitle}>{planned ? "GO を出すと行うこと" : "行ったこと"}</h3>
          <ul className={styles.events}>
            {actions.map((action) => (
              <li key={action.seq} className={styles.event}>
                <p className={styles.eventBody}>
                  {action.summary}
                  {action.state === "pending" && !planned && "（GO 待ち）"}
                  {action.state === "undone" && "（取り消した）"}
                  {action.state === "cancelled" && "（やめた）"}
                </p>
              </li>
            ))}
          </ul>
        </>
      )}

      {item.state === "awaiting_go" && pending.length > 0 && (
        <div className={styles.actions}>
          <ConfirmButton
            label="GO"
            confirmLabel="この内容で実行する"
            tone="primary"
            disabled={busy}
            onConfirm={() =>
              act(
                () =>
                  api<Item>(`/items/${item.id}/go`, {
                    method: "POST",
                    json: { base_version: Math.max(...pending.map((action) => action.seq)) },
                  }),
                "GO を出しました。",
                "GO を出せ",
              )
            }
          />
          <ConfirmButton
            label="閉じる"
            confirmLabel="実行せずに閉じる"
            tone="danger"
            disabled={busy}
            onConfirm={() =>
              act(
                () => api<Item>(`/items/${item.id}/close`, { method: "POST", json: { reason: null } }),
                "閉じました。",
                "閉じられ",
              )
            }
          />
        </div>
      )}

      {item.state === "done" && done.length > 0 && item.archived_at === null && (
        <div className={styles.actions}>
          <ConfirmButton
            label="取り消す"
            confirmLabel="行ったことを元に戻す"
            tone="danger"
            size="small"
            disabled={busy}
            onConfirm={() =>
              act(
                () => api<Item>(`/items/${item.id}/undo`, { method: "POST" }),
                "取り消しを頼みました。",
                "取り消しを頼め",
              )
            }
          />
        </div>
      )}

      {canFollow && (
        <SendForm
          className={styles.confirmField}
          ready={ready}
          onSend={() => void follow()}
        >
          <label htmlFor="followup" className={styles.label}>
            続きを書く
          </label>
          <SendText
            id="followup"
            value={text}
            maxLength={2000}
            onChange={(event) => setText(event.target.value)}
            placeholder="例：16 時からにして"
          />
          <div className={styles.actions}>
            <button
              type="button"
              className={styles.button}
              data-tone="primary"
              data-size="small"
              disabled={!ready}
              onClick={() => void follow()}
            >
              送る
            </button>
          </div>
        </SendForm>
      )}
    </section>
  );
}
