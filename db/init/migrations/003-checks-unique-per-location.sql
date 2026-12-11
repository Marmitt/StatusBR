-- 11 Dec 2026. SQS delivers each message "at least once", so the collector
-- (collector.py) may see the same round twice. With this index the second
-- insert is skipped (INSERT ... ON CONFLICT DO NOTHING) instead of adding a
-- duplicate row that would count twice in uptime. Saving is then idempotent:
-- doing it again changes nothing.
--
-- Rows from before locations have location NULL, and NULLs never clash in a
-- unique index, so old data cannot make this fail. Built inside the
-- migration's transaction, which blocks writes for the moment it takes: fine
-- for a few thousand rows. A big table would need CREATE INDEX CONCURRENTLY,
-- which cannot run inside a transaction.
CREATE UNIQUE INDEX IF NOT EXISTS checks_location_url_checked_at_key
    ON checks (location, url, checked_at);
