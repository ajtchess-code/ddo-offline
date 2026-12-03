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
    login text NOT NULL
);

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
