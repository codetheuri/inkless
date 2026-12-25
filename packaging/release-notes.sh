#!/usr/bin/env bash
# Prints the release notes for a version: its section of CHANGELOG.md, then
# how to install it.
set -euo pipefail

VERSION="$1"
CHANGELOG="$(dirname "$(dirname "$(realpath "${BASH_SOURCE[0]}")")")/CHANGELOG.md"
NOTES="$(awk -v heading="## $VERSION" '
  $0 == heading || index($0, heading " ") == 1 { found = 1; next }
  /^## / { found = 0 }
  found' "$CHANGELOG")"
if [ -z "$NOTES" ]; then
  echo "CHANGELOG.md has nothing about $VERSION" >&2
  exit 1
fi
cat <<NOTES
$NOTES

## Install

On Ubuntu 24.04, Debian 13, Mint 22, Kali or newer, download the \`.deb\` below, then:

\`\`\`sh
sudo apt install ./inkless_${VERSION}_all.deb
\`\`\`

For other distributions, see the [README](https://github.com/codetheuri/inkless#install).
NOTES
