# main を更新できるのを本人だけにする（S-3 の手順書）

[`DESIGN.md`](DESIGN.md) 6 節の守り 2 を、GitHub に入れる手順。**設定を変えるのは本人だけ。** 先に試験用のリポジトリで確かめ、下の表が全部そのとおりになってから SAYORI に入れる。

## 入れると変わること

- 作業用のアカウントは、CI が通っていても main に merge できない。KAGARI がこのアカウントを使っていれば、KAGARI からの merge も止まる。
- 誰も（本人も）、CI の落ちた PR を merge できない。main への直接の push、force push、main の削除もできない。
- 本人の merge は「例外を使う」形になる。画面で 1 回余分に押すことがある。

**変わらないこと**：本人のサインインを使える Claude は、これを入れても止まらない。止めるには S-4（場所を分ける）が要る。

## 使うもの

[`main-ruleset.sh`](main-ruleset.sh)。`gh` と `jq` が要る。`print` と `show` は何も変えない。`on` は、「入れる」と打つまで何も変えない。`off` は、このスクリプトが作った 2 つだけを消す。

| ruleset | 決まり | 例外 |
|---|---|---|
| `main: only the owner updates` | main の更新を禁止 | リポジトリの管理者（PR のときだけ） |
| `main: pull request and CI` | PR と CI を必須、force push と削除を禁止 | なし |

## 1. 試験用のリポジトリで確かめる

1. 公開のリポジトリを 1 つ作る（例：`ruleset-test`、README 付き）。公開にするのは、SAYORI と同じ条件にするため。
2. `.github/workflows/ci.yml` を、main に置く：

   ```yaml
   name: ci
   on: { pull_request: { } }
   jobs:
     test:
       runs-on: ubuntu-latest
       steps:
         - uses: actions/checkout@v4
         - run: test ! -e broken
   ```

3. 作業用のアカウントを、書き込みの権限で招き、招待を受ける。
4. 入れる：`CHECKS=test docs/self-change/main-ruleset.sh on <本人>/ruleset-test`
5. GitHub の画面の Settings → Rules → Rulesets で、1 つ目の例外が「Repository admin」「For pull requests only」になっていることを見る。違っていたら、そこで止める（スクリプトの番号 5 が違う）。
6. PR を 2 つ作る。A は README を直すだけ。B は `broken` という空のファイルを足す（CI が落ちる）。
7. 次の表を、上から順に試す。

| | 誰が | すること | こうなればよい | 結果 |
|---|---|---|---|---|
| 1 | 作業用のアカウント（別のブラウザか、シークレットの窓） | CI の通った A を merge する | できない | |
| 2 | 作業用のアカウント | A に承認を付けてから、もう一度 merge する | できない | |
| 3 | 本人（パソコンの画面） | CI の落ちた B を merge する | できない（例外の印を付けても） | |
| 4 | 本人 | README を main に直接 push する | できない | |
| 5 | 本人（スマホのアプリ） | A を merge する | できれば、何回押したかを書く。できなければ、スマホのブラウザで試す | |
| 6 | 本人（`gh`） | もう 1 つ PR を作り、CI の後に `gh pr merge <番号> --squash` | できるか、`--admin` が要るかを書く | |

**1〜4 のどれかが違ったら、SAYORI には入れない。** 5 か 6 ができないときは、普段の merge のしかたが変わるので、入れるかを決め直す。

8. 終わったら、試験用のリポジトリを消す。

## 2. SAYORI に入れる

入れる前に見ること：

- 開いている PR の CI が、最後まで動いている。
- CI の名前が、スクリプトの `CHECKS` の既定と同じ。違う名前が 1 つでもあると、**どの PR も merge できなくなる**。S-1 の `previous-version` が main に入っていれば、足す：`CHECKS="inbox-api runner worker inbox-web inbox-e2e deploy-smoke previous-version"`。
- KAGARI が、本人のサインインで merge していない。使っていれば、KAGARI には効かない。KAGARI のブランチの PR も、これまでの merge は本人のアカウントで記録されているので、記録だけでは分からない。

入れる：

```bash
docs/self-change/main-ruleset.sh on upiscium/SAYORI
docs/self-change/main-ruleset.sh show upiscium/SAYORI
```

その後、次の PR を 1 つ、本人が普段どおりに merge できることを見る。

## 戻す

```bash
docs/self-change/main-ruleset.sh off upiscium/SAYORI
```

画面からは、Settings → Rules → Rulesets で、上の 2 つを Disabled にする。

## 後で気をつけること

- `.github/workflows/ci.yml` の仕事の名前を変える・消すときは、先に ruleset の名前を直す。直さないと、来ない結果を待ち続けて merge できない。
- ホストの設定のリポジトリにも同じ守りを付ける（DESIGN.md 12 節の 2）。CI の名前と既定の merge のしかたが違うので、SAYORI で様子を見てから、別に行う。

## 確かめていないこと

- 1 の表の全部。公式の文書と API の定義で形を確かめただけで、GitHub には一度も送っていない。
- 例外の番号 5 が「リポジトリの管理者」であること（API の定義に番号の一覧が無い。手順の 5 で見る）。
