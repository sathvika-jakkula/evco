-- One lock per quote PDF, so two people cannot process the same file at the same time.
-- T1 (POST /monitoring/scan) takes the lock for every file it returns; another user's scan skips
-- locked files. The lock is released when move-quote-file moves the file, or when it expires
-- (FILE_LOCK_MINUTES) so a run that stopped halfway does not block the file for good.
CREATE TABLE IF NOT EXISTS quote_file_locks (
    file_key    TEXT PRIMARY KEY,          -- full file path, lower case
    file_path   TEXT NOT NULL,
    locked_by   TEXT NOT NULL,             -- wxo_username of the scan that took it ('Unknown' when not sent)
    scan_id     UUID NOT NULL,
    locked_at   TIMESTAMPTZ NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL
);
