CREATE TABLE voyager_users (
    id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
    recovery_hash TEXT NOT NULL, owner INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1,
    created BIGINT NOT NULL, library TEXT NOT NULL DEFAULT '{}', revision INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX voyager_owner ON voyager_users(owner) WHERE owner=1;
CREATE TABLE voyager_sessions (
    digest TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES voyager_users(id) ON DELETE CASCADE,
    expires BIGINT NOT NULL
);
CREATE INDEX voyager_session_owner ON voyager_sessions(account);
CREATE TABLE voyager_invites (
    digest TEXT PRIMARY KEY, expires BIGINT NOT NULL
);
CREATE TABLE voyager_turns (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL REFERENCES voyager_users(id) ON DELETE CASCADE,
    trip TEXT NOT NULL, turn TEXT NOT NULL, label TEXT NOT NULL, result TEXT NOT NULL, fingerprint TEXT NOT NULL,
    UNIQUE(account,trip,turn)
);
CREATE INDEX voyager_trip_idx ON voyager_turns(account,trip,seq);
CREATE TABLE voyager_usage (
    bucket TEXT NOT NULL, actor TEXT NOT NULL, at BIGINT NOT NULL, amount BIGINT NOT NULL
);
CREATE INDEX voyager_usage_idx ON voyager_usage(bucket,at);
CREATE INDEX voyager_usage_time ON voyager_usage(at);
CREATE TABLE voyager_queue (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, ticket TEXT NOT NULL UNIQUE, account TEXT UNIQUE NOT NULL,
    active INTEGER NOT NULL DEFAULT 0, expires BIGINT NOT NULL
);
CREATE TABLE voyager_cache (
    digest TEXT PRIMARY KEY, fetched BIGINT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX voyager_cache_time ON voyager_cache(fetched);
