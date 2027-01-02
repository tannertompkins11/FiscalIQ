-- Revisioned ingestion, reviewed entity mappings and derived reporting facts.
-- The baseline fact tables required an org_id at load time. That forced a mapping decision during
-- ingestion. They are replaced by source-keyed tables plus views of the same name, so approving or
-- revoking a mapping changes every total at once and an unapproved record can never be counted.
DO $$
DECLARE t text; n bigint;
BEGIN
 FOREACH t IN ARRAY ARRAY['mapping','lobbying_topic','lobbying','pac_giving','affiliation','pac',
                          'contract_action','legislation','organization','provenance'] LOOP
  EXECUTE format('SELECT count(*) FROM %I', t) INTO n;
  IF n > 0 THEN RAISE EXCEPTION 'Baseline table % holds % rows; migrate them manually', t, n; END IF;
 END LOOP;
END $$;
DROP TABLE mapping, lobbying_topic, lobbying, pac_giving, affiliation, pac, contract_action, legislation;

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- One database holds one kind of data, permanently.
CREATE TABLE dataset (
 singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
 kind text NOT NULL CHECK (kind IN ('synthetic','production')),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END $$;
CREATE TRIGGER dataset_fixed BEFORE UPDATE OR DELETE ON dataset
 FOR EACH ROW EXECUTE FUNCTION refuse_change();

CREATE TABLE ingest_run (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 source text NOT NULL, scope jsonb NOT NULL, capture_sha256 text NOT NULL,
 status text NOT NULL DEFAULT 'running' CHECK (status IN ('running','succeeded','failed')),
 started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
 inserted integer NOT NULL DEFAULT 0, revised integer NOT NULL DEFAULT 0,
 unchanged integer NOT NULL DEFAULT 0, stale integer NOT NULL DEFAULT 0,
 excluded jsonb NOT NULL DEFAULT '{}', error text,
 CHECK ((status='running') = (finished_at IS NULL)), CHECK ((status='failed') = (error IS NOT NULL))
);

ALTER TABLE provenance
 ADD COLUMN record_type text NOT NULL,
 ADD COLUMN run_id bigint REFERENCES ingest_run,
 ADD COLUMN projection jsonb NOT NULL,
 ADD COLUMN last_seen_at timestamptz NOT NULL,
 DROP CONSTRAINT provenance_source_native_id_revision_key,
 ADD UNIQUE (source, record_type, native_id, revision),
 ADD CHECK (last_seen_at >= retrieved_at);

-- A URL decides which kind of record this is, so fixtures cannot enter production or vice versa.
CREATE FUNCTION check_provenance_kind() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE k text; fictional boolean;
BEGIN
 SELECT kind INTO k FROM dataset;
 IF k IS NULL THEN RAISE EXCEPTION 'Dataset kind has not been initialized'; END IF;
 fictional := NEW.public_url LIKE 'https://example.invalid/%';
 IF (k = 'synthetic') <> fictional THEN
  RAISE EXCEPTION 'Provenance does not belong in a % dataset', k;
 END IF;
 IF NOT fictional AND NEW.public_url !~
   '^https://(lda\.gov|api\.open\.fec\.gov|api\.congress\.gov|api\.usaspending\.gov)/' THEN
  RAISE EXCEPTION 'Not an official source URL';
 END IF;
 IF NEW.public_url ~* '[?&](api_key|token|key)=' THEN
  RAISE EXCEPTION 'Credentials are not allowed in provenance URLs';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER provenance_kind BEFORE INSERT ON provenance
 FOR EACH ROW EXECUTE FUNCTION check_provenance_kind();
-- An observed revision is immutable; only the date it was last seen moves, and only forward.
CREATE FUNCTION check_provenance_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF to_jsonb(NEW) - 'last_seen_at' <> to_jsonb(OLD) - 'last_seen_at'
    OR NEW.last_seen_at < OLD.last_seen_at THEN
  RAISE EXCEPTION 'Provenance is append-only';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER provenance_update BEFORE UPDATE ON provenance
 FOR EACH ROW EXECUTE FUNCTION check_provenance_update();
CREATE TRIGGER provenance_delete BEFORE DELETE ON provenance
 FOR EACH ROW EXECUTE FUNCTION refuse_change();

-- Which revision was accepted, when and by which run.
CREATE TABLE revision_event (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 run_id bigint NOT NULL REFERENCES ingest_run,
 previous bigint REFERENCES provenance, observed bigint NOT NULL REFERENCES provenance,
 outcome text NOT NULL CHECK (outcome IN ('inserted','revised','stale')),
 at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON revision_event(observed);
CREATE TRIGGER revision_event_fixed BEFORE UPDATE OR DELETE ON revision_event
 FOR EACH ROW EXECUTE FUNCTION refuse_change();

-- Source records. Each row is the accepted revision; every other revision stays in provenance.
CREATE TABLE award_action (
 transaction_id text PRIMARY KEY, award_id text NOT NULL,
 recipient_uei text NOT NULL CHECK (recipient_uei ~ '^[A-Z0-9]{12}$'),
 awarding_agency text NOT NULL, action_date date NOT NULL, modification text NOT NULL,
 obligation numeric(18,2) NOT NULL, evidence bigint NOT NULL REFERENCES provenance
);
CREATE INDEX ON award_action(recipient_uei, action_date);

CREATE TABLE lda_filing (
 filing_uuid text PRIMARY KEY, registrant_id text NOT NULL, client_id text NOT NULL,
 filing_type text NOT NULL, filing_year integer NOT NULL, quarter integer NOT NULL
  CHECK (quarter BETWEEN 1 AND 4),
 quarter_end date NOT NULL GENERATED ALWAYS AS
  ((make_date(filing_year, 1, 1) + make_interval(months => quarter*3))::date - 1) STORED,
 amendment boolean NOT NULL, posted_at timestamptz NOT NULL,
 amount_kind text NOT NULL CHECK (amount_kind IN ('in_house_expense','outside_income','not_reported')),
 amount numeric(18,2) CHECK (amount >= 0), evidence bigint NOT NULL REFERENCES provenance,
 CHECK ((amount IS NULL) = (amount_kind = 'not_reported'))
);
CREATE INDEX ON lda_filing(client_id, registrant_id, filing_year, quarter);
CREATE TABLE lda_issue (
 filing_uuid text REFERENCES lda_filing ON DELETE CASCADE, topic text, PRIMARY KEY (filing_uuid, topic)
);
CREATE TABLE lda_bill_citation (
 filing_uuid text REFERENCES lda_filing ON DELETE CASCADE, bill_id text, citation text NOT NULL,
 congress_stated boolean NOT NULL, PRIMARY KEY (filing_uuid, bill_id)
);
CREATE INDEX ON lda_bill_citation(bill_id);

CREATE TABLE fec_committee (
 committee_id text PRIMARY KEY CHECK (committee_id ~ '^C[0-9]{8}$'), name text NOT NULL,
 cycle integer NOT NULL, committee_type text NOT NULL, designation text, organization_type text, connected_organization text,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE fec_report (
 report_id text PRIMARY KEY, committee_id text NOT NULL REFERENCES fec_committee,
 file_number bigint NOT NULL, report_type text NOT NULL, report_year integer NOT NULL,
 coverage_start date NOT NULL, coverage_end date NOT NULL CHECK (coverage_end >= coverage_start),
 most_recent boolean NOT NULL, contributions_reported numeric(18,2) NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE INDEX ON fec_report(committee_id, file_number);
CREATE TABLE fec_disbursement (
 sub_id text PRIMARY KEY, committee_id text NOT NULL REFERENCES fec_committee,
 recipient_committee_id text NOT NULL CHECK (recipient_committee_id ~ '^C[0-9]{8}$'),
 candidate_id text, file_number bigint NOT NULL, transaction_id text NOT NULL,
 paid_on date NOT NULL, amount numeric(18,2) NOT NULL, memo boolean NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE INDEX ON fec_disbursement(committee_id, paid_on);
CREATE INDEX ON fec_disbursement(recipient_committee_id);

CREATE TABLE legislation (
 bill_id text PRIMARY KEY CHECK (bill_id ~ '^[0-9]{2,3}-(hr|s|hjres|sjres|hconres|sconres|hres|sres)-[0-9]+$'),
 title text NOT NULL, introduced date NOT NULL, policy_area text, law_number text,
 latest_action_on date, latest_action text, evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE legislation_committee (
 bill_id text REFERENCES legislation ON DELETE CASCADE, system_code text, name text NOT NULL,
 chamber text NOT NULL, PRIMARY KEY (bill_id, system_code)
);

-- Names as reported by the source, for reviewers and labels.
CREATE TABLE source_entity (
 scheme text NOT NULL CHECK (scheme IN ('uei','lda_client','fec_committee')),
 identifier text NOT NULL, name text, evidence bigint NOT NULL REFERENCES provenance,
 PRIMARY KEY (scheme, identifier)
);

-- Entity resolution. Proposals are machine output; only an unrevoked human approval counts.
ALTER TABLE organization DROP COLUMN uei, DROP COLUMN evidence,
 ADD CHECK (id ~ '^[a-z0-9][a-z0-9-]*$'),
 ADD CHECK (sector IN ('Defense','Healthcare','Technology','Energy'));
CREATE TABLE organization_alias (
 org_id text REFERENCES organization, alias text, PRIMARY KEY (org_id, alias)
);
CREATE TABLE mapping_proposal (
 scheme text, identifier text, org_id text REFERENCES organization,
 score numeric(4,3) NOT NULL CHECK (score BETWEEN 0 AND 1), method text NOT NULL,
 features jsonb NOT NULL, observed_name text NOT NULL, proposed_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (scheme, identifier, org_id), FOREIGN KEY (scheme, identifier) REFERENCES source_entity
);
CREATE TABLE reviewer (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 name text NOT NULL UNIQUE CHECK (length(btrim(name)) >= 3), role text NOT NULL
);
CREATE TABLE mapping_review (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 scheme text NOT NULL, identifier text NOT NULL, org_id text NOT NULL REFERENCES organization,
 decision text NOT NULL CHECK (decision IN ('approved','rejected','revoked')),
 relation text CHECK (relation IN ('same_entity','subsidiary','connected_pac')),
 valid_from date, valid_to date, reviewer_id bigint NOT NULL REFERENCES reviewer,
 evidence_url text NOT NULL CHECK (evidence_url ~ '^https://'),
 rationale text NOT NULL CHECK (length(btrim(rationale)) >= 10), observed_name text NOT NULL,
 revokes bigint UNIQUE REFERENCES mapping_review, decided_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY (scheme, identifier) REFERENCES source_entity,
 CHECK ((decision = 'approved') = (relation IS NOT NULL AND valid_from IS NOT NULL)),
 CHECK ((decision = 'revoked') = (revokes IS NOT NULL)),
 CHECK (valid_to IS NULL OR valid_to >= valid_from),
 CHECK ((scheme = 'fec_committee') = (relation = 'connected_pac'))
);
CREATE TRIGGER mapping_review_fixed BEFORE UPDATE OR DELETE ON mapping_review
 FOR EACH ROW EXECUTE FUNCTION refuse_change();

CREATE TABLE approved_mapping (
 review_id bigint PRIMARY KEY REFERENCES mapping_review,
 scheme text NOT NULL, identifier text NOT NULL, org_id text NOT NULL, relation text NOT NULL,
 period daterange NOT NULL,
 -- A committee may be connected to several organizations; a recipient or client belongs to one.
 EXCLUDE USING gist (scheme WITH =, identifier WITH =, period WITH &&) WHERE (scheme <> 'fec_committee'),
 EXCLUDE USING gist (scheme WITH =, identifier WITH =, org_id WITH =, period WITH &&)
);
-- Kept in step with the append-only review log by the database, not by callers.
CREATE FUNCTION apply_review() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target mapping_review;
BEGIN
 IF NEW.decision = 'approved' THEN
  INSERT INTO approved_mapping VALUES (NEW.id, NEW.scheme, NEW.identifier, NEW.org_id, NEW.relation,
   daterange(NEW.valid_from, NEW.valid_to, '[]'));
 ELSIF NEW.decision = 'revoked' THEN
  SELECT * INTO target FROM mapping_review WHERE id = NEW.revokes;
  IF target.decision <> 'approved' OR (target.scheme, target.identifier, target.org_id)
     IS DISTINCT FROM (NEW.scheme, NEW.identifier, NEW.org_id) THEN
   RAISE EXCEPTION 'A revocation must name a matching approval';
  END IF;
  DELETE FROM approved_mapping WHERE review_id = NEW.revokes;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER mapping_review_apply AFTER INSERT ON mapping_review
 FOR EACH ROW EXECUTE FUNCTION apply_review();
CREATE FUNCTION guard_approved_mapping() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF pg_trigger_depth() < 2 THEN RAISE EXCEPTION 'approved_mapping follows mapping_review only'; END IF;
 RETURN coalesce(NEW, OLD);
END $$;
CREATE TRIGGER approved_mapping_guard BEFORE INSERT OR UPDATE OR DELETE ON approved_mapping
 FOR EACH ROW EXECUTE FUNCTION guard_approved_mapping();

-- Analyst links that no source record states directly.
CREATE TABLE mapping (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 filing_id text REFERENCES lda_filing, bill_id text REFERENCES legislation,
 program_id text REFERENCES program, transaction_id text REFERENCES award_action,
 kind text NOT NULL CHECK (kind IN ('documented','inferred')),
 confidence numeric(4,3) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
 rationale text NOT NULL, evidence bigint NOT NULL REFERENCES provenance,
 CHECK (num_nonnulls(filing_id,bill_id,program_id,transaction_id)=2),
 CHECK ((filing_id IS NOT NULL AND bill_id IS NOT NULL)
     OR (bill_id IS NOT NULL AND program_id IS NOT NULL)
     OR (program_id IS NOT NULL AND transaction_id IS NOT NULL))
);
