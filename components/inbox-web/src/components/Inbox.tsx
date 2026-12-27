"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  api,
  isArchivable,
  type BulkArchiveResult,
  type ItemList,
  type ItemSummary,
  newKey,
  TASK_MAX,
} from "@/lib/api";
import { formatTime, kindLabel, sourceLabel, stateLabelOf } from "@/lib/labels";
import { ConfirmButton } from "./ConfirmButton";
import { ItemDetail } from "./ItemDetail";
import { hasHosts, Sessions, SessionsLine, useWaiting } from "./Sessions";
import { type Tab, Tabs } from "./Tabs";
import { Work, WorkAsk, yourTurn } from "./Work";
import styles from "./inbox.module.css";

const REFRESH_MS = 60_000;
const ASK_MAX = 2000;

/** 左（スマホでは全体）に出すもの。URL の `view` に入る。 */
type View = "inbox" | "archived" | "work" | "sessions";
const OTHER_VIEWS: (string | null)[] = ["archived", "work", "sessions"];

export function Inbox() {
  const router = useRouter();
  const params = useSearchParams();
  const selected = Number(params.get("item")) || null;
  // 項目の一覧は 2 つ：受信箱（アーカイブしていないもの）と、アーカイブ済み。
  const given = params.get("view");
  const view: View = OTHER_VIEWS.includes(given) ? (given as View) : "inbox";
  const showArchived = view === "archived";
  const waiting = useWaiting();
  // 2 つの一覧は別に持つ。切り替えた直後や、遅れて届いた返事で、もう一方の一覧を出さないため。
  const [lists, setLists] = useState<{ inbox?: ItemList; archived?: ItemList }>({});
  const list = (showArchived ? lists.archived : lists.inbox) ?? null;
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  // 選んで片付ける：選んでいる間だけ、各行にチェックが出る。
  const [picking, setPicking] = useState(false);
  const [picked, setPicked] = useState<Set<number>>(new Set());

  const handleError = useCallback(
    (error: unknown): boolean => {
      if (error instanceof ApiError && error.status === 401) {
        router.replace("/login");
        return true;
      }
      return false;
    },
    [router],
  );

  const load = useCallback(async () => {
    try {
      const next = await api<ItemList>(showArchived ? "/items?archived=true" : "/items");
      setLists((old) => ({ ...old, [showArchived ? "archived" : "inbox"]: next }));
      setFailed(false);
    } catch (error) {
      if (!handleError(error)) setFailed(true);
    }
  }, [showArchived, handleError]);

  useEffect(() => {
    const first = setTimeout(load, 0);
    const timer = setInterval(load, REFRESH_MS);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [load]);

  const href = (item: number | null, to: View = view) => {
    const query = new URLSearchParams();
    if (to !== "inbox") query.set("view", to);
    if (item !== null) query.set("item", String(item));
    const text = query.toString();
    return text ? `/?${text}` : "/";
  };

  const switchView = (archived: boolean) => {
    setPicking(false);
    setPicked(new Set());
    setMessage(null);
    router.push(href(null, archived ? "archived" : "inbox"));
  };

  /** 片付けの操作を 1 つ実行し、一覧を読み直す。 */
  const act = async (run: () => Promise<string>) => {
    setBusy(true);
    setMessage(null);
    try {
      setMessage(await run());
    } catch (error) {
      if (!handleError(error)) setMessage("操作に失敗しました。もう一度試してください。");
    } finally {
      setBusy(false);
      await load();
    }
  };

  const archiveOne = (item: ItemSummary) =>
    act(async () => {
      await api(`/items/${item.id}/archive`, { method: "POST" });
      if (item.id === selected) router.push(href(null));
      return "アーカイブしました。";
    });

  const restoreOne = (item: ItemSummary) =>
    act(async () => {
      await api(`/items/${item.id}/archive`, { method: "DELETE" });
      if (item.id === selected) router.push(href(null));
      return "受信箱に戻しました。";
    });

  const archiveRead = () =>
    act(async () => {
      const result = await api<BulkArchiveResult>("/items/archive-read", { method: "POST" });
      if (selected !== null && result.archived.includes(selected)) router.push(href(null));
      return result.archived.length === 0
        ? "片付けるものはありませんでした。"
        : `${result.archived.length} 件をアーカイブしました。`;
    });

  const archivePicked = () =>
    act(async () => {
      const result = await api<BulkArchiveResult>("/items/archive", {
        method: "POST",
        json: { ids: [...picked] },
      });
      const skipped = result.skipped?.length ?? 0;
      if (selected !== null && result.archived.includes(selected)) router.push(href(null));
      setPicking(false);
      setPicked(new Set());
      return skipped === 0
        ? `${result.archived.length} 件をアーカイブしました。`
        : `${result.archived.length} 件をアーカイブしました。${skipped} 件は、まだ片付けられない状態です。`;
    });

  const togglePick = (id: number) =>
    setPicked((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const logout = async () => {
    try {
      await api("/session", { method: "DELETE" });
    } finally {
      router.replace("/login");
    }
  };

  // 頼む：書いた用件が 1 つの項目になり、結果は同じ項目に返る。
  const [askText, setAskText] = useState("");
  // 頼む先：空なら予定・タスク・家計簿。プロジェクトの名前なら、作業役の作業になる。
  const [projects, setProjects] = useState<string[]>([]);
  const [askTo, setAskTo] = useState("");
  // 送り直しても作業が 2 つにならないよう、書いた文ごとに 1 つ持つ。
  const [askKey, setAskKey] = useState(newKey);
  useEffect(() => {
    // 取れなければ、頼む先を出さない（予定・タスク・家計簿は、今までどおり頼める）。
    api<string[]>("/worker/projects").then(setProjects, () => setProjects([]));
  }, []);
  const writeAsk = (text: string) => {
    setAskText(text);
    setAskKey(newKey()); // 直した文は、別の頼みとして送る。
  };
  const ask = (to: string, view: View) =>
    act(async () => {
      const text = askText.trim();
      const made =
        to === ""
          ? await api<ItemSummary>("/requests", { method: "POST", json: { text } })
          : await api<ItemSummary>("/worker/tasks", {
              method: "POST",
              json: { text, project: to, key: askKey },
            });
      setAskText("");
      setAskTo(""); // 次の用件が、作業にならないように戻す。
      setAskKey(newKey());
      router.push(href(made.id, view));
      return "受け付けました。";
    });

  const [onlyWork, setOnlyWork] = useState(false);
  const all = list?.items ?? [];
  const items = onlyWork ? all.filter((item) => item.kind.startsWith("worker_")) : all;
  // 「既読をすべて」は、絞り込みに関係なく全部に効くので、全部を数える。
  const readCount = all.filter(
    (item) =>
      item.state === "read" ||
      item.state === "sent" ||
      item.state === "closed" ||
      (item.kind !== "notice" && isArchivable(item)),
  ).length;
  const asking = list?.needs_answer_count ?? 0;

  // アーカイブ済みを見ている間は、受信箱の数を読んでいないので、数を出さない。
  const inboxCount = showArchived ? 0 : (list?.awaiting_go_count ?? 0) + asking;
  // 作業役を使っていなければ、「作業」は出さない。
  const showWork =
    view === "work" || projects.length > 0 || all.some((item) => item.kind.startsWith("worker_"));
  const workCount = showArchived ? 0 : yourTurn(all).length;
  // プロジェクトが 1 つなら、選ばせない。
  const workTo = projects.length === 1 ? projects[0] : askTo;
  const showSessions = view === "sessions" || hasHosts(waiting);
  const tabs: Tab[] = [
    { label: "受信箱", href: "/", current: view === "inbox" || showArchived, count: inboxCount },
    ...(showWork
      ? [{ label: "作業", href: href(null, "work"), current: view === "work", count: workCount }]
      : []),
    ...(showSessions
      ? [
          {
            label: "セッション",
            href: href(null, "sessions"),
            current: view === "sessions",
            count: waiting.seen?.waiting.length ?? 0,
          },
        ]
      : []),
  ];
  // 受信箱だけなら、切り替えも出さない。
  const showTabs = tabs.length > 1;

  /** 一覧の 1 行。選んで片付けるのは、受信箱だけ。 */
  const row = (item: ItemSummary, choosing = picking) => (
    <li key={item.id} className={styles.rowLine}>
      {choosing && (
        <input
          type="checkbox"
          className={styles.pick}
          aria-label={`選ぶ：${item.title}`}
          checked={picked.has(item.id)}
          disabled={!isArchivable(item)}
          title={isArchivable(item) ? undefined : "終わった後に片付けられます"}
          onChange={() => togglePick(item.id)}
        />
      )}
      <button
        type="button"
        className={styles.row}
        aria-current={item.id === selected ? "true" : undefined}
        data-attention={
          item.state === "awaiting_go" ||
          item.state === "unread" ||
          item.state === "needs_answer" ||
          item.check_late === true
        }
        onClick={() => router.push(href(item.id))}
      >
        <span className={styles.rowTitle}>{item.title}</span>
        <span className={styles.rowMeta}>
          <span className={styles.badge} data-state={item.state}>
            {item.kind === "notice" ? kindLabel.notice : stateLabelOf(item)}
          </span>
          {sourceLabel[item.source] ?? item.source}・{formatTime(item.created_at)}
        </span>
      </button>
      {!choosing && showArchived && (
        <button
          type="button"
          className={styles.rowAction}
          aria-label={`受信箱に戻す：${item.title}`}
          disabled={busy}
          onClick={() => restoreOne(item)}
        >
          戻す
        </button>
      )}
      {!choosing && !showArchived && isArchivable(item) && (
        <button
          type="button"
          className={styles.rowAction}
          aria-label={`アーカイブ：${item.title}`}
          disabled={busy}
          onClick={() => archiveOne(item)}
        >
          片付ける
        </button>
      )}
    </li>
  );

  const notices = (
    <>
      {message && (
        <p className={styles.info} role="status">
          {message}
        </p>
      )}
      {failed && (
        <p className={styles.error} role="alert">
          一覧を読み込めませんでした。
          <button type="button" className={styles.linkButton} onClick={load}>
            もう一度試す
          </button>
        </p>
      )}
    </>
  );

  return (
    <div className={styles.shell} data-selected={selected !== null} data-tabs={showTabs} data-view={view}>
      <aside
        className={styles.listPane}
        aria-label={
          view === "sessions" ? "セッションの一覧" : view === "work" ? "作業の一覧" : "項目の一覧"
        }
      >
        <header className={styles.listHeader}>
          <h1 className={styles.brand}>SAYORI</h1>
          <button type="button" className={styles.linkButton} onClick={logout}>
            ログアウト
          </button>
          <p className={styles.counts} aria-live="polite">
            {list === null
              ? "読み込み中"
              : showArchived
                ? `アーカイブ済み ${list.archived_count} 件`
                : `GO 待ち ${list.awaiting_go_count} 件・未読 ${list.unread_count} 件` +
                  (asking > 0 ? `・聞いています ${asking} 件` : "")}
          </p>
        </header>

        {showTabs && <Tabs tabs={tabs} />}

        {view === "inbox" && <SessionsLine waiting={waiting} href={href(null, "sessions")} />}

        {view === "sessions" ? (
          <Sessions waiting={waiting} />
        ) : view === "work" ? (
          <>
            {notices}
            <Work items={list?.items ?? null} failed={failed} row={(item) => row(item, false)} />
            {projects.length > 0 && (
              <WorkAsk
                projects={projects}
                to={workTo}
                text={askText}
                busy={busy}
                onTo={setAskTo}
                onText={writeAsk}
                onAsk={() => void ask(workTo, "work")}
              />
            )}
          </>
        ) : (
          <>
            {!showArchived && (
              <form
                className={styles.ask}
                onSubmit={(event) => {
                  event.preventDefault();
                  if (askText.trim() !== "" && !busy) void ask(askTo, "inbox");
                }}
              >
                {projects.length > 0 && (
                  <>
                    <label htmlFor="ask-to" className={styles.label}>
                      頼む先
                    </label>
                    <select
                      id="ask-to"
                      className={styles.input}
                      value={askTo}
                      onChange={(event) => setAskTo(event.target.value)}
                    >
                      <option value="">予定・タスク・家計簿</option>
                      {projects.map((name) => (
                        <option key={name} value={name}>
                          作業：{name}
                        </option>
                      ))}
                    </select>
                  </>
                )}
                <label htmlFor="ask" className={styles.label}>
                  頼む
                </label>
                <span className={styles.askLine}>
                  {askTo === "" ? (
                    <input
                      id="ask"
                      className={styles.input}
                      value={askText}
                      maxLength={ASK_MAX}
                      onChange={(event) => writeAsk(event.target.value)}
                      placeholder="例：来週火曜 15 時に歯医者"
                      enterKeyHint="send"
                    />
                  ) : (
                    <textarea
                      id="ask"
                      className={styles.textarea}
                      rows={4}
                      value={askText}
                      maxLength={TASK_MAX}
                      onChange={(event) => writeAsk(event.target.value)}
                      placeholder="例：一覧を新しい順にして"
                      aria-describedby="ask-note"
                    />
                  )}
                  <button
                    type="submit"
                    className={styles.button}
                    data-tone="primary"
                    data-size="small"
                    disabled={busy || askText.trim() === "" || (askTo === "" && askText.length > ASK_MAX)}
                  >
                    頼む
                  </button>
                </span>
                {askTo !== "" && (
                  <p id="ask-note" className={styles.meta}>
                    1 行目は題になり、スマホの通知に出ます。
                  </p>
                )}
              </form>
            )}

            <div className={styles.toolbar}>
              {!picking && (
                <label className={styles.toggle}>
                  <input
                    type="checkbox"
                    checked={onlyWork}
                    onChange={(event) => setOnlyWork(event.target.checked)}
                  />
                  作業だけ
                </label>
              )}
              {showArchived ? (
                <button type="button" className={styles.linkButton} onClick={() => switchView(false)}>
                  ← 受信箱へ
                </button>
              ) : picking ? (
                <>
                  <button
                    type="button"
                    className={styles.button}
                    data-tone="primary"
                    data-size="small"
                    disabled={busy || picked.size === 0}
                    onClick={archivePicked}
                  >
                    選んだ {picked.size} 件をアーカイブ
                  </button>
                  <button
                    type="button"
                    className={styles.linkButton}
                    onClick={() => {
                      setPicking(false);
                      setPicked(new Set());
                    }}
                  >
                    選ぶのをやめる
                  </button>
                </>
              ) : (
                <>
                  <button
                    type="button"
                    className={styles.linkButton}
                    disabled={items.length === 0}
                    onClick={() => setPicking(true)}
                  >
                    選んで片付ける
                  </button>
                  <ConfirmButton
                    label="既読をすべてアーカイブ"
                    confirmLabel={`既読の ${readCount} 件をアーカイブする`}
                    tone="plain"
                    size="small"
                    disabled={busy || readCount === 0}
                    onConfirm={archiveRead}
                  />
                  <button type="button" className={styles.linkButton} onClick={() => switchView(true)}>
                    アーカイブ済み{list ? `（${list.archived_count}）` : ""}
                  </button>
                </>
              )}
            </div>

            {notices}
            {list !== null && items.length === 0 && (
              <p className={styles.empty}>
                {onlyWork
                  ? "作業はありません。"
                  : showArchived
                    ? "アーカイブした項目はありません。"
                    : "項目はありません。"}
              </p>
            )}

            <ul className={styles.list}>
              {items.map((item) => row(item))}
            </ul>
          </>
        )}
      </aside>
      <main className={styles.detailPane}>
        {selected === null ? (
          <p className={styles.placeholder}>{view === "sessions"
              ? "セッションを押すと、Claude の画面が開きます。"
              : "左の一覧から項目を選んでください。"}</p>
        ) : (
          <ItemDetail
            key={selected}
            id={selected}
            onChanged={load}
            onBack={() => router.push(href(null))}
          />
        )}
      </main>
    </div>
  );
}
