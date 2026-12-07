"""Duplicate-safe ship(), lookup and ship_batch() (all offline)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import zenkraft_client as zk

from conftest import FakeApi, FakeClock, err, jr

REF = "ORDER-1-1"
ACCOUNT = "111"
SHIPMENT = {"shipping_account": ACCOUNT, "service": "ground", "packages": [{"weight": 1}]}
OK = {"shipment": {"id": "s1", "tracking_number": "1Z1", "packages": [{"label": "QUJD"}]}}


def item(
    sid: str, ref: str = REF, *, is_return: bool = False, carrier: str = "ups_rest"
) -> dict[str, Any]:
    return {
        "id": sid,
        "tracking_number": f"TN-{sid}",
        "carrier": carrier,
        "created": "2026-12-01",
        "status": "CREATED",
        "reference_number": ref,
        "is_return": is_return,
    }


def page(*items: dict[str, Any]) -> httpx.Response:
    return jr(200, {"shipments": list(items)})


def details(sid: str, account: str = ACCOUNT) -> httpx.Response:
    return jr(200, {**item(sid), "shipping_account_id": int(account), "checkpoints": []})


def ship(client: zk.ZenkraftClient, **policy: Any) -> zk.ShipResult:
    return client.ship(
        dict(SHIPMENT), reference=REF, reference_type="reference_1", policy=zk.ShipPolicy(**policy)
    )


# ------------------------------------------------------------------------------------- single


def test_success_first_attempt(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", jr(200, OK, request_id="req-ship"))
    result = ship(make_client(api))
    assert result.status == "created" and result.attempts == 1
    assert result.response == OK and result.labels_available is True
    assert result.request_id == "req-ship"
    body = api.bodies("POST", "/ship")[0]["shipment"]
    assert body["references"][0] == {"type": "reference_1", "value": REF}
    assert body["test"] is True
    lookup = api.calls[0].url.params
    assert lookup["tracking_number"] == REF and lookup["type"] == "outbound"
    assert lookup["page_size"] == "100" and lookup["page"] == "1"


def test_caller_references_kept_without_duplicates(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", jr(200, OK))
    shipment = {
        **SHIPMENT,
        "references": [{"type": "x", "value": REF}, {"type": "po", "value": "PO-9"}],
    }
    make_client(api).ship(shipment, reference=REF, reference_type="reference_1")
    refs = api.bodies("POST", "/ship")[0]["shipment"]["references"]
    assert refs == [{"type": "reference_1", "value": REF}, {"type": "po", "value": "PO-9"}]


def test_recovered_before_creation(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page(item("s9")))
    api.on("GET", "/shipments/s9", details("s9"))
    result = ship(make_client(api))
    assert result.status == "recovered" and result.attempts == 0
    assert result.shipment is not None and result.shipment["id"] == "s9"
    assert result.labels_available is False
    assert api.count("POST", "/ship") == 0


def test_found_after_timeout(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("GET", "/shipments", page(), page(item("s1")))
    api.on("GET", "/shipments/s1", details("s1"))
    api.on("POST", "/ship", httpx.ReadTimeout("timed out"))
    result = ship(make_client(api))
    assert result.status == "recovered" and result.attempts == 1
    assert isinstance(result.last_error, zk.TransportError)
    assert result.labels_available is False
    assert api.count("POST", "/ship") == 1
    assert clock.sleeps == [2.0]


def test_found_on_later_reconcile_delay(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("GET", "/shipments", page(), page(), page(item("s1")))
    api.on("GET", "/shipments/s1", details("s1"))
    api.on("POST", "/ship", err("request_timeout", status=504, request_id=None))
    result = ship(make_client(api))
    assert result.status == "recovered"
    assert clock.sleeps == [2.0, 5.0]
    assert api.count("POST", "/ship") == 1


def test_multiple_matches_require_reconciliation(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page(item("a"), item("b")))
    api.on("GET", "/shipments/a", details("a"))
    api.on("GET", "/shipments/b", details("b"))
    result = ship(make_client(api))
    assert result.status == "requires_reconciliation"
    assert [m["id"] for m in result.matches] == ["a", "b"]
    assert api.count("POST", "/ship") == 0


def test_incomplete_paginated_lookup_is_unknown_and_does_not_post(
    make_client, api: FakeApi
) -> None:
    full = [item(f"x{i}", ref=f"{REF}{i}") for i in range(100)]  # substring matches only
    api.on("GET", "/shipments", jr(200, {"shipments": full}))
    result = ship(make_client(api), lookup_max_pages=2)
    assert result.status == "unknown_outcome" and result.lookup_status == "incomplete"
    assert api.count("GET", "/shipments") == 2
    assert api.count("POST", "/ship") == 0


def test_lookup_failure_before_create_is_unknown(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", err("api_exception", "nope"))
    result = ship(make_client(api))
    assert result.status == "unknown_outcome" and result.lookup_status == "failed"
    assert isinstance(result.last_error, zk.ApiError)
    assert api.count("POST", "/ship") == 0


def test_lookup_failure_after_timeout_is_unknown(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page(), httpx.Response(404, text="<html>"))
    api.on("POST", "/ship", httpx.ConnectError("reset"))
    result = ship(make_client(api))
    assert result.status == "unknown_outcome" and result.lookup_status == "failed"
    assert api.count("POST", "/ship") == 1


def test_same_reference_other_shipping_account_is_ignored(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page(item("other"), item("mine")))
    api.on("GET", "/shipments/other", details("other", account="222"))
    api.on("GET", "/shipments/mine", details("mine", account=ACCOUNT))
    result = ship(make_client(api))
    assert result.status == "recovered" and result.shipment is not None
    assert result.shipment["id"] == "mine"


def test_exact_reference_match_not_substring(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page(item("s10", ref=REF + "0"), item("s11", ref="X" + REF)))
    api.on("POST", "/ship", jr(200, OK))
    result = ship(make_client(api))
    assert result.status == "created"
    assert api.count("GET", "/shipments/s10") == 0


def test_return_vs_outbound(make_client, api: FakeApi) -> None:
    api.on(
        "GET", "/shipments", page(item("out", is_return=False)), page(item("ret", is_return=True))
    )
    api.on("GET", "/shipments/ret", details("ret"))
    api.on("POST", "/ship", httpx.ReadTimeout("t"))
    client = make_client(api)
    result = client.ship(
        {**SHIPMENT, "type": "return"}, reference=REF, reference_type="reference_1"
    )
    assert api.calls[0].url.params["type"] == "return"
    assert result.status == "recovered" and result.shipment is not None
    assert result.shipment["id"] == "ret"


def test_carrier_filter(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page(item("a", carrier="fedex"), item("b", carrier="ups_rest")))
    found = make_client(api).find_shipments_by_reference(REF, carrier="ups_rest")
    assert found.status == "found" and found.matches[0]["id"] == "b"


def test_ship_filters_lookup_by_carrier(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page(item("a", carrier="fedex"), item("b", carrier="ups_rest")))
    api.on("GET", "/shipments/b", details("b"))
    result = make_client(api).ship(
        {**SHIPMENT, "carrier": "ups_rest"}, reference=REF, reference_type="reference_1"
    )
    assert result.status == "recovered" and result.shipment is not None
    assert result.shipment["id"] == "b"
    assert api.count("GET", "/shipments/a") == 0


def test_incomplete_lookup_keeps_matches(make_client, api: FakeApi) -> None:
    full = [item("hit")] + [item(f"x{i}", ref=f"{REF}{i}") for i in range(99)]
    api.on("GET", "/shipments", jr(200, {"shipments": full}))
    found = make_client(api).find_shipments_by_reference(REF, max_pages=1)
    assert found.status == "incomplete"
    assert [m["id"] for m in found.matches] == ["hit"]


def test_unknown_outcome_no_resubmit_by_default(
    make_client, api: FakeApi, clock: FakeClock
) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", err("unexpected_exception", status=500))
    result = ship(make_client(api))
    assert result.status == "unknown_outcome" and result.lookup_status == "not_found"
    assert api.count("POST", "/ship") == 1
    assert clock.sleeps == [2.0, 5.0, 15.0, 30.0]
    assert api.count("GET", "/shipments") == 5


def test_reconcile_deadline_limits_lookups(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", err("carrier_timeout"))
    result = ship(make_client(api), reconcile_deadline=10.0)
    assert result.status == "unknown_outcome"
    assert clock.sleeps == [2.0, 5.0]


def test_opt_in_resubmit_after_complete_not_found(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", httpx.ReadTimeout("t"), jr(200, OK))
    result = ship(make_client(api), resubmit_if_not_found=True, reconcile_delays=(1.0,))
    assert result.status == "created" and result.attempts == 2
    assert api.count("POST", "/ship") == 2
    refs = [b["shipment"]["references"][0]["value"] for b in api.bodies("POST", "/ship")]
    assert refs == [REF, REF]


def test_opt_in_resubmit_never_after_incomplete_or_failed(make_client, api: FakeApi) -> None:
    full = [item(f"x{i}", ref=f"{REF}{i}") for i in range(100)]
    api.on("GET", "/shipments", page(), jr(200, {"shipments": full}))
    api.on("POST", "/ship", httpx.ReadTimeout("t"))
    result = ship(
        make_client(api), resubmit_if_not_found=True, reconcile_delays=(1.0,), lookup_max_pages=1
    )
    assert result.status == "unknown_outcome" and result.lookup_status == "incomplete"
    assert api.count("POST", "/ship") == 1

    failing = FakeApi().on("GET", "/shipments", page(), err("api_exception"))
    failing.on("POST", "/ship", httpx.ReadTimeout("t"))
    result = ship(make_client(failing), resubmit_if_not_found=True, reconcile_delays=(1.0,))
    assert result.status == "unknown_outcome" and result.lookup_status == "failed"
    assert failing.count("POST", "/ship") == 1


def test_malformed_success_is_reconciled(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page(), page(item("s1")))
    api.on("GET", "/shipments/s1", details("s1"))
    api.on("POST", "/ship", jr(200, {"shipment": {}}))
    result = ship(make_client(api))
    assert result.status == "recovered" and result.labels_available is False
    assert isinstance(result.last_error, zk.InvalidResponseError)


def test_definite_error_raises(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", err("schema_validation_error", "service is required"))
    with pytest.raises(zk.ApiError) as exc:
        ship(make_client(api))
    assert exc.value.category == "validation"
    assert api.count("POST", "/ship") == 1


@pytest.mark.parametrize(
    ("reference", "reference_type"), [("", "reference_1"), ("R", ""), ("  ", "x")]
)
def test_invalid_inputs(make_client, api: FakeApi, reference: str, reference_type: str) -> None:
    with pytest.raises(zk.ConfigurationError):
        make_client(api).ship(dict(SHIPMENT), reference=reference, reference_type=reference_type)
    assert api.calls == []


def test_ship_test_mode_mismatch_sends_nothing(make_client, api: FakeApi) -> None:
    with pytest.raises(zk.TestModeMismatchError):
        make_client(api).ship({**SHIPMENT, "test": False}, reference=REF, reference_type="r")
    assert api.calls == []


def test_ship_uses_slow_timeout(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", jr(200, OK))
    ship(make_client(api))
    post = next(c for c in api.calls if c.method == "POST")
    assert post.extensions["timeout"]["read"] == 170.0


# -------------------------------------------------------------------------------------- batch


def batch_items(n: int) -> list[tuple[dict[str, Any], str, str]]:
    return [(dict(SHIPMENT), f"B-{i}", "reference_1") for i in range(n)]


def ok(i: int) -> dict[str, Any]:
    return {"shipment": {"id": f"s{i}", "tracking_number": f"T{i}", "packages": []}}


def lookups_by_reference(found: dict[str, list[dict[str, Any]]]) -> Any:
    """GET /shipments responder: returns `found[ref]` once the POST has happened."""
    state = {"posted": False}

    def respond(request: httpx.Request) -> httpx.Response:
        ref = request.url.params["tracking_number"]
        return page(*(found.get(ref, []) if state["posted"] else []))

    return respond, state


def test_batch_mixed_success_and_failure(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page())
    api.on(
        "POST",
        "/ship",
        jr(200, [ok(0), {"error": {"code": "schema_validation_error", "message": "bad"}}, ok(2)]),
    )
    results = make_client(api).ship_batch(batch_items(3))
    assert [r.status for r in results] == ["created", "failed", "created"]
    assert results[1].error is not None and results[1].error.category == "validation"
    body = api.bodies("POST", "/ship")[0]
    assert isinstance(body, list) and len(body) == 3
    assert all(b["shipment"]["test"] is True for b in body)
    assert [b["shipment"]["references"][0]["value"] for b in body] == ["B-0", "B-1", "B-2"]
    assert api.count("POST", "/ship") == 1


def test_batch_carrier_timeout_item_reconciled_individually(make_client, api: FakeApi) -> None:
    respond, state = lookups_by_reference({"B-1": [item("s1", ref="B-1")]})
    api.on("GET", "/shipments", respond)
    api.on("GET", "/shipments/s1", details("s1"))

    def post(request: httpx.Request) -> httpx.Response:
        state["posted"] = True
        timeout = {
            "code": "carrier_timeout",
            "message": "The carrier did not respond in time for this shipment request.",
        }
        return jr(200, [ok(0), {"error": timeout}])

    api.on("POST", "/ship", post)
    results = make_client(api).ship_batch(batch_items(2))
    assert [r.status for r in results] == ["created", "recovered"]
    after_post = api.calls[[c.method for c in api.calls].index("POST") + 1 :]
    looked_up = {
        c.url.params.get("tracking_number") for c in after_post if c.url.path == "/shipments"
    }
    assert looked_up == {"B-1"}
    assert api.count("POST", "/ship") == 1


def test_batch_whole_response_lost(make_client, api: FakeApi) -> None:
    respond, state = lookups_by_reference({"B-0": [item("s0", ref="B-0")]})
    api.on("GET", "/shipments", respond)
    api.on("GET", "/shipments/s0", details("s0"))

    def post(request: httpx.Request) -> httpx.Response:
        state["posted"] = True
        raise httpx.ReadTimeout("lost")

    api.on("POST", "/ship", post)
    results = make_client(api).ship_batch(batch_items(2))
    assert [r.status for r in results] == ["recovered", "unknown_outcome"]
    assert isinstance(results[1].last_error, zk.TransportError)
    assert api.count("POST", "/ship") == 1


def test_batch_response_length_mismatch(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", jr(200, [ok(0)]))
    results = make_client(api).ship_batch(batch_items(2))
    assert [r.status for r in results] == ["unknown_outcome", "unknown_outcome"]
    assert all(isinstance(r.last_error, zk.InvalidResponseError) for r in results)
    assert api.count("POST", "/ship") == 1


def test_batch_never_resubmits(make_client, api: FakeApi) -> None:
    api.on("GET", "/shipments", page())
    api.on("POST", "/ship", httpx.ConnectError("reset"))
    results = make_client(api).ship_batch(
        batch_items(3), policy=zk.ShipPolicy(resubmit_if_not_found=True)
    )
    assert {r.status for r in results} == {"unknown_outcome"}
    assert api.count("POST", "/ship") == 1


def test_batch_has_no_pre_lookup(make_client, api: FakeApi) -> None:
    api.on("POST", "/ship", jr(200, [ok(0), ok(1)]))
    results = make_client(api).ship_batch(batch_items(2))
    assert [r.status for r in results] == ["created", "created"]
    assert [c.method for c in api.calls] == ["POST"]


def test_batch_top_level_definite_error_raises(make_client, api: FakeApi) -> None:
    api.on("POST", "/ship", err("wrong_api_key"))
    with pytest.raises(zk.ApiError) as exc:
        make_client(api).ship_batch(batch_items(2))
    assert exc.value.category == "authentication"
    assert api.count("GET", "/shipments") == 0


def test_batch_validation(make_client, api: FakeApi) -> None:
    client = make_client(api)
    with pytest.raises(zk.ConfigurationError):
        client.ship_batch(batch_items(1))
    with pytest.raises(zk.ConfigurationError):
        client.ship_batch([(dict(SHIPMENT), "SAME", "r"), (dict(SHIPMENT), "SAME", "r")])
    assert api.calls == []
