from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "plugins" / "zenkraft-api" / "skills" / "zenkraft-api-integration"
# conftest.py normally puts templates/python on sys.path; keep this file runnable on its own.
if str(SKILL / "templates" / "python") not in sys.path:
    sys.path.insert(0, str(SKILL / "templates" / "python"))

import pytest
from meta_check import check_shipment, load_meta_snapshot, meta_info

FIXTURES = SKILL / "fixtures" / "meta"


@pytest.fixture(scope="module")
def ups() -> dict[str, Any]:
    return load_meta_snapshot(FIXTURES / "ups_rest.json")


@pytest.fixture(scope="module")
def dhl() -> dict[str, Any]:
    return load_meta_snapshot(FIXTURES / "dhl.json")


def base_shipment(**overrides: Any) -> dict[str, Any]:
    shipment: dict[str, Any] = {
        "shipping_account": "acc-1",
        "service": "ups_ground",
        "packaging": "your_packaging",
        "label_type": "ZPL",
        "label_size": "4X6",
        "dim_units": "IN",
        "weight_units": "LB",
        "sender": {"country": "US", "postal_code": "10001"},
        "recipient": {"country": "US", "postal_code": "90001"},
        "packages": [{"weight": 1.5}],
        "references": [{"type": "reference_1", "value": "ORDER-1-1"}],
    }
    shipment.update(overrides)
    return shipment


def codes(report: Any, severity: str | None = None) -> list[str]:
    return [i.code for i in report.issues if severity is None or i.severity == severity]


def paths(report: Any, severity: str) -> list[str]:
    return [i.path for i in report.issues if i.severity == severity]


def mini_meta(
    *fields: dict[str, Any], section: str = "custom_fields", **top: Any
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "name": "mini",
        "multi_package": True,
        "service_types": [
            {"code": "S", "name": "Std", "slug": "std"},
            {"code": "X", "name": "Ex", "slug": "express"},
        ],
        "packaging_types": [{"code": "P", "name": "Box", "slug": "box"}],
        "label_types": [{"type": "PDF", "sizes": []}],
        "references": [{"code": "R", "name": "Ref", "slug": "ref"}],
        "custom_fields": [],
        "billing_fields": [],
        "customs": [],
    }
    meta[section] = list(fields)
    meta.update(top)
    return meta


def mini_shipment(**overrides: Any) -> dict[str, Any]:
    shipment: dict[str, Any] = {
        "service": "std",
        "label_type": "PDF",
        "sender": {"country": "US"},
        "recipient": {"country": "US"},
        "packages": [{"weight": 1}],
    }
    shipment.update(overrides)
    return shipment


# -- service / packaging / labels / references ---------------------------------------------------
def test_valid_ups_shipment_passes(ups: dict[str, Any]) -> None:
    report = check_shipment(ups, {"shipment": base_shipment()})
    assert report.ok, report.summary()
    assert "consistent with this meta snapshot only" in report.summary()
    assert "carrier will accept" in report.summary()


def test_invalid_service_slug(ups: dict[str, Any]) -> None:
    report = check_shipment(ups, base_shipment(service="ups_not_a_service"))
    assert not report.ok
    assert "invalid_service" in codes(report, "error")


def test_missing_service_is_error_on_ship_only(ups: dict[str, Any]) -> None:
    shipment = base_shipment()
    del shipment["service"]
    assert "missing_service" in codes(check_shipment(ups, shipment))
    assert "missing_service" not in codes(check_shipment(ups, shipment, operation="rate"))


def test_invalid_packaging_and_label(ups: dict[str, Any]) -> None:
    report = check_shipment(ups, base_shipment(packaging="sack", label_type="BMP"))
    assert {"invalid_packaging", "invalid_label_type"} <= set(codes(report, "error"))


def test_label_size_not_listed_is_warning(ups: dict[str, Any]) -> None:
    report = check_shipment(ups, base_shipment(label_type="ZPL__9X9"))
    assert report.ok
    assert "label_size_not_listed" in codes(report, "warning")


def test_unknown_reference_type_is_error_on_ship(ups: dict[str, Any]) -> None:
    report = check_shipment(ups, base_shipment(references=[{"type": "po", "value": "X"}]))
    issue = next(i for i in report.issues if i.code == "invalid_reference_type")
    assert issue.severity == "error"
    assert "reference_1" in issue.message  # rewritten to the first reference type


def test_reference_maxlength_is_warning() -> None:
    meta = mini_meta(references=[{"code": "R", "name": "Ref", "slug": "ref", "maxlength": 5}])
    report = check_shipment(meta, mini_shipment(references=[{"type": "ref", "value": "TOO-LONG"}]))
    assert report.ok
    assert "length" in codes(report, "warning")


def test_multi_package_false(dhl: dict[str, Any]) -> None:
    meta = mini_meta(multi_package=False)
    report = check_shipment(meta, mini_shipment(packages=[{"weight": 1}, {"weight": 2}]))
    assert "multi_package_not_supported" in codes(report, "error")


def test_packaging_required_dimensions() -> None:
    meta = mini_meta(
        packaging_types=[{"code": "P", "name": "Box", "slug": "box", "required_dimensions": True}]
    )
    report = check_shipment(meta, mini_shipment(packaging="box"))
    assert {"shipment.packages[0].length", "shipment.packages[0].width"} <= set(
        paths(report, "error")
    )


# -- field placement, types, limits ---------------------------------------------------------------
def test_package_level_and_shipment_level_fields() -> None:
    meta = mini_meta(
        {
            "name": "Pkg note",
            "node": "package",
            "slug": "pkg_note",
            "type": "text",
            "required": True,
        },
        {
            "name": "Ship note",
            "node": "shipment",
            "slug": "ship_note",
            "type": "text",
            "required": True,
        },
    )
    report = check_shipment(meta, mini_shipment(packages=[{"pkg_note": "a"}, {}]))
    errors = paths(report, "error")
    assert "shipment.packages[1].pkg_note" in errors
    assert "shipment.packages[0].pkg_note" not in errors
    assert "shipment.ship_note" in errors
    # Placed at the shipment level instead of the package: still missing in the package.
    report = check_shipment(meta, mini_shipment(pkg_note="a", ship_note="b"))
    assert paths(report, "error") == ["shipment.packages[0].pkg_note"]


def test_required_fields_not_required_on_rate() -> None:
    meta = mini_meta(
        {"name": "N", "node": "shipment", "slug": "n", "type": "text", "required": True}
    )
    assert not check_shipment(meta, mini_shipment()).ok
    assert check_shipment(meta, mini_shipment(), operation="rate").ok


def test_maxlength_and_collection() -> None:
    meta = mini_meta(
        {"name": "Code", "node": "shipment", "slug": "code", "type": "text", "maxlength": 3},
        {
            "name": "Kind",
            "node": "shipment",
            "slug": "kind",
            "type": "collection",
            "collection": [{"code": "A", "name": "A", "slug": "a"}],
        },
    )
    report = check_shipment(meta, mini_shipment(code="ABCD", kind="z"))
    assert {"length", "invalid_value"} <= set(codes(report, "error"))
    assert check_shipment(meta, mini_shipment(code="ABC", kind="a")).ok


def test_nested_special_service_fields(ups: dict[str, Any]) -> None:
    report = check_shipment(ups, base_shipment(special_services=["cod"]))
    assert {"shipment.cod_funds_code", "shipment.cod_amount"} <= set(paths(report, "error"))
    ok = check_shipment(
        ups, base_shipment(special_services=["cod"], cod_funds_code="cash", cod_amount=10)
    )
    assert ok.ok, ok.summary()
    bad = check_shipment(
        ups, base_shipment(special_services=["cod"], cod_funds_code="gold", cod_amount=10)
    )
    assert "shipment.cod_funds_code" in paths(bad, "error")


def test_package_special_service_fields(ups: dict[str, Any]) -> None:
    pkg = {"weight": 1, "special_services": ["cod"]}
    report = check_shipment(ups, base_shipment(packages=[pkg]))
    assert "shipment.packages[0].cod_funds_code" in paths(report, "error")
    report = check_shipment(ups, base_shipment(packages=[{"weight": 1, "special_services": ["x"]}]))
    assert "invalid_service" in codes(report, "error")


def test_address_fields_apply_to_both_sides() -> None:
    meta = mini_meta(
        address_fields=[{"name": "Tax", "slug": "tax_id", "type": "text", "required": True}]
    )
    report = check_shipment(meta, mini_shipment(sender={"country": "US", "tax_id": "1"}))
    assert paths(report, "error") == ["shipment.recipient.tax_id"]


def test_customs_only_when_crossing_customs_border(dhl: dict[str, Any]) -> None:
    shipment = mini_shipment()
    meta = mini_meta(
        {
            "name": "Desc",
            "node": "customs_item",
            "slug": "description",
            "type": "text",
            "required": True,
        },
        section="customs",
    )
    assert check_shipment(meta, shipment).ok
    intl = mini_shipment(recipient={"country": "CA"})
    assert "missing_customs_items" in codes(check_shipment(meta, intl), "error")
    intl["customs_items"] = [{"description": "Mug"}]
    assert check_shipment(meta, intl).ok
    # DE -> FR is one customs zone for /ship.
    eu = mini_shipment(sender={"country": "DE"}, recipient={"country": "FR"})
    assert check_shipment(meta, eu).ok


# -- dependencies ---------------------------------------------------------------------------------
def dep_field(
    *deps: dict[str, Any], required: bool | None = True, node: str = "shipment"
) -> dict[str, Any]:
    field: dict[str, Any] = {
        "name": "Acct",
        "node": node,
        "slug": "acct",
        "type": "text",
        "dependency": list(deps),
    }
    if required is not None:
        field["required"] = required
    return field


def dep(ctype: str, related: str = "pay", node: str = "shipment", **extra: Any) -> dict[str, Any]:
    return {"conditions_type": ctype, "node": node, "related_slug": related, **extra}


@pytest.mark.parametrize(
    ("dependency", "value", "triggered"),
    [
        (dep("equals", conditions_value="third"), "third", True),
        (dep("equals", conditions_value="third"), "shipper", False),
        (dep("not_equals", conditions_value="shipper"), "third", True),
        (dep("not_equals", conditions_value="shipper"), "shipper", False),
        (dep("anyOf", conditions_values=["third", "recipient"]), "recipient", True),
        (dep("anyOf", conditions_values=["third", "recipient"]), "shipper", False),
    ],
)
def test_conditional_operators(dependency: dict[str, Any], value: str, triggered: bool) -> None:
    meta = mini_meta(dep_field(dependency), section="billing_fields")
    report = check_shipment(meta, mini_shipment(pay=value))
    assert ("conditional_field_required" in codes(report, "error")) is triggered
    # Present → never an issue.
    assert check_shipment(meta, mini_shipment(pay=value, acct="123")).ok


def test_dependency_entries_are_or() -> None:
    meta = mini_meta(
        dep_field(dep("equals", conditions_value="a"), dep("equals", conditions_value="b")),
        section="billing_fields",
    )
    assert not check_shipment(meta, mini_shipment(pay="b")).ok
    assert check_shipment(meta, mini_shipment(pay="c")).ok


def test_related_field_absent_means_no_requirement() -> None:
    meta = mini_meta(
        dep_field(dep("not_equals", conditions_value="shipper")), section="billing_fields"
    )
    report = check_shipment(meta, mini_shipment())
    assert report.ok and not report.warnings


def test_required_false_is_not_enforced_but_warned() -> None:
    meta = mini_meta(dep_field(dep("equals", conditions_value="third"), required=False))
    report = check_shipment(meta, mini_shipment(pay="third"))
    assert report.ok
    issue = next(i for i in report.issues if i.code == "conditional_field_recommended")
    assert "Zenkraft won't reject" in issue.message


def test_dependency_required_true_overrides_field_required_false() -> None:
    meta = mini_meta(
        dep_field(dep("equals", conditions_value="third", required=True), required=False)
    )
    assert "conditional_field_required" in codes(check_shipment(meta, mini_shipment(pay="third")))


def test_dependencies_not_enforced_on_rate() -> None:
    meta = mini_meta(dep_field(dep("equals", conditions_value="third")), section="billing_fields")
    report = check_shipment(meta, mini_shipment(pay="third"), operation="rate")
    assert report.ok
    assert "conditional_field_recommended" in codes(report, "warning")


def test_is_international_operator() -> None:
    enforced = dep_field(
        {"conditions_type": "is_international", "node": "shipment", "conditions_value": True}
    )
    meta = mini_meta(enforced)
    intl = mini_shipment(recipient={"country": "CA"})
    assert "conditional_field_required" in codes(check_shipment(meta, intl), "error")
    assert check_shipment(meta, mini_shipment()).ok
    # Real meta often uses "" which never equals a boolean: not enforced, only a warning.
    loose = dep_field(
        {"conditions_type": "is_international", "node": "shipment", "conditions_value": ""}
    )
    report = check_shipment(mini_meta(loose), intl)
    assert report.ok
    assert "conditional_field_recommended" in codes(report, "warning")


def test_ups_is_international_fields_are_warnings(ups: dict[str, Any]) -> None:
    shipment = base_shipment(
        recipient={"country": "CA", "postal_code": "M5V"},
        customs_items=[
            {"description": "Mug", "quantity": 1, "value": 5, "manufacture_country_code": "US"}
        ],
    )
    report = check_shipment(ups, shipment)
    warned = paths(report, "warning")
    assert "shipment.ilt_currency_code" in warned
    assert "shipment.ilt_currency_code" not in paths(report, "error")


def test_package_node_dependency() -> None:
    field = dep_field(
        dep("not_equals", node="package", related="count", conditions_value=""), node="package"
    )
    meta = mini_meta(field)
    report = check_shipment(meta, mini_shipment(packages=[{"count": "3"}, {"weight": 1}]))
    assert "conditional_field_required" in codes(report, "error")
    ok = check_shipment(meta, mini_shipment(packages=[{"count": "3", "acct": "x"}, {"weight": 1}]))
    assert ok.ok, ok.summary()


def test_customs_item_dependency_only_international(dhl: dict[str, Any]) -> None:
    shipment = mini_shipment(
        service="express_worldwide_p",
        recipient={"country": "DE"},
        customs_items=[
            {
                "description": "x",
                "weight": 1,
                "manufacture_country_code": "US",
                "license_number": "L1",
            }
        ],
    )
    report = check_shipment(dhl, shipment)
    assert "shipment.customs_items[0].license_expiry_date" in paths(report, "error")
    domestic = dict(shipment, recipient={"country": "US"})
    assert "shipment.customs_items[0].license_expiry_date" not in paths(
        check_shipment(dhl, domestic), "error"
    )


def test_unknown_dependency_shapes_warn_not_crash() -> None:
    meta = mini_meta(
        dep_field(
            {
                "conditions_type": "anyOF",
                "node": "shipment",
                "related_slug": "pay",
                "conditions_values": ["a"],
            }
        ),
        dep_field({"conditions_type": "matches", "node": "shipment", "related_slug": "pay"}),
        dep_field({"node": "shipment"}),
        dep_field(dep("equals", node="planet", conditions_value="a")),
        dep_field(dep("anyOf", conditions_value=5)),
        {"name": "Odd", "node": "shipment", "slug": "odd", "type": "text", "dependency": {"x": 1}},
        {"name": "Odd2", "node": "shipment", "slug": "odd2", "type": "hologram"},
    )
    report = check_shipment(meta, mini_shipment(pay="a", odd2="x"))
    assert report.ok
    assert codes(report, "warning").count("unrecognised_dep") >= 5
    assert "unrecognised_field_type" in codes(report, "warning")


def test_stale_fixture_and_minimal_meta_load(dhl: dict[str, Any]) -> None:
    info = meta_info(dhl)
    assert info.deprecated_by == "my_dhl_express"
    assert info.has_test_server is True
    report = check_shipment(
        dhl,
        mini_shipment(service="express_worldwide_p", references=[{"type": "ref", "value": "A"}]),
    )
    assert "deprecated_carrier" in codes(report, "info")
    # An old snapshot missing most sections (or with odd types) still works.
    old = {"name": "old", "service_types": [{"slug": "std"}], "label_types": None, "customs": "n/a"}
    assert check_shipment(old, mini_shipment()).ok
    assert meta_info({}).multi_package is False


def test_meta_info_ups(ups: dict[str, Any]) -> None:
    info = meta_info(ups)
    assert (info.name, info.multi_package, info.deprecated_by) == ("ups_rest", True, None)
    assert info.service_type_in_rate is False and info.customs_items_required is False


def test_does_not_mutate_inputs(ups: dict[str, Any]) -> None:
    shipment = base_shipment(label_type="ZPL__4X8")
    before, meta_before = copy.deepcopy(shipment), copy.deepcopy(ups)
    check_shipment(ups, shipment)
    assert shipment == before and ups == meta_before
