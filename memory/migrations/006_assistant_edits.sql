CREATE TABLE voyager_edit_receipts (
    trip TEXT NOT NULL REFERENCES voyager_trips(id) ON DELETE CASCADE,
    turn TEXT NOT NULL, revision INTEGER NOT NULL, expires BIGINT NOT NULL,
    undo TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(trip, turn)
);
CREATE INDEX voyager_edit_expiry ON voyager_edit_receipts(expires);
