"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ApiError, api, type ItemList } from "@/lib/api";
import { formatTime, kindLabel, sourceLabel, stateLabel } from "@/lib/labels";
import { ItemDetail } from "./ItemDetail";
import styles from "./inbox.module.css";

const REFRESH_MS = 60_000;

export function Inbox() {
  const router = useRouter();
  const params = useSearchParams();
  const selected = Number(params.get("item")) || null;
  const [list, setList] = useState<ItemList | null>(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    try {
      setList(await api<ItemList>("/items"));
      setFailed(false);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        router.replace("/login");
        return;
      }
      setFailed(true);
    }
  }, [router]);

  useEffect(() => {
    const first = setTimeout(load, 0);
    const timer = setInterval(load, REFRESH_MS);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [load]);

  const logout = async () => {
    try {
      await api("/session", { method: "DELETE" });
    } finally {
      router.replace("/login");
    }
  };

  return (
    <div className={styles.shell} data-selected={selected !== null}>
      <aside className={styles.listPane} aria-label="項目の一覧">
        <header className={styles.listHeader}>
          <h1 className={styles.brand}>SAYORI</h1>
          <p className={styles.counts} aria-live="polite">
            {list === null
              ? "読み込み中"
              : `GO 待ち ${list.awaiting_go_count} 件・未読 ${list.unread_count} 件`}
          </p>
          <button type="button" className={styles.linkButton} onClick={logout}>
            ログアウト
          </button>
        </header>
        {failed && (
          <p className={styles.error} role="alert">
            一覧を読み込めませんでした。
            <button type="button" className={styles.linkButton} onClick={load}>
              もう一度試す
            </button>
          </p>
        )}
        {list !== null && list.items.length === 0 && (
          <p className={styles.empty}>項目はありません。</p>
        )}
        <ul className={styles.list}>
          {list?.items.map((item) => (
            <li key={item.id}>
              <button
                type="button"
                className={styles.row}
                aria-current={item.id === selected ? "true" : undefined}
                data-attention={item.state === "awaiting_go" || item.state === "unread"}
                onClick={() => router.push(`/?item=${item.id}`)}
              >
                <span className={styles.rowTitle}>{item.title}</span>
                <span className={styles.rowMeta}>
                  <span className={styles.badge} data-state={item.state}>
                    {item.kind === "notice" ? kindLabel.notice : stateLabel[item.state]}
                  </span>
                  {sourceLabel[item.source] ?? item.source}・{formatTime(item.created_at)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </aside>
      <main className={styles.detailPane}>
        {selected === null ? (
          <p className={styles.placeholder}>左の一覧から項目を選んでください。</p>
        ) : (
          <ItemDetail
            key={selected}
            id={selected}
            onChanged={load}
            onBack={() => router.push("/")}
          />
        )}
      </main>
    </div>
  );
}
