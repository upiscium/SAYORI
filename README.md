# SAYORI（佐頼）

頼れる秘書。本人の代わりに確認・仕分け・下書きを進め、GO だけで出せる状態にする。

## 目的

1. 確認のためにアプリを開いて回る作業をなくし、まとめて届ける。
2. 本人の判断が無くても進められる作業は進め、GO だけで出せる状態にする。
3. 文章・資料を代わりに作る。
4. 共有の前の確認を代わりに行う。

## 運用方針

- モノレポ風にして、各機能を `components/` の下にコンポーネントとして入れる。
- 別リポジトリのサービスと接続する構成は、基本的に取らない。必要な機能は取り込む。
- 稼働は 1 ホスト上。Docker と systemd を前提にする。
- 設計は「どこに何が届き、何ができるか」（使用場面）から始め、それを受入基準にする。

## 構成

| パス | 内容 |
|---|---|
| `components/inbox-api/` | 受信箱の保存と API（Python） |
| `components/inbox-web/` | 受信箱の画面（Next.js） |
| `components/runner/` | 時刻で起動する処理（まとめ・見張り・通知）。設計は `docs/runner/DESIGN.md`。Slack は 澪（Muse）に読ませる（`docs/slack/DESIGN.md`） |
| `components/report/` | 返事を待っている Claude Code のセッションを、各ホストから知らせる小さなプログラム（`docs/waiting/DESIGN.md`） |
| `components/previous-version/` | 新しい版で開いたデータで、前の版の API と runner が動くかの試験。CI で動く（`docs/self-change/DESIGN.md` 7.3 節） |
| `nix/` | NixOS のホストで動かす設定（`nixosModules.sayori`、`nixosModules.report`） |
| `deploy/` | compose と systemd の定義、配置の手順（[`deploy/README.md`](deploy/README.md)） |
| `docs/` | 設計文書 |

現在の作業は Epic #1「朝夕のまとめと受信箱」。
