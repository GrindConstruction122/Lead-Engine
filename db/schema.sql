-- Municipal Lead Engine — database schema (Supabase / Postgres)
-- Apply once: Supabase SQL editor, or `psql "$DATABASE_URL" -f db/schema.sql`

create extension if not exists pgcrypto;

-- Where we collect from. Mirrors config/sources.yaml.
create table if not exists sources (
  id            text primary key,            -- e.g. 'oc-town-newburgh-pb'
  county        text not null,
  municipality  text not null,
  muni_type     text not null,               -- City / Town / Village / County / State
  board         text not null,               -- Planning Board, Town Board, County Planning Board ...
  adapter       text not null,               -- link_list | civicplus_agendacenter | ...
  url           text not null,
  link_pattern  text,                        -- regex a document link must match
  active        boolean not null default true,
  last_checked  timestamptz,
  last_error    text
);

-- Every agenda / minutes / resolution file we have seen.
create table if not exists documents (
  id            uuid primary key default gen_random_uuid(),
  source_id     text not null references sources(id),
  url           text not null unique,
  title         text,
  doc_type      text,                        -- agenda | minutes | resolution | notice | other
  meeting_date  date,
  sha256        text,
  fetched_at    timestamptz not null default now(),
  text_chars    integer,
  status        text not null default 'new', -- new | extracted | skipped | error
  error         text
);
create index if not exists documents_status_idx on documents(status);

-- One row per real-world project. Deduplicated across meetings.
create table if not exists projects (
  id               uuid primary key default gen_random_uuid(),
  dedupe_key       text not null unique,     -- county|municipality|normalized address or SBL or name
  county           text not null,
  municipality     text not null,
  name             text,
  address          text,
  sbl              text,                     -- tax map section-block-lot
  applicant        text,
  engineer         text,                     -- person or firm representing the applicant
  project_type     text,                     -- site plan, subdivision, special use, capital project ...
  market           text,                     -- commercial | residential | municipal
  description      text,
  building_sf      numeric,
  lots             integer,
  acres            numeric,
  stage            text,                     -- sketch | preliminary | public_hearing | final | approved | bid | other
  est_value_low    numeric,
  est_value_high   numeric,
  value_basis      text,                     -- how the estimate was made (stated / inferred) — never presented as fact
  score            integer,
  first_seen       date,
  last_seen        date,
  last_stage_change date,
  status           text not null default 'open'  -- open | contacted | won | lost | ignore
);
create index if not exists projects_score_idx on projects(score desc);

-- Each time a project shows up in a document.
create table if not exists project_events (
  id            uuid primary key default gen_random_uuid(),
  project_id    uuid not null references projects(id) on delete cascade,
  document_id   uuid not null references documents(id) on delete cascade,
  meeting_date  date,
  stage         text,
  action        text,                        -- e.g. 'public hearing held', 'negative declaration', 'final approval'
  summary       text,
  evidence      text,                        -- short quote from the document
  unique (project_id, document_id)
);

-- Lock every table: only the service-role key (server side) can read or write.
-- A client dashboard gets its own read-only policies later.
alter table sources        enable row level security;
alter table documents      enable row level security;
alter table projects       enable row level security;
alter table project_events enable row level security;
