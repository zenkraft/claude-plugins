"""Configuration, errors, transport, retries, redaction (all offline)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import httpx
import pytest
import zenkraft_client as zk

from conftest import API_KEY, FakeApi, FakeClock, err, jr

RATE_OK = {"rates": [{"service_type": "ground", "total": 1.0}]}

# --------------------------------------------------------------------------------- configuration


@pytest.mark.parametrize("key", ["", "   ", None])
def test_missing_or_empty_key(key: object) -> None:
    with pytest.raises(zk.ConfigurationError):
        zk.ZenkraftClient(key)  # type: ignore[arg-type]


def test_missing_key_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZENKRAFT_API_KEY", raising=False)
    with pytest.raises(zk.ConfigurationError):
        zk.ZenkraftClient.from_env()


@pytest.mark.parametrize("region", ["usa", "", "de"])
def test_invalid_region(region: str) -> None:
    with pytest.raises(zk.ConfigurationError):
        zk.ZenkraftClient(API_KEY, region=region)


def test_region_normalised() -> None:
    with zk.ZenkraftClient(API_KEY, region=" EU ") as client:
        assert client.base_url == "https://api.eu.zenkraft.com"


def test_default_test_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZENKRAFT_API_KEY", API_KEY)
    monkeypatch.delenv("ZENKRAFT_TEST", raising=False)
    monkeypatch.delenv("ZENKRAFT_REGION", raising=False)
    with zk.ZenkraftClient.from_env() as client:
        assert client.test is True
        assert client.region == "us"
    assert zk.ZenkraftClient(API_KEY).test is True


@pytest.mark.parametrize(
    ("value", "expected"), [("false", False), ("0", False), (" TRUE ", True), ("1", True)]
)
def test_explicit_env_values(monkeypatch: pytest.MonkeyPatch, value: str, expected: bool) -> None:
    monkeypatch.setenv("ZENKRAFT_API_KEY", API_KEY)
    monkeypatch.setenv("ZENKRAFT_TEST", value)
    with zk.ZenkraftClient.from_env() as client:
        assert client.test is expected


def test_explicit_production() -> None:
    assert zk.ZenkraftClient(API_KEY, test=False).test is False


@pytest.mark.parametrize("value", ["yes", "", "off", "prod"])
def test_invalid_test_env(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("ZENKRAFT_API_KEY", API_KEY)
    monkeypatch.setenv("ZENKRAFT_TEST", value)
    with pytest.raises(zk.ConfigurationError):
        zk.ZenkraftClient.from_env()


def test_test_flag_must_be_bool() -> None:
    with pytest.raises(zk.ConfigurationError):
        zk.ZenkraftClient(API_KEY, test="false")  # type: ignore[arg-type]


def test_test_override_mismatch_sends_nothing(make_client, api: FakeApi) -> None:
    api.on("POST", "/rate", jr(200, RATE_OK))
    client = make_client(api)
    with pytest.raises(zk.TestModeMismatchError):
        client.rate({"shipping_account": "1", "test": False})
    assert isinstance(zk.TestModeMismatchError("x"), zk.ConfigurationError)
    prod = make_client(api, test=False)
    with pytest.raises(zk.TestModeMismatchError):
        prod.request(
            "POST", "/cancel", json={"cancel": {"test": True}}, kind=zk.OperationKind.NON_IDEMPOTENT
        )
    assert api.calls == []


def test_same_test_value_ok_and_test_always_set(make_client, api: FakeApi) -> None:
    api.on("POST", "/rate", jr(200, RATE_OK))
    api.on("POST", "/track", jr(200, {"tracking_stage": "DELIVERED"}))
    api.on("POST", "/returns", jr(200, {"ok": 1}))
    client = make_client(api)
    assert client.rate({"shipping_account": "1", "test": True}) == RATE_OK["rates"]
    client.rate({"shipping_account": "1"})
    client.track("1", "TEST100000005")
    client.request(
        "POST", "/returns", json={"returns": {"x": 1}}, kind=zk.OperationKind.NON_IDEMPOTENT
    )
    assert [b["shipment"]["test"] for b in api.bodies("POST", "/rate")] == [True, True]
    track = api.bodies("POST", "/track")[0]["track"]
    assert track == {
        "shipping_account": "1",
        "tracking_number": "TEST100000005",
        "webhooks": False,
        "refresh": False,
        "test": True,
    }
    assert api.bodies("POST", "/returns")[0]["returns"]["test"] is True


def test_absolute_url_path_refused(make_client, api: FakeApi) -> None:
    client = make_client(api)
    for path in ("https://evil.example/x", "//evil.example/x", "meta"):
        with pytest.raises(zk.ConfigurationError):
            client.request("GET", path)
    assert api.calls == []


def test_key_header_and_path_encoding(make_client, api: FakeApi) -> None:
    api.on("GET", "/meta/carrier/a/b", jr(200, {"name": "x"}))
    client = make_client(api)
    client.carrier_meta("a/b")
    request = api.calls[0]
    assert request.headers["zkkey"] == API_KEY
    assert request.url.raw_path == b"/meta/carrier/a%2Fb"


# ----------------------------------------------------------------------------------- redaction


class Boom(Exception):
    pass


def test_key_never_in_repr_errors_logs_or_results(
    make_client, api: FakeApi, caplog: pytest.LogCaptureFixture
) -> None:
    events: list[dict] = []
    api.on(
        "GET",
        "/shippingaccount",
        err("api_exception", f"bad key {API_KEY}", detail={"zkkey": API_KEY}),
    )
    api.on("GET", "/webhook", httpx.ConnectError(f"failed with {API_KEY}"))
    client = make_client(api, on_request=events.append, on_response=events.append)
    assert API_KEY not in repr(client) and API_KEY not in str(client)
    assert "***" in repr(client)
    with pytest.raises(zk.ApiError) as api_exc:
        client.list_shipping_accounts()
    with pytest.raises(zk.TransportError) as transport_exc:
        client.list_webhooks()
    for exc in (api_exc.value, transport_exc.value):
        assert API_KEY not in str(exc) and API_KEY not in repr(exc)
        assert API_KEY not in exc.message
    assert "detail" not in str(api_exc.value) and "zkkey" not in str(api_exc.value)
    assert events and API_KEY not in json.dumps(events)
    assert {"method", "path", "status", "request_id", "duration"} <= set(events[1])
    result = zk.ShipResult("unknown_outcome", "REF-1", last_error=api_exc.value)
    assert API_KEY not in str(result) and API_KEY not in repr(result)
    with caplog.at_level(logging.DEBUG):
        pass
    assert API_KEY not in caplog.text


def test_redact_nested() -> None:
    value = {
        "zkkey": "a",
        "Authorization": "b",
        "auth": {"Account_Number": "c", "meter_number": "d", "password": "e", "ok": 1},
        "list": [{"token": "f", "api_key": "g", "apikey": "h", "secret": "i", "key": "j"}],
    }
    out = zk.redact(value)
    assert out["auth"]["ok"] == 1
    flat = json.dumps(out)
    for leaked in '"a"', '"b"', '"c"', '"d"', '"e"', '"f"', '"g"', '"h"', '"i"', '"j"':
        assert leaked not in flat
    assert value["zkkey"] == "a"  # input untouched


def test_logging_hook_failure_does_not_break_request(make_client, api: FakeApi) -> None:
    api.on("GET", "/shippingaccount", jr(200, []))

    def bad_hook(event: dict) -> None:
        raise Boom()

    assert make_client(api, on_response=bad_hook).list_shipping_accounts() == []


# ---------------------------------------------------------------------------------- responses


def test_redirect_not_followed(make_client, api: FakeApi) -> None:
    api.on(
        "GET",
        "/shippingaccount",
        httpx.Response(302, headers={"Location": "https://elsewhere.example/"}),
    )
    with pytest.raises(zk.InvalidResponseError) as exc:
        make_client(api).list_shipping_accounts()
    assert exc.value.status == 302
    assert api.count("GET", "/shippingaccount") == 1
    assert len(api.calls) == 1


def test_success_and_request_id(make_client, api: FakeApi) -> None:
    events: list[dict] = []
    api.on("POST", "/rate", jr(200, RATE_OK, request_id="req-42"))
    client = make_client(api, on_response=events.append)
    assert client.rate({}) == RATE_OK["rates"]
    assert events[-1]["request_id"] == "req-42" and events[-1]["status"] == 200


def test_400_known_code(make_client, api: FakeApi) -> None:
    api.on(
        "POST",
        "/rate",
        err("carrier_exception", "Invalid postcode", detail={"raw": "x"}, request_id="req-7"),
    )
    with pytest.raises(zk.ApiError) as exc:
        make_client(api).rate({})
    e = exc.value
    assert (e.code, e.category, e.status, e.request_id) == (
        "carrier_exception",
        "carrier_rejection",
        400,
        "req-7",
    )
    assert e.message == "Invalid postcode" and e.detail == {"raw": "x"}
    assert "raw" not in str(e)
    assert api.count("POST", "/rate") == 1


def test_400_unknown_code_unclassified_not_retried(make_client, api: FakeApi) -> None:
    api.on("POST", "/rate", err("brand_new_code"))
    with pytest.raises(zk.ApiError) as exc:
        make_client(api).rate({})
    assert exc.value.category == "unclassified"
    assert api.count("POST", "/rate") == 1


def test_400_null_code(make_client, api: FakeApi) -> None:
    api.on("POST", "/rate", err(None, "Invalid JSON"))
    with pytest.raises(zk.ApiError) as exc:
        make_client(api).rate({})
    assert exc.value.code is None and exc.value.category == "validation"


@pytest.mark.parametrize(
    ("code", "status", "category"),
    [
        ("wrong_api_key", 400, "authentication"),
        ("carrier_authentication", 400, "account"),
        ("api_exception", 400, "validation"),
        ("carrier_method_not_supported", 400, "unsupported"),
        ("carrier_timeout", 400, "carrier_temporary"),
        ("carrier_throttling", 400, "carrier_throttling"),
        ("request_timeout", 504, "infrastructure"),
        ("unexpected_exception", 400, "infrastructure"),
        ("carrier_large_manifest", 400, "pending"),
        (None, 502, "infrastructure"),
    ],
)
def test_classify(code: str | None, status: int, category: str) -> None:
    assert zk.classify(code, status) == category


def test_404_html(make_client, api: FakeApi) -> None:
    api.on("GET", "/shippingaccount", httpx.Response(404, text="<html>Not Found</html>"))
    with pytest.raises(zk.InvalidResponseError) as exc:
        make_client(api).list_shipping_accounts()
    assert exc.value.status == 404
    assert api.count("GET", "/shippingaccount") == 1


def test_meta_unknown_carrier_404_json(make_client, api: FakeApi) -> None:
    api.on("GET", "/meta/carrier/nope", jr(404, {"message": "Carrier not found"}))
    with pytest.raises(zk.ApiError) as exc:
        make_client(api).carrier_meta("nope")
    assert exc.value.status == 404 and exc.value.code is None


def test_429_is_not_an_api_behaviour(make_client, api: FakeApi) -> None:
    api.on("GET", "/shippingaccount", httpx.Response(429, text="slow down"))
    with pytest.raises(zk.InvalidResponseError) as exc:
        make_client(api).list_shipping_accounts()
    assert exc.value.status == 429
    assert api.count("GET", "/shippingaccount") == 1


def test_500_retried_then_raises(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("GET", "/shippingaccount", err("unexpected_exception", status=500))
    with pytest.raises(zk.ApiError) as exc:
        make_client(api).list_shipping_accounts()
    assert exc.value.category == "infrastructure"
    assert api.count("GET", "/shippingaccount") == 3
    assert clock.sleeps == [1.0, 2.0]


def test_502_html_retried(make_client, api: FakeApi) -> None:
    assert zk.InvalidResponseError("x", status=502).category == "infrastructure"
    assert zk.InvalidResponseError("x", status=404).category == "invalid_response"
    assert zk.TransportError("x").category == "transport"
    assert zk.ConfigurationError("x").category == "configuration"
    api.on(
        "GET", "/shippingaccount", httpx.Response(502, text="<html>Bad gateway</html>"), jr(200, [])
    )
    assert make_client(api).list_shipping_accounts() == []
    assert api.count("GET", "/shippingaccount") == 2


def test_503_retried(make_client, api: FakeApi) -> None:
    api.on(
        "GET", "/shippingaccount", httpx.Response(503), httpx.Response(503), jr(200, [{"id": "1"}])
    )
    assert make_client(api).list_shipping_accounts() == [{"id": "1"}]


def test_504_request_timeout_without_request_id(make_client, api: FakeApi) -> None:
    api.on("POST", "/cancel", err("request_timeout", "timeout", status=504, request_id=None))
    with pytest.raises(zk.ApiError) as exc:
        make_client(api).cancel("1", "T")
    e = exc.value
    assert (e.code, e.status, e.request_id, e.category) == (
        "request_timeout",
        504,
        None,
        "infrastructure",
    )
    assert api.count("POST", "/cancel") == 1  # cancel is never retried


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b'{"rates": [', headers={"Content-Type": "application/json"}),
        httpx.Response(200, content=b""),
        httpx.Response(200, text="OK"),
        jr(200, {"no_rates": []}),
        jr(200, {"rates": "nope"}),
    ],
    ids=["malformed-json", "empty", "non-json", "missing-rates", "wrong-type"],
)
def test_invalid_success_bodies(make_client, api: FakeApi, response: httpx.Response) -> None:
    api.on("POST", "/rate", response)
    with pytest.raises(zk.InvalidResponseError):
        make_client(api).rate({})
    assert api.count("POST", "/rate") == 1


def test_transport_error(make_client, api: FakeApi) -> None:
    api.on("GET", "/shippingaccount", httpx.ConnectError("reset"), jr(200, []))
    assert make_client(api).list_shipping_accounts() == []
    api2 = FakeApi().on("POST", "/cancel", httpx.ReadTimeout("slow"))
    with pytest.raises(zk.TransportError) as exc:
        make_client(api2).cancel("1", "T")
    assert exc.value.request_id is None and exc.value.status is None
    assert api2.count("POST", "/cancel") == 1


class _BrokenStream(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        yield b'{"rates": '
        raise httpx.ReadError("connection reset mid-body")


class _SlowStream(httpx.SyncByteStream):
    def __init__(self, clock: FakeClock, step: float) -> None:
        self.clock, self.step = clock, step

    def __iter__(self) -> Iterator[bytes]:
        for chunk in (b'{"rates": ', b"[]", b"}"):
            self.clock.now += self.step
            yield chunk


def test_body_read_failure(make_client, api: FakeApi) -> None:
    api.on("POST", "/cancel", lambda r: httpx.Response(200, stream=_BrokenStream()))
    with pytest.raises(zk.TransportError):
        make_client(api).cancel("1", "T")


def test_overall_request_deadline_while_reading_body(
    make_client, api: FakeApi, clock: FakeClock
) -> None:
    # Each chunk takes 40 s: no single read is slow, but the whole body exceeds the 90 s deadline.
    api.on("POST", "/cancel", lambda r: httpx.Response(200, stream=_SlowStream(clock, 40.0)))
    client = make_client(api, timeouts=zk.Timeouts(slow=90.0))
    with pytest.raises(zk.TransportError) as exc:
        client.cancel("1", "T")
    assert "deadline" in str(exc.value)


def test_per_request_timeouts_by_kind(make_client, api: FakeApi) -> None:
    api.on("POST", "/rate", jr(200, RATE_OK))
    api.on("GET", "/shippingaccount", jr(200, []))
    api.on("POST", "/cancel", jr(200, {"status": "ok"}))
    client = make_client(api)
    client.rate({})
    client.list_shipping_accounts()
    client.cancel("1", "T")
    reads = [c.extensions["timeout"]["read"] for c in api.calls]
    connects = [c.extensions["timeout"]["connect"] for c in api.calls]
    assert reads == [90.0, 30.0, 170.0]
    assert connects == [10.0, 10.0, 10.0]


def test_response_size_cap(make_client, api: FakeApi) -> None:
    api.on("GET", "/shippingaccount", jr(200, ["x" * 100]))
    with pytest.raises(zk.InvalidResponseError):
        make_client(api, max_response_bytes=50).list_shipping_accounts()


# -------------------------------------------------------------------------------------- retries


def test_rate_retried_on_carrier_timeout(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("POST", "/rate", err("carrier_timeout"), jr(200, RATE_OK))
    assert make_client(api).rate({}) == RATE_OK["rates"]
    assert api.count("POST", "/rate") == 2 and clock.sleeps == [1.0]


@pytest.mark.parametrize(
    "response",
    [
        err("carrier_timeout"),
        err(None, status=500),
        httpx.ConnectError("x"),
        err("carrier_throttling"),
    ],
)
def test_cancel_never_retried(
    make_client, api: FakeApi, clock: FakeClock, response: object
) -> None:
    api.on("POST", "/cancel", response)  # type: ignore[arg-type]
    with pytest.raises(zk.ZenkraftError):
        make_client(api).cancel("1", "T")
    assert api.count("POST", "/cancel") == 1 and clock.sleeps == []


def test_throttling_longer_backoff(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("POST", "/rate", err("carrier_throttling"))
    with pytest.raises(zk.ApiError) as exc:
        make_client(api).rate({})
    assert exc.value.category == "carrier_throttling"
    assert api.count("POST", "/rate") == 3  # 2 retries
    assert clock.sleeps == [30.0, 60.0]


def test_throttling_honours_retry_after(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("POST", "/rate", err("carrier_throttling", **{"Retry-After": "7"}), jr(200, RATE_OK))
    make_client(api).rate({})
    assert clock.sleeps == [7.0]


def test_not_retried_categories(make_client, api: FakeApi) -> None:
    for code in (
        "schema_validation_error",
        "wrong_api_key",
        "account_expired",
        "carrier_exception",
    ):
        local = FakeApi().on("POST", "/rate", err(code))
        with pytest.raises(zk.ApiError):
            make_client(local).rate({})
        assert local.count("POST", "/rate") == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"max_attempts": 11},
        {"base_delay": 0},
        {"base_delay": 5, "max_delay": 1},
        {"operation_deadline": 0},
    ],
)
def test_retry_config_validation(kwargs: dict) -> None:
    with pytest.raises(zk.ConfigurationError):
        zk.RetryConfig(**kwargs)


def test_timeouts_and_policy_validation() -> None:
    with pytest.raises(zk.ConfigurationError):
        zk.Timeouts(fast=0)
    with pytest.raises(zk.ConfigurationError):
        zk.ShipPolicy(reconcile_deadline=0)
    with pytest.raises(zk.ConfigurationError):
        zk.ShipPolicy(reconcile_delays=(-1.0,))


def test_overall_deadline_stops_retries(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("GET", "/shippingaccount", httpx.Response(503))
    retry = zk.RetryConfig(max_attempts=10, base_delay=1.0, max_delay=30.0, operation_deadline=10.0)
    with pytest.raises(zk.InvalidResponseError):
        make_client(api, retry=retry).list_shipping_accounts()
    # sleeps 1, 2, 4 (= 7 s); the next 8 s sleep would cross the 10 s deadline.
    assert clock.sleeps == [1.0, 2.0, 4.0]
    assert api.count("GET", "/shippingaccount") == 4


# ----------------------------------------------------------------------------- other operations


def test_meta_cache(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("GET", "/meta/carrier/ups_rest", jr(200, {"name": "UPS"}))
    client = make_client(api, meta_cache_ttl=60.0)
    client.carrier_meta("ups_rest")
    client.carrier_meta("ups_rest")
    assert api.count("GET", "/meta/carrier/ups_rest") == 1
    client.carrier_meta("ups_rest", cache_bypass=True)
    assert api.count("GET", "/meta/carrier/ups_rest") == 2
    clock.now += 61
    client.carrier_meta("ups_rest")
    assert api.count("GET", "/meta/carrier/ups_rest") == 3


def test_manifest_pending(make_client, api: FakeApi) -> None:
    api.on("POST", "/manifest", err("carrier_large_manifest", detail="m-123"))
    api.on(
        "GET",
        "/manifest/m-123",
        err("carrier_large_manifest", detail="m-123"),
        jr(200, {"manifest": {"id": "m-123"}}),
    )
    client = make_client(api)
    pending = client.create_manifest("1", ["T1", "T2"])
    assert pending == zk.ManifestPending("m-123", "req-1")
    assert isinstance(client.get_manifest("m-123"), zk.ManifestPending)
    assert client.get_manifest("m-123") == {"manifest": {"id": "m-123"}}
    assert api.bodies("POST", "/manifest")[0]["manifest"]["test"] is True


def test_register_webhook_account_id_must_be_int(make_client, api: FakeApi) -> None:
    api.on("POST", "/webhook", jr(200, {"webhook": {"id": "w1"}}))
    client = make_client(api)
    with pytest.raises(zk.ConfigurationError):
        client.register_webhook({"callback": "https://x.test/h", "shipping_account_id": "123"})
    assert client.register_webhook(
        {"callback": "https://x.test/h", "shipping_account_id": 123}
    ) == {"webhook": {"id": "w1"}}
    assert "test" not in api.bodies("POST", "/webhook")[0]["webhook"]


def test_delete_webhook_empty_body(make_client, api: FakeApi) -> None:
    api.on("DELETE", "/webhook/w1", httpx.Response(204))
    assert make_client(api).delete_webhook("w1") is None


def test_request_default_kind(make_client, api: FakeApi) -> None:
    api.on("GET", "/location", httpx.Response(503), jr(200, {"locations": []}))
    api.on("POST", "/location", httpx.Response(503))
    client = make_client(api)
    assert client.request("GET", "/location") == {"locations": []}
    with pytest.raises(zk.InvalidResponseError):
        client.request("POST", "/location", json={"location": {}})
    assert api.count("GET", "/location") == 2 and api.count("POST", "/location") == 1


def test_throttling_half_fixed_half_jitter(make_client, api: FakeApi, clock: FakeClock) -> None:
    api.on("POST", "/rate", err("carrier_throttling"))
    with pytest.raises(zk.ApiError):
        make_client(api, jitter=lambda: 0.0).rate({})
    assert clock.sleeps == [15.0, 30.0]
