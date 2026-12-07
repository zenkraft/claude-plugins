"""Minimal Zenkraft API client (Python 3.9+, httpx).

    pip install httpx
    export ZENKRAFT_API_KEY=...          # never hardcode the key
    export ZENKRAFT_REGION=us            # or "eu"
    export ZENKRAFT_TEST=true            # carrier test mode; set "false" only in production

Covers auth, region, test mode, timeouts, retries for safe operations only, typed errors,
rate, a duplicate-safe ship, track, cancel, carrier meta and webhook signature verification.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import random
import time
from dataclasses import dataclass
from typing import Any, cast

import httpx

Json = dict[str, Any]

BASE_URLS = {"us": "https://api.zenkraft.com", "eu": "https://api.eu.zenkraft.com"}

# Error codes that mean "temporary, try again" (see reference/errors.md).
RETRYABLE_CODES = {
    "carrier_timeout",
    "carrier_failed_connection",
    "carrier_http_exception",
    "carrier_label_generation_failed",
    "carrier_shipment_generation_failed",
    "request_timeout",
    "unexpected_exception",
}

# GET /shipments pages: at most 100 items per page. Stop after this many pages.
LOOKUP_PAGE_SIZE = 100
LOOKUP_MAX_PAGES = 10

# Zenkraft stops a request after 150 s, so slow operations need a longer client timeout.
FAST_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
CARRIER_TIMEOUT = httpx.Timeout(90.0, connect=10.0)
SLOW_TIMEOUT = httpx.Timeout(170.0, connect=10.0)


class ZenkraftError(Exception):
    """An error response (or failed transport) from the Zenkraft API."""

    def __init__(
        self,
        code: str | None,
        message: str,
        detail: Any = None,
        status: int | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(f"{code or 'error'}: {message}")
        self.code = code
        self.message = message
        self.detail = detail  # for logs only; not for end users
        self.status = status
        self.request_id = request_id  # quote this to Zenkraft support

    @property
    def retryable(self) -> bool:
        """True when the outcome is temporary or unknown (network error, 5xx, retryable code)."""
        if self.status is None or self.status >= 500:
            return True
        return self.code in RETRYABLE_CODES


@dataclass
class ZenkraftClient:
    api_key: str
    region: str = "us"
    test: bool = True
    max_attempts: int = 3

    @classmethod
    def from_env(cls) -> ZenkraftClient:
        return cls(
            api_key=os.environ["ZENKRAFT_API_KEY"],
            region=os.environ.get("ZENKRAFT_REGION", "us"),
            test=os.environ.get("ZENKRAFT_TEST", "true").lower() != "false",
        )

    def __post_init__(self) -> None:
        self.region = self.region.strip().lower()
        if self.region not in BASE_URLS:
            raise ValueError(
                f"ZENKRAFT_REGION must be one of {sorted(BASE_URLS)}, got {self.region!r}"
            )
        self._http = httpx.Client(
            base_url=BASE_URLS[self.region],
            headers={"zkkey": self.api_key, "Content-Type": "application/json"},
        )

    # ---------- transport ----------

    def _call(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, str] | None = None,
        timeout: httpx.Timeout = FAST_TIMEOUT,
    ) -> Any:
        """One HTTP call, no retries. Raises ZenkraftError on any failure."""
        try:
            resp = self._http.request(method, path, json=json, params=params, timeout=timeout)
        except httpx.TransportError as exc:  # timeouts, connection errors: outcome unknown
            raise ZenkraftError(None, f"transport error: {exc!r}") from exc

        request_id = resp.headers.get("X-Request-ID")
        try:
            body = resp.json()
        except ValueError:
            body = None

        error = body.get("error") if isinstance(body, dict) else None
        if resp.status_code >= 400 or error:
            error = error if isinstance(error, dict) else {}
            raise ZenkraftError(
                error.get("code"),
                str(error.get("message") or resp.text[:200]),
                error.get("detail"),
                resp.status_code,
                request_id,
            )
        return body

    def _call_with_retry(self, method: str, path: str, **kwargs: Any) -> Any:
        """Only for operations that are safe to repeat (reads, rate, track)."""
        for attempt in range(self.max_attempts):
            try:
                return self._call(method, path, **kwargs)
            except ZenkraftError as exc:
                if not exc.retryable or attempt == self.max_attempts - 1:
                    raise
                _backoff(attempt)
        raise AssertionError("unreachable")

    # ---------- operations ----------

    def carrier_meta(self, carrier_slug: str) -> Json:
        """Services, packaging, fields and label types for one carrier. Cache the result."""
        return cast(Json, self._call_with_retry("GET", f"/meta/carrier/{carrier_slug}"))

    def rate(self, shipment: Json) -> list[Json]:
        body = {"shipment": {"test": self.test, **shipment}}
        result = self._call_with_retry("POST", "/rate", json=body, timeout=CARRIER_TIMEOUT)
        return cast(list[Json], result["rates"])

    def find_shipment_by_reference(
        self, reference: str, shipment_type: str = "outbound"
    ) -> Json | None:
        """Find a shipment whose reference number is exactly `reference`.

        The API search is a substring match over tracking and reference numbers, newest first,
        so read every page and keep only exact matches of the same type (outbound or return).
        """
        for page in range(1, LOOKUP_MAX_PAGES + 1):
            params = {
                "tracking_number": reference,
                "type": shipment_type,
                "page_size": str(LOOKUP_PAGE_SIZE),
                "page": str(page),
            }
            result = self._call_with_retry("GET", "/shipments", params=params)
            items = result.get("shipments", [])
            for item in items:
                if item.get("reference_number") == reference and item.get("is_return") == (
                    shipment_type == "return"
                ):
                    return cast(Json, item)
            if len(items) < LOOKUP_PAGE_SIZE:
                return None
        return None

    def ship(self, shipment: Json, reference_type: str, reference: str) -> Json:
        """Create a shipment without creating duplicates on retry.

        `reference` must be unique per parcel and saved by the caller *before* calling.
        `reference_type` is a slug from the carrier's `references` meta (e.g. "reference_1").
        Returns {"shipment": {...}} from /ship, or {"shipment": <found item>, "recovered": True}
        when an earlier attempt turned out to have succeeded (labels may then need recovery).

        Safe to call again with the same reference after an error or a crash: it looks the
        reference up before the first POST and again after any unknown outcome.
        """
        shipment_type = str(shipment.get("type", "outbound")).lower()
        body = {
            "shipment": {
                "test": self.test,
                **shipment,
                "references": [{"type": reference_type, "value": reference}]
                + [r for r in shipment.get("references", []) if r.get("value") != reference],
            }
        }
        # A previous call (or process) may already have created it.
        found = self.find_shipment_by_reference(reference, shipment_type)
        if found:
            return {"shipment": found, "recovered": True}
        for attempt in range(self.max_attempts):
            try:
                return cast(Json, self._call("POST", "/ship", json=body, timeout=SLOW_TIMEOUT))
            except ZenkraftError as exc:
                if not exc.retryable:
                    raise
                # Outcome unknown: the carrier may have created the label. Look before retrying,
                # and before giving up, so the caller never has to guess.
                for wait in (0, 5):
                    time.sleep(wait)
                    found = self.find_shipment_by_reference(reference, shipment_type)
                    if found:
                        return {"shipment": found, "recovered": True}
                if attempt == self.max_attempts - 1:
                    raise
                _backoff(attempt)
        raise AssertionError("unreachable")

    def track(self, shipping_account: str, tracking_number: str, refresh: bool = False) -> Json:
        body = {
            "track": {
                "shipping_account": shipping_account,
                "tracking_number": tracking_number,
                "test": self.test,
                "refresh": refresh,
            }
        }
        return cast(
            Json, self._call_with_retry("POST", "/track", json=body, timeout=CARRIER_TIMEOUT)
        )

    def cancel(self, shipping_account: str, tracking_number: str) -> Json:
        """Not retried automatically: on an unknown outcome, check status with track() first."""
        body = {
            "cancel": {
                "shipping_account": shipping_account,
                "tracking_number": tracking_number,
                "test": self.test,
            }
        }
        return cast(Json, self._call("POST", "/cancel", json=body, timeout=SLOW_TIMEOUT))


def save_label(package: Json, label_type: str, path_without_ext: str) -> str:
    """Write a base64 label (requested with include_base64_label=true) to disk."""
    path = f"{path_without_ext}.{label_type.lower()}"
    with open(path, "wb") as fh:
        fh.write(base64.b64decode(package["label"]))
    return path


def verify_webhook_signature(raw_body: bytes, signature_header: str | None, api_key: str) -> bool:
    """Check X-Zenkraft-Hmac-SHA256 against the *raw* request body (before JSON parsing)."""
    digest = hmac.new(api_key.encode(), raw_body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode()
    # Compare bytes: compare_digest raises TypeError on a str with non-ASCII characters.
    return hmac.compare_digest(expected.encode(), (signature_header or "").encode())


def _backoff(attempt: int, base: float = 1.0, cap: float = 30.0) -> None:
    """Exponential backoff with full jitter."""
    time.sleep(random.uniform(0, min(cap, base * 2**attempt)))


if __name__ == "__main__":
    # Smoke test in test mode with a canned tracking number. Needs ZENKRAFT_API_KEY and
    # ZENKRAFT_SHIPPING_ACCOUNT (a shipping account ID from GET /shippingaccount).
    client = ZenkraftClient.from_env()
    result = client.track(os.environ["ZENKRAFT_SHIPPING_ACCOUNT"], "TEST100000005")
    print(result["tracking_stage"], "-", result["status"])
