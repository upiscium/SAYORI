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

## 注意

- 届く範囲は LAN と Tailnet だけにする。インターネットには公開しない。
- Docker が開けたポートは、ホストのファイアウォールの設定に関係なく、待ち受けるアドレス（`SAYORI_WEB_BIND`・`SAYORI_NTFY_BIND`）に届く相手すべてに開く。
- ログインの失敗の制限（5 回で 15 分）は、画面を通すと接続元がすべて同じになるので、全員まとめてかかる
  （本人の決定、2026-12-15）。
- 画面の中継先（`inbox-api`）は build のときに決まる。サービス名を変えたら、build し直す。
- データの控え：`docker run --rm -v sayori_inbox-data:/data -v "$PWD":/out busybox cp /data/inbox.sqlite3 /out/`
  （書き込みの少ない時間に行う）。
