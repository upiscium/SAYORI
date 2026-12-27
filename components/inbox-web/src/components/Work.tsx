"use client";

import type { ReactNode } from "react";
import { type ItemSummary, type State, TASK_MAX } from "@/lib/api";
import styles from "./inbox.module.css";

const ENDED: State[] = ["done", "failed", "closed"];

/** 本人が答えるか、見に行くまで進まないもの。いちばん長く待っているものを上にする。 */
export function yourTurn(items: ItemSummary[]): ItemSummary[] {
  return items
    .filter((item) =>
      item.kind === "worker_ask"
        ? item.state === "needs_answer" || item.state === "awaiting_go"
        : item.kind === "worker_task" && item.check_late === true,
    )
    .sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id - b.id);
}

/** 「作業」の画面：作業役の作業を、本人の番・途中のもの・終わったものに分ける。 */
export function Work({
  items,
  failed,
  row,
}: {
  items: ItemSummary[] | null;
  failed: boolean;
  row: (item: ItemSummary) => ReactNode;
}) {
  if (items === null) {
    // 読めなかったのを、作業が無いのと取り違えない。
    return failed ? null : <p className={styles.empty}>読み込み中</p>;
  }
  const yours = yourTurn(items);
  const tasks = items.filter((item) => item.kind === "worker_task" && !yours.includes(item));
  const group = (title: string, found: ItemSummary[], attention = false) => (
    <section className={styles.sessions} aria-label={title}>
      <h2 className={styles.sessionsTitle} data-attention={attention && found.length > 0}>
        {title}
        <span>{found.length}</span>
      </h2>
      {found.length > 0 ? (
        <ul className={styles.list}>{found.map(row)}</ul>
      ) : (
        <p className={styles.sessionsNote}>ありません。</p>
      )}
    </section>
  );
  return (
    <>
      {group("あなたの番", yours, true)}
      {group("途中", tasks.filter((item) => !ENDED.includes(item.state)))}
      {group("終わった", tasks.filter((item) => ENDED.includes(item.state)))}
    </>
  );
}

/** 「作業」の下の「頼む」欄。頼む先はプロジェクトだけ。 */
export function WorkAsk({
  projects,
  to,
  text,
  busy,
  onTo,
  onText,
  onAsk,
}: {
  projects: string[];
  to: string;
  text: string;
  busy: boolean;
  onTo: (project: string) => void;
  onText: (text: string) => void;
  onAsk: () => void;
}) {
  const ready = !busy && to !== "" && text.trim() !== "";
  return (
    <form
      className={`${styles.ask} ${styles.askBelow}`}
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) onAsk();
      }}
    >
      <label htmlFor="ask" className={styles.hidden}>
        頼む
      </label>
      <textarea
        id="ask"
        className={styles.textarea}
        rows={2}
        value={text}
        maxLength={TASK_MAX}
        onChange={(event) => onText(event.target.value)}
        placeholder="作業を頼む（例：一覧を新しい順にして）"
        aria-describedby="ask-note"
      />
      <span className={styles.askLine}>
        <label htmlFor="ask-to" className={styles.hidden}>
          頼む先
        </label>
        <select
          id="ask-to"
          className={styles.input}
          value={to}
          onChange={(event) => onTo(event.target.value)}
        >
          {/* 違うプロジェクトで動き出さないよう、2 つ以上あるときは毎回選ぶ。 */}
          {projects.length > 1 && <option value="">頼む先を選ぶ</option>}
          {projects.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
        <button
          type="submit"
          className={styles.button}
          data-tone="primary"
          data-size="small"
          disabled={!ready}
        >
          頼む
        </button>
      </span>
      <p id="ask-note" className={text === "" ? styles.hidden : styles.meta}>
        1 行目は題になり、スマホの通知に出ます。
      </p>
    </form>
  );
}
