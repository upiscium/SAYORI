"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ApiError, api, failure, isArchivable, type Item } from "@/lib/api";
import { digestOf } from "@/lib/digest";
import {
  describeEvent,
  eventBody,
  formatTime,
  isInternalEvent,
  isStep,
  lookOf,
  originOf,
  stateLabelOf,
} from "@/lib/labels";
import { ConfirmButton } from "./ConfirmButton";
import { Digest } from "./Digest";
import { Prose } from "./Prose";
import { RequestPanel } from "./RequestPanel";
import { WorkerPanel } from "./WorkerPanel";
import styles from "./inbox.module.css";

interface Props {
  id: number;
  onChanged: () => void;
  onBack: () => void;
}

const WAIT_REFRESH_MS = 10_000;

/** 知らせの本文。朝のまとめは、カードの中身が添えてあればカードで出す。 */
function Body({ item }: { item: Item }) {
  const cards = item.kind === "notice" ? digestOf(item.events) : null;
  return cards ? (
    <Digest cards={cards} at={item.created_at} body={item.body} />
  ) : (
    <Prose label="本文">{item.body}</Prose>
  );
}

/** done：通った操作。結果は状態や下書きにそのまま出るので、目には見せず、読み上げにだけ知らせる。 */
type Notice = { kind: "done" | "error"; text: string } | null;

export function ItemDetail({ id, onChanged, onBack }: Props) {
  const router = useRouter();
  const [item, setItem] = useState<Item | null>(null);
  const [missing, setMissing] = useState(false);
  const [notice, setNotice] = useState<Notice>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draftText, setDraftText] = useState("");
  const [instruction, setInstruction] = useState("");
  const [closeReason, setCloseReason] = useState("");

  const handleError = useCallback(
    (error: unknown, fallback: string) => {
      if (error instanceof ApiError && error.status === 401) {
        router.replace("/login");
        return;
      }
      setNotice({ kind: "error", text: fallback });
    },
    [router],
  );

  const load = useCallback(async (): Promise<Item | null> => {
    try {
      let loaded = await api<Item>(`/items/${id}`);
      if (loaded.kind === "notice" && loaded.state === "unread") {
        loaded = await api<Item>(`/items/${id}/read`, { method: "POST" });
        onChanged();
      }
      setItem(loaded);
      return loaded;
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        setMissing(true);
      } else {
        handleError(error, "項目を読み込めませんでした。");
      }
      return null;
    }
  }, [id, onChanged, handleError]);

  useEffect(() => {
    const timer = setTimeout(load, 0);
    return () => clearTimeout(timer);
  }, [load]);

  // 直し待ち・処理待ちの間は、届いたらすぐ見えるように 10 秒おきに読み直す（編集中は読み直さない）。
  const waiting =
    item?.state === "revising" ||
    item?.state === "go_given" ||
    item?.state === "requested" ||
    item?.state === "undo_requested" ||
    item?.state === "running" ||
    item?.state === "waiting" ||
    item?.state === "answered";
  useEffect(() => {
    if (!waiting || editing) return;
    const timer = setInterval(async () => {
      const before = item?.state;
      const loaded = await load();
      if (loaded && loaded.state !== before) onChanged();
    }, WAIT_REFRESH_MS);
    return () => clearInterval(timer);
  }, [waiting, editing, item?.state, load, onChanged]);

  /** 操作を 1 つ実行する。通らなければ読み直して知らせる。`could` は、その知らせに使う（`failure`）。 */
  const act = async (
    run: () => Promise<Item>,
    done: string,
    could: string,
    whenPassed?: string,
  ): Promise<boolean> => {
    setBusy(true);
    setNotice(null);
    try {
      setItem(await run());
      setNotice(done === "" ? null : { kind: "done", text: done });
      onChanged();
      return true;
    } catch (error) {
      const passed = error instanceof ApiError && error.status === 409;
      // 届いた後に返事だけが失われたのかもしれないので、今の状態に読み直す。下書きを直している間は読み直さない
      // （版が黙って進むと、別の所で直した文を、気づかずに上書きできてしまう）。
      const seen = editing && !passed ? null : await load();
      onChanged();
      if (passed) {
        setNotice({
          kind: "error",
          text: whenPassed ?? (item?.worker
            ? "先に答えが入っているか、作業が終わっています。今の答えは使いません。"
            : `${could}ませんでした。別の版が届いているか、状態が変わっています。`),
        });
      } else {
        // 今の状態も読めない時だけ、見て分からないので、することを書く。
        const lost = seen === null && !editing;
        handleError(error, failure(error, could) + (lost ? "開き直して確かめてください。" : ""));
      }
      return false;
    } finally {
      setBusy(false);
    }
  };

  if (missing) {
    return (
      <div className={styles.detail}>
        <BackButton onBack={onBack} />
        <p className={styles.placeholder}>この項目は見つかりません。</p>
      </div>
    );
  }
  if (item === null) {
    return (
      <div className={styles.detail}>
        <BackButton onBack={onBack} />
        {notice ? (
          <p className={styles.error} role="alert">
            {notice.text}
            <button
              type="button"
              className={styles.linkButton}
              onClick={() => {
                setNotice(null);
                void load();
              }}
            >
              もう一度試す
            </button>
          </p>
        ) : (
          <p className={styles.placeholder}>読み込み中</p>
        )}
      </div>
    );
  }

  const version = item.draft_version ?? 0;
  const why = item.events.findLast((event) => event.type === "send_failed")?.body;
  const canAct = item.state === "awaiting_go";
  const canGo = item.state === "awaiting_go" || item.state === "send_failed";
  const canClose = canGo || item.state === "revising";

  const saveDraft = async () => {
    const ok = await act(
      () => api<Item>(`/items/${id}/draft`, { method: "PUT", json: { base_version: version, body: draftText } }),
      "下書きを保存しました。",
      "下書きを保存でき",
    );
    if (ok) setEditing(false);
  };

  const sendReturn = async () => {
    const ok = await act(
      () =>
        api<Item>(`/items/${id}/returns`, {
          method: "POST",
          json: { base_version: version, instruction: instruction.trim() },
        }),
      "差し戻しました。",
      "差し戻せ",
    );
    if (ok) setInstruction("");
  };

  // 頼んだ用件と作業は、やりとりの形で上に見せる。記録は、時刻と操作だけをたたんで残す。
  // 本人の言葉も失敗の理由も無い記録（できた・通知した・読んだ）は、判断に使わないので、同じくたたむ。
  const plain = !item.events.some((event) => !isInternalEvent(event) && eventBody(event));
  const talked = item.kind === "request" || item.worker !== undefined;
  const record = (
    <ol className={styles.events}>
      {item.events.filter((event) => !isInternalEvent(event)).map((event, index) => {
        const shown = talked && (event.type === "asked" || event.type === "answered" || isStep(event));
        const body = shown ? null : eventBody(event);
        return (
          <li key={index} className={styles.event}>
            <p className={styles.eventHead}>
              <time dateTime={event.created_at}>{formatTime(event.created_at)}</time>
              <span>
                {event.actor === "human" ? "本人" : "SAYORI"}：{describeEvent(event, item.source)}
                {event.draft_version !== null && `（第 ${event.draft_version} 版）`}
              </span>
            </p>
            {body && <p className={styles.eventBody}>{linkify(body)}</p>}
          </li>
        );
      })}
    </ol>
  );

  const now = { ...item, check_late: item.worker?.check_late, progress: item.worker?.progress };
  return (
    <article className={styles.detail}>
      <BackButton onBack={onBack} />
      <header className={styles.detailHeader}>
        <h2 className={styles.title}>{item.title}</h2>
        <p className={styles.meta}>
          <span className={styles.badge} data-look={lookOf(now)}>
            {stateLabelOf(now)}
          </span>
          {originOf(item)}
          {item.source_ref?.startsWith("https://") && (
            <>
              ・
              <a href={item.source_ref} target="_blank" rel="noreferrer noopener">
                元の用件を開く
              </a>
            </>
          )}
        </p>
      </header>

      <div className={styles.actions}>
        {item.archived_at !== null ? (
          <>
            <span className={styles.waiting}>片付けた項目</span>
            <button
              type="button"
              className={styles.button}
              data-tone="plain"
              data-size="small"
              disabled={busy}
              onClick={() =>
                act(
                  () => api<Item>(`/items/${id}/archive`, { method: "DELETE" }),
                  "受信箱に戻しました。",
                  "受信箱に戻せ",
                )
              }
            >
              受信箱に戻す
            </button>
          </>
        ) : (
          isArchivable(item) && (
            <button
              type="button"
              className={styles.button}
              data-tone="plain"
              data-size="small"
              disabled={busy}
              onClick={async () => {
                const ok = await act(
                  () => api<Item>(`/items/${id}/archive`, { method: "POST" }),
                  "片付けました。",
                  "片付けられ",
                );
                if (ok) onBack();
              }}
            >
              片付ける
            </button>
          )
        )}
      </div>

      {notice && (
        <p
          className={
            notice.kind === "done" ? styles.hidden : `${styles.error} ${styles.notice}`
          }
          role="status"
        >
          {notice.text}
        </p>
      )}

      {item.kind === "request" ? (
        <RequestPanel item={item} busy={busy} act={act} />
      ) : item.worker ? (
        <WorkerPanel item={item} busy={busy} act={act} />
      ) : (
        <Body item={item} />
      )}

      {item.kind === "approval" && item.draft && (
        <section className={styles.draft} aria-label="下書き">
          <h3 className={styles.sectionTitle}>
            下書き・第 {item.draft.version} 版{item.draft.author === "human" && "（本人が直した）"}
          </h3>
          {editing ? (
            <>
              <textarea
                className={styles.textarea}
                aria-label="下書きの編集"
                value={draftText}
                onChange={(event) => setDraftText(event.target.value)}
                rows={Math.min(24, Math.max(8, draftText.split("\n").length + 2))}
              />
              <div className={styles.actions}>
                <button
                  type="button"
                  className={styles.button}
                  data-tone="primary"
                  disabled={busy || draftText === item.draft.body}
                  onClick={saveDraft}
                >
                  保存する
                </button>
                <button type="button" className={styles.button} data-tone="plain" onClick={() => setEditing(false)}>
                  保存せずに戻る
                </button>
              </div>
            </>
          ) : (
            <>
              {/* 下書きはメールの本文（プレーンテキスト）。改行をそのまま見せ、Markdown として解釈しない。 */}
              <p className={styles.draftText}>{item.draft.body}</p>
              {canAct && (
                <div className={styles.actions}>
                  <button
                    type="button"
                    className={styles.button}
                    data-tone="plain"
                    onClick={() => {
                      setDraftText(item.draft?.body ?? "");
                      setEditing(true);
                    }}
                  >
                    直接直す
                  </button>
                </div>
              )}
            </>
          )}
        </section>
      )}

      {item.kind === "approval" && !editing && (
        <section className={styles.decide} aria-label="操作">
          {item.state === "revising" && (
            <div className={styles.actions}>
              <p className={styles.waiting}>
                直した版が届くのを待っています（1〜2 分）。
              </p>
              <button
                type="button"
                className={styles.button}
                data-tone="plain"
                disabled={busy}
                onClick={() =>
                  act(
                    () => api<Item>(`/items/${id}/returns/current`, { method: "DELETE" }),
                    "差し戻しを取り消しました。",
                    "差し戻しを取り消せ",
                  )
                }
              >
                差し戻しを取り消す
              </button>
            </div>
          )}
          {item.state === "go_given" && (
            <p className={styles.waiting}>
              第 {version} 版を Gmail の下書きに置くのを待っています（1〜2 分）。
            </p>
          )}
          {item.state === "send_failed" && (
            <p className={styles.error}>
              第 {version} 版を出せませんでした{why && `（理由：${why}）`}。
            </p>
          )}

          <div className={styles.actions}>
            {canGo && (
              <ConfirmButton
                label="GO"
                confirmLabel={`第 ${version} 版で出す`}
                tone="primary"
                disabled={busy}
                onConfirm={() =>
                  act(
                    () => api<Item>(`/items/${id}/go`, { method: "POST", json: { base_version: version } }),
                    "GO を出しました。",
                    "GO を出せ",
                  )
                }
              />
            )}
            {canAct && (
              <ConfirmButton
                label="差し戻す"
                confirmLabel="この内容で差し戻す"
                tone="plain"
                disabled={busy}
                confirmDisabled={instruction.trim() === ""}
                extra={
                  <span className={styles.confirmField}>
                    <label htmlFor="instruction" className={styles.label}>
                      直してほしい点
                    </label>
                    <textarea
                      id="instruction"
                      className={styles.textarea}
                      value={instruction}
                      onChange={(event) => setInstruction(event.target.value)}
                      rows={3}
                      placeholder="例：2 段落目を短く。日程は来週の候補を 2 つ挙げる。"
                      autoFocus
                    />
                  </span>
                }
                onConfirm={sendReturn}
              />
            )}
            {canClose && (
              <ConfirmButton
                label="閉じる"
                confirmLabel="出さずに閉じる"
                tone="danger"
                disabled={busy}
                extra={
                  <span className={styles.confirmField}>
                    <label htmlFor="close-reason" className={styles.label}>
                      閉じる理由（任意）
                    </label>
                    <input
                      id="close-reason"
                      className={styles.input}
                      value={closeReason}
                      onChange={(event) => setCloseReason(event.target.value)}
                    />
                  </span>
                }
                onConfirm={() =>
                  act(
                    () =>
                      api<Item>(`/items/${id}/close`, {
                        method: "POST",
                        json: { reason: closeReason.trim() || null },
                      }),
                    "閉じました。",
                    "閉じられ",
                  )
                }
              />
            )}
          </div>
        </section>
      )}

      {talked || plain ? (
        <details className={styles.record}>
          <summary>記録</summary>
          {record}
        </details>
      ) : (
        <section aria-label="記録">
          <h3 className={styles.sectionTitle}>記録</h3>
          {record}
        </section>
      )}
    </article>
  );
}

/** 記録の文字の中の Gmail のアドレスだけを、押せるリンクにする（ほかのアドレスは文字のまま）。 */
function linkify(text: string) {
  const parts = text.split(/(https:\/\/mail\.google\.com\/[^\s]+)/);
  return parts.map((part, index) =>
    part.startsWith("https://mail.google.com/") ? (
      <a key={index} href={part} target="_blank" rel="noreferrer noopener">
        Gmail で開く
      </a>
    ) : (
      part
    ),
  );
}

function BackButton({ onBack }: { onBack: () => void }) {
  return (
    <button type="button" className={`${styles.linkButton} ${styles.back}`} onClick={onBack}>
      ← 一覧へ
    </button>
  );
}
