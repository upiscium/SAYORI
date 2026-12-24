# runner

時刻で起動される命令の集まり。ホストの上で systemd の timer から起動され、1 回動いて終わる。設計は [`docs/runner/DESIGN.md`](../../docs/runner/DESIGN.md)、まとめの中身の設計は [`docs/digest/DESIGN.md`](../../docs/digest/DESIGN.md)。

Python の標準ライブラリだけで動く（依存なし）。`inbox-api` とは API だけで繋ぐ。GitHub は `gh`（`PATH` にあるもの。runner を動かす利用者のログイン）で読む。

```sh
cd components/runner
python3 -m sayori_runner digest --slot morning
python3 -m unittest discover -s tests -t . -v   # 試験
ruff check . && ruff format --check .           # 検査
```

## 命令

| 命令 | 動き |
|---|---|
| `python3 -m sayori_runner digest --slot morning\|evening` | GitHub と Gmail を集め、要対応の 1 件ごとの項目（通知しない）と、その回のまとめの項目（`kind=notice`・`source=sayori`、題 `12/15 朝のまとめ`）を作り、まとめだけを通知する。 |
| `python3 -m sayori_runner watchdog --slot morning\|evening` | その回のまとめが受信箱にあるか確かめる。あれば何もしない。無ければ、知らせの項目（題 `12/15 朝のまとめを作れませんでした`）を作り、通知する。 |
| `python3 -m sayori_runner notify --item ID` | 項目 1 件の通知を送る（手での確認用）。 |

- **回**は、起動したときの日本時間（UTC+9 の固定）の日付と `--slot` で決まる。まとめの `dedupe_key` は `digest:<YYYY-MM-DD>:<slot>`、作れなかった知らせは `digest-missed:<YYYY-MM-DD>:<slot>`。同じ回をもう一度起動しても、項目も通知も増えない。
- **通知**は、ntfy に 1 件送る：題は項目の題、本文は種類（`知らせ`・`GO 待ち`）、押したときの行き先は `<SAYORI_PUBLIC_URL>/?item=<ID>`。項目の本文と下書きは送らない。項目の `events` に `notified` があれば送らない。送れたら、`inbox-api` に `notified` を記録する。
- **`watchdog` で `inbox-api` に繋がらないとき**（接続の失敗、時間切れ、5xx）は、項目を作れないので、ntfy にだけ、題「受信箱に繋がりません」（行き先なし）の 1 件を送る。
- **`notify`** は、項目を読まない（内部向けに ID で読む経路が無い）。`events` を確かめずに、題「項目 <ID>」で 1 件送り、送れたら `notified` を記録する。すでに記録があっても、失敗にしない。
- **HTTP**：リダイレクトをたどらない。時間切れは 1 回の要求につき 10 秒。再試行しない（次の起動か、`watchdog` に任せる）。環境変数のプロキシは使わない。

## まとめ（`digest`）

1. **前回の時刻**を、集める先（`github`・`gmail`）ごとに得る。`GET /internal/items/latest?key_prefix=digest:` の項目の `events` から、`type=comment` で `sayori-digest-state: ` で始まる最後の行を探し、続く JSON の `cursors` を読む。項目が無い、行が無い、JSON が読めない、値が 7 日より前（または今より後）なら、その先は 24 時間前。
2. **集める**。集める関数は、先ごとに 1 つ（前回の時刻を受け取り、結果を返す。`sayori_runner.collect` の `Result`・`Entry`）。使う関数は `sayori_runner.cli.default_collectors` の 1 か所で決まり、`main` の `collectors` で差し替えられる。GitHub は `gh` で集める（モデルを使わない）。Gmail は、Claude の CLI を 1 回起動して、未読を読んで仕分ける（下の「Gmail の仕分け」）。関数が例外を出したら、その先は失敗として扱う。
3. **個別の項目**を、要対応の 1 件ごとに作る（`kind=notice`、`source` は `github` か `gmail`、`source_ref` は元の用件の URL、題は「見出し：題」、本文は要点と元の用件へのリンク）。通知しない。`dedupe_key` が同じ項目がすでにあれば、増えない。
4. **まとめの項目**を作り、通知する。新しく作ったときだけ、`POST /internal/items/{id}/comments` で記録を 1 つ足す：`sayori-digest-state: {"cursors": {"github": "2026-12-14T23:30:00Z", "gmail": "…"}}`（成功した先は、この回を始めた時刻。失敗した先は、前回の値のまま。利用量があれば `"usage": {"<先>": "<利用量の文字>"}` も入る）。記録を足せなかったら終了コード 1（項目は残り、通知もする。次の回は、1 つ前の記録か 24 時間前から集め直す）。

- **片方が失敗した回**は、取れた分でまとめを作る。**両方が失敗した回**は、項目を 1 つも作らず、終了コード 1。
- **同じ回をもう一度起動したとき**、まとめの項目がすでにあれば、本文も記録も変えず、通知の処理だけを通す（集めることと、個別の項目の確認は、もう一度行う）。

### GitHub の収集

`gh` をシェルを通さずに呼ぶ。時間切れは 1 回 60 秒。何も既読にせず、何も操作しない。

| 集めるもの | 取り方 | `dedupe_key` |
|---|---|---|
| 判断待ちの PR（`pr`） | `gh search prs --owner=<持ち主> --state=open --draft=false`。毎回、全部が要対応 | `github:pr:<owner>/<repo>#<番号>` |
| 止まった Issue（`kagari`） | `gh search issues --owner=<持ち主> --state=open --label kagari:blocked`。毎回、全部が要対応 | `github:issue:<owner>/<repo>#<番号>` |
| 自分あての通知（`notification`） | `gh api notifications?…`（未読）のうち、`reason` が `review_requested`・`mention`・`assign` で、`updated_at` が前回の時刻より後のもの | `github:notification:<スレッドの ID>` |

- 自動の判断の記録は、別の先 `github-oracle`（前回の時刻も別に持つ）として集める。下の「自動の判断の記録」。
- 通知が、上の一覧にある PR（または Issue）についてのものなら、通知の行は出さない（PR や Issue の行を残す）。
- それぞれ 100 件まで。超えたら、注記に書く。
- `gh` が無い、0 以外で終わる、時間切れ、出力が JSON でない（または想定した形でない）ときは、GitHub の結果は「失敗」。

### 自動の判断の記録（`github-oracle`）

oracle にもとづく自動の判断（merge・close・承認など）の記録を、まとめの「知っておくこと」の「自動で決めたこと」に載せる（要対応には載せない。個別の項目は作らない。モデルは使わない）。

- 探し方：`gh api search/issues` で `user:<持ち主> ".kumiki/oracle" in:comments updated:>=<前回の日付>`。当たった Issue・PR ごとに `repos/{owner}/{repo}/issues/{number}/comments?since=<前回の時刻>`。
- 記録とみなすのは、`SAYORI_GITHUB_OWNER` のアカウントが前回の時刻より後に書いたコメントの行のうち、次の 2 つの正規表現の両方に当たる行だけ。1 つのコメントに複数あれば、それぞれ 1 件。
  - 根拠の条項：`\.kumiki/oracle/[^\s#]+#[A-Za-z]+[0-9]+`（例：`.kumiki/oracle/criteria.md#C2`）
  - oracle の版：`[（(]oracle [0-9a-f]{7,40}[）)]`（例：`（oracle 2cae4fe）`）
- 1 件 1 行：`owner/repo #番号：記録の行（200 字まで。超えたら末尾を …） [開く](コメントへのリンク)`。`dedupe_key` は `github:oracle:<コメントの ID>:<コメントの中の行の番号>`。
- 1 回に 100 件まで。超えたら、注記に「GitHub：自動の判断の記録は 100 件までを載せています。ほかにもあります。」と書く。
- 収集だけが失敗したときは、GitHub のほかの分は載せ、先頭に「> 自動の判断の記録を読めませんでした。…」と書く。この先の時刻は進めないので、次のまとめの範囲に入る。

### まとめの形

```markdown
> GitHub を読めませんでした。GitHub の分は、次のまとめに入ります。

## 要対応（3 件）

- **[メール]** 差出人：件名 — 要点 [開く](https://…)
- **[PR]** owner/repo \#12：題 [開く](https://github.com/owner/repo/pull/12)
- **[KAGARI]** owner/repo \#34：題（止まっています） [開く](https://github.com/owner/repo/issues/34)

GitHub：通知は 100 件までを載せています。ほかにもあります。

## 知っておくこと（1 件）

- **[メール]** 差出人：件名 — 要点 [開く](https://…)

---
利用量：Haiku 入力 182,000／出力 2,200 トークン
```

- 先頭の引用は、片方が失敗した回だけ（Gmail のときは「> Gmail を読めませんでした。メールの分は、次のまとめに入ります。」）。
- 0 件の節は出さない。両方 0 件で、欠けも無ければ、「新しいものはありません。」とだけ書く。
- 行の印は `**[メール]**`・`**[PR]**`・`**[KAGARI]**`・`**[通知]**`。節の中は、メール、GitHub の順。
- 見出し・題・要点・注記・利用量は、ただの文字として出す：`\`・`` ` ``・`*`・`_`・`[`・`]`・`<`・`>`・`#`・`|`・`!` の前に `\` を置き、改行と制御文字を空白にする。
- リンクは、元の用件の URL が `https://` で始まり、空白や `<`・`>`・引用符などを含まないときだけ付ける（`(`・`)` は `%28`・`%29` にする）。それ以外は、リンクを付けない（個別の項目の `source_ref` も空にする）。
- 注記は、その先の行がある節の後ろに 1 行で書く（要対応に行があれば要対応、無ければ知っておくこと、どちらにも無ければ本文の後ろ）。
- 利用量の行は、利用量を返した先があるときだけ書く。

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
| `SAYORI_GITHUB_OWNER` | 自分のリポジトリの持ち主（GitHub の利用者名）。`digest` だけが使う | `digest` は終了コード 2（`watchdog` と `notify` は、無くても動く） |

空の値と空白だけの値は、未設定として扱う。必須のどれかが無ければ、HTTP の要求も `gh` の呼び出しも 1 つも出さずに、足りない名前を標準エラーに出して終わる。

## 終了コード

| コード | 意味 |
|---|---|
| 0 | 終わった。`watchdog` が知らせを作って通知したときと、すでに作った・通知した回をもう一度起動したときも 0。 |
| 1 | 失敗した。GitHub と Gmail の両方を集められない（項目は作らない）、まとめの記録を足せない（項目は残る）、ntfy に送れない（接続の失敗、時間切れ、200 以外。`notified` は記録せず、項目は受信箱に残る）、`inbox-api` に繋がらない、`inbox-api` が想定しない応答を返した。 |
| 2 | 必須の環境変数が無い。または、命令の書き方が違う（`--slot` が `morning`・`evening` 以外など）。 |

## 出力

標準出力に、何をしたかを 1 行ずつ出す。失敗の理由は標準エラーに出す（集められなかった先は `digest: github failed (gh timed out)` のように、決まった短い理由だけ）。項目の本文・下書き・鍵・トークンと、集めたものの題・要点・URL は出さない。

```
digest: github ok (3 action, 0 info)
digest: gmail ok (0 action, 0 info)
digest: created 3 items
digest: created item 12
digest: recorded state on item 12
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

## Gmail の仕分け（`sayori_runner.gmail_triage`）

- Claude の CLI を、非対話で 1 回起動する（モデルは Haiku）。使えるツールは、Gmail の検索と、スレッドの取得の 2 つだけ（どちらも読み取り）。組み込みのツールは外す。
- 起動する場所は空の一時ディレクトリ。渡す環境変数は `HOME`・`PATH`・`LANG` だけ（runner の鍵やトークンは渡さない）。時間切れは 10 分。
- 検索語は `is:unread in:inbox after:<前回の時刻>`。上限は 50 件。
- Gmail のツールが無い状態で起動すると、Claude はエラーにならず「未読なし」と答える。これを未読なしと取り違えないよう、出力（`--output-format stream-json`）から、(1) 起動時に 2 つのツールがあったこと、(2) 検索が実際に呼ばれて成功したこと、を確かめる。満たさなければ、Gmail は失敗として扱う。(1) を満たさないときは、20 秒待って起動し直す（2 回まで）。
- 返ってきた JSON は、1 件ずつ形を確かめる。スレッドの ID が Gmail の ID の形でない、分類が 3 つのどれでもない、同じ ID が重なる、50 件を超える、のどれかなら、Gmail は失敗として扱う。
- 差出人・件名・要点は、ただの文字としてまとめに入る。リンクは、スレッドの ID から組み立てた Gmail のアドレスだけ。
- 「載せない」に分けた未読は、件数と差出人の名前だけを、まとめに 1 行で出す（例：「載せなかった未読 4 件：A、B、C」）。件名と本文は出さない。仕分けは、境目のメールで実行ごとに変わることがあるので、誤って外れたものに気づけるようにする。
- Gmail を既読にしない。

### 仕分けの基準

- 既定の基準は `sayori_runner/triage_default.md`。
- `SAYORI_TRIAGE_FILE`（無ければ `~/.config/sayori/triage.md`）のファイルがあれば、既定の基準の後ろに足して渡す。食い違うときは、足したほうが優先される。個人に合わせた基準（相手の名前、所属など）は、このファイルに書く。

### 設定（任意）

| 名前 | 内容 |
|---|---|
| `SAYORI_TRIAGE_FILE` | 個人に合わせた基準のファイル |
| `SAYORI_CLAUDE_BIN` | Claude の CLI の場所（無ければ `PATH` から探す） |

## 返信の下書きと GO（`reply`・`gmail_draft`・`work`）

設計は [`docs/reply/DESIGN.md`](../../docs/reply/DESIGN.md)。

- **まとめの回**：仕分けで「要対応」かつ「返信が要る」メールごとに、Sonnet で下書きを書き、GO 待ちの項目として作る（1 回 5 件まで。`SAYORI_DRAFT_LIMIT`）。下書きを作れなかった分と、上限を超えた分は、知らせの項目になり、本文に「下書きは作っていません。」と出る。
- **`python3 -m sayori_runner work`**（1 分おきに起動する）：
  - 差し戻しがあれば、Sonnet で書き直して届ける。3 回続けて失敗したら、それ以上は試さない（記録に残る）。
  - GO が出ていれば、Haiku で、元のメールへの返信として Gmail の下書きを 1 つ作る。送信はしない。
  - 待ちが無ければ、`inbox-api` を 2 回読むだけで終わる（モデルを使わない。何も出力しない）。
- **Gmail の下書きで確かめること**（モデルの申告ではなく、実際の `create_draft` の呼び出しを見る）：1 回だけ呼ばれて成功した、本文が承認した版と完全に一致する、返信先と宛先が、Gmail が返したそのスレッドの最後の受信メッセージとその差出人である、CC・BCC・添付・HTML が無い、件名が「Re: 元の件名」、署名を付ける指定がある。満たさなければ「出せなかった」になり、下書きが出来ている可能性があるときは、その旨を記録に書く。
- **二重に作らない**：Gmail に触る前に、項目に目印の記録を足す。目印があるのに結果の記録が無い項目は、もう一度は試さず、「Gmail の下書きを確かめてください」として本人に返す。
- **GO の後に失敗したら知らせる**：Gmail の下書きを作れず「出せなかった」を記録したら、その直後に ntfy へ 1 件だけ送る（題 `項目 <ID>`・本文 `出せなかった`・押すと項目を開く。項目の題・差出人・件名・下書きは送らない）。1 回の GO につき 1 回まで。ntfy に送れなくても、記録とほかの項目の処理は続ける。
- **文体の資料**：`SAYORI_SELF_DIR` のディレクトリから、`style/voice.md`・`principles.md`・`never.md`・`people/*.md` を読む（合わせて 30,000 文字まで）。無ければ資料なし。

### Claude の起動（`claude_cli`）

下書き・書き直し・Gmail の下書きは、どれも同じ形で Claude の CLI を起動する（仕分けも同じ）。

- 組み込みのツールは無し。使えるのは、場面ごとに決めたツールだけ。空の一時ディレクトリで、環境変数は `HOME`・`PATH`・`LANG` だけ。
- 出力は逐次の形で受け取り、起動時にあったツールと、実際の呼び出しを確かめる。
- 前の起動で見えたツールの名前を `~/.cache/sayori/claude-tools.json`（`SAYORI_CACHE_DIR` で変えられる）に覚えておき、次の起動では、使わないものを外す（`--disallowedTools`）。ツールの定義が、起動 1 回の利用量の大半を占めるため（実測：全部のツールで約 178,000、要るものだけで約 26,000 入力トークン）。

### 設定（任意）

| 名前 | 内容 |
|---|---|
| `SAYORI_SELF_DIR` | 文体の資料のディレクトリ |
| `SAYORI_DRAFT_LIMIT` | 1 回のまとめで作る下書きの上限（既定 5） |
| `SAYORI_CACHE_DIR` | ツールの名前を覚えておく場所（既定 `~/.cache/sayori`） |

## 急ぎのメール（`urgent`）

設計は [`docs/urgent/DESIGN.md`](../../docs/urgent/DESIGN.md)。

- **`python3 -m sayori_runner urgent`**（平日の 9〜19 時に、30 分おきに起動する）：直近 70 分の未読のメールを仕分け、「急ぎ」と判定されて、まだ受信箱に項目が無いものを、その場で項目にして通知する。返信が要るものには、下書きを付ける。題の先頭に【急ぎ】が付く。
- 急ぎの基準は、`triage_default.md` の「すぐ知らせるもの」と、本人の基準のファイル。特定の相手を急ぎにしたいときは、基準のファイルに「すぐ知らせる相手：…」と書く。
- 毎回、`urgent: 5 unread, 1 urgent, 1 new | <利用量>` の 1 行を出す。
- 仕分けに失敗すると、標準エラーに `urgent: gmail failed (<種類>)` を出し、終了コード 1 で終わる。1 回だけの失敗は次の回が取り戻すので、何も知らせない。2 回以上続けて失敗したら、知らせの項目「急ぎのメールを確かめられていません」を作って通知する（鍵は `urgent-failed:<日本時間の日付>` で、1 日 1 回まで。続いていれば次の日にもう 1 回）。
- 続けて失敗した回数は、`SAYORI_CACHE_DIR`（無ければ `~/.cache/sayori`）の `urgent-failures.json` に置き、仕分けが成功した回に消す。読めない・書けない・形が違うときは、続いているとみなして知らせる。

## Slack（澪 経由）

`SAYORI_MUSE_NTFY_URL` と `SAYORI_MUSE_NTFY_TOKEN` の両方があるときだけ、`digest` は Slack の分を集める。読むのと仕分けるのは 澪（Muse）で、runner は依頼を 1 通送り、返事を最長 13 分待って、形を確かめてからまとめに入れる。Claude は使わない。設計と、ntfy の側で一度だけ行う設定は `docs/slack/DESIGN.md`。

| 変数 | 内容 |
|---|---|
| `SAYORI_MUSE_NTFY_URL` | 澪 が見ている ntfy の URL |
| `SAYORI_MUSE_NTFY_TOKEN` | 依頼用トピックに書け、返事用トピックを読めるトークン（秘密） |
| `SAYORI_MUSE_REQUEST_TOPIC`・`SAYORI_MUSE_REPLY_TOPIC` | トピックの名前（既定 `to-mio`・`from-mio-sayori`） |
| `SAYORI_SLACK_TRIAGE_FILE` | 個人に合わせた基準のファイル（無ければ `~/.config/sayori/slack.md`。先頭 600 字まで） |

失敗は、標準エラーに決まった語で出る：`send_failed`（依頼を送れない）、`no_reply`（13 分待っても返事が無い）、`reply_malformed`・`reply_invalid`（返事が頼んだ形でない）、`muse_could_not_read`（澪 が読めなかった）。どの場合も、まとめには「Slack を読めませんでした」と出て、ほかの分は届く。

`SAYORI_MUSE_CONNECTOR=true` のときは、依頼を inbox-api に置き（`/internal/muse/jobs`）、ntfy には中身の無い合図だけを送って、返事を inbox-api から読む（Muse Connector、`docs/muse/DESIGN.md`）。返事の長さの制限が無くなり、返事を届けられるのは 澪 用のトークンを持つ者だけになる。失敗の語に `inbox_failed`（依頼を置けない）が加わる。

### 澪 が入れた項目（Muse Connector）

`SAYORI_MUSE_CONNECTOR=true` のとき、`work` と `digest` は、澪 が受信箱に入れた項目（出どころ `muse`）も扱う。どれもモデルは使わない。

- `work`：GO 待ちの新しい項目を通知する（1 回だけ）。GO が出た項目は、GO を出した版の下書きを `go` の依頼として 澪 に渡し、後の回で返事を読んで「送信済み」か「送れなかった」にする（送れなかったときは通知）。差し戻しは `revise` の依頼として渡し、返事の下書きを次の版にする。`work` は 澪 を待たない。
- `digest`：前回のまとめより後に 澪 が入れた知らせを、「知っておくこと」に 1 行ずつ載せる。
- 「送信済み」は 澪 の報告で、SAYORI は実際に出たものを確かめていない（項目の記録にそう書く）。
- 設定が無いのに 澪 の項目に GO が出たときは、項目を「送れなかった」にして理由を書く。

## 頼んだ用件（Epic #52、設計：`docs/ask/DESIGN.md`）

- `work` は、受信箱で頼まれた用件のうち、runner を待っているもの（受け付けた・GO が出た・取り消しの依頼）を、1 回に 5 件まで扱う。用件 1 件につき Haiku を 1 回起動し、カレンダーの道具（一覧・作る・変える。消すのは GO の後と取り消しのときだけ）を使わせる。待っている用件が無い回は、モデルを使わない。
- 何をしたかは、モデルの返事ではなく、実際の道具の呼び出しの記録から組み立てる。呼んでいないのに「入れました」と返ったら「できなかった」にする。頼んでいない形の書き込み（招待、別のカレンダー、くり返し、3 回以上）があったら、取り消せるよう記録したうえで、結果に「カレンダーを確かめてください」と書く。
- GO の後と取り消しは、決まった操作を決まった引数で行わせ、実際の呼び出しと突き合わせる。決まった操作がすべて成功していれば実行済みとして記録し、違い（引数、余分な呼び出し）があれば「カレンダーを確かめてください」と書く。どれかが行われていなければ、できなかった。招待つきの予定や、戻せない項目が変わった操作の取り消しは、行わない。
- モデルを起動する前に、用件へ「始めた」印（`sayori-ask-started`）を残す。印が残ったまま次の回が来たら、もう一度は起動せず、「結果が分かりません。カレンダーを確かめてください」と届ける（同じ予定を二重に入れないため）。
- `ask-watch`（5 分ごと、モデルなし）は、5 分たっても結果の無い用件を、用件ごとに 1 回だけ通知する。
- 通知するのは「結果が無い」「聞いています」「GO 待ち」だけ（本人の決定）。
- 用件の文・結果の文は、ログに書かない。

### タスクと家計簿（設計：`docs/obsidian/DESIGN.md`）

- 設定 `SAYORI_VAULT_URL`・`SAYORI_VAULT_USER`・`SAYORI_VAULT_PASSWORD`（Vault の同期先の WebDAV。3 つとも要る）があるとき、`work` は、Haiku を起動する前に、同期先から開いているタスクの一覧（300 件まで）と家計簿のカテゴリを読んで、読み取りに渡す。設定が無い・繋がらないときは、タスク・家計簿の用件だけが「できなかった」になり、予定は今までどおり動く。
- モデルには、Vault の道具を渡さない。モデルは「したいこと」（`vault`：タスクを足す・期限を変える・終わりにする・支出・収入）を返すだけで、書くのは runner（`vault_ask.py`）。最初の書き込みの前に、すべての「したいこと」の番号・日付・金額・カテゴリを確かめ、1 つでも合わなければ何も書かない。1 回の用件で書くのは 2 件まで。書いた後で失敗したときは、書いた分を記録に残して（取り消せるように）、そう知らせる。
- 書き込みは、`vault_dav.py` を通す：新しいファイルは無いときだけ作り、更新は読んだ版と同じときだけ書く（重なったら読み直して 3 回まで）。書けるのは `02-Task/` と `01-MonthlyNote/` の `.md` だけ。ファイルの形は `vault_tasks.py`・`vault_ledger.py`（Obsidian のプラグインと同じ形）。
- 取り消しは、モデルを使わない。足したタスクは中身が入れたときのままのときだけ消し、変えた期限・完了は書いた値のままのときだけ戻し、家計簿は入れた行がそのままあるときだけ除く。変わっていたら、取り消さずに「Obsidian で直してください」と返す。
- 予定と、タスク・家計簿が 1 つの用件に混ざったら、Vault には書かず、分けて頼むよう返す。
- 開いているタスクの一覧のために、`~/.cache/sayori/vault-tasks.json` に、ファイルごとの版・題・期限・状態だけを覚える（本文は持たない）。消しても、次の回に読み直すだけ。
- 題・金額・ファイルの中身・資格情報は、ログに書かない。
