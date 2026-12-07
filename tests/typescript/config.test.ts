import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { inspect } from "node:util";
import {
  ApiError,
  ConfigurationError,
  TestModeMismatchError,
  ZenkraftClient,
  redact,
} from "../../plugins/zenkraft-api/skills/zenkraft-api-integration/templates/typescript/zenkraftClient.ts";
import { API_KEY, apiError, installFetch, json, makeClient } from "./helpers.ts";

describe("configuration", () => {
  it("rejects a missing or empty key", () => {
    assert.throws(() => ZenkraftClient.fromEnv({}), ConfigurationError);
    assert.throws(() => ZenkraftClient.fromEnv({ ZENKRAFT_API_KEY: "   " }), ConfigurationError);
    assert.throws(() => new ZenkraftClient({ apiKey: "" }), ConfigurationError);
  });

  it("rejects an invalid region and normalises a valid one", () => {
    assert.throws(() => ZenkraftClient.fromEnv({ ZENKRAFT_API_KEY: "k", ZENKRAFT_REGION: "asia" }), ConfigurationError);
    const client = ZenkraftClient.fromEnv({ ZENKRAFT_API_KEY: "k", ZENKRAFT_REGION: " EU " });
    assert.equal(client.region, "eu");
    assert.equal(client.baseUrl, "https://api.eu.zenkraft.com");
  });

  it("defaults to test mode", () => {
    assert.equal(ZenkraftClient.fromEnv({ ZENKRAFT_API_KEY: "k" }).test, true);
    assert.equal(new ZenkraftClient({ apiKey: "k" }).test, true);
    assert.equal(ZenkraftClient.fromEnv({ ZENKRAFT_API_KEY: "k", ZENKRAFT_TEST: "1" }).test, true);
  });

  it("uses production only when explicitly asked", () => {
    assert.equal(ZenkraftClient.fromEnv({ ZENKRAFT_API_KEY: "k", ZENKRAFT_TEST: "false" }).test, false);
    assert.equal(ZenkraftClient.fromEnv({ ZENKRAFT_API_KEY: "k", ZENKRAFT_TEST: "0" }).test, false);
    assert.equal(new ZenkraftClient({ apiKey: "k", test: false }).test, false);
  });

  it("rejects an invalid ZENKRAFT_TEST value", () => {
    for (const value of ["yes", "no", "", "prod"]) {
      assert.throws(() => ZenkraftClient.fromEnv({ ZENKRAFT_API_KEY: "k", ZENKRAFT_TEST: value }), ConfigurationError);
    }
  });

  it("validates the retry config", () => {
    const bad = [
      { maxAttempts: 0 },
      { maxAttempts: 11 },
      { maxAttempts: 1.5 },
      { baseDelayMs: 0 },
      { baseDelayMs: 1000, maxDelayMs: 500 },
      { deadlineMs: 0 },
      { throttleBaseDelayMs: -1 },
    ];
    for (const retry of bad) assert.throws(() => new ZenkraftClient({ apiKey: "k", retry }), ConfigurationError);
    assert.doesNotThrow(() => new ZenkraftClient({ apiKey: "k", retry: { maxAttempts: 10 } }));
  });
});

describe("test-mode enforcement", () => {
  it("throws on a mismatching test flag and sends nothing", async () => {
    const http = installFetch({});
    const { client } = makeClient();
    await assert.rejects(client.rate({ shipping_account: "a", test: false }), TestModeMismatchError);
    await assert.rejects(client.request("POST", "/pickup", { json: { pickup: { test: false } } }), ConfigurationError);
    const prod = makeClient({ test: false }).client;
    await assert.rejects(
      prod.ship({ shipping_account: "a", test: true }, { reference: "R1", referenceType: "reference_1" }),
      TestModeMismatchError,
    );
    assert.equal(http.calls.length, 0);
  });

  it("accepts the same value and sets test on every supported body", async () => {
    const http = installFetch({
      "POST /rate": [json({ rates: [] })],
      "POST /track": [json({ tracking_stage: "DELIVERED" })],
    });
    const { client } = makeClient();
    await client.rate({ shipping_account: "a", test: true });
    await client.rate({ shipping_account: "a" });
    await client.track("a", "TEST100000005");
    for (const call of http.calls.filter((c) => c.url.pathname === "/rate")) {
      assert.deepEqual(call.body, { shipment: { shipping_account: "a", test: true } });
    }
    const track = http.calls.find((c) => c.url.pathname === "/track");
    assert.deepEqual(track?.body, {
      track: { shipping_account: "a", tracking_number: "TEST100000005", refresh: false, webhooks: false, test: true },
    });
  });
});

describe("API key redaction", () => {
  it("never exposes the key via JSON, inspect, String or errors", async () => {
    const seen: unknown[] = [];
    installFetch({ "GET /shippingaccount": [apiError("wrong_api_key", "Wrong zkkey")] });
    const { client } = makeClient({ onRequest: (i) => seen.push(i), onResponse: (i) => seen.push(i) });
    assert.ok(!JSON.stringify(client).includes(API_KEY));
    assert.ok(!inspect(client, { showHidden: true, depth: 5 }).includes(API_KEY));
    assert.ok(!String(client).includes(API_KEY));
    assert.ok(!Object.values(client).some((v) => String(v).includes(API_KEY)));
    const err = await client.listShippingAccounts().catch((e: unknown) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.category, "authentication");
    for (const rendered of [String(err), err.message, inspect(err), JSON.stringify(err), err.stack ?? ""]) {
      assert.ok(!rendered.includes(API_KEY));
    }
    assert.ok(!String(err).includes("secret detail"), "detail is not part of the message");
    assert.equal(seen.length, 2);
    assert.ok(!JSON.stringify(seen).includes(API_KEY));
    assert.deepEqual(Object.keys(seen[1] as object).sort(), [
      "attempt",
      "durationMs",
      "method",
      "path",
      "requestId",
      "status",
    ]);
  });

  it("sends the key only in the zkkey header", async () => {
    const http = installFetch({ "GET /shippingaccount": [json([])] });
    const { client } = makeClient();
    await client.listShippingAccounts();
    assert.equal(http.calls[0]?.headers.get("zkkey"), API_KEY);
    assert.ok(!http.calls[0]?.url.href.includes(API_KEY));
  });

  it("redact() masks sensitive keys deeply", () => {
    const out = redact({ zkkey: "x", nested: [{ Password: "p", account_number: "1", name: "ok" }], API_KEY: "y" });
    assert.deepEqual(out, {
      zkkey: "[REDACTED]",
      nested: [{ Password: "[REDACTED]", account_number: "[REDACTED]", name: "ok" }],
      API_KEY: "[REDACTED]",
    });
  });
});
