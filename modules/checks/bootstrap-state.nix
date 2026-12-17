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
      SKAL_WORKER_BOOTSTRAP=${../../lib/skal/worker-bootstrap.sh} python3 ${../../tests/test-worker-bootstrap.py}
      SKAL_WORKER_TRUST=${../../lib/skal/worker-trust.sh} python3 ${../../tests/test-worker-trust.py}
      touch "$out"
    '';
  };
}
