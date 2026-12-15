{
  description = "SAYORI development environment";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let pkgs = nixpkgs.legacyPackages.${system}; in {
        devShells.default = pkgs.mkShell {
          packages = with pkgs; [ uv python313 nodejs_22 just git gh jq ruff ];
          shellHook = ''
            export UV_PYTHON=${pkgs.python313}/bin/python3
            export UV_PYTHON_DOWNLOADS=never
            export NEXT_TELEMETRY_DISABLED=1
          '';
        };
      });
}
