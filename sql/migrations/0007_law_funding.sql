-- Enacted law to federal account to award, using only relationships the source states itself.
-- Agencies tag emergency, disaster, wildfire and infrastructure money with a fund code, and USAspending
-- publishes which public law each code stands for. Ordinary annual appropriations carry no such code,
-- so no law is ever shown for them. Matching titles is not evidence and is not attempted.

-- 1. Source records.
CREATE TABLE fund_code (
 fund_code text PRIMARY KEY CHECK (fund_code ~ '^[A-Z0-9]{1,3}$'), evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE fund_code_law (
 fund_code text REFERENCES fund_code ON DELETE CASCADE, law_id text CHECK (law_id ~ '^[0-9]{2,3}-[0-9]+$'),
 designation text NOT NULL, title text NOT NULL,
 text_url text NOT NULL CHECK (text_url ~ '^https://(www\.govinfo\.gov|example\.invalid)/'), PRIMARY KEY (fund_code, law_id)
);
-- Enactment is confirmed by Congress.gov, not assumed from the code's own description.
CREATE TABLE enacted_law (
 law_id text PRIMARY KEY CHECK (law_id ~ '^[0-9]{2,3}-[0-9]+$'), bill_id text NOT NULL
  CHECK (bill_id ~ '^[0-9]{2,3}-(hr|s|hjres|sjres)-[0-9]+$'),
 title text NOT NULL, enacted_on date NOT NULL, evidence bigint NOT NULL REFERENCES provenance
);
CREATE INDEX ON enacted_law(bill_id);
-- Every account an agency reported under one code. Amounts are cumulative since enactment.
CREATE TABLE fund_code_listing (
 fund_code text PRIMARY KEY, obligated numeric(18,2) NOT NULL, resources numeric(18,2) NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE fund_code_account (
 fund_code text REFERENCES fund_code_listing ON DELETE CASCADE, treasury_account text,
 federal_account text NOT NULL CHECK (federal_account ~ '^[0-9]{3}-[0-9]{4}$'), account_title text NOT NULL,
 first_year integer, last_year integer CHECK (last_year >= first_year),
 obligated numeric(18,2) NOT NULL, resources numeric(18,2) NOT NULL, PRIMARY KEY (fund_code, treasury_account),
 CHECK ((first_year IS NULL) = (last_year IS NULL))
);
CREATE INDEX ON fund_code_account(federal_account);
ALTER TABLE award_funding_line ADD COLUMN fund_code text;
-- The award page states its own total per code, which the funding lines must reproduce.
CREATE TABLE award_fund_code (
 award_id text REFERENCES award_funding ON DELETE CASCADE, fund_code text, obligation numeric(18,2) NOT NULL,
 PRIMARY KEY (award_id, fund_code)
);

-- 2. A later capture in which the source no longer reports an account-year retires the older figure.
CREATE TABLE account_year_gap (
 account_year_id text PRIMARY KEY, federal_account text NOT NULL, fiscal_year integer NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE VIEW stale_account_year AS
SELECT y.account_year_id FROM federal_account_year y JOIN provenance p ON p.id = y.evidence
JOIN account_year_gap g USING (account_year_id) JOIN provenance q ON q.id = g.evidence
WHERE q.last_seen_at > p.last_seen_at;
CREATE OR REPLACE VIEW organization_funding AS
SELECT f.org_id, f.fiscal_year, f.federal_account, max(coalesce(y.title, f.account_title)) AS account_title,
 max(y.agency) AS agency, coalesce(f.program_activity_code, '') AS program_activity_code,
 max(f.program_activity_name) AS program_activity_name, count(DISTINCT f.award_id) AS awards,
 sum(f.obligation) AS obligation, max(y.obligated) AS account_obligated,
 max(y.budgetary_resources) AS account_resources
FROM funding_line f LEFT JOIN federal_account_year y ON y.federal_account = f.federal_account AND y.fiscal_year = f.fiscal_year
 AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = y.evidence)
 AND NOT EXISTS (SELECT 1 FROM stale_account_year x WHERE x.account_year_id = y.account_year_id)
GROUP BY f.org_id, f.fiscal_year, f.federal_account, coalesce(f.program_activity_code, ''),
 CASE WHEN f.program_activity_code IS NULL THEN f.program_activity_name END;

-- 3. Human review. A person checks the enacted text and records where it supports the link.
CREATE TABLE law_link_review (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 fund_code text NOT NULL, law_id text NOT NULL, federal_account text NOT NULL,
 decision text NOT NULL CHECK (decision IN ('approved','rejected','withdrawn')),
 locator text CHECK (length(btrim(locator)) >= 3), evidence_url text NOT NULL,
 rationale text NOT NULL CHECK (length(btrim(rationale)) >= 10), reviewer_id bigint NOT NULL REFERENCES reviewer,
 -- The exact source revisions the reviewer saw. A change to either one reopens the review.
 code_evidence bigint NOT NULL REFERENCES provenance, law_evidence bigint REFERENCES provenance,
 decided_at timestamptz NOT NULL DEFAULT now(),
 CHECK (decision <> 'approved' OR (locator IS NOT NULL AND law_evidence IS NOT NULL))
);
CREATE INDEX ON law_link_review(fund_code, law_id, federal_account, id DESC);
CREATE TRIGGER law_link_review_fixed BEFORE UPDATE OR DELETE ON law_link_review
 FOR EACH ROW EXECUTE FUNCTION refuse_change();

CREATE VIEW law_account_link AS
WITH a AS (
 SELECT c.fund_code, c.federal_account, max(c.account_title) AS account_title, sum(c.obligated) AS obligated,
  sum(c.resources) AS resources, l.evidence,
  CASE WHEN bool_and(c.first_year IS NOT NULL) THEN min(c.first_year) END AS first_year
 FROM fund_code_account c JOIN fund_code_listing l USING (fund_code) GROUP BY c.fund_code, c.federal_account, l.evidence
), n AS (
 SELECT k.*, f.evidence AS code_evidence, count(*) OVER (PARTITION BY k.fund_code) AS laws
 FROM fund_code_law k JOIN fund_code f USING (fund_code)
), r AS (
 SELECT DISTINCT ON (fund_code, law_id, federal_account) * FROM law_link_review
 ORDER BY fund_code, law_id, federal_account, id DESC
)
SELECT a.fund_code, n.law_id, a.federal_account, a.account_title, n.designation, coalesce(e.title, n.title) AS law_title,
 n.text_url, e.enacted_on, e.bill_id, a.first_year, a.obligated, a.resources, a.evidence, n.code_evidence,
 e.evidence AS law_evidence, r.id AS review_id, r.locator, r.evidence_url,
 CASE WHEN n.laws > 1 THEN 'ambiguous_law'
  WHEN e.law_id IS NULL THEN 'law_not_verified'
  WHEN EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence IN (a.evidence, n.code_evidence, e.evidence)) THEN 'contested'
  WHEN r.id IS NULL OR r.decision = 'withdrawn' THEN 'awaiting_review'
  WHEN r.decision = 'rejected' THEN 'rejected'
  WHEN r.code_evidence <> n.code_evidence OR r.law_evidence <> e.evidence THEN 'review_outdated'
  ELSE 'approved' END AS status
FROM a JOIN n USING (fund_code) LEFT JOIN enacted_law e USING (law_id)
LEFT JOIN r USING (fund_code, law_id, federal_account);

-- The database, not the caller, decides what may be approved and which evidence host counts.
CREATE FUNCTION check_law_link_review() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE link law_account_link; k text;
BEGIN
 SELECT * INTO link FROM law_account_link l
  WHERE (l.fund_code, l.law_id, l.federal_account) = (NEW.fund_code, NEW.law_id, NEW.federal_account);
 IF NOT FOUND THEN RAISE EXCEPTION 'No source record states this link'; END IF;
 IF NEW.decision = 'approved' AND link.status IN ('ambiguous_law','law_not_verified','contested') THEN
  RAISE EXCEPTION 'This link cannot be approved: %', link.status;
 END IF;
 IF NEW.decision = 'withdrawn' AND link.status NOT IN ('approved','review_outdated') THEN
  RAISE EXCEPTION 'There is no approval to withdraw';
 END IF;
 IF (NEW.code_evidence, NEW.law_evidence) IS DISTINCT FROM (link.code_evidence, link.law_evidence) THEN
  RAISE EXCEPTION 'The evidence changed since it was read';
 END IF;
 SELECT kind INTO k FROM dataset;
 IF NEW.evidence_url !~ (CASE k WHEN 'synthetic' THEN '^https://example\.invalid/'
    ELSE '^https://(www\.)?(govinfo|congress)\.gov/' END) THEN
  RAISE EXCEPTION 'Cite the enacted text on an official site';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER law_link_review_check BEFORE INSERT ON law_link_review
 FOR EACH ROW EXECUTE FUNCTION check_law_link_review();

-- 4. Each approved award funding line, and whether a law can be named for it.
CREATE OR REPLACE VIEW funding_line AS
SELECT l.id, l.award_id, l.federal_account, l.account_title, l.program_activity_code, l.program_activity_name,
 l.fiscal_year, l.fiscal_period, l.period_end, l.obligation, m.org_id, m.review_id, r.recipient_uei, r.evidence, l.fund_code
FROM award_funding_line l JOIN award_funding_reconciliation r ON r.award_id = l.award_id AND r.difference = 0
JOIN approved_mapping m ON m.scheme = 'uei' AND m.identifier = r.recipient_uei AND m.period @> l.period_end
WHERE EXISTS (SELECT 1 FROM contract_action c WHERE c.award_id = l.award_id AND c.org_id = m.org_id);

CREATE VIEW award_code_mismatch AS
SELECT award_id, fund_code FROM (SELECT award_id, fund_code, sum(obligation) AS n FROM award_funding_line
  WHERE fund_code IS NOT NULL GROUP BY 1, 2) l
FULL JOIN award_fund_code s USING (award_id, fund_code) WHERE coalesce(l.n, 0) <> coalesce(s.obligation, 0);

CREATE VIEW law_funding_line AS
SELECT f.*, l.law_id, l.law_title, l.designation, l.enacted_on, l.text_url, l.locator, l.review_id AS law_review_id,
 CASE WHEN f.fund_code IS NULL THEN 'no_code'
  WHEN c.fund_code IS NULL THEN 'code_not_loaded'
  WHEN n.laws = 0 THEN 'no_law_named'
  WHEN n.laws > 1 THEN 'ambiguous_law'
  WHEN EXISTS (SELECT 1 FROM award_code_mismatch x WHERE x.award_id = f.award_id AND x.fund_code = f.fund_code) THEN 'code_mismatch'
  WHEN l.fund_code IS NULL THEN 'account_not_listed'
  WHEN l.status <> 'approved' THEN l.status
  -- Money cannot be obligated under a law before it exists or before its account opens.
  WHEN f.period_end < l.enacted_on OR f.fiscal_year < l.first_year THEN 'outside_period'
  ELSE 'linked' END AS status
FROM funding_line f LEFT JOIN fund_code c ON c.fund_code = f.fund_code
LEFT JOIN LATERAL (SELECT count(*) AS laws FROM fund_code_law k WHERE k.fund_code = f.fund_code) n ON true
LEFT JOIN law_account_link l ON n.laws = 1 AND l.fund_code = f.fund_code AND l.federal_account = f.federal_account;

CREATE VIEW organization_law_funding AS
SELECT org_id, fiscal_year, law_id, fund_code, federal_account, max(law_title) AS law_title, max(designation) AS designation,
 max(enacted_on) AS enacted_on, max(account_title) AS account_title, max(text_url) AS text_url, max(locator) AS locator,
 count(DISTINCT award_id) AS awards, sum(obligation) AS obligation
FROM law_funding_line WHERE status = 'linked' GROUP BY 1, 2, 3, 4, 5;

-- 5. Evidence graph and quality checks, extended.
ALTER VIEW graph_record RENAME TO graph_record_v6;
CREATE VIEW graph_record AS
SELECT g.*, NULL::bigint AS law_review_id FROM graph_record_v6 g
UNION ALL
SELECT 'bill', e.bill_id, 'law', e.law_id, 'became_law', 'documented', NULL, NULL, NULL, NULL,
 format('Congress.gov records this bill becoming Public Law %s on %s.', e.law_id, e.enacted_on), e.evidence, NULL, NULL
 FROM enacted_law e WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = e.evidence)
UNION ALL
SELECT 'law', l.law_id, 'federal_account', l.federal_account, 'law_account', 'documented', NULL, NULL, NULL, NULL,
 format('Agencies reported %s obligated from this account under fund code %s (%s), which stands for this law. The amount covers every year and recipient so far. The account can also hold money from other laws.',
  to_char(l.obligated, 'FM$999,999,999,999,990.00'), l.fund_code, l.designation), l.evidence, NULL, l.review_id
 FROM law_account_link l WHERE l.status = 'approved'
UNION ALL
SELECT 'award', f.award_id, 'law', f.law_id, 'law_funding', 'documented', f.period_end, NULL, f.obligation,
 'award obligations tagged to the law',
 format('The agency tagged this award''s money from account %s with fund code %s in fiscal year %s, period %s. This shows the source of the money. It does not show why the award was made.',
  f.federal_account, f.fund_code, f.fiscal_year, f.fiscal_period), f.evidence, NULL, f.law_review_id
 FROM law_funding_line f WHERE f.status = 'linked';

ALTER VIEW graph_node RENAME TO graph_node_v6;
CREATE VIEW graph_node AS
SELECT type, id, max(label) AS label FROM (
 SELECT * FROM graph_node_v6
 UNION ALL SELECT 'bill', bill_id, title FROM enacted_law WHERE bill_id NOT IN (SELECT bill_id FROM legislation)
 UNION ALL SELECT 'law', law_id, 'P.L. '||law_id||' '||title FROM enacted_law
 UNION ALL SELECT 'federal_account', federal_account, account_title FROM fund_code_account
  WHERE federal_account NOT IN (SELECT federal_account FROM award_funding_line)) x GROUP BY type, id;

ALTER VIEW quality_check RENAME TO quality_check_v6;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v6
UNION ALL SELECT 'law_links_unreviewed', 'Law-to-account links behind approved awards that still need a review',
 (SELECT count(DISTINCT (fund_code, federal_account)) FROM law_funding_line WHERE status IN ('awaiting_review','review_outdated')), 'excluded'
UNION ALL SELECT 'law_ambiguous', 'Award funding lines whose fund code names several laws',
 (SELECT count(*) FROM law_funding_line WHERE status = 'ambiguous_law'), 'excluded'
UNION ALL SELECT 'law_unusable', 'Award funding lines whose law link conflicts with dates, totals or loaded records',
 (SELECT count(*) FROM law_funding_line WHERE status IN ('code_not_loaded','code_mismatch','account_not_listed','law_not_verified','contested','outside_period')), 'excluded'
UNION ALL SELECT 'stale_account_years', 'Account totals the source has since stopped reporting',
 (SELECT count(*) FROM stale_account_year), 'excluded';
