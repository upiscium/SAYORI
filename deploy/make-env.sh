#!/bin/sh
# 設定のファイル（sayori.env）を、合言葉を聞いて丸ごと作る。
#
# 使い方：deploy/make-env.sh <出力先> <ブラウザで開くホストのアドレス> [ほかに開くアドレス...]
#   例：deploy/make-env.sh ./sayori.env 10.0.0.5 100.64.0.5
# GitHub の持ち主（自分の利用者名）は、環境変数 SAYORI_GITHUB_OWNER で渡す。無ければ gh のログインから得る。
#
# 聞くもの：受信箱の合言葉、スマホの ntfy アプリに入れる合言葉（利用者 phone）。
# 作るもの：それぞれのハッシュ、項目を作る側の鍵、ntfy の runner のトークン。
# 要るもの：python3 と docker（ntfy のハッシュとトークンを作るのに使う）。
set -eu

[ $# -ge 2 ] || { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
out=$1
host=$2
shift 2
dir=$(cd "$(dirname "$0")" && pwd)
ntfy_image=$(sed -n 's/^ *image: *\(binwiederhier\/ntfy:[^ ]*\).*/\1/p' "$dir/compose.yaml")
web_port=${SAYORI_WEB_PORT:-3400}
ntfy_port=${SAYORI_NTFY_PORT:-3401}
github_owner=${SAYORI_GITHUB_OWNER:-$(gh api user --jq .login 2>/dev/null || true)}
[ -n "$github_owner" ] || { echo "GitHub の持ち主が分かりません（SAYORI_GITHUB_OWNER を渡すか、gh にログインしてください）" >&2; exit 1; }

[ -e "$out" ] && { echo "すでにあります：$out（上書きしません）" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 が要ります" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "docker に繋がりません（sudo で実行するか、DOCKER_HOST を確かめてください）" >&2; exit 1; }

ask() {
  # 画面に出さずに 2 回聞き、同じなら標準出力に返す。
  # （端末でないとき＝試験などで標準入力から渡すときは、そのまま読む。）
  if [ -t 0 ]; then stty -echo; trap 'stty echo' EXIT INT TERM; fi
  printf '%s：' "$1" >&2; IFS= read -r first; printf '\n' >&2
  printf '%s（もう一度）：' "$1" >&2; IFS= read -r second; printf '\n' >&2
  if [ -t 0 ]; then stty echo; trap - EXIT INT TERM; fi
  [ -n "$first" ] || { echo "空にはできません" >&2; exit 1; }
  [ "$first" = "$second" ] || { echo "一致しません" >&2; exit 1; }
  printf '%s' "$first"
}
ntfy_hash() { printf '%s\n%s\n' "$1" "$1" | docker run --rm -i "$ntfy_image" user hash 2>/dev/null | grep -o '\$2[aby]\$.*' | tail -1; }
random() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }

inbox_passphrase=$(ask "受信箱の合言葉")
phone_password=$(ask "スマホの ntfy アプリに入れる合言葉")

echo "ハッシュと鍵を作っています…" >&2
passphrase_hash=$(printf '%s\n' "$inbox_passphrase" | PYTHONPATH="$dir/../components/inbox-api/src" python3 -m sayori_inbox.passphrase)
phone_hash=$(ntfy_hash "$phone_password")
runner_hash=$(ntfy_hash "$(random)")
ntfy_token=$(docker run --rm "$ntfy_image" token generate | grep -o 'tk_[a-z0-9]*')
[ -n "$passphrase_hash" ] && [ -n "$phone_hash" ] && [ -n "$runner_hash" ] && [ ${#ntfy_token} -eq 32 ] \
  || { echo "ハッシュかトークンを作れませんでした" >&2; exit 1; }

origins="http://$host:$web_port"
for extra in "$@"; do origins="$origins,http://$extra:$web_port"; done

umask 077
cat > "$out" <<ENV
# SAYORI の設定（deploy/make-env.sh が作成）。秘密の値を含む。git に入れない。
SAYORI_INBOX_PASSPHRASE_HASH=$passphrase_hash
SAYORI_INBOX_INTERNAL_TOKEN=$(random)
SAYORI_INBOX_ALLOWED_ORIGINS=$origins
SAYORI_INBOX_COOKIE_SECURE=false
SAYORI_WEB_BIND=0.0.0.0
SAYORI_WEB_PORT=$web_port
SAYORI_NTFY_BASE_URL=http://$host:$ntfy_port
SAYORI_NTFY_BIND=0.0.0.0
SAYORI_NTFY_PORT=$ntfy_port
SAYORI_NTFY_AUTH_USERS='runner:$runner_hash:user,phone:$phone_hash:user'
SAYORI_NTFY_TOKEN=$ntfy_token
SAYORI_NTFY_TOPIC=sayori
SAYORI_PUBLIC_URL=http://$host:$web_port
SAYORI_INBOX_URL=http://127.0.0.1:8400
SAYORI_NTFY_URL=http://127.0.0.1:$ntfy_port
SAYORI_GITHUB_OWNER=$github_owner
ENV
echo "作りました：$out" >&2
echo "受信箱：http://$host:$web_port　ntfy：http://$host:$ntfy_port（利用者 phone、トピック sayori）" >&2
