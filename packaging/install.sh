#!/bin/sh
# Install ManuRouter for the KiCad already on this Mac.
#   curl -fsSL <address>/install.sh | sh
# Set MANUROUTER_URL to the packaged .tar.gz. MANUROUTER_SHA256 checks it when given.
set -eu
url="${MANUROUTER_URL:?No release address is set yet.}"
target="${MANUROUTER_HOME:-$HOME/Applications/ManuRouter}"
[ "$(uname -s)-$(uname -m)" = "Darwin-arm64" ] || { echo "This version needs a Mac with Apple silicon." >&2; exit 1; }
major="$(sw_vers -productVersion | cut -d. -f1)"
[ "$major" -ge "${MANUROUTER_MACOS:-26}" ] || { echo "This version needs macOS ${MANUROUTER_MACOS:-26} or later." >&2; exit 1; }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
echo "Downloading ManuRouter..."
curl -fL --progress-bar -o "$work/m.tgz" "$url"
if [ -n "${MANUROUTER_SHA256:-}" ]; then
  echo "$MANUROUTER_SHA256  $work/m.tgz" | shasum -a 256 -c - >/dev/null || { echo "The download is damaged. Nothing was installed." >&2; exit 1; }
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
