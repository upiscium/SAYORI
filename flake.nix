{
  description = "SAYORI development environment";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    {
      # NixOS のホストで動かす設定（compose の起動、timer、ポート）。
      nixosModules.sayori = import ./nix/module.nix self;
      # 返事待ちのセッションを知らせる設定（SAYORI を動かさないホストにも入れる）。
      nixosModules.report = import ./nix/report.nix self;
      nixosModules.default = self.nixosModules.sayori;
    } //
    flake-utils.lib.eachDefaultSystem (system:
      let pkgs = nixpkgs.legacyPackages.${system}; in {
        devShells.default = pkgs.mkShell {
          packages = with pkgs; [ uv python313 nodejs_22 just git gh jq ruff playwright-driver.browsers ]
            # 作業役のサンドボックス（components/worker）。無いと、作業役は動かない。
            ++ lib.optionals stdenv.hostPlatform.isLinux [ bubblewrap socat ];
          shellHook = ''
            export UV_PYTHON=${pkgs.python313}/bin/python3
            export UV_PYTHON_DOWNLOADS=never
            export NEXT_TELEMETRY_DISABLED=1
            # 通し試験のブラウザは Nix のものを使う（@playwright/test の版は、これに合わせて固定する）。
            export PLAYWRIGHT_BROWSERS_PATH=${pkgs.playwright-driver.browsers}
            export PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
            export PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS=true
          '';
        };
      });
}
