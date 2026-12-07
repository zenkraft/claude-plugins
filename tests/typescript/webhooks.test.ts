import assert from "node:assert/strict";
import { createHash, createHmac } from "node:crypto";
import { describe, it } from "node:test";
import {
  checkpointKeys,
  handleWebhook,
  verifySignature,
  verifySignatureAny,
  type WebhookEvent,
} from "../../plugins/zenkraft-api/skills/zenkraft-api-integration/templates/typescript/zenkraftClient.ts";

const KEY = "zk_webhook_key";
const OLD_KEY = "zk_old_key";
const sign = (body: Buffer | string, key = KEY) => createHmac("sha256", key).update(body).digest("base64");

const TRACKING = {
  carrier: "ups_rest",
  tracking_number: "1Z999",
  reference_number: "ORD-1",
  tracking_stage: "OUT_FOR_DELIVERY",
  checkpoints: [
    {
      time: "2026-12-10T07:16:00.000-0400",
      tracking_stage: "OUT_FOR_DELIVERY",
      status_code: "OD",
      description: "On vehicle",
    },
    {
      time: "2026-12-09T22:13:00.000-0400",
      tracking_stage: "IN_TRANSIT",
      status_code: "AR",
      description: "At facility",
    },
  ],
};
const RETURN = {
  id: "ret-1",
  customer_id: "c",
  return_method: { id: "m" },
  return_lines: [],
  shipment: { id: "s", tracking_number: "1ZRET", status: "CREATED" },
};

function memoryStore(fail = false) {
  const events: WebhookEvent[] = [];
  return {
    events,
    save(event: WebhookEvent) {
      if (fail) throw new Error("db down");
      events.push(event);
    },
  };
}

function deliver(payload: unknown, opts: { key?: string; header?: string | null; raw?: Buffer } = {}) {
  const raw = opts.raw ?? Buffer.from(JSON.stringify(payload));
  const header = opts.header === undefined ? sign(raw, opts.key) : opts.header;
  const headers: Record<string, string> = { "X-Zenkraft-Webhook-Id": "wh-1" };
  if (header !== null) headers["X-Zenkraft-Hmac-SHA256"] = header;
  return { raw, headers };
}

describe("verifySignature", () => {
  const body = Buffer.from(JSON.stringify(TRACKING));
  it("accepts a valid signature", () => assert.equal(verifySignature(body, sign(body), KEY), true));
  it("rejects a missing signature", () => {
    assert.equal(verifySignature(body, undefined, KEY), false);
    assert.equal(verifySignature(body, null, KEY), false);
    assert.equal(verifySignature(body, "", KEY), false);
  });
  it("rejects an invalid signature", () => assert.equal(verifySignature(body, sign(body, "other"), KEY), false));
  it("rejects a malformed signature", () => {
    assert.equal(verifySignature(body, "not-base64!!", KEY), false);
    assert.equal(verifySignature(body, sign(body).slice(0, -2), KEY), false);
  });
  it("rejects non-ASCII headers without throwing", () => {
    const sig = sign(body);
    assert.equal(verifySignature(body, `${sig.slice(0, -1)}é`, KEY), false);
    assert.equal(verifySignature(body, "ü".repeat(sig.length), KEY), false);
  });
  it("rejects a modified body", () => {
    const sig = sign(body);
    const modified = Buffer.from(JSON.stringify({ ...TRACKING, tracking_stage: "DELIVERED" }));
    assert.equal(verifySignature(modified, sig, KEY), false);
    assert.equal(verifySignature(Buffer.from(JSON.stringify(JSON.parse(body.toString()), null, 1)), sig, KEY), false);
  });
  it("supports key rotation", () => {
    assert.equal(verifySignatureAny(body, sign(body, OLD_KEY), [KEY, OLD_KEY]), true);
    assert.equal(verifySignatureAny(body, sign(body, "third"), [KEY, OLD_KEY]), false);
  });
});

describe("handleWebhook", () => {
  it("stores a valid tracking event and returns 200", async () => {
    const store = memoryStore();
    const { raw, headers } = deliver(TRACKING);
    const res = await handleWebhook(raw, headers, store, [KEY], { now: () => new Date("2026-12-10T12:00:00Z") });
    assert.deepEqual(res, { status: 200, body: "ok" });
    assert.equal(store.events.length, 1);
    const event = store.events[0]!;
    assert.equal(event.kind, "tracking");
    assert.equal(event.webhookId, "wh-1");
    assert.equal(event.receivedAt, "2026-12-10T12:00:00.000Z");
    assert.equal(event.deliveryKey, createHash("sha256").update(raw).digest("hex"));
    assert.deepEqual(event.payload, TRACKING);
  });

  it("accepts a Headers object and lower-case header names", async () => {
    const { raw } = deliver(TRACKING);
    const res = await handleWebhook(raw, new Headers({ "x-zenkraft-hmac-sha256": sign(raw) }), memoryStore(), KEY);
    assert.equal(res.status, 200);
  });

  it("returns 401 for missing, invalid or modified signatures", async () => {
    const store = memoryStore();
    for (const d of [
      deliver(TRACKING, { header: null }),
      deliver(TRACKING, { key: "wrong" }),
      { raw: Buffer.from(JSON.stringify({ ...TRACKING, x: 1 })), headers: deliver(TRACKING).headers },
    ]) {
      assert.equal((await handleWebhook(d.raw, d.headers, store, [KEY])).status, 401);
    }
    assert.equal(store.events.length, 0);
  });

  it("accepts the old key during rotation", async () => {
    const { raw, headers } = deliver(TRACKING, { key: OLD_KEY });
    assert.equal((await handleWebhook(raw, headers, memoryStore(), [KEY, OLD_KEY])).status, 200);
  });

  it("returns 413 over the size limit before checking anything else", async () => {
    const store = memoryStore();
    const { raw, headers } = deliver({ ...TRACKING, pad: "x".repeat(2000) });
    const res = await handleWebhook(raw, headers, store, [KEY], { maxBodyBytes: 1000 });
    assert.equal(res.status, 413);
    assert.equal(store.events.length, 0);
  });

  it("returns 400 for invalid JSON or a non-object", async () => {
    for (const raw of [Buffer.from("{nope"), Buffer.from("[1,2]"), Buffer.from([0xff, 0xfe])]) {
      const { headers } = deliver(null, { raw });
      assert.equal((await handleWebhook(raw, headers, memoryStore(), [KEY])).status, 400);
    }
  });

  it("returns 500 when the store fails so Zenkraft retries", async () => {
    const { raw, headers } = deliver(TRACKING);
    const res = await handleWebhook(raw, headers, memoryStore(true), [KEY]);
    assert.deepEqual(res, { status: 500, body: "storage failed" });
  });

  it("gives the same delivery key for an exact redelivery", async () => {
    const store = memoryStore();
    const { raw, headers } = deliver(TRACKING);
    await handleWebhook(raw, headers, store, [KEY]);
    await handleWebhook(Buffer.from(raw), headers, store, [KEY]);
    assert.equal(store.events[0]?.deliveryKey, store.events[1]?.deliveryKey);
  });

  it("detects return events", async () => {
    const store = memoryStore();
    const { raw, headers } = deliver(RETURN);
    await handleWebhook(raw, headers, store, [KEY]);
    assert.equal(store.events[0]?.kind, "return");
  });

  it("rejects a missing API key configuration", async () => {
    const { raw, headers } = deliver(TRACKING);
    await assert.rejects(handleWebhook(raw, headers, memoryStore(), []));
  });
});

describe("checkpointKeys", () => {
  it("returns no keys without checkpoints", () => {
    assert.deepEqual(checkpointKeys({ carrier: "x", tracking_number: "1", tracking_stage: "CREATED" }), []);
    assert.deepEqual(checkpointKeys({ carrier: "x", tracking_number: "1", checkpoints: [] }), []);
  });

  it("returns one stable key per checkpoint", () => {
    const keys = checkpointKeys(TRACKING);
    assert.equal(keys.length, 2);
    assert.notEqual(keys[0], keys[1]);
    assert.deepEqual(checkpointKeys(structuredClone(TRACKING)), keys);
    const changed = structuredClone(TRACKING);
    changed.checkpoints[0]!.description = "Changed";
    assert.notEqual(checkpointKeys(changed)[0], keys[0]);
    assert.equal(checkpointKeys(changed)[1], keys[1]);
  });

  it("keys a return event by return id, shipment status and tracking number", () => {
    const keys = checkpointKeys(RETURN);
    assert.equal(keys.length, 1);
    assert.equal(keys[0], createHash("sha256").update("ret-1|CREATED|1ZRET").digest("hex"));
  });
});
