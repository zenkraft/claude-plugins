#!/usr/bin/env bash
# Run the skill eval suite (tools/evals) against a temporary copy of the plugin,
# so eval files never ship inside the plugin. Cases allow only Read/Glob/Grep/Skill:
# no shell, no network, the way claude.ai chat without code execution runs the skill.
#
# Usage: tools/run-evals.sh [extra `claude plugin eval` flags, e.g. --runs 1 --case 'neg-*']
# Costs model usage on your account: each case runs a full Claude session per run.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

cp -R "$ROOT/plugins/zenkraft-api" "$TMP/zenkraft-api"
cp -R "$ROOT/tools/evals" "$TMP/zenkraft-api/evals"
mkdir -p "$ROOT/dist/evals"

claude plugin eval "$TMP/zenkraft-api" \
  --trust-plugin --no-publish \
  --output-dir "$ROOT/dist/evals" \
  --report "$ROOT/dist/evals/report.html" \
  "$@"
