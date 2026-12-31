"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, type HostReport, type HostSession, type WaitingSessions } from "@/lib/api";
import { formatShort, type Look } from "@/lib/labels";
import styles from "./inbox.module.css";

const REFRESH_MS = 30_000;

const stateText: Record<HostSession["state"], string> = {
  question: "質問待ち",
  permission: "許可待ち",
  reply: "返事待ち",
  finished: "終わった",
  failed: "失敗して止まった",
};

const stateLook: Partial<Record<HostSession["state"], Look>> = {
  question: "you",
  permission: "you",
  reply: "you",
  failed: "bad",
};

function reportText(host: HostReport): string {
  if (host.trouble === "new") return "まだ報告がありません";
  if (host.trouble === "silent") {
    return `${formatShort(host.reported_at ?? "")} から報告がありません`;
  }
  if (host.trouble === "unreadable") {
    return host.list_at === null
      ? "セッションの一覧を読めません"
      : `${formatShort(host.list_at)} から、セッションの一覧を読めていません`;
  }
  return `${formatShort(host.reported_at ?? "")} に報告`;
}

export interface Waiting {
  seen: WaitingSessions | null;
  failed: boolean;
}

/** 各ホストが知らせた Claude Code のセッション。受信箱の 1 行と、切り替えの数と、一覧で使う。 */
export function useWaiting(): Waiting {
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

  return { seen, failed };
}

/** 報告するホストがあるか（鍵を設定していなければ無い）。読めないうちは、無いと決めない。 */
export const hasHosts = ({ seen, failed }: Waiting) =>
  seen === null ? failed : seen.hosts.length > 0;

/** 受信箱の上の 1 行。待ちも、分からないことも無ければ、何も出さない。 */
export function SessionsLine({ waiting, href }: { waiting: Waiting; href: string }) {
  const { seen, failed } = waiting;
  const count = seen?.waiting.length ?? 0;
  const troubled = seen?.hosts.filter((host) => host.trouble !== null).length ?? 0;
  if (count === 0 && troubled === 0 && !failed) return null;
  return (
    <Link className={styles.sessionsLine} href={href}>
      <span>
        {count > 0 && (
          <span>
            返事待ちのセッション <b>{count}</b>
          </span>
        )}
        {/* 読めなかったのを、待ちが無いのと取り違えない。 */}
        {failed && <span>セッションの様子を読み込めませんでした</span>}
        {troubled > 0 && (
          <span>
            報告が途切れたホスト <b>{troubled}</b>
          </span>
        )}
      </span>
      <span className={styles.sessionsOpen}>見る</span>
    </Link>
  );
}

/** 「セッション」の画面。答えると、次の報告で「あなたの番」から消える。 */
export function Sessions({ waiting: { seen, failed } }: { waiting: Waiting }) {
  if (seen === null) {
    return (
      <p className={styles.empty} role="status">
        {failed ? "セッションの様子を読み込めませんでした。" : "読み込み中"}
      </p>
    );
  }
  if (seen.hosts.length === 0) {
    return <p className={styles.empty}>セッションを知らせるホストは、設定されていません。</p>;
  }
  const stale = new Set(seen.hosts.filter((h) => h.trouble !== null).map((h) => h.host));

  const row = (session: HostSession) => {
    const text = (
      <>
        <span className={styles.rowTitle}>{session.name}</span>
        <span className={styles.rowMeta}>
          <span className={styles.badge} data-look={stateLook[session.state]}>
            {stateText[session.state]}
          </span>
          {session.host}・{session.folder}・{formatShort(session.since)}
          {stale.has(session.host) && "・最後に分かった様子"}
          {session.url !== null && <span className={styles.sessionsOpen}>開く ↗</span>}
        </span>
      </>
    );
    return (
      <li key={`${session.host}/${session.id}`} className={styles.rowLine}>
        {session.url === null ? (
          <div className={styles.row} data-look={stateLook[session.state]}>
            {text}
          </div>
        ) : (
          <a
            className={styles.row}
            data-look={stateLook[session.state]}
            href={session.url}
            target="_blank"
            rel="noreferrer"
          >
            {text}
          </a>
        )}
      </li>
    );
  };

  const group = (title: string, sessions: HostSession[], attention = false) => (
    <section aria-label={title}>
      <h2 className={styles.sessionsTitle} data-attention={attention && sessions.length > 0}>
        {title} <span>{sessions.length}</span>
      </h2>
      {sessions.length > 0 ? (
        <ul className={styles.list}>{sessions.map(row)}</ul>
      ) : (
        <p className={styles.sessionsNote}>
          {/* 分からないホストがあるときは、「無い」と言い切らない。 */}
          {stale.size > 0 || failed ? "分かっている中には、ありません。" : "ありません。"}
        </p>
      )}
    </section>
  );

  return (
    <>
      {failed && (
        <p className={styles.sessionsNote} role="status" data-trouble>
          最新の様子を読み込めませんでした。下は、前に読めたときのものです。
        </p>
      )}
      {group("あなたの番", seen.waiting, true)}
      {group("終わった（24 時間まで）", seen.ended)}
      <section aria-label="ホストの報告">
        <h2 className={styles.sessionsTitle}>
          ホスト <span>{seen.hosts.length}</span>
        </h2>
        <ul className={styles.hosts}>
          {seen.hosts.map((host) => (
            <li key={host.host} className={styles.host} data-bad={host.trouble !== null && host.trouble !== "new"}>
              <h3>
                <span>{host.host}</span>
              </h3>
              <p>{reportText(host)}</p>
            </li>
          ))}
        </ul>
        <p className={styles.sessionsNote}>
          ここに無いホストのセッションは、待っていても出ません。
        </p>
      </section>
    </>
  );
}
