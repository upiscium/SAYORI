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
| `SAYORI_MUSE_REQUESTS` | 澪 から頼む受け口（`/muse/requests*` の 3 つ）のスイッチ。値の前後の空白を除き、小文字にして `true` のときだけ動かす（`1`・`yes`・`on` などは止める）。鍵の検査の後に効く。`/muse/*` のほかの経路・`/api/*`・`/internal/*` は変わらない。 | 止める（既定）。3 つの受け口は正しい鍵でも 404（無い項目と同じ形）で、何も作らず変えない。鍵なし・誤った鍵は 401、`SAYORI_MUSE_TOKEN` が無ければ 503 のまま。 |
| `SAYORI_HOST_TOKENS` | `/hosts/report` で各ホストが示す鍵。`名前=鍵,名前=鍵`。名前は英小文字・数字・`-`（32 字まで）、鍵は 32 字以上で、ホストごとに別の値。形が違うもの、ほかの鍵と同じもの、重なったものは使わない（何番目かだけをログに出す）。 | `/hosts/*` はすべて 503（開かない）。画面にも何も出ない。 |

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

## 稼働の確認（`/healthz` と `/health`）

どちらもログインも鍵も要らない（ゲートの対象の外）。

- `/healthz`（GET）：生きているか。プロセスが応答すれば、中身を確かめずに 200 と `{"status": "ok"}`。Dockerfile の HEALTHCHECK・compose の `service_healthy`・`up --wait` が使う。
- `/health`（GET）：仕事ができるか。サービスの稼働の一覧が見る。画面のポートの `/health` からも届く（`inbox-web` が中継する）。確かめるのはこのプロセスの中と DB だけで、外（Gmail・GitHub・澪・ntfy）には問い合わせない。

| 状態 | `status` | HTTP |
|---|---|---|
| 仕事ができる | `ok` | 200 |
| 一部だめ | `degraded` | 200 |
| 仕事ができない | `failed` | 503 |

応答は `status` と `checks` だけ（例 `{"status": "degraded", "checks": {"db": "ok", "config": "ok", "digest": "degraded", "queue": "ok"}}`）。`status` は checks の中でいちばん悪い値。値は `ok`・`degraded`・`failed` だけで、秘密の値・パス・例外の文・項目の題や本文は出さない。

| check | 見るもの | だめなとき |
|---|---|---|
| `db` | 読み取り専用の接続（busy timeout 1 秒）で `items` を 1 回読む | 読めない・時間切れ・表が無い → `failed` |
| `config` | `SAYORI_INBOX_PASSPHRASE_HASH` と `SAYORI_INBOX_INTERNAL_TOKEN` が空でない（澪 の鍵は任意なので見ない） | 空 → `failed` |
| `digest` | 鍵が `digest:` で始まる項目のうち、最も新しいものの作成時刻 | 15 時間より古い、または 1 件も無い → `degraded` |
| `queue` | runner を待つ状態（承認の `go_given`、用件の `requested`・`go_given`・`undo_requested`）の項目の更新時刻 | 更新から 60 分を過ぎたものがある → `degraded` |

`failed` にするのは `db` と `config` だけ。外のサービスの不調で起きること（まとめが作れない、GO の後の処理が進まない）は `degraded` にとどめる。時刻は `create_app` の `clock` から取る。

## API

ブラウザ向け：

- `GET /api/items`：既定では、アーカイブしていない項目だけを返す。`archived=true` で、アーカイブした項目だけを返す（新しくアーカイブした順）。`kind`（`notice`・`approval`・`request`・`worker_task`・`worker_ask`）・`state` で絞る（`archived` と併用できる）。アーカイブしていない項目の並びは、`awaiting_go` と `needs_answer` が上、その下は作った時刻の新しい順。ただし、確認の抜けた作業（`check_late` が true）は一番上に置く。応答に `awaiting_go_count`・`unread_count`・`needs_answer_count`（どれも、アーカイブしていない項目だけを数える。`needs_answer_count` は `needs_answer` の用件と、作業役の質問の数。`unread_count` に用件は入らない）と、`archived_count`（アーカイブした項目の数）。
- `GET /api/items/{item_id}`：本文・現在の下書き・`events`（時刻順）・`archived_at`（アーカイブした時刻。していなければ `null`）。アーカイブした項目も返す。用件のときは `actions`（行った操作。`seq`・`kind`・`summary`・`state` だけ）が付く。
- `POST /api/items/{item_id}/archive`：アーカイブする。応答は項目。知らせはどの状態でも、GO 待ちは `sent`・`closed` のときだけ、用件は `done`・`failed`・`undone`・`closed`、作業役の作業は `done`・`failed`、質問は `resumed`・`closed` のときだけ（それ以外は 409）。`state` は変えず、`events` に記録を 1 つ足す（`type=archived`・`actor=human`）。すでにアーカイブ済みなら、何も変えずに 200。
- `DELETE /api/items/{item_id}/archive`：元に戻す。応答は項目。`state` は変えず、`events` に記録を 1 つ足す（`type=unarchived`・`actor=human`）。アーカイブしていなければ、何も変えずに 200。
- `POST /api/items/archive`：`ids`（1〜200 個の整数）。アーカイブできるものをアーカイブする（1 つのトランザクション）。応答は `{"archived": [id…], "skipped": [{"id": …, "reason": "not_found" | "not_archivable"}…]}`。すでにアーカイブ済みのものは、どちらにも入れない。
- `POST /api/items/archive-read`：アーカイブしていない項目のうち、知らせで `read` のものと、GO 待ちで `sent`・`closed` のものと、用件・作業役の作業と質問で終わったもの（上と同じ状態）を、すべてアーカイブする（未読の知らせは対象にしない）。応答は `{"archived": [id…]}`。
- `POST /api/items/{item_id}/read`
- `PUT /api/items/{item_id}/draft`：`base_version`・`body`。
- `POST /api/items/{item_id}/returns`：`base_version`・`instruction`。
- `DELETE /api/items/{item_id}/returns/current`
- `POST /api/items/{item_id}/go`：`base_version`。用件では、`awaiting_go` のときだけ受け付け、`base_version` に「`pending` の操作の `seq` の最大値」を送る（違えば 409）。`go_given` になり、記録 `go` が付く。
- `POST /api/items/{item_id}/close`：`reason` 任意。用件では、`awaiting_go` のときだけ受け付け、`closed` にして `pending` の操作を `cancelled` にする。
- `POST /api/requests`：頼む。`text`（前後の空白を除いて 1〜2000 字。それ以外は 422）。種類 `request`・状態 `requested`・`source` が `manual`・`body` が `text`・`title` が `text` の最初の行の先頭 40 字の項目を作り、記録 `asked`（`actor=human`、`body` は `text`）を足す。応答は 201 と項目。
- `POST /api/items/{item_id}/followups`：続きを書く。`text`（同じ長さの決まり）。用件が `done`・`failed`・`needs_answer` のときだけ、`requested` にして記録 `asked` を足す。それ以外の状態・用件でない項目・アーカイブした用件は 409。
- `POST /api/items/{item_id}/undo`：取り消す。用件が `done` で、`state` が `done` の操作が 1 つ以上あるときだけ、`undo_requested` にして記録 `undo`（`actor=human`）を足す。それ以外（アーカイブした用件を含む）は 409。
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

`GET /internal/items` は用件を返さない（用件は下の `GET /internal/requests` で読む）。

### 頼んだ用件（設計：`docs/ask/DESIGN.md`）

種類 `request` の項目。状態は `requested`（受け付けた）・`done`・`failed`・`needs_answer`・`awaiting_go`・`go_given`・`undo_requested`・`undone`・`closed`。記録（`events`）の種類に `asked`（本人が書いた文）・`answered`（結果の文）・`undo` がある。用件に対する、読んだ・直接直す・差し戻す・差し戻しの取り消しは 409。

行った操作は表 `request_actions` に持つ：`item_id`・`seq`（用件ごとに 1 から。`(item_id, seq)` は一意）・`kind`（`calendar_create`・`calendar_update`・`calendar_delete`・`task_create`・`task_update`・`task_done`・`ledger_add`）・`target`（操作した相手）・`before`（変える前の値の JSON。無ければ NULL）・`summary`（人が読む 1 行）・`state`（`done`・`pending`・`undone`・`cancelled`）・`created_at`・`updated_at`。種類も表も無い古いファイルは、起動時に移行する（既存の行は変えない）。

- `GET /internal/requests?state=open`：`requested`・`go_given`・`undo_requested` の用件を、`updated_at` の古い順に返す。各行は、項目の値・`events`・`actions`（`seq`・`kind`・`target`・`before`〔JSON のオブジェクトか `null`〕・`summary`・`state`・`created_at`・`updated_at`）。`state=stale&older_than_seconds=N`（N は 60〜86400、既定 300。範囲の外は 422）は、同じ 3 つの状態のうち、`updated_at` が N 秒より前の用件を、同じ形で返す。
- `POST /internal/requests/{item_id}/results`：結果を届ける。`expected_state`（`requested`・`go_given`・`undo_requested`）、`outcome`、`text`（1〜4000 字）、`actions`（0〜10 個。各 `kind`・`target`・`summary`〔どちらも 1〜1000 字〕と、任意の `before`〔JSON のオブジェクト〕）。応答は `{"applied": true|false, "texts": "applied"|"again"|"unused"|"", "item": <項目>}`。`texts` は、処理の間に「話す」から届いた文をどうしたか（下の `POST /internal/talk/requests/{item_id}/texts`）：`again` は、その文で続けるので、用件は `requested` に戻っている。`unused` は、使えなかったので、結果の文の後ろにそう書いた。用件でない項目は 409、無い項目は 404。
  - 用件の状態が `expected_state` と違うとき（本人が続きを書いた後に届いた古い結果など）：状態も操作も変えず、記録 `comment`（`actor=sayori`、`body` は `text`）を 1 つ足して、`applied` は `false`。
  - `expected_state=requested`：`outcome` は `done`（`actions` を `done` で足す）・`failed`・`needs_answer`（どちらも `actions` があれば 422）・`needs_go`（`awaiting_go` にし、`actions` を `pending` で足す。0 個なら 422）。
  - `expected_state=go_given`：`outcome` は `done`（`pending` の操作を `done` にする。`actions` があれば、`seq` の順に `target`・`before`・`summary` を置き換える。数か `kind` の並びが `pending` の操作と違えば 422）・`failed`（`pending` の操作を `cancelled` にする。`actions` があれば 422）。
  - `expected_state=undo_requested`：`outcome` は `undone`（`done` の操作を `undone` にする）・`undo_failed`（状態を `done` に戻し、操作は変えない）。どちらも `actions` があれば 422。
  - 上に無い組み合わせは 422。受け付けたら、記録 `answered`（`actor=sayori`、`body` は `text`）を足し、`applied` は `true`。

用件の文・結果の文は、ログに書かない。

### 澪（Muse）への依頼と返事（設計：`docs/muse/DESIGN.md`）

時刻はエポック秒。期限までに返事が無い依頼は、状態が `expired` と読め、返事を受け付けない。依頼と返事は 30 日で消える。

- `POST /internal/muse/jobs`：依頼を置く（201）。`kind`（英小文字で始まる 40 字以内の英小文字・数字・`_`）、`request`（JSON のオブジェクト、64 KiB まで。超えると 413）、`ttl_seconds`（任意。60〜3600、既定 900）。`item_id`（任意。対象の項目。無い項目は 404）を付けると、その項目の同じ `kind` の依頼がまだ開いている（返事が無く、期限内）間は、新しく作らずにその依頼を返す（同じ作業を 澪 に二度頼まない）。応答は依頼（`ref`・`kind`・`state`・`answer`・`item_id`・`created_at`・`taken_at`・`answered_at`・`expires_at`）。`ref` は依頼ごとの乱数。
- `GET /internal/muse/jobs/{ref}`：依頼の状態（`pending`・`taken`・`answered`・`expired`）と返事。無ければ 404。
- `POST /muse/jobs/take`：待っている依頼を古い順に最大 10 件返し、`taken` にする（同じ依頼は 1 回だけ渡す）。各行は `ref`・`kind`・`request`・`expires_at`。
- `POST /muse/jobs/{ref}/answer`：`answer`（JSON のオブジェクト）。204。返事は 1 回だけ（2 回目は 409）。期限切れは 409。無い `ref` は 404。

- `POST /muse/items`：澪 が項目を入れる。`kind`、`title`（200 字まで）、`body`（20000 字まで）、GO 待ちのときだけ `draft`、任意で `dedupe_key`（英数字と `._:-`、100 字まで。保存のときに `muse:` が前に付く）と `source_ref`（`https://` で始まるもの）。`source` は必ず `muse` になり、指定はできない。応答は `id`・`kind`・`state`・`created`（201。同じ `dedupe_key` があれば 200 で、作らない）。24 時間に 50 件まで（超えると 429）。
- `GET /muse/items`：アーカイブしていない項目の一覧（`id`・`kind`・`state`・`title`・`source`・`created_at`・`updated_at`）と、`awaiting_go_count`・`unread_count`。
- `GET /muse/items/{item_id}`：項目 1 件。一覧の値に加えて `body`・`draft`（今の下書きの本文）・`draft_version`・`events`（`type`・`actor`・`created_at` だけ）。アーカイブ済み・無い項目は 404。

澪 から頼む用件（設計：`docs/ask-muse/DESIGN.md`）。下の 3 つは `SAYORI_MUSE_REQUESTS=true` のときだけ働く。既定は止めていて、正しい鍵でも 404（何も作らず変えない）。止めていても、既にある 澪 から頼んだ用件は `/api/*`・`/internal/*` で今までどおり読めて進められる：
- `POST /muse/requests`：澪 が本人の代わりに頼む。`text`（`POST /api/requests` と同じ決まり：前後の空白を除いて 1〜2000 字。それ以外は 422）。種類 `request`・状態 `requested`・`source` が `muse`・`body` が `text`・`title` が最初の行の先頭 40 字の項目を作り、記録 `asked`（`actor=human`）を足す。応答は 201 と、`GET /muse/requests/{item_id}` と同じ形。24 時間に 30 件まで（超えると 429 で、作らない）。この上限は `POST /muse/items` の 50 件とは別に数える（`POST /muse/items` の上限は用件を数えない）。
- `GET /muse/requests/{item_id}`：澪 から頼んだ用件 1 件（アーカイブ済みも）。`id`・`state`・`title`・`created_at`・`updated_at`・`talk`（記録のうち `asked`・`answered` だけを古い順に。各要素は `type`・`body`・`created_at`）。ほかの記録と行った操作は返さない。本人が頼んだ用件（`source` が `muse` でない）・用件でない項目・無い項目は 404。
- `POST /muse/requests/{item_id}/followups`：続きを書く。`text` は `POST /muse/requests` と同じ。対象は `GET /muse/requests/{item_id}` と同じ決まり（それ以外は 404）。`done`・`failed`・`needs_answer` のときだけ `requested` に戻して記録 `asked`（`actor=human`）を足し、`GET /muse/requests/{item_id}` と同じ形を返す。それ以外の状態とアーカイブ済みは 409。

澪 から頼んだ用件は、本人の画面と runner には、ほかの用件と同じ形で出る（`source` が `muse`）。GO・閉じる・取り消すは、ブラウザの経路（`/api/items/{item_id}/…`）だけでできる。

本人が頼んだ用件は `/muse/*` に出さない（`GET /muse/items` の一覧に入れず、`GET /muse/items/{item_id}`・`/muse/requests/{item_id}` は 404。`awaiting_go_count` にも数えない）。`GET /muse/items` と `GET /muse/items/{item_id}` は、澪 から頼んだ用件も出さない。

澪 用の鍵でできる変更は、項目を入れること、依頼に返事を届けること、用件を頼むこと・その続きを書くことだけ。GO・閉じる・直す・取り消す・アーカイブの経路は `/muse/*` に無い。

`/muse/*` は `Authorization: Bearer <澪 用の鍵>` が要る（無い・違う鍵は 401。`/internal/*` の鍵やログインの Cookie では入れない）。違う鍵が同じ送信元から 5 回続くと、15 分受け付けない（429）。送る本文は 256 KiB まで（超えると 413。`Content-Length` が無いと 411）。依頼・返事の中身と、用件・結果の文はログに書かない。

状態コード：セッションが無ければ 401、`Origin` が合わなければ 403、無い項目は 404、種類に合わない操作・図に無い遷移・`base_version` の食い違いは 409、形の違う入力は 422。

### 返事を待っているセッション（設計：`docs/waiting/DESIGN.md`）

項目ではなく、今の様子だけを表 `waiting_hosts`・`waiting_sessions` に持つ。報告が届くたびに、そのホストの分を丸ごと合わせる。

- `POST /hosts/report`：ホストの鍵（`SAYORI_HOST_TOKENS`）で送る。どのホストかは鍵で決まる。`sessions` は一覧（200 件まで。`id`・`name`・`folder`・`remote_id`・`status`・`waiting_for`・`state`）で、一覧を読めなかったときは `null`。知らない値のセッションがあるときは、その行を前のまま残す。`partial` が `true` のとき（読めない行を除いて送ったとき）は、一覧に無い行も消さない。どちらも「一覧を読めていない」とみなす。`states`（`name`・`text`、100 件まで）は、本人の返事を待つ引き継ぎの現状ファイル。あれば、そのホストの前の分と入れ替える。読めなかったときは `null` で、前の分が残る。`states_partial` は、除いたものがあるとき `true`。本文は 512 KiB まで（超えると 413）。
- `GET /api/hosts/waiting`・`GET /internal/hosts/waiting`：`waiting`（待っているもの）・`ended`（終わって 24 時間まで）・`hosts`（鍵のあるホストごとの `trouble`：`new`・`silent`（10 分報告が無い）・`unreadable`・`null`）。
- `GET /internal/hosts/states`：ホストごとの、最後に届いた現状ファイル（`host`・`at`・`partial`・`states`）。まとめだけが読む。画面からは読めない。
- `POST /internal/hosts/told`：スマホに知らせた待ち（`host`・`id`・`since`）とホストに印を付ける。`since` が違えば、別の待ちなので付けない。

## 作業役（`/internal/worker/*` と `/api/worker/*`）

作業役の作業（`worker_task`）と、作業役が止まった所の質問・承認（`worker_ask`）。設計は [`docs/worker/DESIGN.md`](../../docs/worker/DESIGN.md)。

- `POST /internal/worker/tasks`：作業を作る（201）。`text`、`project`（プロジェクトの名前。フォルダのパスではない）、任意で `dedupe_key`（同じ値があれば 200 で、作らない）と `after_task_id`（続きの元）。
- `GET /internal/worker/tasks`：`state` は `active`（既定。`running`・`waiting`）・`requested`（画面から頼まれ、まだ始まっていない）・`done`・`failed`。結果は `worker.result`。
- `PUT /internal/worker/projects`：頼めるプロジェクトの名前を入れ替える（`names`。100 個まで）。フォルダの場所は受け取らない。
- `POST /internal/worker/tasks/{task_id}/active`：作業役が今動いた（`worker.active_at` に時刻だけを残す。`running` のときだけ）。
- 作業の `progress`（一覧にも付く）：`preparing`（準備中）・`answer`（答えを待っている）・`check`（確認の時刻を待っている）・null。
- `POST /internal/worker/tasks/{task_id}/start`：頼まれた作業を取る（`requested` → `running`）。`first` が true になるのは 1 回だけ。
- `GET /api/worker/projects`、`POST /api/worker/tasks`（`text` 4000 字まで・`project`・`key`・任意で `after_task_id`）、`POST /api/worker/tasks/{task_id}/cancel`：ログインした画面から作業を頼む、取り消す（`closed`）。取り消すと、待っている質問と予約も閉じ、動いている作業役は、次に受信箱へ知らせる時に断られる（数秒で自分で止まるのは、`components/worker` がその確かめを持つ版から）。「GitHub に出す」を許可した後は 409。知らないプロジェクトは 422。`after_task_id` は続きの元で、同じプロジェクトの終わった作業（`done`・`failed`）だけ（ほかのプロジェクトは 422、終わっていなければ 409）。作業の `worker.after` に、元の作業の番号・題・依頼文・結果が付く。同じ `key` は 1 件（2 回目は 200）。`source` は `manual`。
- `POST /api/worker/tasks/{task_id}/texts`：動いている作業に送る。`key` と、`text`（4000 字まで）か `until`（どこまで任せるか。`report`：調べるだけ、`change`：直すまで、`pr`：Draft PR まで）か `ahead`（前の版の画面のための、`pr` かどうか）のどれか 1 つ。同じ `key` は 1 件にしかならない。文は、作業役が終わった後は 409。`until` と `ahead` は、GitHub に出す許可の項目ができた後は 409。`POST /api/worker/texts/{text_id}/withdraw`：作業役に渡す前の文を取り下げる（渡した後は 409）。
- `POST /internal/worker/tasks/{task_id}/texts`：「話す」で本人が書いた文を渡す（`key` は `talk-<回>-<番号>`、`text`）。`ahead` は受け取らない。
- `POST /internal/worker/tasks/{task_id}/texts/take`：読んでいない文（`texts`）。読んだと言われるまで、何度でも返す。`close` が true で、残りが無ければ、以後の文を断る。`POST /internal/worker/tasks/{task_id}/texts/read`：読んだ文（`ids`）。
- `PUT /internal/worker/tasks/{task_id}/end`：作業役のプログラムが、終わったら聞かずに出すか（`ahead`）と、画面で選べるか（`choice`）と、任意でどこまで任されたか（`until`）を知らせる。作業の `worker.texts`・`worker.end`・`worker.until` と、「話す」の答えの「したこと」に出る。
- `POST /internal/worker/tasks/{task_id}/steps`：作業役が、答えた後に聞かずに続けた印。`report`（そこまでの報告）と `next`（次にすること。1〜50 個）。作業のコメントとして残り、`worker.steps` に出る。
- `PUT /internal/worker/tasks/{task_id}/session`：`session_id`。作業とセッションは 1 対 1（違う値と、ほかの作業の値は 409）。
- `POST /internal/worker/tasks/{task_id}/finish`：`outcome`（`done`・`failed`）と `text`。`done` は、作業役に渡していない質問・答えか、これから行う確認が残っていれば 409。`failed` は、残りを `closed` にする。
- `POST /internal/worker/asks`：質問・承認を入れる（201）。`task_id`・`tool_use_id`・`tool`・`input`。質問は、選択肢に文字列の `label` が無いか、文に見えない文字（向きを変える文字など）があれば 422。同じ `tool_use_id` は 1 件（2 回目は 200 で、入っているものをそのまま返す。呼ぶ側は `state` と `input` も確かめる）。`ahead` が true なら（`publish` だけ。ほかは 422）、本人が頼む文で許可したものとして `resumed` で残し、誰にも聞かない。この後は、作業を取り消せない（409）。先に取り消されていれば 409。
- `GET /internal/worker/asks`：`state` は `open`（既定。`needs_answer`・`awaiting_go`）・`answered`。
- `GET /internal/worker/asks/{ask_id}`：質問 1 件（状態によらず返す）。承認の `worker.shown` は、本人に見せる操作の全文（見えない文字は `⟦U+202E⟧` の形。Bash のコマンドは必ず最後に置く）。`worker.task_title` は作業の題。
- `POST /api/worker/asks/{ask_id}/answer`：画面から答える。
- `POST /internal/worker/asks/{ask_id}/answer`：メインの hook が、本人の答えを届ける。
- `POST /internal/worker/asks/{ask_id}/resumed`：答えを作業役に渡した印。応答の `first` が true の呼び出しだけが再開する。
- `POST /internal/worker/checks`：後で確かめる予約を入れる（201。同じ `tool_use_id` は 200）。`task_id`・`tool_use_id`・`after_minutes`（10〜10080 の整数）・`what`・`done_when`、任意で `command`。作業は `waiting` になる。待つものは 1 つだけ（質問が残っていれば 409）。作業役が別の予約や質問を出したら、前の予約は閉じる（予約の応答が届かず、作業役は待っていないため）。本人の許可が先に要るときは 403：その作業の `check_later` としてまだ許可していないコマンド、または 1 作業 12 回を超える分（その呼び出し自体の許可が要る）。
- `GET /internal/worker/checks/due`：時刻の来た予約。
- `POST /internal/worker/checks/{check_id}/resumed`：予約を作業役に渡した印。応答の `first` が true の呼び出しだけが再開する。時刻の前は 409。
- `POST /internal/worker/checks/{check_id}/done`：確認の結果を作業役に渡した印。これが無いまま作業が終わると、結果の文の始めに、その確認の名前が付く。
- 作業には `worker.checks` と `check_late` が付く。`check_late` は、時刻を 10 分過ぎても渡していない、または渡してから 60 分たっても `done` の印が無いとき true。読むたびに計算する（再開役が止まっていても分かるように）。
- 答えは、質問なら `{"answers": {質問の文: 答え}}`、承認なら `{"allow": true}` か `{"allow": false, "reason": "..."}`。先に届いた答えだけが使われ、後の答えは記録に残る（`applied` が false）。
- 澪 の経路（`/muse/*`）と、項目を作る側の一覧（`/internal/items`）には出ない。
- 項目の詳細と上の応答には `worker` が付く（作業は `project`・`session_id`・`asks`、質問は `task_id`・`tool`・`input`・`answer`・`answered_via` など）。
- **前の版に戻すとき**：前の版は、この 2 種類を 澪 の一覧から除かない。作業役の項目が残っている間は、`SAYORI_MUSE_TOKEN` を外してから戻す。

## 会話（`/api/talk/*` と `/internal/talk/*`）

本人との会話の記録。設計は [`docs/talk/DESIGN.md`](../../docs/talk/DESIGN.md)。答えるのは会話役（`components/worker` の `talk`）で、この API は Claude を動かさない。会話役がいなければ、送った文は `queued` のまま残る。

文の状態は、`queued`（待っている）→ `working`（返事中）→ `done`（済み）か `cut`（途中で切れた）。`cut` の文は、自動ではやり直さない。会話役が受け取るまでに 10 分を超えた文も `cut` にする（その間に、別の所から頼んでいるかもしれないため）。本人が取り下げた文は `withdrawn`。返事中に届いた文は `queued` で待ち、会話役が `join` で足せば、その回の文（`working`）になる。

画面が使うもの：

- `GET /api/talk`：文の一覧（古い順、`limit` は 50 件が既定で 200 件まで、`before` でそれより前）。文ごとに、どの回の文か（`turn`。その回の最初の文の番号）、その文で決めたこと（`decisions`）と、始めたこと（`did`）が付く。返事には、話題（`topic`。付ける話題がまだ 1 つも無い時は空の文。前の版の会話役が書いた返事は null）、その話題の最初の返事か（`new`）、どの文への返事か（`answers`）も付く。`did` は、それを伝える返事に付き、どの返事にも入らない分は、その回の最初の文に付く。`did` の `undo` は、取り消すときに POST する先（取り消せなければ null）。`live` は書いている途中の返事、`here` は会話役が 60 秒以内に来たか（受信箱を起動した直後の 60 秒は true）、`model` は今のセッションのモデル。`asks` は、作業役の、まだ答えていない質問と許可。`limits` は、Claude の利用枠（`five_hour`・`seven_day`）の使った割合・戻る時刻・いつの値か。`state` は、`now`（今の値）、`old`（5 時間の枠は 1 時間、週の枠は 24 時間より古いか、直近の知らせに無かった）、`reset`（戻る時刻を過ぎた。その後の値はまだ無い）。一度も届いていない枠は null。
- `POST /api/talk/messages`：文を送る（`text` 20000 字まで、`key`、本人が選んだ時だけ `model`）。同じ `key` は 1 件（2 回目は 200）。
- `POST /api/talk/messages/{message_id}/withdraw`：まだ誰も受け取っていない文を取り下げる（受け取った後は 409）。
- `GET /api/talk/topics`：話題の名前の一覧（最後に使った順、200 件まで）。
- `POST /api/talk/messages/{message_id}/topic`：その返事の話題を `name`（40 字まで）に直す。返事の文は変わらない。その回に、直す前の話題で書いた覚え書きは取り消す（同じ回の別の返事がその話題なら、残す）。元の話題に戻せば、覚え書きも戻る。話題の記録が無い返事は 404、鍵に見える名前は 422。
- `GET /api/talk/decisions`、`POST /api/talk/decisions/{decision_id}/drop`：決めたことの新しい 20 件と、取り消し。取り消しても記録には残り、次のセッションには渡らない。

会話役が使うもの：

- `POST /internal/talk/take`：待っている文を全部、1 回分として受け取る。`wait`（8 秒まで）の間に来なければ `{"turn": null}`。待っている間、DB は読まない。受け取ろうとした時に返事中の文が残っていれば 409（先に `cut` で閉じる）。見るのは新しい文が来た時だけなので、呼び出しが失敗か時間切れになった会話役は、次の `take` の前に必ず `cut` を呼ぶ（待ちの接続が切れた後に来た文が、`working` のまま残ることがあるため）。渡すのは、いちばん新しい呼び出しだけ。前に受け取ってから本人が直した話題は、`fixed` で 1 度だけ渡す（返事の始めの 60 字、前の名前、今の名前、取り消した覚え書き）。その回が途中で切れたら、次の回でもう 1 度渡す。
- `POST /internal/talk/join`：返事中の回に、待っている文を足す。`after`（会話役が知っている最後の文の番号）より後の、その回の文を返す（前の応答が届かなかった分も、もう一度返る）。`model`（今の返事のモデル）と違うモデルを選んだ文が待っていれば、何も足さない（次の回になる）。DB を読むのは、文が届いた後の 1 回だけ。返事中の回が無ければ 409。
- `GET /internal/talk/handover`、`POST /internal/talk/sessions`：新しいセッションに渡す材料と、セッションの始まりの記録。
- `PUT /internal/talk/live`、`POST /internal/talk/reply`、`POST /internal/talk/finish`、`POST /internal/talk/cut`：途中の返事（メモリにだけ置く）、ここまでの返事（回は続く）、済み、途中で切れた。`reply` と `finish` の返事に付ける `n`（その回の何番目か）が同じものは、何度送っても 1 件になる。`reply` で送った返事は、その後で回が切れても残る。`finish` の `late` は、もう送った返事（`n`）が伝えていたことを、後から始めた時の、その番号。`finish` の `replies` は、この回の返事の並び（`text`、`topic`、答えた文の番号の `answers`、伝えている `did` の番号）で、全部を 1 回の書き込みで残す。`topic` が null なら、直前の返事の話題を付け、付け忘れとして数える。`text` だけを送る形は、前の版の会話役のために残す（話題は付かない）。`finish` の `read` は、Claude に渡した最後の文の番号。それより後に足した文は `queued` に戻り、次の回になる。
- `POST /internal/talk/decisions`：決めたことを残す。`quote` が、返事中の本人の文に、そのままの形で無ければ 422。
- 話題の取り違えを数える：`python -m sayori_inbox.filed`。直した返事の割合、付け忘れ、名前の似た話題、見て確かめる返事 20 件を出す。会話の中身が出るので、本人の画面でだけ使う。
- `GET /internal/talk/search`：会話の全文から言葉で探す（新しい 10 件）。
- `GET /internal/talk/topics`、`GET /internal/talk/topic?name=`：話題の覚え書きの一覧（新しい 50 件）と 1 件。1 件には、書いた回の本人の文（3 回分、300 字まで）と、その回に決めたことが付く。無ければ 404。
- `POST /internal/talk/topic`：覚え書きを書き直す（`name`・`now`・`next`・`seen`）。`seen` は、最後に読んだ版の番号。今の版と違えば書かずに、`written` を false にして今の中身を返す。`next` が空の話題は、`handover` の一覧に出ない。返事中の文が無ければ 409、鍵に見える文字があれば 422。
- `POST /internal/talk/topic/back`：その話題に最後に書いた回の分を取り消し（その回に 2 度書いていれば両方）、前の版に戻す。記録には残る。
- `POST /internal/talk/requests`：受信箱の「頼む」欄と同じ用件（予定・家計簿）を作る。同じ `key` は 1 件。
- `POST /internal/talk/requests/{item_id}/texts`：本人が後から書いた文（`text`、1〜2000 字）を、その用件に足す。同じ `key` は 1 回だけで、同じ応答を返す。応答の `how` は、その時の用件の様子。足すのは上の 4 つ。用件でない項目と無い項目は 404。
  - `before`：処理の前。記録 `asked` を足す。待つ順は変わらない
  - `answer`・`after`：質問の答え・済んだか、できなかった後の続き。`followups` と同じ
  - `running`：処理の途中（runner の印 `sayori-ask-started` がある）。表 `request_texts` に預け、結果が届いた時に、記録 `asked` にして続けるか（`needs_answer`、やり直してよい `done`・`failed`）、使わずに結果の文へそう書く
  - `recorded`：家計簿に記録した後。`unsure`：何が書かれたか分からない（runner の印 `sayori-ask-unsure`）。`go`：GO 待ちか、GO・取り消しの操作の途中。`over`：取り消した・閉じた・片付けた
- `POST /internal/talk/done`：会話役が自分で済ませたタスクの操作を、済んだ用件として残す（ほかの用件と同じに取り消せる）。同じ `key` は 1 件。
- `PUT /internal/talk/limits`：Claude の返事に付いてきた、利用枠の値。無い枠は、前の値を残し、`old` にする。
