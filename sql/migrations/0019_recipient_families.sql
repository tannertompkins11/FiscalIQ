-- Recipient names, stated corporate parents, and an outside check on each recipient's yearly total.
-- A stated parent is evidence for a reviewer. Nothing in this file approves a mapping or changes a total.

CREATE TABLE recipient_profile (
 uei text PRIMARY KEY CHECK (uei ~ '^[A-Z0-9]{12}$'), name text NOT NULL, evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE recipient_alternate_name (
 uei text REFERENCES recipient_profile ON DELETE CASCADE, name text, PRIMARY KEY (uei, name)
);
-- Every parent the source ever reported for a recipient. It gives no dates.
CREATE TABLE recipient_parent (
 uei text REFERENCES recipient_profile ON DELETE CASCADE, parent_uei text CHECK (parent_uei ~ '^[A-Z0-9]{12}$'),
 parent_name text NOT NULL, PRIMARY KEY (uei, parent_uei), CHECK (parent_uei <> uei)
);
CREATE INDEX ON recipient_parent(parent_uei);

-- Contract obligations of one calendar year for actions that name one identifier as recipient or as parent.
CREATE TABLE recipient_family (
 family_id text PRIMARY KEY, searched_uei text NOT NULL CHECK (searched_uei ~ '^[A-Z0-9]{12}$'),
 year integer NOT NULL CHECK (year BETWEEN 2023 AND 2025), source_rows integer NOT NULL CHECK (source_rows >= 0),
 stated_total numeric(18,2) NOT NULL, unidentified numeric(18,2) NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance, UNIQUE (searched_uei, year),
 CHECK (family_id = searched_uei || ':' || year::text)
);
CREATE TABLE recipient_family_member (
 family_id text REFERENCES recipient_family ON DELETE CASCADE, member_uei text CHECK (member_uei ~ '^[A-Z0-9]{12}$'),
 name text NOT NULL, obligation numeric(18,2) NOT NULL, PRIMARY KEY (family_id, member_uei)
);
CREATE INDEX ON recipient_family_member(member_uei);

-- How each member of an approved recipient's family stands with the same organization in that year.
-- 'counted' needs approval for the whole year. A recipient belongs to one organization at a time, so
-- 'elsewhere' means that a reviewer placed it with another one.
CREATE VIEW family_standing AS
WITH f AS (
 SELECT DISTINCT a.org_id, f.family_id, f.searched_uei, f.year, daterange(make_date(f.year, 1, 1), make_date(f.year + 1, 1, 1)) AS span, f.evidence
 FROM recipient_family f JOIN approved_mapping a ON a.scheme = 'uei' AND a.identifier = f.searched_uei
  AND a.period && daterange(make_date(f.year, 1, 1), make_date(f.year + 1, 1, 1))
 WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence)
)
SELECT f.org_id, f.family_id, f.searched_uei, f.year, m.member_uei, m.name, m.obligation, f.evidence,
 CASE WHEN own.days @> f.span THEN 'counted' WHEN own.days IS NOT NULL THEN 'part_year'
  WHEN EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme = 'uei' AND a.identifier = m.member_uei AND a.period && f.span) THEN 'elsewhere'
  WHEN EXISTS (SELECT 1 FROM mapping_review r WHERE r.scheme = 'uei' AND r.identifier = m.member_uei AND r.org_id = f.org_id
   AND r.decision = 'rejected' AND (r.login IS NOT NULL OR (SELECT kind FROM dataset) = 'synthetic')) THEN 'rejected'
  ELSE 'undecided' END AS standing
FROM f JOIN recipient_family_member m USING (family_id)
CROSS JOIN LATERAL (SELECT range_agg(a.period) AS days FROM approved_mapping a
 WHERE a.scheme = 'uei' AND a.identifier = m.member_uei AND a.org_id = f.org_id AND a.period && f.span) own;

-- The loaded actions of a recipient against the total the source itself states for the same year. The two
-- come from different endpoints. A difference is only meaningful once every day of the year was captured.
CREATE VIEW recipient_year_check AS
WITH y AS (
 SELECT a.org_id, a.identifier AS uei, g AS year, range_agg(a.period) AS approved, multirange(daterange(make_date(g, 1, 1), make_date(g + 1, 1, 1))) AS span
 FROM approved_mapping a CROSS JOIN generate_series(2023, 2025) AS g
 WHERE a.scheme = 'uei' AND a.period && daterange(make_date(g, 1, 1), make_date(g + 1, 1, 1)) GROUP BY 1, 2, 3
), w AS (
 SELECT recipient_uei AS uei, range_agg(daterange(start_date, end_date, '[]')) AS days FROM award_window w
 WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = w.evidence) GROUP BY 1
), c AS (
 SELECT org_id, recipient_uei AS uei, extract(year FROM action_date)::int AS year, sum(obligation) AS loaded, count(*) AS actions
 FROM contract_action GROUP BY 1, 2, 3
), s AS (
 SELECT f.searched_uei AS uei, f.year, coalesce(m.obligation, 0) AS stated, f.evidence FROM recipient_family f
 LEFT JOIN recipient_family_member m ON m.family_id = f.family_id AND m.member_uei = f.searched_uei
 WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence)
)
SELECT y.org_id, y.uei, y.year, coalesce(c.loaded, 0) AS loaded, coalesce(c.actions, 0) AS actions, s.stated, s.evidence,
 upper(y.span) - lower(y.span) AS days,
 coalesce((SELECT sum(upper(d) - lower(d)) FROM unnest(w.days * y.span * y.approved) AS d), 0)::int AS days_covered,
 CASE WHEN NOT y.approved @> y.span THEN 'part_year' WHEN s.uei IS NULL THEN 'no_total'
  WHEN w.days IS NULL OR NOT w.days @> y.span THEN 'incomplete'
  WHEN abs(coalesce(c.loaded, 0) - s.stated) <= 0.01 THEN 'matches' ELSE 'differs' END AS status
FROM y LEFT JOIN w USING (uei) LEFT JOIN c USING (org_id, uei, year) LEFT JOIN s USING (uei, year);

-- The graph shows a parent only where a dated search gave it and a reviewer approved both recipients.
ALTER VIEW graph_record RENAME TO graph_record_v10;
CREATE VIEW graph_record AS
SELECT * FROM graph_record_v10
UNION ALL
SELECT 'recipient', f.searched_uei, 'recipient', m.member_uei, 'stated_parent', 'documented', NULL,
 daterange(make_date(f.year, 1, 1), make_date(f.year + 1, 1, 1)), NULL, NULL,
 format('USAspending lists %s in %s contract obligations of this recipient under this parent. The parent is the one recorded on the contract actions of that year. It can differ in other years and does not show who owns the recipient today.',
  to_char(m.obligation, 'FM$999,999,999,999,990.00'), f.year), f.evidence, NULL, NULL, NULL
FROM recipient_family f JOIN recipient_family_member m USING (family_id)
WHERE m.member_uei <> f.searched_uei AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence)
 AND EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme = 'uei' AND a.identifier = f.searched_uei AND a.period && daterange(make_date(f.year, 1, 1), make_date(f.year + 1, 1, 1)))
 AND EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme = 'uei' AND a.identifier = m.member_uei AND a.period && daterange(make_date(f.year, 1, 1), make_date(f.year + 1, 1, 1)));

-- Recipients had no names until now. A name that arrives after an approval is not a changed name.
ALTER VIEW quality_check RENAME TO quality_check_v18;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v18 WHERE id <> 'renamed_entities'
UNION ALL SELECT 'renamed_entities', 'Approved entities whose source name changed after review',
 (SELECT count(*) FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id
  JOIN source_entity e ON e.scheme = m.scheme AND e.identifier = m.identifier
  WHERE coalesce(e.name, '') <> r.observed_name AND NOT (m.scheme = 'uei' AND r.observed_name = '')), 'flagged'
UNION ALL SELECT 'named_after_review', 'Approved contract recipients whose name was not known at review',
 (SELECT count(*) FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id
  JOIN source_entity e ON e.scheme = m.scheme AND e.identifier = m.identifier
  WHERE m.scheme = 'uei' AND r.observed_name = '' AND e.name IS NOT NULL), 'flagged'
UNION ALL SELECT 'recipient_totals_differ', 'Fully captured recipient-years that differ from the total USAspending states',
 (SELECT count(*) FROM recipient_year_check WHERE status = 'differs'), 'flagged'
UNION ALL SELECT 'family_undecided', 'Recipients listed under an approved recipient but not yet reviewed for its organization',
 (SELECT count(DISTINCT (org_id, member_uei)) FROM family_standing WHERE standing = 'undecided'), 'excluded'
UNION ALL SELECT 'family_elsewhere', 'Recipients listed under one organization''s parent but approved for another',
 (SELECT count(DISTINCT (org_id, member_uei)) FROM family_standing WHERE standing = 'elsewhere'), 'flagged';
