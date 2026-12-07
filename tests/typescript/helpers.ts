import { mock } from "node:test";
import {
  ZenkraftClient,
  type ZenkraftClientOptions,
} from "../../plugins/zenkraft-api/skills/zenkraft-api-integration/templates/typescript/zenkraftClient.ts";

export const API_KEY = "zk_live_SUPER_SECRET_KEY_0123456789";

export interface Call {
  method: string;
  url: URL;
  headers: Headers;
  body: unknown;
  signal: AbortSignal | null;
}

/** A reply is a Response factory, an Error to throw (transport failure), or a function of the call. */
export type Reply = (() => Response) | Error | ((call: Call) => Response | Promise<Response>);

export function json(body: unknown, status = 200, headers: Record<string, string> = { "x-request-id": "req-1" }) {
  return (): Response =>
    new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

export function apiError(code: string | null, message = "boom", status = 400, headers?: Record<string, string>) {
  return json({ error: { code, message, detail: "carrier said: secret detail" } }, status, headers);
}

export function text(body: string, status = 200, headers: Record<string, string> = { "x-request-id": "req-1" }) {
  return (): Response => new Response(body, { status, headers });
}

/**
 * Install a mock globalThis.fetch that routes "METHOD /path" to a queue of replies.
 * The last reply of a queue repeats. Unknown routes fail the test.
 */
export function installFetch(routes: Record<string, Reply[]>) {
  const calls: Call[] = [];
  const queues = new Map(Object.entries(routes).map(([k, v]) => [k, [...v]]));
  const impl = async (input: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const url = new URL(input instanceof Request ? input.url : String(input));
    const method = (init?.method ?? "GET").toUpperCase();
    const rawBody = init?.body;
    const call: Call = {
      method,
      url,
      headers: new Headers(init?.headers),
      body: typeof rawBody === "string" ? JSON.parse(rawBody) : undefined,
      signal: init?.signal ?? null,
    };
    calls.push(call);
    const key = `${method} ${url.pathname}`;
    const queue = queues.get(key);
    if (!queue || queue.length === 0) throw new Error(`unexpected request ${key}`);
    const reply = (queue.length > 1 ? queue.shift() : queue[0]) as Reply;
    if (reply instanceof Error) throw reply;
    return reply.length === 0 ? (reply as () => Response)() : (reply as (c: Call) => Response)(call);
  };
  mock.method(globalThis, "fetch", impl);
  return {
    calls,
    count: (key: string) => calls.filter((c) => `${c.method} ${c.url.pathname}` === key).length,
  };
}

export interface FakeTime {
  now: number;
  sleeps: number[];
}

export function makeClient(options: Partial<ZenkraftClientOptions> = {}): { client: ZenkraftClient; time: FakeTime } {
  const time: FakeTime = { now: 0, sleeps: [] };
  const client = new ZenkraftClient({
    apiKey: API_KEY,
    clock: () => time.now,
    sleep: async (ms, signal) => {
      if (signal?.aborted) throw signal.reason;
      time.sleeps.push(ms);
      time.now += ms;
    },
    random: () => 0.5,
    ...options,
  });
  return { client, time };
}

export function shipmentItem(reference: string | null, overrides: Record<string, unknown> = {}) {
  return {
    id: `id-${reference}`,
    tracking_number: `1Z${reference}`,
    carrier: "ups_rest",
    created: "2026-12-07 10:00:00",
    status: "CREATED",
    reference_number: reference,
    is_return: false,
    ...overrides,
  };
}

export const SHIP_OK = {
  shipment: {
    id: "ship-1",
    tracking_number: "1Z999",
    packages: [{ tracking_number: "1Z999", label: "JVBERi0=" }],
  },
};
