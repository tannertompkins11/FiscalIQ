-- Reviewer identity, and settling records whose source gave two contents that nothing can order.
-- A name typed on a command line proves nothing. PostgreSQL already authenticates logins, so an enrolled
-- reviewer is tied to one login and the database records which login made each decision.

-- 1. One login per reviewer, set once.
ALTER TABLE reviewer ADD COLUMN login text UNIQUE;
CREATE FUNCTION guard_reviewer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'reviewer is append-only'; END IF;
 IF (NEW.id, NEW.name) IS DISTINCT FROM (OLD.id, OLD.name) OR (OLD.login IS NOT NULL AND NEW.login IS DISTINCT FROM OLD.login) THEN
  RAISE EXCEPTION 'A reviewer identity cannot be changed';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER reviewer_fixed BEFORE UPDATE OR DELETE ON reviewer FOR EACH ROW EXECUTE FUNCTION guard_reviewer();
-- Whoever can bypass the review log cannot also be an authenticated reviewer.
CREATE FUNCTION check_enrollment() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.login IS NULL THEN RETURN NEW; END IF;
 IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = NEW.login AND rolcanlogin) THEN
  RAISE EXCEPTION 'A reviewer needs an existing database login';
 END IF;
 IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles r WHERE r.rolname = NEW.login AND (r.rolsuper OR r.rolcreaterole
    OR pg_has_role(r.oid, (SELECT relowner FROM pg_catalog.pg_class WHERE oid = 'reviewer'::regclass), 'MEMBER'))) THEN
  RAISE EXCEPTION 'An administrator or owner login cannot be a reviewer';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER reviewer_enrollment BEFORE INSERT OR UPDATE OF login ON reviewer FOR EACH ROW EXECUTE FUNCTION check_enrollment();

ALTER TABLE mapping_review ADD COLUMN login text;
ALTER TABLE law_link_review ADD COLUMN login text;
-- session_user is the login that connected. SET ROLE and SECURITY DEFINER do not change it.
CREATE FUNCTION stamp_login() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE enrolled text;
BEGIN
 SELECT login INTO enrolled FROM reviewer WHERE id = NEW.reviewer_id;
 IF enrolled IS NOT NULL AND enrolled <> session_user THEN
  RAISE EXCEPTION 'This reviewer must connect with their own login';
 END IF;
 IF EXISTS (SELECT 1 FROM reviewer WHERE login = session_user AND id <> NEW.reviewer_id) THEN
  RAISE EXCEPTION 'This login belongs to another reviewer';
 END IF;
 IF enrolled IS NULL AND TG_NARGS > 0 AND (SELECT kind FROM dataset) = 'production' THEN
  RAISE EXCEPTION 'This decision needs an authenticated reviewer';
 END IF;
 NEW.login := enrolled;  -- Never taken from the caller.
 RETURN NEW;
END $$;
CREATE TRIGGER mapping_review_login BEFORE INSERT ON mapping_review FOR EACH ROW EXECUTE FUNCTION stamp_login();
CREATE TRIGGER law_link_review_login BEFORE INSERT ON law_link_review FOR EACH ROW EXECUTE FUNCTION stamp_login();
-- A reviewer may add a decision but holds no rights on approved_mapping, so its upkeep runs as the owner.
ALTER FUNCTION apply_review() SECURITY DEFINER;
-- Any login can create temporary tables, and those are searched first by default. Without a fixed path a
-- reviewer could shadow the tables these checks read.
ALTER FUNCTION apply_review() SET search_path = public, pg_temp;
ALTER FUNCTION stamp_login() SET search_path = public, pg_temp;
ALTER FUNCTION check_law_link_review() SET search_path = public, pg_temp;

-- 2. Settling a contested record. Each decision covers every competing content at one moment in the
-- source's order. Content that arrives later, or a new sighting, is not covered and reopens the question.
CREATE TABLE contested_resolution (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 accepted bigint NOT NULL REFERENCES provenance, kept bigint NOT NULL REFERENCES provenance,
 rejected bigint[] NOT NULL CHECK (cardinality(rejected) > 0),
 basis text NOT NULL CHECK (basis IN ('source_version','retrieval')), order_at timestamptz NOT NULL,
 evidence_url text NOT NULL, rationale text NOT NULL CHECK (length(btrim(rationale)) >= 10),
 reviewer_id bigint NOT NULL REFERENCES reviewer, login text, decided_at timestamptz NOT NULL DEFAULT now(),
 CHECK (kept <> ALL (rejected)), CHECK (accepted = kept OR accepted = ANY (rejected))
);
CREATE INDEX ON contested_resolution(kept);
CREATE TRIGGER contested_resolution_fixed BEFORE UPDATE OR DELETE ON contested_resolution
 FOR EACH ROW EXECUTE FUNCTION refuse_change();
CREATE TRIGGER contested_resolution_login BEFORE INSERT ON contested_resolution
 FOR EACH ROW EXECUTE FUNCTION stamp_login('required');

-- Conflicts still open against the content now accepted.
CREATE VIEW open_conflict AS
SELECT e.id, e.previous, e.observed, e.basis, CASE e.basis WHEN 'source_version' THEN e.source_version ELSE e.seen_at END AS order_at
FROM revision_event e JOIN provenance p ON p.id = e.previous
WHERE e.outcome = 'conflict'
 AND CASE e.basis WHEN 'source_version' THEN e.source_version = p.source_version ELSE e.seen_at = p.last_seen_at END
 AND NOT EXISTS (SELECT 1 FROM revision_event n WHERE n.previous = p.id AND n.outcome = 'revised' AND n.id > e.id)
 AND NOT EXISTS (SELECT 1 FROM contested_resolution r WHERE r.kept = e.previous AND e.observed = ANY (r.rejected) AND r.basis = e.basis
  AND r.order_at = CASE e.basis WHEN 'source_version' THEN e.source_version ELSE e.seen_at END);
CREATE OR REPLACE VIEW contested_record AS
SELECT p.id AS evidence, p.record_type, p.native_id FROM provenance p WHERE EXISTS (SELECT 1 FROM open_conflict c WHERE c.previous = p.id);

CREATE FUNCTION check_resolution() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE k text;
BEGIN
 IF NOT EXISTS (SELECT 1 FROM open_conflict WHERE previous = NEW.accepted) THEN RAISE EXCEPTION 'This record is not contested'; END IF;
 -- All open alternatives must be named, or adopting one would silently settle the others.
 IF ARRAY(SELECT DISTINCT x FROM unnest(NEW.rejected || NEW.kept) x ORDER BY 1) IS DISTINCT FROM
    ARRAY(SELECT previous FROM open_conflict WHERE previous = NEW.accepted UNION SELECT observed FROM open_conflict WHERE previous = NEW.accepted ORDER BY 1)
    OR EXISTS (SELECT 1 FROM open_conflict WHERE previous = NEW.accepted AND (basis, order_at) IS DISTINCT FROM (NEW.basis, NEW.order_at)) THEN
  RAISE EXCEPTION 'The evidence changed since it was read';
 END IF;
 SELECT kind INTO k FROM dataset;
 IF NEW.evidence_url !~ (CASE k WHEN 'synthetic' THEN '^https://example\.invalid/'
    ELSE '^https://([a-z0-9-]+\.)*(gov|mil)/' END) THEN
  RAISE EXCEPTION 'Cite the official source that settles this record';
 END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION check_resolution() SET search_path = public, pg_temp;
CREATE TRIGGER contested_resolution_check BEFORE INSERT ON contested_resolution
 FOR EACH ROW EXECUTE FUNCTION check_resolution();

-- A reviewer decides; the loader applies. Until an adopted content is applied the record stays held out.
ALTER TABLE revision_event DROP CONSTRAINT revision_event_basis_check,
 ADD CHECK (basis IN ('first','source_version','source_period','retrieval','review')),
 ADD COLUMN resolution_id bigint REFERENCES contested_resolution, ADD CHECK ((basis = 'review') = (resolution_id IS NOT NULL));

ALTER VIEW quality_check RENAME TO quality_check_v8;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v8
UNION ALL SELECT 'settled_conflicts', 'Conflicting records settled by a reviewer', (SELECT count(*) FROM contested_resolution), 'flagged'
UNION ALL SELECT 'unauthenticated_reviews', 'Approvals in force whose reviewer was not authenticated',
 (SELECT count(*) FROM approved_mapping m JOIN mapping_review r ON r.id = m.review_id WHERE r.login IS NULL)
 + (SELECT count(*) FROM law_account_link l JOIN law_link_review r ON r.id = l.review_id WHERE l.status = 'approved' AND r.login IS NULL), 'flagged';
