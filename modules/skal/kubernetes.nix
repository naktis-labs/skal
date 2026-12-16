# SPDX-License-Identifier: MPL-2.0
{ config, inputs, ... }:
{
  flake-file.inputs.kubernetes-nix = {
    url = "github:Zariel/kubernetes.nix/8bb3b07b4479562cab0ce3802d648ae0e5b3cd67";
    inputs.nixpkgs.follows = "nixpkgs";
  };

  flake.modules.nixos.skal = {
    imports = [ config.flake.modules.nixos.skalBare ];
    nixpkgs.overlays = [ inputs.kubernetes-nix.overlays.default ];
  };

  # Keep the existing public NixOS module interface.
  flake.nixosModules = {
    inherit (config.flake.modules.nixos) skal skalBare;
    default = config.flake.modules.nixos.skal;
  };
}
