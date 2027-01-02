-- Docket entries (orders that were not published as opinions) for the cases behind each
-- court opinion on GovInfo, from CourtListener's RECAP archive. Free, no model.
CREATE TABLE court_docket (
    case_key       text PRIMARY KEY,            -- GovInfo package id, e.g. USCOURTS-dcd-1_25-cv-01775
    court          text NOT NULL,               -- CourtListener court id, e.g. dcd, ca9
    docket_number  text NOT NULL,
    docket_id      bigint,                      -- CourtListener docket id; null when not found
    url            text,
    checked_at     timestamptz
);

CREATE TABLE court_order (
    case_key      text NOT NULL REFERENCES court_docket(case_key) ON DELETE CASCADE,
    entry_number  text NOT NULL,
    date_filed    date,
    description   text NOT NULL,
    outcome       text,                          -- blocked, unblocked, or null
    rules_version text NOT NULL,
    PRIMARY KEY (case_key, entry_number)
);
