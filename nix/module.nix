# NixOS module: installs Update Manager, the polkit action it uses to switch
# the system, and (optionally) starts it in the background at login.
{ config, lib, pkgs, ... }:

let
  cfg = config.programs.update-manager;
in
{
  options.programs.update-manager = {
    enable = lib.mkEnableOption "Update Manager, a GNOME app that checks for and installs updates to a flake-based NixOS system";

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ../package.nix { };
      defaultText = lib.literalExpression "pkgs.callPackage ./package.nix { }";
      description = "The Update Manager package to install.";
    };

    flake = lib.mkOption {
      type = lib.types.str;
      default = "/etc/nixos";
      description = ''
        Directory of the system flake. It must be writable by the user running
        the app: flake.lock is written (and committed) there after an update.
      '';
    };

    host = lib.mkOption {
      type = lib.types.str;
      default = config.networking.hostName;
      defaultText = lib.literalExpression "config.networking.hostName";
      description = "Name of the configuration in the flake's nixosConfigurations.";
    };

    autostart = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Start in the background at login, to check for updates and show the top bar icon.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];
    security.polkit.enable = true;

    # defaults for the app; the user can still change them in Preferences
    environment.etc."update-manager/config.json".text = builtins.toJSON {
      inherit (cfg) flake host;
    };

    environment.etc."xdg/autostart/io.github.kalenig.UpdateManager-background.desktop" = lib.mkIf cfg.autostart {
      text = ''
        [Desktop Entry]
        Type=Application
        Name=Update Manager
        Comment=Check for system updates in the background
        Exec=${lib.getExe cfg.package} --background
        Icon=io.github.kalenig.UpdateManager
        NoDisplay=true
        X-GNOME-Autostart-enabled=true
      '';
    };
  };
}
