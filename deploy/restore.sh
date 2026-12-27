#!/bin/sh
# 受信箱のデータを、控えに戻す（docs/backup/DESIGN.md 5 節）。
# 使い方：deploy/restore.sh <env ファイル> <控えのファイル>
# 今のデータは消さず、同じ volume の中に inbox.sqlite3.before-<時刻> として残す。
set -eu
[ $# -eq 2 ] || { echo "usage: restore.sh ENV_FILE BACKUP_FILE" >&2; exit 2; }
env_file=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
file=$2
dir=$(cd "$(dirname "$0")" && pwd)
[ -r "$file" ] || { echo "NG: 控えが読めません：$file" >&2; exit 1; }
compose() { SAYORI_ENV_FILE="$env_file" docker compose -f "$dir/compose.yaml" --env-file "$env_file" "$@"; }

restored=no
finish() { # 成功でも失敗でも、受信箱を起動し直す。だめなら、止まったままだと言って失敗で終わる。
  code=$?
  trap - EXIT
  trap '' HUP INT TERM
  case $restored in
  yes) echo "データは、控えに戻っています。" ;;
  no) echo "NG: 控えに戻していません。" >&2 ;;
  *) echo "NG: 途中で止められました。上に「restored:」と出ていれば控えに戻っています。無ければ前のままです。" >&2 ;;
  esac
  for _ in 1 2 3; do
    if compose up -d --wait inbox-api inbox-web; then exit "$code"; fi
    sleep "${RESTORE_RETRY_SECONDS:-10}"
  done
  echo "NG: 受信箱を起動できません。止まったままです。原因を直してから、次を動かしてください：" >&2
  echo "  SAYORI_ENV_FILE=$env_file docker compose -f $dir/compose.yaml --env-file $env_file up -d --wait" >&2
  exit 1
}
trap finish EXIT
# 合図で止められても、動いている差し替えが終わってから起動し直す。
trap 'exit 1' HUP INT TERM
compose stop inbox-web inbox-api
restored=unsure
compose run --rm --no-deps -T inbox-api python -m sayori_inbox.backup restore < "$file" ||
  { code=$?; restored=no; exit "$code"; }
restored=yes
