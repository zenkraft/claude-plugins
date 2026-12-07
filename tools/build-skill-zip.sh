#!/usr/bin/env bash
# Build dist/zenkraft-api-integration.zip for claude.ai (Customize > Skills > Upload)
# or for org admins to provision. The zip contains one folder named after the skill,
# with SKILL.md at the root of that folder.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SKILL=zenkraft-api-integration
SRC="$ROOT/plugins/zenkraft-api/skills"
OUT="$ROOT/dist/$SKILL.zip"

[ -f "$SRC/$SKILL/SKILL.md" ] || { echo "missing $SRC/$SKILL/SKILL.md" >&2; exit 1; }

mkdir -p "$ROOT/dist"
rm -f "$OUT"
# Only files git would publish (tracked or new, never ignored caches or local junk).
# Skip files deleted from the working tree but not yet committed.
(cd "$SRC" && git ls-files --cached --others --exclude-standard -- "$SKILL" \
  | while IFS= read -r f; do [ -e "$f" ] && printf '%s\n' "$f"; done | zip -q -X "$OUT" -@)

unzip -Z1 "$OUT" | grep -x "$SKILL/SKILL.md" >/dev/null || { echo "SKILL.md not at $SKILL/SKILL.md in zip" >&2; exit 1; }
echo "built $OUT ($(du -h "$OUT" | cut -f1), $(unzip -Z1 "$OUT" | grep -vc '/$') files)"
