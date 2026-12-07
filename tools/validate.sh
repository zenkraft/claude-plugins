#!/usr/bin/env bash
# Repo checks before publishing:
#   1. `claude plugin validate --strict` on the plugin and the marketplace
#   2. skill frontmatter (name matches folder, description present and within limits, size)
#   3. claude.ai / Cowork compatibility (skills only: no bin/, hooks, agents, local MCP, user_config...)
#   4. forbidden strings: internal hosts and tools, ticket IDs, key-like secrets
# Usage: tools/validate.sh            (exit 1 on any failure)
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PLUGIN="$ROOT/plugins/zenkraft-api"
fail=0
err() { echo "FAIL: $*" >&2; fail=1; }
ok() { echo "ok:   $*"; }

# 1. Claude Code validation -------------------------------------------------
if command -v claude >/dev/null 2>&1; then
  claude plugin validate --strict "$PLUGIN" >/dev/null && ok "plugin validate --strict" || err "claude plugin validate --strict $PLUGIN"
  claude plugin validate --strict "$ROOT" >/dev/null && ok "marketplace validate --strict" || err "claude plugin validate --strict (marketplace)"
else
  err "claude CLI not found: install Claude Code to run 'claude plugin validate'"
fi

# 2. Skill frontmatter --------------------------------------------------------
for skill_md in "$PLUGIN"/skills/*/SKILL.md; do
  python3 - "$skill_md" <<'PY' || fail=1
import re, sys, pathlib
path = pathlib.Path(sys.argv[1])
text = path.read_text()
problems = []
m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
if not m:
    sys.exit(f"FAIL: {path}: missing YAML frontmatter")
fm = dict(re.findall(r"^([a-z_-]+):\s*(.*)$", m.group(1), re.M))
name, desc = fm.get("name", ""), fm.get("description", "")
folder = path.parent.name
if name != folder:
    problems.append(f"name '{name}' != folder '{folder}'")
if not re.fullmatch(r"[a-z0-9-]{1,64}", name) or "anthropic" in name or "claude" in name:
    problems.append(f"invalid skill name '{name}'")
if not desc:
    problems.append("description missing")
if len(desc) > 1024:
    problems.append(f"description is {len(desc)} chars (max 1024)")
if "<" in desc or ">" in desc:
    problems.append("description must not contain angle brackets")
if "Zenkraft" not in desc:
    problems.append("description must name Zenkraft")
lines = text.count("\n")
if lines > 400:
    problems.append(f"SKILL.md has {lines} lines (keep under ~400)")
for ref in sorted(set(re.findall(r"`((?:reference|templates)/[^`*]+?)`", text))):
    if not (path.parent / ref).exists():
        problems.append(f"SKILL.md points to missing file {ref}")
if problems:
    sys.exit("\n".join(f"FAIL: {path.name}: {p}" for p in problems))
print(f"ok:   {folder}: frontmatter, {len(desc)}-char description, {lines} lines, links resolve")
PY
done

# 3. claude.ai / Cowork compatibility ------------------------------------------
for forbidden in bin hooks agents output-styles commands; do
  hits=$(find "$PLUGIN" -type d -name "$forbidden" -not -path '*/node_modules/*')
  [ -z "$hits" ] || err "plugin contains a '$forbidden/' directory: $hits"
done
for forbidden_file in .mcp.json .lsp.json hooks.json; do
  hits=$(find "$PLUGIN" -name "$forbidden_file")
  [ -z "$hits" ] || err "plugin contains $forbidden_file (only a remote https MCP server is allowed): $hits"
done
if grep -rqE '"(hooks|agents|commands|mcpServers|lspServers|outputStyles|userConfig)"' "$PLUGIN/.claude-plugin/plugin.json"; then
  err "plugin.json declares components not supported on claude.ai"
fi
grep -rq 'user_config' "$PLUGIN" && err "plugin references \${user_config.*}"
[ $fail -eq 0 ] && ok "claude.ai compatibility (skills only)"

# 4. Forbidden strings (whole repo: it is public) --------------------------------
cd "$ROOT"
FILES=$(git ls-files --cached --others --exclude-standard | grep -v -e '^tools/validate.sh$' -e '^dist/')
# Generic checks live here. Organisation-specific terms (internal hosts, tools, ticket keys)
# are read from tools/forbidden-patterns.local (one extended regex per line, gitignored),
# so this public script does not list them.
PATTERN='\.internal\b|localhost:[0-9]+|BEGIN [A-Z ]*PRIVATE KEY|AKIA[0-9A-Z]{16}'
LOCAL="$ROOT/tools/forbidden-patterns.local"
if [ -f "$LOCAL" ]; then
  extra=$(grep -vE '^\s*(#|$)' "$LOCAL" | paste -sd'|' -)
  [ -n "$extra" ] && PATTERN="$PATTERN|$extra"
else
  echo "warn: $LOCAL not found; only generic forbidden-string checks ran" >&2
fi
hits=$(echo "$FILES" | grep -v -e '^tools/forbidden-patterns.local$' | xargs grep -nIiE "$PATTERN" 2>/dev/null)
[ -z "$hits" ] && ok "no forbidden strings" || { err "forbidden strings:"; echo "$hits" >&2; }

# API keys are long mixed-case alphanumerics; 32-char hex example IDs from the spec are allowed.
keys=$(echo "$FILES" | xargs grep -noIE '[A-Za-z0-9_-]{40,}' 2>/dev/null \
  | grep -vE ':[a-z0-9_-]+$' | grep -vE ':X{20,}$' | grep -vE ':-{20,}$')
keys2=$(echo "$FILES" | xargs grep -nIiE '(zkkey|api[_-]?key)["'"'"']?\s*[:=]\s*["'"'"'][A-Za-z0-9]{16,}' 2>/dev/null)
[ -z "$keys$keys2" ] && ok "no key-like secrets" || { err "possible secrets:"; printf '%s\n' "$keys" "$keys2" | sed '/^$/d' >&2; }

[ $fail -eq 0 ] && echo "All checks passed." || echo "Validation failed." >&2
exit $fail
