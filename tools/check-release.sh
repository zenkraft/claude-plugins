#!/usr/bin/env bash
# Release rules for a change, compared with a base ref (default origin/main):
#   - plugin.json and marketplace.json carry the same version, in X.Y.Z form
#   - if the plugin or the marketplace changed, the version is raised (Claude Code and the
#     Claude directory only pick up a new plugin version)
#   - a raised version is higher than the base, has a dated CHANGELOG entry and no tag yet
# Set SKIP_VERSION_BUMP=1 to allow plugin changes without a release (CI sets it from the
# `skip-release` pull request label); the changes then ship with the next version bump.
# Usage: tools/check-release.sh [base-ref]
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
BASE="${1:-origin/main}"
PLUGIN_JSON=plugins/zenkraft-api/.claude-plugin/plugin.json
MARKET_JSON=.claude-plugin/marketplace.json
fail=0
err() { echo "FAIL: $*" >&2; fail=1; }
ok() { echo "ok:   $*"; }

git rev-parse -q --verify "$BASE^{commit}" >/dev/null || { echo "FAIL: base ref $BASE not found (git fetch?)" >&2; exit 1; }

plugin_version() { jq -r .version; }
market_version() { jq -r '.plugins[] | select(.name == "zenkraft-api") | .version'; }

new=$(plugin_version <"$PLUGIN_JSON")
new_market=$(market_version <"$MARKET_JSON")
old=$(git show "$BASE:$PLUGIN_JSON" 2>/dev/null | plugin_version)
old=${old:-0.0.0} # first release: nothing on the base yet

[[ "$new" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] && ok "version $new is X.Y.Z" || err "plugin.json version '$new' is not X.Y.Z"
[ "$new" = "$new_market" ] && ok "plugin.json and marketplace.json both say $new" \
  || err "plugin.json version $new != marketplace.json version $new_market"

# Files that reach users: the plugin itself and the marketplace entry.
changed=$(git diff --name-only "$BASE"...HEAD -- plugins/ .claude-plugin/)

if [ "$new" = "$old" ]; then
  if [ -z "$changed" ]; then
    ok "no plugin changes, no version bump needed"
  elif [ "${SKIP_VERSION_BUMP:-0}" = 1 ]; then
    echo "warn: plugin changed without a version bump (skip-release): ships with the next release" >&2
  else
    err "plugin files changed but the version is still $new. Bump it in $PLUGIN_JSON and $MARKET_JSON,
      or add the 'skip-release' label to ship these changes with a later release. Changed:
$(echo "$changed" | sed 's/^/        /')"
  fi
else
  if python3 -c 'import sys; a,b=(tuple(map(int,v.split("."))) for v in sys.argv[1:]); sys.exit(not b>a)' "$old" "$new" 2>/dev/null; then
    ok "version raised $old -> $new"
  else
    err "version $new is not higher than $old on $BASE"
  fi
  if grep -qE "^## \[$(echo "$new" | sed 's/\./\\./g')\] - [0-9]{4}-[0-9]{2}-[0-9]{2}\s*$" CHANGELOG.md; then
    ok "CHANGELOG.md has a dated entry for $new"
  else
    err "CHANGELOG.md needs an entry '## [$new] - YYYY-MM-DD' (the release goes out when this merges)"
  fi
  if git ls-remote --exit-code --tags origin "refs/tags/v$new" >/dev/null 2>&1 \
    || git rev-parse -q --verify "refs/tags/v$new" >/dev/null; then
    err "tag v$new already exists: pick a new version"
  else
    ok "tag v$new is free"
  fi
fi

[ $fail -eq 0 ] && echo "Release checks passed." || echo "Release checks failed." >&2
exit $fail
