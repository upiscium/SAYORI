"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { ApiError, api } from "@/lib/api";
import styles from "@/components/inbox.module.css";

const messages: Record<number, string> = {
  401: "合言葉が違います。",
  429: "失敗が続いたため、しばらく受け付けません。15 分ほど待ってからもう一度試してください。",
  503: "ログインの設定が済んでいません。",
};

export default function Login() {
  const router = useRouter();
  const [passphrase, setPassphrase] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/session", { method: "POST", json: { passphrase } });
      router.replace("/");
    } catch (caught) {
      const status = caught instanceof ApiError ? caught.status : 0;
      setError(messages[status] ?? "ログインできませんでした。もう一度試してください。");
      setBusy(false);
    }
  };

  return (
    <main className={styles.loginShell}>
      <form className={styles.loginForm} onSubmit={submit}>
        <h1 className={styles.brand}>SAYORI</h1>
        <div className={styles.field}>
          <label htmlFor="passphrase" className={styles.label}>
            合言葉
          </label>
          <input
            id="passphrase"
            className={styles.input}
            type="password"
            autoComplete="current-password"
            value={passphrase}
            onChange={(event) => setPassphrase(event.target.value)}
            required
            autoFocus
          />
        </div>
        {error && (
          <p className={styles.error} role="alert">
            {error}
          </p>
        )}
        <button type="submit" className={styles.button} data-tone="primary" disabled={busy || passphrase === ""}>
          ログイン
        </button>
      </form>
    </main>
  );
}
