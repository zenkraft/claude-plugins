"""Shared test setup: puts the Python template on sys.path and provides offline fakes.

No test may touch the network: every client is built on httpx.MockTransport.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = (
    REPO_ROOT
    / "plugins"
    / "zenkraft-api"
    / "skills"
    / "zenkraft-api-integration"
    / "templates"
    / "python"
)
sys.path.insert(0, str(TEMPLATE_DIR))

import zenkraft_client as zk

API_KEY = "zk_live_SECRET_do_not_print_123"


def jr(
    status: int = 200, body: Any = None, *, request_id: str | None = "req-1", **headers: str
) -> httpx.Response:
    """JSON response helper."""
    hdrs = {"Content-Type": "application/json", **headers}
    if request_id:
        hdrs["X-Request-ID"] = request_id
    return httpx.Response(status, content=json.dumps(body).encode(), headers=hdrs)


def err(
    code: str | None, message: str = "boom", status: int = 400, detail: Any = None, **kw: Any
) -> httpx.Response:
    return jr(status, {"error": {"code": code, "message": message, "detail": detail}}, **kw)


class FakeClock:
    """Monotonic clock that only advances when the client sleeps (or a test says so)."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


Responder = httpx.Response | Exception | Callable[[httpx.Request], httpx.Response]


class FakeApi:
    """Route table for httpx.MockTransport. Each route serves its queue in order; the last entry repeats."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], list[Responder]] = {}
        self.calls: list[httpx.Request] = []

    def on(self, method: str, path: str, *responses: Responder) -> FakeApi:
        self.routes.setdefault((method, path), []).extend(responses)
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.calls.append(request)
        queue = self.routes.get((request.method, request.url.path))
        if not queue:
            raise AssertionError(f"unexpected request {request.method} {request.url.path}")
        responder = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(responder, Exception):
            raise responder
        if callable(responder):
            return responder(request)
        return responder

    def count(self, method: str, path: str) -> int:
        return sum(1 for c in self.calls if c.method == method and c.url.path == path)

    def bodies(self, method: str, path: str) -> list[Any]:
        return [
            json.loads(c.content) for c in self.calls if c.method == method and c.url.path == path
        ]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


@pytest.fixture
def make_client(clock: FakeClock) -> Iterator[Callable[..., zk.ZenkraftClient]]:
    """Build a client on a MockTransport with a fake clock/sleep and deterministic jitter (1.0)."""
    clients: list[zk.ZenkraftClient] = []

    def factory(
        handler: Callable[[httpx.Request], httpx.Response], **kwargs: Any
    ) -> zk.ZenkraftClient:
        kwargs.setdefault("sleep", clock.sleep)
        kwargs.setdefault("clock", clock)
        kwargs.setdefault("jitter", lambda: 1.0)
        client = zk.ZenkraftClient(
            kwargs.pop("api_key", API_KEY), transport=httpx.MockTransport(handler), **kwargs
        )
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.close()
