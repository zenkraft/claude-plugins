#!/usr/bin/env bash
# Print the CHANGELOG.md entry for a version, without its heading. Fails if there is none.
# Usage: tools/release-notes.sh X.Y.Z
set -euo pipefail

VERSION="${1:?usage: $0 X.Y.Z}"
CHANGELOG="$(cd "$(dirname "$0")/.." && pwd)/CHANGELOG.md"

notes=$(awk -v heading="## [$VERSION]" '
  index($0, "## [") == 1 { found = index($0, heading) == 1; next }
  found
' "$CHANGELOG")
[ -n "$notes" ] || { echo "no CHANGELOG.md entry for $VERSION" >&2; exit 1; }
printf '%s\n' "$notes" | sed '/./,$!d'
