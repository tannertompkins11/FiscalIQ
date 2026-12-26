-- Preserve old reviews for audit. Without an original listing pin they must be reviewed again.
ALTER TABLE law_link_review ADD COLUMN listing_evidence bigint REFERENCES provenance,
 ADD COLUMN source_event bigint REFERENCES revision_event;

-- Even if the same content returns, its latest accepted event is new. Re-reading unchanged
-- records doesn't create a revision event. A missing or tied account total stays unavailable.
CREATE OR REPLACE VIEW stale_account_year AS
SELECT y.account_year_id FROM federal_account_year y JOIN provenance p ON p.id = y.evidence
JOIN account_year_gap g USING (account_year_id) JOIN provenance q ON q.id = g.evidence
WHERE q.last_seen_at >= p.last_seen_at;
CREATE OR REPLACE VIEW law_account_link AS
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
  WHEN (r.code_evidence, r.law_evidence, r.listing_evidence, r.source_event)
       IS DISTINCT FROM (n.code_evidence, e.evidence, a.evidence, latest.source_event) THEN 'review_outdated'
  ELSE 'approved' END AS status, latest.source_event
FROM a JOIN n USING (fund_code) LEFT JOIN enacted_law e USING (law_id)
CROSS JOIN LATERAL (
 SELECT max(id) AS source_event FROM revision_event
 WHERE observed IN (n.code_evidence, e.evidence, a.evidence) AND outcome IN ('inserted','revised')
) latest
LEFT JOIN r USING (fund_code, law_id, federal_account);

CREATE OR REPLACE FUNCTION check_law_link_review() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE link law_account_link; k text; pkg text;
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
 IF NEW.source_event IS NULL OR (NEW.code_evidence, NEW.law_evidence, NEW.listing_evidence, NEW.source_event)
       IS DISTINCT FROM (link.code_evidence, link.law_evidence, link.evidence, link.source_event) THEN
  RAISE EXCEPTION 'The evidence changed since it was read';
 END IF;
 SELECT kind INTO k FROM dataset;
 IF NEW.evidence_url !~ (CASE k WHEN 'synthetic' THEN '^https://example\.invalid/'
    ELSE '^https://(www\.)?(govinfo|congress)\.gov/' END) THEN
  RAISE EXCEPTION 'Cite the enacted text on an official site';
 END IF;
 -- A host alone cannot identify the law. Permit only the matching package and file.
 pkg := 'PLAW-' || replace(NEW.law_id, '-', 'publ');
 IF k = 'production' AND NEW.decision = 'approved' AND NEW.evidence_url !~ (
   '^https://(www\.)?(govinfo\.gov/content/pkg/' || pkg || '/(pdf/' || pkg || '\.pdf|html/' || pkg ||
   '\.htm)|congress\.gov/' || split_part(NEW.law_id,'-',1) || '/plaws/publ' || split_part(NEW.law_id,'-',2)
   || '/' || pkg || '\.pdf)(#page=[1-9][0-9]*)?$') THEN
  RAISE EXCEPTION 'Cite the official enacted text for this specific law';
 END IF;
 RETURN NEW;
END $$;

CREATE OR REPLACE VIEW award_code_mismatch AS
SELECT award_id, fund_code FROM (SELECT award_id, fund_code, sum(obligation) AS n FROM award_funding_line
  WHERE fund_code IS NOT NULL GROUP BY 1, 2) l
FULL JOIN award_fund_code s USING (award_id, fund_code) WHERE l.n IS DISTINCT FROM s.obligation;

CREATE OR REPLACE VIEW organization_law_funding AS
SELECT org_id, fiscal_year, f.law_id, f.fund_code, f.federal_account, max(law_title) AS law_title, max(designation) AS designation,
 max(enacted_on) AS enacted_on, max(account_title) AS account_title, max(v.evidence_url) AS text_url, max(f.locator) AS locator,
 count(DISTINCT award_id) AS awards, sum(obligation) AS obligation
FROM law_funding_line f JOIN law_link_review v ON v.id=f.law_review_id WHERE status = 'linked' GROUP BY 1, 2, 3, 4, 5;

CREATE OR REPLACE VIEW graph_record AS
SELECT g.*, NULL::bigint AS law_review_id FROM graph_record_v6 g
UNION ALL
SELECT 'bill', e.bill_id, 'law', e.law_id, 'became_law', 'documented', NULL, NULL, NULL, NULL,
 format('Congress.gov records this bill becoming Public Law %s on %s.', e.law_id, e.enacted_on), e.evidence, NULL, NULL
 FROM enacted_law e WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = e.evidence)
UNION ALL
SELECT 'law', l.law_id, 'federal_account', l.federal_account, 'law_account', 'documented', NULL, NULL, NULL, NULL,
 format('Agencies reported %s obligated from this account under fund code %s (%s), which stands for this law. This cumulative figure spans reporting years and recipients. The account can also hold money from other laws.',
  to_char(l.obligated, 'FM$999,999,999,999,990.00'), l.fund_code, l.designation), l.evidence, NULL, l.review_id
 FROM law_account_link l WHERE l.status = 'approved'
UNION ALL
SELECT 'award', f.award_id, 'law', f.law_id, 'law_funding', 'documented', f.period_end, NULL, f.obligation,
 'award obligations reported under a fund code',
 format('The agency tagged this award''s money from account %s with fund code %s in fiscal year %s, period %s. This reports a fund-code association. It does not show why the award was made or establish a section-level appropriation.',
  f.federal_account, f.fund_code, f.fiscal_year, f.fiscal_period), f.evidence, NULL, f.law_review_id
 FROM law_funding_line f WHERE f.status = 'linked';
