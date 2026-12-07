"""Webhook signature verification and the framework-agnostic handler (offline)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any

import pytest
import zenkraft_client as zk

KEY = "zk_webhook_key_current"
OLD_KEY = "zk_webhook_key_previous"
FIXED_NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)

TRACKING = {
    "carrier": "ups_rest",
    "tracking_number": "1Z999",
    "reference_number": "ORDER-1-1",
    "tracking_stage": "OUT_FOR_DELIVERY",
    "status": "On vehicle",
    "checkpoints": [
        {
            "time": "2026-12-10T07:16:00",
            "tracking_stage": "OUT_FOR_DELIVERY",
            "status_code": "OD",
            "description": "On vehicle",
        },
        {
            "time": "2026-12-09T22:13:00",
            "tracking_stage": "IN_TRANSIT",
            "status_code": "AR",
            "description": "At facility",
        },
    ],
}
RETURN = {
    "id": "ret-1",
    "created": "2026-12-01",
    "return_method": {"id": "rm1"},
    "return_lines": [{"sku": "A"}],
    "shipment": {
        "id": "s1",
        "tracking_number": "1ZR",
        "reference_number": "R-1",
        "status": "CREATED",
    },
}


def sign(body: bytes, key: str = KEY) -> str:
    return base64.b64encode(hmac.new(key.encode(), body, hashlib.sha256).digest()).decode()


class MemoryStore:
    def __init__(self, fail: bool = False) -> None:
        self.events: dict[str, dict[str, Any]] = {}
        self.fail = fail

    def save(self, event: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("db down")
        self.events.setdefault(event["delivery_key"], event)  # duplicate = success


def call(
    body: bytes, headers: dict[str, str], store: MemoryStore | None = None, **kw: Any
) -> tuple[int, dict]:
    return zk.handle_webhook(
        body, headers, store or MemoryStore(), kw.pop("keys", KEY), now=lambda: FIXED_NOW, **kw
    )


def raw(payload: Any) -> bytes:
    return json.dumps(payload).encode()


def test_valid_signature() -> None:
    body = raw(TRACKING)
    assert zk.verify_signature(body, sign(body), KEY) is True


@pytest.mark.parametrize("header", [None, "", "abc", sign(b"other"), "é" * 44, sign(b"x")[:-2]])
def test_invalid_or_missing_signature(header: str | None) -> None:
    assert zk.verify_signature(raw(TRACKING), header, KEY) is False


def test_non_ascii_body_and_header_never_raise() -> None:
    body = json.dumps({"status": "Zugestellt – Müller ✓"}, ensure_ascii=False).encode("utf-8")
    assert zk.verify_signature(body, sign(body), KEY) is True
    assert zk.verify_signature(body, "ü" + sign(body)[1:], KEY) is False


def test_modified_body_fails() -> None:
    body = raw(TRACKING)
    header = sign(body)
    reserialised = json.dumps(json.loads(body), separators=(",", ":")).encode()
    assert zk.verify_signature(reserialised, header, KEY) is False
    assert zk.verify_signature(body + b" ", header, KEY) is False


def test_key_rotation() -> None:
    body = raw(TRACKING)
    assert zk.verify_signature_any(body, sign(body, OLD_KEY), [KEY, OLD_KEY]) is True
    assert zk.verify_signature_any(body, sign(body, "other"), [KEY, OLD_KEY]) is False
    status, _ = call(body, {"X-Zenkraft-Hmac-SHA256": sign(body, OLD_KEY)}, keys=[KEY, OLD_KEY])
    assert status == 200


def test_handler_valid_event() -> None:
    body = raw(TRACKING)
    store = MemoryStore()
    status, response = call(
        body, {"X-Zenkraft-Hmac-SHA256": sign(body), "X-Zenkraft-Webhook-Id": "wh-1"}, store
    )
    assert (status, response) == (200, {"ok": True})
    (event,) = store.events.values()
    assert event["delivery_key"] == hashlib.sha256(body).hexdigest()
    assert event["webhook_id"] == "wh-1"
    assert event["kind"] == "tracking"
    assert event["received_at"] == FIXED_NOW.isoformat()
    assert event["payload"] == TRACKING


def test_handler_headers_case_insensitive() -> None:
    body = raw(TRACKING)
    assert call(body, {"x-zenkraft-hmac-sha256": sign(body)})[0] == 200


def test_handler_missing_and_invalid_signature() -> None:
    body = raw(TRACKING)
    store = MemoryStore()
    assert call(body, {}, store)[0] == 401
    assert call(body, {"X-Zenkraft-Hmac-SHA256": "nope"}, store)[0] == 401
    assert call(body, {"X-Zenkraft-Hmac-SHA256": "ä" * 44}, store)[0] == 401
    assert store.events == {}


def test_handler_oversize_413_before_signature() -> None:
    body = b"{" + b" " * 2000 + b"}"
    assert call(body, {"X-Zenkraft-Hmac-SHA256": sign(body)}, max_body_bytes=1000)[0] == 413


@pytest.mark.parametrize("body", [b"{not json", b"[1, 2]", b"\xff\xfe", b""])
def test_handler_invalid_json_400(body: bytes) -> None:
    assert call(body, {"X-Zenkraft-Hmac-SHA256": sign(body)})[0] == 400


def test_handler_store_failure_500() -> None:
    body = raw(TRACKING)
    status, response = call(body, {"X-Zenkraft-Hmac-SHA256": sign(body)}, MemoryStore(fail=True))
    assert status == 500 and "db down" not in json.dumps(response)


def test_handler_requires_a_key() -> None:
    with pytest.raises(zk.ConfigurationError):
        zk.handle_webhook(b"{}", {}, MemoryStore(), [""])


def test_duplicate_delivery_key_stable() -> None:
    body = raw(TRACKING)
    store = MemoryStore()
    headers = {"X-Zenkraft-Hmac-SHA256": sign(body)}
    assert call(body, headers, store)[0] == 200
    assert call(body, headers, store)[0] == 200
    assert len(store.events) == 1


def test_return_event_kind() -> None:
    body = raw(RETURN)
    store = MemoryStore()
    assert call(body, {"X-Zenkraft-Hmac-SHA256": sign(body)}, store)[0] == 200
    (event,) = store.events.values()
    assert event["kind"] == "return"
    assert zk.webhook_kind({**RETURN, "tracking_stage": "CREATED"}) == "tracking"
    keys = zk.checkpoint_keys(RETURN)
    assert len(keys) == 1
    moved = {**RETURN, "shipment": {**RETURN["shipment"], "status": "IN_TRANSIT"}}
    assert zk.checkpoint_keys(moved) != keys


def test_event_without_checkpoints() -> None:
    payload = {k: v for k, v in TRACKING.items() if k != "checkpoints"}
    body = raw(payload)
    assert call(body, {"X-Zenkraft-Hmac-SHA256": sign(body)})[0] == 200
    assert zk.checkpoint_keys(payload) == []
    assert zk.checkpoint_keys({**payload, "checkpoints": None}) == []


def test_checkpoint_keys() -> None:
    keys = zk.checkpoint_keys(TRACKING)
    assert len(keys) == 2 and len(set(keys)) == 2
    assert zk.checkpoint_keys(json.loads(json.dumps(TRACKING))) == keys  # stable
    other_carrier = zk.checkpoint_keys({**TRACKING, "carrier": "fedex"})
    other_number = zk.checkpoint_keys({**TRACKING, "tracking_number": "1Z000"})
    assert not set(keys) & set(other_carrier)
    assert not set(keys) & set(other_number)
    # A redelivered payload with one new checkpoint shares the old checkpoint's key.
    newer = {
        **TRACKING,
        "checkpoints": [
            {
                "time": "2026-12-10T12:00:00",
                "tracking_stage": "DELIVERED",
                "status_code": "D",
                "description": "Delivered",
            },
            *TRACKING["checkpoints"],
        ],
    }
    assert set(keys) < set(zk.checkpoint_keys(newer))


def test_checkpoint_key_format_matches_typescript() -> None:
    cp = TRACKING["checkpoints"][0]
    fields = [
        "ups_rest",
        "1Z999",
        "",
        cp["time"],
        cp["status_code"],
        cp["tracking_stage"],
        cp["description"],
    ]
    assert zk.checkpoint_keys(TRACKING)[0] == hashlib.sha256("|".join(fields).encode()).hexdigest()
    fields[2] = "true"
    expected = hashlib.sha256("|".join(fields).encode()).hexdigest()
    assert zk.checkpoint_keys({**TRACKING, "is_return": True})[0] == expected
    fields[2] = "false"
    expected = hashlib.sha256("|".join(fields).encode()).hexdigest()
    assert zk.checkpoint_keys({**TRACKING, "is_return": False})[0] == expected
