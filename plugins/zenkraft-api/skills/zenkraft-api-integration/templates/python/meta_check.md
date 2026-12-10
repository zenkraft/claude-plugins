# meta_check.py

Save the code block below as `meta_check.py` in your project, then adapt it.
Generated from `template-src/python/meta_check.py` by `tools/build-templates.py`; do not edit by hand.

````python
"""Offline check of a Zenkraft ``/ship`` or ``/rate`` shipment against a carrier meta snapshot.

Stdlib only, Python 3.10+. Nothing here calls the network.

    meta = client.carrier_meta("ups_rest")          # GET /meta/carrier/ups_rest (or a saved copy)
    report = check_shipment(meta, body["shipment"], operation="ship")
    if not report.ok:
        print(report.summary())

What a passing report means
---------------------------
Passing means the payload is consistent with *this meta snapshot* only. It does not mean the
carrier will accept the shipment: account permissions, lane/service availability, carrier
business rules, account rules and defaults Zenkraft applies server-side, and anything the meta
does not describe are not checked. Meta changes over time: fetch it live (and cache it) rather
than relying on an old snapshot.

Severities
----------
``error``    Zenkraft itself would reject the request (or, for an unknown reference type, silently
             change it), based on how the API validates against this meta.
``warning``  Zenkraft will not reject it, but the carrier may (for example a conditional field
             whose dependency Zenkraft does not enforce, or a label size outside the meta list).
``info``     Context only.

Where each meta ``node`` goes in the shipment (same mapping the API uses to build its schema)
---------------------------------------------------------------------------------------------
=================  ==========================================================================
``node``           JSON location
=================  ==========================================================================
``shipment``       ``shipment.<slug>``
``package``        ``shipment.packages[i].<slug>`` (every package)
``customs_item``   ``shipment.customs_items[i].<slug>`` (every customs item)
``sender``         ``shipment.sender.<slug>``
``recipient``      ``shipment.recipient.<slug>``
``document``       ``shipment.documents[i].<slug>``
``notification``   inside ``shipment.notifications[]`` entries (not checked here)
=================  ==========================================================================

``address_fields`` have no node of their own: each entry applies to both ``sender`` and
``recipient``.

Which field lists apply
-----------------------
* ``custom_fields``, ``billing_fields``, ``address_fields``, ``document_fields``: always. On
  ``/ship`` a field with ``required: true`` and no ``dependency`` is required; on ``/rate``
  nothing from these lists is required (types and limits still apply).
* ``customs``: on ``/ship`` when the meta has ``customs_items_required: true`` or the shipment
  crosses a customs border (see :func:`is_international_customs`: US customs zone US/PR/VI,
  EU members plus MC/SM/AD/VA treated as one zone, GB<->Northern Ireland postcodes ``BT``);
  on ``/rate`` when sender and recipient countries differ, never required. A required
  ``customs_item`` field also makes ``customs_items`` itself required.
* Fields of a selected shipment-level special service: required when ``required: true`` (also
  on ``/rate``). Fields of a selected package-level special service: required in each package
  that lists the service. The API applies that per-package rule for only one such service (the
  last one with fields, in meta order); the others are reported as warnings.

Conditional fields (``dependency``)
-----------------------------------
``dependency`` is a list. Each entry is checked on its own, so any one entry that matches makes
the field conditionally required (OR). An entry is ``{node, related_slug, conditions_type,
conditions_value | conditions_values, required?}``:

* The object to look in is chosen by the entry's ``node``: ``shipment``; each package
  (``package``); ``sender`` / ``recipient``; each customs item (``customs_item``, only for
  international shipments). Any other node is never evaluated.
* The entry triggers only when ``related_slug`` is a key in that object and the condition holds.
  The compared value is ``conditions_values`` if present, else ``conditions_value``:
  ``equals`` -> value == actual, ``not_equals`` -> value != actual, ``anyOf`` -> actual in value
  (a substring test if the value is a string).
* ``is_international`` triggers when ``conditions_value == (sender country != recipient
  country)``. Meta often has ``"conditions_value": ""``, which never equals a boolean, so the
  API never enforces those; this checker reports them as warnings for international shipments.
* When triggered: with ``required: true`` on the entry, the field slug must be a key of the same
  looked-up object. Otherwise a field whose own ``required`` is ``false`` counts as present
  (not enforced), and a field with ``required: true`` (or no ``required`` key) must be present
  at its own node; for a ``package`` field that means every package that has the related key of
  any of the field's dependencies must also have the field.
* The API enforces this only for ``billing_fields``, ``custom_fields`` and ``customs`` on
  ``/ship`` (``schema_field_required``, or ``api_exception`` for ``is_international``).
  Anything else that matches (``/rate``, special-service fields, address fields, entries the API
  treats as present) is reported as a warning when the field is actually missing.
* Unknown ``conditions_type`` values or malformed entries are reported as an "unrecognised
  dependency" warning; this module never raises on odd meta.

``alias`` keys in meta (alternative field names / option values) are honoured on ``/ship``,
where the API renames them before validating; ``/rate`` does not rename them.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

__all__ = [
    "CheckReport",
    "Issue",
    "MetaInfo",
    "check_shipment",
    "is_international",
    "is_international_customs",
    "load_meta_snapshot",
    "meta_info",
]

Severity = Literal["error", "warning", "info"]
Operation = Literal["ship", "rate"]

_ENFORCED_DEPENDENCY_SECTIONS = ("billing_fields", "custom_fields", "customs")
_KNOWN_OPERATORS = ("equals", "not_equals", "anyOf", "is_international")
_LIST_NODES = {"package": "packages", "customs_item": "customs_items", "document": "documents"}
_TIME_PATTERN = re.compile(r"^(2[0-3]|[01]?[0-9]):([0-5]?[0-9])$")
_US_CUSTOMS_ZONE = frozenset({"US", "PR", "VI"})
_EU_LIKE = frozenset(
    [
        "BE",
        "BG",
        "HR",
        "CZ",
        "DK",
        "DE",
        "EE",
        "IE",
        "EL",
        "ES",
        "FR",
        "GR",
        "IT",
        "CY",
        "LV",
        "LT",
        "LU",
        "HU",
        "MT",
        "NL",
        "AT",
        "PL",
        "PT",
        "RO",
        "SI",
        "SK",
        "FI",
        "SE",
        "MC",
        "SM",
        "AD",
        "VA",
    ]
)
_CARRIER_MAY = "Zenkraft won't reject this, but the carrier may."


@dataclass(frozen=True)
class Issue:
    severity: Severity
    path: str
    message: str
    code: str

    def __str__(self) -> str:
        return f"[{self.severity}] {self.path}: {self.message} ({self.code})"


@dataclass
class CheckReport:
    carrier: str | None
    operation: Operation
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def ok(self) -> bool:
        """True when nothing would be rejected by Zenkraft according to this meta snapshot."""
        return not self.errors

    def summary(self) -> str:
        name = self.carrier or "unknown carrier"
        head = (
            f"/{self.operation} check against {name} meta: {len(self.errors)} error(s), "
            f"{len(self.warnings)} warning(s)."
        )
        lines = [head, *(f"  {issue}" for issue in self.issues)]
        lines.append(
            "Passing means consistent with this meta snapshot only. It does not check account "
            "permissions, lane or service availability, carrier business rules, or server-side "
            "account rules, and does not mean the carrier will accept the shipment."
        )
        return "\n".join(lines)


@dataclass(frozen=True)
class MetaInfo:
    name: str | None
    has_test_server: bool
    multi_package: bool
    deprecated_by: str | None
    service_type_in_rate: bool
    customs_items_required: bool


def meta_info(meta: Mapping[str, Any]) -> MetaInfo:
    """Top-level facts worth knowing before building requests for a carrier."""
    deprecated = meta.get("deprecated_by")
    return MetaInfo(
        name=meta.get("name") if isinstance(meta.get("name"), str) else None,
        has_test_server=bool(meta.get("has_test_server", False)),
        multi_package=bool(meta.get("multi_package", False)),
        deprecated_by=deprecated if isinstance(deprecated, str) and deprecated else None,
        service_type_in_rate=bool(meta.get("service_type_in_rate", False)),
        customs_items_required=bool(meta.get("customs_items_required", False)),
    )


def load_meta_snapshot(source: str | Path | Mapping[str, Any]) -> dict[str, Any]:
    """Load meta from a file path or dict; unwraps ``{"_snapshot": ..., "meta": {...}}`` fixtures."""
    if isinstance(source, Mapping):
        doc: Any = dict(source)
    else:
        doc = json.loads(Path(source).read_text(encoding="utf-8"))
    if isinstance(doc, dict) and "_snapshot" in doc and isinstance(doc.get("meta"), dict):
        doc = doc["meta"]
    if not isinstance(doc, dict):
        raise TypeError("carrier meta must be a JSON object")
    return doc


def is_international(shipment: Mapping[str, Any]) -> bool:
    """Sender and recipient countries differ (what dependency checks use)."""
    try:
        return bool(shipment["sender"]["country"] != shipment["recipient"]["country"])
    except (KeyError, TypeError):
        return False


def _eu_international(shipment: Mapping[str, Any]) -> bool:
    s, r = shipment["sender"], shipment["recipient"]
    if s["country"] in _EU_LIKE and r["country"] in _EU_LIKE:
        return False
    if s["country"] in _EU_LIKE and r["country"] == "GB":
        return not str(r["postal_code"]).startswith("BT")
    if r["country"] in _EU_LIKE and s["country"] == "GB":
        return not str(s["postal_code"]).startswith("BT")
    return is_international(shipment)


def is_international_customs(shipment: Mapping[str, Any]) -> bool:
    """Whether ``/ship`` adds the ``customs`` fields (crosses a customs border)."""
    try:
        s, r = shipment["sender"], shipment["recipient"]
        if r["country"] in _US_CUSTOMS_ZONE or s["country"] in _US_CUSTOMS_ZONE:
            return (r["country"] in _US_CUSTOMS_ZONE) ^ (s["country"] in _US_CUSTOMS_ZONE)
        if s["country"] == "GB" and r["country"] == "GB" and shipment.get("customs_items"):
            sender_ni = str(s["postal_code"]).upper().startswith("BT")
            recipient_ni = str(r["postal_code"]).upper().startswith("BT")
            return sender_ni ^ recipient_ni
        return _eu_international(shipment)
    except (KeyError, TypeError, AttributeError):
        return False


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _field_list(meta: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    return _dicts(meta.get(key))


def _slugs(items: Any) -> list[str]:
    return [i["slug"] for i in _dicts(items) if isinstance(i.get("slug"), str)]


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


class _Checker:
    def __init__(self, meta: Mapping[str, Any], shipment: dict[str, Any], operation: Operation):
        self.meta = meta
        self.s = shipment
        self.op: Operation = operation
        self.ship = operation == "ship"
        self.issues: list[Issue] = []
        self._seen: set[tuple[str, str, str]] = set()
        self.key_aliases: dict[str, str] = {}
        self.option_aliases: dict[str, dict[str, str]] = {}
        if self.ship:
            self._collect_aliases()

    # -- reporting ---------------------------------------------------------------
    def add(self, severity: Severity, path: str, message: str, code: str) -> None:
        key = (severity, path, code + message)
        if key not in self._seen:
            self._seen.add(key)
            self.issues.append(Issue(severity, path, message, code))

    # -- aliases (ship only; mirrors the API's rename before validation) ----------
    def _collect_aliases(self) -> None:
        sections = [
            "address_fields",
            "document_fields",
            "custom_fields",
            "special_services",
            "customs",
            "billing_fields",
            "packaging_types",
            "service_types",
            "references",
            "package_special_services",
        ]
        for section in sections:
            for item in _field_list(self.meta, section):
                for f in (item, *_dicts(item.get("fields"))):
                    slug = f.get("slug")
                    if not isinstance(slug, str):
                        continue
                    for alias in _as_list(f.get("alias")):
                        if isinstance(alias, str):
                            self.key_aliases.setdefault(alias, slug)
                    for opt in _dicts(f.get("collection")):
                        for alias in _as_list(opt.get("alias")):
                            if isinstance(alias, str) and isinstance(opt.get("slug"), str):
                                self.option_aliases.setdefault(slug, {})[alias] = opt["slug"]
        for lt in _field_list(self.meta, "label_types"):
            for alias in _as_list(lt.get("alias")):
                if isinstance(alias, str) and isinstance(lt.get("type"), str):
                    self.option_aliases.setdefault("label_type", {})[alias] = lt["type"]

    def has(self, obj: Mapping[str, Any], slug: str) -> bool:
        if slug in obj:
            return True
        return any(a in obj for a, target in self.key_aliases.items() if target == slug)

    def get(self, obj: Mapping[str, Any], slug: str) -> tuple[bool, Any]:
        if slug in obj:
            value = obj[slug]
        else:
            for alias, target in self.key_aliases.items():
                if target == slug and alias in obj:
                    value = obj[alias]
                    break
            else:
                return False, None
        if isinstance(value, str):
            value = self.option_aliases.get(slug, {}).get(value, value)
        return True, value

    # -- containers ----------------------------------------------------------------
    def containers(self, node: str) -> list[tuple[str, dict[str, Any]]] | None:
        """(path, object) pairs for a meta node; None for a node this module doesn't map."""
        if node == "shipment":
            return [("shipment", self.s)]
        if node in ("sender", "recipient"):
            obj = self.s.get(node)
            return [(f"shipment.{node}", obj)] if isinstance(obj, dict) else []
        if node in _LIST_NODES:
            key = _LIST_NODES[node]
            items = self.s.get(key)
            if not isinstance(items, list):
                return []
            return [(f"shipment.{key}[{i}]", v) for i, v in enumerate(items) if isinstance(v, dict)]
        return None

    def present_everywhere(self, f: Mapping[str, Any]) -> bool:
        """Strict presence: the field is in every object of its node (and there is at least one)."""
        conts = self.containers(str(f.get("node")))
        slug = str(f.get("slug"))
        return bool(conts) and all(self.has(obj, slug) for _, obj in conts or [])

    # -- main ----------------------------------------------------------------------
    def run(self) -> None:
        self.check_packages_and_service()
        self.check_label()
        self.check_references()
        self.check_notifications()
        selected_pss = self.check_special_services()
        self.check_fields(selected_pss)
        self.check_dependencies()

    def check_packages_and_service(self) -> None:
        s, meta = self.s, self.meta
        packages = s.get("packages")
        if isinstance(packages, list) and len(packages) > 1 and not meta.get("multi_package"):
            self.add(
                "error",
                "shipment.packages",
                f"{len(packages)} packages sent but the carrier meta has multi_package: false.",
                "multi_package_not_supported",
            )

        services = _slugs(meta.get("service_types"))
        has_service, service = self.get(s, "service")
        if not has_service and "service_type" in s:
            has_service, service = True, s["service_type"]
        if has_service:
            if services and service not in services:
                self.add(
                    "error",
                    "shipment.service",
                    f"{service!r} is not a service_types slug for this carrier.",
                    "invalid_service",
                )
        elif self.ship and services:
            self.add("error", "shipment.service", "service is required.", "missing_service")
        elif not self.ship and meta.get("service_type_in_rate"):
            self.add(
                "warning",
                "shipment.service",
                "The meta has service_type_in_rate: true; send a service when rating.",
                "service_recommended",
            )

        ptypes = _dicts(meta.get("packaging_types"))
        pslugs = _slugs(ptypes)
        has_pack, packaging = self.get(s, "packaging")
        if has_pack and pslugs and packaging not in pslugs:
            self.add(
                "error",
                "shipment.packaging",
                f"{packaging!r} is not a packaging_types slug for this carrier.",
                "invalid_packaging",
            )
        if meta.get("packaging_level") == "package" and pslugs and not self._package_type_is_coll():
            for path, pkg in self.containers("package") or []:
                if "package_type" in pkg and pkg["package_type"] not in pslugs:
                    self.add(
                        "error",
                        f"{path}.package_type",
                        f"{pkg['package_type']!r} is not a packaging_types slug.",
                        "invalid_packaging",
                    )
        self.check_packaging_requirements(ptypes, packaging if has_pack else None)

    def _package_type_is_coll(self) -> bool:
        return any(
            f.get("slug") == "package_type"
            and f.get("node") == "package"
            and f.get("type") == "collection"
            for f in _field_list(self.meta, "custom_fields")
        )

    def check_packaging_requirements(self, ptypes: list[dict[str, Any]], slug: Any) -> None:
        if not slug and len(ptypes) == 1:
            slug = ptypes[0].get("slug")
        chosen = next((p for p in ptypes if slug and p.get("slug") == slug), None)
        if chosen is None:
            return
        needs = []
        if chosen.get("required_dimensions"):
            needs += ["length", "height", "width"]
        if chosen.get("required_weight"):
            needs.append("weight")
        if chosen.get("required_value"):
            needs.append("value")
        for path, pkg in self.containers("package") or []:
            for key in needs:
                if pkg.get(key) is None:
                    self.add(
                        "error",
                        f"{path}.{key}",
                        f"packaging {slug!r} requires {key} in every package.",
                        "packaging_requirement",
                    )

    def check_label(self) -> None:
        s = self.s
        ltypes = _field_list(self.meta, "label_types")
        names = [lt.get("type") for lt in ltypes]
        if "label_type" not in s:
            if self.ship and names:
                self.add("error", "shipment.label_type", "label_type is required.", "missing_label")
            return
        label_type, label_size = str(s["label_type"]), s.get("label_size")
        if label_type.count("__") > 1:
            self.add("error", "shipment.label_type", "Use 'TYPE' or 'TYPE__SIZE'.", "invalid_label")
            return
        if "__" in label_type or "label_size" not in s:
            parts = label_type.split("__")
            if len(parts) == 2:
                label_type, label_size = parts
        if self.ship:
            label_type = self.option_aliases.get("label_type", {}).get(label_type, label_type)
        chosen = next((lt for lt in ltypes if lt.get("type") == label_type), None)
        if names and chosen is None:
            self.add(
                "error",
                "shipment.label_type",
                f"{label_type!r} is not one of the carrier's label_types {names}.",
                "invalid_label_type",
            )
            return
        sizes = chosen.get("sizes") if chosen else None
        if label_size is not None and isinstance(sizes, list) and label_size not in sizes:
            allowed = sizes or "none listed"
            self.add(
                "warning",
                "shipment.label_size",
                f"{label_size!r} is not a listed size for {label_type} ({allowed}). "
                + _CARRIER_MAY,
                "label_size_not_listed",
            )

    def check_references(self) -> None:
        refs = self.s.get("references")
        if refs is None:
            return
        if not isinstance(refs, list):
            self.add("error", "shipment.references", "references must be an array.", "invalid_type")
            return
        defs = {r["slug"]: r for r in _field_list(self.meta, "references") if "slug" in r}
        max_refs = self.meta.get("max_references")
        if isinstance(max_refs, int) and len(refs) > max_refs:
            self.add(
                "error",
                "shipment.references",
                f"At most {max_refs} references allowed.",
                "too_many_references",
            )
        for i, ref in enumerate(refs):
            path = f"shipment.references[{i}]"
            if not isinstance(ref, dict):
                self.add("error", path, "Each reference must be an object.", "invalid_type")
                continue
            for key in ("type", "value"):
                if not isinstance(ref.get(key), str):
                    self.add("error", f"{path}.{key}", f"{key} must be a string.", "invalid_type")
            rtype, value = ref.get("type"), ref.get("value")
            if defs and rtype not in defs:
                first = next(iter(defs))
                if self.ship:
                    self.add(
                        "error",
                        f"{path}.type",
                        f"{rtype!r} is not a references slug. Zenkraft silently rewrites it to "
                        f"{first!r}, so the value lands in a different carrier field.",
                        "invalid_reference_type",
                    )
                else:
                    self.add(
                        "warning",
                        f"{path}.type",
                        f"{rtype!r} is not a references slug (ignored on /rate, rewritten to "
                        f"{first!r} on /ship).",
                        "invalid_reference_type",
                    )
            rdef = defs.get(rtype) if isinstance(rtype, str) else None
            if rdef and isinstance(value, str):
                self._length_limits(rdef, value, f"{path}.value", "warning", _CARRIER_MAY)

    def check_notifications(self) -> None:
        notes = self.s.get("notifications")
        allowed = _slugs(self.meta.get("notifications"))
        if not isinstance(notes, list) or not allowed:
            return
        for i, note in enumerate(notes):
            if isinstance(note, dict) and "type" in note and note["type"] not in allowed:
                self.add(
                    "error",
                    f"shipment.notifications[{i}].type",
                    f"{note['type']!r} is not a notifications slug for this carrier.",
                    "invalid_notification_type",
                )

    def check_special_services(self) -> list[dict[str, Any]]:
        """Validate slugs; return selected package special services (meta order)."""
        meta_ss = _slugs(self.meta.get("special_services"))
        sss = self.s.get("special_services")
        if sss is not None and not isinstance(sss, list):
            self.add("error", "shipment.special_services", "Must be an array.", "invalid_type")
        for i, slug in enumerate(sss if isinstance(sss, list) else []):
            path = f"shipment.special_services[{i}]"
            if meta_ss and slug not in meta_ss:
                self.add(
                    "error", path, f"{slug!r} is not a special_services slug.", "invalid_service"
                )
            elif not meta_ss:
                self.add(
                    "warning",
                    path,
                    "The carrier meta lists no shipment special services. " + _CARRIER_MAY,
                    "unknown_special_service",
                )
        meta_pss = _field_list(self.meta, "package_special_services")
        pss_slugs = _slugs(meta_pss)
        used: set[str] = set()
        for path, pkg in self.containers("package") or []:
            ss = pkg.get("special_services", [])
            if not isinstance(ss, list):
                self.add("error", f"{path}.special_services", "Must be an array.", "invalid_type")
                continue
            for j, slug in enumerate(ss):
                used.add(str(slug))
                if pss_slugs and slug not in pss_slugs:
                    self.add(
                        "error",
                        f"{path}.special_services[{j}]",
                        f"{slug!r} is not a package_special_services slug.",
                        "invalid_service",
                    )
        return [p for p in meta_pss if p.get("slug") in used and "fields" in p]

    # -- field definitions ---------------------------------------------------------
    def check_fields(self, selected_pss: list[dict[str, Any]]) -> None:
        """Type/limit checks (last definition per node+slug wins) and unconditional requirements."""
        defs: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
        required: dict[tuple[str, str], str] = {}
        customs_items_required = False

        def add_fields(section: str, fields: list[dict[str, Any]], optional: bool) -> None:
            nonlocal customs_items_required
            for f in fields:
                node, slug = f.get("node"), f.get("slug")
                if not isinstance(node, str) or not isinstance(slug, str):
                    continue
                if node == "notification":
                    continue
                if self.containers(node) is None:
                    self.add(
                        "info",
                        f"meta.{section}.{slug}",
                        f"node {node!r} isn't mapped by this checker; field not checked.",
                        "unmapped_node",
                    )
                    continue
                defs[(node, slug)] = (section, f)
                if f.get("required") and not optional and "dependency" not in f:
                    required.setdefault((node, slug), section)
                    if node == "customs_item":
                        customs_items_required = True

        all_optional = not self.ship
        add_fields("custom_fields", _field_list(self.meta, "custom_fields"), all_optional)
        add_fields("billing_fields", _field_list(self.meta, "billing_fields"), all_optional)
        for side in ("sender", "recipient"):
            fields = [{**f, "node": side} for f in _field_list(self.meta, "address_fields")]
            add_fields("address_fields", fields, all_optional)
        add_fields("document_fields", _field_list(self.meta, "document_fields"), all_optional)

        customs = _field_list(self.meta, "customs")
        if self.ship and (
            self.meta.get("customs_items_required") or is_international_customs(self.s)
        ):
            add_fields("customs", customs, False)
        elif not self.ship and is_international(self.s):
            add_fields("customs", customs, True)

        sss = self.s.get("special_services")
        chosen = (
            set(sss) if isinstance(sss, list) and all(isinstance(x, str) for x in sss) else set()
        )
        for ss in _field_list(self.meta, "special_services"):
            if ss.get("slug") in chosen and "fields" in ss:
                add_fields(f"special_services.{ss['slug']}", _dicts(ss.get("fields")), False)
        for pss in selected_pss:
            add_fields(f"package_special_services.{pss['slug']}", _dicts(pss.get("fields")), True)

        for (node, slug), (section, f) in defs.items():
            for path, obj in self.containers(node) or []:
                present, value = self.get(obj, slug)
                if present:
                    self.check_value(f, value, f"{path}.{slug}", section)
                elif (node, slug) in required:
                    self.add(
                        "error",
                        f"{path}.{slug}",
                        f"Required by {required[(node, slug)]} ({f.get('name', slug)}).",
                        "missing_required_field",
                    )
        if customs_items_required and not _dicts(self.s.get("customs_items")):
            self.add(
                "error",
                "shipment.customs_items",
                "customs_items is required: the customs meta has required customs_item fields.",
                "missing_customs_items",
            )
        elif self.meta.get("customs_items_required") and not _dicts(self.s.get("customs_items")):
            self.add(
                "warning",
                "shipment.customs_items",
                "The meta has customs_items_required: true. " + _CARRIER_MAY,
                "customs_items_recommended",
            )
        self._package_ss_requirements(selected_pss)

    def _package_ss_requirements(self, selected: list[dict[str, Any]]) -> None:
        # The API adds one if/then/else per selected service, each overwriting the previous one,
        # so only the last selected service (in meta order) is enforced.
        for idx, pss in enumerate(selected):
            enforced = idx == len(selected) - 1
            needed = [str(f["slug"]) for f in _dicts(pss.get("fields")) if f.get("required")]
            for path, pkg in self.containers("package") or []:
                ss = pkg.get("special_services")
                if not isinstance(ss, list) or pss.get("slug") not in ss:
                    continue
                for slug in needed:
                    if self.has(pkg, slug):
                        continue
                    if enforced:
                        self.add(
                            "error",
                            f"{path}.{slug}",
                            f"Required by package special service {pss['slug']!r}.",
                            "missing_required_field",
                        )
                    else:
                        self.add(
                            "warning",
                            f"{path}.{slug}",
                            f"Required by package special service {pss['slug']!r}. " + _CARRIER_MAY,
                            "missing_recommended_field",
                        )

    def check_value(self, f: Mapping[str, Any], value: Any, path: str, section: str) -> None:
        ftype = f.get("type")

        def bad(msg: str) -> None:
            self.add("error", path, msg, "invalid_value")

        if ftype in ("text", "image_base64", "package_type"):
            if not isinstance(value, str):
                bad("must be a string.")
                return
            self._length_limits(f, value, path, "error", "")
            pattern = f.get("pattern")
            if pattern and isinstance(pattern, str):
                try:
                    if not re.search(pattern, value):
                        bad(f"does not match pattern {pattern!r}.")
                except re.error:
                    pass
        elif ftype == "collection":
            options = _slugs(f.get("collection"))
            if not isinstance(value, str) or value not in options:
                shown = options if len(options) <= 15 else options[:15] + ["..."]
                bad(f"{value!r} is not one of the collection slugs {shown}.")
        elif ftype == "boolean":
            if not isinstance(value, bool):
                bad("must be a boolean.")
        elif ftype == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                bad("must be an integer.")
                return
            lo, hi = f.get("minimum"), f.get("maximum")
            if lo and isinstance(lo, (int, float)) and value < lo:
                bad(f"must be >= {lo}.")
            if hi and isinstance(hi, (int, float)) and value > hi:
                bad(f"must be <= {hi}.")
        elif ftype == "decimal":
            self._check_decimal(f, value, path)
        elif ftype == "date":
            if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                bad("must be a date string YYYY-MM-DD.")
            else:
                try:
                    _dt.date.fromisoformat(value)
                except ValueError:
                    bad("is not a valid date.")
        elif ftype == "datetime":
            if not isinstance(value, str):
                bad("must be a date-time string, e.g. 2019-03-08T01:13:33Z.")
        elif ftype == "time":
            if not isinstance(value, str) or not _TIME_PATTERN.match(value):
                bad("must be a time string HH:MM.")
        elif ftype == "array":
            self._check_array(f, value, path)
        else:
            self.add(
                "warning",
                path,
                f"Unrecognised field type {ftype!r} in meta {section}; value not checked.",
                "unrecognised_field_type",
            )

    def _check_decimal(self, f: Mapping[str, Any], value: Any, path: str) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            self.add("error", path, "must be a number or a decimal string.", "invalid_value")
            return
        if isinstance(value, str):
            try:
                number = Decimal(value)
            except (InvalidOperation, ValueError):
                self.add("error", path, "must be a number or a decimal string.", "invalid_value")
                return
        else:
            if value < 0:
                self.add("error", path, "must be >= 0 (or a decimal string).", "invalid_value")
                return
            number = Decimal(str(value))
        lo = f.get("minimum")
        if isinstance(lo, (int, float)) and not isinstance(lo, bool) and number < Decimal(str(lo)):
            self.add("warning", path, f"is below the meta minimum {lo}. " + _CARRIER_MAY, "limit")

    def _check_array(self, f: Mapping[str, Any], value: Any, path: str) -> None:
        if not isinstance(value, list):
            self.add("error", path, "must be an array.", "invalid_value")
            return
        min_items = f.get("minItems", 1)
        if isinstance(min_items, int) and len(value) < min_items:
            self.add("error", path, f"needs at least {min_items} item(s).", "invalid_value")
        items = _dicts(f.get("items"))
        if f.get("field_data_type") == "object":
            keys = _slugs(items)
            for i, v in enumerate(value):
                if not isinstance(v, dict) or any(k not in v for k in keys):
                    self.add("error", f"{path}[{i}]", f"needs keys {keys}.", "invalid_value")
        elif items:
            allowed = _slugs(items)
            for i, v in enumerate(value):
                if v not in allowed:
                    self.add("error", f"{path}[{i}]", f"{v!r} not in {allowed}.", "invalid_value")

    def _length_limits(
        self, f: Mapping[str, Any], value: str, path: str, severity: Severity, suffix: str
    ) -> None:
        lo, hi = f.get("minlength"), f.get("maxlength")
        tail = f" {suffix}" if suffix else ""
        if isinstance(lo, int) and lo and len(value) < lo:
            self.add(severity, path, f"shorter than minlength {lo}.{tail}", "length")
        if isinstance(hi, int) and hi and len(value) > hi:
            self.add(severity, path, f"longer than maxlength {hi} ({len(value)}).{tail}", "length")

    # -- dependencies ----------------------------------------------------------------
    def check_dependencies(self) -> None:
        for section in _ENFORCED_DEPENDENCY_SECTIONS:
            for f in _field_list(self.meta, section):
                self._field_dependencies(section, f, enforced=self.ship)
        # Dependencies the API never enforces: report as warnings only.
        for section in ("address_fields",):
            for side in ("sender", "recipient"):
                for f in _field_list(self.meta, section):
                    self._field_dependencies(section, {**f, "node": side}, enforced=False)
        selected = self._selected_special_services()
        for section in ("special_services", "package_special_services"):
            for ss in _field_list(self.meta, section):
                if ss.get("slug") not in selected[section]:
                    continue
                for f in _dicts(ss.get("fields")):
                    self._field_dependencies(f"{section}.{ss.get('slug')}", f, enforced=False)
        for section in ("custom_fields", "billing_fields", "customs"):
            for parent in _field_list(self.meta, section):
                for f in _dicts(parent.get("fields")):
                    self._field_dependencies(f"{section}.{parent.get('slug')}", f, enforced=False)

    def _selected_special_services(self) -> dict[str, set[str]]:
        sss = self.s.get("special_services")
        shipment_level = {x for x in sss if isinstance(x, str)} if isinstance(sss, list) else set()
        package_level: set[str] = set()
        for _, pkg in self.containers("package") or []:
            ss = pkg.get("special_services")
            if isinstance(ss, list):
                package_level.update(x for x in ss if isinstance(x, str))
        return {"special_services": shipment_level, "package_special_services": package_level}

    def _field_dependencies(self, section: str, f: Mapping[str, Any], *, enforced: bool) -> None:
        deps = f.get("dependency")
        if deps is None:
            return
        slug = f.get("slug")
        where = f"meta.{section}.{slug}"
        if not isinstance(deps, list) or not isinstance(slug, str):
            self.add("warning", where, "unrecognised dependency (not a list).", "unrecognised_dep")
            return
        for dep in deps:
            try:
                self._one_dependency(section, f, slug, dep, enforced)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:  # odd meta
                self.add(
                    "warning",
                    where,
                    f"unrecognised dependency {dep!r} ({type(exc).__name__}).",
                    "unrecognised_dep",
                )

    def _one_dependency(
        self, section: str, f: Mapping[str, Any], slug: str, dep: Any, enforced: bool
    ) -> None:
        where = f"meta.{section}.{slug}"
        ctype = dep.get("conditions_type") if isinstance(dep, dict) else None
        if ctype not in _KNOWN_OPERATORS:
            self.add(
                "warning",
                where,
                f"unrecognised dependency {dep!r}; not evaluated (the API cannot evaluate it "
                "either and may fail with an unexpected error if this field is reached).",
                "unrecognised_dep",
            )
            return
        name = f.get("name", slug)
        if ctype == "is_international":
            wanted = dep.get("conditions_value")
            intl = is_international(self.s)
            if isinstance(wanted, bool):
                if wanted != intl:
                    return
                if enforced and not self._backend_field_exists(f):
                    self.add(
                        "error",
                        self._field_path(f),
                        f"{name} is required for international shipping (api_exception).",
                        "conditional_field_required",
                    )
                    return
            elif not intl:
                return
            if not self.present_everywhere(f):
                self.add(
                    "warning",
                    self._field_path(f),
                    f"{name} is expected for international shipments by the meta. " + _CARRIER_MAY,
                    "conditional_field_recommended",
                )
            return

        related = dep["related_slug"]
        node = dep["node"]
        if not isinstance(related, str):
            raise TypeError("related_slug")
        value = dep.get("conditions_values", dep.get("conditions_value"))
        for path, lookup in self._lookups(node):
            if related not in lookup or not _condition(ctype, value, lookup[related]):
                continue
            reason = f"{name} is required when {related} {_OP_TEXT[ctype]} {value!r}"
            if dep.get("required"):
                missing = not self.has(lookup, slug)
                if missing:
                    sev: Severity = "error" if enforced else "warning"
                    self._report_dep(sev, f"{path}.{slug}", reason)
                continue
            if enforced and not self._backend_field_exists(f):
                self._report_dep("error", self._field_path(f), reason)
            elif not self.present_everywhere(f):
                self._report_dep("warning", self._field_path(f), reason)

    def _lookups(self, node: Any) -> Iterator[tuple[str, dict[str, Any]]]:
        if node == "shipment":
            yield "shipment", self.s
        elif node == "package":
            yield from (self.containers("package") or [])
        elif node in ("sender", "recipient"):
            yield from (self.containers(node) or [])
        elif node == "customs_item":
            if is_international(self.s):
                yield from (self.containers("customs_item") or [])
        else:
            raise ValueError(f"node {node!r}")

    def _report_dep(self, severity: Severity, path: str, reason: str) -> None:
        if severity == "error":
            self.add(
                "error", path, reason + " (schema_field_required).", "conditional_field_required"
            )
        else:
            self.add("warning", path, reason + ". " + _CARRIER_MAY, "conditional_field_recommended")

    def _field_path(self, f: Mapping[str, Any]) -> str:
        node, slug = f.get("node"), f.get("slug")
        if node == "shipment":
            return f"shipment.{slug}"
        if node in ("sender", "recipient"):
            return f"shipment.{node}.{slug}"
        if node in _LIST_NODES:
            return f"shipment.{_LIST_NODES[str(node)]}[*].{slug}"
        return f"shipment.<{node}>.{slug}"

    def _backend_field_exists(self, f: Mapping[str, Any]) -> bool:
        """Mirror of the API's field-presence test used for conditional requirements."""
        if "required" in f and not f["required"]:
            return True
        node, slug = f.get("node"), str(f.get("slug"))
        if node == "package":
            for _, pkg in self.containers("package") or []:
                for dep in _dicts(f.get("dependency")):
                    if dep.get("related_slug") in pkg and not self.has(pkg, slug):
                        return False
            return True
        if node == "shipment":
            return self.has(self.s, slug)
        if node == "customs_item":
            return all(self.has(ci, slug) for _, ci in self.containers("customs_item") or [])
        if node in ("sender", "recipient"):
            obj = self.s.get(str(node))
            return isinstance(obj, dict) and self.has(obj, slug)
        return False


_OP_TEXT = {"equals": "is", "not_equals": "is not", "anyOf": "is one of"}


def _condition(ctype: str, expected: Any, actual: Any) -> bool:
    if ctype == "equals":
        return bool(expected == actual)
    if ctype == "not_equals":
        return bool(expected != actual)
    if isinstance(expected, str):
        if not isinstance(actual, str):
            raise TypeError("anyOf on a string needs a string value")
        return actual in expected  # the API's operator.contains: substring on strings
    if isinstance(expected, Sequence):
        return actual in expected
    raise TypeError("anyOf needs a list")


def check_shipment(
    meta: Mapping[str, Any],
    payload_shipment: Mapping[str, Any],
    operation: Operation = "ship",
) -> CheckReport:
    """Check a shipment (or a ``{"shipment": {...}}`` body) against carrier meta.

    ``meta`` is the ``GET /meta/carrier/{slug}`` response (a fixture wrapper is unwrapped).
    Never raises for odd meta or payload shapes; problems become issues.
    """
    if operation not in ("ship", "rate"):
        raise ValueError("operation must be 'ship' or 'rate'")
    meta = load_meta_snapshot(meta)
    shipment: Any = payload_shipment
    if isinstance(shipment, Mapping) and set(shipment) == {"shipment"}:
        shipment = shipment["shipment"]
    name = meta.get("name") if isinstance(meta.get("name"), str) else None
    report = CheckReport(carrier=name, operation=operation)
    if not isinstance(shipment, Mapping):
        report.issues.append(Issue("error", "shipment", "must be an object.", "invalid_type"))
        return report
    checker = _Checker(meta, dict(shipment), operation)
    checker.run()
    info = meta_info(meta)
    if info.deprecated_by:
        checker.add(
            "info",
            "meta.deprecated_by",
            f"This integration is replaced by {info.deprecated_by!r}; prefer the newer one.",
            "deprecated_carrier",
        )
    report.issues = checker.issues
    return report
````
