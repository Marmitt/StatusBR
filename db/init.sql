CREATE TABLE checks (
    id           BIGSERIAL PRIMARY KEY,
    checked_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    url          TEXT        NOT NULL,
    ok           BOOLEAN     NOT NULL,
    status_code  SMALLINT,
    response_ms  INTEGER     NOT NULL,
    error        TEXT
);

-- The status page asks "latest checks for this site", so index by site then time.
CREATE INDEX checks_url_checked_at_idx ON checks (url, checked_at DESC);
