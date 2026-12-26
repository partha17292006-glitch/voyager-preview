CREATE TABLE voyager_trips (
    id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES voyager_users(id) ON DELETE CASCADE,
    created BIGINT NOT NULL, updated BIGINT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, details TEXT NOT NULL
);
CREATE INDEX voyager_trips_account ON voyager_trips(account);
CREATE TABLE voyager_trip_items (
    trip TEXT NOT NULL REFERENCES voyager_trips(id) ON DELETE CASCADE,
    id TEXT NOT NULL, details TEXT NOT NULL, PRIMARY KEY(trip, id)
);
