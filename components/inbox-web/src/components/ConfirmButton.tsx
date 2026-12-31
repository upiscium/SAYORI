"use client";

import { useState, type ReactNode } from "react";
import styles from "./inbox.module.css";

interface Props {
  label: string;
  confirmLabel: string;
  tone: "primary" | "plain" | "danger";
  size?: "small";
  disabled?: boolean;
  /** 確かめの 1 段で、確定のボタンだけを押せなくする（入力が要るとき）。 */
  confirmDisabled?: boolean;
  /** 確かめの 1 段の中だけに出す入力欄など。 */
  extra?: ReactNode;
  onConfirm: () => void;
}

/** 押し間違いを防ぐため、2 回目の押下で確定する。 */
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
  if (!asking) {
    return (
      <button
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
    <span className={styles.confirm} role="group" aria-label={`${label}の確認`}>
      {extra}
      <button
        type="button"
        className={styles.button}
        data-tone="primary"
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
        type="button"
        className={styles.button}
        data-tone="plain"
        data-size={size}
        onClick={() => setAsking(false)}
      >
        やめる
      </button>
    </span>
  );
}
