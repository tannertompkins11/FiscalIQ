-- Same rows as before. The old form grouped every award at once, and the planner could repeat that work
-- for each action it looked up. Summing one award's lines through its index keeps any plan cheap.
CREATE OR REPLACE VIEW award_funding_reconciliation AS
SELECT f.award_id, f.recipient_uei, f.total_obligation, f.account_obligation,
 (SELECT coalesce(sum(l.obligation), 0) FROM award_funding_line l WHERE l.award_id = f.award_id) AS itemized,
 f.account_obligation - (SELECT coalesce(sum(l.obligation), 0) FROM award_funding_line l WHERE l.award_id = f.award_id) AS difference,
 f.evidence
FROM award_funding f
WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence)
 AND NOT EXISTS (SELECT 1 FROM funding_recipient_mismatch x WHERE x.award_id = f.award_id);

-- Nearly every award reconciles, but a plain "difference = 0" makes the planner expect one row in 200 and
-- choose plans that repeat later steps for every line. CASE states the same condition without that guess.
CREATE OR REPLACE VIEW funding_line AS
SELECT l.id, l.award_id, l.federal_account, l.account_title, l.program_activity_code, l.program_activity_name,
 l.fiscal_year, l.fiscal_period, l.period_end, l.obligation, m.org_id, m.review_id, r.recipient_uei, r.evidence, l.fund_code
FROM award_funding_line l JOIN award_funding_reconciliation r ON r.award_id = l.award_id AND CASE WHEN r.difference = 0 THEN true ELSE false END
JOIN approved_mapping m ON m.scheme = 'uei' AND m.identifier = r.recipient_uei AND m.period @> l.period_end
WHERE EXISTS (SELECT 1 FROM contract_action c WHERE c.award_id = l.award_id AND c.org_id = m.org_id);

-- The standing of each law link and the award totals per code are worked out once, not once per line.
CREATE OR REPLACE VIEW law_funding_line AS
WITH k AS MATERIALIZED (SELECT * FROM law_account_link), x AS MATERIALIZED (SELECT award_id, fund_code FROM award_code_mismatch),
n AS MATERIALIZED (SELECT fund_code, count(*) AS laws FROM fund_code_law GROUP BY fund_code)
SELECT f.*, l.law_id, l.law_title, l.designation, l.enacted_on, l.text_url, l.locator, l.review_id AS law_review_id,
 CASE WHEN f.fund_code IS NULL THEN 'no_code'
  WHEN c.fund_code IS NULL THEN 'code_not_loaded'
  WHEN n.laws IS NULL THEN 'no_law_named'
  WHEN n.laws > 1 THEN 'ambiguous_law'
  WHEN (f.award_id, f.fund_code) IN (SELECT award_id, fund_code FROM x WHERE award_id IS NOT NULL AND fund_code IS NOT NULL) THEN 'code_mismatch'
  WHEN l.fund_code IS NULL THEN 'account_not_listed'
  WHEN l.status <> 'approved' THEN l.status
  WHEN f.period_end < l.enacted_on OR f.fiscal_year < l.first_year THEN 'outside_period'
  ELSE 'linked' END AS status
FROM funding_line f LEFT JOIN fund_code c ON c.fund_code = f.fund_code LEFT JOIN n ON n.fund_code = f.fund_code
LEFT JOIN k l ON n.laws = 1 AND l.fund_code = f.fund_code AND l.federal_account = f.federal_account;
