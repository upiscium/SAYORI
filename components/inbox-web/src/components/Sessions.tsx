"use client";

import { useEffect, useState } from "react";
import { api, type HostReport, type HostSession, type WaitingSessions } from "@/lib/api";
import { formatTime } from "@/lib/labels";
import styles from "./inbox.module.css";

const REFRESH_MS = 30_000;

const stateText: Record<HostSession["state"], string> = {
  question: "質問に答えるのを待っています",
  permission: "許可を待っています",
  reply: "返事を待っています",
  finished: "終わりました",
  failed: "失敗して止まりました",
};

function troubleText(host: HostReport): string | null {
  if (host.trouble === "new") return `${host.host}：まだ報告がありません`;
  if (host.trouble === "silent") {
    return `${host.host}：${formatTime(host.reported_at ?? "")} から報告がありません`;
  }
  if (host.trouble === "unreadable") {
    return host.list_at === null
      ? `${host.host}：セッションの一覧を読めません`
      : `${host.host}：${formatTime(host.list_at)} から、セッションの一覧を読めていません`;
  }
  return null;
}

/** 返事を待っている Claude Code のセッション。答えると、次の報告で一覧から消える。 */
export function Sessions() {
  const [seen, setSeen] = useState<WaitingSessions | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const load = () =>
      api<WaitingSessions>("/hosts/waiting").then(
        (next) => {
          setSeen(next);
          setFailed(false);
        },
        () => setFailed(true),
      );
    const first = setTimeout(load, 0);
    const timer = setInterval(load, REFRESH_MS);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, []);

  // 報告するホストが無ければ（鍵を設定していない）、何も出さない。
  if (seen === null) {
    // 読めなかったのを、待ちが無いのと取り違えない。
    return failed ? (
      <p className={styles.sessionsNote} role="status">
        返事を待っているセッションを読み込めませんでした。
      </p>
    ) : null;
  }
  if (seen.hosts.length === 0) return null;
  const troubled = seen.hosts.filter((host) => host.trouble !== null);
  const stale = new Set(troubled.map((host) => host.host));

  const row = (session: HostSession) => {
    const text = (
      <>
        <span className={styles.rowTitle}>{session.name}</span>
        <span className={styles.rowMeta}>
          <span className={styles.badge} data-session={session.state}>
            {stateText[session.state]}
          </span>
          {session.host}・{session.folder}・{formatTime(session.since)}
          {stale.has(session.host) && "・最後に分かった様子"}
          {session.url !== null && <span className={styles.sessionsOpen}>開く ↗</span>}
        </span>
      </>
    );
    return (
      <li key={`${session.host}/${session.id}`} className={styles.rowLine}>
        {session.url === null ? (
          <div className={styles.row}>{text}</div>
        ) : (
          <a className={styles.row} href={session.url} target="_blank" rel="noreferrer">
            {text}
          </a>
        )}
      </li>
    );
  };

  return (
    <section className={styles.sessions} aria-label="Claude Code のセッション">
      <h2 className={styles.sessionsTitle}>返事を待っているセッション</h2>
      {failed && <p className={styles.sessionsNote}>最新の様子を読み込めませんでした。</p>}
      {troubled.map((host) => (
        <p key={host.host} className={styles.sessionsNote} data-trouble>
          {troubleText(host)}
        </p>
      ))}
      {seen.waiting.length > 0 ? (
        <ul className={styles.list}>{seen.waiting.map(row)}</ul>
      ) : (
        // 分からないホストがあるときは、「無い」と言い切らない。
        troubled.length === 0 && !failed && <p className={styles.sessionsNote}>ありません。</p>
      )}
      {seen.ended.length > 0 && (
        <details className={styles.sessionsEnded}>
          <summary>終わったセッション（{seen.ended.length}）</summary>
          <ul className={styles.list}>{seen.ended.map(row)}</ul>
        </details>
      )}
    </section>
  );
}
