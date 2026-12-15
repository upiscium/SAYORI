# 時刻での起動・届かなかったときの知らせ・通知の設計（Issue #3）

状態：提案。本人の承認で確定する。

## 1. 使用場面

Epic #1 の使用場面のうち、この Issue が受け持つ部分。

1. 8:30 と 18:30（日本時間）に、「まとめ」を作る処理が起動する。
2. 受信箱に項目が入ると、スマホに通知が届く。通知を押すと、その項目が開く。
3. 予定の時刻から 15 分たっても、その回のまとめが受信箱に無ければ、「まとめを作れませんでした」という知らせが受信箱に入り、通知が届く（AC-3）。
4. ホストが止まっていて予定の時刻を過ぎたときは、起動した後に、過ぎた回のうち最後の 1 回だけを取り戻す。

この Issue では、まとめの中身は作らない。#4 が入るまでは、「まとめ」の項目は中身が仮の 1 行で入る。

## 2. 本人の決定（2026-12-15）

- 時刻での起動は systemd の timer に任せる。HIBIKI のジョブ基盤は取り込まない。
- 稼働ホストは caspar（NixOS）。
- 通知は ntfy。SAYORI の compose の中に持つ。

## 3. HIBIKI を取り込まない理由

HIBIKI のジョブ基盤（`jobs.py`・`db.py`・`runner.py`、約 900 行）は、任意の予定の登録と、RITSU の監視に合わせて作られている。SAYORI に要るのは、決まった時刻に 1 つの処理を起動し、止まっていた間の分を 1 回だけ取り戻すことで、systemd の timer（`OnCalendar` と `Persistent=true`）がそのまま持っている。二重の実行も、systemd が同じ unit を重ねて起動しないので起きない。

## 4. 構成

```
components/
  runner/        Python（標準ライブラリだけ）。ホストの上で、systemd から起動される
deploy/
  compose.yaml   ntfy のサービスを足す。inbox-api をホストの中だけに出す（127.0.0.1）
nix/
  module.nix     NixOS の設定（compose の起動、timer、ポート）。flake の nixosModules.sayori
```

- **runner をコンテナに入れない理由**：#4 で Claude（Haiku・Sonnet）を、ホストにあるログインと接続（Gmail など）で呼ぶ。コンテナに入れると、そのログインを持ち込む必要がある。
- runner は、同じホストの `inbox-api`（`127.0.0.1`）を、内部向けの鍵つきで呼ぶ。データベースのファイルには触らない。
- runner は標準ライブラリだけで書く。ホストに入れる道具を Python だけにするため。

## 5. runner の命令

| 命令 | 動き |
|---|---|
| `sayori-run digest --slot morning\|evening` | その回の「まとめ」を作って受信箱に入れ、通知する。#3 では中身は仮 |
| `sayori-run watchdog --slot morning\|evening` | その回のまとめが受信箱にあるか確かめる。無ければ、知らせを入れて通知する |
| `sayori-run notify --item ID` | 項目 1 件の通知を送る（手での確認用） |

- 「その回」は、日本時間の日付と回で決める。まとめの `dedupe_key` は `digest:2026-12-15:morning`、作れなかった知らせは `digest-missed:2026-12-15:morning`。同じ回を 2 回起動しても、項目は 1 つ（`inbox-api` の `dedupe_key`）。
- 取り戻しで遅れて起動したときも、`--slot` と起動した日で回を決める。前日の分は作らない。
- `watchdog` は、まとめの有無を `GET /internal/items/by-key/{dedupe_key}` で確かめる（`inbox-api` に足す）。

## 6. 通知

- 項目を作った命令が、続けて ntfy に 1 件送る。題は項目の題、本文は種類（知らせ／GO 待ち）、押したときの行き先は `<受信箱のアドレス>/?item=<ID>`。
- 通知に、メールの中身や下書きは載せない（ntfy と端末の通知の履歴に残るため）。
- 同じ項目の通知は 1 回だけ。送ったことは、`inbox-api` の項目の記録（`events` の `notified`）に残す。記録があれば送らない。
- 送れなかったときは、命令を失敗で終える（systemd の記録に残る）。項目は受信箱に残っているので、次に開けば読める。

### 届かなかったとき（AC-3）の考え方

| 起きたこと | 結果 |
|---|---|
| まとめの処理が失敗した・時間切れ（10 分） | 15 分後の `watchdog` が、知らせを入れて通知する |
| `inbox-api` に繋がらない | `watchdog` は項目を作れないので、ntfy にだけ「受信箱に繋がりません」と送る |
| ntfy に繋がらない | 項目は受信箱に入る。通知は届かない（systemd の記録に失敗が残る） |
| ホスト全体が止まっている | 何も届かない。この Issue の範囲外（外から見張る役は置かない） |

## 7. ntfy

- compose に `ntfy` のサービスを足す。データ（利用者と購読）はボリュームに置く。
- 既定では誰も読み書きできない設定にする。利用者は 2 つ：runner 用（トピック `sayori` に書くだけ）と、本人のスマホ用（読むだけ）。
- runner は、書き込み用のトークンを設定から読む。
- スマホの ntfy アプリに、このサーバーとトピックを足す（本人の作業）。届く範囲は LAN と Tailnet。

## 8. caspar への配置（NixOS）

caspar では、`/etc` と systemd を dotnix が管理する。`deploy/sayori.service` を手で置かず、SAYORI の flake の `nixosModules.sayori` を dotnix から読む（KAGARI と同じ形）。

module が作るもの：

- compose を起動する service（リポジトリの中身は Nix の store から。設定は `/etc/sayori/sayori.env`、本人が値を入れる）
- timer 4 つ：まとめ（8:30、18:30）と、見張り（8:45、18:45）。どれも `Asia/Tokyo`、`Persistent=true`
- runner を動かす利用者（既定は本人の利用者。Claude のログインと接続を使うため）
- ファイアウォール：受信箱と ntfy のポートを LAN に開ける

`deploy/sayori.service` は、NixOS でないホスト向けの例として残す。

## 9. 設定（`/etc/sayori/sayori.env` に足すもの）

| 名前 | 内容 |
|---|---|
| `SAYORI_PUBLIC_URL` | 通知を押したときに開く、受信箱のアドレス |
| `SAYORI_NTFY_TOKEN` | runner が ntfy に書くためのトークン |
| `SAYORI_NTFY_PORT` | ntfy を待ち受けるポート |

## 10. 試験

- runner：標準ライブラリの `unittest` と、試験の中で立てる偽の HTTP サーバー（`inbox-api` 役と ntfy 役）。回の決め方（日付の境目）、二重の起動、通知が 1 回だけであること、6 節の表の各行。
- `inbox-api`：`by-key` の経路と、`notified` の記録。
- CI の `deploy-smoke`：compose に ntfy を足した状態で、runner の `digest` と `watchdog` を実際に走らせ、項目が入り、ntfy に 1 件ずつ届くことを確かめる。
- caspar での確認（本人と一緒に行う）：timer が予定の時刻に起動し、スマホに通知が届き、押すと項目が開く。

## 11. 実装の分け方

| 順 | 内容 | 担当 |
|---|---|---|
| A | `inbox-api`：`by-key` の経路、`notified` の記録 | KAGARI |
| B | runner：設定、`inbox-api` と ntfy の呼び出し、`digest`（仮の中身）・`watchdog`・`notify` | KAGARI |
| C | compose に ntfy を足す、`inbox-api` をホストの中だけに出す、`deploy-smoke` の拡張 | 直接 |
| D | NixOS の module と、dotnix への組み込み | 直接（rebuild と秘密の値の入力は本人） |
| E | caspar での確認 | 本人と一緒に |

## 12. 本人に確かめたい点

1. **見張りの時刻**を、予定の 15 分後としてよいか。
2. **runner を動かす利用者**を、本人の利用者（`upiscium`）としてよいか。Claude のログインと Gmail などの接続をそのまま使える。別の専用の利用者にすると、その利用者で Claude にログインし直す必要がある。
3. **ポート**：受信箱を 3400、ntfy を 3401 とし、caspar の LAN 側で開けてよいか。
