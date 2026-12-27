import Link from "next/link";
import styles from "./inbox.module.css";

export interface Tab {
  label: string;
  href: string;
  current: boolean;
  /** 本人を待っている数。0 なら出さない。 */
  count: number;
}

/** 画面の切り替え。スマホでは下に固定し、PC では一覧の上に置く。 */
export function Tabs({ tabs }: { tabs: Tab[] }) {
  return (
    <nav className={styles.tabs} aria-label="画面">
      {tabs.map((tab) => (
        <Link key={tab.label} href={tab.href} aria-current={tab.current ? "page" : undefined}>
          {tab.label}
          {tab.count > 0 && (
            <span className={styles.tabCount}>
              <span className={styles.hidden}>、待っているもの </span>
              {tab.count}
              <span className={styles.hidden}> 件</span>
            </span>
          )}
        </Link>
      ))}
    </nav>
  );
}
