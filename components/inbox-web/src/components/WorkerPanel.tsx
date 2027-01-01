"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Fragment, useEffect, useRef, useState, type Dispatch, type ReactNode, type SetStateAction } from "react";
import { api, ApiError, newKey, TASK_MAX, untilsFor, type Item, type ItemList, type UntilValue, type WorkerQuestion, type WorkerText } from "@/lib/api";
import { checkLabel, formatShort, stateLabel, untilLabel } from "@/lib/labels";
import { ConfirmButton } from "./ConfirmButton";
import { Prose } from "./Prose";
import { SendForm, SendText } from "./SendForm";
import { Message, Thread } from "./Thread";
import styles from "./inbox.module.css";

type Answer = NonNullable<NonNullable<Item["worker"]>["answer"]>;

interface Props {
  item: Item;
  busy: boolean;
  act: (
    run: () => Promise<Item>,
    done: string,
    could: string,
    whenPassed?: string,
  ) => Promise<boolean>;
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
      <Thread>
        {item.worker?.task_text && (
          <Message from="あなた">
            <p className={styles.excerpt}>{item.worker.task_text}</p>
          </Message>
        )}
        <Ask item={item} busy={busy} act={act} />
      </Thread>
      {item.state === "answered" && (
        <p className={styles.waiting}>続きが始まるのを待っています（1〜2 分）。</p>
      )}
      {item.state === "closed" && <p className={styles.waiting}>作業が終わったため、閉じました。</p>}
      {item.state !== "needs_answer" && item.state !== "awaiting_go" && <NextAsk id={item.id} />}
    </section>
  );
}

const isOpen = (ask: Pick<Item, "state">) =>
  ask.state === "needs_answer" || ask.state === "awaiting_go";

/** 作業のやりとりの中に出すときだけ渡す、その質問だけのページ。 */
interface InTask {
  href?: string;
}

/** 質問か許可の 1 件。答えると、答えが本人の言葉として続く。 */
function Ask({ item, busy, act, href }: Props & InTask) {
  return item.worker?.tool === "AskUserQuestion" ? (
    <Questions item={item} busy={busy} act={act} href={href} />
  ) : (
    <Operation item={item} busy={busy} act={act} href={href} />
  );
}

type AskSummary = NonNullable<NonNullable<Item["worker"]>["asks"]>[number];

/** 会話の中に出す、答えていない質問か許可の 1 件。答え方は、作業のページと同じ。 */
export function AskCard({ ask, onChanged }: { ask: AskSummary; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const act = async (run: () => Promise<Item>) => {
    setBusy(true);
    setError(false);
    try {
      await run();
      return true;
    } catch {
      setError(true);
      return false;
    } finally {
      setBusy(false);
      onChanged();
    }
  };
  return (
    <>
      <AskOfTask ask={ask} busy={busy} act={act} />
      {error && (
        <li className={styles.error} role="alert">
          答えを送れたか分かりません。
        </li>
      )}
    </>
  );
}

/** やりとりの中の、質問か許可の 1 件。中身は、その項目から読む。 */
function AskOfTask({
  ask,
  task,
  busy,
  act,
}: {
  ask: AskSummary;
  /** 作業のページなら、その作業。答えた後に読み直す。 */
  task?: Item;
  busy: boolean;
  act: Props["act"];
}) {
  const itemHref = useItemHref();
  const [item, setItem] = useState<Item | null>(null);
  const [failed, setFailed] = useState(false);
  // 状態が変わったときだけ読み直す。書きかけの答えは、そのまま残る。
  useEffect(() => {
    let gone = false;
    api<Item>(`/items/${ask.id}`).then(
      (next) => {
        if (gone) return;
        setItem(next);
        setFailed(false);
      },
      () => {
        if (!gone) setFailed(true);
      },
    );
    return () => {
      gone = true;
    };
  }, [ask.id, ask.state]);

  // 読めないときや、状態が変わったのに読み直せないときは、古い中身で答えさせない。
  if (item === null || (failed && item.state !== ask.state)) {
    return (
      <Message id={`ask-${ask.id}`} from="作業役" at={ask.created_at} open={isOpen(ask)}>
        <a href={itemHref(ask.id)}>{ask.title}</a>（{stateLabel[ask.state]}）
        {failed && <p className={styles.error}>中身を読み込めませんでした。</p>}
      </Message>
    );
  }
  return (
    <Ask
      item={item}
      busy={busy}
      href={itemHref(ask.id)}
      act={(run, done, could) =>
        act(async () => {
          const next = await run();
          setItem(next);
          if (task === undefined) return next;
          try {
            return await api<Item>(`/items/${task.id}`);
          } catch {
            return task; // 答えは入っている。読み直しだけの失敗を、操作の失敗と見せない。
          }
        }, done, could)
      }
    />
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
        const asks = items.filter(isOpen);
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

/** 作業に送る文。送る前に作業が終わっても消えず、「続きを頼む」の欄に残る。 */
interface Draft {
  text: string;
  key: string;
}

const newDraft = (text = ""): Draft => ({ text, key: newKey() });

/** 書きかけの文。ほかの項目を見て戻っても残す。 */
const drafts = new Map<number, Draft>();

interface WithDraft extends Props {
  draft: Draft;
  onDraft: Dispatch<SetStateAction<Draft>>;
}

/** 動いている作業に文を送る。どこまで任せるかも、ここで変えられる。 */
function Tell({ item, busy, act, draft, onDraft, field }: WithDraft & { field: boolean }) {
  const end = item.worker?.end;
  const ready = draft.text.trim() !== "" && !busy;
  const post = (json: { text: string } | { ahead: boolean } | { until: UntilValue }, key: string, could: string, passed: string) =>
    act(
      async () => {
        await api(`/worker/tasks/${item.id}/texts`, { method: "POST", json: { ...json, key } });
        return api<Item>(`/items/${item.id}`);
      },
      "",
      could,
      passed,
    );
  const until = end?.until;
  const ways = until
    ? untilsFor(until, end.choice).map((one) => ({ name: untilLabel[one], on: one === until, json: { until: one } }))
    : [true, false].map((ahead) => ({
        name: ahead ? "Draft PRまで出す" : "出す前に聞く",
        on: end?.ahead === ahead,
        json: { ahead },
      }));
  const send = async () => {
    if (await post({ text: draft.text.trim() }, draft.key, "送れ", "作業が終わる所なので、送れませんでした。"))
      onDraft((now) => (now.key === draft.key ? newDraft() : now)); // 送っている間に書き足した文は、消さない。
  };
  return (
    <SendForm className={styles.tell} ready={ready} onSend={() => void send()}>
      {end && (until || end.choice) && !end.settled && (
        <div className={styles.tellEnd}>
          <span id="tell-end">{until ? "どこまで" : "終わったら"}</span>
          <span className={styles.seg} role="group" aria-labelledby="tell-end" data-three={ways.length === 3 || undefined}>
            {ways.map(({ name, on, json }) => (
              <button
                key={name}
                type="button"
                aria-pressed={on}
                disabled={busy}
                onClick={() =>
                  on || void post(json, newKey(), "変えられ", "もう決まった後なので、変えられませんでした。")
                }
              >
                {name}
              </button>
            ))}
          </span>
        </div>
      )}
      {field && (
        <>
          <label htmlFor="tell" className={styles.label}>
            作業に送る
          </label>
          <SendText
            id="tell"
            rows={2}
            value={draft.text}
            maxLength={TASK_MAX}
            onChange={(event) => onDraft(newDraft(event.target.value))} // 直した文は、別の文として送る。
            placeholder="例：幅が狭い時も見て"
          />
          <button
            type="button"
            className={styles.button}
            data-tone="primary"
            disabled={!ready}
            onClick={() => void send()}
          >
            送る
          </button>
        </>
      )}
    </SendForm>
  );
}

/** 作業の途中で、本人が書いた文。 */
function Said({ said, item, busy, act }: Props & { said: WorkerText }) {
  const ended = item.state === "done" || item.state === "failed" || item.state === "closed";
  return (
    <Message from="あなた" at={said.created_at}>
      <p className={styles.draftText} data-gone={said.withdrawn_at !== null || undefined}>
        {said.text}
      </p>
      {said.withdrawn_at !== null ? (
        <p className={styles.meta}>取り下げました。</p>
      ) : (
        said.given_at === null && (
          <p className={styles.meta}>
            {ended ? "読まれる前に終わりました。" : "未読"}
            {!ended && (
              <button
                type="button"
                className={styles.linkButton}
                disabled={busy}
                onClick={() =>
                  void act(
                    async () => {
                      await api(`/worker/texts/${said.id}/withdraw`, { method: "POST" });
                      return api<Item>(`/items/${item.id}`);
                    },
                    "",
                    "取り下げられ",
                    "もう読まれているので、取り下げられません。",
                  )
                }
              >
                取り下げる
              </button>
            )}
          </p>
        )
      )}
    </Message>
  );
}

/** 終わった作業の続きを、新しい作業として頼む。 */
function FollowUp({ item, busy, act, draft, onDraft }: WithDraft) {
  const router = useRouter();
  const itemHref = useItemHref();
  const { text, key } = draft;
  const here = useRef(false);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);
  const ready = text.trim() !== "" && !busy;
  const send = async () => {
    let made = 0;
    const ok = await act(async () => {
      const { id } = await api<{ id: number }>("/worker/tasks", {
        method: "POST",
        json: { text: text.trim(), project: item.worker?.project, key, after_task_id: item.id },
      });
      made = id;
      return item;
    }, "受け付けました。", "続きを頼め");
    // 送っている間に別の項目へ移っていたら、引き戻さない。
    if (ok && here.current) router.push(itemHref(made));
  };
  return (
    <SendForm ready={ready} onSend={() => void send()}>
      <label htmlFor="follow-up" className={styles.label}>
        続きを頼む
      </label>
      <SendText
        id="follow-up"
        rows={3}
        value={text}
        maxLength={TASK_MAX}
        onChange={(event) => onDraft(newDraft(event.target.value))} // 直した文は、別の頼みとして送る。
        placeholder="例：ここも直して"
        aria-describedby="follow-up-note"
      />
      <p id="follow-up-note" className={styles.meta}>
        この作業の変更の上から始めます。1 行目は、スマホの通知に出ます。
      </p>
      <button
        type="button"
        className={styles.button}
        data-tone="primary"
        disabled={!ready}
        onClick={() => void send()}
      >
        続きを頼む
      </button>
    </SendForm>
  );
}

function Task({ item, busy, act }: Props) {
  const itemHref = useItemHref();
  const asks = item.worker?.asks ?? [];
  const checks = item.worker?.checks ?? [];
  const next = checks.find((check) => check.state === "scheduled");
  const result = [...item.events].reverse().find((event) => event.type === "answered");
  const openAsk = asks.find(isOpen);
  const [draft, setDraft] = useState(() => drafts.get(item.id) ?? newDraft());
  useEffect(() => {
    drafts.set(item.id, draft);
  }, [item.id, draft]);
  const end = item.worker?.end;
  const goesOn = item.state === "running" || item.state === "waiting";

  const entries: { at: string; node: ReactNode }[] = [
    ...asks.map((ask) => ({
      at: ask.created_at,
      node: <AskOfTask key={`ask-${ask.id}`} ask={ask} task={item} busy={busy} act={act} />,
    })),
    ...(item.worker?.texts ?? [])
      .filter((said) => said.text !== null)
      .map((said) => ({
        at: said.created_at,
        node: <Said key={`said-${said.id}`} said={said} item={item} busy={busy} act={act} />,
      })),
    ...(item.worker?.steps ?? []).map((step, index) => ({
      at: step.at,
      node: (
        <Message key={`step-${index}`} from="作業役" at={step.at}>
          <Prose label="ここまでの報告" breaks>
            {step.report}
          </Prose>
          <p className={styles.step}>続けて：{step.next.join("、")}</p>
        </Message>
      ),
    })),
    ...checks.map((check) => ({
      at: check.due_at,
      node: (
        <Message key={`check-${check.id}`} from="作業役" at={check.due_at}>
          <p className={styles.meta}>
            時間を空けた確認：{check.what}（{checkLabel[check.state]}）
          </p>
        </Message>
      ),
    })),
  ];
  entries.sort((a, b) => Date.parse(a.at) - Date.parse(b.at));

  return (
    <section className={styles.decide} aria-label="作業">
      <p className={styles.meta}>
        {item.worker?.project}
        {item.worker?.after && (
          <span>
            <a href={itemHref(item.worker.after.id)}>{item.worker.after.title}</a> の続き
          </span>
        )}
        {/* やりとりが長くても、いま要る所へすぐ行けるようにする。 */}
        {openAsk ? (
          <a href={`#ask-${openAsk.id}`}>答え待ちの質問へ</a>
        ) : (
          result && entries.length > 0 && <a href="#result">結果へ</a>
        )}
      </p>
      {item.worker?.check_late && (
        <p className={styles.error} role="alert">
          予約した確認が抜けています。作業役が続きを始めていないか、途中で止まっています。
        </p>
      )}
      <Thread>
        <Message from="あなた" at={item.created_at}>
          <Prose label="頼んだこと" breaks>
            {item.body}
          </Prose>
        </Message>
        {entries.map((entry) => entry.node)}
        {result?.body && (
          <Message id="result" from="作業役" at={result.created_at}>
            <Prose label="結果" breaks>
              {result.body}
            </Prose>
          </Message>
        )}
      </Thread>
      {item.state === "requested" && (
        <p className={styles.waiting}>1〜2 分で始まります。</p>
      )}
      {/* 準備中・作業中・答えを待っていることは、上の状態に出ている。ここには、時刻だけを足す。 */}
      {item.state === "running" && item.worker?.progress !== "preparing" && item.worker?.active_at && (
        <p className={styles.waiting}>最後に動いたのは {formatShort(item.worker.active_at)}</p>
      )}
      {item.state === "waiting" && !openAsk && (
        <p className={styles.waiting}>
          {next
            ? `${formatShort(next.due_at)} に続きを確かめます。`
            : "続きが始まるのを待っています（1〜2 分）。"}
        </p>
      )}
      {/* 答え待ちの質問がある時は、欄を出さない。答えと書き間違えないように。書きかけの文は隠さない。 */}
      {goesOn && end && (
        <Tell
          item={item}
          busy={busy}
          act={act}
          draft={draft}
          onDraft={setDraft}
          field={!end.closed && (!openAsk || draft.text !== "")}
        />
      )}
      {(item.state === "requested" || goesOn) && (
        <div className={styles.actions}>
          <ConfirmButton
            label="作業を取り消す"
            confirmLabel={item.state === "requested" ? "始まる前に取り消す" : "途中で止める"}
            tone="danger"
            size="small"
            disabled={busy}
            onConfirm={() =>
              act(async () => {
                await api(`/worker/tasks/${item.id}/cancel`, { method: "POST" });
                return api<Item>(`/items/${item.id}`);
              }, "取り消しました。", "作業を取り消せ")
            }
          />
        </div>
      )}
      {!openAsk && asks.some((ask) => ask.state === "answered") && <NextAsk id={item.id} />}
      {(item.state === "done" || item.state === "failed") && (
        <FollowUp item={item} busy={busy} act={act} draft={draft} onDraft={setDraft} />
      )}
    </section>
  );
}

function Questions({ item, busy, act, href }: Props & InTask) {
  const questions = (item.worker?.input?.questions ?? []) as WorkerQuestion[];
  const [picked, setPicked] = useState<Record<number, string[]>>({});
  const [free, setFree] = useState<Record<number, string>>({});

  if (item.state !== "needs_answer") {
    const answers = item.worker?.answer?.answers ?? {};
    return (
      <>
        {questions.map(({ question }, index) => (
          <Fragment key={question}>
            <Message
              id={index === 0 ? `ask-${item.id}` : undefined}
              from="作業役"
              at={item.created_at}
              href={href}
            >
              <p className={styles.draftText}>{question}</p>
            </Message>
            {answers[question] === undefined ? (
              <li className={styles.waiting}>（答えなし）</li>
            ) : (
              <Message from="あなた" at={answeredAt(item)}>
                <p className={styles.draftText}>{answers[question]}</p>
              </Message>
            )}
          </Fragment>
        ))}
      </>
    );
  }

  // 自由に書いた答えがあれば、それを使う。無ければ、選んだもの。
  const answerOf = (index: number) => free[index]?.trim() || (picked[index] ?? []).join(", ");
  const dropsPicked = (index: number) =>
    (free[index] ?? "").trim() !== "" && (picked[index] ?? []).length > 0;
  const ready = !busy && questions.every((_, index) => answerOf(index) !== "");
  const reply = () => {
    const answers = Object.fromEntries(questions.map((q, index) => [q.question, answerOf(index)]));
    void act(() => send(item, { answers }), "答えを送りました。", "答えを送れ");
  };
  const choose = (index: number, label: string, many: boolean) =>
    setPicked((before) => {
      const now = before[index] ?? [];
      if (!many) return { ...before, [index]: [label] };
      const next = now.includes(label) ? now.filter((l) => l !== label) : [...now, label];
      return { ...before, [index]: next };
    });

  return (
    <Message id={`ask-${item.id}`} from="作業役" at={item.created_at} href={href} open>
      <SendForm ready={ready} onSend={reply}>
        {questions.map((q, index) => (
          <fieldset key={q.question} className={styles.question}>
            <legend className={styles.sectionTitle}>{q.question}</legend>
            {(q.options ?? []).map((option) => (
              <label key={option.label} className={styles.choice}>
                <input
                  type={q.multiSelect ? "checkbox" : "radio"}
                  name={`question-${item.id}-${index}`}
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
            <label htmlFor={`free-${item.id}-${index}`} className={styles.label}>
              自由に書く
            </label>
            <SendText
              id={`free-${item.id}-${index}`}
              maxLength={2000}
              value={free[index] ?? ""}
              onChange={(event) => setFree((before) => ({ ...before, [index]: event.target.value }))}
              aria-describedby={dropsPicked(index) ? `free-note-${item.id}-${index}` : undefined}
            />
            {dropsPicked(index) && (
              <p id={`free-note-${item.id}-${index}`} className={styles.meta}>
                選んだものは使わず、書いた文だけを送ります。
              </p>
            )}
          </fieldset>
        ))}
        <div className={styles.actions}>
          <button
            type="button"
            className={styles.button}
            data-tone="primary"
            disabled={!ready}
            onClick={reply}
          >
            答える
          </button>
        </div>
      </SendForm>
    </Message>
  );
}

/** 本人が答えた時刻。 */
const answeredAt = (item: Item) =>
  item.events.find((event) => event.type === "answered" && event.actor === "human")?.created_at;

/** 作業役が聞かずに続けたことと残りは、GitHub に出すかを聞く文の先頭に、一覧で付いてくる。 */
function ownOf(shown: string): { own: { name: string; lines: string[] }[]; rest: string } {
  const own = [];
  let rest = shown;
  for (const name of ["聞かずに続けたこと", "残り"]) {
    const end = rest.indexOf("\n\n");
    if (!rest.startsWith(`${name}：\n- `) || end < 0) continue;
    own.push({ name, lines: rest.slice(name.length + 2, end).split("\n").map((line) => line.slice(2)) });
    rest = rest.slice(end + 2);
  }
  return { own, rest };
}

function Operation({ item, busy, act, href }: Props & InTask) {
  // 後で確かめるコマンドの許可は、この作業の間、同じコマンドに効く。ほかの操作は 1 回だけ。
  const repeats =
    item.worker?.tool?.split("__").pop() === "check_later" && item.worker?.input?.command !== undefined;
  const [reason, setReason] = useState("");
  const answer = item.worker?.answer;
  const tool = item.worker?.tool === "publish" ? "GitHub に出す" : item.worker?.tool;
  const heading = `実行しようとしていること（${tool}）`;
  const { own, rest } = ownOf((item.worker?.tool === "publish" && item.worker.shown) || "");
  const full = item.worker?.shown ? (
    <>
      {own.map(({ name, lines }) => (
        <div key={name} className={styles.went}>
          <b>{name}</b>
          <ul>
            {lines.map((line, index) => (
              <li key={index}>{line}</li>
            ))}
          </ul>
        </div>
      ))}
      <pre className={styles.command}>{rest || item.worker.shown}</pre>
    </>
  ) : null;
  const open = item.state === "awaiting_go";
  return (
    <>
      <Message id={`ask-${item.id}`} from="作業役" at={item.created_at} href={href} open={open}>
        {/* 許可するのは、ここに見えているものの全部。省かずに、そのままの文字で見せる。
            たたむのは、作業のやりとりの中の、もう終わった許可だけ。 */}
        {href && !open && full ? (
          <details>
            <summary>{item.title}</summary>
            {full}
          </details>
        ) : (
          <>
            <h3 className={styles.sectionTitle}>{heading}</h3>
            {full ?? (
              <p className={styles.error}>操作の中身を読めないので、許可できません。</p>
            )}
          </>
        )}
        {item.state === "awaiting_go" && (
          <div className={styles.actions}>
            <ConfirmButton
              label="許可する"
              confirmLabel={repeats ? "この作業の確認に許可する" : "この内容で 1 回だけ許可する"}
              tone="primary"
              disabled={busy || !item.worker?.shown}
              onConfirm={() => act(() => send(item, { allow: true }), "許可しました。", "許可を送れ")}
            />
            <ConfirmButton
              label="却下する"
              confirmLabel="実行させない"
              tone="danger"
              disabled={busy}
              extra={
                <span className={styles.confirmField}>
                  <label htmlFor={`refuse-${item.id}`} className={styles.label}>
                    作業役への理由（任意）
                  </label>
                  <input
                    id={`refuse-${item.id}`}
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
                  "却下を送れ",
                )
              }
            />
          </div>
        )}
      </Message>
      {answer && (
        <Message from={answer.ahead ? "SAYORI" : "あなた"} at={answer.ahead ? item.created_at : answeredAt(item)}>
          <p>{answer.ahead ? "頼む文の「Draft PRまで」により、聞かずに進めました。" : answer.allow ? "許可しました。" : `却下しました。${answer.reason ?? ""}`}</p>
        </Message>
      )}
    </>
  );
}
