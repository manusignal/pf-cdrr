#!/bin/sh
# Pack a release: the macOS folder, the matching source of everything built from GPL code, and checksums.
#   PCBWORLD_ROOT=/path/to/PCBWorld PYTHON=/path/to/python packaging/release.sh 0.1.0
set -eu
version="${1:?Give a version, such as 0.1.0}"
root="$(cd "$(dirname "$0")/.." && pwd)"
out="$root/dist/release-$version"
[ -z "$(git -C "$root" status --porcelain)" ] || { echo "Commit first. The source must match the package." >&2; exit 1; }
for repo in "$PCBWORLD_ROOT" "$PCBWORLD_ROOT/engine"; do
  [ -z "$(git -C "$repo" status --porcelain --untracked-files=no --ignore-submodules=untracked)" ] || { echo "$repo has changes that are not committed." >&2; exit 1; }
done
rm -rf "$out"
mkdir -p "$out/src"
"$PYTHON" "$root/packaging/build_macos.py" --out "$root/dist/ManuRouter"
tar czf "$out/ManuRouter-$version-macos26-arm64.tar.gz" -C "$root/dist" ManuRouter
git -C "$root" archive --prefix=ManuRouter/ HEAD | tar xf - -C "$out/src"
git -C "$PCBWORLD_ROOT" archive --prefix=PCBWorld/ HEAD | tar xf - -C "$out/src"
git -C "$PCBWORLD_ROOT/engine" archive --prefix=PCBWorld/engine/ HEAD | tar xf - -C "$out/src"
# The KiCad tree as it was compiled, after the engine's patches.
mkdir -p "$out/src/kicad-as-built"
tar cf - --exclude .git -C "$PCBWORLD_ROOT/build_rl/kicad_src" . | tar xf - -C "$out/src/kicad-as-built"
{
  echo "Source for ManuRouter $version."
  echo "ManuRouter            $(git -C "$root" rev-parse HEAD)"
  echo "PCBWorld              $(git -C "$PCBWORLD_ROOT" rev-parse HEAD)"
  echo "PCBWorld Engine       $(git -C "$PCBWORLD_ROOT/engine" rev-parse HEAD)"
  echo "kicad-as-built is KiCad 9.0.8 with the engine's changes, as compiled."
  echo "Build the engine with PCBWorld/engine/build_rl_router.sh, then the package with ManuRouter/packaging/build_macos.py."
} > "$out/src/README.txt"
tar czf "$out/ManuRouter-$version-source.tar.gz" -C "$out/src" .
rm -rf "$out/src"
sum="$(shasum -a 256 "$out/ManuRouter-$version-macos26-arm64.tar.gz" | cut -d' ' -f1)"
sed -e "s/^version=.*/version=$version/" -e "s/^sum=.*/sum=\"\${MANUROUTER_SHA256:-$sum}\"/" "$root/packaging/install.sh" > "$out/install.sh"
grep -q "$sum" "$out/install.sh"
(cd "$out" && shasum -a 256 *.tar.gz install.sh > SHA256SUMS && ls -la && cat SHA256SUMS)
