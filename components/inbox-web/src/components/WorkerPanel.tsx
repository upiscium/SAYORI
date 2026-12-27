"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, newKey, TASK_MAX, type Item, type ItemList, type WorkerQuestion } from "@/lib/api";
import { checkLabel, formatTime, stateLabel } from "@/lib/labels";
import { ConfirmButton } from "./ConfirmButton";
import { Prose } from "./Prose";
import styles from "./inbox.module.css";

type Answer = NonNullable<NonNullable<Item["worker"]>["answer"]>;

interface Props {
  item: Item;
  busy: boolean;
  act: (run: () => Promise<Item>, done: string) => Promise<boolean>;
}

/** 答えを送り、項目を読み直す。先に別の場所で答えていたら、食い違い（409）として扱う。 */
async function send(item: Item, answer: Answer): Promise<Item> {
  const { applied } = await api<{ applied: boolean }>(`/worker/asks/${item.id}/answer`, {
    method: "POST",
    json: answer,
  });
  if (!applied) throw new ApiError(409);
  try {
    return await api<Item>(`/items/${item.id}`);
  } catch {
    // 答えは入っている。読み直しだけの失敗を「操作に失敗」と見せない（10 秒おきの読み直しに任せる）。
    return { ...item, state: "answered", worker: { ...item.worker!, answer } };
  }
}

/** ほかの項目へのリンク。開いていた一覧（「作業」など）に戻れるよう、`view` を引き継ぐ。 */
function useItemHref() {
  const view = useSearchParams().get("view");
  return (id: number | undefined) =>
    view === null ? `/?item=${id}` : `/?view=${encodeURIComponent(view)}&item=${id}`;
}

/** 作業役の作業と、作業役が止まった所の質問・承認。 */
export function WorkerPanel({ item, busy, act }: Props) {
  const itemHref = useItemHref();
  if (item.kind === "worker_task") return <Task item={item} busy={busy} act={act} />;
  return (
    <section className={styles.decide} aria-label="作業役の質問">
      <p className={styles.meta}>
        <a href={itemHref(item.worker?.task_id)}>この質問が出た作業を開く</a>（{item.worker?.project}）
      </p>
      {item.worker?.task_text && (
        <p className={styles.meta}>
          頼んだこと：
          <span className={styles.excerpt}>{item.worker.task_text}</span>
        </p>
      )}
      {item.state === "answered" && (
        <p className={styles.waiting}>答えました。作業役が続きを始めるのを待っています（1〜2 分）。</p>
      )}
      {item.state === "closed" && <p className={styles.waiting}>作業が終わったため、閉じました。</p>}
      {item.worker?.tool === "AskUserQuestion" ? (
        <Questions item={item} busy={busy} act={act} />
      ) : (
        <Operation item={item} busy={busy} act={act} />
      )}
      {item.state !== "needs_answer" && item.state !== "awaiting_go" && <NextAsk id={item.id} />}
    </section>
  );
}

/** 答えた後に、ほかの開いている質問への道を出す。続けて許可を押してしまわないよう、自動では移らない。 */
function NextAsk({ id }: { id: number }) {
  const itemHref = useItemHref();
  const [open, setOpen] = useState<number[]>([]);
  useEffect(() => {
    let gone = false;
    api<ItemList>("/items?kind=worker_ask").then(
      ({ items }) => {
        if (gone) return;
        const asks = items.filter((i) => i.state === "needs_answer" || i.state === "awaiting_go");
        setOpen(asks.map((i) => i.id).filter((other) => other !== id));
      },
      () => {}, // 取れなければ出さない。一覧からは、いつもどおり開ける。
    );
    return () => {
      gone = true;
    };
  }, [id]);
  if (open.length === 0) return null;
  // 一覧は新しい順なので、最後が一番長く待っている。
  return (
    <p>
      <a href={itemHref(open[open.length - 1])}>次の質問（あと {open.length} 件）</a>
    </p>
  );
}

/** 終わった作業の続きを、新しい作業として頼む。 */
function FollowUp({ item, busy, act }: Props) {
  const router = useRouter();
  const itemHref = useItemHref();
  const [text, setText] = useState("");
  const [key, setKey] = useState(newKey);
  const here = useRef(false);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);
  const send = async () => {
    let made = 0;
    const ok = await act(async () => {
      const { id } = await api<{ id: number }>("/worker/tasks", {
        method: "POST",
        json: { text: text.trim(), project: item.worker?.project, key, after_task_id: item.id },
      });
      made = id;
      return item;
    }, "受け付けました。");
    // 送っている間に別の項目へ移っていたら、引き戻さない。
    if (ok && here.current) router.push(itemHref(made));
  };
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (text.trim() !== "" && !busy) void send();
      }}
    >
      <label htmlFor="follow-up" className={styles.label}>
        続きを頼む
      </label>
      <textarea
        id="follow-up"
        className={styles.textarea}
        rows={3}
        value={text}
        maxLength={TASK_MAX}
        onChange={(event) => {
          setText(event.target.value);
          setKey(newKey()); // 直した文は、別の頼みとして送る。
        }}
        placeholder="例：ここも直して"
        aria-describedby="follow-up-note"
      />
      <p id="follow-up-note" className={styles.meta}>
        この作業の変更の上から、新しい作業を始めます。1 行目は題になり、スマホの通知に出ます。
      </p>
      <button type="submit" className={styles.button} data-tone="primary" disabled={busy || text.trim() === ""}>
        続きを頼む
      </button>
    </form>
  );
}

function Task({ item, busy, act }: Props) {
  const itemHref = useItemHref();
  const asks = item.worker?.asks ?? [];
  const checks = item.worker?.checks ?? [];
  const next = checks.find((check) => check.state === "scheduled");
  const result = [...item.events].reverse().find((event) => event.type === "answered");
  return (
    <section className={styles.decide} aria-label="作業">
      {item.worker?.after && (
        <p className={styles.meta}>
          <a href={itemHref(item.worker.after.id)}>{item.worker.after.title}</a> の続き
        </p>
      )}
      {item.worker?.check_late && (
        <p className={styles.error} role="alert">
          予約した確認が抜けています。作業役が続きを始めていないか、途中で止まっています。
        </p>
      )}
      {item.state === "requested" && (
        <>
          <p className={styles.waiting}>受け付けました。1〜2 分で始まります。</p>
          <div className={styles.actions}>
            <ConfirmButton
              label="頼むのをやめる"
              confirmLabel="始まる前に取り消す"
              tone="danger"
              disabled={busy}
              onConfirm={() =>
                act(async () => {
                  await api(`/worker/tasks/${item.id}/cancel`, { method: "POST" });
                  return api<Item>(`/items/${item.id}`);
                }, "取り消しました。")
              }
            />
          </div>
        </>
      )}
      {item.state === "closed" && <p className={styles.waiting}>始まる前に取り消しました。</p>}
      {item.state === "running" && (
        <p className={styles.waiting}>
          {item.worker?.progress === "preparing"
            ? "作業場所を準備しています。"
            : "作業役が動いています" +
              (item.worker?.active_at ? `（最後に動いたのは ${formatTime(item.worker.active_at)}）。` : "。")}
        </p>
      )}
      {item.state === "waiting" && (
        <p className={styles.waiting}>{asks.some((ask) => ask.state === "needs_answer" || ask.state === "awaiting_go")
            ? "下の質問の答えを待っています。"
            : next
              ? `${formatTime(next.due_at)} に続きを確かめます。`
            : "答えがそろいました。作業役が続きを始めるのを待っています（1〜2 分）。"}
        </p>
      )}
      {result?.body && (
        <Prose label="結果" breaks>
          {result.body}
        </Prose>
      )}
      {(item.state === "done" || item.state === "failed") && <FollowUp item={item} busy={busy} act={act} />}
      <h3 className={styles.sectionTitle}>頼んだこと（{item.worker?.project}）</h3>
      <Prose label="頼んだこと" breaks>
        {item.body}
      </Prose>
      {checks.length > 0 && (
        <>
          <h3 className={styles.sectionTitle}>時間を空けた確認</h3>
          <ul className={styles.events}>
            {checks.map((check) => (
              <li key={check.id} className={styles.event}>
                {formatTime(check.due_at)}：{check.what}（{checkLabel[check.state]}）
              </li>
            ))}
          </ul>
        </>
      )}
      {asks.length > 0 && (
        <>
          <h3 className={styles.sectionTitle}>質問と承認</h3>
          <ul className={styles.events}>
            {asks.map((ask) => (
              <li key={ask.id} className={styles.event}>
                <a href={itemHref(ask.id)}>{ask.title}</a>（{stateLabel[ask.state]}）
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
        void act(() => send(item, { answers }), "答えを送りました。");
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
                {option.preview && <span className={styles.command}>{option.preview}</span>}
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
  // 後で確かめるコマンドの許可は、この作業の間、同じコマンドに効く。ほかの操作は 1 回だけ。
  const repeats =
    item.worker?.tool?.split("__").pop() === "check_later" && item.worker?.input?.command !== undefined;
  const [reason, setReason] = useState("");
  const answer = item.worker?.answer;
  return (
    <>
      <h3 className={styles.sectionTitle}>実行しようとしていること（{item.worker?.tool === "publish" ? "GitHub に出す" : item.worker?.tool}）</h3>
      {/* 許可するのは、ここに見えているものの全部。省かずに、そのままの文字で見せる。 */}
      {item.worker?.shown ? (
        <pre className={styles.command}>{item.worker.shown}</pre>
      ) : (
        <p className={styles.error}>操作の中身を読めません。中身が見えるまで、許可はできません。</p>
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
            confirmLabel={repeats ? "この作業の確認に許可する" : "この内容で 1 回だけ許可する"}
            tone="primary"
            disabled={busy || !item.worker?.shown}
            onConfirm={() => act(() => send(item, { allow: true }), "許可しました。")}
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
                () => send(item, { allow: false, ...(reason.trim() && { reason: reason.trim() }) }),
                "却下しました。",
              )
            }
          />
        </div>
      )}
    </>
  );
}
