-- Source-version ordering, report lineage, capture windows, coverage and program funding evidence.

-- 1. What the source itself said about versions, and what each acceptance decision rested on.
ALTER TABLE provenance ADD COLUMN source_version timestamptz, ADD COLUMN request jsonb;
CREATE OR REPLACE FUNCTION check_provenance_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF to_jsonb(NEW) - 'last_seen_at' - 'source_version' <> to_jsonb(OLD) - 'last_seen_at' - 'source_version'
    OR NEW.last_seen_at < OLD.last_seen_at
    OR (OLD.source_version IS NOT NULL AND (NEW.source_version IS NULL OR NEW.source_version < OLD.source_version)) THEN
  RAISE EXCEPTION 'Provenance is append-only';
 END IF;
 RETURN NEW;
END $$;
ALTER TABLE ingest_run ADD COLUMN conflict integer NOT NULL DEFAULT 0;
ALTER TABLE revision_event
 ADD COLUMN basis text CHECK (basis IN ('first','source_version','source_period','retrieval')),
 ADD COLUMN source_version timestamptz, ADD COLUMN seen_at timestamptz,
 DROP CONSTRAINT revision_event_outcome_check,
 ADD CHECK (outcome IN ('inserted','revised','stale','conflict'));
CREATE INDEX ON revision_event(previous) WHERE outcome IN ('conflict', 'revised');

-- Accepted evidence contradicted by different content that nothing can order. A newer version, or a
-- later sighting where the source has no versions, settles it without manual cleanup.
CREATE VIEW contested_record AS
SELECT p.id AS evidence, p.record_type, p.native_id FROM provenance p
WHERE EXISTS (SELECT 1 FROM revision_event e WHERE e.previous = p.id AND e.outcome = 'conflict'
 AND CASE e.basis WHEN 'source_version' THEN e.source_version = p.source_version ELSE e.seen_at = p.last_seen_at END
 AND NOT EXISTS (SELECT 1 FROM revision_event n WHERE n.previous = p.id AND n.outcome = 'revised' AND n.id > e.id));

-- 2. FEC report lineage.
ALTER TABLE fec_report ADD COLUMN refunds_reported numeric(18,2),
 ADD COLUMN amendment_chain bigint[] NOT NULL DEFAULT '{}', ADD COLUMN superseded_by bigint;

-- A report is current only if nothing loaded says otherwise. Two current reports for the same days
-- mean the lineage is incomplete, so neither is used.
CREATE VIEW fec_report_status AS
WITH v AS (
 SELECT r.*, r.most_recent AND coalesce(r.superseded_by, r.file_number) = r.file_number
   AND NOT EXISTS (SELECT 1 FROM fec_report o WHERE o.committee_id = r.committee_id
    AND o.file_number <> r.file_number AND r.file_number = ANY (o.amendment_chain)) AS is_current,
  EXISTS (SELECT 1 FROM contested_record c WHERE c.evidence = r.evidence) OR EXISTS (
   SELECT 1 FROM fec_disbursement d JOIN contested_record c ON c.evidence = d.evidence
   WHERE d.committee_id = r.committee_id AND d.file_number = r.file_number) AS contested
 FROM fec_report r
)
SELECT v.*, v.is_current AND EXISTS (SELECT 1 FROM v o WHERE o.is_current AND o.committee_id = v.committee_id
  AND o.report_id <> v.report_id
  AND daterange(o.coverage_start, o.coverage_end, '[]') && daterange(v.coverage_start, v.coverage_end, '[]')) AS overlapping
FROM v;

CREATE OR REPLACE VIEW fec_reconciliation AS
SELECT r.committee_id, r.file_number, r.report_type, r.report_year, r.coverage_start, r.coverage_end,
 r.contributions_reported, coalesce(sum(d.amount), 0) AS itemized,
 r.contributions_reported - coalesce(sum(d.amount), 0) AS difference
FROM fec_report_status r LEFT JOIN fec_disbursement d
 ON d.committee_id = r.committee_id AND d.file_number = r.file_number AND NOT d.memo
WHERE r.is_current AND NOT r.overlapping AND NOT r.contested
GROUP BY r.report_id, r.committee_id, r.file_number, r.report_type, r.report_year, r.coverage_start, r.coverage_end,
 r.contributions_reported;

-- 3. Complete listings for one exact recipient and date range.
CREATE TABLE award_window (
 window_id text PRIMARY KEY, recipient_uei text NOT NULL CHECK (recipient_uei ~ '^[A-Z0-9]{12}$'),
 start_date date NOT NULL, end_date date NOT NULL CHECK (end_date >= start_date),
 net_obligation numeric(18,2) NOT NULL, evidence bigint NOT NULL REFERENCES provenance
);
CREATE INDEX ON award_window(recipient_uei, start_date);
CREATE TABLE award_window_action (
 window_id text REFERENCES award_window ON DELETE CASCADE, transaction_id text, PRIMARY KEY (window_id, transaction_id)
);
CREATE INDEX ON award_window_action(transaction_id);
CREATE INDEX ON award_action(award_id);
-- A later complete listing no longer contains the action, so the source withdrew or reassigned it.
CREATE VIEW withdrawn_action AS
SELECT a.transaction_id FROM award_action a JOIN provenance p ON p.id = a.evidence
WHERE EXISTS (SELECT 1 FROM award_window w JOIN provenance q ON q.id = w.evidence
 WHERE w.recipient_uei = a.recipient_uei AND a.action_date BETWEEN w.start_date AND w.end_date
 AND q.last_seen_at > p.last_seen_at AND NOT EXISTS (SELECT 1 FROM award_window_action l
  WHERE l.window_id = w.window_id AND l.transaction_id = a.transaction_id));

CREATE OR REPLACE VIEW contract_action AS
SELECT a.transaction_id, a.award_id, m.org_id, a.action_date, a.obligation, a.evidence,
 a.recipient_uei, a.awarding_agency, m.review_id
FROM award_action a JOIN approved_mapping m
 ON m.scheme = 'uei' AND m.identifier = a.recipient_uei AND m.period @> a.action_date
WHERE NOT EXISTS (SELECT 1 FROM withdrawn_action x WHERE x.transaction_id = a.transaction_id)
 AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = a.evidence);

CREATE OR REPLACE VIEW lobbying AS
SELECT f.filing_uuid AS filing_id, m.org_id, f.quarter_end,
 CASE WHEN f.amount_kind = 'in_house_expense' THEN f.amount END AS in_house_expense,
 CASE WHEN f.amount_kind = 'outside_income' THEN f.amount END AS outside_income,
 f.evidence, m.review_id, f.client_id, f.registrant_id
FROM lda_effective f JOIN approved_mapping m
 ON m.scheme = 'lda_client' AND m.identifier = f.client_id AND m.period @> f.quarter_end
WHERE NOT f.ambiguous AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence);

-- Same results as before. Each fact is aggregated once instead of once per organization and quarter.
CREATE OR REPLACE VIEW organization_quarter AS
WITH q AS (SELECT o.id AS org_id, d::date AS quarter_start FROM organization o
 CROSS JOIN generate_series(date '2023-01-01', date '2025-10-01', interval '3 months') AS d),
c AS (SELECT org_id, date_trunc('quarter', action_date)::date AS quarter_start, sum(obligation) AS obligations
 FROM contract_action GROUP BY 1, 2),
l AS (SELECT org_id, date_trunc('quarter', quarter_end)::date AS quarter_start, sum(in_house_expense) AS lobbying
 FROM lobbying GROUP BY 1, 2),
p AS (SELECT a.org_id, date_trunc('quarter', g.paid_on)::date AS quarter_start, sum(g.amount) AS contributions
 FROM pac_giving g JOIN affiliation a ON a.pac_id = g.pac_id
  AND g.paid_on >= a.valid_from AND (a.valid_to IS NULL OR g.paid_on <= a.valid_to) GROUP BY 1, 2),
v AS (SELECT q.*, c.obligations, l.lobbying, p.contributions FROM q LEFT JOIN c USING (org_id, quarter_start)
 LEFT JOIN l USING (org_id, quarter_start) LEFT JOIN p USING (org_id, quarter_start))
SELECT *, CASE WHEN count(obligations) OVER w = 4 THEN sum(obligations) OVER w END AS obligations_ttm,
 CASE WHEN count(lobbying) OVER w = 4 THEN sum(lobbying) OVER w END AS lobbying_ttm
FROM v WINDOW w AS (PARTITION BY org_id ORDER BY quarter_start ROWS 3 PRECEDING);

-- 4. Program funding. The baseline program_funding table stays empty: it holds budget authority, and
-- no loaded source states that. Budgetary resources also include balances carried forward.
CREATE TABLE award_funding (
 award_id text PRIMARY KEY, recipient_uei text NOT NULL CHECK (recipient_uei ~ '^[A-Z0-9]{12}$'),
 total_obligation numeric(18,2) NOT NULL, account_obligation numeric(18,2) NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE award_funding_line (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 award_id text NOT NULL REFERENCES award_funding ON DELETE CASCADE,
 federal_account text NOT NULL CHECK (federal_account ~ '^[0-9]{3}-[0-9]{4}$'), account_title text NOT NULL,
 program_activity_code text, program_activity_name text,
 fiscal_year integer NOT NULL, fiscal_period integer NOT NULL CHECK (fiscal_period BETWEEN 1 AND 12),
 period_end date NOT NULL GENERATED ALWAYS AS
  ((make_date(fiscal_year - 1, 10, 1) + make_interval(months => fiscal_period))::date - 1) STORED,
 obligation numeric(18,2) NOT NULL
);
CREATE INDEX ON award_funding_line(award_id);
CREATE INDEX ON award_funding_line(federal_account, fiscal_year);
CREATE TABLE federal_account_year (
 account_year_id text PRIMARY KEY, federal_account text NOT NULL, fiscal_year integer NOT NULL,
 title text NOT NULL, agency text NOT NULL, budgetary_resources numeric(18,2) NOT NULL,
 obligated numeric(18,2) NOT NULL, evidence bigint NOT NULL REFERENCES provenance,
 UNIQUE (federal_account, fiscal_year)
);

-- Lines must add up to the account total stated on the award itself.
CREATE VIEW award_funding_reconciliation AS
SELECT f.award_id, f.recipient_uei, f.total_obligation, f.account_obligation, coalesce(sum(l.obligation), 0) AS itemized,
 f.account_obligation - coalesce(sum(l.obligation), 0) AS difference, f.evidence
FROM award_funding f LEFT JOIN award_funding_line l USING (award_id)
WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence) GROUP BY f.award_id;

-- Only for awards with an approved action, and only while the recipient mapping is valid.
CREATE VIEW funding_line AS
SELECT l.*, m.org_id, m.review_id, r.recipient_uei, r.evidence
FROM award_funding_line l JOIN award_funding_reconciliation r ON r.award_id = l.award_id AND r.difference = 0
JOIN approved_mapping m ON m.scheme = 'uei' AND m.identifier = r.recipient_uei AND m.period @> l.period_end
WHERE EXISTS (SELECT 1 FROM contract_action c WHERE c.award_id = l.award_id AND c.org_id = m.org_id);

-- Fiscal years. Never add these to calendar-year obligations: both describe the same commitments.
CREATE VIEW organization_funding AS
SELECT f.org_id, f.fiscal_year, f.federal_account, max(coalesce(y.title, f.account_title)) AS account_title,
 max(y.agency) AS agency, coalesce(f.program_activity_code, '') AS program_activity_code,
 max(f.program_activity_name) AS program_activity_name, count(DISTINCT f.award_id) AS awards,
 sum(f.obligation) AS obligation, max(y.obligated) AS account_obligated,
 max(y.budgetary_resources) AS account_resources
FROM funding_line f LEFT JOIN federal_account_year y ON y.federal_account = f.federal_account AND y.fiscal_year = f.fiscal_year
 AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = y.evidence)
GROUP BY f.org_id, f.fiscal_year, f.federal_account, coalesce(f.program_activity_code, ''),
 CASE WHEN f.program_activity_code IS NULL THEN f.program_activity_name END;

-- 5. How much of each approved mapping the loaded captures actually cover. Days are counted per
-- approved identifier, so two recipients in one year make up to 730 days.
CREATE VIEW organization_coverage AS
WITH years AS (SELECT o.id AS org_id, y AS year, daterange(make_date(y, 1, 1), make_date(y + 1, 1, 1)) AS span
 FROM organization o CROSS JOIN generate_series(2023, 2025) AS y),
m AS (SELECT y.org_id, y.year, a.scheme, a.identifier, a.period * y.span AS part
 FROM years y JOIN approved_mapping a ON a.org_id = y.org_id AND a.period && y.span),
seen AS (
 SELECT 'uei' AS scheme, recipient_uei AS identifier, range_agg(daterange(start_date, end_date, '[]')) AS days
  FROM award_window w WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = w.evidence) GROUP BY recipient_uei
 UNION ALL SELECT 'fec_committee', r.committee_id, range_agg(daterange(r.coverage_start, r.coverage_end, '[]'))
  FROM fec_reconciliation r WHERE r.difference = 0 GROUP BY r.committee_id),
d AS (SELECT m.org_id, m.year, m.scheme, sum(upper(m.part) - lower(m.part)) AS expected,
  coalesce(sum((SELECT sum(upper(x) - lower(x)) FROM unnest(s.days * multirange(m.part)) AS x)), 0) AS covered
 FROM m LEFT JOIN seen s USING (scheme, identifier) WHERE m.scheme IN ('uei', 'fec_committee') GROUP BY 1, 2, 3),
q AS (SELECT org_id, extract(year FROM quarter_end)::int AS year, count(DISTINCT quarter_end) AS quarters
 FROM lobbying GROUP BY 1, 2),
r AS (SELECT m.org_id, m.year, sum(f.refunds_reported) AS refunds, count(*) FILTER (WHERE f.refunds_reported IS NULL) AS unknown
 FROM m JOIN fec_report_status f ON m.scheme = 'fec_committee' AND f.committee_id = m.identifier
  AND f.is_current AND NOT f.overlapping AND NOT f.contested AND m.part @> f.coverage_end GROUP BY 1, 2)
SELECT y.org_id, y.year, u.expected::int AS contract_days, u.covered::int AS contract_days_covered,
 p.expected::int AS pac_days, p.covered::int AS pac_days_covered, coalesce(q.quarters, 0) AS lobbying_quarters,
 r.refunds AS pac_refunds_reported, coalesce(r.unknown, 0) AS pac_reports_without_refund_data
FROM years y LEFT JOIN d u ON (u.org_id, u.year, u.scheme) = (y.org_id, y.year, 'uei')
LEFT JOIN d p ON (p.org_id, p.year, p.scheme) = (y.org_id, y.year, 'fec_committee')
LEFT JOIN q ON (q.org_id, q.year) = (y.org_id, y.year) LEFT JOIN r ON (r.org_id, r.year) = (y.org_id, y.year);

-- 6. Evidence graph and quality checks, extended.
CREATE OR REPLACE VIEW graph_record AS
SELECT 'organization' AS src_type, m.org_id AS src_id,
 CASE m.scheme WHEN 'uei' THEN 'recipient' WHEN 'lda_client' THEN 'lda_client' ELSE 'committee' END AS dst_type,
 m.identifier AS dst_id, m.relation AS kind, 'reviewed' AS basis, NULL::date AS on_date, m.period,
 NULL::numeric AS amount, NULL::text AS measure, r.rationale, NULL::bigint AS evidence, m.review_id
FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id
UNION ALL
SELECT 'recipient', recipient_uei, 'agency', awarding_agency, 'contract_obligation', 'documented', action_date,
 NULL, obligation, 'net contract obligations',
 'The award record names this recipient and awarding agency.', evidence, NULL FROM contract_action
UNION ALL
SELECT 'lda_client', l.client_id, 'issue', t.topic, 'reported_issue', 'documented', l.quarter_end, NULL, NULL, NULL,
 'The filing reports lobbying on this issue code. No amount is reported per issue.', l.evidence, NULL
 FROM lobbying l JOIN lobbying_topic t USING (filing_id)
UNION ALL
SELECT 'lda_client', l.client_id, 'bill', c.bill_id, 'cited_bill',
 CASE WHEN c.congress_stated THEN 'documented' ELSE 'inferred' END, l.quarter_end, NULL, NULL, NULL,
 CASE WHEN c.congress_stated THEN format('The filing cites "%s".', c.citation)
  ELSE format('The filing cites "%s" without naming its Congress next to it. The Congress is assumed from the filing.', c.citation) END,
 l.evidence, NULL FROM lobbying l JOIN lda_bill_citation c ON c.filing_uuid = l.filing_id
UNION ALL
SELECT 'bill', b.bill_id, 'congressional_committee', b.system_code, 'referred_to', 'documented', NULL, NULL, NULL, NULL,
 'Congress.gov lists this committee on the bill.', g.evidence, NULL
 FROM legislation_committee b JOIN legislation g USING (bill_id)
 WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = g.evidence)
UNION ALL
SELECT DISTINCT 'committee', g.pac_id, 'committee', g.recipient_committee, 'pac_contribution', 'documented', g.paid_on,
 NULL::daterange, g.amount, 'PAC contributions',
 'The PAC reported this contribution. The PAC is the contributor, not the organization. Transaction '||g.transaction_id||'.',
 g.evidence, NULL::bigint
 FROM pac_giving g JOIN affiliation a ON a.pac_id = g.pac_id
 AND g.paid_on >= a.valid_from AND (a.valid_to IS NULL OR g.paid_on <= a.valid_to)
UNION ALL
SELECT 'recipient', c.recipient_uei, 'award', c.award_id, 'holds_award', 'documented', c.action_date, NULL, c.obligation,
 'net contract obligations', 'The award record names this recipient.', c.evidence, NULL
 FROM contract_action c WHERE c.award_id IN (SELECT award_id FROM award_funding_reconciliation WHERE difference = 0)
UNION ALL
SELECT 'award', f.award_id, 'federal_account', f.federal_account, 'account_funding', 'documented', f.period_end, NULL,
 f.obligation, 'account obligations reported for the award',
 format('The agency reported this account for the award in fiscal year %s, period %s%s. The source does not say which contract action it funded.',
  f.fiscal_year, f.fiscal_period, CASE WHEN f.program_activity_name IS NULL THEN ', with no program activity stated'
   ELSE format(', under program activity "%s"', f.program_activity_name) END), f.evidence, NULL FROM funding_line f;

CREATE OR REPLACE VIEW graph_node AS
SELECT 'organization' AS type, id, name AS label FROM organization
UNION ALL SELECT CASE scheme WHEN 'uei' THEN 'recipient' WHEN 'lda_client' THEN 'lda_client' ELSE 'committee' END,
 identifier, coalesce(name, identifier) FROM source_entity
UNION ALL SELECT DISTINCT 'agency', awarding_agency, awarding_agency FROM award_action
UNION ALL SELECT DISTINCT 'issue', topic, topic FROM lda_issue
UNION ALL SELECT 'bill', bill_id, max(title) FROM (SELECT bill_id, title FROM legislation
  UNION ALL SELECT bill_id, NULL FROM lda_bill_citation) x GROUP BY bill_id
UNION ALL SELECT 'congressional_committee', system_code, max(name) FROM legislation_committee GROUP BY system_code
UNION ALL SELECT 'award', award_id, replace(award_id, 'CONT_AWD_', '') FROM award_funding
UNION ALL SELECT 'federal_account', federal_account, (array_agg(account_title ORDER BY period_end DESC, id DESC))[1]
 FROM award_funding_line GROUP BY federal_account;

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
 (SELECT count(*) FROM fec_report_status WHERE is_current AND refunds_reported IS NULL), 'flagged';
