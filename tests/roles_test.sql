-- ============================================================================
-- Role and privilege assertions for design_docs/grants.sql
-- ============================================================================
-- Run as a superuser against a database that has had schema.sql and then
-- grants.sql applied and holds NO DATA (a scratch database, never the lab's:
-- the assertions count rows and would fail, harmlessly, on one that has any):
--
--     psql -X -v ON_ERROR_STOP=1 -d lab_test -f tests/roles_test.sql
--
-- tests/schema_test.sql runs as the owner and so cannot see what a member of
-- lab_rw or lab_ro may do; this file checks exactly that, by creating
-- throw-away logins that inherit the two group roles and acting as them
-- (SET SESSION AUTHORIZATION, which also sets session_user). Every check
-- raises on failure. The whole run, the logins included, is one transaction
-- that is rolled back at the end.
-- ============================================================================

\set ON_ERROR_STOP 1
\set QUIET 1
\pset tuples_only on
\pset format unaligned
SET client_min_messages = warning;
BEGIN;

CREATE FUNCTION pg_temp.assert(p_ok boolean, p_what text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF p_ok IS NOT TRUE THEN
        RAISE EXCEPTION 'ASSERTION FAILED: %', p_what;
    END IF;
END;
$$;

-- Run p_sql in a subtransaction and require that it fails with a message
-- matching p_pattern. It runs with the privileges of the current role.
CREATE FUNCTION pg_temp.expect_error(p_sql text, p_pattern text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE failed boolean := false;
BEGIN
    BEGIN
        EXECUTE p_sql;
    EXCEPTION WHEN OTHERS THEN
        failed := true;
        IF SQLERRM !~ p_pattern THEN
            RAISE EXCEPTION 'ASSERTION FAILED: % raised "%", expected /%/',
                p_sql, SQLERRM, p_pattern;
        END IF;
    END;
    IF NOT failed THEN
        RAISE EXCEPTION 'ASSERTION FAILED: % succeeded, expected an error /%/',
            p_sql, p_pattern;
    END IF;
END;
$$;

-- ---------------------------------------------------------------------------
-- Logins and fixtures
-- ---------------------------------------------------------------------------
-- rt_member   a lab member: inherits lab_rw, nothing else.
-- rt_reader   the dashboard / MCP login: inherits lab_ro.
-- rt_legacy   a member whose grants predate pre-launch schema version 4:
--             table-level UPDATE on lab.subject, key column included.
-- rt_renamer  a delegated administrator: granted EXECUTE on
--             lab.fn_rename_subject and nothing else, neither the owner nor a
--             superuser.
-- rt_keyholder an administrator with wider grants: table-level UPDATE on
--             lab.subject as well as that EXECUTE, so it can start the
--             rename cascade with a plain UPDATE under its own search path.
-- rt_scanner  the login the scheduled search for new files runs as: a member
--             that may also append to the scan logs.
-- rt_log_sync the login that mirrors the master log: in lab_log_sync, which is
--             in lab_rw and holds nothing of its own.
-- rt_lister   a member the owner lets manage the list of directories to
--             search.
CREATE ROLE rt_member  LOGIN IN ROLE lab_rw;
CREATE ROLE rt_reader  LOGIN IN ROLE lab_ro;
CREATE ROLE rt_legacy  LOGIN IN ROLE lab_rw;
CREATE ROLE rt_renamer LOGIN IN ROLE lab_rw;
CREATE ROLE rt_keyholder LOGIN IN ROLE lab_rw;
CREATE ROLE rt_scanner LOGIN IN ROLE lab_rw;
CREATE ROLE rt_lister  LOGIN IN ROLE lab_rw;
CREATE ROLE rt_log_sync LOGIN IN ROLE lab_log_sync;
GRANT INSERT ON lab.scan_run, lab.scan_run_result, lab.scan_file TO rt_scanner;
GRANT INSERT, UPDATE ON lab.scan_directory TO rt_lister;
GRANT UPDATE ON lab.subject TO rt_legacy, rt_keyholder;
GRANT EXECUTE ON FUNCTION lab.fn_rename_subject(text, text) TO rt_renamer, rt_keyholder;

INSERT INTO lab.person (person_id, full_name, email) VALUES
    ('00000000-0000-0000-0000-0000000000a1', 'Member One', 'one@example.edu'),
    ('00000000-0000-0000-0000-0000000000a2', 'Member Two', 'two@example.edu');
INSERT INTO lab.project (project_id, name)
VALUES ('00000000-0000-0000-0000-0000000000b1', 'roles-test-project');
INSERT INTO lab.storage_root (name) VALUES ('nas-roles-test');
INSERT INTO lab.subject (subject_id, project_id) VALUES
    ('R1', '00000000-0000-0000-0000-0000000000b1'),
    ('R2', '00000000-0000-0000-0000-0000000000b1'),
    ('R3', '00000000-0000-0000-0000-0000000000b1');
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at) VALUES
    ('00000000-0000-0000-0000-0000000000e1', 'husbandry', 'R1', now()),
    ('00000000-0000-0000-0000-0000000000e2', 'husbandry', 'R2', now()),
    ('00000000-0000-0000-0000-0000000000e3', 'husbandry', 'R3', now());
INSERT INTO lab.husbandry_event (event_id, measure, weight_g) VALUES
    ('00000000-0000-0000-0000-0000000000e1', 'weight', 60),
    ('00000000-0000-0000-0000-0000000000e2', 'weight', 61),
    ('00000000-0000-0000-0000-0000000000e3', 'weight', 62);
-- The administrator maps the member's login to their person row.
UPDATE lab.person SET db_login = 'rt_member'
WHERE person_id = '00000000-0000-0000-0000-0000000000a1';
-- A template in use for R2, so that the rename cascade below also runs
-- through lab.subject_form and its guard trigger.
SELECT version_number FROM lab.fn_publish_form('roles fixture',
    '{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "roles fixture value"}]}]}');
SELECT lab.fn_add_subject_form('R2', 'roles fixture') AS rt_fixture_sf \gset
-- A breeder pair and a protocol assignment of R3, so that the rename below
-- also cascades through lab.breeder_pair and the append-only
-- lab.protocol_assignment.
INSERT INTO lab.protocol (code, title, expires_on) VALUES ('RT-P0', 'Roles fixture', '2099-01-01');
INSERT INTO lab.breeder_pair (pair_code, dam_subject_id) VALUES ('RT-FIX', 'R3');
SELECT lab.fn_assign_protocol('R3', 'RT-P0') AS rt_fixture_pa \gset

-- ---------------------------------------------------------------------------
-- A lab member (lab_rw)
-- ---------------------------------------------------------------------------
SET SESSION AUTHORIZATION rt_member;

-- May append, tag, and edit the descriptive columns of a subject.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, recorded_by, recorded_login)
VALUES ('00000000-0000-0000-0000-0000000000e4', 'husbandry', 'R1', now(),
        '00000000-0000-0000-0000-0000000000a2', 'someone_else');
INSERT INTO lab.husbandry_event (event_id, measure, weight_g)
VALUES ('00000000-0000-0000-0000-0000000000e4', 'weight', 63);
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
VALUES ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000e4',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-roles-test'),
        'R1/weights.csv', repeat('ab', 32));
INSERT INTO lab.artifact_verification (artifact_id, status)
VALUES ('00000000-0000-0000-0000-0000000000f1', 'ok');
SELECT lab.fn_tag('subject', 'R1', 'topic:roles_test');
UPDATE lab.subject SET notes = 'edited by a member', sex = 'F' WHERE subject_id = 'R1';
SELECT pg_temp.assert(
    (SELECT recorded_login FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000e4')
        = 'rt_member'
    AND (SELECT created_login FROM lab.artifact) = 'rt_member'
    AND (SELECT verified_login FROM lab.artifact_verification) = 'rt_member'
    AND (SELECT applied_login FROM lab.tag_assignment) = 'rt_member',
    'rows a member writes carry the member''s login, whatever the member sends');

-- A check that finds the file's latest result again is counted as a repeat
-- of it (lab.fn_record_verification): the member may, as the member's login,
-- and may move the count forward only; deleting a repeat is refused.
SELECT pg_temp.assert(
    (SELECT outcome FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f1', 'ok'))
        = 'repeated', 'a member''s check of the same result is a repeat');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact_verification) = 1
    AND (SELECT (n_repeats, last_verified_login) FROM lab.artifact_verification_repeat)
        = ROW(1, 'rt_member'::text),
    'a member''s repeated check is counted, under the member''s login, and adds no log row');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.artifact_verification_repeat SET n_repeats = 5$q$, 'must add one repeat');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.artifact_verification_repeat
       SET n_repeats = n_repeats + 1, last_verified_at = last_verified_at - interval '1 day'$q$,
    'must add one repeat');
SELECT pg_temp.expect_error(
    $q$DELETE FROM lab.artifact_verification_repeat$q$, 'permission denied');
SELECT pg_temp.assert(
    (SELECT notes FROM lab.subject WHERE subject_id = 'R1') = 'edited by a member',
    'a member may edit a subject''s descriptive columns');

-- A row that names no person is attributed to the person mapped to the
-- login; a person the member does name (e4, above) is kept.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000000e5', 'husbandry', 'R1', now());
INSERT INTO lab.husbandry_event (event_id, measure, weight_g)
VALUES ('00000000-0000-0000-0000-0000000000e5', 'weight', 630);
SELECT pg_temp.assert(
    lab.fn_current_person() = '00000000-0000-0000-0000-0000000000a1'
    AND (SELECT recorded_by FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000e5')
        = '00000000-0000-0000-0000-0000000000a1'
    AND (SELECT recorded_by FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000e4')
        = '00000000-0000-0000-0000-0000000000a2',
    'the login''s person is the default for recorded_by, and only the default');

-- May set, update and describe variables, and retract a row entered in error.
SELECT lab.fn_set_variable('subject', 'R1', 'Probe Depth', 1200, p_units => 'um');
SELECT lab.fn_set_variable('subject', 'R1', 'probe depth', 1300);
UPDATE lab.variable SET description = 'described by a member' WHERE name = 'probe depth';
SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000000e5', 'weight mistyped');
SELECT pg_temp.assert(
    (SELECT value || '|' || set_login || '|' || set_by FROM lab.variable_current
      WHERE entity_kind = 'subject' AND entity_id = 'R1')
        = '1300|rt_member|00000000-0000-0000-0000-0000000000a1'
    AND (SELECT retracted_login || '|' || retracted_by FROM lab.retraction)
        = 'rt_member|00000000-0000-0000-0000-0000000000a1'
    AND NOT EXISTS (SELECT 1 FROM lab.event_active
                    WHERE event_id = '00000000-0000-0000-0000-0000000000e5'),
    'a member may set and update variables and retract an event; each records the login');
SELECT pg_temp.expect_error($q$UPDATE lab.variable_value SET value_num = 1$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.variable_value$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.retraction$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.variable$q$, 'permission denied');
-- The reserved variable entry note (the note of every form entry) may be
-- described, but not retired or redefined, although a member may UPDATE
-- lab.variable: a retired or retyped note would refuse every entry's note.
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET retired_at = now() WHERE name = 'entry note'$q$,
    'entry note is reserved');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET value_type = 'number' WHERE name = 'entry note'$q$,
    'entry note is reserved');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET units = 'g' WHERE name = 'entry note'$q$,
    'entry note is reserved');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET applies_to = ARRAY['event', 'subject'] WHERE name = 'entry note'$q$,
    'entry note is reserved');
UPDATE lab.variable SET label = 'Remarks', description = 'described by a member'
WHERE name = 'entry note';
SELECT pg_temp.assert(
    (SELECT label || '|' || value_type || '|' || (retired_at IS NULL)::text
       FROM lab.variable WHERE name = 'entry note') = 'Remarks|text|true',
    'a member may relabel entry note but not retire or retype it');
-- A subject id or project name a spreadsheet would run as a formula is
-- refused for a member as for anyone (lab.fn_formula_problem).
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.subject (subject_id, project_id)
       SELECT '=HYPERLINK("x")', project_id FROM lab.subject WHERE subject_id = 'R1'$q$,
    'subject id =HYPERLINK\("x"\) starts with "="');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.project (name) VALUES ('@SUM(1)')$q$,
    'project name @SUM\(1\) starts with "@"');

-- An input edge, a subject and a session a member adds carry the member's
-- login (the edge the database's time too), whatever the member sends, and no
-- member can change any of it afterwards, not even one with UPDATE on the
-- whole table (lab.session).
SAVEPOINT stamps;
INSERT INTO lab.event (event_id, event_type, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000057a0', 'analysis', now());
INSERT INTO lab.event_input (event_id, artifact_id, recorded_login, recorded_at)
VALUES ('00000000-0000-0000-0000-0000000057a0', '00000000-0000-0000-0000-0000000000f1',
        'someone_else', '2001-01-01');
INSERT INTO lab.subject (subject_id, project_id, created_login)
VALUES ('R-stamp', '00000000-0000-0000-0000-0000000000b1', 'someone_else');
INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path, created_login)
SELECT 'R-stamp', 's1', root_id, 'R-stamp/s1', 'someone_else'
FROM lab.storage_root WHERE name = 'nas-roles-test';
SELECT pg_temp.assert(
    (SELECT recorded_login = 'rt_member' AND recorded_at = now() FROM lab.event_input
      WHERE event_id = '00000000-0000-0000-0000-0000000057a0')
    AND (SELECT created_login || '|' || created_by FROM lab.subject WHERE subject_id = 'R-stamp')
        = 'rt_member|00000000-0000-0000-0000-0000000000a1'
    AND (SELECT created_login || '|' || created_by FROM lab.session WHERE subject_id = 'R-stamp')
        = 'rt_member|00000000-0000-0000-0000-0000000000a1',
    'an input edge, a subject and a session carry the member''s login; the person is the default');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.event_input SET recorded_login = 'someone_else'$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.subject SET created_login = 'someone_else' WHERE subject_id = 'R-stamp'$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.session SET created_login = 'someone_else' WHERE subject_id = 'R-stamp'$q$,
    'created_login is set by the database and never changes');
-- A project, a pair, a litter and a protocol: whatever the member sends and
-- whoever they name as creator, the row carries their login; UPDATE of the
-- column is not granted, and of every other column it still is.
INSERT INTO lab.project (name, created_by, created_login)
VALUES ('R-stamp project', '00000000-0000-0000-0000-0000000000a2', 'someone_else');
INSERT INTO lab.breeder_pair (pair_code, created_by, created_login)
VALUES ('R-stamp', '00000000-0000-0000-0000-0000000000a2', 'someone_else');
INSERT INTO lab.litter (litter_id, created_login) VALUES ('R-stamp', 'someone_else');
INSERT INTO lab.protocol (code, created_login) VALUES ('R-stamp', 'someone_else');
SELECT pg_temp.assert(
    (SELECT created_login || '|' || created_by FROM lab.project WHERE name = 'R-stamp project')
        = 'rt_member|00000000-0000-0000-0000-0000000000a2'
    AND (SELECT created_login || '|' || created_by FROM lab.breeder_pair WHERE pair_code = 'R-stamp')
        = 'rt_member|00000000-0000-0000-0000-0000000000a2'
    AND (SELECT created_login || '|' || created_by FROM lab.litter WHERE litter_id = 'R-stamp')
        = 'rt_member|00000000-0000-0000-0000-0000000000a1'
    AND (SELECT created_login || '|' || created_by FROM lab.protocol WHERE code = 'R-stamp')
        = 'rt_member|00000000-0000-0000-0000-0000000000a1',
    'the colony records and a project carry the member''s login whoever they name');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.project SET created_login = 'someone_else'$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.breeder_pair SET created_login = 'someone_else'$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.litter SET created_login = 'someone_else'$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.protocol SET created_login = 'someone_else'$q$, 'permission denied');
SELECT pg_temp.assert(
    (SELECT bool_and(has_column_privilege('lab.' || c.table_name, c.column_name::text, 'UPDATE')
                     = (c.column_name <> 'created_login'))
     FROM information_schema.columns c
     WHERE c.table_schema = 'lab'
       AND c.table_name IN ('project', 'breeder_pair', 'litter', 'protocol')),
    'a member may update every column of the four but created_login');
ROLLBACK TO SAVEPOINT stamps;

-- The vocabularies of viruses and rigs follow lab.probe: a member adds to them,
-- and only the owner edits or retires one; nobody's row is removed.
SAVEPOINT vocabularies;
INSERT INTO lab.probe (description) VALUES ('roles probe');
INSERT INTO lab.virus (name, created_login) VALUES ('Roles virus', 'someone_else');
INSERT INTO lab.rig (name) VALUES ('Roles rig');
SELECT pg_temp.assert(
    (SELECT created_login || '|' || created_by FROM lab.virus WHERE name = 'Roles virus')
        = 'rt_member|00000000-0000-0000-0000-0000000000a1'
    AND (SELECT created_login FROM lab.rig WHERE name = 'Roles rig') = 'rt_member'
    AND NOT has_table_privilege('lab.virus', 'UPDATE, DELETE, TRUNCATE')
    AND NOT has_any_column_privilege('lab.virus', 'UPDATE')
    AND NOT has_table_privilege('lab.rig', 'UPDATE, DELETE, TRUNCATE')
    AND NOT has_any_column_privilege('lab.rig', 'UPDATE')
    AND NOT has_table_privilege('lab.probe', 'UPDATE, DELETE'),
    'a member adds a virus and a rig under their own login, and edits neither');
SELECT pg_temp.expect_error($q$UPDATE lab.virus SET is_active = false$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.rig SET name = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.virus$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.rig$q$, 'permission denied');
ROLLBACK TO SAVEPOINT vocabularies;

-- May record what became of a file; the record is permanent and carries the
-- member's login and person, whatever the member sends.
INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at, recorded_login)
VALUES ('00000000-0000-0000-0000-0000000000f1', 'deleted', now(), 'someone_else');
SELECT pg_temp.assert(
    (SELECT recorded_login || '|' || recorded_by FROM lab.artifact_disposition)
        = 'rt_member|00000000-0000-0000-0000-0000000000a1'
    AND NOT EXISTS (SELECT 1 FROM lab.artifact_present
                    WHERE artifact_id = '00000000-0000-0000-0000-0000000000f1'),
    'a member may record a file''s disposition; it records the login and the person');
SELECT pg_temp.expect_error($q$UPDATE lab.artifact_disposition SET note = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.artifact_disposition$q$, 'permission denied');

-- May record that a file is a copy of another; the record is permanent and
-- carries the member's login and person, whatever the member sends.
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
VALUES ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000e4',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-roles-test'),
        'R1/backup/weights.csv', repeat('ab', 32));
INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id, recorded_login)
VALUES ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000f1', 'someone_else');
SELECT pg_temp.assert(
    (SELECT recorded_login || '|' || recorded_by FROM lab.artifact_copy)
        = 'rt_member|00000000-0000-0000-0000-0000000000a1',
    'a member may record a copy; it records the login and the person');
SELECT pg_temp.expect_error($q$UPDATE lab.artifact_copy SET note = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.artifact_copy$q$, 'permission denied');

-- May add a person, but not map a login to one.
INSERT INTO lab.person (full_name, email) VALUES ('Added By Member', 'added@example.edu');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.person (full_name, db_login) VALUES ('Imposter', 'rt_reader')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.person SET db_login = 'rt_member'
       WHERE person_id = '00000000-0000-0000-0000-0000000000a2'$q$, 'permission denied');

-- May describe a project and keep its membership and its documents: add,
-- change and remove. What is removed stays in row_history under the member's
-- login. A project itself is never deleted.
UPDATE lab.project SET protocol_ids = 'R-TEST-25-01', notes = 'described by a member'
 WHERE project_id = '00000000-0000-0000-0000-0000000000b1';
INSERT INTO lab.project_member (project_id, person_id, role)
VALUES ('00000000-0000-0000-0000-0000000000b1', '00000000-0000-0000-0000-0000000000a2', 'experimenter');
UPDATE lab.project_member SET role = 'lead'
 WHERE project_id = '00000000-0000-0000-0000-0000000000b1'
   AND person_id = '00000000-0000-0000-0000-0000000000a2';
DELETE FROM lab.project_member
 WHERE project_id = '00000000-0000-0000-0000-0000000000b1'
   AND person_id = '00000000-0000-0000-0000-0000000000a2';
INSERT INTO lab.project_artifact (project_id, title, kind, uri)
VALUES ('00000000-0000-0000-0000-0000000000b1', 'protocol', 'url', 'https://example.edu/protocol');
UPDATE lab.project_artifact SET title = 'animal-use protocol'
 WHERE project_id = '00000000-0000-0000-0000-0000000000b1';
DELETE FROM lab.project_artifact WHERE project_id = '00000000-0000-0000-0000-0000000000b1';
SELECT pg_temp.assert(
    (SELECT protocol_ids || '|' || notes FROM lab.project
      WHERE project_id = '00000000-0000-0000-0000-0000000000b1')
        = 'R-TEST-25-01|described by a member'
    AND NOT EXISTS (SELECT 1 FROM lab.project_member
                    WHERE project_id = '00000000-0000-0000-0000-0000000000b1')
    AND NOT EXISTS (SELECT 1 FROM lab.project_artifact
                    WHERE project_id = '00000000-0000-0000-0000-0000000000b1')
    AND (SELECT count(*) FROM lab.row_history
          WHERE table_name IN ('project_member', 'project_artifact')
            AND operation = 'DELETE' AND changed_by = 'rt_member') = 2
    AND (SELECT old_row ->> 'role' FROM lab.row_history
          WHERE table_name = 'project_member' AND operation = 'DELETE') = 'lead',
    'a member may describe a project and add, change and remove its members and documents; removals are recorded');
SELECT pg_temp.expect_error(
    $q$DELETE FROM lab.project WHERE project_id = '00000000-0000-0000-0000-0000000000b1'$q$,
    'permission denied');

-- May not touch the append-only log, the audit logs or the vocabulary of
-- event types, and may not edit people.
SELECT pg_temp.expect_error($q$UPDATE lab.event SET notes = 'tampered'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.event$q$, 'permission denied');
SELECT pg_temp.expect_error($q$TRUNCATE lab.event CASCADE$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.subject WHERE subject_id = 'R3'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.tag_assignment$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.row_history (table_name, operation, row_key, old_row, new_row)
       VALUES ('subject', 'UPDATE', '{}', '{}', '{}')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.maintenance_log (operation) VALUES ('forged')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.schema_version (version, description) VALUES (99, 'forged')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event_type (code, label) VALUES ('bogus', 'Bogus')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.person SET email = 'one@example.edu.invalid'
       WHERE person_id = '00000000-0000-0000-0000-0000000000a1'$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$ALTER TABLE lab.event DISABLE TRIGGER trg_immutable_event$q$, 'must be owner');

-- A project a member creates gets its badge from the database; the member
-- may read it but not write it, ask for another, or reach the badges through
-- the trigger function.
INSERT INTO lab.project (project_id, name)
VALUES ('00000000-0000-0000-0000-0000000000b2', 'roles-test-member-project');
SELECT pg_temp.assert(
    (SELECT svg = lab.fn_project_badge_svg(project_id, design_no)
       FROM lab.project_badge WHERE project_id = '00000000-0000-0000-0000-0000000000b2')
    AND (SELECT count(DISTINCT design_no) FROM lab.project_badge) = 2,
    'a project a member creates gets a badge of its own');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.project_badge (project_id, design_no, generator_version, svg)
       VALUES ('00000000-0000-0000-0000-0000000000b1', 0, 1, '<svg x></svg>')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.project_badge SET svg = '<svg onload="x"></svg>'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.project_badge$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-0000000000b2')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-0000000000b2', 3)$q$,
    'permission denied');
CREATE TEMP TABLE project (project_id uuid);
SELECT pg_temp.expect_error(
    $q$CREATE TRIGGER t AFTER INSERT ON pg_temp.project
       FOR EACH ROW EXECUTE FUNCTION lab.fn_project_badge_on_insert()$q$,
    'permission denied');
DROP TABLE pg_temp.project;

-- May not write row_history through its trigger function either: a table of
-- the member's own, named like a lab table, cannot take the function, so no
-- history of changes that never happened can be appended.
CREATE TEMP TABLE row_history_before AS SELECT count(*) AS n FROM lab.row_history;
CREATE TEMP TABLE subject (subject_id text PRIMARY KEY, notes text);
INSERT INTO pg_temp.subject VALUES ('FORGED', 'a');
SELECT pg_temp.expect_error(
    $q$CREATE TRIGGER t AFTER UPDATE ON pg_temp.subject
       FOR EACH ROW EXECUTE FUNCTION lab.fn_log_row_change('subject_id')$q$,
    'permission denied');
UPDATE pg_temp.subject SET notes = 'b';
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.row_history) = (SELECT n FROM row_history_before)
    AND NOT EXISTS (SELECT 1 FROM lab.row_history WHERE row_key ->> 'subject_id' = 'FORGED'),
    'a member cannot append rows to row_history through a table of their own');
DROP TABLE pg_temp.subject, row_history_before;

-- May not rename a subject: not through the function, not with a plain
-- UPDATE, and not by setting the maintenance flags by hand.
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('R1', 'R1x')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.subject SET subject_id = 'R3x' WHERE subject_id = 'R3'$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT set_config('lab.maintenance', 'subject_rename', true),
              set_config('lab.rename_from', 'R1', true),
              set_config('lab.rename_to', 'R1x', true);
       UPDATE lab.subject SET subject_id = 'R1x' WHERE subject_id = 'R1'$q$,
    'permission denied');

RESET SESSION AUTHORIZATION;

-- ---------------------------------------------------------------------------
-- A member whose grants predate pre-launch version 4: UPDATE on all of lab.subject
-- ---------------------------------------------------------------------------
-- The column-level grant is not the only barrier: trg_subject_id_guard
-- refuses the change for a role that may not run lab.fn_rename_subject.
SET SESSION AUTHORIZATION rt_legacy;
SELECT pg_temp.expect_error(
    $q$SELECT set_config('lab.maintenance', 'subject_rename', true),
              set_config('lab.rename_from', 'R1', true),
              set_config('lab.rename_to', 'R1x', true);
       UPDATE lab.subject SET subject_id = 'R1x' WHERE subject_id = 'R1'$q$,
    'subject id R1 cannot be changed by rt_legacy');
RESET SESSION AUTHORIZATION;
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.event WHERE subject_id = 'R1') = 3
    AND NOT EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = 'R1x'),
    'no member-initiated rename took effect');

-- ---------------------------------------------------------------------------
-- A delegated administrator cannot run code as the table owner
-- ---------------------------------------------------------------------------
-- A rename cascades into the append-only tables, and PostgreSQL runs that
-- cascade -- and the triggers it fires -- as the owner of those tables. A
-- trigger function that resolved names with the caller's search path would
-- pick up the caller's temporary type named jsonb, whose CHECK calls the
-- caller's function: code chosen by rt_keyholder, run as the owner. The
-- pinned search_path on every trigger function is what stops it; the probe
-- records whether it ran. The cascade is started with a plain UPDATE under
-- hand-set flags, not through lab.fn_rename_subject, so that the only
-- search_path in force is the caller's own (the function pins its own, which
-- the triggers it fires would inherit).
SET SESSION AUTHORIZATION rt_keyholder;
CREATE TEMP TABLE probe_log (ran_as text);
GRANT ALL ON probe_log TO PUBLIC;
CREATE FUNCTION pg_temp.probe() RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO probe_log VALUES (current_user);
    RETURN true;
END;
$$;
CREATE DOMAIN pg_temp.jsonb AS pg_catalog.jsonb CHECK (pg_temp.probe());
SELECT set_config('lab.maintenance', 'subject_rename', true),
       set_config('lab.rename_from', 'R2', true),
       set_config('lab.rename_to', 'R2-renamed', true);
UPDATE lab.subject SET subject_id = 'R2-renamed' WHERE subject_id = 'R2';
SELECT set_config('lab.maintenance', '', true), set_config('lab.rename_from', '', true),
       set_config('lab.rename_to', '', true);
SELECT pg_temp.assert(
    (SELECT count(*) FROM probe_log) = 0,
    'trigger functions fired by the rename cascade did not run the caller''s code');
SELECT pg_temp.assert(
    (SELECT subject_id FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000e2')
        = 'R2-renamed'
    AND (SELECT subject_id FROM lab.subject_form WHERE subject_form_id = :'rt_fixture_sf')
        = 'R2-renamed',
    'the cascade itself ran, into the subject forms too');
RESET SESSION AUTHORIZATION;

-- The supported route. EXECUTE on lab.fn_rename_subject is the whole
-- permission: the function runs as its owner, so rt_renamer needs no UPDATE
-- on the key and no INSERT on maintenance_log -- and, holding neither, cannot
-- rename with a plain UPDATE, which would leave no maintenance_log row, or
-- forge an entry. The temporary jsonb type above is still in place (one
-- session, one pg_temp), and the function pins its own search_path, so it is
-- not picked up with the owner's privileges either.
SET SESSION AUTHORIZATION rt_renamer;
SELECT pg_temp.expect_error(
    $q$SELECT set_config('lab.maintenance', 'subject_rename', true),
              set_config('lab.rename_from', 'R3', true),
              set_config('lab.rename_to', 'R3x', true);
       UPDATE lab.subject SET subject_id = 'R3x' WHERE subject_id = 'R3'$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.maintenance_log (operation) VALUES ('forged')$q$, 'permission denied');
SELECT lab.fn_rename_subject('R3', 'R3-renamed');
RESET SESSION AUTHORIZATION;
SELECT pg_temp.assert(
    (SELECT subject_id FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000e3')
        = 'R3-renamed'
    AND (SELECT details ->> 'to' || '|' || performed_by FROM lab.maintenance_log
          WHERE operation = 'subject_rename') = 'R3-renamed|rt_renamer'
    AND (SELECT count(*) FROM probe_log) = 0,
    'EXECUTE alone lets a delegate rename, logged under the delegate''s login, '
    'and the function ran none of the caller''s code');
SELECT pg_temp.assert(
    (SELECT subject_id FROM lab.protocol_assignment WHERE assignment_id = :rt_fixture_pa)
        = 'R3-renamed'
    AND (SELECT dam_subject_id FROM lab.breeder_pair WHERE pair_code = 'RT-FIX') = 'R3-renamed',
    'the delegate''s rename cascades into the protocol log and the breeder pair');
SELECT pg_temp.assert(
    NOT has_table_privilege('rt_renamer', 'lab.maintenance_log', 'INSERT')
    AND NOT has_column_privilege('rt_renamer', 'lab.subject', 'subject_id', 'UPDATE')
    AND (SELECT prosecdef FROM pg_proc
          WHERE oid = 'lab.fn_rename_subject(text, text)'::regprocedure),
    'the function is SECURITY DEFINER, and the delegate holds neither UPDATE on the key '
    'nor INSERT on maintenance_log');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'lab'
                  AND NOT EXISTS (SELECT 1 FROM unnest(p.proconfig) c
                                  WHERE c = 'search_path=pg_catalog, pg_temp')),
    'every function in schema lab pins its search_path to pg_catalog, pg_temp: ' ||
    coalesce((SELECT string_agg(p.oid::regprocedure::text, ', ')
              FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
              WHERE n.nspname = 'lab'
                AND NOT EXISTS (SELECT 1 FROM unnest(p.proconfig) c
                                WHERE c = 'search_path=pg_catalog, pg_temp')), ''));
-- grants.sql (run here as a superuser) leaves no role but public's owner
-- able to create in schema public, where a planted function would be found
-- through a caller's search_path.
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1
                FROM pg_namespace n,
                     aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a
                WHERE n.nspname = 'public' AND a.grantee = 0
                  AND a.privilege_type = 'CREATE')
    AND NOT has_schema_privilege('rt_member', 'public', 'CREATE'),
    'PUBLIC (and so a lab member) may not create objects in schema public');
-- A SECURITY DEFINER function runs with its owner's privileges, so EXECUTE on
-- it is a grant of those privileges: none in schema lab keeps PostgreSQL's
-- default EXECUTE for PUBLIC. For a trigger function this is what stops a
-- member attaching it to a table of their own (EXECUTE is checked only when a
-- trigger is created).
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'lab' AND p.prosecdef
                  AND EXISTS (SELECT 1
                              FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
                              WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE')),
    'no SECURITY DEFINER function in schema lab may be executed by PUBLIC: ' ||
    coalesce((SELECT string_agg(p.oid::regprocedure::text, ', ')
              FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
              WHERE n.nspname = 'lab' AND p.prosecdef
                AND EXISTS (SELECT 1
                            FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
                            WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE')), ''));

-- ---------------------------------------------------------------------------
-- The read-only login (lab_ro)
-- ---------------------------------------------------------------------------
SET SESSION AUTHORIZATION rt_reader;
-- It cannot record a check, a repeat of the latest result included.
SELECT pg_temp.expect_error(
    $q$SELECT * FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f1', 'ok')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT * FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f1', 'missing')$q$,
    'permission denied');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.event_active) = 4
    AND (SELECT count(*) FROM lab.event_version WHERE is_current) = 4
    AND (SELECT count(*) FROM lab.artifact_verification_latest) = 1
    AND (SELECT count(*) FROM lab.tag_current) = 1
    AND (SELECT count(*) FROM lab.variable_current) = 1
    AND (SELECT count(*) FROM lab.event_version WHERE is_retracted) = 1
    AND lab.fn_variable_number('subject', 'R1', 'probe depth') = 1300
    AND (SELECT count(*) FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f1', 'up')) = 1
    AND (SELECT count(*) FROM lab.fn_check_integrity()) >= 0
    AND (SELECT count(*) FROM lab.artifact_disposition_latest) = 1
    AND (SELECT array_agg(artifact_id) FROM lab.artifact_present)
        = ARRAY['00000000-0000-0000-0000-0000000000f2']::uuid[]
    AND (SELECT count(*) FROM lab.artifact_copy) = 1
    AND (SELECT count(*) FROM lab.provenance_edge WHERE edge_type = 'copy_of') = 1
    AND lab.fn_tag_match('subject', 'R1', ARRAY['topic:roles_test'])
    AND NOT EXISTS (SELECT 1 FROM lab.fn_tag_filter_problems('subject', ARRAY['topic:roles_test'])),
    'the read-only login reads tables, views and the read-only functions');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.project_badge
      WHERE svg = lab.fn_project_badge_svg(project_id, design_no)) = 2,
    'the read-only login reads the badges and may draw one');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-0000000000b1')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event (event_type, subject_id, occurred_at) VALUES ('husbandry', 'R1', now())$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('subject', 'R1', 'topic:from_reader')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.subject SET notes = 'x' WHERE subject_id = 'R1'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('R1', 'R1x')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('subject', 'R1', 'probe depth', 1)$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000000e1', 'x')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
       VALUES ('00000000-0000-0000-0000-0000000000f1', 'restored', now())$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
       VALUES ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000f2')$q$,
    'permission denied');
RESET SESSION AUTHORIZATION;

-- ---------------------------------------------------------------------------
-- Forms (design_docs/forms.md)
-- ---------------------------------------------------------------------------
-- A member publishes a template, puts it to use for a subject, records and
-- corrects entries, changes an entry's note and its tags; each row carries
-- the member's login. What a template or subject form is cannot be edited,
-- and versions and entries are append-only.
SET SESSION AUTHORIZATION rt_member;
SELECT pg_temp.assert(
    (SELECT version_number || '|' || is_new FROM lab.fn_publish_form('roles check',
        '{"format": 1, "header": [{"item": "sex"}],
          "sections": [{"fields": [{"widget": "number", "variable": "roles depth", "units": "um",
                                    "required": true},
                                   {"widget": "text", "variable": "roles side"}]}]}',
        p_label => 'Roles check')) = '1|true',
    'a member may publish a template');
SELECT lab.fn_add_subject_form('R2-renamed', 'roles check') AS rt_sf \gset
SELECT lab.fn_register_tag('roles_flag');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-0000000000d1', :'rt_sf', now(), 'day 1',
    '{"roles depth": "1350.50", "roles side": "left"}', 'first',
    p_attributes => '{"client": "roles_test"}', p_tags => ARRAY['roles_flag']) = 'inserted',
    'a member may record an entry, with a tag');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-0000000000d2', :'rt_sf', now(), 'day 1',
    '{"roles depth": "1400", "roles side": "left"}', 'first',
    p_supersedes => '00000000-0000-0000-0000-0000000000d1') = 'inserted'
    AND lab.fn_set_entry_note('00000000-0000-0000-0000-0000000000d2', 'second') = 'set',
    'a member may correct an entry and change its note');
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active
      WHERE event_id = '00000000-0000-0000-0000-0000000000d2') = ARRAY['tag:roles_flag']
    AND (SELECT count(*) = 2 AND bool_and(applied_login = 'rt_member'
                                          AND applied_by = '00000000-0000-0000-0000-0000000000a1')
           FROM lab.tag_assignment
          WHERE event_id IN ('00000000-0000-0000-0000-0000000000d1',
                             '00000000-0000-0000-0000-0000000000d2')),
    'the entry''s tag is carried into its correction, under the member''s login and person');
SELECT pg_temp.assert(
    lab.fn_set_entry_tags('00000000-0000-0000-0000-0000000000d2', '{}') = 'changed',
    'a member may change an entry''s tags');
UPDATE lab.form SET description = 'described by a member', retired_at = NULL WHERE name = 'roles check';
UPDATE lab.subject_form SET notes = 'a member''s note' WHERE subject_form_id = :'rt_sf';
SELECT pg_temp.assert(
    (SELECT created_login || '|' || created_by FROM lab.form_version WHERE form_name = 'roles check')
        = 'rt_member|00000000-0000-0000-0000-0000000000a1'
    AND (SELECT created_by FROM lab.form WHERE name = 'roles check') = '00000000-0000-0000-0000-0000000000a1'
    AND (SELECT created_by FROM lab.subject_form WHERE subject_form_id = :'rt_sf')
        = '00000000-0000-0000-0000-0000000000a1'
    AND (SELECT string_agg(DISTINCT e.recorded_login || '|' || e.recorded_by, ',')
           FROM lab.event e JOIN lab.observation_event o USING (event_id))
        = 'rt_member|00000000-0000-0000-0000-0000000000a1'
    AND (SELECT bool_and(set_login = 'rt_member') FROM lab.variable_value
          WHERE event_id IN ('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000d2'))
    AND (SELECT changed_by FROM lab.row_history WHERE table_name = 'form') = 'rt_member'
    AND (SELECT changed_by FROM lab.row_history WHERE table_name = 'subject_form'
          AND row_key = jsonb_build_object('subject_form_id', :'rt_sf')) = 'rt_member',
    'templates, versions, subject forms, entries and their values carry the member''s login and person');
SELECT pg_temp.expect_error($q$UPDATE lab.form SET name = 'renamed' WHERE name = 'roles check'$q$,
    'permission denied');
SELECT pg_temp.expect_error(format($q$
    UPDATE lab.subject_form SET project_id = project_id WHERE subject_form_id = %L$q$, :'rt_sf'),
    'permission denied');
SELECT pg_temp.expect_error(format($q$
    UPDATE lab.subject_form SET subject_id = 'R3' WHERE subject_form_id = %L$q$, :'rt_sf'),
    'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.form_version SET note = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.form_version$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.form$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.subject_form$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.observation_event SET session_label = 'x'$q$,
    'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.observation_event$q$, 'permission denied');
-- A raw INSERT of a version goes through the same checks as fn_publish_form.
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.form_version (form_name, definition) VALUES ('roles check', '{"format": 1}')$q$,
    'definition is not valid');
-- A member records an event with its files through lab.fn_record_event, under
-- their own login and person; it needs no privilege beyond lab_rw's.
SELECT pg_temp.assert(lab.fn_record_event(format($r$ {
    "event_id": "00000000-0000-0000-0000-0000000000d5", "event_type": "analysis",
    "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "R1",
    "detail": {"pipeline_name": "roles", "status": "succeeded"},
    "outputs": [{"storage_root_id": %s, "relative_path": "R1/roles.mat", "checksum": "%s"}]} $r$,
    (SELECT root_id FROM lab.storage_root WHERE name = 'nas-roles-test'), repeat('cd', 32))::jsonb,
    repeat('1', 64))->>'outcome' = 'inserted',
    'a member may record an event with its files');
SELECT pg_temp.assert(
    (SELECT e.recorded_login = 'rt_member' AND e.recorded_by = '00000000-0000-0000-0000-0000000000a1'
       FROM lab.event e WHERE e.event_id = '00000000-0000-0000-0000-0000000000d5')
    AND (SELECT a.created_login = 'rt_member' AND a.created_by = '00000000-0000-0000-0000-0000000000a1'
           FROM lab.artifact a WHERE a.produced_by_event_id = '00000000-0000-0000-0000-0000000000d5'),
    'a recorded event and its files carry the member''s login and person');
-- So do a correction of it, with its file, and a copy of that file.
SELECT lab.fn_supersede_event('00000000-0000-0000-0000-0000000000d5', '{}', '{"status": "failed"}') AS rt_fix \gset
SELECT lab.fn_record_artifact_copy(jsonb_build_object(
    'source_artifact_id', :'rt_fix'::jsonb->'artifacts'->0->'artifact_id', 'relative_path', 'R1/copy.mat',
    'storage_root_id', (SELECT root_id FROM lab.storage_root WHERE name = 'nas-roles-test')));
SELECT pg_temp.assert(
    (SELECT e.recorded_login = 'rt_member' AND e.recorded_by = '00000000-0000-0000-0000-0000000000a1'
       FROM lab.event e WHERE e.supersedes = '00000000-0000-0000-0000-0000000000d5')
    AND (SELECT count(*) FROM lab.artifact a JOIN lab.event e ON e.event_id = a.produced_by_event_id
          WHERE e.supersedes = '00000000-0000-0000-0000-0000000000d5' AND a.created_login = 'rt_member'
            AND a.created_by = '00000000-0000-0000-0000-0000000000a1') = 2,
    'a member may correct an event and record a copy of its file, under their own login and person');
RESET SESSION AUTHORIZATION;

-- The read-only login reads the forms and entries but writes none of them.
SET SESSION AUTHORIZATION rt_reader;
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.observation_active) = 1
    AND (SELECT field_values->>'roles depth' || '|' || note FROM lab.observation_active) = '1400|second'
    AND (SELECT tags FROM lab.observation_active) = '{}'::text[]
    AND lab.fn_tag_problem('event', 'roles_flag') IS NULL
    AND NOT EXISTS (SELECT 1 FROM lab.fn_entry_tag_problems('roles check', 1, ARRAY['roles_flag']))
    AND (SELECT count(*) FROM lab.fn_subject_project_columns('R2-renamed',
                                                             '00000000-0000-0000-0000-0000000000b1')) = 3
    AND NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(
        (SELECT definition FROM lab.form_version WHERE form_name = 'roles check'), true))
    AND NOT EXISTS (SELECT 1 FROM lab.fn_observation_problems('roles check', 1,
        '{"roles depth": "1"}')),
    'the read-only login reads entries and runs the read-only form functions');
SELECT pg_temp.expect_error($q$
    SELECT * FROM lab.fn_publish_form('reader form',
        '{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "roles side"}]}]}')$q$,
    'permission denied');
SELECT pg_temp.expect_error($q$SELECT lab.fn_add_subject_form('R1', 'roles check')$q$,
    'permission denied');
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation(gen_random_uuid(), %L, now(), 'x', '{"roles depth": "1"}')$q$,
    :'rt_sf'), 'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_entry_note('00000000-0000-0000-0000-0000000000d2', 'reader')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-0000000000d2', ARRAY['roles_flag'])$q$,
    'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.form SET description = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.subject_form SET notes = 'x'$q$, 'permission denied');
-- The read-only login cannot write through lab.fn_record_event, and a refused
-- call leaves nothing: neither a replay of a member's record nor a new one.
SELECT pg_temp.expect_error($q$
    SELECT lab.fn_record_event('{"event_id": "00000000-0000-0000-0000-0000000000d6",
        "event_type": "behavior", "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "R1"}',
        repeat('2', 64))$q$, 'permission denied');
-- Nor correct, move or copy.
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_supersede_event('00000000-0000-0000-0000-0000000000e1')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_supersede_artifact('00000000-0000-0000-0000-0000000000f1')$q$, 'permission denied');
SELECT pg_temp.expect_error($q$SELECT lab.fn_record_artifact_move('{"storage_root_id": 1, "relative_path": "x",
    "artifact_id": "00000000-0000-0000-0000-0000000000f1", "occurred_at": "2026-11-14T09:30:00Z"}')$q$,
    'permission denied');
SELECT pg_temp.expect_error($q$SELECT lab.fn_record_artifact_copy('{"storage_root_id": 1, "relative_path": "x",
    "source_artifact_id": "00000000-0000-0000-0000-0000000000f1"}')$q$, 'permission denied');
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.event
                                   WHERE event_id = '00000000-0000-0000-0000-0000000000d6'),
    'the read-only login recorded no event');
RESET SESSION AUTHORIZATION;

-- ---------------------------------------------------------------------------
-- The search for new files (design_docs/nas-import.md)
-- ---------------------------------------------------------------------------
-- The owner lists a directory: R1 on the test root, where the member's file
-- R1/weights.csv was registered above.
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, mode)
VALUES ((SELECT root_id FROM lab.storage_root WHERE name = 'nas-roles-test'),
        'R1', 'epsych', 'America/New_York', 1440, 'register');
INSERT INTO lab.scan_run (scan_directory_id, command, mode)
SELECT scan_directory_id, 'apply', 'register' FROM lab.scan_directory;
SELECT scan_directory_id AS rt_dir, storage_root_id AS rt_root FROM lab.scan_directory \gset
SELECT scan_run_id AS rt_owner_run FROM lab.scan_run \gset

-- A member reads the list, the logs and the schedule, and writes none of
-- them: whoever writes lab.scan_run can postpone a search, and whoever
-- writes lab.scan_file can make the search pass over a file.
SET SESSION AUTHORIZATION rt_member;
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.scan_directory) = 1
    AND (SELECT count(*) FROM lab.scan_layout) = 2
    AND (SELECT count(*) FROM lab.scan_run) = 1
    AND (SELECT is_due AND is_running AND created_login <> 'rt_member'
         FROM lab.scan_directory_status)
    AND (SELECT count(*) FROM lab.fn_scan_due()) = 1,
    'a member reads the list of directories, the runs and the schedule');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (%s, 'R2', 'epsych', 'UTC', 60)$q$, :rt_root), 'permission denied for table scan_directory');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_layout (code, label) VALUES ('bogus', 'Bogus')$q$,
    'permission denied for table scan_layout');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at) VALUES (%s, 'run', 'report', now())$q$,
    :rt_dir), 'permission denied for table scan_run');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_run_result (scan_run_id, outcome) VALUES (%s, 'ok')$q$, :rt_owner_run),
    'permission denied for table scan_run_result');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                               status, artifact_id)
    VALUES (%s, %s, 'R1/weights.csv', 1, 1, 'known', '00000000-0000-0000-0000-0000000000f1')$q$,
    :rt_owner_run, :rt_root), 'permission denied for table scan_file');
-- Nor through the views over them: none can be written through, and the
-- privilege that would matter if one could is withheld as well.
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_file_latest (scan_run_id, storage_root_id, relative_path, size_bytes,
                                      mtime_ns, status)
    VALUES (%s, %s, 'R1/new.mat', 1, 1, 'pending')$q$, :rt_owner_run, :rt_root),
    'cannot insert into view "scan_file_latest"');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1
                FROM unnest(ARRAY['scan_layout', 'scan_directory', 'scan_run', 'scan_run_result',
                                  'scan_file', 'scan_file_latest', 'scan_held',
                                  'scan_directory_status']) AS t(name)
                CROSS JOIN unnest(ARRAY['INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']) AS p(privilege)
                WHERE has_table_privilege(current_user, 'lab.' || t.name, p.privilege))
    AND has_table_privilege(current_user, 'lab.scan_file', 'SELECT')
    AND has_table_privilege(current_user, 'lab.scan_held', 'SELECT'),
    'a member holds SELECT and nothing else on the scan tables and the views over them');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET mode = 'off'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET scan_interval_min = 527040$q$,
    'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_layout SET label = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.scan_directory$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_run SET due_at = NULL$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.scan_file$q$, 'permission denied');
RESET SESSION AUTHORIZATION;

-- The scanner appends to the three logs; each run carries its login,
-- whatever it sends. It registers files as any member does. It cannot change
-- the list it works from, nor a row it has written.
SET SESSION AUTHORIZATION rt_scanner;
INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at, run_login, host, tool_version)
SELECT d.scan_directory_id, 'run', 'register', d.due_at, 'someone_else', 'lab-server', '1.0.0'
FROM lab.fn_scan_due() d;
SELECT max(scan_run_id) AS rt_scan_run FROM lab.scan_run \gset
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                           group_key, status, reason_code, artifact_id)
VALUES (:rt_scan_run, :rt_root, 'R1/weights.csv', 120, 1780000000000000000, 'R1', 'known', NULL,
        '00000000-0000-0000-0000-0000000000f1'),
       (:rt_scan_run, :rt_root, 'R1/new.mat', 400, 1780000000000000001, 'R1', 'pending', NULL, NULL),
       (:rt_scan_run, :rt_root, 'R1/stray.txt', 3, 1780000000000000002, NULL, 'held',
        'unrecognised_file', NULL);
INSERT INTO lab.scan_run_result (scan_run_id, outcome, files_listed, files_known, files_pending, files_held)
VALUES (:rt_scan_run, 'ok', 3, 1, 1, 1);
SELECT pg_temp.assert(
    (SELECT run_login FROM lab.scan_run WHERE scan_run_id = :rt_scan_run) = 'rt_scanner'
    AND (SELECT run_login FROM lab.scan_run WHERE scan_run_id = :rt_owner_run) <> 'rt_scanner'
    AND (SELECT last_ok_run_id = :rt_scan_run AND last_run_outcome = 'ok' AND NOT is_due
                AND NOT is_running AND n_pending = 1 AND n_held = 1
         FROM lab.scan_directory_status),
    'the scanner appends runs, results and memory rows; run_login is its login, whatever '
    'it sends; the schedule follows');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_run SET due_at = NULL$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.scan_run_result$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_file SET status = 'cleared'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$TRUNCATE lab.scan_file$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET mode = 'off'$q$, 'permission denied');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (%s, 'R2', 'epsych', 'UTC', 60)$q$, :rt_root), 'permission denied for table scan_directory');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_layout (code, label) VALUES ('bogus', 'Bogus')$q$,
    'permission denied for table scan_layout');
RESET SESSION AUTHORIZATION;

-- A member the owner grants INSERT and UPDATE on the list adds and edits
-- directories. The row carries the login, the edit is in row_history under
-- it, and the rules of the list hold for it as for the owner. The grant is
-- the list and nothing more.
SET SESSION AUTHORIZATION rt_lister;
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, created_login)
VALUES (:rt_root, 'R2', 'intan', 'America/New_York', 60, 'someone_else');
SELECT scan_directory_id AS rt_dir2 FROM lab.scan_directory WHERE relative_path = 'R2' \gset
UPDATE lab.scan_directory
   SET scan_interval_min = 30, window_start = '22:00', window_end = '06:00', pair_with = :rt_dir
 WHERE scan_directory_id = :rt_dir2;
UPDATE lab.scan_directory SET notes = 'searched nightly' WHERE scan_directory_id = :rt_dir;
SELECT pg_temp.assert(
    (SELECT created_login || '|' || mode || '|' || scan_interval_min || '|' || pair_with
     FROM lab.scan_directory WHERE scan_directory_id = :rt_dir2) = 'rt_lister|report|30|' || :rt_dir
    AND (SELECT count(*) || '|' || min(changed_by) || '|' || min(operation) FROM lab.row_history
          WHERE table_name = 'scan_directory') = '2|rt_lister|UPDATE'
    AND (SELECT old_row ->> 'scan_interval_min' || '>' || (new_row ->> 'scan_interval_min')
         FROM lab.row_history
         WHERE table_name = 'scan_directory'
           AND row_key = jsonb_build_object('scan_directory_id', :rt_dir2)) = '60>30',
    'a delegated login adds and edits directories; the row carries its login and the edit '
    'is in row_history under it');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (%s, 'r1/Sub', 'epsych', 'UTC', 60)$q$, :rt_root), 'lies inside it');
SELECT pg_temp.expect_error(format($q$
    UPDATE lab.scan_directory SET relative_path = 'R1-moved' WHERE scan_directory_id = %s$q$, :rt_dir),
    'has been searched');
SELECT pg_temp.expect_error(format($q$
    UPDATE lab.scan_directory SET created_login = 'rt_member' WHERE scan_directory_id = %s$q$, :rt_dir2),
    'never change');
SELECT pg_temp.expect_error(format($q$
    UPDATE lab.scan_directory SET mode_changed_at = now() - interval '1 year'
    WHERE scan_directory_id = %s$q$, :rt_dir2), 'mode_changed_at is kept by the database');
UPDATE lab.scan_directory SET mode = 'register', mode_changed_at = '2000-01-01 00:00Z'
WHERE scan_directory_id = :rt_dir2;
SELECT pg_temp.assert(
    (SELECT mode || '|' || (mode_changed_at = now()) FROM lab.scan_directory
      WHERE scan_directory_id = :rt_dir2) = 'register|true',
    'a delegated login changes a directory''s mode; when it changed is the database''s to say');
SELECT pg_temp.expect_error($q$DELETE FROM lab.scan_directory$q$, 'permission denied');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_run (scan_directory_id, command, mode) VALUES (%s, 'run', 'report')$q$, :rt_dir2),
    'permission denied for table scan_run');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns, status)
    VALUES (%s, %s, 'R2/a.rhd', 1, 1, 'pending')$q$, :rt_scan_run, :rt_root),
    'permission denied for table scan_file');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_layout (code, label) VALUES ('bogus', 'Bogus')$q$,
    'permission denied for table scan_layout');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.row_history (table_name, operation, row_key, old_row, new_row)
    VALUES ('scan_directory', 'UPDATE', '{}', '{}', '{}')$q$, 'permission denied');
RESET SESSION AUTHORIZATION;

-- The read-only login reads the list, the memory and the schedule through
-- the views and functions, and writes nothing.
SET SESSION AUTHORIZATION rt_reader;
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.scan_directory_status) = 2
    AND (SELECT count(*) FROM lab.fn_scan_status()) = 2
    AND (SELECT string_agg(relative_path || ' ' || window_start_text || '-' || window_end_text, ',')
         FROM lab.fn_scan_status() WHERE window_start_text IS NOT NULL) = 'R2 22:00-06:00'
    AND (SELECT count(*) FROM lab.fn_scan_due('2036-01-10 03:00Z')) = 2
    AND (SELECT string_agg(relative_path, ',') FROM lab.fn_scan_due('2036-01-10 12:00Z')) = 'R1'
    AND lab.fn_scan_window_open(:rt_dir)
    AND lab.fn_scan_window_open(:rt_dir2, '2026-01-10 03:00Z')
    AND NOT lab.fn_scan_window_open(:rt_dir2, '2026-01-10 12:00Z')
    AND (SELECT count(*) FROM lab.scan_file_latest) = 3
    AND (SELECT relative_path || '|' || reason_code || '|' || storage_root || '|' || scan_directory_id
         FROM lab.scan_held) = 'R1/stray.txt|unrecognised_file|nas-roles-test|' || :rt_dir
    AND (SELECT count(*) FROM lab.scan_run) = 2
    AND (SELECT count(*) FROM lab.scan_run_result) = 1
    AND NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'scan_directory_overlap'),
    'the read-only login reads the scan tables, views and the schedule functions');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (%s, 'R3', 'epsych', 'UTC', 60)$q$, :rt_root), 'permission denied');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_layout (code, label) VALUES ('bogus', 'Bogus')$q$,
    'permission denied');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_run (scan_directory_id, command, mode) VALUES (%s, 'run', 'report')$q$, :rt_dir),
    'permission denied');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_run_result (scan_run_id, outcome) VALUES (%s, 'ok')$q$, :rt_owner_run),
    'permission denied');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns, status)
    VALUES (%s, %s, 'R1/x.mat', 1, 1, 'pending')$q$, :rt_scan_run, :rt_root), 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET mode = 'off'$q$, 'permission denied');
RESET SESSION AUTHORIZATION;

-- ---------------------------------------------------------------------------
-- The ids and the run times of the logs are the database's
-- ---------------------------------------------------------------------------
-- tag_current, variable_current, artifact_disposition_latest,
-- scan_file_latest and the schedule take the latest row by id, and the
-- schedule counts from a run's started_at and finished_at. A member who sends
-- an id of their own (OVERRIDING SYSTEM VALUE) is given the sequence's next
-- value, so the row written after it is the latest: a forged row cannot keep
-- a tag on, a value in place or a file gone for good. The scanner's ids and
-- run times are the database's too, so it cannot put a search off.
SET SESSION AUTHORIZATION rt_member;
SELECT lab.fn_register_tag('topic:forged');
INSERT INTO lab.tag_assignment (assignment_id, entity_kind, subject_id, tag, op)
    OVERRIDING SYSTEM VALUE VALUES (9000000000000000000, 'subject', 'R1', 'topic:forged', 'add');
SELECT lab.fn_tag('subject', 'R1', 'topic:forged', 'remove');
SELECT lab.fn_set_variable('subject', 'R1', 'forged depth', 100, p_units => 'um');
INSERT INTO lab.variable_value (value_id, entity_kind, subject_id, variable, op, value_num)
    OVERRIDING SYSTEM VALUE VALUES (9000000000000000000, 'subject', 'R1', 'forged depth', 'set', 999);
SELECT lab.fn_set_variable('subject', 'R1', 'forged depth', 200);
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
VALUES ('00000000-0000-0000-0000-0000000000f9', '00000000-0000-0000-0000-0000000000e1',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-roles-test'), 'R1/forged.csv',
        repeat('ef', 32));
INSERT INTO lab.artifact_disposition (disposition_id, artifact_id, disposition, occurred_at)
    OVERRIDING SYSTEM VALUE
    VALUES (9000000000000000000, '00000000-0000-0000-0000-0000000000f9', 'deleted', now());
INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000000f9', 'restored', now());
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.tag_current WHERE entity_id = 'R1' AND tag = 'topic:forged')
    AND (SELECT value FROM lab.variable_current
          WHERE entity_id = 'R1' AND variable = 'forged depth') = '200'
    AND EXISTS (SELECT 1 FROM lab.artifact_present
                WHERE artifact_id = '00000000-0000-0000-0000-0000000000f9')
    AND (SELECT max(assignment_id) FROM lab.tag_assignment) < 9000000000000000000
    AND (SELECT max(value_id) FROM lab.variable_value) < 9000000000000000000
    AND (SELECT max(disposition_id) FROM lab.artifact_disposition) < 9000000000000000000,
    'a member''s own id is not kept: the row written after a forged one is the latest');
RESET SESSION AUTHORIZATION;

SET SESSION AUTHORIZATION rt_scanner;
INSERT INTO lab.scan_run (scan_run_id, scan_directory_id, command, mode, started_at)
    OVERRIDING SYSTEM VALUE
    VALUES (9000000000000000000, :rt_dir, 'apply', 'register', '2000-01-01 00:00Z');
SELECT max(scan_run_id) AS rt_forged_run FROM lab.scan_run \gset
INSERT INTO lab.scan_run_result (scan_run_id, outcome, finished_at)
VALUES (:rt_forged_run, 'ok', '2000-01-01 00:00Z');
INSERT INTO lab.scan_file (scan_file_id, scan_run_id, storage_root_id, relative_path, size_bytes,
                           mtime_ns, status)
    OVERRIDING SYSTEM VALUE
    VALUES (9000000000000000000, :rt_forged_run, :rt_root, 'R1/later.mat', 5, 5, 'pending');
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, status)
VALUES (:rt_forged_run, :rt_root, 'R1/later.mat', 'cleared');
SELECT pg_temp.assert(
    :rt_forged_run < 9000000000000000000
    AND (SELECT started_at >= now() FROM lab.scan_run WHERE scan_run_id = :rt_forged_run)
    AND (SELECT finished_at >= now() FROM lab.scan_run_result WHERE scan_run_id = :rt_forged_run)
    AND (SELECT status FROM lab.scan_file_latest WHERE relative_path = 'R1/later.mat') = 'cleared'
    AND (SELECT max(scan_file_id) FROM lab.scan_file) < 9000000000000000000,
    'the scanner''s ids and run times are the database''s, whatever it sends');
-- So a run cannot answer a time that has not come by saying it started then.
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at, started_at)
    VALUES (%s, 'run', 'register', now() + interval '300 days', now() + interval '300 days')$q$,
    :rt_dir), 'scan_run_due_ck');
RESET SESSION AUTHORIZATION;

-- ---------------------------------------------------------------------------
-- The breeding colony and IACUC protocols (database-design.md §3.11)
-- ---------------------------------------------------------------------------
-- A member adds and edits the colony records, the protocols and their
-- approved numbers (each edit in row_history under the member's login), and
-- appends to the protocol log and its withdrawals, which no one changes or
-- removes. The id, the time and the login of an assignment are the
-- database's; the person is the one the member names, else the login's.
SET SESSION AUTHORIZATION rt_member;
INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id) VALUES ('RT-A', 'R1', 'R2-renamed');
INSERT INTO lab.litter (litter_id, pair_code, litter_number, n_pups) VALUES ('RT-L1', 'RT-A', 1, 4);
INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on) VALUES ('RT-L3', 'RT-A', 3, '2025-05-01');
SELECT pg_temp.assert(
    (SELECT string_agg(subject_id, ',' ORDER BY ordinal) FROM lab.fn_next_pup_ids(2)) = 'SUBJ-ID-0001,SUBJ-ID-0002',
    'a member asks for the next pup ids');
SELECT lab.fn_add_litter_pups('RT-L3', '[{"subject_id": "RT-PUP-1"}]',
    (SELECT project_id FROM lab.subject WHERE subject_id = 'R1'), 'meriones_unguiculatus');
SELECT pg_temp.assert(
    (SELECT e.recorded_login || '|' || e.recorded_by || '|' || s.created_by
     FROM lab.event e JOIN lab.subject s USING (subject_id) WHERE subject_id = 'RT-PUP-1')
        = 'rt_member|00000000-0000-0000-0000-0000000000a1|00000000-0000-0000-0000-0000000000a1',
    'a member registers a litter''s pups, under their own login and person');
INSERT INTO lab.protocol (code, title, approved_on, expires_on)
VALUES ('RT-P1', 'Roles test', '2025-01-01', '2099-01-01');
INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n)
VALUES ('RT-P1', 'meriones_unguiculatus', 10);
UPDATE lab.breeder_pair SET notes = 'edited by a member' WHERE pair_code = 'RT-A';
UPDATE lab.litter SET n_pups = 5 WHERE litter_id = 'RT-L1';
UPDATE lab.protocol SET title = 'Roles test, renewed' WHERE code = 'RT-P1';
UPDATE lab.protocol_species_limit SET approved_n = 12 WHERE protocol_code = 'RT-P1';
SELECT lab.fn_assign_protocol('R2-renamed', 'RT-P1') AS rt_pa1 \gset
INSERT INTO lab.protocol_assignment (subject_id, protocol_code, assigned_by, assigned_login,
                                     assigned_at)
VALUES ('R1', 'RT-P1', '00000000-0000-0000-0000-0000000000a2', 'someone_else', '2000-01-01Z');
INSERT INTO lab.protocol_assignment (assignment_id, subject_id, protocol_code)
    OVERRIDING SYSTEM VALUE VALUES (9000000000000000000, 'R3-renamed', 'RT-P1');
SELECT lab.fn_withdraw_protocol_assignment(:rt_pa1, 'entered for the wrong animal') AS rt_pw1 \gset
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.row_history
      WHERE table_name IN ('breeder_pair', 'litter', 'protocol', 'protocol_species_limit')
        AND changed_by = 'rt_member') = 4
    AND (SELECT assigned_login || '|' || assigned_by FROM lab.protocol_assignment
          WHERE assignment_id = :rt_pa1) = 'rt_member|00000000-0000-0000-0000-0000000000a1'
    AND (SELECT assigned_login || '|' || assigned_by || '|' || (assigned_at = now())
         FROM lab.protocol_assignment WHERE subject_id = 'R1')
        = 'rt_member|00000000-0000-0000-0000-0000000000a2|true'
    AND (SELECT max(assignment_id) FROM lab.protocol_assignment) < 9000000000000000000
    AND (SELECT withdrawn_login || '|' || withdrawn_by FROM lab.protocol_assignment_withdrawal
          WHERE withdrawal_id = :rt_pw1) = 'rt_member|00000000-0000-0000-0000-0000000000a1',
    'a member keeps the colony and protocol records, and assigns and withdraws; '
    'each row carries the member''s login, the database''s id and time');
SELECT pg_temp.expect_error($q$UPDATE lab.protocol_assignment SET note = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.protocol_assignment$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.protocol_assignment_withdrawal SET reason = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.protocol_assignment_withdrawal$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.breeder_pair$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.litter$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.protocol$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.protocol_species_limit$q$, 'permission denied');
SELECT pg_temp.expect_error($q$TRUNCATE lab.protocol_species_limit$q$, 'permission denied');
RESET SESSION AUTHORIZATION;

-- The read-only login reads all of it, through the views and the expiry
-- rule, and writes none of it.
SET SESSION AUTHORIZATION rt_reader;
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.breeder_pair) = 2
    AND (SELECT count(*) FROM lab.litter) = 2
    AND (SELECT count(*) FROM lab.protocol) = 2
    AND (SELECT count(*) FROM lab.protocol_species_limit) = 1
    AND (SELECT count(*) FROM lab.protocol_assignment_history WHERE protocol_code = 'RT-P1') = 3
    AND (SELECT count(*) FROM lab.protocol_assignment_history WHERE is_withdrawn) = 1
    AND (SELECT count(*) FROM lab.protocol_assignment_withdrawal) = 1
    AND (SELECT count(*) FROM lab.protocol_assignment_current WHERE protocol_code = 'RT-P1') = 2
    AND (SELECT approved_n FROM lab.protocol_usage
          WHERE protocol_code = 'RT-P1' AND species_code = 'meriones_unguiculatus') = 12
    AND (SELECT n_ever_assigned FROM lab.protocol_usage
          WHERE protocol_code = 'RT-P1' AND species_code IS NULL) = 2
    AND lab.fn_protocol_expired('2000-01-01')
    AND (SELECT count(*) FROM lab.fn_check_integrity() WHERE check_name = 'protocol_limit_exceeded') = 2,
    'the read-only login reads the colony, the protocols, the log and its views');
SELECT pg_temp.assert((SELECT count(*) FROM lab.fn_next_pup_ids(3)) = 3,
    'the read-only login asks for the next pup ids');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.breeder_pair (pair_code) VALUES ('RT-B')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.litter (litter_id) VALUES ('RT-L2')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('RT-L3', '[{"subject_id": "RT-PUP-2"}]',
       (SELECT project_id FROM lab.subject WHERE subject_id = 'R1'), 'meriones_unguiculatus')$q$,
    'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.protocol SET title = 'x' WHERE code = 'RT-P1'$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.protocol_species_limit SET approved_n = 1$q$, 'permission denied');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_protocol('R1', 'RT-P0')$q$, 'permission denied');
SELECT pg_temp.expect_error(
    format($q$SELECT lab.fn_withdraw_protocol_assignment(%s, 'x')$q$, :rt_fixture_pa),
    'permission denied');
RESET SESSION AUTHORIZATION;

-- ---------------------------------------------------------------------------
-- The master log sync (lab_log_sync)
-- ---------------------------------------------------------------------------
-- The role marks the login and carries nothing: no privilege on anything in
-- schema lab names it, its only membership is lab_rw, and lab_rw is not in it
-- (a member is not taken for the sync).
SELECT pg_temp.assert(
    NOT (SELECT rolcanlogin OR rolsuper OR rolcreaterole FROM pg_roles
         WHERE rolname = 'lab_log_sync')
    AND (SELECT array_agg(roleid::regrole::text) FROM pg_auth_members
         WHERE member = 'lab_log_sync'::regrole) = ARRAY['lab_rw']
    AND NOT pg_has_role('rt_member', 'lab_log_sync', 'MEMBER')
    AND NOT pg_has_role('rt_reader', 'lab_log_sync', 'MEMBER')
    AND NOT EXISTS (
        SELECT 1 FROM pg_class c, aclexplode(c.relacl) a
        WHERE c.relnamespace = 'lab'::regnamespace AND a.grantee = 'lab_log_sync'::regrole)
    AND NOT EXISTS (
        SELECT 1 FROM pg_attribute t JOIN pg_class c ON c.oid = t.attrelid, aclexplode(t.attacl) a
        WHERE c.relnamespace = 'lab'::regnamespace AND a.grantee = 'lab_log_sync'::regrole),
    'lab_log_sync is a group role in lab_rw without a privilege of its own');

-- Locking a project (lab.project_lock) is any member's, as is removing the lock;
-- the row says which login did. A reader may do neither, and no member can edit
-- or remove a row of the log, or get round the lock.
INSERT INTO lab.project (project_id, name) VALUES ('d0200000-0000-0000-0000-0000000000b1', 'RT lock');
INSERT INTO lab.subject (subject_id, project_id) VALUES ('RT-LOCK', 'd0200000-0000-0000-0000-0000000000b1');
SET SESSION AUTHORIZATION rt_member;
SELECT lab.fn_lock_project('d0200000-0000-0000-0000-0000000000b1', 'published') \g /dev/null
SELECT pg_temp.expect_error($q$UPDATE lab.subject SET notes = 'x' WHERE subject_id = 'RT-LOCK'$q$,
    'the project is locked, nothing in it can be changed: RT lock');
SELECT pg_temp.expect_error($q$UPDATE lab.project_lock SET op = 'unlock'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.project_lock$q$, 'permission denied');
SELECT pg_temp.expect_error($q$TRUNCATE lab.project_lock$q$, 'permission denied');
SELECT pg_temp.expect_error($q$ALTER TABLE lab.subject DISABLE TRIGGER trg_subject_project_lock$q$,
    'must be owner');
SET SESSION AUTHORIZATION rt_reader;
SELECT pg_temp.assert((SELECT note || ' ' || locked_login FROM lab.project_locked) = 'published rt_member',
    'lab_ro reads what is locked, and the login that locked it');
SELECT pg_temp.expect_error($q$SELECT lab.fn_unlock_project('d0200000-0000-0000-0000-0000000000b1')$q$,
    'permission denied');
RESET SESSION AUTHORIZATION;
-- The owner is held as well, until the lock is removed.
SELECT pg_temp.expect_error($q$UPDATE lab.subject SET notes = 'x' WHERE subject_id = 'RT-LOCK'$q$,
    'the project is locked');
SET SESSION AUTHORIZATION rt_member;
SELECT lab.fn_unlock_project('d0200000-0000-0000-0000-0000000000b1') \g /dev/null
UPDATE lab.subject SET notes = 'x' WHERE subject_id = 'RT-LOCK';
RESET SESSION AUTHORIZATION;

-- Where the colony is entered (lab.colony_entry) everyone reads, and only the
-- owner says: no member, reader or sync may change, double or remove it.
SET SESSION AUTHORIZATION rt_member;
SELECT pg_temp.assert((SELECT entered_in FROM lab.colony_entry) = 'database', 'a member reads the switch');
SELECT pg_temp.expect_error($q$UPDATE lab.colony_entry SET entered_in = 'master_log'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$INSERT INTO lab.colony_entry (entered_in) VALUES ('master_log')$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.colony_entry$q$, 'permission denied');
SELECT pg_temp.expect_error($q$TRUNCATE lab.colony_entry$q$, 'permission denied');
SET SESSION AUTHORIZATION rt_reader;
SELECT pg_temp.assert((SELECT entered_in FROM lab.colony_entry) = 'database', 'lab_ro reads the switch');
SELECT pg_temp.expect_error($q$UPDATE lab.colony_entry SET entered_in = 'master_log'$q$, 'permission denied');
SET SESSION AUTHORIZATION rt_log_sync;
SELECT pg_temp.assert((SELECT entered_in FROM lab.colony_entry) = 'database', 'the sync reads the switch');
SELECT pg_temp.expect_error($q$UPDATE lab.colony_entry SET entered_in = 'master_log'$q$, 'permission denied');
RESET SESSION AUTHORIZATION;

-- While it says 'master_log', a member's colony entry is refused with the
-- reason, a reader's still for want of the privilege, a delegate renames as
-- before (the cascade changes a breeder pair), and other work goes on.
UPDATE lab.colony_entry SET entered_in = 'master_log';
SET SESSION AUTHORIZATION rt_member;
SELECT pg_temp.expect_error(format(q, 'RT-HELD'), '^colony records are entered in the master log until cut-over: ')
FROM unnest(ARRAY[
    $q$INSERT INTO lab.litter (litter_id) VALUES (%L)$q$,
    $q$UPDATE lab.litter SET notes = %L$q$,
    $q$INSERT INTO lab.subject (subject_id, project_id) VALUES (%L, '00000000-0000-0000-0000-0000000000b1')$q$,
    $q$UPDATE lab.subject SET notes = %L$q$,
    $q$SELECT lab.fn_assign_protocol('R1', 'RT-P0', NULL, %L)$q$,
    $q$SELECT lab.fn_set_variable('subject', 'R1', 'marking', p_text => %L)$q$,
    $q$INSERT INTO lab.event (event_type, subject_id, occurred_at, notes) VALUES ('endpoint', 'R1', now(), %L)$q$
    ]) AS q;
UPDATE lab.subject SET strain = 'RT-OPEN' WHERE subject_id = 'R1';
UPDATE lab.protocol_species_limit SET approved_n = approved_n WHERE protocol_code = 'RT-P1';
INSERT INTO lab.event (event_type, subject_id, occurred_at) VALUES ('observation', 'R1', now());
SET SESSION AUTHORIZATION rt_reader;
SELECT pg_temp.expect_error($q$INSERT INTO lab.litter (litter_id) VALUES ('RT-HELD')$q$, 'permission denied');
SET SESSION AUTHORIZATION rt_renamer;
SELECT lab.fn_rename_subject('R3-renamed', 'R3-again');
RESET SESSION AUTHORIZATION;
SELECT pg_temp.assert(
    (SELECT dam_subject_id FROM lab.breeder_pair WHERE pair_code = 'RT-FIX') = 'R3-again',
    'a delegate''s rename cascades while the master log has the colony');

-- It writes what the tool writes, stamped with its login, while members may
-- not, ...
UPDATE lab.person SET db_login = 'rt_log_sync'
WHERE person_id = '00000000-0000-0000-0000-0000000000a2';
SET SESSION AUTHORIZATION rt_log_sync;
INSERT INTO lab.person (full_name, role) VALUES ('Log Person', 'student');
INSERT INTO lab.probe (description, n_channels) VALUES ('Log probe', 32);
INSERT INTO lab.protocol (code, title, created_by) VALUES ('RT-LOG', 'Log', lab.fn_current_person());
INSERT INTO lab.project (name, created_by) VALUES ('Log project', lab.fn_current_person());
INSERT INTO lab.subject (subject_id, project_id, sex)
SELECT v.id, p.project_id, v.sex
FROM lab.project p, (VALUES ('LOG-DAM', 'F'), ('LOG-SIRE', 'M'), ('LOG-1', 'F')) v(id, sex)
WHERE p.name = 'Log project';
INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id, created_by)
VALUES ('RT-LOG', 'LOG-DAM', 'LOG-SIRE', lab.fn_current_person());
INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, created_by)
VALUES ('RT-LITTER', 'RT-LOG', 1, '2026-03-02', lab.fn_current_person());
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at) VALUES
    ('00000000-0000-0000-0000-000000105c01', 'birth', 'LOG-1', '2026-03-02 12:00-05'),
    ('00000000-0000-0000-0000-000000105c02', 'endpoint', 'LOG-1', '2026-06-02 12:00-04');
INSERT INTO lab.birth_event (event_id, dam_subject_id, sire_subject_id, litter_id)
VALUES ('00000000-0000-0000-0000-000000105c01', 'LOG-DAM', 'LOG-SIRE', 'RT-LITTER');
INSERT INTO lab.endpoint_event (event_id) VALUES ('00000000-0000-0000-0000-000000105c02');
SELECT lab.fn_supersede_event('00000000-0000-0000-0000-000000105c02', '{}', '{"method": "x"}') \g /dev/null
SELECT lab.fn_define_variable('log marking', 'text', NULL, 'Marking', 'as written', ARRAY['subject']) \g /dev/null
SELECT lab.fn_set_variable('subject', 'LOG-1', 'log marking', p_text => 'Left') \g /dev/null
SELECT lab.fn_set_variable('subject', 'LOG-1', 'marking', p_text => 'Left') \g /dev/null
SELECT lab.fn_assign_protocol('LOG-1', 'RT-LOG') \g /dev/null
UPDATE lab.subject SET notes = 'as written' WHERE subject_id = 'LOG-1';
UPDATE lab.litter SET n_pups = 4 WHERE litter_id = 'RT-LITTER';
UPDATE lab.breeder_pair SET notes = 'as written' WHERE pair_code = 'RT-LOG';
UPDATE lab.protocol SET title = 'as written' WHERE code = 'RT-LOG';
SELECT pg_temp.assert(
    (SELECT created_login FROM lab.subject WHERE subject_id = 'LOG-1') = 'rt_log_sync'
    AND (SELECT count(*) FROM lab.event WHERE subject_id = 'LOG-1'
         AND recorded_login = 'rt_log_sync') = 3
    AND (SELECT array_agg(DISTINCT set_login) FROM lab.variable_current WHERE subject_id = 'LOG-1') = ARRAY['rt_log_sync']
    AND (SELECT assigned_login FROM lab.protocol_assignment WHERE subject_id = 'LOG-1')
        = 'rt_log_sync'
    AND (SELECT count(*) FROM lab.row_history WHERE changed_by = 'rt_log_sync') = 4
    AND (SELECT p.db_login FROM lab.litter l JOIN lab.person p ON p.person_id = l.created_by
         WHERE l.litter_id = 'RT-LITTER') = 'rt_log_sync',
    'the sync writes the colony as a member does, and each value tells its login');
-- ... and cannot do more than a member: map a login to a person, edit a
-- person or a probe, rename an animal, delete, or write the logs only the
-- database or the NAS search writes.
SELECT pg_temp.expect_error($q$INSERT INTO lab.person (full_name, db_login) VALUES ('X', 'x')$q$,
    'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.person SET role = 'x'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.probe SET n_channels = 1$q$, 'permission denied');
SELECT pg_temp.expect_error($q$UPDATE lab.subject SET subject_id = 'LOG-2' WHERE subject_id = 'LOG-1'$q$,
    'permission denied');
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('LOG-1', 'LOG-2')$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.subject WHERE subject_id = 'LOG-1'$q$, 'permission denied');
SELECT pg_temp.expect_error($q$DELETE FROM lab.litter$q$, 'permission denied');
SELECT pg_temp.expect_error($q$INSERT INTO lab.species (code, common_name) SELECT 'x', 'x'
                               WHERE false; UPDATE lab.species SET common_name = 'x'$q$,
    'permission denied');
SELECT pg_temp.expect_error($q$INSERT INTO lab.row_history (table_name, operation, row_key, old_row)
                               VALUES ('subject', 'DELETE', '{}', '{}')$q$, 'permission denied');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_file (status) VALUES ('held')$q$, 'permission denied');
RESET SESSION AUTHORIZATION;

ROLLBACK;
\echo 'roles_test.sql: all assertions passed'
