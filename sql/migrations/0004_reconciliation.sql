-- Keep current but mismatched filings available for diagnostics only.
CREATE OR REPLACE VIEW pac_giving AS
SELECT d.sub_id AS transaction_id, d.committee_id AS pac_id, d.recipient_committee_id AS recipient_committee,
 d.paid_on, d.amount, d.evidence
FROM fec_disbursement d
WHERE NOT d.memo AND EXISTS (
 SELECT 1 FROM fec_reconciliation r WHERE r.committee_id = d.committee_id
 AND r.file_number = d.file_number AND r.difference = 0);

-- Separate current mismatches from superseded transactions.
CREATE OR REPLACE VIEW quality_check AS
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
 (SELECT count(*) FROM fec_disbursement d WHERE NOT memo AND NOT EXISTS (SELECT 1 FROM fec_report r
   WHERE r.committee_id = d.committee_id AND r.file_number = d.file_number AND r.most_recent)), 'excluded'
UNION ALL SELECT 'unreconciled_reports', 'FEC reports whose itemized contributions differ from the reported total',
 (SELECT count(*) FROM fec_reconciliation WHERE difference <> 0), 'excluded'
UNION ALL SELECT 'renamed_entities', 'Approved entities whose source name changed after review',
 (SELECT count(*) FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id
  JOIN source_entity e ON e.scheme = m.scheme AND e.identifier = m.identifier
  WHERE coalesce(e.name, '') <> r.observed_name), 'flagged'
UNION ALL SELECT 'failed_runs', 'Ingestion runs that failed and were rolled back',
 (SELECT count(*) FROM ingest_run WHERE status = 'failed'), 'flagged';
