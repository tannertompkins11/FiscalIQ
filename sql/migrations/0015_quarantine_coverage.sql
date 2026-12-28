-- A partial re-review can restore individual actions without closing the old
-- review. range_agg joins adjacent periods but preserves gaps and open ends.
-- An undated rejection covers the pair for all time. Only a recipient or
-- client can be reassigned exclusively to a different organization.
CREATE OR REPLACE VIEW open_quarantine AS
SELECT r.id AS review_id, r.scheme, r.identifier, r.org_id, r.relation, r.valid_from, r.valid_to, r.observed_name, r.decided_at
FROM quarantined_mapping q JOIN mapping_review r ON r.id = q.review_id
WHERE NOT EXISTS (SELECT 1 FROM mapping_review n WHERE n.revokes = r.id AND n.login IS NOT NULL)
 AND NOT EXISTS (
  SELECT 1 FROM mapping_review n
  WHERE n.id > r.id AND n.login IS NOT NULL
   AND (n.scheme, n.identifier) = (r.scheme, r.identifier)
   AND ((n.decision = 'rejected' AND n.org_id = r.org_id)
    OR (n.decision = 'approved' AND (n.org_id = r.org_id OR r.scheme <> 'fec_committee')
        AND NOT EXISTS (SELECT 1 FROM mapping_review v WHERE v.revokes = n.id)))
  HAVING range_agg(daterange(n.valid_from, n.valid_to, '[]')) @> daterange(r.valid_from, r.valid_to, '[]')
 );
