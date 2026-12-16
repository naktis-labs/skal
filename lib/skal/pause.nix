# SPDX-License-Identifier: MPL-2.0
{ pkgs, kubernetes }:
# Compile only the upstream pause program, not another Kubernetes binary set.
pkgs.pkgsStatic.stdenv.mkDerivation {
  pname = "skal-pause";
  version = kubernetes.version;
  inherit (kubernetes) src;
  dontUnpack = true;
  buildPhase = ''
    runHook preBuild
    "$CC" -Os -static -o pause "$src/build/pause/linux/pause.c"
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    install -Dm755 pause "$out/bin/pause"
    runHook postInstall
  '';
  meta.mainProgram = "pause";
}
