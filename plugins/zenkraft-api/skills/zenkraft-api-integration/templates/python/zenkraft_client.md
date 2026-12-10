# zenkraft_client.py

Save the code block below as `zenkraft_client.py` in your project, then adapt it.
Generated from `template-src/python/zenkraft_client.py` by `tools/build-templates.py`; do not edit by hand.

````python
"""Zenkraft API client template (Python 3.10+, httpx only).

    pip install httpx
    export ZENKRAFT_API_KEY=YOUR_API_KEY   # never hardcode the key
    export ZENKRAFT_REGION=us        # or "eu"
    export ZENKRAFT_TEST=true        # default; set "false" only in production

Copy this file into your project and adapt it.

Production-ready parts (tested offline only): configuration and test-mode enforcement, typed errors
and classification, timeouts with an overall per-request deadline, retries by operation kind,
duplicate-safe ship() / ship_batch() with reconciliation, label saving/downloading, webhook
signature verification and the framework-agnostic webhook handler, redaction.

Illustrative parts (adapt before relying on them): the thin operation wrappers (they validate only
the key they need), the in-memory carrier meta cache, the logging hooks and the __main__ smoke test.

IMPORTANT: this file was tested only offline against mocked HTTP responses (httpx.MockTransport),
never against the live Zenkraft API. Run your own test-mode checks before going to production.

Sections: configuration / errors / classification, transport, retry, operations, lookup,
ship / reconcile, labels, webhooks, redaction.
"""

from __future__ import annotations

import base64
import binascii
import enum
import hashlib
import hmac
import json
import logging
import os
import random
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol
from urllib.parse import quote

import httpx

if TYPE_CHECKING:  # typing.Self needs 3.11
    from typing_extensions import Self

Json = dict[str, Any]
logger = logging.getLogger("zenkraft_client")

# =============================================================================================
# Configuration
# =============================================================================================

BASE_URLS = {"us": "https://api.zenkraft.com", "eu": "https://api.eu.zenkraft.com"}

# POST paths whose request object takes a `test` flag. The client sets it on every such body.
# Verified: /validate_address and /returns/confirm (a list of return method ids) take no `test`.
TEST_MODE_PATHS = frozenset(
    {
        "/rate",
        "/ship",
        "/track",
        "/cancel",
        "/pickup",
        "/pickup/availability",
        "/manifest",
        "/dopu",
        "/returns",
    }
)

LOOKUP_PAGE_SIZE = 100  # GET /shipments maximum
DEFAULT_MAX_RESPONSE_BYTES = 50 * 1024 * 1024


@dataclass(frozen=True)
class Timeouts:
    """Per-request deadlines in seconds by operation speed. `slow` must exceed the 150 s server limit."""

    connect: float = 10.0
    fast: float = 30.0  # GET, /meta, /shipments
    carrier: float = 90.0  # /rate, /track, /validate_address, pickup availability
    slow: float = 170.0  # /ship, /cancel, /manifest, other writes

    def __post_init__(self) -> None:
        for name in ("connect", "fast", "carrier", "slow"):
            if not getattr(self, name) > 0:
                raise ConfigurationError(f"Timeouts.{name} must be > 0")


@dataclass(frozen=True)
class RetryConfig:
    """Bounded retries with full-jitter exponential backoff and an overall operation deadline."""

    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    operation_deadline: float = 300.0  # all attempts and sleeps of one call

    def __post_init__(self) -> None:
        if not isinstance(self.max_attempts, int) or not 1 <= self.max_attempts <= 10:
            raise ConfigurationError("max_attempts must be an int from 1 to 10")
        if not self.base_delay > 0:
            raise ConfigurationError("base_delay must be > 0")
        if not self.max_delay >= self.base_delay:
            raise ConfigurationError("max_delay must be >= base_delay")
        if not self.operation_deadline > 0:
            raise ConfigurationError("operation_deadline must be > 0")


# carrier_throttling: longer backoff, at most 2 retries (Retry-After is honoured if ever present).
DEFAULT_THROTTLE_RETRY = RetryConfig(max_attempts=3, base_delay=30.0, max_delay=120.0)


class OperationKind(enum.Enum):
    READ = "read"  # GET, /meta: retried
    QUERY = "query"  # rate, track, validate_address, dopu, pickup availability: retried
    REPEATABLE_WRITE = "repeatable_write"  # webhook register, manifest create, PUT /track: retried
    NON_IDEMPOTENT = "non_idempotent"  # ship, cancel, pickup, returns, ...: never auto-retried
    ASYNC = "async"  # manifest get while pending: retried like READ


def _parse_test_env(value: str | None) -> bool:
    if value is None:
        return True
    normalized = value.strip().lower()
    if normalized in ("true", "1"):
        return True
    if normalized in ("false", "0"):
        return False
    raise ConfigurationError("ZENKRAFT_TEST must be one of true, false, 1, 0")


# =============================================================================================
# Errors and classification
# =============================================================================================


class ZenkraftError(Exception):
    """Base class. str() never contains the API key, the request body or the error `detail`."""

    category = "unclassified"

    def __init__(
        self, message: str, *, status: int | None = None, request_id: str | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.request_id = request_id  # quote this to Zenkraft support


class ConfigurationError(ZenkraftError):
    """Bad configuration, test-mode mismatch or invalid arguments. Nothing was sent."""

    category = "configuration"


class TestModeMismatchError(ConfigurationError):
    """The payload's `test` value differs from the client's test mode."""

    __test__ = False  # not a pytest test class


class ApiError(ZenkraftError):
    """HTTP error response with a JSON error envelope."""

    def __init__(
        self,
        code: str | None,
        message: str,
        *,
        status: int | None,
        request_id: str | None = None,
        detail: Any = None,
        retry_after: float | None = None,
    ) -> None:
        self.code = code
        self.category = classify(code, status)
        self.detail = detail  # for logs only (pass through redact()); never in str()
        self.retry_after = retry_after
        text = f"{code or 'error'} [{self.category}] HTTP {status}: {message}"
        if request_id:
            text += f" (request_id={request_id})"
        super().__init__(text, status=status, request_id=request_id)
        self.message = message


class TransportError(ZenkraftError):
    """No complete HTTP response (timeout, reset, deadline). The outcome is unknown."""

    category = "transport"


class InvalidResponseError(ZenkraftError):
    """Unparseable or unexpected response (3xx, HTML 404/405, empty or non-JSON body, bad shape).

    category is "infrastructure" for a 5xx without a JSON envelope (e.g. proxy HTML), which is
    retried for safe operations; otherwise "invalid_response" (not retried).
    """

    def __init__(
        self, message: str, *, status: int | None = None, request_id: str | None = None
    ) -> None:
        super().__init__(message, status=status, request_id=request_id)
        is_5xx = status is not None and status >= 500
        self.category = "infrastructure" if is_5xx else "invalid_response"


_CATEGORIES: dict[str, tuple[str, ...]] = {
    "authentication": ("missing_api_key", "wrong_api_key"),
    "account": ("account_expired", "email_not_confirmed", "carrier_authentication"),
    "validation": (
        "schema_validation_error",
        "schema_field_required",
        "invalid_phone_number",
        "api_exception",
        "document_not_found",
        "shipping_account_not_found",
        "shipping_account_wrong_carrier",
        "ship_date_past",
        "ship_start_date_past",
        "ship_end_date_past",
        "rate_group_not_found",
        "webhook_not_found",
        "location_not_found",
        "return_method_not_found",
        "shipment_not_found",
        "return_not_found",
        "manifest_not_found",
    ),
    "carrier_rejection": (
        "carrier_exception",
        "carrier_no_shipment_found",
        "carrier_shipment_is_closed",
        "carrier_no_manifest",
        "carrier_manifest_failed",
    ),
    "unsupported": ("carrier_unsupported_method", "carrier_method_not_supported"),
    "carrier_temporary": (
        "carrier_timeout",
        "carrier_failed_connection",
        "carrier_http_exception",
        "carrier_label_generation_failed",
        "carrier_shipment_generation_failed",
    ),
    "carrier_throttling": ("carrier_throttling",),
    "infrastructure": ("request_timeout", "unexpected_exception"),
    "pending": ("carrier_large_manifest",),
}
_CODE_TO_CATEGORY = {code: cat for cat, codes in _CATEGORIES.items() for code in codes}

# Categories where the request was definitely rejected: fix it, never retry.
DEFINITE_CATEGORIES = frozenset(
    {"authentication", "account", "validation", "carrier_rejection", "unsupported", "unclassified"}
)


def classify(code: str | None, status: int | None = 400) -> str:
    """Map an error code (and HTTP status) to a category. Unknown codes are "unclassified"."""
    if status is not None and status >= 500:
        return "infrastructure"
    if code is None:
        return "validation"
    return _CODE_TO_CATEGORY.get(code, "unclassified")


def _retry_reason(exc: ZenkraftError) -> Literal["temporary", "throttle"] | None:
    if isinstance(exc, TransportError):
        return "temporary"
    if isinstance(exc, InvalidResponseError):
        return "temporary" if exc.category == "infrastructure" else None
    if isinstance(exc, ApiError):
        if exc.category in ("infrastructure", "carrier_temporary"):
            return "temporary"
        if exc.category == "carrier_throttling":
            return "throttle"
    return None


# =============================================================================================
# Result types
# =============================================================================================

LookupStatus = Literal["found", "not_found", "multiple", "incomplete", "failed"]
ShipStatus = Literal["created", "recovered", "unknown_outcome", "requires_reconciliation", "failed"]


@dataclass(frozen=True)
class LookupResult:
    """Outcome of find_shipments_by_reference. "not_found" never proves absence."""

    status: LookupStatus
    matches: tuple[Json, ...] = ()
    error: ZenkraftError | None = None
    pages_read: int = 0


@dataclass(repr=False)
class ShipResult:
    status: ShipStatus
    reference: str
    response: Json | None = None  # full /ship response when "created"
    shipment: Json | None = None  # list item when "recovered"
    matches: tuple[Json, ...] = ()  # when "requires_reconciliation"
    attempts: int = 0  # POST /ship calls made
    last_error: ZenkraftError | None = None
    error: ApiError | None = None  # batch "failed" only
    request_id: str | None = None
    labels_available: bool = False
    lookup_status: LookupStatus | None = None  # last reconciliation lookup, if any

    def __repr__(self) -> str:
        err = (
            type(self.last_error or self.error).__name__
            if (self.last_error or self.error)
            else None
        )
        return (
            f"ShipResult(status={self.status!r}, reference={self.reference!r}, "
            f"attempts={self.attempts}, request_id={self.request_id!r}, error={err})"
        )

    __str__ = __repr__


@dataclass(frozen=True)
class ShipPolicy:
    lookup_before_create: bool = True
    reconcile_delays: tuple[float, ...] = (2.0, 5.0, 15.0, 30.0)
    reconcile_deadline: float = 120.0
    resubmit_if_not_found: bool = False  # opt-in; residual duplicate risk (lookup can miss)
    max_resubmits: int = 1
    match_shipping_account: bool = True  # filter lookup matches via GET /shipments/{id}
    lookup_max_pages: int = 10

    def __post_init__(self) -> None:
        if any(d < 0 for d in self.reconcile_delays):
            raise ConfigurationError("reconcile_delays must be >= 0")
        if not self.reconcile_deadline > 0:
            raise ConfigurationError("reconcile_deadline must be > 0")
        if self.max_resubmits < 0:
            raise ConfigurationError("max_resubmits must be >= 0")
        if self.lookup_max_pages < 1:
            raise ConfigurationError("lookup_max_pages must be >= 1")


@dataclass(frozen=True)
class ShipRequest:
    shipment: Json
    reference: str
    reference_type: str


@dataclass(frozen=True)
class ManifestPending:
    """carrier_large_manifest: the manifest is still being built. Poll get_manifest(manifest_id)."""

    manifest_id: str | None
    request_id: str | None = None


@dataclass(frozen=True)
class _Reply:
    data: Any
    status: int
    request_id: str | None


@dataclass
class _ShipItem:
    body: Json
    reference: str
    shipment_type: str
    shipping_account: str | None
    carrier: str | None = None
    index: int = 0


class _Raw(NamedTuple):
    status: int
    headers: httpx.Headers
    content: bytes


# =============================================================================================
# Client
# =============================================================================================

Hook = Callable[[dict[str, Any]], None]


class ZenkraftClient:
    """Synchronous client. Reuses one httpx.Client; use as a context manager or call close().

    For asyncio, port the transport to httpx.AsyncClient and use asyncio.timeout for the deadline.
    """

    def __init__(
        self,
        api_key: str,
        *,
        region: str = "us",
        test: bool = True,
        timeouts: Timeouts | None = None,
        retry: RetryConfig | None = None,
        throttle_retry: RetryConfig | None = None,
        meta_cache_ttl: float = 3600.0,
        label_hosts: Iterable[str] | None = None,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        on_request: Hook | None = None,
        on_response: Hook | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ConfigurationError("api_key is required (set ZENKRAFT_API_KEY)")
        if not isinstance(region, str) or region.strip().lower() not in BASE_URLS:
            raise ConfigurationError(f"region must be one of {sorted(BASE_URLS)}")
        if not isinstance(test, bool):
            raise ConfigurationError("test must be a bool")
        self._api_key = api_key.strip()
        self.region = region.strip().lower()
        self.test = test
        self.base_url = BASE_URLS[self.region]
        self.timeouts = timeouts or Timeouts()
        self.retry = retry or RetryConfig()
        self.throttle_retry = throttle_retry or DEFAULT_THROTTLE_RETRY
        self.meta_cache_ttl = meta_cache_ttl
        self.label_hosts = frozenset(
            h.lower() for h in (label_hosts or [httpx.URL(self.base_url).host])
        )
        self.max_response_bytes = max_response_bytes
        self.on_request = on_request
        self.on_response = on_response
        self._sleep = sleep
        self._clock = clock
        self._jitter = jitter
        self._meta_cache: dict[tuple[str, str], tuple[float, Json]] = {}
        # The key is NOT a default header: it is added per API request only, so label
        # downloads through the same client never carry it.
        self._http = httpx.Client(
            base_url=self.base_url, follow_redirects=False, transport=transport
        )

    @classmethod
    def from_env(cls, **overrides: Any) -> ZenkraftClient:
        """Build from ZENKRAFT_API_KEY, ZENKRAFT_REGION (default us), ZENKRAFT_TEST (default true)."""
        kwargs: dict[str, Any] = {
            "region": os.environ.get("ZENKRAFT_REGION", "us"),
            "test": _parse_test_env(os.environ.get("ZENKRAFT_TEST")),
        }
        kwargs.update(overrides)
        return cls(os.environ.get("ZENKRAFT_API_KEY", ""), **kwargs)

    def __repr__(self) -> str:
        return f"ZenkraftClient(region={self.region!r}, test={self.test!r}, api_key='***')"

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ---------------------------------------------------------------------------------------
    # Transport: one HTTP exchange with an overall deadline
    # ---------------------------------------------------------------------------------------

    def _scrub(self, text: str) -> str:
        return text.replace(self._api_key, "***") if self._api_key else text

    def _emit(self, hook: Hook | None, event: dict[str, Any]) -> None:
        if hook is None:
            return
        try:
            hook(redact(event))
        except Exception:  # a logging hook must never break a request
            logger.debug("zenkraft logging hook failed", exc_info=True)

    def _exchange(
        self,
        request: httpx.Request,
        deadline_s: float,
        max_bytes: int,
    ) -> _Raw:
        """Send and read the whole body, enforcing `deadline_s` overall.

        What is enforced: every network wait (connect, write, waiting for headers, each body
        chunk) has an httpx timeout capped at the deadline, and the elapsed time is checked
        when headers arrive and after every body chunk. A response that is not fully read by
        the deadline raises TransportError. Worst case, a server that trickles bytes can hold a
        call for roughly one extra read wait past the deadline before the check fires; for a
        hard wall-clock cut-off run calls in a worker with its own timeout.
        """
        start = self._clock()
        label = f"{request.method} {request.url.path}"
        try:
            response = self._http.send(request, stream=True)
        except httpx.RequestError as exc:
            raise TransportError(
                self._scrub(f"transport error on {label}: {type(exc).__name__}")
            ) from exc
        try:
            if self._clock() - start > deadline_s:
                raise TransportError(f"deadline of {deadline_s:g}s exceeded on {label}")
            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise InvalidResponseError(
                        f"response larger than {max_bytes} bytes on {label}",
                        status=response.status_code,
                        request_id=response.headers.get("x-request-id"),
                    )
                chunks.append(chunk)
                if self._clock() - start > deadline_s:
                    raise TransportError(
                        f"deadline of {deadline_s:g}s exceeded while reading {label}"
                    )
            return _Raw(response.status_code, response.headers, b"".join(chunks))
        except httpx.DecodingError as exc:
            raise InvalidResponseError(
                f"undecodable response body on {label}", status=response.status_code
            ) from exc
        except httpx.RequestError as exc:
            raise TransportError(
                self._scrub(f"transport error reading {label}: {type(exc).__name__}")
            ) from exc
        finally:
            response.close()

    def _send_once(
        self,
        method: str,
        path: str,
        *,
        json_body: Any,
        params: Mapping[str, str] | None,
        timeout: float,
        attempt: int,
        expect_json: bool = True,
    ) -> _Reply:
        """One API request, no retries. Returns parsed JSON or raises a ZenkraftError."""
        headers = {"zkkey": self._api_key, "Accept": "application/json"}
        content: bytes | None = None
        if json_body is not None:
            content = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        connect = min(self.timeouts.connect, timeout)
        request = self._http.build_request(
            method,
            path,
            params=dict(params) if params else None,
            content=content,
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=connect, pool=connect),
        )
        self._emit(self.on_request, {"method": method, "path": path, "attempt": attempt})
        start = self._clock()
        status: int | None = None
        request_id: str | None = None
        outcome = "ok"
        try:
            raw = self._exchange(request, timeout, self.max_response_bytes)
            status = raw.status
            request_id = raw.headers.get("x-request-id")
            return self._parse(raw, method, path, expect_json)
        except ZenkraftError as exc:
            outcome = exc.category
            raise
        finally:
            self._emit(
                self.on_response,
                {
                    "method": method,
                    "path": path,
                    "status": status,
                    "request_id": request_id,
                    "duration": round(self._clock() - start, 3),
                    "attempt": attempt,
                    "outcome": outcome,
                },
            )

    def _parse(self, raw: _Raw, method: str, path: str, expect_json: bool) -> _Reply:
        status = raw.status
        request_id = raw.headers.get("x-request-id")
        label = f"{method} {path}"

        def invalid(why: str) -> InvalidResponseError:
            return InvalidResponseError(
                f"{why} on {label} (HTTP {status})", status=status, request_id=request_id
            )

        if 300 <= status < 400:
            raise invalid("unexpected redirect")
        data: Any = None
        parsed = False
        if raw.content.strip():
            try:
                data = json.loads(raw.content)
                parsed = True
            except (ValueError, UnicodeDecodeError):
                parsed = False

        envelope = _error_envelope(data) if parsed else None
        if 200 <= status < 300:
            if envelope is not None:  # defensive: an error inside a 2xx
                raise self._api_error(envelope, status, request_id, raw.headers)
            if not parsed:
                if not expect_json and not raw.content.strip():
                    return _Reply(None, status, request_id)
                raise invalid("empty body" if not raw.content.strip() else "non-JSON body")
            return _Reply(data, status, request_id)
        if envelope is not None:
            raise self._api_error(envelope, status, request_id, raw.headers)
        if status == 404 and isinstance(data, dict) and isinstance(data.get("message"), str):
            # e.g. /meta/carrier/<unknown slug> → 404 {"message": ...}
            raise ApiError(None, self._scrub(data["message"]), status=status, request_id=request_id)
        raise invalid("unexpected error response" if parsed else "non-JSON error response")

    def _api_error(
        self,
        envelope: Json,
        status: int,
        request_id: str | None,
        headers: httpx.Headers | None = None,
    ) -> ApiError:
        code = envelope.get("code")
        message = envelope.get("message")
        return ApiError(
            code if isinstance(code, str) else None,
            self._scrub(str(message) if message is not None else "no message"),
            status=status,
            request_id=request_id,
            detail=envelope.get("detail"),
            retry_after=_parse_retry_after(headers.get("retry-after") if headers else None),
        )

    # ---------------------------------------------------------------------------------------
    # Retry
    # ---------------------------------------------------------------------------------------

    def _backoff(self, config: RetryConfig, retry_number: int, *, half: bool = False) -> float:
        """Full jitter; with half=True (throttling) half fixed + half jitter."""
        cap = min(config.max_delay, config.base_delay * 2.0**retry_number)
        return cap / 2 + self._jitter() * cap / 2 if half else self._jitter() * cap

    def _call(
        self,
        method: str,
        path: str,
        *,
        kind: OperationKind,
        json_body: Any = None,
        params: Mapping[str, str] | None = None,
        timeout: float | None = None,
        expect_json: bool = True,
    ) -> _Reply:
        """Send with the retry policy of `kind`. NON_IDEMPOTENT requests are sent exactly once."""
        per_request = timeout if timeout is not None else self._default_timeout(kind)
        deadline = self._clock() + self.retry.operation_deadline
        attempt = 0
        temporary_retries = 0
        throttle_retries = 0
        while True:
            attempt += 1
            remaining = deadline - self._clock()
            try:
                if remaining <= 0:
                    raise TransportError(f"operation deadline exceeded on {method} {path}")
                return self._send_once(
                    method,
                    path,
                    json_body=json_body,
                    params=params,
                    timeout=min(per_request, remaining),
                    attempt=attempt,
                    expect_json=expect_json,
                )
            except ZenkraftError as exc:
                reason = _retry_reason(exc)
                if kind is OperationKind.NON_IDEMPOTENT or reason is None:
                    raise
                if reason == "throttle":
                    throttle_retries += 1
                    if throttle_retries >= self.throttle_retry.max_attempts:
                        raise
                    retry_after = exc.retry_after if isinstance(exc, ApiError) else None
                    delay = (
                        retry_after
                        if retry_after is not None
                        else self._backoff(self.throttle_retry, throttle_retries - 1, half=True)
                    )
                else:
                    temporary_retries += 1
                    if temporary_retries >= self.retry.max_attempts:
                        raise
                    delay = self._backoff(self.retry, temporary_retries - 1)
                if self._clock() + delay >= deadline:
                    raise  # the overall deadline stops retries
                self._sleep(delay)

    def _default_timeout(self, kind: OperationKind) -> float:
        if kind in (OperationKind.READ, OperationKind.ASYNC):
            return self.timeouts.fast
        if kind is OperationKind.QUERY:
            return self.timeouts.carrier
        return self.timeouts.slow

    def _with_test(self, obj: Any) -> Any:
        """Copy of a request object with `test` set; raises if the caller's value differs."""
        if not isinstance(obj, dict):
            return obj
        if "test" in obj and obj["test"] is not self.test:
            raise TestModeMismatchError(
                f"payload test={obj['test']!r} but the client is in "
                f"{'test' if self.test else 'production'} mode; nothing was sent"
            )
        return {**obj, "test": self.test}

    def _apply_test_mode(self, method: str, path: str, body: Any) -> Any:
        if method.upper() != "POST" or path.rstrip("/") not in TEST_MODE_PATHS:
            return body

        def wrap(item: Any) -> Any:
            if not isinstance(item, dict):
                return item
            return {k: self._with_test(v) for k, v in item.items()}

        return [wrap(i) for i in body] if isinstance(body, list) else wrap(body)

    # ---------------------------------------------------------------------------------------
    # Operations
    # ---------------------------------------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Mapping[str, str] | None = None,
        kind: OperationKind | None = None,
        timeout: float | None = None,
        expect_json: bool = True,
    ) -> Any:
        """Generic call for endpoints without a wrapper (returns, pickup booking, locations...).

        `path` must be an API path such as "/returns" (absolute URLs are refused so the key
        never goes to another host). `kind` defaults to READ for GET and NON_IDEMPOTENT (never
        retried) for other methods; pass a retried kind only when repeating the call is safe.
        """
        if not path.startswith("/") or path.startswith("//"):
            raise ConfigurationError("path must be an API path starting with a single '/'")
        if kind is None:
            is_get = method.upper() == "GET"
            kind = OperationKind.READ if is_get else OperationKind.NON_IDEMPOTENT
        body = self._apply_test_mode(method, path, json)
        return self._call(
            method.upper(),
            path,
            kind=kind,
            json_body=body,
            params=params,
            timeout=timeout,
            expect_json=expect_json,
        ).data

    def list_shipping_accounts(self) -> list[Json]:
        """JSON array of {"shipping_account": {...}} items, returned as is."""
        data = self.request("GET", "/shippingaccount")
        return _require_list(data, None, "GET /shippingaccount")

    def carrier_meta(self, slug: str, *, cache_bypass: bool = False) -> Json:
        """Carrier meta (services, packaging, fields, label types), cached in memory per region."""
        key = (self.region, slug)
        now = self._clock()
        cached = self._meta_cache.get(key)
        if cached and not cache_bypass and cached[0] > now:
            return cached[1]
        data = self.request("GET", f"/meta/carrier/{_seg(slug)}")
        meta = _require_dict(data, None, "GET /meta/carrier")
        self._meta_cache[key] = (now + self.meta_cache_ttl, meta)
        return meta

    def rate(self, shipment: Json) -> list[Json]:
        data = self.request("POST", "/rate", json={"shipment": shipment}, kind=OperationKind.QUERY)
        return _require_list(data, "rates", "POST /rate")

    def get_shipment(self, shipment_id: str) -> Json:
        return _require_dict(
            self.request("GET", f"/shipments/{_seg(shipment_id)}"), None, "GET /shipments/{id}"
        )

    def track(
        self,
        shipping_account: str,
        tracking_number: str,
        *,
        subscribe: bool = False,
        refresh: bool = False,
    ) -> Json:
        """Track once. subscribe=True also subscribes the number to your webhooks."""
        body = {
            "track": {
                "shipping_account": shipping_account,
                "tracking_number": tracking_number,
                "webhooks": subscribe,
                "refresh": refresh,
            }
        }
        data = self.request("POST", "/track", json=body, kind=OperationKind.QUERY)
        return _require_dict(data, None, "POST /track")

    def cancel(self, shipping_account: str, tracking_number: str) -> Json:
        """Never retried. On TransportError/5xx check the status (track) before trying again."""
        body = {
            "cancel": {"shipping_account": shipping_account, "tracking_number": tracking_number}
        }
        data = self.request("POST", "/cancel", json=body, kind=OperationKind.NON_IDEMPOTENT)
        return _require_dict(data, None, "POST /cancel")

    def validate_address(self, address: Json) -> Json:
        body = {"validate": {"address": address}}
        data = self.request("POST", "/validate_address", json=body, kind=OperationKind.QUERY)
        _require_dict(data, "address", "POST /validate_address")
        return _require_dict(data, None, "POST /validate_address")

    def pickup_availability(self, body: Json) -> Json:
        data = self.request(
            "POST",
            "/pickup/availability",
            json={"pickup_availability": body},
            kind=OperationKind.QUERY,
        )
        _require_dict(data, "pickup_availability", "POST /pickup/availability")
        return _require_dict(data, None, "POST /pickup/availability")

    def create_manifest(
        self, shipping_account: str, tracking_numbers: Sequence[str]
    ) -> Json | ManifestPending:
        body = {
            "manifest": {
                "shipping_account": shipping_account,
                "tracking_numbers": list(tracking_numbers),
            }
        }
        return self._manifest_call("POST", "/manifest", body, OperationKind.REPEATABLE_WRITE)

    def get_manifest(self, manifest_id: str) -> Json | ManifestPending:
        return self._manifest_call(
            "GET", f"/manifest/{_seg(manifest_id)}", None, OperationKind.ASYNC
        )

    def _manifest_call(
        self, method: str, path: str, body: Json | None, kind: OperationKind
    ) -> Json | ManifestPending:
        try:
            data = self.request(method, path, json=body, kind=kind)
        except ApiError as exc:
            if exc.category == "pending":
                detail = exc.detail
                return ManifestPending(str(detail) if detail is not None else None, exc.request_id)
            raise
        _require_dict(data, "manifest", f"{method} /manifest")
        return _require_dict(data, None, f"{method} /manifest")

    def list_webhooks(self) -> list[Json]:
        return _require_list(self.request("GET", "/webhook"), "webhooks", "GET /webhook")

    def register_webhook(self, webhook: Json) -> Json:
        """Deduped by Zenkraft on callback + shipping account, so safe to run at deploy time."""
        account = webhook.get("shipping_account_id")
        if account is not None and (isinstance(account, bool) or not isinstance(account, int)):
            raise ConfigurationError("webhook shipping_account_id must be an int")
        data = self.request(
            "POST", "/webhook", json={"webhook": webhook}, kind=OperationKind.REPEATABLE_WRITE
        )
        _require_dict(data, "webhook", "POST /webhook")
        return _require_dict(data, None, "POST /webhook")

    def delete_webhook(self, webhook_id: str) -> Any:
        # Success body: {"success": {"message": "Webhook disabled successfully", ...}}; empty is accepted too.
        return self.request(
            "DELETE",
            f"/webhook/{_seg(webhook_id)}",
            kind=OperationKind.NON_IDEMPOTENT,
            expect_json=False,
        )

    # ---------------------------------------------------------------------------------------
    # Lookup
    # ---------------------------------------------------------------------------------------

    def find_shipments_by_reference(
        self,
        reference: str,
        *,
        shipment_type: str = "outbound",
        carrier: str | None = None,
        shipping_account_id: str | int | None = None,
        max_pages: int = 10,
    ) -> LookupResult:
        """Find shipments whose reference_number equals `reference` exactly.

        GET /shipments is a newest-first substring search over tracking and reference numbers,
        and the listed reference_number can differ from the one sent. So "not_found" is never
        proof that no shipment exists. Never raises for API errors: returns status "failed".
        """
        if not reference:
            raise ConfigurationError("reference is required")
        if shipment_type not in ("outbound", "return"):
            raise ConfigurationError("shipment_type must be 'outbound' or 'return'")
        if max_pages < 1:
            raise ConfigurationError("max_pages must be >= 1")
        want_return = shipment_type == "return"
        matches: list[Json] = []
        complete = False
        pages = 0
        try:
            for page in range(1, max_pages + 1):
                params = {
                    "tracking_number": reference,
                    "type": shipment_type,
                    "page": str(page),
                    "page_size": str(LOOKUP_PAGE_SIZE),
                }
                items = _require_list(
                    self.request("GET", "/shipments", params=params), "shipments", "GET /shipments"
                )
                pages = page
                for item in items:
                    if (
                        isinstance(item, dict)
                        and item.get("reference_number") == reference
                        and item.get("is_return") is want_return
                        and (carrier is None or item.get("carrier") == carrier)
                    ):
                        matches.append(item)
                if len(items) < LOOKUP_PAGE_SIZE:
                    complete = True
                    break
            if shipping_account_id is not None and matches:
                matches = [
                    m
                    for m in matches
                    if str(self._details(m).get("shipping_account_id")) == str(shipping_account_id)
                ]
        except ZenkraftError as exc:
            return LookupResult("failed", tuple(matches), exc, pages)
        if not complete:  # more pages possible: any matches found so far are attached
            return LookupResult("incomplete", tuple(matches), None, pages)
        if len(matches) > 1:
            return LookupResult("multiple", tuple(matches), None, pages)
        if len(matches) == 1:
            return LookupResult("found", tuple(matches), None, pages)
        return LookupResult("not_found", (), None, pages)

    def _details(self, item: Json) -> Json:
        shipment_id = item.get("id")
        if not shipment_id:
            raise InvalidResponseError("shipment list item without id")
        details = self.get_shipment(str(shipment_id))
        # GET /shipments/{id} returns the details unwrapped (verified); a "shipment" wrapper is tolerated.
        inner = details.get("shipment")
        return (
            inner if isinstance(inner, dict) and "shipping_account_id" not in details else details
        )

    # ---------------------------------------------------------------------------------------
    # Ship and reconcile
    # ---------------------------------------------------------------------------------------

    def ship(
        self,
        shipment: Json,
        *,
        reference: str,
        reference_type: str,
        policy: ShipPolicy | None = None,
    ) -> ShipResult:
        """Create a shipment without creating duplicates on retry.

        `reference` must be unique per parcel and stored by you before calling. It becomes
        references[0].value, the key used to find the shipment again after an unknown outcome.
        Never raises for an unknown outcome (see ShipResult.status). Raises ApiError when the
        request was definitely rejected, ConfigurationError for bad input.
        Run it in a background job: /ship can take up to ~150 s plus reconciliation.
        """
        policy = policy or ShipPolicy()
        item = self._prepare_ship(shipment, reference, reference_type)
        if policy.lookup_before_create:
            early = self._pre_lookup(item, policy)
            if early is not None:
                return early
        return self._create_and_reconcile(item, policy)

    def _prepare_ship(self, shipment: Json, reference: str, reference_type: str) -> _ShipItem:
        if not isinstance(shipment, dict):
            raise ConfigurationError("shipment must be a dict")
        if not isinstance(reference, str) or not reference.strip():
            raise ConfigurationError("reference is required")
        if not isinstance(reference_type, str) or not reference_type.strip():
            raise ConfigurationError("reference_type is required (from the carrier meta)")
        others = [
            r
            for r in shipment.get("references") or []
            if not (isinstance(r, dict) and r.get("value") == reference)
        ]
        body = self._with_test(
            {**shipment, "references": [{"type": reference_type, "value": reference}, *others]}
        )
        shipment_type = (
            "return" if str(shipment.get("type", "")).lower() == "return" else "outbound"
        )
        account = shipment.get("shipping_account")
        carrier = shipment.get("carrier")
        return _ShipItem(
            carrier=str(carrier) if carrier else None,
            body={"shipment": body},
            reference=reference,
            shipment_type=shipment_type,
            shipping_account=str(account) if account is not None else None,
        )

    def _lookup_item(self, item: _ShipItem, policy: ShipPolicy) -> LookupResult:
        return self.find_shipments_by_reference(
            item.reference,
            shipment_type=item.shipment_type,
            carrier=item.carrier,
            shipping_account_id=item.shipping_account if policy.match_shipping_account else None,
            max_pages=policy.lookup_max_pages,
        )

    def _pre_lookup(self, item: _ShipItem, policy: ShipPolicy) -> ShipResult | None:
        lookup = self._lookup_item(item, policy)
        if lookup.status == "not_found":
            return None
        result = _from_lookup(item.reference, lookup, attempts=0, last_error=lookup.error)
        if result is not None:
            return result
        # failed / incomplete: an earlier attempt can't be ruled out, so don't post.
        return ShipResult(
            "unknown_outcome",
            item.reference,
            last_error=lookup.error,
            lookup_status=lookup.status,
        )

    def _post_ship(self, item: _ShipItem) -> tuple[ShipResult | None, ZenkraftError | None]:
        """One POST /ship. Returns (created result, None) or (None, error for an unknown outcome)."""
        try:
            reply = self._call(
                "POST", "/ship", kind=OperationKind.NON_IDEMPOTENT, json_body=item.body
            )
        except ApiError as exc:
            if exc.category in DEFINITE_CATEGORIES:
                raise
            return None, exc
        except (TransportError, InvalidResponseError) as exc:
            return None, exc
        if _valid_ship_response(reply.data):
            return ShipResult(
                "created",
                item.reference,
                response=reply.data,
                request_id=reply.request_id,
                labels_available=True,
            ), None
        return None, InvalidResponseError(
            "malformed /ship success response", status=reply.status, request_id=reply.request_id
        )

    def _create_and_reconcile(self, item: _ShipItem, policy: ShipPolicy) -> ShipResult:
        attempts = 0
        resubmits = 0
        while True:
            attempts += 1
            created, error = self._post_ship(item)
            if created is not None:
                created.attempts = attempts
                return created
            lookup = self._reconcile([item], policy)[item.reference]
            if lookup is not None:
                found = _from_lookup(item.reference, lookup, attempts=attempts, last_error=error)
                if found is not None:
                    return found
            if (
                policy.resubmit_if_not_found
                and lookup is not None
                and lookup.status == "not_found"
                and resubmits < policy.max_resubmits
            ):
                resubmits += 1
                continue
            return ShipResult(
                "unknown_outcome",
                item.reference,
                attempts=attempts,
                last_error=error,
                request_id=error.request_id if error else None,
                lookup_status=lookup.status if lookup else None,
            )

    def _reconcile(
        self, items: Sequence[_ShipItem], policy: ShipPolicy
    ) -> dict[str, LookupResult | None]:
        """Look the references up at policy.reconcile_delays until found or the deadline."""
        results: dict[str, LookupResult | None] = {i.reference: None for i in items}
        pending = list(items)
        deadline = self._clock() + policy.reconcile_deadline
        for delay in policy.reconcile_delays:
            if not pending or self._clock() + delay > deadline:
                break
            self._sleep(delay)
            still: list[_ShipItem] = []
            for item in pending:
                lookup = self._lookup_item(item, policy)
                results[item.reference] = lookup
                if lookup.status not in ("found", "multiple"):
                    still.append(item)
            pending = still
        return results

    def ship_batch(
        self,
        items: Sequence[ShipRequest | tuple[Json, str, str]],
        *,
        policy: ShipPolicy | None = None,
    ) -> list[ShipResult]:
        """Create several shipments with one POST /ship (array). Results are in input order.

        No pre-lookup (call ship() per item if you need one). Never resubmits the batch.
        Raises ApiError when the whole request is definitely rejected; otherwise rejected items
        get status "failed" with .error and items with an unknown outcome are reconciled one by one.
        """
        policy = policy or ShipPolicy()
        if len(items) < 2:
            raise ConfigurationError("ship_batch needs at least 2 items; use ship() for one")
        prepared: list[_ShipItem] = []
        for index, raw in enumerate(items):
            req = raw if isinstance(raw, ShipRequest) else ShipRequest(*raw)
            item = self._prepare_ship(req.shipment, req.reference, req.reference_type)
            item.index = index
            prepared.append(item)
        if len({i.reference for i in prepared}) != len(prepared):
            raise ConfigurationError("references must be unique within a batch")

        results: dict[int, ShipResult] = {}
        self._send_batch(prepared, policy, results)
        return [results[i] for i in range(len(prepared))]

    def _send_batch(
        self, items: list[_ShipItem], policy: ShipPolicy, results: dict[int, ShipResult]
    ) -> None:
        unknown: list[tuple[_ShipItem, ZenkraftError | None]] = []
        try:
            reply = self._call(
                "POST",
                "/ship",
                kind=OperationKind.NON_IDEMPOTENT,
                json_body=[i.body for i in items],
            )
        except ApiError as exc:
            if exc.category in DEFINITE_CATEGORIES:  # whole request rejected
                raise
            unknown = [(item, exc) for item in items]
        except (TransportError, InvalidResponseError) as exc:
            unknown = [(item, exc) for item in items]
        else:
            data = reply.data
            if not isinstance(data, list) or len(data) != len(items):
                shape_error = InvalidResponseError(
                    "batch response is not an array of the request's length",
                    status=reply.status,
                    request_id=reply.request_id,
                )
                unknown = [(item, shape_error) for item in items]
            else:
                for item, entry in zip(items, data):
                    envelope = _error_envelope(entry)
                    if envelope is not None:
                        err = self._api_error(envelope, 400, reply.request_id)
                        if err.category in DEFINITE_CATEGORIES:
                            results[item.index] = ShipResult(
                                "failed",
                                item.reference,
                                attempts=1,
                                error=err,
                                request_id=reply.request_id,
                            )
                        else:
                            unknown.append((item, err))
                    elif _valid_ship_response(entry):
                        results[item.index] = ShipResult(
                            "created",
                            item.reference,
                            response=entry,
                            attempts=1,
                            request_id=reply.request_id,
                            labels_available=True,
                        )
                    else:
                        unknown.append(
                            (
                                item,
                                InvalidResponseError("malformed batch item", status=reply.status),
                            )
                        )
        if not unknown:
            return
        lookups = self._reconcile([item for item, _ in unknown], policy)
        for item, error in unknown:
            lookup = lookups[item.reference]
            found = (
                _from_lookup(item.reference, lookup, attempts=1, last_error=error)
                if lookup is not None
                else None
            )
            results[item.index] = found or ShipResult(
                "unknown_outcome",
                item.reference,
                attempts=1,
                last_error=error,
                request_id=error.request_id if error else None,
                lookup_status=lookup.status if lookup else None,
            )

    # ---------------------------------------------------------------------------------------
    # Labels (download)
    # ---------------------------------------------------------------------------------------

    def download_label(
        self, url: str, *, max_bytes: int = 10 * 1024 * 1024, timeout: float = 30.0
    ) -> bytes:
        """Download a label URL from a /ship response. Returns the bytes; you store them.

        Only https URLs on the API host (or `label_hosts`) are allowed, redirects are refused,
        and the API key is never sent (label URLs need no auth; treat them as secret links).
        """
        try:
            parsed = httpx.URL(url)
        except (httpx.InvalidURL, TypeError) as exc:
            raise ConfigurationError("invalid label URL") from exc
        if parsed.scheme != "https":
            raise ConfigurationError("label URL must use https")
        if parsed.host.lower() not in self.label_hosts or parsed.port not in (None, 443):
            raise ConfigurationError("label URL host is not an allowed Zenkraft host")
        if parsed.userinfo:
            raise ConfigurationError("label URL must not contain credentials")
        request = httpx.Request(
            "GET",
            parsed,
            headers={"Accept": "*/*"},
            extensions={"timeout": httpx.Timeout(timeout, connect=min(10.0, timeout)).as_dict()},
        )
        raw = self._exchange(request, timeout, max_bytes)
        if raw.status != 200:
            raise InvalidResponseError(
                f"label download returned HTTP {raw.status}", status=raw.status
            )
        if not raw.content:
            raise InvalidResponseError("label download returned an empty body", status=raw.status)
        return raw.content


# =============================================================================================
# Helpers
# =============================================================================================


def _seg(value: str) -> str:
    """URL-encode one path segment."""
    return quote(str(value), safe="")


def _error_envelope(data: Any) -> Json | None:
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            return error
    return None


def _require_dict(data: Any, key: str | None, label: str) -> Json:
    if not isinstance(data, dict) or (key is not None and not isinstance(data.get(key), dict)):
        raise InvalidResponseError(f"unexpected response structure from {label}")
    return data if key is None else data[key]


def _require_list(data: Any, key: str | None, label: str) -> list[Any]:
    value = data.get(key) if (key is not None and isinstance(data, dict)) else data
    if not isinstance(value, list):
        raise InvalidResponseError(f"unexpected response structure from {label}")
    return value


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _valid_ship_response(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    shipment = data.get("shipment")
    return (
        isinstance(shipment, dict)
        and bool(shipment.get("id") or shipment.get("tracking_number"))
        and isinstance(shipment.get("packages"), list)
    )


def _from_lookup(
    reference: str, lookup: LookupResult, *, attempts: int, last_error: ZenkraftError | None
) -> ShipResult | None:
    if lookup.status == "found":
        return ShipResult(
            "recovered",
            reference,
            shipment=lookup.matches[0],
            attempts=attempts,
            last_error=last_error,
            labels_available=False,  # list items carry no labels
            lookup_status="found",
        )
    if lookup.status == "multiple":
        return ShipResult(
            "requires_reconciliation",
            reference,
            matches=lookup.matches,
            attempts=attempts,
            last_error=last_error,
            lookup_status="multiple",
        )
    return None


# =============================================================================================
# Labels (save)
# =============================================================================================

LABEL_EXTENSIONS = {
    "PDF": "pdf",
    "PNG": "png",
    "GIF": "gif",
    "JPG": "jpg",
    "JPEG": "jpg",
    "ZPL": "zpl",
    "ZPLII": "zpl",
    "ZPL2": "zpl",
    "EPL": "epl",
    "EPL2": "epl",
}
_STEM_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_BASE64_RE = re.compile(r"[A-Za-z0-9+/]+={0,2}")


def save_label(
    package_or_base64: Json | str,
    directory: str | os.PathLike[str],
    filename_stem: str,
    label_type: str,
) -> Path:
    """Decode a base64 label (include_base64_label: true) and write it; never overwrites.

    Accepts a package dict (uses package["label"]) or the base64 string. URLs are refused:
    use ZenkraftClient.download_label for those.
    """
    extension = LABEL_EXTENSIONS.get(str(label_type).upper())
    if extension is None:
        raise ConfigurationError(f"unsupported label_type {label_type!r}")
    if isinstance(package_or_base64, dict):
        data = package_or_base64.get("label")
    else:
        data = package_or_base64
    if not isinstance(data, str) or not data.strip():
        raise InvalidResponseError("no label data")
    if data.startswith(("http://", "https://")):
        raise ConfigurationError("label is a URL; use download_label()")
    compact = data.replace("\r", "").replace("\n", "")  # tolerate MIME line breaks only
    if not _BASE64_RE.fullmatch(compact) or len(compact) % 4:
        raise InvalidResponseError("label is not valid base64")
    try:
        content = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidResponseError("label is not valid base64") from exc
    if not content:
        raise InvalidResponseError("label is empty")
    if not _STEM_RE.fullmatch(filename_stem) or ".." in filename_stem:
        raise ConfigurationError("filename_stem must match [A-Za-z0-9._-]{1,100} without '..'")
    base = Path(directory).resolve()
    target = (base / f"{filename_stem}.{extension}").resolve()
    if target.parent != base:
        raise ConfigurationError("label path escapes the target directory")
    with open(target, "xb") as fh:  # exclusive create: refuses to overwrite
        fh.write(content)
    return target


# =============================================================================================
# Webhooks
# =============================================================================================

SIGNATURE_HEADER = "x-zenkraft-hmac-sha256"
WEBHOOK_ID_HEADER = "x-zenkraft-webhook-id"


def verify_signature(raw_body: bytes, header: str | None, api_key: str) -> bool:
    """Check X-Zenkraft-Hmac-SHA256 over the raw body bytes. Never raises."""
    try:
        if not header or not api_key:
            return False
        given = header.strip().encode("ascii")
        expected = base64.b64encode(
            hmac.new(api_key.encode("utf-8"), raw_body, hashlib.sha256).digest()
        )
        return len(given) == len(expected) and hmac.compare_digest(given, expected)
    except Exception:  # noqa: BLE001 - documented as never raising
        return False


def verify_signature_any(raw_body: bytes, header: str | None, keys: Iterable[str]) -> bool:
    """verify_signature against several keys (key rotation: current and previous)."""
    results = [verify_signature(raw_body, header, key) for key in keys]  # no short-circuit
    return any(results)


class WebhookStore(Protocol):
    def save(self, event: Json) -> None:
        """Persist durably (DB/queue) before returning. Treat a duplicate delivery_key as success."""


def _sha256(*parts: Any) -> str:
    text = "|".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bool_text(value: Any) -> str:
    """ "true"/"false"/"" so keys match the TypeScript template."""
    return "true" if value is True else "false" if value is False else ""


def webhook_kind(payload: Json) -> Literal["tracking", "return"]:
    is_return = "return_lines" in payload or "return_method" in payload
    return "return" if is_return and "tracking_stage" not in payload else "tracking"


def checkpoint_keys(payload: Json) -> list[str]:
    """Stable keys for idempotent upsert of tracking history (one per checkpoint).

    For a return event, one key from return id + shipment status + shipment tracking number.
    """
    if webhook_kind(payload) == "return":
        shipment = payload.get("shipment") if isinstance(payload.get("shipment"), dict) else {}
        assert isinstance(shipment, dict)
        return [
            _sha256(
                "return", payload.get("id"), shipment.get("status"), shipment.get("tracking_number")
            )
        ]
    checkpoints = payload.get("checkpoints")
    if not isinstance(checkpoints, list):
        return []
    keys: list[str] = []
    for cp in checkpoints:
        if not isinstance(cp, dict):
            continue
        keys.append(
            _sha256(
                payload.get("carrier"),
                payload.get("tracking_number"),
                _bool_text(payload.get("is_return")),
                cp.get("time"),
                cp.get("status_code"),
                cp.get("tracking_stage"),
                cp.get("description"),
            )
        )
    return keys


def handle_webhook(
    raw_body: bytes,
    headers: Mapping[str, str],
    store: WebhookStore,
    api_keys: str | Sequence[str],
    *,
    max_body_bytes: int = 1024 * 1024,
    now: Callable[[], datetime] | None = None,
) -> tuple[int, Json]:
    """Framework-agnostic webhook core: returns (HTTP status, JSON body) to send back.

    413 body too large; 401 bad/missing signature; 400 invalid JSON or not an object;
    500 store failed (Zenkraft retries later); 200 stored. Duplicates are the store's job
    (unique constraint on delivery_key). Respond fast: Zenkraft waits only 5 s.
    """
    keys = [api_keys] if isinstance(api_keys, str) else list(api_keys)
    keys = [k for k in keys if k]
    if not keys:
        raise ConfigurationError("at least one API key is required to verify webhooks")
    if len(raw_body) > max_body_bytes:
        return 413, {"error": "payload too large"}
    lower = {k.lower(): v for k, v in headers.items()}
    if not verify_signature_any(raw_body, lower.get(SIGNATURE_HEADER), keys):
        return 401, {"error": "invalid signature"}
    try:
        payload = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError):
        return 400, {"error": "invalid JSON"}
    if not isinstance(payload, dict):
        return 400, {"error": "expected a JSON object"}
    event: Json = {
        "delivery_key": hashlib.sha256(raw_body).hexdigest(),
        "webhook_id": lower.get(WEBHOOK_ID_HEADER),
        "kind": webhook_kind(payload),
        "received_at": (now or (lambda: datetime.now(timezone.utc)))().isoformat(),
        "payload": payload,
    }
    try:
        store.save(event)
    except Exception as exc:  # noqa: BLE001 - any store failure → 500 so Zenkraft retries
        logger.error("zenkraft webhook store failed: %s", type(exc).__name__)
        return 500, {"error": "store failed"}
    return 200, {"ok": True}


# =============================================================================================
# Redaction
# =============================================================================================

SENSITIVE_KEYS = frozenset(
    {
        "zkkey",
        "api_key",
        "apikey",
        "key",
        "password",
        "secret",
        "token",
        "authorization",
        "account_number",
        "meter_number",
    }
)


def redact(value: Any) -> Any:
    """Copy of `value` with sensitive keys (case-insensitive) masked, in nested dicts/lists."""
    if isinstance(value, Mapping):
        return {
            k: "***" if str(k).lower() in SENSITIVE_KEYS else redact(v) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


# =============================================================================================
# Smoke test (read-only, test mode only)
# =============================================================================================

if __name__ == "__main__":
    import sys

    # Needs ZENKRAFT_API_KEY and ZENKRAFT_SHIPPING_ACCOUNT (an ID from GET /shippingaccount).
    # Tracks the canned test number TEST100000005 once, without subscribing to webhooks.
    with ZenkraftClient.from_env() as smoke_client:
        if not smoke_client.test:
            sys.exit("refusing to run: the smoke test only runs in test mode (ZENKRAFT_TEST=true)")
        account = os.environ.get("ZENKRAFT_SHIPPING_ACCOUNT")
        if not account:
            sys.exit("set ZENKRAFT_SHIPPING_ACCOUNT to a shipping account ID")
        result = smoke_client.track(account, "TEST100000005", subscribe=False)
        print(result.get("tracking_stage"), "-", result.get("status"))
````
