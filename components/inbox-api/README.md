# inbox-api

受信箱の保存と API。設計は [`docs/inbox/DESIGN.md`](../../docs/inbox/DESIGN.md)。

```sh
nix develop --command just api-test   # 試験
nix develop --command just api-lint   # 検査
nix develop --command just api-dev    # 開発用に起動（127.0.0.1:8400）
```

## 設定

環境変数は起動時に 1 回読む。

| 環境変数 | 内容 | 未設定のとき |
|---|---|---|
| `SAYORI_INBOX_DB` | SQLite ファイルのパス。`create_app(db_path)` の引数でも渡せる。表は起動時に無ければ作る。 | `./inbox.sqlite3` |
| `SAYORI_INBOX_PASSPHRASE_HASH` | 合言葉のハッシュ（下の手順で作る 1 行）。平文の合言葉は置かない。 | ログインは 503。`/api/*` は 401 のまま（開かない）。形が違う値も同じ。 |
| `SAYORI_INBOX_ALLOWED_ORIGINS` | 変更を伴う `/api/*` の要求に許す `Origin`。カンマ区切り（例 `http://sayori.lan:3000,https://sayori.example.ts.net`）。完全に一致するものだけ通す。 | 変更を伴う要求（ログインを含む）はすべて 403。 |
| `SAYORI_INBOX_COOKIE_SECURE` | `true` のとき、セッションの Cookie に `Secure` を付ける（HTTPS で届けるとき）。 | 付けない。 |
| `SAYORI_INBOX_INTERNAL_TOKEN` | `/internal/*` の共有の鍵。 | `/internal/*` はすべて 503（開かない）。 |
| `SAYORI_MUSE_TOKEN` | `/muse/*` で 澪（Muse）が示す鍵。`/internal/*` の鍵と同じ値にはできない。 | `/muse/*` はすべて 503（開かない）。同じ値のときも 503。 |

### 合言葉のハッシュの作り方

```sh
uv run python -m sayori_inbox.passphrase
```

標準入力から合言葉を 1 行読み、`scrypt:<n>:<r>:<p>:<塩>:<ハッシュ>` の 1 行を標準出力に出す。この 1 行を `SAYORI_INBOX_PASSPHRASE_HASH` に入れる。端末に合言葉は表示されるので、履歴に残したくないときは `stty -echo` の後に打つか、ファイルから渡す。

内部向けの鍵は、たとえば `python -c 'import secrets; print(secrets.token_urlsafe(32))'` で作る。

## 認証

- **ログイン**：`POST /api/session`（JSON `{"passphrase": "..."}`）。成功は 204 で、セッションの Cookie `sayori_inbox_session`（`HttpOnly`・`SameSite=Strict`・`Path=/`・90 日）を出す。合言葉の違いは 401、形の違う入力は 422。
- **ログアウト**：`DELETE /api/session`。そのセッションを無効にする（204）。
- **保護**：`POST /api/session` と `/healthz` を除く `/api/*` は、有効なセッションが無ければ 401。期限切れと、無効にしたセッションも 401。
- **Origin**：`/api/*` の `GET`・`HEAD`・`OPTIONS` 以外の要求は、`Origin` が許可の一覧に無ければ（`Origin` が無い場合も）403。セッションの確認より先に見る。
- **失敗の制限**：ログインの失敗が同じ接続元のアドレスから 5 回続くと、15 分のあいだ、その接続元からのログインを 429 で断る（正しい合言葉でも）。成功で回数を戻す。回数はメモリに持つので、再起動で消える。接続元は TCP の相手のアドレスで見る（`X-Forwarded-For` は見ない）ので、`inbox-web` を通る要求はまとめて 1 つの接続元になる。
- **項目を作る側**：`/internal/*` は `Authorization: Bearer <鍵>` が要る。鍵なし・違う鍵は 401。
- セッションは、Cookie の値の SHA-256 だけをデータベース（`sessions` 表）に置く。合言葉・セッションの値・鍵は、ログにも応答にも出さない。

## API

ブラウザ向け：

- `GET /api/items`：既定では、アーカイブしていない項目だけを返す。`archived=true` で、アーカイブした項目だけを返す（新しくアーカイブした順）。`kind`・`state` で絞る（`archived` と併用できる）。応答に `awaiting_go_count`・`unread_count`（どちらも、アーカイブしていない項目だけを数える）と、`archived_count`（アーカイブした項目の数）。
- `GET /api/items/{item_id}`：本文・現在の下書き・`events`（時刻順）・`archived_at`（アーカイブした時刻。していなければ `null`）。アーカイブした項目も返す。
- `POST /api/items/{item_id}/archive`：アーカイブする。応答は項目。知らせはどの状態でも、GO 待ちは `sent`・`closed` のときだけ（それ以外は 409）。`state` は変えず、`events` に記録を 1 つ足す（`type=archived`・`actor=human`）。すでにアーカイブ済みなら、何も変えずに 200。
- `DELETE /api/items/{item_id}/archive`：元に戻す。応答は項目。`state` は変えず、`events` に記録を 1 つ足す（`type=unarchived`・`actor=human`）。アーカイブしていなければ、何も変えずに 200。
- `POST /api/items/archive`：`ids`（1〜200 個の整数）。アーカイブできるものをアーカイブする（1 つのトランザクション）。応答は `{"archived": [id…], "skipped": [{"id": …, "reason": "not_found" | "not_archivable"}…]}`。すでにアーカイブ済みのものは、どちらにも入れない。
- `POST /api/items/archive-read`：アーカイブしていない項目のうち、知らせで `read` のものと、GO 待ちで `sent`・`closed` のものを、すべてアーカイブする（未読の知らせは対象にしない）。応答は `{"archived": [id…]}`。
- `POST /api/items/{item_id}/read`
- `PUT /api/items/{item_id}/draft`：`base_version`・`body`。
- `POST /api/items/{item_id}/returns`：`base_version`・`instruction`。
- `DELETE /api/items/{item_id}/returns/current`
- `POST /api/items/{item_id}/go`：`base_version`。
- `POST /api/items/{item_id}/close`：`reason` 任意。
- `POST /api/session`・`DELETE /api/session`：上の「認証」。

項目を作る側向け：

- `POST /internal/items`：`dedupe_key` が同じなら既存の項目を返す（200。新規は 201）。アーカイブ済みの項目も既存として返す（作り直さない。アーカイブも解かない）。`by-key`・`latest`・`comments`・`notified` も、アーカイブした項目に今までどおり働く。
- `GET /internal/items/by-key/{dedupe_key}`：その `dedupe_key` の項目を、`GET /api/items/{item_id}` と同じ形で返す。無ければ 404。
- `GET /internal/items/latest?key_prefix=<文字>`：`dedupe_key` が `<文字>` で始まる項目のうち、`created_at` が最も新しいもの（同じなら `id` が大きいもの）を、`GET /api/items/{item_id}` と同じ形で返す。無ければ 404。`key_prefix` は必須で 1 文字以上（無い・空は 422）。前方一致は文字そのものとして比べる（`%` と `_` は記号として扱わない。大文字と小文字は区別する）。`dedupe_key` が無い項目は合わない。
- `POST /internal/items/{item_id}/comments`：`body`（1 文字以上 4000 文字以下）。`events` に記録を 1 つ足す（`type=comment`・`actor=sayori`）。呼ぶたびに足す。応答は項目。`state` と `updated_at` は変えない。項目の種類と状態を問わない。
- `POST /internal/items/{item_id}/notified`：通知を送ったことを `events` に残す（`type=notified`・`actor=sayori`）。すでにあれば足さない。応答は `{"first": true|false, "item": <項目>}`。`state` と `updated_at` は変えない。項目の種類を問わない。
- `GET /internal/returns?state=open`：`revising` の項目を、`item_id` の昇順で返す。各行は `item_id`・`title`・`body`・`base_version`（今の下書きの版）・`instruction`（最新の差し戻しの指示）・`returned_at`（その差し戻しの時刻）・`draft`（今の下書きの本文）と、項目の値そのままの `dedupe_key`・`source`・`source_ref`（`dedupe_key` と `source_ref` は、無ければ `null`）。
- `POST /internal/items/{item_id}/revisions`：`base_version`・`body`。
- `GET /internal/items`：項目を `id` の昇順で返す（各行に今の下書き。アーカイブ済みも含む）。パラメータなしは、GO が出た項目（`state=go_given`）。`state`（`go_given`・`awaiting_go`・`any`＝絞らない）、`source`、`kind`、`created_after`（時間帯つきの時刻。それより後に作られた項目）で絞れる。
- `GET /internal/items/{item_id}`：項目 1 件を、`GET /api/items/{item_id}` と同じ形で返す。無ければ 404。
- `POST /internal/items/{item_id}/sent`
- `POST /internal/items/{item_id}/send-failed`

### 澪（Muse）への依頼と返事（設計：`docs/muse/DESIGN.md`）

時刻はエポック秒。期限までに返事が無い依頼は、状態が `expired` と読め、返事を受け付けない。依頼と返事は 30 日で消える。

- `POST /internal/muse/jobs`：依頼を置く（201）。`kind`（英小文字で始まる 40 字以内の英小文字・数字・`_`）、`request`（JSON のオブジェクト、64 KiB まで。超えると 413）、`ttl_seconds`（任意。60〜3600、既定 900）。`item_id`（任意。対象の項目。無い項目は 404）を付けると、その項目の同じ `kind` の依頼がまだ開いている（返事が無く、期限内）間は、新しく作らずにその依頼を返す（同じ作業を 澪 に二度頼まない）。応答は依頼（`ref`・`kind`・`state`・`answer`・`item_id`・`created_at`・`taken_at`・`answered_at`・`expires_at`）。`ref` は依頼ごとの乱数。
- `GET /internal/muse/jobs/{ref}`：依頼の状態（`pending`・`taken`・`answered`・`expired`）と返事。無ければ 404。
- `POST /muse/jobs/take`：待っている依頼を古い順に最大 10 件返し、`taken` にする（同じ依頼は 1 回だけ渡す）。各行は `ref`・`kind`・`request`・`expires_at`。
- `POST /muse/jobs/{ref}/answer`：`answer`（JSON のオブジェクト）。204。返事は 1 回だけ（2 回目は 409）。期限切れは 409。無い `ref` は 404。

- `POST /muse/items`：澪 が項目を入れる。`kind`、`title`（200 字まで）、`body`（20000 字まで）、GO 待ちのときだけ `draft`、任意で `dedupe_key`（英数字と `._:-`、100 字まで。保存のときに `muse:` が前に付く）と `source_ref`（`https://` で始まるもの）。`source` は必ず `muse` になり、指定はできない。応答は `id`・`kind`・`state`・`created`（201。同じ `dedupe_key` があれば 200 で、作らない）。24 時間に 50 件まで（超えると 429）。
- `GET /muse/items`：アーカイブしていない項目の一覧（`id`・`kind`・`state`・`title`・`source`・`created_at`・`updated_at`）と、`awaiting_go_count`・`unread_count`。
- `GET /muse/items/{item_id}`：項目 1 件。一覧の値に加えて `body`・`draft`（今の下書きの本文）・`draft_version`・`events`（`type`・`actor`・`created_at` だけ）。アーカイブ済み・無い項目は 404。

澪 用の鍵でできる変更は、項目を入れることと、依頼に返事を届けることだけ。GO・閉じる・直す・アーカイブの経路は `/muse/*` に無い。

`/muse/*` は `Authorization: Bearer <澪 用の鍵>` が要る（無い・違う鍵は 401。`/internal/*` の鍵やログインの Cookie では入れない）。違う鍵が同じ送信元から 5 回続くと、15 分受け付けない（429）。送る本文は 256 KiB まで（超えると 413。`Content-Length` が無いと 411）。依頼・返事の中身はログに書かない。

状態コード：セッションが無ければ 401、`Origin` が合わなければ 403、無い項目は 404、種類に合わない操作・図に無い遷移・`base_version` の食い違いは 409、形の違う入力は 422。
