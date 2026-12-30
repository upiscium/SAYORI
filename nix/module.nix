# SAYORI を NixOS のホストで動かす設定（docs/runner/DESIGN.md 8 節）。
#
#   imports = [ inputs.sayori.nixosModules.sayori ];
#   services.sayori = { enable = true; user = "<runner を動かす利用者>"; openFirewall = true; };
#
# 秘密の値は、`envFile`（既定 /etc/sayori/sayori.env、root だけが読める）に人が入れる。
# 形は deploy/sayori.env.example。
self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.sayori;
  src = self.outPath;
  docker = "${config.virtualisation.docker.package}/bin/docker";
  compose = "${docker} compose --project-name sayori -f ${src}/deploy/compose.yaml --env-file ${cfg.envFile}";
  slots = {
    morning = { digest = cfg.times.morning; watchdog = cfg.times.morningWatchdog; };
    evening = { digest = cfg.times.evening; watchdog = cfg.times.eveningWatchdog; };
  };

  backupDir = "/var/lib/sayori-backup";
  # 受信箱のデータを控えに戻す命令（docs/backup/DESIGN.md 5 節）。root が動かす。
  timers = lib.filter (lib.hasPrefix "sayori-") (lib.attrNames config.systemd.timers);
  restore = pkgs.writeShellScriptBin "sayori-restore" ''
    set -eu
    [ $# -eq 1 ] || { echo "usage: sayori-restore ${backupDir}/db/<file>" >&2; exit 2; }
    [ "$(id -u)" = 0 ] || { echo "root で動かしてください" >&2; exit 1; }
    [ -r "$1" ] || { echo "控えが読めません：$1" >&2; exit 1; }
    export PATH=${lib.makeBinPath [ config.virtualisation.docker.package pkgs.coreutils config.systemd.package ]}
    begin="systemctl start ${lib.concatMapStringsSep " " (t: "${t}.timer") timers}"
    # どこで終わっても、止めたままの処理があることと、動かし直す命令を最後に出す。
    finish() {
      code=$?
      [ "$code" = 0 ] || echo "NG: 途中で終わりました（上の表示を見てください）。" >&2
      echo "決まった時刻の処理（まとめ・見張り・控えなど）は、止めたままです。"
      echo "受信箱を開いて、控えの後に済ませた「GO 待ち」や作業が待ちに戻っていないかを見てから、次を動かしてください："
      echo "  $begin"
    }
    trap finish EXIT
    trap 'exit 1' HUP INT TERM
    echo "決まった時刻の処理を止めます。"
    systemctl stop ${lib.concatMapStringsSep " " (t: "${t}.timer") timers}
    while [ -n "$(systemctl list-units --no-legend --state=activating 'sayori-*.service')" ]; do
      echo "動いている処理が終わるのを待っています"; sleep 5
    done
    ${pkgs.runtimeShell} ${src}/deploy/restore.sh ${cfg.envFile} "$1"
  '';

  # 本人のタスク（Obsidian）を 1 つ操作する命令。会話役が使う。Vault の設定は、呼ぶ側の環境変数で受ける。
  tasks = pkgs.writeShellScriptBin "sayori-tasks" ''
    export PYTHONPATH=${src}/components/runner PYTHONDONTWRITEBYTECODE=1
    exec ${pkgs.python313}/bin/python3 -m sayori_runner tasks "$@"
  '';

  # runner の命令を 1 回動かす service と、それを起動する timer。
  runnerService = command: slot: {
    description = "SAYORI ${command} (${slot})";
    after = [ "sayori.service" "network-online.target" ];
    wants = [ "network-online.target" ];
    # 設定のファイルが無いうちは、動かさない。
    unitConfig.ConditionPathExists = cfg.envFile;
    environment = {
      PYTHONPATH = "${src}/components/runner";
      PYTHONDONTWRITEBYTECODE = "1";
    } // lib.optionalAttrs (cfg.selfDir != null) { SAYORI_SELF_DIR = cfg.selfDir; }
      // lib.optionalAttrs (cfg.decisions.enable && command == "digest") {
        SAYORI_DECISIONS = "true";
        SAYORI_HANDOFF_DIR = cfg.decisions.handoffDir;
      }
      // lib.optionalAttrs (cfg.backup.enable && command == "watchdog") {
        SAYORI_BACKUP_STATE = "${backupDir}/last-success.json";
      };
    path = cfg.runnerPath;
    serviceConfig = {
      Type = "oneshot";
      User = cfg.user;
      # systemd が root として読み、値を環境変数で渡す（利用者はファイルを読めなくてよい）。
      EnvironmentFile = cfg.envFile;
      # 開発環境（flake の devShell）と同じ版の Python を使う。
      ExecStart = "${pkgs.python313}/bin/python3 -m sayori_runner ${command} --slot ${slot}";
      TimeoutStartSec = if command == "digest" then "25min" else "5min";
    };
  };
  runnerTimer = command: slot: time: {
    description = "SAYORI ${command} (${slot})";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* ${time}:00 ${cfg.timeZone}";
      # 止まっていて過ぎた分は、起動した後に 1 回だけ取り戻す。
      Persistent = true;
      Unit = "sayori-${command}-${slot}.service";
    };
  };
  perSlot = f: lib.listToAttrs (lib.concatLists (lib.mapAttrsToList
    (slot: t: [
      (lib.nameValuePair "sayori-digest-${slot}" (f "digest" slot t.digest))
      (lib.nameValuePair "sayori-watchdog-${slot}" (f "watchdog" slot t.watchdog))
    ])
    slots));
in
{
  options.services.sayori = {
    enable = lib.mkEnableOption "SAYORI (inbox, ntfy and the scheduled runner)";

    user = lib.mkOption {
      type = lib.types.str;
      description = "runner を動かす利用者。Claude のログインと接続を持つ利用者にする。";
    };

    envFile = lib.mkOption {
      type = lib.types.str;
      default = "/etc/sayori/sayori.env";
      description = "設定と秘密の値のファイル（deploy/sayori.env.example の形）。人が置く。";
    };

    webPort = lib.mkOption {
      type = lib.types.port;
      default = 3400;
      description = "受信箱のポート。envFile の SAYORI_WEB_PORT と同じ値にする。";
    };

    ntfyPort = lib.mkOption {
      type = lib.types.port;
      default = 3401;
      description = "ntfy のポート。envFile の SAYORI_NTFY_PORT と同じ値にする。";
    };

    openFirewall = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "受信箱と ntfy のポートを、ファイアウォールで開ける。";
    };

    timeZone = lib.mkOption {
      type = lib.types.str;
      default = "Asia/Tokyo";
      description = "timer の時刻の時刻帯。";
    };

    times = {
      morning = lib.mkOption { type = lib.types.str; default = "08:30"; description = "朝のまとめの時刻。"; };
      morningWatchdog = lib.mkOption { type = lib.types.str; default = "09:00"; description = "朝の見張りの時刻。"; };
      evening = lib.mkOption { type = lib.types.str; default = "18:30"; description = "夕のまとめの時刻。"; };
      eveningWatchdog = lib.mkOption { type = lib.types.str; default = "19:00"; description = "夕の見張りの時刻。"; };
    };

    selfDir = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "返信の文体の資料のディレクトリ（style/voice.md・principles.md・never.md・people/）。無ければ資料なし。";
    };

    decisions = {
      enable = lib.mkEnableOption "朝のまとめの先頭の「今日決めること」（docs/briefing/DESIGN.md。朝 1 回、Haiku を使う）";
      handoffDir = lib.mkOption {
        type = lib.types.str;
        default = "${config.users.users.${cfg.user}.home}/.local/state/claude-handoff/status";
        defaultText = lib.literalExpression "\"\${home of user}/.local/state/claude-handoff/status\"";
        description = "引き継ぎの現状ファイルのディレクトリ（<repo>/<topic>.md）。読むだけ。";
      };
    };

    backup = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "受信箱のデータの控えを、毎日 ${backupDir} に取る（docs/backup/DESIGN.md）。";
      };
      time = lib.mkOption {
        type = lib.types.str;
        default = "23:30";
        description = "控えを取る時刻。ホストを丸ごと控える仕組みが夜中にあるなら、その前にする。";
      };
    };

    workInterval = lib.mkOption {
      type = lib.types.str;
      default = "1min";
      description = "差し戻しへの直しと、GO の後の処理を確かめる間隔。";
    };

    urgentCalendar = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "Mon..Fri *-*-* 09..18:00/30:00";
      description = "急ぎのメールを確かめる時刻（systemd の OnCalendar。時刻帯は timeZone）。null で止める。";
    };

    talk = {
      enable = lib.mkEnableOption "会話役（docs/talk/DESIGN.md。Claude の利用枠を使う）。worker.toml に [talk] も要る";
      command = lib.mkOption {
        type = lib.types.str;
        example = "/home/user/.local/share/sayori-worker/bin/sayori-worker";
        description = "sayori-worker の命令の場所。";
      };
      path = lib.mkOption {
        type = lib.types.listOf lib.types.package;
        default = [ ];
        description = "会話役の PATH に足すもの（worker.toml の launcher が使う命令など）。";
      };
    };

    runnerPath = lib.mkOption {
      type = lib.types.listOf lib.types.package;
      default = [ ];
      description = "runner の PATH に足すもの（#4 から、Claude の CLI など）。";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [{
      assertion = config.virtualisation.docker.enable;
      message = "services.sayori needs virtualisation.docker.enable = true.";
    }];

    environment.systemPackages = [ restore ];

    # いつから控えを取ることにしたか。最初の 1 つがまだ無い日に、見張りが知らせないため。
    systemd.tmpfiles.rules = lib.mkIf cfg.backup.enable [
      "d ${backupDir} 0755 root root -"
      "f ${backupDir}/since 0644 root root -"
    ];

    systemd.services = {
      # compose を起動する。設定のファイルが無ければ、起動しない（失敗にもしない）。
      sayori = {
        description = "SAYORI (compose: inbox-api, inbox-web, ntfy)";
        wantedBy = [ "multi-user.target" ];
        requires = [ "docker.service" ];
        after = [ "docker.service" "network-online.target" ];
        wants = [ "network-online.target" ];
        unitConfig.ConditionPathExists = cfg.envFile;
        environment.SAYORI_ENV_FILE = cfg.envFile;
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${compose} up -d --build --wait";
          ExecStop = "${compose} down";
          TimeoutStartSec = "15min";
        };
      };
      # 差し戻しへの直しと、GO の後の処理。待ちが無ければ、モデルを使わずにすぐ終わる。
      sayori-work = {
        description = "SAYORI work (returned drafts, GO)";
        after = [ "sayori.service" "network-online.target" ];
        wants = [ "network-online.target" ];
        unitConfig.ConditionPathExists = cfg.envFile;
        environment = {
          PYTHONPATH = "${src}/components/runner";
          PYTHONDONTWRITEBYTECODE = "1";
        } // lib.optionalAttrs (cfg.selfDir != null) { SAYORI_SELF_DIR = cfg.selfDir; };
        path = cfg.runnerPath;
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          EnvironmentFile = cfg.envFile;
          ExecStart = "${pkgs.python313}/bin/python3 -m sayori_runner work";
          TimeoutStartSec = "20min";
          # 毎分の「始まった・終わった」（systemd の記録）は残さない。runner が出す行は、
          # notice の扱いにして残す（何かした回と、失敗した回だけ、行が出る）。
          LogLevelMax = "notice";
          SyslogLevel = "notice";
        };
      };
      # 頼んだ用件に結果が無いときの知らせ（モデルなし）。work が止まっていても動くよう、別の unit にする。
      sayori-ask-watch = {
        description = "SAYORI watch for requests without a result";
        after = [ "sayori.service" "network-online.target" ];
        wants = [ "network-online.target" ];
        unitConfig.ConditionPathExists = cfg.envFile;
        environment = {
          PYTHONPATH = "${src}/components/runner";
          PYTHONDONTWRITEBYTECODE = "1";
        };
        path = cfg.runnerPath;
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          EnvironmentFile = cfg.envFile;
          ExecStart = "${pkgs.python313}/bin/python3 -m sayori_runner ask-watch";
          TimeoutStartSec = "2min";
          LogLevelMax = "notice";
          SyslogLevel = "notice";
        };
      };
      # 作業役の質問・許可待ち・終わりをスマホに知らせる（モデルなし）。再開役が止まったことも知らせる。
      sayori-worker-watch = {
        description = "SAYORI watch for the workers";
        after = [ "sayori.service" "network-online.target" ];
        wants = [ "network-online.target" ];
        unitConfig.ConditionPathExists = cfg.envFile;
        environment = {
          PYTHONPATH = "${src}/components/runner";
          PYTHONDONTWRITEBYTECODE = "1";
        };
        path = cfg.runnerPath;
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          EnvironmentFile = cfg.envFile;
          ExecStart = "${pkgs.python313}/bin/python3 -m sayori_runner worker-watch";
          TimeoutStartSec = "2min";
          LogLevelMax = "notice";
          SyslogLevel = "notice";
        };
      };
      # 返事を待っている Claude Code のセッションを、スマホに知らせる（モデルなし）。
      sayori-session-watch = {
        description = "SAYORI watch for the waiting sessions";
        after = [ "sayori.service" "network-online.target" ];
        wants = [ "network-online.target" ];
        unitConfig.ConditionPathExists = cfg.envFile;
        environment = {
          PYTHONPATH = "${src}/components/runner";
          PYTHONDONTWRITEBYTECODE = "1";
        };
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          EnvironmentFile = cfg.envFile;
          ExecStart = "${pkgs.python313}/bin/python3 -m sayori_runner session-watch";
          TimeoutStartSec = "2min";
          LogLevelMax = "notice";
          SyslogLevel = "notice";
        };
      };
    } // lib.optionalAttrs cfg.talk.enable {
      # 受信箱の「話す」に答える。動き続ける。Vault の設定が要るので、利用者の unit ではなく、ここに置く。
      sayori-talk = {
        description = "SAYORI talk";
        wantedBy = [ "multi-user.target" ];
        after = [ "sayori.service" "network-online.target" ];
        wants = [ "network-online.target" ];
        unitConfig.ConditionPathExists = cfg.envFile;
        path = cfg.talk.path ++ [ tasks ];
        # 作業役は、利用者の systemd に起動させる（この unit を止めても、作業役は止まらない）。
        script = ''
          export XDG_RUNTIME_DIR="/run/user/$(id -u)"
          exec ${cfg.talk.command} talk
        '';
        serviceConfig = {
          User = cfg.user;
          EnvironmentFile = cfg.envFile;
          Restart = "on-failure";
          RestartSec = 5;
        };
      };
    } // lib.optionalAttrs (cfg.urgentCalendar != null) {
      # 急ぎのメール：朝夕のまとめを待たずに、項目にして通知する。
      sayori-urgent = {
        description = "SAYORI urgent mail";
        after = [ "sayori.service" "network-online.target" ];
        wants = [ "network-online.target" ];
        unitConfig.ConditionPathExists = cfg.envFile;
        environment = {
          PYTHONPATH = "${src}/components/runner";
          PYTHONDONTWRITEBYTECODE = "1";
        } // lib.optionalAttrs (cfg.selfDir != null) { SAYORI_SELF_DIR = cfg.selfDir; };
        path = cfg.runnerPath;
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          EnvironmentFile = cfg.envFile;
          ExecStart = "${pkgs.python313}/bin/python3 -m sayori_runner urgent";
          TimeoutStartSec = "20min";
        };
      };
    } // lib.optionalAttrs cfg.backup.enable {
      # 受信箱のデータの控え（モデルなし）。取れないまま 26 時間たつと、見張りが知らせる。
      sayori-backup = {
        description = "SAYORI backup of the inbox";
        after = [ "sayori.service" ];
        unitConfig.ConditionPathExists = cfg.envFile;
        environment.SAYORI_ENV_FILE = cfg.envFile;
        serviceConfig = {
          Type = "oneshot";
          StateDirectory = baseNameOf backupDir;
          ExecStart = "${pkgs.python313}/bin/python3 ${src}/deploy/backup.py ${backupDir} -- "
            + "${compose} exec -T inbox-api python -m sayori_inbox.backup take";
          TimeoutStartSec = "10min";
        };
      };
    } // perSlot (command: slot: _time: runnerService command slot);

    systemd.timers = lib.optionalAttrs cfg.backup.enable {
      sayori-backup = {
        description = "SAYORI backup of the inbox";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnCalendar = "*-*-* ${cfg.backup.time}:00 ${cfg.timeZone}";
          Persistent = true;
          Unit = "sayori-backup.service";
        };
      };
    } // perSlot runnerTimer // lib.optionalAttrs (cfg.urgentCalendar != null) {
      sayori-urgent = {
        description = "SAYORI urgent mail";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnCalendar = "${cfg.urgentCalendar} ${cfg.timeZone}";
          # 止まっていた間の分は取り戻さない（次の回が、直近の 70 分を見る）。
          Persistent = false;
          Unit = "sayori-urgent.service";
        };
      };
    } // {
      sayori-ask-watch = {
        description = "SAYORI watch for requests without a result";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnBootSec = "5min";
          OnUnitInactiveSec = "5min";
          AccuracySec = "10s";
          Unit = "sayori-ask-watch.service";
        };
      };
      sayori-worker-watch = {
        description = "SAYORI watch for the workers";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnBootSec = "3min";
          OnUnitInactiveSec = "1min";
          AccuracySec = "10s";
          Unit = "sayori-worker-watch.service";
        };
      };
      sayori-session-watch = {
        description = "SAYORI watch for the waiting sessions";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnBootSec = "3min";
          OnUnitInactiveSec = "1min";
          AccuracySec = "10s";
          Unit = "sayori-session-watch.service";
        };
      };
      sayori-work = {
        description = "SAYORI work";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnBootSec = "2min";
          # 前の回が終わってから数える。処理が長引いても、重ねて起動しない。
          OnUnitInactiveSec = cfg.workInterval;
          AccuracySec = "5s";
          Unit = "sayori-work.service";
        };
      };
    };

    networking.firewall.allowedTCPPorts = lib.mkIf cfg.openFirewall [ cfg.webPort cfg.ntfyPort ];
  };
}
