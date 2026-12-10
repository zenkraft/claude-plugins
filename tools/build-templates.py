"""Generate the skill's Markdown template files from the sources in template-src/.

The Claude plugin directory accepts only Markdown, text, JSON, YAML and images from
non-verified organisations, so the client templates ship as one Markdown file per source
file, with the code in a single fenced block. The real .py/.ts files stay in template-src/
(outside the plugin), where the tests, ruff, mypy and tsc check them.

Usage:
    python3 tools/build-templates.py           write the Markdown files
    python3 tools/build-templates.py --check   exit 1 if any Markdown file is missing or stale
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "template-src"
DEST = ROOT / "plugins/zenkraft-api/skills/zenkraft-api-integration/templates"
LANG = {".py": "python", ".ts": "typescript"}


def render(src: Path) -> str:
    code = src.read_text(encoding="utf-8")
    fence = "````"
    while fence in code:
        fence += "`"
    return (
        f"# {src.name}\n\n"
        f"Save the code block below as `{src.name}` in your project, then adapt it.\n"
        f"Generated from `template-src/{src.parent.name}/{src.name}` by `tools/build-templates.py`; "
        "do not edit by hand.\n\n"
        f"{fence}{LANG[src.suffix]}\n{code.rstrip()}\n{fence}\n"
    )


def main() -> int:
    check = "--check" in sys.argv[1:]
    expected: dict[Path, str] = {}
    for src in sorted(SRC.glob("*/*")):
        if src.suffix in LANG:
            expected[DEST / src.parent.name / f"{src.stem}.md"] = render(src)
    stale = []
    for path, text in expected.items():
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            continue
        if check:
            stale.append(path.relative_to(ROOT))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path.relative_to(ROOT)}")
    if stale:
        print("stale templates (run python3 tools/build-templates.py):", *stale, sep="\n  ", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
