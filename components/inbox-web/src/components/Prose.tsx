import type { ComponentProps } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import styles from "./inbox.module.css";

type Of<T extends "a" | "img" | "table"> = ComponentProps<T> & { node?: unknown };

// 本文の中の見出しは、画面の見出し（項目の題が h2）より下の階層にする。
const components = {
  h1: "h3",
  h2: "h4",
  h3: "h5",
  h4: "h6",
  h5: "h6",
  // 狭い画面では、表だけを横に動かす。
  table: ({ children }: Of<"table">) => (
    <div className={styles.tableWrap} role="region" aria-label="表" tabIndex={0}>
      <table>{children}</table>
    </div>
  ),
  a: ({ href, children }: Of<"a">) => (
    <a href={href} target="_blank" rel="noreferrer noopener">
      {children}
    </a>
  ),
  // 画像は読み込まない。本文には外から来た文が入るので、開いただけで外へ通信させない。
  img: ({ alt }: Of<"img">) => <>［画像{alt ? `：${alt}` : ""}］</>,
} as const;

interface Props {
  label: string;
  children: string;
  /** 人が書いた文のように、1 つの改行も改行として見せる。 */
  breaks?: boolean;
}

/** Markdown の本文（表を含む）。生の HTML は文字のまま見せる。 */
export function Prose({ label, children, breaks = false }: Props) {
  return (
    <section className={styles.prose} data-breaks={breaks || undefined} aria-label={label}>
      <Markdown remarkPlugins={[remarkGfm]} components={components}>
        {children}
      </Markdown>
    </section>
  );
}
