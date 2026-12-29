-- Every award funding line behind a quarterly law total, the lines left out of it and why, citations split
-- by whether the report stated the Congress, and related bills kept apart from cited ones.

-- 1. The connector adds source rows that agree on everything but the amount. Keep how many went into each
-- line and the sum of the negative ones, so a reversal inside a net line stays visible. NULL means an
-- older capture, where this was not recorded.
ALTER TABLE award_funding_line ADD COLUMN source_rows integer CHECK (source_rows > 0), ADD COLUMN source_reductions numeric(18,2) CHECK (source_reductions <= 0),
 ADD CHECK ((source_rows IS NULL) = (source_reductions IS NULL));

-- One row per organization, law and funding line whose fund code names that law. 'linked' lines are the
-- ones the totals count. Every other line carries the reason it is not counted. A code that names several
-- laws puts its line under each of them, so held amounts must not be added across laws.
CREATE VIEW law_line_standing AS
SELECT l.id AS line_id, m.org_id, k.law_id, l.award_id, l.federal_account, l.account_title, l.program_activity_code, l.program_activity_name,
 l.fund_code, l.fiscal_year, l.fiscal_period, l.period_end, date_trunc('quarter', l.period_end::timestamp)::date AS quarter_start, l.obligation,
 l.source_rows, l.source_reductions, f.account_obligation, f.evidence, g.law_review_id,
 CASE WHEN g.id IS NOT NULL THEN g.status
  WHEN EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence) THEN 'funding_contested'
  WHEN EXISTS (SELECT 1 FROM funding_recipient_mismatch x WHERE x.award_id = f.award_id) THEN 'recipient_mismatch'
  WHEN f.account_obligation <> (SELECT sum(o.obligation) FROM award_funding_line o WHERE o.award_id = f.award_id) THEN 'award_unreconciled'
  WHEN NOT EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme = 'uei' AND a.identifier = f.recipient_uei
   AND a.org_id = m.org_id AND a.period @> l.period_end) THEN 'outside_mapping'
  ELSE 'no_current_action' END AS standing
FROM award_funding_line l JOIN award_funding f ON f.award_id = l.award_id
JOIN (SELECT DISTINCT org_id, identifier FROM approved_mapping WHERE scheme = 'uei') m ON m.identifier = f.recipient_uei
JOIN fund_code_law k ON k.fund_code = l.fund_code
LEFT JOIN law_funding_line g ON g.id = l.id AND g.org_id = m.org_id;

-- 2. A citation without a Congress is an assumption. Two loaded facts can weaken it: a bill with the same
-- number in another Congress that already existed, or an assumed bill that did not exist yet. Only loaded
-- bills can be compared, so an empty result does not confirm the assumption.
CREATE VIEW ambiguous_citation AS
WITH bill AS (SELECT bill_id, introduced, split_part(bill_id, '-', 1) AS congress, substring(bill_id FROM '-.*$') AS number
 FROM legislation g WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = g.evidence)),
c AS (SELECT c.*, f.quarter_end FROM lda_bill_citation c JOIN lda_filing f USING (filing_uuid) WHERE NOT c.congress_stated)
SELECT c.filing_uuid, c.bill_id, 'same_number_in_another_congress' AS reason, b.bill_id AS other_bill_id
 FROM c JOIN bill b ON b.number = substring(c.bill_id FROM '-.*$') AND b.congress <> split_part(c.bill_id, '-', 1) AND b.introduced <= c.quarter_end
UNION ALL
SELECT c.filing_uuid, c.bill_id, 'introduced_after_the_quarter', NULL FROM c JOIN bill b USING (bill_id) WHERE b.introduced > c.quarter_end;

CREATE VIEW organization_cited_law_basis AS
WITH a AS MATERIALIZED (SELECT DISTINCT filing_uuid, bill_id FROM ambiguous_citation)
SELECT c.org_id, c.law_id, c.bill_id, e.title, e.enacted_on, c.congress_stated, count(*) AS filings,
 count(*) FILTER (WHERE c.timing = 'before') AS filings_before, count(*) FILTER (WHERE c.timing = 'same_quarter') AS filings_same_quarter,
 count(*) FILTER (WHERE c.timing = 'after') AS filings_after, count(a.filing_uuid) AS ambiguous_filings,
 min(c.quarter_end) AS first_quarter_end, max(c.quarter_end) AS last_quarter_end
FROM law_citation c JOIN enacted_law e USING (law_id) LEFT JOIN a ON a.filing_uuid = c.filing_id AND a.bill_id = c.bill_id
GROUP BY 1, 2, 3, 4, 5, 6;

-- 3. Related bills as Congress.gov lists them. A related bill is a different bill. It never turns a cited
-- bill into an enacted one and never carries money.
CREATE TABLE bill_relation_list (
 bill_id text PRIMARY KEY CHECK (bill_id ~ '^[0-9]{2,3}-(hr|s|hjres|sjres|hconres|sconres|hres|sres)-[0-9]+$'),
 stated_count integer NOT NULL CHECK (stated_count >= 0), evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE bill_relation (
 bill_id text REFERENCES bill_relation_list ON DELETE CASCADE,
 related_bill_id text CHECK (related_bill_id ~ '^[0-9]{2,3}-(hr|s|hjres|sjres|hconres|sconres|hres|sres)-[0-9]+$'),
 relationship text, identified_by text, listed_law_id text CHECK (listed_law_id ~ '^[0-9]{2,3}-[0-9]+$'),
 PRIMARY KEY (bill_id, related_bill_id, relationship, identified_by), CHECK (related_bill_id <> bill_id)
);
CREATE INDEX ON bill_relation(related_bill_id);

-- Cited bills without an enactment of their own, and laws made from a bill Congress.gov relates to them.
-- 'text_in_law' holds only where the Congressional Research Service says the law contains the cited bill.
CREATE VIEW related_law AS
SELECT b.org_id, b.bill_id, b.title AS bill_title, b.outcome, b.filings, b.inferred_filings, r.related_bill_id, e.law_id, e.title AS law_title, e.enacted_on,
 bool_or(r.relationship = 'Contained in public law' AND r.identified_by = 'CRS') AS text_in_law,
 array_agg(r.relationship || ' (' || r.identified_by || ')' ORDER BY r.relationship, r.identified_by) AS relationships,
 l.evidence, e.evidence AS law_evidence
FROM organization_bill b JOIN bill_relation_list l ON l.bill_id = b.bill_id JOIN bill_relation r ON r.bill_id = b.bill_id
JOIN enacted_law e ON e.bill_id = r.related_bill_id
WHERE b.outcome <> 'enacted' AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence IN (l.evidence, e.evidence))
GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 13, 14;

ALTER VIEW quality_check RENAME TO quality_check_v14;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v14
UNION ALL SELECT 'ambiguous_citations', 'Bill citations whose assumed Congress is doubtful, on reports by approved clients',
 (SELECT count(DISTINCT (a.filing_uuid, a.bill_id)) FROM ambiguous_citation a JOIN lobbying l ON l.filing_id = a.filing_uuid), 'flagged'
UNION ALL SELECT 'related_lists_short', 'Related-bill lists with fewer bills than Congress.gov counts',
 (SELECT count(*) FROM bill_relation_list l WHERE l.stated_count <> (SELECT count(DISTINCT related_bill_id) FROM bill_relation r WHERE r.bill_id = l.bill_id)), 'flagged';
