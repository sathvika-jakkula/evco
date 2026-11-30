-- Review rows carry the customer name next to the customer number, sent by the review agents
-- on POST /quote-processing/record-review-rows. Nullable: older rows and calls without it stay NULL.
ALTER TABLE review_rows ADD COLUMN IF NOT EXISTS customer_name TEXT;
