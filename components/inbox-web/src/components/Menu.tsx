"use client";

import { useEffect, useRef, type ReactNode, type RefObject } from "react";
import styles from "./inbox.module.css";

/** 選ぶだけの小窓。外側を押しても閉じる。閉じると、開いたボタンにフォーカスが戻る。 */
export function Menu({
  dialog,
  id,
  title,
  write,
  onClose,
  children,
}: {
  /** 閉じる時に、開いた側が使う。 */
  dialog: RefObject<HTMLDialogElement | null>;
  id: string;
  title: string;
  /** 書くだけの小窓なら、その欄。開いた時に入る。 */
  write?: RefObject<HTMLInputElement | null>;
  onClose: () => void;
  children: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const close = () => dialog.current?.close();
  useEffect(() => {
    dialog.current?.showModal();
    // 選ぶ物がある小窓では、書く欄に入らない。スマホのキーボードが一覧を隠す。
    (write ?? heading).current?.focus();
  }, [dialog, write]);
  return (
    <dialog
      ref={dialog}
      className={styles.menu}
      aria-labelledby={id}
      onClose={onClose}
      onClick={(event) => {
        if (event.target === dialog.current) close(); // 外側を押した
      }}
    >
      <h2 id={id} ref={heading} tabIndex={-1}>{title}</h2>
      {children}
      <button type="button" className={styles.menuClose} onClick={close}>
        閉じる
      </button>
    </dialog>
  );
}
