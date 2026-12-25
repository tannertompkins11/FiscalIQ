-- A disputed listing cannot establish withdrawal. A newer uncontested listing still can.
CREATE OR REPLACE VIEW withdrawn_action AS
SELECT a.transaction_id FROM award_action a JOIN provenance p ON p.id = a.evidence
WHERE EXISTS (SELECT 1 FROM award_window w JOIN provenance q ON q.id = w.evidence
 WHERE w.recipient_uei = a.recipient_uei AND a.action_date BETWEEN w.start_date AND w.end_date
 AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = w.evidence)
 AND q.last_seen_at > p.last_seen_at AND NOT EXISTS (SELECT 1 FROM award_window_action l
  WHERE l.window_id = w.window_id AND l.transaction_id = a.transaction_id));

-- A common award ID cannot resolve contradictory recipient identifiers, even if one
-- organization currently has both mappings. Hold the funding, retain the individual actions.
CREATE VIEW funding_recipient_mismatch AS
SELECT f.award_id FROM award_funding f
WHERE EXISTS (SELECT 1 FROM award_action a
 WHERE a.award_id = f.award_id AND a.recipient_uei <> f.recipient_uei
 AND NOT EXISTS (SELECT 1 FROM withdrawn_action w WHERE w.transaction_id = a.transaction_id)
 AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = a.evidence));

CREATE OR REPLACE VIEW award_funding_reconciliation AS
SELECT f.award_id, f.recipient_uei, f.total_obligation, f.account_obligation, coalesce(sum(l.obligation), 0) AS itemized,
 f.account_obligation - coalesce(sum(l.obligation), 0) AS difference, f.evidence
FROM award_funding f LEFT JOIN award_funding_line l USING (award_id)
WHERE NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence = f.evidence)
 AND NOT EXISTS (SELECT 1 FROM funding_recipient_mismatch x WHERE x.award_id = f.award_id)
GROUP BY f.award_id;

ALTER VIEW quality_check RENAME TO quality_check_v5;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v5
UNION ALL SELECT 'funding_recipient_mismatch', 'Awards with conflicting recipient identifiers on actions and account funding',
 (SELECT count(*) FROM funding_recipient_mismatch), 'excluded';
