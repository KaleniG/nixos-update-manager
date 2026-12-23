# Update Manager

A GTK4 + libadwaita app for GNOME that keeps a flake-based NixOS system up to
date, in the spirit of Linux Mint's Update Manager. It checks for updates in
the background, shows exactly which packages change, and installs them with
one click and your password.

## Features

- **Top bar icon** (via the AppIndicator extension) that changes when updates
  are available, with a menu to check, install or open the app
- **Automatic checks** every hour, 6 hours, day or week, skipped on metered
  connections, with a notification when something is ready. An update that
  doesn't build is tried again at the next check, not over and over
- **See before you install**: every source (flake input) that moves, with its
  dates and a link to the commits, and every package that changes version,
  plus the new and removed ones
- **What you see is what you get**: the check builds the updated system in
  advance, so installing only switches to it, and nothing is downloaded or
  built at that point
- **Restart notice** when the kernel or initrd changes
- **History**: every system version, with its date, NixOS and kernel version,
  and a Restore button to go back to it
- Choose which sources are updated (e.g. keep `nixpkgs` where it is but update
  your own apps)
- Optionally commits the new `flake.lock` to your configuration repo

## How it works

    check (as you)                                  install (as root, via pkexec)
    ───────────────                                 ─────────────────────────────
    copy the flake to ~/.cache/update-manager/stage
    nix flake update (in the copy)
    nix build …#nixosConfigurations.<host>…toplevel ──► nix-env --set the system profile
    nix store diff-closures current → new              switch-to-configuration switch
                                                       then: copy flake.lock back, git commit

Your real configuration is never changed during a check. If you edit the
configuration after a check, the prepared update is dropped and, once you have
stopped editing for a few minutes, checked for again (automatic checks on), so
the installed system always matches your files.

Only one small helper runs as root (`libexec/update-manager-helper`). It
can only switch to a NixOS system that is already in the Nix store, or roll
back to an existing generation. It has its own polkit action, so the password
prompt says what it is for, and you are not asked again within a few minutes.

## Install (NixOS flake)

```nix
# flake.nix
inputs.nixos-update-manager = {
  url = "github:KaleniG/nixos-update-manager";
  inputs.nixpkgs.follows = "nixpkgs";
};

# a NixOS module
{ inputs, ... }: {
  imports = [ inputs.nixos-update-manager.nixosModules.default ];
  programs.update-manager = {
    enable = true;
    # flake = "/etc/nixos";      # default; must be writable by you
    # host = "nixos";            # default: networking.hostName
    # autostart = true;          # start in the background at login
  };
}
```

For the top bar icon on GNOME, enable the
[AppIndicator extension](https://extensions.gnome.org/extension/615/appindicator-support/).

## Requirements

- A NixOS configuration that is a flake, in a directory your user can write to
- `nix-command` and `flakes` enabled

## Development

```sh
nix build            # the package
nix develop          # a shell with the dependencies
nix run . -- --help
```

## License

MIT
