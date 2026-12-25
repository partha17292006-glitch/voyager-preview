CREATE TABLE voyager_travel_cache (
    digest TEXT PRIMARY KEY, fetched BIGINT NOT NULL, payload TEXT NOT NULL
);
