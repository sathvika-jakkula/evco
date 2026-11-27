-- 1. Who started a run: T1 (POST /monitoring/scan) accepts wxo_username and stores it on the scan.
--    Every quote processed from that scan reads it through quote_scan_files, and the review
--    workbook shows it as "Initiated By". Nullable: older scans and calls without a username show "Unknown".
ALTER TABLE quote_scans ADD COLUMN IF NOT EXISTS initiated_by TEXT;

-- 2. Review row statuses used by the report layout: WARNING (nothing to change, but unusual),
--    EXCEPTION (a business decision is needed) and ERROR (our agent could not complete the check),
--    in addition to UPDATE_REQUIRED, NO_ACTION and NOT_VERIFIABLE.
ALTER TABLE review_rows DROP CONSTRAINT IF EXISTS review_rows_status_check;
ALTER TABLE review_rows ADD CONSTRAINT review_rows_status_check
    CHECK (status IN ('UPDATE_REQUIRED', 'NO_ACTION', 'NOT_VERIFIABLE', 'WARNING', 'EXCEPTION', 'ERROR'));
