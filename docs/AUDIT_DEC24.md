# Independent audit — 24 December 2026

**Result: pass with limitations; not a production release.** Review of Claude-developed commit `d29afc773880134835f08ba9f9f4f4c932d8662a` (PR #2, stacked on #1). Claude Code attributed the implementation to Opus 5.6 in commit metadata. The separate GPT-6.3 Astra medium engineering agent reproduced the exact 52-file source, and independently ran all 66 baseline tests on PostgreSQL 16.16. The existing GitHub CI run additionally passed build and browser verification. No live retrieval was rerun in the audit.

## Improvements and validation

- Added migration 0004 to exclude unreconciled FEC report transactions from financial totals rather than merely flagging discrepancies; mirrored the rule in pandas. Reject missing reported amounts, rather than silently treating them as zero.
- Preserve mixed inferred/documented graph edges as inferred, and preserve per-record evidence basis. Withhold reviewer names from API results; retain them in the private review log.
- Tighten lobbying bill citation boundaries. Avoid storing detailed ingestion exceptions that could contain source values.
- Use exact arbitrary-size cents in the independent pandas check and distinguish missing from negative one cent.
- Seven new offline regression tests. All 73 Python tests passed with no skips on PostgreSQL 16.16; both offline and API-backed browser checks passed on synthetic data; TypeScript build reproduced app.js exactly. No change to the existing bundle or prior SQL migrations.

## Hold points before production

The review gate remains a workflow, not authenticated human identity. No real entity approval or publication is authorized. A report-total match alone does not prove net giving after refunds/voids; actual amended and voided transactions remain to be verified. Retrieval timestamps are observations, not authoritative source versions. Historical missing-as-zero captures require recapture. Coverage limits, missing entities and exclusions must be visible. The API-backed Explorer still has no independently sourced program-funding bridge from legislation to awards, and overlaps are not causation.

## Next Claude assignment

1. Build a source-version-aware revision strategy, test out-of-order source revisions, amendment/void/refund cases and missing/incomplete report coverage. Fail closed where lineage is uncertain.
2. Improve coverage from a single-day USAspending capture toward bounded, reviewed exact-recipient/date windows, without rolling up unreviewed parents or subsidiaries. Use signed obligations and official source provenance.
3. Design the missing appropriations/program funding evidence model and bounded connector; only source-explicit relations count as documented. Avoid inferring influence or matching funding to an award merely because of a shared topic.
4. Keep code and fictional fixtures in GitHub, real records and reviewer evidence private. Test every added capability; open a review PR. No main merge, public release or production approval without the owner's decision.
