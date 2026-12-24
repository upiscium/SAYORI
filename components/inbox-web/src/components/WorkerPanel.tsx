"use client";

import { useState } from "react";
import { api, ApiError, type Item, type WorkerQuestion } from "@/lib/api";
import { stateLabel } from "@/lib/labels";
import { ConfirmButton } from "./ConfirmButton";
import styles from "./inbox.module.css";

interface Props {
  item: Item;
  busy: boolean;
  act: (run: () => Promise<Item>, done: string) => Promise<boolean>;
}

/** 答えを送り、項目を読み直す。先に別の場所で答えていたら、食い違い（409）として扱う。 */
async function send(id: number, json: unknown): Promise<Item> {
  const { applied } = await api<{ applied: boolean }>(`/worker/asks/${id}/answer`, {
    method: "POST",
    json,
  });
  if (!applied) throw new ApiError(409);
  return api<Item>(`/items/${id}`);
}

/** 見えない文字と、文字の向きを変える文字を、番号で見せる（実際と違う操作に見せないため）。 */
function visible(text: string): string {
  return text.replace(
    /[\p{Cf}\p{Zl}\p{Zp}]|(?![\n\t])\p{Cc}/gu,
    (char) => `\\u{${char.codePointAt(0)!.toString(16)}}`,
  );
}

/** 作業役の作業と、作業役が止まった所の質問・承認。 */
export function WorkerPanel({ item, busy, act }: Props) {
  if (item.kind === "worker_task") return <Task item={item} />;
  return (
    <section className={styles.decide} aria-label="作業役の質問">
      <p className={styles.meta}>
        <a href={`/?item=${item.worker?.task_id}`}>この質問が出た作業を開く</a>（{item.worker?.project}）
      </p>
      {item.state === "answered" && (
        <p className={styles.waiting}>答えました。作業役が続きを始めるのを待っています（1〜2 分）。</p>
      )}
      {item.state === "closed" && <p className={styles.waiting}>作業が終わったため、閉じました。</p>}
      {item.worker?.tool === "AskUserQuestion" ? (
        <Questions item={item} busy={busy} act={act} />
      ) : (
        <Operation item={item} busy={busy} act={act} />
      )}
    </section>
  );
}

function Task({ item }: { item: Item }) {
  const asks = item.worker?.asks ?? [];
  const result = [...item.events].reverse().find((event) => event.type === "answered");
  return (
    <section className={styles.decide} aria-label="作業">
      {item.state === "running" && <p className={styles.waiting}>作業役が動いています。</p>}
      {item.state === "waiting" && (
        <p className={styles.waiting}>下の質問の答えを待っています。</p>
      )}
      {result?.body && <p className={styles.draftText}>{result.body}</p>}
      <h3 className={styles.sectionTitle}>頼んだこと（{item.worker?.project}）</h3>
      <p className={styles.draftText}>{item.body}</p>
      {asks.length > 0 && (
        <>
          <h3 className={styles.sectionTitle}>質問と承認</h3>
          <ul className={styles.events}>
            {asks.map((ask) => (
              <li key={ask.id} className={styles.event}>
                <a href={`/?item=${ask.id}`}>{ask.title}</a>（{stateLabel[ask.state]}）
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function Questions({ item, busy, act }: Props) {
  const questions = (item.worker?.input?.questions ?? []) as WorkerQuestion[];
  const [picked, setPicked] = useState<Record<number, string[]>>({});
  const [free, setFree] = useState<Record<number, string>>({});

  if (item.state !== "needs_answer") {
    const answers = item.worker?.answer?.answers ?? {};
    return (
      <>
        {questions.map(({ question }) => (
          <div key={question}>
            <h3 className={styles.sectionTitle}>{question}</h3>
            <p className={styles.draftText}>{answers[question] ?? "（答えなし）"}</p>
          </div>
        ))}
      </>
    );
  }

  // 自由に書いた答えがあれば、それを使う。無ければ、選んだもの。
  const answerOf = (index: number) => free[index]?.trim() || (picked[index] ?? []).join(", ");
  const complete = questions.every((_, index) => answerOf(index) !== "");
  const choose = (index: number, label: string, many: boolean) =>
    setPicked((before) => {
      const now = before[index] ?? [];
      if (!many) return { ...before, [index]: [label] };
      const next = now.includes(label) ? now.filter((l) => l !== label) : [...now, label];
      return { ...before, [index]: next };
    });

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (!complete || busy) return;
        const answers = Object.fromEntries(questions.map((q, index) => [q.question, answerOf(index)]));
        void act(() => send(item.id, { answers }), "答えを送りました。");
      }}
    >
      {questions.map((q, index) => (
        <fieldset key={q.question} className={styles.question}>
          <legend className={styles.sectionTitle}>{q.question}</legend>
          {(q.options ?? []).map((option) => (
            <label key={option.label} className={styles.choice}>
              <input
                type={q.multiSelect ? "checkbox" : "radio"}
                name={`question-${index}`}
                checked={(picked[index] ?? []).includes(option.label)}
                disabled={(free[index] ?? "").trim() !== ""}
                onChange={() => choose(index, option.label, q.multiSelect === true)}
              />
              <span>
                {option.label}
                {option.description && <span className={styles.meta}>{option.description}</span>}
              </span>
            </label>
          ))}
          <label htmlFor={`free-${index}`} className={styles.label}>
            自由に書く（書くと、上の選択の代わりに使います）
          </label>
          <input
            id={`free-${index}`}
            className={styles.input}
            maxLength={2000}
            value={free[index] ?? ""}
            onChange={(event) => setFree((before) => ({ ...before, [index]: event.target.value }))}
          />
        </fieldset>
      ))}
      <div className={styles.actions}>
        <button type="submit" className={styles.button} data-tone="primary" disabled={busy || !complete}>
          答える
        </button>
      </div>
    </form>
  );
}

function Operation({ item, busy, act }: Props) {
  const [reason, setReason] = useState("");
  const input = item.worker?.input ?? {};
  // 文字列の command と description だけを読みやすい形で出し、ほかは全部 JSON で出す。
  const command = typeof input.command === "string" ? input.command : null;
  const description = typeof input.description === "string" ? input.description : null;
  const rest = Object.fromEntries(
    Object.entries(input).filter(
      ([key]) =>
        !(key === "command" && command !== null) && !(key === "description" && description !== null),
    ),
  );
  const answer = item.worker?.answer;
  return (
    <>
      <h3 className={styles.sectionTitle}>実行しようとしていること（{item.worker?.tool}）</h3>
      {/* 許可するのは、ここに見えているものの全部。省かずに、そのままの文字で見せる。 */}
      {command !== null && <pre className={styles.command}>{visible(command)}</pre>}
      {Object.keys(rest).length > 0 && (
        <pre className={styles.command}>{visible(JSON.stringify(rest, null, 2))}</pre>
      )}
      {description !== null && (
        <p className={styles.meta}>作業役の説明：{visible(description)}</p>
      )}
      {answer && (
        <p className={styles.waiting}>
          {answer.allow ? "許可しました。" : `却下しました。${answer.reason ?? ""}`}
        </p>
      )}
      {item.state === "awaiting_go" && (
        <div className={styles.actions}>
          <ConfirmButton
            label="許可する"
            confirmLabel="この内容で 1 回だけ許可する"
            tone="primary"
            disabled={busy}
            onConfirm={() => act(() => send(item.id, { allow: true }), "許可しました。")}
          />
          <ConfirmButton
            label="却下する"
            confirmLabel="実行させない"
            tone="danger"
            disabled={busy}
            extra={
              <span className={styles.confirmField}>
                <label htmlFor="refuse-reason" className={styles.label}>
                  理由（任意。作業役に伝わります）
                </label>
                <input
                  id="refuse-reason"
                  className={styles.input}
                  maxLength={2000}
                  value={reason}
                  onChange={(event) => setReason(event.target.value)}
                />
              </span>
            }
            onConfirm={() =>
              act(
                () => send(item.id, { allow: false, ...(reason.trim() && { reason: reason.trim() }) }),
                "却下しました。",
              )
            }
          />
        </div>
      )}
    </>
  );
}
