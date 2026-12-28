-- Approvals made before logins were required stay in the audit log but stop counting in production.
-- approved_mapping holds only approvals in force, so removing a row takes its records out of every total
-- at once, and an enrolled reviewer can approve the same identifier again without a conflict.
CREATE TABLE quarantined_mapping (
 review_id bigint PRIMARY KEY REFERENCES mapping_review, quarantined_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO quarantined_mapping(review_id)
SELECT m.review_id FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id
WHERE r.login IS NULL AND (SELECT kind FROM dataset) = 'production';
CREATE TRIGGER quarantined_mapping_fixed BEFORE UPDATE OR DELETE ON quarantined_mapping
 FOR EACH ROW EXECUTE FUNCTION refuse_change();
-- The guard only lets the review log change this table, so it is lifted for this one statement.
ALTER TABLE approved_mapping DISABLE TRIGGER approved_mapping_guard;
DELETE FROM approved_mapping WHERE review_id IN (SELECT review_id FROM quarantined_mapping);
ALTER TABLE approved_mapping ENABLE TRIGGER approved_mapping_guard;

-- What still needs a decision. Revoking the old approval, rejecting the pair, or approving the
-- identifier again for an overlapping period settles it. A recipient or client has one owner at a time,
-- so approving it for another organization settles it too.
CREATE VIEW open_quarantine AS
SELECT r.id AS review_id, r.scheme, r.identifier, r.org_id, r.relation, r.valid_from, r.valid_to, r.observed_name, r.decided_at
FROM quarantined_mapping q JOIN mapping_review r ON r.id = q.review_id
WHERE NOT EXISTS (SELECT 1 FROM mapping_review n WHERE n.revokes = r.id)
 AND NOT EXISTS (SELECT 1 FROM mapping_review n WHERE n.id > r.id AND n.login IS NOT NULL
  AND (n.scheme, n.identifier) = (r.scheme, r.identifier)
  AND (n.org_id = r.org_id OR (n.decision = 'approved' AND r.scheme <> 'fec_committee'))
  AND (n.decision = 'rejected' OR (n.decision = 'approved'
   AND daterange(n.valid_from, n.valid_to, '[]') && daterange(r.valid_from, r.valid_to, '[]'))));

-- Fund-code links have no separate table of approvals in force, so their standing carries the rule.
CREATE OR REPLACE VIEW law_account_link AS
WITH a AS (
 SELECT c.fund_code, c.federal_account, max(c.account_title) AS account_title, sum(c.obligated) AS obligated,
  sum(c.resources) AS resources, l.evidence,
  CASE WHEN bool_and(c.first_year IS NOT NULL) THEN min(c.first_year) END AS first_year
 FROM fund_code_account c JOIN fund_code_listing l USING (fund_code) GROUP BY c.fund_code, c.federal_account, l.evidence
), n AS (
 SELECT k.*, f.evidence AS code_evidence, count(*) OVER (PARTITION BY k.fund_code) AS laws
 FROM fund_code_law k JOIN fund_code f USING (fund_code)
), r AS (
 SELECT DISTINCT ON (fund_code, law_id, federal_account) * FROM law_link_review
 ORDER BY fund_code, law_id, federal_account, id DESC
)
SELECT a.fund_code, n.law_id, a.federal_account, a.account_title, n.designation, coalesce(e.title, n.title) AS law_title,
 n.text_url, e.enacted_on, e.bill_id, a.first_year, a.obligated, a.resources, a.evidence, n.code_evidence,
 e.evidence AS law_evidence, r.id AS review_id, r.locator, r.evidence_url,
 CASE WHEN n.laws > 1 THEN 'ambiguous_law'
  WHEN e.law_id IS NULL THEN 'law_not_verified'
  WHEN EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence IN (a.evidence, n.code_evidence, e.evidence)) THEN 'contested'
  WHEN r.id IS NULL OR r.decision = 'withdrawn' THEN 'awaiting_review'
  WHEN r.decision = 'rejected' THEN 'rejected'
  WHEN r.login IS NULL AND (SELECT kind FROM dataset) = 'production' THEN 'reviewer_not_authenticated'
  WHEN (r.code_evidence, r.law_evidence, r.listing_evidence, r.source_event)
       IS DISTINCT FROM (n.code_evidence, e.evidence, a.evidence, latest.source_event) THEN 'review_outdated'
  ELSE 'approved' END AS status, latest.source_event
FROM a JOIN n USING (fund_code) LEFT JOIN enacted_law e USING (law_id)
CROSS JOIN LATERAL (
 SELECT max(id) AS source_event FROM revision_event
 WHERE observed IN (n.code_evidence, e.evidence, a.evidence) AND outcome IN ('inserted','revised')
) latest
LEFT JOIN r USING (fund_code, law_id, federal_account);
-- As before, except that an approval held for its reviewer can also be withdrawn.
CREATE OR REPLACE FUNCTION check_law_link_review() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE link law_account_link; k text; pkg text;
BEGIN
 SELECT * INTO link FROM law_account_link l
  WHERE (l.fund_code, l.law_id, l.federal_account) = (NEW.fund_code, NEW.law_id, NEW.federal_account);
 IF NOT FOUND THEN RAISE EXCEPTION 'No source record states this link'; END IF;
 IF NEW.decision = 'approved' AND link.status IN ('ambiguous_law','law_not_verified','contested') THEN
  RAISE EXCEPTION 'This link cannot be approved: %', link.status;
 END IF;
 IF NEW.decision = 'withdrawn' AND link.status NOT IN ('approved','review_outdated','reviewer_not_authenticated') THEN
  RAISE EXCEPTION 'There is no approval to withdraw';
 END IF;
 IF NEW.source_event IS NULL OR (NEW.code_evidence, NEW.law_evidence, NEW.listing_evidence, NEW.source_event)
       IS DISTINCT FROM (link.code_evidence, link.law_evidence, link.evidence, link.source_event) THEN
  RAISE EXCEPTION 'The evidence changed since it was read';
 END IF;
 SELECT kind INTO k FROM dataset;
 IF NEW.evidence_url !~ (CASE k WHEN 'synthetic' THEN '^https://example\.invalid/'
    ELSE '^https://(www\.)?(govinfo|congress)\.gov/' END) THEN
  RAISE EXCEPTION 'Cite the enacted text on an official site';
 END IF;
 -- A host alone cannot identify the law. Permit only the matching package and file.
 pkg := 'PLAW-' || replace(NEW.law_id, '-', 'publ');
 IF k = 'production' AND NEW.decision = 'approved' AND NEW.evidence_url !~ (
   '^https://(www\.)?(govinfo\.gov/content/pkg/' || pkg || '/(pdf/' || pkg || '\.pdf|html/' || pkg ||
   '\.htm)|congress\.gov/' || split_part(NEW.law_id,'-',1) || '/plaws/publ' || split_part(NEW.law_id,'-',2)
   || '/' || pkg || '\.pdf)(#page=[1-9][0-9]*)?$') THEN
  RAISE EXCEPTION 'Cite the official enacted text for this specific law';
 END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION check_law_link_review() SET search_path = public, pg_temp;
