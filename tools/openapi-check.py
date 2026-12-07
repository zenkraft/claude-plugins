#!/usr/bin/env python3
"""Check the bundled OpenAPI spec and summarise changes between two versions of it.

    tools/openapi-check.py NEW.yaml               structural checks only
    tools/openapi-check.py NEW.yaml OLD.yaml      structural checks + change summary (OLD -> NEW)

Structural checks: OpenAPI 3 top-level keys, every $ref resolves, every operation has responses,
security scheme present. The change summary lists, for a human to review before updating the
reference docs: added/removed operations, request-body required fields, enum values, security
schemes, error codes found in examples/enums, and servers. Changes that usually need customer
migration notes are marked [BREAKING?].

Exit code: 1 if a structural check fails, else 0. Requires PyYAML.
"""

from __future__ import annotations

import re
import sys
from typing import Any

import yaml

METHODS = ("get", "post", "put", "patch", "delete")
ERROR_CODE = re.compile(
    r"\b(?:carrier|schema|ship|shipping|request|missing|wrong|account|email|invalid|unexpected"
    r"|webhook|return|manifest|location|shipment|document|rate|api)_[a-z_]+\b"
)


def load(path: str) -> dict[str, Any]:
    with open(path) as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        sys.exit(f"{path}: not a YAML mapping")
    return data


def resolve(spec: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        return None
    node: Any = spec
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def walk(node: Any, path: str = "#"):
    yield path, node
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk(v, f"{path}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, f"{path}/{i}")


def structural_problems(spec: dict[str, Any]) -> list[str]:
    problems = []
    if not str(spec.get("openapi", "")).startswith("3."):
        problems.append("openapi version is not 3.x")
    for key in ("info", "paths", "components"):
        if key not in spec:
            problems.append(f"missing top-level '{key}'")
    for where, node in walk(spec):
        if isinstance(node, dict) and isinstance(node.get("$ref"), str):
            if resolve(spec, node["$ref"]) is None:
                problems.append(f"unresolved $ref {node['$ref']} at {where}")
    for path, item in spec.get("paths", {}).items():
        for method in METHODS:
            op = item.get(method)
            if isinstance(op, dict) and not op.get("responses"):
                problems.append(f"{method.upper()} {path} has no responses")
    if not spec.get("components", {}).get("securitySchemes"):
        problems.append("no securitySchemes")
    return problems


def operations(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        f"{m.upper()} {p}": op
        for p, item in spec.get("paths", {}).items()
        for m in METHODS
        if isinstance(op := item.get(m), dict)
    }


def deref(spec: dict[str, Any], node: Any, depth: int = 0) -> Any:
    while isinstance(node, dict) and "$ref" in node and depth < 20:
        node = resolve(spec, node["$ref"])
        depth += 1
    return node


def required_fields(
    spec: dict[str, Any], schema: Any, prefix: str = "", depth: int = 0
) -> set[str]:
    schema = deref(spec, schema)
    if not isinstance(schema, dict) or depth > 6:
        return set()
    out = {f"{prefix}{r}" for r in schema.get("required", []) if isinstance(r, str)}
    for name, sub in (schema.get("properties") or {}).items():
        out |= required_fields(spec, sub, f"{prefix}{name}.", depth + 1)
    for sub in schema.get("allOf", []) or []:
        out |= required_fields(spec, sub, prefix, depth + 1)
    items = schema.get("items")
    if items is not None:
        out |= required_fields(spec, items, f"{prefix}[].", depth + 1)
    return out


def body_required(spec: dict[str, Any], op: dict[str, Any]) -> set[str]:
    content = (op.get("requestBody") or {}).get("content", {}).get("application/json", {})
    return required_fields(spec, content.get("schema"))


def enums(spec: dict[str, Any]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for where, node in walk(spec.get("components", {}).get("schemas", {}), "#/components/schemas"):
        if isinstance(node, dict) and isinstance(node.get("enum"), list):
            out[where] = {str(v) for v in node["enum"]}
    return out


def error_codes(spec: dict[str, Any]) -> set[str]:
    codes: set[str] = set()
    for _, node in walk(spec):
        if isinstance(node, dict) and isinstance(node.get("code"), dict):
            for key in ("example", "enum"):
                val = node["code"].get(key)
                vals = val if isinstance(val, list) else [val]
                codes |= {v for v in vals if isinstance(v, str) and ERROR_CODE.fullmatch(v)}
    return codes


def diff(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    old_ops, new_ops = operations(old), operations(new)
    for op in sorted(old_ops.keys() - new_ops.keys()):
        lines.append(f"[BREAKING?] removed operation {op}")
    for op in sorted(new_ops.keys() - old_ops.keys()):
        lines.append(f"added operation {op}")
    for op in sorted(old_ops.keys() & new_ops.keys()):
        before, after = body_required(old, old_ops[op]), body_required(new, new_ops[op])
        for f in sorted(after - before):
            lines.append(f"[BREAKING?] {op}: newly required request field {f}")
        for f in sorted(before - after):
            lines.append(f"{op}: request field no longer required {f}")
        if set(old_ops[op].get("responses", {})) != set(new_ops[op].get("responses", {})):
            lines.append(
                f"{op}: response statuses {sorted(old_ops[op].get('responses', {}))} -> "
                f"{sorted(new_ops[op].get('responses', {}))}"
            )
    old_enums, new_enums = enums(old), enums(new)
    for where in sorted(old_enums.keys() & new_enums.keys()):
        removed, added = old_enums[where] - new_enums[where], new_enums[where] - old_enums[where]
        if removed:
            lines.append(f"[BREAKING?] enum values removed at {where}: {sorted(removed)}")
        if added:
            lines.append(f"enum values added at {where}: {sorted(added)}")
    if old.get("components", {}).get("securitySchemes") != new.get("components", {}).get(
        "securitySchemes"
    ):
        lines.append("[BREAKING?] authentication (securitySchemes) changed")
    if old.get("security") != new.get("security"):
        lines.append("[BREAKING?] global security requirement changed")
    old_codes, new_codes = error_codes(old), error_codes(new)
    if old_codes - new_codes:
        lines.append(f"error codes no longer mentioned: {sorted(old_codes - new_codes)}")
    if new_codes - old_codes:
        lines.append(
            f"new error codes mentioned: {sorted(new_codes - old_codes)} (add them to errors.md)"
        )
    if old.get("servers") != new.get("servers"):
        lines.append("servers changed")
    return lines


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__)
        return 2
    new = load(argv[1])
    problems = structural_problems(new)
    for p in problems:
        print(f"FAIL: {p}")
    if not problems:
        print(
            f"ok:   {argv[1]}: structure, $refs and responses ({len(operations(new))} operations)"
        )
    if len(argv) == 3:
        changes = diff(load(argv[2]), new)
        print("Changes (old -> new):" if changes else "No API contract changes detected.")
        for line in changes:
            print(f"  - {line}")
        if changes:
            print(
                "Review these against reference/*.md before publishing; nothing there is updated automatically."
            )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
