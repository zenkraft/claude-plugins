# ship_operations.py

Save the code block below as `ship_operations.py` in your project, then adapt it.
Generated from `template-src/python/ship_operations.py` by `tools/build-templates.py`; do not edit by hand.

````python
"""Persistent, concurrency-safe ``/ship`` operations (reference implementation, stdlib sqlite3).

Zenkraft has no idempotency keys and ``POST /ship`` never dedupes: two workers that both POST
the same parcel create two labels. ``ZenkraftClient.ship()`` already looks the reference up
before posting and after an unknown outcome, but that only protects one call in one process.
This module adds the missing piece: a durable record per shipment and a database lease, so

* only one worker at a time runs ``/ship`` for a logical shipment (in-memory locks are not
  enough: they don't cross processes, hosts or restarts; the database row is the single-writer
  mechanism),
* a worker that crashes mid-call leaves a lease that expires; the next worker resumes, treats
  the earlier attempt as an unknown outcome and reconciles through ``client.ship()`` (which
  looks the reference up first) instead of blindly posting again,
* the same logical id can never be reused for a different payload (request fingerprint).

The SQL is plain and portable. To move to Postgres or MySQL keep the same table, the same
UNIQUE constraints and the same conditional UPDATEs (check the affected row count):

* sqlite ``INSERT ... ON CONFLICT DO NOTHING``  = Postgres ``ON CONFLICT DO NOTHING`` =
  MySQL ``INSERT IGNORE``; epoch-second REAL columns can become ``timestamptz`` / ``DATETIME(6)``
  compared against ``now()`` (use the database clock everywhere, or this module's clock
  everywhere, never a mix);
* the claim is one ``UPDATE ... WHERE logical_id = ? AND (state IN ('PENDING',
  'UNKNOWN_OUTCOME') OR (state = 'IN_PROGRESS' AND lease_expires_at < now))``: exactly one
  concurrent caller gets rowcount 1. Under READ COMMITTED (Postgres default) and InnoDB this is
  safe because the second UPDATE re-checks the WHERE clause after the first commits.

States and allowed transitions (enforced in :data:`ALLOWED_TRANSITIONS` and in every UPDATE):

=========================  ===============================================================
PENDING                    -> IN_PROGRESS (claim)
IN_PROGRESS                -> SUCCEEDED | FAILED | UNKNOWN_OUTCOME | REQUIRES_RECONCILIATION
                              (result recorded by the lease holder)
                           -> IN_PROGRESS (lease expired: another worker takes over; the
                              earlier attempt counts as an unknown outcome)
UNKNOWN_OUTCOME            -> IN_PROGRESS (claim again: reconcile via client.ship())
                           -> REQUIRES_RECONCILIATION (attempt budget used up)
REQUIRES_RECONCILIATION    -> SUCCEEDED | FAILED (a person resolved it: resolve())
FAILED                     -> PENDING (retry_failed(): only for definite rejections where no
                              shipment can exist; the corrected payload gets a new fingerprint)
SUCCEEDED                  terminal
=========================  ===============================================================

FAILED is only written when no attempt can have created a shipment: a definite API error on
the first attempt. A definite error after an earlier unknown outcome goes to
REQUIRES_RECONCILIATION, because the earlier attempt may still have created a label that the
reference lookup missed (a lookup "not_found" is not proof of absence).

Set ``lease_seconds`` above the longest ``client.ship()`` can run (POST timeout ~170 s plus
the reconciliation deadline, 120 s by default) or call :meth:`ShipOperationStore.renew` from
long runs; otherwise another worker may take over while the first is still waiting.

Only a SHA-256 of the shipment payload is stored, never the payload (it holds addresses and
phone numbers). Canonical JSON: sorted keys, no whitespace, UTF-8; ``1`` and ``1.0`` differ.
"""

from __future__ import annotations

import enum
import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

__all__ = [
    "ALLOWED_TRANSITIONS",
    "SCHEMA_SQL",
    "Claim",
    "FingerprintMismatchError",
    "InvalidTransitionError",
    "LeaseLostError",
    "OperationConflictError",
    "OperationRecord",
    "ReferenceInUseError",
    "RunOutcome",
    "ShipOperationError",
    "ShipOperationStore",
    "ShipState",
    "request_fingerprint",
    "run_ship",
]


class ShipState(str, enum.Enum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    SUCCEEDED = "SUCCEEDED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    FAILED = "FAILED"
    REQUIRES_RECONCILIATION = "REQUIRES_RECONCILIATION"


_S = ShipState
ALLOWED_TRANSITIONS: Mapping[ShipState, frozenset[ShipState]] = {
    _S.PENDING: frozenset({_S.IN_PROGRESS}),
    _S.IN_PROGRESS: frozenset(
        {_S.IN_PROGRESS, _S.SUCCEEDED, _S.FAILED, _S.UNKNOWN_OUTCOME, _S.REQUIRES_RECONCILIATION}
    ),
    _S.UNKNOWN_OUTCOME: frozenset({_S.IN_PROGRESS, _S.REQUIRES_RECONCILIATION}),
    _S.REQUIRES_RECONCILIATION: frozenset({_S.SUCCEEDED, _S.FAILED}),
    _S.FAILED: frozenset({_S.PENDING}),
    _S.SUCCEEDED: frozenset(),
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS zenkraft_ship_operations (
    logical_id           TEXT    NOT NULL,
    reference            TEXT    NOT NULL,
    shipping_account     TEXT    NOT NULL,
    region               TEXT    NOT NULL CHECK (region IN ('us', 'eu')),
    environment          TEXT    NOT NULL CHECK (environment IN ('test', 'production')),
    shipment_type        TEXT    NOT NULL CHECK (shipment_type IN ('outbound', 'return')),
    request_fingerprint  TEXT    NOT NULL,
    state                TEXT    NOT NULL CHECK (state IN ('PENDING', 'IN_PROGRESS',
                           'SUCCEEDED', 'UNKNOWN_OUTCOME', 'FAILED', 'REQUIRES_RECONCILIATION')),
    previous_state       TEXT,
    attempt_count        INTEGER NOT NULL DEFAULT 0,
    zenkraft_shipment_id TEXT,
    tracking_numbers     TEXT,              -- JSON array of strings
    last_request_id      TEXT,
    outcome              TEXT,              -- created / recovered / unknown_outcome / ...
    last_error_code      TEXT,
    created_at           REAL    NOT NULL,  -- epoch seconds
    updated_at           REAL    NOT NULL,
    lease_owner          TEXT,
    lease_expires_at     REAL,
    UNIQUE (logical_id),
    UNIQUE (region, environment, shipping_account, reference)
);
"""

_COLUMNS = [
    "logical_id",
    "reference",
    "shipping_account",
    "region",
    "environment",
    "shipment_type",
    "request_fingerprint",
    "state",
    "previous_state",
    "attempt_count",
    "zenkraft_shipment_id",
    "tracking_numbers",
    "last_request_id",
    "outcome",
    "last_error_code",
    "created_at",
    "updated_at",
    "lease_owner",
    "lease_expires_at",
]


# -- errors ------------------------------------------------------------------------------------
class ShipOperationError(Exception):
    """Base class for local ship-operation errors (nothing was sent to Zenkraft)."""


class FingerprintMismatchError(ShipOperationError):
    """The logical id already exists with a different shipment payload."""


class OperationConflictError(ShipOperationError):
    """The logical id exists with a different reference, account, region, environment or type."""


class ReferenceInUseError(ShipOperationError):
    """Another logical id already uses this (region, environment, account, reference)."""


class InvalidTransitionError(ShipOperationError):
    """The requested state change isn't allowed from the row's current state."""


class LeaseLostError(ShipOperationError):
    """The lease expired and another worker took over before the result was recorded."""

    def __init__(self, message: str, result: Any = None) -> None:
        super().__init__(message)
        self.result = result  # keep for logs; the new lease holder will reconcile


# -- client interface (structural; zenkraft_client.ZenkraftClient satisfies it) -----------------
class ShipResultLike(Protocol):
    @property
    def status(self) -> str: ...
    @property
    def response(self) -> Any: ...
    @property
    def shipment(self) -> Any: ...
    @property
    def matches(self) -> Sequence[Any]: ...
    @property
    def request_id(self) -> str | None: ...


class ShipClient(Protocol):
    region: str
    test: bool

    def ship(
        self, shipment: dict[str, Any], *, reference: str, reference_type: str, **kwargs: Any
    ) -> ShipResultLike: ...


# -- records -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class OperationRecord:
    logical_id: str
    reference: str
    shipping_account: str
    region: str
    environment: str
    shipment_type: str
    request_fingerprint: str
    state: ShipState
    previous_state: ShipState | None
    attempt_count: int
    zenkraft_shipment_id: str | None
    tracking_numbers: tuple[str, ...]
    last_request_id: str | None
    outcome: str | None
    last_error_code: str | None
    created_at: float
    updated_at: float
    lease_owner: str | None
    lease_expires_at: float | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> OperationRecord:
        data = dict(zip(_COLUMNS, tuple(row), strict=True))
        data["state"] = ShipState(data["state"])
        prev = data["previous_state"]
        data["previous_state"] = ShipState(prev) if prev else None
        data["tracking_numbers"] = tuple(json.loads(data["tracking_numbers"] or "[]"))
        return cls(**data)


@dataclass(frozen=True)
class Claim:
    logical_id: str
    lease_owner: str
    lease_expires_at: float
    attempt_count: int  # including this attempt
    resumed: bool  # an earlier attempt may have reached Zenkraft: reconcile first

    @property
    def is_first_attempt(self) -> bool:
        return self.attempt_count == 1 and not self.resumed


@dataclass(frozen=True)
class RunOutcome:
    record: OperationRecord
    claimed: bool  # False: someone else holds the lease, or the row is already final
    result: Any = None  # the client's ShipResult when a call was made
    error: BaseException | None = None  # definite ApiError, if any

    @property
    def state(self) -> ShipState:
        return self.record.state


def request_fingerprint(shipment: Mapping[str, Any]) -> str:
    """SHA-256 hex of the canonical JSON of the shipment payload."""
    try:
        canonical = json.dumps(
            shipment, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise ShipOperationError(f"shipment is not plain JSON: {exc}") from None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _check_transition(src: ShipState, dst: ShipState) -> None:
    if dst not in ALLOWED_TRANSITIONS[src]:
        raise InvalidTransitionError(f"{src.value} -> {dst.value} is not allowed")


# -- store -------------------------------------------------------------------------------------
class ShipOperationStore:
    """sqlite-backed operation table. Safe across threads and processes sharing one file.

    Opens a short-lived connection per call (sqlite connections aren't shared across threads).
    ``:memory:`` is rejected because each connection would get its own database.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        lease_seconds: float = 600.0,
        max_attempts: int = 5,
        clock: Callable[[], float] = time.time,
        busy_timeout: float = 30.0,
    ) -> None:
        if str(path) == ":memory:" or not str(path):
            raise ShipOperationError("use a database file; ':memory:' is per-connection")
        if lease_seconds <= 0 or max_attempts < 1:
            raise ShipOperationError("lease_seconds must be > 0 and max_attempts >= 1")
        self.path = str(path)
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self.clock = clock
        self.busy_timeout = busy_timeout
        with self._conn() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=self.busy_timeout, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            yield conn
        finally:
            conn.close()

    def _select(self, conn: sqlite3.Connection, logical_id: str) -> OperationRecord | None:
        row = conn.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM zenkraft_ship_operations WHERE logical_id = ?",
            (logical_id,),
        ).fetchone()
        return OperationRecord.from_row(row) if row else None

    def get(self, logical_id: str) -> OperationRecord | None:
        with self._conn() as conn:
            return self._select(conn, logical_id)

    def create(
        self,
        logical_id: str,
        *,
        reference: str,
        shipping_account: str,
        region: str,
        environment: str,
        shipment_type: str,
        fingerprint: str,
    ) -> OperationRecord:
        """Insert a PENDING row, or return the existing identical one (idempotent).

        Raises FingerprintMismatchError / OperationConflictError / ReferenceInUseError.
        """
        for name, value in (("logical_id", logical_id), ("reference", reference)):
            if not isinstance(value, str) or not value.strip():
                raise ShipOperationError(f"{name} must be a non-empty string")
        now = self.clock()
        with self._conn() as conn:
            try:
                conn.execute(
                    "INSERT INTO zenkraft_ship_operations (logical_id, reference, "
                    "shipping_account, region, environment, shipment_type, request_fingerprint, "
                    "state, attempt_count, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, ?)",
                    (
                        logical_id,
                        reference,
                        str(shipping_account),
                        region,
                        environment,
                        shipment_type,
                        fingerprint,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError:
                existing = self._select(conn, logical_id)
                if existing is None:
                    raise ReferenceInUseError(
                        f"reference {reference!r} is already used by another logical id "
                        f"for this account/region/environment"
                    ) from None
                identity = (reference, str(shipping_account), region, environment, shipment_type)
                stored = (
                    existing.reference,
                    existing.shipping_account,
                    existing.region,
                    existing.environment,
                    existing.shipment_type,
                )
                if identity != stored:
                    raise OperationConflictError(
                        f"{logical_id!r} exists with a different reference/account/region/"
                        f"environment/type"
                    ) from None
                if existing.request_fingerprint != fingerprint:
                    raise FingerprintMismatchError(
                        f"{logical_id!r} exists with a different shipment payload; use a new "
                        f"logical id (and reference) for a different shipment"
                    ) from None
                return existing
            record = self._select(conn, logical_id)
            assert record is not None
            return record

    def claim(self, logical_id: str, worker_id: str) -> Claim | None:
        """Take the single-writer lease, or return None if not claimable right now.

        Claimable: PENDING, UNKNOWN_OUTCOME, or IN_PROGRESS whose lease has expired. One atomic
        conditional UPDATE, so concurrent callers can't both win. Past ``max_attempts`` the
        row moves to REQUIRES_RECONCILIATION instead.
        """
        now = self.clock()
        owner = f"{worker_id}/{uuid.uuid4().hex}"
        expires = now + self.lease_seconds
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE zenkraft_ship_operations SET "
                " previous_state = CASE WHEN state = 'IN_PROGRESS' THEN 'UNKNOWN_OUTCOME' "
                "                  ELSE state END,"
                " state = 'IN_PROGRESS', lease_owner = ?, lease_expires_at = ?,"
                " attempt_count = attempt_count + 1, updated_at = ? "
                "WHERE logical_id = ? AND attempt_count < ? AND ("
                " state IN ('PENDING', 'UNKNOWN_OUTCOME')"
                " OR (state = 'IN_PROGRESS' AND lease_expires_at < ?))",
                (owner, expires, now, logical_id, self.max_attempts, now),
            )
            if cur.rowcount != 1:
                self._escalate_if_exhausted(conn, logical_id, now)
                return None
            record = self._select(conn, logical_id)
        assert record is not None
        resumed = record.previous_state == ShipState.UNKNOWN_OUTCOME
        return Claim(logical_id, owner, expires, record.attempt_count, resumed)

    def _escalate_if_exhausted(self, conn: sqlite3.Connection, logical_id: str, now: float) -> None:
        conn.execute(
            "UPDATE zenkraft_ship_operations SET previous_state = state,"
            " state = 'REQUIRES_RECONCILIATION', outcome = 'attempts_exhausted',"
            " lease_owner = NULL, lease_expires_at = NULL, updated_at = ? "
            "WHERE logical_id = ? AND attempt_count >= ? AND ("
            " state = 'UNKNOWN_OUTCOME' OR (state = 'IN_PROGRESS' AND lease_expires_at < ?))",
            (now, logical_id, self.max_attempts, now),
        )

    def renew(self, claim: Claim) -> Claim:
        """Extend the lease (heartbeat for long runs). Raises LeaseLostError if it was lost."""
        now = self.clock()
        expires = now + self.lease_seconds
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE zenkraft_ship_operations SET lease_expires_at = ?, updated_at = ? "
                "WHERE logical_id = ? AND state = 'IN_PROGRESS' AND lease_owner = ? "
                "AND lease_expires_at >= ?",
                (expires, now, claim.logical_id, claim.lease_owner, now),
            )
        if cur.rowcount != 1:
            raise LeaseLostError(f"lease on {claim.logical_id!r} was lost")
        return Claim(
            claim.logical_id, claim.lease_owner, expires, claim.attempt_count, claim.resumed
        )

    def finish(
        self,
        claim: Claim,
        state: ShipState,
        *,
        outcome: str,
        zenkraft_shipment_id: str | None = None,
        tracking_numbers: Sequence[str] = (),
        last_request_id: str | None = None,
        last_error_code: str | None = None,
        result: Any = None,
    ) -> OperationRecord:
        """Record the result of a claimed attempt and release the lease (lease holder only)."""
        _check_transition(ShipState.IN_PROGRESS, state)
        if state == ShipState.IN_PROGRESS:
            raise InvalidTransitionError("finish() must leave IN_PROGRESS")
        now = self.clock()
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE zenkraft_ship_operations SET previous_state = state, state = ?,"
                " outcome = ?, zenkraft_shipment_id = COALESCE(?, zenkraft_shipment_id),"
                " tracking_numbers = COALESCE(?, tracking_numbers),"
                " last_request_id = COALESCE(?, last_request_id), last_error_code = ?,"
                " lease_owner = NULL, lease_expires_at = NULL, updated_at = ? "
                "WHERE logical_id = ? AND state = 'IN_PROGRESS' AND lease_owner = ?",
                (
                    state.value,
                    outcome,
                    zenkraft_shipment_id,
                    json.dumps(list(tracking_numbers)) if tracking_numbers else None,
                    last_request_id,
                    last_error_code,
                    now,
                    claim.logical_id,
                    claim.lease_owner,
                ),
            )
            if cur.rowcount != 1:
                raise LeaseLostError(
                    f"lease on {claim.logical_id!r} was lost before the result was recorded; "
                    "the current holder will reconcile",
                    result,
                )
            record = self._select(conn, claim.logical_id)
        assert record is not None
        return record

    def _transition(
        self, logical_id: str, src: ShipState, dst: ShipState, sets: Mapping[str, Any]
    ) -> OperationRecord:
        _check_transition(src, dst)
        assignments = "".join(f", {col} = ?" for col in sets)
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE zenkraft_ship_operations SET previous_state = state, state = ?,"
                f" updated_at = ?{assignments} WHERE logical_id = ? AND state = ?",
                (dst.value, self.clock(), *sets.values(), logical_id, src.value),
            )
            record = self._select(conn, logical_id)
        if record is None:
            raise ShipOperationError(f"no operation {logical_id!r}")
        if cur.rowcount != 1:
            raise InvalidTransitionError(
                f"{logical_id!r} is {record.state.value}, expected {src.value}"
            )
        return record

    def resolve(
        self,
        logical_id: str,
        state: ShipState,
        *,
        zenkraft_shipment_id: str | None = None,
        tracking_numbers: Sequence[str] = (),
        note: str = "resolved_manually",
    ) -> OperationRecord:
        """A person settled a REQUIRES_RECONCILIATION row (kept one shipment, voided the rest)."""
        sets: dict[str, Any] = {"outcome": note}
        if zenkraft_shipment_id is not None:
            sets["zenkraft_shipment_id"] = zenkraft_shipment_id
        if tracking_numbers:
            sets["tracking_numbers"] = json.dumps(list(tracking_numbers))
        return self._transition(logical_id, ShipState.REQUIRES_RECONCILIATION, state, sets)

    def retry_failed(self, logical_id: str, shipment: Mapping[str, Any]) -> OperationRecord:
        """FAILED -> PENDING with a corrected payload (FAILED means nothing was created)."""
        sets = {
            "request_fingerprint": request_fingerprint(shipment),
            "attempt_count": 0,
            "outcome": None,
            "last_error_code": None,
        }
        return self._transition(logical_id, ShipState.FAILED, ShipState.PENDING, sets)


# -- orchestration -----------------------------------------------------------------------------
def _is_api_error(exc: BaseException) -> bool:
    """Definite API rejection: zenkraft_client.ApiError (matched by name so fakes work)."""
    names = {cls.__name__ for cls in type(exc).__mro__}
    return "ApiError" in names and hasattr(exc, "code")


def _is_configuration_error(exc: BaseException) -> bool:
    return "ConfigurationError" in {cls.__name__ for cls in type(exc).__mro__}


def _tracking_numbers(*objs: Any) -> list[str]:
    found: list[str] = []
    for obj in objs:
        if not isinstance(obj, Mapping):
            continue
        candidates = [obj.get("tracking_number")]
        candidates += [
            p.get("tracking_number") for p in obj.get("packages") or [] if isinstance(p, Mapping)
        ]
        for tn in candidates:
            if isinstance(tn, str) and tn and tn not in found:
                found.append(tn)
    return found


def _shipment_id(obj: Any) -> str | None:
    if isinstance(obj, Mapping) and obj.get("id") not in (None, ""):
        return str(obj["id"])
    return None


def run_ship(
    store: ShipOperationStore,
    client: ShipClient,
    logical_id: str,
    shipment: dict[str, Any],
    reference: str,
    reference_type: str,
    worker_id: str,
    *,
    policy: Any = None,
) -> RunOutcome:
    """Create-or-resume one logical shipment: claim -> client.ship() -> record the result.

    Returns without calling Zenkraft when the row is final or another worker holds a live lease
    (``RunOutcome.claimed`` is False). A definite API error is recorded and returned in
    ``RunOutcome.error``; anything else unexpected is recorded as UNKNOWN_OUTCOME and re-raised.
    """
    shipment_type = "return" if str(shipment.get("type", "")).lower() == "return" else "outbound"
    store.create(
        logical_id,
        reference=reference,
        shipping_account=str(shipment.get("shipping_account", "")),
        region=client.region,
        environment="test" if client.test else "production",
        shipment_type=shipment_type,
        fingerprint=request_fingerprint(shipment),
    )
    claim = store.claim(logical_id, worker_id)
    if claim is None:
        record = store.get(logical_id)
        assert record is not None
        return RunOutcome(record, claimed=False)

    if claim.resumed and policy is not None and not getattr(policy, "lookup_before_create", True):
        store.finish(claim, ShipState.UNKNOWN_OUTCOME, outcome="refused_resume_without_lookup")
        raise ShipOperationError(
            "an earlier attempt may have created this shipment; resume only with "
            "lookup_before_create=True"
        )

    kwargs: dict[str, Any] = {"policy": policy} if policy is not None else {}
    try:
        result = client.ship(shipment, reference=reference, reference_type=reference_type, **kwargs)
    except BaseException as exc:
        if _is_api_error(exc):
            code = getattr(exc, "code", None)
            request_id = getattr(exc, "request_id", None)
            # A definite rejection proves nothing about earlier attempts with unknown outcomes.
            dst = ShipState.FAILED if claim.is_first_attempt else ShipState.REQUIRES_RECONCILIATION
            record = store.finish(
                claim,
                dst,
                outcome="rejected",
                last_request_id=request_id,
                last_error_code=str(code) if code is not None else "api_error",
            )
            return RunOutcome(record, claimed=True, error=exc)
        if _is_configuration_error(exc) and claim.is_first_attempt:
            store.finish(
                claim, ShipState.FAILED, outcome="not_sent", last_error_code="configuration"
            )
        else:
            store.finish(
                claim,
                ShipState.UNKNOWN_OUTCOME,
                outcome="exception",
                last_error_code=type(exc).__name__,
            )
        raise

    return RunOutcome(_record_result(store, claim, result), claimed=True, result=result)


def _record_result(
    store: ShipOperationStore, claim: Claim, result: ShipResultLike
) -> OperationRecord:
    status = result.status
    request_id = result.request_id
    if status == "created":
        response = result.response if isinstance(result.response, Mapping) else {}
        shipment = response.get("shipment", response)
        return store.finish(
            claim,
            ShipState.SUCCEEDED,
            outcome="created",
            zenkraft_shipment_id=_shipment_id(shipment) or _shipment_id(response),
            tracking_numbers=_tracking_numbers(shipment),
            last_request_id=request_id,
            result=result,
        )
    if status == "recovered":
        return store.finish(
            claim,
            ShipState.SUCCEEDED,
            outcome="recovered",
            zenkraft_shipment_id=_shipment_id(result.shipment),
            tracking_numbers=_tracking_numbers(result.shipment),
            last_request_id=request_id,
            result=result,
        )
    if status == "requires_reconciliation":
        return store.finish(
            claim,
            ShipState.REQUIRES_RECONCILIATION,
            outcome="multiple_matches",
            tracking_numbers=_tracking_numbers(*result.matches),
            last_request_id=request_id,
            result=result,
        )
    if status == "failed":
        error = getattr(result, "error", None)
        code = getattr(error, "code", None)
        dst = ShipState.FAILED if claim.is_first_attempt else ShipState.REQUIRES_RECONCILIATION
        return store.finish(
            claim,
            dst,
            outcome="rejected",
            last_request_id=request_id or getattr(error, "request_id", None),
            last_error_code=str(code) if code is not None else "api_error",
            result=result,
        )
    # "unknown_outcome" and anything unrecognised: safe default, reconcile on the next claim.
    return store.finish(
        claim,
        ShipState.UNKNOWN_OUTCOME,
        outcome="unknown_outcome" if status == "unknown_outcome" else f"unrecognised:{status}",
        last_request_id=request_id,
        result=result,
    )
````
