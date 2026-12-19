-- Pictures and sound clips shown on the display. The files are in <data dir>/media, named by their content.
CREATE TABLE media (
    name        TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('image', 'audio')),
    size        INTEGER NOT NULL,
    original    TEXT NOT NULL DEFAULT '',   -- file name as uploaded, shown to the host only
    uploaded_at TEXT NOT NULL
);

ALTER TABLE questions ADD COLUMN image TEXT;

ALTER TABLE questions ADD COLUMN audio TEXT;
