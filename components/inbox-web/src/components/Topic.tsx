"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { SendForm } from "./SendForm";
import styles from "./inbox.module.css";

const NAME_MAX = 40; // inbox-api と同じ

/** 返事の話題の札。押すと、正しい話題に直せる。返事の文は変わらない。 */
export function Topic({
  name,
  fresh,
  busy,
  onFix,
}: {
  /** まだ何も付いていなければ空の文。 */
  name: string;
  /** この返事から始まった話題。 */
  fresh: boolean;
  busy: boolean;
  onFix: (name: string) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={styles.topic}
        data-none={name === "" || undefined}
        aria-label={`話題：${name || "なし"}。押すと直せます`}
        onClick={() => setOpen(true)}
      >
        {name || "話題なし"}
      </button>
      {fresh && <span>新しい話題</span>}
      {open && <Menu now={name} busy={busy} onFix={onFix} onClose={() => setOpen(false)} />}
    </>
  );
}

function Menu({
  now,
  busy,
  onFix,
  onClose,
}: {
  now: string;
  busy: boolean;
  onFix: (name: string) => Promise<void>;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const close = () => dialog.current?.close(); // 閉じると、札にフォーカスが戻る
  const heading = useRef<HTMLHeadingElement>(null);
  const [names, setNames] = useState<string[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [text, setText] = useState("");
  useEffect(() => {
    dialog.current?.showModal();
    heading.current?.focus(); // 書く欄に入ると、スマホのキーボードが一覧を隠す
    let gone = false;
    api<string[]>("/talk/topics").then(
      (found) => !gone && setNames(found),
      () => !gone && setFailed(true),
    );
    return () => {
      gone = true;
    };
  }, []);
  // 失敗の知らせは、書く欄の上に出る。札が前のままなので、もう一度押せる。
  const fix = (name: string) => void onFix(name).then(close);
  const name = text.trim();
  const ready = !busy && name !== "";
  return (
    <dialog
      ref={dialog}
      className={styles.menu}
      aria-labelledby="topic-menu"
      onClose={onClose}
      onClick={(event) => {
        if (event.target === dialog.current) close(); // 外側を押した
      }}
    >
      <h2 id="topic-menu" ref={heading} tabIndex={-1}>話題を直す</h2>
      <SendForm className={styles.menuNew} ready={ready} onSend={() => fix(name)}>
        <label htmlFor="topic-new" className={styles.hidden}>
          新しい話題の名前
        </label>
        <input
          id="topic-new"
          className={styles.input}
          value={text}
          maxLength={NAME_MAX}
          placeholder="新しい名前"
          autoComplete="off"
          onChange={(event) => setText(event.target.value)}
        />
        <button
          type="button"
          className={styles.button}
          data-tone="primary"
          data-size="small"
          disabled={!ready}
          onClick={() => fix(name)}
        >
          直す
        </button>
      </SendForm>
      {names === null && <p className={styles.placeholder}>{failed ? "話題の一覧を読み込めません。" : "読み込み中"}</p>}
      <ul>
        {names
          ?.filter((one) => one !== now)
          .map((one) => (
            <li key={one}>
              <button type="button" disabled={busy} onClick={() => fix(one)}>
                {one}
              </button>
            </li>
          ))}
      </ul>
      <button type="button" className={styles.menuClose} onClick={close}>
        閉じる
      </button>
    </dialog>
  );
}
