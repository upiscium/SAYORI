import Link from "next/link";
import type { ReactNode } from "react";
import { daysBefore, shortDay, type Digest as Cards, type Row, type Section } from "@/lib/digest";
import type { Look } from "@/lib/labels";
import { Prose } from "./Prose";
import styles from "./inbox.module.css";

/** 開いて見せる区画で、そのまま並べる数。続きは「ほか n」にたたむ。 */
const OPEN_ROWS = 3;

const tagText: Record<string, { text: string; look?: Look }> = {
  answer: { text: "返事待ち", look: "you" },
  go: { text: "GO 待ち", look: "you" },
  unchecked: { text: "確認が抜けています", look: "you" },
  doing: { text: "進行中" },
  running: { text: "作業中", look: "run" },
  preparing: { text: "準備中", look: "run" },
  check: { text: "確認の時刻待ち", look: "wait" },
  next: { text: "続き待ち", look: "wait" },
};

const leftText: Record<string, string> = {
  late_tasks: "期限を8日以上過ぎたタスク",
  ahead_tasks: "まだ先のタスク",
  undated_tasks: "期限も開始日も無いタスク",
  old: "14日より前から開いたままのPRとIssue",
  merged: "mergeかcloseが済んでいた質問",
  no_question: "決めることが無かった作業の記録",
};

function openText(url: string): string {
  if (url.startsWith("/")) return "項目を開く";
  const { host, pathname } = new URL(url);
  if (host === "claude.ai") return "セッションを開く";
  if (host === "github.com") return pathname.includes("/pull/") ? "PRを開く" : "GitHubで開く";
  return host === "mail.google.com" ? "メールを開く" : "元を開く";
}

/** 受信箱の中はこの画面で、外は新しいタブで開く。 */
function Open({ url, tone, children }: { url: string; tone?: "primary" | "plain"; children: ReactNode }) {
  const look = tone ? { className: styles.button, "data-tone": tone } : {};
  return url.startsWith("/") ? (
    <Link href={url} {...look}>
      {children}
    </Link>
  ) : (
    <a href={url} target="_blank" rel="noreferrer noopener" {...look}>
      {children}
    </a>
  );
}

/** 推奨は、最初の 1 文を太くし、理由を続ける。 */
function Advice({ row }: { row: Row }) {
  if (!row.decide && !row.advice) return null;
  if (!row.advice) return <p className={styles.dgWhy}>推奨はまだありません。</p>;
  const end = row.advice.indexOf("。") + 1 || row.advice.length;
  return (
    <p>
      <strong>推奨：{row.advice.slice(0, end)}</strong>
      {end < row.advice.length && <span className={styles.dgWhy}>{row.advice.slice(end)}</span>}
    </p>
  );
}

function dates(row: Row, today: string): string {
  const late = row.due ? daysBefore(row.due, today) : 0;
  return [
    row.start === today && "今日から",
    row.due && (late > 0 ? `${late}日過ぎ` : late === 0 ? "期限が今日" : `期限 ${shortDay(row.due, today)}`),
  ]
    .filter(Boolean)
    .join("・");
}

function DigestRow({ row, today }: { row: Row; today: string }) {
  const tag = row.tag ? tagText[row.tag] : undefined;
  const side = [dates(row, today), row.advice && "推奨あり"].filter(Boolean).join("・");
  const line = (
    <span>
      {row.who && <small>{row.who}</small>} {row.title} {side && <small className={styles.dgSide}>{side}</small>}{" "}
      {tag && (
        <span className={styles.badge} data-look={tag.look}>
          {tag.text}
        </span>
      )}
    </span>
  );
  const more = row.decide || row.advice || row.weak || row.text || row.others;
  return (
    <li className={styles.dgRow}>
      {more ? (
        <details>
          <summary>{line}</summary>
          <div>
            {row.text && <p>{row.text}</p>}
            {row.decide && <p>{row.decide}</p>}
            <Advice row={row} />
            {row.weak && <p>気をつける点：{row.weak}</p>}
            {row.others && <p>ほかに決めること：{row.others}点</p>}
            {row.url && (
              <Open url={row.url} tone="plain">
                {row.tag === "answer" ? "答える" : openText(row.url)}
              </Open>
            )}
          </div>
        </details>
      ) : row.url ? (
        <Open url={row.url}>
          {line}
          <span aria-hidden="true">{row.url.startsWith("/") ? "›" : "↗"}</span>
        </Open>
      ) : (
        <div>{line}</div>
      )}
    </li>
  );
}

const Rows = ({ rows, today }: { rows: Row[]; today: string }) =>
  rows.map((row, index) => <DigestRow key={index} row={row} today={today} />);

/** 1 行にたたんだ区画。押すまで、件数と `side` だけを見せる。 */
function Fold({ title, section, side, today }: { title: string; section: Section; side?: ReactNode; today: string }) {
  if (section.n === 0) return null;
  const rest = section.n - section.rows.length;
  return (
    <details className={styles.dgFold}>
      <summary>
        <span>
          <h3>{title}</h3> <b>{section.n}</b> {side}
        </span>
      </summary>
      <ul className={styles.dgList}>
        <Rows rows={section.rows} today={today} />
        {rest > 0 && <li className={styles.dgRest}>ほか {rest}</li>}
      </ul>
    </details>
  );
}

/** 開いたままの区画。 */
function Shown({ title, section, today }: { title: string; section: Section; today: string }) {
  if (section.n === 0) return null;
  const more = section.rows.slice(OPEN_ROWS);
  const rest = section.n - section.rows.length;
  return (
    <section aria-label={title}>
      <h3 className={styles.dgHead}>
        {title} <span>{section.n}</span>
      </h3>
      <ul className={styles.dgList}>
        <Rows rows={section.rows.slice(0, OPEN_ROWS)} today={today} />
      </ul>
      {more.length > 0 && (
        <details className={styles.dgFold} data-inner>
          <summary>
            <span>ほか {section.n - OPEN_ROWS}</span>
          </summary>
          <ul className={styles.dgList}>
            <Rows rows={more} today={today} />
            {rest > 0 && <li className={styles.dgRest}>ほか {rest}</li>}
          </ul>
        </details>
      )}
    </section>
  );
}

function why(card: Cards["today"][number], today: string): string {
  if (card.why === "waiting") return "答えを待って止まっている";
  const days = card.due ? daysBefore(card.due, today) : 0;
  if (days === 0) return "期限が今日";
  return days > 0 ? `期限を${days}日過ぎた` : `期限まであと${-days}日`;
}

function waited(since: string, at: string): string {
  const hours = Math.max(0, Math.floor((Date.parse(at) - Date.parse(since)) / 3_600_000));
  return hours >= 24 ? `${Math.floor(hours / 24)}日前から` : `${hours}時間前から`;
}

/** 朝のまとめ。`body` は、同じまとめの文章の形。 */
export function Digest({ cards, at, body }: { cards: Cards; at: string; body: string }) {
  const { day: today, done } = cards;
  const usual = daysBefore(cards.since, today) === 1;
  return (
    <div className={styles.digest}>
      {cards.missing.length > 0 && (
        <p className={styles.info}>読めなかったもの：{cards.missing.join("、")}</p>
      )}
      <section aria-label="今日やること">
        <h3 className={styles.dgLead}>
          今日やること{" "}
          {/* 読めなかったものがある朝は、0 と言い切らない。 */}
          {(cards.today.length > 0 || cards.missing.length === 0) && <b>{cards.today.length}</b>}
        </h3>
        {cards.today.map((card, index) => (
          <article key={index} className={styles.dgCard}>
            <h4>{why(card, today)}</h4>
            <div>
              <h5>{card.title}</h5>
              <small>
                {card.why === "waiting"
                  ? [card.who, card.since && waited(card.since, at)].filter(Boolean).join("・")
                  : "Obsidianのタスク"}
              </small>
              {card.decide && <p>{card.decide}</p>}
              <Advice row={card} />
              {card.url && (
                <p>
                  <Open url={card.url} tone="primary">
                    答える
                  </Open>
                </p>
              )}
            </div>
          </article>
        ))}
      </section>

      <Fold
        title={usual ? "昨日やったこと" : `${shortDay(cards.since, today)}からやったこと`}
        section={done}
        today={today}
        side={
          <small>
            {[
              done.merge > 0 && `merge ${done.merge}${done.more ? "以上" : ""}`,
              done.task > 0 && `タスク ${done.task}`,
              done.work > 0 && `作業 ${done.work}`,
            ]
              .filter(Boolean)
              .join("・")}
          </small>
        }
      />
      <Shown title="できれば今日中" section={cards.hope} today={today} />
      <Fold
        title="急がない"
        section={cards.calm}
        today={today}
        side={cards.calm.decide > 0 && <span className={styles.dgDecide}>決める {cards.calm.decide}</span>}
      />
      <Fold title="待つだけ" section={cards.wait} today={today} />
      <Shown title="新しく始める" section={cards.new} today={today} />
      <Shown title={cards.act.mail ? "要対応のメール" : "要対応"} section={cards.act} today={today} />
      <Fold title="知っておくこと" section={cards.info} today={today} />

      <details className={styles.dgFold}>
        <summary>
          <h3>出していない件と利用量</h3>
        </summary>
        <ul className={styles.dgList}>
          {Object.entries(cards.left).map(([name, count]) => (
            <li key={name} className={styles.dgRow}>
              <div>
                {leftText[name] ?? name} {count}件
              </div>
            </li>
          ))}
          {[...cards.notes, ...cards.usage].map((line, index) => (
            <li key={index} className={styles.dgRow}>
              <div>{line}</div>
            </li>
          ))}
          <li className={styles.dgRow}>
            <details>
              <summary>文章で読む</summary>
              <Prose label="本文">{body}</Prose>
            </details>
          </li>
        </ul>
      </details>
    </div>
  );
}
