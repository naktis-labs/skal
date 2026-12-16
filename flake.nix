{
  description = "Skal: declarative Kubernetes on NixOS";

  inputs = {
    # Explicit revisions keep the initial check reproducible before a lock file
    # can be generated with Nix. Consumers can follow their own nixpkgs input.
    nixpkgs.url = "github:NixOS/nixpkgs/0e38b80e89954d74990f056730ca713b6d95cdd6";
    kubernetes-nix = {
      url = "github:Zariel/kubernetes.nix/8bb3b07b4479562cab0ce3802d648ae0e5b3cd67";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # nixpkgs' nix-snapshotter 0.4.0 package calls the upstream recipe without
    # globset, and imports it from a fetch derivation. Use the same release's
    # recipe directly from a locked source instead (no IFD).
    nix-snapshotter-src = {
      url = "github:pdtpartners/nix-snapshotter/8e875fb8eeb28947e2b4c3e7552f511d8d1f405a";
      flake = false;
    };
    globset-src = {
      url = "github:pdtpartners/globset/eb9d9e64b7ab0a64c34ba4a5a990b66506401c35";
      flake = false;
    };
  };

  outputs =
    { self, nixpkgs, kubernetes-nix, nix-snapshotter-src, globset-src, ... }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      snapshotterOverlay = final: _prev: {
        nix-snapshotter = final.callPackage "${nix-snapshotter-src}/package.nix" {
          globset.lib = import "${globset-src}/default.nix" { inherit (final) lib; };
        };
      };
    in
    {
      nixosModules.default = {
        imports = [ self.nixosModules.skalBare ];
        nixpkgs.overlays = [ kubernetes-nix.overlays.default ];
      };
      nixosModules.skal = self.nixosModules.default;

      # Also expose the module without the Kubernetes overlay for consumers
      # using their own versioned component package set. Both module exports
      # provide the working nix-snapshotter package.
      nixosModules.skalBare = {
        imports = [ ./modules/skal ];
        nixpkgs.overlays = [ snapshotterOverlay ];
      };

      checks.${system} = {
        bootstrap-state = pkgs.runCommand "skal-bootstrap-state-tests" {
          nativeBuildInputs = with pkgs; [
            bash
            coreutils
            diffutils
            findutils
            jq
            openssl
            python3
            util-linux
          ];
        } ''
          python3 ${./tests/test-bootstrap.py} ${./modules/skal/bootstrap.sh}
          touch "$out"
        '';
        single-node = pkgs.testers.runNixOSTest (
          import ./tests/single-node.nix { skalModule = self.nixosModules.default; }
        );
      };

      formatter.${system} = pkgs.nixfmt;
    };
}
