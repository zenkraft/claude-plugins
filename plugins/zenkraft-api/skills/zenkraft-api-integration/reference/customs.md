# International shipments and customs

API fields, not legal advice. A shipment is international when sender and recipient countries differ; some lanes inside
a customs union or to territories need customs data too. Follow meta and carrier errors.

- Send `shipment.customs_items[]`, one per product line: `description` (specific, not "goods" or "gift"), `quantity`,
  `value` (in the shipment `currency`; check meta for per unit or line total), `weight` (in `weight_units`).
- Everything else comes from the carrier's `customs` meta, placed by `node`: `customs_item` fields on each item (HS
  code, origin country), `shipment` fields on the shipment (terms of trade, reason for export, importer type).
  `dependency` rules can require more, e.g. "sold to" details for a third-party importer.
- Names and slugs differ per carrier. Read them from meta, never from memory. Where a `collection` exists, send its slug.
- Tax identifiers (EORI, VAT) go on `sender` / `recipient` if the carrier's `address_fields` list them. Who pays duties
  is in `billing_fields` or `customs`.
- Item weights shouldn't exceed package weights, and item values should add up to the declared value.
- Invoices come back in `shipping_documents`; store them with the label. Paperless trade is carrier-dependent: upload
  with `PATCH /ship`, then reference the ids in `shipment.documents[].id` (`endpoints.md`).
- **Never invent** HS codes, origin countries, values, tax IDs or declarations to pass validation. Say which field is
  missing and where it comes from. For thresholds, licences and prohibited goods, point to the carrier or a broker.
