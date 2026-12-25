create table if not exists leads (
    id                   uuid primary key,
    dedupe_key           text not null unique,        -- normalised email, see normalise.dedupe_key
    version              integer not null default 1,  -- goes up when the same person sends something new
    status               text not null default 'received',
    email                text not null,
    name                 text not null,
    phone                text,
    phone_as_typed       text not null default '',
    company              text not null default '',
    website_host         text,
    message              text not null,
    content_hash         text not null,
    content_submitted_at timestamptz not null,
    submissions          integer not null default 1,
    tier                 text,
    score                integer,
    scorecard            jsonb,
    suspicious           boolean not null default false,
    crm_id               text,
    crm_due              timestamptz,                         -- since when the CRM lacks a new owner or call time; null: it is up to date
    received_at          timestamptz not null default now(),  -- of the current version
    routed_at            timestamptz,                         -- when automatic handling of it was finished
    rules_version        integer,                             -- the scoring rules in force when it was scored
    owner                text,                                -- who looks after it, a key in config/team.yml
    remind_at            timestamptz,
    answer_by            timestamptz,                         -- null: nothing is expected from a person
    answer_target        timestamptz,                         -- the first answer_by; a hand-over does not move it
    in_time              boolean,                             -- did a person act, or the lead book, before that?
    deadline_stage       integer not null default 0,          -- 1 reminded, 2 handed over, 3 team lead told
    answered_at          timestamptz,                         -- first reply sent or first call booked
    first_seen_at        timestamptz not null default now(),
    updated_at           timestamptz not null default now()
);

create table if not exists submissions (
    submission_id text primary key,
    lead_id       uuid not null references leads on delete cascade,
    outcome       text not null,
    received_at   timestamptz not null default now()
);

-- One row per piece of work. A finished step is never run again: its stored result is returned instead.
create table if not exists steps (
    lead_id     uuid not null references leads on delete cascade,
    version     integer not null,
    step        text not null,
    state       text not null,                         -- running | waiting | done | failed
    attempts    integer not null default 0,
    lease_until timestamptz,
    result      jsonb,
    updated_at  timestamptz not null default now(),
    primary key (lead_id, version, step)
);

create table if not exists drafts (
    id          uuid primary key,
    lead_id     uuid not null references leads on delete cascade,
    version     integer not null,
    subject     text not null,
    body        text not null,
    language    text not null default 'en',
    english     text,                                  -- what it says, translated separately, if it is not in English
    previous    jsonb,                                 -- the text before the last rewrite
    state       text not null default 'pending',       -- pending | parked | approved | sending | sent | declined | superseded | unclear
    decided_by  text,
    decided_at  timestamptz,
    edited      boolean not null default false,
    approved_sha256 text,                              -- of recipient, subject and body at the moment of approval
    written_by  text not null default 'template',        -- a model, or the template
    sent_at     timestamptz,
    created_at  timestamptz not null default now(),
    unique (lead_id, version)
);

create table if not exists dead_letters (
    id          uuid primary key,
    lead_id     uuid not null references leads on delete cascade,
    version     integer not null,
    step        text not null,
    error       text not null,
    attempts    integer not null,
    state       text not null default 'open',          -- open | replaying | resolved
    replays     integer not null default 0,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    unique (lead_id, version, step)
);

-- Who got a lead, when and why. The next in line follows from `rotation`, which outlives deleted leads.
create table if not exists assignments (
    id      bigint generated always as identity primary key,
    at      timestamptz not null default clock_timestamp(),
    lead_id uuid not null references leads on delete cascade,
    version integer not null,
    person  text not null,
    detail  jsonb not null
);
create table if not exists rotation (
    person  text primary key,
    last_at timestamptz not null
);

-- Calls. Two calls of one person cannot overlap: the database refuses the second.
create extension if not exists btree_gist;
create table if not exists bookings (
    id         uuid primary key,
    lead_id    uuid not null references leads on delete cascade,
    version    integer not null,
    person     text not null,
    starts_at  timestamptz not null,
    ends_at    timestamptz not null,
    state      text not null default 'booked',         -- booked | cancelled | over
    calendar   text not null default 'none',           -- none | maybe | in | gone: whether the calendar tool has it
    created_at timestamptz not null default clock_timestamp(),
    exclude using gist (person with =, tstzrange(starts_at, ends_at) with &&) where (state = 'booked')
);
create unique index if not exists one_call_per_lead on bookings (lead_id) where (state = 'booked');

-- News for sales that still has to be posted. Written together with the change it reports, so neither exists alone.
create table if not exists notices (
    id      bigint generated always as identity primary key,
    at      timestamptz not null default clock_timestamp(),
    lead_id uuid not null references leads on delete cascade,
    version integer not null,
    title   text not null,
    lines   jsonb not null,
    done    boolean not null default false
);

-- The scoring rules. Version 1 comes from config/icp.yml. Published versions are never changed.
create table if not exists rule_versions (
    version  integer primary key,
    rules    json not null,                            -- json, not jsonb: the order of the parts is the order on every scorecard
    source   text not null,                            -- file | page
    by       text,
    note     text not null default '',
    at       timestamptz not null default clock_timestamp()
);

-- Messages about a lead in the chat tool, so that they can be deleted together with the lead.
create table if not exists posts (
    lead_id uuid not null references leads on delete cascade,
    channel text not null,
    ts      text not null,
    primary key (channel, ts)
);

-- That something was deleted, and when. Deliberately without a hint about whom.
create table if not exists deletions (
    at     timestamptz not null default now(),
    reason text not null,                              -- request | retention
    leads  integer not null
);

create table if not exists audit (
    id         bigint generated always as identity primary key,
    at         timestamptz not null default clock_timestamp(),
    lead_id    uuid references leads on delete cascade,
    version    integer,
    event      text not null,
    detail     jsonb not null default '{}',
    model      text,
    tokens_in  integer not null default 0,
    tokens_out integer not null default 0,
    cost_usd   numeric(12, 6) default 0                -- null: tokens were used, but the price list lacks the model
);
create index if not exists audit_lead on audit (lead_id, id);
create index if not exists leads_updated on leads (updated_at desc);
