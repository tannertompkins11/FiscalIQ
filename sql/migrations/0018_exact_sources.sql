-- Unknown reversals stay unknown, every aggregated funding line names the source pages it was added up
-- from, and doubtful bill matches are kept apart from the rest.

-- 1. A line knows its reversals only if both recorded values fit its net amount. One row is either an
-- increase or a reduction. Several rows cannot net to more than their increases. Migration 0017 refuses
-- values that break this. Lines captured before 0016 recorded nothing and are read as unknown, never as zero.
ALTER TABLE award_funding_line
 ADD COLUMN line_no integer CHECK (line_no > 0),
 ADD COLUMN line_key text NOT NULL GENERATED ALWAYS AS (md5(federal_account || chr(31) || account_title || chr(31) || coalesce(program_activity_code, '')
  || chr(31) || coalesce(program_activity_name, '') || chr(31) || fiscal_year::text || chr(31) || fiscal_period::text || chr(31) || coalesce(fund_code, ''))) STORED,
 ADD COLUMN reversals_known boolean NOT NULL GENERATED ALWAYS AS (coalesce(source_rows > 0 AND source_reductions <= 0 AND obligation - source_reductions >= 0
  AND (source_rows > 1 OR source_reductions = least(obligation, 0)), false)) STORED;

-- Lines were written in the order of the accepted record, so their place in it can be recovered. A place
-- is kept only where the record's own line agrees. Everything else stays without one.
WITH n AS (SELECT id, award_id, obligation, federal_account, fiscal_year, fiscal_period, row_number() OVER (PARTITION BY award_id ORDER BY id) AS line_no FROM award_funding_line)
UPDATE award_funding_line l SET line_no = n.line_no FROM n JOIN award_funding f USING (award_id) JOIN provenance p ON p.id = f.evidence
WHERE l.id = n.id AND (p.projection->'lines'->(n.line_no - 1)::int->>'obligation')::numeric = n.obligation
 AND p.projection->'lines'->(n.line_no - 1)::int->>'federal_account' = n.federal_account
 AND (p.projection->'lines'->(n.line_no - 1)::int->>'fiscal_year')::int = n.fiscal_year
 AND (p.projection->'lines'->(n.line_no - 1)::int->>'fiscal_period')::int = n.fiscal_period;
CREATE UNIQUE INDEX ON award_funding_line(award_id, line_no);
CREATE INDEX ON award_funding_line(award_id, line_key);
ALTER TABLE award_funding_line ADD CONSTRAINT reversals_fit_the_net_amount CHECK (source_rows IS NULL OR reversals_known);

-- 2. The responses behind each line. They hang off the accepted revision and the line's place in it, so
-- they outlive a later revision. A page keeps its own request body, because one address serves every page.
CREATE TABLE source_page (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, run_id bigint NOT NULL REFERENCES ingest_run,
 public_url text NOT NULL, request jsonb, retrieved_at timestamptz NOT NULL,
 payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$')
);
CREATE TRIGGER source_page_kind BEFORE INSERT ON source_page FOR EACH ROW EXECUTE FUNCTION check_provenance_kind();
CREATE TRIGGER source_page_fixed BEFORE UPDATE OR DELETE ON source_page FOR EACH ROW EXECUTE FUNCTION refuse_change();
CREATE TABLE funding_line_source (
 evidence bigint REFERENCES provenance, line_no integer CHECK (line_no > 0), page_id bigint REFERENCES source_page,
 -- Places of the rows on that page, counted from 1. The source gives its rows no identifier.
 positions integer[] NOT NULL CHECK (cardinality(positions) > 0 AND 0 < ALL (positions)),
 obligation numeric(18,2) NOT NULL, reductions numeric(18,2) NOT NULL CHECK (reductions <= 0),
 PRIMARY KEY (evidence, line_no, page_id), CHECK (obligation - reductions >= 0),
 CHECK (cardinality(positions) > 1 OR reductions = least(obligation, 0))
);
CREATE TRIGGER funding_line_source_fixed BEFORE UPDATE OR DELETE ON funding_line_source FOR EACH ROW EXECUTE FUNCTION refuse_change();

-- USAspending's account total on an award covers only rows with a fund code. Older rows have none, so an
-- award can match on every coded row and still differ in full. It stays excluded. This says why.
CREATE VIEW funding_total_scope AS
SELECT f.award_id, f.account_obligation, sum(l.obligation) FILTER (WHERE l.fund_code IS NOT NULL) AS coded,
 sum(l.obligation) FILTER (WHERE l.fund_code IS NULL) AS uncoded, count(*) FILTER (WHERE l.fund_code IS NULL) AS uncoded_lines
FROM award_funding f JOIN award_funding_line l USING (award_id) GROUP BY f.award_id
HAVING sum(l.obligation) <> f.account_obligation AND coalesce(sum(l.obligation) FILTER (WHERE l.fund_code IS NOT NULL), 0) = f.account_obligation;

-- 3. How well a report identifies the bill. 'stated': it names the Congress. 'assumed': the filing year
-- suggests it and no loaded record speaks against it. 'doubtful': a loaded record does.
CREATE VIEW bill_citation_standing AS
WITH a AS MATERIALIZED (SELECT DISTINCT filing_uuid, bill_id FROM ambiguous_citation)
SELECT c.filing_uuid, c.bill_id, c.citation, CASE WHEN c.congress_stated THEN 'stated' WHEN a.bill_id IS NOT NULL THEN 'doubtful' ELSE 'assumed' END AS standing
FROM lda_bill_citation c LEFT JOIN a USING (filing_uuid, bill_id);

CREATE VIEW organization_bill_standing AS
SELECT l.org_id, c.bill_id, count(*) FILTER (WHERE c.standing = 'stated') AS stated, count(*) FILTER (WHERE c.standing = 'assumed') AS assumed,
 count(*) FILTER (WHERE c.standing = 'doubtful') AS doubtful
FROM lobbying l JOIN bill_citation_standing c ON c.filing_uuid = l.filing_id GROUP BY 1, 2;

CREATE VIEW organization_cited_law_standing AS
SELECT c.org_id, c.law_id, c.bill_id, e.title, e.enacted_on, s.standing, count(*) AS filings,
 count(*) FILTER (WHERE c.timing = 'before') AS filings_before, count(*) FILTER (WHERE c.timing = 'same_quarter') AS filings_same_quarter,
 count(*) FILTER (WHERE c.timing = 'after') AS filings_after, min(c.quarter_end) AS first_quarter_end, max(c.quarter_end) AS last_quarter_end
FROM law_citation c JOIN enacted_law e USING (law_id) JOIN bill_citation_standing s ON s.filing_uuid = c.filing_id AND s.bill_id = c.bill_id
GROUP BY 1, 2, 3, 4, 5, 6;

-- 4. One row per piece of evidence an investigation can hold. Only approved, countable records appear, and
-- each keeps an identifier that survives a reload. Amounts of different measures must never be added.
CREATE VIEW evidence_item AS
SELECT org_id, 'action' AS kind, transaction_id AS id, action_date AS on_date, 'documented' AS basis, obligation AS amount,
 'Contract obligation, one signed action' AS measure, 'Contract action on ' || award_id AS title, awarding_agency AS detail,
 award_id, NULL::text AS federal_account, NULL::text AS bill_id, NULL::text AS law_id, evidence, NULL::bigint AS line_id
FROM contract_action
UNION ALL
SELECT org_id, 'report', filing_id, quarter_end, 'documented', coalesce(in_house_expense, outside_income),
 CASE WHEN in_house_expense IS NOT NULL THEN 'Lobbying expenses, in-house' WHEN outside_income IS NOT NULL THEN 'Lobbying income, outside firm' END,
 'Lobbying report ' || filing_id, 'Quarterly report by client ' || client_id, NULL, NULL, NULL, NULL, evidence, NULL
FROM lobbying
UNION ALL
SELECT a.org_id, 'contribution', g.transaction_id, g.paid_on, 'documented', g.amount, 'PAC contribution, before any refund',
 'PAC contribution to ' || coalesce(e.name, g.recipient_committee), 'Given by committee ' || g.pac_id || ', not by the organization', NULL, NULL, NULL, NULL, g.evidence, NULL
FROM pac_giving g JOIN affiliation a ON a.pac_id = g.pac_id AND g.paid_on >= a.valid_from AND (a.valid_to IS NULL OR g.paid_on <= a.valid_to)
LEFT JOIN source_entity e ON e.scheme = 'fec_committee' AND e.identifier = g.recipient_committee
UNION ALL
SELECT f.org_id, 'funding', f.award_id || ':' || l.line_key, f.period_end, 'documented', f.obligation, 'Account obligations reported for an award, net',
 f.account_title || ' on ' || f.award_id, format('Fiscal year %s, period %s. %s', f.fiscal_year, f.fiscal_period, coalesce(f.program_activity_name, 'No program activity stated')),
 f.award_id, f.federal_account, NULL, CASE WHEN f.status = 'linked' THEN f.law_id END, f.evidence, f.id
FROM law_funding_line f JOIN award_funding_line l ON l.id = f.id
UNION ALL
SELECT l.org_id, 'citation', c.filing_uuid || ':' || c.bill_id, l.quarter_end, CASE c.standing WHEN 'stated' THEN 'documented' ELSE c.standing END, NULL, NULL,
 'Report cites ' || c.bill_id, format('"%s" in report %s', c.citation, c.filing_uuid), NULL, NULL, c.bill_id,
 (SELECT min(e.law_id) FROM enacted_law e WHERE e.bill_id = c.bill_id AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = e.evidence)), l.evidence, NULL
FROM lobbying l JOIN bill_citation_standing c ON c.filing_uuid = l.filing_id;

ALTER VIEW quality_check RENAME TO quality_check_v16;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v16
UNION ALL SELECT 'reversals_unknown', 'Award funding lines whose gross increases and reductions are not known',
 (SELECT count(*) FROM award_funding_line WHERE NOT reversals_known), 'flagged'
UNION ALL SELECT 'lines_without_pages', 'Award funding lines captured before source pages were kept',
 (SELECT count(*) FROM award_funding_line l JOIN award_funding f USING (award_id)
  WHERE NOT EXISTS (SELECT 1 FROM funding_line_source s WHERE s.evidence = f.evidence AND s.line_no = l.line_no)), 'flagged'
UNION ALL SELECT 'funding_total_scope', 'Awards that match only on rows with a fund code, which is all the stated total covers',
 (SELECT count(*) FROM funding_total_scope), 'excluded';
