#!/bin/sh
# compose で立ち上げた SAYORI が、設計どおりに繋がっているかを確かめる。
# 使い方：deploy/smoke.sh <env ファイル> <合言葉>
set -eu

# compose は相対パスを compose.yaml の場所から解決するので、絶対パスにしておく。
env_file=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
passphrase=$2
dir=$(cd "$(dirname "$0")" && pwd)
port=$(grep '^SAYORI_WEB_PORT=' "$env_file" | cut -d= -f2)
bind=$(grep '^SAYORI_WEB_BIND=' "$env_file" | cut -d= -f2)
token=$(grep '^SAYORI_INBOX_INTERNAL_TOKEN=' "$env_file" | cut -d= -f2-)
web="http://${bind:-127.0.0.1}:${port:-3400}"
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

# 再起動しても、項目とログインが残る（保存はボリューム）。
compose restart inbox-api >/dev/null
compose up -d --wait >/dev/null
expect "再起動の後も、ログインと項目が残る" 200 "$(status -b "$jar" "$web/api/items")"
curl -s -b "$jar" "$web/api/items" | grep -q '"title":"smoke"' \
  && echo "ok: 再起動の後も項目が残る" || { echo "NG: 再起動で項目が消えた"; exit 1; }
echo "smoke: all ok"
