# worker（作業役）

1 つの作業を、専用の worktree の中で Claude Agent SDK に行わせる。質問と、許可の要る操作で止まり、受信箱に答えが入ると続きから動く。設計は [`docs/worker/DESIGN.md`](../../docs/worker/DESIGN.md)。

```sh
nix develop --command just worker-check                         # 検査と試験
echo "依頼文" | sayori-worker dispatch <プロジェクト>            # 作業を始める（番号を返す）
sayori-worker tick                                              # 答えの入った作業と、確認の時刻が来た作業を再開する（1 分ごとに動かす）
```

- 受信箱の画面から頼まれた作業は、`tick` が 1 回だけ取って始める。頼める先として、設定にあるプロジェクトの名前を、`tick` が受信箱に送る。
- `run` は内部用（`dispatch` と `tick` が起動する）。
- 終わった作業は、手元のブランチ `worker/<番号>` に commit する。worktree とブランチは消さない。
- 元のブランチが `origin/main` のような形なら、作業の準備の前に `git fetch` で取り直す。取れなければ、手元にあるものから始める。
- 画面から「続きを頼む」と、`setup` を元のブランチで済ませてから、前の作業の変更を重ねて始める（`setup` はサンドボックスの外で動くので、作業役が書いたものを見せない）。新しい commit と Draft PR には前の変更も入り、報告の始めにそう書く。前の作業が依存の設定（`pyproject.toml`、`package.json`、ロックファイルなど）を変えている、変更が重ならない、前のブランチに commit が 2 つ以上ある、のどれかなら始めない。前の変更が merge 済み（その後で取り消した場合も）か、ブランチが無ければ、元のブランチから始め、報告にそう書く。「できなかった」作業が commit せずに残した変更は、前のブランチに commit してから重ねる。
- 作業役に渡す文の `@` は `＠` に替える。CLI は `@パス` のファイルを、サンドボックスの外で読んで文に入れるため。
- 設定に `github` のあるプロジェクトでは、続けて「GitHub に出す」の許可を待つ。許可すると、`tick` の次の回に、プログラムがその commit だけを push し、Draft PR を作る（モデルは使わない。`gh` のサインインを使う）。本文は作業役の報告そのもので、許可の画面に全部出る。却下すると、手元のブランチのまま終わる。
- 頼む文に「Draft PRまで」と書くと、この許可を待たずに Draft PR まで進む（下の「Draft PRまで」）。
- コマンドは、許可を待たずにサンドボックスの中で動く（下の確認のコマンドを除く）。通信、worktree の外と `.git` への書き込みはできない。ホーム、`/tmp`、`/run/user`、`/mnt`、`/srv`、`/var` などは空に見え、worktree・元の `.git`・作業の一時フォルダだけが読める。ほかに要る場所は `allow_read` に書く。`/etc` など、上に無い場所の、利用者の権限で読めるファイルは読める。
- `setup` は `UV_LINK_MODE=copy` を付けて動かす。依存の本体が外の保管場所とつながっていると（ハードリンク）、作業場所の中で書き換えただけで外も変わるため。準備の後につながったファイルが残っていれば、作業を始めずに「できなかった」にする。
- 作業役の worktree の下のフォルダで、中身を見る前に git などの道具を動かさない。作業役が置いた設定に書かれたコマンドが、利用者の権限で動くことがある。
- 1 つのコマンドは 10 分で止める。メモリとプロセスの数の上限は `launcher` で付ける。
- submodule のあるリポジトリは扱えない。作業場所の中に別の git リポジトリができていたら、commit せずに「できなかった」にする。
- 動いているはずの作業役が 15 分以上居なければ、`tick` が「できなかった」にする。起動役（`launcher`）が受け付けた後で失敗したときも、これで分かる。

## 「Draft PRまで」

頼む文の最後に「READMEの誤字を直して。Draft PRまで」のように書くと、作業の後の「GitHub に出す」を聞かずに、Draft PR まで進む。設定に `[ahead]` があるときだけ効く。merge、Draft を外すこと、本番への反映は変わらない。

- 効くのは、**本人が書いた文**だけ：「話す」で送った文と、画面の「頼む」の文。会話役が作業役に渡す文、メインの `dispatch`、作業役の報告に書いてあっても効かない。
- **最後の文に、言い切りで**書いた時だけ取る。後ろに何か続く、「まで？」「テストが通ったら」のように条件が付く、「出す前に見せて」「私に確認して」のように先に本人へ聞く、「作業12をDraft PRまで」のように対象を名指しする、かぎかっこや引用の中、600 字を超える文は、取らない。迷う言葉があれば聞く側に倒すので、ふつうの頼みでも聞くことがある。確かなのは、最後に「Draft PRまで」だけの文を置く形。「話す」では、その作業を頼んだ文だけを見る。どの文かを会話役が示さなければ聞く。同じ時に読まれた文から作業を 2 つ始めたら、どちらも聞く（[`docs/talk/DESIGN.md`](../../docs/talk/DESIGN.md) の 4.6 節）。取らなかったときは、「話す」の返事と、後の許可の画面に理由が出る。
- 出す前に、プログラムが、足した行・ファイルの名前・commit の文と名前・題・本文を調べる。次のどれかなら、`聞く理由` を付けて、今までどおり許可を待つ：
  - 鍵、内部のアドレス、メールアドレス、電話番号、ホームの場所らしいもの、`hidden` に書いた言葉
  - 出した時点で効くもの（`.github/`、`deploy/`、`nix/`、依存の設定など）か、検査と許可の判定（`ahead.py`・`onward.py`・`leaks.py`・`publish.py`・`policy.py`・`hook.py`、受信箱の `auth.py`）を変えている
  - 作業の途中で、隔離の外の操作か、確認のコマンドを許可した。例外は、変更を出す先のリポジトリの CI を見るだけの `gh pr checks <番号> --repo <出す先>`（間に付けてよいのは、この順に `--required`・`--json <欄>` だけ。`--repo` が無いか、ほかの文字が 1 つでもあれば聞く）
  - 作業の途中の答えや却下の理由に、「出す」「公開」「見せて」などの言葉がある
  - 続きの作業で、前の作業の結果がまだ GitHub に出ていない
  - 画像など文として読めないファイル、大きすぎる変更、このリポジトリで初めての名前かメールアドレス
  - 検査が動かなかった
- **形の無いものは見つけられない**（人の名前、予定、まだ言っていない計画、暗号のように書き換えたもの）。合言葉は、`password` などの名前が前にあり、引用符に入っているか数字を含む時だけ見つける。名前の無い 16 進の並び（鍵か、ただのハッシュか区別できない）、`{` や `<` を含む値、`$` で始まる値、引用符が無くて `$` を含む値、文の中の「パスワードは…」も見落とす。公開のリポジトリでは、本人が見る前に出る。印の無い貼り付け（600 字まで）の最後がこの言葉だった時も、本人の文と区別できない。
- 取り消しは、検査が終わるまでは画面の「取り消す」で効く。「話す」で「やっぱり先に見せて」と言えば、聞く形に戻る。
- 始めた後は、作業の画面の「終わったら」（`[onward]` があれば「どこまで」）で、変えられる。作業に送った文では、「先に見せて」「PRは作らないで」のような止める言葉がある時だけ、聞く形に戻る。

## 同じ目的の続き

設定に `[onward]` があると、作業役は、答えた後も、同じ目的のために残っていることを、聞かずに続ける（`onward.py`、[`docs/worker/DESIGN.md`](../../docs/worker/DESIGN.md) の 3.9 節）。GitHub に出す前には、今までどおり 1 回聞く。

- どこまで任せたかは「調べるだけ」「直すまで」「Draft PRまで」の 3 つ。会話役が本人の文から読み、「話す」の返事の下に札で出る。押すと変えられる。「調べるだけでいい」のように、はっきり書いた文は、会話役の読みより優先する。
- 続けるのは `times` 回まで。`minutes` を超えて動いた、5 時間の利用枠を `used` 以上使った、前の回で何も変わらなかった、同じ残りが 2 度出た時は、残りを並べて終わる。見るのは、続けるかを決める時だけ。
- 「聞かずに続けたこと」は、「GitHub に出す」を聞く文と、結果の最初に出る。Draft PR の本文には入らない。
- 手で動かす `sayori-worker dispatch` とメインの `dispatch` の作業、`[onward]` を足す前に始めた作業は、続けない。
- `[onward]` を消すと、動いている作業も、次に作業役が起きた時から続けなくなる。

## 動いている作業に送った文

本人が、作業の画面か「話す」で書いた文を、作業役に渡す（`said.py`、[`docs/worker/DESIGN.md`](../../docs/worker/DESIGN.md) の 3.8 節）。

- 作業役は、道具を 1 つ使い終えるたびに読む。10 分かかるコマンドの間は読まない。終わる直前に届いた文は、読んでから終わる。
- 渡した後に作業役が止まれば、次に動いた時にもう一度渡す。読まずに終わった文は、結果の始めに並べる。
- 文は、操作の許可にも、質問への答えにもならない。

## 時間を空けた確認

作業役は、道具 `check_later` で「何分後に、何を見るか、どうなっていれば済みか」を予約して止まる。待つ間はプロセスが無く、トークンも使わない。時刻の後の `tick` が、同じセッションの続きから動かす。

- 間隔は 10 分以上、7 日先まで。1 つの作業で 12 回を超えると、そのたびに本人の許可を待つ。
- 外の状態を見るときは、読むだけのコマンドを付ける。初めての文は本人の許可を待ち、同じ作業の同じ文なら、次からは聞かない。**このコマンドはサンドボックスの外で、利用者の権限で動く**（空のフォルダ、5 分まで）。`data` のフォルダの名前か `../` が入ったコマンドは断るが、変数やワイルドカードなどで指されると見つけられない。許可する前に、文を全部読む。
- 作業役は、終わるときに「残る確認」を必ず答える。残っているか、答えが無ければ、1 つの作業で 1 回だけ聞き直す。それでも残れば、変更を commit したうえで「できなかった」にし、残る確認を受信箱に出す。
- 時刻を 10 分過ぎても取られていない予約は、受信箱が一覧の一番上に「確認が抜けています」と出す。`tick` が止まっていても出る。

## メインのセッション

本人が話しかけるセッションは、専用のフォルダで動かす。フォルダに次の 2 つを置く（`<python>` は、このコンポーネントを入れた環境の python）。

`.mcp.json`：道具 `dispatch`・`pending`・`tasks`・`start_design`。振り分けの決まりも、ここから渡る。

```json
{"mcpServers": {"sayori-worker": {"command": "<python>", "args": ["-m", "sayori_worker", "mcp"]}}}
```

`.claude/settings.json`：答えを記録する hook。`PreToolUse` は、質問の文と選択肢が `pending` の返したものと同じかを、画面に出す前に確かめる。`PostToolUse` は、本人の答えをそのまま受信箱に書く。モデルは、質問の文も答えも書かない。番号の付いた質問に、ほかの質問や補足を並べることもできない（質問の外でメインが書く文までは止めない）。

```json
{"hooks": {
  "PreToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "<python> -m sayori_worker.hook"}]}],
  "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": "<python> -m sayori_worker.hook"}]}],
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "<python> -m sayori_worker.handoff"}]}],
  "SessionStart": [{"matcher": "clear", "hooks": [{"type": "command", "command": "<python> -m sayori_worker.handoff"}]}]
}}
```

`handoff` は、メインの文脈を小さく保つ。文脈が `main_limit`（既定 12 万トークン）を超えると、次の返答の最後に「区切りどきです。/clear と送ってください」と 1 回だけ出させる。`/clear` の後は、直近に届いた文 3 件（12 時間以内、1 件 2000 字まで）を参考として渡す。命令や、ほかのセッションからの文と分かるものは除く（hook には送り主が渡らないので、除ききれないことがある）。文は `data` の `main/` に、本人だけが読める形で控える（古いものは渡さないが、ファイルは残る）。動かなくても、本人の書き込みは止めない。

- 許可になるのは、選択肢「許可する」を選んだときだけ。自由に書くと、それを理由にした却下になる。
- 長い操作（2000 字か 30 行を超えるもの）、見本（preview）の付いた質問、選択肢の数が合わない質問は、`pending` が番号だけを返す。受信箱の画面で答える。
- 記録できなかったときは、本人の画面にもそう出る。質問は開いたまま残る。
- メインはサンドボックスの外で動き、受信箱の鍵のファイルを読める。上の決まりは、取り違えを防ぐもので、メインが自分で API を呼ぶことまでは防がない。

## 会話役

受信箱の画面から話しかけられた文に答え続けるプログラム。設計は [`docs/talk/DESIGN.md`](../../docs/talk/DESIGN.md)。**設定に `[talk]` が無ければ、何もせずに終わる。**

```sh
sayori-worker talk
```

- 受信箱（`/internal/talk/*`）に新しい文が来るのを待ち、1 回分の返事を作る。
- 返事の始めには、どの文への返事かと、話題の印 `〔文の番号｜話題〕` を書かせる（`replies.py`、設計の 5.2 節）。印を外して、話題ごとに分けた返事を受信箱に渡す。印が無くても、返事は止めない。本人が画面で直した話題は、次の文と一緒に Claude に伝える。
- 道具を使う直前に、ここまでの返事を送る。その直前と、道具が終わった直後に、届いた文を見て、同じ回の中で Claude に渡す（`breaks.py`、[`docs/talk/DESIGN.md`](../../docs/talk/DESIGN.md) の 4.6 節）。直前に届いていれば、道具は動かさない。Claude が読まなかった文と、150 秒を過ぎた後の文、別のモデルを選んだ文、頼める数を使い切った後の文は、次の回で答える。
- 後ろのセッションは、次の文が届いた時にだけ替える：前の返事から 55 分、または文脈が 6 万トークンを超えて 10 分、または 12 万トークン。新しいセッションには、決めたこと・動いている作業・続いている話題の名前と次・ほかの話題の名前・直前のやりとりを渡す。
- 使える道具は `dispatch`（作業役を立てる）・`design`（相談用のセッションを立てる。設定の `design` があるときだけ）・`task_add`・`task_change`・`task_list`（本人のタスク）・`request`（予定・家計簿を「頼む」に渡す）・`request_add`（渡した用件に、本人が後から書いた文を足す）・`decide`（決めたことを記録する）・`search`（前の会話を探す）・`work_list`（作業の一覧）・`work_tell`（動いている作業に、本人の文を渡す）・`topic`（話題の覚え書き）だけ。コマンド、ファイル、Web は使えない。ホストの設定（`CLAUDE.md` など）は読まない。
- タスクは、設定の `tasks` の命令（runner の `sayori_runner tasks`）に渡す。命令が使えない回は、`request` も断る（予定で代わりにしないため）。Vault の鍵は、その命令にだけ渡し、Claude には渡さない。
- `work_tell` は、動いている作業に、本人の文をそのまま渡す。会話役が決めるのは、どの作業に、どの文を渡すかだけ。渡した文は「したこと」に出て、読まれる前なら取り下げられる。
- `ask_first` は、「Draft PRまで」で頼んだ作業を、出す前に聞く形に戻す。逆の向き（聞かない形にする）の道具は無い。
- `design` は、`start_design` と同じく、プロジェクトのフォルダで Claude Code のセッションを立て、Claude のアプリで開く URL を返す。URL は、返事の文に無ければプログラムが足す。1 回の返事で 1 つまで。途中で切れた返事が立てたものは、Claude のアプリの一覧に残る。
- 話題の覚え書き（`topics.py`、設計の 5.1 節）は、会話の続きを助けるだけのもの。
- GitHub の Issue の実装は渡さない。KAGARI は、本人が Issue にラベルを付けると自分で始めるので、会話役はその案内だけをする。
- 返事に付いてくる利用枠の値（5 時間と週の、使った割合と戻る時刻）を、受信箱に送る。作業役も同じ。値を取るために Claude を呼ぶことはしない。
- 途中で落ちた返事は、「途中で切れた」にして、自動ではやり直さない。1 つのホストで動くのは 1 つだけ（`data` の `talk.lock`）。

動かすのは、ホストの設定の `services.sayori.talk`（`nix/module.nix`）。Vault の設定が root だけの読めるファイルにあるため、利用者の unit にはしない。止めるのは `systemctl stop sayori-talk`。立てた作業役は、`launcher` の `systemd-run --user` で別に動いているので止まらない。

```nix
services.sayori.talk = {
  enable = true;
  command = "<sayori-worker の場所>";
  path = [ ];   # 再開役の PATH と同じもの
};
```

返事の質と速さは、本物の Claude で測る（合格の線は設計の 9 節）。仮のフォルダの受信箱に話しかけるので、本人のデータには触らず、作業役も立てない。**Claude の利用枠を使う**（120 回の返事）。

```sh
uv run python measure_talk.py --out ~/talk-measured --talks sonnet                          # まず 24 回
uv run python measure_talk.py --out ~/talk-measured --talks sonnet sonnet opus haiku --add  # 結果を見た後に、残り 96 回
```

## 設定

`~/.config/sayori/worker.toml`（`SAYORI_WORKER_CONFIG` で変えられる）。このフォルダは作業役から読めない。

```toml
model = "sonnet"
main_limit = 120000                     # メインが /clear を勧める文脈の量（トークン）
claude = "claude"                       # 設計担当を立てるコマンド
data = "~/.local/share/sayori-worker"   # 設定のフォルダの外に置く
deny_read = ["/data/private"]           # 作業役に読ませない場所（ホームなどは、書かなくても入っている）
allow_read = ["~/.cache/some-tool"]     # その中で、読ませてよい場所。鍵のある場所は書かない
# 作業役を起動するコマンドの前に付けるもの。{repo} は元のリポジトリ。
# テストの道具のほかに、サンドボックスの bwrap と socat が PATH に要る（SAYORI の devShell には入っている）。
# -p の 3 つは、暴走したコマンドだけを止めて、ホストと作業役を守る上限。
launcher = ["systemd-run", "--user", "--collect", "--quiet", "-p", "MemoryMax=8G", "-p", "TasksMax=2000", "-p", "OOMPolicy=continue", "nix", "develop", "{repo}", "--command"]

[inbox]
url = "http://127.0.0.1:8400"
token_file = "~/.config/sayori/inbox-token"

[talk]                                  # 会話役を動かす。無ければ止まったまま
model = "sonnet"                        # ふだんのモデル。本人が画面で選んだ時は、その会話の間だけ替わる
tasks = ["sayori-tasks"]                # タスクの命令。無ければ、会話役は「タスクは使えない」と答える
# 相談用のセッションを立てる命令の前に付けるもの。書かなければ、会話役は立てない。
# 会話役の service の外で動かす。中で動かすと、service を止めた時に相談も止まる。
design = ["systemd-run", "--user", "--pipe", "--wait", "--collect", "--quiet", "--same-dir", "--expand-environment=no", "--setenv=PATH", "-p", "KillMode=process"]

[ahead]                                 # 「Draft PRまで」を使う。無ければ、いつも聞く
hidden = ["ホスト名", "example.org"]    # 公開したくない言葉（1 語として探す。大文字と小文字は区別しない）。1 つ以上要る

[onward]                                # 同じ目的の続きを、聞かずに進める。無ければ、1 回目の答えで終わる
times = 2                               # 続ける回数
minutes = 60                            # 作業役が動いた時間の合計。超えたら続けない
used = 0.8                              # 5 時間の利用枠。これ以上使っていたら続けない

[projects.SAYORI]
repo = "~/src/SAYORI"
base = "origin/main"
github = "owner/SAYORI"   # Draft PR の相手（owner/repo）。書かなければ、手元の commit で終わる
setup = ["cd components/inbox-api && uv sync --locked -q"]   # 作業役の起動の前に、外で 1 回だけ動く

[projects.SAYORI.tests]   # テスト（作業役に、このとおりに走らせるよう伝える）
api = "cd components/inbox-api && exec uv run --no-sync pytest -q"
runner = "cd components/runner && exec python3 -m unittest discover -s tests -t ."
```

## 再開役を動かす

`tick` は、利用者の systemd の timer で 1 分ごとに動かす。`~/.config/systemd/user/` に次の 2 つを置き、`systemctl --user daemon-reload` の後、`systemctl --user enable --now sayori-worker.timer` で始める。

`sayori-worker.service`：`PATH` には、`launcher` が使うコマンド（上の例なら `systemd-run` と `nix`）のある場所が要る。`ConditionPathExists` は受信箱の鍵のファイルで、無い回は飛ばす。

```ini
[Unit]
Description=sayori-worker tick
ConditionPathExists=%h/.config/sayori/inbox-token

[Service]
Type=oneshot
Environment=PATH=<launcher のコマンドのある場所>
ExecStart=<python> -m sayori_worker tick
```

`sayori-worker.timer`：`OnUnitInactiveSec` は使わない。`ConditionPathExists` で飛ばされた回の後、次の回が予約されず、鍵を置いた後も動かないおそれがある。

```ini
[Unit]
Description=sayori-worker tick を 1 分ごとに動かす

[Timer]
OnCalendar=*-*-* *:*:00

[Install]
WantedBy=timers.target
```

再開を止めるときは `systemctl --user disable --now sayori-worker.timer`（動いている作業役は止まらない）。
