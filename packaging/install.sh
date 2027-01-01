#!/bin/sh
# Install ManuRouter for the KiCad already on this Mac.
#   curl -fsSL <address>/install.sh | sh
# MANUROUTER_URL and MANUROUTER_SHA256 replace the address and checksum of the release.
set -eu
version=0.1.1
sum="${MANUROUTER_SHA256:-}"  # packaging/release.sh fills this in for a release.
url="${MANUROUTER_URL:-https://github.com/manusignal/pf-cdrr/releases/download/v$version/ManuRouter-$version-macos26-arm64.tar.gz}"
target="${MANUROUTER_HOME:-$HOME/Applications/ManuRouter}"
[ "$(uname -s)-$(uname -m)" = "Darwin-arm64" ] || { echo "This version needs a Mac with Apple silicon." >&2; exit 1; }
major="$(sw_vers -productVersion | cut -d. -f1)"
[ "$major" -ge "${MANUROUTER_MACOS:-26}" ] || { echo "This version needs macOS ${MANUROUTER_MACOS:-26} or later." >&2; exit 1; }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
echo "Downloading ManuRouter..."
curl -fL --progress-bar -o "$work/m.tgz" "$url"
if [ -n "$sum" ]; then
  echo "$sum  $work/m.tgz" | shasum -a 256 -c - >/dev/null || { echo "The download is damaged. Nothing was installed." >&2; exit 1; }
fi
tar xzf "$work/m.tgz" -C "$work"
[ -x "$work/ManuRouter/manurouter" ] || { echo "The download is not a ManuRouter package. Nothing was installed." >&2; exit 1; }
mkdir -p "$(dirname "$target")"
rm -rf "$target.old"
[ ! -e "$target" ] || mv "$target" "$target.old"
mv "$work/ManuRouter" "$target"
rm -rf "$target.old"
"$target/install-plugin"
echo "Done. Open a board in KiCad and press the ManuRouter button."
