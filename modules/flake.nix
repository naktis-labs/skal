# SPDX-License-Identifier: MPL-2.0
{ inputs, ... }:
{
  imports = [ inputs.flake-file.flakeModules.dendritic ];

  flake-file = {
    description = "Skal: declarative Kubernetes on NixOS";
    inputs = {
      flake-file.url = "github:denful/flake-file/14e9d8273253aaa23477b3b2ac039db6922f307a";
      flake-parts = {
        url = "github:hercules-ci/flake-parts/63bf28d1422cb81de4e64a29cb4c7b92ca5d97fc";
        inputs.nixpkgs-lib.follows = "nixpkgs";
      };
      import-tree.url = "github:denful/import-tree/eb1b52eaecc57f7c136d07ae8a93e724dfecac46";
      nixpkgs.url = "github:NixOS/nixpkgs/0e38b80e89954d74990f056730ca713b6d95cdd6";
    };
  };

  # Extend only when the corresponding architecture has integration coverage.
  systems = [ "x86_64-linux" ];

  perSystem = { pkgs, ... }: {
    formatter = pkgs.nixfmt;
  };
}
