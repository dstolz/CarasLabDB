-- ============================================================================
-- Lab Metadata System — schema DDL (PostgreSQL 17+)
-- ============================================================================
-- Canonical, runnable schema for the append-only event log, artifact index, and
-- provenance DAG. See design_docs/database-design.md for the ER diagram and the
-- table-by-table rationale. Apply against a fresh database, e.g.:
--
--     createdb lab && psql -d lab -f design_docs/schema.sql
--
-- This file installs the current schema version (see lab.schema_version
-- below). The database has not been launched, so the current schema is
-- version 1 and changes are made here directly. From launch on, every change
-- also gets a numbered upgrade script in design_docs/migrations/, and a fresh
-- install from this file and an upgraded database must end up with identical
-- schemas.
--
-- Requires privileges to create a schema. gen_random_uuid() is in core.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS lab;

-- ---------------------------------------------------------------------------
-- Schema version
-- ---------------------------------------------------------------------------
-- One row per applied schema version; the current version is max(version).
-- This file installs the current version directly; after launch, an existing
-- database is brought up to date by the scripts in design_docs/migrations/,
-- each of which inserts its own row. Clients read max(version) at connect
-- time: CarasLabDB-client refuses a version it was not written for (unless it
-- is told to go on) and the MCP server warns -- a client with hard-coded
-- column lists can otherwise return wrong data against a changed schema
-- rather than failing.
CREATE TABLE lab.schema_version (
    version     integer PRIMARY KEY,
    applied_at  timestamptz NOT NULL DEFAULT now(),
    description text NOT NULL
);

-- ---------------------------------------------------------------------------
-- Which dates and times can be stored
-- ---------------------------------------------------------------------------
-- Every date and time a person or a client gives is finite and lies from
-- 1990 up to, not including, 2200 (times: in UTC). PostgreSQL itself takes
-- 'infinity' and the years 4713 BC to 294276 AD: a year typed as 0026 would
-- be stored and sort before everything, and one value that a client's
-- date type cannot hold (an infinity, a year after 9999) makes every read
-- that returns it fail. These two functions are the one definition, used by
-- the *_time_range_ck CHECK of every table with such a column and by the
-- functions that report a time before they write it. The columns only the
-- database sets (lab.event_input.recorded_at, the audit logs' times, the
-- times a policy trigger stamps) have no such CHECK. NULL gives NULL, which
-- a CHECK accepts. They are functions rather than constants written in each
-- CHECK because pg_dump prints a timestamptz constant in the session's time
-- zone, so two dumps of one schema (tools/check_schema_drift.py) would differ.
CREATE OR REPLACE FUNCTION lab.fn_time_in_range(p_time timestamptz) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT p_time >= timestamptz '1990-01-01 00:00:00+00'
       AND p_time <  timestamptz '2200-01-01 00:00:00+00';
$$;

CREATE OR REPLACE FUNCTION lab.fn_date_in_range(p_date date) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT p_date >= date '1990-01-01' AND p_date < date '2200-01-01';
$$;

-- ---------------------------------------------------------------------------
-- When two subject ids are one id
-- ---------------------------------------------------------------------------
-- What subject ids are compared by: the id with A-Z in lower case and each run
-- of digits as its number, its leading zeros dropped (a run of zeros is one
-- zero). Two ids with one key would be one animal to a person who reads them:
-- 'SUBJ-ID-597', 'SUBJ-ID-0597' and 'subj-id-597'. This is the one definition,
-- used by uq_subject_id_key and by the functions that say so in words of their
-- own. It only compares: an id is stored, and found by, the text it was
-- written as, and nothing writes a key anywhere. Only A-Z are folded, never
-- with lower(), which follows the collation (see lab.fn_canonical_tag).
CREATE OR REPLACE FUNCTION lab.fn_subject_id_key(p_subject_id text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT regexp_replace(translate(p_subject_id, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                                    'abcdefghijklmnopqrstuvwxyz'),
                          '(^|[^0-9])0+(?=[0-9])', '\1', 'g');
$$;

-- ---------------------------------------------------------------------------
-- Reference / lookup tables
-- ---------------------------------------------------------------------------
CREATE TABLE lab.person (
    person_id   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name   text NOT NULL,
    email       text,
    role        text,
    is_active   boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now(),
    -- The database login this person connects with, if they have one. It ties
    -- the two notions of "who": the person named in recorded_by / created_by
    -- and the login the database stamps in the *_login columns.
    -- lab.fn_current_person() resolves the connected login to its person, so
    -- clients need not ask who is typing. Only the administrator sets it
    -- (design_docs/grants.sql withholds the column from lab_rw): a member who
    -- could map a login to a person could sign entries as someone else.
    db_login    text,
    CONSTRAINT person_db_login_ck CHECK (
        db_login IS NULL OR (db_login <> '' AND db_login = btrim(db_login))),
    CONSTRAINT person_time_range_ck CHECK (
        lab.fn_time_in_range(created_at)),
    -- See "Name rules" above CREATE TABLE lab.storage_root.
    CONSTRAINT person_name_ck CHECK (
            full_name <> ''
        AND full_name !~ '[\x01-\x1f\x7f-\x9f]'
        AND full_name !~ '^[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]'
        AND full_name !~ '[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]$')
);
CREATE UNIQUE INDEX uq_person_db_login
    ON lab.person (db_login) WHERE db_login IS NOT NULL;
-- Email is the natural login key the client layer resolves "current person" by,
-- so uniqueness must be case-insensitive: 'Dan@umd.edu' and 'dan@umd.edu' are
-- one person, and a plain UNIQUE(email) would happily store both and then
-- resolve the wrong one (or none) at connection time.
CREATE UNIQUE INDEX uq_person_email_lower
    ON lab.person (lower(email)) WHERE email IS NOT NULL;

-- Name rules (applied to lab.person, lab.storage_root and lab.project). A name tells rows
-- apart to a person, so two that look the same must not both exist: it is not
-- empty, has no control character (a tab or a line end among them), and
-- neither starts nor ends with white space of any kind. White space is
-- listed character by character (space, no-break space and the other Unicode
-- spaces, with the zero-width space, word joiner and byte-order mark, which
-- show nothing at all) because \s follows the database's collation. A name
-- that breaks this is refused, never rewritten.
CREATE TABLE lab.storage_root (
    root_id     smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL UNIQUE,          -- e.g. 'nas-main'
    description text,
    CONSTRAINT storage_root_name_ck CHECK (
            name <> ''
        AND name !~ '[\x01-\x1f\x7f-\x9f]'
        AND name !~ '^[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]'
        AND name !~ '[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]$')
);
-- A root is named on command lines (--root NAME=PATH), so 'NAS' and 'nas' are
-- one name: unique without regard to the case of A-Z. Only those are folded,
-- never with lower(), which follows the collation (lab.fn_canonical_tag).
CREATE UNIQUE INDEX uq_storage_root_name_nocase
    ON lab.storage_root (translate(name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                                  'abcdefghijklmnopqrstuvwxyz'));

CREATE TABLE lab.species (
    code        text PRIMARY KEY,              -- e.g. 'meriones_unguiculatus'
    common_name text NOT NULL
);

CREATE TABLE lab.probe (
    probe_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    manufacturer text,
    model        text,
    n_channels   integer,
    geometry     jsonb,                         -- site coordinates / layout
    description  text
);

-- The viruses and the experimental rigs the lab uses, by name: vocabularies, as
-- lab.probe is one, holding each name as it is written (a tag would take no
-- space, capital, '#' or bracket). Nothing refers to them: lab.session.rig and
-- the other rig columns are free text, so a rig named there need not be listed,
-- and no detail table names a virus. A name is retired (is_active), never
-- deleted. It follows the name rules below (above CREATE TABLE
-- lab.storage_root) and, like lab.storage_root's, is unique whatever the case
-- of A-Z. It reaches no CSV cell, so lab.fn_formula_problem does not apply.
CREATE TABLE lab.virus (
    virus_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name          text NOT NULL,
    notes         text,
    is_active     boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    created_by    uuid REFERENCES lab.person(person_id),
    -- Stamped and never changed, as lab.subject.created_login.
    created_login text,
    CONSTRAINT virus_name_ck CHECK (
            name <> ''
        AND name !~ '[\x01-\x1f\x7f-\x9f]'
        AND name !~ '^[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]'
        AND name !~ '[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]$'),
    CONSTRAINT virus_time_range_ck CHECK (
        lab.fn_time_in_range(created_at))
);
CREATE UNIQUE INDEX uq_virus_name_nocase
    ON lab.virus (translate(name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                           'abcdefghijklmnopqrstuvwxyz'));

CREATE TABLE lab.rig (
    rig_id        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name          text NOT NULL,
    notes         text,
    is_active     boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    created_by    uuid REFERENCES lab.person(person_id),
    created_login text,
    CONSTRAINT rig_name_ck CHECK (
            name <> ''
        AND name !~ '[\x01-\x1f\x7f-\x9f]'
        AND name !~ '^[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]'
        AND name !~ '[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]$'),
    CONSTRAINT rig_time_range_ck CHECK (
        lab.fn_time_in_range(created_at))
);
CREATE UNIQUE INDEX uq_rig_name_nocase
    ON lab.rig (translate(name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                          'abcdefghijklmnopqrstuvwxyz'));

CREATE TABLE lab.pipeline (
    pipeline_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL UNIQUE,
    description text,
    repo_url    text
);

CREATE TABLE lab.event_type (
    code  text PRIMARY KEY,
    label text NOT NULL
);

CREATE TABLE lab.artifact_role (
    code  text PRIMARY KEY,
    label text NOT NULL
);

CREATE TABLE lab.acquisition_system (
    code  text PRIMARY KEY,
    label text NOT NULL
);

-- How a listed directory is laid out (see lab.scan_directory). Each layout is
-- one module of tools/import_nas_files.py, so a row added here without its
-- module names a layout nothing can read: like lab.event_type, new rows
-- arrive with the code that implements them (design_docs/grants.sql
-- withholds INSERT from lab_rw).
CREATE TABLE lab.scan_layout (
    code  text PRIMARY KEY,
    label text NOT NULL
);

-- ---------------------------------------------------------------------------
-- Projects
-- ---------------------------------------------------------------------------
-- A project groups subjects and the people who work on them, and collects the
-- project-level documents (files on the NAS plus external references such as
-- Google Docs/Sheets). Unlike the event/artifact provenance tables, project
-- rows are mutable: people join/leave a project and reference docs get revised,
-- so these tables are deliberately left out of the append-only triggers below.
CREATE TABLE lab.project (
    project_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL UNIQUE,           -- unique project name
    description text,
    started_on  date,
    is_active   boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now(),
    created_by  uuid REFERENCES lab.person(person_id),
    -- The approvals the work is done under (animal-use protocol, biosafety
    -- registration, ...), as written on them: free text, several separated
    -- by commas. Who works on the project is lab.project_member, and its
    -- documents and logs are lab.project_artifact.
    protocol_ids text,
    notes       text,
    -- The database login that added the project, set by
    -- trg_project_stamp_login whatever the client sends and never changed
    -- (trg_project_created_login_guard), as for a subject: created_by names a
    -- person, whom a client may name.
    created_login text,
    -- See "Name rules" above CREATE TABLE lab.storage_root.
    CONSTRAINT project_name_ck CHECK (
            name <> ''
        AND name !~ '[\x01-\x1f\x7f-\x9f]'
        AND name !~ '^[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]'
        AND name !~ '[ \xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]$'),
    CONSTRAINT project_time_range_ck CHECK (
        lab.fn_date_in_range(started_on) AND lab.fn_time_in_range(created_at))
);

-- People associated with a project (many-to-many; a project has one or more).
CREATE TABLE lab.project_member (
    project_id uuid NOT NULL REFERENCES lab.project(project_id),
    person_id  uuid NOT NULL REFERENCES lab.person(person_id),
    role       text,                            -- 'PI','lead','member','analyst',...
    added_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, person_id),
    CONSTRAINT project_member_time_range_ck CHECK (
        lab.fn_time_in_range(added_at))
);

-- Project-level artifacts: NAS files of any type plus external references
-- (Google Docs/Sheets, arbitrary URLs). These are attachments / reference
-- material, distinct from the provenance `artifact` table (which tracks
-- checksummed data files produced by events).
CREATE TABLE lab.project_artifact (
    project_artifact_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          uuid NOT NULL REFERENCES lab.project(project_id),
    title               text NOT NULL,
    kind                text NOT NULL DEFAULT 'file'
                            CHECK (kind IN ('file','google_doc','google_sheet','url','other')),
    content_type        text,                    -- file type / MIME: 'pdf','xlsx','docx','csv',...
    -- External references (google_doc / google_sheet / url) are located by URI ...
    uri                 text,
    -- ... while NAS files are located under a storage root at a relative path.
    storage_root_id     smallint REFERENCES lab.storage_root(root_id),
    relative_path       text,
    description         text,
    created_at          timestamptz NOT NULL DEFAULT now(),
    created_by          uuid REFERENCES lab.person(person_id),
    -- A 'file' lives on the NAS; every other kind is located by URI.
    CONSTRAINT project_artifact_location_ck CHECK (
        (kind = 'file'
             AND storage_root_id IS NOT NULL AND relative_path IS NOT NULL
             AND uri IS NULL)
        OR (kind <> 'file'
             AND uri IS NOT NULL
             AND storage_root_id IS NULL AND relative_path IS NULL)
    ),
    -- See "Relative-path rules" above CREATE TABLE lab.session for the rationale.
    CONSTRAINT project_artifact_path_ck CHECK (
        relative_path IS NULL OR (
                relative_path <> ''
            AND relative_path = btrim(relative_path, E' \t\n\r\f\x0B')
            AND relative_path !~ '^([/\\]|[A-Za-z]:)'
            AND relative_path !~ '\\'
            AND relative_path !~ '(^|/)\.\.(/|$)'
            AND relative_path !~ '(^|/)\.(/|$)'
            AND relative_path !~ '//'
            AND relative_path !~ '/$'
            AND relative_path !~ '[^\x20-\x7e]'
            AND relative_path !~ '[. ](/|$)'
            AND relative_path !~ '[<>:"|?*]')
    ),
    CONSTRAINT project_artifact_time_range_ck CHECK (
        lab.fn_time_in_range(created_at))
);

-- Each project's badge: a small round picture (SVG text) that tells projects
-- apart at a glance in lists, the dashboard and the GUI. The database draws
-- it once, when the project is created (trg_project_badge), and stores it,
-- so every client downloads the same picture and none draws its own.
-- design_no (0-276479) is the design: nine choices (the four colours, the
-- backdrop and its turn, the emblem and its turn, the centre) as one number;
-- lab.fn_project_badge_svg draws it. A new project takes the first design,
-- drawn from SHA-256 of its id, that no other project has
-- (lab.fn_assign_project_badge), so no two projects share one. The badge is
-- not an identifier (the name is). Only the owner changes a badge, with
-- lab.fn_assign_project_badge; the table is mutable and every change is in
-- row_history. generator_version names the drawing rules svg was made with,
-- so a later change to them leaves the badges already drawn as they are.
CREATE TABLE lab.project_badge (
    project_id        uuid PRIMARY KEY REFERENCES lab.project(project_id),
    design_no         integer NOT NULL UNIQUE CHECK (design_no BETWEEN 0 AND 276479),
    generator_version integer NOT NULL CHECK (generator_version >= 1),
    svg               text NOT NULL CHECK (svg LIKE '<svg %</svg>'),
    assigned_at       timestamptz NOT NULL DEFAULT now()
);

-- Whether a project is locked: an append-only log of 'lock' and 'unlock' rows.
-- A project is locked while its latest row (by lock_id) is a 'lock'
-- (lab.project_locked); one without a row never was. While it is locked nothing
-- in it can be changed or added, by anyone, the owner included, until the lock
-- is removed: lab.fn_project_lock_guard refuses the write and says what is held.
-- Written through lab.fn_lock_project and lab.fn_unlock_project, by any member;
-- the row says who and when.
--   lock_id, set_at  the database's (trg_project_lock_policy, under the
--                    project's lock), whatever the client sent.
--   set_by, set_login  the person, and the login that was connected
--                    (trg_project_lock_stamp_login).
--   note             why, if the person says.
CREATE TABLE lab.project_lock (
    lock_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id uuid NOT NULL REFERENCES lab.project(project_id),
    op         text NOT NULL CONSTRAINT project_lock_op_ck CHECK (op IN ('lock', 'unlock')),
    note       text,
    set_at     timestamptz NOT NULL DEFAULT now(),
    set_by     uuid REFERENCES lab.person(person_id),
    set_login  text
);

-- ---------------------------------------------------------------------------
-- Dimensions
-- ---------------------------------------------------------------------------
CREATE TABLE lab.subject (
    -- Lab ID (natural key). Not blank, printable ASCII only (space to '~', as
    -- for a path below) and no leading or trailing space; and unique without
    -- regard to the case of A-Z or to leading zeros (uq_subject_id_key,
    -- lab.fn_subject_id_key): a stray space, tab, line end or no-break space,
    -- or 'subj-id-0042' or 'SUBJ-ID-42' beside 'SUBJ-ID-0042', would be a second
    -- animal that looks the same and silently splits the first one's event
    -- history in two. Refused, never rewritten: an id is stored as written.
    subject_id    text PRIMARY KEY CHECK (
                      subject_id <> '' AND subject_id = btrim(subject_id)
                      AND subject_id !~ '[^\x20-\x7e]'),
    project_id    uuid NOT NULL REFERENCES lab.project(project_id),
    species_code  text REFERENCES lab.species(code),
    sex           char(1) NOT NULL DEFAULT 'U' CHECK (sex IN ('M','F','U')),
    strain        text,
    genotype      text,
    source        text,                         -- 'bred_in_house', 'vendor:...'
    date_of_birth date,                         -- nullable: acquired animals
    notes         text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    created_by    uuid REFERENCES lab.person(person_id),
    -- The database login that added the subject, set by
    -- trg_subject_stamp_login whatever the client sends and never changed
    -- (trg_subject_created_login_guard): lab.row_history does not record an
    -- INSERT.
    created_login text,
    CONSTRAINT subject_time_range_ck CHECK (
        lab.fn_date_in_range(date_of_birth) AND lab.fn_time_in_range(created_at))
);
CREATE UNIQUE INDEX uq_subject_id_key
    ON lab.subject (lab.fn_subject_id_key(subject_id));

-- Relative-path rules (applied to lab.session, lab.artifact,
-- lab.project_artifact, lab.scan_directory and lab.scan_file). Paths are
-- stored *relative* to a storage root so they resolve on every machine that
-- mounts the NAS, which only works if the stored text is genuinely relative
-- and canonical -- one folder or file, one spelling:
--   * non-empty and not padded with white space (space, tab, CR, LF, FF, VT);
--   * no leading '/' or '\' and no 'C:' drive letter — an absolute path baked
--     in from one workstation resolves nowhere else;
--   * forward slashes only — a Windows client writing 'SUBJ-ID-0042\sess01' and a
--     Linux client writing 'SUBJ-ID-0042/sess01' are the same folder, but the
--     UNIQUE constraints below would see two different rows, which defeats
--     both the session-to-folder mapping and artifact de-duplication;
--   * no empty segment ('//'), no '.' segment and no trailing '/', for the
--     same reason: 'C1/sess01', 'C1//sess01', 'C1/./sess01' and 'C1/sess01/'
--     are one folder;
--   * no '..' segments, which would let a stored path escape its storage root;
--   * printable ASCII only (space to '~'), and none of the characters Windows
--     forbids in a name (< > : " | ? *). Outside ASCII one name has several
--     spellings: 'é' is one code point or two (macOS writes the second form,
--     Windows the first), and case folding differs between platforms and
--     between PostgreSQL's collations, so one file could be two paths. A
--     reserved character makes a path no Windows workstation can open. Such
--     a path is refused, never rewritten: the file is renamed on the NAS;
--   * no file or folder name that ends in a period or a space. Windows drops
--     both from the end of a name, so 'REV-1.' and 'REV-1' are one folder to a
--     Windows workstation and two paths to the UNIQUE constraints; refused,
--     never rewritten, for the same reason.
-- trg_*_normalize_path rewrites a path on the way in with
-- lab.fn_normalized_path (backslashes to '/', the white space at either end,
-- runs of '/', '.' segments and a trailing '/' removed), so most of these
-- clauses are post-normalization invariants rather than something a caller
-- normally trips over; what normalizing cannot repair (an absolute path, a
-- drive letter, a '..' segment, nothing left) is refused. A client that looks
-- a row up by a path it was given compares with lab.fn_normalized_path(<given>),
-- the one definition, never with the text as given.
-- The predicate is inlined rather than factored into a helper function so that
-- the constraints carry no dependency on restore order in a pg_dump/pg_restore.
CREATE TABLE lab.session (
    session_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subject_id      text NOT NULL REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    label           text NOT NULL CHECK (label <> '' AND label = btrim(label)),
    storage_root_id smallint NOT NULL REFERENCES lab.storage_root(root_id),
    relative_path   text NOT NULL,              -- 'subject/session' under root
    started_at      timestamptz,
    ended_at        timestamptz,
    rig             text,
    notes           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    created_by      uuid REFERENCES lab.person(person_id),
    -- The login that added the session (trg_session_stamp_login); see
    -- lab.subject.
    created_login   text,
    UNIQUE (subject_id, label),
    UNIQUE (storage_root_id, relative_path),
    -- FK target for lab.event / lab.artifact, so a row cannot claim a session
    -- that belongs to a different subject (see event_session_subject_fk).
    UNIQUE (session_id, subject_id),
    CONSTRAINT session_interval_ck CHECK (ended_at IS NULL OR started_at IS NULL
                                          OR ended_at >= started_at),
    CONSTRAINT session_time_range_ck CHECK (
        lab.fn_time_in_range(started_at) AND lab.fn_time_in_range(ended_at)
        AND lab.fn_time_in_range(created_at)),
    CONSTRAINT session_path_ck CHECK (
            relative_path <> ''
        AND relative_path = btrim(relative_path, E' \t\n\r\f\x0B')
        AND relative_path !~ '^([/\\]|[A-Za-z]:)'
        AND relative_path !~ '\\'
        AND relative_path !~ '(^|/)\.\.(/|$)'
        AND relative_path !~ '(^|/)\.(/|$)'
        AND relative_path !~ '//'
        AND relative_path !~ '/$'
        AND relative_path !~ '[^\x20-\x7e]'
        AND relative_path !~ '[. ](/|$)'
        AND relative_path !~ '[<>:"|?*]')
);

-- ---------------------------------------------------------------------------
-- Breeding colony and IACUC protocols
-- ---------------------------------------------------------------------------
-- The colony's breeder pairs and their litters, and the IACUC protocols the
-- animals are used under. The pairs, litters, protocols and the approved
-- numbers of animals are records the lab keeps up to date, so they are
-- mutable and every change goes to lab.row_history, like lab.subject. Which
-- protocol an animal is on is not: it is an append-only log
-- (lab.protocol_assignment) whose latest row that is not withdrawn is the
-- animal's protocol now, so the history of every animal on every protocol is
-- kept, as tags and variables keep theirs.

-- A breeding pair. Its dam and sire are subjects (BF-n, BM-n), so a subject
-- rename cascades here; the table is mutable, so the cascade is an ordinary
-- UPDATE that lab.row_history records. Either parent may be unrecorded.
CREATE TABLE lab.breeder_pair (
    pair_code       text PRIMARY KEY,            -- 'A' .. 'FF'
    dam_subject_id  text REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    sire_subject_id text REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    arrived_on      date,
    retired_on      date,
    notes           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    created_by      uuid REFERENCES lab.person(person_id),
    -- The login that added the pair (trg_breeder_pair_stamp_login); see
    -- lab.subject.
    created_login   text,
    -- As for a subject id: a code with a stray space is a second pair that
    -- looks the same.
    CONSTRAINT breeder_pair_code_ck CHECK (pair_code <> '' AND pair_code = btrim(pair_code)),
    CONSTRAINT breeder_pair_parents_distinct_ck CHECK (
        dam_subject_id IS NULL OR sire_subject_id IS NULL OR dam_subject_id <> sire_subject_id),
    CONSTRAINT breeder_pair_dates_ck CHECK (
        retired_on IS NULL OR arrived_on IS NULL OR retired_on >= arrived_on),
    CONSTRAINT breeder_pair_time_range_ck CHECK (
        lab.fn_date_in_range(arrived_on) AND lab.fn_date_in_range(retired_on)
        AND lab.fn_time_in_range(created_at))
);

-- A litter of a pair. n_pups is the count the breeding record gives, which
-- can be fewer than the animals filed under the litter; it is kept as the
-- record has it and never derived from them. scheduled_wean_on is the date
-- the record plans for weaning, not an event: a wean that happened is a
-- husbandry event. lab.birth_event.litter_id refers to this table, so a
-- litter with births can be neither deleted nor given another id.
CREATE TABLE lab.litter (
    litter_id         text PRIMARY KEY,          -- 'LITTER-ID-1'
    pair_code         text REFERENCES lab.breeder_pair(pair_code) ON UPDATE CASCADE,
    litter_number     integer,                   -- the pair's 1st, 2nd, ... litter
    born_on           date,
    n_pups            integer,
    scheduled_wean_on date,
    claimed_by        uuid REFERENCES lab.person(person_id),
    notes             text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    created_by        uuid REFERENCES lab.person(person_id),
    -- The login that added the litter (trg_litter_stamp_login); see
    -- lab.subject.
    created_login     text,
    CONSTRAINT litter_id_ck CHECK (litter_id <> '' AND litter_id = btrim(litter_id)),
    CONSTRAINT litter_number_ck CHECK (litter_number IS NULL OR litter_number > 0),
    CONSTRAINT litter_n_pups_ck CHECK (n_pups IS NULL OR n_pups >= 0),
    CONSTRAINT uq_litter_pair_number UNIQUE (pair_code, litter_number),
    CONSTRAINT litter_time_range_ck CHECK (
        lab.fn_date_in_range(born_on) AND lab.fn_date_in_range(scheduled_wean_on)
        AND lab.fn_time_in_range(created_at))
);

-- An IACUC protocol, keyed by its code ('R-JUN-22-31'). The animals on it
-- refer to the code (lab.protocol_assignment), so once it has an assignment
-- its code never changes. A protocol is in force through expires_on, the
-- last day of its approval; lab.fn_protocol_expired is the one definition of
-- "expired".
CREATE TABLE lab.protocol (
    code        text PRIMARY KEY,
    title       text,
    description text,
    approved_on date,
    expires_on  date,
    created_at  timestamptz NOT NULL DEFAULT now(),
    created_by  uuid REFERENCES lab.person(person_id),
    -- The login that added the protocol (trg_protocol_stamp_login); see
    -- lab.subject.
    created_login text,
    CONSTRAINT protocol_code_ck CHECK (code <> '' AND code = btrim(code)),
    CONSTRAINT protocol_dates_ck CHECK (
        expires_on IS NULL OR approved_on IS NULL OR expires_on >= approved_on),
    CONSTRAINT protocol_time_range_ck CHECK (
        lab.fn_date_in_range(approved_on) AND lab.fn_date_in_range(expires_on)
        AND lab.fn_time_in_range(created_at))
);

-- How many animals of one species a protocol is approved for, as the
-- approval letter states it (typed in by hand). lab.protocol_usage compares
-- it with the animals assigned; lab.fn_check_integrity reports a protocol
-- that has more of a species than approved, or animals of a species it has
-- no row for (protocol_limit_exceeded).
CREATE TABLE lab.protocol_species_limit (
    protocol_code text NOT NULL REFERENCES lab.protocol(code) ON UPDATE CASCADE,
    species_code  text NOT NULL REFERENCES lab.species(code),
    approved_n    integer NOT NULL,
    note          text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    created_by    uuid REFERENCES lab.person(person_id),
    PRIMARY KEY (protocol_code, species_code),
    CONSTRAINT protocol_species_limit_n_ck CHECK (approved_n >= 0),
    CONSTRAINT protocol_species_limit_time_range_ck CHECK (
        lab.fn_time_in_range(created_at))
);

-- Which protocol a subject is on, from when: an append-only log, one row per
-- assignment. A subject's protocol now is its latest assignment that has not
-- been withdrawn (lab.protocol_assignment_current); moving an animal to
-- another protocol is a new row, and the earlier ones stay as its history.
--   assigned_on     the date the animal went onto the protocol, as the record
--                   says. NULL when the record gives no date (the Master Log
--                   has none): "not recorded", never a date made up.
--   attributes      where the row came from, for an importer
--                   ({"import": {...}}), like lab.event.attributes.
--   assignment_id,  the database's, whatever the client sends: drawn and set
--   assigned_at     by trg_protocol_assignment_policy once it holds its lock
--                   per subject, so "latest" is the order in which the
--                   database took the rows (see lab.tag_assignment).
--   assigned_by,    the person, as the client names them, else the person
--   assigned_login  mapped to the login; and the login itself, stamped by
--                   trg_protocol_assignment_stamp_login.
-- An assignment entered in error is withdrawn by a row of
-- lab.protocol_assignment_withdrawal, never by changing this one.
--
-- No stored or derived id beyond subject_id, for the reason given at
-- lab.tag_assignment: a subject rename cascades into subject_id here, and
-- fn_forbid_mutation admits that cascade only if every other column is
-- unchanged.
CREATE TABLE lab.protocol_assignment (
    assignment_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_id     text NOT NULL REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    protocol_code  text NOT NULL REFERENCES lab.protocol(code),
    assigned_on    date,
    note           text,
    attributes     jsonb NOT NULL DEFAULT '{}'::jsonb,
    assigned_at    timestamptz NOT NULL DEFAULT now(),
    assigned_by    uuid REFERENCES lab.person(person_id),
    assigned_login text,
    CONSTRAINT protocol_assignment_attributes_object_ck CHECK (jsonb_typeof(attributes) = 'object'),
    CONSTRAINT protocol_assignment_time_range_ck CHECK (
        lab.fn_date_in_range(assigned_on))
);

-- The withdrawal of an assignment entered in error -- a wrong animal, a
-- wrong protocol, an assignment made twice. It has the shape of
-- lab.retraction, which withdraws an event or an artifact: one row per
-- withdrawn assignment (uq), a stated reason, who and when. A withdrawn
-- assignment stays in the log but is neither a subject's current protocol
-- nor counted against a protocol's approved number; withdrawing a subject's
-- latest assignment makes the one before it current again. A withdrawal is
-- permanent: to put the animal back on the protocol, assign it again.
--   withdrawal_id,  the database's (trg_protocol_assignment_withdrawal_policy,
--   withdrawn_at    under the assignment's subject lock).
--   withdrawn_by,   as assigned_by / assigned_login
--   withdrawn_login (trg_protocol_assignment_withdrawal_stamp_login).
CREATE TABLE lab.protocol_assignment_withdrawal (
    withdrawal_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assignment_id   bigint NOT NULL REFERENCES lab.protocol_assignment(assignment_id),
    reason          text NOT NULL,
    withdrawn_at    timestamptz NOT NULL DEFAULT now(),
    withdrawn_by    uuid REFERENCES lab.person(person_id),
    withdrawn_login text,
    CONSTRAINT uq_protocol_assignment_withdrawal UNIQUE (assignment_id),
    -- A withdrawal with no stated reason is indistinguishable from data loss.
    CONSTRAINT protocol_assignment_withdrawal_reason_ck CHECK (btrim(reason) <> '')
);

-- Where the colony's facts are entered: the switch of the transition from the
-- lab's master log (a Google Sheet) to this database
-- (design_docs/master-log-sync.md). One row, which always exists.
--   entered_in   'database'    here, by any member: the state of a fresh
--                              install and the lasting one after the cut-over.
--                'master_log'  in the Sheet only. tools/sync_master_log.py
--                              copies it here, and what it copies is written
--                              by its login (a member of the group role
--                              lab_log_sync) and by a role with the owner's
--                              privileges; anyone else is refused by
--                              lab.fn_require_colony_entry, which is the one
--                              definition and lists what is held.
-- Only the owner changes it, by a plain UPDATE in a transaction of its own:
--     UPDATE lab.colony_entry SET entered_in = 'master_log';
-- (design_docs/grants.sql); who did and when is in lab.row_history.
CREATE TABLE lab.colony_entry (
    only_row   boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    entered_in text NOT NULL DEFAULT 'database',
    CONSTRAINT colony_entry_entered_in_ck CHECK (entered_in IN ('master_log', 'database'))
);
INSERT INTO lab.colony_entry (entered_in) VALUES ('database');

-- ---------------------------------------------------------------------------
-- Event base
-- ---------------------------------------------------------------------------
CREATE TABLE lab.event (
    event_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_type  text NOT NULL REFERENCES lab.event_type(code),
    subject_id  text REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    session_id  uuid REFERENCES lab.session(session_id),
    occurred_at timestamptz NOT NULL,           -- when it happened in the lab
    recorded_at timestamptz NOT NULL DEFAULT now(),  -- when the row was inserted
    recorded_by uuid REFERENCES lab.person(person_id),
    supersedes  uuid REFERENCES lab.event(event_id),
    notes       text,
    attributes  jsonb NOT NULL DEFAULT '{}'::jsonb,
    -- The database login that inserted the row, set by trg_event_stamp_login
    -- whatever the client sends. recorded_by is the person the client says
    -- made the entry; this is who was actually connected. NULL only for rows
    -- that predate pre-launch schema version 4.
    recorded_login text,
    CHECK (supersedes <> event_id),
    -- attributes is an open extension point, but it must stay an *object*:
    -- a client that writes a bare array or scalar breaks every consumer that
    -- does attributes->>'key', and the GIN index below assumes object shape.
    CONSTRAINT event_attributes_object_ck CHECK (jsonb_typeof(attributes) = 'object'),
    -- Every event is about an animal except an analysis run, which may span
    -- several (a cross-animal analysis). A birth, surgery, recording, behavior,
    -- husbandry, endpoint or histology event with no subject is an entry
    -- error that every per-subject view would silently drop. A session-only
    -- insert still passes: trg_event_fill_subject runs BEFORE INSERT, ahead of
    -- this CHECK, and fills subject_id in from the session.
    CONSTRAINT event_subject_required_ck CHECK (
        subject_id IS NOT NULL OR event_type = 'analysis'),
    UNIQUE (event_id, event_type),              -- FK target for detail tables
    -- An event that names a session must name that session's subject. Without
    -- this an event could be filed under animal A while pointing at a session
    -- belonging to animal B — the row looks fine in isolation and silently
    -- corrupts every per-subject rollup. trg_event_fill_subject (below) fills
    -- subject_id in from the session when the caller omits it, so this is a
    -- consistency check rather than an extra field callers must remember.
    -- Deliberately NO ACTION, not ON UPDATE CASCADE. During a subject rename
    -- both lab.session.subject_id and lab.event.subject_id are already updated
    -- by their own cascades from lab.subject; adding a second cascade path
    -- into this same column would update the same event row twice within one
    -- command ("tuple to be updated was already modified..."). NO ACTION is
    -- checked at end of statement, by which point both sides are consistent.
    CONSTRAINT event_session_subject_fk FOREIGN KEY (session_id, subject_id)
        REFERENCES lab.session(session_id, subject_id),
    CONSTRAINT event_time_range_ck CHECK (
        lab.fn_time_in_range(occurred_at) AND lab.fn_time_in_range(recorded_at)),
    -- attributes.work_key names the work an event records, as whatever did
    -- the work names it (lab.fn_record_event sets it from a record's
    -- work_key). It is compared byte for byte, never folded, so it is held to
    -- characters that have one spelling: printable ASCII without a space.
    CONSTRAINT event_work_key_ck CHECK (
        NOT attributes ? 'work_key'
        OR (jsonb_typeof(attributes->'work_key') = 'string'
            AND attributes->>'work_key' ~ '^[\x21-\x7e]{1,200}$'))
);
-- Linear correction history: each row corrected by at most one successor.
CREATE UNIQUE INDEX uq_event_supersedes
    ON lab.event (supersedes) WHERE supersedes IS NOT NULL;
-- One piece of work is one event: among the events that are no correction, a
-- work key names one event of a type. A correction keeps or drops the key
-- with its attributes and is not counted (as uq_artifact_file_original counts
-- original registrations only): the work stays that of the event it corrects,
-- which lab.fn_record_event finds here and follows to its version in force.
CREATE UNIQUE INDEX uq_event_work_key_original
    ON lab.event (event_type, (attributes->>'work_key'))
    WHERE supersedes IS NULL AND attributes ? 'work_key';

-- ---------------------------------------------------------------------------
-- Event detail tables (class-table inheritance)
-- ---------------------------------------------------------------------------
CREATE TABLE lab.birth_event (
    event_id        uuid PRIMARY KEY,
    event_type      text NOT NULL DEFAULT 'birth' CHECK (event_type = 'birth'),
    dam_subject_id  text REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    sire_subject_id text REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    -- The litter the animal was born in. No cascade: this row is
    -- append-only, so a litter with births keeps its id. A birth whose dam
    -- or sire is not its litter's pair's is reported
    -- (birth_parents_disagree_with_litter).
    litter_id       text REFERENCES lab.litter(litter_id),
    -- NaN and the infinities are not measurements, here and in every numeric
    -- detail column below: in PostgreSQL NaN sorts above every number, so
    -- "> 0" alone lets it and Infinity in.
    birth_weight_g  numeric CHECK (birth_weight_g IS NULL
                                   OR (birth_weight_g > 0 AND birth_weight_g NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))),
    CONSTRAINT birth_parents_distinct_ck CHECK (dam_subject_id IS NULL
                                                OR sire_subject_id IS NULL
                                                OR dam_subject_id <> sire_subject_id),
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type)
);

CREATE TABLE lab.surgery_event (
    event_id        uuid PRIMARY KEY,
    event_type      text NOT NULL DEFAULT 'surgery' CHECK (event_type = 'surgery'),
    procedure       text,
    surgeon_id      uuid REFERENCES lab.person(person_id),
    anesthesia      text,
    target_region   text,
    hemisphere      text CHECK (hemisphere IN ('L','R','bilateral')),
    stereotax_ap_mm numeric CHECK (stereotax_ap_mm IS NULL OR stereotax_ap_mm NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric)),
    stereotax_ml_mm numeric CHECK (stereotax_ml_mm IS NULL OR stereotax_ml_mm NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric)),
    stereotax_dv_mm numeric CHECK (stereotax_dv_mm IS NULL OR stereotax_dv_mm NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric)),
    probe_id        uuid REFERENCES lab.probe(probe_id),
    outcome         text,
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type)
);

CREATE TABLE lab.recording_event (
    event_id                uuid PRIMARY KEY,
    event_type              text NOT NULL DEFAULT 'recording'
                                 CHECK (event_type = 'recording'),
    acquisition_system_code text REFERENCES lab.acquisition_system(code),
    probe_id                uuid REFERENCES lab.probe(probe_id),
    modality                text NOT NULL DEFAULT 'ephys'
                                 CHECK (modality IN ('ephys','video','behavior','multimodal')),
    sample_rate_hz          numeric CHECK (sample_rate_hz IS NULL
                                 OR (sample_rate_hz > 0 AND sample_rate_hz NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))),
    n_channels              integer CHECK (n_channels IS NULL OR n_channels > 0),
    duration_s              numeric CHECK (duration_s IS NULL
                                 OR (duration_s >= 0 AND duration_s NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))),
    stimulus_protocol       text,
    hardware_config         jsonb CHECK (hardware_config IS NULL
                                         OR jsonb_typeof(hardware_config) = 'object'),
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type)
);

CREATE TABLE lab.behavior_event (
    event_id         uuid PRIMARY KEY,
    event_type       text NOT NULL DEFAULT 'behavior' CHECK (event_type = 'behavior'),
    task             text,
    paradigm         text,
    stage            text,
    trials_completed integer CHECK (trials_completed IS NULL OR trials_completed >= 0),
    -- Deliberately only bounded below: labs record performance as either a
    -- proportion (0-1) or a percentage (0-100), so an upper bound would reject
    -- one convention or the other. Pick one per task and keep it consistent.
    performance      numeric CHECK (performance IS NULL
                          OR (performance >= 0 AND performance NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))),
    reward           text,
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type)
);

CREATE TABLE lab.husbandry_event (
    event_id      uuid PRIMARY KEY,
    event_type    text NOT NULL DEFAULT 'husbandry' CHECK (event_type = 'husbandry'),
    measure       text NOT NULL CHECK (btrim(measure) <> ''),
                                 -- 'weight','health_check','water_restriction',...
    weight_g      numeric CHECK (weight_g IS NULL
                       OR (weight_g > 0 AND weight_g NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))),
    water_ml      numeric CHECK (water_ml IS NULL
                       OR (water_ml >= 0 AND water_ml NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))),
    health_status text,
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type)
);

CREATE TABLE lab.endpoint_event (
    event_id           uuid PRIMARY KEY,
    event_type         text NOT NULL DEFAULT 'endpoint' CHECK (event_type = 'endpoint'),
    method             text,             -- 'perfusion','overdose',...
    perfusion_fixative text,
    tissue_collected   boolean,
    disposition        text,
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type)
);

CREATE TABLE lab.histology_event (
    event_id      uuid PRIMARY KEY,
    event_type    text NOT NULL DEFAULT 'histology' CHECK (event_type = 'histology'),
    technique     text,
    target_region text,
    stain         text,
    microscope    text,
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type)
);

CREATE TABLE lab.analysis_event (
    event_id      uuid PRIMARY KEY,
    event_type    text NOT NULL DEFAULT 'analysis' CHECK (event_type = 'analysis'),
    pipeline_id   uuid REFERENCES lab.pipeline(pipeline_id),
    pipeline_name text,               -- denormalized snapshot of the name
    code_version  text,               -- git SHA / release tag (reproducibility)
    parameters    jsonb NOT NULL DEFAULT '{}'::jsonb
                      CHECK (jsonb_typeof(parameters) = 'object'),
    -- OS / package versions / container digest
    environment   jsonb CHECK (environment IS NULL
                               OR jsonb_typeof(environment) = 'object'),
    started_at    timestamptz,
    finished_at   timestamptz,
    status        text CHECK (status IN ('running','succeeded','failed')),
    CONSTRAINT analysis_interval_ck CHECK (finished_at IS NULL OR started_at IS NULL
                                           OR finished_at >= started_at),
    -- A run still in flight cannot already have a finish time. The converse
    -- (succeeded/failed implies finished_at IS NOT NULL) is deliberately NOT
    -- enforced: back-filled historical runs legitimately know their outcome
    -- but not their wall-clock finish.
    CONSTRAINT analysis_running_unfinished_ck CHECK (
        status IS DISTINCT FROM 'running' OR finished_at IS NULL),
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type),
    CONSTRAINT analysis_event_time_range_ck CHECK (
        lab.fn_time_in_range(started_at) AND lab.fn_time_in_range(finished_at))
);

-- ---------------------------------------------------------------------------
-- Artifacts & provenance edges
-- ---------------------------------------------------------------------------
CREATE TABLE lab.artifact (
    artifact_id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    produced_by_event_id uuid NOT NULL REFERENCES lab.event(event_id),
    storage_root_id      smallint NOT NULL REFERENCES lab.storage_root(root_id),
    relative_path        text NOT NULL,
    checksum             text NOT NULL,
    checksum_algo        text NOT NULL DEFAULT 'sha256'
                             CHECK (checksum_algo IN ('sha256','md5','blake3')),
    size_bytes           bigint CHECK (size_bytes IS NULL OR size_bytes >= 0),
    role                 text REFERENCES lab.artifact_role(code),
    format               text,                    -- 'rhd','dat','npy','mp4','png'
    subject_id           text REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    session_id           uuid REFERENCES lab.session(session_id),
    supersedes           uuid REFERENCES lab.artifact(artifact_id),
    created_at           timestamptz NOT NULL DEFAULT now(),
    created_by           uuid REFERENCES lab.person(person_id),
    attributes           jsonb NOT NULL DEFAULT '{}'::jsonb,
    -- Login that inserted the row (trg_artifact_stamp_login); see lab.event.
    created_login        text,
    CHECK (supersedes <> artifact_id),
    CONSTRAINT artifact_attributes_object_ck CHECK (jsonb_typeof(attributes) = 'object'),
    -- File identity (storage_root_id, relative_path, checksum) is de-duplicated
    -- by uq_artifact_file_original and trg_artifact_unique_active below, not by
    -- a table-wide UNIQUE: a correction to an artifact's metadata, or to the
    -- event that produced it, is a new row describing the *same* file.
    -- Same subject/session agreement rule as lab.event; see the comment there.
    -- NO ACTION for the same reason as event_session_subject_fk above.
    CONSTRAINT artifact_session_subject_fk FOREIGN KEY (session_id, subject_id)
        REFERENCES lab.session(session_id, subject_id),
    -- FK target for lab.scan_file, so a row of the scan memory cannot name an
    -- artifact that describes another path than its own. None of the three
    -- columns is a subject id, so a subject rename does not touch the key.
    UNIQUE (artifact_id, storage_root_id, relative_path),
    -- This whole table exists to make file integrity checkable, so a checksum
    -- that cannot possibly be one is worse than useless: a nightly verifier
    -- would report 'mismatch' forever with no way to tell a corrupted file from
    -- a malformed registration. Require the exact hex width of the declared
    -- algorithm. trg_artifact_normalize lower-cases the value first, so mixed
    -- case is accepted on input but stored canonically -- without that, 'AB..'
    -- and 'ab..' are two different keys to uq_artifact_file_original (below)
    -- and the same bytes get registered twice.
    CONSTRAINT artifact_checksum_format_ck CHECK (
        checksum ~ '^[0-9a-f]+$'
        AND length(checksum) = CASE checksum_algo
                                   WHEN 'md5'    THEN 32
                                   WHEN 'sha256' THEN 64
                                   WHEN 'blake3' THEN 64
                                   -- No silent pass-through: an algorithm added
                                   -- to the checksum_algo CHECK but not here
                                   -- must fail loudly rather than quietly
                                   -- disabling width validation (a CASE with no
                                   -- ELSE yields NULL, and `length = NULL` is
                                   -- NULL, which a CHECK accepts).
                                   ELSE -1
                               END),
    -- See "Relative-path rules" above CREATE TABLE lab.session.
    CONSTRAINT artifact_path_ck CHECK (
            relative_path <> ''
        AND relative_path = btrim(relative_path, E' \t\n\r\f\x0B')
        AND relative_path !~ '^([/\\]|[A-Za-z]:)'
        AND relative_path !~ '\\'
        AND relative_path !~ '(^|/)\.\.(/|$)'
        AND relative_path !~ '(^|/)\.(/|$)'
        AND relative_path !~ '//'
        AND relative_path !~ '/$'
        AND relative_path !~ '[^\x20-\x7e]'
        AND relative_path !~ '[. ](/|$)'
        AND relative_path !~ '[<>:"|?*]'),
    CONSTRAINT artifact_time_range_ck CHECK (
        lab.fn_time_in_range(created_at))
);
CREATE UNIQUE INDEX uq_artifact_supersedes
    ON lab.artifact (supersedes) WHERE supersedes IS NOT NULL;
-- One original registration per file: the same bytes at the same path cannot
-- be registered twice. Corrections (supersedes IS NOT NULL) are exempt because
-- a correction that only changes role/format/session/attributes, or re-points
-- produced_by_event_id at a corrected event, necessarily describes the same
-- file as the row it replaces. trg_artifact_unique_active (below) closes the
-- remaining gap: no two *active* rows may describe the same file.
CREATE UNIQUE INDEX uq_artifact_file_original
    ON lab.artifact (storage_root_id, relative_path, checksum)
    WHERE supersedes IS NULL;

-- An edge can be added to an event at any later time and by any member, so
-- each says who added it and when, from the database whatever the client sends
-- (trg_event_input_stamp_login): recorded_login is the login, recorded_at the
-- database's clock. On a correction's copy of an edge they are the
-- correction's. An event that a correction has replaced takes no new edge
-- (trg_event_input_acyclic).
CREATE TABLE lab.event_input (
    event_id       uuid NOT NULL REFERENCES lab.event(event_id),
    artifact_id    uuid NOT NULL REFERENCES lab.artifact(artifact_id),
    role           text,
    recorded_login text,
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (event_id, artifact_id)
);

CREATE TABLE lab.artifact_verification (
    verification_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    artifact_id       uuid NOT NULL REFERENCES lab.artifact(artifact_id),
    verified_at       timestamptz NOT NULL DEFAULT now(),
    verified_by       uuid REFERENCES lab.person(person_id),
    status            text NOT NULL CHECK (status IN ('ok','missing','mismatch')),
    observed_checksum text,
    -- Login that inserted the row (trg_artifact_verification_stamp_login).
    verified_login    text,
    -- 'mismatch' is the one status that is actionable, and it is unactionable
    -- without the checksum that was actually observed.
    CONSTRAINT verification_mismatch_ck CHECK (
        status <> 'mismatch' OR observed_checksum IS NOT NULL),
    CONSTRAINT verification_checksum_format_ck CHECK (
        observed_checksum IS NULL OR observed_checksum ~ '^[0-9a-f]+$'),
    CONSTRAINT artifact_verification_time_range_ck CHECK (
        lab.fn_time_in_range(verified_at))
);

-- Repeats of a check's result. A file checked every week is found, almost
-- every week, as it was: the same status and the same observed checksum. A
-- row per check would grow with files x checks, and each repeat says one
-- thing more than the check it repeats: when the result was seen last. So
-- lab.fn_record_verification appends a row to lab.artifact_verification
-- only when a check's result differs from the file's latest one (or is
-- dated before that result was last seen), and otherwise counts the check
-- here, against the log row whose result it repeats: how many checks
-- repeated it (n_repeats), and the latest of them, by whom and as which
-- login. Every change of a file's result stays a row of the log, with the
-- time it was first seen (verified_at) and here the time it was last seen,
-- so the interval in which a file went bad (between its last 'ok' and its
-- first 'mismatch' or 'missing') is kept. What is not kept is the time of
-- each check in between. A raw INSERT into lab.artifact_verification is
-- still a check, appended as it always was.
--
-- Mutable, but only forward (trg_verification_repeat_guard): a row counts
-- one repeat when it is made, one more at each change, its latest time never
-- goes back, the log row it counts against never changes, nothing is
-- deleted, and the login is the database's. Not in lab.row_history: each
-- change is one more repeat of a result already recorded, and a history row
-- for each would be the row per check this table exists to avoid.
CREATE TABLE lab.artifact_verification_repeat (
    verification_id     bigint PRIMARY KEY
                            REFERENCES lab.artifact_verification(verification_id),
    n_repeats           integer NOT NULL CHECK (n_repeats > 0),
    last_verified_at    timestamptz NOT NULL,
    last_verified_by    uuid REFERENCES lab.person(person_id),
    -- Login that made the latest repeat (trg_verification_repeat_guard).
    last_verified_login text,
    CONSTRAINT artifact_verification_repeat_time_range_ck CHECK (
        lab.fn_time_in_range(last_verified_at))
);

-- ---------------------------------------------------------------------------
-- Retractions
-- ---------------------------------------------------------------------------
-- A correction replaces a statement of fact with a better one; a retraction
-- withdraws a row that should never have been written at all -- an event
-- entered twice, a file registered by mistake. Before this table the only way
-- to hide such a row was to invent a successor of the same type. Like every
-- other change to the log it is appended, never applied in place: one row per
-- retracted event or artifact, with the reason, and the *_active views leave
-- retracted rows out. A retraction is permanent; to bring a retracted row
-- back, supersede it (the successor is an ordinary active row). A form entry
-- withdrawn is not brought back: its correction is refused
-- (lab.fn_supersede_same_type).
CREATE TABLE lab.retraction (
    retraction_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity_kind     text NOT NULL,
    event_id        uuid REFERENCES lab.event(event_id),
    artifact_id     uuid REFERENCES lab.artifact(artifact_id),
    reason          text NOT NULL,
    retracted_at    timestamptz NOT NULL DEFAULT now(),
    retracted_by    uuid REFERENCES lab.person(person_id),
    -- Login that inserted the row (trg_retraction_stamp_login).
    retracted_login text,
    CONSTRAINT retraction_kind_ck CHECK (entity_kind IN ('event','artifact')),
    CONSTRAINT retraction_entity_ck CHECK (
            (entity_kind = 'event')    = (event_id IS NOT NULL)
        AND (entity_kind = 'artifact') = (artifact_id IS NOT NULL)),
    -- A retraction with no stated reason is indistinguishable from data loss.
    CONSTRAINT retraction_reason_ck CHECK (btrim(reason) <> ''),
    CONSTRAINT retraction_time_range_ck CHECK (
        lab.fn_time_in_range(retracted_at))
);
-- A row is retracted at most once.
CREATE UNIQUE INDEX uq_retraction_event
    ON lab.retraction (event_id) WHERE event_id IS NOT NULL;
CREATE UNIQUE INDEX uq_retraction_artifact
    ON lab.retraction (artifact_id) WHERE artifact_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- File disposition: what became of a registered file
-- ---------------------------------------------------------------------------
-- An artifact row states that a file with these bytes was produced at this
-- path. When the file is later overwritten (a step run again), moved (copied
-- elsewhere and the original removed) or deleted (a clean-up), that statement
-- is still true, and the analyses that read the old bytes must go on pointing
-- at the row. So the row is neither superseded -- a correction, which lineage
-- follows to the successor (fn_artifact_lineage, follow_corrections) -- nor
-- retracted, which says it was entered in error. A disposition records what
-- happened to the file instead, and lab.artifact_present leaves the row out.
--
-- Like a verification (lab.artifact_verification_latest), a disposition
-- belongs to the *file* -- (storage root, relative path, checksum) -- not to
-- one row: a correction of the artifact row describes the same file and
-- shares its dispositions. The latest disposition of a file, in insertion
-- order (disposition_id), is its state:
--   replaced  other bytes are at the path now (successor: the row for them,
--             at the same path, if it is registered)
--   moved     the bytes are elsewhere now (successor: the row there, required,
--             with the same checksum at another path)
--   deleted   the file is gone
--   restored  the same bytes are back at the path (after any of the above)
-- trg_artifact_disposition_policy keeps the sequence meaningful: a file is
-- disposed of only while present, restored only while disposed of.
CREATE TABLE lab.artifact_disposition (
    disposition_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    artifact_id           uuid NOT NULL REFERENCES lab.artifact(artifact_id),
    disposition           text NOT NULL,
    successor_artifact_id uuid REFERENCES lab.artifact(artifact_id),
    occurred_at           timestamptz NOT NULL,      -- when it happened to the file
    recorded_at           timestamptz NOT NULL DEFAULT now(),
    recorded_by           uuid REFERENCES lab.person(person_id),
    note                  text,
    attributes            jsonb NOT NULL DEFAULT '{}'::jsonb,
    -- Login that inserted the row (trg_artifact_disposition_stamp_login).
    recorded_login        text,
    CONSTRAINT disposition_kind_ck CHECK (
        disposition IN ('replaced', 'moved', 'deleted', 'restored')),
    CONSTRAINT disposition_successor_ck CHECK (
        CASE disposition
            WHEN 'moved'    THEN successor_artifact_id IS NOT NULL
            WHEN 'deleted'  THEN successor_artifact_id IS NULL
            WHEN 'restored' THEN successor_artifact_id IS NULL
            ELSE true
        END),
    CONSTRAINT disposition_not_self_ck CHECK (successor_artifact_id <> artifact_id),
    CONSTRAINT disposition_attributes_object_ck CHECK (jsonb_typeof(attributes) = 'object'),
    CONSTRAINT artifact_disposition_time_range_ck CHECK (
        lab.fn_time_in_range(occurred_at) AND lab.fn_time_in_range(recorded_at))
);

-- ---------------------------------------------------------------------------
-- Copies: which registered file a file was copied from
-- ---------------------------------------------------------------------------
-- A copy is the same bytes at another place, kept alongside the original
-- (where a move takes the original away: a 'moved' disposition). Both files
-- have artifact rows of their own; a row here says that the file of
-- artifact_id was copied from the file of source_artifact_id. Like a
-- disposition it belongs to the *files* -- (storage root, relative path,
-- checksum) -- not to the two rows: a correction of either row describes the
-- same file. trg_artifact_copy_policy holds it to what a copy is:
--   * the two rows have the same checksum and checksum algorithm, and are at
--     different places (another storage root or another path);
--   * a file is a copy of one file: no second row here for the copy's file;
--   * no file is, through a chain of copies, a copy of itself.
-- An append-only log: a copy recorded in error is not undone here (retract
-- the copy's artifact row if the row itself was entered in error).
CREATE TABLE lab.artifact_copy (
    copy_id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    artifact_id        uuid NOT NULL REFERENCES lab.artifact(artifact_id),  -- the copy
    source_artifact_id uuid NOT NULL REFERENCES lab.artifact(artifact_id),  -- copied from
    recorded_at        timestamptz NOT NULL DEFAULT now(),
    recorded_by        uuid REFERENCES lab.person(person_id),
    note               text,
    -- Login that inserted the row (trg_artifact_copy_stamp_login).
    recorded_login     text,
    CONSTRAINT artifact_copy_not_self_ck CHECK (source_artifact_id <> artifact_id),
    CONSTRAINT artifact_copy_time_range_ck CHECK (
        lab.fn_time_in_range(recorded_at))
);

-- ---------------------------------------------------------------------------
-- Tags
-- ---------------------------------------------------------------------------
-- Hashtag-style labels on events, artifacts, subjects, sessions and projects,
-- for the ad-hoc categories (pipeline stage, cohort, QC outcome, topic) that
-- neither artifact.role nor free-text notes can be queried by. Every tag is
-- 'namespace:value', lower case, from a restricted character set. Only case
-- and surrounding whitespace are normalised on the way in (the same policy as
-- checksums and paths), plus one convenience: a tag written with no colon is
-- a *bare* tag and lands in the reserved 'tag' namespace, so 'auditory_cortex'
-- is stored as 'tag:auditory_cortex' (lab.fn_canonical_tag is the one place
-- that rule lives). Anything else malformed is rejected by the CHECKs below,
-- never rewritten.
--
-- The vocabulary (tag_namespace, tag) is mutable reference data, edited in
-- place and recorded in row_history. Putting a tag on a row is not: the
-- assignments are an append-only log, and an entity's current tags are
-- derived from it by the lab.tag_current view. Clients write through
-- lab.fn_tag.

-- One row per namespace, carrying the policy every tag in it obeys:
--   mutability       'immutable': once a tag of the namespace is on an entity
--                    it can never be removed or replaced (cohort, condition);
--                    'mutable': it can, and the log keeps the history.
--   cardinality      'single': at most one current tag of the namespace per
--                    entity (stage:raw XOR stage:analyzed); 'multi': any number.
--   open_vocabulary  whether lab.fn_tag / lab.fn_register_tag may create a new
--                    value on first use. A closed namespace still accepts a
--                    deliberate INSERT INTO lab.tag; what it stops is a typo
--                    (stage:currated) silently becoming vocabulary.
--   applies_to       the entity kinds its tags may be put on.
-- trg_tag_namespace_guard freezes mutability and cardinality, and lets
-- applies_to only grow, once any tag of the namespace has been assigned; the
-- reserved 'tag' namespace is frozen from the start.
CREATE TABLE lab.tag_namespace (
    namespace       text PRIMARY KEY,
    description     text,
    mutability      text NOT NULL,
    cardinality     text NOT NULL,
    open_vocabulary boolean NOT NULL DEFAULT true,
    applies_to      text[] NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    created_by      uuid REFERENCES lab.person(person_id),
    CONSTRAINT tag_namespace_name_ck CHECK (namespace ~ '^[a-z][a-z0-9_]{0,31}$'),
    CONSTRAINT tag_namespace_mutability_ck CHECK (mutability IN ('mutable','immutable')),
    CONSTRAINT tag_namespace_cardinality_ck CHECK (cardinality IN ('single','multi')),
    CONSTRAINT tag_namespace_applies_to_ck CHECK (
        applies_to <@ ARRAY['event','artifact','subject','session','project']
        AND cardinality(applies_to) > 0),
    CONSTRAINT tag_namespace_time_range_ck CHECK (
        lab.fn_time_in_range(created_at))
);

-- One row per known tag. trg_tag_normalize canonicalises `tag` and fills
-- namespace/value from it, so a client may insert just the tag string. A tag
-- is never renamed (trg_tag_guard): retire it (retired_at) and register the
-- replacement, so the log keeps meaning what it meant.
CREATE TABLE lab.tag (
    tag         text PRIMARY KEY,
    namespace   text NOT NULL REFERENCES lab.tag_namespace(namespace),
    value       text NOT NULL,
    description text,
    retired_at  timestamptz,                 -- no new assignments once set
    created_at  timestamptz NOT NULL DEFAULT now(),
    created_by  uuid REFERENCES lab.person(person_id),
    CONSTRAINT tag_value_ck CHECK (value ~ '^[a-z0-9][a-z0-9_.-]{0,63}$'),
    CONSTRAINT tag_parts_ck CHECK (tag = namespace || ':' || value),
    CONSTRAINT uq_tag_namespace_value UNIQUE (namespace, value),
    CONSTRAINT tag_time_range_ck CHECK (
        lab.fn_time_in_range(retired_at) AND lab.fn_time_in_range(created_at))
);

-- The assignment log: one row per tag put on ('add') or taken off ('remove')
-- an entity. Exactly the id column matching entity_kind is set. The current
-- state is the latest row per (entity, tag) -- see lab.tag_current -- and
-- trg_tag_assignment_policy rejects a row the namespace's policy forbids.
-- "Latest" is assignment_id, so the policy trigger draws it from the
-- sequence once it holds its lock, whatever the client sent.
--
-- Deliberately no stored or generated entity_id column: renaming a subject
-- cascades into subject_id here, and fn_forbid_mutation admits that cascade
-- only if every other column is unchanged, so a derived copy of the id would
-- make lab.fn_rename_subject fail for every tagged subject. The views and
-- functions compute entity_id instead (ix_tag_assignment_entity indexes it).
CREATE TABLE lab.tag_assignment (
    assignment_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity_kind   text NOT NULL,
    event_id      uuid REFERENCES lab.event(event_id),
    artifact_id   uuid REFERENCES lab.artifact(artifact_id),
    subject_id    text REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    session_id    uuid REFERENCES lab.session(session_id),
    project_id    uuid REFERENCES lab.project(project_id),
    tag           text NOT NULL REFERENCES lab.tag(tag),
    op            text NOT NULL,
    note          text,
    applied_at    timestamptz NOT NULL DEFAULT now(),
    applied_by    uuid REFERENCES lab.person(person_id),
    -- Login that inserted the row (trg_tag_assignment_stamp_login).
    applied_login text,
    CONSTRAINT tag_assignment_kind_ck CHECK (
        entity_kind IN ('event','artifact','subject','session','project')),
    CONSTRAINT tag_assignment_op_ck CHECK (op IN ('add','remove')),
    CONSTRAINT tag_assignment_entity_ck CHECK (
            (entity_kind = 'event')    = (event_id IS NOT NULL)
        AND (entity_kind = 'artifact') = (artifact_id IS NOT NULL)
        AND (entity_kind = 'subject')  = (subject_id IS NOT NULL)
        AND (entity_kind = 'session')  = (session_id IS NOT NULL)
        AND (entity_kind = 'project')  = (project_id IS NOT NULL)),
    CONSTRAINT tag_assignment_time_range_ck CHECK (
        lab.fn_time_in_range(applied_at))
);

-- ---------------------------------------------------------------------------
-- User-defined variables
-- ---------------------------------------------------------------------------
-- Named values that lab members attach to events, artifacts, subjects,
-- sessions and projects -- 'probe depth' = 1200 um on a recording session,
-- 'housing' = 'pair' on an animal -- for the measurements and settings no
-- fixed column anticipates. A "dataset" here is a session (the recording
-- folder) or an artifact (one file); both can carry variables.
--
-- Same shape as tags, for the same reasons. The definition (lab.variable) is
-- mutable reference data, edited in place and recorded in row_history. The
-- values are not: lab.variable_value is an append-only log, one row each time
-- a value is set or unset, and an entity's current values are derived from
-- it by lab.variable_current. A user "updates" a variable by setting it
-- again; every earlier value stays in the log with who set it and when.
-- Clients write through lab.fn_set_variable.

-- One row per variable. `name` is the key people query by ('probe depth'):
-- lower case, words of the ASCII letters a-z, digits, '_' or '-' separated by
-- single spaces. lab.fn_canonical_variable folds the case of A-Z and ASCII
-- white space on the way in; anything else, every character outside ASCII
-- among it, is rejected by the CHECK, never rewritten. `label`
-- is the common name shown to people ('Probe Depth').
--
-- value_type and units are part of what every stored value means, so
-- trg_variable_guard freezes them once the variable has a value, or once a
-- form version binds a field to it: 1200 recorded as micrometres must not
-- become 1200 millimetres because someone edited the definition. For
-- different units, define another variable.
CREATE TABLE lab.variable (
    name        text PRIMARY KEY,
    label       text NOT NULL,
    description text,
    units       text,                        -- 'um', 'g', 'dB SPL'; NULL = none
    value_type  text NOT NULL,               -- 'number' | 'text'
    applies_to  text[] NOT NULL
                    DEFAULT ARRAY['event','artifact','subject','session','project'],
    retired_at  timestamptz,                 -- lab.fn_set_variable refuses it once set
    created_at  timestamptz NOT NULL DEFAULT now(),
    created_by  uuid REFERENCES lab.person(person_id),
    CONSTRAINT variable_name_ck CHECK (
        name ~ '^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$' AND length(name) <= 63),
    CONSTRAINT variable_label_ck CHECK (btrim(label) <> ''),
    CONSTRAINT variable_units_ck CHECK (units IS NULL OR (units <> '' AND units = btrim(units))),
    CONSTRAINT variable_value_type_ck CHECK (value_type IN ('number','text')),
    CONSTRAINT variable_applies_to_ck CHECK (
        applies_to <@ ARRAY['event','artifact','subject','session','project']
        AND cardinality(applies_to) > 0),
    CONSTRAINT variable_time_range_ck CHECK (
        lab.fn_time_in_range(retired_at) AND lab.fn_time_in_range(created_at))
);

-- The value log: one row per value set ('set') or cleared ('unset') on an
-- entity. Exactly the id column matching entity_kind is set, and a 'set' row
-- carries exactly one of value_num / value_text, whichever the variable's
-- value_type calls for (trg_variable_value_policy). Numbers are numeric, not
-- floating point: the digits a user typed are the digits stored. set_at is
-- when the value was set, the "last updated" time of a current value.
--
-- No stored entity_id column, for the reason given at lab.tag_assignment: a
-- subject rename cascades into subject_id here, and fn_forbid_mutation admits
-- that cascade only if every other column is unchanged.
CREATE TABLE lab.variable_value (
    value_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity_kind text NOT NULL,
    event_id    uuid REFERENCES lab.event(event_id),
    artifact_id uuid REFERENCES lab.artifact(artifact_id),
    subject_id  text REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    session_id  uuid REFERENCES lab.session(session_id),
    project_id  uuid REFERENCES lab.project(project_id),
    variable    text NOT NULL REFERENCES lab.variable(name),
    op          text NOT NULL DEFAULT 'set',
    value_num   numeric,
    value_text  text,
    note        text,
    set_at      timestamptz NOT NULL DEFAULT now(),
    set_by      uuid REFERENCES lab.person(person_id),
    -- Login that inserted the row (trg_variable_value_stamp_login).
    set_login   text,
    CONSTRAINT variable_value_kind_ck CHECK (
        entity_kind IN ('event','artifact','subject','session','project')),
    CONSTRAINT variable_value_op_ck CHECK (op IN ('set','unset')),
    CONSTRAINT variable_value_entity_ck CHECK (
            (entity_kind = 'event')    = (event_id IS NOT NULL)
        AND (entity_kind = 'artifact') = (artifact_id IS NOT NULL)
        AND (entity_kind = 'subject')  = (subject_id IS NOT NULL)
        AND (entity_kind = 'session')  = (session_id IS NOT NULL)
        AND (entity_kind = 'project')  = (project_id IS NOT NULL)),
    -- A single value: one number or one string when set, neither when unset.
    CONSTRAINT variable_value_single_ck CHECK (
        num_nonnulls(value_num, value_text) = CASE op WHEN 'set' THEN 1 ELSE 0 END),
    -- NaN and the infinities are not measurements; a blank string is "unset".
    CONSTRAINT variable_value_number_ck CHECK (
        value_num IS NULL
        OR value_num NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric)),
    CONSTRAINT variable_value_text_ck CHECK (value_text IS NULL OR btrim(value_text) <> ''),
    CONSTRAINT variable_value_time_range_ck CHECK (
        lab.fn_time_in_range(set_at))
);

-- ---------------------------------------------------------------------------
-- Forms: templates, subject forms and the entries made on them
-- ---------------------------------------------------------------------------
-- A data-entry form for one session of one subject (web/forms/, see
-- design_docs/forms.md). Three layers, each in the shape the rest of the
-- schema already uses:
--
--   * A *template* (lab.form) is a named, reusable form. Its identity is
--     mutable reference data, like a variable definition; its content is a
--     series of immutable versions (lab.form_version). Publishing an edited
--     template appends a version, so an entry made on version 3 can always be
--     read with the fields version 3 had.
--   * A *subject form* (lab.subject_form) is a template put to use for one
--     subject in one project -- by default the subject's own project, but a
--     subject used in another project has its forms there too. It is pinned
--     to the template version new entries use.
--   * An *entry* is an event of type 'observation' (lab.observation_event):
--     what was observed in one session, at event.occurred_at, under a free
--     session label. Its field values are variables on the event, so they
--     are typed, unit-checked, append-only and login-stamped like every other
--     variable, a correction carries them forward, and lab.fn_retract
--     withdraws the entry. The entry's note is the reserved text variable
--     'entry note' on the same event, which can be changed later without a
--     correction.
--
-- Clients write through lab.fn_publish_form, lab.fn_add_subject_form,
-- lab.fn_record_observation and lab.fn_set_entry_note.

-- One row per template. `name` follows the variable-name rule (lower case,
-- words separated by single spaces) and never changes: the versions and the
-- subject forms refer to it.
CREATE TABLE lab.form (
    name        text PRIMARY KEY,
    label       text NOT NULL,
    description text,
    retired_at  timestamptz,                 -- hidden from the template picker once set
    created_at  timestamptz NOT NULL DEFAULT now(),
    created_by  uuid REFERENCES lab.person(person_id),
    CONSTRAINT form_name_ck CHECK (
        name ~ '^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$' AND length(name) <= 63),
    CONSTRAINT form_label_ck CHECK (btrim(label) <> ''),
    CONSTRAINT form_time_range_ck CHECK (
        lab.fn_time_in_range(retired_at) AND lab.fn_time_in_range(created_at))
);

-- The template's content, one row per published version, append-only.
-- trg_form_version_policy numbers the versions 1, 2, 3 ... per template and
-- refuses a definition that lab.fn_form_definition_problems finds fault with,
-- however the row is written. created_login is stamped by
-- trg_form_version_stamp_login.
CREATE TABLE lab.form_version (
    form_name     text NOT NULL REFERENCES lab.form(name),
    version       integer NOT NULL CHECK (version > 0),
    definition    jsonb NOT NULL,
    note          text,                      -- what changed in this version
    created_at    timestamptz NOT NULL DEFAULT now(),
    created_by    uuid REFERENCES lab.person(person_id),
    created_login text,
    PRIMARY KEY (form_name, version),
    CONSTRAINT form_version_definition_ck CHECK (jsonb_typeof(definition) = 'object'),
    CONSTRAINT form_version_time_range_ck CHECK (
        lab.fn_time_in_range(created_at))
);

-- A template in use for one subject in one project. Mutable (form_version,
-- notes and retired_at are edited in place and recorded in row_history), but
-- what it *is* -- which subject, which project, which template -- never
-- changes (trg_subject_form_guard): the entries made on it refer to it. A
-- subject has a template at most once per project. form_version is the
-- version new entries use; moving it to a newer version is an explicit step.
CREATE TABLE lab.subject_form (
    subject_form_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subject_id      text NOT NULL REFERENCES lab.subject(subject_id) ON UPDATE CASCADE,
    project_id      uuid NOT NULL REFERENCES lab.project(project_id),
    form_name       text NOT NULL,
    form_version    integer NOT NULL,
    notes           text,
    retired_at      timestamptz,             -- no longer offered for new entries
    created_at      timestamptz NOT NULL DEFAULT now(),
    created_by      uuid REFERENCES lab.person(person_id),
    UNIQUE (subject_id, project_id, form_name),
    UNIQUE (subject_form_id, form_name),     -- FK target for lab.observation_event
    FOREIGN KEY (form_name, form_version) REFERENCES lab.form_version(form_name, version),
    CONSTRAINT subject_form_time_range_ck CHECK (
        lab.fn_time_in_range(retired_at) AND lab.fn_time_in_range(created_at))
);

-- Detail row of an 'observation' event: one entry on a subject form. The
-- event row holds when (occurred_at), about whom (subject_id) and who
-- recorded it; this holds which form and version it was made on and the
-- session's label, which is free text (a session here need not be a
-- lab.session folder; event.session_id links one when there is one).
-- (subject_form_id, form_name) makes the entry's template the subject form's;
-- trg_observation_event_policy makes its subject the subject form's.
CREATE TABLE lab.observation_event (
    event_id        uuid PRIMARY KEY,
    event_type      text NOT NULL DEFAULT 'observation' CHECK (event_type = 'observation'),
    subject_form_id uuid NOT NULL,
    form_name       text NOT NULL,
    form_version    integer NOT NULL,
    session_label   text NOT NULL CHECK (session_label <> '' AND session_label = btrim(session_label)),
    FOREIGN KEY (event_id, event_type)
        REFERENCES lab.event(event_id, event_type),
    FOREIGN KEY (subject_form_id, form_name)
        REFERENCES lab.subject_form(subject_form_id, form_name),
    FOREIGN KEY (form_name, form_version)
        REFERENCES lab.form_version(form_name, version)
);

-- ---------------------------------------------------------------------------
-- Searching listed directories for new files
-- ---------------------------------------------------------------------------
-- tools/import_nas_files.py registers the files that are already on the NAS:
-- a session, the event that produced them and one lab.artifact row per file.
-- Its scheduled `run` looks at the directories listed in lab.scan_directory,
-- reads only files it has not seen, and registers what is new and
-- unambiguous. Registration is permanent, so the tables here are built to
-- make an unattended run safe to repeat and easy to audit:
--
--   scan_directory   which directories are searched, how they are laid out
--                    and how often. Mutable; edited by the administrator, or
--                    by a login the administrator grants it to
--                    (design_docs/grants.sql). Every UPDATE and DELETE goes
--                    to lab.row_history.
--   scan_run         one row when a run of one directory starts,
--   scan_run_result  and one when it ends. A run with no result is running
--                    or was interrupted. Both append-only.
--   scan_file        the scan memory, append-only: what the tool last saw of
--                    each file and what it concluded. It is what lets a run
--                    skip a file unread, and wait until a group of files has
--                    been seen unchanged before registering it.
--
-- lab.fn_scan_status is the one definition of the schedule (when each
-- directory is due); no client computes it.

-- One directory to search, under a registered storage root.
--   relative_path      the directory, by the relative-path rules above
--                      lab.session, which make one directory one spelling
--                      (no '.' segment, no empty segment ('//'), no trailing
--                      '/'). The storage root itself cannot be listed (the
--                      path is not empty): list its folders.
--   layout             the module of the tool that reads it.
--   rig                recorded on the sessions registered from it.
--   pair_with          another directory on the same storage root whose
--                      files belong with this one's (the behavior files of a
--                      rig, for its recordings). The composite foreign key
--                      keeps the pair on one root.
--   time_zone          the zone of the wall-clock times in the file names,
--                      and of the window. A name from pg_timezone_names,
--                      spelled as it is there (trg_scan_directory_policy):
--                      a zone such as America/New_York follows daylight
--                      saving, which a bare offset or an abbreviation such
--                      as EDT would not.
--   scan_interval_min  minutes between searches: 1 to 527040 (366 days).
--   window_start,      the hours of the day, in time_zone, in which the
--   window_end         directory may be searched: [start, end), both or
--                      neither, wrapping midnight when start > end. Whole
--                      minutes before 24:00, so that the 'HH24:MI' text
--                      every client reads and writes (lab.fn_scan_status) is
--                      the stored value.
--   min_age_min        how long a group of files must have been seen
--                      unchanged before it is registered.
--   mode               'off' (not searched), 'report' or 'register'. A
--                      'report' search writes what it saw to the scan memory
--                      ('pending', 'held' and 'cleared' rows are
--                      observations, so its report can say which groups have
--                      been seen unchanged and would be registered) but
--                      registers nothing: no session, event or artifact. It
--                      writes a 'registered' or 'known' row only to follow a
--                      person's correction of an artifact that was already
--                      registered: the row then names the current artifact.
--   mode_changed_at    when mode last changed, or the row was added. Kept by
--                      trg_scan_directory_policy and never set by a client:
--                      lab.fn_scan_status uses it so that a directory that
--                      was 'off' is not reported overdue for that time.
--   created_*          lab.row_history does not record an INSERT, so the
--                      creator is on the row: created_login is stamped by
--                      trg_scan_directory_stamp_login whatever the client
--                      sends, and none of the three ever changes.
-- Among the directories that are not 'off', no two on one storage root may be
-- equal or nested (trg_scan_directory_policy; the unique index below is the
-- declarative half, for equal paths). Root, path, layout and time zone are
-- frozen once the directory has a run: to change them, turn it 'off' and add
-- another. A directory with runs cannot be deleted (lab.scan_run refers to
-- it).
CREATE TABLE lab.scan_directory (
    scan_directory_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    storage_root_id   smallint NOT NULL REFERENCES lab.storage_root(root_id),
    relative_path     text NOT NULL,
    layout            text NOT NULL REFERENCES lab.scan_layout(code),
    rig               text,
    pair_with         integer,
    time_zone         text NOT NULL,
    scan_interval_min integer NOT NULL,
    window_start      time,
    window_end        time,
    min_age_min       integer NOT NULL DEFAULT 1440,
    mode              text NOT NULL DEFAULT 'report',
    mode_changed_at   timestamptz NOT NULL DEFAULT now(),
    notes             text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    created_by        uuid REFERENCES lab.person(person_id),
    created_login     text,
    UNIQUE (scan_directory_id, storage_root_id),     -- FK target for pair_with
    CONSTRAINT scan_directory_pair_fk FOREIGN KEY (pair_with, storage_root_id)
        REFERENCES lab.scan_directory(scan_directory_id, storage_root_id),
    CONSTRAINT scan_directory_pair_ck CHECK (pair_with <> scan_directory_id),
    CONSTRAINT scan_directory_interval_ck CHECK (scan_interval_min BETWEEN 1 AND 527040),
    CONSTRAINT scan_directory_min_age_ck CHECK (min_age_min >= 0),
    CONSTRAINT scan_directory_mode_ck CHECK (mode IN ('off', 'report', 'register')),
    CONSTRAINT scan_directory_time_zone_ck CHECK (
        time_zone <> '' AND time_zone = btrim(time_zone)),
    CONSTRAINT scan_directory_window_ck CHECK (
        (window_start IS NULL AND window_end IS NULL)
        OR (    window_start IS NOT NULL AND window_end IS NOT NULL
            AND window_start <> window_end
            AND window_start < time '24:00' AND window_end < time '24:00'
            AND extract(second FROM window_start) = 0
            AND extract(second FROM window_end) = 0)),
    -- The session / artifact rule, whose last three clauses leave one
    -- spelling per directory. Without them 'a/./b', 'a//b' and 'a/b/' would
    -- be three more rows for 'a/b' that the nesting rule cannot recognise
    -- (trg_scan_directory_normalize_path writes them as 'a/b').
    CONSTRAINT scan_directory_path_ck CHECK (
            relative_path <> ''
        AND relative_path = btrim(relative_path, E' \t\n\r\f\x0B')
        AND relative_path !~ '^([/\\]|[A-Za-z]:)'
        AND relative_path !~ '\\'
        AND relative_path !~ '(^|/)\.\.(/|$)'
        AND relative_path !~ '(^|/)\.(/|$)'
        AND relative_path !~ '//'
        AND relative_path !~ '/$'
        AND relative_path !~ '[^\x20-\x7e]'
        AND relative_path !~ '[. ](/|$)'
        AND relative_path !~ '[<>:"|?*]'),
    CONSTRAINT scan_directory_time_range_ck CHECK (
        lab.fn_time_in_range(created_at))
);
-- One directory, one row, among those that are searched. lower(): an SMB
-- share does not distinguish 'Data' from 'data', and neither may the list.
CREATE UNIQUE INDEX uq_scan_directory_path
    ON lab.scan_directory (storage_root_id, lower(relative_path))
    WHERE mode <> 'off';

-- One row when a run of one directory starts.
--   command     'run' (the scheduled, unattended search) or 'apply' (a
--               reviewed plan written by a person).
--   mode        what the run may do, never 'off': for a 'run', the
--               directory's mode when it started; for an 'apply', always
--               'register', since it writes its plan whatever the
--               directory's mode.
--   due_at      the scheduled time this run answers, as lab.fn_scan_status
--               gave it. NULL for a run made by hand: such a run never moves
--               the schedule. Only a 'run' answers a scheduled time, and a
--               time that has not come yet cannot be answered -- which also
--               keeps a faulty client from postponing a directory by writing
--               a due time in the future.
--   started_at  the database's clock, not the client's: the waiting time of
--               lab.scan_directory.min_age_min is measured between runs.
--               trg_scan_run_policy sets it whatever the client sends; only
--               the schema owner (loading the rows of an earlier day, as a
--               test does) gives one of its own.
--   run_login   stamped by trg_scan_run_stamp_login, whatever the client
--               sends.
CREATE TABLE lab.scan_run (
    scan_run_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scan_directory_id integer NOT NULL REFERENCES lab.scan_directory(scan_directory_id),
    command           text NOT NULL,
    mode              text NOT NULL,
    due_at            timestamptz,
    started_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    tool_version      text,
    host              text,
    run_login         text,
    CONSTRAINT scan_run_command_ck CHECK (command IN ('run', 'apply')),
    CONSTRAINT scan_run_mode_ck CHECK (mode IN ('report', 'register')),
    CONSTRAINT scan_run_due_ck CHECK (
        due_at IS NULL OR (command = 'run' AND due_at <= started_at)),
    CONSTRAINT scan_run_time_range_ck CHECK (
        lab.fn_time_in_range(due_at))
);

-- One row when a run ends; at most one per run.
--   outcome  'ok'           the directory was listed completely and
--                           everything that could be done was done;
--            'partial'      it stopped early (the window closed): the rest
--                           is done at the next opening;
--            'failed'       a folder could not be listed, or the run broke
--                           off: nothing was concluded from what is absent;
--            'unreachable'  the directory was missing or empty.
-- The counts are of files and of groups (one session's files) in this run.
-- finished_at is the database's clock, set by trg_scan_run_result_policy as
-- started_at is by trg_scan_run_policy (the schema owner excepted).
CREATE TABLE lab.scan_run_result (
    scan_run_id       bigint PRIMARY KEY REFERENCES lab.scan_run(scan_run_id),
    finished_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    outcome           text NOT NULL,
    files_listed      integer NOT NULL DEFAULT 0,
    files_unchanged   integer NOT NULL DEFAULT 0,
    files_pending     integer NOT NULL DEFAULT 0,
    files_registered  integer NOT NULL DEFAULT 0,
    files_known       integer NOT NULL DEFAULT 0,
    files_held        integer NOT NULL DEFAULT 0,
    files_ignored     integer NOT NULL DEFAULT 0,
    files_cleared     integer NOT NULL DEFAULT 0,
    groups_registered integer NOT NULL DEFAULT 0,
    groups_waiting    integer NOT NULL DEFAULT 0,
    groups_held       integer NOT NULL DEFAULT 0,
    bytes_read        bigint NOT NULL DEFAULT 0,
    message           text,
    details           jsonb NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT scan_run_result_outcome_ck CHECK (
        outcome IN ('ok', 'partial', 'failed', 'unreachable')),
    CONSTRAINT scan_run_result_counts_ck CHECK (
            files_listed >= 0 AND files_unchanged >= 0 AND files_pending >= 0
        AND files_registered >= 0 AND files_known >= 0 AND files_held >= 0
        AND files_ignored >= 0 AND files_cleared >= 0
        AND groups_registered >= 0 AND groups_waiting >= 0 AND groups_held >= 0
        AND bytes_read >= 0),
    CONSTRAINT scan_run_result_details_object_ck CHECK (jsonb_typeof(details) = 'object')
);

-- The scan memory. A row is appended only when what the tool sees of a file
-- differs from the latest row for its path, so a file that does not change
-- has one row however often its directory is searched; the latest row per
-- (storage root, path), in insertion order, is the file's state
-- (lab.scan_file_latest). trg_scan_file_policy draws scan_file_id from the
-- sequence, whatever the client sent.
--   relative_path  spelled as on disk, under the artifact path rules and
--                  normalised the same way, so that it compares equal to
--                  lab.artifact.relative_path.
--   size_bytes,    as listed. mtime_ns is the file system's modification
--   mtime_ns       time in whole nanoseconds since 1970 (st_mtime_ns): a
--                  whole number, never a float, because it is compared for
--                  equality.
--   group_key      the group (one session's files) the file belongs to.
--   status         'pending'     seen, waiting to be seen unchanged;
--                  'registered'  this tool registered it (artifact_id);
--                  'known'       another client had registered these bytes
--                                at this path, confirmed by reading them
--                                (artifact_id);
--                  'held'        left for a person (reason_code, reason);
--                  'cleared'     a pending or held file is no longer there.
-- The composite foreign key makes a 'registered' or 'known' row name an
-- artifact at its own root and path: a memory row that named another file's
-- artifact would let the tool skip a file that was never registered.
--
-- There is no subject column, for the reason lab.tag_assignment stores no
-- entity_id: a stored copy of the subject would have to follow a rename.
-- The subject of a registered file is its artifact's.
CREATE TABLE lab.scan_file (
    scan_file_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scan_run_id     bigint NOT NULL REFERENCES lab.scan_run(scan_run_id),
    storage_root_id smallint NOT NULL REFERENCES lab.storage_root(root_id),
    relative_path   text NOT NULL,
    size_bytes      bigint,
    mtime_ns        bigint,
    group_key       text,
    status          text NOT NULL,
    reason_code     text,
    reason          text,
    artifact_id     uuid,
    CONSTRAINT scan_file_status_ck CHECK (
        status IN ('pending', 'registered', 'known', 'held', 'cleared')),
    CONSTRAINT scan_file_size_ck CHECK (size_bytes IS NULL OR size_bytes >= 0),
    -- What was listed is recorded for every file that is there.
    CONSTRAINT scan_file_listing_ck CHECK (
        status = 'cleared' OR (size_bytes IS NOT NULL AND mtime_ns IS NOT NULL)),
    CONSTRAINT scan_file_artifact_ck CHECK (
        (artifact_id IS NOT NULL) = (status IN ('registered', 'known'))),
    -- A file held with no stated reason cannot be acted on.
    CONSTRAINT scan_file_held_ck CHECK (
        status <> 'held' OR (reason_code IS NOT NULL AND btrim(reason_code) <> '')),
    CONSTRAINT scan_file_artifact_fk FOREIGN KEY (artifact_id, storage_root_id, relative_path)
        REFERENCES lab.artifact(artifact_id, storage_root_id, relative_path),
    -- See "Relative-path rules" above CREATE TABLE lab.session.
    CONSTRAINT scan_file_path_ck CHECK (
            relative_path <> ''
        AND relative_path = btrim(relative_path, E' \t\n\r\f\x0B')
        AND relative_path !~ '^([/\\]|[A-Za-z]:)'
        AND relative_path !~ '\\'
        AND relative_path !~ '(^|/)\.\.(/|$)'
        AND relative_path !~ '(^|/)\.(/|$)'
        AND relative_path !~ '//'
        AND relative_path !~ '/$'
        AND relative_path !~ '[^\x20-\x7e]'
        AND relative_path !~ '[. ](/|$)'
        AND relative_path !~ '[<>:"|?*]')
);

-- ---------------------------------------------------------------------------
-- Audit logs
-- ---------------------------------------------------------------------------
-- Both are append-only (see the trigger loop below). Clients never write to
-- them directly: maintenance_log is written by lab.fn_rename_subject, and
-- row_history by the lab.fn_log_row_change triggers.

-- Identity-maintenance operations (subject renames); see lab.fn_rename_subject.
-- performed_by is the login that asked (session_user): the function that
-- writes this table runs as its owner, so current_user would name the owner.
CREATE TABLE lab.maintenance_log (
    maintenance_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    performed_at   timestamptz NOT NULL DEFAULT now(),
    performed_by   text NOT NULL DEFAULT session_user,
    operation      text NOT NULL,
    details        jsonb NOT NULL DEFAULT '{}'::jsonb
);

-- Prior versions of rows in the *mutable* tables (the reference tables,
-- project tables, subject, session, the tag vocabulary, the list of
-- directories to search, the breeding colony and the protocols, and where
-- the colony is entered). Those tables are
-- deliberately editable in place, but an in-place edit with no record of the
-- previous value or of who made it is the same provenance gap the event log
-- exists to close. One row per UPDATE that changed something, or per DELETE.
--
-- changed_by is session_user -- the login that connected -- rather than
-- current_user, which SET ROLE can change and which is the function owner
-- inside the SECURITY DEFINER trigger that writes this table. With per-person
-- logins it identifies the editor without client cooperation.
CREATE TABLE lab.row_history (
    history_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    changed_at timestamptz NOT NULL DEFAULT now(),
    changed_by text NOT NULL DEFAULT session_user,
    table_name text NOT NULL,
    operation  text NOT NULL CHECK (operation IN ('UPDATE','DELETE')),
    row_key    jsonb NOT NULL,           -- primary key of the row, before the change
    old_row    jsonb NOT NULL,
    new_row    jsonb,                    -- NULL for a DELETE
    CONSTRAINT row_history_new_row_ck CHECK ((operation = 'UPDATE') = (new_row IS NOT NULL))
);

-- ---------------------------------------------------------------------------
-- Indexes
-- ---------------------------------------------------------------------------
-- The dominant read pattern is "this animal's / this session's history in time
-- order", so these lead with the filter column and carry occurred_at, letting
-- the planner satisfy filter+sort from one index instead of sorting the whole
-- per-subject set. They also serve plain subject_id / session_id lookups as a
-- leading-column prefix, so no separate single-column index is needed.
CREATE INDEX ix_event_subject   ON lab.event (subject_id, occurred_at DESC);
CREATE INDEX ix_event_session   ON lab.event (session_id, occurred_at DESC);
CREATE INDEX ix_event_type      ON lab.event (event_type);
CREATE INDEX ix_event_occurred  ON lab.event (occurred_at);
CREATE INDEX ix_event_attrs_gin ON lab.event USING gin (attributes);

CREATE INDEX ix_artifact_event    ON lab.artifact (produced_by_event_id);
CREATE INDEX ix_artifact_subject  ON lab.artifact (subject_id);
CREATE INDEX ix_artifact_session  ON lab.artifact (session_id);
CREATE INDEX ix_artifact_role     ON lab.artifact (role);
CREATE INDEX ix_artifact_checksum ON lab.artifact (checksum);
-- A file looked up by where it is: the exact path (the clients' RelativePath=,
-- every lookup through lab.fn_normalized_path) and starts_with(relative_path,
-- ...) (PathPrefix=), with or without a storage root, which is why the path
-- comes first. uq_artifact_file_original cannot serve them: it holds only the
-- rows that correct nothing, and no query says so. text_pattern_ops compares
-- byte by byte, so the prefix search can use the index whatever the
-- database's collation is; equality is the same under it.
--
-- For a prefix not known when the plan is made, a prefix search
-- also gives the index its range, beside starts_with, which stays the answer:
--     relative_path ~>=~ <prefix> AND relative_path ~<~ (<prefix> || chr(127))
-- It loses no row because a stored path is printable ASCII (the path CHECKs:
-- nothing above '~', chr(126)), so what follows the prefix sorts below
-- chr(127). That holds for the column itself only: not for lower() of it,
-- which under some collations leaves ASCII (a Turkish 'I'), and not for other
-- text. Every reader writes it in place; a function holding the three would
-- not be inlined once it pins search_path, as every function here must.
CREATE INDEX ix_artifact_path ON lab.artifact (relative_path text_pattern_ops, storage_root_id);
-- The same two lookups without regard to case, which the NAS importer makes
-- for every group of files it looks at.
CREATE INDEX ix_artifact_path_lower
    ON lab.artifact (lower(relative_path) text_pattern_ops, storage_root_id);
-- The order the clients and the MCP server list files in, newest first, so
-- that a page or a limit reads that many rows and not all of them.
CREATE INDEX ix_artifact_created ON lab.artifact (created_at DESC, artifact_id);

CREATE INDEX ix_event_input_artifact ON lab.event_input (artifact_id);
CREATE INDEX ix_analysis_params_gin  ON lab.analysis_event USING gin (parameters);

-- artifact_verification grows with every change of a file's result (one row
-- per file and change, lab.fn_record_verification; a raw INSERT adds one per
-- check) and is almost always read as "latest check for this artifact" --
-- which is exactly what the dashboard's per-artifact lateral in
-- web/live/lab_data.sql does. Without this it is a sequential scan of the
-- whole verification log per artifact, i.e. quadratic in database size.
CREATE INDEX ix_artifact_verification_artifact
    ON lab.artifact_verification (artifact_id, verified_at DESC);
-- Read the same way as the verifications: latest disposition per file.
CREATE INDEX ix_artifact_disposition_artifact
    ON lab.artifact_disposition (artifact_id, disposition_id DESC);
-- A file's source, and a file's copies.
CREATE INDEX ix_artifact_copy_artifact ON lab.artifact_copy (artifact_id);
CREATE INDEX ix_artifact_copy_source   ON lab.artifact_copy (source_artifact_id);

CREATE INDEX ix_subject_project          ON lab.subject (project_id);
CREATE INDEX ix_project_member_person    ON lab.project_member (person_id);
CREATE INDEX ix_project_artifact_project ON lab.project_artifact (project_id);
CREATE INDEX ix_project_lock_project     ON lab.project_lock (project_id, lock_id DESC);

-- Tag assignments are read per entity ("this artifact's tags",
-- lab.fn_tag_match) and per tag ("everything tagged qc:fail",
-- lab.fn_find_by_tags). The entity index is on the same expression
-- lab.tag_current computes entity_id from, so the planner can use it through
-- the view. The per-column indexes serve reads of the view by event_id,
-- artifact_id, ... and the foreign keys (a subject rename cascades here).
CREATE INDEX ix_tag_assignment_entity
    ON lab.tag_assignment (entity_kind, coalesce(event_id::text, artifact_id::text, subject_id,
                                                 session_id::text, project_id::text));
CREATE INDEX ix_tag_assignment_tag      ON lab.tag_assignment (tag, entity_kind);
CREATE INDEX ix_tag_assignment_event    ON lab.tag_assignment (event_id);
CREATE INDEX ix_tag_assignment_artifact ON lab.tag_assignment (artifact_id);
CREATE INDEX ix_tag_assignment_subject  ON lab.tag_assignment (subject_id);
CREATE INDEX ix_tag_assignment_session  ON lab.tag_assignment (session_id);
CREATE INDEX ix_tag_assignment_project  ON lab.tag_assignment (project_id);

-- Variable values are read the same two ways as tag assignments: per entity
-- ("this session's variables") and per variable ("every probe depth").
CREATE INDEX ix_variable_value_entity
    ON lab.variable_value (entity_kind, coalesce(event_id::text, artifact_id::text, subject_id,
                                                 session_id::text, project_id::text));
CREATE INDEX ix_variable_value_variable ON lab.variable_value (variable, entity_kind);
CREATE INDEX ix_variable_value_event    ON lab.variable_value (event_id);
CREATE INDEX ix_variable_value_artifact ON lab.variable_value (artifact_id);
CREATE INDEX ix_variable_value_subject  ON lab.variable_value (subject_id);
CREATE INDEX ix_variable_value_session  ON lab.variable_value (session_id);
CREATE INDEX ix_variable_value_project  ON lab.variable_value (project_id);

-- A subject's forms ("this animal's forms in this project") and a form's
-- entries ("every entry on this subject form").
CREATE INDEX ix_subject_form_project          ON lab.subject_form (project_id);
CREATE INDEX ix_subject_form_form             ON lab.subject_form (form_name, form_version);
CREATE INDEX ix_observation_event_subject_form ON lab.observation_event (subject_form_id);
CREATE INDEX ix_observation_event_form        ON lab.observation_event (form_name, form_version);

-- The scan memory is read as "the latest row for this path"
-- (lab.scan_file_latest, once per file per search) and as "the rows of this
-- run" or "of this group"; the runs as "the latest run of this directory"
-- (lab.fn_scan_status).
CREATE INDEX ix_scan_file_path
    ON lab.scan_file (storage_root_id, relative_path, scan_file_id DESC);
-- A prefix of the path (getScanFiles(PathPrefix=)), as ix_artifact_path: the
-- index above orders by the collation, which no prefix range can use.
CREATE INDEX ix_scan_file_path_prefix
    ON lab.scan_file (relative_path text_pattern_ops, storage_root_id);
CREATE INDEX ix_scan_file_run   ON lab.scan_file (scan_run_id, group_key);
CREATE INDEX ix_scan_file_group ON lab.scan_file (storage_root_id, group_key, scan_file_id DESC)
    WHERE group_key IS NOT NULL;
CREATE INDEX ix_scan_run_directory ON lab.scan_run (scan_directory_id, scan_run_id DESC);

-- A subject's assignments, latest first (lab.protocol_assignment_current,
-- the policy trigger, and the rename cascade), and a protocol's
-- (lab.protocol_usage). A litter's births, for the foreign key.
CREATE INDEX ix_protocol_assignment_subject
    ON lab.protocol_assignment (subject_id, assignment_id DESC);
CREATE INDEX ix_protocol_assignment_protocol ON lab.protocol_assignment (protocol_code);
CREATE INDEX ix_birth_event_litter ON lab.birth_event (litter_id) WHERE litter_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- Rules decided under a lock need READ COMMITTED
-- ---------------------------------------------------------------------------
-- Every rule below that a constraint cannot hold (one current value in a
-- single-valued tag namespace, one active row per file, a file present or
-- not, an acyclic graph, the same record sent twice, ...) is decided the same
-- way: take a transaction-level advisory lock, then read what the other
-- transactions have committed. That is sound only when the read after the
-- lock sees those commits, which is READ COMMITTED, PostgreSQL's default. In
-- a REPEATABLE READ or SERIALIZABLE transaction every read uses the snapshot
-- taken at the transaction's first statement: a writer that waited for the
-- lock would still not see what the lock's previous holder wrote, and the
-- rule would pass in silence (two current tags of one immutable namespace,
-- which nothing can repair afterwards). So each of those functions calls this
-- before it takes its lock, and a write in such a transaction is refused.
-- Reading in one (a backup's snapshot, a report) is unaffected: only the
-- write paths call it.
CREATE OR REPLACE FUNCTION lab.fn_require_read_committed() RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION USING
            ERRCODE = 'feature_not_supported',
            MESSAGE = format('this write cannot be checked in a %s transaction',
                             upper(current_setting('transaction_isolation'))),
            DETAIL  = 'The rule is decided under a lock from what other transactions have '
                      'committed, which a snapshot taken before the lock does not show.',
            HINT    = 'Write in a READ COMMITTED transaction, the default.';
    END IF;
END;
$$;

-- ---------------------------------------------------------------------------
-- Immutability + validation triggers
-- ---------------------------------------------------------------------------
-- Every trigger function pins its search_path (SET search_path = pg_catalog,
-- pg_temp). This is a security boundary, not tidiness: a subject rename
-- cascades through the ON UPDATE CASCADE foreign keys, and PostgreSQL runs a
-- cascaded UPDATE -- and so the triggers it fires -- as the *owner* of the
-- referencing table, while names inside an unpinned function are resolved
-- with the *caller's* search path. pg_temp is searched first for type names,
-- so a client that could start the cascade and had created a temporary type
-- called jsonb would have had its own code run with the owner's privileges.
-- With the path pinned, every unqualified name resolves in pg_catalog, and
-- every lab object is written schema-qualified.
CREATE OR REPLACE FUNCTION lab.fn_forbid_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_from text;
    v_to   text;
    v_old  jsonb;
    v_new  jsonb;
    v_ok   boolean;
    c      text;
BEGIN
    -- Narrow, audited escape hatch for identity maintenance only. Renaming a
    -- subject cascades an UPDATE into these append-only tables (see
    -- lab.fn_rename_subject), which is a relabelling of *who* a row is about,
    -- not a change to *what happened*. DELETE and TRUNCATE are never allowed,
    -- and the flags are transaction-local (set_config(..., is_local => true)).
    --
    -- The flag alone is not trusted -- any session can set a custom setting --
    -- so under it only an UPDATE that is exactly the cascade of a completed
    -- rename passes: every column other than the subject-id columns is
    -- unchanged, every subject-id column that changed went from
    -- lab.rename_from to lab.rename_to, the old subject id no longer exists
    -- and the new one does.
    IF TG_OP = 'UPDATE'
       AND coalesce(current_setting('lab.maintenance', true), '') = 'subject_rename'
    THEN
        v_from := coalesce(current_setting('lab.rename_from', true), '');
        v_to   := coalesce(current_setting('lab.rename_to', true), '');
        v_old  := to_jsonb(OLD);
        v_new  := to_jsonb(NEW);
        v_ok   := v_from <> '' AND v_to <> ''
              AND NOT EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = v_from)
              AND EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = v_to)
              AND (v_old - 'subject_id' - 'dam_subject_id' - 'sire_subject_id')
                = (v_new - 'subject_id' - 'dam_subject_id' - 'sire_subject_id');
        IF v_ok THEN
            FOREACH c IN ARRAY ARRAY['subject_id', 'dam_subject_id', 'sire_subject_id'] LOOP
                -- IS DISTINCT FROM, not <>: a NULL old value (an analysis
                -- event with no subject, an unknown dam) must not slip
                -- through as "neither equal nor unequal" and be filled in.
                IF (v_old -> c) IS DISTINCT FROM (v_new -> c)
                   AND ((v_old ->> c) IS DISTINCT FROM v_from
                        OR (v_new ->> c) IS DISTINCT FROM v_to) THEN
                    v_ok := false;
                END IF;
            END LOOP;
        END IF;
        IF v_ok THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION
          'lab.maintenance = subject_rename admits only the subject-id relabelling '
          'performed by lab.fn_rename_subject; this UPDATE on %.% is not one',
          TG_TABLE_SCHEMA, TG_TABLE_NAME;
    END IF;

    IF TG_TABLE_NAME IN ('artifact_verification', 'maintenance_log',
                         'row_history', 'schema_version', 'tag_assignment',
                         'variable_value', 'retraction', 'artifact_disposition',
                         'artifact_copy', 'project_lock',
                         'scan_run', 'scan_run_result', 'scan_file') THEN
        RAISE EXCEPTION
          '% on %.% is not allowed: this table is an append-only log.',
          TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME;
    END IF;

    IF TG_TABLE_NAME IN ('protocol_assignment', 'protocol_assignment_withdrawal') THEN
        -- The generic advice below (a superseding row) cannot be followed
        -- here: an assignment is withdrawn, not superseded.
        RAISE EXCEPTION USING
            MESSAGE = format('%s on lab.%s is not allowed: this table is an append-only log.',
                             TG_OP, TG_TABLE_NAME),
            HINT    = 'Withdraw an assignment entered in error '
                      '(lab.fn_withdraw_protocol_assignment), and assign again '
                      '(lab.fn_assign_protocol).';
    END IF;

    IF TG_TABLE_NAME = 'form_version' THEN
        RAISE EXCEPTION USING
            MESSAGE = format('%s on lab.form_version is not allowed: a published form version '
                             'is never changed.', TG_OP),
            HINT    = 'Publish a new version instead (lab.fn_publish_form).';
    END IF;

    IF TG_TABLE_NAME = 'event_input' THEN
        -- event_input has no supersedes column, so the generic advice below
        -- would be impossible to follow. Correct a mis-recorded input by
        -- superseding the consuming *event* and re-declaring its inputs.
        RAISE EXCEPTION
          '% on lab.event_input is not allowed: provenance edges are append-only. '
          'Supersede the consuming event and re-declare its inputs instead.',
          TG_OP;
    END IF;

    RAISE EXCEPTION
      '% on %.% is not allowed: this table is append-only. Insert a superseding row instead.',
      TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME;
END;
$$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'event','birth_event','surgery_event','recording_event','behavior_event',
        'husbandry_event','endpoint_event','histology_event','analysis_event',
        'observation_event',
        'artifact','event_input',
        'artifact_verification','maintenance_log','row_history','schema_version',
        'tag_assignment','variable_value','retraction','artifact_disposition',
        'artifact_copy','project_lock',
        'form_version',
        'scan_run','scan_run_result','scan_file',
        'protocol_assignment','protocol_assignment_withdrawal'
    ] LOOP
        EXECUTE format(
          'DROP TRIGGER IF EXISTS trg_immutable_%1$s ON lab.%1$s;', t);
        EXECUTE format(
          'CREATE TRIGGER trg_immutable_%1$s
             BEFORE UPDATE OR DELETE ON lab.%1$s
             FOR EACH ROW EXECUTE FUNCTION lab.fn_forbid_mutation();', t);
        -- TRUNCATE bypasses row-level triggers entirely, so the row-level
        -- trigger above does NOT protect against it: a single
        -- `TRUNCATE lab.event CASCADE` would silently erase the whole
        -- append-only log and every artifact and provenance edge hanging off
        -- it. TRUNCATE only fires statement-level triggers, hence this second
        -- one. (FOR EACH ROW is not permitted for a TRUNCATE trigger, which is
        -- why it cannot simply be folded into the trigger above.)
        EXECUTE format(
          'DROP TRIGGER IF EXISTS trg_immutable_truncate_%1$s ON lab.%1$s;', t);
        EXECUTE format(
          'CREATE TRIGGER trg_immutable_truncate_%1$s
             BEFORE TRUNCATE ON lab.%1$s
             FOR EACH STATEMENT EXECUTE FUNCTION lab.fn_forbid_mutation();', t);
    END LOOP;
END;
$$;

CREATE OR REPLACE FUNCTION lab.fn_require_session_for_recording() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF (SELECT session_id FROM lab.event WHERE event_id = NEW.event_id) IS NULL THEN
        RAISE EXCEPTION
          'recording event % must reference a session (event.session_id is null)',
          NEW.event_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_require_session_for_recording
    BEFORE INSERT ON lab.recording_event
    FOR EACH ROW EXECUTE FUNCTION lab.fn_require_session_for_recording();

-- Fill subject_id in from the session when the caller supplies only session_id.
-- The session already determines the subject, so making callers repeat it is a
-- chance to get it wrong; deriving it here means the composite FK
-- (session_id, subject_id) is always exercised rather than being skipped as
-- MATCH SIMPLE does whenever one of its columns is NULL.
CREATE OR REPLACE FUNCTION lab.fn_fill_subject_from_session() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.session_id IS NOT NULL AND NEW.subject_id IS NULL THEN
        SELECT s.subject_id INTO NEW.subject_id
        FROM lab.session s WHERE s.session_id = NEW.session_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_event_fill_subject
    BEFORE INSERT ON lab.event
    FOR EACH ROW EXECUTE FUNCTION lab.fn_fill_subject_from_session();

CREATE TRIGGER trg_artifact_fill_subject
    BEFORE INSERT ON lab.artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_fill_subject_from_session();

-- A correction replaces one statement of fact with a better one about the SAME
-- fact. Letting a 'recording' be superseded by a 'birth' would silently retype
-- history: event_active would show the birth, the recording detail row would
-- still exist but be unreachable, and per-type counts would not add up. The
-- partial unique index on supersedes keeps chains linear; this keeps them
-- type-stable.
--
-- It also takes the lock per corrected row that trg_retraction_policy takes
-- (key 'lab.supersedes:event:<id>'), held to the end of the transaction, so
-- that a retraction of the row cannot pass its "not superseded" check while
-- this correction is uncommitted (see lab.fn_retraction_policy), nor a value,
-- a tag or an input edge be written to it (lab.fn_require_in_force). No other
-- lock is held by an event insert at this point, except that of a birth or an
-- endpoint: the switch's, shared (lab.fn_require_colony_entry).
--
-- Under that lock it also refuses a correction of a form entry that was
-- withdrawn (SQLSTATE CLB10, as lab.fn_record_observation): an entry withdrawn
-- does not come back, whether the correction is written by that function, by
-- lab.fn_supersede_event or by a plain INSERT. A retracted event of any other
-- type is restored by superseding it.
CREATE OR REPLACE FUNCTION lab.fn_supersede_same_type() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE old_type text;
BEGIN
    IF NEW.supersedes IS NULL THEN
        RETURN NEW;
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.supersedes', 'event', NEW.supersedes), 0));
    SELECT event_type INTO old_type FROM lab.event WHERE event_id = NEW.supersedes;
    IF old_type IS DISTINCT FROM NEW.event_type THEN
        RAISE EXCEPTION
          'event % of type % cannot supersede event % of type %: a correction '
          'must preserve the event type',
          NEW.event_id, NEW.event_type, NEW.supersedes, old_type;
    END IF;
    IF NEW.event_type = 'observation'
       AND EXISTS (SELECT 1 FROM lab.retraction r WHERE r.event_id = NEW.supersedes) THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB10',
            MESSAGE = format('entry %s has been withdrawn, so it cannot be corrected',
                             NEW.supersedes),
            HINT    = 'If the session should stand after all, enter it as a new entry.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_event_supersede_same_type
    BEFORE INSERT ON lab.event
    FOR EACH ROW EXECUTE FUNCTION lab.fn_supersede_same_type();

-- Canonicalize checksums to lower-case hex on the way in, so that the same
-- bytes registered by a client that emits upper-case hex de-duplicate against
-- uq_artifact_file_original / trg_artifact_unique_active instead of creating
-- a second artifact row for the identical file.
CREATE OR REPLACE FUNCTION lab.fn_normalize_checksum() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME = 'artifact' THEN
        NEW.checksum := lower(btrim(NEW.checksum));
    ELSE
        NEW.observed_checksum := lower(btrim(NEW.observed_checksum));
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_artifact_normalize
    BEFORE INSERT ON lab.artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_checksum();

CREATE TRIGGER trg_verification_normalize
    BEFORE INSERT ON lab.artifact_verification
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_checksum();

-- Canonicalize path separators on the way in, for the same reason checksums
-- are lower-cased: this lab runs on Windows, where MATLAB's fullfile() and
-- every native tool produce 'SUBJ-ID-0421\sess01'. Rejecting that outright would be
-- defensible but hostile, and worse, a client that worked around it by storing
-- the backslash form somewhere else would silently create a second row for a
-- folder that already has one. Normalizing means one folder is one row no
-- matter which OS registered it. The path CHECKs still reject the things that
-- cannot be repaired by rewriting -- absolute paths, drive letters, and '..'
-- escapes -- and their other clauses remain as post-normalization
-- invariants.
--
-- lab.fn_normalized_path is the one definition of the spelling, used by the
-- trigger and by every client that looks a row up by a path it was given
-- (WHERE relative_path = lab.fn_normalized_path(<given>)). In order:
-- backslashes become '/'; the white space at either end (space, tab, CR, LF,
-- FF, VT) is removed; a run of '/' becomes one; '.' segments are removed;
-- a trailing '/' is removed. Nothing else is rewritten: a leading '/', a
-- drive letter and '..' are kept, for the CHECKs to refuse (removing them
-- would turn an absolute path, or one that leaves its root, into another
-- relative path), and so is anything odd inside a name. On a path the
-- CHECKs accept it changes nothing.
CREATE OR REPLACE FUNCTION lab.fn_normalized_path(p_path text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT regexp_replace(                                  -- a trailing '/'
             regexp_replace(                                -- inner and last '.' segments
               regexp_replace(                              -- leading './' segments
                 regexp_replace(                            -- runs of '/'
                   btrim(replace(p_path, '\', '/'), E' \t\n\r\f\x0B'),
                   '/{2,}', '/', 'g'),
                 '^(\./)+', ''),
               '/\.(?=/|$)', '', 'g'),
             '/$', '');
$$;

CREATE OR REPLACE FUNCTION lab.fn_normalize_path() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.relative_path IS NOT NULL THEN
        NEW.relative_path := lab.fn_normalized_path(NEW.relative_path);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_session_normalize_path
    BEFORE INSERT OR UPDATE ON lab.session
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_path();

CREATE TRIGGER trg_artifact_normalize_path
    BEFORE INSERT ON lab.artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_path();

CREATE TRIGGER trg_project_artifact_normalize_path
    BEFORE INSERT OR UPDATE ON lab.project_artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_path();

CREATE TRIGGER trg_scan_directory_normalize_path
    BEFORE INSERT OR UPDATE ON lab.scan_directory
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_path();

CREATE TRIGGER trg_scan_file_normalize_path
    BEFORE INSERT ON lab.scan_file
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_path();

-- No two *active* artifacts may describe the same file. uq_artifact_file_original
-- covers original registrations only, because a correction necessarily repeats
-- the file identity of the row it supersedes; this covers the rest: a new row
-- is rejected when an active artifact other than the one it supersedes already
-- has the same (storage_root_id, relative_path, checksum). The trigger name
-- sorts after trg_artifact_normalize and trg_artifact_normalize_path, and
-- BEFORE triggers fire in name order, so the comparison sees the normalized
-- checksum and path.
CREATE OR REPLACE FUNCTION lab.fn_artifact_unique_active() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE dup uuid;
BEGIN
    -- Serialise registrations of the same file: without the lock two
    -- concurrent transactions each see no duplicate and both commit. The lock
    -- is released at the end of the transaction; the check below then runs
    -- on a fresh snapshot and sees what the other transaction committed.
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.artifact', NEW.storage_root_id, NEW.relative_path, NEW.checksum), 0));
    SELECT a.artifact_id INTO dup
    FROM lab.artifact_active a
    WHERE a.storage_root_id = NEW.storage_root_id
      AND a.relative_path   = NEW.relative_path
      AND a.checksum        = NEW.checksum
      AND a.artifact_id IS DISTINCT FROM NEW.supersedes
    LIMIT 1;
    IF dup IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'unique_violation',
            MESSAGE = format('active artifact %s already registers this file '
                             '(storage_root_id %s, relative_path %s, checksum %s)',
                             dup, NEW.storage_root_id, NEW.relative_path, NEW.checksum),
            HINT    = 'Supersede that artifact instead of registering the file again.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_artifact_unique_active
    BEFORE INSERT ON lab.artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_artifact_unique_active();

-- A check of a file is dated when it was made, and the latest check of the
-- file (lab.artifact_verification_latest) is the one with the latest
-- verified_at -- not the row inserted last, because a check can be recorded
-- after one made since (a client's outbox sent the next day, a reviewed plan
-- applied later, a move found on a workstation). verified_at is the client's
-- to give, so a row dated in the future would stay the latest check of its
-- file until that date, and every check made meanwhile, a 'mismatch' from the
-- verifier included, would change nothing. So a check may be dated at most
-- five minutes ahead of the database's clock: the clock skew Kerberos allows
-- a domain-joined Windows workstation. clock_timestamp(), not now(): a long
-- transaction may record checks made after it began.
CREATE OR REPLACE FUNCTION lab.fn_verification_not_future() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.verified_at > clock_timestamp() + interval '5 minutes' THEN
        RAISE EXCEPTION USING
            ERRCODE = 'check_violation',
            MESSAGE = format('verified_at %s is in the future: the database''s clock reads %s',
                             NEW.verified_at, clock_timestamp()),
            HINT    = 'A check is dated when it was made. Check the clock of the computer '
                      'that made it.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_verification_not_future
    BEFORE INSERT ON lab.artifact_verification
    FOR EACH ROW EXECUTE FUNCTION lab.fn_verification_not_future();

-- A check says what it found, and its status must agree with the checksum it
-- observed: 'ok' means the bytes read have the artifact's recorded checksum,
-- 'mismatch' that they do not. So an observed_checksum given with 'ok' must
-- be the artifact row's checksum, and one given with 'mismatch' must not be;
-- either may be NULL ('ok' recorded without the value, as a client may do).
-- The observed checksum is in the algorithm of the artifact row
-- (checksum_algo), as every writer computes it. The trigger name sorts after
-- trg_verification_normalize, so the comparison sees the lower-cased text,
-- as lab.artifact stores it. A row naming no artifact is left to the foreign
-- key.
CREATE OR REPLACE FUNCTION lab.fn_verification_observed() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_checksum text;
BEGIN
    IF NEW.observed_checksum IS NULL OR NEW.status NOT IN ('ok', 'mismatch') THEN
        RETURN NEW;
    END IF;
    SELECT a.checksum INTO v_checksum FROM lab.artifact a WHERE a.artifact_id = NEW.artifact_id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    IF NEW.status = 'ok' AND NEW.observed_checksum <> v_checksum THEN
        RAISE EXCEPTION USING
            ERRCODE = 'check_violation',
            MESSAGE = format('a check of artifact %s with status ok observed checksum %s, but the '
                             'artifact''s checksum is %s', NEW.artifact_id,
                             NEW.observed_checksum, v_checksum),
            HINT    = 'Other bytes than the ones registered are a mismatch.';
    END IF;
    IF NEW.status = 'mismatch' AND NEW.observed_checksum = v_checksum THEN
        RAISE EXCEPTION USING
            ERRCODE = 'check_violation',
            MESSAGE = format('a check of artifact %s with status mismatch observed checksum %s, '
                             'which is the artifact''s checksum', NEW.artifact_id,
                             NEW.observed_checksum),
            HINT    = 'The bytes registered are ok.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_verification_observed
    BEFORE INSERT ON lab.artifact_verification
    FOR EACH ROW EXECUTE FUNCTION lab.fn_verification_observed();

-- The id of a check is the database's. Between two checks of one file made
-- at the same time, "latest" is the one with the greater id
-- (lab.artifact_verification_latest), so an id a writer chose itself (INSERT
-- ... OVERRIDING SYSTEM VALUE) could put its check in front of another: the
-- row is given the sequence's next value whatever it came with, as the other
-- logs' rows are.
CREATE OR REPLACE FUNCTION lab.fn_verification_id() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    NEW.verification_id :=
        nextval(pg_get_serial_sequence('lab.artifact_verification', 'verification_id'));
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_verification_id
    BEFORE INSERT ON lab.artifact_verification
    FOR EACH ROW EXECUTE FUNCTION lab.fn_verification_id();

-- lab.artifact_verification_repeat moves only forward (see the table): a
-- repeat is counted once, its time is no earlier than the check it repeats
-- and no later than five minutes ahead of the database's clock (as
-- trg_verification_not_future holds a check), each change adds exactly one
-- repeat no earlier than the latest one, the log row it counts against
-- never changes, and no row is deleted. A repeat is of the file's LATEST
-- result only, decided under the lock lab.fn_record_verification takes for
-- the file: a repeat written by hand against an older result would date that
-- result after the one that replaced it and make it the latest again (an
-- 'ok' brought back over a later 'mismatch', with no row added to the log),
-- which is not a check finding the latest result once more but another
-- result, and that is a row of the log. The login is stamped and the person
-- filled in as lab.fn_stamp_login does for the log.
CREATE OR REPLACE FUNCTION lab.fn_verification_repeat_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_first  timestamptz;
    v_root   smallint;
    v_path   text;
    v_sum    text;
    v_latest bigint;
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION '% on lab.artifact_verification_repeat is not allowed: a repeat of a '
                        'check is never taken back.', TG_OP;
    END IF;
    IF NEW.last_verified_at > clock_timestamp() + interval '5 minutes' THEN
        RAISE EXCEPTION USING
            ERRCODE = 'check_violation',
            MESSAGE = format('verified_at %s is in the future: the database''s clock reads %s',
                             NEW.last_verified_at, clock_timestamp()),
            HINT    = 'A check is dated when it was made. Check the clock of the computer '
                      'that made it.';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.n_repeats <> 1 THEN
            RAISE EXCEPTION USING
                ERRCODE = 'check_violation',
                MESSAGE = format('the first repeat of check %s counts 1, not %s',
                                 NEW.verification_id, NEW.n_repeats);
        END IF;
        SELECT v.verified_at INTO v_first
        FROM lab.artifact_verification v WHERE v.verification_id = NEW.verification_id;
        IF FOUND AND NEW.last_verified_at < v_first THEN
            RAISE EXCEPTION USING
                ERRCODE = 'check_violation',
                MESSAGE = format('a repeat of check %s dated %s is earlier than the check (%s)',
                                 NEW.verification_id, NEW.last_verified_at, v_first);
        END IF;
    ELSE
        IF NEW.verification_id <> OLD.verification_id
           OR NEW.n_repeats <> OLD.n_repeats + 1
           OR NEW.last_verified_at < OLD.last_verified_at THEN
            RAISE EXCEPTION USING
                ERRCODE = 'check_violation',
                MESSAGE = format('a change of the repeats of check %s must add one repeat no '
                                 'earlier than %s', OLD.verification_id, OLD.last_verified_at),
                HINT    = 'Record checks with lab.fn_record_verification.';
        END IF;
    END IF;
    -- Only the latest result of the file is repeated (a row that names no
    -- check is left to the foreign key).
    SELECT a.storage_root_id, a.relative_path, a.checksum INTO v_root, v_path, v_sum
    FROM lab.artifact_verification v JOIN lab.artifact a ON a.artifact_id = v.artifact_id
    WHERE v.verification_id = NEW.verification_id;
    IF FOUND THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.artifact_verification', v_root, v_path, v_sum), 0));
        SELECT av.verification_id INTO v_latest
        FROM lab.artifact f
        JOIN lab.artifact_verification av ON av.artifact_id = f.artifact_id
        LEFT JOIN lab.artifact_verification_repeat r ON r.verification_id = av.verification_id
        WHERE f.storage_root_id = v_root AND f.relative_path = v_path AND f.checksum = v_sum
        ORDER BY greatest(av.verified_at, r.last_verified_at) DESC, av.verification_id DESC
        LIMIT 1;
        IF v_latest IS DISTINCT FROM NEW.verification_id THEN
            RAISE EXCEPTION USING
                ERRCODE = 'check_violation',
                MESSAGE = format('check %s is not the latest result of its file (check %s is): '
                                 'only the latest result is found again',
                                 NEW.verification_id, v_latest),
                HINT    = 'Record checks with lab.fn_record_verification: a check that finds '
                          'another result than the latest is a row of the log.';
        END IF;
    END IF;
    NEW.last_verified_login := session_user;
    NEW.last_verified_by := coalesce(NEW.last_verified_by, lab.fn_current_person());
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_verification_repeat_guard
    BEFORE INSERT OR UPDATE OR DELETE ON lab.artifact_verification_repeat
    FOR EACH ROW EXECUTE FUNCTION lab.fn_verification_repeat_guard();

CREATE TRIGGER trg_verification_repeat_no_truncate
    BEFORE TRUNCATE ON lab.artifact_verification_repeat
    FOR EACH STATEMENT EXECUTE FUNCTION lab.fn_verification_repeat_guard();

-- What is written about a version of an event or artifact belongs to the
-- version in force. A correction takes over the values, tags and input edges
-- of the row it replaces when it is written; one added to the old row after
-- that would be stored and never read again, so it is refused:
--     <kind> <id> was corrected by <successor>: <p_what>
-- (SQLSTATE 23514; clients rely on that beginning). Called with p_kind 'event'
-- or 'artifact' by trg_variable_value_policy, trg_tag_assignment_policy,
-- lab.fn_tag, trg_event_input_acyclic and, for a new file's producer,
-- trg_artifact_acyclic. A retracted row is not refused: it
-- has no successor that would be read in its place.
--
-- The lock is the one a correction of the row holds to the end of its
-- transaction (trg_event_supersede_same_type, trg_artifact_acyclic), taken
-- shared here: two writes to one row do not wait for each other, and a write
-- is either committed before the correction's insert returns, so that a
-- correction that reads the old row after its insert carries it, or refused
-- after the correction commits. Callers take it before any other lock that a
-- correction may ask for while it holds this one (the provenance lock, the
-- rows of a new tag), or the two would wait for each other.
CREATE OR REPLACE FUNCTION lab.fn_require_in_force(p_kind text, p_id uuid, p_what text, p_hint text)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_next uuid;
BEGIN
    IF p_id IS NULL THEN
        RETURN;         -- the NOT NULL constraint reports it
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock_shared(hashtextextended(
        concat_ws(':', 'lab.supersedes', p_kind, p_id), 0));
    IF p_kind = 'event' THEN
        SELECT s.event_id INTO v_next FROM lab.event s WHERE s.supersedes = p_id;
    ELSIF p_kind = 'artifact' THEN
        SELECT s.artifact_id INTO v_next FROM lab.artifact s WHERE s.supersedes = p_id;
    ELSE
        RAISE EXCEPTION 'lab.fn_require_in_force is not defined for %', p_kind;
    END IF;
    IF v_next IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'check_violation',
            MESSAGE = format('%s %s was corrected by %s: %s', p_kind, p_id, v_next, p_what),
            HINT    = p_hint;
    END IF;
END;
$$;

-- The provenance graph must stay acyclic. An event that consumes an artifact
-- derived from its own output (most simply, the artifact it produced) makes
-- fn_artifact_lineage walk the loop to its depth cap and report a long,
-- wrong ancestry. Reject the edge if the event already appears among the
-- artifact's ancestors (bounded by the same depth cap of 64) -- both in the
-- graph as recorded and in the graph with every node resolved to its current
-- version, which is the one lineage queries walk by default: a correction can
-- close a loop there that the recorded rows do not contain.
--
-- The other insert that adds an edge to that resolved graph is an artifact
-- correction: the new row is its chain's current version, so the chain is
-- now produced by the current version of the new row's produced_by_event_id
-- (a correction of a file may re-point it at another event). Re-pointing a
-- file at an event that consumes it, or consumes a file derived from it,
-- closes a loop without any event_input insert, so lab.artifact rows with
-- supersedes are checked too: the new producer must not consume any version
-- of the file or of anything below it (lineage 'down', which walks every
-- consumer, retracted or not). A new file without supersedes has no
-- consumers, so it cannot close a loop and takes no provenance lock. The
-- as-recorded graph needs no check here: no edge names the new row yet.
--
-- Both kinds of insert are serialised by one advisory lock held to the end of
-- the transaction, so two concurrent transactions cannot each add one half of
-- a loop. Edges and corrections are written in short transactions (one event
-- and its inputs, or one correction and its files).
--
-- An edge is refused on an event that a correction has replaced
-- (lab.fn_require_in_force): lineage reads the inputs of the current version
-- only, so the edge would never be read. That takes the event's row lock,
-- shared, and takes it before the provenance lock: a correction holds the row
-- lock when it copies its edges, which asks for the provenance lock.
--
-- So is a new file (no supersedes) that names such an event as its producer: a
-- correction passes the files of the event on to the new version when it is
-- written, and one registered afterwards would stay with the version nobody
-- reads. The one exception is another place of a file the event still has: an
-- active row of the same bytes that names that event (a file that was
-- retracted when the event was corrected, and restored since). The row of a
-- copied or moved file names the producer its row names, whichever version
-- that is, and lab.fn_check_integrity reports both
-- (artifact_producer_superseded).
--
-- An artifact correction takes, after the provenance lock, the lock per
-- corrected row that trg_retraction_policy takes (key
-- 'lab.supersedes:artifact:<id>'), so that a retraction of the row cannot pass
-- its "not superseded" check while the correction is uncommitted (see
-- lab.fn_retraction_policy). The order is always: the event's row lock (a
-- correction of it, or shared an edge or a file added to it), this provenance lock, an
-- artifact correction's row lock, the file lock of trg_artifact_unique_active
-- (which fires after this trigger: BEFORE triggers fire in name order). A
-- retraction takes its row lock and nothing after it, so a correction and a
-- retraction never wait for each other in a circle.
CREATE OR REPLACE FUNCTION lab.fn_forbid_provenance_cycle() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_producer uuid;
BEGIN
    IF TG_TABLE_NAME = 'artifact' THEN
        PERFORM lab.fn_require_read_committed();
        IF NEW.supersedes IS NULL THEN
            PERFORM pg_advisory_xact_lock_shared(hashtextextended(
                concat_ws(':', 'lab.supersedes', 'event', NEW.produced_by_event_id), 0));
            IF EXISTS (SELECT 1 FROM lab.event s WHERE s.supersedes = NEW.produced_by_event_id)
               AND NOT EXISTS (SELECT 1 FROM lab.artifact_active a
                               WHERE a.produced_by_event_id = NEW.produced_by_event_id
                                 AND a.checksum = lower(btrim(NEW.checksum))) THEN
                PERFORM lab.fn_require_in_force('event', NEW.produced_by_event_id,
                    'a file cannot be registered as produced by the version it replaced',
                    'Register it as a file of the current version (lab.fn_event_current).');
            END IF;
            RETURN NEW;
        END IF;
        PERFORM pg_advisory_xact_lock(hashtextextended('lab.event_input', 0));
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.supersedes', 'artifact', NEW.supersedes), 0));
        v_producer := lab.fn_event_current(NEW.produced_by_event_id);
        IF EXISTS (SELECT 1
                   FROM lab.fn_artifact_lineage(NEW.supersedes, 'down', true) l
                   CROSS JOIN LATERAL lab.fn_artifact_versions(l.artifact_id) v(artifact_id)
                   JOIN lab.event_input ei ON ei.artifact_id = v.artifact_id
                   WHERE ei.event_id = v_producer) THEN
            RAISE EXCEPTION
              'artifact % cannot supersede % as a file of event %: that event '
              'consumes the file or a file derived from it, so the correction would '
              'make the provenance graph cyclic',
              NEW.artifact_id, NEW.supersedes, NEW.produced_by_event_id;
        END IF;
        RETURN NEW;
    END IF;

    PERFORM lab.fn_require_in_force('event', NEW.event_id,
        'an input cannot be added to the version it replaced',
        'Add it to the current version (lab.fn_event_current).');
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended('lab.event_input', 0));
    IF EXISTS (SELECT 1 FROM lab.fn_artifact_lineage(NEW.artifact_id, 'up', false) l
               WHERE l.event_id = NEW.event_id)
       OR EXISTS (SELECT 1 FROM lab.fn_artifact_lineage(NEW.artifact_id, 'up', true) l
                  WHERE l.event_id = lab.fn_event_current(NEW.event_id)) THEN
        RAISE EXCEPTION
          'event % cannot consume artifact %: the artifact derives from that '
          'event, so the edge would make the provenance graph cyclic',
          NEW.event_id, NEW.artifact_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_event_input_acyclic
    BEFORE INSERT ON lab.event_input
    FOR EACH ROW EXECUTE FUNCTION lab.fn_forbid_provenance_cycle();

CREATE TRIGGER trg_artifact_acyclic
    BEFORE INSERT ON lab.artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_forbid_provenance_cycle();

-- The one canonical spelling of a tag: the ASCII letters A-Z in lower case,
-- no surrounding spaces, and a bare tag (no colon) placed in the reserved
-- 'tag' namespace. Nothing else is rewritten -- a space, a second colon or an
-- illegal character is left for the CHECKs on lab.tag to reject -- and
-- nothing outside ASCII is folded: lower() follows the database's collation
-- (lower('İ') is 'i' under one and two characters under another, and the
-- Kelvin sign becomes 'k'), so a tag typed with such a letter would become an
-- ASCII tag on one server and be refused on another (lab.fn_canonical_variable
-- has the same rule for names). Every trigger and function that takes a tag
-- from a caller goes through this, so 'Auditory_Cortex', 'auditory_cortex' and
-- 'tag:auditory_cortex' are one tag everywhere.
CREATE OR REPLACE FUNCTION lab.fn_canonical_tag(p_tag text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE WHEN position(':' IN t) > 0 THEN t ELSE 'tag:' || t END
    FROM (SELECT translate(btrim(p_tag), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                           'abcdefghijklmnopqrstuvwxyz') AS t) s;
$$;

-- Canonicalise tags on the way in. On lab.tag the namespace and value columns
-- are filled from the tag when the caller leaves them out (BEFORE triggers run
-- ahead of the NOT NULL checks, as for trg_event_fill_subject), or the tag
-- from them; tag_parts_ck then holds the three together.
CREATE OR REPLACE FUNCTION lab.fn_normalize_tag() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME = 'tag' THEN
        NEW.namespace := translate(btrim(NEW.namespace), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                                   'abcdefghijklmnopqrstuvwxyz');
        NEW.value     := translate(btrim(NEW.value), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                                   'abcdefghijklmnopqrstuvwxyz');
        IF NEW.tag IS NULL AND NEW.namespace IS NOT NULL AND NEW.value IS NOT NULL THEN
            NEW.tag := NEW.namespace || ':' || NEW.value;
        END IF;
        NEW.tag       := lab.fn_canonical_tag(NEW.tag);
        NEW.namespace := coalesce(NEW.namespace, split_part(NEW.tag, ':', 1));
        NEW.value     := coalesce(NEW.value, substr(NEW.tag, position(':' IN NEW.tag) + 1));
    ELSE
        NEW.tag := lab.fn_canonical_tag(NEW.tag);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_tag_normalize
    BEFORE INSERT ON lab.tag
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_tag();

CREATE TRIGGER trg_tag_assignment_normalize
    BEFORE INSERT ON lab.tag_assignment
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_tag();

-- A tag's identity never changes: the assignment log refers to it by name, so
-- renaming one would silently relabel every entity that carries it. Retire
-- it and register the replacement instead. Description and retired_at stay
-- editable.
CREATE OR REPLACE FUNCTION lab.fn_tag_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.tag IS DISTINCT FROM OLD.tag
       OR NEW.namespace IS DISTINCT FROM OLD.namespace
       OR NEW.value IS DISTINCT FROM OLD.value THEN
        RAISE EXCEPTION USING
            MESSAGE = format('tag %s cannot be renamed', OLD.tag),
            HINT    = 'Retire it (set retired_at) and register the new tag instead.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_tag_guard
    BEFORE UPDATE ON lab.tag
    FOR EACH ROW EXECUTE FUNCTION lab.fn_tag_guard();

-- Anti-drift: a namespace's policy is what gives its existing assignments
-- their meaning, so once any tag of the namespace has been assigned,
-- mutability and cardinality are frozen and applies_to may only grow
-- (turning cohort mutable, or stage multi-valued, would retroactively change
-- what the log says). The reserved 'tag' namespace, where every bare tag
-- lands, is frozen from the start, open_vocabulary included. A namespace is
-- never renamed; description and (outside 'tag') open_vocabulary stay
-- editable.
--
-- The freeze must hold against a first assignment made while the policy is
-- being edited, so a change of policy takes, exclusively, a lock per
-- namespace that trg_tag_assignment_policy takes shared: the edit and the
-- first assignment happen one after the other, and the one that comes second
-- sees what the first committed.
CREATE OR REPLACE FUNCTION lab.fn_tag_namespace_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.namespace IS DISTINCT FROM OLD.namespace THEN
        RAISE EXCEPTION USING
            MESSAGE = format('tag namespace %s cannot be renamed', OLD.namespace),
            HINT    = 'Create a new namespace instead.';
    END IF;
    IF OLD.namespace = 'tag'
       AND (NEW.mutability IS DISTINCT FROM OLD.mutability
            OR NEW.cardinality IS DISTINCT FROM OLD.cardinality
            OR NEW.open_vocabulary IS DISTINCT FROM OLD.open_vocabulary
            OR NEW.applies_to IS DISTINCT FROM OLD.applies_to) THEN
        RAISE EXCEPTION USING
            MESSAGE = 'tag namespace tag is reserved for bare tags: its policy '
                      '(mutability, cardinality, open_vocabulary, applies_to) cannot change',
            HINT    = 'Only its description may be edited.';
    END IF;
    IF NEW.mutability IS DISTINCT FROM OLD.mutability
       OR NEW.cardinality IS DISTINCT FROM OLD.cardinality
       OR NOT (NEW.applies_to @> OLD.applies_to) THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.tag_namespace', OLD.namespace), 0));
        IF EXISTS (SELECT 1 FROM lab.tag_assignment ta
                   JOIN lab.tag t ON t.tag = ta.tag
                   WHERE t.namespace = OLD.namespace) THEN
            RAISE EXCEPTION USING
                MESSAGE = format('tag namespace %s is in use, so its policy is frozen: '
                                 'mutability and cardinality cannot change and applies_to '
                                 'may only grow', OLD.namespace),
                HINT    = 'Create a new namespace for a different policy.';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_tag_namespace_guard
    BEFORE UPDATE ON lab.tag_namespace
    FOR EACH ROW EXECUTE FUNCTION lab.fn_tag_namespace_guard();

-- Enforce the namespace policy on every assignment, however it is written
-- (lab.fn_tag, a raw INSERT from psql, a client, the app), so all clients share
-- one semantics. Rejected:
--   * a tag that is not registered, or (for 'add') is retired;
--   * an entity kind outside the namespace's applies_to;
--   * 'add' of a tag already current on the entity, 'remove' of one that is
--     not, and any 'remove' in an immutable namespace;
--   * 'add' in a single-valued namespace while another of its tags is current;
--   * any row on an event or artifact that a correction has replaced
--     (lab.fn_require_in_force): the row in force would not have it.
-- The trigger name sorts after trg_tag_assignment_normalize, so it sees the
-- canonical tag. A row whose entity columns do not match its entity_kind, or
-- whose op is invalid, is passed through for the CHECKs to reject.
--
-- Like trg_artifact_unique_active, this is a trigger, not a constraint, so the
-- checks are made race-free with an advisory lock on (entity, namespace) held
-- to the end of the transaction: without it two concurrent transactions each
-- pass the single-valued check and both commit, which in an immutable
-- namespace (two cohorts on one animal) can never be repaired.
-- lab.fn_check_integrity reports any such state as tag_cardinality_violation.
-- It also takes, shared, the namespace's lock (trg_tag_namespace_guard), so
-- the policy it reads cannot change before it commits.
--
-- lab.tag_current takes the latest row by assignment_id, so the id is drawn
-- here, once the lock is held, and never taken from the client: an identity
-- value drawn before the lock (the column default) could be smaller than the
-- rows a writer holding the lock appends meanwhile, and the row the policy
-- accepted last would not be the latest; one sent with OVERRIDING SYSTEM
-- VALUE could stay the latest for ever.
CREATE OR REPLACE FUNCTION lab.fn_tag_assignment_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_ns      lab.tag_namespace%ROWTYPE;
    v_retired timestamptz;
    v_eid     text;
    v_current boolean;
    v_other   text;
BEGIN
    v_eid := CASE NEW.entity_kind
                 WHEN 'event'    THEN NEW.event_id::text
                 WHEN 'artifact' THEN NEW.artifact_id::text
                 WHEN 'subject'  THEN NEW.subject_id
                 WHEN 'session'  THEN NEW.session_id::text
                 WHEN 'project'  THEN NEW.project_id::text
             END;
    IF v_eid IS NULL OR NEW.op IS NULL OR NEW.op NOT IN ('add', 'remove') THEN
        NEW.assignment_id := nextval(pg_get_serial_sequence('lab.tag_assignment', 'assignment_id'));
        RETURN NEW;
    END IF;

    IF NEW.entity_kind IN ('event', 'artifact') THEN
        PERFORM lab.fn_require_in_force(NEW.entity_kind, v_eid::uuid,
            format('tag %s cannot be changed on the version it replaced', NEW.tag),
            format('Change the tags of the current version (lab.fn_%s_current).',
                   NEW.entity_kind));
    END IF;

    -- One writer at a time per (entity, namespace); every check below then
    -- runs on a snapshot that includes what the previous writer committed.
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.tag', NEW.entity_kind, v_eid, split_part(NEW.tag, ':', 1)), 0));
    PERFORM pg_advisory_xact_lock_shared(hashtextextended(
        concat_ws(':', 'lab.tag_namespace', split_part(NEW.tag, ':', 1)), 0));
    NEW.assignment_id := nextval(pg_get_serial_sequence('lab.tag_assignment', 'assignment_id'));

    SELECT t.retired_at INTO v_retired FROM lab.tag t WHERE t.tag = NEW.tag;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING
            MESSAGE = format('tag %s is not registered', NEW.tag),
            HINT    = 'Register it in lab.tag first, or use lab.fn_tag, which registers '
                      'new values of an open namespace.';
    END IF;
    SELECT n.* INTO v_ns FROM lab.tag_namespace n
    WHERE n.namespace = split_part(NEW.tag, ':', 1);
    IF NEW.op = 'add' AND v_retired IS NOT NULL THEN
        RAISE EXCEPTION 'tag % was retired at % and cannot be assigned', NEW.tag, v_retired;
    END IF;
    IF NOT (NEW.entity_kind = ANY (v_ns.applies_to)) THEN
        RAISE EXCEPTION 'tags of namespace % apply to % only, not to %',
            v_ns.namespace, array_to_string(v_ns.applies_to, ', '), NEW.entity_kind;
    END IF;

    v_current := EXISTS (SELECT 1 FROM lab.tag_current c
                         WHERE c.entity_kind = NEW.entity_kind
                           AND c.entity_id = v_eid AND c.tag = NEW.tag);

    IF NEW.op = 'remove' THEN
        IF v_ns.mutability = 'immutable' THEN
            RAISE EXCEPTION USING
                MESSAGE = format('tag namespace %s is immutable: %s cannot be removed '
                                 'from %s %s', v_ns.namespace, NEW.tag, NEW.entity_kind, v_eid),
                HINT    = 'An immutable tag is permanent once set.';
        END IF;
        IF NOT v_current THEN
            RAISE EXCEPTION '% % does not currently have tag %, so it cannot be removed',
                NEW.entity_kind, v_eid, NEW.tag;
        END IF;
        RETURN NEW;
    END IF;

    IF v_current THEN
        RAISE EXCEPTION '% % already has tag %', NEW.entity_kind, v_eid, NEW.tag;
    END IF;
    IF v_ns.cardinality = 'single' THEN
        SELECT c.tag INTO v_other FROM lab.tag_current c
        WHERE c.entity_kind = NEW.entity_kind AND c.entity_id = v_eid
          AND c.namespace = v_ns.namespace
        LIMIT 1;
        IF v_other IS NOT NULL THEN
            IF v_ns.mutability = 'immutable' THEN
                RAISE EXCEPTION USING
                    MESSAGE = format('%s %s already has %s, and namespace %s is immutable '
                                     'and single-valued', NEW.entity_kind, v_eid, v_other,
                                     v_ns.namespace),
                    HINT    = 'An immutable tag is permanent once set and cannot be replaced.';
            END IF;
            RAISE EXCEPTION USING
                MESSAGE = format('%s %s already has %s, and namespace %s allows one '
                                 'current tag', NEW.entity_kind, v_eid, v_other, v_ns.namespace),
                HINT    = 'Use lab.fn_tag, which replaces the current value in a mutable '
                          'namespace.';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_tag_assignment_policy
    BEFORE INSERT ON lab.tag_assignment
    FOR EACH ROW EXECUTE FUNCTION lab.fn_tag_assignment_policy();

-- An artifact must be filed under the same animal and session as the event
-- that produced it. Either side may leave subject or session unset (a
-- cross-animal analysis has no subject; a file may be registered without a
-- session), but where both name one they must agree -- otherwise the file is
-- listed under animal A while its recording is about animal B, the same
-- per-subject corruption event_session_subject_fk exists to prevent. It also
-- makes a correction that moves an event to another animal or session carry
-- its files along: re-pointing them unchanged is rejected here.
-- lab.fn_check_integrity reports existing rows as artifact_event_mismatch.
CREATE OR REPLACE FUNCTION lab.fn_artifact_matches_event() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_subject text;
    v_session uuid;
BEGIN
    SELECT e.subject_id, e.session_id INTO v_subject, v_session
    FROM lab.event e WHERE e.event_id = NEW.produced_by_event_id;
    IF NEW.subject_id IS NOT NULL AND v_subject IS NOT NULL
       AND NEW.subject_id <> v_subject THEN
        RAISE EXCEPTION USING
            MESSAGE = format('artifact is filed under subject %s, but the event that produced '
                             'it (%s) is about subject %s',
                             NEW.subject_id, NEW.produced_by_event_id, v_subject),
            HINT    = 'File the artifact under the producing event''s subject.';
    END IF;
    IF NEW.session_id IS NOT NULL AND v_session IS NOT NULL
       AND NEW.session_id <> v_session THEN
        RAISE EXCEPTION USING
            MESSAGE = format('artifact is filed under session %s, but the event that produced '
                             'it (%s) belongs to session %s',
                             NEW.session_id, NEW.produced_by_event_id, v_session),
            HINT    = 'File the artifact under the producing event''s session.';
    END IF;
    RETURN NEW;
END;
$$;

-- The name sorts after trg_artifact_fill_subject, so the comparison sees the
-- subject that trigger derives from the session.
CREATE TRIGGER trg_artifact_matches_event
    BEFORE INSERT ON lab.artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_artifact_matches_event();

-- Record the database login on every row of the append-only logs, whatever
-- the client sends. recorded_by / created_by / verified_by / applied_by /
-- retracted_by / assigned_by / withdrawn_by name the *person* and are
-- supplied by the client; the *_login columns are the login that was
-- actually connected, which with per-person logins identifies the writer
-- without client cooperation -- the same
-- guarantee row_history gives for the mutable tables. session_user, not
-- current_user: SET ROLE does not change it.
--
-- Where the client names no person, the person mapped to the login
-- (lab.person.db_login, see lab.fn_current_person) is filled in, so a script
-- or a psql session that sends nothing is still attributed. A person the
-- client does name is left alone: entering a record on someone's behalf is
-- legitimate, and the login column says who typed it. lab.variable_value is
-- stamped but not defaulted here -- lab.fn_set_variable does that -- because
-- a carried-forward value must keep the set_by it was carried with, NULL
-- included.
--
-- Tables that are not person-attributed logs are stamped here too:
-- lab.subject, lab.session, lab.scan_directory, lab.project, lab.breeder_pair,
-- lab.litter, lab.protocol, lab.virus and lab.rig, mutable tables whose INSERT
-- lab.row_history does not record (created_login, and created_by defaulted as
-- above); lab.event_input, whose edges can be added to an event long after it
-- was recorded (recorded_login, and recorded_at from the database's clock;
-- an edge names no person); and lab.scan_run (run_login; a run names no
-- person).
CREATE OR REPLACE FUNCTION lab.fn_stamp_login() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME = 'event' THEN
        NEW.recorded_login := session_user;
        NEW.recorded_by := coalesce(NEW.recorded_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'artifact' THEN
        NEW.created_login := session_user;
        NEW.created_by := coalesce(NEW.created_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'artifact_verification' THEN
        NEW.verified_login := session_user;
        NEW.verified_by := coalesce(NEW.verified_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'tag_assignment' THEN
        NEW.applied_login := session_user;
        NEW.applied_by := coalesce(NEW.applied_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'retraction' THEN
        NEW.retracted_login := session_user;
        NEW.retracted_by := coalesce(NEW.retracted_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'artifact_disposition' THEN
        NEW.recorded_login := session_user;
        NEW.recorded_by := coalesce(NEW.recorded_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'artifact_copy' THEN
        NEW.recorded_login := session_user;
        NEW.recorded_by := coalesce(NEW.recorded_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'variable_value' THEN
        NEW.set_login := session_user;
    ELSIF TG_TABLE_NAME = 'form_version' THEN
        NEW.created_login := session_user;
        NEW.created_by := coalesce(NEW.created_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'event_input' THEN
        NEW.recorded_login := session_user;
        NEW.recorded_at := now();
    ELSIF TG_TABLE_NAME IN ('subject', 'session', 'scan_directory', 'project',
                            'breeder_pair', 'litter', 'protocol', 'virus', 'rig') THEN
        NEW.created_login := session_user;
        NEW.created_by := coalesce(NEW.created_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'scan_run' THEN
        NEW.run_login := session_user;
    ELSIF TG_TABLE_NAME = 'protocol_assignment' THEN
        NEW.assigned_login := session_user;
        NEW.assigned_by := coalesce(NEW.assigned_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'protocol_assignment_withdrawal' THEN
        NEW.withdrawn_login := session_user;
        NEW.withdrawn_by := coalesce(NEW.withdrawn_by, lab.fn_current_person());
    ELSIF TG_TABLE_NAME = 'project_lock' THEN
        NEW.set_login := session_user;
        NEW.set_by := coalesce(NEW.set_by, lab.fn_current_person());
    ELSE
        RAISE EXCEPTION 'lab.fn_stamp_login is not defined for table %', TG_TABLE_NAME;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_event_stamp_login
    BEFORE INSERT ON lab.event
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_artifact_stamp_login
    BEFORE INSERT ON lab.artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_artifact_verification_stamp_login
    BEFORE INSERT ON lab.artifact_verification
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_tag_assignment_stamp_login
    BEFORE INSERT ON lab.tag_assignment
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_retraction_stamp_login
    BEFORE INSERT ON lab.retraction
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_artifact_disposition_stamp_login
    BEFORE INSERT ON lab.artifact_disposition
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_artifact_copy_stamp_login
    BEFORE INSERT ON lab.artifact_copy
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_variable_value_stamp_login
    BEFORE INSERT ON lab.variable_value
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_form_version_stamp_login
    BEFORE INSERT ON lab.form_version
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_scan_directory_stamp_login
    BEFORE INSERT ON lab.scan_directory
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_event_input_stamp_login
    BEFORE INSERT ON lab.event_input
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_subject_stamp_login
    BEFORE INSERT ON lab.subject
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_session_stamp_login
    BEFORE INSERT ON lab.session
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_project_stamp_login
    BEFORE INSERT ON lab.project
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_breeder_pair_stamp_login
    BEFORE INSERT ON lab.breeder_pair
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_litter_stamp_login
    BEFORE INSERT ON lab.litter
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_protocol_stamp_login
    BEFORE INSERT ON lab.protocol
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_virus_stamp_login
    BEFORE INSERT ON lab.virus
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_rig_stamp_login
    BEFORE INSERT ON lab.rig
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_scan_run_stamp_login
    BEFORE INSERT ON lab.scan_run
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_protocol_assignment_stamp_login
    BEFORE INSERT ON lab.protocol_assignment
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_protocol_assignment_withdrawal_stamp_login
    BEFORE INSERT ON lab.protocol_assignment_withdrawal
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

CREATE TRIGGER trg_project_lock_stamp_login
    BEFORE INSERT ON lab.project_lock
    FOR EACH ROW EXECUTE FUNCTION lab.fn_stamp_login();

-- The login that added a row is a fact about the insert, so no edit of the row
-- changes it, whoever makes it (lab.scan_directory's is held by
-- trg_scan_directory_policy).
CREATE OR REPLACE FUNCTION lab.fn_created_login_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.created_login IS DISTINCT FROM OLD.created_login THEN
        RAISE EXCEPTION '%.%: created_login is set by the database and never changes',
            TG_TABLE_SCHEMA, TG_TABLE_NAME;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_subject_created_login_guard
    BEFORE UPDATE OF created_login ON lab.subject
    FOR EACH ROW EXECUTE FUNCTION lab.fn_created_login_guard();

CREATE TRIGGER trg_session_created_login_guard
    BEFORE UPDATE OF created_login ON lab.session
    FOR EACH ROW EXECUTE FUNCTION lab.fn_created_login_guard();

CREATE TRIGGER trg_project_created_login_guard
    BEFORE UPDATE OF created_login ON lab.project
    FOR EACH ROW EXECUTE FUNCTION lab.fn_created_login_guard();

CREATE TRIGGER trg_breeder_pair_created_login_guard
    BEFORE UPDATE OF created_login ON lab.breeder_pair
    FOR EACH ROW EXECUTE FUNCTION lab.fn_created_login_guard();

CREATE TRIGGER trg_litter_created_login_guard
    BEFORE UPDATE OF created_login ON lab.litter
    FOR EACH ROW EXECUTE FUNCTION lab.fn_created_login_guard();

CREATE TRIGGER trg_protocol_created_login_guard
    BEFORE UPDATE OF created_login ON lab.protocol
    FOR EACH ROW EXECUTE FUNCTION lab.fn_created_login_guard();

CREATE TRIGGER trg_virus_created_login_guard
    BEFORE UPDATE OF created_login ON lab.virus
    FOR EACH ROW EXECUTE FUNCTION lab.fn_created_login_guard();

CREATE TRIGGER trg_rig_created_login_guard
    BEFORE UPDATE OF created_login ON lab.rig
    FOR EACH ROW EXECUTE FUNCTION lab.fn_created_login_guard();

-- subject_id is the natural key every append-only table refers to, so only a
-- role that may run lab.fn_rename_subject may change it. Without this, any
-- client holding UPDATE on lab.subject could set the lab.maintenance flags
-- by hand and rename an animal with a plain UPDATE -- no maintenance_log
-- entry, and the cascade running as the table owner. design_docs/grants.sql
-- also withholds UPDATE on the column from lab_rw; this holds even where the
-- grants were applied differently. lab.fn_rename_subject itself runs as its
-- owner (SECURITY DEFINER), so its UPDATE passes here whoever was granted it.
CREATE OR REPLACE FUNCTION lab.fn_subject_id_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.subject_id IS DISTINCT FROM OLD.subject_id
       AND NOT has_function_privilege(current_user, 'lab.fn_rename_subject(text, text)',
                                      'EXECUTE') THEN
        RAISE EXCEPTION USING
            MESSAGE = format('subject id %s cannot be changed by %s', OLD.subject_id, current_user),
            HINT    = 'Renaming a subject is identity maintenance: ask the lab''s database '
                      'administrator to run lab.fn_rename_subject.';
    END IF;
    RETURN NEW;
END;
$$;

-- A subject id, a project name and a person's name (the "Entered by" of an
-- entry) are written as they are stored into the
-- cells of the forms' CSV files (web/forms/csv_export.py), so they are held
-- to the spreadsheet-formula rule of the entries' text, lab.fn_formula_problem:
-- a new or changed one that a spreadsheet would run as a formula is refused
-- with that function's reason, never rewritten. A plain number (-12) is
-- accepted, as that rule accepts it. A rename (lab.fn_rename_subject)
-- updates lab.subject, so it is held to this too. lab.fn_formula_problem is
-- defined further down; a PL/pgSQL body finds it when it runs.
CREATE OR REPLACE FUNCTION lab.fn_name_formula_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_what    text;
    v_value   text;
    v_old     text;
    v_problem text;
BEGIN
    IF TG_TABLE_SCHEMA = 'lab' AND TG_TABLE_NAME = 'subject' THEN
        v_what  := 'subject id';
        v_value := NEW.subject_id;
        v_old   := CASE WHEN TG_OP = 'UPDATE' THEN OLD.subject_id END;
    ELSIF TG_TABLE_SCHEMA = 'lab' AND TG_TABLE_NAME = 'project' THEN
        v_what  := 'project name';
        v_value := NEW.name;
        v_old   := CASE WHEN TG_OP = 'UPDATE' THEN OLD.name END;
    ELSIF TG_TABLE_SCHEMA = 'lab' AND TG_TABLE_NAME = 'person' THEN
        v_what  := 'person name';
        v_value := NEW.full_name;
        v_old   := CASE WHEN TG_OP = 'UPDATE' THEN OLD.full_name END;
    ELSE
        RAISE EXCEPTION 'lab.fn_name_formula_guard is not defined for table %.%',
            TG_TABLE_SCHEMA, TG_TABLE_NAME;
    END IF;
    IF TG_OP = 'UPDATE' AND v_value IS NOT DISTINCT FROM v_old THEN
        RETURN NEW;
    END IF;
    v_problem := lab.fn_formula_problem(v_value);
    IF v_problem IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'check_violation',
            MESSAGE = format('%s %s %s', v_what, v_value, v_problem),
            HINT    = 'Such a name is copied into the cells of the forms'' CSV files.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_subject_formula_guard
    BEFORE INSERT OR UPDATE OF subject_id ON lab.subject
    FOR EACH ROW EXECUTE FUNCTION lab.fn_name_formula_guard();

CREATE TRIGGER trg_project_formula_guard
    BEFORE INSERT OR UPDATE OF name ON lab.project
    FOR EACH ROW EXECUTE FUNCTION lab.fn_name_formula_guard();

CREATE TRIGGER trg_person_formula_guard
    BEFORE INSERT OR UPDATE OF full_name ON lab.person
    FOR EACH ROW EXECUTE FUNCTION lab.fn_name_formula_guard();

CREATE TRIGGER trg_subject_id_guard
    BEFORE UPDATE ON lab.subject
    FOR EACH ROW EXECUTE FUNCTION lab.fn_subject_id_guard();

-- The one canonical spelling of a variable name: the ASCII letters A-Z in
-- lower case, with every run of ASCII white space (space, tab, LF, CR, FF,
-- VT; leading, trailing, internal) reduced to nothing or to one space.
-- 'Probe  Depth ' and 'probe depth' are one variable everywhere. Nothing
-- else is rewritten, and nothing outside ASCII is folded: lower() and \s
-- follow the database's collation (lower('İ') is 'i' under one and two
-- characters under another; \s takes a no-break space), so a name typed
-- with such a character would become an ASCII name on one server and not on
-- another. variable_name_ck and form_name_ck reject the rest, which holds
-- every name to ASCII.
CREATE OR REPLACE FUNCTION lab.fn_canonical_variable(p_name text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT btrim(regexp_replace(
               translate(p_name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'),
               '[ \t\n\r\f\v]+', ' ', 'g'));
$$;

-- Canonicalise a variable definition on the way in: the name, a label that
-- defaults to the name, and blank units stored as NULL.
CREATE OR REPLACE FUNCTION lab.fn_normalize_variable() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    NEW.name  := lab.fn_canonical_variable(NEW.name);
    NEW.label := coalesce(nullif(btrim(NEW.label), ''), NEW.name);
    NEW.units := nullif(btrim(NEW.units), '');
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_variable_normalize
    BEFORE INSERT ON lab.variable
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_variable();

-- A variable's name is what the value log refers to, and its value type and
-- units are what every stored value means: the name never changes, and once
-- the variable has a value its type and units are frozen and applies_to may
-- only grow. Label, description and retired_at stay editable.
--
-- A published form version binds them too: its field says "number, in g",
-- the page shows that, and every entry made on it is stored under the
-- variable. So the same freeze holds once any form version has a field bound
-- to the variable, values or not; versions are never removed, so it holds
-- for good.
--
-- The freeze must hold against a first value, or a version, written while
-- the definition is being edited, so such an edit takes, exclusively, a lock
-- per variable that trg_variable_value_policy, lab.fn_set_variable and
-- trg_form_version_policy take shared: one happens after the other, and the
-- one that comes second sees what the first committed.
--
-- The reserved variable 'entry note' (the note every form entry has,
-- written by lab.fn_record_observation and lab.fn_set_entry_note) is frozen
-- from the start, like the reserved tag namespace 'tag': its value type,
-- units, applies_to and retired_at never change, whoever asks (the owner
-- too: a retired or retyped note would make every entry with a note fail).
-- Its label and description stay editable.
--
-- A variable that a form in use stores a field under is not retired: every new
-- entry with that field would be refused, on a form that looks as it always
-- did. In use is a subject form that is not retired, on a version with such a
-- field. It is decided under the same lock, which
-- trg_subject_form_version_policy takes shared when a subject form comes onto
-- a version, so neither passes unseen by the other. lab.fn_check_integrity
-- reports a form that got there another way (form_variable_retired).
CREATE OR REPLACE FUNCTION lab.fn_variable_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_form     text;
    v_version  integer;
    v_versions text;
    v_n        bigint;
    v_others   bigint;
BEGIN
    IF NEW.name IS DISTINCT FROM OLD.name THEN
        RAISE EXCEPTION USING
            MESSAGE = format('variable %s cannot be renamed', OLD.name),
            HINT    = 'Retire it (set retired_at) and define the new variable instead.';
    END IF;
    NEW.units := nullif(btrim(NEW.units), '');
    IF OLD.name = 'entry note'
       AND (NEW.value_type IS DISTINCT FROM OLD.value_type
            OR NEW.units IS DISTINCT FROM OLD.units
            OR NEW.applies_to IS DISTINCT FROM OLD.applies_to
            OR NEW.retired_at IS DISTINCT FROM OLD.retired_at) THEN
        RAISE EXCEPTION USING
            ERRCODE = 'check_violation',
            MESSAGE = 'variable entry note is reserved for the note every form entry has: its '
                      'value type, units, applies_to and retired_at cannot change',
            HINT    = 'Only its label and description may be edited.';
    END IF;
    IF NEW.value_type IS DISTINCT FROM OLD.value_type
       OR NEW.units IS DISTINCT FROM OLD.units
       OR NOT (NEW.applies_to @> OLD.applies_to) THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.variable_definition', OLD.name), 0));
        IF EXISTS (SELECT 1 FROM lab.variable_value v WHERE v.variable = OLD.name) THEN
            RAISE EXCEPTION USING
                MESSAGE = format('variable %s has values, so its value type and units are frozen '
                                 'and applies_to may only grow', OLD.name),
                HINT    = 'Define a new variable for different units and set the converted values.';
        END IF;
        SELECT fv.form_name, fv.version INTO v_form, v_version
        FROM lab.form_version fv
        WHERE jsonb_path_exists(fv.definition, '$.sections[*].fields[*] ? (@.variable == $v)',
                                jsonb_build_object('v', OLD.name))
        ORDER BY fv.form_name, fv.version
        LIMIT 1;
        IF FOUND THEN
            RAISE EXCEPTION USING
                MESSAGE = format('variable %s is bound to a field of form %s version %s, so its '
                                 'value type and units are frozen and applies_to may only grow',
                                 OLD.name, v_form, v_version),
                HINT    = 'Define a new variable for different units and publish a version of '
                          'the form that uses it.';
        END IF;
    END IF;
    IF OLD.retired_at IS NULL AND NEW.retired_at IS NOT NULL THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.variable_definition', OLD.name), 0));
        SELECT u.form_name, u.n, u.versions, count(*) OVER () - 1
          INTO v_form, v_n, v_versions, v_others
        FROM (SELECT sf.form_name, count(*) AS n,
                     string_agg(DISTINCT sf.form_version::text, ', ') AS versions
              FROM lab.subject_form sf
              JOIN lab.form_version fv
                ON fv.form_name = sf.form_name AND fv.version = sf.form_version
              WHERE sf.retired_at IS NULL
                AND jsonb_path_exists(fv.definition,
                                      '$.sections[*].fields[*] ? (@.variable == $v)',
                                      jsonb_build_object('v', OLD.name))
              GROUP BY sf.form_name) u
        ORDER BY u.form_name COLLATE "C"
        LIMIT 1;
        IF FOUND THEN
            RAISE EXCEPTION USING
                ERRCODE = 'check_violation',
                MESSAGE = format('variable %s cannot be retired: form %s stores a field under it, '
                                 'and %s it (version %s)%s', OLD.name, v_form,
                                 CASE v_n WHEN 1 THEN '1 subject form uses'
                                          ELSE v_n || ' subject forms use' END, v_versions,
                                 CASE v_others WHEN 0 THEN ''
                                               WHEN 1 THEN '; so does 1 other form'
                                               ELSE '; so do ' || v_others || ' other forms' END),
                HINT    = 'First publish a version of the form without that field and move its '
                          'subject forms to it, or retire those subject forms.';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_variable_guard
    BEFORE UPDATE ON lab.variable
    FOR EACH ROW EXECUTE FUNCTION lab.fn_variable_guard();

-- Enforce the definition on every value row, however it is written
-- (lab.fn_set_variable, a raw INSERT, a client, the app). Rejected: a variable
-- that is not defined; an entity kind outside its applies_to; a number where
-- the variable holds text or the reverse; an 'unset' of a variable the
-- entity has no current value for. A row whose entity columns do not match
-- its entity_kind, or whose op is invalid, is passed through for the CHECKs
-- to reject. Whether a retired variable takes new values is decided by
-- lab.fn_set_variable, not here, so that a correction can still carry a
-- retired variable's value forward. Writers are serialised per (entity,
-- variable) by an advisory lock held to the end of the transaction, and the
-- definition is read under the variable's lock, shared (see
-- trg_variable_guard). lab.variable_current takes the latest row by value_id,
-- so the id is drawn here, once the lock is held, and never taken from the
-- client (see trg_tag_assignment_policy).
CREATE OR REPLACE FUNCTION lab.fn_variable_value_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_var  lab.variable%ROWTYPE;
    v_eid  text;
    v_problem text;
BEGIN
    NEW.variable := lab.fn_canonical_variable(NEW.variable);
    v_eid := CASE NEW.entity_kind
                 WHEN 'event'    THEN NEW.event_id::text
                 WHEN 'artifact' THEN NEW.artifact_id::text
                 WHEN 'subject'  THEN NEW.subject_id
                 WHEN 'session'  THEN NEW.session_id::text
                 WHEN 'project'  THEN NEW.project_id::text
             END;
    IF v_eid IS NULL OR NEW.op IS NULL OR NEW.op NOT IN ('set', 'unset') THEN
        NEW.value_id := nextval(pg_get_serial_sequence('lab.variable_value', 'value_id'));
        RETURN NEW;
    END IF;

    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock_shared(hashtextextended(
        concat_ws(':', 'lab.variable_definition', NEW.variable), 0));
    SELECT v.* INTO v_var FROM lab.variable v WHERE v.name = NEW.variable;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING
            MESSAGE = format('variable %s is not defined', NEW.variable),
            HINT    = 'Use lab.fn_set_variable, which defines a variable on first use, '
                      'or lab.fn_define_variable.';
    END IF;
    IF NOT (NEW.entity_kind = ANY (v_var.applies_to)) THEN
        RAISE EXCEPTION 'variable % applies to % only, not to %',
            v_var.name, array_to_string(v_var.applies_to, ', '), NEW.entity_kind;
    END IF;

    -- A value belongs to the version in force. A correction copies the
    -- values of the row it replaces onto the new row when it is inserted
    -- (trg_event_carry_variables / trg_artifact_carry_variables), so a value
    -- is either written before the correction copies it or refused after the
    -- correction commits.
    IF NEW.entity_kind IN ('event', 'artifact') THEN
        PERFORM lab.fn_require_in_force(NEW.entity_kind, v_eid::uuid,
            format('variable %s cannot be changed on the version it replaced', NEW.variable),
            format('Set it on the current version (lab.fn_%s_current).', NEW.entity_kind));
    END IF;

    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.variable', NEW.entity_kind, v_eid, NEW.variable), 0));
    NEW.value_id := nextval(pg_get_serial_sequence('lab.variable_value', 'value_id'));

    IF NEW.op = 'unset' THEN
        IF NOT EXISTS (SELECT 1 FROM lab.variable_current c
                       WHERE c.entity_kind = NEW.entity_kind
                         AND c.entity_id = v_eid AND c.variable = NEW.variable) THEN
            RAISE EXCEPTION '% % has no value for variable %, so there is nothing to unset',
                NEW.entity_kind, v_eid, NEW.variable;
        END IF;
        RETURN NEW;
    END IF;

    IF v_var.value_type = 'number' AND NEW.value_num IS NULL THEN
        RAISE EXCEPTION 'variable % holds a number, not text', v_var.name;
    END IF;
    IF v_var.value_type = 'text' AND NEW.value_text IS NULL THEN
        RAISE EXCEPTION 'variable % holds text, not a number', v_var.name;
    END IF;
    -- The text values of a form entry, its note included, are written into
    -- the cells of the forms' CSV files: one a spreadsheet would run as a
    -- formula is refused whichever way it is written
    -- (lab.fn_record_observation and lab.fn_set_entry_note refuse it first,
    -- naming the field; this holds lab.fn_set_variable and a raw INSERT to
    -- the same rule).
    IF NEW.entity_kind = 'event' AND NEW.value_text IS NOT NULL THEN
        v_problem := lab.fn_formula_problem(NEW.value_text);
        IF v_problem IS NOT NULL
           AND EXISTS (SELECT 1 FROM lab.event e
                       WHERE e.event_id = NEW.event_id AND e.event_type = 'observation') THEN
            RAISE EXCEPTION USING
                ERRCODE = 'check_violation',
                MESSAGE = format('variable %s of entry %s %s', NEW.variable, v_eid, v_problem),
                HINT    = 'An entry''s text is copied into the cells of the forms'' CSV files.';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_variable_value_policy
    BEFORE INSERT ON lab.variable_value
    FOR EACH ROW EXECUTE FUNCTION lab.fn_variable_value_policy();

-- A correction is a new row, so without this it would start with none of its
-- predecessor's variables. Copy them when the superseding event or artifact
-- is inserted, in the database, so that every client -- and a correction
-- typed into psql -- behaves the same.
CREATE OR REPLACE FUNCTION lab.fn_carry_variables_on_supersede() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.supersedes IS NULL THEN
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME = 'event' THEN
        PERFORM lab.fn_carry_variables('event', NEW.supersedes, NEW.event_id);
    ELSIF TG_TABLE_NAME = 'artifact' THEN
        PERFORM lab.fn_carry_variables('artifact', NEW.supersedes, NEW.artifact_id);
    ELSE
        RAISE EXCEPTION 'lab.fn_carry_variables_on_supersede is not defined for table %',
            TG_TABLE_NAME;
    END IF;
    RETURN NULL;        -- AFTER trigger: the return value is ignored
END;
$$;

CREATE TRIGGER trg_event_carry_variables
    AFTER INSERT ON lab.event
    FOR EACH ROW EXECUTE FUNCTION lab.fn_carry_variables_on_supersede();

CREATE TRIGGER trg_artifact_carry_variables
    AFTER INSERT ON lab.artifact
    FOR EACH ROW EXECUTE FUNCTION lab.fn_carry_variables_on_supersede();

-- Canonicalise a template on the way in: its name the way a variable name is
-- (lab.fn_canonical_variable), and a label that defaults to the name.
CREATE OR REPLACE FUNCTION lab.fn_normalize_form() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    NEW.name  := lab.fn_canonical_variable(NEW.name);
    NEW.label := coalesce(nullif(btrim(NEW.label), ''), NEW.name);
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_form_normalize
    BEFORE INSERT ON lab.form
    FOR EACH ROW EXECUTE FUNCTION lab.fn_normalize_form();

-- A template's name is what its versions, subject forms and entries refer
-- to: it never changes. Label, description and retired_at stay editable.
CREATE OR REPLACE FUNCTION lab.fn_form_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.name IS DISTINCT FROM OLD.name THEN
        RAISE EXCEPTION USING
            MESSAGE = format('form %s cannot be renamed', OLD.name),
            HINT    = 'Change its label, or retire it and publish a template under the new name.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_form_guard
    BEFORE UPDATE ON lab.form
    FOR EACH ROW EXECUTE FUNCTION lab.fn_form_guard();

-- Every version row, however it is written (lab.fn_publish_form or a raw
-- INSERT): numbered max + 1 per template, under a per-template lock so two
-- publishers cannot both take the same number; refused for a retired
-- template; and refused when lab.fn_form_definition_problems reports
-- anything about the definition, with every bound variable already defined
-- for events (lab.fn_publish_form defines them first). The variables are
-- read under their locks, shared (see trg_variable_guard), so that a change
-- of their units or type cannot slip in between this check and the commit.
CREATE OR REPLACE FUNCTION lab.fn_form_version_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_next     integer;
    v_problems text;
    v_detail   text;
BEGIN
    NEW.form_name := lab.fn_canonical_variable(NEW.form_name);
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.form_version', NEW.form_name), 0));
    PERFORM pg_advisory_xact_lock_shared(hashtextextended(
                concat_ws(':', 'lab.variable_definition', x.value #>> '{}'), 0))
    FROM jsonb_path_query(NEW.definition, '$.sections[*].fields[*].variable') x(value)
    WHERE jsonb_typeof(x.value) = 'string';
    IF EXISTS (SELECT 1 FROM lab.form f
               WHERE f.name = NEW.form_name AND f.retired_at IS NOT NULL) THEN
        RAISE EXCEPTION USING
            MESSAGE = format('form %s is retired and takes no new versions', NEW.form_name),
            HINT    = 'Clear its retired_at first.';
    END IF;
    SELECT coalesce(max(fv.version), 0) + 1 INTO v_next
    FROM lab.form_version fv WHERE fv.form_name = NEW.form_name;
    IF NEW.version IS NULL THEN
        NEW.version := v_next;
    ELSIF NEW.version <> v_next THEN
        RAISE EXCEPTION USING
            MESSAGE = format('the next version of form %s is %s, not %s',
                             NEW.form_name, v_next, NEW.version),
            HINT    = 'Leave version out: the database numbers the versions.';
    END IF;

    SELECT string_agg(p.path || ': ' || p.problem, '; ' ORDER BY p.ord),
           jsonb_agg(jsonb_build_object('path', p.path, 'problem', p.problem) ORDER BY p.ord)::text
      INTO v_problems, v_detail
    FROM lab.fn_form_definition_problems(NEW.definition, true) p;
    IF v_problems IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB02',
            MESSAGE = format('form %s: the definition is not valid: %s', NEW.form_name, v_problems),
            DETAIL  = v_detail;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_form_version_policy
    BEFORE INSERT ON lab.form_version
    FOR EACH ROW EXECUTE FUNCTION lab.fn_form_version_policy();

-- Fill in a new subject form: the template name canonicalised, the project
-- defaulting to the subject's own, and the version to the template's latest.
CREATE OR REPLACE FUNCTION lab.fn_subject_form_defaults() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    NEW.form_name := lab.fn_canonical_variable(NEW.form_name);
    IF NEW.project_id IS NULL THEN
        SELECT s.project_id INTO NEW.project_id
        FROM lab.subject s WHERE s.subject_id = NEW.subject_id;
    END IF;
    IF NEW.form_version IS NULL THEN
        SELECT max(fv.version) INTO NEW.form_version
        FROM lab.form_version fv WHERE fv.form_name = NEW.form_name;
        IF NEW.form_version IS NULL THEN
            RAISE EXCEPTION USING
                MESSAGE = format('form %s has no published version', NEW.form_name),
                HINT    = 'Publish it first (lab.fn_publish_form).';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_subject_form_defaults
    BEFORE INSERT ON lab.subject_form
    FOR EACH ROW EXECUTE FUNCTION lab.fn_subject_form_defaults();

-- A subject form's entries refer to it, so what it is never changes: only
-- form_version (the version new entries use), notes and retired_at may be
-- edited. The one exception is the relabelling a subject rename cascades
-- into subject_id, admitted on the same terms as in lab.fn_forbid_mutation.
CREATE OR REPLACE FUNCTION lab.fn_subject_form_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_from text := coalesce(current_setting('lab.rename_from', true), '');
    v_to   text := coalesce(current_setting('lab.rename_to', true), '');
BEGIN
    IF NEW.subject_form_id IS DISTINCT FROM OLD.subject_form_id
       OR NEW.project_id IS DISTINCT FROM OLD.project_id
       OR NEW.form_name IS DISTINCT FROM OLD.form_name
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
       OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
        RAISE EXCEPTION USING
            MESSAGE = format('subject form %s: only form_version, notes and retired_at can change',
                             OLD.subject_form_id),
            HINT    = 'For another project or template, add a subject form for it '
                      '(lab.fn_add_subject_form).';
    END IF;
    IF NEW.subject_id IS DISTINCT FROM OLD.subject_id
       AND NOT (coalesce(current_setting('lab.maintenance', true), '') = 'subject_rename'
                AND v_from <> '' AND v_to <> ''
                AND OLD.subject_id = v_from AND NEW.subject_id = v_to
                AND NOT EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = v_from)
                AND EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = v_to)) THEN
        RAISE EXCEPTION USING
            MESSAGE = format('subject form %s cannot be moved to another subject',
                             OLD.subject_form_id),
            HINT    = 'Add the template to the other subject instead.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_subject_form_guard
    BEFORE UPDATE ON lab.subject_form
    FOR EACH ROW EXECUTE FUNCTION lab.fn_subject_form_guard();

-- The version a subject form comes onto (when it is added, moved, or brought
-- back into use) exists, and stores no field under a retired variable: every
-- entry with that field would be refused. The other half of the rule in
-- trg_variable_guard, whose lock per variable is taken here, shared. A retired
-- subject form takes no entries, so its version may have one.
CREATE OR REPLACE FUNCTION lab.fn_subject_form_version_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_def     jsonb;
    v_retired text;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.form_version = OLD.form_version
       AND NOT (OLD.retired_at IS NOT NULL AND NEW.retired_at IS NULL) THEN
        RETURN NEW;
    END IF;
    SELECT fv.definition INTO v_def
    FROM lab.form_version fv WHERE fv.form_name = NEW.form_name AND fv.version = NEW.form_version;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING
            ERRCODE = 'foreign_key_violation',
            MESSAGE = format('form %s has no version %s', NEW.form_name, NEW.form_version);
    END IF;
    IF NEW.retired_at IS NOT NULL THEN
        RETURN NEW;
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock_shared(hashtextextended(
                concat_ws(':', 'lab.variable_definition', x.name), 0))
    FROM (SELECT DISTINCT f.value->>'variable' AS name
          FROM jsonb_path_query(v_def, '$.sections[*].fields[*]') f(value)
          WHERE f.value ? 'variable' ORDER BY 1) x;
    SELECT string_agg(v.name, ', ' ORDER BY v.name COLLATE "C") INTO v_retired
    FROM lab.variable v
    WHERE v.retired_at IS NOT NULL
      AND v.name IN (SELECT f.value->>'variable'
                     FROM jsonb_path_query(v_def, '$.sections[*].fields[*]') f(value));
    IF v_retired IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'check_violation',
            MESSAGE = format('version %s of form %s stores a field under a retired variable (%s), '
                             'so no entry with it could be saved', NEW.form_version, NEW.form_name,
                             v_retired),
            HINT    = 'Use another version, or bring the variable back into use (clear its '
                      'retired_at).';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_subject_form_version_policy
    BEFORE INSERT OR UPDATE ON lab.subject_form
    FOR EACH ROW EXECUTE FUNCTION lab.fn_subject_form_version_policy();

-- An entry is about the subject its subject form belongs to. The event row
-- carries the subject, the detail row the subject form, so this cannot be a
-- foreign key; the composite FK on (subject_form_id, form_name) already ties
-- the entry's template to the subject form's.
CREATE OR REPLACE FUNCTION lab.fn_observation_event_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_event_subject text;
    v_form_subject  text;
BEGIN
    SELECT e.subject_id INTO v_event_subject FROM lab.event e WHERE e.event_id = NEW.event_id;
    SELECT sf.subject_id INTO v_form_subject
    FROM lab.subject_form sf WHERE sf.subject_form_id = NEW.subject_form_id;
    IF v_form_subject IS NOT NULL AND v_event_subject IS DISTINCT FROM v_form_subject THEN
        RAISE EXCEPTION USING
            MESSAGE = format('observation event %s is about subject %s, but subject form %s '
                             'belongs to subject %s', NEW.event_id,
                             coalesce(v_event_subject, 'none'), NEW.subject_form_id, v_form_subject);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_observation_event_policy
    BEFORE INSERT ON lab.observation_event
    FOR EACH ROW EXECUTE FUNCTION lab.fn_observation_event_policy();

-- Only the current version of a row can be retracted, and only once: a
-- superseded row is already inactive, and retracting it would say nothing
-- about the correction that replaced it.
--
-- The check must hold against a correction written meanwhile, so it is made
-- under a lock per row (key 'lab.supersedes:<kind>:<id>', held to the end of
-- the transaction) that the insert of a correction of the row takes too
-- (trg_event_supersede_same_type, trg_artifact_acyclic): the retraction and
-- the correction happen one after the other, and the one that comes second
-- sees what the first committed. A retraction that comes second is refused
-- here; a correction that comes second is allowed, and its row is the
-- current, active version (superseding a retracted row restores it), except of
-- a form entry, whose correction is refused (lab.fn_supersede_same_type).
CREATE OR REPLACE FUNCTION lab.fn_retraction_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_next uuid;
BEGIN
    IF NEW.entity_kind = 'event' AND NEW.event_id IS NOT NULL THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.supersedes', 'event', NEW.event_id), 0));
        SELECT s.event_id INTO v_next FROM lab.event s WHERE s.supersedes = NEW.event_id;
        IF v_next IS NOT NULL THEN
            RAISE EXCEPTION USING
                MESSAGE = format('event %s has been superseded by %s', NEW.event_id, v_next),
                HINT    = 'Retract the current version instead.';
        END IF;
        IF EXISTS (SELECT 1 FROM lab.retraction r WHERE r.event_id = NEW.event_id) THEN
            RAISE EXCEPTION 'event % is already retracted', NEW.event_id;
        END IF;
    ELSIF NEW.entity_kind = 'artifact' AND NEW.artifact_id IS NOT NULL THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.supersedes', 'artifact', NEW.artifact_id), 0));
        SELECT s.artifact_id INTO v_next FROM lab.artifact s WHERE s.supersedes = NEW.artifact_id;
        IF v_next IS NOT NULL THEN
            RAISE EXCEPTION USING
                MESSAGE = format('artifact %s has been superseded by %s', NEW.artifact_id, v_next),
                HINT    = 'Retract the current version instead.';
        END IF;
        IF EXISTS (SELECT 1 FROM lab.retraction r WHERE r.artifact_id = NEW.artifact_id) THEN
            RAISE EXCEPTION 'artifact % is already retracted', NEW.artifact_id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_retraction_policy
    BEFORE INSERT ON lab.retraction
    FOR EACH ROW EXECUTE FUNCTION lab.fn_retraction_policy();

-- What may be recorded about a file (see lab.artifact_disposition): it is
-- replaced, moved or deleted only while present, and restored only while it
-- is not. A move names the row for the same bytes at another path; a
-- replacement, when it names one, the row for other bytes at the same path.
-- One writer at a time per file, so two clients cannot both dispose of it.
-- A file's state is its latest row by disposition_id, so the id is drawn
-- here, once the lock is held, and never taken from the client (see
-- trg_tag_assignment_policy).
CREATE OR REPLACE FUNCTION lab.fn_artifact_disposition_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_file   lab.artifact%ROWTYPE;
    v_next   lab.artifact%ROWTYPE;
    v_latest text;
BEGIN
    SELECT * INTO v_file FROM lab.artifact a WHERE a.artifact_id = NEW.artifact_id;
    IF NOT FOUND THEN
        NEW.disposition_id := nextval(pg_get_serial_sequence('lab.artifact_disposition',
                                                             'disposition_id'));
        RETURN NEW;     -- the foreign key reports it
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.artifact_disposition', v_file.storage_root_id,
                  v_file.relative_path, v_file.checksum), 0));
    NEW.disposition_id := nextval(pg_get_serial_sequence('lab.artifact_disposition',
                                                         'disposition_id'));

    SELECT d.disposition INTO v_latest
    FROM lab.artifact f
    JOIN lab.artifact_disposition d ON d.artifact_id = f.artifact_id
    WHERE f.storage_root_id = v_file.storage_root_id
      AND f.relative_path   = v_file.relative_path
      AND f.checksum        = v_file.checksum
    ORDER BY d.disposition_id DESC
    LIMIT 1;

    IF NEW.disposition = 'restored' THEN
        IF v_latest IS NULL OR v_latest = 'restored' THEN
            RAISE EXCEPTION USING
                MESSAGE = format('the file of artifact %s is present: there is nothing to restore',
                                 NEW.artifact_id);
        END IF;
    ELSIF v_latest IS NOT NULL AND v_latest <> 'restored' THEN
        RAISE EXCEPTION USING
            MESSAGE = format('the file of artifact %s is already recorded as %s',
                             NEW.artifact_id, v_latest),
            HINT    = 'Record ''restored'' first if the same bytes came back.';
    END IF;

    IF NEW.successor_artifact_id IS NOT NULL THEN
        SELECT * INTO v_next FROM lab.artifact a WHERE a.artifact_id = NEW.successor_artifact_id;
        IF FOUND AND NEW.disposition = 'moved'
           AND (v_next.checksum <> v_file.checksum
                OR (v_next.storage_root_id = v_file.storage_root_id
                    AND v_next.relative_path = v_file.relative_path)) THEN
            RAISE EXCEPTION USING
                MESSAGE = format('artifact %s cannot be where artifact %s moved: a move keeps '
                                 'the bytes (the same checksum) at another path',
                                 NEW.successor_artifact_id, NEW.artifact_id);
        END IF;
        IF FOUND AND NEW.disposition = 'replaced'
           AND (v_next.storage_root_id <> v_file.storage_root_id
                OR v_next.relative_path <> v_file.relative_path
                OR v_next.checksum = v_file.checksum) THEN
            RAISE EXCEPTION USING
                MESSAGE = format('artifact %s cannot have replaced artifact %s: a replacement '
                                 'is other bytes (another checksum) at the same path',
                                 NEW.successor_artifact_id, NEW.artifact_id);
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_artifact_disposition_policy
    BEFORE INSERT ON lab.artifact_disposition
    FOR EACH ROW EXECUTE FUNCTION lab.fn_artifact_disposition_policy();

-- What may be recorded as a copy (see lab.artifact_copy): the same bytes (the
-- same checksum, by the same algorithm) at another place; a file a copy of
-- one file only; and no chain of copies that comes back to where it started.
-- The relation is the files', so "the copy's file" and "the source's file"
-- are (storage root, relative path, checksum), whichever row describes them.
-- One lock for every copy record, so two writers cannot each pass the checks
-- for half of a cycle, or each record a source for the same file: copies are
-- recorded one at a time, which is rare enough not to matter.
CREATE OR REPLACE FUNCTION lab.fn_artifact_copy_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_copy   lab.artifact%ROWTYPE;
    v_source lab.artifact%ROWTYPE;
    v_prior  uuid;
    v_loop   boolean;
BEGIN
    SELECT * INTO v_copy FROM lab.artifact a WHERE a.artifact_id = NEW.artifact_id;
    IF NOT FOUND THEN
        RETURN NEW;     -- the foreign key reports it
    END IF;
    SELECT * INTO v_source FROM lab.artifact a WHERE a.artifact_id = NEW.source_artifact_id;
    IF NOT FOUND THEN
        RETURN NEW;     -- the foreign key reports it
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended('lab.artifact_copy', 0));

    IF v_copy.checksum <> v_source.checksum
       OR v_copy.checksum_algo <> v_source.checksum_algo THEN
        RAISE EXCEPTION USING
            MESSAGE = format('artifact %s cannot be a copy of artifact %s: a copy has the same '
                             'bytes (the same %s checksum)',
                             NEW.artifact_id, NEW.source_artifact_id, v_source.checksum_algo);
    END IF;
    IF v_copy.storage_root_id = v_source.storage_root_id
       AND v_copy.relative_path = v_source.relative_path THEN
        RAISE EXCEPTION USING
            MESSAGE = format('artifact %s cannot be a copy of artifact %s: they describe the '
                             'same file (the same bytes at the same place)',
                             NEW.artifact_id, NEW.source_artifact_id);
    END IF;

    SELECT c.source_artifact_id INTO v_prior
    FROM lab.artifact f
    JOIN lab.artifact_copy c ON c.artifact_id = f.artifact_id
    WHERE f.storage_root_id = v_copy.storage_root_id
      AND f.relative_path   = v_copy.relative_path
      AND f.checksum        = v_copy.checksum
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION USING
            MESSAGE = format('the file of artifact %s is already recorded as a copy of '
                             'artifact %s', NEW.artifact_id, v_prior);
    END IF;

    -- Up the chain of sources from the new source, file by file: it must not
    -- reach the copy's file. Each file has at most one source (above), so
    -- the walk is a path; the depth bound only guards against a loop that
    -- rows written before this policy could hold.
    WITH RECURSIVE up(storage_root_id, relative_path, checksum, depth) AS (
        SELECT v_source.storage_root_id, v_source.relative_path, v_source.checksum, 0
        UNION ALL
        SELECT s.storage_root_id, s.relative_path, s.checksum, up.depth + 1
        FROM up
        JOIN lab.artifact f ON f.storage_root_id = up.storage_root_id
                           AND f.relative_path   = up.relative_path
                           AND f.checksum        = up.checksum
        JOIN lab.artifact_copy c ON c.artifact_id = f.artifact_id
        JOIN lab.artifact s ON s.artifact_id = c.source_artifact_id
        WHERE up.depth < 10000
    )
    SELECT EXISTS (
        SELECT 1 FROM up
        WHERE up.storage_root_id = v_copy.storage_root_id
          AND up.relative_path   = v_copy.relative_path
          AND up.checksum        = v_copy.checksum)
    INTO v_loop;
    IF v_loop THEN
        RAISE EXCEPTION USING
            MESSAGE = format('artifact %s cannot be a copy of artifact %s: the file of %s is '
                             'already, through its sources, a copy of the file of %s',
                             NEW.artifact_id, NEW.source_artifact_id,
                             NEW.source_artifact_id, NEW.artifact_id);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_artifact_copy_policy
    BEFORE INSERT ON lab.artifact_copy
    FOR EACH ROW EXECUTE FUNCTION lab.fn_artifact_copy_policy();

-- What a row of lab.scan_directory may say, beyond its CHECKs:
--
--   * Its time zone is a name this server knows (pg_timezone_names). Checked
--     when the row is added and when the zone changes, not on every edit, so
--     a zone a later tz database drops does not lock the row.
--   * Among the directories that are not 'off', no two on one storage root
--     are equal or nested: the files under the inner one would be searched,
--     and registered, by two runs under two sets of rules. Paths are compared
--     in lower case, because an SMB share does not distinguish 'Data' from
--     'data', and with starts_with on a '/' boundary -- never LIKE, where the
--     '_' of 'epsych_files' is a wildcard. A directory that is 'off' takes no
--     part, which is how one is replaced. Writers are serialised per storage
--     root, so two concurrent transactions cannot each add one half of an
--     overlap; lab.fn_check_integrity reports one that exists all the same
--     (scan_directory_overlap).
--   * Once the directory has a run, its storage root, path, layout and time
--     zone are frozen: the runs, and the files registered by them, were made
--     under those. To change one, turn the directory 'off' and add another.
--     The key and the created_* columns never change.
--   * mode_changed_at is the database's: the time the row was added, then
--     the time of each change of mode, whatever the client sends with it. An
--     UPDATE that leaves mode alone may not touch it.
--
-- The freeze must hold against a run that starts while the row is being
-- edited, so the edit takes the lock trg_scan_run_policy shares: a change of
-- a frozen column and the first run of the directory happen one after the
-- other, never at once. A client that has inserted its lab.scan_run row
-- therefore reads the directory's row again and has the values its run is
-- recorded under.
--
-- The trigger name sorts after trg_scan_directory_normalize_path, and BEFORE
-- triggers fire in name order, so the comparison sees the normalised path.
CREATE OR REPLACE FUNCTION lab.fn_scan_directory_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_self  integer;
    v_mine  text;
    v_other record;
BEGIN
    IF TG_OP = 'INSERT' THEN
        NEW.mode_changed_at := now();
    ELSE
        v_self := OLD.scan_directory_id;
        IF NEW.mode IS DISTINCT FROM OLD.mode THEN
            NEW.mode_changed_at := now();
        ELSIF NEW.mode_changed_at IS DISTINCT FROM OLD.mode_changed_at THEN
            RAISE EXCEPTION USING
                MESSAGE = format('scan directory %s: mode_changed_at is kept by the database and '
                                 'cannot be set', OLD.scan_directory_id),
                HINT    = 'It changes when mode does.';
        END IF;
        IF NEW.scan_directory_id IS DISTINCT FROM OLD.scan_directory_id
           OR NEW.created_at IS DISTINCT FROM OLD.created_at
           OR NEW.created_by IS DISTINCT FROM OLD.created_by
           OR NEW.created_login IS DISTINCT FROM OLD.created_login THEN
            RAISE EXCEPTION USING
                MESSAGE = format('scan directory %s: scan_directory_id, created_at, created_by and '
                                 'created_login never change', OLD.scan_directory_id);
        END IF;
        IF NEW.storage_root_id IS DISTINCT FROM OLD.storage_root_id
           OR NEW.relative_path IS DISTINCT FROM OLD.relative_path
           OR NEW.layout IS DISTINCT FROM OLD.layout
           OR NEW.time_zone IS DISTINCT FROM OLD.time_zone THEN
            PERFORM lab.fn_require_read_committed();
            PERFORM pg_advisory_xact_lock(hashtextextended(
                concat_ws(':', 'lab.scan_run', OLD.scan_directory_id), 0));
            IF EXISTS (SELECT 1 FROM lab.scan_run r
                       WHERE r.scan_directory_id = OLD.scan_directory_id) THEN
                RAISE EXCEPTION USING
                    MESSAGE = format('scan directory %s has been searched: its storage root, path, '
                                     'layout and time zone can no longer change',
                                     OLD.scan_directory_id),
                    HINT    = 'Turn it off (mode = ''off'') and add another directory.';
            END IF;
        END IF;
    END IF;

    IF NEW.time_zone IS NOT NULL
       AND (TG_OP = 'INSERT' OR NEW.time_zone IS DISTINCT FROM OLD.time_zone)
       AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names z
                       WHERE z.name = NEW.time_zone) THEN
        RAISE EXCEPTION USING
            ERRCODE = 'invalid_parameter_value',
            MESSAGE = format('time zone %s is not a time zone name this server knows',
                             NEW.time_zone),
            HINT    = 'Use a name from pg_timezone_names, spelled as it is there, such as '
                      'America/New_York.';
    END IF;

    IF NEW.mode <> 'off' THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.scan_directory', NEW.storage_root_id), 0));
        v_mine := lower(NEW.relative_path);
        SELECT o.scan_directory_id, o.relative_path INTO v_other
        FROM lab.scan_directory o
        WHERE o.storage_root_id = NEW.storage_root_id
          AND o.mode <> 'off'
          AND o.scan_directory_id IS DISTINCT FROM v_self
          AND (   lower(o.relative_path) = v_mine
               OR starts_with(lower(o.relative_path), v_mine || '/')
               OR starts_with(v_mine, lower(o.relative_path) || '/'))
        ORDER BY o.scan_directory_id
        LIMIT 1;
        IF FOUND THEN
            RAISE EXCEPTION USING
                ERRCODE = 'exclusion_violation',
                MESSAGE = format('directory %s on storage root %s cannot be searched: scan '
                                 'directory %s (%s) is the same directory, contains it or lies '
                                 'inside it',
                                 NEW.relative_path, NEW.storage_root_id,
                                 v_other.scan_directory_id, v_other.relative_path),
                HINT    = 'Among the directories that are not off, no two on one storage root '
                          'may be equal or nested (compared without regard to case). Turn one '
                          'of them off.';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_scan_directory_policy
    BEFORE INSERT OR UPDATE ON lab.scan_directory
    FOR EACH ROW EXECUTE FUNCTION lab.fn_scan_directory_policy();

-- The other half of the freeze in lab.fn_scan_directory_policy: a run takes,
-- shared, the lock an edit of the directory's frozen columns takes
-- exclusively. Shared, so two runs of one directory (a scheduled one and one
-- made by hand) do not wait for each other.
--
-- The schedule (lab.fn_scan_status) reads a directory's latest run by
-- scan_run_id and counts from its started_at, so neither is the client's:
-- the id is drawn here from the sequence whatever was sent (OVERRIDING
-- SYSTEM VALUE could make a run the latest for ever), and started_at is the
-- database's clock. A run whose started_at the client chose could put a
-- directory's next search off by as long as it liked, and silence its
-- overdue alarm; and min_age_min is measured between started_at of runs.
-- The one exception is a role with the privileges of the tables' owner
-- (the schema owner, a superuser), which could drop this trigger anyway:
-- it may load runs of an earlier day.
CREATE OR REPLACE FUNCTION lab.fn_scan_run_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock_shared(hashtextextended(
        concat_ws(':', 'lab.scan_run', NEW.scan_directory_id), 0));
    NEW.scan_run_id := nextval(pg_get_serial_sequence('lab.scan_run', 'scan_run_id'));
    IF NOT pg_has_role(current_user,
                       (SELECT c.relowner FROM pg_class c WHERE c.oid = TG_RELID), 'USAGE') THEN
        NEW.started_at := clock_timestamp();
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_scan_run_policy
    BEFORE INSERT ON lab.scan_run
    FOR EACH ROW EXECUTE FUNCTION lab.fn_scan_run_policy();

-- A run's end is the database's clock too, by the rule of
-- lab.fn_scan_run_policy: after 'failed' the next search is counted from
-- finished_at.
CREATE OR REPLACE FUNCTION lab.fn_scan_run_result_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NOT pg_has_role(current_user,
                       (SELECT c.relowner FROM pg_class c WHERE c.oid = TG_RELID), 'USAGE') THEN
        NEW.finished_at := clock_timestamp();
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_scan_run_result_policy
    BEFORE INSERT ON lab.scan_run_result
    FOR EACH ROW EXECUTE FUNCTION lab.fn_scan_run_result_policy();

-- The scan memory's state is each path's latest row by scan_file_id
-- (lab.scan_file_latest, lab.scan_held), so the id is drawn here from the
-- sequence, whatever the client sent, once the writer holds a lock per
-- directory of the row's run: the memory rows of one directory are written
-- by one transaction at a time, in the order the transactions take it.
-- (The tool searches a directory from one process at a time, under a lock
-- of its own; this one makes the order the database's.)
CREATE OR REPLACE FUNCTION lab.fn_scan_file_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_directory integer;
BEGIN
    SELECT r.scan_directory_id INTO v_directory
    FROM lab.scan_run r WHERE r.scan_run_id = NEW.scan_run_id;
    IF FOUND THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.scan_file', v_directory), 0));
    END IF;
    NEW.scan_file_id := nextval(pg_get_serial_sequence('lab.scan_file', 'scan_file_id'));
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_scan_file_policy
    BEFORE INSERT ON lab.scan_file
    FOR EACH ROW EXECUTE FUNCTION lab.fn_scan_file_policy();

-- What a protocol assignment may say, however it is written
-- (lab.fn_assign_protocol or a raw INSERT). Refused:
--   * a subject or a protocol that does not exist (named in the message,
--     before the foreign key would name only the constraint);
--   * the protocol the subject is on now: an assignment that repeats the
--     current one says nothing new, and one meant to correct its date or
--     note would leave two rows that both claim to be the start. Withdraw
--     it and assign again;
--   * an assigned_on earlier than that of the subject's current assignment.
--     The current protocol is the latest row, so an older assignment entered
--     after a newer one would silently become the animal's protocol now.
--     When either date is not recorded the order cannot be told, and the
--     row entered last is taken as the latest, as for every log here.
-- Not refused, because the record is a fact the database must be able to
-- hold: an animal that is endpointed, a protocol that has expired or is not
-- approved yet, more animals than the protocol's approved number. The last
-- two are what lab.fn_check_integrity reports (subject_protocol_expired,
-- protocol_limit_exceeded).
--
-- One writer at a time per subject (an advisory lock held to the end of the
-- transaction, which lab.fn_protocol_assignment_withdrawal_policy takes
-- too), so the current assignment read here is the one the row follows.
-- assignment_id is drawn once the lock is held, and assigned_at set to the
-- database's clock, whatever the client sent: lab.protocol_assignment_current
-- takes the latest row by id (see trg_tag_assignment_policy).
CREATE OR REPLACE FUNCTION lab.fn_protocol_assignment_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_current_id   bigint;
    v_current_code text;
    v_current_on   date;
BEGIN
    IF NEW.subject_id IS NOT NULL THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.protocol_assignment', NEW.subject_id), 0));
    END IF;
    NEW.assignment_id := nextval(pg_get_serial_sequence('lab.protocol_assignment',
                                                        'assignment_id'));
    NEW.assigned_at := now();
    IF NEW.subject_id IS NULL OR NEW.protocol_code IS NULL THEN
        RETURN NEW;     -- the NOT NULL constraints report it
    END IF;

    IF NOT EXISTS (SELECT 1 FROM lab.subject s WHERE s.subject_id = NEW.subject_id) THEN
        RAISE EXCEPTION 'subject % does not exist', NEW.subject_id;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM lab.protocol p WHERE p.code = NEW.protocol_code) THEN
        RAISE EXCEPTION USING
            MESSAGE = format('protocol %s is not registered', NEW.protocol_code),
            HINT    = 'Add it to lab.protocol first. A protocol code is matched exactly, '
                      'case and spaces included.';
    END IF;

    SELECT c.assignment_id, c.protocol_code, c.assigned_on
      INTO v_current_id, v_current_code, v_current_on
    FROM lab.protocol_assignment_current c
    WHERE c.subject_id = NEW.subject_id;
    IF v_current_id IS NULL THEN
        RETURN NEW;
    END IF;
    IF v_current_code = NEW.protocol_code THEN
        RAISE EXCEPTION USING
            MESSAGE = format('subject %s is already on protocol %s (assignment %s)',
                             NEW.subject_id, NEW.protocol_code, v_current_id),
            HINT    = 'To correct that assignment (its date or its note), withdraw it with '
                      'lab.fn_withdraw_protocol_assignment and assign again.';
    END IF;
    IF NEW.assigned_on < v_current_on THEN
        RAISE EXCEPTION USING
            MESSAGE = format('subject %s has been on protocol %s since %s (assignment %s); an '
                             'assignment to %s on %s, which is earlier, would become its '
                             'protocol now', NEW.subject_id, v_current_code, v_current_on,
                             v_current_id, NEW.protocol_code, NEW.assigned_on),
            HINT    = 'A subject''s protocol now is the assignment entered last. Enter them in '
                      'the order they happened: withdraw the later one, assign the earlier '
                      'one, then assign the later one again.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_protocol_assignment_policy
    BEFORE INSERT ON lab.protocol_assignment
    FOR EACH ROW EXECUTE FUNCTION lab.fn_protocol_assignment_policy();

-- A withdrawal names an assignment that exists and has not been withdrawn
-- (uq_protocol_assignment_withdrawal is the declarative half). It takes the
-- lock of the assignment's subject that trg_protocol_assignment_policy
-- takes, so a withdrawal and an assignment of one subject happen one after
-- the other: a withdrawal that makes an earlier assignment current again,
-- and an assignment that is refused as that one's repeat, are decided on
-- the same rows. withdrawal_id and withdrawn_at are the database's.
CREATE OR REPLACE FUNCTION lab.fn_protocol_assignment_withdrawal_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_subject text;
BEGIN
    SELECT a.subject_id INTO v_subject
    FROM lab.protocol_assignment a WHERE a.assignment_id = NEW.assignment_id;
    IF v_subject IS NOT NULL THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.protocol_assignment', v_subject), 0));
    END IF;
    NEW.withdrawal_id := nextval(pg_get_serial_sequence('lab.protocol_assignment_withdrawal',
                                                        'withdrawal_id'));
    NEW.withdrawn_at := now();
    IF NEW.assignment_id IS NULL THEN
        RETURN NEW;     -- the NOT NULL constraint reports it
    END IF;
    IF v_subject IS NULL THEN
        RAISE EXCEPTION 'protocol assignment % does not exist', NEW.assignment_id;
    END IF;
    IF EXISTS (SELECT 1 FROM lab.protocol_assignment_withdrawal w
               WHERE w.assignment_id = NEW.assignment_id) THEN
        RAISE EXCEPTION USING
            MESSAGE = format('protocol assignment %s is already withdrawn', NEW.assignment_id),
            HINT    = 'A withdrawal is permanent. To put the subject back on the protocol, '
                      'assign it again.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_protocol_assignment_withdrawal_policy
    BEFORE INSERT ON lab.protocol_assignment_withdrawal
    FOR EACH ROW EXECUTE FUNCTION lab.fn_protocol_assignment_withdrawal_policy();

-- ---------------------------------------------------------------------------
-- Where the colony is entered (the transition from the master log)
-- ---------------------------------------------------------------------------
-- While lab.colony_entry says 'master_log', the facts the lab's master log
-- holds are entered there and nowhere else, and this refuses them here:
--     colony records are entered in the master log until cut-over: <p_what>
-- (SQLSTATE CLB11; clients rely on that beginning). Without it a member could
-- give an animal the subject id the Sheet gives another one, and the sync
-- could only report the entry afterwards. Two writers are let through: the
-- sync's login, a member of the group role lab_log_sync by session_user (which
-- SET ROLE does not change), and a role with the privileges of the table's
-- owner, by current_user as in lab.fn_scan_run_policy; the cascade of
-- lab.fn_rename_subject runs as the owner. lab_log_sync is made by grants.sql,
-- so it is looked up and never named to a function that would fail without it:
-- where there is no such role, nobody is in it.
--
-- What is held, each by a trigger on its table (trg_*_colony_entry), so that a
-- function, a client and a plain statement are held alike -- what the sync
-- writes, and nothing else:
--   * lab.breeder_pair, lab.litter, lab.protocol: a new row, any change;
--   * lab.protocol_assignment, lab.protocol_assignment_withdrawal: a new row;
--   * lab.subject: a new row; a change of project_id, sex, date_of_birth or
--     notes (the other columns are not in the Sheet);
--   * events of type birth and endpoint: a new one, a correction, a
--     retraction, and their detail rows;
--   * the variables marking, lab member, slide box and housed with which
--     non-littermates of a subject and data log number of a project: set or
--     cleared (tools/master_log/log.py; tests/check_master_log_sync.py holds
--     the two lists to each other).
-- An UPDATE that changes none of these values is not refused. Not held: the
-- approved numbers (lab.protocol_species_limit), projects, people and probes,
-- every other event type and variable, and everything about sessions, files,
-- tags and forms.
--
-- The switch is read under its lock (key 'lab.colony_entry'), shared here and
-- exclusive in a change of it (trg_colony_entry_policy), held to the end of
-- the transaction: a change waits for the colony writes that are not
-- committed, and a write that waited for a change is decided on its new value.
-- Order: the triggers' names sort before those of their tables' other rules,
-- so a plain statement takes this lock before any other advisory lock. A
-- function that takes a lock of its own first (lab.fn_supersede_event the
-- event's, lab.fn_set_variable the variable's) asks for this one after it. That
-- cannot end in a deadlock: writers share the lock, and a change of the switch
-- takes nothing after it, so a circle could only run through a change that is
-- still waiting, which PostgreSQL lets the writer pass (after
-- deadlock_timeout). It is why the switch is changed in a transaction of its
-- own.
CREATE OR REPLACE FUNCTION lab.fn_require_colony_entry(p_what text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock_shared(hashtextextended('lab.colony_entry', 0));
    -- Only 'database' lets everyone through: were the row ever missing, the
    -- answer is the refusal.
    IF EXISTS (SELECT 1 FROM lab.colony_entry c WHERE c.entered_in = 'database')
       OR pg_has_role(current_user, (SELECT c.relowner FROM pg_class c
                                     WHERE c.oid = 'lab.colony_entry'::regclass), 'USAGE')
       OR EXISTS (SELECT 1 FROM pg_roles r
                  WHERE r.rolname = 'lab_log_sync'
                    AND pg_has_role(session_user, r.oid, 'USAGE')) THEN
        RETURN;
    END IF;
    RAISE EXCEPTION USING
        ERRCODE = 'CLB11',
        MESSAGE = format('colony records are entered in the master log until cut-over: %s', p_what),
        HINT    = 'Enter it in the master log; the scheduled copy brings it into the database. '
                  'If that is wrong, ask the database administrator (lab.colony_entry, '
                  'design_docs/master-log-sync.md).';
END;
$$;

CREATE OR REPLACE FUNCTION lab.fn_colony_entry_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_what text;                 -- what is refused, NULL when nothing is held
    v_done text := CASE TG_OP WHEN 'INSERT' THEN 'added' ELSE 'changed' END;
    v_type text;
    v_id   text;
BEGIN
    IF TG_OP = 'UPDATE' AND to_jsonb(NEW) = to_jsonb(OLD) THEN
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME = 'breeder_pair' THEN
        v_what := format('breeder pair %s was not %s', NEW.pair_code, v_done);
    ELSIF TG_TABLE_NAME = 'litter' THEN
        v_what := format('litter %s was not %s', NEW.litter_id, v_done);
    ELSIF TG_TABLE_NAME = 'protocol' THEN
        v_what := format('protocol %s was not %s', NEW.code, v_done);
    ELSIF TG_TABLE_NAME = 'protocol_assignment' THEN
        v_what := format('subject %s was not put on protocol %s', NEW.subject_id,
                         NEW.protocol_code);
    ELSIF TG_TABLE_NAME = 'protocol_assignment_withdrawal' THEN
        v_what := format('protocol assignment %s was not withdrawn', NEW.assignment_id);
    ELSIF TG_TABLE_NAME = 'subject' THEN
        IF TG_OP = 'INSERT' THEN
            v_what := format('subject %s was not added', NEW.subject_id);
        ELSE
            SELECT format('%s of subject %s was not changed', string_agg(c.name, ', '),
                          OLD.subject_id) INTO v_what
            FROM (VALUES
                ('project_id',    NEW.project_id    IS DISTINCT FROM OLD.project_id),
                ('sex',           NEW.sex           IS DISTINCT FROM OLD.sex),
                ('date_of_birth', NEW.date_of_birth IS DISTINCT FROM OLD.date_of_birth),
                ('notes',         NEW.notes         IS DISTINCT FROM OLD.notes)) AS c(name, differs)
            WHERE c.differs
            HAVING count(*) > 0;
        END IF;
    ELSIF TG_TABLE_NAME = 'event' THEN
        IF NEW.event_type IN ('birth', 'endpoint') THEN
            v_what := format('the %s of subject %s was not %s', NEW.event_type,
                             coalesce(NEW.subject_id, '(not named)'),
                             CASE WHEN NEW.supersedes IS NULL THEN 'added' ELSE 'corrected' END);
        END IF;
    ELSIF TG_TABLE_NAME IN ('birth_event', 'endpoint_event') THEN
        v_what := format('the details of %s event %s were not added', NEW.event_type,
                         NEW.event_id);
    ELSIF TG_TABLE_NAME = 'retraction' THEN
        SELECT e.event_type, e.subject_id INTO v_type, v_id
        FROM lab.event e WHERE e.event_id = NEW.event_id;
        IF v_type IN ('birth', 'endpoint') THEN
            v_what := format('the %s of subject %s was not withdrawn', v_type, v_id);
        END IF;
    ELSIF TG_TABLE_NAME = 'variable_value' THEN
        v_id := lab.fn_canonical_variable(NEW.variable);
        IF (NEW.entity_kind = 'subject'
            AND v_id IN ('marking', 'lab member', 'slide box',
                         'housed with which non-littermates'))
           OR (NEW.entity_kind = 'project' AND v_id = 'data log number') THEN
            v_what := format('%s of %s %s was not %s', v_id, NEW.entity_kind,
                             coalesce(NEW.subject_id, NEW.project_id::text),
                             CASE NEW.op WHEN 'unset' THEN 'cleared' ELSE 'set' END);
        END IF;
    ELSE
        RAISE EXCEPTION 'lab.fn_colony_entry_guard is not defined for table %.%',
            TG_TABLE_SCHEMA, TG_TABLE_NAME;
    END IF;
    IF v_what IS NOT NULL THEN
        PERFORM lab.fn_require_colony_entry(v_what);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_breeder_pair_colony_entry
    BEFORE INSERT OR UPDATE ON lab.breeder_pair
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_litter_colony_entry
    BEFORE INSERT OR UPDATE ON lab.litter
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_protocol_colony_entry
    BEFORE INSERT OR UPDATE ON lab.protocol
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_protocol_assignment_colony_entry
    BEFORE INSERT ON lab.protocol_assignment
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_protocol_assignment_withdrawal_colony_entry
    BEFORE INSERT ON lab.protocol_assignment_withdrawal
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_subject_colony_entry
    BEFORE INSERT OR UPDATE OF project_id, sex, date_of_birth, notes ON lab.subject
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_event_colony_entry
    BEFORE INSERT ON lab.event
    FOR EACH ROW WHEN (NEW.event_type IN ('birth', 'endpoint'))
    EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_birth_event_colony_entry
    BEFORE INSERT ON lab.birth_event
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_endpoint_event_colony_entry
    BEFORE INSERT ON lab.endpoint_event
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_retraction_colony_entry
    BEFORE INSERT ON lab.retraction
    FOR EACH ROW WHEN (NEW.event_id IS NOT NULL)
    EXECUTE FUNCTION lab.fn_colony_entry_guard();

CREATE TRIGGER trg_variable_value_colony_entry
    BEFORE INSERT ON lab.variable_value
    FOR EACH ROW WHEN (NEW.entity_kind IN ('subject', 'project'))
    EXECUTE FUNCTION lab.fn_colony_entry_guard();

-- The switch itself: its one row is changed, never removed, and a change waits
-- for the colony writes in progress and holds up those that come after it (the
-- lock of lab.fn_require_colony_entry, exclusive). A running sync holds that
-- lock too, from before it reads the switch to its end.
CREATE OR REPLACE FUNCTION lab.fn_colony_entry_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP <> 'UPDATE' THEN
        RAISE EXCEPTION USING
            MESSAGE = format('%s on lab.colony_entry is not allowed: its one row says where the '
                             'colony is entered.', TG_OP),
            HINT    = 'Change it: UPDATE lab.colony_entry SET entered_in = ''database'' '
                      '(or ''master_log'').';
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended('lab.colony_entry', 0));
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_colony_entry_policy
    BEFORE UPDATE OR DELETE ON lab.colony_entry
    FOR EACH ROW EXECUTE FUNCTION lab.fn_colony_entry_policy();

CREATE TRIGGER trg_colony_entry_no_truncate
    BEFORE TRUNCATE ON lab.colony_entry
    FOR EACH STATEMENT EXECUTE FUNCTION lab.fn_colony_entry_policy();

-- ---------------------------------------------------------------------------
-- Locked projects
-- ---------------------------------------------------------------------------
-- The projects an event, artifact, subject, session or project belongs to,
-- without NULLs (empty when it belongs to none, or does not exist):
--   * a project: itself;
--   * a subject: its own project (lab.subject.project_id);
--   * a session: its subject's;
--   * an event: its subject's, and for a form entry also the project of its
--     subject form, which may be another one;
--   * an artifact: its subject's, and those of the event that produced it.
-- An analysis run about no subject, and its files that name none, belong to no
-- project. The dashboard's project page shows a project by the same rule.
CREATE OR REPLACE FUNCTION lab.fn_entity_projects(p_kind text, p_id text) RETURNS uuid[]
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_out uuid[];
BEGIN
    IF p_kind = 'project' THEN
        SELECT array_agg(p.project_id) INTO v_out
        FROM lab.project p WHERE p.project_id = p_id::uuid;
    ELSIF p_kind = 'subject' THEN
        SELECT array_agg(s.project_id) INTO v_out
        FROM lab.subject s WHERE s.subject_id = p_id;
    ELSIF p_kind = 'session' THEN
        SELECT array_agg(s.project_id) INTO v_out
        FROM lab.session x JOIN lab.subject s ON s.subject_id = x.subject_id
        WHERE x.session_id = p_id::uuid;
    ELSIF p_kind = 'event' THEN
        SELECT array_agg(DISTINCT x.project_id) INTO v_out
        FROM (SELECT s.project_id
              FROM lab.event e JOIN lab.subject s ON s.subject_id = e.subject_id
              WHERE e.event_id = p_id::uuid
              UNION ALL
              SELECT sf.project_id
              FROM lab.observation_event o
              JOIN lab.subject_form sf ON sf.subject_form_id = o.subject_form_id
              WHERE o.event_id = p_id::uuid) x;
    ELSIF p_kind = 'artifact' THEN
        SELECT array_agg(DISTINCT x.project_id) INTO v_out
        FROM lab.artifact a
        CROSS JOIN LATERAL (
            SELECT unnest(lab.fn_entity_projects('subject', a.subject_id)
                       || lab.fn_entity_projects('event', a.produced_by_event_id::text))) x(project_id)
        WHERE a.artifact_id = p_id::uuid;
    ELSE
        RAISE EXCEPTION 'entity kind must be event, artifact, subject, session or project, got %',
            p_kind;
    END IF;
    RETURN coalesce(v_out, '{}');
END;
$$;

-- While a project is locked (lab.project_locked) no write changes anything in
-- it, whoever makes it and with whatever client:
--     the project is locked, nothing in it can be changed: <project name>
-- (SQLSTATE CLB13; clients may rely on that beginning). A plain UPDATE, a
-- function, a cascade and the owner are held alike, each by a trigger on its
-- table (trg_*_project_lock). Held, for a row that belongs to a locked project
-- by lab.fn_entity_projects:
--   * lab.project: any change; lab.project_member, lab.project_artifact,
--     lab.project_badge, lab.subject, lab.session, lab.subject_form: a new row,
--     any change, a removal. A subject or session is held by the project it
--     leaves and by the one it comes into;
--   * a new event with its detail row, input edges and files; a correction or
--     a retraction of one; a file's disposition or copy record;
--   * a tag or variable set or cleared on any of these;
--   * a protocol assignment of its subjects, and a withdrawal of one.
-- Not held, because none of it changes the project: a check of a file
-- (lab.artifact_verification and its repeats -- what is locked must still be
-- found damaged), the memory of the NAS search (lab.scan_file), a file of the
-- project used as the input of another project's event, and what belongs to no
-- project (people, breeder pairs, litters, protocols, form templates, the
-- vocabularies). An UPDATE that changes nothing is not refused, nor is a record
-- sent again that is in the database already, since neither writes a row. A
-- rename of a subject of another project is refused when it has a form in the
-- locked one (the subject form's row would change), and followed where a birth
-- in the locked one names it as dam or sire.
--
-- The state is read under one lock per project (key 'lab.project_lock:<id>'),
-- shared here and exclusive in lab.fn_project_lock_policy, held to the end of
-- the transaction: a lock waits for the writes to the project that are not
-- committed, and a write that waited for a lock is refused. A subject that
-- changes project takes the locks of both, exclusive, and every other write
-- looks up the projects again once it has their locks, so no write meant for the
-- project a subject has left lands in a locked one. Locks are asked for in the
-- order of the ids; a lock or an unlock takes nothing after its own, so, as for
-- lab.fn_require_colony_entry, writers that hold other locks cannot form a
-- circle through one.
--
-- lab.event and lab.artifact are judged after trg_*_fill_subject, and
-- lab.subject_form after trg_subject_form_defaults, which the triggers' names
-- put first.
CREATE OR REPLACE FUNCTION lab.fn_project_lock_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_rows jsonb[] := '{}';      -- the row as it was and as it would be
    v_row  jsonb;
    v_move boolean := false;     -- a subject changes project
    v_held uuid[] := '{}';       -- the projects whose lock this call has asked for
    v_now  uuid[];
    v_id   uuid;
    v_who  text;
    v_lock record;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        v_rows := v_rows || to_jsonb(OLD);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        v_rows := v_rows || to_jsonb(NEW);
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF v_rows[1] = v_rows[2] THEN
            RETURN NEW;
        END IF;
        v_move := TG_TABLE_NAME = 'subject'
                  AND v_rows[1] ->> 'project_id' IS DISTINCT FROM v_rows[2] ->> 'project_id';
    END IF;

    PERFORM lab.fn_require_read_committed();
    LOOP
        v_now := '{}';
        FOREACH v_row IN ARRAY v_rows LOOP
            IF TG_TABLE_NAME IN ('project', 'project_member', 'project_artifact',
                                 'project_badge', 'subject') THEN
                v_now := v_now || (v_row ->> 'project_id')::uuid;
            ELSIF TG_TABLE_NAME = 'subject_form' THEN
                v_now := v_now || (v_row ->> 'project_id')::uuid
                      || lab.fn_entity_projects('subject', v_row ->> 'subject_id');
            ELSIF TG_TABLE_NAME IN ('session', 'protocol_assignment') THEN
                v_now := v_now || lab.fn_entity_projects('subject', v_row ->> 'subject_id');
            ELSIF TG_TABLE_NAME = 'protocol_assignment_withdrawal' THEN
                v_now := v_now || ARRAY(
                    SELECT unnest(lab.fn_entity_projects('subject', a.subject_id))
                    FROM lab.protocol_assignment a
                    WHERE a.assignment_id = (v_row ->> 'assignment_id')::bigint);
            ELSIF TG_TABLE_NAME = 'event' THEN
                v_now := v_now || lab.fn_entity_projects('subject', v_row ->> 'subject_id')
                      || lab.fn_entity_projects('event', v_row ->> 'supersedes');
            ELSIF TG_TABLE_NAME = 'observation_event' THEN
                v_now := v_now || lab.fn_entity_projects('event', v_row ->> 'event_id')
                      || ARRAY(SELECT sf.project_id FROM lab.subject_form sf
                               WHERE sf.subject_form_id = (v_row ->> 'subject_form_id')::uuid);
            ELSIF TG_TABLE_NAME = 'artifact' THEN
                v_now := v_now || lab.fn_entity_projects('subject', v_row ->> 'subject_id')
                      || lab.fn_entity_projects('event', v_row ->> 'produced_by_event_id')
                      || lab.fn_entity_projects('artifact', v_row ->> 'supersedes');
            ELSIF TG_TABLE_NAME IN ('tag_assignment', 'variable_value', 'retraction') THEN
                IF v_row ->> 'entity_kind' IN ('event', 'artifact', 'subject', 'session',
                                               'project') THEN    -- else its CHECK reports it
                    v_now := v_now || lab.fn_entity_projects(v_row ->> 'entity_kind',
                                 v_row ->> ((v_row ->> 'entity_kind') || '_id'));
                END IF;
            ELSIF TG_TABLE_NAME IN ('artifact_disposition', 'artifact_copy') THEN
                v_now := v_now || lab.fn_entity_projects('artifact', v_row ->> 'artifact_id');
            ELSIF TG_TABLE_NAME = 'event_input' OR TG_TABLE_NAME LIKE '%\_event' THEN
                v_now := v_now || lab.fn_entity_projects('event', v_row ->> 'event_id');
            ELSE
                RAISE EXCEPTION 'lab.fn_project_lock_guard is not defined for table %.%',
                    TG_TABLE_SCHEMA, TG_TABLE_NAME;
            END IF;
        END LOOP;
        v_now := ARRAY(SELECT DISTINCT x FROM unnest(v_now) x
                       WHERE x IS NOT NULL AND x <> ALL (v_held) ORDER BY 1);
        EXIT WHEN v_now = '{}';
        FOREACH v_id IN ARRAY v_now LOOP
            IF v_move THEN
                PERFORM pg_advisory_xact_lock(hashtextextended(
                    concat_ws(':', 'lab.project_lock', v_id), 0));
            ELSE
                PERFORM pg_advisory_xact_lock_shared(hashtextextended(
                    concat_ws(':', 'lab.project_lock', v_id), 0));
            END IF;
        END LOOP;
        v_held := v_held || v_now;
    END LOOP;

    SELECT p.name, l.note, l.locked_at, coalesce(per.full_name, l.locked_login) AS who INTO v_lock
    FROM lab.project_locked l
    JOIN lab.project p ON p.project_id = l.project_id
    LEFT JOIN lab.person per ON per.person_id = l.locked_by
    WHERE l.project_id = ANY (v_held)
    ORDER BY p.name LIMIT 1;
    IF FOUND THEN
        v_who := coalesce(v_lock.who, 'an unknown login');
        RAISE EXCEPTION USING
            ERRCODE = 'CLB13',
            MESSAGE = format('the project is locked, nothing in it can be changed: %s',
                             v_lock.name),
            DETAIL  = format('Locked by %s on %s%s', v_who,
                             to_char(v_lock.locked_at AT TIME ZONE 'America/New_York',
                                     'YYYY-MM-DD'), coalesce(': ' || v_lock.note, '.')),
            HINT    = 'Remove the lock first (lab.fn_unlock_project, or Projects on the forms '
                      'page), if the project is meant to change.';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT * FROM (VALUES
        ('project',                        'UPDATE OR DELETE'),
        ('project_member',                 'INSERT OR UPDATE OR DELETE'),
        ('project_artifact',               'INSERT OR UPDATE OR DELETE'),
        ('project_badge',                  'INSERT OR UPDATE OR DELETE'),
        ('subject',                        'INSERT OR UPDATE OR DELETE'),
        ('session',                        'INSERT OR UPDATE OR DELETE'),
        ('subject_form',                   'INSERT OR UPDATE OR DELETE'),
        -- append-only: only an INSERT can pass trg_immutable_*
        ('event',                          'INSERT'),
        ('birth_event',                    'INSERT'),
        ('surgery_event',                  'INSERT'),
        ('recording_event',                'INSERT'),
        ('behavior_event',                 'INSERT'),
        ('husbandry_event',                'INSERT'),
        ('endpoint_event',                 'INSERT'),
        ('histology_event',                'INSERT'),
        ('analysis_event',                 'INSERT'),
        ('observation_event',              'INSERT'),
        ('event_input',                    'INSERT'),
        ('artifact',                       'INSERT'),
        ('artifact_disposition',           'INSERT'),
        ('artifact_copy',                  'INSERT'),
        ('retraction',                     'INSERT'),
        ('tag_assignment',                 'INSERT'),
        ('variable_value',                 'INSERT'),
        ('protocol_assignment',            'INSERT'),
        ('protocol_assignment_withdrawal', 'INSERT')
    ) AS v(tbl, ops) LOOP
        EXECUTE format(
          'CREATE TRIGGER trg_%1$s_project_lock
             BEFORE %2$s ON lab.%1$s
             FOR EACH ROW EXECUTE FUNCTION lab.fn_project_lock_guard();', r.tbl, r.ops);
    END LOOP;
END;
$$;

-- A project is locked when it is not, and unlocked when it is: a second lock
-- would hide who locked it first and why. The project's lock, exclusive (see
-- lab.fn_project_lock_guard), so a lock follows every write to the project made
-- before it; lock_id is drawn and set_at set once it is held, whatever the
-- client sent, since lab.project_locked takes the latest row by id.
CREATE OR REPLACE FUNCTION lab.fn_project_lock_policy() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_name   text;
    v_locked boolean;
BEGIN
    IF NEW.project_id IS NOT NULL THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.project_lock', NEW.project_id), 0));
    END IF;
    NEW.lock_id := nextval(pg_get_serial_sequence('lab.project_lock', 'lock_id'));
    NEW.set_at := clock_timestamp();
    IF btrim(NEW.note) = '' THEN
        NEW.note := NULL;
    END IF;
    IF NEW.project_id IS NULL OR NEW.op IS NULL THEN
        RETURN NEW;     -- the NOT NULL constraints report it
    END IF;
    SELECT p.name INTO v_name FROM lab.project p WHERE p.project_id = NEW.project_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'project % does not exist', NEW.project_id;
    END IF;
    v_locked := EXISTS (SELECT 1 FROM lab.project_locked l WHERE l.project_id = NEW.project_id);
    IF NEW.op = 'lock' AND v_locked THEN
        RAISE EXCEPTION 'project % is locked already', v_name;
    ELSIF NEW.op = 'unlock' AND NOT v_locked THEN
        RAISE EXCEPTION 'project % is not locked', v_name;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_project_lock_policy
    BEFORE INSERT ON lab.project_lock
    FOR EACH ROW EXECUTE FUNCTION lab.fn_project_lock_policy();

-- Edit history for the mutable tables (see lab.row_history). SECURITY DEFINER
-- so that clients need no INSERT privilege on row_history and cannot write
-- forged history rows; the trigger arguments name the table's primary-key
-- columns. PostgreSQL checks EXECUTE on a trigger function only when a
-- trigger is created, never when it fires, so the function is also revoked
-- from PUBLIC (below) and refuses a table outside schema lab, where no member
-- may create one. Without that, a member could attach it to a table of their
-- own (a temporary table named subject, say) and append rows to row_history
-- describing changes that never happened.
CREATE OR REPLACE FUNCTION lab.fn_log_row_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_key jsonb := '{}'::jsonb;
    i     integer;
BEGIN
    IF TG_TABLE_SCHEMA <> 'lab' THEN
        RAISE EXCEPTION 'lab.fn_log_row_change records changes to tables of schema lab only, not %.%',
            TG_TABLE_SCHEMA, TG_TABLE_NAME;
    END IF;
    IF TG_OP = 'UPDATE' AND to_jsonb(OLD) = to_jsonb(NEW) THEN
        RETURN NULL;    -- nothing changed, nothing to record
    END IF;
    FOR i IN 0 .. TG_NARGS - 1 LOOP
        v_key := v_key || jsonb_build_object(TG_ARGV[i], to_jsonb(OLD) -> TG_ARGV[i]);
    END LOOP;
    INSERT INTO lab.row_history (table_name, operation, row_key, old_row, new_row)
    VALUES (TG_TABLE_NAME, TG_OP, v_key, to_jsonb(OLD),
            CASE WHEN TG_OP = 'UPDATE' THEN to_jsonb(NEW) END);
    RETURN NULL;        -- AFTER trigger: the return value is ignored
END;
$$;
REVOKE ALL ON FUNCTION lab.fn_log_row_change() FROM PUBLIC;

DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT * FROM (VALUES
        ('person',             '''person_id'''),
        ('storage_root',       '''root_id'''),
        ('species',            '''code'''),
        ('probe',              '''probe_id'''),
        ('virus',              '''virus_id'''),
        ('rig',                '''rig_id'''),
        ('pipeline',           '''pipeline_id'''),
        ('event_type',         '''code'''),
        ('artifact_role',      '''code'''),
        ('acquisition_system', '''code'''),
        ('project',            '''project_id'''),
        ('project_member',     '''project_id'', ''person_id'''),
        ('project_artifact',   '''project_artifact_id'''),
        ('project_badge',      '''project_id'''),
        ('subject',            '''subject_id'''),
        ('session',            '''session_id'''),
        ('tag_namespace',      '''namespace'''),
        ('tag',                '''tag'''),
        ('variable',           '''name'''),
        ('form',               '''name'''),
        ('subject_form',       '''subject_form_id'''),
        ('scan_layout',        '''code'''),
        ('scan_directory',     '''scan_directory_id'''),
        ('breeder_pair',       '''pair_code'''),
        ('litter',             '''litter_id'''),
        ('protocol',           '''code'''),
        ('protocol_species_limit', '''protocol_code'', ''species_code'''),
        ('colony_entry',       '''only_row''')
    ) AS v(tbl, pk_args) LOOP
        EXECUTE format(
          'DROP TRIGGER IF EXISTS trg_history_%1$s ON lab.%1$s;', r.tbl);
        EXECUTE format(
          'CREATE TRIGGER trg_history_%1$s
             AFTER UPDATE OR DELETE ON lab.%1$s
             FOR EACH ROW EXECUTE FUNCTION lab.fn_log_row_change(%2$s);',
          r.tbl, r.pk_args);
    END LOOP;
END;
$$;

-- ---------------------------------------------------------------------------
-- Identity maintenance
-- ---------------------------------------------------------------------------
-- `subject_id` is a human-typed natural key, and humans mistype it. Because it
-- is the natural key, correcting a typo means updating every FK that points at
-- it -- but those FKs land in append-only tables, so without an explicit path
-- a single mistyped animal ID is *permanently uncorrectable*: you can neither
-- update the referencing rows nor delete them, and creating the correctly-named
-- subject strands that animal's history under the wrong ID forever.
--
-- The FKs to lab.subject(subject_id) therefore declare ON UPDATE CASCADE, and
-- lab.fn_rename_subject performs the rename behind transaction-local flags
-- that fn_forbid_mutation honours for exactly this relabelling and nothing
-- else. Every rename is recorded in lab.maintenance_log.
--
-- SECURITY DEFINER, so that EXECUTE on it is the whole permission to rename:
-- it updates lab.subject's key and writes lab.maintenance_log with its
-- owner's privileges, and the role that runs it needs neither UPDATE on
-- subject_id (with which it could rename by a plain UPDATE under hand-set
-- flags, leaving no maintenance_log row) nor INSERT on maintenance_log (with
-- which it could forge entries). Inside, current_user is the owner, so the
-- log names session_user, the login that asked. The search_path is pinned
-- like every trigger function's, and every lab object is schema-qualified.
CREATE OR REPLACE FUNCTION lab.fn_rename_subject(p_old text, p_new text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_other text;
BEGIN
    IF p_old IS NULL OR p_new IS NULL OR btrim(p_new) = '' THEN
        RAISE EXCEPTION 'both the old and the new subject id are required';
    END IF;
    IF p_new <> btrim(p_new) THEN
        RAISE EXCEPTION 'new subject id % has leading/trailing whitespace', p_new;
    END IF;
    IF p_new ~ '[^\x20-\x7e]' THEN
        RAISE EXCEPTION 'new subject id % has a character outside printable ASCII (space to ~)',
            to_json(p_new);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = p_old) THEN
        RAISE EXCEPTION 'subject % does not exist', p_old;
    END IF;
    IF EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = p_new) THEN
        RAISE EXCEPTION
          'subject % already exists; merging two subjects is not a rename', p_new;
    END IF;
    -- Another subject's id in another spelling (uq_subject_id_key). The
    -- subject's own is no obstacle: a rename may change nothing but the case
    -- or the leading zeros.
    SELECT s.subject_id INTO v_other FROM lab.subject s
    WHERE lab.fn_subject_id_key(s.subject_id) = lab.fn_subject_id_key(p_new)
      AND s.subject_id <> p_old;
    IF v_other IS NOT NULL THEN
        RAISE EXCEPTION
          'subject % already exists, and % differs from it only in upper and lower case '
          'or leading zeros; '
          'merging two subjects is not a rename', v_other, p_new;
    END IF;

    -- is_local => true: scoped to this transaction, reset automatically.
    -- fn_forbid_mutation checks every cascaded row change against the
    -- from/to pair, so the flag cannot be used to change anything else.
    PERFORM set_config('lab.maintenance', 'subject_rename', true);
    PERFORM set_config('lab.rename_from', p_old, true);
    PERFORM set_config('lab.rename_to', p_new, true);
    UPDATE lab.subject SET subject_id = p_new WHERE subject_id = p_old;
    PERFORM set_config('lab.maintenance', '', true);
    PERFORM set_config('lab.rename_from', '', true);
    PERFORM set_config('lab.rename_to', '', true);

    INSERT INTO lab.maintenance_log (performed_by, operation, details)
    VALUES (session_user, 'subject_rename',
            jsonb_build_object('from', p_old, 'to', p_new));
END;
$$;

-- Admin-only: this is the one function that can write to an append-only
-- table, and it runs as its owner, so EXECUTE on it is never PUBLIC's.
REVOKE ALL ON FUNCTION lab.fn_rename_subject(text, text) FROM PUBLIC;

-- ---------------------------------------------------------------------------
-- Project badges
-- ---------------------------------------------------------------------------
-- The drawing rules, generator_version 1: the SVG text of badge design
-- p_design_no for the project p_project_id. A 100 x 100 circle of radius 46
-- with a dark outline, in a five-colour palette (muted teal, terracotta
-- coral, warm ochre, deep slate navy, warm cream), with three layers on it,
-- each outlined in #232B35 and clipped to the circle:
--   * the background and the colours of the three layers: four different
--     colours of the five (5 * 4 * 3 * 2 = 120 orders);
--   * the backdrop: a half-disc, a quadrant wedge, an offset circle or a
--     thick band, turned by a multiple of 45 degrees;
--   * the emblem in the middle: a triangle, a square on its corner, a
--     hexagon, a disc, a split disc (half of it in the background colour) or
--     a lens, turned by 0, 30, 60 or 90 degrees;
--   * the centre: a dot, a ring around a dark dot, or nothing.
-- design_no holds the nine choices in this mixed radix, first to last:
-- background (5), backdrop colour (4), emblem colour (3), centre colour (2),
-- the colours as the position in the palette of those not taken yet;
-- backdrop (4), its turn (8), emblem (6), its turn (4), centre (3).
-- The text is that of the generator the lab chose, with the project id as
-- its seed text: the clip path's id is 'clip-' and the first ten hex digits
-- of MD5 of the id as text, and the polygons' points are its rounded
-- coordinates written as constants, so the text is the same on every server.
-- The picture has an id (the clip path's) and no script, style or text.
CREATE OR REPLACE FUNCTION lab.fn_project_badge_svg(p_project_id uuid, p_design_no integer)
RETURNS text LANGUAGE plpgsql IMMUTABLE STRICT
SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    -- muted teal, terracotta coral, warm ochre, deep slate navy, warm cream
    palette constant text[] := ARRAY['#5E9B95', '#E37A5B', '#E6A756', '#2E3D4F', '#EFE8D8'];
    stroke  constant text := '#232B35';
    v_n      integer := p_design_no;
    v_pool   integer[] := ARRAY[1, 2, 3, 4, 5];
    v_d      integer[] := ARRAY[]::integer[];
    v_radix  constant integer[] := ARRAY[5, 4, 3, 2, 4, 8, 6, 4, 3];
    v_colour text[] := ARRAY[]::text[];   -- background, backdrop, emblem, centre
    v_l1_rot text;
    v_l2_rot integer;
    v_layer1 text;
    v_layer2 text;
    v_core   text;
    v_clip   text;
    v_k      integer;
BEGIN
    IF p_design_no NOT BETWEEN 0 AND 276479 THEN
        RAISE EXCEPTION 'badge design % is not one of 0 to 276479', p_design_no;
    END IF;
    -- The nine choices, last digit first.
    FOR i IN REVERSE 9..1 LOOP
        v_d := (v_n % v_radix[i]) || v_d;
        v_n := v_n / v_radix[i];
    END LOOP;
    FOR i IN 1..4 LOOP
        v_k := v_d[i] + 1;
        v_colour := v_colour || palette[v_pool[v_k]];
        v_pool := v_pool[1:v_k - 1] || v_pool[v_k + 1:];
    END LOOP;
    v_l1_rot := (v_d[6] * 45)::text;
    v_l2_rot := v_d[8];
    v_clip := 'clip-' || left(md5(p_project_id::text), 10);

    v_layer1 := CASE v_d[5]
        WHEN 0 THEN '<rect x="4" y="4" width="46" height="92" fill="{1}" '
        WHEN 1 THEN '<path d="M 50 50 L 50 4 A 46 46 0 0 1 96 50 Z" fill="{1}" '
        WHEN 2 THEN '<circle cx="64" cy="50" r="34" fill="{1}" '
        ELSE        '<rect x="4" y="32" width="92" height="36" fill="{1}" '
    END || 'stroke="{S}" stroke-width="2.0" transform="rotate(' || v_l1_rot || ' 50 50)" />';

    v_layer2 := CASE v_d[7]
        WHEN 0 THEN '<polygon points="' || (ARRAY[
                '50.00,23.00 73.38,63.50 26.62,63.50',
                '63.50,26.62 63.50,73.38 23.00,50.00',
                '73.38,36.50 50.00,77.00 26.62,36.50',
                '77.00,50.00 36.50,73.38 36.50,26.62'])[v_l2_rot + 1]
            || '" fill="{2}" stroke="{S}" stroke-width="2.0" stroke-linejoin="round" />'
        WHEN 1 THEN '<polygon points="' || (ARRAY[
                '68.38,68.38 31.62,68.38 31.62,31.62 68.38,31.62',
                '56.73,75.11 24.89,56.73 43.27,24.89 75.11,43.27',
                '43.27,75.11 24.89,43.27 56.73,24.89 75.11,56.73',
                '31.62,68.38 31.62,31.62 68.38,31.62 68.38,68.38'])[v_l2_rot + 1]
            || '" fill="{2}" stroke="{S}" stroke-width="2.0" stroke-linejoin="round" />'
        WHEN 2 THEN '<polygon points="' || (ARRAY[
                '76.00,50.00 63.00,72.52 37.00,72.52 24.00,50.00 37.00,27.48 63.00,27.48',
                '72.52,63.00 50.00,76.00 27.48,63.00 27.48,37.00 50.00,24.00 72.52,37.00',
                '63.00,72.52 37.00,72.52 24.00,50.00 37.00,27.48 63.00,27.48 76.00,50.00',
                '50.00,76.00 27.48,63.00 27.48,37.00 50.00,24.00 72.52,37.00 72.52,63.00'])[v_l2_rot + 1]
            || '" fill="{2}" stroke="{S}" stroke-width="2.0" stroke-linejoin="round" />'
        WHEN 3 THEN '<circle cx="50" cy="50" r="24" fill="{2}" stroke="{S}" stroke-width="2.0" />'
        WHEN 4 THEN '<circle cx="50" cy="50" r="24" fill="{2}" stroke="{S}" stroke-width="2.0" />'
            || '<path d="M 50 26 A 24 24 0 0 1 50 74 Z" fill="{0}" stroke="{S}" stroke-width="1.8" '
            || 'transform="rotate(' || (v_l2_rot * 30)::text || ' 50 50)" />'
        ELSE '<path d="M 24 50 Q 50 22 76 50 Q 50 78 24 50 Z" fill="{2}" '
            || 'stroke="{S}" stroke-width="2.0" transform="rotate(' || (v_l2_rot * 30)::text || ' 50 50)" />'
    END;

    v_core := CASE v_d[9]
        WHEN 0 THEN '<circle cx="50" cy="50" r="8.5" fill="{3}" stroke="{S}" stroke-width="2.0" />'
        WHEN 1 THEN '<circle cx="50" cy="50" r="10" fill="{3}" stroke="{S}" stroke-width="2.0" />'
            || '<circle cx="50" cy="50" r="4" fill="{S}" />'
        ELSE ''
    END;

    RETURN replace(replace(replace(replace(replace(
           '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100">' || E'\n'
        || '  <defs>' || E'\n'
        || '    <clipPath id="' || v_clip || '">' || E'\n'
        || '      <circle cx="50" cy="50" r="46" />' || E'\n'
        || '    </clipPath>' || E'\n'
        || '  </defs>' || E'\n'
        || '  <g clip-path="url(#' || v_clip || ')">' || E'\n'
        || '    <circle cx="50" cy="50" r="46" fill="{0}" />' || E'\n'
        || '    ' || v_layer1 || E'\n'
        || '    ' || v_layer2 || E'\n'
        || '    ' || v_core || E'\n'
        || '  </g>' || E'\n'
        || '  <circle cx="50" cy="50" r="46" fill="none" stroke="{S}" stroke-width="2.4" />' || E'\n'
        || '</svg>',
        '{0}', v_colour[1]), '{1}', v_colour[2]), '{2}', v_colour[3]), '{3}', v_colour[4]),
        '{S}', stroke);
END;
$$;

-- The design that attempt p_attempt draws for the project p_project_id: the
-- nine choices of lab.fn_project_badge_svg taken from the first nine bytes of
-- SHA-256 of the seed text (the id as text, then '#' and the attempt number
-- after the first attempt), each byte modulo its radix, as the design number.
CREATE OR REPLACE FUNCTION lab.fn_project_badge_attempt(p_project_id uuid, p_attempt integer)
RETURNS integer LANGUAGE plpgsql IMMUTABLE STRICT
SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_radix constant integer[] := ARRAY[5, 4, 3, 2, 4, 8, 6, 4, 3];
    v_h     bytea;
    v_n     integer := 0;
BEGIN
    IF p_attempt < 0 THEN
        RAISE EXCEPTION 'badge attempt % is less than 0', p_attempt;
    END IF;
    v_h := sha256(convert_to(p_project_id::text
                             || CASE WHEN p_attempt = 0 THEN '' ELSE '#' || p_attempt::text END,
                             'UTF8'));
    FOR i IN 1..9 LOOP
        v_n := v_n * v_radix[i] + get_byte(v_h, i - 1) % v_radix[i];
    END LOOP;
    RETURN v_n;
END;
$$;

-- Gives the project p_project_id its badge, drawn by lab.fn_project_badge_svg:
-- design p_design_no, or, when that is NULL, the design of the first attempt
-- (lab.fn_project_badge_attempt, from 0) that no other project has and that is
-- not the design it has now, so that asking again gives a new one. A design
-- another project has is refused, also when named. Returns the design.
--
-- trg_project_badge calls it for every new project, whoever creates it;
-- after that only the owner may: EXECUTE is revoked from PUBLIC below, as a
-- badge that changed under members' hands would stop being the one they
-- recognise. SECURITY DEFINER, since lab_rw may not write lab.project_badge
-- (grants.sql). One lock for all badges, so that two projects created at once
-- do not take the same design: under READ COMMITTED each statement below
-- sees what the other transaction committed before it released the lock. (In
-- a REPEATABLE READ transaction that began before then, it cannot see it, and
-- the UNIQUE on design_no refuses the second project; created again, it
-- takes another design.)
CREATE OR REPLACE FUNCTION lab.fn_assign_project_badge(p_project_id uuid,
                                                       p_design_no integer DEFAULT NULL)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_design  integer := p_design_no;
    v_current integer;
    v_attempt integer := 0;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM lab.project WHERE project_id = p_project_id) THEN
        RAISE EXCEPTION 'project % does not exist', p_project_id;
    END IF;
    IF v_design NOT BETWEEN 0 AND 276479 THEN
        RAISE EXCEPTION 'badge design % is not one of 0 to 276479', v_design;
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended('lab.project_badge', 0));
    SELECT b.design_no INTO v_current FROM lab.project_badge b WHERE b.project_id = p_project_id;
    IF v_design IS NULL THEN
        -- Every design but the one it has now taken by other projects.
        IF (SELECT count(*) FROM lab.project_badge b WHERE b.project_id <> p_project_id)
           + (v_current IS NOT NULL)::integer >= 276480 THEN
            RAISE EXCEPTION 'every badge design is taken';
        END IF;
        LOOP
            v_design := lab.fn_project_badge_attempt(p_project_id, v_attempt);
            EXIT WHEN v_design IS DISTINCT FROM v_current
                  AND NOT EXISTS (SELECT 1 FROM lab.project_badge b
                                  WHERE b.design_no = v_design AND b.project_id <> p_project_id);
            v_attempt := v_attempt + 1;
        END LOOP;
    ELSIF EXISTS (SELECT 1 FROM lab.project_badge b
                  WHERE b.design_no = v_design AND b.project_id <> p_project_id) THEN
        RAISE EXCEPTION 'badge design % is another project''s', v_design;
    END IF;
    INSERT INTO lab.project_badge (project_id, design_no, generator_version, svg)
    VALUES (p_project_id, v_design, 1, lab.fn_project_badge_svg(p_project_id, v_design))
    ON CONFLICT (project_id) DO UPDATE
        SET design_no = EXCLUDED.design_no, generator_version = EXCLUDED.generator_version,
            svg = EXCLUDED.svg, assigned_at = EXCLUDED.assigned_at;
    RETURN v_design;
END;
$$;
REVOKE ALL ON FUNCTION lab.fn_assign_project_badge(uuid, integer) FROM PUBLIC;

-- Runs as the owner (it calls lab.fn_assign_project_badge), so EXECUTE on it
-- is revoked from PUBLIC too: PostgreSQL checks that privilege when a trigger
-- is created, and without the revoke a member could attach this function to
-- a table of their own and change any project's badge through it.
CREATE OR REPLACE FUNCTION lab.fn_project_badge_on_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_TABLE_SCHEMA <> 'lab' OR TG_TABLE_NAME <> 'project' THEN
        RAISE EXCEPTION 'lab.fn_project_badge_on_insert is the trigger of lab.project only';
    END IF;
    PERFORM lab.fn_assign_project_badge(NEW.project_id);
    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION lab.fn_project_badge_on_insert() FROM PUBLIC;

CREATE TRIGGER trg_project_badge AFTER INSERT ON lab.project
    FOR EACH ROW EXECUTE FUNCTION lab.fn_project_badge_on_insert();

-- ---------------------------------------------------------------------------
-- Views
-- ---------------------------------------------------------------------------
-- A row is active when nothing supersedes it and it has not been retracted.
CREATE VIEW lab.event_active AS
    SELECT e.* FROM lab.event e
    WHERE NOT EXISTS (
        SELECT 1 FROM lab.event s WHERE s.supersedes = e.event_id)
      AND NOT EXISTS (
        SELECT 1 FROM lab.retraction r WHERE r.event_id = e.event_id);

CREATE VIEW lab.artifact_active AS
    SELECT a.* FROM lab.artifact a
    WHERE NOT EXISTS (
        SELECT 1 FROM lab.artifact s WHERE s.supersedes = a.artifact_id)
      AND NOT EXISTS (
        SELECT 1 FROM lab.retraction r WHERE r.artifact_id = a.artifact_id);

-- Every version of every event / artifact, superseded, retracted or neither,
-- with the row that replaced it. Readers of full history use these instead of
-- the base tables so that a row that is no longer in force cannot be mistaken
-- for a current one: is_current is false, and superseded_by names its
-- correction or is_retracted says it was withdrawn.
CREATE VIEW lab.event_version AS
    SELECT e.*, s.event_id AS superseded_by,
           (s.event_id IS NULL AND r.retraction_id IS NULL) AS is_current,
           (r.retraction_id IS NOT NULL) AS is_retracted
    FROM lab.event e
    LEFT JOIN lab.event s ON s.supersedes = e.event_id
    LEFT JOIN lab.retraction r ON r.event_id = e.event_id;

CREATE VIEW lab.artifact_version AS
    SELECT a.*, s.artifact_id AS superseded_by,
           (s.artifact_id IS NULL AND r.retraction_id IS NULL) AS is_current,
           (r.retraction_id IS NOT NULL) AS is_retracted
    FROM lab.artifact a
    LEFT JOIN lab.artifact s ON s.supersedes = a.artifact_id
    LEFT JOIN lab.retraction r ON r.artifact_id = a.artifact_id;

-- The latest integrity check of the *file* each artifact row describes.
-- Verification belongs to the file, not to the row: a correction to an
-- artifact's metadata, or to the event that produced it, inserts a new row
-- for the same (storage_root_id, relative_path, checksum), and that row must
-- not start with a clean slate -- a known 'mismatch' would silently become
-- "never verified". So the latest check is taken over every artifact row
-- that describes the same file; verified_artifact_id is the row the check
-- was recorded against. One row per artifact whose file has ever been
-- checked. A correction that changes the path or the checksum describes a
-- different file and correctly starts unverified. "Latest" is the time the
-- check was made (verified_at, then the row inserted last); no check is dated
-- more than five minutes ahead of the database's clock
-- (trg_verification_not_future), so none can hold the place against the
-- checks made after it. A result repeated since it was recorded
-- (lab.artifact_verification_repeat) was last seen at its latest repeat:
-- verified_at and verified_by are then that repeat's, result_since is when
-- the result was first seen (the log row's verified_at), and n_checks counts
-- the checks that found it (1 + its repeats).
CREATE VIEW lab.artifact_verification_latest AS
    SELECT a.artifact_id, v.verification_id, v.verified_artifact_id,
           v.verified_at, v.verified_by, v.status, v.observed_checksum,
           v.result_since, v.n_checks
    FROM lab.artifact a
    JOIN LATERAL (
        SELECT av.verification_id, av.artifact_id AS verified_artifact_id,
               greatest(av.verified_at, r.last_verified_at) AS verified_at,
               CASE WHEN r.last_verified_at >= av.verified_at THEN r.last_verified_by
                    ELSE av.verified_by END AS verified_by,
               av.status, av.observed_checksum,
               av.verified_at AS result_since,
               1 + coalesce(r.n_repeats, 0) AS n_checks
        FROM lab.artifact f
        JOIN lab.artifact_verification av ON av.artifact_id = f.artifact_id
        LEFT JOIN lab.artifact_verification_repeat r ON r.verification_id = av.verification_id
        WHERE f.storage_root_id = a.storage_root_id
          AND f.relative_path   = a.relative_path
          AND f.checksum        = a.checksum
        ORDER BY greatest(av.verified_at, r.last_verified_at) DESC, av.verification_id DESC
        LIMIT 1
    ) v ON true;

-- The check log as it is read: every lab.artifact_verification row (a result
-- of a check, with when and by whom it was first found) with its repeats
-- (lab.artifact_verification_repeat): n_checks counts the checks that found
-- the result (1 + its repeats), and last_verified_at / last_verified_by /
-- last_verified_login are those of the latest of them (the row's own when it
-- was never repeated). A client's history of a file's checks reads this view,
-- so a repeated result is never shown as if it had been checked only once.
CREATE VIEW lab.artifact_verification_history AS
    SELECT av.*,
           1 + coalesce(r.n_repeats, 0) AS n_checks,
           CASE WHEN r.verification_id IS NULL THEN av.verified_at
                ELSE r.last_verified_at END AS last_verified_at,
           CASE WHEN r.verification_id IS NULL THEN av.verified_by
                ELSE r.last_verified_by END AS last_verified_by,
           CASE WHEN r.verification_id IS NULL THEN av.verified_login
                ELSE r.last_verified_login END AS last_verified_login
    FROM lab.artifact_verification av
    LEFT JOIN lab.artifact_verification_repeat r ON r.verification_id = av.verification_id;

-- The write path of a check of a file (lab.artifact_verification_repeat):
--
--     SELECT * FROM lab.fn_record_verification(artifact_id, 'ok', observed_sha256);
--
-- appends a row to lab.artifact_verification when the result (status and
-- observed checksum, lower-cased as the log stores it) differs from the
-- latest result of the artifact's file (lab.artifact_verification_latest,
-- across every row describing the file), when the file has no check yet, or
-- when the check is dated before the latest result was last seen (an old
-- check sent late is kept as it was made). Otherwise it counts the check as
-- a repeat of that result. p_verified_at defaults to now(); p_by to the
-- person mapped to the login. Returns the log row's verification_id and
-- outcome 'recorded' (a new row) or 'repeated'. The log's own rules (a time
-- at most five minutes ahead, a status that agrees with the observed
-- checksum) hold for both: a new row goes through the log's triggers, and a
-- repeat has the result of a row that did. Takes a lock per file, so two
-- checks of one file at once are counted one after the other.
CREATE OR REPLACE FUNCTION lab.fn_record_verification(
    p_artifact_id       uuid,
    p_status            text,
    p_observed_checksum text DEFAULT NULL,
    p_verified_at       timestamptz DEFAULT NULL,
    p_by                uuid DEFAULT NULL,
    OUT verification_id bigint,
    OUT outcome         text
)
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE
    v_root   smallint;
    v_path   text;
    v_sum    text;
    v_at     timestamptz := coalesce(p_verified_at, now());
    v_obs    text := lower(btrim(p_observed_checksum));
    v_latest record;
BEGIN
    SELECT a.storage_root_id, a.relative_path, a.checksum INTO v_root, v_path, v_sum
    FROM lab.artifact a WHERE a.artifact_id = p_artifact_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING
            ERRCODE = 'foreign_key_violation',
            MESSAGE = format('artifact %s does not exist', p_artifact_id);
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.artifact_verification', v_root, v_path, v_sum), 0));

    SELECT av.verification_id AS id, av.status, av.observed_checksum,
           greatest(av.verified_at, r.last_verified_at) AS seen_at
    INTO v_latest
    FROM lab.artifact f
    JOIN lab.artifact_verification av ON av.artifact_id = f.artifact_id
    LEFT JOIN lab.artifact_verification_repeat r ON r.verification_id = av.verification_id
    WHERE f.storage_root_id = v_root AND f.relative_path = v_path AND f.checksum = v_sum
    ORDER BY greatest(av.verified_at, r.last_verified_at) DESC, av.verification_id DESC
    LIMIT 1;

    IF FOUND AND v_latest.status = p_status
       AND v_latest.observed_checksum IS NOT DISTINCT FROM v_obs
       AND v_at >= v_latest.seen_at THEN
        INSERT INTO lab.artifact_verification_repeat AS r
            (verification_id, n_repeats, last_verified_at, last_verified_by)
        VALUES (v_latest.id, 1, v_at, p_by)
        ON CONFLICT (verification_id) DO UPDATE
            SET n_repeats        = r.n_repeats + 1,
                last_verified_at = EXCLUDED.last_verified_at,
                last_verified_by = EXCLUDED.last_verified_by;
        verification_id := v_latest.id;
        outcome := 'repeated';
        RETURN;
    END IF;

    INSERT INTO lab.artifact_verification (artifact_id, status, observed_checksum, verified_at,
                                           verified_by)
    VALUES (p_artifact_id, p_status, v_obs, v_at, p_by)
    RETURNING artifact_verification.verification_id INTO verification_id;
    outcome := 'recorded';
END;
$$;

-- The latest disposition of each artifact row's file, by file like the
-- verifications above: every row describing (root, path, checksum) shares it.
-- disposed_artifact_id is the row the disposition was recorded against.
CREATE VIEW lab.artifact_disposition_latest AS
    SELECT a.artifact_id, d.disposition_id, d.disposed_artifact_id, d.disposition,
           d.successor_artifact_id, d.occurred_at, d.recorded_at, d.recorded_by
    FROM lab.artifact a
    JOIN LATERAL (
        SELECT ad.disposition_id, ad.artifact_id AS disposed_artifact_id,
               ad.disposition, ad.successor_artifact_id, ad.occurred_at,
               ad.recorded_at, ad.recorded_by
        FROM lab.artifact f
        JOIN lab.artifact_disposition ad ON ad.artifact_id = f.artifact_id
        WHERE f.storage_root_id = a.storage_root_id
          AND f.relative_path   = a.relative_path
          AND f.checksum        = a.checksum
        ORDER BY ad.disposition_id DESC
        LIMIT 1
    ) d ON true;

-- Active artifacts whose file is where the row says it is: not replaced,
-- moved or deleted since (or restored since). Where to find a file; the
-- integrity checks of files read this, not artifact_active. A file is gone
-- when its latest disposition (lab.artifact_disposition_latest: across every
-- row describing the same root, path and checksum) is not 'restored'. It is
-- written here as "a disposition that is not 'restored', with none later for
-- the same file", starting from the dispositions, which are few: asked of
-- artifact_disposition_latest per artifact, the planner cannot estimate the
-- answer, expects one present file and joins this view by nested loops over
-- the whole table (quadratic, design_docs/performance-estimates.md §5).
CREATE VIEW lab.artifact_present AS
    SELECT a.* FROM lab.artifact_active a
    WHERE NOT EXISTS (
        SELECT 1 FROM lab.artifact_disposition ad
        JOIN lab.artifact f ON f.artifact_id = ad.artifact_id
        WHERE f.storage_root_id = a.storage_root_id
          AND f.relative_path   = a.relative_path
          AND f.checksum        = a.checksum
          AND ad.disposition <> 'restored'
          AND NOT EXISTS (
              SELECT 1 FROM lab.artifact_disposition ld
              JOIN lab.artifact lf ON lf.artifact_id = ld.artifact_id
              WHERE lf.storage_root_id = f.storage_root_id
                AND lf.relative_path   = f.relative_path
                AND lf.checksum        = f.checksum
                AND ld.disposition_id > ad.disposition_id));

-- Uniform edge list for graph tooling: an event produces an artifact, an
-- artifact is consumed by an event, and an artifact is a copy of another
-- (lab.artifact_copy, from the copy to its source, as recorded).
-- fn_artifact_lineage follows produces and consumes only: a copy is the same
-- bytes, not a step of the analysis.
CREATE VIEW lab.provenance_edge AS
    SELECT 'produces'::text AS edge_type,
           'event'::text    AS from_kind, produced_by_event_id AS from_id,
           'artifact'::text AS to_kind,   artifact_id          AS to_id
    FROM lab.artifact
    UNION ALL
    SELECT 'consumes'::text,
           'artifact', artifact_id,
           'event',    event_id
    FROM lab.event_input
    UNION ALL
    SELECT 'copy_of'::text,
           'artifact', artifact_id,
           'artifact', source_artifact_id
    FROM lab.artifact_copy;

-- Subject dimension enriched with latest active weight + endpoint status.
CREATE VIEW lab.subject_current AS
    SELECT s.*,
           w.weight_g    AS latest_weight_g,
           w.occurred_at AS latest_weight_at,
           (ep.event_id IS NOT NULL) AS is_endpointed,
           ep.occurred_at            AS endpoint_at
    FROM lab.subject s
    LEFT JOIN LATERAL (
        SELECT h.weight_g, e.occurred_at
        FROM lab.husbandry_event h
        JOIN lab.event_active e ON e.event_id = h.event_id
        WHERE e.subject_id = s.subject_id AND h.weight_g IS NOT NULL
        -- event_id breaks ties: two weights recorded at the same instant would
        -- otherwise make this view return a different number run to run.
        ORDER BY e.occurred_at DESC, e.event_id DESC LIMIT 1
    ) w ON true
    LEFT JOIN LATERAL (
        SELECT e.event_id, e.occurred_at
        FROM lab.endpoint_event ee
        JOIN lab.event_active e ON e.event_id = ee.event_id
        WHERE e.subject_id = s.subject_id
        ORDER BY e.occurred_at DESC, e.event_id DESC LIMIT 1
    ) ep ON true;

-- Current tags: the latest assignment row per (entity, tag), kept when it is
-- an 'add'. entity_id is the entity's id as text, whatever its kind (computed
-- here, not stored; see lab.tag_assignment). display_tag is the tag as people
-- write it: a bare tag shows without its 'tag:' prefix, so every client
-- renders 'auditory_cortex' the same way without re-implementing the rule.
-- "Latest" is insertion order (assignment_id), never applied_at: applied_at
-- is the start time of the writing transaction and can be supplied by the
-- client, so a 'remove' accepted by trg_tag_assignment_policy could carry an
-- earlier applied_at than the 'add' it removes and would then do nothing.
-- trg_tag_assignment_policy serialises writers per (entity, namespace), so
-- insertion order is the order in which the policy accepted the rows.
-- The five id columns are in the DISTINCT ON for the planner alone: entity_id
-- is computed from them, so within a kind they are the same for every row of
-- an entity and the groups are those of (entity_kind, entity_id, tag). But a
-- caller's condition is applied before a DISTINCT ON only when it is on the
-- DISTINCT ON's own columns, and callers ask by event_id, artifact_id, ... --
-- without these columns, one file's tags are found by sorting the whole log.
CREATE VIEW lab.tag_current AS
    SELECT c.assignment_id, c.entity_kind, c.entity_id,
           c.event_id, c.artifact_id, c.subject_id, c.session_id, c.project_id,
           c.tag, t.namespace, t.value,
           CASE WHEN t.namespace = 'tag' THEN t.value ELSE t.tag END AS display_tag,
           c.note, c.applied_at, c.applied_by, c.applied_login
    FROM (
        SELECT DISTINCT ON (x.entity_kind, x.entity_id, x.tag, x.event_id,
                            x.artifact_id, x.subject_id, x.session_id, x.project_id) x.*
        FROM (
            SELECT ta.*,
                   coalesce(ta.event_id::text, ta.artifact_id::text, ta.subject_id,
                            ta.session_id::text, ta.project_id::text) AS entity_id
            FROM lab.tag_assignment ta
        ) x
        ORDER BY x.entity_kind, x.entity_id, x.tag, x.event_id, x.artifact_id,
                 x.subject_id, x.session_id, x.project_id, x.assignment_id DESC
    ) c
    JOIN lab.tag t ON t.tag = c.tag
    WHERE c.op = 'add';

-- One row per entity that has at least one current tag. tags and display_tags
-- are sorted by tag and parallel: element i of one is element i of the other.
CREATE VIEW lab.entity_tags AS
    SELECT tc.entity_kind, tc.entity_id,
           array_agg(tc.tag ORDER BY tc.tag)         AS tags,
           array_agg(tc.display_tag ORDER BY tc.tag) AS display_tags
    FROM lab.tag_current tc
    GROUP BY tc.entity_kind, tc.entity_id;

-- Current variables: the latest value row per (entity, variable), kept when
-- it is a 'set'. "Latest" is insertion order (value_id), as for tags. value
-- is the value as text whichever kind it is, units and label come from the
-- definition, and set_at is when this value was set -- the variable's "last
-- updated" time. The full history is lab.variable_value. The id columns are in
-- the DISTINCT ON for the reason lab.tag_current gives.
CREATE VIEW lab.variable_current AS
    SELECT c.value_id, c.entity_kind, c.entity_id,
           c.event_id, c.artifact_id, c.subject_id, c.session_id, c.project_id,
           c.variable, v.label, v.units, v.value_type,
           c.value_num, c.value_text,
           coalesce(c.value_text, c.value_num::text) AS value,
           c.note, c.set_at, c.set_by, c.set_login
    FROM (
        SELECT DISTINCT ON (x.entity_kind, x.entity_id, x.variable, x.event_id,
                            x.artifact_id, x.subject_id, x.session_id, x.project_id) x.*
        FROM (
            SELECT vv.*,
                   coalesce(vv.event_id::text, vv.artifact_id::text, vv.subject_id,
                            vv.session_id::text, vv.project_id::text) AS entity_id
            FROM lab.variable_value vv
        ) x
        ORDER BY x.entity_kind, x.entity_id, x.variable, x.event_id, x.artifact_id,
                 x.subject_id, x.session_id, x.project_id, x.value_id DESC
    ) c
    JOIN lab.variable v ON v.name = c.variable
    WHERE c.op = 'set';

-- One row per entity that has at least one current variable, with all of them
-- as one JSON object {name: value} -- numbers as JSON numbers, text as
-- strings -- for joining onto a list of subjects, sessions or files.
CREATE VIEW lab.entity_variables AS
    SELECT vc.entity_kind, vc.entity_id,
           jsonb_object_agg(vc.variable,
                            CASE WHEN vc.value_num IS NOT NULL THEN to_jsonb(vc.value_num)
                                 ELSE to_jsonb(vc.value_text) END) AS variables
    FROM lab.variable_current vc
    GROUP BY vc.entity_kind, vc.entity_id;

-- The scan memory's current state: the latest row per (storage root, path).
-- "Latest" is insertion order (scan_file_id), as for tags and variables; the
-- runs of one directory follow one another, so it is also the order in which
-- the file was looked at. The path is compared exactly, as in lab.artifact:
-- two spellings that differ in case are two rows here (and the tool holds
-- the second, path_case_conflict).
CREATE VIEW lab.scan_file_latest AS
    SELECT DISTINCT ON (f.storage_root_id, f.relative_path) f.*
    FROM lab.scan_file f
    ORDER BY f.storage_root_id, f.relative_path, f.scan_file_id DESC;

-- The files waiting for a person: the latest rows that are 'held'.
-- scan_directory_id is the directory of the run that wrote the row, which
-- is the directory the file lies under: a run writes memory rows only for
-- files under its own directory, also when it lists the directory it is
-- paired with. held_at is when that run started.
-- first_held_at is when the file was first held for this reason without
-- interruption: the start of the run that wrote the earliest row since the
-- file was last anything but held with this reason_code (a row is appended
-- when the size or the modification time changes, so one hold can be several
-- rows).
CREATE VIEW lab.scan_held AS
    SELECT l.scan_file_id, l.scan_run_id, r.scan_directory_id,
           l.storage_root_id, sr.name AS storage_root, l.relative_path,
           l.size_bytes, l.mtime_ns, l.group_key, l.reason_code, l.reason,
           r.started_at AS held_at, h.first_held_at
    FROM lab.scan_file_latest l
    JOIN lab.scan_run r ON r.scan_run_id = l.scan_run_id
    JOIN lab.storage_root sr ON sr.root_id = l.storage_root_id
    CROSS JOIN LATERAL (
        SELECT fr.started_at AS first_held_at
        FROM lab.scan_file f
        JOIN lab.scan_run fr ON fr.scan_run_id = f.scan_run_id
        WHERE f.storage_root_id = l.storage_root_id
          AND f.relative_path   = l.relative_path
          AND f.scan_file_id > coalesce((
                  SELECT max(b.scan_file_id) FROM lab.scan_file b
                  WHERE b.storage_root_id = l.storage_root_id
                    AND b.relative_path   = l.relative_path
                    AND NOT (b.status = 'held' AND b.reason_code = l.reason_code)), 0)
        ORDER BY f.scan_file_id
        LIMIT 1
    ) h
    WHERE l.status = 'held';

-- Each subject's protocol now: its latest assignment, in the order the
-- database took them (assignment_id), that has not been withdrawn. One row
-- per subject that has such an assignment. "Latest" is insertion order, not
-- assigned_on, for the reason lab.tag_current gives and because assigned_on
-- may not be recorded; trg_protocol_assignment_policy refuses an assignment
-- whose date is known to be earlier than the current one's.
CREATE VIEW lab.protocol_assignment_current AS
    SELECT DISTINCT ON (a.subject_id)
           a.assignment_id, a.subject_id, a.protocol_code, a.assigned_on, a.note,
           a.attributes, a.assigned_at, a.assigned_by, a.assigned_login
    FROM lab.protocol_assignment a
    WHERE NOT EXISTS (SELECT 1 FROM lab.protocol_assignment_withdrawal w
                      WHERE w.assignment_id = a.assignment_id)
    ORDER BY a.subject_id, a.assignment_id DESC;

-- The projects that are locked now: the latest row of lab.project_lock, when it
-- is a 'lock', with who locked it, when and why. A project that is not here is
-- not locked. See lab.fn_project_lock_guard for what a lock holds.
CREATE VIEW lab.project_locked AS
    SELECT x.project_id, x.lock_id, x.note, x.set_at AS locked_at, x.set_by AS locked_by,
           x.set_login AS locked_login
    FROM (SELECT DISTINCT ON (l.project_id) l.*
          FROM lab.project_lock l
          ORDER BY l.project_id, l.lock_id DESC) x
    WHERE x.op = 'lock';

-- Every assignment, withdrawn or not, with what became of it: is_withdrawn
-- and the withdrawal (reason, who, when), and is_current (it is its
-- subject's protocol now). The full history, as lab.event_version is for
-- events, so that a reader of the log cannot take a withdrawn row for one in
-- force.
CREATE VIEW lab.protocol_assignment_history AS
    SELECT a.assignment_id, a.subject_id, a.protocol_code, a.assigned_on, a.note,
           a.attributes, a.assigned_at, a.assigned_by, a.assigned_login,
           (w.withdrawal_id IS NOT NULL) AS is_withdrawn,
           (c.assignment_id IS NOT NULL) AS is_current,
           w.withdrawal_id, w.reason AS withdrawal_reason, w.withdrawn_at, w.withdrawn_by,
           w.withdrawn_login
    FROM lab.protocol_assignment a
    LEFT JOIN lab.protocol_assignment_withdrawal w ON w.assignment_id = a.assignment_id
    LEFT JOIN lab.protocol_assignment_current c ON c.assignment_id = a.assignment_id;

-- How each protocol is used, per species: one row for every (protocol,
-- species) that has an approved number or an animal assigned.
--   approved_n       the approved number (lab.protocol_species_limit); NULL
--                    when none is recorded for the species.
--   n_ever_assigned  the distinct subjects of the species ever assigned to
--                    the protocol and not withdrawn, alive or not, on it now
--                    or moved on: what the approved number counts. A subject
--                    assigned twice counts once.
--   n_current_alive  the subjects of the species whose protocol now is this
--                    one and that are not endpointed (lab.subject_current's
--                    is_endpointed: no active endpoint event).
--   n_remaining      approved_n - n_ever_assigned; below 0 when the protocol
--                    has more animals than approved.
-- The species is the subject's (lab.subject.species_code). Subjects with no
-- species recorded are a row of their own, with species_code NULL, which no
-- approved number can apply to.
CREATE VIEW lab.protocol_usage AS
    WITH used AS (
        SELECT a.protocol_code, s.species_code, count(DISTINCT a.subject_id) AS n
        FROM lab.protocol_assignment a
        JOIN lab.subject s ON s.subject_id = a.subject_id
        WHERE NOT EXISTS (SELECT 1 FROM lab.protocol_assignment_withdrawal w
                          WHERE w.assignment_id = a.assignment_id)
        GROUP BY a.protocol_code, s.species_code
    ), alive AS (
        SELECT c.protocol_code, sc.species_code, count(*) AS n
        FROM lab.protocol_assignment_current c
        JOIN lab.subject_current sc ON sc.subject_id = c.subject_id
        WHERE NOT sc.is_endpointed
        GROUP BY c.protocol_code, sc.species_code
    ), k AS (
        SELECT l.protocol_code, l.species_code FROM lab.protocol_species_limit l
        UNION
        SELECT u.protocol_code, u.species_code FROM used u
    )
    SELECT k.protocol_code, k.species_code, l.approved_n,
           coalesce(u.n, 0)::integer AS n_ever_assigned,
           coalesce(n.n, 0)::integer AS n_current_alive,
           l.approved_n - coalesce(u.n, 0)::integer AS n_remaining,
           l.note AS limit_note
    FROM k
    LEFT JOIN lab.protocol_species_limit l
      ON l.protocol_code = k.protocol_code AND l.species_code = k.species_code
    LEFT JOIN used u
      ON u.protocol_code = k.protocol_code AND u.species_code IS NOT DISTINCT FROM k.species_code
    LEFT JOIN alive n
      ON n.protocol_code = k.protocol_code AND n.species_code IS NOT DISTINCT FROM k.species_code;

-- ---------------------------------------------------------------------------
-- Correction chains and the recursive lineage function
-- ---------------------------------------------------------------------------
-- A correction is a new row whose supersedes column names the row it replaces,
-- and uq_event_supersedes / uq_artifact_supersedes keep each chain linear, so
-- every row has exactly one current version: the end of its chain. These
-- return it (the id itself when the row has not been corrected) ...
CREATE OR REPLACE FUNCTION lab.fn_event_current(p_event_id uuid) RETURNS uuid
LANGUAGE plpgsql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_id   uuid := p_event_id;
    v_next uuid;
BEGIN
    LOOP
        SELECT e.event_id INTO v_next FROM lab.event e WHERE e.supersedes = v_id;
        EXIT WHEN v_next IS NULL;
        v_id := v_next;
    END LOOP;
    RETURN v_id;
END;
$$;

CREATE OR REPLACE FUNCTION lab.fn_artifact_current(p_artifact_id uuid) RETURNS uuid
LANGUAGE plpgsql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_id   uuid := p_artifact_id;
    v_next uuid;
BEGIN
    LOOP
        SELECT a.artifact_id INTO v_next FROM lab.artifact a WHERE a.supersedes = v_id;
        EXIT WHEN v_next IS NULL;
        v_id := v_next;
    END LOOP;
    RETURN v_id;
END;
$$;

-- ... and these return every version in the chain an id belongs to, the
-- current one first. ROWS 1 is what they return for a row never corrected,
-- which is nearly every row. It matters: without it the planner assumes 1000
-- rows a call, takes each level of the 'down' walk of lab.fn_artifact_lineage
-- for hundreds of millions of rows, and reads the whole artifact table at
-- every level -- also in trg_artifact_acyclic, which asks for that walk once
-- per corrected file while it holds the provenance lock.
CREATE OR REPLACE FUNCTION lab.fn_event_versions(p_event_id uuid) RETURNS SETOF uuid
LANGUAGE sql STABLE PARALLEL SAFE ROWS 1 SET search_path = pg_catalog, pg_temp AS $$
    WITH RECURSIVE v AS (
        SELECT e.event_id, e.supersedes FROM lab.event e
        WHERE e.event_id = lab.fn_event_current(p_event_id)
      UNION ALL
        SELECT e.event_id, e.supersedes FROM v JOIN lab.event e ON e.event_id = v.supersedes
    )
    SELECT v.event_id FROM v;
$$;

CREATE OR REPLACE FUNCTION lab.fn_artifact_versions(p_artifact_id uuid) RETURNS SETOF uuid
LANGUAGE sql STABLE PARALLEL SAFE ROWS 1 SET search_path = pg_catalog, pg_temp AS $$
    WITH RECURSIVE v AS (
        SELECT a.artifact_id, a.supersedes FROM lab.artifact a
        WHERE a.artifact_id = lab.fn_artifact_current(p_artifact_id)
      UNION ALL
        SELECT a.artifact_id, a.supersedes FROM v JOIN lab.artifact a ON a.artifact_id = v.supersedes
    )
    SELECT v.artifact_id FROM v;
$$;

-- Ancestors ('up') or descendants ('down') of an artifact in the provenance
-- graph, as (depth, event_id, artifact_id) rows.
--
-- With p_follow_corrections (the default) the walk is over *current* rows,
-- whichever version p_artifact_id names, and every id returned is the end of
-- its correction chain (fn_event_current / fn_artifact_current). Provenance
-- edges are immutable, so after a correction they still name the superseded
-- rows: an analysis that consumed raw file a1 keeps its edge to a1 when a1 is
-- corrected to a2. Walking the rows as recorded then says nothing was derived
-- from a2, and the ancestry of the analysis output ends at a row
-- artifact_active hides. So each node stands for its whole chain:
--   * an artifact is produced by the current version of its producing event;
--   * an event's inputs are the inputs its current version declares (a
--     correction re-declares them, so it is authoritative), each resolved to
--     its current artifact;
--   * an artifact's consumers are the current events with an edge to any of
--     its versions, and their outputs the current artifacts produced by any
--     version of the event.
-- 'up' and 'down' walk this one graph, so (to the depth cap of 64) B is
-- among the ancestors of A exactly when A is among the descendants of B.
--
-- A retracted row is part of that graph in both directions, walked through
-- and returned: a retraction withdraws a row from the *_active views, but it
-- does not change what a file was made from or what was made from it, and
-- leaving it out would hide every still-active file beyond it. The rows
-- returned do not say which nodes are retracted; event_version /
-- artifact_version (is_retracted) do, and fn_check_integrity reports the
-- active rows that rest on one (artifact_producer_retracted,
-- input_retracted).
--
-- With p_follow_corrections false the walk is over the rows exactly as
-- recorded, superseded and retracted ones included -- the audit view of what
-- was written.
CREATE OR REPLACE FUNCTION lab.fn_artifact_lineage(
    p_artifact_id        uuid,
    p_direction          text DEFAULT 'up',   -- 'up' = ancestors, 'down' = descendants
    p_follow_corrections boolean DEFAULT true
) RETURNS TABLE (depth integer, event_id uuid, artifact_id uuid)
-- STABLE PARALLEL SAFE: read-only, so the planner may cache and parallelize it.
-- Without this it is treated as VOLATILE (the default) and re-executed per row
-- whenever it appears in a join.
LANGUAGE plpgsql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    -- NULL is refused, not read as one of the walks (NULL NOT IN (...) is
    -- NULL, which IF takes as false).
    IF p_direction IS NULL OR p_direction NOT IN ('up','down') THEN
        RAISE EXCEPTION 'direction must be ''up'' or ''down'', got %', p_direction;
    END IF;
    IF p_follow_corrections IS NULL THEN
        RAISE EXCEPTION 'follow_corrections must be true or false, got NULL';
    END IF;

    IF p_direction = 'up' AND p_follow_corrections THEN
        RETURN QUERY
        WITH RECURSIVE lin AS (
            SELECT 0 AS depth, lab.fn_event_current(a.produced_by_event_id) AS event_id,
                   a.artifact_id
            FROM lab.artifact a
            WHERE a.artifact_id = lab.fn_artifact_current(p_artifact_id)
          UNION
            SELECT l.depth + 1, lab.fn_event_current(ain.produced_by_event_id), ain.artifact_id
            FROM lin l
            JOIN lab.event_input ei  ON ei.event_id = l.event_id
            JOIN lab.artifact    ain ON ain.artifact_id = lab.fn_artifact_current(ei.artifact_id)
            WHERE l.depth < 64
        )
        SELECT lin.depth, lin.event_id, lin.artifact_id FROM lin ORDER BY lin.depth;
    ELSIF p_direction = 'up' THEN
        RETURN QUERY
        WITH RECURSIVE lin AS (
            SELECT 0 AS depth, a.produced_by_event_id AS event_id, a.artifact_id
            FROM lab.artifact a
            WHERE a.artifact_id = p_artifact_id
          UNION
            SELECT l.depth + 1, ain.produced_by_event_id, ain.artifact_id
            FROM lin l
            JOIN lab.event_input ei  ON ei.event_id = l.event_id
            JOIN lab.artifact    ain ON ain.artifact_id = ei.artifact_id
            WHERE l.depth < 64
        )
        SELECT lin.depth, lin.event_id, lin.artifact_id FROM lin ORDER BY lin.depth;
    ELSIF p_follow_corrections THEN
        RETURN QUERY
        WITH RECURSIVE lin AS (
            SELECT 0 AS depth, NULL::uuid AS event_id, a.artifact_id
            FROM lab.artifact a
            WHERE a.artifact_id = lab.fn_artifact_current(p_artifact_id)
          UNION
            SELECT l.depth + 1, ei.event_id, prod.artifact_id
            FROM lin l
            CROSS JOIN LATERAL lab.fn_artifact_versions(l.artifact_id) av(artifact_id)
            JOIN lab.event_input ei   ON ei.artifact_id = av.artifact_id
            CROSS JOIN LATERAL lab.fn_event_versions(ei.event_id) cv(event_id)
            JOIN lab.artifact    prod ON prod.produced_by_event_id = cv.event_id
            WHERE l.depth < 64
              -- current rows, retracted or not: the consumer is the end of
              -- its chain, and so is each of its files
              AND NOT EXISTS (SELECT 1 FROM lab.event s WHERE s.supersedes = ei.event_id)
              AND NOT EXISTS (SELECT 1 FROM lab.artifact s WHERE s.supersedes = prod.artifact_id)
        )
        SELECT lin.depth, lin.event_id, lin.artifact_id FROM lin ORDER BY lin.depth;
    ELSE
        RETURN QUERY
        WITH RECURSIVE lin AS (
            SELECT 0 AS depth, NULL::uuid AS event_id, a.artifact_id
            FROM lab.artifact a
            WHERE a.artifact_id = p_artifact_id
          UNION
            SELECT l.depth + 1, ei.event_id, prod.artifact_id
            FROM lin l
            JOIN lab.event_input ei   ON ei.artifact_id = l.artifact_id
            JOIN lab.artifact    prod ON prod.produced_by_event_id = ei.event_id
            WHERE l.depth < 64
        )
        SELECT lin.depth, lin.event_id, lin.artifact_id FROM lin ORDER BY lin.depth;
    END IF;
END;
$$;

-- ---------------------------------------------------------------------------
-- Tag writes and filters
-- ---------------------------------------------------------------------------
-- Register a tag without applying it, and return its canonical spelling. A
-- tag that already exists is returned as is (retired or not). A new value is
-- created only in an open namespace; a closed one raises, listing the values
-- it has, so that a typo is caught instead of becoming vocabulary. Values of a
-- closed namespace are added deliberately with INSERT INTO lab.tag.
CREATE OR REPLACE FUNCTION lab.fn_register_tag(
    p_tag         text,
    p_description text DEFAULT NULL,
    p_by          uuid DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_tag  text := lab.fn_canonical_tag(p_tag);
    v_ns   text;
    v_open boolean;
BEGIN
    IF v_tag IS NULL THEN
        RAISE EXCEPTION 'a tag is required';
    END IF;
    IF EXISTS (SELECT 1 FROM lab.tag t WHERE t.tag = v_tag) THEN
        RETURN v_tag;
    END IF;
    v_ns := split_part(v_tag, ':', 1);
    SELECT n.open_vocabulary INTO v_open FROM lab.tag_namespace n WHERE n.namespace = v_ns;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING
            MESSAGE = format('tag namespace %s does not exist (tag %s)', v_ns, v_tag),
            HINT    = 'Create it in lab.tag_namespace first, or write the tag without a '
                      'colon to use the default tag namespace.';
    END IF;
    IF NOT v_open THEN
        RAISE EXCEPTION USING
            MESSAGE = format('tag %s is not registered, and namespace %s has a closed '
                             'vocabulary (its values: %s)', v_tag, v_ns,
                             (SELECT coalesce(string_agg(t.value, ', ' ORDER BY t.value), 'none')
                              FROM lab.tag t
                              WHERE t.namespace = v_ns AND t.retired_at IS NULL)),
            HINT    = 'Check the spelling. A genuinely new value is registered '
                      'deliberately with INSERT INTO lab.tag (tag) VALUES (...).';
    END IF;
    INSERT INTO lab.tag (tag, description, created_by)
    VALUES (v_tag, p_description, p_by)
    ON CONFLICT (tag) DO NOTHING;
    RETURN v_tag;
END;
$$;

-- The one write entry point for tagging, used by every client:
--
--     SELECT lab.fn_tag('artifact', '<artifact_id>', 'stage:sorted');
--     SELECT lab.fn_tag('subject', 'SUBJ-ID-0421', 'cohort:a');
--     SELECT lab.fn_tag('event', '<event_id>', 'qc:fail', 'remove');
--
-- p_kind is event, artifact, subject, session or project and p_id that
-- entity's id as text. The tag is canonicalised (lab.fn_canonical_tag), and
-- for 'add' registered first if it is new to an open namespace. An 'add' in a
-- mutable single-valued namespace replaces the current value: the 'remove' of
-- the old tag and the 'add' of the new one are two log rows written by this
-- one call. An event or artifact that a correction has replaced takes no
-- change (lab.fn_require_in_force). Everything else -- duplicates, immutable
-- namespaces, applies_to -- is left to trg_tag_assignment_policy, so a raw
-- INSERT behaves the same.
-- Returns the assignment_id of the row for p_tag.
CREATE OR REPLACE FUNCTION lab.fn_tag(
    p_kind text,
    p_id   text,
    p_tag  text,
    p_op   text DEFAULT 'add',
    p_note text DEFAULT NULL,
    p_by   uuid DEFAULT NULL
) RETURNS bigint
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_tag  text := lab.fn_canonical_tag(p_tag);
    v_uuid uuid;
    v_id   text;
    v_ns   lab.tag_namespace%ROWTYPE;
    v_old  text;
    v_out  bigint;
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('event', 'artifact', 'subject', 'session', 'project') THEN
        RAISE EXCEPTION 'entity kind must be event, artifact, subject, session or project, got %',
            p_kind;
    END IF;
    IF p_op IS NULL OR p_op NOT IN ('add', 'remove') THEN
        RAISE EXCEPTION 'op must be ''add'' or ''remove'', got %', p_op;
    END IF;
    IF p_id IS NULL THEN
        RAISE EXCEPTION 'an entity id is required';
    END IF;
    IF p_kind <> 'subject' THEN
        v_uuid := p_id::uuid;
    END IF;
    v_id := coalesce(v_uuid::text, p_id);

    -- As trg_tag_assignment_policy does, and before anything is locked or
    -- registered here: a correction that waits for a tag this call has just
    -- registered must not be what this call is waiting for.
    IF p_kind IN ('event', 'artifact') THEN
        PERFORM lab.fn_require_in_force(p_kind, v_uuid,
            format('tag %s cannot be changed on the version it replaced', v_tag),
            format('Change the tags of the current version (lab.fn_%s_current).', p_kind));
    END IF;

    IF p_op = 'add' THEN
        v_tag := lab.fn_register_tag(v_tag, NULL, p_by);
        SELECT n.* INTO v_ns FROM lab.tag_namespace n
        WHERE n.namespace = split_part(v_tag, ':', 1);
        IF v_ns.cardinality = 'single' AND v_ns.mutability = 'mutable' THEN
            -- The lock trg_tag_assignment_policy takes for this entity and
            -- namespace, taken before the current value is read: read first,
            -- two replacements at once would both find the same old tag and
            -- the second would be refused for removing a tag already gone.
            PERFORM lab.fn_require_read_committed();
            PERFORM pg_advisory_xact_lock(hashtextextended(
                concat_ws(':', 'lab.tag', p_kind, v_id, v_ns.namespace), 0));
            FOR v_old IN
                SELECT c.tag FROM lab.tag_current c
                WHERE c.entity_kind = p_kind AND c.entity_id = v_id
                  AND c.namespace = v_ns.namespace AND c.tag <> v_tag
            LOOP
                INSERT INTO lab.tag_assignment (entity_kind, event_id, artifact_id, subject_id,
                                                session_id, project_id, tag, op, note, applied_by)
                VALUES (p_kind,
                        CASE WHEN p_kind = 'event'    THEN v_uuid END,
                        CASE WHEN p_kind = 'artifact' THEN v_uuid END,
                        CASE WHEN p_kind = 'subject'  THEN v_id END,
                        CASE WHEN p_kind = 'session'  THEN v_uuid END,
                        CASE WHEN p_kind = 'project'  THEN v_uuid END,
                        v_old, 'remove', coalesce(p_note, format('replaced by %s', v_tag)), p_by);
            END LOOP;
        END IF;
    END IF;

    INSERT INTO lab.tag_assignment (entity_kind, event_id, artifact_id, subject_id,
                                    session_id, project_id, tag, op, note, applied_by)
    VALUES (p_kind,
            CASE WHEN p_kind = 'event'    THEN v_uuid END,
            CASE WHEN p_kind = 'artifact' THEN v_uuid END,
            CASE WHEN p_kind = 'subject'  THEN v_id END,
            CASE WHEN p_kind = 'session'  THEN v_uuid END,
            CASE WHEN p_kind = 'project'  THEN v_uuid END,
            v_tag, p_op, p_note, p_by)
    RETURNING assignment_id INTO v_out;
    RETURN v_out;
END;
$$;

-- What stops tag p_tag from being put on an entity of kind p_kind, whichever
-- entity it is; NULL when nothing does. This is the check for a client that
-- offers or stores a tag it is not assigning yet (the tags of a form
-- template, web/forms/). lab.fn_tag and trg_tag_assignment_policy remain
-- what enforces the rules when a tag is assigned, and they also look at the
-- entity (a tag it already has, a second tag in a single-valued namespace).
-- Checked here, in order: the spelling (the patterns of the CHECKs on
-- lab.tag and lab.tag_namespace, applied to the canonical tag; nothing else
-- is repaired), that the namespace exists and applies to p_kind, that the
-- tag is not retired, and that a tag not yet registered is one
-- lab.fn_register_tag would create (its namespace has an open vocabulary).
CREATE OR REPLACE FUNCTION lab.fn_tag_problem(p_kind text, p_tag text) RETURNS text
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_tag     text := lab.fn_canonical_tag(p_tag);
    v_nsname  text;
    v_ns      lab.tag_namespace%ROWTYPE;
    v_retired timestamptz;
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('event', 'artifact', 'subject', 'session', 'project') THEN
        RETURN format('entity kind must be event, artifact, subject, session or project, got %s',
                      coalesce(p_kind, 'NULL'));
    END IF;
    IF p_tag IS NULL OR btrim(p_tag) = '' THEN
        RETURN 'a tag is required';
    END IF;
    v_nsname := split_part(v_tag, ':', 1);
    IF v_nsname !~ '^[a-z][a-z0-9_]{0,31}$' THEN
        RETURN format('"%s" is not a tag: the namespace, before the colon, is a letter followed '
                      'by up to 31 letters, digits or _', btrim(p_tag));
    END IF;
    IF substr(v_tag, position(':' IN v_tag) + 1) !~ '^[a-z0-9][a-z0-9_.-]{0,63}$' THEN
        RETURN format('"%s" is not a tag: a tag is up to 64 letters, digits, _ . or -, starting '
                      'with a letter or a digit, without spaces', btrim(p_tag));
    END IF;
    SELECT n.* INTO v_ns FROM lab.tag_namespace n WHERE n.namespace = v_nsname;
    IF NOT FOUND THEN
        RETURN format('tag namespace %s does not exist (tag %s)', v_nsname, v_tag);
    END IF;
    IF NOT (p_kind = ANY (v_ns.applies_to)) THEN
        RETURN format('tags of namespace %s apply to %s only, not to %s',
                      v_ns.namespace, array_to_string(v_ns.applies_to, ', '), p_kind);
    END IF;
    SELECT t.retired_at INTO v_retired FROM lab.tag t WHERE t.tag = v_tag;
    IF FOUND THEN
        IF v_retired IS NOT NULL THEN
            RETURN format('tag %s is retired and cannot be assigned', v_tag);
        END IF;
    ELSIF NOT v_ns.open_vocabulary THEN
        RETURN format('tag %s is not registered, and namespace %s has a closed vocabulary '
                      '(its values: %s)', v_tag, v_nsname,
                      (SELECT coalesce(string_agg(t.value, ', ' ORDER BY t.value), 'none')
                       FROM lab.tag t WHERE t.namespace = v_nsname AND t.retired_at IS NULL));
    END IF;
    RETURN NULL;
END;
$$;

-- The single definition of tag-filter semantics, used by the clients' getters,
-- the app and the MCP server: does entity (p_kind, p_id) carry
--   every tag in p_all, at least one tag in p_any, and no tag in p_none?
-- Each token is canonicalised like a stored tag (so a bare token means
-- 'tag:<token>'), and 'ns:*' matches any current tag in namespace ns. A NULL
-- or empty array is no constraint -- in particular an empty p_any does NOT
-- mean "matches nothing" -- and NULL or blank elements are ignored, so a
-- filter with no tokens at all matches every entity. An unknown p_kind has no
-- tags. Only current tags count (lab.tag_current).
--
--     WHERE lab.fn_tag_match('artifact', a.artifact_id::text,
--                            ARRAY['stage:raw', 'topic:tonotopy'], NULL, ARRAY['qc:fail'])
CREATE OR REPLACE FUNCTION lab.fn_tag_match(
    p_kind text,
    p_id   text,
    p_all  text[] DEFAULT NULL,
    p_any  text[] DEFAULT NULL,
    p_none text[] DEFAULT NULL
) RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    WITH cur AS (
        SELECT c.tag, c.namespace
        FROM lab.tag_current c
        WHERE c.entity_kind = p_kind
          AND c.entity_id = CASE WHEN p_kind IN ('event', 'artifact', 'session', 'project')
                                 THEN p_id::uuid::text ELSE p_id END
    ), tok AS (
        SELECT l.list,
               EXISTS (SELECT 1 FROM cur
                       WHERE CASE WHEN l.t LIKE '%:*' THEN cur.namespace = left(l.t, -2)
                                  ELSE cur.tag = l.t END) AS hit
        FROM (SELECT v.list, lab.fn_canonical_tag(u.t) AS t
              FROM (VALUES ('all', p_all), ('any', p_any), ('none', p_none)) v(list, arr)
              CROSS JOIN LATERAL unnest(v.arr) u(t)
              WHERE btrim(u.t) <> '') l
    )
    SELECT NOT EXISTS (SELECT 1 FROM tok WHERE tok.list = 'all' AND NOT tok.hit)
       AND (NOT EXISTS (SELECT 1 FROM tok WHERE tok.list = 'any')
            OR EXISTS (SELECT 1 FROM tok WHERE tok.list = 'any' AND tok.hit))
       AND NOT EXISTS (SELECT 1 FROM tok WHERE tok.list = 'none' AND tok.hit);
$$;

-- Every entity of kind p_kind that lab.fn_tag_match accepts, as entity_id
-- text in id order. Untagged entities are candidates too, so a p_none-only
-- query finds them. For events and artifacts p_active_only (the default)
-- skips superseded and retracted rows, like the *_active views; it has no
-- effect on the other kinds.
--
-- lab.fn_tag_match is the definition of the semantics and answers for one
-- entity; called for every row of a large table it takes seconds, also for a
-- tag nothing carries. This gives the same answer for all of them at once,
-- from the rows of lab.tag_current that carry a tag of the filter
-- (tests/schema_test.sql compares the two over every form of token). Each
-- token stands for the registered tags it matches -- itself, or for 'ns:*'
-- those of the namespace; none when nothing is registered under it, and then
-- nothing carries it. A query filters its own rows by tags with
--
--     WHERE a.artifact_id IN (SELECT f.entity_id::uuid
--                             FROM lab.fn_find_by_tags('artifact', p_all, p_any,
--                                                      p_none, false) f)
--
-- (no cast for 'subject'); false there, because the query says itself which
-- rows it reads. plan_cache_mode: the best plan depends on how many entities
-- the tags of this call have, from none to all of them. ROWS is a middle
-- value for the same reason (measured from 100 to 20000: no difference).
CREATE OR REPLACE FUNCTION lab.fn_find_by_tags(
    p_kind        text,
    p_all         text[] DEFAULT NULL,
    p_any         text[] DEFAULT NULL,
    p_none        text[] DEFAULT NULL,
    p_active_only boolean DEFAULT true
) RETURNS TABLE (entity_id text)
LANGUAGE plpgsql STABLE ROWS 1000 SET search_path = pg_catalog, pg_temp
SET plan_cache_mode = force_custom_plan AS $$
DECLARE
    v_n_all integer;     -- how many distinct tokens p_all, and p_any, have
    v_n_any integer;
    v_list  text[];      -- parallel arrays: token v_token[i] of list v_list[i] ('all', 'any'
    v_token text[];      -- or 'none') matches the registered tag v_tag[i]
    v_tag   text[];
    v_ids   text[];
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('event', 'artifact', 'subject', 'session', 'project') THEN
        RAISE EXCEPTION 'entity kind must be event, artifact, subject, session or project, got %',
            p_kind;
    END IF;

    -- The tokens, read as lab.fn_tag_match reads them, and the tags of each.
    WITH tok AS (
        SELECT DISTINCT v.list, lab.fn_canonical_tag(u.t) AS t
        FROM (VALUES ('all', p_all), ('any', p_any), ('none', p_none)) v(list, arr)
        CROSS JOIN LATERAL unnest(v.arr) u(t)
        WHERE btrim(u.t) <> ''
    ), hit AS (
        SELECT k.list, k.t, g.tag
        FROM tok k
        JOIN lab.tag g ON CASE WHEN k.t LIKE '%:*' THEN g.namespace = left(k.t, -2)
                               ELSE g.tag = k.t END
    )
    SELECT (SELECT count(*) FROM tok WHERE tok.list = 'all'),
           (SELECT count(*) FROM tok WHERE tok.list = 'any'),
           (SELECT array_agg(h.list ORDER BY h.list, h.t, h.tag) FROM hit h),
           (SELECT array_agg(h.t    ORDER BY h.list, h.t, h.tag) FROM hit h),
           (SELECT array_agg(h.tag  ORDER BY h.list, h.t, h.tag) FROM hit h)
    INTO v_n_all, v_n_any, v_list, v_token, v_tag;

    IF v_n_all > 0 OR v_n_any > 0 THEN
        -- Something must be carried, so only tagged entities can match (and
        -- an entity with a tag exists: the log's foreign keys).
        SELECT array_agg(m.entity_id) INTO v_ids
        FROM (SELECT c.entity_id
              FROM lab.tag_current c
              JOIN unnest(v_list, v_token, v_tag) h(list, token, tag) ON h.tag = c.tag
              WHERE c.entity_kind = p_kind AND c.tag = ANY (v_tag)
              GROUP BY c.entity_id
              HAVING count(DISTINCT h.token) FILTER (WHERE h.list = 'all') = v_n_all
                 AND (v_n_any = 0 OR count(*) FILTER (WHERE h.list = 'any') > 0)
                 AND count(*) FILTER (WHERE h.list = 'none') = 0) m;
        IF p_kind = 'event' AND p_active_only IS NOT FALSE THEN
            RETURN QUERY
            SELECT i.id FROM unnest(v_ids) i(id)
            JOIN lab.event_active e ON e.event_id = i.id::uuid ORDER BY 1;
        ELSIF p_kind = 'artifact' AND p_active_only IS NOT FALSE THEN
            RETURN QUERY
            SELECT i.id FROM unnest(v_ids) i(id)
            JOIN lab.artifact_active a ON a.artifact_id = i.id::uuid ORDER BY 1;
        ELSE
            RETURN QUERY
            SELECT i.id FROM unnest(v_ids) i(id) ORDER BY 1;
        END IF;
        RETURN;
    END IF;

    -- At most tags that must not be carried: every entity but those with one.
    SELECT array_agg(DISTINCT c.entity_id) INTO v_ids
    FROM lab.tag_current c
    WHERE c.entity_kind = p_kind AND c.tag = ANY (v_tag);
    IF p_kind = 'event' THEN
        RETURN QUERY
        SELECT e.event_id::text FROM lab.event e
        WHERE (p_active_only IS FALSE
               OR e.event_id IN (SELECT x.event_id FROM lab.event_active x))
          AND NOT EXISTS (SELECT 1 FROM unnest(v_ids) i(id) WHERE i.id::uuid = e.event_id)
        ORDER BY 1;
    ELSIF p_kind = 'artifact' THEN
        RETURN QUERY
        SELECT a.artifact_id::text FROM lab.artifact a
        WHERE (p_active_only IS FALSE
               OR a.artifact_id IN (SELECT x.artifact_id FROM lab.artifact_active x))
          AND NOT EXISTS (SELECT 1 FROM unnest(v_ids) i(id) WHERE i.id::uuid = a.artifact_id)
        ORDER BY 1;
    ELSIF p_kind = 'subject' THEN
        RETURN QUERY
        SELECT s.subject_id FROM lab.subject s
        WHERE NOT EXISTS (SELECT 1 FROM unnest(v_ids) i(id) WHERE i.id = s.subject_id)
        ORDER BY 1;
    ELSIF p_kind = 'session' THEN
        RETURN QUERY
        SELECT s.session_id::text FROM lab.session s
        WHERE NOT EXISTS (SELECT 1 FROM unnest(v_ids) i(id) WHERE i.id::uuid = s.session_id)
        ORDER BY 1;
    ELSE
        RETURN QUERY
        SELECT p.project_id::text FROM lab.project p
        WHERE NOT EXISTS (SELECT 1 FROM unnest(v_ids) i(id) WHERE i.id::uuid = p.project_id)
        ORDER BY 1;
    END IF;
END;
$$;

-- ---------------------------------------------------------------------------
-- People and logins
-- ---------------------------------------------------------------------------
-- The person whose lab.person.db_login is the login now connected, or NULL
-- when the login is mapped to nobody (a shared or service login). Clients
-- use it to resolve "current person" without asking, and trg_*_stamp_login
-- uses it to attribute a row whose client named no person.
CREATE OR REPLACE FUNCTION lab.fn_current_person() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT p.person_id FROM lab.person p WHERE p.db_login = session_user::text;
$$;

-- ---------------------------------------------------------------------------
-- Retraction
-- ---------------------------------------------------------------------------
-- Withdraw an event or artifact that should never have been recorded:
--
--     SELECT lab.fn_retract('event', '<event_id>', 'entered twice');
--
-- The row and everything that refers to it stay in the database; the
-- *_active views stop returning it. Retracting an event does not retract the
-- files it produced -- lab.fn_check_integrity reports them as
-- artifact_producer_retracted until each is retracted or re-pointed at the
-- right event. Returns the retraction_id.
CREATE OR REPLACE FUNCTION lab.fn_retract(
    p_kind   text,
    p_id     uuid,
    p_reason text,
    p_by     uuid DEFAULT NULL
) RETURNS bigint
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_out bigint;
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('event', 'artifact') THEN
        RAISE EXCEPTION 'only an event or an artifact can be retracted, got %', p_kind;
    END IF;
    IF p_id IS NULL THEN
        RAISE EXCEPTION 'an id is required';
    END IF;
    INSERT INTO lab.retraction (entity_kind, event_id, artifact_id, reason, retracted_by)
    VALUES (p_kind,
            CASE WHEN p_kind = 'event'    THEN p_id END,
            CASE WHEN p_kind = 'artifact' THEN p_id END,
            p_reason, p_by)
    RETURNING retraction_id INTO v_out;
    RETURN v_out;
END;
$$;

-- ---------------------------------------------------------------------------
-- Locking a project
-- ---------------------------------------------------------------------------
-- Lock a project, so that nothing in it can be changed until the lock is
-- removed (lab.fn_project_lock_guard), and remove the lock:
--
--     SELECT lab.fn_lock_project('<project_id>', 'published 2027-03');
--     SELECT lab.fn_unlock_project('<project_id>', 'a file was missing');
--
-- The note is optional. Each returns the lock_id of the row it appended to
-- lab.project_lock. A project that is locked already, or is not locked, is an
-- error. Any member may do either.
CREATE OR REPLACE FUNCTION lab.fn_lock_project(
    p_project_id uuid, p_note text DEFAULT NULL, p_by uuid DEFAULT NULL
) RETURNS bigint
LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    INSERT INTO lab.project_lock (project_id, op, note, set_by)
    VALUES (p_project_id, 'lock', p_note, p_by) RETURNING lock_id;
$$;

CREATE OR REPLACE FUNCTION lab.fn_unlock_project(
    p_project_id uuid, p_note text DEFAULT NULL, p_by uuid DEFAULT NULL
) RETURNS bigint
LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    INSERT INTO lab.project_lock (project_id, op, note, set_by)
    VALUES (p_project_id, 'unlock', p_note, p_by) RETURNING lock_id;
$$;

-- ---------------------------------------------------------------------------
-- User-defined variables: writes and simple reads
-- ---------------------------------------------------------------------------
-- Define a variable without setting it, and return its canonical name. A
-- variable that already exists is returned as is, provided the value type
-- and units asked for are the ones it has; otherwise this raises rather than
-- letting two meanings share a name.
CREATE OR REPLACE FUNCTION lab.fn_define_variable(
    p_name        text,
    p_value_type  text DEFAULT 'number',
    p_units       text DEFAULT NULL,
    p_label       text DEFAULT NULL,
    p_description text DEFAULT NULL,
    p_applies_to  text[] DEFAULT NULL,
    p_by          uuid DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_name  text := lab.fn_canonical_variable(p_name);
    v_units text := nullif(btrim(p_units), '');
    v_var   lab.variable%ROWTYPE;
BEGIN
    IF v_name IS NULL OR v_name = '' THEN
        RAISE EXCEPTION 'a variable name is required';
    END IF;
    IF v_name !~ '^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$' OR length(v_name) > 63 THEN
        RAISE EXCEPTION USING
            MESSAGE = format('"%s" is not a valid variable name', v_name),
            HINT    = 'Use words of the ASCII letters a-z, digits, _ or -, separated by single '
                      'spaces and starting with a letter, at most 63 characters: probe depth';
    END IF;
    SELECT v.* INTO v_var FROM lab.variable v WHERE v.name = v_name;
    IF NOT FOUND THEN
        INSERT INTO lab.variable (name, label, description, units, value_type, applies_to, created_by)
        VALUES (v_name, p_label, p_description, v_units, p_value_type,
                coalesce(p_applies_to, ARRAY['event','artifact','subject','session','project']),
                coalesce(p_by, lab.fn_current_person()))
        ON CONFLICT (name) DO NOTHING;
        IF FOUND THEN
            RETURN v_name;
        END IF;
        -- Another transaction defined it between the SELECT and the INSERT
        -- (the INSERT waited for it to commit): what it defined is compared
        -- like any existing definition, never taken unseen.
        SELECT v.* INTO v_var FROM lab.variable v WHERE v.name = v_name;
    END IF;
    IF v_var.value_type IS DISTINCT FROM p_value_type
       OR v_var.units IS DISTINCT FROM v_units THEN
        RAISE EXCEPTION USING
            MESSAGE = format('variable %s is already defined as a %s in %s; asked for a %s in %s',
                             v_name, v_var.value_type, coalesce(v_var.units, 'no units'),
                             coalesce(p_value_type, 'NULL'), coalesce(v_units, 'no units')),
            HINT    = 'Use the existing definition, or define a variable with another name.';
    END IF;
    RETURN v_name;
END;
$$;

-- The one write entry point for variables, used by every client. Exactly one
-- of p_number / p_text is given:
--
--     SELECT lab.fn_set_variable('session', '<session_id>', 'Probe Depth', 1200,
--                                p_units => 'um', p_label => 'Probe Depth',
--                                p_description => 'Depth of the probe tip below the pia');
--     SELECT lab.fn_set_variable('subject', 'SUBJ-ID-0421', 'housing', p_text => 'pair');
--     SELECT lab.fn_set_variable('session', '<session_id>', 'probe depth', 1350);  -- an update
--
-- p_kind is event, artifact, subject, session or project and p_id that
-- entity's id as text. The name is canonicalised (lab.fn_canonical_variable).
-- A variable used for the first time is defined on the spot, as a number or
-- as text according to which value was given, with the units, label and
-- description supplied; for a variable that already exists those three are
-- not changed by this call (edit lab.variable), and units that differ from
-- the definition are an error, so a value in millimetres cannot be filed
-- under a variable recorded in micrometres. Setting a variable again appends
-- a row -- that is an update -- and lab.variable_current shows the latest.
-- Returns the value_id of the row written.
CREATE OR REPLACE FUNCTION lab.fn_set_variable(
    p_kind        text,
    p_id          text,
    p_name        text,
    p_number      numeric DEFAULT NULL,
    p_text        text DEFAULT NULL,
    p_units       text DEFAULT NULL,
    p_label       text DEFAULT NULL,
    p_description text DEFAULT NULL,
    p_note        text DEFAULT NULL,
    p_by          uuid DEFAULT NULL
) RETURNS bigint
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_name  text := lab.fn_canonical_variable(p_name);
    v_units text := nullif(btrim(p_units), '');
    v_var   lab.variable%ROWTYPE;
    v_uuid  uuid;
    v_out   bigint;
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('event', 'artifact', 'subject', 'session', 'project') THEN
        RAISE EXCEPTION 'entity kind must be event, artifact, subject, session or project, got %',
            p_kind;
    END IF;
    IF p_id IS NULL THEN
        RAISE EXCEPTION 'an entity id is required';
    END IF;
    IF v_name IS NULL OR v_name = '' THEN
        RAISE EXCEPTION 'a variable name is required';
    END IF;
    IF num_nonnulls(p_number, p_text) <> 1 THEN
        RAISE EXCEPTION USING
            MESSAGE = format('variable %s needs exactly one value: a number or a string', v_name),
            HINT    = 'To clear a variable use lab.fn_unset_variable.';
    END IF;
    IF p_kind <> 'subject' THEN
        v_uuid := p_id::uuid;
    END IF;

    -- The units are compared under the lock trg_variable_value_policy takes
    -- (shared, per variable), so that an edit of the definition cannot come
    -- between the comparison and the value.
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock_shared(hashtextextended(
        concat_ws(':', 'lab.variable_definition', v_name), 0));
    SELECT v.* INTO v_var FROM lab.variable v WHERE v.name = v_name;
    IF NOT FOUND THEN
        -- A first writer defines it. Another may have defined it meanwhile:
        -- lab.fn_define_variable then compares the value type and units
        -- asked for with that definition, and so does the check below.
        PERFORM lab.fn_define_variable(
            v_name, CASE WHEN p_number IS NOT NULL THEN 'number' ELSE 'text' END,
            v_units, p_label, p_description, NULL, p_by);
        SELECT v.* INTO v_var FROM lab.variable v WHERE v.name = v_name;
    END IF;
    IF v_var.retired_at IS NOT NULL THEN
        RAISE EXCEPTION 'variable % was retired at % and takes no new values',
            v_name, v_var.retired_at;
    END IF;
    IF v_units IS NOT NULL AND v_units IS DISTINCT FROM v_var.units THEN
        RAISE EXCEPTION USING
            MESSAGE = format('variable %s is recorded in %s, not in %s',
                             v_name, coalesce(v_var.units, 'no units'), v_units),
            HINT    = 'Convert the value, or define a separate variable for the other units.';
    END IF;
    IF v_var.value_type = 'number' AND p_number IS NULL THEN
        RAISE EXCEPTION 'variable % holds a number; pass p_number', v_name;
    END IF;
    IF v_var.value_type = 'text' AND p_text IS NULL THEN
        RAISE EXCEPTION 'variable % holds text; pass p_text', v_name;
    END IF;

    INSERT INTO lab.variable_value (entity_kind, event_id, artifact_id, subject_id, session_id,
                                    project_id, variable, op, value_num, value_text, note, set_by)
    VALUES (p_kind,
            CASE WHEN p_kind = 'event'    THEN v_uuid END,
            CASE WHEN p_kind = 'artifact' THEN v_uuid END,
            CASE WHEN p_kind = 'subject'  THEN p_id END,
            CASE WHEN p_kind = 'session'  THEN v_uuid END,
            CASE WHEN p_kind = 'project'  THEN v_uuid END,
            v_name, 'set', p_number, p_text, p_note, coalesce(p_by, lab.fn_current_person()))
    RETURNING value_id INTO v_out;
    RETURN v_out;
END;
$$;

-- Clear a variable on an entity: appends an 'unset' row, after which the
-- entity has no current value for it. The earlier values stay in the log.
CREATE OR REPLACE FUNCTION lab.fn_unset_variable(
    p_kind text,
    p_id   text,
    p_name text,
    p_note text DEFAULT NULL,
    p_by   uuid DEFAULT NULL
) RETURNS bigint
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_uuid uuid;
    v_out  bigint;
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('event', 'artifact', 'subject', 'session', 'project') THEN
        RAISE EXCEPTION 'entity kind must be event, artifact, subject, session or project, got %',
            p_kind;
    END IF;
    IF p_id IS NULL THEN
        RAISE EXCEPTION 'an entity id is required';
    END IF;
    IF p_kind <> 'subject' THEN
        v_uuid := p_id::uuid;
    END IF;
    INSERT INTO lab.variable_value (entity_kind, event_id, artifact_id, subject_id, session_id,
                                    project_id, variable, op, note, set_by)
    VALUES (p_kind,
            CASE WHEN p_kind = 'event'    THEN v_uuid END,
            CASE WHEN p_kind = 'artifact' THEN v_uuid END,
            CASE WHEN p_kind = 'subject'  THEN p_id END,
            CASE WHEN p_kind = 'session'  THEN v_uuid END,
            CASE WHEN p_kind = 'project'  THEN v_uuid END,
            p_name, 'unset', p_note, coalesce(p_by, lab.fn_current_person()))
    RETURNING value_id INTO v_out;
    RETURN v_out;
END;
$$;

-- The current value of one variable on one entity, for use in an ordinary
-- query -- NULL when the entity has no current value for it:
--
--     SELECT s.session_id, s.label,
--            lab.fn_variable_number('session', s.session_id::text, 'probe depth') AS probe_depth_um
--     FROM lab.session s;
--
-- fn_variable_number is the number (NULL for a text variable);
-- fn_variable_text is the value as text, whichever kind it is.
CREATE OR REPLACE FUNCTION lab.fn_variable_number(p_kind text, p_id text, p_name text)
RETURNS numeric
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT c.value_num FROM lab.variable_current c
    WHERE c.entity_kind = p_kind
      AND c.entity_id = CASE WHEN p_kind IN ('event', 'artifact', 'session', 'project')
                             THEN p_id::uuid::text ELSE p_id END
      AND c.variable = lab.fn_canonical_variable(p_name);
$$;

CREATE OR REPLACE FUNCTION lab.fn_variable_text(p_kind text, p_id text, p_name text)
RETURNS text
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT c.value FROM lab.variable_current c
    WHERE c.entity_kind = p_kind
      AND c.entity_id = CASE WHEN p_kind IN ('event', 'artifact', 'session', 'project')
                             THEN p_id::uuid::text ELSE p_id END
      AND c.variable = lab.fn_canonical_variable(p_name);
$$;

-- Copy the current variables of an event or artifact onto another row of
-- the same kind, keeping each value's set_at and set_by: the value was not
-- changed by being carried, so its "last updated" must not move. Called by
-- trg_*_carry_variables for a correction (the successor is new and has
-- none), and by the clients when a file is copied or moved (the row of the
-- file at its new place). With p_skip_existing, a variable the new row
-- already has a current value for is left as it is, whatever that value:
-- nothing is overwritten. Returns the number of values copied.
CREATE OR REPLACE FUNCTION lab.fn_carry_variables(p_kind text, p_old_id uuid, p_new_id uuid,
                                                  p_skip_existing boolean DEFAULT false)
RETURNS integer
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_n integer;
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('event', 'artifact') THEN
        RAISE EXCEPTION 'variables are carried forward for events and artifacts only, got %', p_kind;
    END IF;
    IF p_skip_existing IS NULL THEN
        RAISE EXCEPTION 'p_skip_existing must be true or false, not NULL';
    END IF;
    INSERT INTO lab.variable_value (entity_kind, event_id, artifact_id, variable, op,
                                    value_num, value_text, note, set_at, set_by)
    SELECT p_kind,
           CASE WHEN p_kind = 'event'    THEN p_new_id END,
           CASE WHEN p_kind = 'artifact' THEN p_new_id END,
           c.variable, 'set', c.value_num, c.value_text,
           format('carried forward from %s', p_old_id), c.set_at, c.set_by
    FROM lab.variable_current c
    WHERE c.entity_kind = p_kind AND c.entity_id = p_old_id::text
      AND NOT (p_skip_existing AND EXISTS (
              SELECT 1 FROM lab.variable_current n
              WHERE n.entity_kind = p_kind AND n.entity_id = p_new_id::text
                AND n.variable = c.variable))
    ORDER BY c.value_id;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RETURN v_n;
END;
$$;

-- ---------------------------------------------------------------------------
-- Forms: value rules, definitions, writes and reads
-- ---------------------------------------------------------------------------
-- Values reach these functions as the text the user typed and are stored as
-- that text: a number is accepted only when it is already in the one form
-- PostgreSQL's numeric gives back unchanged, so '1.50' is stored and shown as
-- 1.50, and '1e3', '.5', '+1', '007' or '1,5' are refused with the reason
-- rather than rewritten into something the user did not type.

-- A plain decimal number, written the way numeric::text writes it, with no
-- more digits than numeric holds (131072 before the point, 16383 after):
-- a longer one is not a number that can be stored, so it is false here
-- rather than an error.
CREATE OR REPLACE FUNCTION lab.fn_form_number_ok(p_value text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE WHEN p_value ~ '^-?(0|[1-9][0-9]*)(\.[0-9]+)?$'
                     AND length(split_part(ltrim(p_value, '-'), '.', 1)) <= 131072
                     AND length(split_part(p_value, '.', 2)) <= 16383
                THEN p_value::numeric::text = p_value
                ELSE false END;
$$;

-- A whole number, written the same way: a plain number with no point.
CREATE OR REPLACE FUNCTION lab.fn_form_integer_ok(p_value text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT p_value ~ '^-?(0|[1-9][0-9]*)$' AND lab.fn_form_number_ok(p_value);
$$;

-- The spreadsheet-formula rule, its one definition: what is wrong with a
-- text that a spreadsheet opening the CSV would run as a formula, or NULL
-- when nothing is. Such a text starts with "=", "@", a tab or a carriage
-- return, or with "+" or "-" and is not a plain number
-- (lab.fn_form_number_ok: -3 and -0.25 are fine). It is refused, never
-- rewritten. Applied to text values, choice options, the note and the
-- session label of an entry.
CREATE OR REPLACE FUNCTION lab.fn_formula_problem(p_text text) RETURNS text
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE
        WHEN left(p_text, 1) IN ('=', '@', chr(9), chr(13))
             OR (left(p_text, 1) IN ('+', '-') AND NOT lab.fn_form_number_ok(p_text))
        THEN format('starts with %s%s, which a spreadsheet opening the CSV would run as a '
                    'formula: start it with another character',
                    CASE left(p_text, 1) WHEN chr(9) THEN 'a tab'
                                         WHEN chr(13) THEN 'a carriage return'
                                         ELSE '"' || left(p_text, 1) || '"' END,
                    CASE WHEN left(p_text, 1) IN ('+', '-') THEN ' and is not a plain number'
                         ELSE '' END)
    END;
$$;

-- What is wrong with one non-blank value of one form field, or NULL when it
-- is acceptable. p_field is the field's object in the form definition. A date
-- and a date and time are held to the range of every other one in the database
-- (lab.fn_date_in_range, lab.fn_time_in_range: a date and time by the instant
-- its offset makes it, in UTC); the forms page repeats that check.
CREATE OR REPLACE FUNCTION lab.fn_form_value_problem(p_field jsonb, p_value text)
RETURNS text
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_widget text := p_field->>'widget';
    v_ok     boolean;
BEGIN
    IF v_widget IN ('number', 'integer') THEN
        IF v_widget = 'number' AND NOT lab.fn_form_number_ok(p_value) THEN
            RETURN format('"%s" is not a plain decimal number: write it like 12, -3 or 0.25 '
                          '(no exponent, leading zeros, "+", spaces or thousands separators)',
                          p_value);
        END IF;
        IF v_widget = 'integer' AND NOT lab.fn_form_integer_ok(p_value) THEN
            RETURN format('"%s" is not a whole number: write it like 12 or -3', p_value);
        END IF;
        IF p_field ? 'min' AND p_value::numeric < (p_field->>'min')::numeric THEN
            RETURN format('%s is below the minimum, %s', p_value, p_field->>'min');
        END IF;
        IF p_field ? 'max' AND p_value::numeric > (p_field->>'max')::numeric THEN
            RETURN format('%s is above the maximum, %s', p_value, p_field->>'max');
        END IF;
        RETURN NULL;
    ELSIF v_widget IN ('text', 'longtext') THEN
        IF v_widget = 'text' AND p_value ~ '[\r\n]' THEN
            RETURN 'must be a single line';
        END IF;
        RETURN lab.fn_formula_problem(p_value);
    ELSIF v_widget = 'choice' THEN
        IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p_field->'options') o
                       WHERE o.value->>'value' = p_value) THEN
            RETURN format('"%s" is not one of the choices (%s)', p_value,
                          (SELECT string_agg(o.value->>'value', ', ' ORDER BY o.n)
                           FROM jsonb_array_elements(p_field->'options') WITH ORDINALITY o(value, n)));
        END IF;
        RETURN NULL;
    ELSIF v_widget = 'yesno' THEN
        IF p_value NOT IN ('yes', 'no') THEN
            RETURN format('"%s" is not yes or no', p_value);
        END IF;
        RETURN NULL;
    ELSIF v_widget = 'date' THEN
        v_ok := p_value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$';
        IF v_ok THEN
            BEGIN
                v_ok := to_char(p_value::date, 'YYYY-MM-DD') = p_value;
            EXCEPTION WHEN OTHERS THEN
                v_ok := false;
            END;
        END IF;
        IF NOT v_ok THEN
            RETURN format('"%s" is not a date written YYYY-MM-DD', p_value);
        END IF;
        IF NOT lab.fn_date_in_range(p_value::date) THEN
            RETURN format('must lie from 1990-01-01 up to, not including, 2200-01-01 (got %s)',
                          p_value);
        END IF;
        RETURN NULL;
    ELSIF v_widget = 'time' THEN
        IF p_value !~ '^([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$' THEN
            RETURN format('"%s" is not a time written HH:MM or HH:MM:SS (24-hour)', p_value);
        END IF;
        RETURN NULL;
    ELSIF v_widget = 'datetime' THEN
        v_ok := p_value ~ ('^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]'
                           '(:[0-5][0-9](\.[0-9]{1,6})?)?(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])$');
        IF v_ok THEN
            BEGIN
                v_ok := to_char(left(p_value, 10)::date, 'YYYY-MM-DD') = left(p_value, 10)
                        AND p_value::timestamptz IS NOT NULL;
            EXCEPTION WHEN OTHERS THEN
                v_ok := false;
            END;
        END IF;
        IF NOT v_ok THEN
            RETURN format('"%s" is not a date and time with its UTC offset, written like '
                          '2026-11-14T09:30-05:00', p_value);
        END IF;
        IF NOT lab.fn_time_in_range(p_value::timestamptz) THEN
            RETURN format('must lie from 1990-01-01 up to, not including, 2200-01-01, in UTC '
                          '(got %s)', p_value);
        END IF;
        RETURN NULL;
    END IF;
    RETURN format('fields of widget %s take no value', coalesce(v_widget, 'NULL'));
END;
$$;

-- What is wrong with a form definition, one row per problem in the order
-- found; no rows means it can be published. The definition (format 1):
--
--   {"format": 1,
--    "header":   [{"item": "species"}, {"item": "latest_weight"},
--                 {"variable": "baseline weight", "source": "subject"}, ...],
--    "sections": [{"title": "Recording",
--                  "fields": [{"widget": "number", "variable": "probe depth",
--                              "label": "Probe depth", "units": "um",
--                              "required": true, "min": "0", "max": "6000",
--                              "help": "...", "show_previous": true},
--                             {"widget": "number", "variable": "weight", "units": "g",
--                              "body_weight": true},
--                             {"widget": "choice", "variable": "hemisphere",
--                              "options": [{"value": "L"}, {"value": "R", "label": "Right"}]},
--                             {"widget": "instruction", "text": "..."}]}],
--    "tags":     ["topic:perceptual_learning", "tag:baseline_training"]}
--
-- design_docs/forms.md describes every key. "body_weight": true marks the one
-- field (number or whole number, units g: never kg) that is the subject's body
-- weight, which the forms page compares with its baseline weight; at most one
-- field of a definition is marked. "tags" are the tags every entry
-- made on the version is given (lab.fn_record_observation): each written
-- canonically and one that could be put on an event (lab.fn_tag_problem),
-- none twice, and one at most of a single-valued namespace. With p_strict a
-- tag must be registered, as it is once lab.fn_publish_form has run;
-- without, a tag new to an open namespace is fine. Each field that takes a value is
-- bound to a variable (lab.variable), which holds a number for the number and
-- integer widgets and text for the others. With p_strict every bound
-- variable must already be defined for events, as it is once
-- lab.fn_publish_form has run; without, a variable that does not exist yet is
-- fine (lab.fn_publish_form defines it), which is how a client checks a draft.
CREATE OR REPLACE FUNCTION lab.fn_form_definition_problems(p_def jsonb, p_strict boolean DEFAULT false)
RETURNS TABLE (ord integer, path text, problem text)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    c_widgets    constant text[] := ARRAY['number','integer','text','longtext','choice','yesno',
                                          'date','time','datetime','heading','instruction'];
    c_items      constant text[] := ARRAY['project','members','species','sex','strain','genotype',
                                          'date_of_birth','age','source','subject_notes','tags',
                                          'latest_weight','endpoint','last_surgery','last_entry'];
    c_field_keys constant text[] := ARRAY['widget','variable','label','units','required','min',
                                          'max','options','help','show_previous','text',
                                          'body_weight'];
    v_n      integer := 0;
    v_sec    jsonb;
    v_si     bigint;
    v_fld    jsonb;
    v_fi     bigint;
    v_p      text;
    v_widget text;
    v_var    text;
    v_type   text;
    v_row    lab.variable%ROWTYPE;
    v_fields text[] := '{}';
    v_data   integer := 0;
    v_key    text;
    v_opt    jsonb;
    v_vals   text[];
    v_item   jsonb;
    v_hi     bigint;
    v_hseen  text[] := '{}';
    v_hkey   text;
    v_src    text;
    v_tag    text;
    v_tns    text;
    v_msg    text;
    v_tseen  text[] := '{}';
    v_nsseen text[] := '{}';
    v_bw     text;
BEGIN
    IF p_def IS NULL OR jsonb_typeof(p_def) <> 'object' THEN
        v_n := v_n + 1; ord := v_n; path := 'definition';
        problem := 'must be a JSON object'; RETURN NEXT;
        RETURN;
    END IF;
    FOR v_key IN SELECT k FROM jsonb_object_keys(p_def) k ORDER BY k LOOP
        IF v_key NOT IN ('format', 'header', 'sections', 'tags') THEN
            v_n := v_n + 1; ord := v_n; path := v_key;
            problem := 'is not a key of a form definition'; RETURN NEXT;
        END IF;
    END LOOP;
    IF p_def->'format' IS DISTINCT FROM '1'::jsonb THEN
        v_n := v_n + 1; ord := v_n; path := 'format';
        problem := 'must be 1'; RETURN NEXT;
    END IF;
    IF (CASE WHEN jsonb_typeof(p_def->'sections') = 'array'
             THEN jsonb_array_length(p_def->'sections') = 0 ELSE true END) THEN
        v_n := v_n + 1; ord := v_n; path := 'sections';
        problem := 'must be a list of at least one section'; RETURN NEXT;
        RETURN;
    END IF;

    FOR v_sec, v_si IN SELECT s.value, s.n
                       FROM jsonb_array_elements(p_def->'sections') WITH ORDINALITY s(value, n) LOOP
        v_p := format('section %s', v_si);
        IF jsonb_typeof(v_sec) <> 'object' THEN
            v_n := v_n + 1; ord := v_n; path := v_p;
            problem := 'must be an object with a title and fields'; RETURN NEXT;
            CONTINUE;
        END IF;
        FOR v_key IN SELECT k FROM jsonb_object_keys(v_sec) k ORDER BY k LOOP
            IF v_key NOT IN ('title', 'fields') THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := format('%s is not a key of a section', v_key); RETURN NEXT;
            END IF;
        END LOOP;
        IF v_sec ? 'title' AND jsonb_typeof(v_sec->'title') <> 'string' THEN
            v_n := v_n + 1; ord := v_n; path := v_p;
            problem := 'title must be text'; RETURN NEXT;
        END IF;
        IF jsonb_typeof(v_sec->'fields') IS DISTINCT FROM 'array' THEN
            v_n := v_n + 1; ord := v_n; path := v_p;
            problem := 'fields must be a list'; RETURN NEXT;
            CONTINUE;
        END IF;

        FOR v_fld, v_fi IN SELECT f.value, f.n
                           FROM jsonb_array_elements(v_sec->'fields') WITH ORDINALITY f(value, n) LOOP
            v_p := format('section %s field %s', v_si, v_fi);
            IF jsonb_typeof(v_fld) <> 'object' THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := 'must be an object'; RETURN NEXT;
                CONTINUE;
            END IF;
            FOR v_key IN SELECT k FROM jsonb_object_keys(v_fld) k ORDER BY k LOOP
                IF NOT (v_key = ANY (c_field_keys)) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('%s is not a key of a field', v_key); RETURN NEXT;
                END IF;
            END LOOP;
            v_widget := CASE WHEN jsonb_typeof(v_fld->'widget') = 'string' THEN v_fld->>'widget' END;
            IF v_widget IS NULL OR NOT (v_widget = ANY (c_widgets)) THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := format('widget must be one of %s', array_to_string(c_widgets, ', '));
                RETURN NEXT;
                CONTINUE;
            END IF;
            FOREACH v_key IN ARRAY ARRAY['label', 'units', 'help', 'text', 'min', 'max'] LOOP
                IF v_fld ? v_key AND jsonb_typeof(v_fld->v_key) <> 'string' THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('%s must be text (a JSON string)', v_key); RETURN NEXT;
                END IF;
            END LOOP;
            FOREACH v_key IN ARRAY ARRAY['required', 'show_previous', 'body_weight'] LOOP
                IF v_fld ? v_key AND jsonb_typeof(v_fld->v_key) <> 'boolean' THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('%s must be true or false', v_key); RETURN NEXT;
                END IF;
            END LOOP;

            IF v_widget IN ('heading', 'instruction') THEN
                IF jsonb_typeof(v_fld->'text') IS DISTINCT FROM 'string'
                   OR btrim(v_fld->>'text') = '' THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('a %s needs its text', v_widget); RETURN NEXT;
                END IF;
                FOREACH v_key IN ARRAY ARRAY['variable', 'units', 'required', 'min', 'max',
                                             'options', 'show_previous', 'body_weight'] LOOP
                    IF v_fld ? v_key THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('a %s takes no %s', v_widget, v_key); RETURN NEXT;
                    END IF;
                END LOOP;
                CONTINUE;
            END IF;

            -- A field that takes a value.
            v_data := v_data + 1;
            IF v_fld ? 'text' THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := 'text is for headings and instructions; use label or help'; RETURN NEXT;
            END IF;
            v_var := CASE WHEN jsonb_typeof(v_fld->'variable') = 'string' THEN v_fld->>'variable' END;
            IF v_var IS NULL THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := 'needs a variable, the name its values are stored under'; RETURN NEXT;
            ELSE
                v_p := format('section %s field %s (%s)', v_si, v_fi, v_var);
                -- Validity first, so that a spelling is suggested only when it is one.
                IF lab.fn_canonical_variable(v_var) !~ '^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$'
                        OR length(lab.fn_canonical_variable(v_var)) > 63 THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'a variable name is words of the ASCII letters a-z, digits, _ or -, '
                               'separated by single spaces and starting with a letter, at most 63 '
                               'characters';
                    RETURN NEXT;
                ELSIF v_var <> lab.fn_canonical_variable(v_var) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('write the variable name as "%s"',
                                      lab.fn_canonical_variable(v_var));
                    RETURN NEXT;
                ELSIF v_var = 'entry note' THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'entry note is reserved for the note every entry has'; RETURN NEXT;
                ELSIF v_var = ANY (v_fields) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'the variable is already a field of this form'; RETURN NEXT;
                END IF;
                v_fields := v_fields || v_var;
            END IF;
            IF v_fld ? 'label' AND btrim(v_fld->>'label') = '' THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := 'label must not be blank (leave it out to use the variable''s label)';
                RETURN NEXT;
            END IF;
            v_type := CASE WHEN v_widget IN ('number', 'integer') THEN 'number' ELSE 'text' END;

            IF v_fld ? 'units' THEN
                IF v_type <> 'number' THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('a %s field takes no units', v_widget); RETURN NEXT;
                ELSIF jsonb_typeof(v_fld->'units') = 'string'
                      AND (v_fld->>'units' = '' OR v_fld->>'units' <> btrim(v_fld->>'units')) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'units must not be blank or have surrounding spaces'; RETURN NEXT;
                END IF;
            END IF;
            FOREACH v_key IN ARRAY ARRAY['min', 'max'] LOOP
                IF v_fld ? v_key AND jsonb_typeof(v_fld->v_key) = 'string' THEN
                    IF v_type <> 'number' THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('a %s field takes no %s', v_widget, v_key); RETURN NEXT;
                    ELSIF (v_widget = 'number' AND NOT lab.fn_form_number_ok(v_fld->>v_key))
                          OR (v_widget = 'integer' AND NOT lab.fn_form_integer_ok(v_fld->>v_key)) THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('%s "%s" is not a %s', v_key, v_fld->>v_key,
                                          CASE v_widget WHEN 'integer' THEN 'whole number'
                                                        ELSE 'plain decimal number' END);
                        RETURN NEXT;
                    END IF;
                END IF;
            END LOOP;
            IF v_type = 'number' AND jsonb_typeof(v_fld->'min') = 'string'
               AND jsonb_typeof(v_fld->'max') = 'string'
               AND lab.fn_form_number_ok(v_fld->>'min') AND lab.fn_form_number_ok(v_fld->>'max')
               AND (v_fld->>'min')::numeric > (v_fld->>'max')::numeric THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := 'min is greater than max'; RETURN NEXT;
            END IF;
            -- The subject's body weight: one field, a number in g (never kg).
            IF v_fld->'body_weight' = 'true'::jsonb THEN
                IF v_type <> 'number' THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('a %s field cannot be the body weight; only a number or '
                                      'whole-number field can', v_widget);
                    RETURN NEXT;
                ELSIF (v_fld->>'units') IS DISTINCT FROM 'g' THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'the body weight field needs units g'; RETURN NEXT;
                END IF;
                IF v_bw IS NOT NULL THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('%s is already the body weight; only one field can be',
                                      v_bw);
                    RETURN NEXT;
                ELSE
                    v_bw := v_p;
                END IF;
            END IF;

            IF v_widget = 'choice' THEN
                IF (CASE WHEN jsonb_typeof(v_fld->'options') = 'array'
                         THEN jsonb_array_length(v_fld->'options') = 0 ELSE true END) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'a choice needs a list of options'; RETURN NEXT;
                ELSE
                    v_vals := '{}';
                    FOR v_opt IN SELECT o.value FROM jsonb_array_elements(v_fld->'options') o LOOP
                        IF jsonb_typeof(v_opt) <> 'object'
                           OR jsonb_typeof(v_opt->'value') IS DISTINCT FROM 'string'
                           OR (v_opt ? 'label' AND jsonb_typeof(v_opt->'label') <> 'string')
                           OR EXISTS (SELECT 1 FROM jsonb_object_keys(v_opt) k
                                      WHERE k NOT IN ('value', 'label')) THEN
                            v_n := v_n + 1; ord := v_n; path := v_p;
                            problem := 'each option is {"value": text, "label": text (optional)}';
                            RETURN NEXT;
                        ELSIF v_opt->>'value' = '' OR v_opt->>'value' <> btrim(v_opt->>'value')
                              OR v_opt->>'value' ~ '[\r\n]' THEN
                            v_n := v_n + 1; ord := v_n; path := v_p;
                            problem := format('option "%s" must be one line, not blank and without '
                                              'surrounding spaces', v_opt->>'value');
                            RETURN NEXT;
                        ELSIF lab.fn_formula_problem(v_opt->>'value') IS NOT NULL THEN
                            v_n := v_n + 1; ord := v_n; path := v_p;
                            problem := format('option "%s" %s', v_opt->>'value',
                                              lab.fn_formula_problem(v_opt->>'value'));
                            RETURN NEXT;
                        ELSIF v_opt->>'value' = ANY (v_vals) THEN
                            v_n := v_n + 1; ord := v_n; path := v_p;
                            problem := format('option "%s" is listed twice', v_opt->>'value');
                            RETURN NEXT;
                        ELSE
                            v_vals := v_vals || (v_opt->>'value');
                        END IF;
                    END LOOP;
                END IF;
            ELSIF v_fld ? 'options' THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := format('a %s field takes no options', v_widget); RETURN NEXT;
            END IF;

            IF v_var IS NOT NULL AND v_var = lab.fn_canonical_variable(v_var) THEN
                SELECT v.* INTO v_row FROM lab.variable v WHERE v.name = v_var;
                IF FOUND THEN
                    IF v_row.value_type <> v_type THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('variable %s holds %s, so it cannot be a %s field: '
                                          'store this field under a new variable',
                                          v_var, CASE v_row.value_type WHEN 'number' THEN 'numbers'
                                                      ELSE 'text' END, v_widget);
                        RETURN NEXT;
                    END IF;
                    IF v_fld ? 'units' AND (v_fld->>'units') IS DISTINCT FROM v_row.units THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('variable %s is recorded in %s, not in %s: for another '
                                          'unit, store the field under a new variable', v_var,
                                          coalesce(v_row.units, 'no units'), v_fld->>'units');
                        -- a name for it, when the units make a valid one ("pupil size um")
                        v_msg := lab.fn_canonical_variable(concat_ws(' ', v_var, v_fld->>'units'));
                        IF v_msg ~ '^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$' AND length(v_msg) <= 63 THEN
                            problem := format('%s, such as %s', problem, v_msg);
                        END IF;
                        RETURN NEXT;
                    END IF;
                    IF v_row.retired_at IS NOT NULL THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('variable %s is retired', v_var); RETURN NEXT;
                    END IF;
                    IF p_strict AND NOT ('event' = ANY (v_row.applies_to)) THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('variable %s is not defined for events', v_var);
                        RETURN NEXT;
                    END IF;
                ELSIF p_strict THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('variable %s is not defined', v_var); RETURN NEXT;
                END IF;
            END IF;
        END LOOP;
    END LOOP;

    IF v_data = 0 THEN
        v_n := v_n + 1; ord := v_n; path := 'sections';
        problem := 'the form has no field to fill in'; RETURN NEXT;
    END IF;

    -- The tags every entry made on this version is given.
    IF p_def ? 'tags' THEN
        IF jsonb_typeof(p_def->'tags') <> 'array' THEN
            v_n := v_n + 1; ord := v_n; path := 'tags';
            problem := 'must be a list of tags'; RETURN NEXT;
        ELSE
            FOR v_item, v_hi IN SELECT t.value, t.n
                                FROM jsonb_array_elements(p_def->'tags') WITH ORDINALITY t(value, n) LOOP
                v_p := format('tag %s', v_hi);
                IF jsonb_typeof(v_item) <> 'string' THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'must be text (a JSON string)'; RETURN NEXT;
                    CONTINUE;
                END IF;
                v_tag := v_item #>> '{}';
                v_p := format('tag %s (%s)', v_hi, v_tag);
                v_msg := lab.fn_tag_problem('event', v_tag);
                IF v_msg IS NOT NULL THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := v_msg; RETURN NEXT;
                    CONTINUE;
                END IF;
                IF v_tag <> lab.fn_canonical_tag(v_tag) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('write the tag as "%s"', lab.fn_canonical_tag(v_tag));
                    RETURN NEXT;
                    CONTINUE;
                END IF;
                IF v_tag = ANY (v_tseen) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'is listed twice'; RETURN NEXT;
                    CONTINUE;
                END IF;
                v_tseen := v_tseen || v_tag;
                IF p_strict AND NOT EXISTS (SELECT 1 FROM lab.tag t WHERE t.tag = v_tag) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('tag %s is not registered', v_tag); RETURN NEXT;
                END IF;
                v_tns := split_part(v_tag, ':', 1);
                IF EXISTS (SELECT 1 FROM lab.tag_namespace n
                           WHERE n.namespace = v_tns AND n.cardinality = 'single') THEN
                    IF v_tns = ANY (v_nsseen) THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('namespace %s allows one tag on an entry, and the '
                                          'form already has one', v_tns);
                        RETURN NEXT;
                    END IF;
                    v_nsseen := v_nsseen || v_tns;
                END IF;
            END LOOP;
        END IF;
    END IF;

    -- What the designer puts at the top of the form.
    IF p_def ? 'header' THEN
        IF jsonb_typeof(p_def->'header') <> 'array' THEN
            v_n := v_n + 1; ord := v_n; path := 'header';
            problem := 'must be a list'; RETURN NEXT;
            RETURN;
        END IF;
        FOR v_item, v_hi IN SELECT h.value, h.n
                            FROM jsonb_array_elements(p_def->'header') WITH ORDINALITY h(value, n) LOOP
            v_p := format('header %s', v_hi);
            IF jsonb_typeof(v_item) <> 'object' THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := 'must be an object'; RETURN NEXT;
                CONTINUE;
            END IF;
            IF v_item ? 'item' THEN
                IF EXISTS (SELECT 1 FROM jsonb_object_keys(v_item) k WHERE k <> 'item')
                   OR jsonb_typeof(v_item->'item') <> 'string'
                   OR NOT ((v_item->>'item') = ANY (c_items)) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := format('an info item is {"item": one of %s}',
                                      array_to_string(c_items, ', '));
                    RETURN NEXT;
                    CONTINUE;
                END IF;
                v_hkey := 'item:' || (v_item->>'item');
            ELSE
                IF EXISTS (SELECT 1 FROM jsonb_object_keys(v_item) k
                           WHERE k NOT IN ('variable', 'source', 'label'))
                   OR jsonb_typeof(v_item->'variable') IS DISTINCT FROM 'string'
                   OR jsonb_typeof(v_item->'source') IS DISTINCT FROM 'string'
                   OR (v_item ? 'label' AND (jsonb_typeof(v_item->'label') <> 'string'
                                             OR btrim(v_item->>'label') = '')) THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'a variable item is {"variable": name, "source": subject, project '
                               'or previous_entry, "label": text (optional)}';
                    RETURN NEXT;
                    CONTINUE;
                END IF;
                v_var := v_item->>'variable';
                v_src := v_item->>'source';
                v_p := format('header %s (%s)', v_hi, v_var);
                v_hkey := 'variable:' || v_src || ':' || v_var;
                IF v_src NOT IN ('subject', 'project', 'previous_entry') THEN
                    v_n := v_n + 1; ord := v_n; path := v_p;
                    problem := 'source must be subject, project or previous_entry'; RETURN NEXT;
                ELSIF v_src = 'previous_entry' THEN
                    IF NOT (v_var = ANY (v_fields)) AND v_var <> 'entry note' THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := 'a value from the previous entry must be a field of this form '
                                   '(or entry note)';
                        RETURN NEXT;
                    END IF;
                ELSE
                    SELECT v.* INTO v_row FROM lab.variable v WHERE v.name = v_var;
                    IF NOT FOUND THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('variable %s is not defined', v_var); RETURN NEXT;
                    ELSIF NOT (v_src = ANY (v_row.applies_to)) THEN
                        v_n := v_n + 1; ord := v_n; path := v_p;
                        problem := format('variable %s applies to %s only, not to a %s', v_var,
                                          array_to_string(v_row.applies_to, ', '), v_src);
                        RETURN NEXT;
                    END IF;
                END IF;
            END IF;
            IF v_hkey = ANY (v_hseen) THEN
                v_n := v_n + 1; ord := v_n; path := v_p;
                problem := 'is already in the header'; RETURN NEXT;
            END IF;
            v_hseen := v_hseen || v_hkey;
        END LOOP;
    END IF;
END;
$$;

-- The fields of a form definition that take a value, in the order they are
-- filled in, each with the label and the units a person sees (the field's own,
-- else its variable's) and the field's object as defined. A draft that is not
-- valid yet is read as far as it goes: a field without a variable is left out,
-- and a variable used twice is listed once.
CREATE OR REPLACE FUNCTION lab.fn_form_fields(p_def jsonb)
RETURNS TABLE (field_no integer, variable text, widget text, label text, units text, field jsonb)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT (row_number() OVER (ORDER BY x.sn, x.fn))::integer, x.variable, x.widget,
           coalesce(nullif(btrim(x.field->>'label'), ''), v.label, x.variable),
           CASE WHEN x.widget IN ('number', 'integer')
                THEN coalesce(nullif(btrim(x.field->>'units'), ''), v.units) END,
           x.field
    FROM (SELECT DISTINCT ON (f.value->>'variable')
                 s.n AS sn, f.n AS fn, f.value->>'variable' AS variable,
                 f.value->>'widget' AS widget, f.value AS field
          FROM jsonb_array_elements(CASE jsonb_typeof(p_def->'sections')
                                    WHEN 'array' THEN p_def->'sections' ELSE '[]' END)
                   WITH ORDINALITY s(value, n)
          CROSS JOIN LATERAL jsonb_array_elements(CASE jsonb_typeof(s.value->'fields')
                                    WHEN 'array' THEN s.value->'fields' ELSE '[]' END)
                   WITH ORDINALITY f(value, n)
          WHERE jsonb_typeof(f.value) = 'object'
            AND f.value->>'widget' NOT IN ('heading', 'instruction')
            AND btrim(coalesce(f.value->>'variable', '')) <> ''
          ORDER BY f.value->>'variable', s.n, f.n) x
    LEFT JOIN lab.variable v ON v.name = x.variable
    ORDER BY 1;
$$;

-- What differs between version p_from of form p_form_name and the definition
-- p_def: the draft of its next version, or another version's definition. It is
-- the one comparison of two versions: the template builder, the list of a
-- template's versions, a move of subject forms to another version and the
-- forms' codebook all show these rows. One row per difference, in reading
-- order; none when p_def is the version's definition, and at least one when it
-- is not. message is the sentence to show. asks marks what changes the meaning
-- of data already there or takes a warning away, which a client has confirmed
-- before it publishes: a choice's value given another label (compared with the
-- newest version up to p_from that had the value, so one removed and used
-- again is found), and the body-weight mark removed. change is one of:
--   field_added, field_removed, field_rebound (the field with that label is
--   stored under another variable), label, type, units, required, minimum,
--   maximum, option_added, option_removed, option_relabelled, help,
--   show_previous, body_weight_added, body_weight_moved, body_weight_removed,
--   tag_added, tag_removed, order, texts (section titles, headings,
--   instructions), header, other
-- was and now are the two values compared, as text; value is the choice's
-- value an option row is about.
CREATE OR REPLACE FUNCTION lab.fn_form_changes(p_form_name text, p_from integer, p_def jsonb)
RETURNS TABLE (ord integer, change text, variable text, label text, value text, was text,
               now text, asks boolean, message text)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    c_widgets constant jsonb := '{"number": "Number", "integer": "Whole number",
        "text": "Text (one line)", "longtext": "Text (several lines)", "choice": "Choice",
        "yesno": "Yes / no", "date": "Date", "time": "Time", "datetime": "Date and time"}';
    v_old    jsonb;
    v_name   text := lab.fn_canonical_variable(p_form_name);
    v_n      integer := 0;
    r        record;
    o        record;
    v_key    text;
    v_old_bw record;
    v_new_bw record;
BEGIN
    SELECT fv.definition INTO v_old FROM lab.form_version fv
    WHERE fv.form_name = v_name AND fv.version = p_from;
    IF NOT FOUND OR p_def IS NULL OR v_old = p_def THEN
        RETURN;
    END IF;

    -- The fields of both, paired: by variable, else (a field stored under
    -- another variable now) by the label, when just one field each has it.
    FOR r IN
        WITH a AS (SELECT * FROM lab.fn_form_fields(v_old)),
             b AS (SELECT * FROM lab.fn_form_fields(p_def)),
             gone AS (SELECT a.* FROM a WHERE a.variable NOT IN (SELECT b.variable FROM b)),
             come AS (SELECT b.* FROM b WHERE b.variable NOT IN (SELECT a.variable FROM a)),
             moved AS (SELECT g.variable AS old_variable, c.variable AS new_variable
                       FROM gone g JOIN come c ON c.label = g.label
                       WHERE (SELECT count(*) FROM gone x WHERE x.label = g.label) = 1
                         AND (SELECT count(*) FROM come x WHERE x.label = c.label) = 1)
        SELECT a.variable AS old_variable, b.variable AS new_variable,
               a.label AS old_label, b.label AS new_label, a.units AS old_units,
               b.units AS new_units, a.widget AS old_widget, b.widget AS new_widget,
               a.field AS old_field, b.field AS new_field
        FROM a
        LEFT JOIN moved m ON m.old_variable = a.variable
        FULL JOIN b ON b.variable = coalesce(m.new_variable, a.variable)
        ORDER BY coalesce(b.field_no, 100000), a.field_no
    LOOP
        variable := coalesce(r.new_variable, r.old_variable);
        label := coalesce(r.new_label, r.old_label);
        value := NULL; was := NULL; now := NULL; asks := false;
        IF r.old_variable IS NULL THEN
            v_n := v_n + 1; ord := v_n; change := 'field_added'; now := r.new_variable;
            message := format('Field added: %s%s, stored under %s.', r.new_label,
                              coalesce(' (' || r.new_units || ')', ''), r.new_variable);
            RETURN NEXT;
            CONTINUE;
        ELSIF r.new_variable IS NULL THEN
            v_n := v_n + 1; ord := v_n; change := 'field_removed'; was := r.old_variable;
            message := format('Field removed: %s%s. Values already recorded stay under %s.',
                              r.old_label, coalesce(' (' || r.old_units || ')', ''),
                              r.old_variable);
            RETURN NEXT;
            CONTINUE;
        END IF;
        IF r.old_variable <> r.new_variable THEN
            v_n := v_n + 1; ord := v_n; change := 'field_rebound';
            was := r.old_variable; now := r.new_variable;
            message := format('%s: values already recorded stay under %s; from this version on they '
                              'go to %s. The two are separate columns in the CSV and separate '
                              'fields in the plot.', r.new_label, r.old_variable, r.new_variable);
            RETURN NEXT;
        END IF;
        IF r.old_label <> r.new_label THEN
            v_n := v_n + 1; ord := v_n; change := 'label'; was := r.old_label; now := r.new_label;
            message := format('Label changed: %s is now %s (stored under %s, as before).',
                              r.old_label, r.new_label, r.new_variable);
            RETURN NEXT;
        END IF;
        IF r.old_widget <> r.new_widget THEN
            v_n := v_n + 1; ord := v_n; change := 'type'; was := r.old_widget; now := r.new_widget;
            message := format('%s: entered as %s, before as %s.', r.new_label,
                              coalesce(c_widgets->>r.new_widget, r.new_widget),
                              coalesce(c_widgets->>r.old_widget, r.old_widget));
            RETURN NEXT;
        END IF;
        IF r.old_units IS DISTINCT FROM r.new_units THEN
            v_n := v_n + 1; ord := v_n; change := 'units'; was := r.old_units; now := r.new_units;
            message := format('%s: in %s, before in %s.', r.new_label,
                              coalesce(r.new_units, 'no units'), coalesce(r.old_units, 'no units'));
            RETURN NEXT;
        END IF;
        IF coalesce(r.old_field->'required', 'false') <> coalesce(r.new_field->'required', 'false') THEN
            v_n := v_n + 1; ord := v_n; change := 'required';
            was := coalesce(r.old_field->>'required', 'false');
            now := coalesce(r.new_field->>'required', 'false');
            message := format('%s: %s required.', r.new_label,
                              CASE now WHEN 'true' THEN 'now' ELSE 'no longer' END);
            RETURN NEXT;
        END IF;
        FOREACH v_key IN ARRAY ARRAY['min', 'max'] LOOP
            IF (r.old_field->>v_key) IS DISTINCT FROM (r.new_field->>v_key) THEN
                v_n := v_n + 1; ord := v_n;
                change := CASE v_key WHEN 'min' THEN 'minimum' ELSE 'maximum' END;
                was := r.old_field->>v_key; now := r.new_field->>v_key;
                message := format('%s: the %s is %s, before %s.', r.new_label, change,
                                  coalesce(now, 'none'), coalesce(was, 'none'));
                RETURN NEXT;
            END IF;
        END LOOP;
        was := NULL; now := NULL;
        IF r.old_widget = 'choice' AND r.new_widget = 'choice' THEN
            FOR o IN
                WITH a AS (SELECT x.value->>'value' AS v,
                                  coalesce(x.value->>'label', x.value->>'value') AS l, x.n
                           FROM jsonb_array_elements(r.old_field->'options')
                                    WITH ORDINALITY x(value, n)),
                     b AS (SELECT x.value->>'value' AS v,
                                  coalesce(x.value->>'label', x.value->>'value') AS l, x.n
                           FROM jsonb_array_elements(CASE jsonb_typeof(r.new_field->'options')
                                    WHEN 'array' THEN r.new_field->'options' ELSE '[]' END)
                                    WITH ORDINALITY x(value, n)),
                     -- what an option this version has not had stood for before it
                     h AS (SELECT DISTINCT ON (x.value->>'value') x.value->>'value' AS v,
                                  coalesce(x.value->>'label', x.value->>'value') AS l,
                                  fv.version
                           FROM lab.form_version fv
                           CROSS JOIN LATERAL lab.fn_form_fields(fv.definition) f
                           CROSS JOIN LATERAL jsonb_array_elements(f.field->'options') x(value)
                           WHERE fv.form_name = v_name AND fv.version <= p_from
                             AND f.variable = r.new_variable AND f.widget = 'choice'
                           ORDER BY x.value->>'value', fv.version DESC)
                SELECT coalesce(b.v, a.v) AS v, coalesce(a.l, h.l) AS old_l, b.l AS new_l,
                       a.v IS NOT NULL AS had, coalesce(h.version, p_from) AS old_version
                FROM a FULL JOIN b ON b.v = a.v LEFT JOIN h ON h.v = b.v
                ORDER BY coalesce(b.n, 100000), a.n
            LOOP
                value := o.v; was := o.old_l; now := o.new_l; asks := false;
                IF o.new_l IS NULL THEN
                    change := 'option_removed';
                    message := format('%s: option removed: %s. Entries that have it keep it.',
                                      r.new_label,
                                      o.v || CASE WHEN o.old_l <> o.v THEN ' (' || o.old_l || ')'
                                                  ELSE '' END);
                ELSIF o.old_l IS NOT NULL AND o.old_l <> o.new_l THEN
                    change := 'option_relabelled'; asks := true;
                    message := format('%s: the value %s meant "%s" up to version %s and now means '
                                      '"%s". Entries that have %s keep it, so the CSV would hold one '
                                      'value with two meanings. Give the new meaning a value of its '
                                      'own, or store the field under a new variable.', r.new_label,
                                      o.v, o.old_l, o.old_version, o.new_l, o.v);
                ELSIF NOT o.had THEN
                    change := 'option_added';
                    message := format('%s: option added: %s.', r.new_label,
                                      o.v || CASE WHEN o.new_l <> o.v THEN ' (' || o.new_l || ')'
                                                  ELSE '' END);
                ELSE
                    CONTINUE;
                END IF;
                v_n := v_n + 1; ord := v_n;
                RETURN NEXT;
            END LOOP;
            value := NULL; asks := false;
        END IF;
        IF (r.old_field->>'help') IS DISTINCT FROM (r.new_field->>'help') THEN
            v_n := v_n + 1; ord := v_n; change := 'help';
            was := r.old_field->>'help'; now := r.new_field->>'help';
            message := format('%s: the help text changed.', r.new_label);
            RETURN NEXT;
        END IF;
        IF coalesce(r.old_field->'show_previous', 'false')
           <> coalesce(r.new_field->'show_previous', 'false') THEN
            v_n := v_n + 1; ord := v_n; change := 'show_previous';
            was := coalesce(r.old_field->>'show_previous', 'false');
            now := coalesce(r.new_field->>'show_previous', 'false');
            message := format('%s: the previous entry''s value is %s shown.', r.new_label,
                              CASE now WHEN 'true' THEN 'now' ELSE 'no longer' END);
            RETURN NEXT;
        END IF;
    END LOOP;

    -- the body weight
    value := NULL; asks := false;
    SELECT f.variable, f.label INTO v_old_bw FROM lab.fn_form_fields(v_old) f
    WHERE f.field->'body_weight' = 'true' LIMIT 1;
    SELECT f.variable, f.label INTO v_new_bw FROM lab.fn_form_fields(p_def) f
    WHERE f.field->'body_weight' = 'true' LIMIT 1;
    IF v_old_bw.variable IS DISTINCT FROM v_new_bw.variable THEN
        v_n := v_n + 1; ord := v_n;
        was := v_old_bw.variable; now := v_new_bw.variable;
        variable := coalesce(now, was); label := coalesce(v_new_bw.label, v_old_bw.label);
        IF now IS NULL THEN
            change := 'body_weight_removed'; asks := true;
            message := format('No field is the body weight any more (it was %s). A weight entered on '
                              'this version is not compared with the baseline, so a low one is not '
                              'pointed out: not on the subject''s card, not on the dashboard.',
                              v_old_bw.label);
        ELSIF was IS NULL THEN
            change := 'body_weight_added';
            message := format('%s is now the body weight, compared with the baseline.', label);
        ELSE
            change := 'body_weight_moved';
            message := format('The body weight is now %s (stored under %s), before %s (%s).',
                              label, now, v_old_bw.label, was);
        END IF;
        RETURN NEXT;
    END IF;

    -- the tags every entry is given
    variable := NULL; label := NULL; asks := false;
    FOR r IN
        WITH a AS (SELECT t.tag FROM jsonb_array_elements_text(
                       CASE jsonb_typeof(v_old->'tags') WHEN 'array' THEN v_old->'tags' ELSE '[]' END) t(tag)),
             b AS (SELECT t.tag FROM jsonb_array_elements_text(
                       CASE jsonb_typeof(p_def->'tags') WHEN 'array' THEN p_def->'tags' ELSE '[]' END) t(tag))
        SELECT a.tag AS old_tag, b.tag AS new_tag
        FROM a FULL JOIN b ON b.tag = a.tag
        WHERE a.tag IS NULL OR b.tag IS NULL
        ORDER BY coalesce(a.tag, b.tag) COLLATE "C"
    LOOP
        v_n := v_n + 1; ord := v_n; was := r.old_tag; now := r.new_tag;
        change := CASE WHEN r.old_tag IS NULL THEN 'tag_added' ELSE 'tag_removed' END;
        message := format('Tag on every entry %s: %s.',
                          CASE WHEN r.old_tag IS NULL THEN 'added' ELSE 'removed' END,
                          regexp_replace(coalesce(r.new_tag, r.old_tag), '^tag:', ''));
        RETURN NEXT;
    END LOOP;

    -- what is left: order, texts, the top of the form
    was := NULL; now := NULL;
    IF (SELECT array_agg(f.variable ORDER BY f.field_no) FROM lab.fn_form_fields(v_old) f
        WHERE f.variable IN (SELECT g.variable FROM lab.fn_form_fields(p_def) g))
       IS DISTINCT FROM
       (SELECT array_agg(f.variable ORDER BY f.field_no) FROM lab.fn_form_fields(p_def) f
        WHERE f.variable IN (SELECT g.variable FROM lab.fn_form_fields(v_old) g)) THEN
        v_n := v_n + 1; ord := v_n; change := 'order';
        message := 'The order of the fields changed.';
        RETURN NEXT;
    END IF;
    IF jsonb_path_query_array(v_old, '$.sections[*].title')
         <> jsonb_path_query_array(p_def, '$.sections[*].title')
       OR jsonb_path_query_array(v_old, '$.sections[*].fields[*] ? (@.widget == "heading" || @.widget == "instruction")')
         <> jsonb_path_query_array(p_def, '$.sections[*].fields[*] ? (@.widget == "heading" || @.widget == "instruction")') THEN
        v_n := v_n + 1; ord := v_n; change := 'texts';
        message := 'Section titles, headings or instructions changed.';
        RETURN NEXT;
    END IF;
    IF coalesce(v_old->'header', '[]') <> coalesce(p_def->'header', '[]') THEN
        v_n := v_n + 1; ord := v_n; change := 'header';
        message := 'What is shown at the top of the form changed.';
        RETURN NEXT;
    END IF;
    IF v_n = 0 THEN
        ord := 1; change := 'other';
        message := 'How the fields are arranged changed.';
        RETURN NEXT;
    END IF;
END;
$$;

-- The fields that later versions of form p_form_name have and version
-- p_form_version has not, each as the newest version with it defines it, in
-- the order they first appear. An entry made on p_form_version was never asked
-- for them; a correction of it may fill them in (lab.fn_record_observation,
-- p_added_values).
CREATE OR REPLACE FUNCTION lab.fn_form_later_fields(p_form_name text, p_form_version integer)
RETURNS TABLE (field_no integer, variable text, form_version integer, label text, units text,
               field jsonb)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    WITH f AS (
        SELECT fv.version, x.*
        FROM lab.form_version fv CROSS JOIN LATERAL lab.fn_form_fields(fv.definition) x
        WHERE fv.form_name = p_form_name AND fv.version > p_form_version
          AND x.variable NOT IN (
              SELECT g.variable
              FROM lab.form_version own CROSS JOIN LATERAL lab.fn_form_fields(own.definition) g
              WHERE own.form_name = p_form_name AND own.version = p_form_version)
    ), first AS (
        SELECT DISTINCT ON (f.variable) f.variable, f.version, f.field_no
        FROM f ORDER BY f.variable, f.version
    ), newest AS (
        SELECT DISTINCT ON (f.variable) f.*
        FROM f ORDER BY f.variable, f.version DESC
    )
    SELECT (row_number() OVER (ORDER BY first.version, first.field_no))::integer,
           n.variable, n.version, n.label, n.units, n.field
    FROM newest n JOIN first ON first.variable = n.variable
    ORDER BY 1;
$$;

-- What is wrong with one non-blank value of a form field once its variable is
-- looked at as well: the value itself (lab.fn_form_value_problem), a variable
-- that no longer holds what the field says, one retired since (not with
-- p_stored, nor when the value is the one carried, p_carried). NULL when it is
-- acceptable.
CREATE OR REPLACE FUNCTION lab.fn_form_field_problem(
    p_field   jsonb,
    p_value   text,
    p_stored  boolean DEFAULT false,
    p_carried text DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_name text := p_field->>'variable';
    v_msg  text := lab.fn_form_value_problem(p_field, p_value);
    v_var  lab.variable%ROWTYPE;
    v_type text := CASE WHEN p_field->>'widget' IN ('number', 'integer') THEN 'number'
                        ELSE 'text' END;
BEGIN
    IF v_msg IS NOT NULL THEN
        RETURN v_msg;
    END IF;
    SELECT v.* INTO v_var FROM lab.variable v WHERE v.name = v_name;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF v_var.value_type <> v_type THEN
        RETURN format('variable %s holds %s, so it cannot be a %s field', v_name,
                      CASE v_var.value_type WHEN 'number' THEN 'numbers' ELSE 'text' END,
                      p_field->>'widget');
    END IF;
    IF p_field ? 'units' AND (p_field->>'units') IS DISTINCT FROM v_var.units THEN
        RETURN format('variable %s is recorded in %s, not in %s', v_name,
                      coalesce(v_var.units, 'no units'), p_field->>'units');
    END IF;
    IF NOT p_stored AND v_var.retired_at IS NOT NULL AND p_carried IS DISTINCT FROM p_value THEN
        RETURN 'its variable has been retired and takes no new values';
    END IF;
    RETURN NULL;
END;
$$;

-- What is wrong with the values p_values ({variable: text, or null to clear})
-- that a correction fills in, on an entry made on version p_form_version, for
-- fields later versions of its form have and that version has not
-- (lab.fn_form_later_fields): one row per problem, none when they can be
-- stored. Each is held to its field as the newest version with it defines it;
-- none is required. p_carried is as in lab.fn_observation_problems.
CREATE OR REPLACE FUNCTION lab.fn_added_value_problems(
    p_form_name    text,
    p_form_version integer,
    p_values       jsonb,
    p_carried      jsonb DEFAULT NULL
) RETURNS TABLE (field text, problem text)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT x.key, x.problem
    FROM (SELECT v.key,
                 CASE WHEN l.variable IS NULL THEN
                          format('is not a field that a version of form %s after version %s added',
                                 p_form_name, p_form_version)
                      WHEN jsonb_typeof(v.value) NOT IN ('string', 'null') THEN
                          format('must be sent as text (a JSON string), not as a JSON %s, so that '
                                 'it is stored exactly as typed', jsonb_typeof(v.value))
                      WHEN btrim(coalesce(v.value #>> '{}', '')) <> '' THEN
                          lab.fn_form_field_problem(l.field, v.value #>> '{}', false,
                                                    p_carried->>v.key)
                 END AS problem
          FROM jsonb_each(coalesce(p_values, '{}')) v
          LEFT JOIN lab.fn_form_later_fields(p_form_name, p_form_version) l
                 ON l.variable = v.key) x
    WHERE x.problem IS NOT NULL
    ORDER BY x.key;
$$;

-- What is wrong with the values of one entry on version p_form_version of
-- form p_form_name, one row per problem; no rows means they can be stored.
-- p_values is {variable: value}, each value the text as typed (a JSON
-- string); a blank or missing value is no value. Every key must be a field
-- of that version, and a field's variable must still hold what the field
-- says (numbers or text, and the field's units when it states them), which
-- trg_variable_guard keeps so. With p_stored the values are ones already in
-- the database (lab.fn_check_integrity): keys that are not fields, which
-- another client may have set on the event, are ignored, and so is a
-- variable retired since. p_carried is, for a correction, the values the
-- entry it corrects holds ({variable: text}): a value equal to its carried
-- one is not a new value, so a variable retired since does not refuse it
-- (trg_event_carry_variables carries it, and nothing is written for it).
CREATE OR REPLACE FUNCTION lab.fn_observation_problems(
    p_form_name    text,
    p_form_version integer,
    p_values       jsonb,
    p_stored       boolean DEFAULT false,
    p_carried      jsonb DEFAULT NULL
) RETURNS TABLE (field text, problem text)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_def    jsonb;
    v_fld    jsonb;
    v_fields text[];
    v_key    text;
    v_val    jsonb;
    v_txt    text;
    v_msg    text;
BEGIN
    SELECT fv.definition INTO v_def FROM lab.form_version fv
    WHERE fv.form_name = p_form_name AND fv.version = p_form_version;
    IF NOT FOUND THEN
        field := ''; problem := format('form %s has no version %s', p_form_name, p_form_version);
        RETURN NEXT;
        RETURN;
    END IF;
    p_values := coalesce(p_values, '{}'::jsonb);
    IF jsonb_typeof(p_values) <> 'object' THEN
        field := ''; problem := 'the values must be a JSON object {variable: value}';
        RETURN NEXT;
        RETURN;
    END IF;
    SELECT coalesce(array_agg(f.value->>'variable'), '{}') INTO v_fields
    FROM jsonb_array_elements(v_def->'sections') s,
         jsonb_array_elements(s.value->'fields') f
    WHERE f.value->>'widget' NOT IN ('heading', 'instruction');

    FOR v_key, v_val IN SELECT e.key, e.value FROM jsonb_each(p_values) e ORDER BY e.key LOOP
        IF NOT (v_key = ANY (v_fields)) THEN
            IF NOT p_stored THEN
                field := v_key;
                problem := format('is not a field of form %s version %s', p_form_name, p_form_version);
                RETURN NEXT;
            END IF;
        ELSIF jsonb_typeof(v_val) NOT IN ('string', 'null') THEN
            field := v_key;
            problem := format('must be sent as text (a JSON string), not as a JSON %s, so that '
                              'it is stored exactly as typed', jsonb_typeof(v_val));
            RETURN NEXT;
        END IF;
    END LOOP;

    FOR v_fld IN SELECT f.value
                 FROM jsonb_array_elements(v_def->'sections') WITH ORDINALITY s(value, sn),
                      jsonb_array_elements(s.value->'fields') WITH ORDINALITY f(value, fn)
                 WHERE f.value->>'widget' NOT IN ('heading', 'instruction')
                 ORDER BY s.sn, f.fn LOOP
        v_key := v_fld->>'variable';
        v_txt := CASE WHEN jsonb_typeof(p_values->v_key) = 'string' THEN p_values->>v_key END;
        IF v_txt IS NULL OR btrim(v_txt) = '' THEN
            IF coalesce((v_fld->>'required')::boolean, false) THEN
                field := v_key; problem := 'is required'; RETURN NEXT;
            END IF;
            CONTINUE;
        END IF;
        v_msg := lab.fn_form_field_problem(v_fld, v_txt, p_stored, p_carried->>v_key);
        IF v_msg IS NOT NULL THEN
            field := v_key; problem := v_msg; RETURN NEXT;
        END IF;
    END LOOP;
END;
$$;

-- Publish a template: define the variables its fields are bound to (a new
-- variable holds numbers for the number and integer widgets and text for the
-- others, in the field's units, and applies to events; an existing one has
-- 'event' added to its applies_to if it lacks it), create the lab.form row on
-- first publication, and append the definition as the next version. The
-- tags the definition puts on every entry are registered (lab.fn_register_tag:
-- a value new to an open namespace becomes vocabulary now).
-- Publishing a definition identical to the latest version appends nothing
-- and returns that version with is_new false; p_note is then not kept. p_label
-- and p_description, when given, also update the template's label and
-- description; label_changed and description_changed say whether they did.
--
-- p_expect_version is the version the definition was made from: the latest when
-- its author opened the template, 0 for a template that did not exist. When
-- another has been published since, nothing is written, and SQLSTATE CLB12
-- ('form <name> has version ...', which no other error begins like) says so: the
-- definition would undo what the other author changed. The very definition that
-- is the latest version is no conflict (the same publication sent again). NULL
-- publishes on top of whatever is there.
--
--     SELECT * FROM lab.fn_publish_form('daily check', '{"format": 1, "sections": [...]}',
--                                       p_label => 'Daily check');
CREATE OR REPLACE FUNCTION lab.fn_publish_form(
    p_name        text,
    p_definition  jsonb,
    p_label       text DEFAULT NULL,
    p_description text DEFAULT NULL,
    p_note        text DEFAULT NULL,
    p_by          uuid DEFAULT NULL,
    p_expect_version integer DEFAULT NULL
) RETURNS TABLE (version_number integer, is_new boolean, label_changed boolean,
                 description_changed boolean)
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_name     text := lab.fn_canonical_variable(p_name);
    v_form     lab.form%ROWTYPE;
    v_problems text;
    v_detail   text;
    v_fld      jsonb;
    v_var      text;
    v_row      lab.variable%ROWTYPE;
    v_latest   lab.form_version%ROWTYPE;
BEGIN
    IF v_name IS NULL OR v_name !~ '^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$' OR length(v_name) > 63 THEN
        RAISE EXCEPTION USING
            MESSAGE = format('"%s" is not a valid form name', coalesce(v_name, '')),
            HINT    = 'Use words of the ASCII letters a-z, digits, _ or -, separated by single '
                      'spaces and starting with a letter, at most 63 characters: daily check';
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.form_version', v_name), 0));
    label_changed := false;
    description_changed := false;

    SELECT fv.* INTO v_latest FROM lab.form_version fv
    WHERE fv.form_name = v_name ORDER BY fv.version DESC LIMIT 1;
    IF p_expect_version IS NOT NULL AND coalesce(v_latest.version, 0) <> p_expect_version
       AND v_latest.definition IS DISTINCT FROM p_definition THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB12',
            MESSAGE = format('form %s has version %s by now%s, so nothing was published', v_name,
                             coalesce(v_latest.version, 0),
                             CASE p_expect_version
                             WHEN 0 THEN ' (this definition was made as a new form)'
                             ELSE ' (this definition was made from version ' || p_expect_version || ')'
                             END),
            HINT    = 'Look at what the newer version changed, and publish again naming it.';
    END IF;

    SELECT string_agg(p.path || ': ' || p.problem, '; ' ORDER BY p.ord),
           jsonb_agg(jsonb_build_object('path', p.path, 'problem', p.problem) ORDER BY p.ord)::text
      INTO v_problems, v_detail
    FROM lab.fn_form_definition_problems(p_definition, false) p;
    IF v_problems IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB02',
            MESSAGE = format('form %s: the definition is not valid: %s', v_name, v_problems),
            DETAIL  = v_detail;
    END IF;

    SELECT f.* INTO v_form FROM lab.form f WHERE f.name = v_name;
    IF NOT FOUND THEN
        INSERT INTO lab.form (name, label, description, created_by)
        VALUES (v_name, p_label, p_description, coalesce(p_by, lab.fn_current_person()));
    ELSE
        IF v_form.retired_at IS NOT NULL THEN
            RAISE EXCEPTION USING
                MESSAGE = format('form %s is retired and takes no new versions', v_name),
                HINT    = 'Clear its retired_at first.';
        END IF;
        IF nullif(btrim(p_label), '') IS NOT NULL AND p_label IS DISTINCT FROM v_form.label THEN
            UPDATE lab.form SET label = p_label WHERE name = v_name;
            label_changed := true;
        END IF;
        IF p_description IS NOT NULL
           AND nullif(p_description, '') IS DISTINCT FROM v_form.description THEN
            UPDATE lab.form SET description = nullif(p_description, '') WHERE name = v_name;
            description_changed := true;
        END IF;
    END IF;

    FOR v_fld IN SELECT f.value
                 FROM jsonb_array_elements(p_definition->'sections') s,
                      jsonb_array_elements(s.value->'fields') f
                 WHERE f.value->>'widget' NOT IN ('heading', 'instruction') LOOP
        v_var := v_fld->>'variable';
        SELECT v.* INTO v_row FROM lab.variable v WHERE v.name = v_var;
        IF NOT FOUND THEN
            PERFORM lab.fn_define_variable(
                v_var,
                CASE WHEN v_fld->>'widget' IN ('number', 'integer') THEN 'number' ELSE 'text' END,
                v_fld->>'units', coalesce(v_fld->>'label', v_var), NULL, ARRAY['event'], p_by);
        ELSIF NOT ('event' = ANY (v_row.applies_to)) THEN
            UPDATE lab.variable SET applies_to = applies_to || 'event'::text WHERE name = v_var;
        END IF;
    END LOOP;
    FOR v_var IN SELECT t.tag FROM jsonb_array_elements_text(p_definition->'tags') t(tag) LOOP
        PERFORM lab.fn_register_tag(v_var, NULL, coalesce(p_by, lab.fn_current_person()));
    END LOOP;

    IF v_latest.definition = p_definition THEN
        version_number := v_latest.version;
        is_new := false;
        RETURN NEXT;
        RETURN;
    END IF;
    INSERT INTO lab.form_version (form_name, definition, note, created_by)
    VALUES (v_name, p_definition, nullif(btrim(p_note), ''), p_by)
    RETURNING version INTO version_number;
    is_new := true;
    RETURN NEXT;
END;
$$;

-- Put a template to use for a subject: returns the subject form for
-- (subject, project, template), creating it if there is none. The project
-- defaults to the subject's own and the version to the template's latest.
-- An existing subject form is returned as it is, on the version it has
-- (whatever p_form_version says: read it back), and brought back into use if it had been retired.
CREATE OR REPLACE FUNCTION lab.fn_add_subject_form(
    p_subject_id   text,
    p_form_name    text,
    p_project_id   uuid DEFAULT NULL,
    p_form_version integer DEFAULT NULL,
    p_notes        text DEFAULT NULL,
    p_by           uuid DEFAULT NULL
) RETURNS uuid
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_name    text := lab.fn_canonical_variable(p_form_name);
    v_project uuid := p_project_id;
    v_form    lab.form%ROWTYPE;
    v_id      uuid;
    v_retired timestamptz;
BEGIN
    IF v_project IS NULL THEN
        SELECT s.project_id INTO v_project FROM lab.subject s WHERE s.subject_id = p_subject_id;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM lab.subject s WHERE s.subject_id = p_subject_id) THEN
        RAISE EXCEPTION 'subject % does not exist', coalesce(p_subject_id, 'NULL');
    END IF;
    SELECT f.* INTO v_form FROM lab.form f WHERE f.name = v_name;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'form % does not exist', coalesce(v_name, 'NULL');
    END IF;
    IF v_form.retired_at IS NOT NULL THEN
        RAISE EXCEPTION USING
            MESSAGE = format('form %s is retired', v_name),
            HINT    = 'Clear its retired_at to use it again.';
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.subject_form', p_subject_id, v_project, v_name), 0));
    SELECT sf.subject_form_id, sf.retired_at INTO v_id, v_retired
    FROM lab.subject_form sf
    WHERE sf.subject_id = p_subject_id AND sf.project_id = v_project AND sf.form_name = v_name;
    IF FOUND THEN
        IF v_retired IS NOT NULL THEN
            UPDATE lab.subject_form SET retired_at = NULL WHERE subject_form_id = v_id;
        END IF;
        RETURN v_id;
    END IF;
    INSERT INTO lab.subject_form (subject_id, project_id, form_name, form_version, notes, created_by)
    VALUES (p_subject_id, v_project, v_name, p_form_version, nullif(btrim(p_notes), ''),
            coalesce(p_by, lab.fn_current_person()))
    RETURNING subject_form_id INTO v_id;
    RETURN v_id;
END;
$$;

-- A list of tags as the database spells them: each canonical
-- (lab.fn_canonical_tag), blanks left out, no tag twice, in an order that
-- does not depend on the database's collation (the list is part of an
-- entry's digest). NULL gives the empty list.
CREATE OR REPLACE FUNCTION lab.fn_canonical_tags(p_tags text[]) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT coalesce(array_agg(s.t ORDER BY s.t COLLATE "C"), '{}')
    FROM (SELECT DISTINCT lab.fn_canonical_tag(u.t) AS t
          FROM unnest(p_tags) u(t)
          WHERE btrim(coalesce(u.t, '')) <> '') s;
$$;

-- The tags version p_form_version of form p_form_name puts on every entry
-- made on it (the "tags" of its definition); none for a version without.
CREATE OR REPLACE FUNCTION lab.fn_form_tags(p_form_name text, p_form_version integer)
RETURNS text[]
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT coalesce((SELECT array_agg(t.tag ORDER BY t.tag COLLATE "C")
                     FROM lab.form_version fv,
                          jsonb_array_elements_text(fv.definition->'tags') t(tag)
                     WHERE fv.form_name = p_form_name AND fv.version = p_form_version), '{}');
$$;

-- What is wrong with the tags chosen for an entry on version p_form_version
-- of form p_form_name, one row per problem (field 'tags'); no rows means they
-- can be applied. p_tags are the tags chosen for the entry by the person
-- filling it in. The tags the form version puts on every entry are not in
-- p_tags: they are applied anyway, and are never removed here. p_current is
-- what the entry has now: NULL for an entry not stored yet, its current tags
-- when the tags of a stored entry are changed (lab.fn_set_entry_tags; a tag
-- it has and p_tags leaves out is then removed).
--   * A chosen tag the entry does not have yet must exist already. An entry
--     takes existing tags only: unlike lab.fn_tag, nothing is registered on
--     the way, also not in a namespace with an open vocabulary. New tags are
--     made where forms are designed (lab.fn_publish_form, lab.fn_register_tag).
--     It must also be one an event can be given (lab.fn_tag_problem).
--   * A single-valued namespace takes one tag: two chosen ones, or a chosen
--     one beside the form's own, are refused rather than one replacing the
--     other, as lab.fn_tag would in a mutable namespace.
--   * A tag of an immutable namespace that the entry has cannot be left out.
CREATE OR REPLACE FUNCTION lab.fn_entry_tag_problems(
    p_form_name    text,
    p_form_version integer,
    p_tags         text[],
    p_current      text[] DEFAULT NULL
) RETURNS TABLE (field text, problem text)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_form  text[] := lab.fn_form_tags(p_form_name, p_form_version);
    v_want  text[] := lab.fn_canonical_tags(p_tags);
    v_have  text[] := lab.fn_canonical_tags(p_current);
    v_final text[];
    v_tag   text;
    v_msg   text;
    v_row   record;
BEGIN
    FOR v_tag IN SELECT w.t FROM unnest(v_want) w(t)
                 WHERE NOT (w.t = ANY (v_have)) ORDER BY w.t COLLATE "C" LOOP
        v_msg := lab.fn_tag_problem('event', v_tag);
        IF v_msg IS NULL AND NOT EXISTS (SELECT 1 FROM lab.tag g WHERE g.tag = v_tag) THEN
            v_msg := format('tag %s does not exist: an entry takes existing tags only', v_tag);
        END IF;
        IF v_msg IS NOT NULL THEN
            field := 'tags'; problem := v_msg; RETURN NEXT;
        END IF;
    END LOOP;

    -- What the entry would then have: for a new entry the form's tags (one
    -- retired since is not applied) and the chosen ones; for a stored entry
    -- the form's tags it has, and the chosen ones.
    IF p_current IS NULL THEN
        SELECT coalesce(array_agg(x.t), '{}') INTO v_final
        FROM (SELECT f.t FROM unnest(v_form) f(t)
              JOIN lab.tag g ON g.tag = f.t AND g.retired_at IS NULL
              UNION
              SELECT w.t FROM unnest(v_want) w(t)) x;
    ELSE
        SELECT coalesce(array_agg(x.t), '{}') INTO v_final
        FROM (SELECT h.t FROM unnest(v_have) h(t) WHERE h.t = ANY (v_form)
              UNION
              SELECT w.t FROM unnest(v_want) w(t)) x;
    END IF;

    FOR v_row IN
        SELECT g.namespace,
               string_agg(x.t, ', ' ORDER BY x.t COLLATE "C") AS tags,
               string_agg(x.t, ', ' ORDER BY x.t COLLATE "C")
                   FILTER (WHERE x.t = ANY (v_form)) AS fixed
        FROM unnest(v_final) x(t)
        JOIN lab.tag g ON g.tag = x.t
        JOIN lab.tag_namespace n ON n.namespace = g.namespace AND n.cardinality = 'single'
        GROUP BY g.namespace
        HAVING count(*) > 1
        ORDER BY g.namespace
    LOOP
        field := 'tags';
        problem := format('namespace %s allows one tag on an entry, not %s',
                          v_row.namespace, v_row.tags)
                   || coalesce(format(' (the form puts %s on every entry)', v_row.fixed), '');
        RETURN NEXT;
    END LOOP;

    FOR v_row IN
        SELECT h.t, g.namespace
        FROM unnest(v_have) h(t)
        JOIN lab.tag g ON g.tag = h.t
        JOIN lab.tag_namespace n ON n.namespace = g.namespace AND n.mutability = 'immutable'
        WHERE NOT (h.t = ANY (v_final))
        ORDER BY h.t COLLATE "C"
    LOOP
        field := 'tags';
        problem := format('%s cannot be removed: tag namespace %s is immutable',
                          v_row.t, v_row.namespace);
        RETURN NEXT;
    END LOOP;
END;
$$;

-- Record one entry on a subject form, or a correction of one, in one
-- transaction. Made for a client that may send the same entry more than once
-- (the browser keeps an entry until the server confirms it, and sends it
-- again after a dropped connection): the client mints p_event_id, and the
-- database stores a digest of the entry in event.attributes.client_digest.
--   * An event p_event_id that is this same entry (same digest) is
--     'existing' and nothing is written. That is decided before anything is
--     checked, so an entry already stored is never refused on replay.
--   * An event p_event_id that is anything else raises SQLSTATE CLB01.
--   * Values that break the rules of the form version (lab.fn_observation_problems),
--     a blank session label, or a note or session label a spreadsheet would
--     run as a formula (lab.fn_formula_problem), raise SQLSTATE CLB02 with the
--     problems as a JSON list [{field, problem}] in DETAIL. So does an
--     occurred_at that is not finite or outside lab.fn_time_in_range, alone
--     and before anything else is looked at (no such entry can be stored).
--   * Otherwise the event, its detail row and its values are written and the
--     result is 'inserted'.
-- p_values is {variable: text as typed}; p_note is the entry's note, stored
-- in the 'entry note' variable. occurred_at is when the session happened.
--
-- Tags. A new entry is given the tags its form version puts on every entry
-- (lab.fn_form_tags; one retired since is left out, as a retired tag cannot
-- be assigned) and the tags chosen for it, p_tags. All are written through
-- lab.fn_tag. p_tags must be existing tags that fit (lab.fn_entry_tag_problems,
-- reported as CLB02 with field 'tags'): filling in a form never makes a new
-- tag. When p_tags is given the digest covers it, so the same id with other
-- tags is CLB01; without p_tags the digest is what it always was.
--
-- Versions. A new entry is on the version its subject form uses now.
-- p_form_version, given on purpose, puts it on another: the one it was filled
-- in on, when the subject form has been moved since. It must be a version this
-- subject form uses or has used, which lab.row_history proves; any other is
-- refused, never guessed. The digest covers it when it is given. A correction
-- takes no version but its entry's.
--
-- Fields added later. p_added_values ({variable: text, or null to clear}), for
-- a correction only, fills in fields that later versions of the form have and
-- the entry's version has not (lab.fn_form_later_fields), each held to its field
-- there (lab.fn_added_value_problems, CLB02). The entry keeps its version. A
-- variable that is not named keeps the value the entry has; the digest covers
-- the ones that are.
--
-- A correction (p_supersedes) stays on the same subject form and keeps the
-- form version of the entry it corrects. trg_event_carry_variables copies the
-- predecessor's values onto it; then values that changed are set, values
-- that were cleared are unset, and unchanged values keep their history (so
-- an unchanged value of a variable retired since is kept, not refused). The
-- correction holds the lock on the entry it corrects that lab.fn_set_entry_note
-- and lab.fn_set_entry_tags take, from before it reads what it carries. The
-- predecessor's current tags are carried forward (retired tags are not: a
-- retired tag cannot be assigned, and lab.fn_check_integrity reports it).
-- With p_tags the correction's tags are then set to the form's and those
-- (lab.fn_set_entry_tags); without, they are the carried ones.
-- Correcting an entry that has already been corrected raises SQLSTATE CLB03
-- naming the current version. Correcting one that has been withdrawn
-- (lab.fn_retract) raises SQLSTATE CLB10, 'entry <uuid> has been withdrawn':
-- the correction would be active, so an entry taken out as made in error would
-- be back (events at large are different: superseding a retracted event is how
-- it is restored). lab.fn_set_entry_note and lab.fn_set_entry_tags refuse a
-- withdrawn entry with the same SQLSTATE and beginning, which no other error
-- has. It is decided under the lock a retraction of the entry takes, so of a
-- withdrawal and a correction at once the second is refused.
CREATE OR REPLACE FUNCTION lab.fn_record_observation(
    p_event_id        uuid,
    p_subject_form_id uuid,
    p_occurred_at     timestamptz,
    p_session_label   text,
    p_values          jsonb,
    p_note            text DEFAULT NULL,
    p_supersedes      uuid DEFAULT NULL,
    p_session_id      uuid DEFAULT NULL,
    p_attributes      jsonb DEFAULT NULL,
    p_recorded_by     uuid DEFAULT NULL,
    p_tags            text[] DEFAULT NULL,
    p_form_version    integer DEFAULT NULL,
    p_added_values    jsonb DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_values   jsonb := coalesce(p_values, '{}'::jsonb);
    v_added    jsonb := coalesce(p_added_values, '{}'::jsonb);
    v_note     text := CASE WHEN btrim(coalesce(p_note, '')) = '' THEN NULL ELSE p_note END;
    v_digest   text;
    v_type     text;
    v_stored   text;
    v_sf       lab.subject_form%ROWTYPE;
    v_version  integer;
    v_old_sf   uuid;
    v_next     uuid;
    v_problems text;
    v_detail   text;
    v_fld      jsonb;
    v_var      text;
    v_new      text;
    v_cur      text;
    v_carried  text[];
    v_carried_values jsonb;
    v_tag      text;
    v_of_form  boolean;
BEGIN
    IF p_event_id IS NULL OR p_subject_form_id IS NULL OR p_occurred_at IS NULL THEN
        RAISE EXCEPTION 'an entry needs its event id, its subject form and when it occurred';
    END IF;
    IF jsonb_typeof(v_values) <> 'object' THEN
        RAISE EXCEPTION 'the values must be a JSON object {variable: value}';
    END IF;
    IF p_attributes IS NOT NULL AND jsonb_typeof(p_attributes) <> 'object' THEN
        RAISE EXCEPTION 'the attributes must be a JSON object';
    END IF;
    IF jsonb_typeof(v_added) <> 'object' THEN
        RAISE EXCEPTION 'the added values must be a JSON object {variable: value}';
    END IF;
    IF v_added <> '{}'::jsonb AND p_supersedes IS NULL THEN
        RAISE EXCEPTION 'only a correction fills in fields that were added after its version';
    END IF;
    -- Before the digest, which writes the time with to_char: that is NULL for
    -- an infinity, so two different records would have one digest.
    IF NOT lab.fn_time_in_range(p_occurred_at) THEN
        v_problems := format('must lie from 1990-01-01 up to 2200-01-01 UTC (got %s)',
                             p_occurred_at);
        RAISE EXCEPTION USING
            ERRCODE = 'CLB02',
            MESSAGE = format('the entry cannot be stored: occurred_at: %s', v_problems),
            DETAIL  = jsonb_build_array(jsonb_build_object(
                          'field', 'occurred_at', 'problem', v_problems))::text;
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.observation', p_event_id), 0));

    -- The digest covers what the entry says, not how it was sent: blank
    -- values are left out (blank is no value), and the time is written in
    -- UTC so that the same instant sent with another offset is the same entry.
    -- The tags chosen for the entry are part of it when the caller gives any
    -- list (an empty one too); a caller that gives none gets the digest
    -- entries had before they could carry tags.
    v_digest := encode(sha256(convert_to((jsonb_build_object(
        'subject_form_id', p_subject_form_id,
        'occurred_at', to_char(p_occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'session_label', p_session_label,
        'session_id', p_session_id,
        'supersedes', p_supersedes,
        'note', v_note,
        'values', (SELECT coalesce(jsonb_object_agg(e.key, e.value), '{}'::jsonb)
                   FROM jsonb_each(v_values) e
                   WHERE NOT (jsonb_typeof(e.value) = 'null'
                              OR (jsonb_typeof(e.value) = 'string'
                                  AND btrim(e.value #>> '{}') = ''))))
        || CASE WHEN p_tags IS NULL THEN '{}'::jsonb
                ELSE jsonb_build_object('tags', to_jsonb(lab.fn_canonical_tags(p_tags))) END
        || CASE WHEN p_form_version IS NULL THEN '{}'::jsonb
                ELSE jsonb_build_object('form_version', p_form_version) END
        || CASE WHEN v_added = '{}'::jsonb THEN '{}'::jsonb
                -- (a cleared one is said too: leaving it out would leave it as it is)
                ELSE jsonb_build_object('added_values',
                         (SELECT jsonb_object_agg(e.key,
                                     CASE WHEN jsonb_typeof(e.value) = 'string'
                                               AND btrim(e.value #>> '{}') = '' THEN 'null'::jsonb
                                          ELSE e.value END)
                          FROM jsonb_each(v_added) e)) END
        )::text, 'UTF8')), 'hex');

    SELECT e.event_type, e.attributes->>'client_digest' INTO v_type, v_stored
    FROM lab.event e WHERE e.event_id = p_event_id;
    IF FOUND THEN
        IF v_type = 'observation' AND v_stored = v_digest THEN
            RETURN 'existing';
        END IF;
        RAISE EXCEPTION USING
            ERRCODE = 'CLB01',
            MESSAGE = format('event %s already exists and is not this entry', p_event_id),
            HINT    = 'An entry that was changed after it was saved is a correction: '
                      'send it with a new event id and p_supersedes.';
    END IF;

    -- FOR SHARE: a move of the subject form to another version waits until this
    -- entry is stored, or is seen here.
    SELECT sf.* INTO v_sf FROM lab.subject_form sf WHERE sf.subject_form_id = p_subject_form_id
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'subject form % does not exist', p_subject_form_id;
    END IF;

    IF p_supersedes IS NULL THEN
        v_version := coalesce(p_form_version, v_sf.form_version);
        IF v_version <> v_sf.form_version AND NOT EXISTS (
               SELECT 1 FROM lab.row_history h
               WHERE h.table_name = 'subject_form'
                 AND h.row_key = jsonb_build_object('subject_form_id', p_subject_form_id)
                 AND (h.old_row->>'form_version')::integer = v_version) THEN
            RAISE EXCEPTION USING
                MESSAGE = format('this subject form has never used version %s of form %s, so an '
                                 'entry cannot be put on it', v_version, v_sf.form_name),
                HINT    = format('It uses version %s.', v_sf.form_version);
        END IF;
    ELSE
        -- One change of an entry at a time: the lock lab.fn_set_entry_note and
        -- lab.fn_set_entry_tags take on the entry they change. Whether it has
        -- been corrected, and what the correction carries, is read after it.
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.observation', p_supersedes), 0));
        -- And the lock a retraction of the entry holds (lab.fn_retraction_policy),
        -- which the insert below takes too: taken here, before it is read
        -- whether the entry was withdrawn, so that none passes in between.
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.supersedes', 'event', p_supersedes), 0));
        SELECT o.subject_form_id, o.form_version INTO v_old_sf, v_version
        FROM lab.observation_event o WHERE o.event_id = p_supersedes;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'event % is not an entry on a form, so this cannot correct it',
                p_supersedes;
        END IF;
        IF v_old_sf <> p_subject_form_id THEN
            RAISE EXCEPTION USING
                MESSAGE = format('entry %s was made on subject form %s; its correction must be too',
                                 p_supersedes, v_old_sf);
        END IF;
        IF p_form_version IS NOT NULL AND p_form_version <> v_version THEN
            RAISE EXCEPTION USING
                MESSAGE = format('entry %s was made on version %s of its form; its correction '
                                 'stays on it', p_supersedes, v_version);
        END IF;
        SELECT e.event_id INTO v_next FROM lab.event e WHERE e.supersedes = p_supersedes;
        IF v_next IS NOT NULL THEN
            RAISE EXCEPTION USING
                ERRCODE = 'CLB03',
                MESSAGE = format('entry %s has already been corrected; its current version is %s',
                                 p_supersedes, lab.fn_event_current(p_supersedes)),
                HINT    = 'Correct the current version instead.';
        END IF;
        IF EXISTS (SELECT 1 FROM lab.retraction r WHERE r.event_id = p_supersedes) THEN
            RAISE EXCEPTION USING
                ERRCODE = 'CLB10',
                MESSAGE = format('entry %s has been withdrawn, so it cannot be corrected',
                                 p_supersedes),
                HINT    = 'If the session should stand after all, enter it as a new entry.';
        END IF;
        -- what the correction will have carried when its tags are set
        SELECT coalesce(array_agg(c.tag), '{}') INTO v_carried
        FROM lab.tag_current c
        JOIN lab.tag t ON t.tag = c.tag
        WHERE c.entity_kind = 'event' AND c.entity_id = p_supersedes::text
          AND t.retired_at IS NULL;
        -- and the values it will have carried
        SELECT coalesce(jsonb_object_agg(c.variable, c.value), '{}') INTO v_carried_values
        FROM lab.variable_current c
        WHERE c.entity_kind = 'event' AND c.entity_id = p_supersedes::text;
    END IF;

    SELECT string_agg(x.field || ': ' || x.problem, '; '),
           jsonb_agg(jsonb_build_object('field', x.field, 'problem', x.problem))::text
      INTO v_problems, v_detail
    FROM (SELECT p.field, p.problem
          FROM lab.fn_observation_problems(v_sf.form_name, v_version, v_values,
                                           p_carried => v_carried_values) p
          UNION ALL
          SELECT a.field, a.problem
          FROM lab.fn_added_value_problems(v_sf.form_name, v_version, v_added,
                                           v_carried_values) a
          UNION ALL
          SELECT 'session label', 'must not be blank or have surrounding spaces'
          WHERE p_session_label IS NULL OR p_session_label = ''
             OR p_session_label <> btrim(p_session_label)
          UNION ALL
          SELECT 'session label', lab.fn_formula_problem(p_session_label)
          WHERE lab.fn_formula_problem(p_session_label) IS NOT NULL
          UNION ALL
          SELECT 'entry note', lab.fn_formula_problem(v_note)
          WHERE lab.fn_formula_problem(v_note) IS NOT NULL
          UNION ALL
          SELECT t.field, t.problem
          FROM lab.fn_entry_tag_problems(v_sf.form_name, v_version, p_tags, v_carried) t
          WHERE p_supersedes IS NULL OR p_tags IS NOT NULL) x;
    IF v_problems IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB02',
            MESSAGE = format('the entry cannot be stored: %s', v_problems),
            DETAIL  = v_detail;
    END IF;

    INSERT INTO lab.event (event_id, event_type, subject_id, session_id, occurred_at,
                           recorded_by, supersedes, attributes)
    VALUES (p_event_id, 'observation', v_sf.subject_id, p_session_id, p_occurred_at,
            p_recorded_by, p_supersedes,
            coalesce(p_attributes, '{}'::jsonb) || jsonb_build_object('client_digest', v_digest));
    INSERT INTO lab.observation_event (event_id, subject_form_id, form_name, form_version,
                                       session_label)
    VALUES (p_event_id, p_subject_form_id, v_sf.form_name, v_version, p_session_label);

    -- Values: compared as text with what the event already holds (nothing for
    -- a new entry, the carried values for a correction). Then the fields added
    -- after the entry's version that the correction names.
    v_values := v_values || v_added;
    FOR v_fld IN
        SELECT f.value
        FROM lab.form_version fv,
             jsonb_array_elements(fv.definition->'sections') s,
             jsonb_array_elements(s.value->'fields') f
        WHERE fv.form_name = v_sf.form_name AND fv.version = v_version
          AND f.value->>'widget' NOT IN ('heading', 'instruction')
        UNION ALL
        SELECT l.field FROM lab.fn_form_later_fields(v_sf.form_name, v_version) l
        WHERE v_added ? l.variable
        UNION ALL
        SELECT jsonb_build_object('variable', 'entry note', 'widget', 'longtext')
    LOOP
        v_var := v_fld->>'variable';
        IF v_var = 'entry note' THEN
            v_new := v_note;
        ELSE
            v_new := CASE WHEN jsonb_typeof(v_values->v_var) = 'string'
                               AND btrim(v_values->>v_var) <> ''
                          THEN v_values->>v_var END;
        END IF;
        SELECT CASE WHEN vv.op = 'set' THEN coalesce(vv.value_text, vv.value_num::text) END
          INTO v_cur
        FROM lab.variable_value vv
        WHERE vv.event_id = p_event_id AND vv.variable = v_var
        ORDER BY vv.value_id DESC LIMIT 1;
        IF NOT FOUND THEN
            v_cur := NULL;
        END IF;
        IF v_new IS NULL THEN
            IF v_cur IS NOT NULL THEN
                PERFORM lab.fn_unset_variable('event', p_event_id::text, v_var,
                                              'cleared in the correction', p_recorded_by);
            END IF;
        ELSIF v_new IS DISTINCT FROM v_cur THEN
            IF v_fld->>'widget' IN ('number', 'integer') THEN
                PERFORM lab.fn_set_variable('event', p_event_id::text, v_var,
                                            p_number => v_new::numeric, p_by => p_recorded_by);
            ELSE
                PERFORM lab.fn_set_variable('event', p_event_id::text, v_var,
                                            p_text => v_new, p_by => p_recorded_by);
            END IF;
        END IF;
    END LOOP;

    IF p_supersedes IS NULL THEN
        FOR v_tag, v_of_form IN
            SELECT x.t, bool_or(x.of_form)
            FROM (SELECT f.t, true AS of_form
                  FROM unnest(lab.fn_form_tags(v_sf.form_name, v_version)) f(t)
                  JOIN lab.tag g ON g.tag = f.t AND g.retired_at IS NULL
                  UNION ALL
                  SELECT w.t, false FROM unnest(lab.fn_canonical_tags(p_tags)) w(t)) x
            GROUP BY x.t
            ORDER BY x.t COLLATE "C"
        LOOP
            PERFORM lab.fn_tag('event', p_event_id::text, v_tag, 'add',
                               CASE WHEN v_of_form
                                    THEN format('put on every entry by form %s version %s',
                                                v_sf.form_name, v_version) END,
                               p_recorded_by);
        END LOOP;
    ELSE
        INSERT INTO lab.tag_assignment (entity_kind, event_id, tag, op, note, applied_by)
        SELECT 'event', p_event_id, c.tag, 'add',
               format('carried forward from %s', p_supersedes), p_recorded_by
        FROM lab.tag_current c
        JOIN lab.tag t ON t.tag = c.tag
        WHERE c.entity_kind = 'event' AND c.event_id = p_supersedes AND t.retired_at IS NULL
        ORDER BY c.tag;
        IF p_tags IS NOT NULL THEN
            PERFORM lab.fn_set_entry_tags(p_event_id, p_tags, p_recorded_by,
                                          format('changed in the correction of %s', p_supersedes));
        END IF;
    END IF;
    RETURN 'inserted';
END;
$$;

-- ---------------------------------------------------------------------------
-- Recording an event with its detail row, inputs and output files
-- ---------------------------------------------------------------------------
-- lab.fn_record_event is the write path of an analysis, recording, behavior or
-- husbandry event together with the files it consumed and produced: the
-- clients (MATLAB, Python, R, and through them every program that records
-- work while the database may be out of reach) check their arguments, call it
-- and return its answer; none of its rules about tables is in a client.
--
-- p_record is one JSON object (a member that is absent or JSON null is "not
-- given", the column's default applies):
--   event_id      uuid, minted by the caller (required)
--   event_type    analysis | recording | behavior | husbandry (required)
--   occurred_at   when it happened, a time that states its offset (required)
--   recorded_at, subject_id, session_id, recorded_by, notes, attributes
--   work_key      the work this is a record of, as whatever did the work names
--                 it: 1 to 200 printable ASCII characters without a space, the
--                 same from every sender that records that work (step 1b)
--   detail        {column of lab.<type>_event: value}; the columns are the fixed
--                 list of the type below, never a caller's key used as a name
--   inputs        [{artifact_id, role}]
--   outputs       [{storage_root_id, relative_path, checksum, and optionally
--                   artifact_id, checksum_algo, size_bytes, role, format,
--                   subject_id, session_id, attributes, replaces}]
-- p_digest is 32 to 128 hexadecimal digits, kept in lower case as
-- attributes.client_digest: the same record always has the same digest and a
-- different one another. The answer:
--   {event_id, outcome: inserted | existing | same_work,
--    outputs: [{artifact_id, unchanged}] (in the order given),
--    skipped_inputs: [uuid], skipped_replaces: [uuid]}
-- A record without work_key is answered inserted or existing only, as before
-- there was such a member.
--
-- In one transaction, all or nothing:
--   1. The event's id is looked up under an advisory lock per id, so a second
--      sender of the same record waits for the first and is told 'existing',
--      never given a key violation. An event with this digest is this record
--      sent before: nothing is written and what the first send left out is
--      reported again (skipped_inputs: inputs the event has no edge to yet;
--      skipped_replaces: 'replaces' rows with no 'replaced' disposition naming
--      a version of the output's row), so a sender that lost the first answer
--      can still add them. An event with another digest, or none, is another
--      record under that id: CLB01, nothing written.
--  1b. A record that names its work (work_key) and whose id the database does
--      not have is looked up by that key, under an advisory lock per event
--      type and key, among the events of its type. When one records that work
--      already -- another sender's record of it, under an id of its own --
--      this record is a second record of the same work: nothing is written,
--      the outcome is 'same_work' and event_id is that event's version in
--      force. outputs gives for each file the active row that describes it
--      (unchanged: true), or null when none does (unchanged: false: the first
--      record did not name the file, and this one did not register it);
--      skipped_inputs and skipped_replaces say, as for 'existing', what this
--      record names that the event does not have, so the sender can add it to
--      that event. What the two records say beyond the work's key is not
--      compared and the first stands, with two exceptions that are CLB14,
--      nothing written: the event was retracted (a work entered in error is
--      not entered again behind the retraction), or this record names a
--      session or a subject that is not the event's. Otherwise the key is kept
--      in attributes.work_key and uq_event_work_key_original holds it to one
--      event that is no correction, also against a plain INSERT.
--   2. Each output file is looked up by (storage root, path as
--      lab.fn_normalized_path writes it, checksum). A file registered already
--      with those bytes keeps its active row (unchanged: true; the event lists
--      the rows in attributes.unchanged_outputs); one whose rows are all
--      withdrawn (retracted, or corrected to describe another file) is CLB04,
--      never reused and never registered a second time.
--   3. The event and its detail row. 4. Its input edges; with p_skip_missing
--      an input the database does not have is left out and listed in
--      skipped_inputs (add it later), otherwise it is the foreign key's error.
--   5. The new output files, produced by the event; one that names no subject
--      or session takes the event's as stored, one that names others is
--      refused by trg_artifact_matches_event.
--   6. What became of files the outputs took the place of, as of the run's
--      finished_at (else occurred_at): an output's 'replaces' row is recorded
--      'replaced' by it (with p_skip_missing a row the database does not have
--      is listed in skipped_replaces), and a file registered already that had
--      been recorded as gone is 'restored'.
--
-- Errors it raises itself, the reason being the message: CLB01 the id is
-- another record's; CLB02 the record is not valid, DETAIL a JSON array of
-- {"field", "problem"} (a time without its offset or outside
-- lab.fn_time_in_range, a fraction in a
-- whole-number column, a member that is not one of the lists above, a
-- reserved attributes key, a duplicate input or output: all of them reported
-- together, before anything is locked or written); CLB04 an output's file is
-- registered only by withdrawn rows; CLB14 the work is recorded already, as
-- an event this record cannot be a second record of. The messages begin as
-- follows, and that is
-- part of the interface (the R client has no SQLSTATE and tells them apart
-- by it; no other error the function raises begins like one of these):
--   CLB02 'the record cannot be stored: '
--   CLB01 'event <uuid> is in the database already as a different record'
--   CLB04 'outputs[N]: no active row describes the file '
--   CLB14 'the work is recorded already as event <uuid>, and this record '
--         'cannot join it: '
-- Anything else is the constraint's or
-- trigger's own error. Array members are named by their position from 0
-- ('outputs[0].checksum').
--
-- Locks, always in this order, so two senders cannot wait for each other in a
-- circle (and the writers that take the triggers' locks one at a time never
-- hold one while waiting for these): the event's id; when the record names its
-- work and the id is new, the work's lock ('lab.record_work:<type>:<key>',
-- which nothing else takes); when there are inputs,
-- the event's row lock ('lab.supersedes:event:<id>', shared) and the
-- provenance lock, in the order trg_event_input_acyclic takes them; then the file locks of
-- trg_artifact_unique_active and trg_artifact_disposition_policy for every
-- file the record names, sorted by key. The triggers take the same locks again
-- as they fire, which costs nothing (trg_artifact_acyclic also takes, shared,
-- the row lock of the event a new file names: this record's own, which no
-- other transaction can see yet, let alone correct). The order holds between
-- calls of this function and with the corrections, moves and copies below. A transaction that inserts several lab.artifact rows itself, one
-- statement after the other, holds the first file's lock while it asks for
-- the next: against a record that names the same files it waits in a circle
-- when its order is not the sorted one, and PostgreSQL ends one of the two
-- with a deadlock error (40P01), nothing written; the client sends it again.
-- A column holds every digit it is given:
-- numbers are read from the JSON text, never through a double. SECURITY
-- INVOKER: it writes with the caller's own privileges (lab_ro is refused at
-- the first INSERT).

-- One value of a record, held to the kind of its column: o_value is what the
-- column takes (text, a whole number or number as text exactly as given, a
-- uuid in lower case, a time as given, an object as it is), o_problem why it
-- cannot be. A time must state its offset (the session's zone would otherwise
-- decide what it means) and lie in the range the columns take
-- (lab.fn_time_in_range); a whole-number column refuses a fraction, never
-- rounds.
CREATE OR REPLACE FUNCTION lab.fn_record_value_check(
    p_kind text, p_value jsonb, OUT o_value jsonb, OUT o_problem text
) LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_type text := jsonb_typeof(p_value);
    v_text text := p_value #>> '{}';
    v_n    numeric;
    c_num  constant text := '^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)([eE][+-]?[0-9]+)?$';
BEGIN
    CASE p_kind
        WHEN 'text' THEN
            IF v_type = 'string' THEN o_value := p_value;
            ELSE o_problem := 'must be text'; END IF;
        WHEN 'uuid' THEN
            IF v_type = 'string' AND v_text ~
                 '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN
                o_value := to_jsonb(lower(v_text));
            ELSE o_problem := 'must be a uuid'; END IF;
        WHEN 'object' THEN
            IF v_type = 'object' THEN o_value := p_value;
            ELSE o_problem := 'must be a JSON object'; END IF;
        WHEN 'array' THEN
            IF v_type = 'array' THEN o_value := p_value;
            ELSE o_problem := 'must be a JSON array'; END IF;
        WHEN 'numeric' THEN
            IF v_type IN ('number', 'string') AND v_text ~ c_num THEN
                PERFORM v_text::numeric;
                o_value := to_jsonb(v_text);
            ELSE o_problem := 'must be a number (a JSON number, or its digits as text)'; END IF;
        WHEN 'smallint', 'integer', 'bigint' THEN
            IF v_type IN ('number', 'string') AND v_text ~ c_num THEN
                v_n := v_text::numeric;
                IF v_n <> trunc(v_n) THEN
                    o_problem := format('must be a whole number (got %s)', v_text);
                ELSE
                    o_value := to_jsonb(CASE p_kind
                                            WHEN 'smallint' THEN v_n::smallint::text
                                            WHEN 'integer'  THEN v_n::integer::text
                                            ELSE v_n::bigint::text END);
                END IF;
            ELSE o_problem := 'must be a whole number'; END IF;
        WHEN 'timestamptz' THEN
            IF v_type <> 'string' THEN
                o_problem := 'must be a time as text';
            ELSIF v_text !~ ('^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}'
                             '(:[0-9]{2}([.][0-9]+)?)?(Z|z|[+-][0-9]{2}(:?[0-9]{2})?)$') THEN
                o_problem := 'must be a date and time that states its offset from UTC, '
                             'e.g. 2026-11-14T09:30:00-05:00';
            ELSE
                IF lab.fn_time_in_range(v_text::timestamptz) THEN
                    o_value := p_value;
                ELSE
                    o_problem := format('must lie from 1990-01-01 up to 2200-01-01 UTC (got %s)',
                                        v_text);
                END IF;
            END IF;
        ELSE
            RAISE EXCEPTION 'lab.fn_record_value_check: unknown kind %', p_kind;
    END CASE;
    RETURN;
EXCEPTION WHEN data_exception THEN
    o_value := NULL;
    o_problem := format('is not a valid %s (out of range, or not a real date)', p_kind);
END;
$$;

-- The members of one JSON object of a record, checked against a list of
-- [name, kind, required]: o_clean holds the values that passed (as
-- lab.fn_record_value_check gives them), o_problems the JSON array of
-- {"field", "problem"} for the rest. A member that is not in the list is
-- refused by name; JSON null is "not given".
CREATE OR REPLACE FUNCTION lab.fn_record_members(
    p_obj jsonb, p_spec jsonb, p_prefix text, OUT o_clean jsonb, OUT o_problems jsonb
) LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_pre text := CASE WHEN p_prefix = '' THEN '' ELSE p_prefix || '.' END;
    v_key text;
    v_s   jsonb;
    v_v   jsonb;
    c     record;
BEGIN
    o_clean := '{}'::jsonb;
    o_problems := '[]'::jsonb;
    IF p_obj IS NULL OR jsonb_typeof(p_obj) <> 'object' THEN
        o_problems := jsonb_build_array(jsonb_build_object(
            'field', CASE WHEN p_prefix = '' THEN 'record' ELSE p_prefix END,
            'problem', 'must be a JSON object'));
        RETURN;
    END IF;
    FOR v_key IN
        SELECT j FROM jsonb_object_keys(p_obj) j
        WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p_spec) e WHERE e->>0 = j)
        ORDER BY j COLLATE "C"
    LOOP
        o_problems := o_problems || jsonb_build_array(jsonb_build_object(
            'field', v_pre || v_key, 'problem', 'is not a member that is accepted here'));
    END LOOP;
    FOR v_s IN SELECT e FROM jsonb_array_elements(p_spec) e LOOP
        v_v := nullif(p_obj -> (v_s->>0), 'null'::jsonb);
        IF v_v IS NULL THEN
            IF (v_s->>2)::boolean THEN
                o_problems := o_problems || jsonb_build_array(jsonb_build_object(
                    'field', v_pre || (v_s->>0), 'problem', 'is required'));
            END IF;
            CONTINUE;
        END IF;
        SELECT k.o_value, k.o_problem INTO c
        FROM lab.fn_record_value_check(v_s->>1, v_v) k;
        IF c.o_problem IS NOT NULL THEN
            o_problems := o_problems || jsonb_build_array(jsonb_build_object(
                'field', v_pre || (v_s->>0), 'problem', c.o_problem));
        ELSE
            o_clean := o_clean || jsonb_build_object(v_s->>0, c.o_value);
        END IF;
    END LOOP;
END;
$$;

-- The state of the file (storage root, path, checksum) among the artifact
-- rows: the row in force ('active'), or none ('none'), or the row that stands
-- for it though it is not ('retracted', 'superseded' by o_superseded_by). The
-- path is compared as the database writes it. Of several rows the one in
-- force first, then the newest.
CREATE OR REPLACE FUNCTION lab.fn_record_file_state(
    p_root smallint, p_path text, p_checksum text,
    OUT o_artifact_id uuid, OUT o_state text, OUT o_superseded_by uuid
) LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    SELECT v.artifact_id,
           CASE WHEN v.is_current THEN 'active'
                WHEN v.is_retracted THEN 'retracted' ELSE 'superseded' END,
           v.superseded_by
      INTO o_artifact_id, o_state, o_superseded_by
    FROM lab.artifact_version v
    WHERE v.storage_root_id = p_root
      AND v.relative_path = lab.fn_normalized_path(p_path)
      AND v.checksum = lower(btrim(p_checksum))
    ORDER BY v.is_current DESC, (v.superseded_by IS NULL) DESC, v.created_at DESC, v.artifact_id
    LIMIT 1;
    IF NOT FOUND THEN
        o_artifact_id := NULL;
        o_state := 'none';
        o_superseded_by := NULL;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION lab.fn_record_event(
    p_record       jsonb,
    p_digest       text,
    p_skip_missing boolean DEFAULT false
) RETURNS jsonb
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_skip      boolean := coalesce(p_skip_missing, false);
    v_problems  jsonb := '[]'::jsonb;
    v_probs     jsonb;
    v_top       jsonb;
    v_dtl       jsonb := '{}'::jsonb;
    v_ins       jsonb := '[]'::jsonb;      -- the checked inputs
    v_outs      jsonb := '[]'::jsonb;      -- the checked outputs
    v_clean     jsonb;
    v_raw       jsonb;
    v_spec      jsonb;
    v_el        jsonb;
    v_o         jsonb;
    v_i         integer;
    v_n         integer;
    v_digest    text := lower(p_digest);
    v_id        uuid;
    v_type      text;
    v_occurred  timestamptz;
    v_by        uuid;
    v_attrs     jsonb;
    v_seen      text[] := '{}';
    v_seen_ids  text[] := '{}';
    v_w         text;
    v_stored    text;
    v_unch      jsonb;
    v_res       jsonb := '[]'::jsonb;
    v_skip_in   jsonb := '[]'::jsonb;
    v_skip_rep  jsonb := '[]'::jsonb;
    v_aids      uuid[];
    v_same      boolean[];
    v_aid       uuid;
    v_state     text;
    v_next      uuid;
    v_keys      text[] := '{}';
    v_key       text;
    v_r         uuid;
    v_subject   text;
    v_session   uuid;
    v_done_at   timestamptz;
    v_latest    text;
    v_present   boolean;
    v_problem_text text;
    v_work      text;                      -- the record's work_key
    v_known     uuid;                      -- the event this record is in the database as
    v_outcome   text;
BEGIN
    -- ---- the record's shape: everything is reported together ---------------
    SELECT m.o_clean, m.o_problems INTO v_top, v_probs
    FROM lab.fn_record_members(p_record, '[
        ["event_id", "uuid", true], ["event_type", "text", true],
        ["occurred_at", "timestamptz", true], ["recorded_at", "timestamptz", false],
        ["subject_id", "text", false], ["session_id", "uuid", false],
        ["recorded_by", "uuid", false], ["notes", "text", false],
        ["attributes", "object", false], ["work_key", "text", false],
        ["detail", "object", false],
        ["inputs", "array", false], ["outputs", "array", false]]'::jsonb, '') m;
    v_problems := v_problems || v_probs;

    IF p_digest IS NULL OR v_digest !~ '^[0-9a-f]{32,128}$' THEN
        v_problems := v_problems || jsonb_build_array(jsonb_build_object(
            'field', 'digest', 'problem', 'must be 32 to 128 hexadecimal digits'));
    END IF;

    v_type := v_top->>'event_type';
    IF v_type IS NOT NULL AND v_type NOT IN ('analysis', 'recording', 'behavior', 'husbandry') THEN
        v_problems := v_problems || jsonb_build_array(jsonb_build_object(
            'field', 'event_type',
            'problem', 'must be analysis, recording, behavior or husbandry'));
        v_type := NULL;
    END IF;

    IF v_top ? 'attributes' AND v_top->'attributes' ?| ARRAY['client_digest', 'unchanged_outputs'] THEN
        v_problems := v_problems || jsonb_build_array(jsonb_build_object(
            'field', 'attributes',
            'problem', 'client_digest and unchanged_outputs are set by the database, not given'));
    END IF;
    IF v_top ? 'attributes' AND v_top->'attributes' ? 'work_key' THEN
        v_problems := v_problems || jsonb_build_array(jsonb_build_object(
            'field', 'attributes',
            'problem', 'work_key is a member of the record itself, not of attributes'));
    END IF;
    v_work := v_top->>'work_key';
    IF v_work IS NOT NULL AND v_work !~ '^[\x21-\x7e]{1,200}$' THEN
        v_problems := v_problems || jsonb_build_array(jsonb_build_object(
            'field', 'work_key',
            'problem', 'must be 1 to 200 printable ASCII characters without a space'));
    END IF;

    -- The detail columns of each type: the one list (name, kind).
    v_raw := nullif(p_record -> 'detail', 'null'::jsonb);
    IF v_type IS NOT NULL AND (v_raw IS NULL OR jsonb_typeof(v_raw) = 'object') THEN
        v_spec := CASE v_type
            WHEN 'analysis' THEN '[
                ["pipeline_id", "uuid", false], ["pipeline_name", "text", false],
                ["code_version", "text", false], ["parameters", "object", false],
                ["environment", "object", false], ["started_at", "timestamptz", false],
                ["finished_at", "timestamptz", false], ["status", "text", false]]'
            WHEN 'recording' THEN '[
                ["acquisition_system_code", "text", false], ["probe_id", "uuid", false],
                ["modality", "text", false], ["sample_rate_hz", "numeric", false],
                ["n_channels", "integer", false], ["duration_s", "numeric", false],
                ["stimulus_protocol", "text", false], ["hardware_config", "object", false]]'
            WHEN 'behavior' THEN '[
                ["task", "text", false], ["paradigm", "text", false], ["stage", "text", false],
                ["trials_completed", "integer", false], ["performance", "numeric", false],
                ["reward", "text", false]]'
            ELSE '[
                ["measure", "text", true], ["weight_g", "numeric", false],
                ["water_ml", "numeric", false], ["health_status", "text", false]]'
            END::jsonb;
        SELECT m.o_clean, m.o_problems INTO v_dtl, v_probs
        FROM lab.fn_record_members(coalesce(v_raw, '{}'::jsonb), v_spec, 'detail') m;
        v_problems := v_problems || v_probs;
    END IF;

    -- inputs
    IF jsonb_typeof(v_top->'inputs') = 'array' THEN
        v_i := 0;
        FOR v_raw IN SELECT e FROM jsonb_array_elements(v_top->'inputs') e LOOP
            SELECT m.o_clean, m.o_problems INTO v_clean, v_probs
            FROM lab.fn_record_members(v_raw,
                '[["artifact_id", "uuid", true], ["role", "text", false]]'::jsonb,
                format('inputs[%s]', v_i)) m;
            v_problems := v_problems || v_probs;
            IF v_clean ? 'artifact_id' THEN
                IF v_clean->>'artifact_id' = ANY (v_seen_ids) THEN
                    v_problems := v_problems || jsonb_build_array(jsonb_build_object(
                        'field', format('inputs[%s].artifact_id', v_i),
                        'problem', 'names an artifact the inputs name already'));
                END IF;
                v_seen_ids := v_seen_ids || (v_clean->>'artifact_id');
            END IF;
            v_ins := v_ins || jsonb_build_array(v_clean);
            v_i := v_i + 1;
        END LOOP;
    END IF;

    -- outputs: a file is named once, by root and path as the database writes it
    v_seen_ids := '{}';
    IF jsonb_typeof(v_top->'outputs') = 'array' THEN
        v_i := 0;
        FOR v_raw IN SELECT e FROM jsonb_array_elements(v_top->'outputs') e LOOP
            SELECT m.o_clean, m.o_problems INTO v_clean, v_probs
            FROM lab.fn_record_members(v_raw, '[
                ["storage_root_id", "smallint", true], ["relative_path", "text", true],
                ["checksum", "text", true], ["artifact_id", "uuid", false],
                ["checksum_algo", "text", false], ["size_bytes", "bigint", false],
                ["role", "text", false], ["format", "text", false],
                ["subject_id", "text", false], ["session_id", "uuid", false],
                ["attributes", "object", false], ["replaces", "uuid", false]]'::jsonb,
                format('outputs[%s]', v_i)) m;
            v_problems := v_problems || v_probs;
            IF v_clean ? 'checksum_algo'
               AND v_clean->>'checksum_algo' NOT IN ('sha256', 'md5', 'blake3') THEN
                v_problems := v_problems || jsonb_build_array(jsonb_build_object(
                    'field', format('outputs[%s].checksum_algo', v_i),
                    'problem', 'must be sha256, md5 or blake3'));
            END IF;
            IF v_clean ? 'storage_root_id' AND v_clean ? 'relative_path' THEN
                v_w := (v_clean->>'storage_root_id') || ':' ||
                       lab.fn_normalized_path(v_clean->>'relative_path');
                IF v_w = ANY (v_seen) THEN
                    v_problems := v_problems || jsonb_build_array(jsonb_build_object(
                        'field', format('outputs[%s].relative_path', v_i),
                        'problem', 'names a file (root and path) the outputs name already'));
                END IF;
                v_seen := v_seen || v_w;
            END IF;
            IF v_clean ? 'artifact_id' THEN
                IF v_clean->>'artifact_id' = ANY (v_seen_ids) THEN
                    v_problems := v_problems || jsonb_build_array(jsonb_build_object(
                        'field', format('outputs[%s].artifact_id', v_i),
                        'problem', 'names an artifact the outputs name already'));
                END IF;
                v_seen_ids := v_seen_ids || (v_clean->>'artifact_id');
            END IF;
            v_outs := v_outs || jsonb_build_array(v_clean);
            v_i := v_i + 1;
        END LOOP;
    END IF;

    IF jsonb_array_length(v_problems) > 0 THEN
        SELECT string_agg(p->>'field' || ': ' || (p->>'problem'), '; ')
          INTO v_problem_text FROM jsonb_array_elements(v_problems) p;
        RAISE EXCEPTION USING
            ERRCODE = 'CLB02',
            MESSAGE = format('the record cannot be stored: %s', v_problem_text),
            DETAIL  = v_problems::text;
    END IF;

    v_id       := (v_top->>'event_id')::uuid;
    v_occurred := (v_top->>'occurred_at')::timestamptz;
    v_by       := (v_top->>'recorded_by')::uuid;
    v_n        := jsonb_array_length(v_outs);

    -- ---- 1. this record sent before, or another record under this id ------
    -- One sender of an id at a time: the second waits for the first's commit
    -- and finds the event.
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.record_event', v_id), 0));

    SELECT e.attributes->>'client_digest', e.attributes->'unchanged_outputs'
      INTO v_stored, v_unch
    FROM lab.event e WHERE e.event_id = v_id;
    IF FOUND THEN
        IF v_stored IS DISTINCT FROM v_digest THEN
            RAISE EXCEPTION USING
                ERRCODE = 'CLB01',
                MESSAGE = format('event %s is in the database already as a different record '
                                 '(digest %s, not %s)',
                                 v_id, coalesce(v_stored, 'none'), v_digest),
                HINT    = 'Nothing was written. A record changed after it was sent is a '
                          'correction: send it with a new event id.';
        END IF;
        v_known := v_id;
        v_outcome := 'existing';
    ELSIF v_work IS NOT NULL THEN
        -- ---- 1b. the same work, recorded before under another id ----------
        -- One sender of a work at a time: the second waits for the first's
        -- commit and finds its event.
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(
            concat_ws(':', 'lab.record_work', v_type, v_work), 0));
        SELECT e.event_id INTO v_known
        FROM lab.event e
        WHERE e.supersedes IS NULL AND e.attributes ? 'work_key'
          AND e.event_type = v_type AND e.attributes->>'work_key' = v_work;
        IF FOUND THEN
            v_known := lab.fn_event_current(v_known);
            SELECT e.subject_id, e.session_id INTO v_subject, v_session
            FROM lab.event e WHERE e.event_id = v_known;
            v_problem_text := CASE
                WHEN EXISTS (SELECT 1 FROM lab.retraction r WHERE r.event_id = v_known) THEN
                    'that event was retracted'
                WHEN v_top ? 'session_id'
                     AND (v_top->>'session_id')::uuid IS DISTINCT FROM v_session THEN
                    format('that event is of session %s, this record of session %s',
                           coalesce(v_session::text, 'none'), v_top->>'session_id')
                WHEN v_top ? 'subject_id' AND v_top->>'subject_id' IS DISTINCT FROM v_subject THEN
                    format('that event is of subject %s, this record of subject %s',
                           coalesce(v_subject, 'none'), v_top->>'subject_id')
                END;
            IF v_problem_text IS NOT NULL THEN
                RAISE EXCEPTION USING
                    ERRCODE = 'CLB14',
                    MESSAGE = format('the work is recorded already as event %s, and this '
                                     'record cannot join it: %s', v_known, v_problem_text),
                    DETAIL  = jsonb_build_array(jsonb_build_object(
                                  'field', 'work_key', 'problem', v_problem_text,
                                  'event_id', v_known))::text,
                    HINT    = 'Nothing was written. A person decides: correct that event, '
                              'or discard this record.';
            END IF;
            v_outcome := 'same_work';
        END IF;
    END IF;
    IF v_known IS NOT NULL THEN
        -- Nothing is written: what the database has of what this record names.
        FOR v_i IN 0 .. v_n - 1 LOOP
            v_o := v_outs->v_i;
            SELECT s.o_artifact_id, s.o_state INTO v_aid, v_state
            FROM lab.fn_record_file_state((v_o->>'storage_root_id')::smallint,
                                          v_o->>'relative_path', v_o->>'checksum') s;
            IF v_state <> 'active' THEN
                v_aid := NULL;
            END IF;
            -- 'existing': the file was there before this record. 'same_work':
            -- this record registered none, so a file that is there is unchanged.
            v_res := v_res || jsonb_build_array(jsonb_build_object(
                'artifact_id', v_aid,
                'unchanged', v_aid IS NOT NULL
                             AND (v_outcome = 'same_work'
                                  OR coalesce(v_unch ? v_aid::text, false))));
            -- a "replaces" row still not recorded as replaced by the output
            v_r := (v_o->>'replaces')::uuid;
            IF v_r IS NOT NULL AND v_r IS DISTINCT FROM v_aid
               AND NOT (v_aid IS NOT NULL AND EXISTS (
                        SELECT 1 FROM lab.artifact_disposition d
                        WHERE d.artifact_id = v_r AND d.disposition = 'replaced'
                          AND d.successor_artifact_id IN
                              (SELECT x FROM lab.fn_artifact_versions(v_aid) x))) THEN
                v_skip_rep := v_skip_rep || jsonb_build_array(v_r);
            END IF;
        END LOOP;
        -- an input the event still has no edge to
        FOR v_i IN 0 .. jsonb_array_length(v_ins) - 1 LOOP
            IF NOT EXISTS (SELECT 1 FROM lab.event_input ei
                           WHERE ei.event_id = v_known
                             AND ei.artifact_id = (v_ins->v_i->>'artifact_id')::uuid) THEN
                v_skip_in := v_skip_in || jsonb_build_array(v_ins->v_i->>'artifact_id');
            END IF;
        END LOOP;
        RETURN jsonb_build_object('event_id', v_known, 'outcome', v_outcome, 'outputs', v_res,
                                  'skipped_inputs', v_skip_in, 'skipped_replaces', v_skip_rep);
    END IF;

    -- ---- locks: provenance, then every file the record names, by key ------
    IF jsonb_array_length(v_ins) > 0 THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock_shared(hashtextextended(
            concat_ws(':', 'lab.supersedes', 'event', v_id), 0));
        PERFORM pg_advisory_xact_lock(hashtextextended('lab.event_input', 0));
    END IF;
    FOR v_i IN 0 .. v_n - 1 LOOP
        v_o := v_outs->v_i;
        v_w := concat_ws(':', v_o->>'storage_root_id', lab.fn_normalized_path(v_o->>'relative_path'),
                         lower(btrim(v_o->>'checksum')));
        v_keys := v_keys || ('lab.artifact:' || v_w) || ('lab.artifact_disposition:' || v_w);
        IF v_o ? 'replaces' THEN
            SELECT 'lab.artifact_disposition:' ||
                   concat_ws(':', a.storage_root_id, a.relative_path, a.checksum)
              INTO v_key
            FROM lab.artifact a WHERE a.artifact_id = (v_o->>'replaces')::uuid;
            IF v_key IS NOT NULL THEN
                v_keys := v_keys || v_key;
            END IF;
        END IF;
    END LOOP;
    FOR v_key IN SELECT d.k FROM (SELECT DISTINCT k FROM unnest(v_keys) k) d ORDER BY d.k COLLATE "C" LOOP
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended(v_key, 0));
    END LOOP;

    -- ---- 2. output files registered already -------------------------------
    v_aids := array_fill(NULL::uuid, ARRAY[v_n]);
    v_same := array_fill(false, ARRAY[v_n]);
    FOR v_i IN 0 .. v_n - 1 LOOP
        v_o := v_outs->v_i;
        SELECT s.o_artifact_id, s.o_state, s.o_superseded_by INTO v_aid, v_state, v_next
        FROM lab.fn_record_file_state((v_o->>'storage_root_id')::smallint,
                                      v_o->>'relative_path', v_o->>'checksum') s;
        IF v_state = 'active' THEN
            v_aids[v_i + 1] := v_aid;
            v_same[v_i + 1] := true;
        ELSIF v_state <> 'none' THEN
            v_problem_text := format(
                'no active row describes the file %s (storage root %s, checksum %s); it is '
                'registered only by artifact %s, which %s. A withdrawn row is not reused and '
                'the file cannot be registered a second time',
                v_o->>'relative_path', v_o->>'storage_root_id', lower(btrim(v_o->>'checksum')),
                v_aid, CASE v_state WHEN 'retracted' THEN 'was retracted'
                                    ELSE format('was superseded by artifact %s', v_next) END);
            RAISE EXCEPTION USING
                ERRCODE = 'CLB04',
                MESSAGE = format('outputs[%s]: %s', v_i, v_problem_text),
                DETAIL  = jsonb_build_array(jsonb_build_object(
                              'field', format('outputs[%s]', v_i),
                              'problem', v_problem_text))::text,
                HINT    = 'To register it again, supersede that row''s current version.';
        END IF;
    END LOOP;

    -- ---- 3. the event and its detail row ----------------------------------
    v_attrs := coalesce(v_top->'attributes', '{}'::jsonb)
               || jsonb_build_object('client_digest', v_digest);
    IF v_work IS NOT NULL THEN
        v_attrs := v_attrs || jsonb_build_object('work_key', v_work);
    END IF;
    IF true = ANY (v_same) THEN
        v_attrs := v_attrs || jsonb_build_object('unchanged_outputs',
            (SELECT jsonb_agg(to_jsonb(a.id::text) ORDER BY a.ord)
             FROM unnest(v_aids, v_same) WITH ORDINALITY a(id, same, ord) WHERE a.same));
    END IF;
    INSERT INTO lab.event (event_id, event_type, subject_id, session_id, occurred_at,
                           recorded_at, recorded_by, notes, attributes)
    VALUES (v_id, v_type, v_top->>'subject_id', (v_top->>'session_id')::uuid, v_occurred,
            coalesce((v_top->>'recorded_at')::timestamptz, now()), v_by,
            v_top->>'notes', v_attrs);

    -- Static statements: the columns are fixed here, the caller's members only
    -- give values (a column not given is NULL, or its default where it has one).
    IF v_type = 'analysis' THEN
        INSERT INTO lab.analysis_event (event_id, pipeline_id, pipeline_name, code_version,
                                        parameters, environment, started_at, finished_at, status)
        SELECT v_id, r.pipeline_id, r.pipeline_name, r.code_version,
               coalesce(r.parameters, '{}'::jsonb), r.environment, r.started_at,
               r.finished_at, r.status
        FROM jsonb_populate_record(NULL::lab.analysis_event, v_dtl) r;
    ELSIF v_type = 'recording' THEN
        INSERT INTO lab.recording_event (event_id, acquisition_system_code, probe_id, modality,
                                         sample_rate_hz, n_channels, duration_s,
                                         stimulus_protocol, hardware_config)
        SELECT v_id, r.acquisition_system_code, r.probe_id, coalesce(r.modality, 'ephys'),
               r.sample_rate_hz, r.n_channels, r.duration_s, r.stimulus_protocol,
               r.hardware_config
        FROM jsonb_populate_record(NULL::lab.recording_event, v_dtl) r;
    ELSIF v_type = 'behavior' THEN
        INSERT INTO lab.behavior_event (event_id, task, paradigm, stage, trials_completed,
                                        performance, reward)
        SELECT v_id, r.task, r.paradigm, r.stage, r.trials_completed, r.performance, r.reward
        FROM jsonb_populate_record(NULL::lab.behavior_event, v_dtl) r;
    ELSE
        INSERT INTO lab.husbandry_event (event_id, measure, weight_g, water_ml, health_status)
        SELECT v_id, r.measure, r.weight_g, r.water_ml, r.health_status
        FROM jsonb_populate_record(NULL::lab.husbandry_event, v_dtl) r;
    END IF;

    -- ---- 4. its input edges ------------------------------------------------
    FOR v_i IN 0 .. jsonb_array_length(v_ins) - 1 LOOP
        v_el := v_ins->v_i;
        v_r := (v_el->>'artifact_id')::uuid;
        IF v_skip AND NOT EXISTS (SELECT 1 FROM lab.artifact a WHERE a.artifact_id = v_r) THEN
            v_skip_in := v_skip_in || jsonb_build_array(v_el->>'artifact_id');
        ELSE
            INSERT INTO lab.event_input (event_id, artifact_id, role)
            VALUES (v_id, v_r, v_el->>'role');
        END IF;
    END LOOP;

    -- ---- 5. the new output files -------------------------------------------
    SELECT e.subject_id, e.session_id INTO v_subject, v_session
    FROM lab.event e WHERE e.event_id = v_id;
    FOR v_i IN 0 .. v_n - 1 LOOP
        IF v_same[v_i + 1] THEN
            CONTINUE;
        END IF;
        v_o := v_outs->v_i;
        INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id,
                                  relative_path, checksum, checksum_algo, size_bytes, role,
                                  format, subject_id, session_id, created_by, attributes)
        VALUES (coalesce((v_o->>'artifact_id')::uuid, gen_random_uuid()), v_id,
                (v_o->>'storage_root_id')::smallint, v_o->>'relative_path', v_o->>'checksum',
                coalesce(v_o->>'checksum_algo', 'sha256'), (v_o->>'size_bytes')::bigint,
                v_o->>'role', v_o->>'format',
                coalesce(v_o->>'subject_id', v_subject),
                coalesce((v_o->>'session_id')::uuid, v_session),
                v_by, coalesce(v_o->'attributes', '{}'::jsonb))
        RETURNING artifact_id INTO v_aid;
        v_aids[v_i + 1] := v_aid;
    END LOOP;

    -- ---- 6. what became of the files the outputs took the place of ---------
    v_done_at := coalesce((v_dtl->>'finished_at')::timestamptz, v_occurred);
    FOR v_i IN 0 .. v_n - 1 LOOP
        v_aid := v_aids[v_i + 1];
        IF v_same[v_i + 1] THEN
            -- the same bytes written again: if the file had been recorded as
            -- gone, it is back
            SELECT d.disposition INTO v_latest
            FROM lab.artifact_disposition_latest d WHERE d.artifact_id = v_aid;
            IF FOUND AND v_latest <> 'restored' THEN
                INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at,
                                                      recorded_by)
                VALUES (v_aid, 'restored', v_done_at, v_by);
            END IF;
        END IF;
    END LOOP;
    FOR v_i IN 0 .. v_n - 1 LOOP
        v_aid := v_aids[v_i + 1];
        v_r := (v_outs->v_i->>'replaces')::uuid;
        IF v_r IS NULL OR v_r = v_aid THEN
            CONTINUE;
        END IF;
        IF v_skip AND NOT EXISTS (SELECT 1 FROM lab.artifact a WHERE a.artifact_id = v_r) THEN
            v_skip_rep := v_skip_rep || jsonb_build_array(v_r);
            CONTINUE;
        END IF;
        INSERT INTO lab.artifact_disposition (artifact_id, disposition, successor_artifact_id,
                                              occurred_at, recorded_by)
        VALUES (v_r, 'replaced', v_aid, v_done_at, v_by);
    END LOOP;

    SELECT coalesce(jsonb_agg(jsonb_build_object('artifact_id', a.id, 'unchanged', a.same)
                              ORDER BY a.ord), '[]'::jsonb)
      INTO v_res
    FROM unnest(v_aids, v_same) WITH ORDINALITY a(id, same, ord);
    RETURN jsonb_build_object('event_id', v_id, 'outcome', 'inserted', 'outputs', v_res,
                              'skipped_inputs', v_skip_in, 'skipped_replaces', v_skip_rep);
END;
$$;

-- ---------------------------------------------------------------------------
-- Corrections, moves and copies, each written whole
-- ---------------------------------------------------------------------------
-- What a client's supersede_event / supersede_artifact (and supersedes= on an
-- add method), record_artifact_move and record_artifact_copy write, in one
-- call and so in one transaction. A client checks what needs no database,
-- calls the function and returns its answer; no rule about what a correction
-- or a file at a new place takes over is in a client.
--
--     SELECT lab.fn_supersede_event('<event_id>', '{"notes": "scale was off"}',
--                                   '{"weight_g": 71.90}');
--     SELECT lab.fn_supersede_artifact('<artifact_id>', '{"role": "derived"}');
--     SELECT lab.fn_record_artifact_move('{"artifact_id": "...", "storage_root_id": 1,
--         "relative_path": "SUBJ-ID-0123/archive/raw.dat",
--         "occurred_at": "2027-02-01T09:00:00-05:00"}');
--
-- A column that is carried never leaves the database: the new row is an
-- INSERT ... SELECT from the old one, so it keeps every digit and every
-- microsecond. A column that is given arrives as JSON and is read from its
-- text by the column's own type, never through a double.
--
-- Errors they raise themselves (nothing is written). The R client has no
-- SQLSTATE and tells them apart by how the message begins: no other error of
-- these functions begins like one of these.
--   CLB02 'the record cannot be stored: '    what was sent is not valid; DETAIL
--         a JSON array of {"field", "problem"}, all reported together, as
--         lab.fn_record_event does
--   CLB05 'no event with id '                nothing to correct
--   CLB06 'no artifact with id ' / 'no active artifact with id '
--         nothing to correct / to move or copy
--   CLB07 'the file at '                     a move or copy: the checksum
--         observed there is not the artifact's
--   CLB08 'the file is recorded as gone: '   a move or copy: an active row
--         describes the bytes at the new place, but its file is replaced,
--         moved or deleted
--   CLB09 'no detail row for event '         the event has no detail row
-- and, from trg_event_supersede_same_type, lab.fn_record_observation's own:
--   CLB10 'entry <uuid> has been withdrawn, so '
--         a form entry that was withdrawn: it takes no correction (a
--         retracted event of another type does, and is so restored)
-- Anything else (only the version in force can be corrected:
-- uq_event_supersedes; one active row per file; a CHECK) is the constraint's
-- or trigger's own error.
--
-- Locks, always in this order, which is that of lab.fn_record_event and of
-- the triggers, so that no two writers wait for each other in a circle:
--   1. the event's row lock ('lab.supersedes:event:<id>'): of the event
--      corrected; shared, of the event that produced a file moved or copied;
--   2. the provenance lock ('lab.event_input'): by a correction that carries
--      edges or files; shared, by a move or copy, so that no artifact is
--      corrected while it decides which row describes which file;
--   3. the row locks of the artifacts ('lab.supersedes:artifact:<id>'), by id:
--      of the files a correction carries; shared, of a move's or copy's rows;
--   4. the file locks ('lab.artifact:...', 'lab.artifact_disposition:...'),
--      sorted by key;
--   5. what the triggers and lab.fn_record_verification take for the one row
--      they write: of a check, a copy record, a tag, a variable.
-- What is carried is read after the locks that keep it from changing: an
-- edge, a tag, a value or a file written to the old version by another
-- transaction is either committed before and carried, or refused.

-- The members of one JSON object that are columns of p_table, held to the
-- type of the column: o_clean holds what each column takes, o_problems the
-- JSON array of {"field", "problem"} for the rest. The names are compared with
-- the table's columns as data, never put into a statement; one that is in
-- p_refused is the database's to set. JSON null is NULL for the column with
-- p_keep_null, else "not given". A jsonb column takes an object, or its JSON
-- text; a text column the text of any scalar.
CREATE OR REPLACE FUNCTION lab.fn_record_columns(
    p_table regclass, p_obj jsonb, p_refused text[], p_keep_null boolean, p_prefix text,
    OUT o_clean jsonb, OUT o_problems jsonb
) LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_key     text;
    v_val     jsonb;
    v_kind    text;
    v_out     jsonb;
    v_problem text;
BEGIN
    o_clean := '{}'::jsonb;
    o_problems := '[]'::jsonb;
    IF p_obj IS NULL OR p_obj = 'null'::jsonb THEN
        RETURN;
    END IF;
    IF jsonb_typeof(p_obj) <> 'object' THEN
        o_problems := jsonb_build_array(jsonb_build_object(
            'field', p_prefix, 'problem', 'must be a JSON object'));
        RETURN;
    END IF;
    FOR v_key, v_val IN SELECT j.key, j.value FROM jsonb_each(p_obj) j ORDER BY j.key COLLATE "C" LOOP
        v_out := NULL;
        v_problem := NULL;
        SELECT format_type(a.atttypid, NULL) INTO v_kind
        FROM pg_attribute a
        WHERE a.attrelid = p_table AND a.attname::text = v_key
          AND a.attnum > 0 AND NOT a.attisdropped;
        IF NOT FOUND THEN
            v_problem := format('is not a column of %s', p_table);
        ELSIF v_key = ANY (p_refused) THEN
            v_problem := 'is set by the database, not given';
        ELSIF v_val = 'null'::jsonb THEN
            IF p_keep_null THEN
                o_clean := o_clean || jsonb_build_object(v_key, NULL);
            END IF;
            CONTINUE;
        ELSIF v_kind = 'text' THEN
            v_out := to_jsonb(v_val #>> '{}');
        ELSIF v_kind = 'boolean' THEN
            BEGIN
                IF jsonb_typeof(v_val) IN ('boolean', 'string') THEN
                    v_out := to_jsonb((v_val #>> '{}')::boolean);
                END IF;
            EXCEPTION WHEN data_exception THEN
                NULL;
            END;
            IF v_out IS NULL THEN
                v_problem := 'must be true or false';
            END IF;
        ELSE
            IF v_kind = 'jsonb' THEN
                v_kind := 'object';
                IF jsonb_typeof(v_val) = 'string' THEN
                    BEGIN
                        v_val := (v_val #>> '{}')::jsonb;
                    EXCEPTION WHEN data_exception THEN
                        NULL;           -- still a string: refused as no object
                    END;
                END IF;
            ELSIF v_kind = 'timestamp with time zone' THEN
                v_kind := 'timestamptz';
            END IF;
            SELECT k.o_value, k.o_problem INTO v_out, v_problem
            FROM lab.fn_record_value_check(v_kind, v_val) k;
        END IF;
        IF v_problem IS NOT NULL THEN
            o_problems := o_problems || jsonb_build_array(jsonb_build_object(
                'field', p_prefix || '.' || v_key, 'problem', v_problem));
        ELSE
            o_clean := o_clean || jsonb_build_object(v_key, v_out);
        END IF;
    END LOOP;
END;
$$;

-- Raise CLB02 for the problems of what was sent, if there are any.
CREATE OR REPLACE FUNCTION lab.fn_record_refuse(p_problems jsonb) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF jsonb_array_length(p_problems) > 0 THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB02',
            MESSAGE = 'the record cannot be stored: ' ||
                      (SELECT string_agg(p->>'field' || ': ' || (p->>'problem'), '; ' ORDER BY n)
                       FROM jsonb_array_elements(p_problems) WITH ORDINALITY e(p, n)),
            DETAIL  = p_problems::text;
    END IF;
END;
$$;

-- Copy the current tags of a corrected event or artifact onto its successor,
-- a new row that has none: one 'add' per tag, noted "carried forward from
-- <old id>", applied by p_by (default: the login's person). A retired tag
-- cannot be assigned and is left out (o_retired);
-- lab.fn_check_integrity reports it as tag_not_carried_forward. Both answers
-- are JSON arrays of tags.
CREATE OR REPLACE FUNCTION lab.fn_carry_tags(
    p_kind text, p_old_id uuid, p_new_id uuid, p_by uuid, OUT o_carried jsonb, OUT o_retired jsonb
) LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    WITH ins AS (
        INSERT INTO lab.tag_assignment (entity_kind, event_id, artifact_id, tag, op, note, applied_by)
        SELECT p_kind,
               CASE WHEN p_kind = 'event'    THEN p_new_id END,
               CASE WHEN p_kind = 'artifact' THEN p_new_id END,
               c.tag, 'add', format('carried forward from %s', p_old_id), p_by
        FROM lab.tag_current c
        JOIN lab.tag t ON t.tag = c.tag
        WHERE c.entity_kind = p_kind AND c.entity_id = p_old_id::text AND t.retired_at IS NULL
        ORDER BY c.tag
        RETURNING tag, assignment_id
    )
    SELECT coalesce(jsonb_agg(ins.tag ORDER BY ins.assignment_id), '[]'::jsonb) INTO o_carried
    FROM ins;
    SELECT coalesce(jsonb_agg(c.tag ORDER BY c.tag), '[]'::jsonb) INTO o_retired
    FROM lab.tag_current c
    WHERE c.entity_kind = p_kind AND c.entity_id = p_old_id::text AND NOT o_carried ? c.tag;
END;
$$;

-- Correct an event: the successor and its detail row, and what the corrected
-- event passes on to it.
--   p_event_id       the event to correct
--   p_event          {column of lab.event: value}
--   p_detail         {column of lab.<type>_event: value}
--   p_carry_columns  true: the two objects are changes. Every column they do
--                    not name is the old row's as stored, and null sets a
--                    column to NULL. false: they are the whole new record
--                    (event_type and occurred_at included), as an ordinary
--                    insert: a column not given, or null, takes its default.
--   p_carry_inputs   false: the old event's input edges are not copied (they
--                    were what was wrong)
--   p_by             the person making the correction: recorded_by of the new
--                    event unless p_event names one, created_by of the files'
--                    new rows, applied_by of the tags. NULL: the login's.
-- p_event may give event_id, an id the caller minted; supersedes and the
-- stamped recorded_login it may not, nor p_detail an event_id. event_id and
-- recorded_at are new unless given. The successor takes over, in this order:
-- the old event's input edges (artifact and role; when and by whom an edge
-- was recorded is the database's to say); its current tags
-- (lab.fn_carry_tags); every active artifact it produced, superseded by a row
-- produced by the new event and filed under the new event's subject and
-- session where it names one (so a correction that moves the event moves its
-- files), with that artifact's current tags. Current variables are carried by
-- trg_event_carry_variables and trg_artifact_carry_variables. The answer:
--   {event_id, inputs_carried: count, tags_carried: [tag], retired_tags: [tag],
--    artifacts: [{old_artifact_id, artifact_id, tags_carried, retired_tags}]}
-- with the files in the order of old_artifact_id. Errors and locks: above.
CREATE OR REPLACE FUNCTION lab.fn_supersede_event(
    p_event_id      uuid,
    p_event         jsonb DEFAULT '{}',
    p_detail        jsonb DEFAULT '{}',
    p_carry_columns boolean DEFAULT true,
    p_carry_inputs  boolean DEFAULT true,
    p_by            uuid DEFAULT NULL
) RETURNS jsonb
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_carry    boolean := coalesce(p_carry_columns, true);
    v_type     text;
    v_ev       jsonb;
    v_dt       jsonb := '{}'::jsonb;
    v_problems jsonb;
    v_probs    jsonb;
    v_new      uuid;
    v_subject  text;
    v_session  uuid;
    v_n        integer;
    v_inputs   integer := 0;
    v_tags     record;
    v_id       uuid;
    v_file     uuid;
    v_key      text;
    v_files    jsonb := '[]'::jsonb;
BEGIN
    SELECT e.event_type INTO v_type FROM lab.event e WHERE e.event_id = p_event_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB05',
            MESSAGE = format('no event with id %s', coalesce(p_event_id::text, 'NULL'));
    END IF;

    -- ---- what was sent, reported together ----------------------------------
    SELECT m.o_clean, m.o_problems INTO v_ev, v_problems
    FROM lab.fn_record_columns('lab.event', p_event, ARRAY['supersedes', 'recorded_login'],
                               v_carry, 'event') m;
    IF NOT v_carry THEN
        v_type := v_ev->>'event_type';
        IF v_type IS NULL OR v_type NOT IN ('birth', 'surgery', 'recording', 'behavior', 'husbandry',
                                            'endpoint', 'histology', 'analysis', 'observation') THEN
            v_problems := v_problems || jsonb_build_array(jsonb_build_object(
                'field', 'event.event_type',
                'problem', 'must name one of the event types that have a detail table'));
            v_type := NULL;
        END IF;
    END IF;
    IF v_type IS NOT NULL THEN
        SELECT m.o_clean, m.o_problems INTO v_dt, v_probs
        FROM lab.fn_record_columns(format('lab.%I', v_type || '_event')::regclass, p_detail,
                                   ARRAY['event_id'], v_carry, 'detail') m;
        v_problems := v_problems || v_probs;
    END IF;
    PERFORM lab.fn_record_refuse(v_problems);

    -- ---- the event and its detail row ---------------------------------------
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.supersedes', 'event', p_event_id), 0));
    v_ev := jsonb_build_object('event_id', gen_random_uuid(), 'recorded_at', now(),
                               'recorded_by', p_by, 'recorded_login', NULL)
            || CASE WHEN v_carry THEN '{}'::jsonb ELSE '{"attributes": {}}'::jsonb END
            || v_ev || jsonb_build_object('supersedes', p_event_id);
    INSERT INTO lab.event
    SELECT r.* FROM (SELECT 1) one
    LEFT JOIN lab.event o ON v_carry AND o.event_id = p_event_id
    CROSS JOIN LATERAL jsonb_populate_record(o, v_ev) r
    RETURNING event_id, subject_id, session_id INTO v_new, v_subject, v_session;

    -- One static statement per detail table: the old row as stored with the
    -- changes over it, or a new one with the defaults of the columns that are
    -- NOT NULL. A member that is no column of the table was refused above.
    v_dt := CASE WHEN v_carry THEN '{}'::jsonb
                 ELSE jsonb_build_object('event_type', v_type, 'parameters', '{}'::jsonb,
                                         'modality', 'ephys') END
            || v_dt || jsonb_build_object('event_id', v_new);
    CASE v_type
        WHEN 'birth' THEN
            INSERT INTO lab.birth_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.birth_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        WHEN 'surgery' THEN
            INSERT INTO lab.surgery_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.surgery_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        WHEN 'recording' THEN
            INSERT INTO lab.recording_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.recording_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        WHEN 'behavior' THEN
            INSERT INTO lab.behavior_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.behavior_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        WHEN 'husbandry' THEN
            INSERT INTO lab.husbandry_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.husbandry_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        WHEN 'endpoint' THEN
            INSERT INTO lab.endpoint_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.endpoint_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        WHEN 'histology' THEN
            INSERT INTO lab.histology_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.histology_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        WHEN 'analysis' THEN
            INSERT INTO lab.analysis_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.analysis_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        WHEN 'observation' THEN
            INSERT INTO lab.observation_event
            SELECT r.* FROM (SELECT 1) one
            LEFT JOIN lab.observation_event o ON v_carry AND o.event_id = p_event_id
            CROSS JOIN LATERAL jsonb_populate_record(o, v_dt) r
            WHERE o.event_id IS NOT NULL OR NOT v_carry;
        ELSE
            RAISE EXCEPTION 'lab.fn_supersede_event is not defined for event type %', v_type;
    END CASE;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n = 0 THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB09',
            MESSAGE = format('no detail row for event %s (type %s): it cannot be corrected',
                             p_event_id, v_type);
    END IF;

    -- ---- what it takes over -------------------------------------------------
    IF coalesce(p_carry_inputs, true) THEN
        INSERT INTO lab.event_input (event_id, artifact_id, role)
        SELECT v_new, ei.artifact_id, ei.role
        FROM lab.event_input ei WHERE ei.event_id = p_event_id
        ORDER BY ei.artifact_id;
        GET DIAGNOSTICS v_inputs = ROW_COUNT;
    END IF;
    SELECT t.o_carried, t.o_retired INTO v_tags
    FROM lab.fn_carry_tags('event', p_event_id, v_new, p_by) t;

    IF EXISTS (SELECT 1 FROM lab.artifact_active a WHERE a.produced_by_event_id = p_event_id) THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('lab.event_input', 0));
        FOR v_id IN SELECT a.artifact_id FROM lab.artifact_active a
                    WHERE a.produced_by_event_id = p_event_id ORDER BY a.artifact_id LOOP
            PERFORM pg_advisory_xact_lock(hashtextextended(
                concat_ws(':', 'lab.supersedes', 'artifact', v_id), 0));
        END LOOP;
        FOR v_key IN SELECT f.k FROM (
                         SELECT concat_ws(':', 'lab.artifact', a.storage_root_id, a.relative_path,
                                          a.checksum) AS k
                         FROM lab.artifact_active a WHERE a.produced_by_event_id = p_event_id) f
                     ORDER BY f.k COLLATE "C" LOOP
            PERFORM pg_advisory_xact_lock(hashtextextended(v_key, 0));
        END LOOP;
        -- Read once more: one retracted before its lock was held is not carried.
        FOR v_id IN SELECT a.artifact_id FROM lab.artifact_active a
                    WHERE a.produced_by_event_id = p_event_id ORDER BY a.artifact_id LOOP
            INSERT INTO lab.artifact
            SELECT r.* FROM lab.artifact o
            CROSS JOIN LATERAL jsonb_populate_record(o, jsonb_build_object(
                'artifact_id', gen_random_uuid(), 'produced_by_event_id', v_new,
                'subject_id', coalesce(v_subject, o.subject_id),
                'session_id', coalesce(v_session, o.session_id),
                'supersedes', o.artifact_id, 'created_at', now(), 'created_by', p_by,
                'created_login', NULL)) r
            WHERE o.artifact_id = v_id
            RETURNING artifact_id INTO v_file;
            v_files := v_files || (
                SELECT jsonb_build_array(jsonb_build_object(
                    'old_artifact_id', v_id, 'artifact_id', v_file,
                    'tags_carried', t.o_carried, 'retired_tags', t.o_retired))
                FROM lab.fn_carry_tags('artifact', v_id, v_file, p_by) t);
        END LOOP;
    END IF;
    RETURN jsonb_build_object('event_id', v_new, 'inputs_carried', v_inputs,
                              'tags_carried', v_tags.o_carried, 'retired_tags', v_tags.o_retired,
                              'artifacts', v_files);
END;
$$;

-- Correct an artifact: the successor row, with the current tags of the row it
-- replaces (its variables are carried by trg_artifact_carry_variables).
-- p_columns is {column of lab.artifact: value}; p_carry_columns and p_by as in
-- lab.fn_supersede_event (p_by: created_by unless p_columns names one, and
-- applied_by of the tags). artifact_id and created_at are new unless given;
-- supersedes and the stamped created_login may not be given. It may describe
-- the same file or another. The answer: {artifact_id, tags_carried: [tag],
-- retired_tags: [tag]}. The triggers take the locks, in the order above: the
-- provenance lock, the corrected row's, the file's.
CREATE OR REPLACE FUNCTION lab.fn_supersede_artifact(
    p_artifact_id   uuid,
    p_columns       jsonb DEFAULT '{}',
    p_carry_columns boolean DEFAULT true,
    p_by            uuid DEFAULT NULL
) RETURNS jsonb
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_carry    boolean := coalesce(p_carry_columns, true);
    v_row      jsonb;
    v_problems jsonb;
    v_new      uuid;
BEGIN
    PERFORM 1 FROM lab.artifact a WHERE a.artifact_id = p_artifact_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB06',
            MESSAGE = format('no artifact with id %s', coalesce(p_artifact_id::text, 'NULL'));
    END IF;
    SELECT m.o_clean, m.o_problems INTO v_row, v_problems
    FROM lab.fn_record_columns('lab.artifact', p_columns, ARRAY['supersedes', 'created_login'],
                               v_carry, 'artifact') m;
    PERFORM lab.fn_record_refuse(v_problems);

    v_row := jsonb_build_object('artifact_id', gen_random_uuid(), 'created_at', now(),
                                'created_by', p_by, 'created_login', NULL)
             || CASE WHEN v_carry THEN '{}'::jsonb
                     ELSE '{"checksum_algo": "sha256", "attributes": {}}'::jsonb END
             || v_row || jsonb_build_object('supersedes', p_artifact_id);
    INSERT INTO lab.artifact
    SELECT r.* FROM (SELECT 1) one
    LEFT JOIN lab.artifact o ON v_carry AND o.artifact_id = p_artifact_id
    CROSS JOIN LATERAL jsonb_populate_record(o, v_row) r
    RETURNING artifact_id INTO v_new;
    RETURN (SELECT jsonb_build_object('artifact_id', v_new, 'tags_carried', t.o_carried,
                                      'retired_tags', t.o_retired)
            FROM lab.fn_carry_tags('artifact', p_artifact_id, v_new, p_by) t);
END;
$$;

-- An artifact's file at another place, with the same bytes: moved there
-- (p_what 'move') or copied there and kept ('copy'). What
-- lab.fn_record_artifact_move and lab.fn_record_artifact_copy, below, do; call
-- those.
CREATE OR REPLACE FUNCTION lab.fn_record_artifact_place(p_what text, p_record jsonb) RETURNS jsonb
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_move       boolean := p_what = 'move';
    v_id_name    text := CASE WHEN v_move THEN 'artifact_id' ELSE 'source_artifact_id' END;
    v_rec        jsonb;
    v_problems   jsonb;
    v_old        lab.artifact%ROWTYPE;
    v_root       smallint;
    v_path       text;
    v_observed   text;
    v_by         uuid;
    v_there      uuid;
    v_id         uuid;
    v_key        text;
    v_registered boolean := false;
    v_check      bigint;
    v_log        bigint;
    v_t          record;
    v_tags       jsonb := '[]'::jsonb;
    v_not        jsonb := '[]'::jsonb;
    v_n          integer;
BEGIN
    SELECT m.o_clean, m.o_problems INTO v_rec, v_problems
    FROM lab.fn_record_members(p_record, jsonb_build_array(
        jsonb_build_array(v_id_name, 'uuid', true),
        jsonb_build_array('storage_root_id', 'smallint', true),
        jsonb_build_array('relative_path', 'text', true),
        jsonb_build_array('observed_checksum', 'text', false),
        jsonb_build_array('verified_at', 'timestamptz', false),
        jsonb_build_array('note', 'text', false),
        jsonb_build_array('recorded_by', 'uuid', false))
        || CASE WHEN v_move THEN '[["occurred_at", "timestamptz", true]]'::jsonb
                ELSE '[]'::jsonb END, '') m;
    IF jsonb_typeof(p_record) = 'object'
       AND (coalesce(p_record->'observed_checksum', 'null') = 'null'::jsonb)
           <> (coalesce(p_record->'verified_at', 'null') = 'null'::jsonb) THEN
        v_problems := v_problems || jsonb_build_array(jsonb_build_object(
            'field', 'verified_at',
            'problem', 'is given with observed_checksum, and only with it: when the checksum '
                       'was computed'));
    END IF;
    PERFORM lab.fn_record_refuse(v_problems);
    v_root     := (v_rec->>'storage_root_id')::smallint;
    v_path     := lab.fn_normalized_path(v_rec->>'relative_path');
    v_observed := lower(btrim(v_rec->>'observed_checksum'));
    v_by       := (v_rec->>'recorded_by')::uuid;

    -- ---- the locks; what a row says of its file never changes ---------------
    SELECT * INTO v_old FROM lab.artifact a WHERE a.artifact_id = (v_rec->>v_id_name)::uuid;
    IF FOUND THEN
        PERFORM lab.fn_require_read_committed();
        PERFORM pg_advisory_xact_lock_shared(hashtextextended(
            concat_ws(':', 'lab.supersedes', 'event', v_old.produced_by_event_id), 0));
        PERFORM pg_advisory_xact_lock_shared(hashtextextended('lab.event_input', 0));
        FOR v_id IN SELECT a.artifact_id FROM lab.artifact_active a
                    WHERE a.artifact_id = v_old.artifact_id
                       OR (a.storage_root_id = v_root AND a.relative_path = v_path
                           AND a.checksum = v_old.checksum)
                    ORDER BY a.artifact_id LOOP
            PERFORM pg_advisory_xact_lock_shared(hashtextextended(
                concat_ws(':', 'lab.supersedes', 'artifact', v_id), 0));
        END LOOP;
        FOR v_key IN SELECT k FROM unnest(ARRAY[
                         concat_ws(':', 'lab.artifact', v_root, v_path, v_old.checksum),
                         concat_ws(':', 'lab.artifact_disposition', v_root, v_path, v_old.checksum),
                         concat_ws(':', 'lab.artifact_disposition', v_old.storage_root_id,
                                   v_old.relative_path, v_old.checksum)]) k
                     ORDER BY k COLLATE "C" LOOP
            PERFORM pg_advisory_xact_lock(hashtextextended(v_key, 0));
        END LOOP;
    END IF;

    PERFORM 1 FROM lab.artifact_active a WHERE a.artifact_id = v_old.artifact_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB06',
            MESSAGE = format('no active artifact with id %s: a %s is recorded against the '
                             'current row', v_rec->>v_id_name, p_what);
    END IF;
    IF v_old.storage_root_id = v_root AND v_old.relative_path = v_path THEN
        PERFORM lab.fn_record_refuse(jsonb_build_array(jsonb_build_object(
            'field', 'relative_path',
            'problem', format(CASE WHEN v_move
                                   THEN '%s is the path artifact %s already has: a move is to '
                                        'another path'
                                   ELSE '%s is the place of artifact %s itself: a copy is at '
                                        'another path' END,
                              v_rec->>'relative_path', v_old.artifact_id))));
    END IF;
    IF v_observed <> v_old.checksum THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB07',
            MESSAGE = format('the file at %s has checksum %s, not the %s of artifact %s: it is '
                             'not the same bytes, so it is not %s', v_rec->>'relative_path',
                             v_observed, v_old.checksum, v_old.artifact_id,
                             CASE WHEN v_move THEN 'where that file moved'
                                  ELSE 'a copy of that file' END);
    END IF;

    -- ---- 1. the row of the bytes at the new place ---------------------------
    SELECT a.artifact_id INTO v_there FROM lab.artifact_active a
    WHERE a.storage_root_id = v_root AND a.relative_path = v_path AND a.checksum = v_old.checksum
    ORDER BY a.created_at DESC, a.artifact_id LIMIT 1;
    IF NOT FOUND THEN
        INSERT INTO lab.artifact
        SELECT r.* FROM lab.artifact o
        CROSS JOIN LATERAL jsonb_populate_record(o, jsonb_build_object(
            'artifact_id', gen_random_uuid(), 'storage_root_id', v_root, 'relative_path', v_path,
            'supersedes', NULL, 'created_at', now(), 'created_by', v_by, 'created_login', NULL)) r
        WHERE o.artifact_id = v_old.artifact_id
        RETURNING artifact_id INTO v_there;
        v_registered := true;
    ELSIF NOT EXISTS (SELECT 1 FROM lab.artifact_present a WHERE a.artifact_id = v_there) THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB08',
            MESSAGE = format('the file is recorded as gone: artifact %s describes these bytes at '
                             '%s, but its file is recorded as replaced, moved or deleted. Record '
                             'it ''restored'' first, then the %s', v_there, v_path, p_what);
    END IF;

    -- ---- 2. the check of them the caller made -------------------------------
    IF v_observed IS NOT NULL THEN
        SELECT c.verification_id INTO v_check
        FROM lab.fn_record_verification(v_there, 'ok', v_observed,
                                        (v_rec->>'verified_at')::timestamptz, v_by) c;
    END IF;

    -- ---- 3. what happened ---------------------------------------------------
    IF v_move THEN
        INSERT INTO lab.artifact_disposition (artifact_id, disposition, successor_artifact_id,
                                              occurred_at, note, recorded_by)
        VALUES (v_old.artifact_id, 'moved', v_there, (v_rec->>'occurred_at')::timestamptz,
                v_rec->>'note', v_by)
        RETURNING disposition_id INTO v_log;
    ELSE
        INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id, note, recorded_by)
        VALUES (v_there, v_old.artifact_id, v_rec->>'note', v_by)
        RETURNING copy_id INTO v_log;
    END IF;

    -- ---- 4. the old row's tags and variables, overwriting nothing -----------
    FOR v_t IN
        SELECT c.tag, t.retired_at IS NOT NULL AS retired,
               (SELECT string_agg(n.tag, ', ' ORDER BY n.tag) FROM lab.tag_current n
                WHERE ns.cardinality = 'single' AND n.entity_kind = 'artifact'
                  AND n.entity_id = v_there::text AND n.namespace = c.namespace) AS other
        FROM lab.tag_current c
        JOIN lab.tag t ON t.tag = c.tag
        JOIN lab.tag_namespace ns ON ns.namespace = t.namespace
        WHERE c.entity_kind = 'artifact' AND c.entity_id = v_old.artifact_id::text
          AND NOT EXISTS (SELECT 1 FROM lab.tag_current n
                          WHERE n.entity_kind = 'artifact' AND n.entity_id = v_there::text
                            AND n.tag = c.tag)
        ORDER BY c.tag
    LOOP
        IF v_t.retired THEN
            v_not := v_not || to_jsonb(format(
                'tag %s: it is retired, and a retired tag cannot be assigned', v_t.tag));
        ELSIF v_t.other IS NOT NULL THEN
            v_not := v_not || to_jsonb(format(
                'tag %s: the row at the new place has %s in that single-valued namespace',
                v_t.tag, v_t.other));
        ELSE
            PERFORM lab.fn_tag('artifact', v_there::text, v_t.tag, 'add',
                               format('carried forward from %s', v_old.artifact_id), v_by);
            v_tags := v_tags || to_jsonb(v_t.tag);
        END IF;
    END LOOP;
    v_not := v_not || coalesce((
        SELECT jsonb_agg(format('variable %s: the row at the new place has %s (kept), not %s',
                                s.variable, n.value, s.value) ORDER BY s.variable)
        FROM lab.variable_current s
        JOIN lab.variable_current n ON n.entity_kind = 'artifact' AND n.entity_id = v_there::text
                                   AND n.variable = s.variable
        WHERE s.entity_kind = 'artifact' AND s.entity_id = v_old.artifact_id::text
          AND n.value IS DISTINCT FROM s.value), '[]'::jsonb);
    v_n := lab.fn_carry_variables('artifact', v_old.artifact_id, v_there, true);

    RETURN jsonb_build_object(
               CASE WHEN v_move THEN 'successor_artifact_id' ELSE 'copy_artifact_id' END, v_there,
               CASE WHEN v_move THEN 'disposition_id' ELSE 'copy_id' END, v_log,
               'registered', v_registered, 'verification_id', v_check, 'tags_carried', v_tags,
               'variables_carried', v_n, 'not_carried', v_not);
END;
$$;

-- Record that an artifact's file is now at another path, with the same bytes.
-- p_record: {artifact_id, storage_root_id, relative_path, occurred_at (when it
-- moved), and optionally observed_checksum with verified_at (the check the
-- caller made of the file at the new path), note, recorded_by (default: the
-- login's person; also created_by, verified_by and applied_by of what is
-- written)}. A time states its offset. In one transaction:
--   1. The row of the file at its new path: an active one that describes it
--      there (the same root, path and checksum) if its file is present, else a
--      new one, the row of artifact_id as stored but for its place, producing
--      event included. It is not a correction of the old row.
--   2. With observed_checksum: an 'ok' check of that row
--      (lab.fn_record_verification).
--   3. A 'moved' disposition of the old file, successor that row.
--   4. The old row's current tags and variables, onto that row. Nothing it has
--      is overwritten: a tag of a single-valued namespace in which it has
--      another, a retired tag and a variable it has with another value are
--      left out, and listed in not_carried, one sentence each.
-- The answer: {successor_artifact_id, registered (step 1 made the row),
-- verification_id (null: no check), disposition_id, tags_carried: [tag],
-- variables_carried: count, not_carried: [text]}.
CREATE OR REPLACE FUNCTION lab.fn_record_artifact_move(p_record jsonb) RETURNS jsonb
LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    SELECT lab.fn_record_artifact_place('move', p_record);
$$;

-- Record a copy of an artifact's file, kept beside it: as
-- lab.fn_record_artifact_move, but p_record names the row copied from as
-- source_artifact_id and has no occurred_at, step 3 is one lab.artifact_copy
-- row, and the source's row and file stay as they are. The answer has
-- copy_artifact_id and copy_id in place of successor_artifact_id and
-- disposition_id.
CREATE OR REPLACE FUNCTION lab.fn_record_artifact_copy(p_record jsonb) RETURNS jsonb
LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    SELECT lab.fn_record_artifact_place('copy', p_record);
$$;

-- Change the note of an entry without correcting it: the note is the entry's
-- 'entry note' variable, so this appends a value row (the earlier text stays
-- in the log with who wrote it). A blank note clears it. Text equal to the
-- current note writes nothing, so sending the same change twice is harmless.
-- Only the current version of an entry takes a new note: that is decided
-- under the entry's lock, which a correction of it holds too
-- (lab.fn_record_observation), so a note is never set on an entry whose
-- correction has already carried the old one. A withdrawn entry takes none
-- (SQLSTATE CLB10, as lab.fn_record_observation). Returns 'set', 'unset' or
-- 'unchanged'.
CREATE OR REPLACE FUNCTION lab.fn_set_entry_note(
    p_event_id uuid,
    p_note     text,
    p_by       uuid DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_new text := CASE WHEN btrim(coalesce(p_note, '')) = '' THEN NULL ELSE p_note END;
    v_cur text;
    v_msg text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM lab.observation_event o WHERE o.event_id = p_event_id) THEN
        RAISE EXCEPTION 'event % is not an entry on a form', coalesce(p_event_id::text, 'NULL');
    END IF;
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.observation', p_event_id), 0));
    IF EXISTS (SELECT 1 FROM lab.event e WHERE e.supersedes = p_event_id) THEN
        RAISE EXCEPTION USING
            MESSAGE = format('entry %s has been corrected; its current version is %s',
                             p_event_id, lab.fn_event_current(p_event_id)),
            HINT    = 'Change the note of the current version.';
    END IF;
    IF EXISTS (SELECT 1 FROM lab.retraction r WHERE r.event_id = p_event_id) THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB10',
            MESSAGE = format('entry %s has been withdrawn, so its note cannot be changed',
                             p_event_id);
    END IF;
    v_msg := lab.fn_formula_problem(v_new);
    IF v_msg IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB02',
            MESSAGE = 'the note ' || v_msg,
            DETAIL  = jsonb_build_array(jsonb_build_object(
                          'field', 'entry note',
                          'problem', v_msg))::text;
    END IF;
    -- The same lock trg_variable_value_policy takes, so that the comparison
    -- and the write are one step.
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.variable', 'event', p_event_id::text, 'entry note'), 0));
    SELECT CASE WHEN vv.op = 'set' THEN vv.value_text END INTO v_cur
    FROM lab.variable_value vv
    WHERE vv.event_id = p_event_id AND vv.variable = 'entry note'
    ORDER BY vv.value_id DESC LIMIT 1;
    IF v_new IS NULL THEN
        IF v_cur IS NULL THEN
            RETURN 'unchanged';
        END IF;
        PERFORM lab.fn_unset_variable('event', p_event_id::text, 'entry note', NULL, p_by);
        RETURN 'unset';
    END IF;
    IF v_new = v_cur THEN
        RETURN 'unchanged';
    END IF;
    PERFORM lab.fn_set_variable('event', p_event_id::text, 'entry note', p_text => v_new,
                                p_by => p_by);
    RETURN 'set';
END;
$$;

-- Change the tags of an entry without correcting it. p_tags are the tags
-- the entry is to have besides those its form version puts on every entry:
-- a tag it has that is neither is removed, a chosen tag it lacks is added,
-- both through lab.fn_tag, so the log keeps who did what. The form's own
-- tags are left as they are. Problems (lab.fn_entry_tag_problems: a tag that
-- does not exist, two tags in a single-valued namespace, removing a tag of
-- an immutable namespace) raise SQLSTATE CLB02 with the list as JSON in
-- DETAIL, and nothing is written. Only the current version of an entry takes
-- the change, and a withdrawn one does not (SQLSTATE CLB10, as
-- lab.fn_record_observation). Returns 'changed', or 'unchanged' when the entry already has
-- exactly those tags, so sending the same change twice is harmless.
CREATE OR REPLACE FUNCTION lab.fn_set_entry_tags(
    p_event_id uuid,
    p_tags     text[],
    p_by       uuid DEFAULT NULL,
    p_note     text DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_entry    lab.observation_event%ROWTYPE;
    v_form     text[];
    v_want     text[] := lab.fn_canonical_tags(p_tags);
    v_have     text[];
    v_problems text;
    v_detail   text;
    v_tag      text;
    v_written  integer := 0;
BEGIN
    SELECT o.* INTO v_entry FROM lab.observation_event o WHERE o.event_id = p_event_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'event % is not an entry on a form', coalesce(p_event_id::text, 'NULL');
    END IF;
    -- One change of an entry at a time: whether it has been corrected (a
    -- correction holds this lock too, lab.fn_record_observation) and what it
    -- has are read after the lock, so two changes sent together are applied
    -- one after the other, and none lands on an entry a correction has
    -- already carried.
    PERFORM lab.fn_require_read_committed();
    PERFORM pg_advisory_xact_lock(hashtextextended(
        concat_ws(':', 'lab.observation', p_event_id), 0));
    IF EXISTS (SELECT 1 FROM lab.event e WHERE e.supersedes = p_event_id) THEN
        RAISE EXCEPTION USING
            MESSAGE = format('entry %s has been corrected; its current version is %s',
                             p_event_id, lab.fn_event_current(p_event_id)),
            HINT    = 'Change the tags of the current version.';
    END IF;
    IF EXISTS (SELECT 1 FROM lab.retraction r WHERE r.event_id = p_event_id) THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB10',
            MESSAGE = format('entry %s has been withdrawn, so its tags cannot be changed',
                             p_event_id);
    END IF;
    v_form := lab.fn_form_tags(v_entry.form_name, v_entry.form_version);
    SELECT coalesce(array_agg(c.tag), '{}') INTO v_have
    FROM lab.tag_current c
    WHERE c.entity_kind = 'event' AND c.entity_id = p_event_id::text;

    SELECT string_agg(t.field || ': ' || t.problem, '; '),
           jsonb_agg(jsonb_build_object('field', t.field, 'problem', t.problem))::text
      INTO v_problems, v_detail
    FROM lab.fn_entry_tag_problems(v_entry.form_name, v_entry.form_version, p_tags, v_have) t;
    IF v_problems IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'CLB02',
            MESSAGE = format('the tags cannot be set: %s', v_problems),
            DETAIL  = v_detail;
    END IF;

    FOR v_tag IN SELECT h.t FROM unnest(v_have) h(t)
                 WHERE NOT (h.t = ANY (v_want)) AND NOT (h.t = ANY (v_form))
                 ORDER BY h.t COLLATE "C" LOOP
        PERFORM lab.fn_tag('event', p_event_id::text, v_tag, 'remove', p_note, p_by);
        v_written := v_written + 1;
    END LOOP;
    FOR v_tag IN SELECT w.t FROM unnest(v_want) w(t)
                 WHERE NOT (w.t = ANY (v_have)) ORDER BY w.t COLLATE "C" LOOP
        PERFORM lab.fn_tag('event', p_event_id::text, v_tag, 'add', p_note, p_by);
        v_written := v_written + 1;
    END LOOP;
    RETURN CASE WHEN v_written > 0 THEN 'changed' ELSE 'unchanged' END;
END;
$$;

-- The first version of the correction chain an event belongs to: the id an
-- entry keeps through its corrections.
CREATE OR REPLACE FUNCTION lab.fn_event_original(p_event_id uuid) RETURNS uuid
LANGUAGE plpgsql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_id   uuid := p_event_id;
    v_prev uuid;
BEGIN
    LOOP
        SELECT e.supersedes INTO v_prev FROM lab.event e WHERE e.event_id = v_id;
        EXIT WHEN v_prev IS NULL;
        v_id := v_prev;
    END LOOP;
    RETURN v_id;
END;
$$;

-- Every active entry on a form (neither corrected nor withdrawn), with its
-- values. field_values is {variable: value} over the entry's current values,
-- each as the text the database stored (a JSON string, never a JSON number:
-- 1.50 stays 1.50), the note left out; note is the entry's note. entry_id is
-- the id of the entry's first version, which its corrections keep. tags are
-- the entry's current tags (lab.tag_current), in order: those its form puts
-- on every entry and those chosen for it; none is an empty array. Read per
-- event through ix_variable_value_event, not through lab.variable_current.
CREATE VIEW lab.observation_active AS
    SELECT e.event_id,
           lab.fn_event_original(e.event_id) AS entry_id,
           e.supersedes,
           o.subject_form_id, e.subject_id, sf.project_id,
           o.form_name, o.form_version, o.session_label,
           e.occurred_at, e.recorded_at, e.recorded_by, e.recorded_login, e.session_id,
           e.attributes,
           coalesce(v.field_values, '{}'::jsonb) AS field_values,
           v.note,
           coalesce((SELECT array_agg(c.tag ORDER BY c.tag COLLATE "C")
                     FROM lab.tag_current c
                     WHERE c.entity_kind = 'event' AND c.entity_id = e.event_id::text),
                    '{}'::text[]) AS tags
    FROM lab.event_active e
    JOIN lab.observation_event o ON o.event_id = e.event_id
    JOIN lab.subject_form sf ON sf.subject_form_id = o.subject_form_id
    LEFT JOIN LATERAL (
        SELECT jsonb_object_agg(c.variable, c.value)
                   FILTER (WHERE c.variable <> 'entry note') AS field_values,
               max(c.value) FILTER (WHERE c.variable = 'entry note') AS note
        FROM (SELECT DISTINCT ON (vv.variable) vv.variable, vv.op,
                     coalesce(vv.value_text, vv.value_num::text) AS value
              FROM lab.variable_value vv
              WHERE vv.event_id = e.event_id
              ORDER BY vv.variable, vv.value_id DESC) c
        WHERE c.op = 'set'
    ) v ON true;

-- The fields of all of a subject's forms in one project, in the order the
-- per-subject, per-project CSV (web/forms/) lists them: form by form in the
-- order the forms were added to the subject (by name when two were added in
-- one transaction, which gives them the same created_at), and within a form in the order
-- the fields first appear across its versions (a field added in version 2
-- comes after version 1's). A variable on two forms is one column, listed
-- where it first appears. The versions counted are those up to the one each
-- subject form uses, and any its entries were made on; of a later version, the
-- fields an entry has been given a value for (filled in by a correction).
CREATE OR REPLACE FUNCTION lab.fn_subject_project_columns(p_subject_id text, p_project_id uuid)
RETURNS TABLE (column_no integer, variable text, label text, units text, value_type text,
               widget text, form_name text)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    WITH sf AS (
        SELECT s.subject_form_id, s.form_name, s.form_version,
               row_number() OVER (ORDER BY s.created_at, s.form_name) AS form_no
        FROM lab.subject_form s
        WHERE s.subject_id = p_subject_id AND s.project_id = p_project_id
    ), f AS (
        SELECT sf.form_no, sf.form_name, fv.version, sec.n AS section_no, fld.n AS field_no,
               fld.value AS field
        FROM sf
        JOIN lab.form_version fv ON fv.form_name = sf.form_name
        CROSS JOIN LATERAL jsonb_array_elements(fv.definition->'sections')
                               WITH ORDINALITY AS sec(value, n)
        CROSS JOIN LATERAL jsonb_array_elements(sec.value->'fields')
                               WITH ORDINALITY AS fld(value, n)
        WHERE fld.value->>'widget' NOT IN ('heading', 'instruction')
          AND (fv.version <= sf.form_version
               OR EXISTS (SELECT 1 FROM lab.observation_event o
                          WHERE o.subject_form_id = sf.subject_form_id
                            AND o.form_version = fv.version)
               OR EXISTS (SELECT 1 FROM lab.observation_event o
                          JOIN lab.variable_value vv ON vv.event_id = o.event_id
                          WHERE o.subject_form_id = sf.subject_form_id
                            AND vv.variable = fld.value->>'variable'))
    ), firsts AS (
        SELECT DISTINCT ON (f.field->>'variable')
               f.field->>'variable' AS variable, f.form_no, f.version, f.section_no,
               f.field_no, f.form_name, f.field
        FROM f
        ORDER BY f.field->>'variable', f.form_no, f.version, f.section_no, f.field_no
    )
    SELECT (row_number() OVER (ORDER BY x.form_no, x.version, x.section_no, x.field_no))::integer,
           x.variable, coalesce(x.field->>'label', v.label), v.units, v.value_type,
           x.field->>'widget', x.form_name
    FROM firsts x
    JOIN lab.variable v ON v.name = x.variable
    ORDER BY 1;
$$;

-- What is wrong with a tag filter, one row per faulty token; no rows means the
-- filter is sound. lab.fn_tag_match deliberately treats an unknown token as
-- "no entity has it", which is right for matching but makes a typo silent:
-- NotTags = 'qc:fial' excludes nothing and returns the failed recordings.
-- The vocabulary catches typos on write; clients call this once per query to
-- catch them on read. p_tokens is every token of the filter, whichever list
-- it came from. Reported: a namespace that does not exist, a namespace whose
-- tags cannot be put on p_kind, and (unless the token is 'ns:*') a tag that
-- is not registered. Blank tokens are ignored, as in lab.fn_tag_match.
CREATE OR REPLACE FUNCTION lab.fn_tag_filter_problems(
    p_kind   text,
    p_tokens text[]
) RETURNS TABLE (token text, problem text)
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT k.raw,
           CASE
               WHEN n.namespace IS NULL THEN
                   format('tag namespace %s does not exist', k.ns)
               WHEN NOT (p_kind = ANY (n.applies_to)) THEN
                   format('tags of namespace %s apply to %s only, not to %s',
                          k.ns, array_to_string(n.applies_to, ', '), p_kind)
               WHEN n.open_vocabulary THEN
                   format('tag %s is not registered, so nothing can carry it', k.t)
               ELSE
                   format('tag %s is not registered (values of %s: %s)', k.t, k.ns,
                          (SELECT coalesce(string_agg(v.value, ', ' ORDER BY v.value), 'none')
                           FROM lab.tag v WHERE v.namespace = k.ns))
           END
    FROM (SELECT u.raw, c.t, split_part(c.t, ':', 1) AS ns, c.t LIKE '%:*' AS wild
          FROM unnest(p_tokens) u(raw)
          CROSS JOIN LATERAL (SELECT lab.fn_canonical_tag(u.raw) AS t) c
          WHERE btrim(u.raw) <> '') k
    LEFT JOIN lab.tag_namespace n ON n.namespace = k.ns
    LEFT JOIN lab.tag t ON t.tag = k.t
    WHERE n.namespace IS NULL
       OR NOT (p_kind = ANY (n.applies_to))
       OR (NOT k.wild AND t.tag IS NULL);
$$;

-- ---------------------------------------------------------------------------
-- Searching listed directories: the schedule
-- ---------------------------------------------------------------------------
-- When each directory of lab.scan_directory is to be searched next is
-- defined here and nowhere else: the tool asks lab.fn_scan_due which
-- directories to search, the app shows lab.scan_directory_status, and
-- neither does arithmetic on times. p_now is the clock the question is asked
-- at (the tests pass fixed instants); it is not an "as of": the runs counted
-- are all the runs there are.
--
-- Every duration is built with make_interval(mins => ...), which has no day
-- or month part, and the only use of a time zone is the directory's own, by
-- name. So the answer depends on p_now and the rows alone, never on the
-- session's TimeZone setting. It also means an interval of 1440 minutes is
-- 24 hours, not "the same time tomorrow": across a daylight-saving change a
-- daily search moves by an hour on the wall clock, and the window, which is
-- wall-clock, is what keeps it at night.

-- Whether the directory's window is open at p_now: the wall-clock time in
-- the directory's time zone is in [window_start, window_end), which wraps
-- midnight when start > end. No window is always open. NULL when there is no
-- such directory. This is the window test alone -- it does not look at mode
-- or at the schedule -- and it is cheap: the tool asks it again before each
-- group it registers.
--
-- Daylight saving needs no special case. On the day the clocks go forward
-- the skipped hour never appears on the wall clock, so a window that lies
-- inside it does not open that day; on the day they go back the repeated
-- hour appears twice and a window inside it is open twice, which is
-- harmless.
CREATE OR REPLACE FUNCTION lab.fn_scan_window_open(
    p_scan_directory_id integer,
    p_now               timestamptz DEFAULT now()
) RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE
               WHEN d.window_start IS NULL THEN true
               WHEN d.window_start < d.window_end THEN
                   w.local_time >= d.window_start AND w.local_time < d.window_end
               ELSE
                   w.local_time >= d.window_start OR w.local_time < d.window_end
           END
    FROM lab.scan_directory d
    CROSS JOIN LATERAL (
        SELECT (coalesce(p_now, now()) AT TIME ZONE d.time_zone)::time AS local_time) w
    WHERE d.scan_directory_id = p_scan_directory_id;
$$;

-- The schedule: one row per directory, with its settings (the window as
-- 'HH24:MI' text, the interval and the minimum age as whole minutes), its
-- storage root's name, its latest run, and what follows from them at p_now.
--
-- A *scheduled* run is one with a due_at; a run made by hand has none and
-- never moves the schedule. due_at is taken from the latest scheduled run
-- that has a result (latest by scan_run_id):
--
--   none yet       the directory's created_at;
--   'ok'           that run's due_at plus the interval -- its due_at, not
--                  the time it actually ran, so a daily search does not start
--                  a little later every day. When that is more than one
--                  interval before p_now (the scheduler was stopped, the
--                  directory was 'off') it is p_now: one search is owed, not
--                  one for every interval missed;
--   'partial'      p_now: the rest is done at once, which with a window
--                  means at its next opening;
--   'failed',      that run's finished_at plus the interval or 60 minutes,
--   'unreachable'  whichever is shorter.
--
-- is_due       mode <> 'off', p_now >= due_at and the window is open.
-- is_overdue   mode <> 'off' and no scheduled search has ended 'ok' for more
--              than one interval plus 26 hours after one was due: p_now >
--              D + interval + 26 h, where D is the last 'ok' scheduled run's
--              due_at plus the interval (created_at when there is none), or
--              mode_changed_at when that is later.
-- is_running   the latest run of any kind has no result and started less
--              than 24 hours before p_now. Without a result after that, it
--              was interrupted.
-- n_pending,   files of the scan memory under this directory (same storage
-- n_held       root, path below it, compared as trg_scan_directory_policy
--              compares) whose latest row is 'pending' / 'held'.
--
-- Three points the rule above leaves open are settled on the side of
-- searching, and of saying so:
--
--   * A run with no result does not count. While it is running, and after it
--     was interrupted, the directory is as due as it was before: is_due does
--     not look at is_running. A second process is kept out by the tool's
--     advisory lock, and a search made twice registers nothing twice; a
--     schedule that waited for a run that died would stop searching.
--   * is_overdue is anchored on the last 'ok' search, not on due_at. due_at
--     moves with every 'failed', 'unreachable' or 'partial' run and with
--     p_now itself once it is far behind, so "p_now > due_at + interval +
--     26 h" would never be true for a directory whose searches fail every
--     hour, or whose scheduler has been stopped for a week -- the two cases
--     the flag is for.
--   * A directory turned on after being 'off' is due at once -- a search is
--     owed -- but not overdue for the time it was off: the count for
--     is_overdue starts again at mode_changed_at. The row does not say what
--     the mode was before, so every change of mode restarts it; a change
--     between 'report' and 'register' therefore puts an overdue alarm off,
--     by one interval plus 26 hours at most.
CREATE OR REPLACE FUNCTION lab.fn_scan_status(p_now timestamptz DEFAULT now())
RETURNS TABLE (
    scan_directory_id    integer,
    storage_root_id      smallint,
    storage_root         text,
    relative_path        text,
    layout               text,
    rig                  text,
    pair_with            integer,
    time_zone            text,
    scan_interval_min    integer,
    window_start_text    text,
    window_end_text      text,
    min_age_min          integer,
    mode                 text,
    mode_changed_at      timestamptz,
    notes                text,
    created_at           timestamptz,
    created_by           uuid,
    created_login        text,
    last_run_id          bigint,
    last_run_command     text,
    last_run_mode        text,
    last_run_started_at  timestamptz,
    last_run_outcome     text,
    last_run_finished_at timestamptz,
    last_ok_run_id       bigint,
    last_ok_due_at       timestamptz,
    last_ok_finished_at  timestamptz,
    due_at               timestamptz,
    window_open          boolean,
    is_due               boolean,
    is_overdue           boolean,
    is_running           boolean,
    n_pending            integer,
    n_held               integer
)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    WITH b AS (
        SELECT d.*, sr.name AS root_name, c.t,
               make_interval(mins => d.scan_interval_min) AS every,
               lab.fn_scan_window_open(d.scan_directory_id, c.t) AS is_open,
               lr.scan_run_id AS lr_id, lr.command AS lr_command, lr.mode AS lr_mode,
               lr.started_at AS lr_started_at, lr.outcome AS lr_outcome,
               lr.finished_at AS lr_finished_at,
               ls.outcome AS ls_outcome, ls.due_at AS ls_due_at, ls.finished_at AS ls_finished_at,
               lo.scan_run_id AS lo_id, lo.due_at AS lo_due_at, lo.finished_at AS lo_finished_at
        FROM lab.scan_directory d
        CROSS JOIN (SELECT coalesce(p_now, now()) AS t) c
        JOIN lab.storage_root sr ON sr.root_id = d.storage_root_id
        -- the latest run of any kind, with its result if it has one
        LEFT JOIN LATERAL (
            SELECT r.scan_run_id, r.command, r.mode, r.started_at, x.outcome, x.finished_at
            FROM lab.scan_run r
            LEFT JOIN lab.scan_run_result x ON x.scan_run_id = r.scan_run_id
            WHERE r.scan_directory_id = d.scan_directory_id
            ORDER BY r.scan_run_id DESC
            LIMIT 1
        ) lr ON true
        -- the latest scheduled run that has a result
        LEFT JOIN LATERAL (
            SELECT r.due_at, x.outcome, x.finished_at
            FROM lab.scan_run r
            JOIN lab.scan_run_result x ON x.scan_run_id = r.scan_run_id
            WHERE r.scan_directory_id = d.scan_directory_id AND r.due_at IS NOT NULL
            ORDER BY r.scan_run_id DESC
            LIMIT 1
        ) ls ON true
        -- the latest scheduled run that ended 'ok'
        LEFT JOIN LATERAL (
            SELECT r.scan_run_id, r.due_at, x.finished_at
            FROM lab.scan_run r
            JOIN lab.scan_run_result x ON x.scan_run_id = r.scan_run_id
            WHERE r.scan_directory_id = d.scan_directory_id AND r.due_at IS NOT NULL
              AND x.outcome = 'ok'
            ORDER BY r.scan_run_id DESC
            LIMIT 1
        ) lo ON true
    ), s AS (
        SELECT b.*,
               CASE
                   WHEN b.ls_outcome IS NULL THEN b.created_at
                   WHEN b.ls_outcome = 'ok' THEN
                       CASE WHEN b.ls_due_at + b.every < b.t - b.every THEN b.t
                            ELSE b.ls_due_at + b.every END
                   WHEN b.ls_outcome = 'partial' THEN b.t
                   ELSE b.ls_finished_at + least(b.every, make_interval(mins => 60))
               END AS next_due,
               greatest(coalesce(b.lo_due_at + b.every, b.created_at),
                        b.mode_changed_at) AS ok_due
        FROM b
    ), n AS (
        SELECT d.scan_directory_id,
               count(*) FILTER (WHERE l.status = 'pending') AS n_pending,
               count(*) FILTER (WHERE l.status = 'held')    AS n_held
        FROM lab.scan_directory d
        JOIN lab.scan_file_latest l
          ON l.storage_root_id = d.storage_root_id
         AND starts_with(lower(l.relative_path), lower(d.relative_path) || '/')
        WHERE l.status IN ('pending', 'held')
        GROUP BY d.scan_directory_id
    )
    SELECT s.scan_directory_id, s.storage_root_id, s.root_name, s.relative_path, s.layout,
           s.rig, s.pair_with, s.time_zone, s.scan_interval_min,
           to_char(s.window_start, 'HH24:MI'), to_char(s.window_end, 'HH24:MI'),
           s.min_age_min, s.mode, s.mode_changed_at, s.notes, s.created_at, s.created_by,
           s.created_login,
           s.lr_id, s.lr_command, s.lr_mode, s.lr_started_at, s.lr_outcome, s.lr_finished_at,
           s.lo_id, s.lo_due_at, s.lo_finished_at,
           s.next_due,
           s.is_open,
           s.mode <> 'off' AND s.t >= s.next_due AND s.is_open,
           s.mode <> 'off' AND s.t > s.ok_due + s.every + make_interval(mins => 26 * 60),
           s.lr_id IS NOT NULL AND s.lr_outcome IS NULL
               AND s.lr_started_at > s.t - make_interval(mins => 24 * 60),
           coalesce(n.n_pending, 0)::integer, coalesce(n.n_held, 0)::integer
    FROM s
    LEFT JOIN n ON n.scan_directory_id = s.scan_directory_id
    ORDER BY s.root_name, s.relative_path, s.scan_directory_id;
$$;

-- The schedule now. What the app's list of directories shows.
CREATE VIEW lab.scan_directory_status AS
    SELECT * FROM lab.fn_scan_status(now());

-- The directories to search at p_now, the one longest due first. What the
-- scheduled run of the tool reads.
CREATE OR REPLACE FUNCTION lab.fn_scan_due(p_now timestamptz DEFAULT now())
RETURNS SETOF lab.scan_directory_status
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT * FROM lab.fn_scan_status(p_now) s
    WHERE s.is_due
    ORDER BY s.due_at, s.scan_directory_id;
$$;

-- ---------------------------------------------------------------------------
-- IACUC protocols: the expiry rule and the assignment log's write path
-- ---------------------------------------------------------------------------
-- Whether a protocol whose approval ends on p_expires_on has expired at the
-- instant p_at (default now): true when the lab's calendar date at p_at is
-- later than p_expires_on. A protocol is in force through its expiration
-- date, the last day of its approval period. The lab's date is the date in
-- America/New_York, the zone the lab works in and the one the Master Log's
-- dates are read in; the instant is converted to that zone by name, so the
-- answer never depends on the session's TimeZone (current_date would: at
-- 21:00 in Maryland it is already the next day in UTC). NULL when
-- p_expires_on is NULL: an expiry that is not recorded is not taken as
-- passed. A lab in another zone changes the one name here.
CREATE OR REPLACE FUNCTION lab.fn_protocol_expired(
    p_expires_on date,
    p_at         timestamptz DEFAULT now()
) RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT (coalesce(p_at, now()) AT TIME ZONE 'America/New_York')::date > p_expires_on;
$$;

-- The one write entry point for putting a subject on a protocol, used by
-- every client:
--
--     SELECT lab.fn_assign_protocol('SUBJ-ID-0421', 'R-JUN-22-31', DATE '2026-03-02');
--     SELECT lab.fn_assign_protocol('SUBJ-ID-0007', 'R-JUN-22-31',
--                p_attributes => '{"import": {"sheet": "CarasLab Master Log"}}');
--
-- p_assigned_on is the date the record gives; leave it NULL when the record
-- gives none ("not recorded"). p_by is the person entering it (default: the
-- person mapped to the login). Everything else -- an unknown subject or
-- protocol, the protocol the subject is on already, a date earlier than the
-- current assignment's -- is left to trg_protocol_assignment_policy, so a raw
-- INSERT behaves the same. Returns the assignment_id.
CREATE OR REPLACE FUNCTION lab.fn_assign_protocol(
    p_subject_id    text,
    p_protocol_code text,
    p_assigned_on   date  DEFAULT NULL,
    p_note          text  DEFAULT NULL,
    p_attributes    jsonb DEFAULT NULL,
    p_by            uuid  DEFAULT NULL
) RETURNS bigint
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_out bigint;
BEGIN
    IF p_subject_id IS NULL THEN
        RAISE EXCEPTION 'a subject id is required';
    END IF;
    IF p_protocol_code IS NULL THEN
        RAISE EXCEPTION 'a protocol code is required';
    END IF;
    INSERT INTO lab.protocol_assignment (subject_id, protocol_code, assigned_on, note,
                                         attributes, assigned_by)
    VALUES (p_subject_id, p_protocol_code, p_assigned_on, p_note,
            coalesce(p_attributes, '{}'::jsonb), p_by)
    RETURNING assignment_id INTO v_out;
    RETURN v_out;
END;
$$;

-- Withdraw an assignment entered in error, with the reason:
--
--     SELECT lab.fn_withdraw_protocol_assignment(42, 'entered for the wrong animal');
--
-- The row stays in the log; it is no longer anyone's current protocol and no
-- longer counted (lab.protocol_assignment_current, lab.protocol_usage). An
-- assignment is withdrawn once (trg_protocol_assignment_withdrawal_policy).
-- Returns the withdrawal_id.
CREATE OR REPLACE FUNCTION lab.fn_withdraw_protocol_assignment(
    p_assignment_id bigint,
    p_reason        text,
    p_by            uuid DEFAULT NULL
) RETURNS bigint
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_out bigint;
BEGIN
    IF p_assignment_id IS NULL THEN
        RAISE EXCEPTION 'an assignment id is required';
    END IF;
    IF p_reason IS NULL OR btrim(p_reason) = '' THEN
        RAISE EXCEPTION USING
            MESSAGE = 'a reason is required to withdraw a protocol assignment',
            HINT    = 'Say why the assignment was entered in error.';
    END IF;
    INSERT INTO lab.protocol_assignment_withdrawal (assignment_id, reason, withdrawn_by)
    VALUES (p_assignment_id, p_reason, p_by)
    RETURNING withdrawal_id INTO v_out;
    RETURN v_out;
END;
$$;

-- Register the pups of a litter as subjects: one lab.subject row and one
-- birth event per pup, all of them or none:
--
--     SELECT * FROM lab.fn_add_litter_pups('LITTER-ID-31',
--         '[{"subject_id": "SUBJ-ID-0501", "sex": "F"},
--           {"subject_id": "SUBJ-ID-0502", "sex": "M", "birth_weight_g": "2.9"}]',
--         p_project_id => '...');
--
-- p_pups is a JSON array of objects; a pup's members are subject_id
-- (required), sex ('M', 'F' or 'U'; not given is 'U', undetermined) and
-- birth_weight_g (a number, or a number as text; read from its text, so
-- every digit is kept). Another member is refused, never ignored.
--
-- What is recorded about a pup comes from the records it belongs to: its
-- date of birth is the litter's born_on, its dam and sire are those of the
-- litter's breeder pair (one the pair does not name is not recorded), its
-- source is 'bred_in_house'. The birth event is filed at 12:00 in
-- America/New_York on that date with attributes.occurred_precision = 'day':
-- the record gives a date, not a time (the rule of a date-only session,
-- nas-import.md). A litter with no born_on is refused, since a birth cannot
-- be filed without its date. p_species_code is the pups' species; not given,
-- it is their parents' when both have the same one recorded, and otherwise
-- the call is refused rather than a species guessed.
--
-- The litter itself is not changed: n_pups is the count the breeding record
-- gives, whatever number of pups is registered, now or later. A subject that
-- exists already is refused (file its birth with a birth event). Returns
-- each pup's subject_id and birth event_id, in the order given.
CREATE OR REPLACE FUNCTION lab.fn_add_litter_pups(
    p_litter_id    text,
    p_pups         jsonb,
    p_project_id   uuid,
    p_species_code text DEFAULT NULL,
    p_by           uuid DEFAULT NULL
) RETURNS TABLE (subject_id text, event_id uuid)
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE
    v_litter  lab.litter%ROWTYPE;
    v_dam     text;
    v_sire    text;
    v_species text := p_species_code;
    v_by      uuid := coalesce(p_by, lab.fn_current_person());
    v_bad     text;
    v_pup     jsonb;
    v_id      text;
    v_event   uuid;
BEGIN
    IF p_litter_id IS NULL THEN
        RAISE EXCEPTION 'a litter id is required';
    END IF;
    IF p_project_id IS NULL THEN
        RAISE EXCEPTION 'a project is required: every subject belongs to one';
    END IF;
    IF p_pups IS NULL OR jsonb_typeof(p_pups) <> 'array' OR jsonb_array_length(p_pups) = 0 THEN
        RAISE EXCEPTION 'the pups must be a JSON array of at least one object';
    END IF;

    -- the shape of the list, before anything is locked or written
    SELECT string_agg(format('pup %s %s', n, problem), '; ' ORDER BY n) INTO v_bad
    FROM (
        SELECT n, CASE
            WHEN jsonb_typeof(pup) <> 'object' THEN 'is not an object'
            WHEN EXISTS (SELECT 1 FROM jsonb_object_keys(pup) k
                         WHERE k NOT IN ('subject_id', 'sex', 'birth_weight_g'))
                THEN 'has a member other than subject_id, sex and birth_weight_g'
            WHEN jsonb_typeof(pup -> 'subject_id') IS DISTINCT FROM 'string'
                 OR btrim(pup ->> 'subject_id') = '' THEN 'has no subject id'
            WHEN coalesce(pup ->> 'sex', 'U') NOT IN ('M', 'F', 'U')
                THEN format('(%s) has the sex "%s": it is M, F or U',
                            pup ->> 'subject_id', pup ->> 'sex')
            WHEN coalesce(jsonb_typeof(pup -> 'birth_weight_g'), 'null') = 'null' THEN NULL
            WHEN jsonb_typeof(pup -> 'birth_weight_g') NOT IN ('number', 'string')
                 OR NOT (pup ->> 'birth_weight_g') ~ '^[0-9]+([.][0-9]+)?$'
                 OR (pup ->> 'birth_weight_g') ~ '^[0.]+$'
                THEN format('(%s) has the birth weight "%s": it is a number of grams above 0',
                            pup ->> 'subject_id', pup ->> 'birth_weight_g')
            END AS problem
        FROM jsonb_array_elements(p_pups) WITH ORDINALITY AS a(pup, n)
    ) x WHERE problem IS NOT NULL;
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'the pups cannot be registered: %', v_bad;
    END IF;
    -- an id is one id whatever its case and leading zeros (uq_subject_id_key)
    SELECT string_agg(ids, ', ' ORDER BY ids) INTO v_bad
    FROM (SELECT string_agg(DISTINCT pup ->> 'subject_id', ' = ') AS ids
          FROM jsonb_array_elements(p_pups) AS a(pup)
          GROUP BY lab.fn_subject_id_key(pup ->> 'subject_id')
          HAVING count(*) > 1) x;
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'the pups cannot be registered: named more than once: %', v_bad;
    END IF;

    -- the litter and its pair, held as they are until the births are written
    SELECT * INTO v_litter FROM lab.litter l WHERE l.litter_id = p_litter_id FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'there is no litter %', p_litter_id;
    END IF;
    IF v_litter.born_on IS NULL THEN
        RAISE EXCEPTION USING
            MESSAGE = format('litter %s has no date of birth, so its births cannot be filed',
                             p_litter_id),
            HINT    = 'Record the litter''s born_on first.';
    END IF;
    SELECT p.dam_subject_id, p.sire_subject_id INTO v_dam, v_sire
    FROM lab.breeder_pair p WHERE p.pair_code = v_litter.pair_code FOR SHARE;

    IF v_species IS NULL THEN
        SELECT d.species_code INTO v_species
        FROM lab.subject d JOIN lab.subject s ON s.species_code = d.species_code
        WHERE d.subject_id = v_dam AND s.subject_id = v_sire;
        IF v_species IS NULL THEN
            RAISE EXCEPTION USING
                MESSAGE = format('give the species of the pups: litter %s does not have a dam '
                                 'and a sire recorded with one species', p_litter_id);
        END IF;
    END IF;

    SELECT string_agg(s.subject_id, ', ' ORDER BY s.subject_id) INTO v_bad
    FROM lab.subject s
    WHERE lab.fn_subject_id_key(s.subject_id)
          IN (SELECT lab.fn_subject_id_key(pup ->> 'subject_id')
              FROM jsonb_array_elements(p_pups) AS a(pup));
    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION 'the pups cannot be registered: in the database already: %', v_bad;
    END IF;

    FOR v_pup IN SELECT pup FROM jsonb_array_elements(p_pups) WITH ORDINALITY AS a(pup, n)
                 ORDER BY n
    LOOP
        v_id := v_pup ->> 'subject_id';
        INSERT INTO lab.subject (subject_id, project_id, species_code, sex, source,
                                 date_of_birth, created_by)
        VALUES (v_id, p_project_id, v_species, coalesce(v_pup ->> 'sex', 'U'), 'bred_in_house',
                v_litter.born_on, v_by);
        INSERT INTO lab.event (event_type, subject_id, occurred_at, recorded_by, attributes)
        VALUES ('birth', v_id,
                (v_litter.born_on + time '12:00') AT TIME ZONE 'America/New_York', v_by,
                '{"occurred_precision": "day"}')
        RETURNING lab.event.event_id INTO v_event;
        INSERT INTO lab.birth_event (event_id, dam_subject_id, sire_subject_id, litter_id,
                                     birth_weight_g)
        VALUES (v_event, v_dam, v_sire, p_litter_id, (v_pup ->> 'birth_weight_g')::numeric);
        subject_id := v_id;
        event_id := v_event;
        RETURN NEXT;
    END LOOP;
END;
$$;

-- The subject ids the next p_count pups get: 'SUBJ-ID-' and the numbers after
-- the highest one in use, counting on from it and never filling a gap, each
-- written with at least four digits:
--
--     SELECT * FROM lab.fn_next_pup_ids(2);     -- 1 SUBJ-ID-0502, 2 SUBJ-ID-0503
--
-- This is the one definition of that sequence. An id counts when it is
-- 'SUBJ-ID-' and digits, however many and with whatever leading zeros, and in
-- any case (lab.fn_subject_id_key: 'subj-id-0502' takes the number 502 too);
-- the numbers are compared as numeric, so none is too long. It only reads,
-- and reserves nothing: the ids are shown before anything is written, and of
-- two writers given the same ids the second is refused (uq_subject_id_key).
CREATE OR REPLACE FUNCTION lab.fn_next_pup_ids(p_count integer)
RETURNS TABLE (ordinal integer, subject_id text)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF p_count IS NULL OR p_count NOT BETWEEN 1 AND 1000 THEN
        RAISE EXCEPTION 'the number of pup ids asked for must be from 1 to 1000 (got %)',
            coalesce(p_count::text, 'NULL');
    END IF;
    RETURN QUERY
    SELECT n.k, 'SUBJ-ID-' || lpad(n.id_number, greatest(4, length(n.id_number)), '0')
    FROM (SELECT g.k, (h.highest + g.k)::text AS id_number
          FROM (SELECT coalesce(max(substr(x.id_key, 9)::numeric), 0) AS highest
                FROM (SELECT lab.fn_subject_id_key(s.subject_id) AS id_key
                      FROM lab.subject s) x
                WHERE x.id_key ~ '^subj-id-[0-9]+$') h,
               generate_series(1, p_count) AS g(k)) n
    ORDER BY n.k;
END;
$$;

-- ---------------------------------------------------------------------------
-- Integrity report
-- ---------------------------------------------------------------------------
-- Class-table inheritance has one hole no declarative constraint can close:
-- the composite FK guarantees a detail row cannot attach to an event of the
-- wrong type, but nothing forces a detail row to exist at all. A client that
-- inserts the base event and then dies before the detail insert (or any writer
-- that skips the paired-insert transaction) leaves a typed event with no
-- payload, which reads as a real event everywhere and renders as a blank row.
--
-- PostgreSQL cannot express "every event has a detail row" as a constraint --
-- it would need to be deferred across two tables -- so it is a scheduled check
-- instead. Run it from cron / a monitoring job; an empty result means healthy.
--
--     SELECT * FROM lab.fn_check_integrity();
--
-- jit is off for it: the checks are one statement of about 20 parts, whose
-- total cost passes jit_above_cost, and compiling them all took longer
-- (about 5 s) than running them.
CREATE OR REPLACE FUNCTION lab.fn_check_integrity()
RETURNS TABLE (severity text, check_name text, subject text, detail text)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp SET jit = off AS $$
    -- Typed events whose detail row was never written.
    SELECT 'error', 'event_missing_detail', e.event_id::text,
           format('%s event has no row in lab.%s_event', e.event_type, e.event_type)
    FROM lab.event e
    WHERE e.event_id NOT IN (
        SELECT event_id FROM lab.birth_event
        UNION ALL SELECT event_id FROM lab.surgery_event
        UNION ALL SELECT event_id FROM lab.recording_event
        UNION ALL SELECT event_id FROM lab.behavior_event
        UNION ALL SELECT event_id FROM lab.husbandry_event
        UNION ALL SELECT event_id FROM lab.endpoint_event
        UNION ALL SELECT event_id FROM lab.histology_event
        UNION ALL SELECT event_id FROM lab.analysis_event
        UNION ALL SELECT event_id FROM lab.observation_event)

    UNION ALL
    -- Non-analysis events with no subject. event_subject_required_ck rejects
    -- these on insert; this reports rows that predate the constraint in a
    -- database migrated from the first pre-launch schema (where it may be
    -- NOT VALID).
    SELECT 'warning', 'event_missing_subject', e.event_id::text,
           format('%s event has no subject_id', e.event_type)
    FROM lab.event e
    WHERE e.subject_id IS NULL AND e.event_type <> 'analysis'

    UNION ALL
    -- Artifacts whose file failed its most recent integrity check. By file,
    -- not by row (lab.artifact_verification_latest): a correction inserts a
    -- new artifact row for the same file, and the failure must follow it.
    SELECT 'error', 'artifact_verification_failed', a.artifact_id::text,
           format('latest verification is %s (%s)', v.status, v.verified_at)
    FROM lab.artifact_present a
    JOIN lab.artifact_verification_latest v ON v.artifact_id = a.artifact_id
    WHERE v.status <> 'ok'

    UNION ALL
    -- Recorded before it happened: usually a timezone bug in a client.
    SELECT 'warning', 'event_recorded_before_occurred', e.event_id::text,
           format('occurred_at %s is after recorded_at %s', e.occurred_at, e.recorded_at)
    FROM lab.event e
    WHERE e.occurred_at > e.recorded_at + interval '24 hours'

    UNION ALL
    -- Active artifacts whose file has never been checked at all (again by
    -- file, so a correction does not make a verified file look unchecked).
    SELECT 'warning', 'artifact_never_verified', a.artifact_id::text,
           format('registered %s, no verification recorded', a.created_at)
    FROM lab.artifact_present a
    WHERE NOT EXISTS (SELECT 1 FROM lab.artifact_verification_latest v
                      WHERE v.artifact_id = a.artifact_id)

    UNION ALL
    -- Active artifacts whose producing event has been corrected: the current
    -- version of the event lists no files while these stay attached to a row
    -- event_active hides. Supersede each such artifact with
    -- produced_by_event_id set to the current event (CarasLabDB.supersedeEvent
    -- does this as part of the correction).
    SELECT 'warning', 'artifact_producer_superseded', a.artifact_id::text,
           format('produced by event %s, which is superseded by event %s',
                  a.produced_by_event_id, s.event_id)
    FROM lab.artifact_active a
    JOIN lab.event s ON s.supersedes = a.produced_by_event_id

    UNION ALL
    -- Active corrections that dropped tags: an active event or artifact whose
    -- superseded predecessor has current tags that were never carried onto
    -- it. The clients copy the current tags forward when they insert a
    -- correction; this catches corrections made some other way. A tag counts
    -- as carried when the successor has any assignment row for it (it may
    -- since have been removed on purpose) or, in a single-valued namespace,
    -- any row in that namespace (it has since been given another value). One
    -- row per successor, listing the missing tags.
    SELECT 'warning', 'tag_not_carried_forward', s.entity_id,
           format('supersedes %s %s, whose current tags were not carried forward: %s',
                  s.entity_kind, s.old_id, string_agg(o.tag, ', ' ORDER BY o.tag))
    FROM (SELECT 'event'::text AS entity_kind, e.event_id::text AS entity_id,
                 e.supersedes::text AS old_id
          FROM lab.event_active e WHERE e.supersedes IS NOT NULL
          UNION ALL
          SELECT 'artifact', a.artifact_id::text, a.supersedes::text
          FROM lab.artifact_active a WHERE a.supersedes IS NOT NULL) s
    JOIN lab.tag_current o ON o.entity_kind = s.entity_kind AND o.entity_id = s.old_id
    JOIN lab.tag_namespace n ON n.namespace = o.namespace
    WHERE NOT EXISTS (
        SELECT 1 FROM lab.tag_assignment x
        JOIN lab.tag xt ON xt.tag = x.tag
        WHERE x.entity_kind = s.entity_kind
          AND coalesce(x.event_id::text, x.artifact_id::text, x.subject_id,
                       x.session_id::text, x.project_id::text) = s.entity_id
          AND (x.tag = o.tag OR (n.cardinality = 'single' AND xt.namespace = o.namespace)))
    GROUP BY s.entity_kind, s.entity_id, s.old_id

    UNION ALL
    -- Active artifacts filed under a different animal or session than the
    -- event that produced them. trg_artifact_matches_event rejects these on
    -- insert; this reports rows that predate it (pre-launch schema version 4).
    SELECT 'warning', 'artifact_event_mismatch', a.artifact_id::text,
           format('filed under subject %s / session %s, but producing event %s is about '
                  'subject %s / session %s',
                  coalesce(a.subject_id, 'none'), coalesce(a.session_id::text, 'none'),
                  e.event_id, coalesce(e.subject_id, 'none'), coalesce(e.session_id::text, 'none'))
    FROM lab.artifact_active a
    JOIN lab.event e ON e.event_id = a.produced_by_event_id
    WHERE (a.subject_id IS NOT NULL AND e.subject_id IS NOT NULL AND a.subject_id <> e.subject_id)
       OR (a.session_id IS NOT NULL AND e.session_id IS NOT NULL AND a.session_id <> e.session_id)

    UNION ALL
    -- Active corrections that dropped every input: an active event whose
    -- superseded predecessor consumed artifacts while it declares none, so
    -- lineage through it stops. CarasLabDB copies the edges forward; this
    -- catches corrections made some other way. A correction that re-declares
    -- a different, non-empty set of inputs is deliberate and not reported.
    SELECT 'warning', 'input_not_carried_forward', e.event_id::text,
           format('supersedes event %s, which consumed %s artifact(s), but declares no inputs',
                  e.supersedes,
                  (SELECT count(*) FROM lab.event_input o WHERE o.event_id = e.supersedes))
    FROM lab.event_active e
    WHERE e.supersedes IS NOT NULL
      AND EXISTS (SELECT 1 FROM lab.event_input o WHERE o.event_id = e.supersedes)
      AND NOT EXISTS (SELECT 1 FROM lab.event_input n WHERE n.event_id = e.event_id)

    UNION ALL
    -- More than one current tag in a single-valued namespace on one entity.
    -- trg_tag_assignment_policy prevents it; this reports assignments that
    -- raced before pre-launch schema version 4 made the check race-free.
    SELECT 'error', 'tag_cardinality_violation', c.entity_id,
           format('%s has %s current tags in single-valued namespace %s: %s',
                  c.entity_kind, count(*), c.namespace, string_agg(c.tag, ', ' ORDER BY c.tag))
    FROM lab.tag_current c
    JOIN lab.tag_namespace n ON n.namespace = c.namespace
    WHERE n.cardinality = 'single'
    GROUP BY c.entity_kind, c.entity_id, c.namespace
    HAVING count(*) > 1

    UNION ALL
    -- Active artifacts whose producing event has been retracted (in its
    -- current version): the event was withdrawn but its files are still
    -- listed. Retract each file too, or supersede it with
    -- produced_by_event_id set to the event it belongs to.
    SELECT 'warning', 'artifact_producer_retracted', a.artifact_id::text,
           format('produced by event %s, which was retracted: %s', r.event_id, r.reason)
    FROM lab.artifact_active a
    JOIN lab.retraction r ON r.event_id = lab.fn_event_current(a.produced_by_event_id)

    UNION ALL
    -- Active events that consumed an artifact since retracted: the analysis
    -- rests on a file the lab has withdrawn.
    SELECT 'warning', 'input_retracted', e.event_id::text,
           format('consumed artifact %s, which was retracted: %s', ei.artifact_id, r.reason)
    FROM lab.event_active e
    JOIN lab.event_input ei ON ei.event_id = e.event_id
    JOIN lab.retraction r ON r.artifact_id = lab.fn_artifact_current(ei.artifact_id)

    UNION ALL
    -- Two present artifacts at one path: the file can only be one of them. A
    -- file overwritten without a 'replaced' disposition shows up here.
    SELECT 'warning', 'duplicate_active_path',
           a.storage_root_id || ':' || a.relative_path,
           format('%s present artifacts share this path', count(*))
    FROM lab.artifact_present a
    GROUP BY a.storage_root_id, a.relative_path
    HAVING count(*) > 1

    UNION ALL
    -- A file recorded as replaced, moved or deleted that a later check found
    -- at its path with its bytes: one of the two records is wrong.
    SELECT 'warning', 'disposed_file_found', a.artifact_id::text,
           format('recorded as %s at %s, but verified ok at %s', d.disposition,
                  d.occurred_at, v.verified_at)
    FROM lab.artifact_active a
    JOIN lab.artifact_disposition_latest d
      ON d.artifact_id = a.artifact_id AND d.disposition <> 'restored'
    JOIN lab.artifact_verification_latest v
      ON v.artifact_id = a.artifact_id AND v.status = 'ok' AND v.verified_at > d.occurred_at

    UNION ALL
    -- Active form entries whose current values break the rules of the form
    -- version they were made on: a required value unset, a number outside its
    -- range, a choice that is not an option, a variable whose units are no
    -- longer the field's. lab.fn_record_observation refuses such entries; this
    -- catches values changed afterwards by another client
    -- (lab.fn_set_variable / fn_unset_variable on the event). Variables on the
    -- event that are not fields of its form are not judged.
    SELECT 'warning', 'observation_invalid', oa.event_id::text,
           format('entry on form %s version %s: %s', oa.form_name, oa.form_version,
                  string_agg(p.field || ': ' || p.problem, '; ' ORDER BY p.field))
    FROM lab.observation_active oa
    CROSS JOIN LATERAL lab.fn_observation_problems(oa.form_name, oa.form_version,
                                                   oa.field_values, true) p
    GROUP BY oa.event_id, oa.form_name, oa.form_version

    UNION ALL
    -- Forms in use with a field under a retired variable: every new entry with
    -- that field is refused. trg_variable_guard refuses the retirement and
    -- trg_subject_form_version_policy a move onto such a version; this reports
    -- one that got there another way (triggers off, or before the rule). One
    -- row per form version and variable.
    SELECT 'warning', 'form_variable_retired', format('%s version %s', u.form_name, u.form_version),
           format('the variable %s is retired, but %s subject form(s) in use have a field stored '
                  'under it, so entries with that field are refused', v.name, u.n)
    FROM (SELECT sf.form_name, sf.form_version, count(*) AS n
          FROM lab.subject_form sf WHERE sf.retired_at IS NULL
          GROUP BY sf.form_name, sf.form_version) u
    JOIN lab.form_version fv ON fv.form_name = u.form_name AND fv.version = u.form_version
    CROSS JOIN LATERAL lab.fn_form_fields(fv.definition) f
    JOIN lab.variable v ON v.name = f.variable AND v.retired_at IS NOT NULL

    UNION ALL
    -- Two directories to search, neither 'off', that are the same directory
    -- or one inside the other on one storage root: the files of the inner
    -- one are searched by two runs. trg_scan_directory_policy refuses such a
    -- row, but it is a trigger, not a constraint: this reports a pair that
    -- got past it (rows loaded with triggers off, or two writers under a
    -- snapshot isolation level). One row per pair, under the lower id.
    SELECT 'warning', 'scan_directory_overlap', a.scan_directory_id::text,
           format('directory %s on storage root %s and scan directory %s (%s) are equal or nested',
                  a.relative_path, a.storage_root_id, b.scan_directory_id, b.relative_path)
    FROM lab.scan_directory a
    JOIN lab.scan_directory b
      ON b.storage_root_id = a.storage_root_id
     AND b.scan_directory_id > a.scan_directory_id
     AND (   lower(b.relative_path) = lower(a.relative_path)
          OR starts_with(lower(b.relative_path), lower(a.relative_path) || '/')
          OR starts_with(lower(a.relative_path), lower(b.relative_path) || '/'))
    WHERE a.mode <> 'off' AND b.mode <> 'off'

    UNION ALL
    -- Active births whose dam or sire is not the one of the pair their
    -- litter is of: one of the two records is wrong. A parent that one side
    -- does not record is not a disagreement. A warning, like
    -- artifact_event_mismatch: nothing is lost, a person decides which
    -- record is right.
    SELECT 'warning', 'birth_parents_disagree_with_litter', e.event_id::text,
           format('litter %s is of pair %s (dam %s, sire %s), but the birth names dam %s, '
                  'sire %s', l.litter_id, p.pair_code, coalesce(p.dam_subject_id, 'not recorded'),
                  coalesce(p.sire_subject_id, 'not recorded'),
                  coalesce(b.dam_subject_id, 'not recorded'),
                  coalesce(b.sire_subject_id, 'not recorded'))
    FROM lab.event_active e
    JOIN lab.birth_event b ON b.event_id = e.event_id
    JOIN lab.litter l ON l.litter_id = b.litter_id
    JOIN lab.breeder_pair p ON p.pair_code = l.pair_code
    WHERE (b.dam_subject_id <> p.dam_subject_id)
       OR (b.sire_subject_id <> p.sire_subject_id)

    UNION ALL
    -- More distinct subjects of a species have been assigned to a protocol
    -- (and not withdrawn) than it is approved for (lab.protocol_usage). An
    -- error: either the lab used more animals than its approval allows, or
    -- a record -- an assignment, a subject's species, the approved number --
    -- is wrong; either way it must be acted on, and it does not go away by
    -- itself. Reported against the protocol code, one row per species.
    SELECT 'error', 'protocol_limit_exceeded', u.protocol_code,
           format('%s subjects of species %s have been assigned to protocol %s, which is '
                  'approved for %s', u.n_ever_assigned, u.species_code, u.protocol_code,
                  u.approved_n)
    FROM lab.protocol_usage u
    WHERE u.n_ever_assigned > u.approved_n

    UNION ALL
    -- Subjects assigned to a protocol whose approved number for their
    -- species is not recorded, or whose species is not recorded at all: the
    -- count cannot be checked. A warning: it may only mean that the number
    -- has not been typed in from the approval letter yet; if the protocol
    -- does not approve the species, the animals are on the wrong protocol.
    SELECT 'warning', 'protocol_limit_exceeded', u.protocol_code,
           CASE WHEN u.species_code IS NULL THEN
               format('%s subjects with no species recorded have been assigned to protocol %s; '
                      'no approved number can apply to them', u.n_ever_assigned, u.protocol_code)
           ELSE
               format('%s subjects of species %s have been assigned to protocol %s, which has no '
                      'approved number recorded for that species (lab.protocol_species_limit)',
                      u.n_ever_assigned, u.species_code, u.protocol_code)
           END
    FROM lab.protocol_usage u
    WHERE u.approved_n IS NULL AND u.n_ever_assigned > 0

    UNION ALL
    -- Subjects that are not endpointed (lab.subject_current) whose protocol
    -- now has expired (lab.fn_protocol_expired: the lab's date is past its
    -- expiration date). An error: an animal on a protocol whose approval has
    -- ended must be moved to one in force, or its endpoint recorded if it is
    -- dead. A protocol with no expiration date recorded is not taken as
    -- expired.
    SELECT 'error', 'subject_protocol_expired', c.subject_id,
           format('on protocol %s (assignment %s), whose approval ended on %s',
                  c.protocol_code, c.assignment_id, p.expires_on)
    FROM lab.protocol_assignment_current c
    JOIN lab.protocol p ON p.code = c.protocol_code
    JOIN lab.subject_current s ON s.subject_id = c.subject_id
    WHERE NOT s.is_endpointed AND lab.fn_protocol_expired(p.expires_on);
$$;

-- ---------------------------------------------------------------------------
-- Seed vocabulary
-- ---------------------------------------------------------------------------
-- ON CONFLICT DO NOTHING so that re-applying schema.sql to a database that
-- already has the vocabulary is not a hard failure on duplicate keys.
INSERT INTO lab.event_type (code, label) VALUES
    ('birth','Birth'), ('surgery','Surgery'), ('recording','Recording'),
    ('behavior','Behavior / training'), ('husbandry','Husbandry / health'),
    ('endpoint','Endpoint / euthanasia'), ('histology','Histology'),
    ('analysis','Analysis run'), ('observation','Observation (form entry)')
ON CONFLICT (code) DO NOTHING;

-- The note every form entry has (lab.fn_record_observation,
-- lab.fn_set_entry_note). Reserved: lab.fn_form_definition_problems refuses a
-- form field bound to it.
INSERT INTO lab.variable (name, label, description, value_type, applies_to) VALUES
    ('entry note', 'Note',
     'The note on a form entry (an observation event). It can be changed after the entry is '
     'made, with lab.fn_set_entry_note; every earlier text stays in the value log.',
     'text', ARRAY['event'])
ON CONFLICT (name) DO NOTHING;

INSERT INTO lab.artifact_role (code, label) VALUES
    ('raw','Raw acquisition'), ('spikes','Spike times'), ('lfp','LFP'),
    ('waveforms','Spike waveforms'), ('video','Behavioral video'),
    ('figure','Figure'), ('report','Report'), ('derived','Derived data'),
    ('other','Other')
ON CONFLICT (code) DO NOTHING;

INSERT INTO lab.acquisition_system (code, label) VALUES
    ('intan_rhx','Intan RHX'), ('open_ephys','Open Ephys'), ('tdt_synapse','TDT Synapse'),
    ('mabr','MABR'), ('epsych','EPsych')
ON CONFLICT (code) DO NOTHING;

INSERT INTO lab.species (code, common_name) VALUES
    ('meriones_unguiculatus','Mongolian gerbil'),
    ('mus_musculus','House mouse'),
    ('rattus_norvegicus','Norway rat')
ON CONFLICT (code) DO NOTHING;

-- The layouts of tools/import_nas_files.py that may be chosen (see lab.scan_layout).
-- The tool also implements 'openephys'; its reader has met no real folder of the
-- lab, so the owner adds its row once one was checked (nas-import.md section 12.3).
INSERT INTO lab.scan_layout (code, label) VALUES
    ('epsych','EPsych behavior files'), ('intan','Intan RHX recording folders')
ON CONFLICT (code) DO NOTHING;

-- Starting tag vocabulary; every row is editable by lab members, within the
-- limits of trg_tag_namespace_guard. 'tag' is the reserved home of bare tags
-- and its policy cannot change.
INSERT INTO lab.tag_namespace (namespace, description, mutability, cardinality,
                               open_vocabulary, applies_to) VALUES
    ('tag', 'Bare tags, written without a namespace (auditory_cortex is tag:auditory_cortex). '
            'Reserved: its policy cannot change.',
     'mutable', 'multi', true, ARRAY['event','artifact','subject','session','project']),
    ('stage', 'Where an artifact is in the processing pipeline; changes as it moves on. '
              'Distinct from artifact.role, which is what the file is and is fixed at '
              'registration.',
     'mutable', 'single', false, ARRAY['artifact']),
    ('qc', 'Quality-control outcome.',
     'mutable', 'single', false, ARRAY['artifact','event','session']),
    ('cohort', 'Experimental cohort; permanent once assigned.',
     'immutable', 'single', true, ARRAY['subject','session']),
    ('condition', 'Experimental condition or group; permanent once assigned.',
     'immutable', 'single', true, ARRAY['subject','session','event']),
    ('topic', 'Free-form subject matter.',
     'mutable', 'multi', true, ARRAY['event','artifact','subject','session','project'])
ON CONFLICT (namespace) DO NOTHING;

INSERT INTO lab.tag (tag, description) VALUES
    ('stage:raw',          'As acquired'),
    ('stage:preprocessed', 'Filtered / re-referenced / converted'),
    ('stage:sorted',       'Spike-sorted'),
    ('stage:curated',      'Sorting curated by hand'),
    ('stage:analyzed',     'Used in a finished analysis'),
    ('qc:pending',         'Not yet reviewed'),
    ('qc:pass',            'Passed review'),
    ('qc:fail',            'Failed review')
ON CONFLICT (tag) DO NOTHING;

-- The version this file installs. Keep in step with the newest script in
-- design_docs/migrations/ (none before launch) and with the client constants
-- that check it (CarasLabDB.SchemaVersionExpected,
-- caraslabdb_mcp.db.SCHEMA_VERSION).
INSERT INTO lab.schema_version (version, description) VALUES
    (1, 'Fresh install from schema.sql')
ON CONFLICT (version) DO NOTHING;

-- ---------------------------------------------------------------------------
-- Roles (deployment-specific -- intentionally not created here)
-- ---------------------------------------------------------------------------
-- This file creates no roles: role names, passwords and cluster membership are
-- per-deployment, and roles are cluster-wide rather than database-scoped.
-- design_docs/grants.sql sets up the two roles every deployment uses -- lab_rw
-- (read, insert, and update of the mutable descriptive tables) and lab_ro
-- (read only, for the dashboard server and the MCP server) -- and is applied
-- after this file:
--
--     psql -v ON_ERROR_STOP=1 -d lab -f design_docs/grants.sql
--
-- It also keeps the list of directories to search (lab.scan_directory) and
-- the scan logs out of lab_rw's hands: the administrator edits the list, and
-- the one login the scheduled search runs as is granted INSERT on the logs
-- by the deployment guide.
--
-- lab.fn_rename_subject is REVOKEd from PUBLIC above; grant EXECUTE on it only
-- to the administrator role that is expected to run identity maintenance.
-- trg_subject_id_guard uses that same privilege to decide who may change a
-- subject id at all.
--
-- Apply this file as a dedicated, non-superuser owner role rather than as the
-- postgres superuser: the owner can drop the immutability triggers, and
-- cascaded updates run with the owner's privileges.
