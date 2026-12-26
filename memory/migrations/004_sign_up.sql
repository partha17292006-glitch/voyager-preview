ALTER TABLE voyager_users ADD COLUMN email TEXT;
ALTER TABLE voyager_users ADD COLUMN google TEXT;
CREATE UNIQUE INDEX voyager_user_email ON voyager_users(email);
CREATE UNIQUE INDEX voyager_user_google ON voyager_users(google);
CREATE TABLE voyager_google (
    digest TEXT PRIMARY KEY, google TEXT NOT NULL, expires BIGINT NOT NULL
);
