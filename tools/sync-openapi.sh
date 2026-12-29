#!/usr/bin/env bash
# Copy the Zenkraft OpenAPI spec into the skill's reference folder, keeping only the
# customer-facing paths in tools/public-paths.txt, dropping schemas no longer referenced,
# replacing servers with the public hosts, and scrubbing non-public examples and fields.
#
# Usage: tools/sync-openapi.sh path/to/openapi.yaml   (or set ZENKRAFT_OPENAPI_SPEC)
# Prints structural checks and a change summary (tools/openapi-check.py) to review before
# updating the reference docs, which are maintained by hand.
# Requires: python3 with PyYAML.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${1:-${ZENKRAFT_OPENAPI_SPEC:-}}"
[ -n "$SRC" ] || { echo "usage: $0 path/to/openapi.yaml" >&2; exit 2; }
DEST="$ROOT/plugins/zenkraft-api/skills/zenkraft-api-integration/reference/openapi.yaml"
PUBLIC="$ROOT/tools/public-paths.txt"

[ -f "$SRC" ] || { echo "source spec not found: $SRC" >&2; exit 1; }

# Keep the current version to summarise what changed (tools/openapi-check.py).
OLD="$(mktemp)"
trap 'rm -f "$OLD"' EXIT
[ -f "$DEST" ] && cp "$DEST" "$OLD" || : > "$OLD"

python3 - "$SRC" "$DEST" "$PUBLIC" <<'PY'
import re
import sys

import yaml

src, dest, public_file = sys.argv[1:4]
spec = yaml.safe_load(open(src))

public = [
    line.strip()
    for line in open(public_file)
    if line.strip() and not line.lstrip().startswith("#")
]
missing = [p for p in public if p not in spec["paths"]]
if missing:
    sys.exit("public paths missing from source spec: " + ", ".join(missing))
skipped = len(spec["paths"]) - len(public)
spec["paths"] = {p: v for p, v in spec["paths"].items() if p in public}

# Error schemas that belong to public endpoints.
PUBLIC_ERROR_SCHEMAS = {
    "error", "ship_error", "shipment_status_error", "rate_error", "shippingaccount_error",
    "track_error", "dopu_error", "pickup_error", "pickup_availability_error", "manifest_error",
    "webhook_error", "return_method_error",
}

# Generic scrubbing rules (kept generic on purpose: this file is public).
NON_PUBLIC_HOST = re.compile(r"https?://test-[\w-]+\.zenkraft\.com")
CALLBACK_EXAMPLE = "https://your-domain.com/zenkraft/webhooks"
IMAGE_FILE_NAME = re.compile(r"\.(?:png|jpe?g|gif|webp|ico|svg|bmp|tiff?)\b", re.IGNORECASE)


def is_private_field(name):
    return name.startswith("sf_")


def scrub(node, key=None):
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            for name in [n for n in props if is_private_field(n)]:
                del props[name]
            if "callback" in props and isinstance(props["callback"], dict) and "example" in props["callback"]:
                props["callback"]["example"] = CALLBACK_EXAMPLE
        if isinstance(node.get("required"), list):
            node["required"] = [r for r in node["required"] if not is_private_field(r)]
        for k, value in list(node.items()):
            node[k] = scrub(value, k)
    elif isinstance(node, list):
        return [scrub(v, key) for v in node]
    elif isinstance(node, str):
        node = NON_PUBLIC_HOST.sub("https://example.com", node)
        node = node.replace("your-domain.com", "example.com")  # RFC 2606 example host
        node = re.sub(r"\binternal (\w+ ID)\b", r"Zenkraft \1", node)
        # The plugin directory refuses the icon when any text names an image file.
        node = IMAGE_FILE_NAME.sub("", node)
    return node


# Public operations return the standard error envelope; drop references to other error schemas.
for item in spec["paths"].values():
    for op in item.values():
        if not isinstance(op, dict):
            continue
        content = op.get("responses", {}).get("400", {}).get("content", {}).get("application/json", {})
        ref = content.get("schema", {}).get("$ref", "")
        if ref and ref.rsplit("/", 1)[-1] not in PUBLIC_ERROR_SCHEMAS:
            content["schema"] = {"$ref": "#/components/schemas/error"}

spec = scrub(spec)

# Corrections where the source spec doesn't match what the API does (verified in the API code).
paths = spec["paths"]

# PATCH /ship (upload trade documents) and PUT /track (push your own checkpoints) exist in the API
# but not in the source spec. Their bodies are NOT wrapped in a root object.
if "/ship" in paths and "patch" not in paths["/ship"]:
    paths["/ship"]["patch"] = {
        "tags": paths["/ship"].get("post", {}).get("tags", []),
        "summary": "Upload trade documents",
        "operationId": "upload_documents",
        "description": "Without tracking_number the documents are stored and their ids returned, to reference "
        "in a later /ship (paperless trade). With tracking_number (and shipping_account) they are sent to the "
        "carrier for that shipment. Carrier support varies.",
        "requestBody": {"required": True, "content": {"application/json": {"schema": {
            "type": "object",
            "required": ["documents"],
            "properties": {
                "tracking_number": {"type": "string"},
                "shipping_account": {"type": "string", "description": "Required with tracking_number"},
                "documents": {"type": "array", "minItems": 1, "items": {
                    "type": "object",
                    "required": ["document", "document_type"],
                    "properties": {
                        "document": {"type": "string", "description": "base64 document"},
                        "document_type": {"type": "string"},
                    },
                }},
            },
        }}}},
        "responses": {
            "200": {"description": "Stored documents (with ids) or the carrier upload result",
                    "content": {"application/json": {"schema": {"type": "object"}}}},
            "400": {"description": "Error", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/error"}}}},
        },
    }
if "/track" in paths and "put" not in paths["/track"]:
    post = paths["/track"].get("post", {})
    paths["/track"]["put"] = {
        "tags": post.get("tags", []),
        "summary": "Push your own tracking checkpoints",
        "operationId": "track_put",
        "description": "Adds checkpoints for a tracking number and sends tracking webhooks. Returns the same shape "
        "as POST /track.",
        "requestBody": {"required": True, "content": {"application/json": {"schema": {
            "type": "object",
            "required": ["tracking_number", "checkpoints"],
            "properties": {
                "tracking_number": {"type": "string"},
                "shipping_account": {"type": "string"},
                "checkpoints": {"type": "array", "minItems": 1, "items": {
                    "type": "object",
                    "required": ["status", "time"],
                    "additionalProperties": False,
                    "properties": {
                        "description": {"type": "string"},
                        "status": {"type": "string"},
                        "status_code": {"type": "string"},
                        "tracking_stage": {"type": "string"},
                        "time": {"type": "string"},
                        "pod": {"type": "array", "items": {}},
                        "location": {"type": "object", "properties": {
                            k: {"type": "string"} for k in ("city", "state", "postal_code", "country")
                        }},
                    },
                }},
            },
        }}}},
        "responses": post.get("responses", {}),
    }

# POST /location answers 201, not 200.
loc_post = paths.get("/location", {}).get("post")
if loc_post and "200" in loc_post.get("responses", {}) and "201" not in loc_post["responses"]:
    loc_post["responses"]["201"] = loc_post["responses"].pop("200")
# GET /shipments wraps the list in {"shipments": [...]} and is paginated (page, page_size <= 100).
shipments_get = spec["paths"].get("/shipments", {}).get("get")
if shipments_get:
    ok = shipments_get["responses"]["200"]["content"]["application/json"]
    if ok["schema"].get("type") == "array":
        ok["schema"] = {"type": "object", "required": ["shipments"], "properties": {"shipments": ok["schema"]}}
    names = {p.get("name") for p in shipments_get.get("parameters", [])}
    for name, desc, extra in (
        ("page", "Page number, starting at 1", {"minimum": 1, "default": 1}),
        ("page_size", "Items per page", {"minimum": 1, "maximum": 100, "default": 20}),
    ):
        if name not in names:
            shipments_get.setdefault("parameters", []).append(
                {"in": "query", "name": name, "required": False, "schema": {"type": "integer", **extra}, "description": desc}
            )

# Only the public production hosts are published.
spec["servers"] = [
    {"url": "https://api.zenkraft.com/", "description": "Production (US)"},
    {"url": "https://api.eu.zenkraft.com/", "description": "Production (EU)"},
]

# Drop schemas that are no longer reachable from the remaining paths.
schemas = spec.get("components", {}).get("schemas", {})


def refs(node, out):
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            out.add(ref.rsplit("/", 1)[1])
        for v in node.values():
            refs(v, out)
    elif isinstance(node, list):
        for v in node:
            refs(v, out)


reachable, frontier = set(), set()
refs(spec["paths"], frontier)
while frontier:
    name = frontier.pop()
    if name in reachable or name not in schemas:
        continue
    reachable.add(name)
    refs(schemas[name], frontier)

removed = sorted(set(schemas) - reachable)
spec["components"]["schemas"] = {k: v for k, v in schemas.items() if k in reachable}

# Drop tags that no remaining operation uses.
used_tags = {
    t
    for item in spec["paths"].values()
    for op in item.values()
    if isinstance(op, dict)
    for t in op.get("tags", [])
}
if "tags" in spec:
    spec["tags"] = [t for t in spec["tags"] if t.get("name") in used_tags]

header = (
    "# Generated by tools/sync-openapi.sh from the Zenkraft API spec. Do not edit by hand.\n"
    "# Covers the customer-facing endpoints. The carrier meta endpoints are documented in\n"
    "# carriers-and-meta.md.\n"
)
with open(dest, "w") as fh:
    fh.write(header)
    yaml.safe_dump(spec, fh, sort_keys=False, allow_unicode=True, width=100)

print(f"wrote {dest}: {len(spec['paths'])} public paths ({skipped} left out), "
      f"{len(reachable)} schemas ({len(removed)} unreferenced removed)")
PY

# Cut the text size for the Claude plugin directory (also lists error codes missing from errors.md).
python3 "$ROOT/tools/compact-openapi.py" "$DEST"

# Structural checks on the result, and a change summary for review.
if [ -s "$OLD" ]; then
  python3 "$ROOT/tools/openapi-check.py" "$DEST" "$OLD"
else
  python3 "$ROOT/tools/openapi-check.py" "$DEST"
fi
