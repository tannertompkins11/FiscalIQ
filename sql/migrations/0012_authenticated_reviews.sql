-- Use the same production identity requirement for every decision type.
-- Historical rows keep their original audit stamps and remain visible in quality_check.
CREATE OR REPLACE TRIGGER mapping_review_login BEFORE INSERT ON mapping_review
 FOR EACH ROW EXECUTE FUNCTION stamp_login('required');
CREATE OR REPLACE TRIGGER law_link_review_login BEFORE INSERT ON law_link_review
 FOR EACH ROW EXECUTE FUNCTION stamp_login('required');
