# webhook_fastapi.py

Save the code block below as `webhook_fastapi.py` in your project, then adapt it.
Generated from `template-src/python/webhook_fastapi.py` by `tools/build-templates.py`; do not edit by hand.

````python
"""FastAPI adapter for Zenkraft tracking webhooks (example; FastAPI is optional).

    pip install fastapi uvicorn httpx
    export ZENKRAFT_API_KEY=YOUR_API_KEY   # signs the webhooks
    export ZENKRAFT_PREVIOUS_API_KEY=YOUR_PREVIOUS_API_KEY   # optional, only while rotating the key
    uvicorn webhook_fastapi:app

All logic lives in zenkraft_client.handle_webhook(); this file only reads the raw body
(the signature covers the exact bytes, so never parse and re-serialise first) and maps
the result to an HTTP response. Replace InMemoryStore with a durable store.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from zenkraft_client import handle_webhook

MAX_BODY_BYTES = 1024 * 1024


class InMemoryStore:
    """ILLUSTRATIVE ONLY: not durable. Use a DB table with a unique delivery_key, or a queue."""

    def __init__(self) -> None:
        self.events: dict[str, dict[str, Any]] = {}

    def save(self, event: dict[str, Any]) -> None:
        self.events.setdefault(event["delivery_key"], event)  # duplicate delivery = success


def _signing_keys() -> list[str]:
    keys = [os.environ.get("ZENKRAFT_API_KEY", ""), os.environ.get("ZENKRAFT_PREVIOUS_API_KEY", "")]
    return [k for k in keys if k]


app = FastAPI()
store = InMemoryStore()


@app.post("/zenkraft/webhooks")
async def zenkraft_webhook(request: Request) -> JSONResponse:
    # Stop reading once the limit is passed instead of buffering an unbounded body.
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            return JSONResponse({"error": "payload too large"}, status_code=413)
    # store.save() may block (DB/queue), so run the core off the event loop. Answer within 5 s.
    status, payload = await run_in_threadpool(
        handle_webhook,
        bytes(body),
        dict(request.headers),
        store,
        _signing_keys(),
        max_body_bytes=MAX_BODY_BYTES,
    )
    return JSONResponse(payload, status_code=status)
````
