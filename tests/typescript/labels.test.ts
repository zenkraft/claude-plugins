import assert from "node:assert/strict";
import { mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";
import {
  ConfigurationError,
  InvalidResponseError,
  downloadLabel,
  saveLabel,
} from "../../plugins/zenkraft-api/skills/zenkraft-api-integration/templates/typescript/zenkraftClient.ts";
import { API_KEY, installFetch, makeClient } from "./helpers.ts";

const PDF = Buffer.from("%PDF-1.4 label");
const B64 = PDF.toString("base64");
const tempDir = () => mkdtemp(join(tmpdir(), "zk-labels-"));

describe("saveLabel", () => {
  it("decodes valid base64 and writes the file", async () => {
    const dir = await tempDir();
    const path = await saveLabel(B64, dir, "ORD-1_pkg.1", "pdf");
    assert.equal(path, join(dir, "ORD-1_pkg.1.pdf"));
    assert.deepEqual(await readFile(path), PDF);
    const zpl = await saveLabel({ label: Buffer.from("^XA^XZ").toString("base64") }, dir, "zpl-label", "ZPLII");
    assert.ok(zpl.endsWith(".zpl"));
  });

  it("rejects invalid base64", async () => {
    const dir = await tempDir();
    for (const bad of ["not base64!", "abc", "YWJj\nZGVm", "====", B64.slice(1)]) {
      await assert.rejects(saveLabel(bad, dir, "x", "PDF"), InvalidResponseError, bad);
    }
  });

  it("rejects a missing label and refuses URLs", async () => {
    const dir = await tempDir();
    await assert.rejects(saveLabel({}, dir, "x", "PDF"), InvalidResponseError);
    await assert.rejects(saveLabel("", dir, "x", "PDF"), InvalidResponseError);
    await assert.rejects(saveLabel("https://api.zenkraft.com/label/a.pdf", dir, "x", "PDF"), ConfigurationError);
  });

  it("rejects an unsupported label type", async () => {
    await assert.rejects(saveLabel(B64, await tempDir(), "x", "TIFF"), ConfigurationError);
  });

  it("rejects unsafe filenames and path traversal", async () => {
    const dir = await tempDir();
    for (const stem of ["../evil", "a/b", "..", "", "x".repeat(101), "a\\b", "ok..pdf", "nul\0"]) {
      await assert.rejects(saveLabel(B64, dir, stem, "PDF"), ConfigurationError, JSON.stringify(stem));
    }
  });

  it("never overwrites an existing file", async () => {
    const dir = await tempDir();
    await writeFile(join(dir, "taken.pdf"), "original");
    await assert.rejects(saveLabel(B64, dir, "taken", "PDF"), { code: "EEXIST" });
    assert.equal(await readFile(join(dir, "taken.pdf"), "utf8"), "original");
  });
});

describe("downloadLabel", () => {
  const URL_OK = "https://api.zenkraft.com/label/abc.pdf";

  it("downloads from the API host without sending zkkey", async () => {
    const http = installFetch({ "GET /label/abc.pdf": [() => new Response(PDF)] });
    const bytes = await makeClient().client.downloadLabel(URL_OK);
    assert.deepEqual(bytes, PDF);
    const call = http.calls[0]!;
    assert.equal(call.headers.get("zkkey"), null);
    assert.ok(![...call.headers.values()].some((v) => v.includes(API_KEY)));
  });

  it("rejects non-https and other hosts", async () => {
    const http = installFetch({});
    const { client } = makeClient();
    await assert.rejects(client.downloadLabel("http://api.zenkraft.com/label/a.pdf"), ConfigurationError);
    await assert.rejects(client.downloadLabel("https://api.eu.zenkraft.com/label/a.pdf"), ConfigurationError);
    await assert.rejects(client.downloadLabel("https://evil.example/label/a.pdf"), ConfigurationError);
    await assert.rejects(client.downloadLabel("https://api.zenkraft.com.evil.example/a.pdf"), ConfigurationError);
    await assert.rejects(client.downloadLabel("https://user:pw@api.zenkraft.com/a.pdf"), ConfigurationError);
    await assert.rejects(client.downloadLabel("not a url"), ConfigurationError);
    assert.equal(http.calls.length, 0);
  });

  it("refuses redirects", async () => {
    installFetch({
      "GET /label/abc.pdf": [() => new Response(null, { status: 302, headers: { location: "https://evil.example" } })],
    });
    await assert.rejects(makeClient().client.downloadLabel(URL_OK), InvalidResponseError);
  });

  it("aborts oversize labels (declared and streamed)", async () => {
    installFetch({ "GET /label/abc.pdf": [() => new Response(PDF, { headers: { "content-length": "999999" } })] });
    await assert.rejects(makeClient().client.downloadLabel(URL_OK, { maxBytes: 100 }), InvalidResponseError);

    let pulled = 0;
    let cancelled = false;
    const endless = () =>
      new Response(
        new ReadableStream<Uint8Array>({
          pull(controller) {
            pulled++;
            controller.enqueue(new Uint8Array(64));
          },
          cancel() {
            cancelled = true;
          },
        }),
      );
    installFetch({ "GET /label/abc.pdf": [endless] });
    await assert.rejects(makeClient().client.downloadLabel(URL_OK, { maxBytes: 1000 }), InvalidResponseError);
    assert.ok(cancelled, "stream cancelled");
    assert.ok(pulled < 100, `stopped reading after ${pulled} chunks`);
  });

  it("standalone function uses an explicit allowlist", async () => {
    installFetch({ "GET /l.pdf": [() => new Response(PDF)] });
    assert.deepEqual(await downloadLabel("https://labels.example/l.pdf", { allowedHosts: ["labels.example"] }), PDF);
    await assert.rejects(downloadLabel("https://labels.example/l.pdf"), ConfigurationError);
  });
});
