# 受信箱の設計（Issue #2）

状態：提案。本人の承認で確定する。

## 1. 使用場面

Epic #1 の使用場面のうち、この Issue が受け持つ部分。

1. 受信箱を開くと、**知らせ**と **GO 待ち**の項目が新しい順に並ぶ。未読と GO 待ちの件数が見える。
2. 項目を開くと、本文（まとめ、または元の用件と下書き）が読める。
3. GO 待ちの項目では、次の 4 つができる。
   - **直接直す**：下書きをその場で書き換えて保存する。
   - **言葉で直しを頼む**：「2 段落目を短く」のように書いて送る。
   - **GO**：今の下書きで出すことを承認する。
   - **差し戻し**：出さずに閉じる。理由を添えられる。
4. 項目ごとに会話の記録（頼んだ直し、返ってきた版、GO、差し戻し）が時刻順に残る。
5. PC とスマホで、同じ画面で同じことができる。
6. 収集やモデルが止まっていても、受信箱は開けて、読めて、操作できる。

この Issue では項目を手で入れる。項目を作る側（収集・仕分け・下書き）と通知は #3 以降で作る。

## 2. 範囲外

- 項目を自動で作ること、通知、実際の送信（#3〜#5）
- 直しの依頼にモデルが応えること（#5。この Issue では依頼が記録され、「直し待ち」になるところまで）
- 資料（スライド・PDF）の表示と編集
- 本人以外の利用者

## 3. 構成

```
components/
  inbox-api/   Python 3.13 / FastAPI / SQLite（uv で管理）
  inbox-web/   Next.js（App Router）/ TypeScript
deploy/
  compose.yaml        api と web の 2 サービス
  sayori.service      compose を起動する systemd unit
```

- ブラウザは inbox-web だけに繋ぐ。inbox-web が同一オリジンの `/api/*` を inbox-api に中継する。
- inbox-api は compose の内部ネットワークだけで待ち受け、ホストの外には出さない。
- 項目を作る側（後続のコンポーネント）は、inbox-api の書き込み用 API を同じホストの中から呼ぶ。データベースのファイルを直接は触らない。
- 保存は SQLite のファイル 1 つ。compose のボリュームに置く。

## 4. データ

### items（項目）

| 列 | 内容 |
|---|---|
| `id` | 連番 |
| `kind` | `notice`（知らせ）／ `approval`（GO 待ち） |
| `state` | 下の状態 |
| `title` | 一覧に出す 1 行 |
| `source` | `gmail`・`github`・`slack`・`discord`・`sayori`・`manual` |
| `source_ref` | 元の用件の識別子や URL（任意） |
| `body` | 本文（Markdown）。知らせならまとめ、GO 待ちなら元の用件の要約 |
| `draft_version` | 現在の下書きの版（GO 待ちのみ） |
| `dedupe_key` | 同じ用件を二重に作らないための鍵（任意、一意） |
| `created_at` / `updated_at` | UTC |

### drafts（下書きの版）

`item_id`・`version`・`body`・`author`（`human`／`sayori`）・`created_at`。版は追記するだけで、書き換えない。

### events（記録）

`item_id`・`type`・`actor`（`human`／`sayori`）・`body`・`draft_version`・`created_at`。追記するだけ。
`type` は `created`・`read`・`edited`・`revision_requested`・`revised`・`go`・`returned`・`sent`・`send_failed`・`comment`。

### 状態

知らせ：`unread` → `read`

GO 待ち：

```
awaiting_go ──直接直す──▶ awaiting_go（版が 1 つ進む）
awaiting_go ──言葉で直しを頼む──▶ revising ──新しい版が届く──▶ awaiting_go
awaiting_go ──GO──▶ go_given ──▶ sent ／ send_failed
awaiting_go ──差し戻し──▶ returned
send_failed ──GO──▶ go_given
```

- `revising` の間は GO を出せない。直しの依頼は取り消せる（`awaiting_go` に戻る）。
- `go_given` より後は下書きを変えられない。GO はどの版に対して出したかを記録する。
- `sent`・`returned` は終わりの状態。

### 直接の直しと、言葉で頼んだ直しがぶつかったとき

- 保存と GO は、画面が持っている版の番号を一緒に送る。今の版と違えば受け付けず、「別の版が届いています」と出して読み直させる。
- 頼んだ直しが届いたとき、その依頼の後に本人が直接直していたら、届いた版は現在の版にせず、記録に「別案」として残す。**本人の直しが常に勝つ。**

## 5. API

すべて JSON。ブラウザ向け（`/api/*`）はログインが要る。

| 操作 | メソッドとパス |
|---|---|
| 一覧（種類・状態で絞る、件数つき） | `GET /api/items` |
| 1 件（本文・現在の下書き・記録） | `GET /api/items/{id}` |
| 読んだ | `POST /api/items/{id}/read` |
| 直接直す | `PUT /api/items/{id}/draft`（`base_version`・`body`） |
| 言葉で直しを頼む | `POST /api/items/{id}/revision-requests`（`base_version`・`instruction`） |
| 直しの依頼を取り消す | `DELETE /api/items/{id}/revision-requests/current` |
| GO | `POST /api/items/{id}/go`（`base_version`） |
| 差し戻し | `POST /api/items/{id}/return`（`reason` 任意） |
| ログイン・ログアウト | `POST /api/session`・`DELETE /api/session` |

項目を作る側向け（`/internal/*`、同じホストの中からだけ、共有の鍵で認証）：

| 操作 | メソッドとパス |
|---|---|
| 項目を作る（`dedupe_key` が同じなら既存を返す） | `POST /internal/items` |
| 頼まれた直しの一覧 | `GET /internal/revision-requests?state=open` |
| 直した版を届ける | `POST /internal/items/{id}/revisions` |
| GO が出た項目の一覧 | `GET /internal/items?state=go_given` |
| 送った・送れなかったを記録する | `POST /internal/items/{id}/sent`・`/send-failed` |

## 6. アクセス

- 届く範囲は LAN と Tailnet だけ。インターネットには公開しない。
- 合言葉 1 つでログインする。合言葉はハッシュ（scrypt）を環境変数で渡し、平文は置かない。
- ログインするとセッションの Cookie を出す（`HttpOnly`・`SameSite=Strict`、HTTPS のときは `Secure`、有効期間 30 日）。
- 変更を伴う要求は `Origin` を確かめる。
- ログインの失敗は、同じ送信元から 5 回続いたら 15 分受け付けない。
- 本文や下書きをログに書かない。

## 7. 画面

- **一覧**：上に「GO 待ち n 件・未読 n 件」。項目は 1 行ずつで、種類、題、出どころ、時刻。GO 待ちを上にまとめる。
- **項目**：本文、その下に下書き（GO 待ちのみ）、その下に記録。下書きの下に「直しを頼む」の入力欄と、GO・差し戻しのボタン。
- スマホは 1 列。PC は左に一覧、右に項目の 2 列。
- GO と差し戻しは、押した後に確かめの 1 段を挟む（押し間違いを防ぐ）。
- 飾りは最小限にし、文字の読みやすさを優先する。明るい配色と暗い配色の両方に対応する。
- 本文と下書きは Markdown として表示する。下書きの編集は素の文字の入力欄で行う。

## 8. 試験

- inbox-api：pytest。状態の遷移、版の食い違い、二重作成の防止、ログインと失敗の制限。
- inbox-web：vitest（部品）と Playwright（PC とスマホの画面幅で、使用場面 1〜5 を通す）。
- compose で立ち上げ、手で入れた項目に対して使用場面 1〜6 を通す（Issue の完了の条件）。

## 9. 実装の分け方

設計と土台はこのリポジトリで直接作り、正解が試験で決まる部分は KAGARI に渡す。

| 順 | 内容 | 担当 |
|---|---|---|
| A | 土台：開発環境（flake）、2 つのコンポーネントの骨組み、CI、compose | 直接 |
| B | inbox-api：保存、状態の遷移、ブラウザ向け API と試験 | KAGARI |
| C | inbox-api：ログインと `/internal/*` の認証、試験 | KAGARI |
| D | inbox-web：一覧と項目の画面、5 つの操作 | 直接（デザインを伴うため） |
| E | Playwright の通し試験と、compose での確認 | 直接 |

## 10. 本人に確かめたい点

1. **「差し戻し」の意味**を「出さずに閉じる」とした。「やり直させる」の意味なら、「言葉で直しを頼む」と同じ動きになるので、ボタンを 1 つ減らせる。
2. **GO の後の確かめの 1 段**は要るか。要らなければ 1 回で確定にする。
3. **ログインの有効期間** 30 日でよいか。
