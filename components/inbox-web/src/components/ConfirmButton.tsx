"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import styles from "./inbox.module.css";

interface Props {
  label: string;
  confirmLabel: string;
  /** danger は、止める・閉じる・却下など、後から戻せない操作。確定のボタンを、主なボタンの形にしない。 */
  tone: "primary" | "plain" | "danger";
  size?: "small";
  disabled?: boolean;
  /** 確かめの 1 段で、確定のボタンだけを押せなくする（入力が要るとき）。 */
  confirmDisabled?: boolean;
  /** 確かめの 1 段の中だけに出す入力欄など。 */
  extra?: ReactNode;
  onConfirm: () => void;
}

/**
 * 押し間違いを防ぐため、2 回目の押下で確定する。
 *
 * 確定しない側を「やめる」と書くと、「作業を止める」「依頼をやめる」と並んだ時に、どちらが中止か分からない。
 * キーボードで押した時は、確定しない側に移る。続けて Enter を押しても、確定しない。
 */
export function ConfirmButton({
  label,
  confirmLabel,
  tone,
  size,
  disabled,
  confirmDisabled,
  extra,
  onConfirm,
}: Props) {
  const [asking, setAsking] = useState(false);
  const first = useRef<HTMLButtonElement>(null);
  const group = useRef<HTMLSpanElement>(null);
  const keep = useRef<HTMLButtonElement>(null);
  const kept = useRef(false);
  useEffect(() => {
    if (asking) {
      // 書く欄に移っていれば、そのままにする。
      if (!group.current?.contains(document.activeElement)) keep.current?.focus();
    } else if (kept.current) {
      kept.current = false;
      first.current?.focus();
    }
  }, [asking]);
  const leave = () => {
    kept.current = true;
    setAsking(false);
  };
  if (!asking) {
    return (
      <button
        ref={first}
        type="button"
        className={styles.button}
        data-tone={tone}
        data-size={size}
        disabled={disabled}
        onClick={() => setAsking(true)}
      >
        {label}
      </button>
    );
  }
  return (
    <span
      ref={group}
      className={styles.confirm}
      data-tone={tone}
      role="group"
      aria-label={`${label}の確認`}
      onKeyDown={(event) => {
        // 変換の取り消しの Esc では、閉じない。
        if (event.key === "Escape" && !event.nativeEvent.isComposing) leave();
      }}
    >
      {extra}
      <button
        type="button"
        className={styles.button}
        data-tone={tone === "danger" ? "danger" : "primary"}
        data-size={size}
        disabled={disabled || confirmDisabled}
        onClick={() => {
          setAsking(false);
          onConfirm();
        }}
      >
        {confirmLabel}
      </button>
      <button
        ref={keep}
        type="button"
        className={styles.button}
        data-tone="plain"
        data-size={size}
        onClick={leave}
      >
        そのままにする
      </button>
    </span>
  );
}
