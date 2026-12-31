-- A missing control is tolerable only with evidence of one page and no disputed control.
-- Outlay-only accounts can occur in the control without lines. Every account on a line,
-- including one whose increases and reductions cancel, must occur in the control.
CREATE OR REPLACE VIEW funding_control_failure AS
WITH c AS (
 SELECT c.award_id, c.obligation FROM award_funding_control c
 WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = c.evidence)
), lines AS (
 SELECT award_id, federal_account, sum(obligation) AS obligation
 FROM award_funding_line GROUP BY 1, 2
), compared AS (
 SELECT award_id, sum(a.obligation) AS total,
  bool_or(a.obligation IS NULL OR a.obligation <> coalesce(l.obligation, 0)) AS differs
 FROM lines l FULL JOIN award_control_account a USING (award_id, federal_account)
 GROUP BY award_id
)
SELECT award_id, 'control_differs' AS reason
FROM award_funding f JOIN c USING (award_id) LEFT JOIN compared d USING (award_id)
WHERE d.differs OR coalesce(d.total, 0) <> c.obligation
UNION ALL
SELECT f.award_id, 'control_missing'
FROM award_funding f LEFT JOIN award_funding_control a USING (award_id)
LEFT JOIN funding_line_source s ON s.evidence = f.evidence
WHERE NOT EXISTS (SELECT 1 FROM c WHERE c.award_id = f.award_id)
GROUP BY f.award_id, a.award_id HAVING a.award_id IS NOT NULL OR count(DISTINCT s.page_id) <> 1;

CREATE OR REPLACE VIEW quality_check AS
SELECT * FROM quality_check_v20
UNION ALL SELECT 'funding_control_differs', 'Awards whose funding lines or account totals disagree with the source control',
 (SELECT count(*) FROM funding_control_failure WHERE reason = 'control_differs'), 'excluded'
UNION ALL SELECT 'funding_control_missing', 'Awards with a disputed control or without either a control or evidence of a single page',
 (SELECT count(*) FROM funding_control_failure WHERE reason = 'control_missing'), 'excluded'
UNION ALL SELECT 'funding_coded_only', 'Awards held because the stated total leaves out rows without a fund code, though separate totals confirm both parts',
 (SELECT count(*) FROM award_funding_scope WHERE scope = 'coded_only'), 'excluded';
