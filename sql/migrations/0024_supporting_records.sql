-- The records a piece of evidence rests on besides its own. An item can name a law, a date or a matched total
-- that its primary record does not state. Each such record is listed with its role, so that it can be cited,
-- and so that a refused refresh of it is told apart from a refused refresh of the item itself.
-- Nothing here changes a record, a status or a total.

-- Roles of a funding line:
--  award_control       the source's separate totals, which the lines of the award had to match
--  fund_code           what the code stands for
--  fund_code_accounts  the accounts reported under the code. It decides whether the law link holds at all
--  enactment           Congress.gov's record of the law
-- A law record is listed only while it decides the status shown. A line whose link was withdrawn, rejected
-- or never reviewed names no law, so it does not rest on one. `evidence` is null if no account list was
-- ever accepted for the code: the line then reads "account not listed" for want of a list.
CREATE VIEW funding_support AS
SELECT f.id AS line_id, f.org_id, s.role, s.record_type, s.native_id, s.evidence
FROM law_funding_line f CROSS JOIN LATERAL (
 SELECT 'award_control' AS role, 'award_funding_control' AS record_type, c.award_id AS native_id, c.evidence
  FROM award_funding_control c WHERE c.award_id = f.award_id
 UNION ALL
 SELECT 'fund_code', 'fund_code', c.fund_code, c.evidence FROM fund_code c
  WHERE c.fund_code = f.fund_code AND f.status IN ('linked', 'outside_period', 'account_not_listed', 'no_law_named', 'ambiguous_law')
 UNION ALL
 SELECT 'fund_code_accounts', 'fund_code_listing', f.fund_code, (SELECT l.evidence FROM fund_code_listing l WHERE l.fund_code = f.fund_code)
  WHERE f.status IN ('linked', 'outside_period', 'account_not_listed')
 UNION ALL
 SELECT 'enactment', 'enacted_law', e.law_id, e.evidence FROM enacted_law e
  WHERE e.law_id = f.law_id AND f.status IN ('linked', 'outside_period')
) s;

-- Roles of a bill citation: the law its bill became, and the loaded bills that were compared to judge an
-- assumed Congress. A report that names the Congress needs no such comparison.
CREATE VIEW citation_support AS
SELECT c.filing_uuid, c.bill_id, s.role, s.record_type, s.native_id, s.evidence
FROM bill_citation_standing c CROSS JOIN LATERAL (
 SELECT 'enactment' AS role, 'enacted_law' AS record_type, e.law_id AS native_id, e.evidence FROM enacted_law e
  WHERE e.law_id = (SELECT min(n.law_id) FROM enacted_law n WHERE n.bill_id = c.bill_id
   AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = n.evidence))
 UNION ALL
 SELECT 'assumed_bill', 'bill', b.bill_id, b.evidence FROM legislation b WHERE b.bill_id = c.bill_id AND c.standing <> 'stated'
 UNION ALL
 SELECT DISTINCT 'other_bill', 'bill', b.bill_id, b.evidence FROM ambiguous_citation a JOIN legislation b ON b.bill_id = a.other_bill_id
  WHERE a.filing_uuid = c.filing_uuid AND a.bill_id = c.bill_id
) s;

-- Roles of a PAC contribution: the report whose stated total admits it, and the source of the recipient's name.
CREATE VIEW contribution_support AS
SELECT d.sub_id AS transaction_id, 'report_total' AS role, 'fec_report' AS record_type, r.report_id AS native_id, r.evidence
FROM fec_disbursement d JOIN fec_report r ON r.committee_id = d.committee_id AND r.file_number = d.file_number
UNION ALL
SELECT d.sub_id, 'recipient_name', p.record_type, p.native_id, p.id
FROM fec_disbursement d JOIN source_entity e ON e.scheme = 'fec_committee' AND e.identifier = d.recipient_committee_id AND e.name IS NOT NULL
JOIN provenance p ON p.id = e.evidence;

-- Fund codes whose newest account list was refused, for every place that names a law through one.
CREATE VIEW refused_fund_code AS
SELECT native_id AS fund_code, withheld_at, reason, standing, last_valid_at, attempts FROM refresh_standing WHERE record_type = 'fund_code_listing';

ALTER VIEW quality_check RENAME TO quality_check_v23;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v23
UNION ALL SELECT 'law_link_earlier_listing', 'Law links still shown from an earlier account list, because the newest one could not be accepted',
 (SELECT count(*) FROM law_account_link WHERE status = 'approved' AND fund_code IN (SELECT fund_code FROM refused_fund_code)), 'flagged';
