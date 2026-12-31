import type { ReactNode } from "react";
import { formatShort, formatTime } from "@/lib/labels";
import styles from "./inbox.module.css";

/** 頼んだこと・質問・許可・結果を、時刻の順に 1 つのやりとりとして並べる。 */
export function Thread({ children }: { children: ReactNode }) {
  return (
    <ol className={styles.thread} aria-label="やりとり">
      {children}
    </ol>
  );
}

/** やりとりの 1 つ。本人の言葉は右の吹き出し、相手の言葉は幅いっぱいに出す（表や操作の全文が入るため）。 */
export function Message({
  id,
  from,
  at,
  href,
  open = false,
  topic,
  children,
}: {
  id?: string;
  from: "あなた" | "作業役" | "SAYORI";
  at?: string | null;
  /** これだけを開くページ。時刻をリンクにする。 */
  href?: string;
  /** 本人が答えるまで進まないもの。 */
  open?: boolean;
  /** 返事の話題の札。 */
  topic?: ReactNode;
  children: ReactNode;
}) {
  const time = at && <time dateTime={at}>{formatShort(at)}</time>;
  return (
    <li id={id} tabIndex={id ? -1 : undefined} className={styles.message} data-mine={from === "あなた"} data-open={open}>
      <div className={styles.messageHead} data-topic={Boolean(topic) || undefined}>
        {from}
        {at && (
          <>
            ・
            {href ? (
              <a href={href} aria-label={`${formatTime(at)}、これだけを開く`}>
                {time}
              </a>
            ) : (
              time
            )}
          </>
        )}
        {topic}
      </div>
      <div className={styles.messageBody}>{children}</div>
    </li>
  );
}
