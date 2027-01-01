"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  api,
  failure,
  isArchivable,
  type BulkArchiveResult,
  type HostSession,
  type ItemList,
  type ItemSummary,
  newKey,
  TASK_MAX,
} from "@/lib/api";
import { kindLabel, lookOf, originOf, stateLabelOf } from "@/lib/labels";
import { ConfirmButton } from "./ConfirmButton";
import { ItemDetail } from "./ItemDetail";
import { SendForm, SendText } from "./SendForm";
import {
  giveName,
  hasHosts,
  nameOf,
  putAway,
  Sessions,
  SessionsLine,
  takeBack,
  useWaiting,
} from "./Sessions";
import { type Tab, Tabs } from "./Tabs";
import { isAway, newDraft, Talk, useTalk } from "./Talk";
import { Work, yourTurn } from "./Work";
import styles from "./inbox.module.css";

const REFRESH_MS = 60_000;
const ASK_MAX = 2000;

/** 左（スマホでは全体）に出すもの。URL の `view` に入る。 */
type View = "talk" | "inbox" | "archived" | "work" | "sessions";
const VIEWS: (string | null)[] = ["talk", "inbox", "archived", "work", "sessions"];

/** 本人が答えるか、見に行くまで進まないもの。 */
const needsYou = (item: ItemSummary) =>
  item.state === "awaiting_go" || item.state === "needs_answer" || item.check_late === true;

export function Inbox() {
  const router = useRouter();
  const params = useSearchParams();
  const selected = Number(params.get("item")) || null;
  // 項目の一覧は 2 つ：受信箱と、片付けたもの。
  const given = params.get("view");
  // 何も付いていなければ「話す」。項目だけを指すリンク（スマホの通知）は、受信箱の項目として開く。
  const view: View = VIEWS.includes(given) ? (given as View) : selected === null ? "talk" : "inbox";
  const showArchived = view === "archived";
  const waiting = useWaiting();
  // 2 つの一覧は別に持つ。切り替えた直後や、遅れて届いた返事で、もう一方の一覧を出さないため。
  const [lists, setLists] = useState<{ inbox?: ItemList; archived?: ItemList }>({});
  const list = (showArchived ? lists.archived : lists.inbox) ?? null;
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  // done：通った操作。行が動くのを見れば分かるので、目には見せず、読み上げにだけ知らせる。
  const [message, setMessage] = useState<{ kind: "done" | "info" | "error"; text: string } | null>(null);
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
    if (to !== (item === null ? "talk" : "inbox")) query.set("view", to);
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

  /** 操作を 1 つ実行し、一覧を読み直す。`could` は、失敗した時の知らせに使う（`failure`）。 */
  const act = async (run: () => Promise<{ text: string; kind?: "info" }>, could: string, look = "") => {
    setBusy(true);
    setMessage(null);
    try {
      setMessage({ kind: "done", ...(await run()) });
    } catch (error) {
      if (!handleError(error)) {
        setMessage({ kind: "error", text: failure(error, could) + look });
      }
    } finally {
      setBusy(false);
      await load();
    }
  };

  const archiveOne = (item: ItemSummary) =>
    act(async () => {
      await api(`/items/${item.id}/archive`, { method: "POST" });
      if (item.id === selected) router.push(href(null));
      return { text: "片付けました。" };
    }, `「${item.title}」を片付けられ`);

  const restoreOne = (item: ItemSummary) =>
    act(async () => {
      await api(`/items/${item.id}/archive`, { method: "DELETE" });
      if (item.id === selected) router.push(href(null));
      return { text: "受信箱に戻しました。" };
    }, `「${item.title}」を受信箱に戻せ`);

  const archiveRead = () =>
    act(async () => {
      const result = await api<BulkArchiveResult>("/items/archive-read", { method: "POST" });
      if (selected !== null && result.archived.includes(selected)) router.push(href(null));
      return { text: `${result.archived.length} 件を片付けました。` };
    }, "まとめて片付けられ");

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
        ? { text: `${result.archived.length} 件を片付けました。` }
        : { kind: "info", text: `${skipped} 件は、まだ片付けられない状態です。` };
    }, "選んだ物を片付けられ");

  /** セッションの行の操作。できなかった時も、今の様子を読み直す。 */
  const onSession = (run: () => Promise<unknown>, text: string, could: string) =>
    act(async () => {
      try {
        await run();
      } finally {
        await waiting.load();
      }
      return { text };
    }, could);
  const awaySession = (session: HostSession) =>
    onSession(() => putAway(session), "片付けました。", `「${nameOf(session)}」を片付けられ`);
  const backSession = (session: HostSession) =>
    onSession(() => takeBack(session), "一覧に戻しました。", `「${nameOf(session)}」を一覧に戻せ`);
  const nameSession = (session: HostSession, name: string) =>
    onSession(
      () => giveName(session, name),
      name === "" ? "名前を外しました。" : "名前を付けました。",
      `「${nameOf(session)}」の名前を変えられ`,
    );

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
  const ask = () =>
    act(async () => {
      const text = askText.trim();
      const made =
        askTo === ""
          ? await api<ItemSummary>("/requests", { method: "POST", json: { text } })
          : await api<ItemSummary>("/worker/tasks", {
              method: "POST",
              json: { text, project: askTo, key: askKey },
            });
      setAskText("");
      setAskTo(""); // 次の用件が、作業にならないように戻す。
      setAskKey(newKey());
      router.push(href(made.id));
      return { text: "受け付けました。" };
      // 用件は、送り直すと 2 つになる。
    }, "用件を送れ", "一覧に無いか確かめてください。");

  // 本人が文を書くのは「話す」だけ。「頼む」欄は、会話役が止まっている間だけ出す。
  const talk = useTalk(view === "talk" && selected === null);
  const [talkDraft, setTalkDraft] = useState(() => newDraft());
  const showAsk = isAway(talk) || askText !== "";

  const [onlyWork, setOnlyWork] = useState(false);
  const all = list?.items ?? [];
  const items = onlyWork ? all.filter((item) => item.kind.startsWith("worker_")) : all;
  // 「済んだ物を片付ける」は、絞り込みに関係なく全部に効くので、全部を数える。
  const readCount = all.filter(
    (item) =>
      item.state === "read" ||
      item.state === "sent" ||
      item.state === "closed" ||
      (item.kind !== "notice" && isArchivable(item)),
  ).length;
  const asking = list?.needs_answer_count ?? 0;
  const mine = all.filter(needsYou);
  // 受信箱の内訳。0 件のものは出さない。ほかの画面では、切り替えの数で足りる。
  const counts = [
    ["GO 待ち", list?.awaiting_go_count ?? 0] as const,
    ["未読", list?.unread_count ?? 0] as const,
    ["質問", asking] as const,
  ].filter(([, count]) => count > 0);

  const shelved = (list ?? lists.inbox ?? lists.archived)?.archived_count;
  // 片付けたものを見ている間は、受信箱の数を読んでいないので、数を出さない。
  const inboxCount = showArchived ? 0 : (list?.awaiting_go_count ?? 0) + asking;
  // 作業役を使っていなければ、「作業」は出さない。
  const showWork =
    view === "work" || projects.length > 0 || all.some((item) => item.kind.startsWith("worker_"));
  const workCount = showArchived ? 0 : yourTurn(all).length;
  const showSessions = view === "sessions" || hasHosts(waiting);
  const tabs: Tab[] = [
    { label: "話す", href: "/", current: view === "talk", count: talk.page?.asks.length ?? 0 },
    { label: "受信箱", href: href(null, "inbox"), current: view === "inbox" || showArchived, count: inboxCount },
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
  const askReady =
    !busy && askText.trim() !== "" && askText.length <= (askTo === "" ? ASK_MAX : TASK_MAX);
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
        data-attention={needsYou(item) || item.state === "unread"}
        data-look={lookOf(item)}
        onClick={() => router.push(href(item.id))}
      >
        <span className={styles.rowTitle}>{item.title}</span>
        <span className={styles.rowMeta}>
          <span className={styles.badge} data-look={lookOf(item)}>
            {item.kind === "notice" && item.state !== "unread" ? kindLabel.notice : stateLabelOf(item)}
          </span>
          {originOf(item)}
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
          aria-label={`片付ける：${item.title}`}
          disabled={busy}
          onClick={() => archiveOne(item)}
        >
          片付ける
        </button>
      )}
    </li>
  );

  const said = message && (
    <p className={message.kind === "done" ? styles.hidden : styles[message.kind]} role={message.kind === "error" ? "alert" : "status"}>
      {message.text}
    </p>
  );
  const notices = (
    <>
      {said}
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
    <div className={styles.shell} data-selected={selected !== null} data-tabs="true" data-view={view}>
      <aside
        className={styles.listPane}
        aria-label={
          view === "sessions"
            ? "セッションの一覧"
            : view === "work"
              ? "作業の一覧"
              : view === "talk"
                ? "あなたの番"
                : "項目の一覧"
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
              : view === "inbox" &&
                counts.map(([name, count]) => (
                  <span key={name}>
                    {name} <b>{count}</b>
                  </span>
                ))}
          </p>
        </header>

        <Tabs tabs={tabs} />

        {view === "inbox" && <SessionsLine waiting={waiting} href={href(null, "sessions")} />}

        {view === "talk" ? (
          <div className={styles.beside}>
            {/* PC の左の列。スマホでは出さない（質問は、会話の中に出る）。 */}
            {notices}
            <h2 className={styles.sessionsTitle} data-attention={mine.length > 0}>
              あなたの番 {list !== null && <span>{mine.length}</span>}
            </h2>
            <ul className={styles.list}>{mine.map((item) => row(item, false))}</ul>
          </div>
        ) : view === "sessions" ? (
          <Sessions
            waiting={waiting}
            busy={busy}
            said={said}
            onAway={awaySession}
            onBack={backSession}
            onName={nameSession}
          />
        ) : view === "work" ? (
          <>
            {notices}
            <Work items={list?.items ?? null} failed={failed} row={(item) => row(item, false)} />
          </>
        ) : (
          <>
            {!showArchived && showAsk && (
              <SendForm className={styles.ask} ready={askReady} onSend={() => void ask()}>
                {/* 読めないだけの時や、書きかけの文のために欄を残している時に、止まっているとは言わない。 */}
                {isAway(talk) && (
                  <p className={styles.meta}>
                    {talk.failed ? "会話の様子を読めないので、ここから頼めます。" : "会話役が止まっています。"}
                  </p>
                )}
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
                  <SendText
                    id="ask"
                    rows={askTo === "" ? 1 : 4}
                    value={askText}
                    maxLength={askTo === "" ? ASK_MAX : TASK_MAX}
                    onChange={(event) => writeAsk(event.target.value)}
                    placeholder={
                      askTo === "" ? "例：来週火曜 15 時に歯医者" : "例：一覧を新しい順にして"
                    }
                    aria-describedby={askTo === "" ? undefined : "ask-note"}
                  />
                  <button
                    type="button"
                    className={styles.button}
                    data-tone="primary"
                    data-size="small"
                    disabled={!askReady}
                    onClick={() => void ask()}
                  >
                    頼む
                  </button>
                </span>
                {askTo !== "" && (
                  <p id="ask-note" className={styles.meta}>
                    1 行目は、スマホの通知に出ます。
                  </p>
                )}
              </SendForm>
            )}

            <div className={styles.toolbar}>
              <span className={styles.seg} role="group" aria-label="一覧">
                <button type="button" aria-pressed={!showArchived} onClick={() => showArchived && switchView(false)}>
                  受信箱
                </button>
                <button type="button" aria-pressed={showArchived} onClick={() => showArchived || switchView(true)}>
                  片付けた{shelved !== undefined && <> <b>{shelved}</b></>}
                </button>
              </span>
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
              {showArchived ? null : picking ? (
                <>
                  <button
                    type="button"
                    className={styles.button}
                    data-tone="primary"
                    data-size="small"
                    disabled={busy || picked.size === 0}
                    onClick={archivePicked}
                  >
                    選んだ {picked.size} 件を片付ける
                  </button>
                  <button
                    type="button"
                    className={styles.linkButton}
                    onClick={() => {
                      setPicking(false);
                      setPicked(new Set());
                    }}
                  >
                    やめる
                  </button>
                </>
              ) : (
                <>
                  <button
                    type="button"
                    className={styles.button}
                    data-size="small"
                    disabled={items.length === 0}
                    onClick={() => setPicking(true)}
                  >
                    選ぶ
                  </button>
                  <ConfirmButton
                    label="済んだ物を片付ける"
                    confirmLabel={`読んだ知らせと終わった件、${readCount} 件を片付ける`}
                    tone="plain"
                    size="small"
                    disabled={busy || readCount === 0}
                    onConfirm={archiveRead}
                  />
                </>
              )}
            </div>

            {notices}
            {list !== null && items.length === 0 && (
              <p className={styles.empty}>
                {onlyWork
                  ? "作業はありません。"
                  : showArchived
                    ? "片付けた項目はありません。"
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
        {selected === null && view === "talk" ? (
          <Talk
            talk={talk}
            draft={talkDraft}
            onDraft={setTalkDraft}
            itemHref={(id) => href(id)}
            inboxHref={href(null, "inbox")}
            onChanged={load}
          />
        ) : selected === null ? null : (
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
