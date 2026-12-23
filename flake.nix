{
  description = "Update Manager: a GNOME app that checks for, previews and installs updates to a flake-based NixOS system";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAll (pkgs: rec {
        nixos-update-manager = pkgs.callPackage ./package.nix { };
        default = nixos-update-manager;
      });

      overlays.default = final: _prev: {
        nixos-update-manager = final.callPackage ./package.nix { };
      };

      # programs.update-manager.enable = true;  → the app, its polkit action and autostart
      nixosModules.default = import ./nix/module.nix;

      # syntax errors, undefined names, unused imports
      checks = forAll (pkgs: {
        pyflakes = pkgs.runCommand "nixos-update-manager-pyflakes" { nativeBuildInputs = [ pkgs.python3Packages.pyflakes ]; } ''
          pyflakes ${./update_manager}
          touch $out
        '';
      });

      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          inputsFrom = [ self.packages.${pkgs.stdenv.hostPlatform.system}.default ];
        };
      });
    };
}
