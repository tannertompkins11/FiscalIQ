-- A refresh that was tried and could not be accepted, kept apart from the last valid record. Nothing here
-- changes a stored record or a total. Until now only a count by reason was kept, so a stored record whose
-- newest reading had failed looked just like a current one.

CREATE TABLE withheld_refresh (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, run_id bigint NOT NULL REFERENCES ingest_run,
 record_type text NOT NULL CHECK (record_type IN ('award_window', 'award_funding', 'recipient_profile', 'recipient_family', 'fund_code_listing')),
 native_id text NOT NULL CHECK (btrim(native_id) <> ''), reason text NOT NULL CHECK (reason ~ '^[a-z]+(_[a-z]+)*$'),
 page_id bigint NOT NULL REFERENCES source_page, observed_at timestamptz NOT NULL,
 UNIQUE (record_type, native_id, reason, observed_at),
 CHECK (record_type <> 'award_window' OR native_id ~ '^[A-Z0-9]{12}:\d{4}-\d{2}-\d{2}:\d{4}-\d{2}-\d{2}$')
);
CREATE INDEX ON withheld_refresh(record_type, native_id, observed_at);
CREATE TRIGGER withheld_refresh_fixed BEFORE UPDATE OR DELETE ON withheld_refresh FOR EACH ROW EXECUTE FUNCTION refuse_change();

-- Records whose newest reading was withheld. A record leaves this list only when a complete reading of it
-- happened later, whatever order the files were loaded in. A complete listing of a longer range also counts
-- for the dates inside it. 'earlier_snapshot': an older valid record is stored and still in use.
-- 'never_loaded': there is none, so nothing is shown for it.
CREATE VIEW refresh_standing AS
WITH seen AS MATERIALIZED (
 SELECT k.record_type, k.native_id, greatest(
  (SELECT max(p.last_seen_at) FROM provenance p WHERE p.source = 'USAspending' AND p.record_type = k.record_type AND p.native_id = k.native_id),
  CASE WHEN k.record_type = 'award_window' THEN (SELECT max(p.last_seen_at) FROM award_window a JOIN provenance p ON p.id = a.evidence
   WHERE a.recipient_uei = split_part(k.native_id, ':', 1) AND a.start_date <= split_part(k.native_id, ':', 2)::date
    AND a.end_date >= split_part(k.native_id, ':', 3)::date) END) AS last_valid_at
 FROM (SELECT DISTINCT record_type, native_id FROM withheld_refresh) k
)
SELECT DISTINCT ON (w.record_type, w.native_id) w.record_type, w.native_id, w.reason, w.observed_at AS withheld_at, s.last_valid_at,
 CASE WHEN s.last_valid_at IS NULL THEN 'never_loaded' ELSE 'earlier_snapshot' END AS standing,
 count(*) OVER (PARTITION BY w.record_type, w.native_id) AS attempts, w.page_id
FROM withheld_refresh w JOIN seen s USING (record_type, native_id)
WHERE s.last_valid_at IS NULL OR s.last_valid_at <= w.observed_at
ORDER BY w.record_type, w.native_id, w.observed_at DESC, w.id DESC;

-- The same, for records an organization's approved identifiers reach. Unapproved recipients stay out.
CREATE VIEW organization_refresh AS
SELECT o.org_id, r.* FROM refresh_standing r JOIN LATERAL (
 SELECT DISTINCT c.org_id FROM contract_action c WHERE r.record_type = 'award_funding' AND c.award_id = r.native_id
 UNION
 SELECT a.org_id FROM approved_mapping a WHERE r.record_type = 'recipient_profile' AND a.scheme = 'uei' AND a.identifier = r.native_id
 UNION
 SELECT a.org_id FROM approved_mapping a WHERE r.record_type = 'recipient_family' AND a.scheme = 'uei' AND a.identifier = split_part(r.native_id, ':', 1)
  GROUP BY a.org_id HAVING range_agg(a.period) @> CASE WHEN r.record_type = 'recipient_family'
   THEN daterange(make_date(split_part(r.native_id, ':', 2)::int, 1, 1), make_date(split_part(r.native_id, ':', 2)::int + 1, 1, 1)) END
 UNION
 SELECT a.org_id FROM approved_mapping a WHERE r.record_type = 'award_window' AND a.scheme = 'uei' AND a.identifier = split_part(r.native_id, ':', 1)
  GROUP BY a.org_id HAVING range_agg(a.period) @> CASE WHEN r.record_type = 'award_window'
   THEN daterange(split_part(r.native_id, ':', 2)::date, split_part(r.native_id, ':', 3)::date, '[]') END
 UNION
 SELECT DISTINCT f.org_id FROM funding_line f WHERE r.record_type = 'fund_code_listing' AND f.fund_code = r.native_id
) o ON true;

ALTER VIEW quality_check RENAME TO quality_check_v22;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v22
UNION ALL SELECT 'refresh_earlier_snapshot', 'Records still shown from an earlier reading, because the newest one could not be accepted',
 (SELECT count(*) FROM refresh_standing WHERE standing = 'earlier_snapshot'), 'flagged'
UNION ALL SELECT 'refresh_never_loaded', 'Records requested but never accepted, because the source did not show them to be complete',
 (SELECT count(*) FROM refresh_standing WHERE standing = 'never_loaded'), 'excluded';
