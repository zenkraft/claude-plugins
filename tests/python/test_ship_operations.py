from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = (
    ROOT
    / "plugins"
    / "zenkraft-api"
    / "skills"
    / "zenkraft-api-integration"
    / "templates"
    / "python"
)
# conftest.py normally puts templates/python on sys.path; keep this file runnable on its own.
if str(TEMPLATES) not in sys.path:
    sys.path.insert(0, str(TEMPLATES))

import pytest
from ship_operations import (
    ALLOWED_TRANSITIONS,
    FingerprintMismatchError,
    InvalidTransitionError,
    LeaseLostError,
    OperationConflictError,
    ReferenceInUseError,
    ShipOperationError,
    ShipOperationStore,
    ShipState,
    request_fingerprint,
    run_ship,
)


# -- fakes (no network, no zenkraft_client import) ------------------------------------------------
class ApiError(Exception):
    def __init__(self, code: str, request_id: str = "req-err") -> None:
        super().__init__(code)
        self.code = code
        self.request_id = request_id


class ConfigurationError(Exception):
    pass


@dataclass
class FakeResult:
    status: str
    response: Any = None
    shipment: Any = None
    matches: tuple[Any, ...] = ()
    request_id: str | None = "req-1"
    error: Any = None


@dataclass
class FakePolicy:
    lookup_before_create: bool = True


@dataclass
class FakeClient:
    outcomes: list[Any] = field(default_factory=list)
    region: str = "us"
    test: bool = True
    delay: float = 0.0
    calls: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def ship(
        self, shipment: dict[str, Any], *, reference: str, reference_type: str, **kw: Any
    ) -> Any:
        with self.lock:
            self.calls.append({"reference": reference, "reference_type": reference_type, **kw})
            outcome = self.outcomes.pop(0) if self.outcomes else created()
        if self.delay:
            time.sleep(self.delay)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def created(sid: str = "123", tn: str = "1Z999") -> FakeResult:
    return FakeResult(
        "created",
        response={
            "shipment": {
                "id": sid,
                "tracking_number": tn,
                "packages": [{"tracking_number": tn, "label": "https://x/label/a.pdf"}],
            }
        },
    )


SHIPMENT: dict[str, Any] = {
    "shipping_account": "acc-1",
    "service": "ups_ground",
    "sender": {"name": "Alice Sender", "phone": "+15550001111", "country": "US"},
    "recipient": {"name": "Bob Receiver", "street1": "1 Secret Lane", "country": "US"},
    "packages": [{"weight": 1}],
}


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> ShipOperationStore:
    return ShipOperationStore(tmp_path / "ops.db", lease_seconds=60, max_attempts=3, clock=clock)


def ship(store: ShipOperationStore, client: FakeClient, worker: str = "w1", **kw: Any) -> Any:
    shipment = kw.pop("shipment", SHIPMENT)
    return run_ship(
        store, client, "order-1/parcel-1", shipment, "ORDER-1-1", "reference_1", worker, **kw
    )


# -- outcomes -------------------------------------------------------------------------------------
def test_created_recorded(store: ShipOperationStore) -> None:
    client = FakeClient([created("555", "1ZABC")])
    out = ship(store, client)
    assert out.claimed and out.state is ShipState.SUCCEEDED
    rec = out.record
    assert (rec.outcome, rec.zenkraft_shipment_id, rec.tracking_numbers) == (
        "created",
        "555",
        ("1ZABC",),
    )
    assert rec.attempt_count == 1 and rec.lease_owner is None and rec.environment == "test"
    # Final: a second run makes no call.
    again = ship(store, client)
    assert not again.claimed and again.state is ShipState.SUCCEEDED
    assert len(client.calls) == 1


def test_recovered_recorded(store: ShipOperationStore) -> None:
    item = {"id": 77, "tracking_number": "1ZREC", "reference_number": "ORDER-1-1"}
    out = ship(store, FakeClient([FakeResult("recovered", shipment=item)]))
    assert out.state is ShipState.SUCCEEDED
    assert (out.record.outcome, out.record.zenkraft_shipment_id) == ("recovered", "77")
    assert out.record.tracking_numbers == ("1ZREC",)


def test_unknown_outcome_then_reconcile(store: ShipOperationStore) -> None:
    client = FakeClient(
        [
            FakeResult("unknown_outcome", request_id=None),
            FakeResult("recovered", shipment={"id": 9}),
        ]
    )
    first = ship(store, client)
    assert first.state is ShipState.UNKNOWN_OUTCOME and first.record.lease_owner is None
    second = ship(store, client, worker="w2")
    assert second.claimed and second.state is ShipState.SUCCEEDED
    assert second.record.attempt_count == 2
    assert len(client.calls) == 2  # each call is client.ship(), which looks up before posting


def test_requires_reconciliation_recorded_and_resolved(store: ShipOperationStore) -> None:
    matches = ({"id": 1, "tracking_number": "A"}, {"id": 2, "tracking_number": "B"})
    out = ship(store, FakeClient([FakeResult("requires_reconciliation", matches=matches)]))
    assert out.state is ShipState.REQUIRES_RECONCILIATION
    assert out.record.tracking_numbers == ("A", "B")
    assert not ship(store, FakeClient()).claimed  # not claimable until a person resolves it
    rec = store.resolve(
        "order-1/parcel-1", ShipState.SUCCEEDED, zenkraft_shipment_id="1", tracking_numbers=["A"]
    )
    assert rec.state is ShipState.SUCCEEDED and rec.zenkraft_shipment_id == "1"


def test_definite_api_error_first_attempt_failed(store: ShipOperationStore) -> None:
    out = ship(store, FakeClient([ApiError("schema_validation_error", "req-9")]))
    assert out.state is ShipState.FAILED
    assert (out.record.last_error_code, out.record.last_request_id) == (
        "schema_validation_error",
        "req-9",
    )
    assert isinstance(out.error, ApiError)
    fixed = dict(SHIPMENT, service="ups_2nd_day_air")
    rec = store.retry_failed("order-1/parcel-1", fixed)
    assert rec.state is ShipState.PENDING and rec.attempt_count == 0
    assert ship(store, FakeClient(), shipment=fixed).state is ShipState.SUCCEEDED


def test_batch_failed_status_recorded(store: ShipOperationStore) -> None:
    out = ship(store, FakeClient([FakeResult("failed", error=ApiError("carrier_exception"))]))
    assert out.state is ShipState.FAILED and out.record.last_error_code == "carrier_exception"


def test_definite_error_after_unknown_needs_reconciliation(store: ShipOperationStore) -> None:
    client = FakeClient([FakeResult("unknown_outcome"), ApiError("carrier_exception")])
    ship(store, client)
    out = ship(store, client)
    assert out.state is ShipState.REQUIRES_RECONCILIATION  # earlier attempt may exist


def test_unexpected_exception_recorded_as_unknown(store: ShipOperationStore) -> None:
    with pytest.raises(RuntimeError):
        ship(store, FakeClient([RuntimeError("boom")]))
    rec = store.get("order-1/parcel-1")
    assert (
        rec is not None
        and rec.state is ShipState.UNKNOWN_OUTCOME
        and rec.last_error_code == "RuntimeError"
    )


def test_configuration_error_first_attempt_is_failed(store: ShipOperationStore) -> None:
    with pytest.raises(ConfigurationError):
        ship(store, FakeClient([ConfigurationError("test mode mismatch")]))
    rec = store.get("order-1/parcel-1")
    assert rec is not None and rec.state is ShipState.FAILED


# -- concurrency and leases -----------------------------------------------------------------------
def test_claim_exclusive_across_threads(tmp_path: Path) -> None:
    store = ShipOperationStore(tmp_path / "ops.db", lease_seconds=60)
    client = FakeClient(delay=0.2)
    barrier = threading.Barrier(2)
    results: list[Any] = []

    def worker(name: str) -> None:
        barrier.wait()
        results.append(ship(store, client, worker=name))

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(client.calls) == 1
    assert sorted(r.claimed for r in results) == [False, True]


def test_raw_claim_race(tmp_path: Path) -> None:
    store = ShipOperationStore(tmp_path / "ops.db")
    store.create(
        "x",
        reference="R",
        shipping_account="a",
        region="us",
        environment="test",
        shipment_type="outbound",
        fingerprint="f",
    )
    barrier = threading.Barrier(8)
    wins: list[Any] = []

    def worker(i: int) -> None:
        barrier.wait()
        if (claim := store.claim("x", f"w{i}")) is not None:
            wins.append(claim)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1


def test_crashed_worker_lease_expires_and_resume_reconciles(
    store: ShipOperationStore, clock: Clock
) -> None:
    store.create(
        "order-1/parcel-1",
        reference="ORDER-1-1",
        shipping_account="acc-1",
        region="us",
        environment="test",
        shipment_type="outbound",
        fingerprint=request_fingerprint(SHIPMENT),
    )
    crashed = store.claim("order-1/parcel-1", "w-crashed")
    assert crashed is not None and not crashed.resumed
    client = FakeClient([FakeResult("recovered", shipment={"id": 5, "tracking_number": "1ZR"})])
    # Lease still live: nobody else may run.
    assert not ship(store, client, worker="w2").claimed and client.calls == []
    clock.now += 61
    out = ship(store, client, worker="w2")
    assert out.claimed and out.state is ShipState.SUCCEEDED and out.record.outcome == "recovered"
    assert out.record.attempt_count == 2
    # The crashed worker comes back late: its lease is gone.
    with pytest.raises(LeaseLostError):
        store.finish(crashed, ShipState.SUCCEEDED, outcome="created")


def test_resumed_claim_is_flagged_and_lookup_cannot_be_disabled(
    store: ShipOperationStore, clock: Clock
) -> None:
    store.create(
        "order-1/parcel-1",
        reference="ORDER-1-1",
        shipping_account="acc-1",
        region="us",
        environment="test",
        shipment_type="outbound",
        fingerprint=request_fingerprint(SHIPMENT),
    )
    assert store.claim("order-1/parcel-1", "w1") is not None
    clock.now += 61
    client = FakeClient()
    with pytest.raises(ShipOperationError, match="lookup_before_create"):
        ship(store, client, worker="w2", policy=FakePolicy(lookup_before_create=False))
    assert client.calls == []
    rec = store.get("order-1/parcel-1")
    assert rec is not None and rec.state is ShipState.UNKNOWN_OUTCOME
    claim = store.claim("order-1/parcel-1", "w3")
    assert claim is not None and claim.resumed and not claim.is_first_attempt


def test_renew_extends_lease(store: ShipOperationStore, clock: Clock) -> None:
    store.create(
        "x",
        reference="R",
        shipping_account="a",
        region="us",
        environment="test",
        shipment_type="outbound",
        fingerprint="f",
    )
    claim = store.claim("x", "w1")
    assert claim is not None
    clock.now += 50
    claim = store.renew(claim)
    clock.now += 50  # 100 s after the claim but only 50 s after the renewal
    assert store.claim("x", "w2") is None


def test_attempts_exhausted_escalates(store: ShipOperationStore) -> None:
    client = FakeClient([FakeResult("unknown_outcome")] * 3)
    for _ in range(3):
        ship(store, client)
    out = ship(store, client)
    assert not out.claimed and out.state is ShipState.REQUIRES_RECONCILIATION
    assert out.record.outcome == "attempts_exhausted" and len(client.calls) == 3


# -- identity, fingerprint, transitions, storage --------------------------------------------------
def test_fingerprint_mismatch_refused(store: ShipOperationStore) -> None:
    client = FakeClient([FakeResult("unknown_outcome")])
    ship(store, client)
    changed = dict(SHIPMENT, service="ups_next_day_air")
    with pytest.raises(FingerprintMismatchError):
        ship(store, client, shipment=changed)
    assert len(client.calls) == 1


def test_identity_conflicts(store: ShipOperationStore) -> None:
    ship(store, FakeClient())
    with pytest.raises(OperationConflictError):
        run_ship(store, FakeClient(), "order-1/parcel-1", SHIPMENT, "OTHER-REF", "reference_1", "w")
    with pytest.raises(ReferenceInUseError):
        run_ship(store, FakeClient(), "order-1/parcel-2", SHIPMENT, "ORDER-1-1", "reference_1", "w")
    # Same reference in production is a different operation.
    out = run_ship(
        store,
        FakeClient(test=False),
        "order-1/parcel-1-prod",
        SHIPMENT,
        "ORDER-1-1",
        "reference_1",
        "w",
    )
    assert out.state is ShipState.SUCCEEDED and out.record.environment == "production"


def test_transitions_enforced(store: ShipOperationStore) -> None:
    assert ALLOWED_TRANSITIONS[ShipState.SUCCEEDED] == frozenset()
    assert ShipState.PENDING not in ALLOWED_TRANSITIONS[ShipState.UNKNOWN_OUTCOME]
    ship(store, FakeClient())
    with pytest.raises(InvalidTransitionError):
        store.resolve("order-1/parcel-1", ShipState.FAILED)
    with pytest.raises(InvalidTransitionError):
        store.retry_failed("order-1/parcel-1", SHIPMENT)
    store.create(
        "y",
        reference="R2",
        shipping_account="a",
        region="us",
        environment="test",
        shipment_type="outbound",
        fingerprint="f",
    )
    claim = store.claim("y", "w")
    assert claim is not None
    with pytest.raises(InvalidTransitionError):
        store.finish(claim, ShipState.PENDING, outcome="x")
    with pytest.raises(InvalidTransitionError):
        store.finish(claim, ShipState.IN_PROGRESS, outcome="x")


def test_no_payload_stored(tmp_path: Path, clock: Clock) -> None:
    db = tmp_path / "ops.db"
    store = ShipOperationStore(db, clock=clock)
    ship(store, FakeClient())
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT * FROM zenkraft_ship_operations").fetchall()
    dump = json.dumps(rows)
    for secret in ("Alice Sender", "+15550001111", "Secret Lane", "Bob Receiver", "label/a.pdf"):
        assert secret not in dump
    canonical = json.dumps(SHIPMENT, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert hashlib.sha256(canonical.encode()).hexdigest() in dump


def test_memory_database_rejected() -> None:
    with pytest.raises(ShipOperationError):
        ShipOperationStore(":memory:")
