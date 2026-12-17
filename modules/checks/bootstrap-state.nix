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
      SKAL_WORKER_PREFLIGHT=${../../lib/skal/worker-preflight.py} python3 ${../../tests/test-worker-preflight.py}
      SKAL_WORKER_LIFECYCLE=${../../lib/skal/worker-lifecycle.py} python3 ${../../tests/test-worker-lifecycle.py}
      SKAL_WORKER_OBSERVE=${../../lib/skal/worker-observe.py} python3 ${../../tests/test-worker-observe.py}
      SKAL_WORKER_ENROLL=${../../lib/skal/worker-enroll.sh} \
      SKAL_WORKER_READY=${../../lib/skal/worker-ready.sh} \
      SKAL_WORKER_ENROLL_RETRY=${../../lib/skal/worker-enroll-retry.sh} \
      SKAL_WORKER_LIFECYCLE=${../../lib/skal/worker-lifecycle.py} python3 ${../../tests/test-worker-enroll.py}
      SKAL_WORKER_ENROLL_RETRY=${../../lib/skal/worker-enroll-retry.sh} python3 ${../../tests/test-worker-enroll-retry.py}
      touch "$out"
    '';
  };
}
