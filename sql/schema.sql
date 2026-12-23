BEGIN;
CREATE TABLE provenance (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 source text NOT NULL CHECK (source IN ('LDA','FEC','Congress','USAspending','review','fixture')),
 native_id text NOT NULL, revision text NOT NULL,
 public_url text NOT NULL, retrieved_at timestamptz NOT NULL DEFAULT now(),
 payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
 UNIQUE(source,native_id,revision)
);
-- Canonical facts below reference one accepted revision. Keep superseded metadata above.
CREATE TABLE organization (
 id text PRIMARY KEY, name text NOT NULL, sector text NOT NULL, uei text UNIQUE,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE pac (
 fec_id text PRIMARY KEY, name text NOT NULL, evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE affiliation (
 pac_id text REFERENCES pac, org_id text REFERENCES organization,
 valid_from date NOT NULL, valid_to date CHECK(valid_to>=valid_from),
 evidence bigint NOT NULL REFERENCES provenance,
 PRIMARY KEY(pac_id,org_id,valid_from)
);
CREATE TABLE pac_giving (
 transaction_id text PRIMARY KEY, pac_id text NOT NULL REFERENCES pac,
 recipient_committee text NOT NULL, paid_on date NOT NULL,
 amount numeric(18,2) NOT NULL, evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE lobbying (
 filing_id text PRIMARY KEY, org_id text NOT NULL REFERENCES organization,
 quarter_end date NOT NULL, in_house_expense numeric(18,2),
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE lobbying_topic (
 filing_id text REFERENCES lobbying, topic text, PRIMARY KEY(filing_id,topic)
);
CREATE TABLE legislation (
 bill_id text PRIMARY KEY, title text NOT NULL, introduced date NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE program (
 id text PRIMARY KEY, agency text NOT NULL, name text NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE program_funding (
 id text PRIMARY KEY, program_id text NOT NULL REFERENCES program,
 fiscal_year integer NOT NULL, budget_authority numeric(18,2) NOT NULL,
 evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE contract_action (
 transaction_id text PRIMARY KEY, award_id text NOT NULL,
 org_id text NOT NULL REFERENCES organization, action_date date NOT NULL,
 obligation numeric(18,2) NOT NULL, evidence bigint NOT NULL REFERENCES provenance
);
CREATE INDEX action_calendar ON contract_action(org_id, action_date);
CREATE TABLE mapping (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 filing_id text REFERENCES lobbying, bill_id text REFERENCES legislation,
 program_id text REFERENCES program, transaction_id text REFERENCES contract_action,
 kind text NOT NULL CHECK(kind IN ('documented','inferred')),
 confidence numeric(4,3) NOT NULL CHECK(confidence BETWEEN 0 AND 1),
 rationale text NOT NULL, evidence bigint NOT NULL REFERENCES provenance,
 CHECK(num_nonnulls(filing_id,bill_id,program_id,transaction_id)=2),
 CHECK((filing_id IS NOT NULL AND bill_id IS NOT NULL)
    OR (bill_id IS NOT NULL AND program_id IS NOT NULL)
    OR (program_id IS NOT NULL AND transaction_id IS NOT NULL))
);
COMMIT;
