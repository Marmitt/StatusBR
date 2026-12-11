-- 11 Dec 2026. Which data center of the site's delivery network answered the
-- check, e.g. "Cloudflare GRU" or "CloudFront GRU1-P8". NULL when the site has
-- no such network or did not answer. From the IBGE postmortem: a report should
-- say where an error was seen.
--
-- Additive and nullable, so the code from before this change keeps working, and
-- IF NOT EXISTS, so running it again changes nothing. Table-level grants
-- (checker: INSERT, web: SELECT) cover new columns.
ALTER TABLE checks ADD COLUMN IF NOT EXISTS edge TEXT CHECK (length(edge) <= 40);
