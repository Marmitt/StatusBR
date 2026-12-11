-- 11 Dec 2026. Where the check ran from: 'ec2-sa-east-1' (the server) and,
-- soon, 'lambda-sa-east-1' (a second checker, so the page can tell "the site is
-- down" from "our checker is broken").
--
-- NULL means "not recorded": every row from before this change. Most came from
-- the server, but the first 190 (8-9 Dec 2026) came from the laptop, so a
-- default would have labelled them wrongly.
--
-- Nullable and without a default: adding the column only changes the catalog
-- (no table rewrite), and the checker code from before this change keeps
-- working while a deploy swaps the containers. Once every writer names its
-- location, a later migration can require it for new rows (expand now,
-- contract later). Same pattern as 001: IF NOT EXISTS, safe to run again.
ALTER TABLE checks ADD COLUMN IF NOT EXISTS location TEXT
    CHECK (location ~ '^[a-z0-9-]{1,40}$');
