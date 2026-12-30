"use client";

import type { ComponentProps, CSSProperties, KeyboardEvent, ReactNode } from "react";
import styles from "./inbox.module.css";

/**
 * 文を送る欄。送り方を、どの欄でも同じにする。
 * - Ctrl+Enter（Mac は Cmd+Enter）で送る。
 * - Enter だけでは送らない（文の欄では改行）。変換を確定する Enter でも送らない。
 *
 * 送るキーの案内は、毎日使う「話す」の欄にだけ出す。
 *
 * 送るボタンは type="button" にする。type="submit" だと、選択肢の上の Enter でもブラウザが送る。
 */
export function SendForm({
  ready,
  onSend,
  className,
  children,
}: {
  ready: boolean;
  onSend: () => void;
  className?: string;
  children: ReactNode;
}) {
  const onKeyDown = (event: KeyboardEvent<HTMLFormElement>) => {
    const { key, ctrlKey, metaKey, shiftKey, altKey, repeat } = event;
    if (key !== "Enter" || !(ctrlKey || metaKey) || shiftKey || altKey) return;
    // 変換の確定。Safari では確定の後に届き、isComposing が false なので、keyCode も見る。
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    if (event.target instanceof HTMLButtonElement) return; // 押すのと同じになる
    event.preventDefault();
    if (ready && !repeat) onSend();
  };
  return (
    <form className={className} onKeyDown={onKeyDown} onSubmit={(event) => event.preventDefault()}>
      {children}
    </form>
  );
}

/** 送る文の欄。書いた分だけ伸びる。`rows` は、はじめの高さ。 */
export function SendText({ rows = 1, ...rest }: ComponentProps<"textarea">) {
  return (
    <textarea
      className={`${styles.textarea} ${styles.sendText}`}
      rows={rows}
      style={{ "--rows": rows } as CSSProperties}
      enterKeyHint="enter"
      aria-keyshortcuts="Control+Enter Meta+Enter"
      {...rest}
    />
  );
}
