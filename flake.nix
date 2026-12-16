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
  };

  outputs =
    { self, nixpkgs, kubernetes-nix, ... }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
    in
    {
      nixosModules.default = {
        imports = [ ./modules/skal ];
        nixpkgs.overlays = [ kubernetes-nix.overlays.default ];
      };
      nixosModules.skal = self.nixosModules.default;

      # Also expose the module without an imposed overlay for consumers using
      # their own versioned component package set.
      nixosModules.skalBare = import ./modules/skal;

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
