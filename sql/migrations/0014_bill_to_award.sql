-- From a bill cited in an organization's lobbying reports to money reported on its awards. Every step is a
-- relationship stated by a source or approved by a reviewer. Together they show that the records meet.
-- They do not show that lobbying led to an award, or that a report concerned the section that funded one.

-- One row per usable report and enacted law it cites. Reports cover a quarter, so a report for the quarter
-- in which the law was enacted cannot be placed before or after it.
CREATE VIEW law_citation AS
SELECT l.org_id, e.law_id, e.bill_id, l.filing_id, l.client_id, l.quarter_end, c.citation, c.congress_stated,
 CASE WHEN l.quarter_end < e.enacted_on THEN 'before'
  WHEN date_trunc('quarter', l.quarter_end)::date > e.enacted_on THEN 'after' ELSE 'same_quarter' END AS timing,
 l.evidence, e.evidence AS law_evidence
FROM lobbying l JOIN lda_bill_citation c ON c.filing_uuid = l.filing_id JOIN enacted_law e ON e.bill_id = c.bill_id
WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = e.evidence);

-- Every bill an organization's reports cite and what became of it, so the bills that lead nowhere stay visible.
CREATE VIEW organization_bill AS
WITH cited AS (
 SELECT l.org_id, c.bill_id, count(*) AS filings, count(*) FILTER (WHERE NOT c.congress_stated) AS inferred_filings
 FROM lobbying l JOIN lda_bill_citation c ON c.filing_uuid = l.filing_id GROUP BY 1, 2
)
SELECT c.*, g.title, e.law_id,
 CASE WHEN e.law_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = e.evidence) THEN 'enacted'
  WHEN e.law_id IS NOT NULL OR g.law_number IS NOT NULL THEN 'enactment_not_confirmed'
  WHEN g.bill_id IS NULL OR EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = g.evidence) THEN 'not_loaded'
  ELSE 'not_enacted' END AS outcome
FROM cited c LEFT JOIN legislation g USING (bill_id) LEFT JOIN enacted_law e USING (bill_id);

CREATE VIEW organization_cited_law AS
SELECT c.org_id, c.law_id, c.bill_id, e.title, e.enacted_on, count(*) AS filings,
 count(*) FILTER (WHERE c.timing = 'before') AS filings_before, count(*) FILTER (WHERE c.timing = 'same_quarter') AS filings_same_quarter,
 count(*) FILTER (WHERE c.timing = 'after') AS filings_after, count(*) FILTER (WHERE NOT c.congress_stated) AS inferred_filings,
 min(c.quarter_end) AS first_quarter_end, max(c.quarter_end) AS last_quarter_end
FROM law_citation c JOIN enacted_law e USING (law_id) GROUP BY 1, 2, 3, 4, 5;

-- All conditions in one view. Three of them read the standing of every funding line, which is now worked
-- out once. The earlier versions were stacked and each repeated it.
DROP VIEW quality_check, quality_check_v9, quality_check_v8, quality_check_v6, quality_check_v5;
CREATE VIEW quality_check AS
WITH law AS MATERIALIZED (SELECT fund_code, federal_account, status FROM law_funding_line)
SELECT 'unmapped_contract_actions' AS id, 'Contract actions without an approved recipient mapping' AS label,
 (SELECT count(*) FROM award_action a WHERE NOT EXISTS (SELECT 1 FROM contract_action c
   WHERE c.transaction_id = a.transaction_id)) AS records, 'excluded' AS effect
UNION ALL SELECT 'unmapped_filings', 'Lobbying reports without an approved client mapping',
 (SELECT count(*) FROM lda_effective e WHERE NOT ambiguous AND NOT EXISTS (SELECT 1 FROM lobbying l WHERE l.filing_id = e.filing_uuid)), 'excluded'
UNION ALL SELECT 'ambiguous_filings', 'Client quarters with several original reports and no amendment',
 (SELECT count(*) FROM lda_effective WHERE ambiguous), 'excluded'
UNION ALL SELECT 'unmapped_contributions', 'PAC contributions without an approved, dated affiliation',
 (SELECT count(*) FROM pac_giving g WHERE NOT EXISTS (SELECT 1 FROM affiliation a WHERE a.pac_id = g.pac_id
  AND g.paid_on >= a.valid_from AND (a.valid_to IS NULL OR g.paid_on <= a.valid_to))), 'excluded'
UNION ALL SELECT 'superseded_contributions', 'PAC transactions from superseded or unloaded reports',
 (SELECT count(*) FROM fec_disbursement d WHERE NOT memo AND NOT EXISTS (SELECT 1 FROM fec_report_status r
   WHERE r.committee_id = d.committee_id AND r.file_number = d.file_number AND r.is_current)), 'excluded'
UNION ALL SELECT 'unreconciled_reports', 'FEC reports whose itemized contributions differ from the reported total',
 (SELECT count(*) FROM fec_reconciliation WHERE difference <> 0), 'excluded'
UNION ALL SELECT 'renamed_entities', 'Approved entities whose source name changed after review',
 (SELECT count(*) FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id
  JOIN source_entity e ON e.scheme = m.scheme AND e.identifier = m.identifier
  WHERE coalesce(e.name, '') <> r.observed_name), 'flagged'
UNION ALL SELECT 'failed_runs', 'Ingestion runs that failed and were rolled back',
 (SELECT count(*) FROM ingest_run WHERE status = 'failed'), 'flagged'
UNION ALL SELECT 'overlapping_reports', 'Current FEC reports that cover the same days, so their lineage is unclear',
 (SELECT count(*) FROM fec_report_status WHERE overlapping), 'excluded'
UNION ALL SELECT 'contested_records', 'Records whose source gave two contents that cannot be ordered',
 (SELECT count(*) FROM contested_record), 'excluded'
UNION ALL SELECT 'withdrawn_actions', 'Contract actions missing from a later complete listing',
 (SELECT count(*) FROM withdrawn_action), 'excluded'
UNION ALL SELECT 'unreconciled_funding', 'Awards whose account funding lines differ from the stated total',
 (SELECT count(*) FROM award_funding_reconciliation WHERE difference <> 0), 'excluded'
UNION ALL SELECT 'refunds_unknown', 'Current FEC reports captured without a refund total',
 (SELECT count(*) FROM fec_report_status WHERE is_current AND refunds_reported IS NULL), 'flagged'
UNION ALL SELECT 'funding_recipient_mismatch', 'Awards with conflicting recipient identifiers on actions and account funding',
 (SELECT count(*) FROM funding_recipient_mismatch), 'excluded'
UNION ALL SELECT 'law_links_unreviewed', 'Law-to-account links behind approved awards that still need a review',
 (SELECT count(DISTINCT (fund_code, federal_account)) FROM law WHERE status IN ('awaiting_review','review_outdated','reviewer_not_authenticated')), 'excluded'
UNION ALL SELECT 'law_ambiguous', 'Award funding lines whose fund code names several laws',
 (SELECT count(*) FROM law WHERE status = 'ambiguous_law'), 'excluded'
UNION ALL SELECT 'law_unusable', 'Award funding lines whose law link conflicts with dates, totals or loaded records',
 (SELECT count(*) FROM law WHERE status IN ('code_not_loaded','code_mismatch','account_not_listed','law_not_verified','contested','outside_period')), 'excluded'
UNION ALL SELECT 'stale_account_years', 'Account totals the source has since stopped reporting',
 (SELECT count(*) FROM stale_account_year), 'excluded'
UNION ALL SELECT 'settled_conflicts', 'Conflicting records settled by a reviewer', (SELECT count(*) FROM contested_resolution), 'flagged'
UNION ALL SELECT 'unauthenticated_reviews', 'Approvals in force whose reviewer was not authenticated (fictional data only)',
 (SELECT count(*) FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id WHERE r.login IS NULL)
 + (SELECT count(*) FROM law_account_link l JOIN law_link_review r ON r.id = l.review_id WHERE l.status = 'approved' AND r.login IS NULL), 'flagged'
UNION ALL SELECT 'provisions_held', 'Appropriation paragraphs without one clear amount and period',
 (SELECT count(*) FROM law_provision WHERE held IS NOT NULL), 'excluded'
UNION ALL SELECT 'appropriations_outdated', 'Appropriation links whose sources changed since review',
 (SELECT count(*) FROM appropriation_link WHERE status IN ('review_outdated','contested')), 'excluded'
UNION ALL SELECT 'quarantined_reviews', 'Earlier approvals held until an authenticated reviewer repeats them',
 (SELECT count(*) FROM open_quarantine) + (SELECT count(*) FROM law_account_link WHERE status = 'reviewer_not_authenticated'), 'excluded'
UNION ALL SELECT 'cited_bills_not_loaded', 'Bills cited by approved clients whose status has not been loaded',
 (SELECT count(DISTINCT bill_id) FROM organization_bill WHERE outcome = 'not_loaded'), 'flagged'
UNION ALL SELECT 'cited_laws_unconfirmed', 'Cited bills listed as enacted without a confirmed enactment record',
 (SELECT count(DISTINCT bill_id) FROM organization_bill WHERE outcome = 'enactment_not_confirmed'), 'excluded';
