-- Reporting views. Names and columns used by sql/queries.sql match the baseline tables.

-- One report per registrant, client and quarter. An amendment replaces what it amends. Several
-- originals with no later amendment are ambiguous and stay out of totals until resolved.
CREATE VIEW lda_effective AS
WITH ranked AS (
 SELECT f.*, row_number() OVER w AS position,
  count(*) FILTER (WHERE NOT amendment) OVER (PARTITION BY registrant_id, client_id, filing_year, quarter)
   AS originals
 FROM lda_filing f
 WINDOW w AS (PARTITION BY registrant_id, client_id, filing_year, quarter
              ORDER BY posted_at DESC, filing_uuid DESC)
)
SELECT *, (NOT amendment AND originals > 1) AS ambiguous FROM ranked WHERE position = 1;

CREATE VIEW lobbying AS
SELECT f.filing_uuid AS filing_id, m.org_id, f.quarter_end,
 CASE WHEN f.amount_kind = 'in_house_expense' THEN f.amount END AS in_house_expense,
 CASE WHEN f.amount_kind = 'outside_income' THEN f.amount END AS outside_income,
 f.evidence, m.review_id, f.client_id, f.registrant_id
FROM lda_effective f JOIN approved_mapping m
 ON m.scheme = 'lda_client' AND m.identifier = f.client_id AND m.period @> f.quarter_end
WHERE NOT f.ambiguous;

CREATE VIEW lobbying_topic AS
SELECT i.filing_uuid AS filing_id, i.topic FROM lda_issue i JOIN lobbying l ON l.filing_id = i.filing_uuid;

CREATE VIEW contract_action AS
SELECT a.transaction_id, a.award_id, m.org_id, a.action_date, a.obligation, a.evidence,
 a.recipient_uei, a.awarding_agency, m.review_id
FROM award_action a JOIN approved_mapping m
 ON m.scheme = 'uei' AND m.identifier = a.recipient_uei AND m.period @> a.action_date;

CREATE VIEW pac AS SELECT committee_id AS fec_id, name, evidence FROM fec_committee;
CREATE VIEW affiliation AS
SELECT identifier AS pac_id, org_id, lower(period) AS valid_from, upper(period) - 1 AS valid_to,
 review_id AS evidence
FROM approved_mapping WHERE scheme = 'fec_committee';

-- Only transactions in the current version of a report count. Memo entries repeat other amounts.
CREATE VIEW pac_giving AS
SELECT d.sub_id AS transaction_id, d.committee_id AS pac_id, d.recipient_committee_id AS recipient_committee,
 d.paid_on, d.amount, d.evidence
FROM fec_disbursement d
WHERE NOT d.memo AND EXISTS (SELECT 1 FROM fec_report r WHERE r.committee_id = d.committee_id
 AND r.file_number = d.file_number AND r.most_recent);

-- Itemized contributions must equal the total stated on the face of the same report.
CREATE VIEW fec_reconciliation AS
SELECT r.committee_id, r.file_number, r.report_type, r.report_year, r.coverage_start, r.coverage_end,
 r.contributions_reported, coalesce(sum(d.amount), 0) AS itemized,
 r.contributions_reported - coalesce(sum(d.amount), 0) AS difference
FROM fec_report r LEFT JOIN fec_disbursement d
 ON d.committee_id = r.committee_id AND d.file_number = r.file_number AND NOT d.memo
WHERE r.most_recent
GROUP BY r.report_id;

-- Calendar-year measures, aggregated independently. NULL means nothing was observed, not zero.
CREATE VIEW organization_year AS
WITH years AS (SELECT o.id AS org_id, o.name, o.sector, y AS year
 FROM organization o CROSS JOIN generate_series(2023, 2025) AS y),
c AS (SELECT org_id, extract(year FROM action_date)::int AS year, sum(obligation) AS obligations,
  count(*) AS actions FROM contract_action GROUP BY 1, 2),
l AS (SELECT org_id, extract(year FROM quarter_end)::int AS year, sum(in_house_expense) AS lobbying,
  sum(outside_income) AS outside_income, count(*) AS filings FROM lobbying GROUP BY 1, 2),
p AS (SELECT a.org_id, extract(year FROM g.paid_on)::int AS year, sum(g.amount) AS contributions,
  count(*) AS contributions_count FROM pac_giving g JOIN affiliation a ON a.pac_id = g.pac_id
  AND g.paid_on >= a.valid_from AND (a.valid_to IS NULL OR g.paid_on <= a.valid_to) GROUP BY 1, 2)
SELECT years.*, c.obligations, l.lobbying, l.outside_income, p.contributions,
 coalesce(c.actions, 0) AS actions, coalesce(l.filings, 0) AS filings,
 coalesce(p.contributions_count, 0) AS contributions_count
FROM years LEFT JOIN c USING (org_id, year) LEFT JOIN l USING (org_id, year) LEFT JOIN p USING (org_id, year);

-- Quarterly trend with a trailing four-quarter total (only once four quarters exist).
CREATE VIEW organization_quarter AS
WITH q AS (SELECT o.id AS org_id, d::date AS quarter_start FROM organization o
 CROSS JOIN generate_series(date '2023-01-01', date '2025-10-01', interval '3 months') AS d),
v AS (SELECT q.*,
 (SELECT sum(obligation) FROM contract_action c WHERE c.org_id = q.org_id
   AND date_trunc('quarter', c.action_date) = q.quarter_start) AS obligations,
 (SELECT sum(in_house_expense) FROM lobbying l WHERE l.org_id = q.org_id
   AND date_trunc('quarter', l.quarter_end) = q.quarter_start) AS lobbying,
 (SELECT sum(amount) FROM pac_giving g WHERE date_trunc('quarter', g.paid_on) = q.quarter_start
   AND EXISTS (SELECT 1 FROM affiliation a WHERE a.org_id = q.org_id AND a.pac_id = g.pac_id
    AND g.paid_on >= a.valid_from AND (a.valid_to IS NULL OR g.paid_on <= a.valid_to))) AS contributions
 FROM q)
SELECT *, CASE WHEN count(obligations) OVER w = 4 THEN sum(obligations) OVER w END AS obligations_ttm,
 CASE WHEN count(lobbying) OVER w = 4 THEN sum(lobbying) OVER w END AS lobbying_ttm
FROM v WINDOW w AS (PARTITION BY org_id ORDER BY quarter_start ROWS 3 PRECEDING);

-- Agency concentration of positive net obligations (Herfindahl-Hirschman index, 0-10000).
CREATE VIEW agency_concentration AS
WITH a AS (SELECT org_id, extract(year FROM action_date)::int AS year, awarding_agency, sum(obligation) AS net
 FROM contract_action GROUP BY 1, 2, 3 HAVING sum(obligation) > 0),
s AS (SELECT *, net / sum(net) OVER (PARTITION BY org_id, year) AS share FROM a)
SELECT org_id, year, count(*) AS agencies, round(sum(power(share * 100, 2))) AS hhi FROM s GROUP BY 1, 2;

-- One row per record supporting one relationship. The explorer aggregates it; the evidence panel lists it.
-- basis: reviewed = named human approved the identity; documented = the source record states the
-- relationship; inferred = part of the relationship is an assumption, explained in rationale.
CREATE VIEW graph_record AS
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
UNION ALL
SELECT DISTINCT 'committee', g.pac_id, 'committee', g.recipient_committee, 'pac_contribution', 'documented', g.paid_on,
 NULL::daterange, g.amount, 'PAC contributions',
 'The PAC reported this contribution. The PAC is the contributor, not the organization. Transaction '||g.transaction_id||'.',
 g.evidence, NULL::bigint
 FROM pac_giving g JOIN affiliation a ON a.pac_id = g.pac_id
 AND g.paid_on >= a.valid_from AND (a.valid_to IS NULL OR g.paid_on <= a.valid_to);

CREATE VIEW graph_node AS
SELECT 'organization' AS type, id, name AS label FROM organization
UNION ALL SELECT CASE scheme WHEN 'uei' THEN 'recipient' WHEN 'lda_client' THEN 'lda_client' ELSE 'committee' END,
 identifier, coalesce(name, identifier) FROM source_entity
UNION ALL SELECT DISTINCT 'agency', awarding_agency, awarding_agency FROM award_action
UNION ALL SELECT DISTINCT 'issue', topic, topic FROM lda_issue
UNION ALL SELECT 'bill', bill_id, max(title) FROM (SELECT bill_id, title FROM legislation
  UNION ALL SELECT bill_id, NULL FROM lda_bill_citation) x GROUP BY bill_id
UNION ALL SELECT 'congressional_committee', system_code, max(name) FROM legislation_committee GROUP BY system_code;

-- Open data quality conditions, as counts only so unreviewed entities are never named.
CREATE VIEW quality_check AS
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
 (SELECT count(*) FROM fec_disbursement d WHERE NOT memo AND NOT EXISTS (SELECT 1 FROM pac_giving g WHERE g.transaction_id = d.sub_id)), 'excluded'
UNION ALL SELECT 'unreconciled_reports', 'FEC reports whose itemized contributions differ from the reported total',
 (SELECT count(*) FROM fec_reconciliation WHERE difference <> 0), 'flagged'
UNION ALL SELECT 'renamed_entities', 'Approved entities whose source name changed after review',
 (SELECT count(*) FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id
  JOIN source_entity e ON e.scheme = m.scheme AND e.identifier = m.identifier
  WHERE coalesce(e.name, '') <> r.observed_name), 'flagged'
UNION ALL SELECT 'failed_runs', 'Ingestion runs that failed and were rolled back',
 (SELECT count(*) FROM ingest_run WHERE status = 'failed'), 'flagged';
