# DO-NOT-EDIT. This file was auto-generated using github:denful/flake-file.
# Use `nix run .#write-flake` to regenerate it.
{
  description = "Skal: declarative Kubernetes on NixOS";

  outputs = inputs: inputs.flake-parts.lib.mkFlake { inherit inputs; } (inputs.import-tree ./modules);

  inputs = {
    flake-file.url = "github:denful/flake-file/14e9d8273253aaa23477b3b2ac039db6922f307a";
    flake-parts = {
      url = "github:hercules-ci/flake-parts/63bf28d1422cb81de4e64a29cb4c7b92ca5d97fc";
      inputs.nixpkgs-lib.follows = "nixpkgs";
    };
    globset-src = {
      url = "github:pdtpartners/globset/eb9d9e64b7ab0a64c34ba4a5a990b66506401c35";
      flake = false;
    };
    import-tree.url = "github:denful/import-tree/eb1b52eaecc57f7c136d07ae8a93e724dfecac46";
    kubernetes-nix = {
      url = "github:Zariel/kubernetes.nix/8bb3b07b4479562cab0ce3802d648ae0e5b3cd67";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nix-snapshotter-src = {
      url = "github:pdtpartners/nix-snapshotter/8e875fb8eeb28947e2b4c3e7552f511d8d1f405a";
      flake = false;
    };
    nixpkgs.url = "github:NixOS/nixpkgs/0e38b80e89954d74990f056730ca713b6d95cdd6";
  };
}
