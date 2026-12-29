# Labels and shipping documents

Labels arrive in the `/ship` response, one per package, in `shipment.packages[i].label`. Customs and other documents
are in `shipment.shipping_documents[]` (`description`, `document_type`, `document`). Returns-flow labels are in the
return's `shipment.label`. Proof of delivery arrives later in tracking checkpoints (`pod`).

## Formats

- `label_type` and `label_size` must match an entry in the carrier's `label_types` meta exactly. Names and case differ
  between carriers (`4X6` or `4x6`, `ZPL` or `ZPLII`). Common types: PDF, PNG, GIF, JPG, ZPL, EPL.
- For thermal printers ask for ZPL or EPL instead of converting a PDF. That is raw printer text: send it to the
  printer unchanged.
- `"combined_labels": true` asks for one merged file where the carrier supports it. Check that merging happened.

## URL or base64

- By default `label` and `document` are URLs on the API host. With `"include_base64_label": true` they are base64.
- Label URLs need **no authentication**: anyone with the link sees names and addresses. Treat them as secrets, never
  log or share them, and keep them out of client-side code.
- Files are kept for a limited time. Store them right after `/ship`, with access control and a retention limit.
- Decode base64 strictly and reject empty content. Build file names from your own IDs, never from response text, and
  never overwrite an existing label.

## Downloading label URLs

Download server-side, only over https and only from the Zenkraft API host you called. Don't follow redirects or send
the `zkkey` header. Set a timeout (30 s) and a size limit (10 MiB).

## Lost labels

There is no general way to get a label again: `GET /shipments` never returns labels and `GET /ship/{id}` does for only
a few carriers. Use the carrier's reprint tools or ask Zenkraft support with the shipment id and request ID. Cancelling
and shipping again is a deliberate decision, never an automatic fallback.
