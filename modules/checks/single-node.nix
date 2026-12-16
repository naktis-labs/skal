# SPDX-License-Identifier: MPL-2.0
{ config, ... }:
let
  skalModule = config.flake.nixosModules.default;
in
{
  perSystem = { pkgs, ... }: {
    checks.single-node = pkgs.testers.runNixOSTest (
      import ../../tests/single-node.nix { inherit skalModule; }
    );
  };
}
