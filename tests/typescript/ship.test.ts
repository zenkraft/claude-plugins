import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  ApiError,
  ConfigurationError,
  InvalidResponseError,
  TransportError,
} from "../../plugins/zenkraft-api/skills/zenkraft-api-integration/templates/typescript/zenkraftClient.ts";
import { SHIP_OK, apiError, installFetch, json, makeClient, shipmentItem, text } from "./helpers.ts";

const SHIPMENT = { shipping_account: "acc-1", service: "ups_ground", packages: [{ weight: 1 }] };
const OPTS = { reference: "ORD-1", referenceType: "reference_1" } as const;
const list = (...items: unknown[]) => json({ shipments: items });
const details = (id: string, account: string | number) =>
  json({ ...shipmentItem("ORD-1", { id }), shipping_account_id: account, checkpoints: [] });

describe("findShipmentsByReference", () => {
  it("keeps exact matches only (the API search is a substring match)", async () => {
    const http = installFetch({
      "GET /shipments": [
        list(shipmentItem("ORD-10"), shipmentItem("XORD-1"), shipmentItem(null), shipmentItem("ORD-1")),
      ],
    });
    const result = await makeClient().client.findShipmentsByReference("ORD-1");
    assert.equal(result.status, "found");
    assert.equal(result.shipment?.reference_number, "ORD-1");
    const params = http.calls[0]?.url.searchParams;
    assert.equal(params?.get("tracking_number"), "ORD-1");
    assert.equal(params?.get("type"), "outbound");
    assert.equal(params?.get("page_size"), "100");
  });

  it("separates return and outbound shipments", async () => {
    const http = installFetch({ "GET /shipments": [list(shipmentItem("ORD-1", { is_return: false }))] });
    const result = await makeClient().client.findShipmentsByReference("ORD-1", { shipmentType: "return" });
    assert.equal(result.status, "not_found");
    assert.equal(http.calls[0]?.url.searchParams.get("type"), "return");
  });

  it("filters by carrier and reads further pages", async () => {
    const page1 = Array.from({ length: 100 }, (_, i) => shipmentItem(`ORD-1${i}`));
    installFetch({
      "GET /shipments": [list(...page1), list(shipmentItem("ORD-1", { carrier: "fedex" }), shipmentItem("ORD-1"))],
    });
    const result = await makeClient().client.findShipmentsByReference("ORD-1", { carrier: "ups_rest" });
    assert.equal(result.status, "found");
    assert.equal(result.pagesRead, 2);
  });

  it("reports incomplete when max pages are exhausted", async () => {
    const full = Array.from({ length: 100 }, (_, i) => shipmentItem(`ORD-1${i}`));
    installFetch({ "GET /shipments": [list(...full)] });
    const result = await makeClient().client.findShipmentsByReference("ORD-1", { maxPages: 2 });
    assert.equal(result.status, "incomplete");
  });

  it("reports failed with the error on an invalid list response", async () => {
    installFetch({ "GET /shipments": [json({ shipments: [{ id: 1 }] })] });
    const result = await makeClient().client.findShipmentsByReference("ORD-1");
    assert.equal(result.status, "failed");
    assert.ok(result.error instanceof InvalidResponseError);
  });
});

describe("ship", () => {
  it("creates a shipment after a clean lookup", async () => {
    const http = installFetch({ "GET /shipments": [list()], "POST /ship": [json(SHIP_OK)] });
    const result = await makeClient().client.ship(
      { ...SHIPMENT, references: [{ type: "reference_2", value: "X" }] },
      OPTS,
    );
    assert.equal(result.status, "created");
    assert.equal(result.attempts, 1);
    assert.equal(result.labelsAvailable, true);
    assert.equal(result.response?.shipment.id, "ship-1");
    const body = http.calls.find((c) => c.method === "POST")?.body as { shipment: Record<string, unknown> };
    assert.equal(body.shipment["test"], true);
    assert.deepEqual(body.shipment["references"], [
      { type: "reference_1", value: "ORD-1" },
      { type: "reference_2", value: "X" },
    ]);
  });

  it("recovers an existing shipment before creating (no POST)", async () => {
    const http = installFetch({
      "GET /shipments": [list(shipmentItem("ORD-1"))],
      "GET /shipments/id-ORD-1": [details("id-ORD-1", "acc-1")],
    });
    const result = await makeClient().client.ship(SHIPMENT, OPTS);
    assert.equal(result.status, "recovered");
    assert.equal(result.labelsAvailable, false);
    assert.equal(result.shipment?.id, "id-ORD-1");
    assert.equal(http.count("POST /ship"), 0);
  });

  it("filters candidates by shipping account via shipment details", async () => {
    installFetch({
      "GET /shipments": [list(shipmentItem("ORD-1", { id: "s1" }), shipmentItem("ORD-1", { id: "s2" }))],
      "GET /shipments/s1": [details("s1", "acc-2")],
      "GET /shipments/s2": [details("s2", "acc-1")],
    });
    const result = await makeClient().client.ship(SHIPMENT, OPTS);
    assert.equal(result.status, "recovered");
    assert.equal(result.shipment?.id, "s2");
  });

  it("compares shipping account ids as strings (integer in details)", async () => {
    installFetch({
      "GET /shipments": [list(shipmentItem("ORD-1", { id: "s1" }))],
      "GET /shipments/s1": [details("s1", 42)],
    });
    const result = await makeClient().client.ship({ ...SHIPMENT, shipping_account: "42" }, OPTS);
    assert.equal(result.status, "recovered");
  });

  it("finds the shipment after a timeout", async () => {
    const http = installFetch({
      "GET /shipments": [list(), list(shipmentItem("ORD-1"))],
      "GET /shipments/id-ORD-1": [details("id-ORD-1", "acc-1")],
      "POST /ship": [new TypeError("socket hang up")],
    });
    const { client, time } = makeClient();
    const result = await client.ship(SHIPMENT, OPTS);
    assert.equal(result.status, "recovered");
    assert.equal(result.attempts, 1);
    assert.ok(result.lastError instanceof TransportError);
    assert.equal(http.count("POST /ship"), 1);
    assert.deepEqual(time.sleeps, [2000]);
  });

  it("recovers when the shipment shows up only on a later reconcile", async () => {
    const http = installFetch({
      "GET /shipments": [list(), list(), list(), list(shipmentItem("ORD-1"))],
      "GET /shipments/id-ORD-1": [details("id-ORD-1", "acc-1")],
      "POST /ship": [apiError("request_timeout", "timeout", 504, {})],
    });
    const { client, time } = makeClient();
    const result = await client.ship(SHIPMENT, OPTS);
    assert.equal(result.status, "recovered");
    assert.deepEqual(time.sleeps, [2000, 5000, 15000]);
    assert.equal(http.count("POST /ship"), 1);
  });

  it("returns requires_reconciliation for multiple exact matches", async () => {
    installFetch({
      "GET /shipments": [list(), list(shipmentItem("ORD-1", { id: "a" }), shipmentItem("ORD-1", { id: "b" }))],
      "GET /shipments/a": [details("a", "acc-1")],
      "GET /shipments/b": [details("b", "acc-1")],
      "POST /ship": [text("<html>502</html>", 502)],
    });
    const result = await makeClient().client.ship(SHIPMENT, OPTS);
    assert.equal(result.status, "requires_reconciliation");
    assert.equal(result.matches.length, 2);
  });

  it("returns unknown_outcome without posting when the pre-lookup is incomplete or fails", async () => {
    const full = Array.from({ length: 100 }, (_, i) => shipmentItem(`ORD-1${i}`));
    let http = installFetch({ "GET /shipments": [list(...full)], "POST /ship": [json(SHIP_OK)] });
    let result = await makeClient().client.ship(SHIPMENT, { ...OPTS, policy: { lookupMaxPages: 1 } });
    assert.equal(result.status, "unknown_outcome");
    assert.equal(http.count("POST /ship"), 0);

    http = installFetch({ "GET /shipments": [text("<html>404</html>", 404)], "POST /ship": [json(SHIP_OK)] });
    result = await makeClient().client.ship(SHIPMENT, OPTS);
    assert.equal(result.status, "unknown_outcome");
    assert.ok(result.lastError instanceof InvalidResponseError);
    assert.equal(http.count("POST /ship"), 0);
  });

  it("does not resubmit after an incomplete reconcile lookup, even when opted in", async () => {
    const full = Array.from({ length: 100 }, (_, i) => shipmentItem(`ORD-1${i}`));
    const http = installFetch({ "GET /shipments": [list(...full)], "POST /ship": [text("", 502)] });
    const result = await makeClient().client.ship(SHIPMENT, {
      ...OPTS,
      policy: { lookupBeforeCreate: false, lookupMaxPages: 1, resubmitIfNotFound: true },
    });
    assert.equal(result.status, "unknown_outcome");
    assert.equal(http.count("POST /ship"), 1);
  });

  it("returns unknown_outcome when reconcile lookups fail", async () => {
    const http = installFetch({
      "GET /shipments": [list(), text("<html>404</html>", 404)],
      "POST /ship": [new TypeError("reset")],
    });
    const result = await makeClient().client.ship(SHIPMENT, { ...OPTS, policy: { resubmitIfNotFound: true } });
    assert.equal(result.status, "unknown_outcome");
    assert.equal(http.count("POST /ship"), 1);
  });

  it("never resubmits by default", async () => {
    const http = installFetch({ "GET /shipments": [list()], "POST /ship": [apiError("carrier_timeout")] });
    const { client, time } = makeClient();
    const result = await client.ship(SHIPMENT, OPTS);
    assert.equal(result.status, "unknown_outcome");
    assert.equal(result.attempts, 1);
    assert.ok(result.lastError instanceof ApiError);
    assert.equal(http.count("POST /ship"), 1);
    assert.deepEqual(time.sleeps, [2000, 5000, 15000, 30000]);
  });

  it("respects the reconcile deadline", async () => {
    installFetch({ "GET /shipments": [list()], "POST /ship": [new TypeError("reset")] });
    const { client, time } = makeClient();
    await client.ship(SHIPMENT, { ...OPTS, policy: { reconcileDeadlineMs: 10_000 } });
    assert.deepEqual(time.sleeps, [2000, 5000]);
  });

  it("resubmits (opt-in) only after a complete not_found", async () => {
    const http = installFetch({ "GET /shipments": [list()], "POST /ship": [new TypeError("reset"), json(SHIP_OK)] });
    const result = await makeClient().client.ship(SHIPMENT, { ...OPTS, policy: { resubmitIfNotFound: true } });
    assert.equal(result.status, "created");
    assert.equal(result.attempts, 2);
    assert.equal(http.count("POST /ship"), 2);
  });

  it("treats a malformed success response as unknown and reconciles", async () => {
    installFetch({
      "GET /shipments": [list(), list(shipmentItem("ORD-1"))],
      "GET /shipments/id-ORD-1": [details("id-ORD-1", "acc-1")],
      "POST /ship": [json({ shipment: { id: "x" } })],
    });
    const result = await makeClient().client.ship(SHIPMENT, OPTS);
    assert.equal(result.status, "recovered");
    assert.equal(result.labelsAvailable, false);
    assert.ok(result.lastError instanceof InvalidResponseError);
  });

  it("throws ApiError for a definite request error without reconciling", async () => {
    const http = installFetch({
      "GET /shipments": [list()],
      "POST /ship": [apiError("schema_field_required", "service")],
    });
    await assert.rejects(makeClient().client.ship(SHIPMENT, OPTS), ApiError);
    assert.equal(http.count("GET /shipments"), 1);
  });

  it("validates inputs before sending", async () => {
    const http = installFetch({});
    const { client } = makeClient();
    await assert.rejects(client.ship(SHIPMENT, { reference: " ", referenceType: "reference_1" }), ConfigurationError);
    await assert.rejects(client.ship(SHIPMENT, { reference: "R", referenceType: "" }), ConfigurationError);
    assert.equal(http.calls.length, 0);
  });

  it("returns unknown_outcome when the caller aborts during reconciliation", async () => {
    installFetch({ "GET /shipments": [list()], "POST /ship": [new TypeError("reset")] });
    const controller = new AbortController();
    const { client } = makeClient({
      sleep: async (_ms, signal) => {
        controller.abort();
        if (signal?.aborted) throw signal.reason;
      },
    });
    const result = await client.ship(SHIPMENT, { ...OPTS, signal: controller.signal });
    assert.equal(result.status, "unknown_outcome");
    assert.ok(result.lastError instanceof TransportError);
  });
});

describe("shipBatch", () => {
  const items = ["B-1", "B-2", "B-3"].map((reference) => ({
    shipment: { ...SHIPMENT },
    reference,
    referenceType: "reference_1",
  }));

  it("handles mixed results and reconciles only the carrier_timeout item", async () => {
    const http = installFetch({
      "POST /ship": [
        json([
          SHIP_OK,
          { error: { code: "carrier_exception", message: "Invalid postcode", detail: "" } },
          {
            error: {
              code: "carrier_timeout",
              message: "The carrier did not respond in time for this shipment request.",
              detail: "",
            },
          },
        ]),
      ],
      "GET /shipments": [list(shipmentItem("B-3"))],
      "GET /shipments/id-B-3": [details("id-B-3", "acc-1")],
    });
    const results = await makeClient().client.shipBatch(items);
    assert.deepEqual(
      results.map((r) => r.status),
      ["created", "failed", "recovered"],
    );
    assert.equal(results[1]?.error?.code, "carrier_exception");
    assert.equal(results[2]?.labelsAvailable, false);
    const lookups = http.calls.filter((c) => c.url.pathname === "/shipments");
    assert.ok(lookups.length > 0 && lookups.every((c) => c.url.searchParams.get("tracking_number") === "B-3"));
    assert.equal(http.count("POST /ship"), 1);
    const body = http.calls[0]?.body as { shipment: { test: boolean } }[];
    assert.ok(Array.isArray(body) && body.length === 3 && body.every((b) => b.shipment.test === true));
  });

  it("reconciles every item when the response is lost, and never resubmits", async () => {
    const http = installFetch({
      "POST /ship": [new TypeError("socket hang up")],
      "GET /shipments": [
        (call) => (call.url.searchParams.get("tracking_number") === "B-1" ? list(shipmentItem("B-1"))() : list()()),
      ],
      "GET /shipments/id-B-1": [details("id-B-1", "acc-1")],
    });
    const results = await makeClient().client.shipBatch(items);
    assert.deepEqual(
      results.map((r) => r.status),
      ["recovered", "unknown_outcome", "unknown_outcome"],
    );
    assert.equal(http.count("POST /ship"), 1);
  });

  it("treats a length mismatch as unknown for every item", async () => {
    const http = installFetch({ "POST /ship": [json([SHIP_OK])], "GET /shipments": [list()] });
    const results = await makeClient().client.shipBatch(items);
    assert.ok(results.every((r) => r.status === "unknown_outcome" && r.lastError instanceof InvalidResponseError));
    assert.equal(http.count("POST /ship"), 1);
  });

  it("requires at least two items and unique references", async () => {
    const { client } = makeClient();
    await assert.rejects(client.shipBatch(items.slice(0, 1)), ConfigurationError);
    await assert.rejects(client.shipBatch([items[0]!, items[0]!]), ConfigurationError);
  });
});
