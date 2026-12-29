-- Known reductions must leave a nonnegative increase. One row can have only one sign.
ALTER TABLE award_funding_line ADD CONSTRAINT funding_reductions_match_net CHECK (
    source_reductions IS NULL OR (
        source_reductions <= obligation
        AND (source_rows > 1 OR source_reductions = LEAST(obligation, 0))
    )
);
