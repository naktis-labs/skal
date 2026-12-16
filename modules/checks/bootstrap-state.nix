# SPDX-License-Identifier: MPL-2.0
{
  perSystem = { pkgs, ... }: {
    checks.bootstrap-state = pkgs.runCommand "skal-bootstrap-state-tests" {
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
      python3 ${../../tests/test-bootstrap.py} ${../../lib/skal/bootstrap.sh}
      touch "$out"
    '';
  };
}
