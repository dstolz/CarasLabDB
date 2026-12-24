-- ============================================================================
-- CarasLabDB privileges -- the single grant script every guide refers to
-- ============================================================================
-- Run as the schema owner after design_docs/schema.sql (or a migration), and
-- again after any schema change; it is idempotent:
--
--     psql -v ON_ERROR_STOP=1 -d lab -f design_docs/grants.sql
--
-- The schema owner should be a dedicated, non-superuser role (the lab's admin
-- login), not postgres: the owner can drop the immutability triggers, and a
-- cascaded update runs with the owner's privileges.
--
-- Two group roles carry all privileges. Neither is a login:
--
--   lab_rw  Read and write for researchers and their clients. Every lab
--           member has a login of their own that inherits it:
--               CREATE ROLE jdoe LOGIN PASSWORD '...' IN ROLE lab_rw;
--           so that row_history.changed_by and the *_login columns record who
--           wrote each row. Sharing one login defeats both.
--   lab_ro  Read only. The live dashboard server and the MCP server each get
--           a login that inherits it:
--               CREATE ROLE lab_dashboard LOGIN PASSWORD '...' IN ROLE lab_ro;
--
-- One more login is set up by the deployment guide, not here, because it is
-- one login and not a group: the scheduled search for new files
-- (tools/import_nas_files.py run) connects as a member of lab_rw that is also
-- granted INSERT on the scan logs, which this script withholds from lab_rw:
--     CREATE ROLE lab_scanner LOGIN PASSWORD '...' IN ROLE lab_rw;
--     GRANT INSERT ON lab.scan_run, lab.scan_run_result, lab.scan_file TO lab_scanner;
-- The list of directories it searches (lab.scan_directory) is the schema
-- owner's to edit, or a member's the owner grants it to:
--     GRANT INSERT, UPDATE ON lab.scan_directory TO jdoe;
--
-- A third group role marks one login and carries no privilege of its own. While
-- lab.colony_entry says 'master_log', the database takes the colony's facts from
-- that login and from the owner only (lab.fn_require_colony_entry):
--
--   lab_log_sync  The login that mirrors the lab's master log into the
--           database while the lab still keeps it (tools/sync_master_log.py,
--           design_docs/master-log-sync.md). In lab_rw; what lab_rw may write
--           is all the tool needs. The tool changes only values its own login
--           wrote, told by the logins the database stamps, so it refuses to
--           run as anyone outside this role: a member who ran it would make
--           the log's values their own, and the scheduled sync would then
--           take them for a person's and never change them. One login:
--               CREATE ROLE lab_master_log LOGIN PASSWORD '...' IN ROLE lab_log_sync;
--           with a lab.person row whose db_login names it (the person its
--           rows name as their creator). Never put a person's login in it.
--
-- Each is created here as a group role (NOLOGIN) if it does not exist yet. A
-- deployment that already made lab_rw or lab_ro a login keeps that; this
-- script only sets privileges. Creating a missing role needs CREATEROLE.
-- ============================================================================

\set ON_ERROR_STOP 1

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lab_rw') THEN
        CREATE ROLE lab_rw NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lab_ro') THEN
        CREATE ROLE lab_ro NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lab_log_sync') THEN
        CREATE ROLE lab_log_sync NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_auth_members m
                   WHERE m.roleid = 'lab_rw'::regrole AND m.member = 'lab_log_sync'::regrole) THEN
        GRANT lab_rw TO lab_log_sync;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO lab_rw, lab_ro', current_database());
END;
$$;

GRANT USAGE ON SCHEMA lab TO lab_rw, lab_ro;

-- Nobody but its owner creates objects in schema public. A cluster upgraded
-- from PostgreSQL 14 may let every role do so, and a function a member
-- planted there would be found, through a caller's search_path, before the
-- built-in a lab function meant (a better-matching overload, the
-- CVE-2018-1058 pattern) and run with the caller's privileges. Every lab
-- function also pins its search_path (schema.sql); this closes the schema
-- too. Only public's owner or a superuser may revoke it: run by anyone else
-- (lab_admin where postgres owns public) this warns, and
-- the deployment guide's step as postgres does it.
DO $$
BEGIN
    IF EXISTS (SELECT 1
               FROM pg_namespace n,
                    aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a
               WHERE n.nspname = 'public' AND a.grantee = 0
                 AND a.privilege_type = 'CREATE') THEN
        IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)
           OR pg_has_role(current_user,
                          (SELECT nspowner FROM pg_namespace WHERE nspname = 'public'),
                          'USAGE') THEN
            REVOKE CREATE ON SCHEMA public FROM PUBLIC;
        ELSE
            RAISE WARNING 'every role may create objects in schema public; as a superuser run: REVOKE CREATE ON SCHEMA public FROM PUBLIC;';
        END IF;
    END IF;
END;
$$;

-- Read: everything, both roles. Covers the views too.
GRANT SELECT ON ALL TABLES IN SCHEMA lab TO lab_rw, lab_ro;

-- Append: lab_rw inserts into every table. UPDATE and DELETE on the event
-- log, artifacts, provenance edges, tag assignments and audit logs are
-- blocked by triggers whatever is granted here.
GRANT INSERT ON ALL TABLES IN SCHEMA lab TO lab_rw;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA lab TO lab_rw;

-- Except the logs only the database writes: maintenance_log (by the
-- SECURITY DEFINER fn_rename_subject), row_history (by the SECURITY DEFINER
-- fn_log_row_change trigger) and schema_version (by migrations). A client
-- that could insert into them could forge history.
REVOKE INSERT ON lab.maintenance_log, lab.row_history, lab.schema_version FROM lab_rw;

-- lab.person is insertable, but not its db_login column: that column maps a
-- database login to a person (lab.fn_current_person), so whoever can set it
-- can sign entries as someone else. The administrator sets it when a member
-- is onboarded.
REVOKE INSERT ON lab.person FROM lab_rw;
GRANT INSERT (person_id, full_name, email, role, is_active, created_at)
    ON lab.person TO lab_rw;

-- And except lab.event_type: each event type is one of the schema's detail
-- tables, so a row added here names a type with no detail table, which every
-- event of that type then reports as event_missing_detail forever. New event
-- types arrive with a migration.
REVOKE INSERT ON lab.event_type FROM lab_rw;

-- And except lab.project_badge: the database draws a project's badge when the
-- project is created (lab.fn_assign_project_badge, SECURITY DEFINER, from
-- trg_project_badge), and only the owner changes one afterwards. No UPDATE on
-- it is granted below. A member who could write it could put any markup in
-- front of every client that shows the picture.
REVOKE INSERT ON lab.project_badge FROM lab_rw;

-- lab.project_lock keeps its INSERT: any member may lock a project and remove a
-- lock (lab.fn_lock_project, lab.fn_unlock_project). To leave that to some:
-- REVOKE INSERT ON lab.project_lock FROM lab_rw; and GRANT it to their logins.

-- And except lab.colony_entry, the switch that says where the colony's facts
-- are entered during the transition from the master log
-- (design_docs/master-log-sync.md). Its one row exists and only the owner
-- changes it; no UPDATE on it is granted below.
REVOKE INSERT ON lab.colony_entry FROM lab_rw;

-- And except everything about the unattended search for new files
-- (design_docs/nas-import.md). The scan logs decide what the search does
-- next: a member who could write lab.scan_run could postpone a directory's
-- search for as long as they liked, and one who could write lab.scan_file
-- could make the search pass over a file as already registered, or hide one
-- that is held. The list of directories (lab.scan_directory) says what is
-- registered without anyone looking, so it is the administrator's, like the
-- reference tables; no UPDATE on it is granted here either. A layout
-- (lab.scan_layout) is a module of the tool and arrives with it, as an event
-- type does. Members read all five. No group role is added for this: the
-- login the search runs as, and a member allowed to manage the list, are
-- granted what they need by name (see the header).
REVOKE INSERT ON lab.scan_layout, lab.scan_directory, lab.scan_run,
                 lab.scan_run_result, lab.scan_file FROM lab_rw;
-- The views over them too. None can be written through today (each has a
-- DISTINCT, a join or a function), but a view is written with its owner's
-- privileges, so one that was later made simple enough to be updatable would
-- otherwise hand the scan memory back to every member.
REVOKE INSERT ON lab.scan_file_latest, lab.scan_held, lab.scan_directory_status FROM lab_rw;

-- Edit: the descriptive tables the schema leaves mutable, which the clients
-- (subject and session updates) and the app's editors change in place,
-- the project tables, the tag vocabulary (tag_namespace, tag) and the
-- variable definitions (variable), which any member may extend, describe and
-- retire; trg_tag_namespace_guard, trg_tag_guard and trg_variable_guard stop
-- a namespace's policy drifting once it is in use, a tag or variable being
-- renamed, a variable's units or type changing once it has values, and the
-- reserved variable 'entry note' being retired or redefined. Every UPDATE is recorded in lab.row_history with the
-- login that made it. The reference tables (person, species, probe,
-- storage_root, vocabularies) stay owner-only: lab.person in particular is
-- what recorded_by / created_by / applied_by point at, so a member who could
-- edit it could reassign other people's entries.
GRANT UPDATE ON lab.session, lab.project_member,
                lab.project_artifact,
                lab.tag_namespace, lab.tag, lab.variable TO lab_rw;

-- lab.project is editable column by column: every column but created_login,
-- the login the database stamped at the insert, which nothing changes
-- (trg_project_created_login_guard holds the same line). The REVOKE undoes the
-- table-level grant of an earlier version of this script.
REVOKE UPDATE ON lab.project FROM lab_rw;
GRANT UPDATE (project_id, name, description, started_on, is_active, created_at,
              created_by, protocol_ids, notes) ON lab.project TO lab_rw;

-- Remove: only a project's membership and its documents. Who works on a
-- project and which links it keeps are current-state facts that members
-- maintain themselves (the clients' project editing); the removed row is
-- kept in lab.row_history with the login that removed it. Nothing else can be
-- deleted by a member: not a project, and no row of any log.
GRANT DELETE ON lab.project_member, lab.project_artifact TO lab_rw;

-- lab.subject is editable column by column, and subject_id is not among the
-- columns: it is the natural key every append-only table refers to, and
-- changing it is the administrator's lab.fn_rename_subject (which runs as
-- the owner, as does the cascade into those tables, and records each rename
-- in lab.maintenance_log). The two REVOKEs undo the table-level grants made
-- by earlier versions of this script.
REVOKE UPDATE ON lab.subject, lab.person FROM lab_rw;
GRANT UPDATE (project_id, species_code, sex, strain, genotype, source,
              date_of_birth, notes) ON lab.subject TO lab_rw;

-- Forms (design_docs/forms.md). A template (lab.form) is described and
-- retired in place; its name, which its versions refer to, is not among the
-- columns. A subject form (lab.subject_form) moves to a newer template
-- version, is described and retired in place; which subject, project and
-- template it is never changes. trg_form_guard and trg_subject_form_guard
-- hold the same lines whatever is granted. lab.form_version and
-- lab.observation_event are append-only, like the event log.
REVOKE UPDATE ON lab.form, lab.subject_form FROM lab_rw;
GRANT UPDATE (label, description, retired_at) ON lab.form TO lab_rw;
GRANT UPDATE (form_version, notes, retired_at) ON lab.subject_form TO lab_rw;

-- The breeding colony and the IACUC protocols (database-design.md §3.11).
-- The breeder pairs, litters, protocols and the approved numbers of animals
-- are records the lab keeps up to date, so a member adds and edits them;
-- every change is in lab.row_history with the login that made it. Which
-- protocol an animal is on is an append-only log: a member appends to
-- lab.protocol_assignment and lab.protocol_assignment_withdrawal (the INSERT
-- above, used through lab.fn_assign_protocol and
-- lab.fn_withdraw_protocol_assignment, whose policy triggers hold a raw
-- INSERT to the same rules) and changes neither. No DELETE is granted on any
-- of them, as on nothing else. While lab.colony_entry says 'master_log' the
-- triggers refuse all of this to a member, the approved numbers excepted.
-- Column by column for the three that have a created_login, which is left out
-- (see lab.project above).
REVOKE UPDATE ON lab.breeder_pair, lab.litter, lab.protocol FROM lab_rw;
GRANT UPDATE (pair_code, dam_subject_id, sire_subject_id, arrived_on, retired_on,
              notes, created_at, created_by) ON lab.breeder_pair TO lab_rw;
GRANT UPDATE (litter_id, pair_code, litter_number, born_on, n_pups, scheduled_wean_on,
              claimed_by, notes, created_at, created_by) ON lab.litter TO lab_rw;
GRANT UPDATE (code, title, description, approved_on, expires_on, created_at,
              created_by) ON lab.protocol TO lab_rw;
GRANT UPDATE ON lab.protocol_species_limit TO lab_rw;

-- The repeats of a check's result (lab.artifact_verification_repeat): a
-- check that finds a file's latest result again is counted there by
-- lab.fn_record_verification (SECURITY INVOKER), which updates the row of
-- that result. trg_verification_repeat_guard holds every change to one more
-- repeat, no earlier than the latest, refuses DELETE and TRUNCATE, and stamps
-- the login, so the grant lets a member move the count forward and nothing
-- else.
GRANT UPDATE ON lab.artifact_verification_repeat TO lab_rw;

-- Tables and sequences the owner creates later get the same read/append
-- defaults. A new table that should be editable, or must not be written by
-- clients, still needs its own line above.
ALTER DEFAULT PRIVILEGES IN SCHEMA lab GRANT SELECT ON TABLES TO lab_rw, lab_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA lab GRANT INSERT ON TABLES TO lab_rw;
ALTER DEFAULT PRIVILEGES IN SCHEMA lab GRANT USAGE, SELECT ON SEQUENCES TO lab_rw;

-- Every function keeps PostgreSQL's default EXECUTE for PUBLIC except the
-- four that are SECURITY DEFINER: lab.fn_log_row_change (the row_history
-- trigger), lab.fn_rename_subject, lab.fn_assign_project_badge and
-- lab.fn_project_badge_on_insert, which schema.sql REVOKEs from PUBLIC
-- (tests/roles_test.sql holds every SECURITY DEFINER function in schema lab
-- to that). The rest, lab.fn_tag, lab.fn_register_tag, lab.fn_set_variable,
-- lab.fn_unset_variable, lab.fn_retract, lab.fn_add_litter_pups,
-- lab.fn_assign_protocol and lab.fn_withdraw_protocol_assignment among
-- them, write with the caller's privileges: lab_rw can use them, and lab_ro
-- calling them is refused at the INSERT.
--
-- lab.fn_rename_subject is REVOKEd from PUBLIC in schema.sql. Grant EXECUTE
-- on it only to the administrator who performs identity maintenance; it is
-- deliberately not granted here:
--     GRANT EXECUTE ON FUNCTION lab.fn_rename_subject(text, text) TO jdoe;
-- The grant is the whole permission. The function is SECURITY DEFINER: it
-- changes the key and writes lab.maintenance_log (performed_by = the
-- delegate's login) with the owner's privileges, so the delegate needs, and
-- should get, neither UPDATE on lab.subject(subject_id) nor INSERT on
-- lab.maintenance_log -- with those they could rename by a plain UPDATE that
-- leaves no maintenance_log row, or forge one. trg_subject_id_guard lets
-- only a role holding that EXECUTE change a subject id.
--
-- lab.fn_assign_project_badge (a new badge for a project, or the design
-- named, when no other project has it) is the owner's alone and is granted to no one.
--
-- The two SECURITY DEFINER trigger functions, lab.fn_log_row_change and
-- lab.fn_project_badge_on_insert, are granted to no one either. PostgreSQL
-- checks EXECUTE on a trigger function only when a trigger is created, and
-- the owner creates every trigger, so the revoke stops nothing that should
-- run: members' edits of the mutable tables are still recorded. What it stops
-- is a member attaching one to a table of their own and writing, with the
-- owner's privileges, rows of row_history about changes that never happened,
-- or another project's badge. Each also refuses to run on a table it was not
-- written for: lab.fn_log_row_change on any table outside schema lab, where
-- members may create none, lab.fn_project_badge_on_insert on any table but
-- lab.project. Grant EXECUTE on neither.
