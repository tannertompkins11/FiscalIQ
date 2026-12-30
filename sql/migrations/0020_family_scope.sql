-- An empty search can support zero. A missing member of a populated search cannot.
-- A partial approval never exposes the full year's source amount.
CREATE OR REPLACE VIEW recipient_year_check AS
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
 SELECT f.searched_uei AS uei, f.year, CASE WHEN f.source_rows = 0 AND f.stated_total = 0 THEN 0 ELSE m.obligation END AS stated, f.evidence FROM recipient_family f
 LEFT JOIN recipient_family_member m ON m.family_id = f.family_id AND m.member_uei = f.searched_uei
 WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence)
)
SELECT y.org_id, y.uei, y.year, coalesce(c.loaded, 0) AS loaded, coalesce(c.actions, 0) AS actions, CASE WHEN y.approved @> y.span THEN s.stated END AS stated, s.evidence,
 upper(y.span) - lower(y.span) AS days,
 coalesce((SELECT sum(upper(d) - lower(d)) FROM unnest(w.days * y.span * y.approved) AS d), 0)::int AS days_covered,
 CASE WHEN NOT y.approved @> y.span THEN 'part_year' WHEN s.stated IS NULL THEN 'no_total'
  WHEN w.days IS NULL OR NOT w.days @> y.span THEN 'incomplete'
  WHEN abs(coalesce(c.loaded, 0) - s.stated) <= 0.01 THEN 'matches' ELSE 'differs' END AS status
FROM y LEFT JOIN w USING (uei) LEFT JOIN c USING (org_id, uei, year) LEFT JOIN s USING (uei, year);

-- A search hit is not a documented parent or a transfer. Require full-year
-- approval for each endpoint, even if the organizations differ.
CREATE OR REPLACE VIEW graph_record AS
SELECT * FROM graph_record_v10
UNION ALL
SELECT 'recipient', f.searched_uei, 'recipient', m.member_uei, 'stated_parent', 'inferred', NULL,
 span.period, NULL, NULL,
 format('This recipient appeared in the %s USAspending search for the other identifier. The listing does not establish ownership, the parent on any action or a transfer of funds.', f.year),
 f.evidence, NULL, NULL, NULL
FROM recipient_family f JOIN recipient_family_member m USING (family_id)
CROSS JOIN LATERAL (SELECT daterange(make_date(f.year, 1, 1), make_date(f.year + 1, 1, 1)) AS period) span
WHERE m.member_uei <> f.searched_uei
 AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence)
 AND 2 = (SELECT count(DISTINCT a.identifier) FROM (
    SELECT identifier, org_id FROM approved_mapping
    WHERE scheme = 'uei' AND identifier IN (f.searched_uei, m.member_uei)
    GROUP BY identifier, org_id HAVING range_agg(period) @> span.period
 ) a);
