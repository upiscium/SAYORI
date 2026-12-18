# connectors

澪（Muse）の側に置く Connector の原本。動かす場所は Muse の作業場所で、このリポジトリではない。ここには、アドレスやトークンなどの運用の値を置かない。

- `custom.sayori/`：澪 が SAYORI と直接やりとりするための Connector（設計：`docs/muse/DESIGN.md`、置き方：`deploy/README.md` の「澪（Muse）と繋ぐ」）。
- `tests/`：Connector の試験（`python3 -m unittest discover -s connectors/tests -t connectors`）。
