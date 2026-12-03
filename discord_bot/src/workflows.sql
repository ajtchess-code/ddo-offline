ALTER TABLE reports ADD COLUMN IF NOT EXISTS category text NOT NULL DEFAULT 'other';
ALTER TABLE reports ADD COLUMN IF NOT EXISTS client_build text;
ALTER TABLE reports ADD COLUMN IF NOT EXISTS expected text;
ALTER TABLE reports ADD COLUMN IF NOT EXISTS actual text;
ALTER TABLE reports ADD COLUMN IF NOT EXISTS steps text;
ALTER TABLE reports ADD COLUMN IF NOT EXISTS game_context text;
ALTER TABLE reports ADD COLUMN IF NOT EXISTS priority text NOT NULL DEFAULT 'normal';
ALTER TABLE reports ADD COLUMN IF NOT EXISTS review_state text NOT NULL DEFAULT 'submitted';
ALTER TABLE reports ADD COLUMN IF NOT EXISTS duplicate_of integer REFERENCES reports(id);
ALTER TABLE reports ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE reports ADD COLUMN IF NOT EXISTS linked_repo text NOT NULL DEFAULT 'ajtchess-code/ddo-offline';
ALTER TABLE reports ADD COLUMN IF NOT EXISTS github_state jsonb;
ALTER TABLE reports ADD COLUMN IF NOT EXISTS fixed_release text;
ALTER TABLE reports DROP CONSTRAINT IF EXISTS reports_issue_key;
CREATE INDEX IF NOT EXISTS reports_by_issue ON reports(linked_repo,issue) WHERE issue IS NOT NULL;
CREATE INDEX IF NOT EXISTS reports_by_review ON reports(review_state,category,updated_at);

CREATE TABLE IF NOT EXISTS case_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    report integer NOT NULL REFERENCES reports(id),
    actor text NOT NULL,
    action text NOT NULL,
    note text,
    happened_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS case_events_by_report ON case_events(report,id DESC);

CREATE TABLE IF NOT EXISTS case_evidence (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    report integer NOT NULL REFERENCES reports(id),
    uploader text NOT NULL,
    filename text NOT NULL,
    media_type text NOT NULL,
    content bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (octet_length(content) BETWEEN 1 AND 2097152)
);
CREATE INDEX IF NOT EXISTS case_evidence_by_report ON case_evidence(report,id);

CREATE TABLE IF NOT EXISTS case_followers (
    report integer NOT NULL REFERENCES reports(id),
    member text NOT NULL,
    PRIMARY KEY (report,member)
);
CREATE TABLE IF NOT EXISTS reproductions (
    repo text NOT NULL,
    issue integer NOT NULL,
    member text NOT NULL,
    version text NOT NULL,
    platform text NOT NULL,
    confirmed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (repo,issue,member)
);
CREATE TABLE IF NOT EXISTS known_bug_follows (
    issue integer NOT NULL,
    member text NOT NULL,
    PRIMARY KEY(issue,member)
);
CREATE TABLE IF NOT EXISTS known_bug_workarounds (
    issue integer PRIMARY KEY,
    body text NOT NULL,
    actor text NOT NULL
);

ALTER TABLE tickets ADD COLUMN IF NOT EXISTS category text NOT NULL DEFAULT 'other';
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS waiting_for text NOT NULL DEFAULT 'staff';
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS routed_role text;
CREATE TABLE IF NOT EXISTS ticket_transcripts (
    ticket integer PRIMARY KEY REFERENCES tickets(id),
    transcript text NOT NULL,
    expires_at timestamptz NOT NULL
);

ALTER TABLE bounties ADD COLUMN IF NOT EXISTS difficulty text NOT NULL DEFAULT 'standard';
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS scope text;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS acceptance text;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS test_plan text;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS skills text;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS opens_at timestamptz;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS closes_at timestamptz;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS claim_expires timestamptz;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS extension_requested timestamptz;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS reminded_at timestamptz;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS feedback text;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS good_first boolean NOT NULL DEFAULT false;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS completed_at timestamptz;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS retested_by text;
ALTER TABLE bounties ADD COLUMN IF NOT EXISTS fixed_release text;
ALTER TABLE bounties DROP CONSTRAINT IF EXISTS bounties_status_check;
DO $$ BEGIN
    ALTER TABLE bounties ADD CONSTRAINT bounties_extended_status CHECK (status IN
        ('scheduled','open','claimed','submitted','needs_retest','completed','cancelled'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE TABLE IF NOT EXISTS bounty_partners (
    issue integer NOT NULL REFERENCES bounties(issue),
    member text NOT NULL,
    points integer NOT NULL CHECK (points > 0),
    PRIMARY KEY (issue,member)
);
CREATE TABLE IF NOT EXISTS bounty_partner_awards (
    issue integer NOT NULL REFERENCES bounties(issue),
    member text NOT NULL,
    points integer NOT NULL CHECK (points > 0),
    awarded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (issue,member)
);

CREATE TABLE IF NOT EXISTS point_adjustments (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    interaction_id text UNIQUE NOT NULL,
    member text NOT NULL,
    activity text NOT NULL CHECK (activity IN ('report','bounty','contribution')),
    points integer NOT NULL CHECK (points <> 0 AND points BETWEEN -10000 AND 10000),
    reason text NOT NULL,
    actor text NOT NULL,
    awarded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS point_adjustments_by_member ON point_adjustments(member);
CREATE OR REPLACE VIEW score_events AS
    SELECT member,kind,points,awarded_at,kind || ' #' || source AS reason FROM point_awards
    UNION ALL SELECT member,'bounty',points,awarded_at,'Bounty split #' || issue FROM bounty_partner_awards
    UNION ALL SELECT member,activity,points,awarded_at,reason FROM point_adjustments;

ALTER TABLE roadmap ADD COLUMN IF NOT EXISTS github_url text;
ALTER TABLE roadmap DROP CONSTRAINT IF EXISTS roadmap_status_check;
DO $$ BEGIN
    ALTER TABLE roadmap ADD CONSTRAINT roadmap_extended_status CHECK (status IN
        ('planned','in_progress','testing','blocked','deferred','shipped'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE TABLE IF NOT EXISTS roadmap_interest (
    item integer NOT NULL REFERENCES roadmap(id),
    member text NOT NULL,
    following boolean NOT NULL DEFAULT false,
    voted boolean NOT NULL DEFAULT false,
    PRIMARY KEY (item,member)
);
CREATE TABLE IF NOT EXISTS test_campaigns (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title text NOT NULL,
    areas text[] NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_by text NOT NULL
);
CREATE TABLE IF NOT EXISTS test_signups (
    campaign integer NOT NULL REFERENCES test_campaigns(id),
    member text NOT NULL,
    area text NOT NULL,
    PRIMARY KEY (campaign,member,area)
);
CREATE TABLE IF NOT EXISTS help_articles (
    slug text PRIMARY KEY,
    category text NOT NULL,
    title text NOT NULL,
    body text NOT NULL
);

CREATE TABLE IF NOT EXISTS launcher_intake (
    token_hash text PRIMARY KEY,
    payload jsonb NOT NULL,
    expires_at timestamptz NOT NULL,
    member text,
    report integer REFERENCES reports(id)
);
CREATE TABLE IF NOT EXISTS launcher_devices (
    token_hash text PRIMARY KEY,
    member text NOT NULL,
    linked_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS release_sections (
    tag text NOT NULL,
    section text NOT NULL,
    summary text NOT NULL,
    updated_by text NOT NULL,
    PRIMARY KEY (tag,section)
);
CREATE TABLE IF NOT EXISTS account_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    member text NOT NULL,
    action text NOT NULL,
    happened_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE contributor_acceptances ADD COLUMN IF NOT EXISTS approval_state text NOT NULL DEFAULT 'recognized';
CREATE TABLE IF NOT EXISTS oauth_states (
    token_hash text PRIMARY KEY,
    flow text NOT NULL,
    subject text NOT NULL,
    verifier text,
    expires_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS github_deliveries (
    id text PRIMARY KEY,
    event text NOT NULL,
    payload jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    next_attempt timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS github_delivery_pending ON github_deliveries(next_attempt) WHERE processed_at IS NULL;
CREATE TABLE IF NOT EXISTS notification_queue (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    member text NOT NULL,
    body text NOT NULL,
    dedupe text UNIQUE NOT NULL,
    sent_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    next_attempt timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notification_pending ON notification_queue(next_attempt) WHERE sent_at IS NULL;
ALTER TABLE notification_queue ADD COLUMN IF NOT EXISTS channel text;

-- Launcher accounts (ACCOUNT button) and Co-Op. Device keys are only stored as SHA-256 hashes.
CREATE TABLE IF NOT EXISTS launcher_accounts (
    device_hash text PRIMARY KEY,
    account text NOT NULL,
    hosting boolean NOT NULL DEFAULT false,
    host_ip text,
    host_port integer,
    lan_ip text,
    last_seen timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS launcher_accounts_name ON launcher_accounts (lower(account));
CREATE TABLE IF NOT EXISTS coop_members (
    owner text NOT NULL REFERENCES launcher_accounts(device_hash) ON DELETE CASCADE,
    member text NOT NULL REFERENCES launcher_accounts(device_hash) ON DELETE CASCADE,
    added_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner, member)
);
CREATE INDEX IF NOT EXISTS coop_members_member ON coop_members (member);
CREATE TABLE IF NOT EXISTS coop_tickets (
    token_hash text PRIMARY KEY,
    host text NOT NULL,
    guest text NOT NULL,
    expires_at timestamptz NOT NULL
);
