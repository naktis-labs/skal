# SPDX-License-Identifier: MPL-2.0
{ inputs, ... }:
{
  # Use the pinned upstream recipe directly: the nixpkgs package omits
  # globset and imports the recipe from a fetch derivation (IFD).
  flake-file.inputs = {
    nix-snapshotter-src = {
      url = "github:pdtpartners/nix-snapshotter/8e875fb8eeb28947e2b4c3e7552f511d8d1f405a";
      flake = false;
    };
    globset-src = {
      url = "github:pdtpartners/globset/eb9d9e64b7ab0a64c34ba4a5a990b66506401c35";
      flake = false;
    };
  };

  flake.modules.nixos.skalBare = {
    nixpkgs.overlays = [
      (final: _prev: {
        nix-snapshotter = final.callPackage "${inputs.nix-snapshotter-src}/package.nix" {
          globset.lib = import "${inputs.globset-src}/default.nix" { inherit (final) lib; };
        };
      })
    ];
  };
}
