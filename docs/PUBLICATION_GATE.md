# Publication and correction gate

The public repository is a source-code portfolio, not a published investigative dataset. A named case or hosted real-data dashboard requires explicit owner approval after the following checklist is complete. A successful import does not establish correctness or causation.

## Before publishing a named case

- [ ] Source coverage, cutoffs, retrieval dates, data versions and method are documented. Every reported aggregate can be reconciled to retained official identifiers and signed financial actions; revisions, refunds and deobligations are respected.
- [ ] An identified human reviewer approves each organization-to-source identifier and dated affiliation. Unresolved entities are excluded from totals. Parent/subsidiary and committee relationships are deduplicated.
- [ ] An independent reviewer reproduces sample aggregates and challenges proposed evidence links. Explicit records and analyst-inferred associations are labeled separately. Timing or issue overlap is not evidence of causal influence.
- [ ] Source usage, attribution, privacy, security and legal review (where appropriate) are complete. No individual donor details, credentials, private notes or sensitive operational details are released.
- [ ] Public disclosures describe covered years, exclusions, definitions, incomplete records and limitations. Synthetic fixtures are labeled at all entry points and cannot be mistaken for actual observations.
- [ ] A working correction/contact channel, ownership of review, versioned release notes and a correction process are available. The owner explicitly approves the public release.

## Correction protocol (proposed, not a live service)

1. Record the report with the disputed public record, exact published version, claimed error and supporting source. Do not publish the reporter's contact details.
2. Reproduce against the retained source version, verify current primary-source revisions, and document the decision and reviewer. Mark disputed material where warranted; suspend publication of demonstrably wrong or unreviewed findings.
3. Publish a dated correction identifying the affected claim, previous/calculated value when appropriate, corrected value, reason, and version. Recompute downstream aggregates and revalidate linked evidence. Retain audit history privately; disclose material changes publicly.
4. Close with a documented response; do not treat the absence of a complaint as validation.

## Development boundaries

Only source, synthetic test fixtures and non-sensitive documentation belong in the public development branches. Store reviewed real records and pending mappings separately in the private checkpoint. Do not put credentials, raw datasets or candidate names/IDs in code, commits, issue descriptions or PRs. Review public diffs for these items before submitting a PR. A PR is an engineering review, not authorization of real-data publication.
