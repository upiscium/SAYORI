"use client";

import Link from "next/link";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type HostReport,
  type HostSession,
  SESSION_NAME_MAX,
  type WaitingSessions,
} from "@/lib/api";
import { formatShort, type Look } from "@/lib/labels";
import { Menu } from "./Menu";
import { SendForm } from "./SendForm";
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
  load: () => Promise<void>;
}

/** 各ホストが知らせた Claude Code のセッション。受信箱の 1 行と、切り替えの数と、一覧で使う。 */
export function useWaiting(): Waiting {
  const [seen, setSeen] = useState<WaitingSessions | null>(null);
  const [failed, setFailed] = useState(false);
  // 片付けた直後に、その前に頼んだ読み込みが届いても、行を戻さない。
  const newest = useRef(0);

  const load = useCallback(async () => {
    const mine = ++newest.current;
    const next = await api<WaitingSessions>("/hosts/waiting").catch(() => null);
    if (mine !== newest.current) return;
    if (next !== null) setSeen(next);
    setFailed(next === null);
  }, []);

  useEffect(() => {
    const first = setTimeout(load, 0);
    const timer = setInterval(load, REFRESH_MS);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [load]);

  return { seen, failed, load };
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

/** 画面に大きく出す名前。自動の名前（programs-d7 など）は、作業が分かれば小さい字に回す。 */
export const nameOf = (session: HostSession) => session.about ?? session.name;

const pathOf = (session: HostSession) =>
  `/hosts/${encodeURIComponent(session.host)}/sessions/${encodeURIComponent(session.id)}`;

export const putAway = (session: HostSession) =>
  api(`${pathOf(session)}/archive`, { method: "POST", json: { since: session.since } });
export const takeBack = (session: HostSession) =>
  api(`${pathOf(session)}/archive`, { method: "DELETE" });
export const giveName = (session: HostSession, name: string) =>
  api(`${pathOf(session)}/name`, { method: "PUT", json: { name } });

/** 「セッション」の画面。答えると、次の報告で「あなたの番」から消える。 */
export function Sessions({
  waiting: { seen, failed },
  busy,
  said,
  onAway,
  onBack,
  onName,
}: {
  waiting: Waiting;
  busy: boolean;
  /** 操作の結果の知らせ。 */
  said: ReactNode;
  onAway: (session: HostSession) => void;
  onBack: (session: HostSession) => void;
  onName: (session: HostSession, name: string) => Promise<void>;
}) {
  // 一覧は 30 秒ごとに変わる。書いている間に行が消えても、小窓は残す。
  const [naming, setNaming] = useState<HostSession | null>(null);
  if (seen === null) {
    return (
      <p className={styles.empty} role="status">
        {failed ? "セッションの様子を読み込めませんでした。自動で読み直します。" : "読み込み中"}
      </p>
    );
  }
  if (seen.hosts.length === 0) {
    return <p className={styles.empty}>セッションを知らせるホストは、設定されていません。</p>;
  }
  const stale = new Set(seen.hosts.filter((h) => h.trouble !== null).map((h) => h.host));

  const row = (session: HostSession, away = false) => {
    const text = (
      <>
        <span className={styles.rowTitle}>{nameOf(session)}</span>
        <span className={styles.rowMeta}>
          <span className={styles.badge} data-look={stateLook[session.state]}>
            {stateText[session.state]}
          </span>
          {session.host}・{session.about === null ? session.folder : session.name}・{formatShort(session.since)}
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
        {/* 行を押すと Claude が開くので、ボタンは行の外に置く。 */}
        <span className={styles.rowActions}>
          <button
            type="button"
            className={styles.rowAction}
            aria-label={`名前を付ける：${nameOf(session)}`}
            disabled={busy}
            onClick={() => setNaming(session)}
          >
            名前
          </button>
          {away ? (
            <button
              type="button"
              className={styles.rowAction}
              aria-label={`一覧に戻す：${nameOf(session)}`}
              disabled={busy}
              onClick={() => onBack(session)}
            >
              戻す
            </button>
          ) : (
            // 待っている物には出さない。1 分以内の次の質問も、同じ待ちとして隠れるため。
            (session.state === "finished" || session.state === "failed") && (
              <button
                type="button"
                className={styles.rowAction}
                aria-label={`一覧から片付ける：${nameOf(session)}`}
                disabled={busy}
                onClick={() => onAway(session)}
              >
                片付ける
              </button>
            )
          )}
        </span>
      </li>
    );
  };

  const group = (title: string, sessions: HostSession[], attention = false) => (
    <section aria-label={title}>
      <h2 className={styles.sessionsTitle} data-attention={attention && sessions.length > 0}>
        {title} <span>{sessions.length}</span>
      </h2>
      {sessions.length > 0 ? (
        <ul className={styles.list}>{sessions.map((session) => row(session))}</ul>
      ) : (
        // 分からないホストがあるときは、「無い」と言い切らない。
        (stale.size > 0 || failed) && (
          <p className={styles.sessionsNote}>分かっている中には、ありません。</p>
        )
      )}
    </section>
  );

  return (
    <>
      {naming && (
        <Naming
          session={naming}
          busy={busy}
          onName={(name) => onName(naming, name)}
          onClose={() => setNaming(null)}
        />
      )}
      {said}
      {failed && (
        <p className={styles.sessionsNote} role="status" data-trouble>
          最新の様子を読み込めませんでした。下は、前に読めた時のものです。
        </p>
      )}
      {group("あなたの番", seen.waiting, true)}
      {group("終わった（24 時間まで）", seen.ended)}
      {seen.put_away.length > 0 && (
        <details className={styles.putAway}>
          <summary>
            片付けた <b>{seen.put_away.length}</b>
          </summary>
          <ul className={styles.list}>{seen.put_away.map((session) => row(session, true))}</ul>
        </details>
      )}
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

/** 名前を付ける小窓。空にすると、付けた名前を外す。 */
function Naming({
  session,
  busy,
  onName,
  onClose,
}: {
  session: HostSession;
  busy: boolean;
  onName: (name: string) => Promise<void>;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const before = session.given ? session.name : "";
  const [text, setText] = useState(before);
  const name = text.trim();
  const ready = !busy && name !== before;
  const give = () => void onName(name).then(() => dialog.current?.close());
  return (
    <Menu dialog={dialog} id="session-name-menu" title={nameOf(session)} write={field} onClose={onClose}>
      <SendForm className={styles.menuNew} ready={ready} onSend={give}>
        <label htmlFor="session-name" className={styles.hidden}>
          セッションの名前
        </label>
        <input
          id="session-name"
          ref={field}
          className={styles.input}
          value={text}
          maxLength={SESSION_NAME_MAX}
          placeholder="名前"
          autoComplete="off"
          onChange={(event) => setText(event.target.value)}
        />
        <button
          type="button"
          className={styles.button}
          data-tone="primary"
          data-size="small"
          disabled={!ready}
          onClick={give}
        >
          {before !== "" && name === "" ? "外す" : "付ける"}
        </button>
      </SendForm>
    </Menu>
  );
}
