# inbox-web

受信箱の画面（Next.js）。設計は [`docs/inbox/DESIGN.md`](../../docs/inbox/DESIGN.md)。

- ブラウザはこの画面だけに繋ぐ。`/api/*` は同一オリジンのまま `inbox-api` に中継する。
- 中継先は build のときの環境変数 `INBOX_API_URL`（既定 `http://inbox-api:8400`）で決まる。
- 文字は端末の書体を使い、外部から書体を取得しない。見た目の決まりは [`docs/screens/DESIGN.md`](../../docs/screens/DESIGN.md) 7 節。
- 背景の夜空は `public/sky.js`。自作サービスで同じファイルを使うので、ここだけを直さない。星の表は d3-celestial（BSD 3-Clause）のもので、`public/sky.LICENSE.txt` と、`sky.js` の先頭の出どころを消さない。その元の星表 XHIP の条件は確かめられていないので、商用に使う時は先に調べる。

```sh
nix develop --command just web-lint    # 検査
nix develop --command just web-build   # build（型の検査を含む）
nix develop --command just web-e2e     # 通し試験（PC とスマホの画面幅）
nix develop --command just web-dev     # 開発用に起動（inbox-api は 127.0.0.1:8400 を想定）
```

この版の Next.js は、以前の版と書き方が違う所がある。実装の前に `node_modules/next/dist/docs/` の該当する資料を読む（`AGENTS.md`）。
