# runner

時刻で起動される命令の集まり。ホストの上で systemd の timer から起動され、1 回動いて終わる。設計は [`docs/runner/DESIGN.md`](../../docs/runner/DESIGN.md)。

Python の標準ライブラリだけで動く（依存なし）。`inbox-api` とは API だけで繋ぐ。

```sh
cd components/runner
python3 -m sayori_runner digest --slot morning
python3 -m unittest discover -s tests -t . -v   # 試験
ruff check . && ruff format --check .           # 検査
```

## 命令

| 命令 | 動き |
|---|---|
| `python3 -m sayori_runner digest --slot morning\|evening` | その回のまとめの項目（`kind=notice`・`source=sayori`、題 `12/15 朝のまとめ`）を作り、通知する。中身は、まだ仮の 1 行。 |
| `python3 -m sayori_runner watchdog --slot morning\|evening` | その回のまとめが受信箱にあるか確かめる。あれば何もしない。無ければ、知らせの項目（題 `12/15 朝のまとめを作れませんでした`）を作り、通知する。 |
| `python3 -m sayori_runner notify --item ID` | 項目 1 件の通知を送る（手での確認用）。 |

- **回**は、起動したときの日本時間（UTC+9 の固定）の日付と `--slot` で決まる。まとめの `dedupe_key` は `digest:<YYYY-MM-DD>:<slot>`、作れなかった知らせは `digest-missed:<YYYY-MM-DD>:<slot>`。同じ回をもう一度起動しても、項目も通知も増えない。
- **通知**は、ntfy に 1 件送る：題は項目の題、本文は種類（`知らせ`・`GO 待ち`）、押したときの行き先は `<SAYORI_PUBLIC_URL>/?item=<ID>`。項目の本文と下書きは送らない。項目の `events` に `notified` があれば送らない。送れたら、`inbox-api` に `notified` を記録する。
- **`watchdog` で `inbox-api` に繋がらないとき**（接続の失敗、時間切れ、5xx）は、項目を作れないので、ntfy にだけ、題「受信箱に繋がりません」（行き先なし）の 1 件を送る。
- **`notify`** は、項目を読まない（内部向けに ID で読む経路が無い）。`events` を確かめずに、題「項目 <ID>」で 1 件送り、送れたら `notified` を記録する。すでに記録があっても、失敗にしない。
- **`digest` の中身**は、差し替えられる関数（回を受け取り、Markdown の本文を返す。`sayori_runner.cli.main` の `compose`）から得る。関数が例外を出したら、項目を作らない。
- **HTTP**：リダイレクトをたどらない。時間切れは 1 回の要求につき 10 秒。再試行しない（次の起動か、`watchdog` に任せる）。環境変数のプロキシは使わない。

## 環境変数

起動のたびに読む。

| 環境変数 | 内容 | 未設定のとき |
|---|---|---|
| `SAYORI_INBOX_URL` | `inbox-api` のアドレス | `http://127.0.0.1:8400` |
| `SAYORI_INBOX_INTERNAL_TOKEN` | `inbox-api` の `/internal/*` の鍵 | 終了コード 2 |
| `SAYORI_PUBLIC_URL` | 通知を押したときに開く、受信箱のアドレス | 終了コード 2 |
| `SAYORI_NTFY_URL` | ntfy のアドレス | `http://127.0.0.1:3401` |
| `SAYORI_NTFY_TOPIC` | ntfy のトピック | `sayori` |
| `SAYORI_NTFY_TOKEN` | ntfy に書くためのトークン | 終了コード 2 |

空の値と空白だけの値は、未設定として扱う。必須の 3 つのどれかが無ければ、HTTP の要求を 1 つも出さずに、足りない名前を標準エラーに出して終わる。

## 終了コード

| コード | 意味 |
|---|---|
| 0 | 終わった。`watchdog` が知らせを作って通知したときと、すでに作った・通知した回をもう一度起動したときも 0。 |
| 1 | 失敗した。中身を作る関数の例外（項目は作らない）、ntfy に送れない（接続の失敗、時間切れ、200 以外。`notified` は記録せず、項目は受信箱に残る）、`inbox-api` に繋がらない、`inbox-api` が想定しない応答を返した。 |
| 2 | 必須の環境変数が無い。または、命令の書き方が違う（`--slot` が `morning`・`evening` 以外など）。 |

## 出力

標準出力に、何をしたかを 1 行ずつ出す。失敗の理由は標準エラーに出す。項目の本文・下書き・鍵・トークンは出さない。

```
digest: created item 12
digest: item 12 already exists
notify: sent item 12
notify: already sent item 12
notify: item 12 was already marked notified
watchdog: digest present
watchdog: digest missing
watchdog: created item 13
watchdog: item 13 already exists
watchdog: sent inbox-unreachable alert
```
