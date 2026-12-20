# SAYORI の oracle（索引）

SAYORI の判断の正本。KUMIKI ADR-0016 にもとづき、人間（本人）と設計セッションが対話で決めた内容だけを書く。
ここから判断できることは自動で進め、判断できないこと・ここに反すること・想定していないことは本人に聞く。

## 読み方

| ファイル | 中身 | いつ読むか |
|---|---|---|
| [never.md](never.md) | agent が決めてはならないこと | **判断のたびに必ず** |
| [asking.md](asking.md) | 本人に聞く状態 | **判断のたびに必ず** |
| [purpose.md](purpose.md) | 目的と価値判断 | 新しい機能・Issue の起票・優先順位を決めるとき |
| [principles.md](principles.md) | 設計原則 | 設計・実装の方法を選ぶとき、Issue を書くとき |
| [criteria.md](criteria.md) | 判断基準 | merge・close・起票・反映（deploy）の判断のとき |
| [auto.md](auto.md) | 自動で進めてよい操作 | 操作を実行する前 |
| [history.md](history.md) | この oracle の更新の履歴 | oracle を直すとき |

- 非公開の条項は、`privates/` の下に、同じ分け方の Markdown（例：`privates/criteria.md`）で置く。`privates/` はディレクトリごと commit しない。引用は `.kumiki/oracle/privates/criteria.md#C2` の形で、公開の場（Issue・PR・コメント）には番号だけを書き、中身を書き写さない。
- 根拠は `.kumiki/oracle/criteria.md#C3` の形で引用する。版は、`.kumiki/oracle/` を最後に変えた main の commit。
- 読むのは main の版だけ。PR のブランチの版では判断しない。
