{
  lib,
  python3Packages,
  wrapGAppsHook4,
  gobject-introspection,
  gtk4,
  libadwaita,
  git,
  nix,
  coreutils,
}:

let
  appId = "io.github.kalenig.UpdateManager";
in
python3Packages.buildPythonApplication {
  pname = "nixos-update-manager";
  version = "0.1.0";
  pyproject = true;

  # only what the app is made of, so editing the README doesn't rebuild it
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./pyproject.toml ./update_manager ./data ];
  };

  build-system = [ python3Packages.setuptools ];
  dependencies = [ python3Packages.pygobject3 ];

  nativeBuildInputs = [ wrapGAppsHook4 gobject-introspection ];
  buildInputs = [ gtk4 libadwaita ];

  # one wrapper: python's, with the GApps environment. The system's nix comes
  # first in PATH (it matches the daemon); the packaged one is only a fallback.
  dontWrapGApps = true;
  preFixup = ''
    makeWrapperArgs+=("''${gappsWrapperArgs[@]}"
      --set UPDATE_MANAGER_HELPER $out/libexec/update-manager-helper
      --suffix PATH : ${lib.makeBinPath [ git nix ]})
  '';

  postInstall = ''
    install -Dm644 data/${appId}.desktop -t $out/share/applications
    install -Dm644 data/icons/${appId}.svg -t $out/share/icons/hicolor/scalable/apps
    install -Dm644 data/icons/${appId}-symbolic.svg data/icons/${appId}-available-symbolic.svg \
      -t $out/share/icons/hicolor/symbolic/apps
    install -Dm644 data/${appId}.service -t $out/share/dbus-1/services
    substituteInPlace $out/share/dbus-1/services/${appId}.service --replace-fail @out@ $out
    install -Dm644 data/${appId}.policy -t $out/share/polkit-1/actions
    substituteInPlace $out/share/polkit-1/actions/${appId}.policy --replace-fail @out@ $out
    install -Dm755 data/update-manager-helper -t $out/libexec
    substituteInPlace $out/libexec/update-manager-helper \
      --replace-fail @path@ ${lib.makeBinPath [ nix coreutils ]}
  '';

  meta = {
    description = "GNOME app that checks for, previews and installs updates to a flake-based NixOS system";
    mainProgram = "update-manager";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
  };
}
