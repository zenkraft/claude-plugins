#!/usr/bin/env bash
# Repo checks before publishing:
#   1. `claude plugin validate --strict` on the plugin and the marketplace
#   2. skill frontmatter (name matches folder, description present and within limits, size)
#   3. claude.ai / Cowork compatibility (skills only: no bin/, hooks, agents, local MCP, user_config...)
#   4. Claude directory pre-submission rules (name, README, license, file types and sizes)
#   5. forbidden strings: internal hosts and tools, ticket IDs, key-like secrets
#   (also: the plugin's Markdown templates match template-src/, see tools/build-templates.py)
# Usage: tools/validate.sh            (exit 1 on any failure)
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PLUGIN="$ROOT/plugins/zenkraft-api"
fail=0
err() { echo "FAIL: $*" >&2; fail=1; }
ok() { echo "ok:   $*"; }

# 1. Claude Code validation -------------------------------------------------
if command -v claude >/dev/null 2>&1; then
  # Directory listing fields (shown on the plugin's listing page) that this CLI may not know yet:
  # accept "Unknown field" warnings for them only; any other warning still fails.
  LISTING_FIELDS='documentationUrl|supportUrl|privacyPolicyUrl|termsOfServiceUrl'
  strict_validate() {  # $1 path, $2 label
    local out other
    if out=$(claude plugin validate --strict "$1" 2>&1); then
      ok "$2 validate --strict"
    elif other=$(printf '%s\n' "$out" | grep '❯' | grep -vE "❯ (.*→ )?($LISTING_FIELDS): Unknown field"); [ -z "$other" ] \
         && claude plugin validate "$1" >/dev/null 2>&1; then
      ok "$2 validate --strict (only unknown directory listing fields)"
    else
      err "claude plugin validate --strict $1"; printf '%s\n' "$out" >&2
    fi
  }
  strict_validate "$PLUGIN" plugin
  strict_validate "$ROOT" marketplace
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
fail_before_compat=$fail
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
[ $fail -eq "$fail_before_compat" ] && ok "claude.ai compatibility (skills only)"

# 4. Claude directory pre-submission rules -------------------------------------------
# https://claude.com/docs/plugins/pre-submission-checklist (the portal's Validate runs more checks)
python3 - "$PLUGIN" <<'PY' || fail=1
import json, pathlib, re, subprocess, sys
plugin = pathlib.Path(sys.argv[1])
manifest = json.loads((plugin / ".claude-plugin/plugin.json").read_text())
problems = []
name = manifest.get("name", "")
if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) or len(name) > 64:
    problems.append(f"plugin name '{name}' must be kebab-case, at most 64 characters")
reserved = {"claude", "anthropic", "official", "plugin", "mcp", "test"}
if name in reserved or set(name.split("-")) & {"claude", "anthropic", "official"}:
    problems.append(f"plugin name '{name}' uses a reserved word or implies it is official")
for field in ("description", "author", "version"):
    if not manifest.get(field):
        problems.append(f"plugin.json has no {field}")
if not manifest.get("license") and not (plugin / "LICENSE").exists():
    problems.append("no license field in plugin.json and no LICENSE file in the plugin folder")
readme = plugin / "README.md"
words = len(readme.read_text().split()) if readme.exists() else 0
if words < 40:
    problems.append(f"plugin README.md has {words} words (at least 40)")
root = pathlib.Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=plugin,
                                   capture_output=True, text=True, check=True).stdout.strip())
files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", str(plugin)],
                       cwd=root, capture_output=True, check=True).stdout.decode().split("\0")
paths = [pathlib.Path(f) for f in files if f and (root / f).exists()]  # skip uncommitted deletions
if len(paths) > 512:
    problems.append(f"plugin has {len(paths)} files (at most 512)")
ALLOWED = {".md", ".txt", ".json", ".yaml", ".yml", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico"}
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico"}
text_total = 0
for rel in paths:
    f = root / rel
    if f.name in {".DS_Store", "Thumbs.db", "desktop.ini"}:
        problems.append(f"junk file {rel}")
    if f.is_symlink():
        problems.append(f"symlink {rel}")
        continue
    size = f.stat().st_size
    if size > 256 * 1024:
        problems.append(f"{rel} is {size // 1024} KiB (files over 256 KiB are held for review)")
    data = f.read_bytes()
    if b"\0" in data[:8192] and f.suffix.lower() not in IMAGES:
        problems.append(f"binary file {rel} (held for review)")
    # Non-verified organisations: only Markdown, text, JSON, YAML and images (code ships as fenced Markdown).
    if f.name not in {"LICENSE", ".gitignore"} and f.suffix.lower() not in ALLOWED:
        problems.append(f"{rel}: file type not accepted from non-verified organisations")
    if data.startswith(b"#!"):
        problems.append(f"{rel} starts with #!")
    if f.suffix.lower() not in IMAGES:
        text_total += size
        # New plugins: the icon is refused when any text names an image file or points to it.
        for m in re.finditer(rb"[\w./-]+\.(?:png|jpe?g|gif|webp|ico|svg|bmp|tiff?|woff2?|ttf|otf|eot)\b", data, re.I):
            problems.append(f"{rel} names an image or font file: {m.group().decode(errors='replace')}")
if text_total > 500 * 1024:
    problems.append(f"non-image files total {text_total} bytes (at most 500 KiB = 512000)")
if (root / ".gitmodules").exists():
    problems.append("repo uses git submodules")
if problems:
    sys.exit("\n".join(f"FAIL: directory rules: {p}" for p in problems))
print(f"ok:   Claude directory rules ({len(paths)} files, {text_total} of 512000 bytes, README {words} words)")
PY

# Templates: the Markdown copies in the plugin match template-src/ ----------------
python3 "$ROOT/tools/build-templates.py" --check && ok "templates in sync with template-src/" || fail=1

# 5. Forbidden strings (whole repo: it is public) --------------------------------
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
# Lockfiles hold sha512 integrity hashes, not secrets: skip them in this scan only.
KEYFILES=$(echo "$FILES" | grep -vE '(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml)$')
keys=$(echo "$KEYFILES" | xargs grep -noIE '[A-Za-z0-9_-]{40,}' 2>/dev/null \
  | grep -vE ':[a-z0-9_-]+$' | grep -vE ':X{20,}$' | grep -vE ':-{20,}$')
keys2=$(echo "$KEYFILES" | xargs grep -nIiE '(zkkey|api[_-]?key)["'"'"']?\s*[:=]\s*["'"'"'][A-Za-z0-9]{16,}' 2>/dev/null)
[ -z "$keys$keys2" ] && ok "no key-like secrets" || { err "possible secrets:"; printf '%s\n' "$keys" "$keys2" | sed '/^$/d' >&2; }

[ $fail -eq 0 ] && echo "All checks passed." || echo "Validation failed." >&2
exit $fail
