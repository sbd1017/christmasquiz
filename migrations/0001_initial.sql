-- Initial schema. Applied once by quiz.db.migrate(); never edit after release, add a new file instead.

CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE teams (
    id         INTEGER PRIMARY KEY,
    slug       TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL,
    pin_hash   TEXT,
    active     INTEGER NOT NULL DEFAULT 1,
    position   INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE rounds (
    id              INTEGER PRIMARY KEY,
    position        INTEGER NOT NULL,
    title           TEXT NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    counts_in_total INTEGER NOT NULL DEFAULT 1,
    state           TEXT NOT NULL DEFAULT 'WAITING'
                    CHECK (state IN ('WAITING', 'OPEN', 'LOCKED', 'SCORING', 'PUBLISHED', 'FINISHED')),
    opened_at       TEXT,
    locked_at       TEXT,
    published_at    TEXT
);

CREATE TABLE questions (
    id       INTEGER PRIMARY KEY,
    round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    type     TEXT NOT NULL CHECK (type IN ('text', 'multi_text', 'fact_fiction', 'tiebreaker')),
    prompt   TEXT NOT NULL DEFAULT ''
);

-- One answer field. "text" questions have one, "multi_text" several.
CREATE TABLE components (
    id          INTEGER PRIMARY KEY,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    label       TEXT NOT NULL,
    points      REAL NOT NULL,
    step        REAL NOT NULL,
    answer      TEXT NOT NULL DEFAULT '',
    accepted    TEXT NOT NULL DEFAULT '[]'   -- JSON list of accepted variants
);

CREATE TABLE answers (
    team_id      INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    component_id INTEGER NOT NULL REFERENCES components(id) ON DELETE CASCADE,
    value        TEXT NOT NULL,
    saved_at     TEXT NOT NULL,
    PRIMARY KEY (team_id, component_id)
);

-- Draft marks. Teams only ever see the copies in published snapshots.
CREATE TABLE marks (
    team_id      INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    component_id INTEGER NOT NULL REFERENCES components(id) ON DELETE CASCADE,
    points       REAL NOT NULL,
    auto         INTEGER NOT NULL DEFAULT 0,
    marked_by    TEXT NOT NULL,
    marked_at    TEXT NOT NULL,
    PRIMARY KEY (team_id, component_id)
);

-- Per team and round: scoring status, private note, emergency reopening.
CREATE TABLE team_rounds (
    team_id      INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    round_id     INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
    marked       INTEGER NOT NULL DEFAULT 0,
    marked_at    TEXT,
    note         TEXT NOT NULL DEFAULT '',
    reopened     INTEGER NOT NULL DEFAULT 0,
    reopened_at  TEXT,
    PRIMARY KEY (team_id, round_id)
);

CREATE TABLE snapshots (
    id           INTEGER PRIMARY KEY,
    round_id     INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
    published_at TEXT NOT NULL,
    data         TEXT NOT NULL   -- JSON: leaderboard and each team's marks for the round
);

CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    role       TEXT NOT NULL CHECK (role IN ('team', 'host', 'scorer', 'display')),
    team_id    INTEGER REFERENCES teams(id) ON DELETE CASCADE,
    csrf       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE audit (
    id      INTEGER PRIMARY KEY,
    at      TEXT NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    team_id INTEGER,
    round_id INTEGER,
    detail  TEXT NOT NULL DEFAULT ''
);

CREATE INDEX questions_round ON questions(round_id, position);
CREATE INDEX components_question ON components(question_id, position);
CREATE INDEX snapshots_round ON snapshots(round_id, id);
CREATE INDEX sessions_expiry ON sessions(expires_at);
