"use client";

import { useState } from "react";
import styles from "./inbox.module.css";

interface Props {
  label: string;
  confirmLabel: string;
  tone: "primary" | "plain" | "danger";
  disabled?: boolean;
  onConfirm: () => void;
}

/** 押し間違いを防ぐため、2 回目の押下で確定する。 */
export function ConfirmButton({ label, confirmLabel, tone, disabled, onConfirm }: Props) {
  const [asking, setAsking] = useState(false);
  if (!asking) {
    return (
      <button
        type="button"
        className={styles.button}
        data-tone={tone}
        disabled={disabled}
        onClick={() => setAsking(true)}
      >
        {label}
      </button>
    );
  }
  return (
    <span className={styles.confirm} role="group" aria-label={`${label}の確認`}>
      <button
        type="button"
        className={styles.button}
        data-tone={tone}
        disabled={disabled}
        onClick={() => {
          setAsking(false);
          onConfirm();
        }}
      >
        {confirmLabel}
      </button>
      <button type="button" className={styles.button} data-tone="plain" onClick={() => setAsking(false)}>
        やめる
      </button>
    </span>
  );
}
