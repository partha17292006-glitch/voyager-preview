CREATE TABLE voyager_plans (
    account TEXT NOT NULL REFERENCES voyager_users(id) ON DELETE CASCADE,
    run TEXT NOT NULL, created BIGINT NOT NULL, title TEXT NOT NULL, fingerprint TEXT NOT NULL,
    response TEXT NOT NULL, PRIMARY KEY(account, run)
);
CREATE TABLE voyager_plan_cache (
    digest TEXT PRIMARY KEY, fetched BIGINT NOT NULL, payload TEXT NOT NULL
);
