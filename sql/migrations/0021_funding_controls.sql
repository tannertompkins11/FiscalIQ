-- The source's own totals over an award's funding rows, kept to check the rows we read page by page.
-- Nothing here admits an award that was held before. Awards that these totals contradict are now held too.

-- USAspending works these out itself, over every row. The total on the award page covers only rows with a
-- fund code. The rows have no identifier, so a row lost or repeated between pages shows only here.
CREATE TABLE award_funding_control (
 award_id text PRIMARY KEY, obligation numeric(18,2) NOT NULL, evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE award_control_account (
 award_id text REFERENCES award_funding_control ON DELETE CASCADE, federal_account text CHECK (federal_account ~ '^[0-9]{3}-[0-9]{4}$'),
 obligation numeric(18,2) NOT NULL, PRIMARY KEY (award_id, federal_account)
);

-- 'control_differs': an account's lines do not add up to the source's total for it. The award's total can
-- still match, when a repeated row and a lost one have the same amount.
-- 'control_missing': the rows came from several pages and no usable total says that all of them arrived.
CREATE VIEW funding_control_failure AS
WITH c AS (
 SELECT c.award_id FROM award_funding_control c WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = c.evidence)
), t AS (
 SELECT l.award_id, l.federal_account, l.obligation FROM award_funding_line l JOIN c USING (award_id)
 UNION ALL
 SELECT a.award_id, a.federal_account, -a.obligation FROM award_control_account a JOIN c USING (award_id) JOIN award_funding f USING (award_id)
), d AS (SELECT award_id, federal_account FROM t GROUP BY 1, 2 HAVING sum(obligation) <> 0)
SELECT DISTINCT award_id, 'control_differs' AS reason FROM d
UNION ALL
SELECT f.award_id, 'control_missing' FROM award_funding f JOIN funding_line_source s ON s.evidence = f.evidence
WHERE NOT EXISTS (SELECT 1 FROM c WHERE c.award_id = f.award_id)
GROUP BY f.award_id HAVING count(DISTINCT s.page_id) > 1;

-- What the total on the award page covers, shown by two independent totals. 'coded_only' awards are held,
-- because their lines exceed the stated total. This records the evidence for deciding on that rule.
-- `uncoded_control` is the source's total for all rows less its total for rows with a code.
CREATE VIEW award_funding_scope AS
WITH l AS (
 SELECT award_id, coalesce(sum(obligation) FILTER (WHERE fund_code IS NOT NULL), 0) AS coded, coalesce(sum(obligation) FILTER (WHERE fund_code IS NULL), 0) AS uncoded,
  count(*) FILTER (WHERE fund_code IS NULL) AS uncoded_lines FROM award_funding_line GROUP BY 1
)
SELECT f.award_id, f.account_obligation AS coded_control, c.obligation - f.account_obligation AS uncoded_control,
 coalesce(l.coded, 0) AS coded, coalesce(l.uncoded, 0) AS uncoded, coalesce(l.uncoded_lines, 0) AS uncoded_lines,
 CASE WHEN f.award_id IN (SELECT award_id FROM funding_control_failure WHERE award_id IS NOT NULL) THEN 'unproven'
  WHEN coalesce(l.coded, 0) + coalesce(l.uncoded, 0) = f.account_obligation THEN 'whole'
  WHEN coalesce(l.coded, 0) = f.account_obligation THEN 'coded_only' ELSE 'differs' END AS scope
FROM award_funding f JOIN award_funding_control c USING (award_id) LEFT JOIN l USING (award_id)
WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence IN (f.evidence, c.evidence));

-- Every total built on funding lines goes through this view. The only change is the last condition.
CREATE OR REPLACE VIEW funding_line AS
SELECT l.id, l.award_id, l.federal_account, l.account_title, l.program_activity_code, l.program_activity_name,
 l.fiscal_year, l.fiscal_period, l.period_end, l.obligation, m.org_id, m.review_id, r.recipient_uei, r.evidence, l.fund_code
FROM award_funding_line l JOIN award_funding_reconciliation r ON r.award_id = l.award_id AND CASE WHEN r.difference = 0 THEN true ELSE false END
JOIN approved_mapping m ON m.scheme = 'uei' AND m.identifier = r.recipient_uei AND m.period @> l.period_end
WHERE EXISTS (SELECT 1 FROM contract_action c WHERE c.award_id = l.award_id AND c.org_id = m.org_id)
 AND l.award_id NOT IN (SELECT award_id FROM funding_control_failure WHERE award_id IS NOT NULL);

-- The reasons a line is left out, with the two new ones.
CREATE OR REPLACE VIEW law_line_standing AS
SELECT l.id AS line_id, m.org_id, k.law_id, l.award_id, l.federal_account, l.account_title, l.program_activity_code, l.program_activity_name,
 l.fund_code, l.fiscal_year, l.fiscal_period, l.period_end, date_trunc('quarter', l.period_end::timestamp)::date AS quarter_start, l.obligation,
 l.source_rows, l.source_reductions, f.account_obligation, f.evidence, g.law_review_id,
 CASE WHEN g.id IS NOT NULL THEN g.status
  WHEN EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence) THEN 'funding_contested'
  WHEN EXISTS (SELECT 1 FROM funding_recipient_mismatch x WHERE x.award_id = f.award_id) THEN 'recipient_mismatch'
  WHEN f.account_obligation <> (SELECT sum(o.obligation) FROM award_funding_line o WHERE o.award_id = f.award_id) THEN 'award_unreconciled'
  WHEN y.reason IS NOT NULL THEN y.reason
  WHEN NOT EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme = 'uei' AND a.identifier = f.recipient_uei
   AND a.org_id = m.org_id AND a.period @> l.period_end) THEN 'outside_mapping'
  ELSE 'no_current_action' END AS standing
FROM award_funding_line l JOIN award_funding f ON f.award_id = l.award_id
JOIN (SELECT DISTINCT org_id, identifier FROM approved_mapping WHERE scheme = 'uei') m ON m.identifier = f.recipient_uei
JOIN fund_code_law k ON k.fund_code = l.fund_code
LEFT JOIN funding_control_failure y ON y.award_id = l.award_id
LEFT JOIN law_funding_line g ON g.id = l.id AND g.org_id = m.org_id;

ALTER VIEW quality_check RENAME TO quality_check_v20;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v20
UNION ALL SELECT 'funding_control_differs', 'Awards whose funding lines differ from the source''s own total for an account',
 (SELECT count(*) FROM funding_control_failure WHERE reason = 'control_differs'), 'excluded'
UNION ALL SELECT 'funding_control_missing', 'Awards read over several pages without a separate total to show that no row was lost',
 (SELECT count(*) FROM funding_control_failure WHERE reason = 'control_missing'), 'excluded'
UNION ALL SELECT 'funding_coded_only', 'Awards held because the stated total leaves out rows without a fund code, though separate totals confirm both parts',
 (SELECT count(*) FROM award_funding_scope WHERE scope = 'coded_only'), 'excluded';
