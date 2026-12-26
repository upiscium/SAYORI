# 自動で進めてよい操作

根拠の条項を引用できるときだけ行い、対象の Issue か PR に 1 行の記録（何を・根拠・oracle の版・戻し方）を残す（KUMIKI ADR-0016 D8）。

| 操作 | 条件 |
|---|---|
| Issue の起票と本文の編集 | criteria.md#C6 |
| `kagari:approved` の付与 | 本人か設計セッションが書いた Issue で、criteria.md#C6 |
| PR の merge | 初期段階の間は、自動で行わない（criteria.md#C8） |
| Epic の子 Issue の close | criteria.md#C7 |
| 本番への反映の提案（dotnix の lock 更新の案） | criteria.md#C4。実行（push）は本人に聞く |
| KAGARI の `blocked` での方針の選択 | 選ぶ根拠を principles.md か criteria.md から引用できるとき |
| 設計セッションの commit・push | 今の扱いのまま（毎回、本人の許可を得る） |
