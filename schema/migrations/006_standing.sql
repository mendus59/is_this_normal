-- Whether each item is still in effect, read from later items (free, no model).

-- What each later text says about earlier items, cached by text hash and rules version so a
-- daily run rescans only new or changed texts.
CREATE TABLE standing_scan (
    source_id     text NOT NULL,                 -- artifact or component whose text was read
    text_sha256   text NOT NULL,
    rules_version text NOT NULL,
    events        jsonb NOT NULL DEFAULT '[]',
    scanned_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source_id)
);

-- Federal court opinions on GovInfo that name a presidential order, and what each decided
-- about the order it is about (read from its conclusion by rule).
CREATE TABLE court_opinion (
    granule_id   text PRIMARY KEY,               -- GovInfo USCOURTS granule id
    package_id   text NOT NULL,
    court        text,
    title        text,
    date_issued  date,
    url          text NOT NULL,
    subjects     jsonb NOT NULL DEFAULT '[]',    -- artifact ids the opinion is about, most named first
    outcome      text,                           -- blocked, unblocked, denied, or null when none was read
    quote        text,
    rules_version text,
    fetched_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX court_opinion_subjects ON court_opinion USING gin (subjects);

-- When each order was last searched for in court opinions.
CREATE TABLE court_search (
    artifact_id  text PRIMARY KEY REFERENCES artifact(id) ON DELETE CASCADE,
    searched_at  timestamptz NOT NULL DEFAULT now(),
    found        integer NOT NULL DEFAULT 0
);

-- The resolved events, rebuilt on each `itn standing` run.
CREATE TABLE standing_event (
    id           bigserial PRIMARY KEY,
    artifact_id  text NOT NULL,                  -- the earlier item
    action       text NOT NULL CHECK (action IN ('revoked', 'superseded', 'reinstated', 'overruled',
                                                 'struck_down', 'repealed', 'blocked', 'unblocked')),
    partial      boolean NOT NULL DEFAULT false,
    by_id        text,                           -- the later item, when it is in the corpus
    by_title     text,
    by_date      date,
    by_url       text,                           -- court opinion link when the later item is not in the corpus
    quote        text NOT NULL DEFAULT '',
    rule         text NOT NULL                   -- notes, text, overruling, holding, affirmed, repeal, court
);
CREATE INDEX standing_event_artifact ON standing_event (artifact_id);
