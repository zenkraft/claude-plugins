# Labels and shipping documents

## Contents
- Where labels and documents are
- Formats and sizes
- Base64 vs URL
- Multi-package and combined labels
- Storing and printing
- Downloading label URLs safely
- Recovering labels later

## Where labels and documents are

In the `/ship` response:

- `shipment.packages[i].label`: one label per package, plus `tracking_number` per package. The master tracking
  number is `shipment.tracking_number`.
- `shipment.shipping_documents[]`: customs and other documents (`description`, `document_type`, `document`).
- Return labels from the returns flow are on the return's `shipment.label`.
- Proof-of-delivery images arrive later as URLs in tracking checkpoints (`pod`), when the carrier provides them.

## Formats and sizes

- `label_type` (format) and `label_size` must be one of the carrier's `label_types` meta entries. Copy them
  exactly; case and naming differ between carriers (`4X6` vs `4x6`, `ZPL` vs `ZPLII`).
- Common formats: `PDF`, `PNG`, `GIF`, `JPG`, `ZPL`/`ZPLII`, `EPL`/`EPL2`. Others exist for some carriers; only use
  what the carrier lists.
- Ask for the format you print: `ZPL` or `EPL` for thermal printers, rather than converting a PDF yourself. If you
  need another size or orientation, check `label_types` first.
- ZPL/EPL are printer command text: send them to the printer raw, don't render them as images.

## Base64 vs URL

| Request | `label` and `document` contain |
|---|---|
| default | a URL to the stored file on the API host (`.../label/<file>`) |
| `"include_base64_label": true` | base64 file content |

- Label URLs work **without authentication**: anyone with the link can download the label (names, addresses).
  Treat them like secrets: don't log them, put them in client-side code, or share them in tickets.
- Stored labels and documents are kept for a limited time only. Download and store them right after `/ship`.
- With base64, decode strictly (reject invalid base64), check it isn't empty, and write the bytes with the file
  extension for the `label_type`.

## Multi-package and combined labels

- A multi-package shipment returns one label per package. Print all of them.
- `"combined_labels": true` asks for one merged file where the carrier supports it. Check the response: don't
  assume merging happened.

## Storing and printing

- Store labels where you store other personal data, with access control and a retention limit (e.g. delete after
  delivery plus your claims window). Don't keep them forever by default.
- File names: build them from your own IDs (e.g. `<shipment_id>-<package_index>.pdf`), never from response text;
  write with exclusive-create so a bug can't overwrite another label.
- The templates' `save_label` / `saveLabel` implement these checks.

## Downloading label URLs safely

When you use URLs (the default), download them server-side:

- Only `https`, and only the Zenkraft API host you called (`api.zenkraft.com` or `api.eu.zenkraft.com`). Reject
  anything else instead of fetching arbitrary URLs from a response (SSRF).
- Don't follow redirects. Don't send your `zkkey` header; label URLs don't need it.
- Set a timeout (e.g. 30 s) and a size limit (e.g. 10 MiB), and treat the content as untrusted data.
- The templates' `download_label` / `downloadLabel` implement this.

## Recovering labels later

- There's no general "get label again" endpoint. `GET /ship/{id}` returns labels for only a few carrier
  integrations; `GET /shipments` never does.
- If you lost the `/ship` response (timeout), the shipment may exist without you having its label
  (`retries.md`, recovered shipments). Options: the carrier's own reprint tools, or Zenkraft support with the
  shipment id and request ID.
- Cancelling and re-shipping to get a new label is a deliberate decision (cancellation can fail or cost money),
  never an automatic fallback.
