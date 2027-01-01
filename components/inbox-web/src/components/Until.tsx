"use client";

import { useRef, useState } from "react";
import { untilsFor, type UntilValue } from "@/lib/api";
import { untilLabel, untilNote } from "@/lib/labels";
import { Menu } from "./Menu";
import styles from "./inbox.module.css";

/** 作業に、どこまで任せたかの札。押すと変えられる。決まった後は、押せない文字になる。 */
export function Until({
  until,
  choice,
  open,
  busy,
  onPick,
}: {
  until: UntilValue;
  /** 「Draft PRまで」を選べるか。 */
  choice: boolean;
  /** まだ変えられるか。 */
  open: boolean;
  busy: boolean;
  onPick: (until: UntilValue) => Promise<boolean>;
}) {
  const [shown, setShown] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const close = () => dialog.current?.close();
  return (
    <>
      <button
        type="button"
        className={styles.until}
        aria-label={`どこまで：${untilLabel[until]}${open ? "。押すと変えられます" : ""}`}
        disabled={!open}
        onClick={() => setShown(true)}
      >
        {untilLabel[until]}
      </button>
      {shown && (
        <Menu dialog={dialog} id="until-menu" title="どこまで任せる？" onClose={() => setShown(false)}>
          <ul>
            {untilsFor(until, choice).map((one) => (
              <li key={one}>
                <button
                  type="button"
                  aria-pressed={one === until}
                  disabled={busy}
                  onClick={() => (one === until ? close() : void onPick(one).then(close))}
                >
                  {untilLabel[one]}
                  <small>{untilNote[one]}</small>
                </button>
              </li>
            ))}
          </ul>
        </Menu>
      )}
    </>
  );
}
