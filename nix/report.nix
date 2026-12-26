# 返事を待っている Claude Code のセッションを、SAYORI に知らせる設定（docs/waiting/DESIGN.md）。
# SAYORI を動かさないホストにも、これだけを入れられる。
#
#   imports = [ inputs.sayori.nixosModules.report ];
#   services.sayori-report = {
#     enable = true;
#     user = "<Claude Code を使う利用者>";
#     url = "https://<SAYORI の受け口>/hosts/report";
#     claude = "<claude の場所>";
#   };
#
# 鍵は、`tokenFile`（既定 /etc/sayori/report-token、root だけが読める）に人が入れる。
self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.sayori-report;
in
{
  options.services.sayori-report = {
    enable = lib.mkEnableOption "the report of waiting Claude Code sessions to SAYORI";

    user = lib.mkOption {
      type = lib.types.str;
      description = "Claude Code を使う利用者。この利用者のセッションを知らせる。";
    };

    url = lib.mkOption {
      type = lib.types.str;
      description = "SAYORI の受け口。https にする（SAYORI と同じホストなら http://127.0.0.1:3400/hosts/report でよい）。";
    };

    tokenFile = lib.mkOption {
      type = lib.types.str;
      default = "/etc/sayori/report-token";
      description = "このホストの鍵のファイル（1 行）。SAYORI の SAYORI_HOST_TOKENS に入れた値と同じもの。人が置く。";
    };

    claude = lib.mkOption {
      type = lib.types.str;
      description = "claude の実行ファイルの場所（全体のパス）。";
    };

    exclude = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "知らせないフォルダ（全体のパス。下も含む）。MUSUBI の作業役の作業場所と、メインのフォルダを入れる。";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.sayori-report = {
      description = "SAYORI report of waiting Claude Code sessions";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      # 鍵のファイルが無いうちは、動かさない。
      unitConfig.ConditionPathExists = cfg.tokenFile;
      environment = {
        PYTHONDONTWRITEBYTECODE = "1";
        DISABLE_AUTOUPDATER = "1";
        SAYORI_REPORT_URL = cfg.url;
        SAYORI_REPORT_TOKEN_FILE = "%d/token";
        SAYORI_REPORT_EXCLUDE = lib.concatStringsSep ":" cfg.exclude;
        SAYORI_CLAUDE_BIN = cfg.claude;
      };
      serviceConfig = {
        Type = "oneshot";
        User = cfg.user;
        # systemd が root として読んで渡す（利用者は元のファイルを読めなくてよい）。
        LoadCredential = "token:${cfg.tokenFile}";
        ExecStart = "${pkgs.python313}/bin/python3 ${self.outPath}/components/report/sayori_report.py";
        TimeoutStartSec = "45s";
        # 毎分の「始まった・終わった」は残さず、失敗したときの行だけを残す。
        LogLevelMax = "notice";
        SyslogLevel = "notice";
      };
    };
    systemd.timers.sayori-report = {
      description = "SAYORI report of waiting Claude Code sessions";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "minutely";
        AccuracySec = "5s";
        Unit = "sayori-report.service";
      };
    };
  };
}
