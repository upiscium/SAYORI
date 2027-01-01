"use client";

import { useRouter } from "next/navigation";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  api,
  newKey,
  type TalkDid,
  type TalkMessage,
  type TalkPage,
} from "@/lib/api";
import { formatNear, fromSeconds, lookOf, shortList, stateLabelOf } from "@/lib/labels";
import { ConfirmButton } from "./ConfirmButton";
import { Prose } from "./Prose";
import { SendForm, SendText } from "./SendForm";
import { Message, Thread } from "./Thread";
import { Topic } from "./Topic";
import { Until } from "./Until";
import { AskCard } from "./WorkerPanel";
import styles from "./inbox.module.css";

const TEXT_MAX = 20_000;
/** 返事を待っている間と、そうでない間の、読み直す間隔。 */
const BUSY_MS = 1_000;
const IDLE_MS = 15_000;

const MODELS = { sonnet: "Sonnet", opus: "Opus", haiku: "Haiku" } as const;
type Model = keyof typeof MODELS;

const idOf = (id: number) => `talk-${id}`;

export interface TalkState {
  page: TalkPage | null;
  /** page が「話す」のために読んだものか。ほかの画面では 1 つ分しか読まないので、会話としては出さない。 */
  whole: boolean;
  failed: boolean;
  reload: () => Promise<void>;
}

const isBusy = (page: TalkPage | null) =>
  page?.messages.some((m) => m.state === "queued" || m.state === "working") ?? false;

/** 会話の今の様子。ほかの画面では、会話役がいるかを知るためだけに、1 つ分を読む。 */
export function useTalk(open: boolean): TalkState {
  const [{ page, whole }, setRead] = useState<Pick<TalkState, "page" | "whole">>({ page: null, whole: false });
  const [failed, setFailed] = useState(false);
  const asked = useRef(0);
  const shown = useRef(0);
  const misses = useRef(0);
  const reload = useCallback(async () => {
    const mine = ++asked.current;
    try {
      const next = await api<TalkPage>(open ? "/talk" : "/talk?limit=1");
      // 後から出した読み直しが先に届いていたら、捨てる。遅い回線でも、届いた順に進める。
      if (mine < shown.current) return;
      shown.current = mine;
      misses.current = 0;
      setRead({ page: next, whole: open });
      setFailed(false);
    } catch {
      if (mine < shown.current) return;
      misses.current += 1;
      if (misses.current >= 2) setFailed(true); // 1 回だけの失敗では、騒がない。
    }
  }, [open]);
  const busy = open && isBusy(page);
  useEffect(() => {
    const first = setTimeout(reload, 0);
    // 見ていない間は読まない（受信箱の DB を、むだに読ませない）。
    const timer = setInterval(
      () => {
        if (!document.hidden) void reload();
      },
      busy ? BUSY_MS : IDLE_MS,
    );
    const onShow = () => {
      if (!document.hidden) void reload();
    };
    document.addEventListener("visibilitychange", onShow);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onShow);
    };
  }, [reload, busy]);
  return { page, whole, failed, reload };
}

/** 会話役が止まっているか。読めない時も、頼む所が無くならないように、止まっているとみなす。 */
export const isAway = ({ page, failed }: TalkState) => failed || page?.here === false;

/** 本人の文と、その返事を、1 回分ずつまとめる。返事の途中で届いた文は、読まれるまで別の回。 */
function turnsOf(messages: TalkMessage[]): TalkMessage[][] {
  const turns = new Map<number, TalkMessage[]>();
  for (const m of messages) {
    const turn = m.turn ?? m.id;
    turns.set(turn, [...(turns.get(turn) ?? []), m]);
  }
  // 1 回の中は、文も返事も、届いた順。
  return [...turns.entries()]
    .sort(([a], [b]) => a - b)
    .map(([, turn]) => turn.sort((a, b) => a.id - b.id));
}

/** 書きかけの文と、その鍵。送り直しても 1 件になるよう、書いた文ごとに鍵を 1 つ持つ。 */
export interface Draft {
  text: string;
  key: string;
}
export const newDraft = (text = ""): Draft => ({ text, key: newKey() });

interface Props {
  talk: TalkState;
  /** 項目を開いて戻っても、文も鍵も残るよう、外で持つ。 */
  draft: Draft;
  onDraft: (next: (now: Draft) => Draft) => void;
  itemHref: (id: number) => string;
  inboxHref: string;
  /** 質問に答えるなど、受信箱の項目が変わったとき。 */
  onChanged: () => void;
}

/** 「話す」：本人が文を書く、ふだんの入口（docs/talk/DESIGN.md）。 */
export function Talk({ talk, draft, onDraft, itemHref, inboxHref, onChanged }: Props) {
  const router = useRouter();
  const { failed, reload } = talk;
  const page = talk.whole ? talk.page : null;
  const away = isAway(talk);
  const [older, setOlder] = useState<TalkMessage[]>([]);
  const [moreOlder, setMoreOlder] = useState<boolean | null>(null);
  const [chosen, setChosen] = useState<Model | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);

  const messages = page?.messages ?? [];
  const known = new Set(messages.map((m) => m.id));
  const all = [...older.filter((m) => !known.has(m.id)), ...messages];
  const turns = turnsOf(all);
  const last = messages.at(-1)?.id;
  const answering = messages.some((m) => m.state === "working");
  /** いちばん新しい回の、先頭の文。 */
  const head = turns.at(-1)?.[0].id;

  // 開いた時は、いちばん新しい回の先頭を見せる。開いている間に文が増えたら、いちばん下を見せる。
  const seen = useRef<string | null>(null);
  useEffect(() => {
    const now = last === undefined ? null : `${last}:${answering}`;
    const before = seen.current;
    seen.current = now;
    if (now === null || now === before) return;
    if (before === null) document.getElementById(idOf(head ?? 0))?.scrollIntoView({ block: "start" });
    else end.current?.scrollIntoView({ block: "end" });
  }, [last, answering, head]);

  const act = async (run: () => Promise<unknown>, whenFailed: string, whenPassed = whenFailed) => {
    setBusy(true);
    setError(null);
    try {
      await run();
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) router.replace("/login");
      else setError(e instanceof ApiError && e.status === 409 ? whenPassed : whenFailed);
      return false;
    } finally {
      setBusy(false);
      await reload();
    }
  };

  const post = (body: string, withKey: string) =>
    act(
      () =>
        api("/talk/messages", {
          method: "POST",
          json: { text: body, key: withKey, ...(chosen && { model: chosen }) },
        }),
      "送れたか分かりません。もう一度送っても、2 つにはなりません。",
    );
  const ready = !busy && !away && page !== null && draft.text.trim() !== "";
  const send = async () => {
    if (!(await post(draft.text.trim(), draft.key))) return;
    // 送っている間に書き足した文は、消さない。
    onDraft((now) => (now.key === draft.key ? newDraft() : now));
    setChosen(null); // この後は、会話の側が覚えている。
  };
  const showOlder = () =>
    act(async () => {
      const next = await api<TalkPage>(`/talk?before=${all[0].id}`);
      setOlder((now) => [...next.messages, ...now]);
      setMoreOlder(next.more);
    }, "前のやりとりを読み込めませんでした。");

  const fix = async (id: number, name: string) => {
    await act(async () => {
      const { topic } = await api<{ topic: string }>(`/talk/messages/${id}/topic`, { method: "POST", json: { name } });
      // 前のやりとりは読み直さないので、ここで替える。
      setOlder((now) => now.map((m) => (m.id === id ? { ...m, topic, new: false } : m)));
    }, "話題を直せませんでした。");
  };

  const model = chosen ?? page?.model ?? "sonnet";
  return (
    <section className={styles.talk} aria-label="話す">
      <div className={styles.talkBody}>
        {/* 読めないことは、下の欄の上に出る。 */}
        {page === null && !failed && <p className={styles.placeholder}>読み込み中</p>}
        {page !== null && all.length === 0 && (
          <p className={styles.placeholder}>
            予定、タスク、家計簿、作業、相談を、そのまま書けます。
          </p>
        )}
        {(moreOlder ?? page?.more) && (
          <button
            type="button"
            className={styles.linkButton}
            disabled={busy}
            onClick={() => void showOlder()}
          >
            前のやりとりを見る
          </button>
        )}
        <Thread>
          {turns.map((turn) => (
            <Turn
              key={turn[0].turn ?? turn[0].id}
              turn={turn}
              live={page?.live ?? ""}
              away={away}
              busy={busy}
              itemHref={itemHref}
              act={act}
              onFix={fix}
              onAgain={(again) => void post(again, newKey())}
            />
          ))}
          {page?.asks.map((ask) => (
            <AskCard
              key={ask.id}
              ask={ask}
              onChanged={() => {
                void reload();
                onChanged();
              }}
            />
          ))}
        </Thread>
        <div ref={end} className={styles.talkEnd} />
      </div>

      <SendForm className={`${styles.ask} ${styles.askBelow}`} ready={ready} onSend={() => void send()}>
        {error && (
          <p className={styles.error} role="alert">
            {error}
          </p>
        )}
        {away && (
          <p className={styles.error} role="status">
            {failed ? "会話を読み込めません。自動で読み直します。" : "会話役が止まっています。"}<a href={inboxHref}>受信箱の「頼む」</a>から頼めます。
          </p>
        )}
        <label htmlFor="talk" className={styles.hidden}>
          話す
        </label>
        <span className={styles.askLine}>
          <SendText
            id="talk"
            value={draft.text}
            maxLength={TEXT_MAX}
            onChange={(event) => {
              const next = newDraft(event.target.value); // 直した文は、別の文として送る。
              onDraft(() => next);
            }}
            placeholder={answering && !away ? "返事の途中でも、続けて送れます" : "例：牛乳を買うって覚えといて"}
          />
          <button
            type="button"
            className={styles.button}
            data-tone="primary"
            data-size="small"
            disabled={!ready}
            onClick={() => void send()}
          >
            送る
          </button>
        </span>
        <span className={styles.talkMeta}>
          <label>
            <span className={styles.hidden}>モデル</span>
            <select value={model} onChange={(event) => setChosen(event.target.value as Model)}>
              {Object.entries(MODELS).map(([value, name]) => (
                <option key={value} value={value}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          {page && <Limits limits={page.limits} />}
          <span className={styles.sendHint}>Ctrl+Enter で送る</span>
        </span>
      </SendForm>
    </section>
  );
}

/** Claude の利用枠の残り。押すと、いつ戻るかと、いつの値かが出る。古い値は、薄い色と時刻を付けて残す。 */
function Limits({ limits }: { limits: TalkPage["limits"] }) {
  const [open, setOpen] = useState(false);
  const both = [
    ["5 時間", limits.five_hour],
    ["週", limits.seven_day],
  ] as const;
  const known = both.flatMap(([name, limit]) => (limit === null ? [] : [{ name, ...limit }]));
  return (
    <>
      <button
        type="button"
        className={styles.limits}
        aria-expanded={open}
        disabled={known.length === 0}
        onClick={() => setOpen(!open)}
      >
        <span className={styles.hidden}>Claude の利用枠、</span>
        {both.map(([name, limit], index) => {
          const left = limit && Math.max(0, Math.floor((1 - limit.used) * 100));
          return (
            <span key={name} className={styles.limit} data-state={limit?.state}>
              {index === 0 && limit?.state !== "reset" && "残り "}
              {name} <b>{left === null ? "不明" : limit?.state === "reset" ? "リセット" : `${left}%`}</b>
              <span className={styles.meter}>
                <i style={{ width: `${limit?.state === "reset" ? 100 : (left ?? 0)}%` }} />
              </span>
              {limit?.state === "old" && <small>{formatNear(limit.seen_at)} 時点</small>}
            </span>
          );
        })}
      </button>
      {open && known.length > 0 && (
        <span className={styles.limitsNote}>
          {known
            .map((l) => `${l.name}は ${formatNear(l.resets_at)} に${l.state === "reset" ? "戻った" : "戻る"}`)
            .join("、")}
          （{formatNear(Math.min(...known.map((l) => l.seen_at)))} 時点）
        </span>
      )}
    </>
  );
}

function Turn({
  turn,
  live,
  away,
  busy,
  itemHref,
  act,
  onFix,
  onAgain,
}: {
  turn: TalkMessage[];
  live: string;
  away: boolean;
  busy: boolean;
  itemHref: (id: number) => string;
  act: Act;
  onFix: (id: number, name: string) => Promise<void>;
  onAgain: (text: string) => void;
}) {
  const said = turn.filter((m) => m.role === "human");
  const answers = turn.filter((m) => m.role === "claude");
  /** その文に最初に答えた返事。決めたことは、その下に出す。 */
  const replyTo = (id: number) => answers.find((m) => m.answers?.includes(id));
  const decidedIn = (reply?: TalkMessage) =>
    said.filter((m) => replyTo(m.id) === reply).flatMap((m) => m.decisions);
  const list = (did: TalkDid[], decisions: TalkMessage["decisions"]) => (
    <DidList did={did} decisions={decisions} itemHref={itemHref} busy={busy} act={act} />
  );
  const working = said.some((m) => m.state === "working");
  const cut = said.some((m) => m.state === "cut");
  return (
    <>
      {turn.map((m, index) =>
        m.role === "human" ? (
          <Message key={m.id} id={idOf(m.id)} from="あなた" at={fromSeconds(m.created_at)}>
            <p className={styles.draftText} data-gone={m.state === "withdrawn" || undefined}>
              {m.text}
            </p>
            {m.state === "withdrawn" && <p className={styles.meta}>取り下げました。</p>}
            {m.state === "queued" && (
              <p className={styles.meta}>
                {away ? "会話役が戻るのを待っています。" : "未読"}
                <button
                  type="button"
                  className={styles.linkButton}
                  disabled={busy}
                  onClick={() =>
                    void act(
                      () => api(`/talk/messages/${m.id}/withdraw`, { method: "POST" }),
                      "取り下げられませんでした。",
                      "もう読まれているので、取り下げられません。",
                    )
                  }
                >
                  取り下げる
                </button>
              </p>
            )}
          </Message>
        ) : (
          <Fragment key={m.id}>
            <Message
              id={idOf(m.id)}
              from="SAYORI"
              at={fromSeconds(m.created_at)}
              topic={
                m.topic != null && (
                  <Topic
                    name={m.topic}
                    fresh={m.new ?? false}
                    busy={busy}
                    onFix={(name) => onFix(m.id, name)}
                  />
                )
              }
            >
              <Quote of={quoted(turn, index)} />
              <Prose label="返事" breaks>
                {m.text}
              </Prose>
            </Message>
            {list(m.did, decidedIn(m))}
          </Fragment>
        ),
      )}
      {working && (
        <Message from="SAYORI">
          {live && (
            <Prose label="書いている途中の返事" breaks>
              {live}
            </Prose>
          )}
          <p className={styles.waiting} role="status">
            {live ? "続きを書いています。" : "考えています。"}
          </p>
        </Message>
      )}
      {list(said.flatMap((m) => m.did), decidedIn())}
      {cut && (
        <li className={`${styles.did} ${styles.cut}`}>
          <p className={styles.error}>
            途中で切れました。自動ではやり直しません。
            {turn.some((m) => m.did.length > 0) && "上の「したこと」は、もう始まっています。"}
          </p>
          {/* 答えの済んだ文まで送り直さないように、文ごとに選ぶ。 */}
          {said.map((m) => (
            <div key={m.id} role="group" aria-label={m.text} className={styles.again}>
              {said.length > 1 && <p className={styles.excerpt}>{m.text}</p>}
              <ConfirmButton
                label="もう一度送る"
                confirmLabel="同じ文を、もう一度送る"
                tone="plain"
                size="small"
                disabled={busy || away}
                onConfirm={() => onAgain(m.text)}
              />
            </div>
          ))}
        </li>
      )}
    </>
  );
}

type Act = (run: () => Promise<unknown>, failed: string, passed?: string) => Promise<boolean>;

/** どの文への返事か分かるように、返事に添える元の文。すぐ上が、その文か、その文への返事なら、添えない。 */
function quoted(turn: TalkMessage[], index: number): TalkMessage | undefined {
  const mine = turn[index].answers ?? [];
  const above = turn[index - 1];
  const near = above?.role === "human" ? [above.id] : (above?.answers ?? []);
  if (mine.some((id) => near.includes(id))) return undefined;
  return turn.find((m) => m.id === mine.at(-1));
}

function Quote({ of }: { of?: TalkMessage }) {
  if (!of) return null;
  return (
    <button
      type="button"
      className={styles.quote}
      onClick={() => {
        const target = document.getElementById(idOf(of.id));
        target?.focus({ preventScroll: true });
        target?.scrollIntoView({ block: "center" });
      }}
    >
      <span className={styles.hidden}>元の文：</span>
      {of.text}
    </button>
  );
}

function DidList({
  did,
  decisions,
  itemHref,
  busy,
  act,
}: {
  did: TalkDid[];
  decisions: TalkMessage["decisions"];
  itemHref: (id: number) => string;
  busy: boolean;
  act: Act;
}) {
  if (did.length === 0 && decisions.length === 0) return null;
  return (
    <li className={styles.did}>
      <ul aria-label="したこと">
        {did.map((one, index) => (
          <Did key={`${one.id}-${index}`} did={one} href={itemHref(one.id)} busy={busy} act={act} />
        ))}
        {decisions.map((d) => (
          <li key={`d${d.id}`} data-gone={d.dropped || undefined}>
            <p>
              <span className={styles.didText}>決めたこと：{d.text}</span>{" "}
              {d.dropped && <span className={styles.badge}>取り消した</span>}
            </p>
            {!d.dropped && (
              <div className={styles.didUndo}>
                <button
                  type="button"
                  className={styles.linkButton}
                  aria-label={`取り消す：${d.text}`}
                  disabled={busy}
                  onClick={() =>
                    void act(
                      () => api(`/talk/decisions/${d.id}/drop`, { method: "POST" }),
                      "取り消せませんでした。",
                    )
                  }
                >
                  取り消す
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
    </li>
  );
}

/** プログラムが記録した「したこと」の 1 つ。返事の文に何と書いてあっても、これが本当のこと。 */
function Did({
  did,
  href,
  busy,
  act,
}: {
  did: TalkDid;
  href: string;
  busy: boolean;
  act: Act;
}) {
  const waits = did.state === "needs_answer" || did.state === "awaiting_go";
  const { undo, until } = did;
  const confirm = did.text ? "取り下げる" : did.kind === "worker_task" ? "作業を止める" : waits ? "依頼をやめる" : "元に戻す";
  return (
    <li>
      <p>
        <a className={styles.didText} href={href}>
          {did.what.join("、") || did.title}
        </a>{" "}
        {did.text !== "read" && (
          <span className={styles.badge} data-look={did.text ? undefined : lookOf(did)}>
            {did.text === "unread"
              ? "未読"
              : did.text === "withdrawn"
                ? "取り下げた"
                : did.kind === "worker_task" && did.state === "closed"
                  ? "取り消した"
                  : stateLabelOf({ ...did, source: "sayori" })}
          </span>
        )}
      </p>
      {did.goes_on && did.goes_on.length > 0 && <p className={styles.step}>続けて：{shortList(did.goes_on)}</p>}
      {(undo || until) && (
        <div className={styles.didUndo}>
          {until && (
            <Until
              until={until}
              choice={did.choice ?? false}
              open={did.open ?? false}
              busy={busy}
              onPick={(next) =>
                act(
                  () => api(`/worker/tasks/${did.id}/texts`, { method: "POST", json: { until: next, key: newKey() } }),
                  "変えられませんでした。",
                  "もう決まった後なので、変えられませんでした。",
                )
              }
            />
          )}
          {undo && (
            <ConfirmButton
              label={did.text ? "取り下げる" : "取り消す"}
              confirmLabel={confirm}
              tone="danger"
              size="small"
              disabled={busy}
              onConfirm={() =>
                void act(
                  () => api(undo.replace(/^\/api/, ""), { method: "POST" }),
                  did.text ? "取り下げられませんでした。" : "取り消せませんでした。",
                  did.text ? "もう読まれているので、取り下げられません。" : "もう取り消せない状態です。",
                )
              }
            />
          )}
        </div>
      )}
    </li>
  );
}
