# December 27, 2026 | PASS WITH LIMITATIONS

Reviewed 8a6f3e4 (commit credits Claude Opus 5.6) against eb94e90. GPT-6.3 Astra, medium, was dispatched for the parser and its adversarial tests. The integration audit covered reviewer identity, conflicting revisions, financial semantics and the rebuilt UI. No independent live capture.

## Changes and evidence

- Migration 0012 makes enrollment mandatory for new production mapping and fund-code decisions. Existing decisions remain in place. Check unauthenticated_reviews and re-review legacy approvals before relying on totals. Use individual authenticated PostgreSQL logins.
- Python conflict resolution rejects omitted or stale revision lists. The CLI already required the comparison.
- Hold scaled, malformed and ambiguous dollar amounts and unrecognized or partial availability periods. A held paragraph supplies no dollar value. A shared account never allocates its appropriation to a particular recipient.
- PostgreSQL 16.16, pandas 2.2.3, unittest discovery. Baseline 175 passed. Five methods failed against the prior implementation in targeted regression checks. Final 180 passed with no skips. Upgrade from 0011 reconciled, repeat migration applied nothing. Fresh synthetic seed inserted 603, revised 4, left 123 unchanged and reconciled.
- TypeScript build matched the submitted bundle. Chromium passed synthetic API and offline smoke checks including mobile layout. The standalone preview omits database-only reporting.

## Next handoff

1. Privately verify one enacted paragraph against the official account crosswalk with page-level evidence and a wrong-account negative control. A permitted host alone cannot establish the relationship. Keep real data out of Git.
2. Quarantine legacy unenrolled approvals from production reports until re-reviewed. Test upgrade and restoration. Compare Form 3X line 16 to a filed document before relying on API agreement.
3. Benchmark metadata latency on the same large synthetic fixture. No independent performance result here. Amendments, rescissions and transfers remain unresolved.

## Sunday exercise

In fiscaliq/appropriations.py the guard includes `matched != main.count("$")`. Counting dollar signs catches cases where the parser understands only part of the text. In tests/test_dec27_parser.py, compare `self.parse("$5 and $ 10")` to `self.parse("$1,234.50")`. Expect the first amount to be None and the second to be "1234.50". Missing evidence and a measured zero mean different things.
