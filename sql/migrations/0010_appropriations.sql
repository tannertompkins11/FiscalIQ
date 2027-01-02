-- Annual appropriations. The enacted text states an amount and a period of availability under a heading,
-- but not an account symbol. The Treasury account listing states symbols and availability years, but not a
-- law. Neither proves the link alone, so a person supplies an official crosswalk that states it.
-- The amount enacted is never added to, or divided by, what any award or account obligated.

ALTER TABLE provenance DROP CONSTRAINT provenance_source_check,
 ADD CHECK (source IN ('LDA','FEC','Congress','USAspending','GovInfo','review','fixture'));
CREATE OR REPLACE FUNCTION check_provenance_kind() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE k text; fictional boolean;
BEGIN
 SELECT kind INTO k FROM dataset;
 IF k IS NULL THEN RAISE EXCEPTION 'Dataset kind has not been initialized'; END IF;
 fictional := NEW.public_url LIKE 'https://example.invalid/%';
 IF (k = 'synthetic') <> fictional THEN
  RAISE EXCEPTION 'Provenance does not belong in a % dataset', k;
 END IF;
 IF NOT fictional AND NEW.public_url !~
   '^https://(lda\.gov|api\.open\.fec\.gov|api\.congress\.gov|api\.usaspending\.gov|www\.govinfo\.gov)/' THEN
  RAISE EXCEPTION 'Not an official source URL';
 END IF;
 IF NEW.public_url ~* '[?&](api_key|token|key)=' THEN
  RAISE EXCEPTION 'Credentials are not allowed in provenance URLs';
 END IF;
 RETURN NEW;
END $$;

-- 1. Paragraphs of an enacted law that appropriate money, exactly as read from the text.
CREATE TABLE law_text (
 law_id text PRIMARY KEY CHECK (law_id ~ '^[0-9]{2,3}-[0-9]+$'), evidence bigint NOT NULL REFERENCES provenance
);
CREATE TABLE law_provision (
 law_id text REFERENCES law_text ON DELETE CASCADE, provision_key text CHECK (provision_key ~ '^[0-9a-f]{16}$'),
 position integer NOT NULL, division text, title text, agency text, heading text NOT NULL, statute_page text NOT NULL,
 fiscal_year integer, amount numeric(18,2) CHECK (amount > 0),
 first_year integer, last_year integer CHECK (last_year >= first_year), no_year boolean NOT NULL,
 -- Why the text cannot be tied to one amount and one period. Null means it can.
 held text CHECK (held IN ('fiscal_year_not_stated','several_amounts','several_periods','advance','limitation')),
 -- The same words, ignoring case and punctuation. Compared only to order the review queue.
 title_key text NOT NULL GENERATED ALWAYS AS (trim(regexp_replace(lower(heading), '[^a-z0-9]+', ' ', 'g'))) STORED,
 excerpt text NOT NULL, PRIMARY KEY (law_id, provision_key),
 CHECK (held IS NOT NULL OR (fiscal_year IS NOT NULL AND amount IS NOT NULL AND first_year IS NOT NULL)),
 CHECK (NOT (no_year AND last_year IS NOT NULL))
);
-- 2. Treasury account symbols. The definition is kept apart from yearly amounts, so a routine update of
-- the amounts does not reopen a review.
CREATE TABLE treasury_account (
 treasury_account text PRIMARY KEY, federal_account text NOT NULL CHECK (federal_account ~ '^[0-9]{3}-[0-9]{4}$'),
 title text NOT NULL, agency text NOT NULL, first_year integer, last_year integer CHECK (last_year >= first_year),
 title_key text NOT NULL GENERATED ALWAYS AS (trim(regexp_replace(lower(title), '[^a-z0-9]+', ' ', 'g'))) STORED,
 evidence bigint NOT NULL REFERENCES provenance, CHECK ((first_year IS NULL) = (last_year IS NULL))
);
CREATE INDEX ON treasury_account(federal_account);
CREATE TABLE treasury_account_year (
 account_year_id text PRIMARY KEY, treasury_account text NOT NULL, fiscal_year integer NOT NULL,
 budgetary_resources numeric(18,2) NOT NULL, obligated numeric(18,2) NOT NULL, evidence bigint NOT NULL REFERENCES provenance,
 UNIQUE (treasury_account, fiscal_year)
);

-- 3. Pairs whose stated availability agrees. This is a filter, not evidence: many accounts share a period.
CREATE VIEW appropriation_pair AS
SELECT p.law_id, p.provision_key, a.treasury_account, a.federal_account, p.heading, p.agency, p.amount, p.fiscal_year,
 p.first_year, p.last_year, p.statute_page, p.division, p.title, p.excerpt, a.title AS account_title, a.agency AS account_agency,
 t.evidence AS text_evidence, a.evidence AS account_evidence, e.evidence AS law_evidence, e.enacted_on, e.title AS law_title,
 p.title_key = a.title_key AS same_title
FROM law_provision p JOIN law_text t USING (law_id) JOIN enacted_law e USING (law_id)
JOIN treasury_account a ON p.no_year = (a.first_year IS NULL) AND (p.no_year OR (a.first_year, a.last_year) = (p.first_year, p.last_year))
WHERE p.held IS NULL;

CREATE TABLE appropriation_review (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 law_id text NOT NULL, provision_key text NOT NULL, treasury_account text NOT NULL,
 decision text NOT NULL CHECK (decision IN ('approved','rejected','withdrawn')),
 crosswalk_url text, crosswalk_locator text CHECK (length(btrim(crosswalk_locator)) >= 3),
 rationale text NOT NULL CHECK (length(btrim(rationale)) >= 10), reviewer_id bigint NOT NULL REFERENCES reviewer, login text,
 text_evidence bigint NOT NULL REFERENCES provenance, account_evidence bigint NOT NULL REFERENCES provenance,
 law_evidence bigint NOT NULL REFERENCES provenance, source_event bigint NOT NULL REFERENCES revision_event,
 decided_at timestamptz NOT NULL DEFAULT now(),
 CHECK (decision <> 'approved' OR (crosswalk_url IS NOT NULL AND crosswalk_locator IS NOT NULL))
);
CREATE INDEX ON appropriation_review(law_id, provision_key, treasury_account, id DESC);
CREATE TRIGGER appropriation_review_fixed BEFORE UPDATE OR DELETE ON appropriation_review
 FOR EACH ROW EXECUTE FUNCTION refuse_change();
CREATE TRIGGER appropriation_review_login BEFORE INSERT ON appropriation_review
 FOR EACH ROW EXECUTE FUNCTION stamp_login('required');

-- Only reviewed pairs, with the standing of the latest decision.
CREATE VIEW appropriation_link AS
SELECT p.*, r.id AS review_id, r.crosswalk_url, r.crosswalk_locator, latest.source_event,
 CASE WHEN EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence IN (p.text_evidence, p.account_evidence, p.law_evidence)) THEN 'contested'
  WHEN r.decision IN ('rejected','withdrawn') THEN r.decision
  WHEN (r.text_evidence, r.account_evidence, r.law_evidence, r.source_event)
    IS DISTINCT FROM (p.text_evidence, p.account_evidence, p.law_evidence, latest.source_event) THEN 'review_outdated'
  ELSE 'approved' END AS status
FROM (SELECT DISTINCT ON (law_id, provision_key, treasury_account) * FROM appropriation_review
  ORDER BY law_id, provision_key, treasury_account, id DESC) r
JOIN appropriation_pair p USING (law_id, provision_key, treasury_account)
CROSS JOIN LATERAL (SELECT max(id) AS source_event FROM revision_event
 WHERE observed IN (p.text_evidence, p.account_evidence, p.law_evidence) AND outcome IN ('inserted','revised')) latest;

CREATE FUNCTION check_appropriation_review() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE pair appropriation_pair; latest bigint; k text;
BEGIN
 -- One decision at a time per paragraph, so two approvals cannot both pass the check below.
 PERFORM pg_advisory_xact_lock(hashtext('fiscaliq.appropriation.' || NEW.law_id || NEW.provision_key));
 SELECT * INTO pair FROM appropriation_pair p
  WHERE (p.law_id, p.provision_key, p.treasury_account) = (NEW.law_id, NEW.provision_key, NEW.treasury_account);
 IF NOT FOUND THEN RAISE EXCEPTION 'The enacted text and this account do not state the same period of availability'; END IF;
 SELECT max(id) INTO latest FROM revision_event
  WHERE observed IN (pair.text_evidence, pair.account_evidence, pair.law_evidence) AND outcome IN ('inserted','revised');
 IF (NEW.text_evidence, NEW.account_evidence, NEW.law_evidence, NEW.source_event)
    IS DISTINCT FROM (pair.text_evidence, pair.account_evidence, pair.law_evidence, latest) THEN
  RAISE EXCEPTION 'The evidence changed since it was read';
 END IF;
 IF NEW.decision = 'withdrawn' AND NOT EXISTS (SELECT 1 FROM appropriation_link l WHERE l.status IN ('approved','review_outdated')
   AND (l.law_id, l.provision_key, l.treasury_account) = (NEW.law_id, NEW.provision_key, NEW.treasury_account)) THEN
  RAISE EXCEPTION 'There is no approval to withdraw';
 END IF;
 IF NEW.decision <> 'approved' THEN RETURN NEW; END IF;
 IF EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence IN (pair.text_evidence, pair.account_evidence, pair.law_evidence)) THEN
  RAISE EXCEPTION 'This link cannot be approved: contested';
 END IF;
 IF EXISTS (SELECT 1 FROM appropriation_link l WHERE l.status = 'approved' AND l.treasury_account <> NEW.treasury_account
   AND (l.law_id, l.provision_key) = (NEW.law_id, NEW.provision_key)) THEN
  RAISE EXCEPTION 'Another account is already approved for this paragraph';
 END IF;
 SELECT kind INTO k FROM dataset;
 -- The law itself does not state a symbol, so it cannot serve as its own crosswalk.
 IF NEW.crosswalk_url !~ (CASE k WHEN 'synthetic' THEN '^https://example\.invalid/' ELSE
   '^https://((www\.)?govinfo\.gov/content/pkg/BUDGET-[0-9]{4}-APP/|www\.whitehouse\.gov/(omb|wp-content/uploads)/|(tfx|fiscal|www\.fiscal)\.treasury\.gov/|apportionment-public\.max\.gov/)' END) THEN
  RAISE EXCEPTION 'Cite an official budget or Treasury source that states this account';
 END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION check_appropriation_review() SET search_path = public, pg_temp;
CREATE TRIGGER appropriation_review_check BEFORE INSERT ON appropriation_review
 FOR EACH ROW EXECUTE FUNCTION check_appropriation_review();

-- 4. Appropriations open for new obligations in a year, for accounts behind an organization's awards.
-- Awards state a federal account but not a Treasury account, so no award amount is attributed to a law here.
CREATE VIEW organization_appropriation AS
SELECT f.org_id, f.fiscal_year, l.law_id, l.provision_key, l.treasury_account, l.federal_account, l.amount, l.fiscal_year AS enacted_for,
 l.first_year, l.last_year, l.heading, l.division, l.title, l.statute_page, l.excerpt, l.law_title, l.enacted_on, l.account_title,
 l.crosswalk_url, l.crosswalk_locator, l.review_id, p.public_url AS text_url
FROM (SELECT DISTINCT org_id, fiscal_year, federal_account FROM funding_line) f JOIN appropriation_link l USING (federal_account)
JOIN provenance p ON p.id = l.text_evidence
WHERE l.status = 'approved' AND l.first_year <= f.fiscal_year AND (l.last_year IS NULL OR f.fiscal_year <= l.last_year);

-- 5. Evidence graph and quality checks, extended.
ALTER VIEW graph_record RENAME TO graph_record_v8;
CREATE VIEW graph_record AS
SELECT g.*, NULL::bigint AS appropriation_review_id FROM graph_record_v8 g
UNION ALL
SELECT 'law', l.law_id, 'federal_account', l.federal_account, 'appropriation', 'reviewed', NULL, NULL, NULL, NULL,
 format('The act provides %s under "%s" (%s), %s. A reviewer matched the paragraph to Treasury account %s using an official crosswalk. The law does not state the account, and no award is attributed to this amount.',
  to_char(l.amount, 'FM$999,999,999,999,990.00'), l.heading, l.statute_page,
  CASE WHEN l.last_year IS NULL THEN 'available until expended' WHEN l.last_year = l.first_year THEN format('available for fiscal year %s', l.first_year)
   ELSE format('available for fiscal years %s to %s', l.first_year, l.last_year) END, l.treasury_account),
 l.text_evidence, NULL, NULL, l.review_id
FROM appropriation_link l WHERE l.status = 'approved';

ALTER VIEW graph_node RENAME TO graph_node_v8;
CREATE VIEW graph_node AS
SELECT * FROM graph_node_v8
UNION ALL SELECT DISTINCT ON (federal_account) 'federal_account', federal_account, title FROM treasury_account a
 WHERE NOT EXISTS (SELECT 1 FROM award_funding_line f WHERE f.federal_account = a.federal_account)
  AND NOT EXISTS (SELECT 1 FROM fund_code_account f WHERE f.federal_account = a.federal_account);

ALTER VIEW quality_check RENAME TO quality_check_v9;
CREATE VIEW quality_check AS
SELECT * FROM quality_check_v9
UNION ALL SELECT 'provisions_held', 'Appropriation paragraphs without one clear amount and period',
 (SELECT count(*) FROM law_provision WHERE held IS NOT NULL), 'excluded'
UNION ALL SELECT 'appropriations_outdated', 'Appropriation links whose sources changed since review',
 (SELECT count(*) FROM appropriation_link WHERE status IN ('review_outdated','contested')), 'excluded';
