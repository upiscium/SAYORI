# inbox-api

受信箱の保存と API。設計は [`docs/inbox/DESIGN.md`](../../docs/inbox/DESIGN.md)。

```sh
nix develop --command just api-test   # 試験
nix develop --command just api-lint   # 検査
nix develop --command just api-dev    # 開発用に起動（127.0.0.1:8400）
```

## 設定

- `SAYORI_INBOX_DB`：SQLite ファイルのパス（既定 `./inbox.sqlite3`）。`create_app(db_path)` の引数でも渡せる。表は起動時に無ければ作る。

## API

認証はまだ無い（次の Issue で足す）。

ブラウザ向け：

- `GET /api/items`：`kind`・`state` で絞る。応答に `awaiting_go_count`・`unread_count`。
- `GET /api/items/{item_id}`：本文・現在の下書き・`events`（時刻順）。
- `POST /api/items/{item_id}/read`
- `PUT /api/items/{item_id}/draft`：`base_version`・`body`。
- `POST /api/items/{item_id}/returns`：`base_version`・`instruction`。
- `DELETE /api/items/{item_id}/returns/current`
- `POST /api/items/{item_id}/go`：`base_version`。
- `POST /api/items/{item_id}/close`：`reason` 任意。

項目を作る側向け：

- `POST /internal/items`：`dedupe_key` が同じなら既存の項目を返す（200。新規は 201）。
- `GET /internal/returns?state=open`
- `POST /internal/items/{item_id}/revisions`：`base_version`・`body`。
- `GET /internal/items?state=go_given`
- `POST /internal/items/{item_id}/sent`
- `POST /internal/items/{item_id}/send-failed`

状態コード：無い項目は 404、種類に合わない操作・図に無い遷移・`base_version` の食い違いは 409、形の違う入力は 422。
