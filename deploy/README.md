# 配置

1 ホストの上で、Docker（compose）と systemd で動かす。

## 構成

| サービス | 内容 | 外から届くか |
|---|---|---|
| `inbox-web` | 受信箱の画面（Next.js）。`/api/*` を `inbox-api` に中継する | 届く（`SAYORI_WEB_BIND`:`SAYORI_WEB_PORT`） |
| `inbox-api` | 受信箱の保存と API | ホストの中だけ（`127.0.0.1`:`SAYORI_API_PORT`）。runner が繋ぐ |
| `ntfy` | スマホへの通知 | 届く（`SAYORI_NTFY_BIND`:`SAYORI_NTFY_PORT`） |

データは、ボリューム `sayori_inbox-data`（受信箱。SQLite のファイル 1 つ）と、`sayori_ntfy-data`・`sayori_ntfy-cache`（ntfy の利用者と、届ける前の通知）。

## 設定のファイルを作る（おすすめ）

`make-env.sh` が、合言葉を 2 つ聞いて、ハッシュ・鍵・トークンを作り、設定のファイルを丸ごと書く。

```sh
deploy/make-env.sh ./sayori.env <ブラウザで開くホストのアドレス> [ほかに開くアドレス...]
# 例（LAN と Tailnet の両方から開く）：deploy/make-env.sh ./sayori.env 10.0.0.5 100.64.0.5
```

聞かれるのは、受信箱の合言葉と、スマホの ntfy アプリに入れる合言葉（利用者 `phone`）。
下の「手順」の 1〜4 は、これで済む。

## 手順（手で作る場合）

```sh
cd deploy
cp sayori.env.example sayori.env && chmod 600 sayori.env

# 1. 合言葉のハッシュを作り、SAYORI_INBOX_PASSPHRASE_HASH に入れる（合言葉を 1 行入力する）
docker compose --env-file sayori.env run --rm --no-deps inbox-api python -m sayori_inbox.passphrase

# 2. 鍵を作り、SAYORI_INBOX_INTERNAL_TOKEN に入れる
openssl rand -base64 32

# 3. ブラウザで開くアドレスを SAYORI_INBOX_ALLOWED_ORIGINS に、
#    待ち受けるアドレスとポートを SAYORI_WEB_BIND・SAYORI_WEB_PORT に入れる

# 4. ntfy の利用者 2 人（runner・phone）のハッシュと、runner のトークンを作って入れる
#    （作り方は sayori.env.example の中。$ を含む値は一重引用符で囲む）

# 5. 起動して、確かめる
docker compose --env-file sayori.env up -d --build --wait
./smoke.sh sayori.env '<受信箱の合言葉>' '<ntfy の phone の合言葉>'

# 6. スマホの ntfy アプリに、サーバー（SAYORI_NTFY_BASE_URL）・利用者 phone・トピック sayori を足す
```

`smoke.sh` は、ログイン、Origin の確認、項目を作る側の鍵、画面から内部向けの API に届かないこと、
再起動の後もデータが残ること、ntfy の権限（runner は書くだけ、phone は読むだけ、認証なしは不可）を確かめる。
確認用の項目（題 `smoke`）が 1 件残り、ntfy に確認用の通知が 1 件届く。

## 稼働の確認（`/healthz` と `/health`）

- `/healthz`（inbox-api の中だけ）：生きているか。プロセスが応答すれば 200 と `{"status": "ok"}`。
  HEALTHCHECK・`depends_on: condition: service_healthy`・`up --wait` はこれを見る（まとめの遅れなどで起動を止めない）。
- `/health`：仕事ができるか。サービスの稼働の一覧からは、画面のポート（`http://<SAYORI_WEB_BIND>:<SAYORI_WEB_PORT>/health`）で見る。
  `inbox-web` が inbox-api の `/health` に中継する。ログインは要らない。外のサービスには問い合わせない。

| 状態 | `status` | HTTP |
|---|---|---|
| 仕事ができる | `ok` | 200 |
| 一部だめ | `degraded` | 200 |
| 仕事ができない | `failed` | 503 |

応答は `status`（checks の中でいちばん悪い値）と `checks` の 4 つだけ：

- `db`：DB を読み取り専用で読めるか（1 秒で時間切れ）。だめなら `failed`。
- `config`：合言葉のハッシュと内部の鍵があるか。無ければ `failed`。
- `digest`：最も新しいまとめが 15 時間以内か。古い・無いなら `degraded`。
- `queue`：runner を待つ項目（GO の後など）が 60 分を過ぎて残っていないか。残っていれば `degraded`。

## systemd で常時動かす

`sayori.service` は、リポジトリを `/opt/sayori`、設定を `/etc/sayori/sayori.env`（モード 0600）に置く前提の例。

```sh
sudo install -m 0644 sayori.service /etc/systemd/system/sayori.service
sudo systemctl daemon-reload
sudo systemctl enable --now sayori.service
```

## NixOS のホスト（caspar）

NixOS では、`/etc` と systemd を宣言的な設定が管理するので、`sayori.service` を手で置かない。
このリポジトリの flake の `nixosModules.sayori` を、ホストの設定から読む。

```nix
# flake の inputs
sayori = { url = "github:upiscium/SAYORI"; inputs.nixpkgs.follows = "nixpkgs"; };

# ホストの設定
imports = [ inputs.sayori.nixosModules.sayori ];
services.sayori = {
  enable = true;
  user = "<runner を動かす利用者>";   # Claude のログインと接続を持つ利用者
  openFirewall = true;                # 受信箱（3400）と ntfy（3401）を開ける
  runnerPath = [ pkgs.claude-code pkgs.gh ];  # まとめが使う道具（Claude の CLI と gh）
  selfDir = "/home/<利用者>/…/self";         # 返信の文体の資料（任意）
};
```

module が作るもの：compose を起動する `sayori.service`、まとめの timer（8:30・18:30）、見張りの timer（9:00・19:00）、
差し戻しと GO を処理する timer（1 分おき。待ちが無ければ何もしない）、
急ぎのメールを確かめる timer（平日 9〜19 時、30 分おき。`urgentCalendar` で変えられる）、
ファイアウォールの設定。秘密の値は `/etc/sayori/sayori.env`（root だけが読める。形は `sayori.env.example`）に人が入れる。
このファイルが無いうちは、どの service も動かない。

```sh
deploy/make-env.sh /tmp/sayori.env <ホストのアドレス> [ほかに開くアドレス...]
sudo install -d -m 0700 /etc/sayori
sudo install -m 0600 /tmp/sayori.env /etc/sayori/sayori.env && rm /tmp/sayori.env
sudo systemctl start sayori.service
systemctl list-timers 'sayori-*'
```

まとめは、runner を動かす利用者の Claude のログイン（Gmail の接続）と、`gh` のログインを使う。
個人に合わせた仕分けの基準は、その利用者の `~/.config/sayori/triage.md` に書く（任意）。

更新は、ホストの設定で `nix flake lock --update-input sayori` をして rebuild する。

## 返事を待っているセッションを集める

各ホストの Claude Code のセッションのうち、返事を待っているものを受信箱に出す（設計：`docs/waiting/DESIGN.md`）。ホストごとに 1 回ずつ行う。

1. 鍵を作る（`openssl rand -hex 32`）。SAYORI の `/etc/sayori/sayori.env` の `SAYORI_HOST_TOKENS` に `<ホストの名前>=<鍵>` を足し、同じ鍵を、そのホストの `/etc/sayori/report-token`（root だけが読める）に置く。
2. ホストの設定に `nixosModules.report` を入れて、rebuild する。

   ```nix
   imports = [ inputs.sayori.nixosModules.report ];
   services.sayori-report = {
     enable = true;
     user = "<Claude Code を使う利用者>";
     # SAYORI と同じホストなら http://127.0.0.1:3400/hosts/report。ほかのホストからは TLS の前段を通す。
     url = "https://<SAYORI 用のホスト名>/hosts/report";
     claude = "<claude の実行ファイルの場所>";
     exclude = [ "<作業役の作業場所>" "<MUSUBI のメインのフォルダ>" ];
   };
   ```

3. ほかのホストから送るときは、TLS の前段の SAYORI 用のホスト名で、`/hosts/report` だけを足して転送する（下の「澪 と繋ぐ」の 2 と同じ）。
4. SAYORI を起動し直すと、受信箱の上に「返事を待っているセッション」が出る。「まだ報告がありません」のままなら、そのホストで `systemctl status sayori-report` を見る。

受け口の場所を公開の設定に書きたくないときは、`url` の代わりに `urlFile = "/etc/sayori/report-url";` を使い、そのファイルに場所を 1 行で書く。

引き継ぎの現状ファイルも送るときは、`statesDir` を入れる（送るもの：`docs/waiting/DESIGN.md` 14 節）。先に SAYORI を新しい版にし、その後でホストを新しい版にする。入れた後の最初の朝のまとめで、そのホストの件が出るかを確かめる。

SAYORI を別の場所に移すときは、各ホストの `url`（か `urlFile` の中身）だけを変える。

## 澪（Muse）と繋ぐ（Muse Connector）

澪 が SAYORI と直接やりとりするための経路（設計：`docs/muse/DESIGN.md`）。繋ぐ前でも、Slack は ntfy だけの経路（`docs/slack/DESIGN.md`）で動く。次を 1 回ずつ行う。

1. **SAYORI に 澪 用のトークンを入れる。** `openssl rand -base64 32` で作り、環境ファイルに `SAYORI_MUSE_TOKEN=<値>` を足して、起動し直す（`/internal/*` の鍵と同じ値にはしない）。確かめる：

   ```sh
   # 401 が返る（鍵なし）。503 なら、トークンが読まれていない。
   curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Length: 0' http://127.0.0.1:3400/muse/jobs/take
   ```

2. **TLS の前段に、SAYORI 用のホスト名を足す。** そのホスト名の `/muse/` だけを、SAYORI のホストの受信箱のポート（既定 3400）に転送する。ほかのパスは転送しない（受信箱の画面を、この名前では出さない）。証明書は前段のものを使う。
3. **Tailnet で、澪 から前段に届くことを確かめる。** RITSU 用に許可した経路と同じ前段なら、追加は要らない。
4. **澪 の側に Connector を置く。** `connectors/custom.sayori/` を `~/workspace/custom-connectors/` に写し、`bin/client.py` の `BASE` に手順 2 のホスト名（`https://<名前>`）を書き、`platform_bearer()` を資格情報の仕組みに繋ぐ（`custom.ritsu` と同じ）。手順 1 のトークンを、そのホスト名の資格情報として登録する。
5. **澪 に確かめてもらう。** `client.py take` が `[]` を返すこと。トークンを変えると 401 になり、登録し直すと戻ること。
6. **runner を Connector の経路に切り替える。** 環境ファイルに `SAYORI_MUSE_CONNECTOR=true` を足す。次のまとめから、Slack の依頼は SAYORI が持ち、ntfy には「依頼があります」の合図だけが流れる。戻すときは、この行を消す。

トークンを入れ替えるとき：環境ファイルの値を変えて起動し直し、澪 の側で資格情報を登録し直す。

### まとめの Gmail を 澪 に頼む

設計：`docs/gmail-muse/DESIGN.md`。上の手順 6 まで済み、澪 の側の指示文が `gmail_triage` の依頼に答えられるようになってから行う。

1. 環境ファイルに `SAYORI_GMAIL_ACCOUNT=<読ませるアカウント>` と `SAYORI_GMAIL_VIA_MUSE_DIGEST=true` を足す。次のまとめから、Gmail の仕分けは `gmail_triage` の依頼として 澪 に渡る（仕分けの基準 `triage.md` も依頼に入る）。返信の下書きは、今までどおり Claude の CLI が作る。
2. Slack と Gmail の依頼は先に両方置かれ、合わせて 13 分まで答えを待つ。片方に答えが無くても、もう片方とほかの分は、まとめに載る。答えが無い・検索できなかった・形が違う分は、まとめの先頭に「読めませんでした」と出て、次のまとめが同じ範囲を見る。
3. `SAYORI_GMAIL_VIA_MUSE_DIGEST` が `true` なのに `SAYORI_GMAIL_ACCOUNT` が無い（または `SAYORI_MUSE_CONNECTOR=true` でない）ときは、澪 に頼まず Gmail の失敗になる。

戻すときは、`SAYORI_GMAIL_VIA_MUSE_DIGEST` の行を消す。

### 急ぎの確認の Gmail を 澪 に頼む

まとめを切り替えて様子を見た後に行う（docs/gmail-muse/DESIGN.md の 7）。

1. 環境ファイルに `SAYORI_GMAIL_VIA_MUSE_URGENT=true` を足す。次の急ぎの確認から、Gmail は `gmail_triage` の依頼として 澪 に渡る。
2. 見る範囲は、最後に成功した回の 10 分前と、最後のまとめが Gmail を集め終えた時刻の遅いほうから。最後に成功した時刻は、`urgent-failures.json` と同じディレクトリの `urgent-success.json` に残る。
3. 澪 の答えが無い・検索できなかった・形が違う回は、急ぎの確認の失敗として数え、2 回続けば受信箱の項目と通知で知らせる（1 日 1 回まで）。

戻すときは、`SAYORI_GMAIL_VIA_MUSE_URGENT` の行を消す。

## 注意

- 届く範囲は LAN と Tailnet だけにする。インターネットには公開しない。
- Docker が開けたポートは、ホストのファイアウォールの設定に関係なく、待ち受けるアドレス（`SAYORI_WEB_BIND`・`SAYORI_NTFY_BIND`）に届く相手すべてに開く。
- ログインの失敗の制限（5 回で 15 分）は、画面を通すと接続元がすべて同じになるので、全員まとめてかかる
  （本人の決定、2026-12-15）。
- 画面の中継先（`inbox-api`）は build のときに決まる。サービス名を変えたら、build し直す。
- データの控え：NixOS のモジュールでは、毎日 `/var/lib/sayori-backup` に取る（`services.sayori.backup`）。すぐ取りたいときは `systemctl start sayori-backup`。
  ほかのホストでは、`deploy/` で次を毎日動かす（控えの中にメールの文があるので、置き場所に気をつける）：
  `SAYORI_ENV_FILE=<env ファイル> python3 backup.py <控えのディレクトリ> -- docker compose --env-file <env ファイル> exec -T inbox-api python -m sayori_inbox.backup take`
  初めて入れたら、すぐに 1 回手で動かす（記録が無いと、見張りが「取れていません」と知らせる）。
  取れていないことを知らせるには、runner に `SAYORI_BACKUP_STATE=<控えのディレクトリ>/last-success.json` を渡す。
- 控えに戻す：`sayori-restore <控え>`（NixOS）か、`deploy/restore.sh <env ファイル> <控え>`。先に [`docs/backup/DESIGN.md`](../docs/backup/DESIGN.md) の 5 節を読む。
