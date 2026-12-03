CREATE TABLE IF NOT EXISTS settings (
    key text PRIMARY KEY,
    value text NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    interaction_id text UNIQUE NOT NULL,
    reporter text NOT NULL,
    title text NOT NULL,
    version text NOT NULL,
    details text NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','publishing','accepted','rejected')),
    issue integer UNIQUE,
    public_title text,
    public_body text,
    publishing_at timestamptz,
    reviewed_by text,
    reason text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS reports_by_reporter ON reports (reporter, id DESC);
CREATE INDEX IF NOT EXISTS reports_by_status ON reports (status, id);

CREATE TABLE IF NOT EXISTS tickets (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    opener text NOT NULL,
    subject text NOT NULL,
    description text NOT NULL,
    channel text UNIQUE,
    intro_sent boolean NOT NULL DEFAULT false,
    closed_at timestamptz,
    closed_by text,
    close_reason text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_ticket ON tickets (opener) WHERE closed_at IS NULL;

CREATE TABLE IF NOT EXISTS github_links (
    member text PRIMARY KEY,
    github_id text UNIQUE NOT NULL,
    login text NOT NULL,
    linked_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE github_links ADD COLUMN IF NOT EXISTS linked_at timestamptz NOT NULL DEFAULT now();

CREATE TABLE IF NOT EXISTS github_challenges (
    member text PRIMARY KEY,
    code text NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS bounties (
    issue integer PRIMARY KEY,
    title text NOT NULL,
    points integer NOT NULL CHECK (points BETWEEN 1 AND 10000),
    created_by text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','claimed','submitted','completed','cancelled')),
    claimant text,
    github_id text,
    pr integer UNIQUE,
    completed_by text
);

CREATE TABLE IF NOT EXISTS point_awards (
    kind text NOT NULL CHECK (kind IN ('report','contribution','bounty')),
    source integer NOT NULL,
    member text NOT NULL,
    points integer NOT NULL CHECK (points > 0),
    awarded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, source)
);
CREATE INDEX IF NOT EXISTS point_awards_by_member ON point_awards (member);

CREATE TABLE IF NOT EXISTS contributor_acceptances (
    pr integer PRIMARY KEY,
    github_id text NOT NULL,
    recognized_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS contributor_acceptances_by_author ON contributor_acceptances (github_id, recognized_at);

CREATE TABLE IF NOT EXISTS discord_role_sync (
    member text PRIMARY KEY,
    checked_at timestamptz NOT NULL,
    retry_after timestamptz
);

CREATE TABLE IF NOT EXISTS roadmap (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    interaction_id text UNIQUE NOT NULL,
    title text NOT NULL,
    details text NOT NULL,
    status text NOT NULL DEFAULT 'planned' CHECK (status IN ('planned','in_progress','shipped')),
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS changelog_posts (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    interaction_id text UNIQUE NOT NULL,
    title text NOT NULL,
    details text NOT NULL,
    posted_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

WITH seed AS (
    INSERT INTO settings (key, value) VALUES ('roadmap_seeded', 'true') ON CONFLICT DO NOTHING RETURNING key
) INSERT INTO roadmap (interaction_id, title, details, status, updated_by)
SELECT entries.*, 'seed' FROM seed CROSS JOIN (VALUES
    ('seed:inventory', 'Inventory, equipment and hotbars', 'Persistent inventory, item slot moves, equipment visuals and consumables.', 'planned'),
    ('seed:combat', 'Monster AI and dungeon scripting', 'Continue expanding enemy behavior and interactions such as doors, levers and traps.', 'in_progress'),
    ('seed:progression', 'Character progression', 'Class trainers, enhancement trees and spell preparation.', 'planned'),
    ('seed:economy', 'Economy and world systems', 'Vendor transactions, chests, interactive shrines and shared storage.', 'planned'),
    ('seed:zones', 'Procedural zone spawning', 'Build zone populations from available area data to extend dungeon and wilderness coverage.', 'planned'),
    ('seed:grotto', 'The Grotto quest', 'Scripted quest progression, monster pursuit and death handling.', 'shipped')
) AS entries(interaction_id, title, details, status);
