# Project charter and checkpoint 01

**Research question.** Which financial disclosures and legislative records can a reader connect through documented identifiers, and which relationships still need evidence?

The pilot covers US federal calendar years 2023–2025 across healthcare, technology, energy and defense. Defense work stays at aggregate financial oversight level. The interface uses eight fictional organizations. Target 20 reviewed organizations across the four sectors before adding 2026, with incomplete periods explicitly marked.

## Source and measurement plan

| Source | Measurement and review gate |
|---|---|
| [LDA](https://lda.gov/api/) | Deduplicate amendments by filing lineage. Separate in-house expenses from outside registrant revenue. Never assign an entire filing amount to a single topic. |
| [OpenFEC](https://api.open.fec.gov/developers/) | Include verified committee-to-committee PAC contributions only. Check transaction types, memo entries, amendments and refunds. Record dated evidence for affiliation. Exclude individual donor details. The PAC is the contributor. |
| [Congress.gov](https://api.congress.gov/) | Identify bills by Congress, chamber/type and number. Verify explicit references against original text. Distinguish introduced legislation from enacted law. |
| [USAspending](https://api.usaspending.gov/) | Resolve recipients using UEIs and reviewed organization mappings. Sum signed contract actions by action date including deobligations. Keep award ceilings, payments and fiscal-year program budget authority separate. |

Program funding requires an independently verified budget source. Inferred mappings must display their rationale, source and review confidence. Confidence expresses analyst judgment, not a calibrated probability. The design does not estimate causal influence.

## What passed

The initial build passed TypeScript checks, ten Python tests and a Chromium smoke test with keyboard-driven filtering and 375-pixel viewport checks. The schema and three reporting queries ran in embedded PostgreSQL via PGlite with synthetic test rows. Two contract actions of +200 and −45 produced 155. A filing with two topics remained 60. PAC giving remained 20. A standalone PostgreSQL deployment, production import and Windows host still need validation.

## Next milestones

1. Capture a small, reviewed sample of public organization-only records. Record original identifiers, versions, hashes, timestamps and credential-free links. Validate against one source at a time.
2. Test amendments, date cutoffs, subsidiaries, overlapping affiliations, partial coverage and source reconciliation in PostgreSQL. Document exclusions before selecting the 20 organizations.
3. Connect the interface to audited aggregates, enable source drill-down, and review every claimed link before publication. Expand to 2026 only after coverage checks.

**Weekly teaching exercise.** Predict how a two-topic filing and two contract transactions multiply rows in a raw join. Compare the result with independent sums in sql/queries.sql. Explain why committee contributions, lobbying expenses and contract obligations cannot be rolled up into a single measure of influence.
