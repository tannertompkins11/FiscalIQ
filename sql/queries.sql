-- Aggregate each fact table independently. NULL indicates no observed total.
WITH periods AS (
 SELECT o.id, o.name, make_date(y,1,1) AS start_date, make_date(y+1,1,1) AS end_date
 FROM organization o CROSS JOIN generate_series(2023,2025) AS years(y)
)
SELECT p.name, extract(year FROM start_date) AS calendar_year,
 (SELECT sum(obligation) FROM contract_action c
    WHERE c.org_id=p.id AND action_date>=start_date AND action_date<end_date) AS net_obligations,
 (SELECT sum(in_house_expense) FROM lobbying l
    WHERE l.org_id=p.id AND quarter_end>=start_date AND quarter_end<end_date) AS known_expenses,
 (SELECT sum(amount) FROM pac_giving g
    WHERE paid_on>=start_date AND paid_on<end_date AND EXISTS (
        SELECT 1 FROM affiliation a WHERE a.org_id=p.id AND a.pac_id=g.pac_id
        AND g.paid_on>=a.valid_from AND (a.valid_to IS NULL OR g.paid_on<=a.valid_to)
    )) AS affiliated_pac_giving
FROM periods p ORDER BY calendar_year DESC, net_obligations DESC NULLS LAST;

-- Review unresolved links with source references, lowest confidence first.
SELECT m.filing_id,m.bill_id,m.program_id,m.transaction_id,m.confidence,m.rationale,
       p.source,p.native_id,p.public_url,p.retrieved_at
 FROM mapping m JOIN provenance p ON p.id=m.evidence
 WHERE m.kind='inferred' ORDER BY m.confidence, m.id;

-- Preserve fiscal-year labeling. Never sum these values with calendar obligations.
SELECT agency, name, fiscal_year, sum(budget_authority) AS budget_authority
 FROM program p JOIN program_funding f ON f.program_id=p.id
 GROUP BY p.id,agency,name,fiscal_year ORDER BY fiscal_year,agency;
