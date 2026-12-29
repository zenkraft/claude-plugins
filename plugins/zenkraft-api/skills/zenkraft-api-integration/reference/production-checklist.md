# Production checklist

**Configuration**
- [ ] Host matches the account's region; key comes from a secret store and never reaches logs, errors or clients.
- [ ] `test` is sent on every request from one setting; live mode is an explicit change callers can't override.
- [ ] Shipping account IDs were checked with `GET /shippingaccount`.

**Data**
- [ ] Services, packaging, references, labels and required fields come from meta, cached with a TTL.
- [ ] Test shipments only for carriers with `has_test_server`, or after asking support.
- [ ] Real customs data; addresses with ISO countries, state codes and no silent truncation.

**Shipping** (`retries.md`)
- [ ] Unique reference per `/ship` call across tenants, accounts and test/live.
- [ ] Operation record written before the call; unique constraint and atomic claim against concurrent workers.
- [ ] `/ship` timeout above 150 s, plus an overall deadline.
- [ ] Unknown outcomes are reconciled, never resubmitted blindly, and reach a person if unresolved.
- [ ] Labels and documents stored at once, with access control and retention.

**Errors**
- [ ] Classified by `error.code`; non-JSON and 3xx are invalid responses.
- [ ] Only reads, quotes and repeatable writes retry, bounded, with jitter. Throttling slows the account down.
- [ ] `X-Request-ID`, or the time for a 504, is logged with every failure. `debug` is off.

**Webhooks**
- [ ] Verified over the raw body; malformed headers give 401. Persisted before 200, within 5 s.
- [ ] Deduplicated; status from parsed timestamps; key rotation accepts both keys.

**Recommended**
- [ ] Alerts on error rate, unknown outcomes, signature failures and webhook silence.
- [ ] Daily reconciliation against `GET /shipments`.
- [ ] Offline tests per error category, a test-mode run per carrier, gradual rollout with a stop switch.
