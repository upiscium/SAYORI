"use client";

import type { ReactNode } from "react";
import type { ItemSummary, State } from "@/lib/api";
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
