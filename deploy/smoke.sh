#!/bin/sh
# compose で立ち上げた SAYORI が、設計どおりに繋がっているかを確かめる。
# 使い方：deploy/smoke.sh <env ファイル> <受信箱の合言葉> <ntfy の phone の合言葉>
set -eu

# compose は相対パスを compose.yaml の場所から解決するので、絶対パスにしておく。
env_file=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
passphrase=$2
phone_password=$3
dir=$(cd "$(dirname "$0")" && pwd)
port=$(grep '^SAYORI_WEB_PORT=' "$env_file" | cut -d= -f2)
bind=$(grep '^SAYORI_WEB_BIND=' "$env_file" | cut -d= -f2)
token=$(grep '^SAYORI_INBOX_INTERNAL_TOKEN=' "$env_file" | cut -d= -f2-)
web="http://${bind:-127.0.0.1}:${port:-3400}"
value() { grep "^$1=" "$env_file" | cut -d= -f2-; }
ntfy_bind=$(value SAYORI_NTFY_BIND)
ntfy_port=$(value SAYORI_NTFY_PORT)
ntfy="http://${ntfy_bind:-127.0.0.1}:${ntfy_port:-3401}"
ntfy_token=$(value SAYORI_NTFY_TOKEN)
topic=$(value SAYORI_NTFY_TOPIC)
topic=${topic:-sayori}
api_port=$(value SAYORI_API_PORT)
api="http://127.0.0.1:${api_port:-8400}"
jar=$(mktemp)
trap 'rm -f "$jar"' EXIT
compose() { SAYORI_ENV_FILE="$env_file" docker compose -f "$dir/compose.yaml" --env-file "$env_file" "$@"; }
status() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
expect() { [ "$2" = "$3" ] || { echo "NG: $1 (expected $2, got $3)"; exit 1; }; echo "ok: $1"; }

expect "ログインの画面が開く" 200 "$(status "$web/login")"
expect "ログインしていないと API は 401" 401 "$(status "$web/api/items")"
expect "許可していない Origin からのログインは 403" 403 "$(status -X POST "$web/api/session" \
  -H 'Origin: http://example.invalid' -H 'Content-Type: application/json' \
  --data-binary "{\"passphrase\":\"$passphrase\"}")"
expect "合言葉でログインできる" 204 "$(status -c "$jar" -X POST "$web/api/session" \
  -H "Origin: $web" -H 'Content-Type: application/json' \
  --data-binary "{\"passphrase\":\"$passphrase\"}")"
expect "ログイン後は一覧が読める" 200 "$(status -b "$jar" "$web/api/items")"
expect "画面からは、項目を作る側の API に届かない" 404 "$(status -b "$jar" "$web/internal/items")"

# 澪（Muse）の入口は、画面と同じポートで中継される。開くのは、澪 用の鍵があるときだけ。
muse_token=$(value SAYORI_MUSE_TOKEN)
take() { status -X POST -H 'Content-Length: 0' "$@" "$web/muse/jobs/take"; }
if [ -n "$muse_token" ]; then
  expect "澪 の入口は、鍵なしでは 401" 401 "$(take)"
  expect "澪 の入口は、ログインの Cookie では入れない" 401 "$(take -b "$jar")"
  expect "澪 の入口は、項目を作る側の鍵では入れない" 401 "$(take -H "Authorization: Bearer $token")"
  expect "澪 用の鍵で、依頼を取りに来られる" 200 "$(take -H "Authorization: Bearer $muse_token")"
else
  expect "澪 用の鍵が無ければ、澪 の入口は開かない" 503 "$(take)"
fi

# ホストの報告の入口。開くのは、ホストの鍵があるときだけ。
host_token=$(value SAYORI_HOST_TOKENS | cut -d, -f1 | cut -d= -f2-)
report() { status -X POST "$@" -H 'Content-Type: application/json' --data-binary '{"sessions":[]}' "$web/hosts/report"; }
if [ -n "$host_token" ]; then
  expect "ホストの報告は、鍵なしでは 401" 401 "$(report)"
  expect "ホストの報告は、項目を作る側の鍵では入れない" 401 "$(report -H "Authorization: Bearer $token")"
else
  expect "ホストの鍵が無ければ、報告の入口は開かない" 503 "$(report)"
fi

# 項目を作る側は、compose の中から鍵つきで呼ぶ。
created=$(compose exec -T -e TOKEN="$token" inbox-api python -c '
import json, os, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8400/internal/items",
    data=json.dumps({"kind": "notice", "title": "smoke", "source": "manual", "body": "smoke",
                     "dedupe_key": "smoke"}).encode(),
    headers={"Authorization": "Bearer " + os.environ["TOKEN"], "Content-Type": "application/json"},
)
print(urllib.request.urlopen(req).status)
')
case "$created" in 200|201) echo "ok: 鍵つきで項目を作れる" ;; *) echo "NG: 項目を作れない ($created)"; exit 1 ;; esac

curl -s -b "$jar" "$web/api/items" | grep -q '"title":"smoke"' \
  && echo "ok: 作った項目が画面の API から読める" || { echo "NG: 作った項目が読めない"; exit 1; }

# 書き込みがディスクを待つ間も読める形か（docs/inbox/WAL.md）。
compose exec -T inbox-api python -c '
import os, sqlite3
db = sqlite3.connect(os.environ["SAYORI_INBOX_DB"])
mode = db.execute("PRAGMA journal_mode").fetchone()[0]
print("sqlite", sqlite3.sqlite_version, mode)
raise SystemExit(mode != "wal")
' && echo "ok: 受信箱のデータが WAL になっている" || { echo "NG: 受信箱のデータが WAL になっていない"; exit 1; }

# 再起動しても、項目とログインが残る（保存はボリューム）。
compose restart inbox-api >/dev/null
compose up -d --wait >/dev/null
expect "再起動の後も、ログインと項目が残る" 200 "$(status -b "$jar" "$web/api/items")"
curl -s -b "$jar" "$web/api/items" | grep -q '"title":"smoke"' \
  && echo "ok: 再起動の後も項目が残る" || { echo "NG: 再起動で項目が消えた"; exit 1; }

# ---- ホストの中から、runner と同じ道で inbox-api に届く ----
expect "ホストの中から、鍵つきで inbox-api に届く" 200 "$(status -H "Authorization: Bearer $token" "$api/internal/items?state=go_given")"
expect "鍵なしでは届かない" 401 "$(status "$api/internal/items?state=go_given")"

# ---- ntfy ----
expect "ntfy が動いている" 200 "$(status "$ntfy/v1/health")"
publish() { status -X POST "$ntfy/" -H 'Content-Type: application/json' "$@" \
  --data-binary "{\"topic\":\"$topic\",\"title\":\"smoke\",\"message\":\"知らせ\",\"click\":\"$web/?item=1\"}"; }
expect "ntfy：認証なしでは送れない" 403 "$(publish)"
expect "ntfy：runner のトークンで送れる" 200 "$(publish -H "Authorization: Bearer $ntfy_token")"
expect "ntfy：phone は送れない" 403 "$(publish -u "phone:$phone_password")"
expect "ntfy：認証なしでは読めない" 403 "$(status "$ntfy/$topic/json?poll=1")"
curl -s -u "phone:$phone_password" "$ntfy/$topic/json?poll=1" | grep -q '"title":"smoke"' \
  && echo "ok: ntfy：phone は、送られた通知を読める" || { echo "NG: ntfy：phone が通知を読めない"; exit 1; }
echo "smoke: all ok"
