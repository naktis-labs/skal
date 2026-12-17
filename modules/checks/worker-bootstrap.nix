# SPDX-License-Identifier: MPL-2.0
{ inputs, ... }:
let
  # The worker enrollment unit carries the recovery policy for a transient
  # control-plane outage. The check reads the unit rendered from the module,
  # so it fails when the behaviour changes and not when the module source is
  # rearranged.
  nixpkgsLib = inputs.nixpkgs.lib;
  kubernetesOverlay = inputs.kubernetes-nix.overlays.default;
in
{
  perSystem = { pkgs, ... }:
    let
      # Render the bootstrap unit of a role without building a system.
      unitFor = role:
        nixpkgsLib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = { inherit inputs; };
          modules = [
            (import ../../modules/skal/core.nix).flake.modules.nixos.skalBare
            ({ inputs, ... }:
              (import ../../modules/skal/snapshotter.nix { inherit inputs; }).flake.modules.nixos.skalBare)
            ({ ... }: {
              nixpkgs.overlays = [ kubernetesOverlay ];
              services.skal = {
                enable = true;
                inherit role;
                nodeAddress = "192.168.1.10";
              };
              networking.hostName = "worker";
            })
          ];
        };
      systems = {
        worker = unitFor "worker";
        control = unitFor "control-plane";
      };
      worker = systems.worker.config.systemd.services.skal-bootstrap;
      control = systems.control.config.systemd.services.skal-bootstrap;
      # The rendered unit file is what systemd reads; the service
      # configuration is only its structured form.
      workerUnit = systems.worker.config.systemd.units."skal-bootstrap.service".text;
      controlUnit = systems.control.config.systemd.units."skal-bootstrap.service".text;
      # RestartMode= was added in systemd 254; an older systemd would refuse
      # the unit instead of recovering from a transient failure.
      restartModeSupported =
        if nixpkgsLib.versionAtLeast pkgs.systemd.version "254" then "yes" else "no";
    in
    {
      checks.worker-bootstrap = pkgs.runCommand "skal-worker-bootstrap-unit" {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.coreutils
          pkgs.jq
        ];
      } ''
        cp ${pkgs.writeText "worker-script" worker.script} worker-script
        cp ${pkgs.writeText "control-script" control.script} control-script
        cp ${pkgs.writeText "worker-config.json" (builtins.toJSON worker.serviceConfig)} worker-config.json
        cp ${pkgs.writeText "control-config.json" (builtins.toJSON control.serviceConfig)} control-config.json
        cp ${pkgs.writeText "worker-unit" workerUnit} worker-unit
        cp ${pkgs.writeText "control-unit" controlUnit} control-unit

        # The worker enrollment repeats itself while the control plane is only
        # transiently unavailable.
        grep -q 'worker-enroll-retry.sh' worker-script
        grep -q 'worker-enroll.sh' worker-script

        # The control plane bootstrap is untouched by the worker recovery.
        grep -q 'bootstrap.sh' control-script
        ! grep -q 'worker-enroll' control-script
        jq -e 'has("Restart") | not' control-config.json > /dev/null
        ! grep -q '^Restart=' control-unit

        # The worker unit restarts a transient failure, keeps the dependent
        # kubelet waiting for it, and does not restart a permanent failure.
        jq -e '.Restart == "on-failure"' worker-config.json > /dev/null
        jq -e '.RestartMode == "direct"' worker-config.json > /dev/null
        jq -e '.RestartPreventExitStatus == ["1"]' worker-config.json > /dev/null
        jq -e '.TimeoutStartSec == 1800' worker-config.json > /dev/null

        # The rendered unit file carries the same policy: it is what systemd
        # reads.
        grep -qx 'Type=oneshot' worker-unit
        grep -qx 'RemainAfterExit=true' worker-unit
        grep -qx 'Restart=on-failure' worker-unit
        grep -qx 'RestartMode=direct' worker-unit
        grep -qx 'RestartPreventExitStatus=1' worker-unit
        grep -qx 'TimeoutStartSec=1800' worker-unit
        grep -qx 'Before=kubelet.service' worker-unit

        # The pinned systemd understands the directives of the worker unit.
        test "${restartModeSupported}" = "yes"

        touch "$out"
      '';
    };
}
