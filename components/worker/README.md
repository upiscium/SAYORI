# worker（作業役）

1 つの作業を、専用の worktree の中で Claude Agent SDK に行わせる。質問と、許可の要る操作で止まり、受信箱に答えが入ると続きから動く。設計は [`docs/worker/DESIGN.md`](../../docs/worker/DESIGN.md)。

```sh
nix develop --command just worker-check                         # 検査と試験
echo "依頼文" | sayori-worker dispatch <プロジェクト>            # 作業を始める（番号を返す）
sayori-worker tick                                              # 答えの入った作業を再開する（1 分ごとに動かす）
```

- `run` は内部用（`dispatch` と `tick` が起動する）。
- 終わった作業は、手元のブランチ `worker/<番号>` に commit する。push はしない（GO の後にプログラムが push する部分は、まだ無い）。worktree とブランチは消さない。
- 許可したコマンドも、サンドボックスの中で動く。通信、worktree の外と `.git` への書き込みは、許可しても失敗する。
- submodule のあるリポジトリは扱えない。作業場所の中に別の git リポジトリができていたら、commit せずに「できなかった」にする。
- 動いているはずの作業役が 15 分以上居なければ、`tick` が「できなかった」にする。起動役（`launcher`）が受け付けた後で失敗したときも、これで分かる。

## 設定

`~/.config/sayori/worker.toml`（`SAYORI_WORKER_CONFIG` で変えられる）。このフォルダは作業役から読めない。

```toml
model = "sonnet"
data = "~/.local/share/sayori-worker"   # 設定のフォルダの外に置く
deny_read = ["~/private"]               # 作業役に読ませない場所（SSH の鍵などは、書かなくても入っている）
# 作業役を起動するコマンドの前に付けるもの。{repo} は元のリポジトリ。
# テストの道具のほかに、サンドボックスの bwrap と socat が PATH に要る（SAYORI の devShell には入っている）。
launcher = ["systemd-run", "--user", "--collect", "--quiet", "nix", "develop", "{repo}", "--command"]

[inbox]
url = "http://127.0.0.1:8400"
token_file = "~/.config/sayori/inbox-token"

[projects.SAYORI]
repo = "~/src/SAYORI"
base = "main"
setup = ["cd components/inbox-api && uv sync --locked -q"]   # 作業役の起動の前に、外で 1 回だけ動く

[projects.SAYORI.tests]   # 許可なしで走らせてよいテスト
api = "cd components/inbox-api && exec uv run --no-sync pytest -q"
runner = "cd components/runner && exec python3 -m unittest discover -s tests -t ."
```
