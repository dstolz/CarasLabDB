-- ============================================================================
-- Schema assertions for design_docs/schema.sql
-- ============================================================================
-- Run against a database that has just had schema.sql applied and holds no
-- other data:
--
--     psql -X -v ON_ERROR_STOP=1 -d lab_test -f tests/schema_test.sql
--
-- Every check raises on failure, so a non-zero exit status means a failed
-- assertion and the message names it. The whole run is one transaction that
-- is rolled back at the end, so the database is left as it was.
-- ============================================================================

\set ON_ERROR_STOP 1
\set QUIET 1
\pset tuples_only on
\pset format unaligned
SET client_min_messages = warning;
BEGIN;

-- ---------------------------------------------------------------------------
-- Helpers (session-temporary)
-- ---------------------------------------------------------------------------
CREATE FUNCTION pg_temp.assert(p_ok boolean, p_what text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF p_ok IS NOT TRUE THEN
        RAISE EXCEPTION 'ASSERTION FAILED: %', p_what;
    END IF;
END;
$$;

-- Run p_sql in a subtransaction and require that it fails with a message
-- matching p_pattern. The statement's effects are rolled back either way.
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
-- Fixtures
-- ---------------------------------------------------------------------------
INSERT INTO lab.person (person_id, full_name, email)
VALUES ('00000000-0000-0000-0000-0000000000a1', 'Test Person', 'Test@Example.edu');
INSERT INTO lab.project (project_id, name)
VALUES ('00000000-0000-0000-0000-0000000000b1', 'test-project');
INSERT INTO lab.storage_root (name) VALUES ('nas-test');
INSERT INTO lab.subject (subject_id, project_id) VALUES
    ('G1', '00000000-0000-0000-0000-0000000000b1'),
    ('G2', '00000000-0000-0000-0000-0000000000b1');
INSERT INTO lab.session (session_id, subject_id, label, storage_root_id, relative_path) VALUES
    ('00000000-0000-0000-0000-0000000000c1', 'G1', 's1',
     (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), 'G1\s1'),
    ('00000000-0000-0000-0000-0000000000c2', 'G2', 's1',
     (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), 'G2/s1');

-- Recording e1 (session-only insert: subject_id is filled from the session).
INSERT INTO lab.event (event_id, event_type, session_id, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000000e1', 'recording',
        '00000000-0000-0000-0000-0000000000c1', '2026-09-01 14:00-04');
INSERT INTO lab.recording_event (event_id, sample_rate_hz, n_channels)
VALUES ('00000000-0000-0000-0000-0000000000e1', 20000, 64);

-- Its raw file f1 (upper-case checksum, backslash path: both normalized).
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id,
                          relative_path, checksum, role, session_id)
VALUES ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000e1',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
        'G1\s1\raw.dat', upper(repeat('ab', 32)), 'raw',
        '00000000-0000-0000-0000-0000000000c1');

-- ---------------------------------------------------------------------------
-- Version and baseline behaviour
-- ---------------------------------------------------------------------------
SELECT pg_temp.assert((SELECT max(version) FROM lab.schema_version) = 1,
                      'schema_version is 1');

SELECT pg_temp.assert(
    (SELECT subject_id FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000e1') = 'G1',
    'trg_event_fill_subject fills subject_id from the session');
SELECT pg_temp.assert(
    (SELECT relative_path FROM lab.session WHERE session_id = '00000000-0000-0000-0000-0000000000c1') = 'G1/s1',
    'session path backslashes are normalized');
SELECT pg_temp.assert(
    (SELECT relative_path || '|' || checksum FROM lab.artifact
      WHERE artifact_id = '00000000-0000-0000-0000-0000000000f1')
    = 'G1/s1/raw.dat|' || repeat('ab', 32),
    'artifact path and checksum are normalized');

SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.person (full_name, email) VALUES ('Dup', 'test@example.EDU')$q$,
    'uq_person_email_lower');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event (event_type, subject_id, session_id, occurred_at)
       VALUES ('behavior', 'G2', '00000000-0000-0000-0000-0000000000c1', now())$q$,
    'event_session_subject_fk');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event (event_type, subject_id, occurred_at) VALUES ('recording', 'G1', now());
       INSERT INTO lab.recording_event (event_id)
       SELECT event_id FROM lab.event WHERE session_id IS NULL AND event_type = 'recording'$q$,
    'must reference a session');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event (event_type, subject_id, occurred_at, supersedes)
       VALUES ('birth', 'G1', now(), '00000000-0000-0000-0000-0000000000e1')$q$,
    'must preserve the event type');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
       VALUES ('00000000-0000-0000-0000-00000000aa01', 'analysis', 'G1', now());
       INSERT INTO lab.analysis_event (event_id, status, finished_at)
       VALUES ('00000000-0000-0000-0000-00000000aa01', 'running', now())$q$,
    'analysis_running_unfinished_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum)
       VALUES ('00000000-0000-0000-0000-0000000000e1', 1, '/abs/path.dat', repeat('a', 64))$q$,
    'artifact_path_ck');

-- One folder, one spelling: lab.fn_normalized_path (the trigger's and every
-- client lookup's one definition) writes what can be repaired as the one
-- spelling, keeps what cannot be for the CHECKs, and leaves an accepted path
-- as it is.
SELECT pg_temp.assert(
    lab.fn_normalized_path(v.given) IS NOT DISTINCT FROM v.stored,
    format('fn_normalized_path(%L) = %L, not %L', v.given, v.stored, lab.fn_normalized_path(v.given)))
FROM (VALUES ('C1/sess01', 'C1/sess01'), ('C1/sess01/', 'C1/sess01'), ('C1//sess01', 'C1/sess01'),
             ('C1/./sess01', 'C1/sess01'), (E'C1/sess01\t', 'C1/sess01'),
             (E'\r\n C1\\sess01\\ ', 'C1/sess01'), ('./a', 'a'), ('././a/./b/.', 'a/b'),
             ('a/.', 'a'), ('a/./', 'a'), ('a//./b', 'a/b'), ('.//a', 'a'),
             ('.hidden/a..b/...', '.hidden/a..b/...'),
             -- kept for the CHECKs: absolute, drive letter, '..', nothing left, white space
             -- inside a name
             ('/abs/x', '/abs/x'), (E'\\\\nas\\share', '/nas/share'), ('C:\data', 'C:/data'),
             ('a/../b', 'a/../b'), ('../a', '../a'), ('.', '.'), ('./', ''), ('/', ''),
             ('   ', ''), ('a /', 'a '), (E'a\tb', E'a\tb'), (NULL, NULL)) AS v(given, stored);
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path)
    VALUES ('G1', 'spelling', (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), %L)$q$,
    v.path), 'session_storage_root_id_relative_path_key')
FROM (VALUES ('G1/s1/'), ('G1//s1'), ('G1/./s1'), (E'G1/s1\t'), (E'./G1\\s1\\\n')) AS v(path);
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path)
    VALUES ('G1', 'unrepairable', (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), %L)$q$,
    v.path), 'session_path_ck')
FROM (VALUES (''), (E' \t'), ('./'), ('/'), ('.'), ('a /'), ('/abs/x'), ('C:\x'), ('a/../b')) AS v(path);
-- Printable ASCII only, none of < > : " | ? *: refused, never rewritten, in
-- every table that stores a path. 'é' is tried as one code point and as 'e'
-- with a combining accent (the two spellings that make one name two paths).
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path)
    VALUES ('G1', 'charset', (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), %L)$q$,
    v.path), 'session_path_ck')
FROM (VALUES (E'G1/caf\u00e9'), (E'G1/cafe\u0301'), (E'G1/\u0130d'), (E'G1/a\u00a0b'), (E'G1/a\tb'),
             (E'G1/a\x7fb'), (E'G1/\U0001F42D'), ('G1/a<b'), ('G1/a>b'), ('G1/a:b'), ('G1/a"b'),
             ('G1/a|b'), ('G1/a?b'), ('G1/a*b')) AS v(path);
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum)
    VALUES ('00000000-0000-0000-0000-0000000000e1',
            (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), %L, repeat('c', 64))$q$,
    v.path), 'artifact_path_ck')
FROM (VALUES (E'G1/s1/r\u00e9.dat'), ('G1/s1/r?.dat'), ('G1/s1/a:b.dat')) AS v(path);
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.project_artifact (project_id, title, storage_root_id, relative_path)
    VALUES ('00000000-0000-0000-0000-0000000000b1', 'charset',
            (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), %L)$q$,
    v.path), 'project_artifact_path_ck')
FROM (VALUES (E'docs/\u00fcber.pdf'), ('docs/a|b.pdf')) AS v(path);
-- Every other printable ASCII character is a name's, stored as given.
INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path)
VALUES ('G1', 'ascii punctuation', (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
        $p$G1/ !#$%&'()+,-.;=@[]^_`{}~ Az09$p$);
SELECT pg_temp.assert(
    (SELECT relative_path FROM lab.session WHERE label = 'ascii punctuation')
    = $p$G1/ !#$%&'()+,-.;=@[]^_`{}~ Az09$p$,
    'a path of every other printable ASCII character is accepted as given');
DELETE FROM lab.session WHERE label = 'ascii punctuation';
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum)
       VALUES ('00000000-0000-0000-0000-0000000000e1',
               (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
               E'G1//s1/./raw.dat\r\n', repeat('ab', 32))$q$,
    'active artifact 00000000-0000-0000-0000-0000000000f1 already registers this file');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.project_artifact (project_id, title, storage_root_id, relative_path)
       VALUES ('00000000-0000-0000-0000-0000000000b1', 'doc',
               (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), 'docs/x /')$q$,
    'project_artifact_path_ck');
INSERT INTO lab.project_artifact (project_id, title, storage_root_id, relative_path)
VALUES ('00000000-0000-0000-0000-0000000000b1', 'normalised doc',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), E'docs\\\\plan//./v1.pdf\t');
SELECT pg_temp.assert(
    (SELECT relative_path FROM lab.project_artifact WHERE title = 'normalised doc') = 'docs/plan/v1.pdf',
    'a project file''s path is normalized the same way');

-- ---------------------------------------------------------------------------
-- The subject_rename escape hatch admits only a real rename (finding 5)
-- ---------------------------------------------------------------------------
SELECT pg_temp.expect_error(
    $q$SELECT set_config('lab.maintenance', 'subject_rename', true);
       UPDATE lab.event SET occurred_at = '1999-01-01', notes = 'tampered'
       WHERE event_id = '00000000-0000-0000-0000-0000000000e1'$q$,
    'admits only the subject-id relabelling');
-- Relabelling one event to another existing animal is not a rename.
SELECT pg_temp.expect_error(
    $q$SELECT set_config('lab.maintenance', 'subject_rename', true);
       SELECT set_config('lab.rename_from', 'G1', true);
       SELECT set_config('lab.rename_to', 'G2', true);
       UPDATE lab.artifact SET subject_id = 'G2'
       WHERE artifact_id = '00000000-0000-0000-0000-0000000000f1'$q$,
    'admits only the subject-id relabelling');

-- ---------------------------------------------------------------------------
-- Every event but an analysis names a subject (finding 11)
-- ---------------------------------------------------------------------------
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event (event_type, occurred_at) VALUES ('histology', now())$q$,
    'event_subject_required_ck');
INSERT INTO lab.event (event_id, event_type, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000000e2', 'analysis', '2026-09-02 10:00-04');
INSERT INTO lab.analysis_event (event_id, status) VALUES
    ('00000000-0000-0000-0000-0000000000e2', 'succeeded');

-- ---------------------------------------------------------------------------
-- Provenance stays acyclic (finding 12)
-- ---------------------------------------------------------------------------
-- e2 consumes f1 and produces f2: a legitimate edge.
INSERT INTO lab.event_input (event_id, artifact_id)
VALUES ('00000000-0000-0000-0000-0000000000e2', '00000000-0000-0000-0000-0000000000f1');
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id,
                          relative_path, checksum, role)
VALUES ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000e2',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
        'G1/s1/spikes.npy', repeat('ef', 32), 'spikes');
-- Self-consumption and a two-step loop are both rejected.
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event_input (event_id, artifact_id)
       VALUES ('00000000-0000-0000-0000-0000000000e2', '00000000-0000-0000-0000-0000000000f2')$q$,
    'cyclic');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event_input (event_id, artifact_id)
       VALUES ('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-0000000000f2')$q$,
    'cyclic');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f2', 'up')) = 2,
    'lineage up from f2 is f2 <- e2 <- f1 <- e1 (two rows)');
-- Who added an edge and when are the database's, whatever is sent; so is the
-- login that added a subject or a session, and it never changes.
SAVEPOINT stamps;
INSERT INTO lab.event (event_id, event_type, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000057a0', 'analysis', now());
INSERT INTO lab.event_input (event_id, artifact_id, recorded_login, recorded_at)
VALUES ('00000000-0000-0000-0000-0000000057a0', '00000000-0000-0000-0000-0000000000f2', 'forged', '2001-01-01');
INSERT INTO lab.subject (subject_id, project_id, created_login)
VALUES ('G-stamp', '00000000-0000-0000-0000-0000000000b1', 'forged');
INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path, created_login)
SELECT 'G-stamp', 's1', root_id, 'G-stamp/s1', 'forged' FROM lab.storage_root WHERE name = 'nas-test';
SELECT pg_temp.assert(
    (SELECT recorded_login = session_user AND recorded_at = now() FROM lab.event_input
      WHERE event_id = '00000000-0000-0000-0000-0000000057a0')
    AND (SELECT created_login FROM lab.subject WHERE subject_id = 'G-stamp') = session_user
    AND (SELECT created_login FROM lab.session WHERE subject_id = 'G-stamp') = session_user,
    'an input edge, a subject and a session carry the login (and the edge the time) of the database');
SELECT pg_temp.expect_error($q$UPDATE lab.subject SET created_login = 'x' WHERE subject_id = 'G-stamp'$q$,
    'lab.subject: created_login is set by the database and never changes');
SELECT pg_temp.expect_error($q$UPDATE lab.session SET created_login = NULL WHERE subject_id = 'G-stamp'$q$,
    'lab.session: created_login is set by the database and never changes');
UPDATE lab.session SET rig = 'booth 1', created_login = created_login WHERE subject_id = 'G-stamp';
-- A project, a breeder pair, a litter and a protocol carry it too, so whose
-- row it is never rests on created_by, a person a client may name.
INSERT INTO lab.project (name, created_login) VALUES ('G-stamp project', 'forged');
INSERT INTO lab.breeder_pair (pair_code, created_login) VALUES ('G-stamp', 'forged');
INSERT INTO lab.litter (litter_id, created_login) VALUES ('G-stamp', 'forged');
INSERT INTO lab.protocol (code, created_login) VALUES ('G-stamp', 'forged');
SELECT pg_temp.assert(
    (SELECT created_login FROM lab.project WHERE name = 'G-stamp project') = session_user
    AND (SELECT created_login FROM lab.breeder_pair WHERE pair_code = 'G-stamp') = session_user
    AND (SELECT created_login FROM lab.litter WHERE litter_id = 'G-stamp') = session_user
    AND (SELECT created_login FROM lab.protocol WHERE code = 'G-stamp') = session_user,
    'a project, a pair, a litter and a protocol carry the login of the database');
SELECT pg_temp.expect_error($q$UPDATE lab.project SET created_login = 'x' WHERE name = 'G-stamp project'$q$,
    'lab.project: created_login is set by the database and never changes');
SELECT pg_temp.expect_error($q$UPDATE lab.breeder_pair SET created_login = NULL WHERE pair_code = 'G-stamp'$q$,
    'lab.breeder_pair: created_login is set by the database and never changes');
SELECT pg_temp.expect_error($q$UPDATE lab.litter SET created_login = 'x' WHERE litter_id = 'G-stamp'$q$,
    'lab.litter: created_login is set by the database and never changes');
SELECT pg_temp.expect_error($q$UPDATE lab.protocol SET created_login = 'x' WHERE code = 'G-stamp'$q$,
    'lab.protocol: created_login is set by the database and never changes');
ROLLBACK TO SAVEPOINT stamps;

-- ---------------------------------------------------------------------------
-- Viruses and rigs: names as written, one name whatever the case of A-Z
-- ---------------------------------------------------------------------------
SAVEPOINT vocabularies;
INSERT INTO lab.virus (name, created_login) VALUES ('AAV9 hSyn-GFP [Lot #3] (diluted 1:10)', 'forged');
INSERT INTO lab.rig (name, notes) VALUES ('Booth 1, "left"', 'a note');
SELECT pg_temp.assert(
    (SELECT name || '|' || is_active || '|' || (created_login = session_user) FROM lab.virus)
        = 'AAV9 hSyn-GFP [Lot #3] (diluted 1:10)|true|true'
    AND (SELECT name || '|' || notes FROM lab.rig) = 'Booth 1, "left"|a note',
    'a virus and a rig keep their name as written and carry the database''s login');
SELECT pg_temp.expect_error($q$INSERT INTO lab.virus (name) VALUES ('aav9 HSYN-gfp [lot #3] (diluted 1:10)')$q$,
    'uq_virus_name_nocase');
SELECT pg_temp.expect_error($q$INSERT INTO lab.rig (name) VALUES ('BOOTH 1, "LEFT"')$q$, 'uq_rig_name_nocase');
SELECT pg_temp.expect_error(format('INSERT INTO lab.virus (name) VALUES (%L)', v), 'virus_name_ck')
FROM (VALUES (''), (' x'), ('x '), (E'x\ty'), (E'x\n'), (E'\u00a0x'), (E'x\u3000'), (E'x\ufeff')) AS t(v);
SELECT pg_temp.expect_error(format('INSERT INTO lab.rig (name) VALUES (%L)', v), 'rig_name_ck')
FROM (VALUES (''), (' x'), ('x '), (E'x\ty'), (E'x\n'), (E'\u00a0x'), (E'x\u3000'), (E'x\ufeff')) AS t(v);
SELECT pg_temp.expect_error($q$INSERT INTO lab.virus (name) VALUES (NULL)$q$, 'null value');
-- Letters outside A-Z are not folded (never lower(), which follows the collation).
INSERT INTO lab.rig (name) VALUES (E'\u00e9'), (E'\u00c9');
UPDATE lab.virus SET is_active = false, notes = 'retired';
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.row_history WHERE table_name = 'virus') = 1
    AND (SELECT old_row ->> 'is_active' FROM lab.row_history WHERE table_name = 'virus') = 'true',
    'a change of a virus is in lab.row_history');
SELECT pg_temp.expect_error($q$UPDATE lab.virus SET created_login = 'x'$q$,
    'lab.virus: created_login is set by the database and never changes');
SELECT pg_temp.expect_error($q$UPDATE lab.rig SET created_login = 'x'$q$,
    'lab.rig: created_login is set by the database and never changes');
ROLLBACK TO SAVEPOINT vocabularies;

-- ---------------------------------------------------------------------------
-- Tags: syntax, vocabulary policy, assignment log, filters
-- ---------------------------------------------------------------------------
-- Fixture namespaces beside the seeded ones: an open multi-valued one and a
-- closed single-valued one.
INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, open_vocabulary, applies_to)
VALUES ('tst_open',   'mutable', 'multi',  true,  ARRAY['subject','event']),
       ('tst_closed', 'mutable', 'single', false, ARRAY['artifact']);

-- Canonical spelling: only case and surrounding whitespace change, and a bare
-- tag lands in the reserved 'tag' namespace.
SELECT pg_temp.assert(lab.fn_canonical_tag(' Stage:Raw ') = 'stage:raw',
                      'fn_canonical_tag lower-cases and trims');
SELECT pg_temp.assert(lab.fn_canonical_tag('Auditory_Cortex') = 'tag:auditory_cortex',
                      'fn_canonical_tag puts a bare tag in the tag namespace');
SELECT pg_temp.assert(lab.fn_canonical_tag('a b:c d') = 'a b:c d',
                      'fn_canonical_tag rewrites nothing else');
INSERT INTO lab.tag (tag) VALUES (' Tst_Closed:Alpha ');
INSERT INTO lab.tag (namespace, value) VALUES ('tst_closed', 'Beta');
SELECT pg_temp.assert(
    (SELECT string_agg(tag || '|' || namespace || '|' || value, ',' ORDER BY tag)
     FROM lab.tag WHERE namespace = 'tst_closed')
    = 'tst_closed:alpha|tst_closed|alpha,tst_closed:beta|tst_closed|beta',
    'lab.tag fills namespace/value from the tag, or the tag from them, canonically');
SELECT pg_temp.assert(
    lab.fn_register_tag('Auditory_Cortex') = 'tag:auditory_cortex'
    AND lab.fn_register_tag(' tag:auditory_cortex') = 'tag:auditory_cortex',
    'fn_register_tag returns the canonical tag for both spellings');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.tag WHERE value = 'auditory_cortex') = 1,
    'bare and prefixed spellings of a tag are one row');

-- Malformed tags are rejected, never rewritten.
SELECT pg_temp.expect_error($q$SELECT lab.fn_register_tag('topic:raw data')$q$, 'tag_value_ck');
SELECT pg_temp.expect_error($q$SELECT lab.fn_register_tag('topic:bad!')$q$, 'tag_value_ck');
SELECT pg_temp.expect_error($q$SELECT lab.fn_register_tag('topic:')$q$, 'tag_value_ck');
SELECT pg_temp.expect_error($q$SELECT lab.fn_register_tag('topic:a:b')$q$, 'tag_value_ck');
SELECT pg_temp.expect_error($q$SELECT lab.fn_register_tag('  ')$q$, 'tag_value_ck');
SELECT pg_temp.expect_error($q$INSERT INTO lab.tag (tag) VALUES ('topic:-x')$q$, 'tag_value_ck');
SELECT pg_temp.expect_error($q$SELECT lab.fn_register_tag('nosuch:x')$q$,
                            'namespace nosuch does not exist');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to)
       VALUES ('Bad Name', 'mutable', 'multi', ARRAY['event'])$q$,
    'tag_namespace_name_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to)
       VALUES ('badkind', 'mutable', 'multi', ARRAY['event','animal'])$q$,
    'tag_namespace_applies_to_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to)
       VALUES ('nokind', 'mutable', 'multi', '{}')$q$,
    'tag_namespace_applies_to_ck');

-- A closed namespace refuses to auto-register a value, but a deliberate
-- INSERT INTO lab.tag works.
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e1', 'qc:maybe')$q$,
    'closed vocabulary \(its values: fail, pass, pending\)');
INSERT INTO lab.tag (tag, description) VALUES ('qc:maybe', 'Deliberately registered');
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e1', 'qc:maybe');

-- Tags on e1, f1 and G1. fn_tag auto-registers open-namespace values.
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e1', 'Topic:Spikes',
                  p_by => '00000000-0000-0000-0000-0000000000a1');
SELECT lab.fn_tag('artifact', '00000000-0000-0000-0000-0000000000f1', ' Stage:Raw ');
SELECT lab.fn_tag('artifact', '00000000-0000-0000-0000-0000000000F1', 'auditory_cortex');
SELECT lab.fn_tag('subject', 'G1', 'cohort:a');
SELECT lab.fn_tag('subject', 'G1', 'tst_open:x');
SELECT pg_temp.assert(
    (SELECT created_by FROM lab.tag WHERE tag = 'topic:spikes') = '00000000-0000-0000-0000-0000000000a1'
    AND (SELECT applied_by FROM lab.tag_current WHERE tag = 'topic:spikes')
        = '00000000-0000-0000-0000-0000000000a1',
    'fn_tag records p_by on the new tag and on the assignment');

-- Policy violations, whether through fn_tag or a raw INSERT.
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('subject', 'G1', 'stage:raw')$q$,
    'tags of namespace stage apply to artifact only, not to subject');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('subject', 'G1', 'cohort:a', 'remove')$q$,
    'immutable: cohort:a cannot be removed');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('subject', 'G1', 'cohort:b')$q$,
    'already has cohort:a, and namespace cohort is immutable and single-valued');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('subject', 'G1', 'cohort:a')$q$,
    'already has tag cohort:a');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('subject', 'G2', 'tst_open:x', 'remove')$q$,
    'does not currently have tag tst_open:x');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.tag_assignment (entity_kind, subject_id, tag, op)
       VALUES ('subject', 'G2', 'tst_open:never', 'add')$q$,
    'tag tst_open:never is not registered');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.tag_assignment (entity_kind, event_id, tag, op)
       VALUES ('subject', '00000000-0000-0000-0000-0000000000e1', 'tst_open:x', 'add')$q$,
    'tag_assignment_entity_ck');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('animal', 'G1', 'topic:x')$q$, 'entity kind must be');
-- A second value in a single-valued namespace, inserted directly, is
-- rejected with a HINT pointing at fn_tag.
DO $$
DECLARE v_msg text; v_hint text;
BEGIN
    BEGIN
        INSERT INTO lab.tag_assignment (entity_kind, artifact_id, tag, op)
        VALUES ('artifact', '00000000-0000-0000-0000-0000000000f1', 'stage:sorted', 'add');
    EXCEPTION WHEN OTHERS THEN
        GET STACKED DIAGNOSTICS v_msg = MESSAGE_TEXT, v_hint = PG_EXCEPTION_HINT;
    END;
    PERFORM pg_temp.assert(v_msg ~ 'already has stage:raw, and namespace stage allows one current tag'
                           AND v_hint ~ 'lab\.fn_tag',
                           'single-valued direct insert rejected with a fn_tag HINT');
END;
$$;

-- fn_tag replaces the current value of a mutable single-valued namespace:
-- two log rows from one call, one current tag.
SELECT lab.fn_tag('artifact', '00000000-0000-0000-0000-0000000000f1', 'stage:preprocessed');
SELECT pg_temp.assert(
    (SELECT string_agg(tag || ' ' || op, ',' ORDER BY assignment_id) FROM lab.tag_assignment
      WHERE artifact_id = '00000000-0000-0000-0000-0000000000f1' AND tag LIKE 'stage:%')
    = 'stage:raw add,stage:raw remove,stage:preprocessed add'
    AND (SELECT note FROM lab.tag_assignment
          WHERE artifact_id = '00000000-0000-0000-0000-0000000000f1' AND op = 'remove')
        = 'replaced by stage:preprocessed'
    AND (SELECT string_agg(tag, ',') FROM lab.tag_current
          WHERE artifact_id = '00000000-0000-0000-0000-0000000000f1' AND namespace = 'stage')
        = 'stage:preprocessed',
    'fn_tag replace writes remove + add and leaves one current stage tag');
SELECT pg_temp.assert(
    (SELECT tags::text || ' ' || display_tags::text FROM lab.entity_tags
      WHERE entity_kind = 'artifact' AND entity_id = '00000000-0000-0000-0000-0000000000f1')
    = '{stage:preprocessed,tag:auditory_cortex} {stage:preprocessed,auditory_cortex}',
    'entity_tags lists sorted tags and their display forms (bare tags bare)');

-- Retired tags cannot be assigned; tags and namespaces are never renamed.
UPDATE lab.tag SET retired_at = now(), description = 'old' WHERE tag = 'tst_closed:beta';
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('artifact', '00000000-0000-0000-0000-0000000000f2', 'tst_closed:beta')$q$,
    'tst_closed:beta was retired');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.tag SET value = 'gamma', tag = 'tst_closed:gamma' WHERE tag = 'tst_closed:alpha'$q$,
    'cannot be renamed');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.tag_namespace SET namespace = 'tst_renamed' WHERE namespace = 'tst_closed'$q$,
    'cannot be renamed');

-- Policy is editable while a namespace is unused and frozen once it is used;
-- the reserved 'tag' namespace is frozen from the start.
UPDATE lab.tag_namespace SET cardinality = 'multi', applies_to = ARRAY['artifact','event']
WHERE namespace = 'tst_closed';
UPDATE lab.tag_namespace SET cardinality = 'single', applies_to = ARRAY['artifact']
WHERE namespace = 'tst_closed';
SELECT pg_temp.expect_error(
    $q$UPDATE lab.tag_namespace SET mutability = 'immutable' WHERE namespace = 'tst_open'$q$,
    'tst_open is in use, so its policy is frozen');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.tag_namespace SET cardinality = 'single' WHERE namespace = 'tst_open'$q$,
    'policy is frozen');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.tag_namespace SET applies_to = ARRAY['subject'] WHERE namespace = 'tst_open'$q$,
    'policy is frozen');
UPDATE lab.tag_namespace
SET applies_to = ARRAY['subject','event','session'], open_vocabulary = false, description = 'edited'
WHERE namespace = 'tst_open';
SELECT pg_temp.expect_error(
    $q$UPDATE lab.tag_namespace SET open_vocabulary = false WHERE namespace = 'tag'$q$,
    'reserved for bare tags');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.tag_namespace SET cardinality = 'single' WHERE namespace = 'tag'$q$,
    'reserved for bare tags');
UPDATE lab.tag_namespace SET description = 'Bare tags (edited)' WHERE namespace = 'tag';
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.row_history WHERE table_name = 'tag_namespace') = 4
    AND (SELECT count(*) FROM lab.row_history WHERE table_name = 'tag') = 1
    AND (SELECT row_key FROM lab.row_history WHERE table_name = 'tag')
        = '{"tag": "tst_closed:beta"}'::jsonb,
    'vocabulary edits are recorded in row_history');

-- Filters: all / any / none, wildcards, bare tokens, NULL and empty lists.
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e2', 'topic:spikes');
SELECT pg_temp.assert(
        lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1',
                         ARRAY['stage:preprocessed', ' Auditory_Cortex'], NULL, NULL)
    AND lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000F1',
                         ARRAY['tag:auditory_cortex'], NULL, NULL)
    AND NOT lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1',
                             ARRAY['stage:preprocessed', 'stage:raw'], NULL, NULL)
    AND lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1',
                         NULL, ARRAY['stage:raw', 'auditory_cortex'], NULL)
    AND NOT lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1',
                             NULL, ARRAY['stage:raw', 'qc:*'], NULL)
    AND NOT lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1',
                             NULL, NULL, ARRAY['stage:*'])
    AND lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1',
                         ARRAY['stage:*', '*'], NULL, ARRAY['qc:*'])
    AND lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1', NULL, NULL, NULL)
    AND lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1', '{}', '{}', '{}')
    AND lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f1',
                         ARRAY['', NULL], ARRAY[' '], NULL)
    AND lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f2')
    AND NOT lab.fn_tag_match('artifact', '00000000-0000-0000-0000-0000000000f2',
                             ARRAY['stage:*'], NULL, NULL),
    'fn_tag_match all/any/none semantics');
SELECT pg_temp.assert(
    (SELECT array_agg(entity_id) FROM lab.fn_find_by_tags('event', ARRAY['qc:*']))
        = ARRAY['00000000-0000-0000-0000-0000000000e1']
    AND (SELECT array_agg(entity_id)
         FROM lab.fn_find_by_tags('event', ARRAY['topic:spikes'], NULL, ARRAY['qc:maybe']))
        = ARRAY['00000000-0000-0000-0000-0000000000e2']
    AND (SELECT array_agg(entity_id) FROM lab.fn_find_by_tags('event', NULL, NULL, ARRAY['qc:*']))
        = ARRAY['00000000-0000-0000-0000-0000000000e2']
    AND (SELECT array_agg(entity_id) FROM lab.fn_find_by_tags('subject', NULL, ARRAY['cohort:a']))
        = ARRAY['G1']
    AND (SELECT count(*) FROM lab.fn_find_by_tags('subject')) = 2,
    'fn_find_by_tags returns the matching entities, untagged ones included');
SELECT pg_temp.expect_error($q$SELECT * FROM lab.fn_find_by_tags('animal')$q$,
                            'entity kind must be');
SELECT pg_temp.expect_error($q$SELECT * FROM lab.fn_find_by_tags(NULL)$q$,
                            'entity kind must be');

-- lab.fn_find_by_tags answers for all entities at once; lab.fn_tag_match is
-- the definition. The two agree, order included, on a generated set of every
-- kind (tagged, untagged, tags removed and added again, superseded and
-- retracted rows) for every form of token and combination of lists.
SAVEPOINT find_by_tags;
SELECT lab.fn_register_tag('topic:g_unused');
INSERT INTO lab.subject (subject_id, project_id)
SELECT 'G-find-' || n, '00000000-0000-0000-0000-0000000000b1' FROM generate_series(1, 8) n;
INSERT INTO lab.project (name) SELECT 'find ' || n FROM generate_series(1, 8) n;
INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path)
SELECT 'G-find-1', 'f' || n, (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
       'G-find-1/f' || n FROM generate_series(1, 8) n;
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
SELECT md5('find e' || n)::uuid, 'analysis', 'G-find-1', '2026-09-05 10:00-04'
FROM generate_series(1, 10) n;
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
SELECT md5('find a' || n)::uuid, md5('find e1')::uuid,
       (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), 'G-find-1/a' || n,
       md5(n::text) || md5(n::text) FROM generate_series(1, 10) n;
CREATE TEMP TABLE find_entity AS
SELECT x.kind, x.id, row_number() OVER (PARTITION BY x.kind ORDER BY x.id) AS n
FROM (SELECT 'subject' AS kind, subject_id AS id FROM lab.subject WHERE subject_id LIKE 'G-find-%'
      UNION ALL SELECT 'project', project_id::text FROM lab.project WHERE name LIKE 'find %'
      UNION ALL SELECT 'session', session_id::text FROM lab.session WHERE label LIKE 'f_'
      UNION ALL SELECT 'event', md5('find e' || g)::uuid::text FROM generate_series(1, 10) g
      UNION ALL SELECT 'artifact', md5('find a' || g)::uuid::text FROM generate_series(1, 10) g) x;
SELECT lab.fn_tag(kind, id, 'topic:g1') FROM find_entity WHERE n % 2 = 0;
SELECT lab.fn_tag(kind, id, 'topic:g2') FROM find_entity WHERE n % 3 = 0;
SELECT lab.fn_tag(kind, id, 'g_bare') FROM find_entity WHERE n % 4 = 0;
SELECT lab.fn_tag(kind, id, 'topic:g1', 'remove') FROM find_entity WHERE n IN (4, 6);
SELECT lab.fn_tag(kind, id, 'topic:g1') FROM find_entity WHERE n = 6;
INSERT INTO lab.event (event_type, subject_id, occurred_at, supersedes)
SELECT 'analysis', 'G-find-1', '2026-09-05 10:00-04', id::uuid
FROM find_entity WHERE kind = 'event' AND n = 2;
INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum, supersedes)
SELECT a.produced_by_event_id, a.storage_root_id, a.relative_path, a.checksum, a.artifact_id
FROM lab.artifact a JOIN find_entity f ON f.kind = 'artifact' AND f.n = 2 AND f.id::uuid = a.artifact_id;
SELECT lab.fn_retract(kind, id::uuid, 'test') FROM find_entity
WHERE kind IN ('event', 'artifact') AND n = 3;
DO $$
DECLARE
    v_lists constant jsonb := '[null, [], ["", null, " "], ["topic:g1"], [" Topic:G1 ", "topic:g1"],
        ["topic:g1", "topic:g2"], ["g_bare", "topic:*"], ["*"], ["topic:g_unused"],
        ["nosuch:x", "topic:g2"], ["nosuch:*"]]';
    v_kind  text;
    v_f     record;
    v_found text[];
    v_match text[];
    v_seen  integer := 0;
    v_sizes integer[] := '{}';
BEGIN
    FOR v_f IN
        WITH l AS (
            SELECT o.i, CASE WHEN o.l <> 'null'::jsonb
                             THEN ARRAY(SELECT t FROM jsonb_array_elements_text(o.l)
                                             WITH ORDINALITY e(t, k) ORDER BY k) END AS arr
            FROM jsonb_array_elements(v_lists) WITH ORDINALITY o(l, i)
        )
        SELECT a.arr AS all_of, b.arr AS any_of, c.arr AS none_of
        FROM l a, l b, l c WHERE a.i = 1 OR b.i = 1 OR c.i = 1 OR (a.i = 7 AND b.i = 6)
    LOOP
        FOREACH v_kind IN ARRAY ARRAY['event', 'artifact', 'subject', 'session', 'project'] LOOP
            SELECT array_agg(f.entity_id) INTO v_found
            FROM lab.fn_find_by_tags(v_kind, v_f.all_of, v_f.any_of, v_f.none_of, false) f;
            SELECT array_agg(x.id ORDER BY x.id) INTO v_match
            FROM (SELECT event_id::text AS id FROM lab.event WHERE v_kind = 'event'
                  UNION ALL SELECT artifact_id::text FROM lab.artifact WHERE v_kind = 'artifact'
                  UNION ALL SELECT subject_id FROM lab.subject WHERE v_kind = 'subject'
                  UNION ALL SELECT session_id::text FROM lab.session WHERE v_kind = 'session'
                  UNION ALL SELECT project_id::text FROM lab.project WHERE v_kind = 'project') x
            WHERE lab.fn_tag_match(v_kind, x.id, v_f.all_of, v_f.any_of, v_f.none_of);
            IF v_found IS DISTINCT FROM v_match THEN
                RAISE EXCEPTION 'ASSERTION FAILED: fn_find_by_tags(%, %, %, %) gives %, fn_tag_match %',
                    v_kind, v_f.all_of, v_f.any_of, v_f.none_of, v_found, v_match;
            END IF;
            -- Active rows only, by default and for a NULL p_active_only.
            IF v_kind IN ('event', 'artifact') THEN
                SELECT array_agg(m ORDER BY m) INTO v_match FROM unnest(v_match) m
                WHERE m IN (SELECT event_id::text FROM lab.event_active
                            UNION ALL SELECT artifact_id::text FROM lab.artifact_active);
            END IF;
            SELECT array_agg(f.entity_id) INTO v_found
            FROM lab.fn_find_by_tags(v_kind, v_f.all_of, v_f.any_of, v_f.none_of) f;
            IF v_found IS DISTINCT FROM v_match THEN
                RAISE EXCEPTION 'ASSERTION FAILED: fn_find_by_tags(%, %, %, %), active only, gives %, not %',
                    v_kind, v_f.all_of, v_f.any_of, v_f.none_of, v_found, v_match;
            END IF;
            v_seen := v_seen + 1;
            v_sizes := v_sizes || coalesce(cardinality(v_found), 0);
        END LOOP;
    END LOOP;
    PERFORM pg_temp.assert(
        v_seen > 1500 AND (SELECT count(DISTINCT s) FROM unnest(v_sizes) s) > 8
        AND (SELECT array_agg(f) FROM lab.fn_find_by_tags('event', ARRAY['topic:g1'], NULL, NULL, NULL) f)
            = (SELECT array_agg(f) FROM lab.fn_find_by_tags('event', ARRAY['topic:g1']) f),
        'fn_find_by_tags and fn_tag_match agree on filters that select differently');
END;
$$;
ROLLBACK TO SAVEPOINT find_by_tags;

-- A condition on any of the id columns reaches the log itself, not only the
-- finished view: the clients ask for one entity's tags and variables by
-- event_id, artifact_id, ..., and a condition left above the DISTINCT ON (on
-- its output, alias c) would mean working out every entity's to answer for
-- one. Read from the plan, since the rows are right either way.
DO $$
DECLARE
    v_col text; v_view text; v_line text; v_plan text;
BEGIN
    FOREACH v_view IN ARRAY ARRAY['tag_current', 'variable_current'] LOOP
        FOREACH v_col IN ARRAY ARRAY['event_id', 'artifact_id', 'subject_id', 'session_id',
                                     'project_id'] LOOP
            v_plan := '';
            FOR v_line IN EXECUTE format(
                'EXPLAIN (COSTS OFF) SELECT * FROM lab.%I WHERE entity_kind = %L AND %I = %L',
                v_view, split_part(v_col, '_', 1), v_col,
                CASE v_col WHEN 'subject_id' THEN 'G1'
                           ELSE '00000000-0000-0000-0000-0000000000f1' END) LOOP
                v_plan := v_plan || v_line || E'\n';
            END LOOP;
            PERFORM pg_temp.assert(
                v_plan LIKE '%' || v_col || ' = %' AND v_plan NOT LIKE '%c.' || v_col || ' = %',
                format('a condition on %s.%s is applied to the log, not to the whole view: %s',
                       v_view, v_col, v_plan));
        END LOOP;
    END LOOP;
END;
$$;

-- ---------------------------------------------------------------------------
-- Correcting an event re-points its artifacts (finding 2)
-- ---------------------------------------------------------------------------
-- Supersede recording e1 with e7 (sample rate corrected).
INSERT INTO lab.event (event_id, event_type, session_id, occurred_at, supersedes)
VALUES ('00000000-0000-0000-0000-0000000000e7', 'recording',
        '00000000-0000-0000-0000-0000000000c1', '2026-09-01 14:00-04',
        '00000000-0000-0000-0000-0000000000e1');
INSERT INTO lab.recording_event (event_id, sample_rate_hz, n_channels)
VALUES ('00000000-0000-0000-0000-0000000000e7', 30000, 64);

SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.fn_check_integrity()
            WHERE check_name = 'artifact_producer_superseded'
              AND subject = '00000000-0000-0000-0000-0000000000f1'),
    'integrity check reports f1 stranded on superseded e1');
-- Compiling its 20 parts would take longer than running them.
SELECT pg_temp.assert(
    (SELECT proconfig @> ARRAY['jit=off'] FROM pg_proc
      WHERE oid = 'lab.fn_check_integrity()'::regprocedure),
    'fn_check_integrity runs without JIT');

-- e1's current tags were not copied onto e7.
SELECT pg_temp.assert(
    (SELECT detail FROM lab.fn_check_integrity()
      WHERE check_name = 'tag_not_carried_forward'
        AND subject = '00000000-0000-0000-0000-0000000000e7')
    = 'supersedes event 00000000-0000-0000-0000-0000000000e1, whose current tags were '
      'not carried forward: qc:maybe, topic:spikes',
    'integrity check reports tags not carried forward to e7');
-- Carry them forward the way a client does, then change them on purpose: a
-- tag later removed, or a single-valued namespace given another value, still
-- counts as carried.
INSERT INTO lab.tag_assignment (entity_kind, event_id, tag, op, note)
SELECT 'event', '00000000-0000-0000-0000-0000000000e7', tag, 'add',
       'carried forward from 00000000-0000-0000-0000-0000000000e1'
FROM lab.tag_current
WHERE entity_kind = 'event' AND entity_id = '00000000-0000-0000-0000-0000000000e1';
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e7', 'qc:pass');
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e7', 'topic:spikes', 'remove');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'tag_not_carried_forward'
                  AND subject = '00000000-0000-0000-0000-0000000000e7')
    AND (SELECT tags FROM lab.entity_tags
          WHERE entity_kind = 'event' AND entity_id = '00000000-0000-0000-0000-0000000000e7')
        = ARRAY['qc:pass'],
    'carried-forward tags clear the check, and later changes do not re-raise it');

-- Re-point f1 at e7, keeping the same file: allowed.
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id,
                          relative_path, checksum, role, session_id, subject_id, supersedes)
SELECT '00000000-0000-0000-0000-0000000000f7', '00000000-0000-0000-0000-0000000000e7',
       storage_root_id, relative_path, checksum, role, session_id, subject_id, artifact_id
FROM lab.artifact WHERE artifact_id = '00000000-0000-0000-0000-0000000000f1';

SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'artifact_producer_superseded'),
    'no stranded artifacts after re-pointing');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.fn_check_integrity()
            WHERE check_name = 'tag_not_carried_forward'
              AND subject = '00000000-0000-0000-0000-0000000000f7'),
    'integrity check reports f1''s tags missing from f7');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact_active
      WHERE produced_by_event_id = '00000000-0000-0000-0000-0000000000e7') = 1,
    'the corrected recording lists its file');

-- A fresh registration of the same file is still rejected, whether the
-- existing row is the original or the active correction.
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum)
       SELECT '00000000-0000-0000-0000-0000000000e7', storage_root_id, relative_path, checksum
       FROM lab.artifact WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7'$q$,
    'already registers this file|uq_artifact_file_original');
-- A second correction of an already-corrected row forks the chain: rejected.
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path,
                                 checksum, supersedes)
       SELECT produced_by_event_id, storage_root_id, relative_path, checksum, artifact_id
       FROM lab.artifact WHERE artifact_id = '00000000-0000-0000-0000-0000000000f1'$q$,
    'already registers this file|uq_artifact_supersedes');
-- A metadata-only correction of the active row (role) is allowed.
INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path,
                          checksum, role, session_id, subject_id, supersedes)
SELECT produced_by_event_id, storage_root_id, relative_path, checksum, 'derived',
       session_id, subject_id, artifact_id
FROM lab.artifact WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7';
SELECT pg_temp.assert(
    (SELECT role FROM lab.artifact_active
      WHERE relative_path = 'G1/s1/raw.dat') = 'derived',
    'metadata-only artifact correction is active');

-- What is written to a version a correction replaced would never be read: a
-- tag (added or removed, through fn_tag or a raw INSERT) and an input edge
-- are refused there, and taken by the version in force. f2 is still in force
-- although an input of its event is not.
CREATE FUNCTION pg_temp.expect_replaced(p_sql text, p_begins text, p_hint text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE v_state text := 'no error'; v_msg text; v_hint text;
BEGIN
    BEGIN
        EXECUTE p_sql;
    EXCEPTION WHEN OTHERS THEN
        GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE, v_msg = MESSAGE_TEXT, v_hint = PG_EXCEPTION_HINT;
    END;
    IF v_state <> '23514' OR NOT starts_with(v_msg, p_begins) OR v_hint <> p_hint THEN
        RAISE EXCEPTION 'ASSERTION FAILED: % gave % "%" (hint "%")', p_sql, v_state, v_msg, v_hint;
    END IF;
END;
$$;
SELECT pg_temp.expect_replaced(v.stmt,
    'event 00000000-0000-0000-0000-0000000000e1 was corrected by 00000000-0000-0000-0000-0000000000e7: '
    || v.what || ' on the version it replaced',
    'Change the tags of the current version (lab.fn_event_current).')
FROM (VALUES
    ($q$SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e1', 'Topic:New')$q$,
     'tag topic:new cannot be changed'),
    ($q$SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e1', 'qc:maybe', 'remove')$q$,
     'tag qc:maybe cannot be changed'),
    ($q$INSERT INTO lab.tag_assignment (entity_kind, event_id, tag, op)
        VALUES ('event', '00000000-0000-0000-0000-0000000000e1', 'qc:fail', 'add')$q$,
     'tag qc:fail cannot be changed')) v(stmt, what);
SELECT pg_temp.expect_replaced(
    format($q$SELECT lab.fn_tag('artifact', '00000000-0000-0000-0000-0000000000f1', 'qc:fail', %L)$q$, op),
    'artifact 00000000-0000-0000-0000-0000000000f1 was corrected by 00000000-0000-0000-0000-0000000000f7: '
    'tag qc:fail cannot be changed on the version it replaced',
    'Change the tags of the current version (lab.fn_artifact_current).')
FROM (VALUES ('add'), ('remove')) v(op);
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.tag WHERE tag = 'topic:new'),
    'a refused tag is not registered on the way');
SAVEPOINT late_edge;
INSERT INTO lab.event (event_id, event_type, occurred_at, supersedes)
VALUES ('00000000-0000-0000-0000-0000000000e3', 'analysis', '2026-09-02 10:00-04',
        '00000000-0000-0000-0000-0000000000e2');
INSERT INTO lab.analysis_event (event_id) VALUES ('00000000-0000-0000-0000-0000000000e3');
SELECT pg_temp.expect_replaced(
    $q$INSERT INTO lab.event_input (event_id, artifact_id, role)
       VALUES ('00000000-0000-0000-0000-0000000000e2', '00000000-0000-0000-0000-0000000000f7', 'raw')$q$,
    'event 00000000-0000-0000-0000-0000000000e2 was corrected by 00000000-0000-0000-0000-0000000000e3: '
    'an input cannot be added to the version it replaced',
    'Add it to the current version (lab.fn_event_current).');
INSERT INTO lab.event_input (event_id, artifact_id, role)
SELECT '00000000-0000-0000-0000-0000000000e3', artifact_id, role FROM lab.event_input
WHERE event_id = '00000000-0000-0000-0000-0000000000e2';
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.event_input WHERE event_id = '00000000-0000-0000-0000-0000000000e3') = 1,
    'a correction copies its predecessor''s edges onto itself');
-- A retracted row has no successor, so it still takes a tag; one that
-- superseded it is the version in force.
SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000000e3', 'test');
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e3', 'topic:spikes');
INSERT INTO lab.event (event_id, event_type, occurred_at, supersedes)
VALUES ('00000000-0000-0000-0000-0000000000e4', 'analysis', '2026-09-02 10:00-04',
        '00000000-0000-0000-0000-0000000000e3');
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e4', 'topic:spikes');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000e3', 'topic:spikes', 'remove')$q$,
    'was corrected by 00000000-0000-0000-0000-0000000000e4');
ROLLBACK TO SAVEPOINT late_edge;

-- ---------------------------------------------------------------------------
-- Edits to mutable tables are recorded (finding 8)
-- ---------------------------------------------------------------------------
UPDATE lab.subject SET sex = 'F', notes = 'sexed at weaning' WHERE subject_id = 'G1';
UPDATE lab.subject SET sex = 'F' WHERE subject_id = 'G1';      -- no-op: not logged
INSERT INTO lab.project_member (project_id, person_id)
VALUES ('00000000-0000-0000-0000-0000000000b1', '00000000-0000-0000-0000-0000000000a1');
DELETE FROM lab.project_member;

SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.row_history WHERE table_name = 'subject') = 1,
    'one subject history row (no-op update not logged)');
SELECT pg_temp.assert(
    (SELECT old_row ->> 'sex' || '>' || (new_row ->> 'sex') || '|' || (row_key ->> 'subject_id')
       || '|' || changed_by
     FROM lab.row_history WHERE table_name = 'subject') = 'U>F|G1|' || session_user,
    'subject history row holds old and new values, key and login');
SELECT pg_temp.assert(
    (SELECT row_key FROM lab.row_history WHERE table_name = 'project_member' AND operation = 'DELETE')
    = jsonb_build_object('project_id', '00000000-0000-0000-0000-0000000000b1',
                         'person_id',  '00000000-0000-0000-0000-0000000000a1'),
    'project_member delete recorded with its composite key');

-- A project is described in place (protocol identifiers and notes among its
-- columns), and the edit is recorded like any other.
UPDATE lab.project SET protocol_ids = 'R-JAN-25-03, IBC-1187', notes = 'renewal due in January'
 WHERE project_id = '00000000-0000-0000-0000-0000000000b1';
SELECT pg_temp.assert(
    (SELECT (old_row ->> 'protocol_ids') IS NULL
            AND new_row ->> 'protocol_ids' = 'R-JAN-25-03, IBC-1187'
            AND new_row ->> 'notes' = 'renewal due in January'
       FROM lab.row_history WHERE table_name = 'project'),
    'a project''s protocol identifiers and notes are edited in place and recorded');

-- ---------------------------------------------------------------------------
-- Every date and time a client gives is finite and from 1990 up to 2200
-- ---------------------------------------------------------------------------
-- One statement per column (%L is the value), tried with the first and the
-- last value accepted, with the nearest refused on each side, and with both
-- infinities. Where another rule of the table is met first, the row names the
-- message (or_msg), and a value that rule refuses is not required to pass
-- (no_hi). The second assertion holds a column added later to the same rule.
SAVEPOINT time_range;
INSERT INTO lab.scan_directory (scan_directory_id, storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, mode)
OVERRIDING SYSTEM VALUE
VALUES (990, (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), 'time-range', 'epsych',
        'UTC', 60, 'off');
INSERT INTO lab.protocol (code) VALUES ('TR-P');
SELECT lab.fn_publish_form('time range', '{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "time range"}]}]}');
INSERT INTO lab.artifact_verification (artifact_id, status, verified_at)
VALUES ('00000000-0000-0000-0000-0000000000f2', 'ok', '1990-01-01 00:00Z');
CREATE TEMP TABLE time_range (tbl text, col text, stmt text, or_msg text, no_hi boolean DEFAULT false);
INSERT INTO time_range (tbl, col, stmt) VALUES
    ('person', 'created_at', $q$INSERT INTO lab.person (full_name, created_at) VALUES ('TR', %L)$q$),
    ('project', 'started_on', $q$INSERT INTO lab.project (name, started_on) VALUES ('TR', %L)$q$),
    ('project', 'created_at', $q$INSERT INTO lab.project (name, created_at) VALUES ('TR', %L)$q$),
    ('project_member', 'added_at', $q$INSERT INTO lab.project_member (project_id, person_id, added_at)
        VALUES ('00000000-0000-0000-0000-0000000000b1', '00000000-0000-0000-0000-0000000000a1', %L)$q$),
    ('project_artifact', 'created_at', $q$INSERT INTO lab.project_artifact (project_id, title, kind, uri, created_at)
        VALUES ('00000000-0000-0000-0000-0000000000b1', 'TR', 'url', 'https://example.org', %L)$q$),
    ('subject', 'date_of_birth', $q$UPDATE lab.subject SET date_of_birth = %L WHERE subject_id = 'G2'$q$),
    ('subject', 'created_at', $q$INSERT INTO lab.subject (subject_id, project_id, created_at)
        VALUES ('TR', '00000000-0000-0000-0000-0000000000b1', %L)$q$),
    ('session', 'started_at', $q$UPDATE lab.session SET started_at = %L WHERE subject_id = 'G2'$q$),
    ('session', 'ended_at', $q$UPDATE lab.session SET ended_at = %L WHERE subject_id = 'G2'$q$),
    ('session', 'created_at', $q$UPDATE lab.session SET created_at = %L WHERE subject_id = 'G2'$q$),
    ('breeder_pair', 'arrived_on', $q$INSERT INTO lab.breeder_pair (pair_code, arrived_on) VALUES ('TR', %L)$q$),
    ('breeder_pair', 'retired_on', $q$INSERT INTO lab.breeder_pair (pair_code, retired_on) VALUES ('TR', %L)$q$),
    ('breeder_pair', 'created_at', $q$INSERT INTO lab.breeder_pair (pair_code, created_at) VALUES ('TR', %L)$q$),
    ('litter', 'born_on', $q$INSERT INTO lab.litter (litter_id, born_on) VALUES ('TR', %L)$q$),
    ('litter', 'scheduled_wean_on', $q$INSERT INTO lab.litter (litter_id, scheduled_wean_on) VALUES ('TR', %L)$q$),
    ('litter', 'created_at', $q$INSERT INTO lab.litter (litter_id, created_at) VALUES ('TR', %L)$q$),
    ('protocol', 'approved_on', $q$INSERT INTO lab.protocol (code, approved_on) VALUES ('TR', %L)$q$),
    ('protocol', 'expires_on', $q$INSERT INTO lab.protocol (code, expires_on) VALUES ('TR', %L)$q$),
    ('protocol', 'created_at', $q$INSERT INTO lab.protocol (code, created_at) VALUES ('TR', %L)$q$),
    ('protocol_species_limit', 'created_at', $q$INSERT INTO lab.protocol_species_limit
        (protocol_code, species_code, approved_n, created_at) VALUES ('TR-P', 'meriones_unguiculatus', 1, %L)$q$),
    ('protocol_assignment', 'assigned_on', $q$SELECT lab.fn_assign_protocol('G2', 'TR-P', %L)$q$),
    ('event', 'occurred_at', $q$INSERT INTO lab.event (event_type, subject_id, occurred_at) VALUES ('birth', 'G2', %L)$q$),
    ('event', 'recorded_at', $q$INSERT INTO lab.event (event_type, subject_id, occurred_at, recorded_at)
        VALUES ('birth', 'G2', now(), %L)$q$),
    ('analysis_event', 'started_at', $q$WITH e AS (INSERT INTO lab.event (event_type, occurred_at)
        VALUES ('analysis', now()) RETURNING event_id)
        INSERT INTO lab.analysis_event (event_id, started_at) SELECT event_id, %L FROM e$q$),
    ('analysis_event', 'finished_at', $q$WITH e AS (INSERT INTO lab.event (event_type, occurred_at)
        VALUES ('analysis', now()) RETURNING event_id)
        INSERT INTO lab.analysis_event (event_id, finished_at) SELECT event_id, %L FROM e$q$),
    ('artifact', 'created_at', $q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path,
        checksum, created_at) SELECT produced_by_event_id, storage_root_id, 'tr/a', checksum, %L FROM lab.artifact
        WHERE artifact_id = '00000000-0000-0000-0000-0000000000f2'$q$),
    ('retraction', 'retracted_at', $q$INSERT INTO lab.retraction (entity_kind, event_id, reason, retracted_at)
        VALUES ('event', '00000000-0000-0000-0000-0000000000e2', 'TR', %L)$q$),
    ('artifact_disposition', 'occurred_at', $q$INSERT INTO lab.artifact_disposition (artifact_id, disposition,
        occurred_at) VALUES ('00000000-0000-0000-0000-0000000000f2', 'deleted', %L)$q$),
    ('artifact_disposition', 'recorded_at', $q$INSERT INTO lab.artifact_disposition (artifact_id, disposition,
        occurred_at, recorded_at) VALUES ('00000000-0000-0000-0000-0000000000f2', 'deleted', now(), %L)$q$),
    ('artifact_copy', 'recorded_at', $q$WITH a AS (INSERT INTO lab.artifact (produced_by_event_id, storage_root_id,
        relative_path, checksum) SELECT produced_by_event_id, storage_root_id, 'tr/a', checksum FROM lab.artifact
        WHERE artifact_id = '00000000-0000-0000-0000-0000000000f2' RETURNING artifact_id)
        INSERT INTO lab.artifact_copy (source_artifact_id, artifact_id, recorded_at)
        SELECT '00000000-0000-0000-0000-0000000000f2', artifact_id, %L FROM a$q$),
    ('virus', 'created_at', $q$INSERT INTO lab.virus (name, created_at) VALUES ('TR virus', %L)$q$),
    ('rig', 'created_at', $q$INSERT INTO lab.rig (name, created_at) VALUES ('TR rig', %L)$q$),
    ('tag_namespace', 'created_at', $q$UPDATE lab.tag_namespace SET created_at = %L WHERE namespace = 'topic'$q$),
    ('tag', 'retired_at', $q$UPDATE lab.tag SET retired_at = %L WHERE tag = 'stage:raw'$q$),
    ('tag', 'created_at', $q$UPDATE lab.tag SET created_at = %L WHERE tag = 'stage:raw'$q$),
    ('tag_assignment', 'applied_at', $q$INSERT INTO lab.tag_assignment (entity_kind, subject_id, tag, op, applied_at)
        VALUES ('subject', 'G2', 'topic:spikes', 'add', %L)$q$),
    ('variable', 'retired_at', $q$UPDATE lab.variable SET retired_at = %L WHERE name = 'time range'$q$),
    ('variable', 'created_at', $q$UPDATE lab.variable SET created_at = %L WHERE name = 'time range'$q$),
    ('variable_value', 'set_at', $q$INSERT INTO lab.variable_value (entity_kind, event_id, variable, value_text, set_at)
        VALUES ('event', '00000000-0000-0000-0000-0000000000e2', 'time range', 'x', %L)$q$),
    ('form', 'retired_at', $q$UPDATE lab.form SET retired_at = %L WHERE name = 'time range'$q$),
    ('form', 'created_at', $q$UPDATE lab.form SET created_at = %L WHERE name = 'time range'$q$),
    ('form_version', 'created_at', $q$INSERT INTO lab.form_version (form_name, version, definition, created_at)
        SELECT form_name, 2, definition, %L FROM lab.form_version WHERE form_name = 'time range'$q$),
    ('subject_form', 'retired_at', $q$INSERT INTO lab.subject_form (subject_id, project_id, form_name, form_version,
        retired_at) VALUES ('G2', '00000000-0000-0000-0000-0000000000b1', 'time range', 1, %L)$q$),
    ('subject_form', 'created_at', $q$INSERT INTO lab.subject_form (subject_id, project_id, form_name, form_version,
        created_at) VALUES ('G2', '00000000-0000-0000-0000-0000000000b1', 'time range', 1, %L)$q$),
    ('scan_directory', 'created_at', $q$INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout,
        time_zone, scan_interval_min, mode, created_at) SELECT storage_root_id, 'time-range-2', layout, time_zone, 60,
        'off', %L FROM lab.scan_directory WHERE scan_directory_id = 990$q$);
INSERT INTO time_range VALUES
    ('artifact_verification', 'verified_at', $q$INSERT INTO lab.artifact_verification (artifact_id, status,
        verified_at) VALUES ('00000000-0000-0000-0000-0000000000f2', 'missing', %L)$q$, 'is in the future', true),
    ('artifact_verification_repeat', 'last_verified_at', $q$INSERT INTO lab.artifact_verification_repeat
        (verification_id, n_repeats, last_verified_at) SELECT verification_id, 1, %L FROM lab.artifact_verification
        WHERE artifact_id = '00000000-0000-0000-0000-0000000000f2'$q$, 'is in the future|is earlier than the check', true),
    ('scan_run', 'due_at', $q$INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at)
        VALUES (990, 'run', 'report', %L)$q$, 'scan_run_due_ck', true);
DO $do$
DECLARE
    r     record;
    v     text;
BEGIN
    FOR r IN SELECT t.*, c.data_type = 'date' AS is_date
             FROM time_range t JOIN information_schema.columns c
               ON c.table_schema = 'lab' AND c.table_name = t.tbl AND c.column_name = t.col LOOP
        FOREACH v IN ARRAY CASE WHEN r.is_date
            THEN ARRAY['1989-12-31', '2200-01-01', 'infinity', '-infinity', '0026-11-14']
            ELSE ARRAY['1989-12-31 23:59:59.999999Z', '2200-01-01 00:00Z', 'infinity', '-infinity',
                       '0026-11-14 09:30Z'] END LOOP
            PERFORM pg_temp.expect_error(format(r.stmt, v),
                                         concat_ws('|', r.tbl || '_time_range_ck', r.or_msg));
        END LOOP;
        FOREACH v IN ARRAY CASE WHEN r.is_date THEN ARRAY['1990-01-01', '2199-12-31']
            ELSE ARRAY['1990-01-01 00:00Z', '2199-12-31 23:59:59.999999Z'] END LOOP
            CONTINUE WHEN r.no_hi AND v LIKE '2199%';
            BEGIN
                EXECUTE format(r.stmt, v);
                RAISE EXCEPTION USING ERRCODE = 'ZZ001';      -- accepted: undo it
            EXCEPTION
                WHEN SQLSTATE 'ZZ001' THEN NULL;
                WHEN OTHERS THEN
                    RAISE EXCEPTION 'ASSERTION FAILED: %.% refuses %: %', r.tbl, r.col, v, SQLERRM;
            END;
        END LOOP;
    END LOOP;
END
$do$;
SELECT pg_temp.assert(x.missing IS NULL,
    'a date or time column is neither held to the range and tried above, nor one only the '
    'database sets: ' || x.missing)
FROM (SELECT string_agg(c.table_name || '.' || c.column_name, ', ') AS missing
      FROM information_schema.columns c
      JOIN information_schema.tables t USING (table_schema, table_name)
      WHERE c.table_schema = 'lab' AND t.table_type = 'BASE TABLE'
        AND (c.data_type = 'date' OR c.data_type LIKE 'timestamp%')
        AND NOT EXISTS (SELECT 1 FROM time_range r WHERE r.tbl = c.table_name AND r.col = c.column_name)
        AND (c.table_name, c.column_name) NOT IN (
            ('schema_version', 'applied_at'), ('project_badge', 'assigned_at'),
            ('project_lock', 'set_at'),
            ('protocol_assignment', 'assigned_at'), ('protocol_assignment_withdrawal', 'withdrawn_at'),
            ('event_input', 'recorded_at'), ('scan_directory', 'mode_changed_at'),
            ('scan_run', 'started_at'), ('scan_run_result', 'finished_at'),
            ('maintenance_log', 'performed_at'), ('row_history', 'changed_at'))) x;
-- The bounds are instants: they do not move with the session's time zone.
SET LOCAL TIME ZONE 'Pacific/Kiritimati';
SELECT pg_temp.assert(
    lab.fn_time_in_range('1990-01-01 00:00Z') AND NOT lab.fn_time_in_range('1989-12-31 23:59:59Z')
    AND lab.fn_time_in_range('2199-12-31 23:59:59Z') AND NOT lab.fn_time_in_range('2200-01-01 00:00Z')
    AND lab.fn_time_in_range(NULL) IS NULL AND lab.fn_date_in_range(NULL) IS NULL,
    'the range of times is in UTC whatever the session''s zone');
ROLLBACK TO SAVEPOINT time_range;

-- ---------------------------------------------------------------------------
-- fn_rename_subject still works end to end, and is recorded
-- ---------------------------------------------------------------------------
SELECT lab.fn_rename_subject('G1', 'G1-renamed');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.event WHERE subject_id = 'G1')
    AND NOT EXISTS (SELECT 1 FROM lab.artifact WHERE subject_id = 'G1')
    AND NOT EXISTS (SELECT 1 FROM lab.session WHERE subject_id = 'G1')
    AND (SELECT count(*) FROM lab.event WHERE subject_id = 'G1-renamed') = 2
    AND (SELECT count(*) FROM lab.artifact WHERE subject_id = 'G1-renamed') = 3,
    'rename cascades to session, event and artifact');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.tag_assignment WHERE subject_id = 'G1')
    AND (SELECT count(*) FROM lab.tag_assignment WHERE subject_id = 'G1-renamed') = 2
    AND (SELECT tags FROM lab.entity_tags
          WHERE entity_kind = 'subject' AND entity_id = 'G1-renamed')
        = ARRAY['cohort:a', 'tst_open:x'],
    'rename cascades into tag_assignment, and the tags follow the subject');
SELECT pg_temp.assert(
    current_setting('lab.maintenance', true) = ''
    AND current_setting('lab.rename_from', true) = ''
    AND current_setting('lab.rename_to', true) = '',
    'rename flags are cleared afterwards');
SELECT pg_temp.assert(
    (SELECT details FROM lab.maintenance_log WHERE operation = 'subject_rename')
    = '{"from": "G1", "to": "G1-renamed"}'::jsonb,
    'rename recorded in maintenance_log');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.row_history
      WHERE table_name IN ('subject', 'session')
        AND new_row ->> 'subject_id' = 'G1-renamed') = 2,
    'rename recorded in row_history for subject and session');

-- ---------------------------------------------------------------------------
-- A subject id or project name is a CSV cell: the spreadsheet-formula rule
-- ---------------------------------------------------------------------------
-- The forms' CSV files carry both as stored, so a new or changed one that
-- lab.fn_formula_problem faults is refused with its reason, a rename too; a
-- plain number is not a formula.
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.subject (subject_id, project_id)
       VALUES ('=1+1', '00000000-0000-0000-0000-0000000000b1')$q$,
    'subject id =1\+1 starts with "=", which a spreadsheet opening the CSV would run as a formula');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.subject (subject_id, project_id)
       VALUES ('@cmd', '00000000-0000-0000-0000-0000000000b1')$q$,
    'starts with "@"');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.subject (subject_id, project_id)
       VALUES (E'\tG9', '00000000-0000-0000-0000-0000000000b1')$q$,
    'starts with a tab');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.subject (subject_id, project_id)
       VALUES ('-G9', '00000000-0000-0000-0000-0000000000b1')$q$,
    'starts with "-" and is not a plain number');
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('G2', '+G2')$q$,
    'subject id \+G2 starts with "\+" and is not a plain number');
SELECT pg_temp.expect_error($q$INSERT INTO lab.project (name) VALUES ('=cmd|''/c calc''!A1')$q$,
    'project name =cmd');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.project SET name = '-2+3' WHERE project_id = '00000000-0000-0000-0000-0000000000b1'$q$,
    'project name -2\+3 starts with "-"');
SAVEPOINT formula_names;
INSERT INTO lab.subject (subject_id, project_id)
VALUES ('-12', '00000000-0000-0000-0000-0000000000b1'), ('G=1', '00000000-0000-0000-0000-0000000000b1');
INSERT INTO lab.project (name) VALUES ('-3'), ('p @ lab');
UPDATE lab.project SET description = 'a name already stored is not judged again'
WHERE project_id = '00000000-0000-0000-0000-0000000000b1';
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.subject WHERE subject_id IN ('-12', 'G=1')) = 2
    AND (SELECT count(*) FROM lab.project WHERE name IN ('-3', 'p @ lab')) = 2,
    'a plain number, and "=" or "@" after the first character, are accepted as names');
ROLLBACK TO SAVEPOINT formula_names;

-- ---------------------------------------------------------------------------
-- Two subject ids, project names or storage-root names that look the same
-- ---------------------------------------------------------------------------
-- A subject id: printable ASCII, no space at either end, one id whatever the
-- case of A-Z.
SELECT pg_temp.expect_error(format(
    'INSERT INTO lab.subject (subject_id, project_id) VALUES (%L, %L)', v.id,
    '00000000-0000-0000-0000-0000000000b1'), v.pattern)
FROM (VALUES ('', 'subject_subject_id_check'), (' G2', 'subject_subject_id_check'),
             ('G2 ', 'subject_subject_id_check'), (E'G2\n', 'subject_subject_id_check'),
             (E'G2\t', 'subject_subject_id_check'), (E'G2\r', 'subject_subject_id_check'),
             (E'G2\u00a0', 'subject_subject_id_check'), (E'G\u200b2', 'subject_subject_id_check'),
             (E'G\u00e92', 'subject_subject_id_check'), (E'G2\x7f', 'subject_subject_id_check'),
             ('g2', 'uq_subject_id_key'), ('g1-RENAMED', 'uq_subject_id_key'),
             ('G02', 'uq_subject_id_key'), ('g0002', 'uq_subject_id_key')) v(id, pattern);
-- A rename is held to the same, with a reason of its own; it may change
-- nothing but the case, and the subject's rows, input edges among them, follow.
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('G2', 'g1-Renamed')$q$,
    'subject G1-renamed already exists, and g1-Renamed differs from it only in upper and lower case '
    'or leading zeros; merging two subjects is not a rename');
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('G2', 'G1-renamed')$q$,
    'subject G1-renamed already exists; merging two subjects is not a rename');
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('G2', E'G3\n')$q$,
    'new subject id "G3\\n" has a character outside printable ASCII');
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('G2', 'G3 ')$q$, 'leading/trailing whitespace');
SAVEPOINT rename_case;
SELECT lab.fn_set_variable('subject', 'G1-renamed', 'rename case', 1);
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('00000000-0000-0000-0000-00000000ca5e', 'behavior', 'G1-renamed', now());
INSERT INTO lab.event_input (event_id, artifact_id)
VALUES ('00000000-0000-0000-0000-00000000ca5e', '00000000-0000-0000-0000-0000000000f2');
SELECT lab.fn_rename_subject('G1-renamed', 'G1-RENAMED');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.event WHERE subject_id = 'G1-RENAMED') = 3
    AND (SELECT count(*) FROM lab.artifact WHERE subject_id = 'G1-RENAMED') = 3
    AND (SELECT count(*) FROM lab.tag_assignment WHERE subject_id = 'G1-RENAMED') = 2
    AND (SELECT count(*) FROM lab.variable_value WHERE subject_id = 'G1-RENAMED') = 1
    AND (SELECT count(*) FROM lab.event_input) = 2
    AND NOT EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = 'G1-renamed'),
    'a rename may change only the case of an id');
ROLLBACK TO SAVEPOINT rename_case;

-- A run of digits is compared as its number: leading zeros make no second
-- animal, wherever in the id they are; other digits do.
SELECT pg_temp.assert(lab.fn_subject_id_key(v.id) = v.key, format('fn_subject_id_key(%s)', v.id))
FROM (VALUES ('SUBJ-ID-597', 'subj-id-597'), ('SUBJ-ID-0597', 'subj-id-597'), ('BF-01', 'bf-1'),
             ('A1B2', 'a1b2'), ('A12B', 'a12b'), ('A01B002', 'a1b2'), ('000', '0'), ('0', '0'),
             ('X-00', 'x-0'), ('007', '7'), ('100', '100'), ('A10', 'a10'), ('R-1.05', 'r-1.5'),
             ('0A0', '0a0')) v(id, key);
SAVEPOINT zeros;
INSERT INTO lab.subject (subject_id, project_id)
SELECT v.id, '00000000-0000-0000-0000-0000000000b1'
FROM (VALUES ('SUBJ-ID-597'), ('BF-01'), ('SUBJ-ID-10'), ('SUBJ-ID-100'), ('A1B2'), ('A12B'),
             ('SUBJ-ID-000')) v(id);
SELECT pg_temp.expect_error(format(
    'INSERT INTO lab.subject (subject_id, project_id) VALUES (%L, %L)', v.id,
    '00000000-0000-0000-0000-0000000000b1'), 'uq_subject_id_key')
FROM (VALUES ('SUBJ-ID-0597'), ('subj-id-00597'), ('BF-1'), ('bf-001'), ('SUBJ-ID-0'), ('A01B02')) v(id);
SELECT pg_temp.assert(
    (SELECT string_agg(convert_from(convert_to(subject_id, 'UTF8'), 'UTF8'), ' ' ORDER BY subject_id COLLATE "C")
     FROM lab.subject WHERE subject_id IN ('SUBJ-ID-597', 'BF-01', 'SUBJ-ID-000', 'SUBJ-ID-10', 'SUBJ-ID-100', 'A1B2', 'A12B'))
    = 'A12B A1B2 BF-01 SUBJ-ID-000 SUBJ-ID-10 SUBJ-ID-100 SUBJ-ID-597'
    AND NOT EXISTS (SELECT 1 FROM lab.subject WHERE subject_id IN ('SUBJ-ID-0597', 'BF-1', 'subj-id-597')),
    'an id is stored and found as it was written, never padded, stripped or folded');
SELECT pg_temp.expect_error($q$SELECT lab.fn_rename_subject('SUBJ-ID-10', 'SUBJ-ID-0597')$q$,
    'subject SUBJ-ID-597 already exists, and SUBJ-ID-0597 differs from it only in upper and lower case or leading zeros');
SELECT lab.fn_rename_subject('SUBJ-ID-597', 'SUBJ-ID-0597');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = 'SUBJ-ID-0597')
    AND NOT EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = 'SUBJ-ID-597'),
    'a rename may write an id''s own number with leading zeros');
SELECT lab.fn_rename_subject('SUBJ-ID-0597', 'SUBJ-ID-597');
ROLLBACK TO SAVEPOINT zeros;

-- The next pup ids: after the highest number, never in a gap, at least four
-- digits. (No SUBJ-ID- subject exists at this point.)
SELECT pg_temp.assert(
    (SELECT string_agg(ordinal || ' ' || subject_id, ',' ORDER BY ordinal) FROM lab.fn_next_pup_ids(2))
    = '1 SUBJ-ID-0001,2 SUBJ-ID-0002', 'the first pup ids of an empty database');
SAVEPOINT pup_ids;
INSERT INTO lab.subject (subject_id, project_id)
SELECT v.id, '00000000-0000-0000-0000-0000000000b1'
FROM (VALUES ('SUBJ-ID-597'), ('SUBJ-ID-0012'), ('SUBJ-ID-9001x'), ('XSUBJ-ID-9002'), ('SUBJ-ID-'),
             ('SUBJ-ID-9-9')) v(id);
SELECT pg_temp.assert(
    (SELECT string_agg(subject_id, ',' ORDER BY ordinal) FROM lab.fn_next_pup_ids(3))
    = 'SUBJ-ID-0598,SUBJ-ID-0599,SUBJ-ID-0600', 'an id of three digits counts, and one of another form does not');
INSERT INTO lab.subject (subject_id, project_id)
VALUES ('subj-id-0998', '00000000-0000-0000-0000-0000000000b1');
SELECT pg_temp.assert(
    (SELECT string_agg(subject_id, ',' ORDER BY ordinal) FROM lab.fn_next_pup_ids(2))
    = 'SUBJ-ID-0999,SUBJ-ID-1000', 'an id in lower case takes its number too');
INSERT INTO lab.subject (subject_id, project_id)
VALUES ('SUBJ-ID-9999', '00000000-0000-0000-0000-0000000000b1');
SELECT pg_temp.assert(
    (SELECT string_agg(subject_id, ',' ORDER BY ordinal) FROM lab.fn_next_pup_ids(2))
    = 'SUBJ-ID-10000,SUBJ-ID-10001', 'the ids go on past four digits');
INSERT INTO lab.subject (subject_id, project_id)
VALUES ('SUBJ-ID-099999999999999999999999', '00000000-0000-0000-0000-0000000000b1');
SELECT pg_temp.assert(
    (SELECT subject_id FROM lab.fn_next_pup_ids(1)) = 'SUBJ-ID-100000000000000000000000'
    AND (SELECT count(*) = 1000 AND count(DISTINCT subject_id) = 1000 FROM lab.fn_next_pup_ids(1000)),
    'the numbers are compared as numbers of any length');
SELECT pg_temp.expect_error(format('SELECT * FROM lab.fn_next_pup_ids(%s)', v.n),
    '^the number of pup ids asked for must be from 1 to 1000 \(got ' || v.n || '\)$')
FROM (VALUES ('0'), ('-1'), ('1001'), ('NULL')) v(n);
SELECT pg_temp.assert(
    (SELECT p.provolatile = 's' AND NOT p.prosecdef FROM pg_proc p
     WHERE p.oid = 'lab.fn_next_pup_ids(integer)'::regprocedure)
    AND (SELECT p.provolatile = 'i' AND NOT p.prosecdef FROM pg_proc p
         WHERE p.oid = 'lab.fn_subject_id_key(text)'::regprocedure),
    'the pup ids are read only (STABLE), and the comparison of ids is IMMUTABLE');
ROLLBACK TO SAVEPOINT pup_ids;

-- A person's, a project's or a storage root's name: not empty, no control
-- character, no white space of any kind at either end; a root's is also one
-- name whatever the case of A-Z. Characters outside ASCII are a name's.
SELECT pg_temp.expect_error(format('INSERT INTO lab.%s (%s) VALUES (%L)', t.tbl, t.col, v.name),
                            t.tbl || '_name_ck')
FROM (VALUES ('person', 'full_name'), ('project', 'name'), ('storage_root', 'name')) t(tbl, col),
     (VALUES (''), (' '), ('P1 '), (' P1'), (E'P1\t'), (E'P1\n'), (E'P\t1'), (E'P1\x7f'), (E'P1\u0085'),
             (E'P1\u00a0'), (E'\u00a0P1'), (E'P1\u2009'), (E'P1\u200b'), (E'P1\u202f'), (E'P1\u3000'),
             (E'\ufeffP1')) v(name);
SELECT pg_temp.expect_error($q$UPDATE lab.project SET name = 'test-project '
    WHERE project_id = '00000000-0000-0000-0000-0000000000b1'$q$, 'project_name_ck');
SELECT pg_temp.expect_error($q$INSERT INTO lab.storage_root (name) VALUES ('NAS-Test')$q$,
    'uq_storage_root_name_nocase');
SAVEPOINT names;
INSERT INTO lab.project (name) VALUES ('Test-Project'), (E'H\u00f6rbahn  2 (\u03b3)');
INSERT INTO lab.person (full_name) VALUES (E'Zo\u00eb  van der Berg');
SELECT pg_temp.expect_error($q$UPDATE lab.person SET full_name = full_name || ' '$q$, 'person_name_ck');
INSERT INTO lab.storage_root (name) VALUES (E'nas \u00e9t\u00e9 2');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.project WHERE name IN ('Test-Project', E'H\u00f6rbahn  2 (\u03b3)')) = 2
    AND EXISTS (SELECT 1 FROM lab.person WHERE full_name = E'Zo\u00eb  van der Berg')
    AND EXISTS (SELECT 1 FROM lab.storage_root WHERE name = E'nas \u00e9t\u00e9 2'),
    'a name with spaces inside it or letters outside ASCII is stored as given');
ROLLBACK TO SAVEPOINT names;

-- ---------------------------------------------------------------------------
-- Append-only tables reject UPDATE, DELETE and TRUNCATE (findings 5, 6)
-- ---------------------------------------------------------------------------
-- Placed after the fixtures above so every table listed holds rows: a
-- row-level trigger cannot fire on an empty table.
INSERT INTO lab.artifact_verification (artifact_id, status, observed_checksum)
VALUES ('00000000-0000-0000-0000-0000000000f1', 'mismatch', repeat('cd', 32));
INSERT INTO lab.maintenance_log (operation) VALUES ('test');
-- One row in each scan log (a directory that is 'off', one run of it with its
-- result, one file in the scan memory).
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, mode)
VALUES ((SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
        'append-only-fixture', 'epsych', 'UTC', 60, 'off');
INSERT INTO lab.scan_run (scan_directory_id, command, mode)
SELECT scan_directory_id, 'run', 'report' FROM lab.scan_directory;
INSERT INTO lab.scan_run_result (scan_run_id, outcome) SELECT scan_run_id, 'ok' FROM lab.scan_run;
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns, status)
SELECT r.scan_run_id, d.storage_root_id, 'append-only-fixture/a.mat', 1, 1, 'pending'
FROM lab.scan_run r JOIN lab.scan_directory d USING (scan_directory_id);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'event','recording_event','artifact','event_input',
        'artifact_verification','maintenance_log','row_history','schema_version',
        'tag_assignment','scan_run','scan_run_result','scan_file'
    ] LOOP
        PERFORM pg_temp.expect_error(format('DELETE FROM lab.%I', t), 'not allowed');
        PERFORM pg_temp.expect_error(format('TRUNCATE lab.%I CASCADE', t), 'not allowed');
    END LOOP;
    -- UPDATE needs a column that exists; any row-touching UPDATE will do.
    PERFORM pg_temp.expect_error('UPDATE lab.event SET notes = ''x''', 'not allowed');
    PERFORM pg_temp.expect_error('UPDATE lab.recording_event SET n_channels = 1', 'not allowed');
    PERFORM pg_temp.expect_error('UPDATE lab.artifact SET format = ''x''', 'not allowed');
    PERFORM pg_temp.expect_error('UPDATE lab.artifact_verification SET status = ''ok''', 'append-only log');
    PERFORM pg_temp.expect_error('UPDATE lab.maintenance_log SET operation = ''x''', 'append-only log');
    PERFORM pg_temp.expect_error('UPDATE lab.schema_version SET description = ''x''', 'append-only log');
    PERFORM pg_temp.expect_error('UPDATE lab.tag_assignment SET op = ''remove''', 'append-only log');
    PERFORM pg_temp.expect_error('UPDATE lab.scan_run SET host = ''x''', 'append-only log');
    PERFORM pg_temp.expect_error('UPDATE lab.scan_run_result SET outcome = ''failed''', 'append-only log');
    PERFORM pg_temp.expect_error('UPDATE lab.scan_file SET status = ''cleared''', 'append-only log');
    -- The list of directories is not a log, but emptying it would take the
    -- logs that refer to it along.
    PERFORM pg_temp.expect_error('TRUNCATE lab.scan_directory CASCADE', 'not allowed');
END;
$$;

-- ---------------------------------------------------------------------------
-- Integrity report on the fixture data
-- ---------------------------------------------------------------------------
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name IN ('event_missing_detail', 'event_missing_subject',
                                     'artifact_producer_superseded', 'duplicate_active_path',
                                     'tag_not_carried_forward')),
    'no structural integrity errors in the fixture');

-- ===========================================================================
-- Pre-launch schema version 4
-- ===========================================================================
-- Fixture at this point: recording e1 is superseded by e7; its raw file f1 by
-- f7 and then by an active row with role 'derived'; analysis e2 consumed f1
-- and produced f2; f1 carries one 'mismatch' verification; subject G1 has
-- been renamed G1-renamed.

-- ---------------------------------------------------------------------------
-- Correction chains
-- ---------------------------------------------------------------------------
SELECT pg_temp.assert(
    lab.fn_event_current('00000000-0000-0000-0000-0000000000e1') = '00000000-0000-0000-0000-0000000000e7'
    AND lab.fn_event_current('00000000-0000-0000-0000-0000000000e7') = '00000000-0000-0000-0000-0000000000e7'
    AND lab.fn_event_current(NULL) IS NULL,
    'fn_event_current follows the chain to its end');
SELECT pg_temp.assert(
    (SELECT array_agg(v) FROM lab.fn_event_versions('00000000-0000-0000-0000-0000000000e1') v)
    = ARRAY['00000000-0000-0000-0000-0000000000e7', '00000000-0000-0000-0000-0000000000e1']::uuid[],
    'fn_event_versions lists the chain, current version first');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.fn_artifact_versions('00000000-0000-0000-0000-0000000000f7')) = 3
    AND lab.fn_artifact_current('00000000-0000-0000-0000-0000000000f1')
        = (SELECT artifact_id FROM lab.artifact_active WHERE relative_path = 'G1/s1/raw.dat'),
    'fn_artifact_versions / fn_artifact_current cover a three-row chain');
SELECT pg_temp.assert(
    (SELECT superseded_by::text || '|' || is_current FROM lab.event_version
      WHERE event_id = '00000000-0000-0000-0000-0000000000e1')
    = '00000000-0000-0000-0000-0000000000e7|false'
    AND (SELECT superseded_by IS NULL AND is_current FROM lab.event_version
          WHERE event_id = '00000000-0000-0000-0000-0000000000e7')
    AND (SELECT count(*) FROM lab.artifact_version WHERE NOT is_current) = 2,
    'event_version / artifact_version mark superseded rows and name the successor');

-- ---------------------------------------------------------------------------
-- Lineage follows corrections
-- ---------------------------------------------------------------------------
-- e2's edge still names f1, the superseded raw file. As recorded, nothing is
-- derived from the current raw row; following corrections, f2 is.
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.fn_artifact_lineage(
        (SELECT artifact_id FROM lab.artifact_active WHERE relative_path = 'G1/s1/raw.dat'),
        'down', false)) = 1,
    'as recorded, the current raw artifact has no descendants');
SELECT pg_temp.assert(
    (SELECT string_agg(depth || ':' || coalesce(event_id::text, '-') || ':' || artifact_id, ' '
                       ORDER BY depth)
     FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f7', 'down'))
    = '0:-:' || (SELECT artifact_id FROM lab.artifact_active WHERE relative_path = 'G1/s1/raw.dat')
      || ' 1:00000000-0000-0000-0000-0000000000e2:00000000-0000-0000-0000-0000000000f2',
    'following corrections, lineage down from any version reaches f2 and starts at the current row');
SELECT pg_temp.assert(
    (SELECT event_id FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f2', 'up', false)
      WHERE depth = 1) = '00000000-0000-0000-0000-0000000000e1',
    'as recorded, lineage up from f2 ends at superseded e1');
SELECT pg_temp.assert(
    (SELECT event_id::text || '|' || artifact_id FROM lab.fn_artifact_lineage(
        '00000000-0000-0000-0000-0000000000f2', 'up') WHERE depth = 1)
    = '00000000-0000-0000-0000-0000000000e7|'
      || (SELECT artifact_id FROM lab.artifact_active WHERE relative_path = 'G1/s1/raw.dat'),
    'following corrections, lineage up from f2 names current e7 and the current raw row');
-- A chain of versions is short, and the planner is told so: at the default of
-- 1000 rows a call it takes one level of the walk for millions of rows and
-- reads the whole artifact table at each, while trg_artifact_acyclic holds
-- the provenance lock.
SELECT pg_temp.assert(
    (SELECT count(*) FROM pg_proc
      WHERE oid IN ('lab.fn_event_versions(uuid)'::regprocedure,
                    'lab.fn_artifact_versions(uuid)'::regprocedure) AND prorows = 1) = 2,
    'fn_event_versions and fn_artifact_versions are declared ROWS 1');
-- NULL is not a direction, nor a choice of walk: refused, never read as one.
SELECT pg_temp.expect_error(
    $q$SELECT * FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f2', NULL)$q$,
    'direction must be ''up'' or ''down''');
SELECT pg_temp.expect_error(
    $q$SELECT * FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f2', 'down', NULL)$q$,
    'follow_corrections must be true or false');
-- A correction must not close a loop in the resolved graph: e7 (the current
-- version of the recording) cannot consume f2, which derives from it.
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event_input (event_id, artifact_id)
       VALUES ('00000000-0000-0000-0000-0000000000e7', '00000000-0000-0000-0000-0000000000f2')$q$,
    'cyclic');
-- Nor may an artifact correction close one: re-pointing a file at an event
-- that consumes it (e2 consumes the raw file's chain), or at one that
-- consumes only a file derived from it and produces nothing (a new analysis
-- of f2, which was made from the raw file), would make the file its own
-- ancestor.
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path,
                                 checksum, role, supersedes)
       SELECT '00000000-0000-0000-0000-0000000000e2', storage_root_id, relative_path,
              checksum, role, artifact_id
       FROM lab.artifact_active WHERE relative_path = 'G1/s1/raw.dat'$q$,
    'cyclic');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event (event_id, event_type, occurred_at)
       VALUES ('00000000-0000-0000-0000-0000000007e9', 'analysis', '2026-09-03 10:00-04');
       INSERT INTO lab.analysis_event (event_id, status)
       VALUES ('00000000-0000-0000-0000-0000000007e9', 'succeeded');
       INSERT INTO lab.event_input (event_id, artifact_id)
       VALUES ('00000000-0000-0000-0000-0000000007e9', '00000000-0000-0000-0000-0000000000f2');
       INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path,
                                 checksum, role, supersedes)
       SELECT '00000000-0000-0000-0000-0000000007e9', storage_root_id, relative_path,
              checksum, role, artifact_id
       FROM lab.artifact_active WHERE relative_path = 'G1/s1/raw.dat'$q$,
    'cyclic');

-- ---------------------------------------------------------------------------
-- Verification belongs to the file, not to the artifact row
-- ---------------------------------------------------------------------------
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact_verification_latest
      WHERE status = 'mismatch'
        AND verified_artifact_id = '00000000-0000-0000-0000-0000000000f1') = 3,
    'all three rows describing the raw file share its latest verification');
SELECT pg_temp.assert(
    (SELECT subject FROM lab.fn_check_integrity() WHERE check_name = 'artifact_verification_failed')
    = (SELECT artifact_id::text FROM lab.artifact_active WHERE relative_path = 'G1/s1/raw.dat')
    AND NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() i
                    JOIN lab.artifact_active a ON a.artifact_id::text = i.subject
                    WHERE i.check_name = 'artifact_never_verified'
                      AND a.relative_path = 'G1/s1/raw.dat'),
    'a failed check survives the correction: reported on the active row, not as never verified');
INSERT INTO lab.artifact_verification (artifact_id, status, verified_at)
VALUES ('00000000-0000-0000-0000-0000000000f7', 'ok', now() + interval '1 second');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'artifact_verification_failed'),
    'a later ok check of the same file, on any of its rows, clears the failure');
-- The latest check is the one made last, so a check may not be dated ahead
-- of the database's clock (by more than five minutes): one dated next month
-- would stay the latest until then, and a 'mismatch' found meanwhile would
-- never be reported.
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact_verification (artifact_id, status, verified_at)
       VALUES ('00000000-0000-0000-0000-0000000000f7', 'ok', now() + interval '30 days')$q$,
    'is in the future');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact_verification (artifact_id, status, verified_at)
       VALUES ('00000000-0000-0000-0000-0000000000f7', 'ok',
               clock_timestamp() + interval '6 minutes')$q$,
    'is in the future');
-- A check's status agrees with the checksum it observed: 'ok' with another
-- checksum than the artifact's, or 'mismatch' with the artifact's own, is a
-- contradiction (compared after lower-casing, as the artifact stores it).
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact_verification (artifact_id, status, observed_checksum)
       VALUES ('00000000-0000-0000-0000-0000000000f7', 'ok', repeat('cd', 32))$q$,
    'with status ok observed checksum c');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact_verification (artifact_id, status, observed_checksum)
       VALUES ('00000000-0000-0000-0000-0000000000f7', 'mismatch', upper(repeat('ab', 32)))$q$,
    'with status mismatch observed checksum a.*which is the artifact''s checksum');
SAVEPOINT verification_observed;
INSERT INTO lab.artifact_verification (artifact_id, status, observed_checksum) VALUES
    ('00000000-0000-0000-0000-0000000000f7', 'ok', ' ' || upper(repeat('ab', 32))),
    ('00000000-0000-0000-0000-0000000000f7', 'ok', NULL),
    ('00000000-0000-0000-0000-0000000000f7', 'mismatch', repeat('cd', 32)),
    ('00000000-0000-0000-0000-0000000000f7', 'missing', NULL);
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact_verification
      WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7') = 5,
    'ok with the artifact''s checksum (any case) or none, mismatch with another, missing: accepted');
ROLLBACK TO SAVEPOINT verification_observed;

-- ---------------------------------------------------------------------------
-- A check that finds the file's latest result again is a repeat of it
-- (lab.fn_record_verification, lab.artifact_verification_repeat)
-- ---------------------------------------------------------------------------
-- f7's file's latest result is the 'ok' (no observed checksum) dated
-- now() + 1 s above.
-- (A statement does not see what a function it calls writes, so each call
-- is a statement of its own and its effects are asserted in the next.)
SAVEPOINT verification_repeat;
CREATE TEMP TABLE vr AS SELECT count(*) AS n FROM lab.artifact_verification;
SELECT pg_temp.assert(
    (SELECT outcome FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f7', 'ok',
        p_verified_at => now() + interval '2 seconds')) = 'repeated',
    'the same result again is a repeat');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact_verification) = (SELECT n FROM vr)
    AND (SELECT (status, verified_at, result_since, n_checks) FROM lab.artifact_verification_latest
          WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7')
        = ROW('ok'::text, now() + interval '2 seconds', now() + interval '1 second', 2),
    'the same result again adds no log row: the latest result was seen last at the repeat, 2 checks');
SELECT pg_temp.assert(
    (SELECT outcome FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f7', 'ok',
        p_verified_at => now() + interval '3 seconds')) = 'repeated',
    'a second repeat');
SELECT pg_temp.assert(
    (SELECT n_repeats FROM lab.artifact_verification_repeat r
          JOIN lab.artifact_verification v USING (verification_id)
          WHERE v.artifact_id = '00000000-0000-0000-0000-0000000000f7'
            AND v.verified_at = now() + interval '1 second') = 2,
    'each repeat counts one more against the log row it repeats');
SELECT pg_temp.assert(
    (SELECT (verified_at, n_checks, last_verified_at, last_verified_login = session_user)
       FROM lab.artifact_verification_history
      WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7'
        AND verified_at = now() + interval '1 second')
        = ROW(now() + interval '1 second', 3, now() + interval '3 seconds', true),
    'artifact_verification_history: the result as first found, its checks and the latest of them');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.artifact_verification_history h
                WHERE NOT EXISTS (SELECT 1 FROM lab.artifact_verification_repeat r
                                  WHERE r.verification_id = h.verification_id)
                  AND (h.n_checks, h.last_verified_at, h.last_verified_by, h.last_verified_login)
                      IS DISTINCT FROM (1, h.verified_at, h.verified_by, h.verified_login))
    AND (SELECT count(*) FROM lab.artifact_verification_history)
        = (SELECT count(*) FROM lab.artifact_verification),
    'artifact_verification_history: one row per log row; a result never repeated is its own latest check');
SELECT pg_temp.assert(
    (SELECT outcome FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f7', 'ok',
        upper(repeat('ab', 32)), now() + interval '4 seconds')) = 'recorded',
    'an ok with an observed checksum is another result than an ok without one: a log row');
SELECT pg_temp.assert(
    (SELECT outcome FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f7', 'missing',
        p_verified_at => now() + interval '5 seconds')) = 'recorded',
    'another result is a log row');
SELECT pg_temp.assert(
    (SELECT outcome FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f7', 'missing',
        p_verified_at => now() + interval '6 seconds')) = 'repeated',
    'and its own repeats are counted');
SELECT pg_temp.assert(
    (SELECT (status, n_checks) FROM lab.artifact_verification_latest
          WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7') = ROW('missing'::text, 2)
    AND EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'artifact_verification_failed'),
    'a new result is a log row, its repeats are counted, and the failure is reported');
SELECT pg_temp.assert(
    (SELECT outcome FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f7', 'missing',
        p_verified_at => now() + interval '4 seconds')) = 'recorded',
    'a check dated before the latest result was last seen is a log row');
SELECT pg_temp.assert(
    (SELECT (status, verified_at) FROM lab.artifact_verification_latest
          WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7')
        = ROW('missing'::text, now() + interval '6 seconds'),
    'a check dated before the latest result was last seen is kept as a row and changes nothing');
CREATE TEMP TABLE vr_latest AS SELECT verification_id FROM lab.artifact_verification_latest
    WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7';
SELECT pg_temp.assert(
    (SELECT verification_id FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f1',
        'missing', p_verified_at => now() + interval '7 seconds'))
    = (SELECT verification_id FROM vr_latest),
    'a repeat is judged by file: a check recorded against another row of the same file repeats it');
SELECT pg_temp.expect_error(
    $q$SELECT * FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f7', 'missing',
       p_verified_at => now() + interval '30 days')$q$, 'is in the future');
SELECT pg_temp.expect_error(
    $q$SELECT * FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000f7', 'mismatch',
       repeat('ab', 32))$q$, 'which is the artifact''s checksum');
SELECT pg_temp.expect_error(
    $q$SELECT * FROM lab.fn_record_verification('00000000-0000-0000-0000-0000000000ff', 'ok')$q$,
    'does not exist');
-- The repeats move only forward, whoever writes them (the owner included).
SELECT pg_temp.expect_error(
    $q$UPDATE lab.artifact_verification_repeat SET n_repeats = n_repeats + 2$q$, 'must add one repeat');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.artifact_verification_repeat
       SET n_repeats = n_repeats + 1, last_verified_at = last_verified_at - interval '1 hour'$q$,
    'must add one repeat');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.artifact_verification_repeat SET verification_id = verification_id + 1000,
       n_repeats = n_repeats + 1$q$, 'must add one repeat');
SELECT pg_temp.expect_error($q$DELETE FROM lab.artifact_verification_repeat$q$, 'never taken back');
SELECT pg_temp.expect_error($q$TRUNCATE lab.artifact_verification_repeat$q$, 'never taken back');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact_verification_repeat (verification_id, n_repeats, last_verified_at)
       SELECT verification_id, 3, verified_at FROM lab.artifact_verification LIMIT 1$q$,
    'counts 1');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact_verification_repeat (verification_id, n_repeats, last_verified_at)
       SELECT v.verification_id, 1, v.verified_at - interval '1 day' FROM lab.artifact_verification v
       WHERE NOT EXISTS (SELECT 1 FROM lab.artifact_verification_repeat r
                         WHERE r.verification_id = v.verification_id) LIMIT 1$q$,
    'is earlier than the check');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.artifact_verification_repeat
                WHERE last_verified_login IS DISTINCT FROM session_user),
    'the login of a repeat is the database''s');
-- Only the latest result of a file is found again: a repeat written by hand
-- against an older result would date it after the one that replaced it and
-- make it the latest (an 'ok' brought back over a later 'mismatch', with no
-- row added to the log). (Dated a few minutes ahead, within what a check may
-- be, so that they follow the checks recorded above.)
DO $do$
DECLARE
    v_art  uuid := '00000000-0000-0000-0000-0000000000f7';
    v_sum  text := (SELECT checksum FROM lab.artifact
                    WHERE artifact_id = '00000000-0000-0000-0000-0000000000f7');
    v_ok   bigint;
    v_bad  bigint;
BEGIN
    SELECT r.verification_id INTO v_ok
    FROM lab.fn_record_verification(v_art, 'ok', v_sum, now() + interval '1 minute') r;
    SELECT r.verification_id INTO v_bad
    FROM lab.fn_record_verification(v_art, 'mismatch', repeat('e', 64), now() + interval '2 minutes') r;
    PERFORM pg_temp.assert(v_ok <> v_bad, 'another result is another row of the log');
    PERFORM pg_temp.expect_error(format(
        'INSERT INTO lab.artifact_verification_repeat (verification_id, n_repeats, last_verified_at) '
        'VALUES (%s, 1, now() + interval ''3 minutes'') ON CONFLICT (verification_id) DO UPDATE '
        'SET n_repeats = lab.artifact_verification_repeat.n_repeats + 1, '
        '    last_verified_at = EXCLUDED.last_verified_at', v_ok),
        'is not the latest result of its file');
    PERFORM pg_temp.assert(
        (SELECT status FROM lab.artifact_verification_latest WHERE artifact_id = v_art) = 'mismatch',
        'the latest result of the file is still the mismatch');
    -- The latest result itself is repeated, by hand as by the function.
    INSERT INTO lab.artifact_verification_repeat (verification_id, n_repeats, last_verified_at)
    VALUES (v_bad, 1, now() + interval '3 minutes');
    PERFORM pg_temp.assert(
        (SELECT r.outcome FROM lab.fn_record_verification(v_art, 'mismatch', repeat('e', 64),
                                                         now() + interval '4 minutes') r)
            = 'repeated',
        'the function finds the latest result again after a repeat written by hand');
    PERFORM pg_temp.assert(
        (SELECT n_checks FROM lab.artifact_verification_latest WHERE artifact_id = v_art) = 3,
        'the latest result was found three times: its check, the repeat by hand, the function''s');
END
$do$;
-- A check's id is the database's, whatever the row came with.
INSERT INTO lab.artifact_verification (verification_id, artifact_id, status)
OVERRIDING SYSTEM VALUE
VALUES (9000000000000000000, '00000000-0000-0000-0000-0000000000f1', 'missing');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.artifact_verification WHERE verification_id = 9000000000000000000)
    AND (SELECT max(verification_id) FROM lab.artifact_verification) < 9000000000000000000,
    'a check written with an id of its own is given the sequence''s next value');
ROLLBACK TO SAVEPOINT verification_repeat;

-- ---------------------------------------------------------------------------
-- The login is stamped by the database
-- ---------------------------------------------------------------------------
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, recorded_login)
VALUES ('00000000-0000-0000-0000-0000000000d1', 'husbandry', 'G2', now(), 'someone_else');
INSERT INTO lab.husbandry_event (event_id, measure, weight_g)
VALUES ('00000000-0000-0000-0000-0000000000d1', 'weight', 61.5);
INSERT INTO lab.tag_assignment (entity_kind, subject_id, tag, op, applied_login)
VALUES ('subject', 'G2', 'tst_open:x', 'add', 'someone_else');
SELECT pg_temp.assert(
    (SELECT recorded_login FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000d1')
    = session_user
    AND NOT EXISTS (SELECT 1 FROM lab.event WHERE recorded_login IS DISTINCT FROM session_user)
    AND NOT EXISTS (SELECT 1 FROM lab.artifact WHERE created_login IS DISTINCT FROM session_user)
    AND NOT EXISTS (SELECT 1 FROM lab.artifact_verification
                    WHERE verified_login IS DISTINCT FROM session_user)
    AND NOT EXISTS (SELECT 1 FROM lab.tag_assignment
                    WHERE applied_login IS DISTINCT FROM session_user)
    AND (SELECT applied_login FROM lab.tag_current
          WHERE entity_kind = 'subject' AND entity_id = 'G2' AND tag = 'tst_open:x') = session_user,
    'the *_login columns hold session_user whatever the client sends');

-- ---------------------------------------------------------------------------
-- An artifact is filed with the event that produced it
-- ---------------------------------------------------------------------------
INSERT INTO lab.session (session_id, subject_id, label, storage_root_id, relative_path)
VALUES ('00000000-0000-0000-0000-0000000000c3', 'G1-renamed', 's2',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), 'G1/s2');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum, subject_id)
       VALUES ('00000000-0000-0000-0000-0000000000e7', 1, 'G2/stray.dat', repeat('1a', 32), 'G2')$q$,
    'is filed under subject G2');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum, session_id)
       VALUES ('00000000-0000-0000-0000-0000000000e7', 1, 'G1/s2/stray.dat', repeat('1b', 32),
               '00000000-0000-0000-0000-0000000000c3')$q$,
    'is filed under session 00000000-0000-0000-0000-0000000000c3');
-- An analysis with no subject may produce a per-animal file.
INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum, subject_id)
VALUES ('00000000-0000-0000-0000-0000000000e2',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
        'G2/summary.csv', repeat('1c', 32), 'G2');
-- Rows that predate the trigger are reported.
ALTER TABLE lab.artifact DISABLE TRIGGER trg_artifact_matches_event;
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path,
                          checksum, subject_id)
VALUES ('00000000-0000-0000-0000-0000000000fa', '00000000-0000-0000-0000-0000000000e7',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
        'G2/legacy.dat', repeat('1d', 32), 'G2');
ALTER TABLE lab.artifact ENABLE TRIGGER trg_artifact_matches_event;
SELECT pg_temp.assert(
    (SELECT subject FROM lab.fn_check_integrity() WHERE check_name = 'artifact_event_mismatch')
    = '00000000-0000-0000-0000-0000000000fa',
    'integrity check reports an artifact filed under another subject than its event');

-- ---------------------------------------------------------------------------
-- The rename hatch does not fill in a NULL subject
-- ---------------------------------------------------------------------------
SELECT pg_temp.expect_error(
    $q$SELECT set_config('lab.maintenance', 'subject_rename', true);
       SELECT set_config('lab.rename_from', 'no-such-animal', true);
       SELECT set_config('lab.rename_to', 'G2', true);
       UPDATE lab.event SET subject_id = 'G2'
       WHERE event_id = '00000000-0000-0000-0000-0000000000e2'$q$,
    'admits only the subject-id relabelling');

-- ---------------------------------------------------------------------------
-- Current tags follow insertion order, not applied_at
-- ---------------------------------------------------------------------------
INSERT INTO lab.tag (tag) VALUES ('tst_open:future');
INSERT INTO lab.tag_assignment (entity_kind, subject_id, tag, op, applied_at)
VALUES ('subject', 'G2', 'tst_open:future', 'add', '2099-01-01');
SELECT lab.fn_tag('subject', 'G2', 'tst_open:future', 'remove');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.tag_current
                WHERE entity_kind = 'subject' AND entity_id = 'G2' AND tag = 'tst_open:future'),
    'a remove takes effect even when the add carries a later applied_at');

-- A single-valued namespace holding two current tags is reported.
ALTER TABLE lab.tag_assignment DISABLE TRIGGER trg_tag_assignment_policy;
INSERT INTO lab.tag_assignment (entity_kind, subject_id, tag, op)
VALUES ('subject', 'G2', 'cohort:a', 'add');
INSERT INTO lab.tag (tag) VALUES ('cohort:b');
INSERT INTO lab.tag_assignment (entity_kind, subject_id, tag, op)
VALUES ('subject', 'G2', 'cohort:b', 'add');
ALTER TABLE lab.tag_assignment ENABLE TRIGGER trg_tag_assignment_policy;
SELECT pg_temp.assert(
    (SELECT severity || '|' || subject || '|' || detail FROM lab.fn_check_integrity()
      WHERE check_name = 'tag_cardinality_violation')
    = 'error|G2|subject has 2 current tags in single-valued namespace cohort: cohort:a, cohort:b',
    'integrity check reports two current tags in a single-valued namespace');

-- ---------------------------------------------------------------------------
-- Tag filters are checked against the vocabulary
-- ---------------------------------------------------------------------------
SELECT pg_temp.assert(
    (SELECT string_agg(token || ' => ' || problem, '; ' ORDER BY token)
     FROM lab.fn_tag_filter_problems('artifact',
            ARRAY['qc:fial', ' Stage:Raw ', 'nosuch:*', 'cohort:a', ' ', NULL,
                  'Auditory_Cortex', 'qc:*', 'topic:never_used']))
    = 'cohort:a => tags of namespace cohort apply to subject, session only, not to artifact; '
      'nosuch:* => tag namespace nosuch does not exist; '
      'qc:fial => tag qc:fial is not registered (values of qc: fail, maybe, pass, pending); '
      'topic:never_used => tag topic:never_used is not registered, so nothing can carry it',
    'fn_tag_filter_problems names unknown namespaces, inapplicable namespaces and unregistered tags');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_tag_filter_problems('artifact',
                    ARRAY['stage:raw', 'stage:*', 'auditory_cortex', '']))
    AND NOT EXISTS (SELECT 1 FROM lab.fn_tag_filter_problems('subject', NULL)),
    'a sound filter, or none, has no problems');

-- ---------------------------------------------------------------------------
-- A correction that drops every input is reported
-- ---------------------------------------------------------------------------
INSERT INTO lab.event (event_id, event_type, occurred_at, supersedes)
VALUES ('00000000-0000-0000-0000-0000000000e8', 'analysis', '2026-09-02 10:00-04',
        '00000000-0000-0000-0000-0000000000e2');
INSERT INTO lab.analysis_event (event_id, status) VALUES
    ('00000000-0000-0000-0000-0000000000e8', 'succeeded');
SELECT pg_temp.assert(
    (SELECT detail FROM lab.fn_check_integrity()
      WHERE check_name = 'input_not_carried_forward'
        AND subject = '00000000-0000-0000-0000-0000000000e8')
    = 'supersedes event 00000000-0000-0000-0000-0000000000e2, which consumed 1 artifact(s), '
      'but declares no inputs',
    'integrity check reports a correction that declares no inputs');
-- Until e8 declares its inputs, e2's outputs hang off a consumer that is no
-- longer current, so nothing is derived from the raw file.
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f1', 'down')) = 1,
    'a correction with no inputs is authoritative: the old edge no longer counts');
INSERT INTO lab.event_input (event_id, artifact_id)
VALUES ('00000000-0000-0000-0000-0000000000e8', '00000000-0000-0000-0000-0000000000f1');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'input_not_carried_forward')
    AND (SELECT string_agg(event_id::text, ',' ORDER BY artifact_id)
         FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f1', 'down')
         WHERE depth = 1)
        = '00000000-0000-0000-0000-0000000000e8,00000000-0000-0000-0000-0000000000e8',
    'once the inputs are re-declared, lineage reaches e2''s files through current event e8');

-- ===========================================================================
-- Pre-launch schema version 5: user-defined variables, retraction, logins
-- ===========================================================================
-- Fixture at this point: subjects G1-renamed and G2; sessions c1 and c3
-- (G1-renamed) and c2 (G2); recording e7 is current (e1 superseded); analysis
-- e8 is current (e2 superseded) and consumed raw file f1, whose current row
-- is the active artifact at G1/s1/raw.dat; f2 (spikes) is active.

-- ---------------------------------------------------------------------------
-- Variables: define on first use, update by setting again, read the latest
-- ---------------------------------------------------------------------------
SELECT pg_temp.assert(lab.fn_canonical_variable(E' Probe \t Depth\n') = 'probe depth',
                      'fn_canonical_variable folds case and whitespace');
-- Only A-Z and ASCII white space are folded: what lower() and \s would do to
-- other characters depends on the collation, so it is not done, and the
-- CHECK refuses every name outside ASCII.
SELECT pg_temp.assert(
    lab.fn_canonical_variable(v.given) = v.canonical,
    format('fn_canonical_variable(%L) = %L, not %L', v.given, v.canonical,
           lab.fn_canonical_variable(v.given)))
FROM (VALUES (E'\u0130D', E'\u0130d'), (E'\u212Aelvin', E'\u212Aelvin'), (E'\u00c9tat', E'\u00c9tat'),
             (E'a\u00a0b', E'a\u00a0b'), (E'a\u3000b', E'a\u3000b'),
             (E' A\x0b\fB\r ', 'a b')) AS v(given, canonical);
SELECT pg_temp.expect_error(format(
    $q$SELECT lab.fn_set_variable('session', '00000000-0000-0000-0000-0000000000c1', %L, 1)$q$, v.name),
    'is not a valid variable name')
FROM (VALUES (E'\u0130d'), (E'\u212Aelvin'), (E'\u00e9tat'), (E'probe\u00a0depth'),
             (E'probe\u2003depth')) AS v(name);
SELECT pg_temp.expect_error(format(
    $q$INSERT INTO lab.variable (name, value_type) VALUES (%L, 'number')$q$, v.name), 'variable_name_ck')
FROM (VALUES (E'\u0130d'), (E'probe\u00a0depth')) AS v(name);
SELECT pg_temp.expect_error(format(
    $q$INSERT INTO lab.form (name, label) VALUES (%L, 'x')$q$, v.name), 'form_name_ck')
FROM (VALUES (E'w\u00e9ight'), (E'\u0130d form')) AS v(name);
SELECT lab.fn_set_variable('session', '00000000-0000-0000-0000-0000000000c1', ' Probe  Depth ', 1200,
                           p_units => 'um', p_label => 'Probe Depth',
                           p_description => 'Depth of the probe tip below the pia',
                           p_by => '00000000-0000-0000-0000-0000000000a1');
SELECT pg_temp.assert(
    (SELECT label || '|' || units || '|' || value_type || '|' || description || '|' || created_by
     FROM lab.variable WHERE name = 'probe depth')
    = 'Probe Depth|um|number|Depth of the probe tip below the pia|00000000-0000-0000-0000-0000000000a1',
    'a variable is defined on first use, with its label, units, type and description');
-- An update is a second row; the first stays in the log.
SELECT lab.fn_set_variable('session', '00000000-0000-0000-0000-0000000000c1', 'probe depth', 1350.50,
                           p_note => 'advanced 150 um');
SELECT pg_temp.assert(
    (SELECT value || '|' || units || '|' || label || '|' || note FROM lab.variable_current
      WHERE entity_kind = 'session' AND variable = 'probe depth')
    = '1350.50|um|Probe Depth|advanced 150 um'
    AND (SELECT string_agg(value_num::text, ',' ORDER BY value_id) FROM lab.variable_value
          WHERE variable = 'probe depth') = '1200,1350.50'
    AND lab.fn_variable_number('session', '00000000-0000-0000-0000-0000000000C1', 'Probe Depth') = 1350.50,
    'setting a variable again updates it: the latest value is current, the history is kept, '
    'and the digits typed are the digits stored');
SELECT pg_temp.assert(
    (SELECT set_login = session_user AND set_at IS NOT NULL FROM lab.variable_current
      WHERE entity_kind = 'session' AND variable = 'probe depth'),
    'a value records when it was set and the login that set it');

-- A text variable, and all of an entity's variables as one object.
SELECT lab.fn_set_variable('subject', 'G2', 'housing', p_text => 'pair');
SELECT lab.fn_set_variable('subject', 'G2', 'baseline weight', 71.9, p_units => 'g');
SELECT pg_temp.assert(
    lab.fn_variable_text('subject', 'G2', 'housing') = 'pair'
    AND lab.fn_variable_number('subject', 'G2', 'housing') IS NULL
    AND lab.fn_variable_text('subject', 'G2', 'baseline weight') = '71.9'
    AND lab.fn_variable_number('subject', 'G2', 'no such variable') IS NULL
    AND (SELECT variables FROM lab.entity_variables
          WHERE entity_kind = 'subject' AND entity_id = 'G2')
        = '{"housing": "pair", "baseline weight": 71.9}'::jsonb,
    'text and number variables read back through the helper functions and entity_variables');

-- What is refused.
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('session', '00000000-0000-0000-0000-0000000000c1', 'probe depth', 1.35, p_units => 'mm')$q$,
    'is recorded in um, not in mm');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('session', '00000000-0000-0000-0000-0000000000c1', 'probe depth', p_text => 'deep')$q$,
    'holds a number');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('subject', 'G2', 'housing', 2)$q$, 'holds text');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('subject', 'G2', 'housing')$q$, 'exactly one value');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('subject', 'G2', 'housing', 1, 'pair')$q$, 'exactly one value');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('subject', 'G2', 'Bad!Name', 1)$q$, 'not a valid variable name');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('animal', 'G2', 'housing', p_text => 'x')$q$, 'entity kind must be');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('subject', 'G2', 'baseline weight', 'NaN'::numeric)$q$,
    'variable_value_number_ck');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('subject', 'G2', 'housing', p_text => '   ')$q$,
    'variable_value_text_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.variable_value (entity_kind, subject_id, variable, value_num)
       VALUES ('subject', 'G2', 'never defined', 1)$q$, 'is not defined');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.variable_value (entity_kind, subject_id, variable, value_num, value_text)
       VALUES ('subject', 'G2', 'housing', 1, 'pair')$q$, 'variable_value_single_ck');
SELECT lab.fn_define_variable('litter size', 'number', NULL, 'Litter size', NULL, ARRAY['subject']);
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('session', '00000000-0000-0000-0000-0000000000c1', 'litter size', 5)$q$,
    'applies to subject only, not to session');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_define_variable('probe depth', 'number', 'mm')$q$, 'already defined as a number in um');
SELECT pg_temp.assert(lab.fn_define_variable(' PROBE depth ', 'number', 'um') = 'probe depth',
                      'defining an existing variable the same way is not an error');

-- Unset: the entity then has no current value; a second unset has nothing to do.
SELECT lab.fn_unset_variable('subject', 'G2', 'Housing', 'entered on the wrong animal');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.variable_current
                WHERE entity_kind = 'subject' AND entity_id = 'G2' AND variable = 'housing')
    AND (SELECT string_agg(op, ',' ORDER BY value_id) FROM lab.variable_value
          WHERE variable = 'housing') = 'set,unset',
    'an unset variable has no current value and its history is kept');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_unset_variable('subject', 'G2', 'housing')$q$, 'nothing to unset');

-- The definition: never renamed; units and type frozen once it has a value;
-- label and description editable and recorded.
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET name = 'depth' WHERE name = 'probe depth'$q$, 'cannot be renamed');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET units = 'mm' WHERE name = 'probe depth'$q$, 'units are frozen');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET value_type = 'text' WHERE name = 'probe depth'$q$, 'units are frozen');
UPDATE lab.variable SET units = 'pups' WHERE name = 'litter size';     -- no values yet: allowed
UPDATE lab.variable SET label = 'Probe depth (tip)' WHERE name = 'probe depth';
SELECT pg_temp.assert(
    (SELECT old_row ->> 'label' || '>' || (new_row ->> 'label') FROM lab.row_history
      WHERE table_name = 'variable' AND row_key ->> 'name' = 'probe depth')
    = 'Probe Depth>Probe depth (tip)'
    AND (SELECT label FROM lab.variable_current WHERE variable = 'probe depth') = 'Probe depth (tip)',
    'a definition edit is recorded in row_history and shows on the current value');
UPDATE lab.variable SET retired_at = now() WHERE name = 'litter size';
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_set_variable('subject', 'G2', 'litter size', 5)$q$, 'was retired');

-- The value log is append-only.
SELECT pg_temp.expect_error($q$UPDATE lab.variable_value SET value_num = 1$q$, 'append-only log');
SELECT pg_temp.expect_error($q$DELETE FROM lab.variable_value$q$, 'not allowed');
SELECT pg_temp.expect_error($q$TRUNCATE lab.variable_value$q$, 'not allowed');

-- A correction starts with its predecessor's variables, each keeping the time
-- and person it was set by.
SELECT lab.fn_set_variable('event', '00000000-0000-0000-0000-0000000000e7', 'attenuation', 20,
                           p_units => 'dB', p_by => '00000000-0000-0000-0000-0000000000a1');
INSERT INTO lab.event (event_id, event_type, session_id, occurred_at, supersedes)
VALUES ('00000000-0000-0000-0000-0000000000e9', 'recording',
        '00000000-0000-0000-0000-0000000000c1', '2026-09-01 14:00-04',
        '00000000-0000-0000-0000-0000000000e7');
INSERT INTO lab.recording_event (event_id, sample_rate_hz, n_channels)
VALUES ('00000000-0000-0000-0000-0000000000e9', 30000, 32);
SELECT pg_temp.assert(
    (SELECT n.value || '|' || n.note || '|' || (n.set_at = o.set_at) || '|' || n.set_by
     FROM lab.variable_current n, lab.variable_current o
     WHERE n.entity_kind = 'event' AND n.entity_id = '00000000-0000-0000-0000-0000000000e9'
       AND o.entity_kind = 'event' AND o.entity_id = '00000000-0000-0000-0000-0000000000e7'
       AND n.variable = 'attenuation' AND o.variable = 'attenuation')
    = '20|carried forward from 00000000-0000-0000-0000-0000000000e7|true|'
      '00000000-0000-0000-0000-0000000000a1',
    'a superseding event carries its predecessor''s variables, with their set_at and set_by');

-- Variables follow a renamed subject (the cascade passes the rename hatch).
SELECT lab.fn_rename_subject('G2', 'G2-renamed');
SELECT pg_temp.assert(
    lab.fn_variable_number('subject', 'G2-renamed', 'baseline weight') = 71.9
    AND NOT EXISTS (SELECT 1 FROM lab.variable_value WHERE subject_id = 'G2'),
    'variables follow a renamed subject');

-- ---------------------------------------------------------------------------
-- Retraction
-- ---------------------------------------------------------------------------
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000000e7', 'entered twice')$q$,
    'has been superseded by 00000000-0000-0000-0000-0000000000e9');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000000e9', '  ')$q$,
    'retraction_reason_ck');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_retract('subject', '00000000-0000-0000-0000-0000000000e9', 'x')$q$,
    'only an event or an artifact');

-- Two more weights for one animal, dated after every other event in the
-- fixture; the later one is retracted.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at) VALUES
    ('00000000-0000-0000-0000-0000000000d2', 'husbandry', 'G2-renamed', '2098-01-01 09:00-04'),
    ('00000000-0000-0000-0000-0000000000d3', 'husbandry', 'G2-renamed', '2099-01-01 09:00-04');
INSERT INTO lab.husbandry_event (event_id, measure, weight_g) VALUES
    ('00000000-0000-0000-0000-0000000000d2', 'weight', 70.2),
    ('00000000-0000-0000-0000-0000000000d3', 'weight', 702);
SELECT pg_temp.assert(
    (SELECT latest_weight_g FROM lab.subject_current WHERE subject_id = 'G2-renamed') = 702,
    'before retraction the mistyped weight is the latest');
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-0000000000d3', 'topic:retract_me');
SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000000d3', 'weight mistyped: 702 for 70.2',
                      '00000000-0000-0000-0000-0000000000a1');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.event_active WHERE event_id = '00000000-0000-0000-0000-0000000000d3')
    AND EXISTS (SELECT 1 FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000d3')
    AND (SELECT is_retracted AND NOT is_current AND superseded_by IS NULL FROM lab.event_version
          WHERE event_id = '00000000-0000-0000-0000-0000000000d3')
    AND (SELECT latest_weight_g FROM lab.subject_current WHERE subject_id = 'G2-renamed') = 70.2
    AND NOT EXISTS (SELECT 1 FROM lab.fn_find_by_tags('event', ARRAY['topic:retract_me']))
    AND EXISTS (SELECT 1 FROM lab.fn_find_by_tags('event', ARRAY['topic:retract_me'], NULL, NULL, false)),
    'a retracted event stays in the log but is not active: views, subject_current and tag '
    'search leave it out');
SELECT pg_temp.assert(
    (SELECT reason || '|' || retracted_by || '|' || (retracted_login = session_user)
     FROM lab.retraction WHERE event_id = '00000000-0000-0000-0000-0000000000d3')
    = 'weight mistyped: 702 for 70.2|00000000-0000-0000-0000-0000000000a1|true',
    'a retraction records why, who and the login');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000000d3', 'again')$q$,
    'already retracted');
SELECT pg_temp.expect_error($q$DELETE FROM lab.retraction$q$, 'not allowed');
SELECT pg_temp.expect_error($q$UPDATE lab.retraction SET reason = 'x'$q$, 'append-only log');

-- Superseding a retracted row brings it back as an ordinary correction.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, supersedes)
VALUES ('00000000-0000-0000-0000-0000000000d4', 'husbandry', 'G2-renamed', '2099-01-02 09:00-04',
        '00000000-0000-0000-0000-0000000000d3');
INSERT INTO lab.husbandry_event (event_id, measure, weight_g)
VALUES ('00000000-0000-0000-0000-0000000000d4', 'weight', 70.4);
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.event_active WHERE event_id = '00000000-0000-0000-0000-0000000000d4')
    AND (SELECT latest_weight_g FROM lab.subject_current WHERE subject_id = 'G2-renamed') = 70.4,
    'superseding a retracted event restores it as a correction');

-- A retracted file: gone from the active view but not from lineage, and the
-- event that consumed it is reported.
SELECT lab.fn_retract('artifact', '00000000-0000-0000-0000-0000000000f2', 'sorted from the wrong file');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.artifact_active WHERE artifact_id = '00000000-0000-0000-0000-0000000000f2')
    AND (SELECT is_retracted FROM lab.artifact_version
          WHERE artifact_id = '00000000-0000-0000-0000-0000000000f2')
    AND EXISTS (SELECT 1 FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f1', 'down')
                WHERE artifact_id = '00000000-0000-0000-0000-0000000000f2')
    AND EXISTS (SELECT 1 FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000000f2', 'up')
                WHERE artifact_id = lab.fn_artifact_current('00000000-0000-0000-0000-0000000000f1')),
    'a retracted artifact is not active, and lineage that follows corrections still returns it '
    'in both directions');

-- One rule for retracted rows in both directions: the walk goes through
-- them. Raw file 7f1 (behavior 7e1) -> analysis 7e2 -> file 7f2 -> analysis
-- 7e3 -> file 7f3: whatever in the middle is retracted, 7f3 is still derived
-- from 7f1, and 7f1 is still among the ancestors of 7f3.
SAVEPOINT lineage_retracted;
INSERT INTO lab.subject (subject_id, project_id) VALUES ('G7', '00000000-0000-0000-0000-0000000000b1');
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at) VALUES
    ('00000000-0000-0000-0000-0000000007e1', 'behavior', 'G7', '2026-10-01 09:00+00'),
    ('00000000-0000-0000-0000-0000000007e2', 'analysis', 'G7', '2026-10-01 10:00+00'),
    ('00000000-0000-0000-0000-0000000007e3', 'analysis', 'G7', '2026-10-01 11:00+00');
INSERT INTO lab.behavior_event (event_id) VALUES ('00000000-0000-0000-0000-0000000007e1');
INSERT INTO lab.analysis_event (event_id, status) VALUES
    ('00000000-0000-0000-0000-0000000007e2', 'succeeded'),
    ('00000000-0000-0000-0000-0000000007e3', 'succeeded');
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
SELECT v.id::uuid, v.ev::uuid, r.root_id, v.path, repeat(v.hex, 32)
FROM lab.storage_root r,
     (VALUES ('00000000-0000-0000-0000-0000000007f1', '00000000-0000-0000-0000-0000000007e1',
              'G7/raw.mat', '71'),
             ('00000000-0000-0000-0000-0000000007f2', '00000000-0000-0000-0000-0000000007e2',
              'G7/mid.mat', '72'),
             ('00000000-0000-0000-0000-0000000007f3', '00000000-0000-0000-0000-0000000007e3',
              'G7/out.mat', '73')) v(id, ev, path, hex)
WHERE r.name = 'nas-test';
INSERT INTO lab.event_input (event_id, artifact_id) VALUES
    ('00000000-0000-0000-0000-0000000007e2', '00000000-0000-0000-0000-0000000007f1'),
    ('00000000-0000-0000-0000-0000000007e3', '00000000-0000-0000-0000-0000000007f2');
CREATE TEMP VIEW g7_lineage AS
SELECT (SELECT string_agg(depth || ':' || event_id || ':' || artifact_id, ' '
                          ORDER BY depth, artifact_id)
        FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000007f1', 'down')
        WHERE depth > 0) AS down_from_raw,
       (SELECT string_agg(depth || ':' || event_id || ':' || artifact_id, ' '
                          ORDER BY depth, artifact_id)
        FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-0000000007f3', 'up')) AS up_from_out;
SELECT lab.fn_retract('artifact', '00000000-0000-0000-0000-0000000007f2', 'wrong path');
SELECT pg_temp.assert(
    (SELECT down_from_raw FROM g7_lineage)
    = '1:00000000-0000-0000-0000-0000000007e2:00000000-0000-0000-0000-0000000007f2 '
      '2:00000000-0000-0000-0000-0000000007e3:00000000-0000-0000-0000-0000000007f3'
    AND (SELECT up_from_out FROM g7_lineage)
    = '0:00000000-0000-0000-0000-0000000007e3:00000000-0000-0000-0000-0000000007f3 '
      '1:00000000-0000-0000-0000-0000000007e2:00000000-0000-0000-0000-0000000007f2 '
      '2:00000000-0000-0000-0000-0000000007e1:00000000-0000-0000-0000-0000000007f1',
    'a retracted file in the middle: down from the raw file reaches the last file, '
    'and up from it reaches the raw file, both through the retracted one');
SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000007e2', 'entered in error');
SELECT pg_temp.assert(
    (SELECT down_from_raw FROM g7_lineage)
    = '1:00000000-0000-0000-0000-0000000007e2:00000000-0000-0000-0000-0000000007f2 '
      '2:00000000-0000-0000-0000-0000000007e3:00000000-0000-0000-0000-0000000007f3'
    AND (SELECT up_from_out FROM g7_lineage)
    = '0:00000000-0000-0000-0000-0000000007e3:00000000-0000-0000-0000-0000000007f3 '
      '1:00000000-0000-0000-0000-0000000007e2:00000000-0000-0000-0000-0000000007f2 '
      '2:00000000-0000-0000-0000-0000000007e1:00000000-0000-0000-0000-0000000007f1',
    'a retracted analysis in the middle: the same, in both directions');
-- The retracted analysis corrected by 7e4 (its input re-declared, its file
-- left on the old version) and 7e4 retracted in turn: the walk goes through
-- the current version, 7e4, both ways.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, supersedes)
VALUES ('00000000-0000-0000-0000-0000000007e4', 'analysis', 'G7', '2026-10-01 10:00+00',
        '00000000-0000-0000-0000-0000000007e2');
INSERT INTO lab.analysis_event (event_id, status) VALUES ('00000000-0000-0000-0000-0000000007e4', 'succeeded');
INSERT INTO lab.event_input (event_id, artifact_id)
VALUES ('00000000-0000-0000-0000-0000000007e4', '00000000-0000-0000-0000-0000000007f1');
SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000007e4', 'still wrong');
SELECT pg_temp.assert(
    (SELECT down_from_raw FROM g7_lineage)
    = '1:00000000-0000-0000-0000-0000000007e4:00000000-0000-0000-0000-0000000007f2 '
      '2:00000000-0000-0000-0000-0000000007e3:00000000-0000-0000-0000-0000000007f3'
    AND (SELECT up_from_out FROM g7_lineage)
    = '0:00000000-0000-0000-0000-0000000007e3:00000000-0000-0000-0000-0000000007f3 '
      '1:00000000-0000-0000-0000-0000000007e4:00000000-0000-0000-0000-0000000007f2 '
      '2:00000000-0000-0000-0000-0000000007e1:00000000-0000-0000-0000-0000000007f1',
    'a retracted correction in the middle: both directions name its current version');
ROLLBACK TO SAVEPOINT lineage_retracted;
SELECT lab.fn_retract('artifact',
                      (SELECT artifact_id FROM lab.artifact_active WHERE relative_path = 'G1/s1/raw.dat'),
                      'recorded from the wrong rig');
SELECT pg_temp.assert(
    (SELECT subject || '|' || (detail LIKE '%recorded from the wrong rig') FROM lab.fn_check_integrity()
      WHERE check_name = 'input_retracted') = '00000000-0000-0000-0000-0000000000e8|true',
    'integrity check reports the current analysis that consumed a retracted file');
SELECT lab.fn_retract('event', '00000000-0000-0000-0000-0000000000e8', 'analysis of a withdrawn file');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.fn_check_integrity()
            WHERE check_name = 'artifact_producer_retracted'
              AND detail LIKE 'produced by event 00000000-0000-0000-0000-0000000000e8, which was retracted:%')
    AND NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'input_retracted'),
    'integrity check reports active files of a retracted event, resolved through its versions');

-- ---------------------------------------------------------------------------
-- People and logins
-- ---------------------------------------------------------------------------
SELECT pg_temp.assert(lab.fn_current_person() IS NULL, 'an unmapped login resolves to no person');
UPDATE lab.person SET db_login = session_user WHERE person_id = '00000000-0000-0000-0000-0000000000a1';
SELECT pg_temp.assert(lab.fn_current_person() = '00000000-0000-0000-0000-0000000000a1',
                      'fn_current_person resolves the connected login');
INSERT INTO lab.person (person_id, full_name) VALUES ('00000000-0000-0000-0000-0000000000a2', 'Other');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.person SET db_login = session_user
       WHERE person_id = '00000000-0000-0000-0000-0000000000a2'$q$, 'uq_person_db_login');
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at) VALUES
    ('00000000-0000-0000-0000-0000000000d5', 'husbandry', 'G2-renamed', now());
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, recorded_by) VALUES
    ('00000000-0000-0000-0000-0000000000d6', 'husbandry', 'G2-renamed', now(),
     '00000000-0000-0000-0000-0000000000a2');
INSERT INTO lab.husbandry_event (event_id, measure) VALUES
    ('00000000-0000-0000-0000-0000000000d5', 'health_check'),
    ('00000000-0000-0000-0000-0000000000d6', 'health_check');
SELECT lab.fn_set_variable('subject', 'G2-renamed', 'baseline weight', 72.0);
SELECT pg_temp.assert(
    (SELECT recorded_by FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000d5')
        = '00000000-0000-0000-0000-0000000000a1'
    AND (SELECT recorded_by FROM lab.event WHERE event_id = '00000000-0000-0000-0000-0000000000d6')
        = '00000000-0000-0000-0000-0000000000a2'
    AND (SELECT set_by FROM lab.variable_current
          WHERE entity_kind = 'subject' AND variable = 'baseline weight')
        = '00000000-0000-0000-0000-0000000000a1',
    'a row that names no person is attributed to the login''s person; a named person is kept');

-- ===========================================================================
-- File disposition (lab.artifact_disposition, lab.artifact_present)
-- ===========================================================================
INSERT INTO lab.subject (subject_id, project_id) VALUES ('G3', '00000000-0000-0000-0000-0000000000b1');
INSERT INTO lab.session (session_id, subject_id, label, storage_root_id, relative_path) VALUES
    ('00000000-0000-0000-0000-0000000009c1', 'G3', 's1',
     (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), 'G3/s1');
INSERT INTO lab.event (event_id, event_type, session_id, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000009e1', 'recording',
        '00000000-0000-0000-0000-0000000009c1', '2026-10-01 09:00+00');
INSERT INTO lab.recording_event (event_id) VALUES ('00000000-0000-0000-0000-0000000009e1');
-- a1 raw file; a2 an output; a3 other bytes later written to a2's path;
-- a4 a1's bytes at another path; a5 other bytes at another path.
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
SELECT v.id::uuid, '00000000-0000-0000-0000-0000000009e1',
       (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), v.path, repeat(v.hex, 32)
FROM (VALUES ('00000000-0000-0000-0000-0000000009a1', 'G3/s1/raw.dat',      '11'),
             ('00000000-0000-0000-0000-0000000009a2', 'G3/s1/out.mat',      '22'),
             ('00000000-0000-0000-0000-0000000009a3', 'G3/s1/out.mat',      '33'),
             ('00000000-0000-0000-0000-0000000009a4', 'G3/s1/copy/raw.dat', '11'),
             ('00000000-0000-0000-0000-0000000009a5', 'G3/s1/other.dat',    '55')) AS v(id, path, hex);

SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact_present
      WHERE artifact_id::text LIKE '00000000-0000-0000-0000-0000000009a_') = 5,
    'every new file is present');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.fn_check_integrity()
            WHERE check_name = 'duplicate_active_path' AND subject LIKE '%:G3/s1/out.mat'),
    'two present rows at one path: the overwrite was not recorded');

-- replaced: other bytes at the same path, and only while present.
INSERT INTO lab.artifact_disposition (artifact_id, disposition, successor_artifact_id, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000009a2', 'replaced',
        '00000000-0000-0000-0000-0000000009a3', '2026-10-02 09:00+00');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.artifact_present
                WHERE artifact_id = '00000000-0000-0000-0000-0000000009a2')
    AND EXISTS (SELECT 1 FROM lab.artifact_present
                WHERE artifact_id = '00000000-0000-0000-0000-0000000009a3')
    AND EXISTS (SELECT 1 FROM lab.artifact_active
                WHERE artifact_id = '00000000-0000-0000-0000-0000000009a2'),
    'a replaced file leaves artifact_present, its row stays active, its successor is present');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'duplicate_active_path' AND subject LIKE '%:G3/s1/out.mat'),
    'with the replacement recorded the path holds one present file');
SELECT pg_temp.assert(
    (SELECT recorded_login FROM lab.artifact_disposition
      WHERE artifact_id = '00000000-0000-0000-0000-0000000009a2') = session_user,
    'the disposition carries the login that recorded it');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
    VALUES ('00000000-0000-0000-0000-0000000009a2', 'deleted', now())$q$,
    'already recorded as replaced');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_disposition (artifact_id, disposition, successor_artifact_id, occurred_at)
    VALUES ('00000000-0000-0000-0000-0000000009a3', 'replaced',
            '00000000-0000-0000-0000-0000000009a5', now())$q$,
    'a replacement');

-- A correction of a disposed row describes the same file: it is not present either.
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path,
                          checksum, role, supersedes)
SELECT '00000000-0000-0000-0000-0000000009b2', produced_by_event_id, storage_root_id,
       relative_path, checksum, 'derived', artifact_id
FROM lab.artifact WHERE artifact_id = '00000000-0000-0000-0000-0000000009a2';
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.artifact_present
                WHERE artifact_id = '00000000-0000-0000-0000-0000000009b2')
    AND (SELECT disposition FROM lab.artifact_disposition_latest
          WHERE artifact_id = '00000000-0000-0000-0000-0000000009b2') = 'replaced',
    'a disposition belongs to the file, so a correction of its row shares it');

-- moved: the same bytes at another path, the successor required.
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
    VALUES ('00000000-0000-0000-0000-0000000009a1', 'moved', now())$q$,
    'disposition_successor_ck');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_disposition (artifact_id, disposition, successor_artifact_id, occurred_at)
    VALUES ('00000000-0000-0000-0000-0000000009a1', 'moved',
            '00000000-0000-0000-0000-0000000009a5', now())$q$,
    'a move keeps');
INSERT INTO lab.artifact_disposition (artifact_id, disposition, successor_artifact_id, occurred_at, note)
VALUES ('00000000-0000-0000-0000-0000000009a1', 'moved',
        '00000000-0000-0000-0000-0000000009a4', '2026-10-03 09:00+00', 'to the copy folder');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.artifact_present
                WHERE artifact_id = '00000000-0000-0000-0000-0000000009a1')
    AND EXISTS (SELECT 1 FROM lab.artifact_present
                WHERE artifact_id = '00000000-0000-0000-0000-0000000009a4'),
    'a moved file leaves artifact_present; the row at its new path is present');

-- A failed check of a file that is no longer there is not an integrity error;
-- an ok check after it was recorded gone is a contradiction worth a warning.
INSERT INTO lab.artifact_verification (artifact_id, status)
VALUES ('00000000-0000-0000-0000-0000000009a1', 'missing');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name IN ('artifact_verification_failed', 'artifact_never_verified')
                  AND subject = '00000000-0000-0000-0000-0000000009a1'),
    'the checks of files skip a file recorded as moved');
INSERT INTO lab.artifact_verification (artifact_id, status, observed_checksum)
VALUES ('00000000-0000-0000-0000-0000000009a1', 'ok', repeat('11', 32));
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.fn_check_integrity()
            WHERE check_name = 'disposed_file_found'
              AND subject = '00000000-0000-0000-0000-0000000009a1'),
    'a file verified ok after it was recorded moved is reported');

-- deleted, then restored; restoring what is present is refused.
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_disposition (artifact_id, disposition, successor_artifact_id, occurred_at)
    VALUES ('00000000-0000-0000-0000-0000000009a5', 'deleted',
            '00000000-0000-0000-0000-0000000009a4', now())$q$,
    'disposition_successor_ck');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
    VALUES ('00000000-0000-0000-0000-0000000009a5', 'restored', now())$q$,
    'nothing to restore');
INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000009a5', 'deleted', '2026-10-04 09:00+00');
INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000009a5', 'restored', '2026-10-05 09:00+00');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.artifact_present
            WHERE artifact_id = '00000000-0000-0000-0000-0000000009a5'),
    'a restored file is present again');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
    VALUES ('00000000-0000-0000-0000-0000000009a5', 'restored', now())$q$,
    'nothing to restore');

-- lab.artifact_present is the active rows whose file's latest disposition, if
-- any, is 'restored' (lab.artifact_disposition_latest), for every sequence of
-- dispositions, also of a file that several rows describe and whichever of
-- them each was recorded against.
SAVEPOINT present_sequences;
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
SELECT md5('present ' || n)::uuid, '00000000-0000-0000-0000-0000000009e1',
       (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'),
       'G3/s1/seq/' || CASE WHEN n = 9 THEN 1 ELSE n END || '.dat',    -- 9: other bytes at 1's path
       md5(n::text) || md5(n::text)
FROM generate_series(0, 9) n;
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
SELECT md5('present moved')::uuid, produced_by_event_id, storage_root_id, 'G3/s1/seq/moved/3.dat', checksum
FROM lab.artifact WHERE artifact_id = md5('present 3')::uuid;
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum,
                          supersedes)
SELECT md5('present ' || n || ' corrected')::uuid, produced_by_event_id, storage_root_id,
       relative_path, checksum, artifact_id
FROM generate_series(5, 8) n JOIN lab.artifact ON artifact_id = md5('present ' || n)::uuid;
INSERT INTO lab.artifact_disposition (artifact_id, disposition, successor_artifact_id, occurred_at)
SELECT md5('present ' || v.row)::uuid, v.disposition,
       CASE WHEN v.successor IS NOT NULL THEN md5('present ' || v.successor)::uuid END,
       '2026-10-06 09:00+00'::timestamptz + v.i * interval '1 minute'
FROM (VALUES (1,  '1', 'replaced', '9'),
             (2,  '2', 'deleted', NULL), (3,  '2', 'restored', NULL), (4, '2', 'deleted', NULL),
             (5,  '3', 'moved', 'moved'),
             (6,  '4', 'deleted', NULL), (7,  '4', 'restored', NULL), (8, '4', 'deleted', NULL),
             (9,  '4', 'restored', NULL),
             (10, '5', 'deleted', NULL),                                   -- told of the old row
             (11, '6 corrected', 'deleted', NULL), (12, '6', 'restored', NULL),
             (13, '7', 'deleted', NULL), (14, '7 corrected', 'restored', NULL),
             (15, '7', 'deleted', NULL),
             (16, '8 corrected', 'deleted', NULL))
     AS v(i, row, disposition, successor)
ORDER BY v.i;
SELECT pg_temp.assert(
    (SELECT string_agg(v.name, ',' ORDER BY v.name)
     FROM (SELECT n::text AS name FROM generate_series(0, 9) n
           UNION ALL SELECT n || ' corrected' FROM generate_series(5, 8) n
           UNION ALL SELECT 'moved') v
     JOIN lab.artifact_present p ON p.artifact_id = md5('present ' || v.name)::uuid)
    = '0,4,6 corrected,9,moved',
    'the files present after sequences of dispositions, over every row of each file');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact_present) =
        (SELECT count(*) FROM lab.artifact_active a
         LEFT JOIN lab.artifact_disposition_latest d ON d.artifact_id = a.artifact_id
         WHERE coalesce(d.disposition, 'restored') = 'restored')
    AND NOT EXISTS (
        SELECT 1 FROM lab.artifact_present p
        JOIN lab.artifact_disposition_latest d ON d.artifact_id = p.artifact_id
        WHERE d.disposition <> 'restored'),
    'artifact_present agrees with artifact_disposition_latest on every active row');
ROLLBACK TO SAVEPOINT present_sequences;

-- A file is looked up by its path (exactly, by prefix, and without case, with
-- its storage root) and listed newest first by index. The rows are right
-- either way, so this reads the plans, with the alternatives a table this
-- small would prefer priced out.
SAVEPOINT artifact_indexes;
SET LOCAL enable_seqscan = off;
SET LOCAL enable_sort = off;
DO $$
DECLARE
    v record; v_line text; v_plan text;
BEGIN
    FOR v IN
        SELECT * FROM (VALUES
            ('ix_artifact_path', 'relative_path = lab.fn_normalized_path(''G3\s1\raw.dat'') '
                                 'AND storage_root_id = 1'),
            ('ix_artifact_path', 'starts_with(relative_path, ''G3/s1/'') AND storage_root_id = 1'),
            ('ix_artifact_path_lower', 'lower(relative_path) = lower(''G3/S1/raw.dat'') '
                                 'AND storage_root_id = 1'),
            ('ix_artifact_path_lower', 'starts_with(lower(relative_path), lower(''G3/S1/'')) '
                                 'AND storage_root_id = 1'),
            ('ix_artifact_created', 'true ORDER BY created_at DESC, artifact_id LIMIT 5'))
            AS t(index_name, condition)
    LOOP
        v_plan := '';
        FOR v_line IN EXECUTE 'EXPLAIN (COSTS OFF) SELECT * FROM lab.artifact WHERE ' || v.condition LOOP
            v_plan := v_plan || v_line || E'\n';
        END LOOP;
        PERFORM pg_temp.assert(v_plan ~ (v.index_name || '\M'),
            format('%s serves %s: %s', v.index_name, v.condition, v_plan));
    END LOOP;
END;
$$;
ROLLBACK TO SAVEPOINT artifact_indexes;

-- A path prefix is found by index on every version: starts_with stays the
-- answer, and beside it stands the range of text_pattern_ops' own operators,
-- path ~>=~ prefix AND path ~<~ prefix || chr(127). The range changes no
-- answer because every stored path is printable ASCII (the path CHECKs).
-- Rows enough that the planner takes the index by itself (no enable_* is
-- set). The plans are generic ones, of a prefix not known when planning,
-- which starts_with alone serves on no version (checked first). LIKE with a
-- constant prefix, the MCP server's form, has its own range on every version.
SAVEPOINT path_prefix;
SET LOCAL session_replication_role = replica;     -- no parents: the plans only
INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum)
SELECT gen_random_uuid(), 1, 'G' || g % 400 || '/s/f' || g, repeat('a', 64)
FROM generate_series(1, 20000) g;
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                           status)
SELECT 1, 1, 'G' || g % 400 || '/s/f' || g, 1, 1, 'pending' FROM generate_series(1, 20000) g;
-- Paths with the characters a prefix may trip over, the last one (~) too.
INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum)
SELECT gen_random_uuid(), 1, v.p, repeat('b', 64)
FROM (VALUES ('P%q/a'), ('Pxq/a'), ('P_q/a'), ('P q/a'), ('P~/a'), ('P~'), ('P~~~'),
             ('P}/a'), ('Q'), ('~'), ('~~')) v(p);
SET LOCAL session_replication_role = origin;
ANALYZE lab.artifact;
ANALYZE lab.scan_file;

-- Whether the plan of p_sql (one parameter, $1) scans p_index with a range on
-- the path in its index condition.
CREATE FUNCTION pg_temp.ranged(p_sql text, p_value text, p_index text) RETURNS boolean
LANGUAGE plpgsql AS $$
DECLARE v_plan json; v_found boolean;
BEGIN
    EXECUTE 'PREPARE pg_temp_ranged(text) AS ' || p_sql;
    EXECUTE format('EXPLAIN (FORMAT JSON) EXECUTE pg_temp_ranged(%L)', p_value) INTO v_plan;
    DEALLOCATE pg_temp_ranged;
    SELECT EXISTS (
        SELECT 1 FROM jsonb_path_query(v_plan::jsonb, 'strict $.** ? (exists (@."Index Name"))') n
        WHERE n->>'Index Name' = p_index AND n->>'Index Cond' LIKE '%relative_path%~>=~%~<~%')
    INTO v_found;
    RETURN v_found;
END;
$$;

SET LOCAL plan_cache_mode = force_generic_plan;
DO $$
DECLARE
    v record;
    c_range CONSTANT text := 'starts_with(relative_path, $1) AND relative_path ~>=~ $1 '
                             'AND relative_path ~<~ ($1 || chr(127))';
BEGIN
    PERFORM pg_temp.assert(NOT pg_temp.ranged(
        'SELECT * FROM lab.artifact WHERE starts_with(relative_path, $1)', 'G3/s/',
        'ix_artifact_path'), 'starts_with alone has no range in a generic plan');
    FOR v IN
        SELECT * FROM (VALUES
            ('ix_artifact_path', 'lab.artifact WHERE '),
            ('ix_artifact_path', 'lab.artifact WHERE storage_root_id = 1 AND '),
            ('ix_artifact_path', 'lab.artifact_active WHERE '),
            ('ix_artifact_path', 'lab.artifact_version WHERE storage_root_id = 1 AND '),
            ('ix_artifact_path', 'lab.artifact_present WHERE '),
            ('ix_scan_file_path_prefix', 'lab.scan_file WHERE '),
            ('ix_scan_file_path_prefix', 'lab.scan_file_latest WHERE '),
            ('ix_scan_file_path_prefix', 'lab.scan_file_latest WHERE storage_root_id = 1 AND '))
            AS t(index_name, source)
    LOOP
        PERFORM pg_temp.assert(pg_temp.ranged(
            'SELECT * FROM ' || v.source || c_range, 'G3/s/', v.index_name),
            format('%s serves a prefix of %s', v.index_name, v.source));
    END LOOP;
END;
$$;
SET LOCAL plan_cache_mode = auto;
SELECT pg_temp.assert(pg_temp.ranged(
    format($q$SELECT * FROM %s WHERE relative_path LIKE 'G3/s/%%' ESCAPE '\' AND $1 = ''$q$,
           v.source), '', v.index_name), format('%s serves LIKE over %s', v.index_name, v.source))
FROM (VALUES ('lab.artifact_active', 'ix_artifact_path'),
             ('lab.scan_file_latest', 'ix_scan_file_path_prefix')) v(source, index_name);

-- The same rows with the range and without, for every such prefix, the empty
-- one included (every path).
SELECT pg_temp.assert(
           (SELECT array_agg(relative_path ORDER BY artifact_id) FROM lab.artifact
            WHERE starts_with(relative_path, v.p))
           IS NOT DISTINCT FROM
           (SELECT array_agg(relative_path ORDER BY artifact_id) FROM lab.artifact
            WHERE starts_with(relative_path, v.p)
              AND relative_path ~>=~ v.p AND relative_path ~<~ (v.p || chr(127))),
           format('the range changes the answer for the prefix "%s"', v.p))
FROM (VALUES (''), ('P'), ('P%'), ('P_'), ('P '), ('P~'), ('P~~'), ('~'), ('P}'), ('G1'),
             ('G1/'), ('P' || chr(127)), ('P' || chr(233)), ('nothing')) v(p);
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact WHERE starts_with(relative_path, v.p)
        AND relative_path ~>=~ v.p AND relative_path ~<~ (v.p || chr(127))) = v.n,
    format('%s paths begin with "%s"', v.n, v.p))
FROM (VALUES ('P%', 1), ('P_', 1), ('P ', 1), ('P~', 3), ('~', 2)) v(p, n);
ROLLBACK TO SAVEPOINT path_prefix;

-- The log is append-only.
SELECT pg_temp.expect_error('UPDATE lab.artifact_disposition SET note = ''x''', 'append-only log');
SELECT pg_temp.expect_error('DELETE FROM lab.artifact_disposition', 'append-only log');
SELECT pg_temp.expect_error('TRUNCATE lab.artifact_disposition CASCADE', 'not allowed');

-- ===========================================================================
-- Copies (lab.artifact_copy, the copy_of edges of lab.provenance_edge)
-- ===========================================================================
-- c1 a file; c2, c3 its bytes at other paths; c4 other bytes; c6 the same
-- hex under another algorithm.
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path,
                          checksum, checksum_algo)
SELECT v.id::uuid, '00000000-0000-0000-0000-0000000009e1',
       (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), v.path,
       repeat(v.hex, 32), v.algo
FROM (VALUES ('00000000-0000-0000-0000-000000000ac1', 'G3/s1/c/src.dat',    '66', 'sha256'),
             ('00000000-0000-0000-0000-000000000ac2', 'G3/s1/c/copy1.dat',  '66', 'sha256'),
             ('00000000-0000-0000-0000-000000000ac3', 'G3/s1/c/copy2.dat',  '66', 'sha256'),
             ('00000000-0000-0000-0000-000000000ac4', 'G3/s1/c/other.dat',  '77', 'sha256'),
             ('00000000-0000-0000-0000-000000000ac6', 'G3/s1/c/b3.dat',     '66', 'blake3'))
     AS v(id, path, hex, algo);

INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id, note)
VALUES ('00000000-0000-0000-0000-000000000ac2', '00000000-0000-0000-0000-000000000ac1', 'backup');
SELECT pg_temp.assert(
    (SELECT recorded_login FROM lab.artifact_copy
      WHERE artifact_id = '00000000-0000-0000-0000-000000000ac2') = session_user,
    'a copy record carries the login that recorded it');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.provenance_edge
      WHERE edge_type = 'copy_of' AND from_kind = 'artifact' AND to_kind = 'artifact'
        AND from_id = '00000000-0000-0000-0000-000000000ac2'
        AND to_id = '00000000-0000-0000-0000-000000000ac1') = 1,
    'provenance_edge has the copy, from the copy to its source');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-000000000ac2', 'up'))
        = (SELECT count(*) FROM lab.fn_artifact_lineage('00000000-0000-0000-0000-000000000ac3', 'up')),
    'lineage does not follow a copy: a copy is the same bytes, not a step');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact_present
      WHERE artifact_id IN ('00000000-0000-0000-0000-000000000ac1',
                            '00000000-0000-0000-0000-000000000ac2')) = 2,
    'a copy takes nothing away: the source and the copy are both present');

-- Only the same bytes, by the same algorithm, at another place.
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
    VALUES ('00000000-0000-0000-0000-000000000ac4', '00000000-0000-0000-0000-000000000ac1')$q$,
    'a copy has the same bytes');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
    VALUES ('00000000-0000-0000-0000-000000000ac6', '00000000-0000-0000-0000-000000000ac1')$q$,
    'a copy has the same bytes');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
    VALUES ('00000000-0000-0000-0000-000000000ac1', '00000000-0000-0000-0000-000000000ac1')$q$,
    'they describe the same file');
-- A correction of c1 describes c1's file: it is not a copy of it.
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path,
                          checksum, role, supersedes)
SELECT '00000000-0000-0000-0000-000000000bc1', produced_by_event_id, storage_root_id,
       relative_path, checksum, 'derived', artifact_id
FROM lab.artifact WHERE artifact_id = '00000000-0000-0000-0000-000000000ac1';
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
    VALUES ('00000000-0000-0000-0000-000000000bc1', '00000000-0000-0000-0000-000000000ac1')$q$,
    'they describe the same file');

-- A file is a copy of one file, whichever of its rows names it.
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
    VALUES ('00000000-0000-0000-0000-000000000ac2', '00000000-0000-0000-0000-000000000ac3')$q$,
    'already recorded as a copy of artifact 00000000-0000-0000-0000-000000000ac1');
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path,
                          checksum, role, supersedes)
SELECT '00000000-0000-0000-0000-000000000bc2', produced_by_event_id, storage_root_id,
       relative_path, checksum, 'derived', artifact_id
FROM lab.artifact WHERE artifact_id = '00000000-0000-0000-0000-000000000ac2';
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
    VALUES ('00000000-0000-0000-0000-000000000bc2', '00000000-0000-0000-0000-000000000ac3')$q$,
    'already recorded as a copy');

-- A copy of a copy is a copy; a chain that comes back to its start is not.
INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
VALUES ('00000000-0000-0000-0000-000000000ac3', '00000000-0000-0000-0000-000000000bc2');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id)
    VALUES ('00000000-0000-0000-0000-000000000bc1', '00000000-0000-0000-0000-000000000ac3')$q$,
    'through its sources, a copy of the file of');

-- The log is append-only.
SELECT pg_temp.expect_error('UPDATE lab.artifact_copy SET note = ''x''', 'append-only log');
SELECT pg_temp.expect_error('DELETE FROM lab.artifact_copy', 'append-only log');
SELECT pg_temp.expect_error('TRUNCATE lab.artifact_copy CASCADE', 'not allowed');

-- fn_carry_variables onto a row that is not a correction (a copy, a move):
-- p_skip_existing leaves a variable the new row already has as it is. The
-- values are set on ...bc1, the version in force of ...ac1: a value cannot be
-- written to a row a correction replaced, where nothing would read it.
SELECT pg_temp.expect_error($q$
    SELECT lab.fn_set_variable('artifact', '00000000-0000-0000-0000-000000000ac1', 'carry depth',
                               120.50, p_units => 'um')$q$,
    'was corrected by 00000000-0000-0000-0000-000000000bc1');
SELECT lab.fn_set_variable('artifact', '00000000-0000-0000-0000-000000000bc1', 'carry depth', 120.50,
                           p_units => 'um');
SELECT lab.fn_set_variable('artifact', '00000000-0000-0000-0000-000000000bc1', 'carry side',
                           p_text => 'left');
SELECT lab.fn_set_variable('artifact', '00000000-0000-0000-0000-000000000ac4', 'carry side',
                           p_text => 'right');
SELECT pg_temp.assert(
    lab.fn_carry_variables('artifact', '00000000-0000-0000-0000-000000000bc1',
                           '00000000-0000-0000-0000-000000000ac4', p_skip_existing => true) = 1,
    'with p_skip_existing only the variable the new row lacks is carried');
SELECT pg_temp.assert(
    lab.fn_variable_text('artifact', '00000000-0000-0000-0000-000000000ac4', 'carry side') = 'right'
    AND (SELECT value || '|' || to_char(set_at, 'YYYY') || '|' || note FROM lab.variable_current
          WHERE entity_kind = 'artifact' AND entity_id = '00000000-0000-0000-0000-000000000ac4'
            AND variable = 'carry depth')
        = '120.50|' || to_char(now(), 'YYYY') || '|carried forward from 00000000-0000-0000-0000-000000000bc1',
    'the existing value is kept; the carried one keeps its digits and is noted');
SELECT pg_temp.assert(
    lab.fn_carry_variables('artifact', '00000000-0000-0000-0000-000000000bc1',
                           '00000000-0000-0000-0000-000000000ac6') = 2,
    'without it every current value is carried, as for a correction');
SELECT pg_temp.expect_error($q$
    SELECT lab.fn_carry_variables('artifact', '00000000-0000-0000-0000-000000000bc1',
                                  '00000000-0000-0000-0000-000000000ac6', NULL)$q$,
    'p_skip_existing must be true or false');

SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.acquisition_system WHERE code = 'tdt_synapse'),
    'TDT Synapse is a seeded acquisition system');

-- ---------------------------------------------------------------------------
-- Forms: templates, subject forms, entries (observation events)
-- ---------------------------------------------------------------------------
INSERT INTO lab.project (project_id, name)
VALUES ('00000000-0000-0000-0000-0000000000b2', 'second-project');
INSERT INTO lab.subject (subject_id, project_id, sex) VALUES
    ('F1', '00000000-0000-0000-0000-0000000000b1', 'F');

SELECT pg_temp.assert(EXISTS (SELECT 1 FROM lab.event_type WHERE code = 'observation'),
                      'observation is a seeded event type');
SELECT pg_temp.assert(
    (SELECT value_type || '|' || array_to_string(applies_to, ',') FROM lab.variable
      WHERE name = 'entry note') = 'text|event',
    'entry note is a seeded text variable for events');
-- It is reserved: retired or redefined, every entry's note would be refused.
-- The owner (this script) is held to that as well; label and description
-- stay editable. (tests/roles_test.sql: the same for a member.)
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET retired_at = now() WHERE name = 'entry note'$q$,
    'variable entry note is reserved for the note every form entry has');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET value_type = 'number' WHERE name = 'entry note'$q$,
    'entry note is reserved');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET units = 'words' WHERE name = 'entry note'$q$,
    'entry note is reserved');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET applies_to = ARRAY['subject'] WHERE name = 'entry note'$q$,
    'entry note is reserved');
UPDATE lab.variable SET units = '  ', description = 'The note on a form entry.'
WHERE name = 'entry note';
SELECT pg_temp.assert(
    (SELECT description FROM lab.variable WHERE name = 'entry note') = 'The note on a form entry.'
    AND (SELECT units FROM lab.variable WHERE name = 'entry note') IS NULL,
    'the description of entry note may change (blank units are no units)');

-- Number text is accepted only in the one form numeric gives back unchanged.
SELECT pg_temp.assert(
    lab.fn_form_number_ok('1.50') AND lab.fn_form_number_ok('-0.25') AND lab.fn_form_number_ok('0')
    AND lab.fn_form_number_ok('0.000100') AND lab.fn_form_number_ok('1234567890123456789012345')
    AND NOT lab.fn_form_number_ok('1e3') AND NOT lab.fn_form_number_ok('.5')
    AND NOT lab.fn_form_number_ok('+1') AND NOT lab.fn_form_number_ok('007')
    AND NOT lab.fn_form_number_ok('-0') AND NOT lab.fn_form_number_ok('1,5')
    AND NOT lab.fn_form_number_ok(' 1') AND NOT lab.fn_form_number_ok('1.')
    AND NOT lab.fn_form_number_ok('NaN') AND NOT lab.fn_form_number_ok('Infinity'),
    'fn_form_number_ok accepts plain decimals and nothing it would rewrite');
SELECT pg_temp.assert(
    lab.fn_form_integer_ok('12') AND lab.fn_form_integer_ok('-3')
    AND NOT lab.fn_form_integer_ok('1.0') AND NOT lab.fn_form_integer_ok('-0')
    AND NOT lab.fn_form_integer_ok('01'),
    'fn_form_integer_ok accepts whole numbers only');

-- Definition problems: each kind of fault is reported, with its place.
CREATE TEMP TABLE form_bad (def jsonb, pattern text);
INSERT INTO form_bad VALUES
    ('[]', 'must be a JSON object'),
    ('{"format": 2, "sections": [{"fields": [{"widget": "text", "variable": "a"}]}]}', 'must be 1'),
    ('{"format": 1, "sections": []}', 'at least one section'),
    ('{"format": 1, "sections": [{"fields": []}], "colour": "red"}', 'not a key of a form definition'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "heading", "text": "x"}]}]}', 'no field to fill in'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "slider", "variable": "a"}]}]}', 'widget must be one of'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text"}]}]}', 'needs a variable'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "Probe Depth"}]}]}', 'write the variable name as "probe depth"'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "W\u00e9ight"}]}]}', 'words of the ASCII letters a-z'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "\u0130D"}]}]}', 'words of the ASCII letters a-z'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "entry note"}]}]}', 'reserved'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a"}, {"widget": "longtext", "variable": "a"}]}]}', 'already a field'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a", "units": "g"}]}]}', 'takes no units'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "a", "min": 0}]}]}', 'min must be text'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "a", "min": "1e3"}]}]}', 'not a plain decimal number'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "integer", "variable": "a", "max": "1.5"}]}]}', 'not a whole number'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "a", "min": "5", "max": "1"}]}]}', 'min is greater than max'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "choice", "variable": "a"}]}]}', 'needs a list of options'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "choice", "variable": "a", "options": [{"value": "x"}, {"value": "x"}]}]}]}', 'listed twice'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "choice", "variable": "a", "options": [{"value": "=1"}]}]}]}', 'formula'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "yesno", "variable": "a", "options": [{"value": "x"}]}]}]}', 'takes no options'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a", "required": "yes"}]}]}', 'true or false'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "instruction", "variable": "a", "text": "x"}]}]}', 'takes no variable'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "instruction", "text": "x", "body_weight": true}, {"widget": "text", "variable": "a"}]}]}', 'takes no body_weight'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "a", "units": "g", "body_weight": "yes"}]}]}', 'true or false'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a", "body_weight": true}]}]}', 'a text field cannot be the body weight'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "a", "body_weight": true}]}]}', 'needs units g$'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "a", "units": "mg", "body_weight": true}]}]}', 'needs units g$'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "a", "units": "kg", "body_weight": true}]}]}', 'needs units g$'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "a", "units": "g", "body_weight": true}]}, {"fields": [{"widget": "integer", "variable": "b", "units": "g", "body_weight": true}]}]}', 'section 1 field 1 \(a\) is already the body weight'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "session only"}]}]}', 'not defined for events'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "probe depth"}]}]}', 'holds numbers'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "baseline weight", "units": "kg"}]}]}', 'recorded in g, not in kg'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a"}]}], "header": [{"item": "weather"}]}', 'an info item is'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a"}]}], "header": [{"variable": "nope", "source": "subject"}]}', 'variable nope is not defined'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a"}]}], "header": [{"variable": "session only", "source": "subject"}]}', 'applies to session only'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a"}]}], "header": [{"variable": "b", "source": "previous_entry"}]}', 'must be a field of this form'),
    ('{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "a"}]}], "header": [{"item": "sex"}, {"item": "sex"}]}', 'already in the header');
-- 'session only' is a number for sessions alone: strict mode wants it
-- defined for events, non-strict lets publish add that.
SELECT lab.fn_define_variable('session only', 'number', p_applies_to => ARRAY['session']);
SELECT pg_temp.assert(NOT EXISTS (
    SELECT 1 FROM form_bad b
    WHERE NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(b.def, true) p
                      WHERE p.problem ~ b.pattern)),
    'fn_form_definition_problems reports every kind of fault: ' ||
    coalesce((SELECT string_agg(b.pattern, '; ') FROM form_bad b
              WHERE NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(b.def, true) p
                                WHERE p.problem ~ b.pattern)), ''));
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(
    '{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "session only"}]}]}', false)),
    'without p_strict an existing variable not yet defined for events is no problem');
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(
    '{"format": 1, "sections": [{"fields": [
        {"widget": "number", "variable": "body mass", "units": "g", "body_weight": true},
        {"widget": "integer", "variable": "litter mass", "units": "kg", "body_weight": false},
        {"widget": "number", "variable": "pellet mass", "units": "g"}]}]}', false)),
    'one number field in g can be marked as the body weight; false is no mark');

-- Publish: variables defined, versions numbered, an identical definition is
-- not a new version, applies_to grows.
CREATE TEMP TABLE form_def (v integer, def jsonb);
INSERT INTO form_def VALUES (1, $j${"format": 1,
  "header": [{"item": "species"}, {"item": "latest_weight"},
             {"variable": "baseline weight", "source": "subject", "label": "Baseline"},
             {"variable": "probe depth", "source": "previous_entry"}],
  "sections": [{"title": "Recording", "fields": [
      {"widget": "number", "variable": "probe depth", "units": "um", "required": true,
       "min": "0", "max": "6000", "show_previous": true},
      {"widget": "integer", "variable": "trial count"},
      {"widget": "choice", "variable": "hemisphere",
       "options": [{"value": "L", "label": "Left"}, {"value": "R", "label": "Right"}]},
      {"widget": "yesno", "variable": "implant ok", "required": true},
      {"widget": "instruction", "text": "Check the headcap before connecting."}]},
   {"title": "Times", "fields": [
      {"widget": "date", "variable": "surgery date"},
      {"widget": "time", "variable": "start time"},
      {"widget": "datetime", "variable": "fed at"},
      {"widget": "text", "variable": "booth"},
      {"widget": "longtext", "variable": "remarks"}]}]}$j$);
INSERT INTO form_def SELECT 2, jsonb_set(def, '{sections,1,fields}',
    (def #> '{sections,1,fields}') || '[{"widget": "number", "variable": "sound level"}]')
FROM form_def WHERE v = 1;

SELECT pg_temp.assert(
    (SELECT version_number || '|' || is_new FROM lab.fn_publish_form(
        ' Daily  Check ', (SELECT def FROM form_def WHERE v = 1), p_label => 'Daily check',
        p_note => 'first')) = '1|true',
    'the first publication is version 1');
SELECT pg_temp.assert(
    (SELECT label FROM lab.form WHERE name = 'daily check') = 'Daily check'
    AND (SELECT created_login = session_user AND note = 'first' FROM lab.form_version
          WHERE form_name = 'daily check' AND version = 1)
    AND (SELECT value_type || '|' || coalesce(units, '') || '|' || array_to_string(applies_to, ',')
           FROM lab.variable WHERE name = 'trial count') = 'number||event'
    AND (SELECT value_type FROM lab.variable WHERE name = 'hemisphere') = 'text'
    AND (SELECT 'event' = ANY (applies_to) AND 'session' = ANY (applies_to)
           FROM lab.variable WHERE name = 'probe depth'),
    'publishing defines the fields'' variables for events and grows an existing one''s applies_to');
SELECT pg_temp.assert(
    (SELECT version_number || '|' || is_new FROM lab.fn_publish_form(
        'daily check', (SELECT def FROM form_def WHERE v = 1))) = '1|false'
    AND (SELECT count(*) FROM lab.form_version WHERE form_name = 'daily check') = 1,
    'publishing an identical definition appends nothing');
SELECT pg_temp.assert(
    (SELECT version_number || '|' || is_new FROM lab.fn_publish_form(
        'daily check', (SELECT def FROM form_def WHERE v = 2), p_note => 'adds sound level')) = '2|true',
    'a changed definition is the next version');
SELECT pg_temp.expect_error($q$
    SELECT * FROM lab.fn_publish_form('daily check', '{"format": 1, "sections": []}')$q$,
    'definition is not valid');
SELECT pg_temp.expect_error($q$SELECT * FROM lab.fn_publish_form('2 bad', '{}')$q$,
    'not a valid form name');
-- The version policy holds for a raw INSERT too.
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.form_version (form_name, definition) VALUES ('daily check', '{"format": 1}')$q$,
    'definition is not valid');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.form_version (form_name, version, definition)
    SELECT 'daily check', 7, def FROM form_def WHERE v = 1$q$,
    'next version of form daily check is 3');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.form_version (form_name, definition) VALUES ('daily check',
      '{"format": 1, "sections": [{"fields": [{"widget": "text", "variable": "brand new"}]}]}')$q$,
    'variable brand new is not defined');
-- Versions are immutable, the template's name too; its label is not.
SELECT pg_temp.expect_error('UPDATE lab.form_version SET note = ''x''', 'never changed');
SELECT pg_temp.expect_error('DELETE FROM lab.form_version', 'never changed');
SELECT pg_temp.expect_error('TRUNCATE lab.form_version CASCADE', 'not allowed');
SELECT pg_temp.expect_error('UPDATE lab.form SET name = ''other''', 'cannot be renamed');
UPDATE lab.form SET description = 'Before each session' WHERE name = 'daily check';
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.row_history WHERE table_name = 'form' AND row_key = '{"name": "daily check"}') = 1,
    'edits to a template are recorded in row_history');

-- Subject forms: project and version default, one per (subject, project,
-- template), what they are never changes.
SELECT lab.fn_add_subject_form('F1', 'Daily Check', p_form_version => 1) AS sf1 \gset
SELECT lab.fn_add_subject_form('F1', 'daily check', '00000000-0000-0000-0000-0000000000b2') AS sf2 \gset
SELECT pg_temp.assert(
    (SELECT project_id || '|' || form_version FROM lab.subject_form WHERE subject_form_id = :'sf1')
        = '00000000-0000-0000-0000-0000000000b1|1'
    AND (SELECT project_id || '|' || form_version FROM lab.subject_form WHERE subject_form_id = :'sf2')
        = '00000000-0000-0000-0000-0000000000b2|2'
    AND lab.fn_add_subject_form('F1', 'daily check') = :'sf1',
    'a subject form defaults to the subject''s project and the latest version, and is not added twice');
SELECT pg_temp.expect_error($q$SELECT lab.fn_add_subject_form('nobody', 'daily check')$q$, 'does not exist');
SELECT pg_temp.expect_error($q$SELECT lab.fn_add_subject_form('F1', 'no such form')$q$, 'does not exist');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.subject_form (subject_id, form_name) VALUES ('F1', 'daily check')$q$,
    'duplicate key');
SELECT pg_temp.expect_error(format($q$
    UPDATE lab.subject_form SET project_id = '00000000-0000-0000-0000-0000000000b2'
    WHERE subject_form_id = %L$q$, :'sf1'), 'only form_version, notes and retired_at');
SELECT pg_temp.expect_error(format($q$
    UPDATE lab.subject_form SET subject_id = 'G1-renamed' WHERE subject_form_id = %L$q$, :'sf1'),
    'cannot be moved to another subject');
SELECT pg_temp.expect_error(format($q$
    UPDATE lab.subject_form SET form_version = 9 WHERE subject_form_id = %L$q$, :'sf1'),
    'form daily check has no version 9');

-- Entries: inserted, then the same entry again is 'existing' (also with the
-- time sent with another offset and blank values left out); another entry
-- under that id is refused.
CREATE TEMP TABLE obs_vals (k text, v jsonb);
INSERT INTO obs_vals VALUES
    ('first', '{"probe depth": "1350.50", "trial count": "12", "hemisphere": "L", "implant ok": "yes",
                "surgery date": "2026-08-30", "start time": "09:30", "fed at": "2026-11-13T18:00-05:00",
                "booth": "B2", "remarks": "Line one\nline two"}');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f001', :'sf1', '2026-11-14 09:30-05', '2026-11-14 09:30',
    (SELECT v FROM obs_vals WHERE k = 'first'), 'Bright and alert.',
    p_attributes => '{"client": "schema_test"}') = 'inserted',
    'an entry is inserted');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f001', :'sf1', '2026-11-14 14:30Z', '2026-11-14 09:30',
    (SELECT v || '{"sound level": "  "}' FROM obs_vals WHERE k = 'first'), 'Bright and alert.') = 'existing',
    'the same entry sent again is existing, and writes nothing');
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation('00000000-0000-0000-0000-00000000f001', %L,
        '2026-11-14 09:30-05', '2026-11-14 09:30', '{"probe depth": "1351", "implant ok": "yes"}')$q$, :'sf1'),
    'already exists and is not this entry');
SELECT pg_temp.expect_error($q$
    SELECT lab.fn_record_observation('00000000-0000-0000-0000-0000000000e1',
        (SELECT subject_form_id FROM lab.subject_form LIMIT 1), now(), 'x', '{}')$q$,
    'already exists and is not this entry');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.event WHERE event_id = '00000000-0000-0000-0000-00000000f001') = 1
    AND (SELECT count(*) FROM lab.variable_value WHERE event_id = '00000000-0000-0000-0000-00000000f001') = 10,
    'the replay wrote nothing');
SELECT pg_temp.assert(
    (SELECT e.subject_id || '|' || o.form_name || '|' || o.form_version || '|' || o.session_label
            || '|' || e.recorded_login || '|' || (e.attributes->>'client')
            || '|' || length(e.attributes->>'client_digest')
       FROM lab.event e JOIN lab.observation_event o USING (event_id)
      WHERE e.event_id = '00000000-0000-0000-0000-00000000f001')
        = 'F1|daily check|1|2026-11-14 09:30|' || session_user || '|schema_test|64',
    'the entry''s event and detail row record its subject, form, version, label, login and digest');
-- Values are stored as the text typed: numbers exactly, text with its newline.
SELECT pg_temp.assert(
    (SELECT field_values::text || '|' || note FROM lab.observation_active
      WHERE event_id = '00000000-0000-0000-0000-00000000f001')
        = (SELECT v::text FROM obs_vals WHERE k = 'first') || '|Bright and alert.'
    AND (SELECT value_num::text FROM lab.variable_value
          WHERE event_id = '00000000-0000-0000-0000-00000000f001' AND variable = 'probe depth') = '1350.50'
    AND (SELECT entry_id = event_id FROM lab.observation_active
          WHERE event_id = '00000000-0000-0000-0000-00000000f001'),
    'observation_active returns every value as the text stored, and the note');
-- (A read in the statement that calls a write function does not see what the
-- function wrote: the statement's snapshot is older. Hence separate steps.)
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f002', :'sf1', '2026-11-15 09:30-05', '2026-11-15',
    '{"probe depth": "5999.000000000000000000000001", "implant ok": "no"}') = 'inserted',
    'a second entry is inserted');
SELECT pg_temp.assert(
    (SELECT field_values->>'probe depth' FROM lab.observation_active
          WHERE event_id = '00000000-0000-0000-0000-00000000f002') = '5999.000000000000000000000001',
    'a number with more digits than a double holds is stored exactly');

-- Every value rule refuses what it should, with SQLSTATE CLB02.
CREATE TEMP TABLE obs_bad (vals jsonb, note text, label text, pattern text);
INSERT INTO obs_bad VALUES
    ('{"implant ok": "yes"}', NULL, 'x', 'probe depth: is required'),
    ('{"probe depth": "1350", "implant ok": "  "}', NULL, 'x', 'implant ok: is required'),
    ('{"probe depth": 1350, "implant ok": "yes"}', NULL, 'x', 'must be sent as text'),
    ('{"probe depth": "1.35e3", "implant ok": "yes"}', NULL, 'x', 'not a plain decimal number'),
    ('{"probe depth": "-1", "implant ok": "yes"}', NULL, 'x', 'below the minimum, 0'),
    ('{"probe depth": "6000.5", "implant ok": "yes"}', NULL, 'x', 'above the maximum, 6000'),
    ('{"probe depth": "1", "trial count": "1.5", "implant ok": "yes"}', NULL, 'x', 'not a whole number'),
    ('{"probe depth": "1", "hemisphere": "left", "implant ok": "yes"}', NULL, 'x', 'not one of the choices \(L, R\)'),
    ('{"probe depth": "1", "implant ok": "true"}', NULL, 'x', 'not yes or no'),
    ('{"probe depth": "1", "implant ok": "yes", "surgery date": "2026-02-30"}', NULL, 'x', 'not a date'),
    ('{"probe depth": "1", "implant ok": "yes", "start time": "9:30"}', NULL, 'x', 'not a time'),
    ('{"probe depth": "1", "implant ok": "yes", "fed at": "2026-11-13T18:00"}', NULL, 'x', 'UTC offset'),
    ('{"probe depth": "1", "implant ok": "yes", "surgery date": "0026-08-30"}', NULL, 'x', '^CLB02 .*surgery date: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "surgery date": "1989-12-31"}', NULL, 'x', '^CLB02 .*surgery date: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "surgery date": "2200-01-01"}', NULL, 'x', '^CLB02 .*surgery date: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "surgery date": "9999-12-31"}', NULL, 'x', '^CLB02 .*surgery date: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "fed at": "0026-11-13T18:00-05:00"}', NULL, 'x', '^CLB02 .*fed at: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "fed at": "1989-12-31T18:59:59.999999-05:00"}', NULL, 'x', '^CLB02 .*fed at: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "fed at": "1990-01-01T00:59+01:00"}', NULL, 'x', '^CLB02 .*fed at: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "fed at": "2199-12-31T19:00-05:00"}', NULL, 'x', '^CLB02 .*fed at: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "fed at": "2200-01-01T00:00Z"}', NULL, 'x', '^CLB02 .*fed at: must lie from 1990'),
    ('{"probe depth": "1", "implant ok": "yes", "booth": "two\nlines"}', NULL, 'x', 'single line'),
    ('{"probe depth": "1", "implant ok": "yes", "booth": "=HYPERLINK(1)"}', NULL, 'x', 'formula'),
    ('{"probe depth": "1", "implant ok": "yes", "remarks": "@cmd"}', NULL, 'x', 'formula'),
    ('{"probe depth": "1", "implant ok": "yes", "sound level": "60"}', NULL, 'x', 'not a field of form daily check version 1'),
    ('{"probe depth": "1", "implant ok": "yes"}', '=1+1', 'x', 'entry note: starts with'),
    ('{"probe depth": "1", "implant ok": "yes"}', NULL, ' x', 'session label'),
    ('{"probe depth": "1", "implant ok": "yes"}', NULL, '', 'session label'),
    ('[1]', NULL, 'x', 'must be a JSON object');
CREATE FUNCTION pg_temp.obs_error(p_vals jsonb, p_note text, p_label text, p_sf uuid)
RETURNS text LANGUAGE plpgsql AS $$
BEGIN
    PERFORM lab.fn_record_observation(gen_random_uuid(), p_sf, now(), p_label, p_vals, p_note);
    RETURN 'no error';
EXCEPTION WHEN OTHERS THEN
    RETURN SQLSTATE || ' ' || SQLERRM;
END;
$$;
SELECT pg_temp.assert(NOT EXISTS (
    SELECT 1 FROM obs_bad b
    WHERE pg_temp.obs_error(b.vals, b.note, b.label, :'sf1') !~ b.pattern),
    'every value rule refuses what it should: ' ||
    coalesce((SELECT string_agg(b.pattern || ' -> ' || pg_temp.obs_error(b.vals, b.note, b.label, :'sf1'), '; ')
              FROM obs_bad b
              WHERE pg_temp.obs_error(b.vals, b.note, b.label, :'sf1') !~ b.pattern), ''));
SELECT pg_temp.assert(
    pg_temp.obs_error('{"probe depth": "1.35e3", "implant ok": "yes"}', NULL, 'x', :'sf1') LIKE 'CLB02 %',
    'a value problem is SQLSTATE CLB02');
-- The ends of the range of a date and of a date and time field: the first and
-- the last that are taken (lab.fn_date_in_range / fn_time_in_range; a date and
-- time by its instant in UTC, whatever year is written).
SELECT pg_temp.assert(
    lab.fn_form_value_problem(f.field, f.value) IS NULL,
    format('a %s field takes %s', f.field->>'widget', f.value))
FROM (VALUES
    ('{"widget": "date"}'::jsonb, '1990-01-01'),
    ('{"widget": "date"}', '2199-12-31'),
    ('{"widget": "datetime"}', '1990-01-01T00:00Z'),
    ('{"widget": "datetime"}', '1989-12-31T19:00-05:00'),
    ('{"widget": "datetime"}', '2199-12-31T18:59:59.999999-05:00'),
    ('{"widget": "datetime"}', '2200-01-01T00:59+01:00')) f(field, value);
-- So does a time that is not finite or not plausible, named by its field, also
-- on the id of an entry that is stored: to_char of an infinity is NULL, so
-- without this '-infinity' was told 'existing' of an entry at 'infinity'.
DO $do$
DECLARE
    v_sf     uuid := (SELECT subject_form_id FROM lab.observation_event
                      WHERE event_id = '00000000-0000-0000-0000-00000000f001');
    v_id     uuid;
    v_when   timestamptz;
    v_got    text;
    v_detail text;
BEGIN
    FOREACH v_id IN ARRAY ARRAY['00000000-0000-0000-0000-00000000f001', gen_random_uuid()]::uuid[] LOOP
        FOREACH v_when IN ARRAY ARRAY['infinity', '-infinity', '0026-11-14 09:30Z',
                                      '1989-12-31 23:59:59Z', '2200-01-01 00:00Z']::timestamptz[] LOOP
            v_detail := NULL;
            BEGIN
                v_got := lab.fn_record_observation(v_id, v_sf, v_when, 'x',
                                                   '{"probe depth": "1", "implant ok": "yes"}');
            EXCEPTION WHEN OTHERS THEN
                GET STACKED DIAGNOSTICS v_got = RETURNED_SQLSTATE, v_detail = PG_EXCEPTION_DETAIL;
                v_got := v_got || ' ' || SQLERRM;
            END;
            PERFORM pg_temp.assert(
                v_got LIKE 'CLB02 the entry cannot be stored: occurred_at: must lie from 1990-01-01%'
                AND v_detail::jsonb -> 0 ->> 'field' = 'occurred_at'
                AND v_detail::jsonb -> 0 ->> 'problem' LIKE 'must lie from%'
                AND jsonb_array_length(v_detail::jsonb) = 1,
                format('an entry at %s is refused, CLB02: %s', v_when, v_got));
        END LOOP;
    END LOOP;
END
$do$;
-- An entry on a subject form names that form's subject: a raw detail row
-- under another subject's event is refused.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('00000000-0000-0000-0000-00000000f0ff', 'observation', 'G1-renamed', now());
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.observation_event (event_id, subject_form_id, form_name, form_version, session_label)
    VALUES ('00000000-0000-0000-0000-00000000f0ff', %L, 'daily check', 1, 'x')$q$, :'sf1'),
    'belongs to subject F1');
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('00000000-0000-0000-0000-00000000f0fe', 'observation', 'F1', now());
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.observation_event (event_id, subject_form_id, form_name, form_version, session_label)
    VALUES ('00000000-0000-0000-0000-00000000f0fe', %L, 'second form', 1, 'x')$q$, :'sf1'),
    'foreign key');

-- The note is changed without a correction; the history is kept.
SELECT pg_temp.assert(
    lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f001', 'Bright; ate well.') = 'set'
    AND lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f001', 'Bright; ate well.') = 'unchanged',
    'fn_set_entry_note sets a changed note and writes nothing for the same text');
SELECT pg_temp.assert(
    (SELECT note FROM lab.observation_active
          WHERE event_id = '00000000-0000-0000-0000-00000000f001') = 'Bright; ate well.'
    AND (SELECT string_agg(value_text, ' > ' ORDER BY value_id) FROM lab.variable_value
          WHERE event_id = '00000000-0000-0000-0000-00000000f001' AND variable = 'entry note')
        = 'Bright and alert. > Bright; ate well.'
    AND (SELECT bool_and(set_login = session_user) FROM lab.variable_value
          WHERE event_id = '00000000-0000-0000-0000-00000000f001' AND variable = 'entry note'),
    'fn_set_entry_note appends the new note and keeps the old one, under the login');
SELECT pg_temp.assert(
    lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f002', '   ') = 'unchanged'
    AND lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f002', 'tmp') = 'set'
    AND lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f002', '') = 'unset',
    'a blank note clears a note, and is nothing to clear on an entry without one');
SELECT pg_temp.assert(
    (SELECT note IS NULL FROM lab.observation_active
      WHERE event_id = '00000000-0000-0000-0000-00000000f002'),
    'a cleared note is gone');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f001', '@x')$q$,
    'formula');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_note('00000000-0000-0000-0000-0000000000e1', 'x')$q$,
    'not an entry on a form');

-- A correction: same subject form and version; changed values set, cleared
-- values unset, unchanged ones carried with their set_at; tags carried.
SELECT lab.fn_tag('event', '00000000-0000-0000-0000-00000000f001', 'qc:pass');
CREATE TEMP TABLE obs_before AS
SELECT set_at FROM lab.variable_value
WHERE event_id = '00000000-0000-0000-0000-00000000f001' AND variable = 'booth';
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f003', :'sf1', '2026-11-14 09:30-05', '2026-11-14 09:30',
    (SELECT (v - 'hemisphere') || '{"probe depth": "1400", "trial count": ""}' FROM obs_vals WHERE k = 'first'),
    'Bright; ate well.', p_supersedes => '00000000-0000-0000-0000-00000000f001') = 'inserted',
    'a correction is inserted');
SELECT pg_temp.assert(
    (SELECT field_values->>'probe depth' || '|' || coalesce(field_values->>'trial count', 'none')
            || '|' || coalesce(field_values->>'hemisphere', 'none') || '|' || (field_values->>'booth')
            || '|' || note || '|' || form_version || '|' || entry_id
       FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f003')
        = '1400|none|none|B2|Bright; ate well.|1|00000000-0000-0000-0000-00000000f001'
    AND NOT EXISTS (SELECT 1 FROM lab.observation_active
                    WHERE event_id = '00000000-0000-0000-0000-00000000f001'),
    'the correction replaces the entry: changed, cleared and kept values, the note, the version, the entry id');
SELECT pg_temp.assert(
    (SELECT vv.set_at FROM lab.variable_value vv
      WHERE vv.event_id = '00000000-0000-0000-0000-00000000f003' AND vv.variable = 'booth')
        = (SELECT set_at FROM obs_before)
    AND (SELECT count(*) FROM lab.variable_value
          WHERE event_id = '00000000-0000-0000-0000-00000000f003' AND variable = 'booth') = 1
    AND (SELECT string_agg(op, ',' ORDER BY value_id) FROM lab.variable_value
          WHERE event_id = '00000000-0000-0000-0000-00000000f003' AND variable = 'hemisphere') = 'set,unset',
    'an unchanged value keeps its set_at and is not written again; a cleared one is unset');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.tag_current WHERE entity_kind = 'event'
            AND event_id = '00000000-0000-0000-0000-00000000f003' AND tag = 'qc:pass'),
    'the correction carries the entry''s tags');
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation(gen_random_uuid(), %L, now(), 'x',
        '{"probe depth": "1", "implant ok": "yes"}',
        p_supersedes => '00000000-0000-0000-0000-00000000f001')$q$, :'sf1'),
    'already been corrected; its current version is 00000000-0000-0000-0000-00000000f003');
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation(gen_random_uuid(), %L, now(), 'x',
        '{"probe depth": "1", "implant ok": "yes"}',
        p_supersedes => '00000000-0000-0000-0000-00000000f003')$q$, :'sf2'),
    'its correction must be too');
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation(gen_random_uuid(), %L, now(), 'x', '{}',
        p_supersedes => '00000000-0000-0000-0000-0000000000e1')$q$, :'sf1'),
    'not an entry on a form');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f001', 'x')$q$,
    'has been corrected');
-- A correction under the subject form's newer version keeps the entry's own.
UPDATE lab.subject_form SET form_version = 2 WHERE subject_form_id = :'sf1';
SELECT pg_temp.assert(
    (SELECT string_agg(form_version::text, ',') FROM lab.observation_active
      WHERE subject_form_id = :'sf1') = '1,1'
    AND (SELECT count(*) FROM lab.row_history WHERE table_name = 'subject_form') = 1,
    'moving a subject form to a newer version changes no entry and is recorded in row_history');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f004', :'sf1', '2026-11-16 09:30-05', '2026-11-16',
    '{"probe depth": "1500", "implant ok": "yes", "sound level": "65"}') = 'inserted',
    'an entry is inserted under the newer version');
SELECT pg_temp.assert(
    (SELECT form_version FROM lab.observation_active
          WHERE event_id = '00000000-0000-0000-0000-00000000f004') = 2,
    'a new entry uses the subject form''s version');

-- The CSV column order: by form, then by first appearance across versions.
SELECT version_number FROM lab.fn_publish_form('second form', $j${"format": 1, "sections": [{"fields": [
    {"widget": "text", "variable": "booth"}, {"widget": "number", "variable": "pellets"}]}]}$j$);
SELECT lab.fn_add_subject_form('F1', 'second form') AS sf3 \gset
SELECT pg_temp.assert(
    (SELECT string_agg(variable || coalesce('(' || units || ')', ''), ',' ORDER BY column_no)
       FROM lab.fn_subject_project_columns('F1', '00000000-0000-0000-0000-0000000000b1'))
        = 'probe depth(um),trial count,hemisphere,implant ok,surgery date,start time,fed at,booth,'
          'remarks,sound level,pellets',
    'fn_subject_project_columns lists each variable once, form by form, version by version');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.fn_subject_project_columns('F1', '00000000-0000-0000-0000-0000000000b2')) = 10
    AND NOT EXISTS (SELECT 1 FROM lab.fn_subject_project_columns('F1', '00000000-0000-0000-0000-0000000000b1') c
                    WHERE c.variable = 'entry note'),
    'the other project''s subject form, on version 2, has every field; the note is no column');

-- Integrity: a required value unset afterwards is reported; withdrawal hides
-- the entry; an observation event without its detail row is an error.
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                                  WHERE check_name = 'observation_invalid'),
    'valid entries are not reported');
SELECT lab.fn_unset_variable('event', '00000000-0000-0000-0000-00000000f004', 'implant ok');
SELECT lab.fn_set_variable('event', '00000000-0000-0000-0000-00000000f004', 'housing', p_text => 'pair');
SELECT pg_temp.assert(
    (SELECT detail FROM lab.fn_check_integrity()
      WHERE check_name = 'observation_invalid' AND subject = '00000000-0000-0000-0000-00000000f004')
        = 'entry on form daily check version 2: implant ok: is required',
    'observation_invalid reports a required value unset since; other variables are not judged');
SELECT lab.fn_retract('event', '00000000-0000-0000-0000-00000000f004', 'test');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f004')
    AND NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'observation_invalid'),
    'a withdrawn entry is not active and not judged');
-- A withdrawn entry stays withdrawn: its correction would be active, so it is
-- refused whichever way it is written (the forms' function, the general one
-- with the columns carried or given whole, a plain INSERT), and so are a
-- change of its note and of its tags, all with SQLSTATE CLB10 and a beginning
-- no other error has. Nothing is written.
DO $do$
DECLARE
    v_call text;
    v_got  text;
BEGIN
    FOREACH v_call IN ARRAY ARRAY[
        $q$SELECT lab.fn_record_observation(gen_random_uuid(), o.subject_form_id, now(), 'x',
               '{"probe depth": "1", "implant ok": "yes"}', p_supersedes => o.event_id)
           FROM lab.observation_event o WHERE o.event_id = '00000000-0000-0000-0000-00000000f004'$q$,
        $q$SELECT lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f004', 'x')$q$,
        $q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f004', '{}')$q$,
        $q$SELECT lab.fn_supersede_event('00000000-0000-0000-0000-00000000f004')$q$,
        $q$SELECT lab.fn_supersede_event(o.event_id, jsonb_build_object('event_type', 'observation',
               'subject_id', e.subject_id, 'occurred_at', '2026-09-01T10:00:00Z'),
               to_jsonb(o) - 'event_id' - 'event_type', false)
           FROM lab.observation_event o JOIN lab.event e USING (event_id)
           WHERE o.event_id = '00000000-0000-0000-0000-00000000f004'$q$,
        $q$INSERT INTO lab.event (event_type, subject_id, occurred_at, supersedes)
           SELECT event_type, subject_id, occurred_at, event_id FROM lab.event
           WHERE event_id = '00000000-0000-0000-0000-00000000f004'$q$] LOOP
        v_got := 'no error';
        BEGIN
            EXECUTE v_call;
        EXCEPTION WHEN OTHERS THEN
            v_got := SQLSTATE || ' ' || SQLERRM;
        END;
        PERFORM pg_temp.assert(
            v_got LIKE 'CLB10 entry 00000000-0000-0000-0000-00000000f004 has been withdrawn, so %',
            format('a withdrawn entry takes no change: %s -> %s', v_call, v_got));
    END LOOP;
END
$do$;
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.event WHERE supersedes = '00000000-0000-0000-0000-00000000f004')
    AND NOT EXISTS (SELECT 1 FROM lab.observation_active
                    WHERE entry_id = '00000000-0000-0000-0000-00000000f004'),
    'a refused correction of a withdrawn entry wrote nothing, and the entry is not back');
SELECT pg_temp.assert(
    (SELECT count(*) FROM pg_proc WHERE pronamespace = 'lab'::regnamespace
        AND prosrc LIKE '%CLB10%') = 4
    AND (SELECT count(*) FROM pg_proc WHERE pronamespace = 'lab'::regnamespace
        AND prosrc LIKE '%has been withdrawn%') = 4,
    'only the three functions of an entry and the trigger every correction meets raise CLB10, '
    'or say that it has been withdrawn');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'event_missing_detail'
            AND subject = '00000000-0000-0000-0000-00000000f0ff'),
    'an observation event without its detail row is event_missing_detail');

-- Detail rows are append-only like every other.
SELECT pg_temp.expect_error('UPDATE lab.observation_event SET session_label = ''y''', 'append-only');
SELECT pg_temp.expect_error('DELETE FROM lab.observation_event', 'append-only');

-- A subject rename carries the subject forms and entries along.
SELECT lab.fn_rename_subject('F1', 'F1-renamed');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.subject_form WHERE subject_id = 'F1-renamed') = 3
    AND (SELECT count(*) FROM lab.observation_active WHERE subject_id = 'F1-renamed') = 2
    AND (SELECT count(*) FROM lab.fn_subject_project_columns('F1-renamed',
                                  '00000000-0000-0000-0000-0000000000b1')) = 11,
    'a subject rename relabels its subject forms and entries');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f001', :'sf1', '2026-11-14 14:30Z', '2026-11-14 09:30',
    (SELECT v FROM obs_vals WHERE k = 'first'), 'Bright and alert.') = 'existing',
    'an entry stored before a rename is still recognised when it is sent again');

-- ---------------------------------------------------------------------------
-- Forms and tags: the tags a template puts on every entry, the tags chosen
-- for an entry (existing tags only), and changing an entry's tags
-- ---------------------------------------------------------------------------
-- lab.fn_tag_problem: what stops a tag from being put on a kind of entity.
INSERT INTO lab.tag (tag) VALUES ('topic:retired_topic');
UPDATE lab.tag SET retired_at = now() WHERE tag = 'topic:retired_topic';
SELECT pg_temp.assert(
    lab.fn_tag_problem('event', ' Topic:Perceptual_Learning ') IS NULL
    AND lab.fn_tag_problem('event', 'qc:pass') IS NULL
    AND lab.fn_tag_problem('artifact', 'stage:raw') IS NULL
    AND lab.fn_tag_problem('event', 'perceptual learning') ~ 'without spaces'
    AND lab.fn_tag_problem('event', 'a:b:c') ~ 'is not a tag'
    AND lab.fn_tag_problem('event', 'bad-ns:x') ~ 'the namespace, before the colon'
    AND lab.fn_tag_problem('event', 'nosuch:x') ~ 'tag namespace nosuch does not exist'
    AND lab.fn_tag_problem('event', 'cohort:a') ~ 'apply to subject, session only, not to event'
    AND lab.fn_tag_problem('event', 'qc:no_such_value') ~ 'namespace qc has a closed vocabulary \(its values: .*pass.*\)'
    AND lab.fn_tag_problem('event', 'topic:retired_topic') ~ 'is retired'
    AND lab.fn_tag_problem('event', '  ') = 'a tag is required'
    AND lab.fn_tag_problem('planet', 'x') ~ 'entity kind must be',
    'fn_tag_problem accepts a tag that fits and names what is wrong with one that does not');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.tag WHERE tag = 'topic:perceptual_learning'),
    'fn_tag_problem registers nothing');
SELECT pg_temp.assert(
    lab.fn_canonical_tags(ARRAY[' Topic:B ', 'zeta', NULL, '', 'topic:b', 'Alpha']) = ARRAY['tag:alpha', 'tag:zeta', 'topic:b']
    AND lab.fn_canonical_tags(NULL) = '{}'::text[],
    'fn_canonical_tags spells, drops blanks and repeats, and orders');

-- A template's tags: every kind of fault is reported.
CREATE TEMP TABLE form_tag_bad (tags jsonb, pattern text);
INSERT INTO form_tag_bad VALUES
    ('"topic:x"', 'must be a list of tags'),
    ('[1]', 'must be text'),
    ('["perceptual learning"]', 'without spaces'),
    ('["Baseline"]', 'write the tag as "tag:baseline"'),
    ('["cohort:a"]', 'not to event'),
    ('["qc:no_such_value"]', 'closed vocabulary'),
    ('["topic:retired_topic"]', 'is retired'),
    ('["qc:pass", "qc:pass"]', 'is listed twice'),
    ('["qc:pass", "qc:fail"]', 'namespace qc allows one tag on an entry'),
    ('["topic:not_yet_registered"]', 'tag topic:not_yet_registered is not registered');
SELECT pg_temp.assert(NOT EXISTS (
    SELECT 1 FROM form_tag_bad b
    WHERE NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(
                          jsonb_build_object('format', 1, 'tags', b.tags, 'sections',
                              '[{"fields": [{"widget": "text", "variable": "booth"}]}]'::jsonb), true) p
                      WHERE p.problem ~ b.pattern AND p.path ~ '^tag')),
    'fn_form_definition_problems reports every kind of fault in a template''s tags: ' ||
    coalesce((SELECT string_agg(b.pattern, '; ') FROM form_tag_bad b
              WHERE NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(
                          jsonb_build_object('format', 1, 'tags', b.tags, 'sections',
                              '[{"fields": [{"widget": "text", "variable": "booth"}]}]'::jsonb), true) p
                                WHERE p.problem ~ b.pattern AND p.path ~ '^tag')), ''));
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(
    '{"format": 1, "tags": ["topic:not_yet_registered", "qc:pass", "tag:baseline_training"],
      "sections": [{"fields": [{"widget": "text", "variable": "booth"}]}]}', false)),
    'without p_strict a tag new to an open namespace is no problem');

-- Publishing registers the template's new tags; a raw INSERT is held to the
-- strict rule, so it cannot bring in a tag that is not registered.
SELECT pg_temp.assert(
    (SELECT version_number || '|' || is_new FROM lab.fn_publish_form('tagged form', $j${"format": 1,
        "tags": ["topic:perceptual_learning", "tag:baseline_training", "qc:pending"],
        "sections": [{"fields": [{"widget": "number", "variable": "pellets"}]}]}$j$)) = '1|true',
    'a template with tags is published');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.tag WHERE tag IN ('topic:perceptual_learning', 'tag:baseline_training')) = 2
    AND lab.fn_form_tags('tagged form', 1)
        = ARRAY['qc:pending', 'tag:baseline_training', 'topic:perceptual_learning']
    AND lab.fn_form_tags('daily check', 1) = '{}'::text[],
    'publishing registers the template''s tags, and fn_form_tags lists them');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.form_version (form_name, definition) VALUES ('tagged form',
        '{"format": 1, "tags": ["topic:smuggled"],
          "sections": [{"fields": [{"widget": "number", "variable": "pellets"}]}]}')$q$,
    'tag topic:smuggled is not registered');
SELECT pg_temp.expect_error($q$
    SELECT * FROM lab.fn_publish_form('tagged form', '{"format": 1, "tags": ["qc:pass", "qc:fail"],
        "sections": [{"fields": [{"widget": "number", "variable": "pellets"}]}]}')$q$,
    'allows one tag on an entry');

-- A new entry is given the form's tags, also when the client sends none.
SELECT lab.fn_add_subject_form('F1-renamed', 'tagged form') AS sft \gset
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f101', :'sft', '2026-11-20 09:00-05', 'tagged 1',
    '{"pellets": "10"}') = 'inserted', 'an entry on a template with tags is inserted');
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f101')
        = ARRAY['qc:pending', 'tag:baseline_training', 'topic:perceptual_learning']
    AND (SELECT bool_and(note = 'put on every entry by form tagged form version 1'
                         AND applied_login = session_user)
           FROM lab.tag_assignment WHERE event_id = '00000000-0000-0000-0000-00000000f101')
    AND (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f002')
        = '{}'::text[],
    'the entry has the form''s tags, each row saying where it came from; an entry without tags has none');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f101', :'sft', '2026-11-20 14:00Z', 'tagged 1',
    '{"pellets": "10"}') = 'existing', 'an entry sent without tags is recognised when sent again');

-- Tags chosen for the entry: existing tags only, never made on the way.
SELECT lab.fn_register_tag('hardware_issue');
SELECT lab.fn_register_tag('topic:tonotopy');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f102', :'sft', '2026-11-21 09:00-05', 'tagged 2',
    '{"pellets": "12"}', p_tags => ARRAY['Hardware_Issue', 'topic:tonotopy']) = 'inserted',
    'an entry with chosen tags is inserted');
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f102')
        = ARRAY['qc:pending', 'tag:baseline_training', 'tag:hardware_issue', 'topic:perceptual_learning',
                'topic:tonotopy']
    AND (SELECT count(*) FROM lab.tag_assignment
          WHERE event_id = '00000000-0000-0000-0000-00000000f102' AND note IS NULL) = 2,
    'the entry has the form''s tags and the chosen ones');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f102', :'sft', '2026-11-21 09:00-05', 'tagged 2',
    '{"pellets": "12"}', p_tags => ARRAY['topic:tonotopy', '', ' hardware_issue ', 'tag:hardware_issue'])
        = 'existing',
    'the same tags in another spelling and order are the same entry');
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation('00000000-0000-0000-0000-00000000f102', %L, '2026-11-21 09:00-05',
        'tagged 2', '{"pellets": "12"}', p_tags => ARRAY['topic:tonotopy'])$q$, :'sft'),
    'already exists and is not this entry');
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation('00000000-0000-0000-0000-00000000f102', %L, '2026-11-21 09:00-05',
        'tagged 2', '{"pellets": "12"}')$q$, :'sft'),
    'already exists and is not this entry');
CREATE TEMP TABLE entry_tag_bad (tags text[], pattern text);
INSERT INTO entry_tag_bad VALUES
    (ARRAY['never_seen'], 'tags: tag tag:never_seen does not exist: an entry takes existing tags only'),
    (ARRAY['topic:never_seen'], 'tag topic:never_seen does not exist'),
    (ARRAY['hardware issue'], 'without spaces'),
    (ARRAY['cohort:a'], 'not to event'),
    (ARRAY['qc:no_such_value'], 'closed vocabulary'),
    (ARRAY['topic:retired_topic'], 'is retired'),
    (ARRAY['qc:fail'], 'namespace qc allows one tag on an entry, not qc:fail, qc:pending \(the form puts qc:pending on every entry\)');
DO $$
DECLARE
    b record;
    v_sf uuid := (SELECT subject_form_id FROM lab.subject_form
                  WHERE subject_id = 'F1-renamed' AND form_name = 'tagged form');
BEGIN
    FOR b IN SELECT * FROM entry_tag_bad LOOP
        BEGIN
            PERFORM lab.fn_record_observation(gen_random_uuid(), v_sf, now(), 'x', '{"pellets": "1"}',
                                              p_tags => b.tags);
            RAISE EXCEPTION 'ASSERTION FAILED: tags % were accepted', b.tags;
        EXCEPTION WHEN SQLSTATE 'CLB02' THEN
            IF SQLERRM !~ b.pattern THEN
                RAISE EXCEPTION 'ASSERTION FAILED: tags % raised "%", expected /%/', b.tags, SQLERRM, b.pattern;
            END IF;
        END;
    END LOOP;
END;
$$;
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.tag WHERE tag IN ('tag:never_seen', 'topic:never_seen'))
    AND (SELECT count(*) FROM lab.observation_event WHERE subject_form_id = :'sft') = 2,
    'a refused entry is not stored, and no tag was registered for it');

-- A tag of the form retired since is no longer put on new entries.
UPDATE lab.tag SET retired_at = now() WHERE tag = 'tag:baseline_training';
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f103', :'sft', '2026-11-22 09:00-05', 'tagged 3',
    '{"pellets": "14"}', p_tags => '{}') = 'inserted', 'an entry is inserted while a tag of its form is retired');
UPDATE lab.tag SET retired_at = NULL WHERE tag = 'tag:baseline_training';
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f103')
        = ARRAY['qc:pending', 'topic:perceptual_learning'],
    'a retired tag of the form is left out, as a retired tag cannot be assigned');

-- Changing an entry's tags afterwards: chosen tags are added and removed,
-- the form's stay, the policy of each namespace holds.
INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, open_vocabulary, applies_to)
VALUES ('phase', 'mutable', 'single', true, ARRAY['event']);
SELECT lab.fn_register_tag(t) FROM unnest(ARRAY['phase:early', 'phase:late', 'condition:lesion',
                                                'condition:sham']) t;
SELECT pg_temp.assert(
    lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f102', ARRAY['topic:tonotopy', 'phase:early'])
        = 'changed', 'fn_set_entry_tags changes an entry''s tags');
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f102')
        = ARRAY['phase:early', 'qc:pending', 'tag:baseline_training', 'topic:perceptual_learning',
                'topic:tonotopy']
    AND (SELECT string_agg(op, ',' ORDER BY assignment_id) FROM lab.tag_assignment
          WHERE event_id = '00000000-0000-0000-0000-00000000f102' AND tag = 'tag:hardware_issue') = 'add,remove',
    'a tag left out is removed, a chosen one added, the form''s tags stay');
SELECT pg_temp.assert(
    lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f102', ARRAY['phase:early', 'Topic:Tonotopy'])
        = 'unchanged'
    AND (SELECT count(*) FROM lab.tag_assignment
          WHERE event_id = '00000000-0000-0000-0000-00000000f102') = 7,
    'the same tags again change nothing and write nothing');
SELECT pg_temp.assert(
    lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f102',
                          ARRAY['phase:late', 'topic:tonotopy', 'condition:lesion']) = 'changed',
    'a single-valued tag is replaced by another value, an immutable one added');
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f102')
        = ARRAY['condition:lesion', 'phase:late', 'qc:pending', 'tag:baseline_training',
                'topic:perceptual_learning', 'topic:tonotopy'],
    'the entry has the new value of the single-valued namespace');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f102',
    ARRAY['phase:late', 'topic:tonotopy'])$q$,
    'condition:lesion cannot be removed: tag namespace condition is immutable');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f102',
    ARRAY['condition:sham', 'phase:late', 'topic:tonotopy'])$q$,
    'condition:lesion cannot be removed');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f102',
    ARRAY['condition:lesion', 'phase:late', 'phase:early'])$q$,
    'namespace phase allows one tag on an entry, not phase:early, phase:late');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f102',
    ARRAY['condition:lesion', 'brand_new'])$q$,
    'tag tag:brand_new does not exist: an entry takes existing tags only');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f102',
    ARRAY['condition:lesion', 'qc:fail'])$q$,
    'the form puts qc:pending on every entry');
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f102')
        = ARRAY['condition:lesion', 'phase:late', 'qc:pending', 'tag:baseline_training',
                'topic:perceptual_learning', 'topic:tonotopy'],
    'a refused change of tags writes nothing');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-0000000000e1', '{}')$q$,
    'is not an entry on a form');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f001', '{}')$q$,
    'has been corrected');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_tags('00000000-0000-0000-0000-00000000f004', '{}')$q$,
    'has been withdrawn');

-- A correction carries the entry's tags; with tags of its own it is then
-- given exactly those beside the form's. A tag carried and then removed is
-- not a tag that was not carried forward.
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation('00000000-0000-0000-0000-00000000f104', %L, '2026-11-21 09:00-05',
        'tagged 2', '{"pellets": "13"}', p_supersedes => '00000000-0000-0000-0000-00000000f102',
        p_tags => ARRAY['topic:tonotopy'])$q$, :'sft'),
    'condition:lesion cannot be removed');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.event WHERE event_id = '00000000-0000-0000-0000-00000000f104'),
    'a correction whose tags are refused is not stored');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f104', :'sft', '2026-11-21 09:00-05', 'tagged 2',
    '{"pellets": "13"}', p_supersedes => '00000000-0000-0000-0000-00000000f102',
    p_tags => ARRAY['condition:lesion', 'tag:hardware_issue']) = 'inserted',
    'a correction with tags of its own is inserted');
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f104')
        = ARRAY['condition:lesion', 'qc:pending', 'tag:baseline_training', 'tag:hardware_issue',
                'topic:perceptual_learning']
    AND (SELECT note FROM lab.tag_assignment WHERE event_id = '00000000-0000-0000-0000-00000000f104'
          AND tag = 'phase:late' AND op = 'remove')
        = 'changed in the correction of 00000000-0000-0000-0000-00000000f102'
    AND NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'tag_not_carried_forward'
                    AND subject = '00000000-0000-0000-0000-00000000f104'),
    'the correction has the form''s tags and its own; what it dropped was carried, then removed');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f105', :'sft', '2026-11-21 09:00-05', 'tagged 2',
    '{"pellets": "14"}', p_supersedes => '00000000-0000-0000-0000-00000000f104') = 'inserted',
    'a correction without tags of its own is inserted');
SELECT pg_temp.assert(
    (SELECT tags FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f105')
        = ARRAY['condition:lesion', 'qc:pending', 'tag:baseline_training', 'tag:hardware_issue',
                'topic:perceptual_learning'],
    'a correction without tags of its own carries the entry''s tags unchanged');

-- ---------------------------------------------------------------------------
-- Forms: what a published version binds, a correction under a variable
-- retired since, the spreadsheet-formula rule, numbers too long to store
-- ---------------------------------------------------------------------------
INSERT INTO lab.project (project_id, name)
VALUES ('00000000-0000-0000-0000-0000000000b3', 'forms-rules-project');
INSERT INTO lab.subject (subject_id, project_id)
VALUES ('F7', '00000000-0000-0000-0000-0000000000b3');
SELECT version_number FROM lab.fn_publish_form('rules check', $j${"format": 1, "sections": [{"fields": [
    {"widget": "number", "variable": "rules mass", "units": "g"},
    {"widget": "integer", "variable": "rules count"},
    {"widget": "text", "variable": "rules comment"},
    {"widget": "number", "variable": "rules depth", "units": "um"}]}]}$j$);
SELECT lab.fn_add_subject_form('F7', 'rules check') AS sfr \gset

-- A published version binds the variables of its fields: their type and
-- units are frozen, and applies_to may only grow, before any value is
-- stored. Label and description stay editable, and a variable no version
-- binds and with no value is not frozen.
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.variable_value
                WHERE variable IN ('rules mass', 'rules count', 'rules comment')),
    'the variables of the rules form have no value yet');
SELECT pg_temp.expect_error($q$UPDATE lab.variable SET units = 'kg' WHERE name = 'rules mass'$q$,
    'variable rules mass is bound to a field of form rules check version 1, so its value type '
    'and units are frozen');
SELECT pg_temp.expect_error($q$UPDATE lab.variable SET units = NULL WHERE name = 'rules mass'$q$,
    'bound to a field of form rules check');
SELECT pg_temp.expect_error($q$UPDATE lab.variable SET units = 'g' WHERE name = 'rules count'$q$,
    'bound to a field of form rules check');
SELECT pg_temp.expect_error($q$UPDATE lab.variable SET value_type = 'text' WHERE name = 'rules count'$q$,
    'bound to a field of form rules check');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.variable SET applies_to = ARRAY['session'] WHERE name = 'rules comment'$q$,
    'bound to a field of form rules check');
UPDATE lab.variable SET label = 'Mass', description = 'on the scale' WHERE name = 'rules mass';
UPDATE lab.variable SET applies_to = applies_to || 'session'::text WHERE name = 'rules comment';
SELECT lab.fn_define_variable('rules unbound', 'number', 'um');
UPDATE lab.variable SET units = 'mm' WHERE name = 'rules unbound';
SELECT pg_temp.assert(
    (SELECT label || '|' || units FROM lab.variable WHERE name = 'rules mass') = 'Mass|g'
    AND (SELECT array_to_string(applies_to, ',') FROM lab.variable WHERE name = 'rules comment')
        = 'event,session'
    AND (SELECT units FROM lab.variable WHERE name = 'rules unbound') = 'mm',
    'a bound variable''s label changes and its applies_to grows; an unbound one without values '
    'can still change its units');

-- Should a bound variable's units or type differ all the same (here with the
-- guard turned off, as a load could), an entry on the field is refused,
-- CLB02, and the entries stored before are reported.
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f201', :'sfr', '2026-11-22 09:00-05', 'day 1',
    '{"rules mass": "250", "rules count": "3", "rules depth": "1.50", "rules comment": "ok"}') = 'inserted',
    'an entry on the rules form is inserted');
ALTER TABLE lab.variable DISABLE TRIGGER trg_variable_guard;
UPDATE lab.variable SET units = 'kg' WHERE name = 'rules mass';
UPDATE lab.variable SET value_type = 'text' WHERE name = 'rules count';
ALTER TABLE lab.variable ENABLE TRIGGER trg_variable_guard;
SELECT pg_temp.assert(
    pg_temp.obs_error('{"rules mass": "250"}', NULL, 'day 2', :'sfr')
        ~ '^CLB02 .*rules mass: variable rules mass is recorded in kg, not in g'
    AND pg_temp.obs_error('{"rules count": "3"}', NULL, 'day 2', :'sfr')
        ~ '^CLB02 .*rules count: variable rules count holds text, so it cannot be a integer field',
    'an entry on a field whose variable''s units or type are not the field''s is refused, CLB02');
SELECT pg_temp.assert(
    (SELECT detail FROM lab.fn_check_integrity()
      WHERE check_name = 'observation_invalid' AND subject = '00000000-0000-0000-0000-00000000f201')
        = 'entry on form rules check version 1: rules count: variable rules count holds text, so it '
          'cannot be a integer field; rules mass: variable rules mass is recorded in kg, not in g',
    'observation_invalid reports an entry whose variables no longer hold what its fields say');
ALTER TABLE lab.variable DISABLE TRIGGER trg_variable_guard;
UPDATE lab.variable SET units = 'g' WHERE name = 'rules mass';
UPDATE lab.variable SET value_type = 'number' WHERE name = 'rules count';
ALTER TABLE lab.variable ENABLE TRIGGER trg_variable_guard;

-- A correction may keep the value of a variable retired since: the value is
-- carried, not written again. A changed value of it, or the same value in a
-- new entry, is a new value and is refused. (The guard refuses to retire the
-- variable while a form in use stores a field under it: turned off here, and
-- the state is reported.)
SELECT pg_temp.expect_error($q$UPDATE lab.variable SET retired_at = now() WHERE name = 'rules depth'$q$,
    'variable rules depth cannot be retired: form rules check stores a field under it, and '
    '1 subject form uses it \(version 1\)');
ALTER TABLE lab.variable DISABLE TRIGGER trg_variable_guard;
UPDATE lab.variable SET retired_at = now() WHERE name = 'rules depth';
ALTER TABLE lab.variable ENABLE TRIGGER trg_variable_guard;
SELECT pg_temp.assert(
    (SELECT subject || '|' || detail FROM lab.fn_check_integrity() WHERE check_name = 'form_variable_retired')
        = 'rules check version 1|the variable rules depth is retired, but 1 subject form(s) in use '
          'have a field stored under it, so entries with that field are refused',
    'form_variable_retired reports a form in use with a field under a retired variable');
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f202', :'sfr', '2026-11-22 09:00-05', 'day 1',
    '{"rules mass": "250", "rules count": "3", "rules depth": "1.50", "rules comment": "fixed"}',
    p_supersedes => '00000000-0000-0000-0000-00000000f201') = 'inserted',
    'a correction keeps an unchanged value of a variable retired since');
SELECT pg_temp.assert(
    (SELECT (field_values->>'rules depth') || '|' || (field_values->>'rules comment')
       FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f202') = '1.50|fixed'
    AND (SELECT string_agg(op || ' ' || coalesce(value_num::text, ''), ',' ORDER BY value_id)
           FROM lab.variable_value
          WHERE event_id = '00000000-0000-0000-0000-00000000f202' AND variable = 'rules depth') = 'set 1.50',
    'the retired variable''s value is carried, once, and not written again');
SELECT pg_temp.expect_error(format($q$
    SELECT lab.fn_record_observation(gen_random_uuid(), %L, '2026-11-22 09:00-05', 'day 1',
        '{"rules mass": "250", "rules depth": "1.75"}',
        p_supersedes => '00000000-0000-0000-0000-00000000f202')$q$, :'sfr'),
    'rules depth: its variable has been retired and takes no new values');
SELECT pg_temp.assert(
    pg_temp.obs_error('{"rules depth": "1.50"}', NULL, 'day 3', :'sfr')
        ~ '^CLB02 .*rules depth: its variable has been retired',
    'a new entry is refused the retired variable, also with the value another entry holds');
UPDATE lab.variable SET retired_at = NULL WHERE name = 'rules depth';
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'form_variable_retired'),
    'form_variable_retired is empty once the variable is back in use');

-- ---------------------------------------------------------------------------
-- Forms: a template changed while it is in use
-- ---------------------------------------------------------------------------
INSERT INTO lab.project (project_id, name)
VALUES ('00000000-0000-0000-0000-0000000000b4', 'forms-versions-project');
INSERT INTO lab.subject (subject_id, project_id) VALUES
    ('F8', '00000000-0000-0000-0000-0000000000b4'), ('F9', '00000000-0000-0000-0000-0000000000b4');
CREATE TEMP TABLE fv_def (v integer, def jsonb);
INSERT INTO fv_def VALUES
(1, $j${"format": 1, "tags": ["tag:fv_daily"], "sections": [{"title": "Check", "fields": [
    {"widget": "number", "variable": "fv weight", "label": "Weight", "units": "g", "body_weight": true},
    {"widget": "choice", "variable": "fv coat", "label": "Coat", "options": [{"value": "good"}, {"value": "poor"}]},
    {"widget": "choice", "variable": "fv sedation", "label": "Sedation",
     "options": [{"value": "1", "label": "light"}, {"value": "2", "label": "deep"}]},
    {"widget": "text", "variable": "fv remark", "label": "Remark"}]}]}$j$),
(2, $j${"format": 1, "header": [{"item": "sex"}], "sections": [{"title": "Check", "fields": [
    {"widget": "number", "variable": "fv weight", "label": "Weight", "units": "g", "min": "0"},
    {"widget": "choice", "variable": "fv coat condition", "label": "Coat", "options": [{"value": "good"}]},
    {"widget": "choice", "variable": "fv sedation", "label": "Sedation", "required": true,
     "options": [{"value": "1", "label": "light"}, {"value": "2", "label": "mild"}, {"value": "3", "label": "deep"}]},
    {"widget": "number", "variable": "fv pupil", "label": "Pupil", "units": "mm", "min": "0", "max": "9"}]}]}$j$),
(3, $j${"format": 1, "header": [{"item": "sex"}], "sections": [{"title": "Check", "fields": [
    {"widget": "number", "variable": "fv weight", "label": "Weight", "units": "g", "min": "0"},
    {"widget": "choice", "variable": "fv coat condition", "label": "Coat", "options": [{"value": "good"}]},
    {"widget": "number", "variable": "fv pupil", "label": "Pupil size", "units": "mm", "min": "0", "max": "12"},
    {"widget": "text", "variable": "fv observer"}]}]}$j$);

-- A publication names the version it was made from: another published since is
-- CLB12 and nothing is written, not even the label; the very definition that
-- is there already is no conflict; 0 is "there is no such template yet".
SELECT pg_temp.assert(
    (SELECT version_number || '|' || is_new || '|' || label_changed FROM lab.fn_publish_form(
        'fv check', (SELECT def FROM fv_def WHERE v = 1), p_label => 'FV', p_expect_version => 0)) = '1|true|false'
    AND (SELECT version_number || '|' || is_new FROM lab.fn_publish_form(
        'fv check', (SELECT def FROM fv_def WHERE v = 1), p_expect_version => 0)) = '1|false',
    'a new template is published naming 0, and sent again it is there already');
SELECT lab.fn_add_subject_form('F8', 'fv check') AS fvsf \gset
SELECT lab.fn_add_subject_form('F9', 'fv check') AS fvsf9 \gset
SELECT pg_temp.assert((SELECT version_number FROM lab.fn_publish_form(
    'fv check', (SELECT def FROM fv_def WHERE v = 2), p_expect_version => 1)) = 2, 'version 2 is published');
DO $$
BEGIN
    PERFORM * FROM lab.fn_publish_form('fv check', (SELECT def FROM fv_def WHERE v = 3),
                                       p_label => 'Mine', p_expect_version => 1);
    RAISE EXCEPTION 'ASSERTION FAILED: a definition made from an older version was published';
EXCEPTION WHEN SQLSTATE 'CLB12' THEN
    PERFORM pg_temp.assert(SQLERRM ~ '^form fv check has version 2 by now \(this definition was made from version 1\)',
                           'a publication from an older version is CLB12: ' || SQLERRM);
END $$;
SELECT pg_temp.assert((SELECT label FROM lab.form WHERE name = 'fv check') = 'FV'
    AND (SELECT max(version) FROM lab.form_version WHERE form_name = 'fv check') = 2
    AND NOT EXISTS (SELECT 1 FROM lab.variable WHERE name = 'fv observer'),
    'a refused publication writes nothing');
SELECT pg_temp.assert(
    (SELECT version_number || '|' || is_new || '|' || label_changed || '|' || description_changed
     FROM lab.fn_publish_form('fv check', (SELECT def FROM fv_def WHERE v = 2), p_label => 'FV check',
                              p_description => '')) = '2|false|true|false',
    'what a publication without a new version changed is reported');

-- The one comparison of two versions.
SELECT pg_temp.assert(
    (SELECT string_agg(change || coalesce(' ' || variable, '') || coalesce(' ' || value, '')
                       || CASE WHEN asks THEN '!' ELSE '' END, ', ' ORDER BY ord)
     FROM lab.fn_form_changes('fv check', 1, (SELECT def FROM fv_def WHERE v = 2)))
    = 'minimum fv weight, field_rebound fv coat condition, option_removed fv coat condition poor, '
      'required fv sedation, option_relabelled fv sedation 2!, option_added fv sedation 3, '
      'field_added fv pupil, field_removed fv remark, body_weight_removed fv weight!, tag_removed, header',
    'fn_form_changes lists every difference: '
    || (SELECT string_agg(change || coalesce(' ' || variable, '') || coalesce(' ' || value, ''), ', ' ORDER BY ord)
        FROM lab.fn_form_changes('fv check', 1, (SELECT def FROM fv_def WHERE v = 2))));
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_form_changes('fv check', 2, (SELECT def FROM fv_def WHERE v = 2)))
    AND NOT EXISTS (SELECT 1 FROM lab.fn_form_changes('fv check', 0, (SELECT def FROM fv_def WHERE v = 2))),
    'the same definition, and a template with no version before, have no changes');
-- a value removed in one version and used again in a later one is found
SELECT version_number FROM lab.fn_publish_form('fv check', (SELECT def FROM fv_def WHERE v = 3), p_expect_version => 2);
SELECT pg_temp.assert(
    (SELECT version_number FROM lab.fn_publish_form('fv codes', '{"format": 1, "sections": [{"fields": [
        {"widget": "choice", "variable": "fv code", "options": [{"value": "a"}, {"value": "b", "label": "blue"}]}]}]}')) = 1
    AND (SELECT version_number FROM lab.fn_publish_form('fv codes', '{"format": 1, "sections": [{"fields": [
        {"widget": "choice", "variable": "fv code", "options": [{"value": "a"}]}]}]}')) = 2,
    'two versions of a coded choice');
SELECT pg_temp.assert(
    (SELECT string_agg(change || asks || '|' || was || '|' || now, ',') FROM lab.fn_form_changes('fv codes', 2,
        '{"format": 1, "sections": [{"fields": [{"widget": "choice", "variable": "fv code",
          "options": [{"value": "a"}, {"value": "b", "label": "black"}]}]}]}')) = 'option_relabelledtrue|blue|black',
    'a value used again with another label after a version without it is a relabelling');

-- A new entry on a version the subject form has used, and on no other. The
-- version is part of the digest.
UPDATE lab.subject_form SET form_version = 3 WHERE subject_form_id = :'fvsf';
SELECT pg_temp.assert(lab.fn_record_observation('00000000-0000-0000-0000-00000000f301', :'fvsf',
        '2026-11-20 09:00-05', 'v1 entry', '{"fv weight": "70.10", "fv coat": "poor", "fv remark": "calm"}',
        p_form_version => 1) = 'inserted', 'the entry is stored');
SELECT pg_temp.assert(lab.fn_record_observation('00000000-0000-0000-0000-00000000f301', :'fvsf',
        '2026-11-20 09:00-05', 'v1 entry', '{"fv weight": "70.10", "fv coat": "poor", "fv remark": "calm"}',
        p_form_version => 1) = 'existing',
    'the entry is stored');
SELECT pg_temp.assert((SELECT form_version || '|' || (field_values->>'fv coat') || '|' || array_to_string(tags, ',')
         FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f301') = '1|poor|tag:fv_daily',
    'an entry is put on a version its subject form has used, with that version''s tags, once');
SELECT pg_temp.expect_error(format($q$SELECT lab.fn_record_observation('00000000-0000-0000-0000-00000000f301', %L,
        '2026-11-20 09:00-05', 'v1 entry', '{"fv weight": "70.10", "fv coat": "poor", "fv remark": "calm"}')$q$, :'fvsf'),
    'already exists and is not this entry');
SELECT pg_temp.expect_error(format($q$SELECT lab.fn_record_observation(gen_random_uuid(), %L,
        '2026-11-20 09:00-05', 'x', '{}', p_form_version => 2)$q$, :'fvsf'),
    'this subject form has never used version 2 of form fv check');
SELECT pg_temp.expect_error(format($q$SELECT lab.fn_record_observation(gen_random_uuid(), %L,
        '2026-11-20 09:00-05', 'x', '{}', p_form_version => 9)$q$, :'fvsf'),
    'this subject form has never used version 9 of form fv check');

-- Fields added since: filled in by a correction, on the entry's own version.
SELECT pg_temp.assert(
    (SELECT string_agg(variable || ' v' || form_version || ' ' || label, ', ' ORDER BY field_no)
     FROM lab.fn_form_later_fields('fv check', 1))
        = 'fv coat condition v3 Coat, fv pupil v3 Pupil size, fv observer v3 fv observer'
    AND NOT EXISTS (SELECT 1 FROM lab.fn_form_later_fields('fv check', 3)),
    'the fields later versions added, each as its newest version has it');
SELECT pg_temp.assert(
    (SELECT string_agg(field || ': ' || problem, '; ') FROM lab.fn_added_value_problems('fv check', 1,
        '{"fv pupil": "13", "fv observer": null, "fv weight": "3", "nope": "1", "fv coat condition": 1}'))
    ~ ('^fv coat condition: must be sent as text .*; fv pupil: 13 is above the maximum, 12; '
       'fv weight: is not a field that a version of form fv check after version 1 added; nope: is not a field'),
    'an added value is held to the later version''s field, and only such a field takes one');
SELECT pg_temp.expect_error(format($q$SELECT lab.fn_record_observation(gen_random_uuid(), %L,
        '2026-11-20 09:00-05', 'x', '{}', p_added_values => '{"fv pupil": "3"}')$q$, :'fvsf'),
    'only a correction fills in fields that were added after its version');
SELECT pg_temp.assert(lab.fn_record_observation('00000000-0000-0000-0000-00000000f302', :'fvsf',
        '2026-11-20 09:00-05', 'v1 entry', '{"fv weight": "70.10", "fv coat": "poor"}',
        p_supersedes => '00000000-0000-0000-0000-00000000f301',
        p_added_values => '{"fv pupil": "3.10", "fv observer": "Member A"}') = 'inserted',
    'the entry is stored');
SELECT pg_temp.assert((SELECT form_version || '|' || field_values::text FROM lab.observation_active
         WHERE event_id = '00000000-0000-0000-0000-00000000f302')
        = '1|{"fv coat": "poor", "fv pupil": "3.10", "fv weight": "70.10", "fv observer": "Member A"}',
    'a correction fills in later fields as typed, and the entry keeps its version');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'observation_invalid'),
    'values for fields the entry''s version lacks are no integrity problem');
-- not named: kept; null: cleared, and the two are different corrections
SELECT pg_temp.assert(lab.fn_record_observation('00000000-0000-0000-0000-00000000f303', :'fvsf',
        '2026-11-20 09:00-05', 'v1 entry', '{"fv weight": "70.10", "fv coat": "good"}',
        p_supersedes => '00000000-0000-0000-0000-00000000f302',
        p_added_values => '{"fv observer": null}') = 'inserted',
    'the entry is stored');
SELECT pg_temp.assert((SELECT field_values::text FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f303')
        = '{"fv coat": "good", "fv pupil": "3.10", "fv weight": "70.10"}',
    'an added value not named is kept, one named null is cleared');
SELECT pg_temp.expect_error(format($q$SELECT lab.fn_record_observation('00000000-0000-0000-0000-00000000f303', %L,
        '2026-11-20 09:00-05', 'v1 entry', '{"fv weight": "70.10", "fv coat": "good"}',
        p_supersedes => '00000000-0000-0000-0000-00000000f302')$q$, :'fvsf'),
    'already exists and is not this entry');
-- moved back to version 1, the CSV keeps the column of the value filled in
UPDATE lab.subject_form SET form_version = 1 WHERE subject_form_id = :'fvsf';
SELECT pg_temp.assert(
    (SELECT string_agg(variable, ', ' ORDER BY column_no)
     FROM lab.fn_subject_project_columns('F8', '00000000-0000-0000-0000-0000000000b4'))
        = 'fv weight, fv coat, fv sedation, fv remark, fv pupil, fv observer',
    'the CSV has a column for every field that has been given a value');

-- A variable of a form in use is not retired; once no subject form in use has
-- it, it may be, and then none comes back onto such a version.
SELECT pg_temp.expect_error($q$UPDATE lab.variable SET retired_at = now() WHERE name = 'fv remark'$q$,
    'form fv check stores a field under it, and 2 subject forms use it \(version 1\)');
UPDATE lab.subject_form SET form_version = 3 WHERE form_name = 'fv check';
UPDATE lab.variable SET retired_at = now() WHERE name = 'fv remark';
SELECT pg_temp.expect_error(format('UPDATE lab.subject_form SET form_version = 1 WHERE subject_form_id = %L', :'fvsf'),
    'version 1 of form fv check stores a field under a retired variable \(fv remark\)');
UPDATE lab.subject_form SET retired_at = now(), form_version = 1 WHERE subject_form_id = :'fvsf';
SELECT pg_temp.expect_error(format('UPDATE lab.subject_form SET retired_at = NULL WHERE subject_form_id = %L', :'fvsf'),
    'stores a field under a retired variable');
UPDATE lab.subject_form SET retired_at = NULL, form_version = 3 WHERE subject_form_id = :'fvsf';
SELECT pg_temp.expect_error($q$INSERT INTO lab.subject_form (subject_id, project_id, form_name, form_version)
    VALUES ('F9', '00000000-0000-0000-0000-0000000000b3', 'fv check', 1)$q$, 'stores a field under a retired variable');
UPDATE lab.variable SET retired_at = NULL WHERE name = 'fv remark';

-- The spreadsheet-formula rule (lab.fn_formula_problem): a text that starts
-- with "=", "@", a tab or a carriage return, or with "+" or "-" and is not a
-- plain number, is refused -- as a text value, an option, the note or the
-- session label -- and never rewritten.
SELECT pg_temp.assert(
    lab.fn_formula_problem('=1') ~ '^starts with "=", which a spreadsheet opening the CSV would run as a formula'
    AND lab.fn_formula_problem('@x') ~ '^starts with "@",'
    AND lab.fn_formula_problem(E'\tx') ~ '^starts with a tab,'
    AND lab.fn_formula_problem(E'\rx') ~ '^starts with a carriage return,'
    AND lab.fn_formula_problem('+1') ~ '^starts with "\+" and is not a plain number,'
    AND lab.fn_formula_problem('-x') ~ '^starts with "-" and is not a plain number,'
    AND lab.fn_formula_problem('-') IS NOT NULL AND lab.fn_formula_problem('+') IS NOT NULL
    AND lab.fn_formula_problem('-0') IS NOT NULL AND lab.fn_formula_problem('-1e3') IS NOT NULL
    AND lab.fn_formula_problem('-3') IS NULL AND lab.fn_formula_problem('-0.25') IS NULL
    AND lab.fn_formula_problem('x=1') IS NULL AND lab.fn_formula_problem(' =1') IS NULL
    AND lab.fn_formula_problem(E'x\t') IS NULL AND lab.fn_formula_problem(E'\nx') IS NULL
    AND lab.fn_formula_problem('3-1') IS NULL AND lab.fn_formula_problem('') IS NULL
    AND lab.fn_formula_problem(NULL) IS NULL,
    'fn_formula_problem refuses "=", "@", tab, carriage return, and "+" or "-" before anything '
    'but a plain number');
CREATE TEMP TABLE rules_bad (vals jsonb, note text, label text, pattern text);
INSERT INTO rules_bad VALUES
    ('{"rules comment": "+1"}', NULL, 'x', 'rules comment: starts with "\+" and is not a plain number'),
    ('{"rules comment": "-x"}', NULL, 'x', 'rules comment: starts with "-" and is not a plain number'),
    (jsonb_build_object('rules comment', E'\tx'), NULL, 'x', 'rules comment: starts with a tab'),
    ('{"rules comment": "@x"}', NULL, 'x', 'rules comment: starts with "@"'),
    ('{"rules comment": "x"}', '+x', 'x', 'entry note: starts with "\+"'),
    ('{"rules comment": "x"}', '-', 'x', 'entry note: starts with "-"'),
    ('{"rules comment": "x"}', E'\rx', 'x', 'entry note: starts with a carriage return'),
    ('{"rules comment": "x"}', E'\tx', 'x', 'entry note: starts with a tab'),
    ('{"rules comment": "x"}', NULL, '=x', 'session label: starts with "="'),
    ('{"rules comment": "x"}', NULL, '@x', 'session label: starts with "@"'),
    ('{"rules comment": "x"}', NULL, '+1', 'session label: starts with "\+"'),
    ('{"rules comment": "x"}', NULL, '-x', 'session label: starts with "-"'),
    ('{"rules comment": "x"}', NULL, E'\tx', 'session label: starts with a tab'),
    ('{"rules comment": "x"}', NULL, E'\rx', 'session label: starts with a carriage return');
SELECT pg_temp.assert(NOT EXISTS (
    SELECT 1 FROM rules_bad b
    WHERE pg_temp.obs_error(b.vals, b.note, b.label, :'sfr') !~ ('^CLB02 .*' || b.pattern)),
    'the formula rule refuses text values, the note and the session label: ' ||
    coalesce((SELECT string_agg(b.pattern || ' -> ' || pg_temp.obs_error(b.vals, b.note, b.label, :'sfr'), '; ')
              FROM rules_bad b
              WHERE pg_temp.obs_error(b.vals, b.note, b.label, :'sfr') !~ ('^CLB02 .*' || b.pattern)), ''));
SELECT pg_temp.assert(lab.fn_record_observation(
    '00000000-0000-0000-0000-00000000f203', :'sfr', '2026-11-23 09:00-05', '-3',
    '{"rules comment": "-0.25"}', '-12') = 'inserted',
    'a text that is a plain negative number is no formula');
SELECT pg_temp.assert(
    (SELECT session_label || '|' || (field_values->>'rules comment') || '|' || note
       FROM lab.observation_active WHERE event_id = '00000000-0000-0000-0000-00000000f203') = '-3|-0.25|-12',
    'it is stored as typed');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f203', '+x')$q$,
    'the note starts with "\+" and is not a plain number, which a spreadsheet');
SELECT pg_temp.expect_error($q$SELECT lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f203', E'\tx')$q$,
    'the note starts with a tab');
SELECT pg_temp.assert(lab.fn_set_entry_note('00000000-0000-0000-0000-00000000f203', '-5') = 'set',
    'a note that is a plain negative number is set');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.fn_form_definition_problems($j${"format": 1, "sections": [{"fields": [
        {"widget": "choice", "variable": "a", "options": [{"value": "+1"}]}]}]}$j$) p
            WHERE p.problem ~ '^option "\+1" starts with "\+" and is not a plain number')
    AND EXISTS (SELECT 1 FROM lab.fn_form_definition_problems(jsonb_build_object('format', 1,
        'sections', jsonb_build_array(jsonb_build_object('fields', jsonb_build_array(jsonb_build_object(
            'widget', 'choice', 'variable', 'a',
            'options', jsonb_build_array(jsonb_build_object('value', E'\tx')))))))) p
            WHERE p.problem ~ 'starts with a tab')
    AND NOT EXISTS (SELECT 1 FROM lab.fn_form_definition_problems($j${"format": 1, "sections": [{"fields": [
        {"widget": "choice", "variable": "a",
         "options": [{"value": "-1"}, {"value": "0"}, {"value": "1"}]}]}]}$j$)),
    'a choice option is held to the formula rule; -1 is an option like any number');

-- A number with more digits than numeric holds (131072 before the point,
-- 16383 after) is not a number that can be stored: false, never an error,
-- and an entry with one is refused like any other bad number.
SELECT pg_temp.assert(
    lab.fn_form_number_ok(repeat('9', 131072)) AND lab.fn_form_number_ok('0.' || repeat('1', 16383))
    AND lab.fn_form_number_ok('-' || repeat('9', 131072) || '.' || repeat('1', 16383))
    AND NOT lab.fn_form_number_ok(repeat('9', 131073)) AND NOT lab.fn_form_number_ok(repeat('9', 140000))
    AND NOT lab.fn_form_number_ok('0.' || repeat('1', 16384))
    AND NOT lab.fn_form_number_ok('0.' || repeat('1', 17000))
    AND lab.fn_form_integer_ok(repeat('9', 131072)) AND lab.fn_form_integer_ok('-' || repeat('9', 131072))
    AND NOT lab.fn_form_integer_ok(repeat('9', 131073)) AND NOT lab.fn_form_integer_ok(repeat('9', 140000)),
    'fn_form_number_ok and fn_form_integer_ok are false for numbers too long to store');
SELECT pg_temp.assert(
    pg_temp.obs_error(jsonb_build_object('rules mass', '0.' || repeat('1', 17000)), NULL, 'x', :'sfr')
        ~ '^CLB02 .*rules mass: "0\.1+" is not a plain decimal number'
    AND pg_temp.obs_error(jsonb_build_object('rules count', repeat('9', 140000)), NULL, 'x', :'sfr')
        ~ '^CLB02 .*rules count: "9+" is not a whole number',
    'an entry with a number too long to store is refused, CLB02, not a numeric overflow');

-- ===========================================================================
-- Searching listed directories (lab.scan_layout, scan_directory, scan_run,
-- scan_run_result, scan_file; lab.fn_scan_status)
-- ===========================================================================
-- Fixture at this point: one directory ('append-only-fixture' on nas-test,
-- 'off') with one run, its result and one file in the scan memory. Everything
-- below is on two storage roots of its own.
INSERT INTO lab.storage_root (name) VALUES ('nas-scan'), ('nas-scan-2');

CREATE FUNCTION pg_temp.scan_root(p_root text DEFAULT 'nas-scan') RETURNS smallint
LANGUAGE sql STABLE AS $$
    SELECT root_id FROM lab.storage_root WHERE name = p_root;
$$;
-- The id of a directory, by its path.
CREATE FUNCTION pg_temp.scan_dir(p_path text, p_root text DEFAULT 'nas-scan') RETURNS integer
LANGUAGE sql STABLE AS $$
    SELECT scan_directory_id FROM lab.scan_directory
    WHERE storage_root_id = pg_temp.scan_root(p_root) AND relative_path = p_path;
$$;
-- Add a directory with the settings the policy tests do not care about.
CREATE FUNCTION pg_temp.scan_add(p_path text, p_mode text DEFAULT 'register',
                                 p_root text DEFAULT 'nas-scan') RETURNS integer
LANGUAGE sql AS $$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                    scan_interval_min, mode)
    VALUES (pg_temp.scan_root(p_root), p_path, 'epsych', 'America/New_York', 1440, p_mode)
    RETURNING scan_directory_id;
$$;
-- Record a run of a directory, with its result when an outcome is given.
CREATE FUNCTION pg_temp.scan_ran(p_path text, p_due timestamptz, p_started timestamptz,
                                 p_outcome text DEFAULT NULL, p_finished timestamptz DEFAULT NULL,
                                 p_command text DEFAULT 'run') RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE v_run bigint;
BEGIN
    INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at, started_at)
    VALUES (pg_temp.scan_dir(p_path), p_command, 'register', p_due, p_started)
    RETURNING scan_run_id INTO v_run;
    IF p_outcome IS NOT NULL THEN
        INSERT INTO lab.scan_run_result (scan_run_id, outcome, finished_at)
        VALUES (v_run, p_outcome, p_finished);
    END IF;
    RETURN v_run;
END;
$$;
-- Put a directory's mode_changed_at at a fixed instant, as if its mode had
-- last changed then. Only the database sets that column, so this goes around
-- the trigger that keeps it, the way the rows of an earlier day would be
-- loaded.
CREATE FUNCTION pg_temp.scan_mode_changed(p_path text, p_at timestamptz) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    ALTER TABLE lab.scan_directory DISABLE TRIGGER trg_scan_directory_policy;
    UPDATE lab.scan_directory SET mode_changed_at = p_at
    WHERE scan_directory_id = pg_temp.scan_dir(p_path);
    ALTER TABLE lab.scan_directory ENABLE TRIGGER trg_scan_directory_policy;
END;
$$;
-- The schedule of one directory at a fixed instant.
CREATE FUNCTION pg_temp.sched(p_path text, p_now timestamptz) RETURNS lab.scan_directory_status
LANGUAGE sql STABLE AS $$
    SELECT s.* FROM lab.fn_scan_status(p_now) s
    WHERE s.scan_directory_id = pg_temp.scan_dir(p_path);
$$;
-- Minutes of [p_from, p_to) in which a directory's window is open.
CREATE FUNCTION pg_temp.open_minutes(p_path text, p_from timestamptz, p_to timestamptz)
RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT count(*) FROM generate_series(p_from, p_to - make_interval(mins => 1),
                                         make_interval(mins => 1)) g(t)
    WHERE lab.fn_scan_window_open(pg_temp.scan_dir(p_path), g.t);
$$;

SELECT pg_temp.assert(
    (SELECT string_agg(code, ',' ORDER BY code) FROM lab.scan_layout) = 'epsych,intan',
    'the two layouts checked on the lab''s files are seeded');
-- 'openephys' is a module of the tool without its row: it cannot be chosen until
-- the owner adds the row.
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (pg_temp.scan_root(), 'openephys_files/Data', 'openephys', 'UTC', 60)$q$,
    'violates foreign key constraint');

-- ---------------------------------------------------------------------------
-- A directory: what its columns accept
-- ---------------------------------------------------------------------------
-- The path is normalised like a session's; the creator is stamped; the
-- defaults are a day's wait and 'report'.
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, created_login)
VALUES (pg_temp.scan_root(), ' epsych_files\Data ', 'epsych', 'America/New_York', 1440, 'someone_else');
SELECT pg_temp.assert(
    (SELECT relative_path || '|' || mode || '|' || min_age_min || '|' || created_login || '|' || created_by
            || '|' || (window_start IS NULL AND window_end IS NULL AND pair_with IS NULL)
     FROM lab.scan_directory WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data'))
    = 'epsych_files/Data|report|1440|' || session_user || '|00000000-0000-0000-0000-0000000000a1|true',
    'a directory: path normalised, defaults report / 1440, login stamped whatever is sent, '
    'person defaulted from the login');
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, min_age_min, mode, created_by,
                                window_start, window_end, rig, notes)
VALUES (pg_temp.scan_root(), '.hidden/a..b/ok', 'intan', 'UTC', 527040, 0, 'off',
        '00000000-0000-0000-0000-0000000000a2', '23:59', '00:00', 'RIG3', 'limits'),
       (pg_temp.scan_root(), 'interval-one', 'intan', 'UTC', 1, 0, 'off', NULL, NULL, NULL, NULL, NULL);
SELECT pg_temp.assert(
    (SELECT created_by FROM lab.scan_directory
      WHERE scan_directory_id = pg_temp.scan_dir('.hidden/a..b/ok'))
    = '00000000-0000-0000-0000-0000000000a2',
    'the limits of interval and minimum age are accepted; a named creator is kept; '
    'a dot inside a name is not a dot segment');

SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (pg_temp.scan_root(), %L, 'epsych', 'UTC', 60)$q$, v.path), 'scan_directory_path_ck')
FROM (VALUES (''), ('   '), (E'\t\r\n'), ('/abs/Data'), ('\\nas\share'), ('C:/Data'), ('c:\Data'),
             ('a/../b'), ('../a'), ('a/..'), ('.'), ('./'), ('a /'),
             (E'Data/r\u00e9c'), ('Data/a*'), ('Data/a"b')) AS v(path);
-- What normalizing repairs is written as the one spelling ('a/./b', 'a//b',
-- 'a/b/', './a/b', 'a\b\' and 'a/b<TAB>' are 'a/b'), so the nesting rule
-- compares directories, not spellings.
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min, mode)
VALUES (pg_temp.scan_root(), E'spell\\./ing//dir/.\t', 'epsych', 'UTC', 60, 'off');
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.scan_directory WHERE relative_path = 'spell/ing/dir'),
    'a directory''s path is normalized: backslash, ''.'' segments, ''//'', white space at an end');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_directory (storage_root_id, layout, time_zone, scan_interval_min)
    VALUES (pg_temp.scan_root(), 'epsych', 'UTC', 60)$q$, 'null value in column "relative_path"');
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (pg_temp.scan_root(), 'limits/interval', 'epsych', 'UTC', %s)$q$, v.n), 'scan_directory_interval_ck')
FROM (VALUES (0), (-5), (527041)) AS v(n);
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min, min_age_min)
    VALUES (pg_temp.scan_root(), 'limits/age', 'epsych', 'UTC', 60, -1)$q$, 'scan_directory_min_age_ck');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min, mode)
    VALUES (pg_temp.scan_root(), 'limits/mode', 'epsych', 'UTC', 60, 'on')$q$, 'scan_directory_mode_ck');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (pg_temp.scan_root(), 'limits/layout', 'no_such_layout', 'UTC', 60)$q$, 'scan_directory_layout_fkey');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (-1, 'limits/root', 'epsych', 'UTC', 60)$q$, 'scan_directory_storage_root_id_fkey');
-- The window: both or neither, unequal, whole minutes before 24:00.
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                    scan_interval_min, window_start, window_end)
    VALUES (pg_temp.scan_root(), 'limits/window', 'epsych', 'UTC', 60, %L, %L)$q$, v.s, v.e),
    'scan_directory_window_ck')
FROM (VALUES ('22:00', NULL), (NULL, '06:00'), ('22:00', '22:00'), ('24:00', '06:00'),
             ('22:00', '24:00'), ('22:00:30', '06:00'), ('22:00', '06:00:00.5')) AS v(s, e);
-- The time zone: a name the server knows, spelled as it is there.
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone, scan_interval_min)
    VALUES (pg_temp.scan_root(), 'limits/zone', 'epsych', %L, 60)$q$, v.tz),
    'is not a time zone name this server knows')
FROM (VALUES ('EDT'), ('america/new_york'), ('-05'), ('America/New_York '), ('Mars/Olympus'), ('')) AS v(tz);
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, scan_interval_min)
    VALUES (pg_temp.scan_root(), 'limits/zone', 'epsych', 60)$q$, 'null value in column "time_zone"');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.scan_directory WHERE relative_path LIKE 'limits/%'),
    'no refused directory was stored');

-- ---------------------------------------------------------------------------
-- No two searched directories on one root are equal or nested
-- ---------------------------------------------------------------------------
-- epsych_files/Data is 'report'. Equal, inside and around it are refused, in
-- any case.
SELECT pg_temp.expect_error(format($q$SELECT pg_temp.scan_add(%L)$q$, v.path),
    'scan directory [0-9]+ \(epsych_files/Data\) is the same directory, contains it or lies inside it')
FROM (VALUES ('epsych_files/Data'), ('EPSYCH_FILES/DATA'), ('epsych_files/Data/SUBJ-ID-1'),
             ('Epsych_Files/data/subj/deeper'), ('epsych_files'), ('EPSYCH_files')) AS v(path);
SELECT pg_temp.expect_error($q$SELECT pg_temp.scan_add('epsych_files/data', 'report')$q$,
                            'cannot be searched: scan directory [0-9]+ \(epsych_files/Data\)');
DO $$
DECLARE v_state text; v_hint text;
BEGIN
    BEGIN
        PERFORM pg_temp.scan_add('epsych_files/Data/inner');
    EXCEPTION WHEN OTHERS THEN
        GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE, v_hint = PG_EXCEPTION_HINT;
    END;
    PERFORM pg_temp.assert(v_state = '23P01' AND v_hint ~ 'Turn one of them off',
                           'an overlap is an exclusion_violation with a HINT');
END;
$$;
-- Not nested: siblings whose names only start the same, two paths that a
-- LIKE pattern would match because '_' is its wildcard (one that would lie
-- inside, one that would contain), and the same path on another root.
SELECT pg_temp.scan_add('epsych_files/Database');
SELECT pg_temp.scan_add('epsych_files/Dat');
SELECT pg_temp.scan_add('epsychXfiles/Data/SUBJ-ID-1');
SELECT pg_temp.scan_add('epsych_file_');
SELECT pg_temp.scan_add('epsych_files/Data/SUBJ-ID-1', 'register', 'nas-scan-2');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.scan_directory
      WHERE mode <> 'off' AND storage_root_id IN (pg_temp.scan_root(), pg_temp.scan_root('nas-scan-2'))) = 6,
    'siblings, paths that only a LIKE wildcard would match, and another root are not nested');
-- A directory that is 'off' takes no part, whichever of the two it is; it
-- cannot be turned on while the other is.
SELECT pg_temp.scan_add('epsych_files/Data/SUBJ-ID-2', 'off');
SELECT pg_temp.scan_add('EPSYCH_FILES/DATA', 'off');
SELECT pg_temp.scan_add('epsych_files', 'off');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET mode = 'report'
    WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data/SUBJ-ID-2')$q$,
    '\(epsych_files/Data\) is the same directory, contains it or lies inside it');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET mode = 'register'
    WHERE scan_directory_id = pg_temp.scan_dir('EPSYCH_FILES/DATA')$q$, '\(epsych_files/Data\) is the same');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET mode = 'register'
    WHERE scan_directory_id = pg_temp.scan_dir('epsych_files')$q$, '\(epsych_files/Data\) is the same');
-- Moving a searched directory into another is refused like adding it there.
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET relative_path = 'epsych_files/Data/moved'
    WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Dat')$q$, '\(epsych_files/Data\) is the same');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET storage_root_id = pg_temp.scan_root()
    WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data/SUBJ-ID-1', 'nas-scan-2')$q$,
    '\(epsych_files/Data\) is the same');
-- Replacing a directory: turn it off, and the inner one can be turned on.
UPDATE lab.scan_directory SET mode = 'off' WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data');
UPDATE lab.scan_directory SET mode = 'report'
WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data/SUBJ-ID-2');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET mode = 'report'
    WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data')$q$,
    '\(epsych_files/Data/SUBJ-ID-2\) is the same');
UPDATE lab.scan_directory SET mode = 'off'
WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data/SUBJ-ID-2');
UPDATE lab.scan_directory SET mode = 'report' WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'scan_directory_overlap'),
    'the list the policy accepted has no overlap to report');

-- pair_with names another directory on the same storage root.
SELECT pg_temp.scan_add('intan_files/Data');
UPDATE lab.scan_directory SET pair_with = pg_temp.scan_dir('epsych_files/Data'), layout = 'intan'
WHERE scan_directory_id = pg_temp.scan_dir('intan_files/Data');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET pair_with = scan_directory_id
    WHERE scan_directory_id = pg_temp.scan_dir('intan_files/Data')$q$, 'scan_directory_pair_ck');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory
    SET pair_with = pg_temp.scan_dir('epsych_files/Data/SUBJ-ID-1', 'nas-scan-2')
    WHERE scan_directory_id = pg_temp.scan_dir('intan_files/Data')$q$, 'scan_directory_pair_fk');
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET pair_with = -1
    WHERE scan_directory_id = pg_temp.scan_dir('intan_files/Data')$q$, 'scan_directory_pair_fk');
SELECT pg_temp.expect_error($q$DELETE FROM lab.scan_directory
    WHERE scan_directory_id = pg_temp.scan_dir('epsych_files/Data')$q$, 'scan_directory_pair_fk');

-- ---------------------------------------------------------------------------
-- Edits are recorded; what a run was made under is frozen by the run
-- ---------------------------------------------------------------------------
-- Before its first run every setting of a directory can change.
SELECT pg_temp.scan_add('before-run/a');
UPDATE lab.scan_directory
   SET relative_path = 'before-run\b', layout = 'intan', time_zone = 'UTC',
       storage_root_id = pg_temp.scan_root('nas-scan-2')
 WHERE scan_directory_id = pg_temp.scan_dir('before-run/a');
UPDATE lab.scan_directory SET notes = NULL                       -- no-op: not logged
 WHERE scan_directory_id = pg_temp.scan_dir('before-run/b', 'nas-scan-2');
SELECT pg_temp.assert(
    (SELECT count(*) || '|' || min(operation) || '|' || min(old_row ->> 'relative_path') || '>'
            || min(new_row ->> 'relative_path') || '|' || min(changed_by)
     FROM lab.row_history
     WHERE table_name = 'scan_directory'
       AND row_key = jsonb_build_object('scan_directory_id', pg_temp.scan_dir('before-run/b', 'nas-scan-2')))
    = '1|UPDATE|before-run/a>before-run/b|' || session_user,
    'before its first run a directory''s root, path, layout and zone can change; the edit '
    'is in row_history, a no-op is not');
-- The key and the creator never change, run or no run.
SELECT pg_temp.expect_error(format($q$UPDATE lab.scan_directory SET %s
    WHERE scan_directory_id = pg_temp.scan_dir('before-run/b', 'nas-scan-2')$q$, v.assignment),
    'never change')
FROM (VALUES ('created_at = now() + interval ''1 day'''), ('created_by = NULL'),
             ('created_login = ''someone_else'''), ('scan_directory_id = DEFAULT')) AS v(assignment);
-- A directory with no run can be deleted, and the deletion is recorded.
DELETE FROM lab.scan_directory WHERE scan_directory_id = pg_temp.scan_dir('before-run/b', 'nas-scan-2');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.row_history
      WHERE table_name = 'scan_directory' AND operation = 'DELETE'
        AND old_row ->> 'relative_path' = 'before-run/b') = 1,
    'deleting a directory that was never searched is recorded in row_history');
UPDATE lab.scan_layout SET label = 'Intan RHX (traditional format)' WHERE code = 'intan';
SELECT pg_temp.assert(
    (SELECT row_key ->> 'code' FROM lab.row_history WHERE table_name = 'scan_layout') = 'intan',
    'an edit of a layout is recorded in row_history');

-- A run, even one with no result yet, freezes root, path, layout and zone.
SELECT pg_temp.scan_add('frozen/Data');
INSERT INTO lab.scan_run (scan_directory_id, command, mode, run_login, host, tool_version)
VALUES (pg_temp.scan_dir('frozen/Data'), 'apply', 'report', 'someone_else', 'rig3-pc', '1.0.0');
SELECT pg_temp.assert(
    (SELECT run_login || '|' || (due_at IS NULL) || '|' || (started_at >= now())
     FROM lab.scan_run WHERE scan_directory_id = pg_temp.scan_dir('frozen/Data'))
    = session_user || '|true|true'
    AND NOT EXISTS (SELECT 1 FROM lab.scan_run WHERE run_login IS DISTINCT FROM session_user)
    AND NOT EXISTS (SELECT 1 FROM lab.scan_directory WHERE created_login IS DISTINCT FROM session_user),
    'run_login and created_login hold session_user whatever the client sends; started_at is '
    'the database clock');
SELECT pg_temp.expect_error(format($q$UPDATE lab.scan_directory SET %s
    WHERE scan_directory_id = pg_temp.scan_dir('frozen/Data')$q$, v.assignment),
    'has been searched: its storage root, path, layout and time zone can no longer change')
FROM (VALUES ('relative_path = ''frozen/Elsewhere'''), ('relative_path = ''FROZEN/DATA'''),
             ('layout = ''intan'''), ('time_zone = ''UTC'''),
             ('storage_root_id = pg_temp.scan_root(''nas-scan-2'')')) AS v(assignment);
-- Everything else stays editable, and writing a frozen column unchanged (or
-- in a spelling the normalisation undoes) is no change.
UPDATE lab.scan_directory
   SET rig = 'RIG3', notes = 'edited after a run', scan_interval_min = 60, min_age_min = 30,
       window_start = '22:00', window_end = '06:00', mode = 'off', pair_with = NULL,
       relative_path = 'frozen\Data', layout = 'epsych', time_zone = 'America/New_York'
 WHERE scan_directory_id = pg_temp.scan_dir('frozen/Data');
SELECT pg_temp.assert(
    (SELECT rig || '|' || scan_interval_min || '|' || min_age_min || '|' || window_start || '|' || mode
     FROM lab.scan_directory WHERE scan_directory_id = pg_temp.scan_dir('frozen/Data'))
    = 'RIG3|60|30|22:00:00|off',
    'after a run the other settings of a directory can still be edited');
SELECT pg_temp.expect_error($q$DELETE FROM lab.scan_directory
    WHERE scan_directory_id = pg_temp.scan_dir('frozen/Data')$q$, 'scan_run_scan_directory_id_fkey');
-- Replaced, as the HINT says: turned off, and another added at the new path.
SELECT pg_temp.scan_add('frozen/Elsewhere');

-- mode_changed_at is the database's: the time the row was added, whatever
-- the client sends, and then the time of each change of mode.
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, mode, mode_changed_at)
VALUES (pg_temp.scan_root(), 'mode/changes', 'epsych', 'UTC', 60, 'off', '2000-01-01 00:00Z');
SELECT pg_temp.assert(
    (SELECT mode_changed_at = now() AND created_at = now() FROM lab.scan_directory
      WHERE scan_directory_id = pg_temp.scan_dir('mode/changes'))
    AND NOT EXISTS (SELECT 1 FROM lab.scan_directory WHERE mode_changed_at <> now()),
    'mode_changed_at is the time the row was added, whatever the client sends');
-- As if the row had been added on 1 May 2026.
SELECT pg_temp.scan_mode_changed('mode/changes', '2026-05-01 00:00Z');
-- An edit that leaves mode alone leaves it, also when it writes mode again;
-- a client cannot set it.
UPDATE lab.scan_directory SET notes = 'edited', scan_interval_min = 30, mode = 'off'
WHERE scan_directory_id = pg_temp.scan_dir('mode/changes');
SELECT pg_temp.assert(
    (SELECT mode_changed_at = '2026-05-01 00:00Z' AND notes = 'edited' FROM lab.scan_directory
      WHERE scan_directory_id = pg_temp.scan_dir('mode/changes')),
    'an edit that does not change mode leaves mode_changed_at');
SELECT pg_temp.expect_error(format($q$UPDATE lab.scan_directory SET %s
    WHERE scan_directory_id = pg_temp.scan_dir('mode/changes')$q$, v.assignment),
    'mode_changed_at is kept by the database and cannot be set')
FROM (VALUES ('mode_changed_at = now()'), ('mode_changed_at = ''2000-01-01 00:00Z'', notes = ''x'''),
             ('mode_changed_at = DEFAULT')) AS v(assignment);
-- A change of mode sets it, again whatever the client sends, and the edit is
-- in row_history with both times.
UPDATE lab.scan_directory SET mode = 'report', mode_changed_at = '2000-01-01 00:00Z'
WHERE scan_directory_id = pg_temp.scan_dir('mode/changes');
SELECT pg_temp.assert(
    (SELECT mode_changed_at = now() AND mode = 'report' FROM lab.scan_directory
      WHERE scan_directory_id = pg_temp.scan_dir('mode/changes'))
    AND (SELECT (h.old_row ->> 'mode') || '>' || (h.new_row ->> 'mode') || '|'
                || ((h.old_row ->> 'mode_changed_at')::timestamptz = '2026-05-01 00:00Z') || '|'
                || ((h.new_row ->> 'mode_changed_at')::timestamptz = now())
         FROM lab.row_history h
         WHERE h.table_name = 'scan_directory'
           AND h.row_key = jsonb_build_object('scan_directory_id', pg_temp.scan_dir('mode/changes'))
         ORDER BY h.history_id DESC LIMIT 1) = 'off>report|true|true',
    'a change of mode sets mode_changed_at to now, whatever the client sends; the edit is '
    'in row_history');
SELECT pg_temp.scan_mode_changed('mode/changes', '2026-05-01 00:00Z');
UPDATE lab.scan_directory SET mode = 'register'
WHERE scan_directory_id = pg_temp.scan_dir('mode/changes');
UPDATE lab.scan_directory SET mode = 'off'
WHERE scan_directory_id = pg_temp.scan_dir('mode/changes');
SELECT pg_temp.assert(
    (SELECT mode_changed_at = now() FROM lab.scan_directory
      WHERE scan_directory_id = pg_temp.scan_dir('mode/changes')),
    'every change of mode sets mode_changed_at: report to register, and to off');

-- ---------------------------------------------------------------------------
-- Runs and results: what their columns accept
-- ---------------------------------------------------------------------------
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run (scan_directory_id, command, mode)
    VALUES (pg_temp.scan_dir('frozen/Data'), 'scan', 'report')$q$, 'scan_run_command_ck');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run (scan_directory_id, command, mode)
    VALUES (pg_temp.scan_dir('frozen/Data'), 'run', 'off')$q$, 'scan_run_mode_ck');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run (scan_directory_id, command, mode)
    VALUES (-1, 'run', 'report')$q$, 'scan_run_scan_directory_id_fkey');
-- Only a 'run' answers a scheduled time, and never one that has not come.
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at)
    VALUES (pg_temp.scan_dir('frozen/Data'), 'apply', 'report', now())$q$, 'scan_run_due_ck');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at)
    VALUES (pg_temp.scan_dir('frozen/Data'), 'run', 'report', now() + interval '1 hour')$q$,
    'scan_run_due_ck');
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at, started_at)
    VALUES (pg_temp.scan_dir('frozen/Data'), 'run', 'report', '2026-06-01 02:00:01Z', '2026-06-01 02:00Z')$q$,
    'scan_run_due_ck');
INSERT INTO lab.scan_run (scan_directory_id, command, mode, due_at)
VALUES (pg_temp.scan_dir('frozen/Data'), 'run', 'report', now());

SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run_result (scan_run_id, outcome)
    SELECT max(scan_run_id), 'done' FROM lab.scan_run$q$, 'scan_run_result_outcome_ck');
SELECT pg_temp.expect_error(format($q$INSERT INTO lab.scan_run_result (scan_run_id, outcome, %I)
    SELECT max(scan_run_id), 'ok', -1 FROM lab.scan_run$q$, v.counter), 'scan_run_result_counts_ck')
FROM (VALUES ('files_listed'), ('files_unchanged'), ('files_pending'), ('files_registered'),
             ('files_known'), ('files_held'), ('files_ignored'), ('files_cleared'),
             ('groups_registered'), ('groups_waiting'), ('groups_held'), ('bytes_read')) AS v(counter);
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run_result (scan_run_id, outcome, details)
    SELECT max(scan_run_id), 'ok', '[1, 2]' FROM lab.scan_run$q$, 'scan_run_result_details_object_ck');
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run_result (scan_run_id, outcome)
    VALUES (-1, 'ok')$q$, 'scan_run_result_scan_run_id_fkey');
INSERT INTO lab.scan_run_result (scan_run_id, outcome, files_listed, bytes_read, message, details)
SELECT max(scan_run_id), 'unreachable', 0, 5000000000, 'the directory is empty', '{"skipped_roots": 0}'
FROM lab.scan_run;
SELECT pg_temp.assert(
    (SELECT x.finished_at >= r.started_at AND x.files_held = 0 AND x.bytes_read = 5000000000
     FROM lab.scan_run_result x JOIN lab.scan_run r USING (scan_run_id)
     WHERE x.outcome = 'unreachable'),
    'a result: counters default to 0, bytes_read is a bigint, finished_at is the database clock');
-- A run ends once.
SELECT pg_temp.expect_error($q$INSERT INTO lab.scan_run_result (scan_run_id, outcome)
    SELECT max(scan_run_id), 'ok' FROM lab.scan_run$q$, 'scan_run_result_pkey');

-- ---------------------------------------------------------------------------
-- The schedule, at fixed instants (lab.fn_scan_status)
-- ---------------------------------------------------------------------------
-- A daily search with no window, listed on 1 June 2026 at 02:00 UTC.
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, mode, created_at)
VALUES (pg_temp.scan_root(), 'sched/daily', 'epsych', 'America/New_York', 1440, 'register',
        '2026-06-01 02:00Z');
SELECT pg_temp.scan_mode_changed('sched/daily', '2026-06-01 02:00Z');

-- Never searched: due from the moment it was listed; overdue one interval
-- and 26 hours after that, and not a second before.
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-01 02:00Z' AND NOT s.is_due AND NOT s.is_overdue AND NOT s.is_running
            AND s.window_open AND s.last_run_id IS NULL AND s.last_ok_run_id IS NULL
            AND s.window_start_text IS NULL AND s.window_end_text IS NULL
            AND s.storage_root = 'nas-scan' AND s.scan_interval_min = 1440
            AND s.mode = 'register' AND s.mode_changed_at = '2026-06-01 02:00Z'
            AND s.n_pending = 0 AND s.n_held = 0
     FROM pg_temp.sched('sched/daily', '2026-06-01 01:59:59Z') s),
    'never searched: due_at is created_at, and before it nothing is due');
SELECT pg_temp.assert(
    (SELECT s.is_due AND s.due_at = '2026-06-01 02:00Z'
     FROM pg_temp.sched('sched/daily', '2026-06-01 02:00Z') s)
    AND (SELECT s.is_due AND NOT s.is_overdue AND s.due_at = '2026-06-01 02:00Z'
         FROM pg_temp.sched('sched/daily', '2026-06-03 04:00Z') s)
    AND (SELECT s.is_due AND s.is_overdue AND s.due_at = '2026-06-01 02:00Z'
         FROM pg_temp.sched('sched/daily', '2026-06-03 04:00:01Z') s),
    'never searched: due at created_at, overdue after created_at + interval + 26 h');

-- After 'ok': the next is that run's due_at plus the interval, whenever the
-- run actually started and ended. Two daily runs, each started late, keep
-- the time of day.
SELECT pg_temp.scan_ran('sched/daily', '2026-06-01 02:00Z', '2026-06-01 02:07Z', 'ok', '2026-06-01 02:31Z')
       AS sched_run1 \gset
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-02 02:00Z' AND NOT s.is_due AND NOT s.is_overdue
            AND s.last_run_id = :sched_run1 AND s.last_run_command = 'run'
            AND s.last_run_mode = 'register' AND s.last_run_outcome = 'ok'
            AND s.last_run_started_at = '2026-06-01 02:07Z'
            AND s.last_run_finished_at = '2026-06-01 02:31Z'
            AND s.last_ok_run_id = :sched_run1 AND s.last_ok_due_at = '2026-06-01 02:00Z'
            AND s.last_ok_finished_at = '2026-06-01 02:31Z'
     FROM pg_temp.sched('sched/daily', '2026-06-02 01:59:59Z') s)
    AND (SELECT s.is_due AND s.due_at = '2026-06-02 02:00Z'
         FROM pg_temp.sched('sched/daily', '2026-06-02 02:14Z') s),
    'after ok: due one interval after the run''s due_at, not after its start or end');
SELECT pg_temp.scan_ran('sched/daily', '2026-06-02 02:00Z', '2026-06-02 02:14Z', 'ok', '2026-06-02 02:40Z')
       AS sched_run2 \gset
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-03 02:00Z' AND NOT s.is_due AND s.last_ok_run_id = :sched_run2
     FROM pg_temp.sched('sched/daily', '2026-06-02 12:00Z') s),
    'anchored: two daily runs that each started late are due at the same time of day');

-- A run made by hand (no due_at) is the latest run but never moves the
-- schedule, whatever its outcome.
SELECT pg_temp.scan_ran('sched/daily', NULL, '2026-06-02 10:00Z', 'ok', '2026-06-02 10:20Z', 'apply')
       AS sched_hand1 \gset
SELECT pg_temp.scan_ran('sched/daily', NULL, '2026-06-02 11:00Z', 'failed', '2026-06-02 11:01Z')
       AS sched_hand2 \gset
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-03 02:00Z' AND NOT s.is_due
            AND s.last_run_id = :sched_hand2 AND s.last_run_outcome = 'failed'
            AND s.last_ok_run_id = :sched_run2 AND s.last_ok_due_at = '2026-06-02 02:00Z'
     FROM pg_temp.sched('sched/daily', '2026-06-02 12:00Z') s),
    'a run with no due_at does not move the schedule and is not the last ok scheduled run');

-- Far behind: when the next due time is more than one interval before now,
-- one search is owed, now. The overdue flag keeps counting from the last ok
-- search: it is raised although due_at has moved up to now.
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-03 02:00Z' AND s.is_due AND NOT s.is_overdue
     FROM pg_temp.sched('sched/daily', '2026-06-04 02:00Z') s)
    AND (SELECT s.due_at = '2026-06-04 02:00:01Z' AND s.is_due AND NOT s.is_overdue
         FROM pg_temp.sched('sched/daily', '2026-06-04 02:00:01Z') s)
    AND (SELECT s.due_at = '2026-06-05 04:00Z' AND s.is_due AND NOT s.is_overdue
         FROM pg_temp.sched('sched/daily', '2026-06-05 04:00Z') s)
    AND (SELECT s.due_at = '2026-06-05 04:00:01Z' AND s.is_due AND s.is_overdue
         FROM pg_temp.sched('sched/daily', '2026-06-05 04:00:01Z') s)
    AND (SELECT s.due_at = '2026-07-01 00:00Z' AND s.is_due AND s.is_overdue
         FROM pg_temp.sched('sched/daily', '2026-07-01 00:00Z') s),
    'far behind: due_at moves up to now once it is more than one interval back; overdue '
    'is counted from the last ok search, interval + 26 h after one was due');

-- After 'partial': the rest is due at once. The last ok search stays the one
-- before.
SELECT pg_temp.scan_ran('sched/daily', '2026-06-03 02:00Z', '2026-06-03 02:05Z', 'partial', '2026-06-03 03:00Z')
       AS sched_run3 \gset
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-03 03:00:30Z' AND s.is_due AND NOT s.is_overdue
            AND s.last_run_outcome = 'partial' AND s.last_ok_run_id = :sched_run2
     FROM pg_temp.sched('sched/daily', '2026-06-03 03:00:30Z') s)
    AND (SELECT s.due_at = '2026-06-04 12:00Z' AND s.is_due
         FROM pg_temp.sched('sched/daily', '2026-06-04 12:00Z') s),
    'after partial: due at once, at whatever instant it is asked');

-- After 'failed' or 'unreachable': again after the interval or 60 minutes,
-- whichever is shorter, counted from the end of the failed run.
SELECT pg_temp.scan_ran('sched/daily', '2026-06-03 03:00:30Z', '2026-06-03 03:00:40Z', 'failed',
                        '2026-06-03 03:10Z') AS sched_run4 \gset
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-03 04:10Z' AND NOT s.is_due AND s.last_run_outcome = 'failed'
            AND s.last_ok_run_id = :sched_run2
     FROM pg_temp.sched('sched/daily', '2026-06-03 04:09:59Z') s)
    AND (SELECT s.due_at = '2026-06-03 04:10Z' AND s.is_due
         FROM pg_temp.sched('sched/daily', '2026-06-03 04:10Z') s),
    'after failed: due 60 minutes after the run ended when the interval is longer');
SELECT pg_temp.scan_ran('sched/daily', '2026-06-03 04:10Z', '2026-06-03 04:15Z', 'unreachable',
                        '2026-06-03 04:15:20Z') AS sched_run5 \gset
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-03 05:15:20Z' AND NOT s.is_due
     FROM pg_temp.sched('sched/daily', '2026-06-03 05:00Z') s),
    'after unreachable: the same wait as after failed');
-- A directory searched every 15 minutes waits 15, not 60.
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, mode, created_at)
VALUES (pg_temp.scan_root(), 'sched/often', 'epsych', 'UTC', 15, 'report', '2026-06-01 00:00Z');
SELECT pg_temp.scan_ran('sched/often', '2026-06-01 00:00Z', '2026-06-01 00:01Z', 'failed', '2026-06-01 00:02Z');
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-01 00:17Z' AND NOT s.is_due
     FROM pg_temp.sched('sched/often', '2026-06-01 00:16:59Z') s)
    AND (SELECT s.is_due FROM pg_temp.sched('sched/often', '2026-06-01 00:17Z') s),
    'after failed: due one interval after the run ended when the interval is under 60 minutes');
-- Searches that fail do not keep the directory from being overdue: that is
-- counted from the last ok search (run 2, due 2 June 02:00, so the next was
-- due on the 3rd at 02:00), not from due_at, which every failure moves.
SELECT pg_temp.assert(
    (SELECT NOT s.is_overdue FROM pg_temp.sched('sched/daily', '2026-06-05 04:00Z') s)
    AND (SELECT s.is_overdue AND s.is_due AND s.due_at = '2026-06-03 05:15:20Z'
         FROM pg_temp.sched('sched/daily', '2026-06-05 04:00:01Z') s),
    'overdue is counted from the last ok search, so failing searches do not hide it');

-- A run with no result is running, for 24 hours; it does not count for the
-- schedule, so the directory stays as due as it was.
SELECT pg_temp.scan_ran('sched/daily', '2026-06-03 05:15:20Z', '2026-06-03 05:20Z') AS sched_run6 \gset
SELECT pg_temp.assert(
    (SELECT s.is_running AND s.is_due AND s.due_at = '2026-06-03 05:15:20Z'
            AND s.last_run_id = :sched_run6 AND s.last_run_started_at = '2026-06-03 05:20Z'
            AND s.last_run_outcome IS NULL AND s.last_run_finished_at IS NULL
     FROM pg_temp.sched('sched/daily', '2026-06-03 06:00Z') s)
    AND (SELECT s.is_running FROM pg_temp.sched('sched/daily', '2026-06-04 05:19:59Z') s)
    AND (SELECT NOT s.is_running AND s.is_due FROM pg_temp.sched('sched/daily', '2026-06-04 05:20Z') s),
    'a run with no result is running for 24 hours and leaves the directory due');
-- Its result, when it comes, counts: the schedule is anchored again.
INSERT INTO lab.scan_run_result (scan_run_id, outcome, finished_at)
VALUES (:sched_run6, 'ok', '2026-06-03 05:45Z');
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-04 05:15:20Z' AND NOT s.is_due AND NOT s.is_running
            AND NOT s.is_overdue AND s.last_ok_run_id = :sched_run6
     FROM pg_temp.sched('sched/daily', '2026-06-03 06:00Z') s),
    'the result of a run moves the schedule when it is written');

-- 'off': never due and never overdue, however long ago. Back on, a search is
-- owed at once, but the directory is not overdue for the time it was off:
-- that is counted again from the change of mode (here as if made on
-- 1 September), one interval and 26 hours.
UPDATE lab.scan_directory SET mode = 'off' WHERE scan_directory_id = pg_temp.scan_dir('sched/daily');
SELECT pg_temp.assert(
    (SELECT NOT s.is_due AND NOT s.is_overdue AND s.mode = 'off' AND s.due_at = '2026-09-01 00:00Z'
            AND s.mode_changed_at = now()
     FROM pg_temp.sched('sched/daily', '2026-09-01 00:00Z') s),
    'a directory that is off is neither due nor overdue');
UPDATE lab.scan_directory SET mode = 'report' WHERE scan_directory_id = pg_temp.scan_dir('sched/daily');
SELECT pg_temp.scan_mode_changed('sched/daily', '2026-09-01 00:00Z');
SELECT pg_temp.assert(
    (SELECT s.is_due AND NOT s.is_overdue AND s.due_at = '2026-09-01 00:00Z'
            AND s.mode_changed_at = '2026-09-01 00:00Z' AND s.last_ok_due_at = '2026-06-03 05:15:20Z'
     FROM pg_temp.sched('sched/daily', '2026-09-01 00:00Z') s)
    AND (SELECT s.is_due AND NOT s.is_overdue
         FROM pg_temp.sched('sched/daily', '2026-09-03 02:00Z') s)
    AND (SELECT s.is_due AND s.is_overdue
         FROM pg_temp.sched('sched/daily', '2026-09-03 02:00:01Z') s),
    'turned on again after a long time: due at once, and overdue only one interval and '
    '26 h after it was turned on');
-- The same for a directory that was listed 'off' and never searched: its
-- due_at is still created_at.
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, mode, created_at)
VALUES (pg_temp.scan_root(), 'sched/late', 'epsych', 'UTC', 1440, 'off', '2026-01-01 00:00Z');
SELECT pg_temp.scan_mode_changed('sched/late', '2026-01-01 00:00Z');
SELECT pg_temp.assert(
    (SELECT NOT s.is_due AND NOT s.is_overdue AND s.due_at = '2026-01-01 00:00Z'
     FROM pg_temp.sched('sched/late', '2026-08-31 00:00Z') s),
    'listed off: neither due nor overdue, however long');
UPDATE lab.scan_directory SET mode = 'register' WHERE scan_directory_id = pg_temp.scan_dir('sched/late');
SELECT pg_temp.assert(
    (SELECT mode_changed_at = now() FROM lab.scan_directory
      WHERE scan_directory_id = pg_temp.scan_dir('sched/late')),
    'turning a directory on sets mode_changed_at');
SELECT pg_temp.scan_mode_changed('sched/late', '2026-09-01 00:00Z');
SELECT pg_temp.assert(
    (SELECT s.is_due AND NOT s.is_overdue AND s.due_at = '2026-01-01 00:00Z'
            AND s.mode_changed_at = '2026-09-01 00:00Z'
     FROM pg_temp.sched('sched/late', '2026-09-01 00:00Z') s)
    AND (SELECT s.is_due AND NOT s.is_overdue FROM pg_temp.sched('sched/late', '2026-09-03 02:00Z') s)
    AND (SELECT s.is_due AND s.is_overdue FROM pg_temp.sched('sched/late', '2026-09-03 02:00:01Z') s),
    'listed off and turned on long after: due at once, not overdue until one interval and '
    '26 h after it was turned on');
-- A shorter interval takes effect from the last scheduled run.
UPDATE lab.scan_directory SET scan_interval_min = 120
WHERE scan_directory_id = pg_temp.scan_dir('sched/daily');
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-06-03 07:15:20Z' AND NOT s.is_due AND s.scan_interval_min = 120
     FROM pg_temp.sched('sched/daily', '2026-06-03 07:00Z') s),
    'a changed interval is counted from the last scheduled run''s due_at');
UPDATE lab.scan_directory SET scan_interval_min = 1440
WHERE scan_directory_id = pg_temp.scan_dir('sched/daily');

-- ---------------------------------------------------------------------------
-- The window, in the directory's time zone
-- ---------------------------------------------------------------------------
-- 22:00 to 06:00 New York time: wraps midnight. In January New York is UTC-5.
INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                scan_interval_min, mode, created_at, window_start, window_end)
VALUES (pg_temp.scan_root(), 'sched/night', 'epsych', 'America/New_York', 1440, 'register',
        '2026-01-01 00:00Z', '22:00', '06:00');
SELECT pg_temp.assert(
    (SELECT NOT s.window_open AND NOT s.is_due AND s.due_at = '2026-01-01 00:00Z'
            AND s.window_start_text = '22:00' AND s.window_end_text = '06:00'
     FROM pg_temp.sched('sched/night', '2026-01-10 02:59:59Z') s)
    AND (SELECT s.window_open AND s.is_due FROM pg_temp.sched('sched/night', '2026-01-10 03:00Z') s)
    AND (SELECT s.window_open AND s.is_due FROM pg_temp.sched('sched/night', '2026-01-10 05:00Z') s)
    AND (SELECT s.window_open AND s.is_due FROM pg_temp.sched('sched/night', '2026-01-10 10:59:59Z') s)
    AND (SELECT NOT s.window_open AND NOT s.is_due FROM pg_temp.sched('sched/night', '2026-01-10 11:00Z') s)
    AND (SELECT NOT s.window_open AND NOT s.is_due FROM pg_temp.sched('sched/night', '2026-01-10 17:00Z') s),
    'a window that wraps midnight is open from its start to its end, [start, end), and a '
    'directory whose due time has passed waits for it');
SELECT pg_temp.assert(
    lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 03:00Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 11:00Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/daily'), '2026-01-10 11:00Z')
    AND lab.fn_scan_window_open(-1, '2026-01-10 11:00Z') IS NULL
    AND pg_temp.open_minutes('sched/night', '2026-01-10 00:00Z', '2026-01-11 00:00Z') = 480,
    'fn_scan_window_open: the window test alone; no window is always open; no directory, NULL');
-- In July New York is UTC-4: the same window, an hour earlier in UTC.
SELECT pg_temp.assert(
    NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-07-10 01:59:59Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-07-10 02:00Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-07-10 09:59:59Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-07-10 10:00Z'),
    'the window follows the directory''s time zone through daylight saving');
-- 09:00 to 17:00: does not wrap. An end at 00:00 means "until midnight".
UPDATE lab.scan_directory SET window_start = '09:00', window_end = '17:00'
WHERE scan_directory_id = pg_temp.scan_dir('sched/night');
SELECT pg_temp.assert(
    NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 13:59:59Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 14:00Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 21:59:59Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 22:00Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 05:00Z'),
    'a window that does not wrap is open from its start to its end only');
UPDATE lab.scan_directory SET window_start = '22:30', window_end = '00:00'
WHERE scan_directory_id = pg_temp.scan_dir('sched/night');
SELECT pg_temp.assert(
    (SELECT s.window_start_text = '22:30' AND s.window_end_text = '00:00'
     FROM pg_temp.sched('sched/night', '2026-01-10 12:00Z') s)
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 03:29:59Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 03:30Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 04:59:59Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 05:00Z')
    AND pg_temp.open_minutes('sched/night', '2026-01-10 00:00Z', '2026-01-11 00:00Z') = 90,
    'a window that ends at 00:00 is open until midnight');

-- Daylight saving in America/New_York, 2026. On 8 March the clocks go from
-- 02:00 to 03:00: a window inside the skipped hour does not open that day
-- (it does the day before), and one across it is open for the hours that
-- exist. The local day of 8 March is 23 hours long.
UPDATE lab.scan_directory SET window_start = '02:15', window_end = '02:45'
WHERE scan_directory_id = pg_temp.scan_dir('sched/night');
SELECT pg_temp.assert(
    pg_temp.open_minutes('sched/night', '2026-03-07 05:00Z', '2026-03-08 05:00Z') = 30
    AND pg_temp.open_minutes('sched/night', '2026-03-08 05:00Z', '2026-03-09 04:00Z') = 0
    AND pg_temp.open_minutes('sched/night', '2026-03-09 04:00Z', '2026-03-10 04:00Z') = 30
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-03-07 07:20Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-03-08 07:20Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-03-08 06:20Z')
    AND (SELECT NOT s.is_due AND NOT s.window_open
         FROM pg_temp.sched('sched/night', '2026-03-08 07:20Z') s),
    'spring forward: a window inside the skipped hour does not open that day');
UPDATE lab.scan_directory SET window_start = '01:30', window_end = '03:30'
WHERE scan_directory_id = pg_temp.scan_dir('sched/night');
SELECT pg_temp.assert(
    pg_temp.open_minutes('sched/night', '2026-03-07 05:00Z', '2026-03-08 05:00Z') = 120
    AND pg_temp.open_minutes('sched/night', '2026-03-08 05:00Z', '2026-03-09 04:00Z') = 60
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-03-08 06:29:59Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-03-08 06:30Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-03-08 07:29:59Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-03-08 07:30Z'),
    'spring forward: a window across the skipped hour is open for the hours that exist');
-- On 1 November the clocks go from 02:00 back to 01:00: the hour from 01:00
-- comes twice, and a window inside it is open twice. The local day is 25
-- hours long.
UPDATE lab.scan_directory SET window_start = '01:15', window_end = '01:45'
WHERE scan_directory_id = pg_temp.scan_dir('sched/night');
SELECT pg_temp.assert(
    pg_temp.open_minutes('sched/night', '2026-10-31 04:00Z', '2026-11-01 04:00Z') = 30
    AND pg_temp.open_minutes('sched/night', '2026-11-01 04:00Z', '2026-11-02 05:00Z') = 60
    AND pg_temp.open_minutes('sched/night', '2026-11-02 05:00Z', '2026-11-03 05:00Z') = 30
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-11-01 05:30Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-11-01 05:50Z')
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-11-01 06:10Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-11-01 06:30Z')
    AND (SELECT s.is_due AND s.window_open FROM pg_temp.sched('sched/night', '2026-11-01 06:30Z') s),
    'fall back: a window inside the repeated hour is open twice that day');
UPDATE lab.scan_directory SET window_start = '22:00', window_end = '06:00'
WHERE scan_directory_id = pg_temp.scan_dir('sched/night');

-- The session's time zone changes nothing. A daily search whose last ok run
-- was due on 7 March at 03:30 New York time (08:30 UTC) is due 1440 minutes
-- later -- 08:30 UTC on the 8th, which is 04:30 on the wall clock there --
-- whatever zone the session is in; "one day later" in a session set to New
-- York would be 03:30 there, 07:30 UTC.
SELECT pg_temp.scan_ran('sched/night', '2026-03-07 08:30Z', '2026-03-07 08:31Z', 'ok', '2026-03-07 08:50Z');
SELECT current_setting('TimeZone') AS scan_tz_before \gset
SET LOCAL TimeZone = 'UTC';
CREATE TEMP TABLE scan_sched_utc AS
SELECT v.t AS asked_at, s.*
FROM (VALUES ('2026-01-10 02:59:59Z'::timestamptz), ('2026-01-10 03:00Z'), ('2026-03-08 06:59Z'),
             ('2026-03-08 07:30Z'), ('2026-03-08 08:29:59Z'), ('2026-03-08 08:30Z'),
             ('2026-06-03 04:10Z'),
             ('2026-06-05 04:00:01Z'), ('2026-11-01 05:30Z'), ('2026-11-01 06:30Z'),
             ('2026-11-02 12:00Z')) AS v(t)
CROSS JOIN LATERAL lab.fn_scan_status(v.t) s;
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-03-08 08:30Z' AND NOT s.is_due AND s.window_open
     FROM pg_temp.sched('sched/night', '2026-03-08 08:29:59Z') s)
    AND (SELECT s.is_due AND s.window_open FROM pg_temp.sched('sched/night', '2026-03-08 08:30Z') s),
    'a daily interval is 1440 minutes: across the spring change the next search is due at '
    'the same UTC time');
SET LOCAL TimeZone = 'America/New_York';
SELECT pg_temp.assert(
    (SELECT s.due_at = '2026-03-08 08:30Z' AND NOT s.is_due
     FROM pg_temp.sched('sched/night', '2026-03-08 08:29:59Z') s)
    AND (SELECT s.is_due FROM pg_temp.sched('sched/night', '2026-03-08 08:30Z') s)
    AND (SELECT count(*) FROM scan_sched_utc) >= 100
    AND NOT EXISTS (
        (SELECT * FROM scan_sched_utc
         EXCEPT
         SELECT v.asked_at, s.* FROM (SELECT DISTINCT asked_at FROM scan_sched_utc) v
         CROSS JOIN LATERAL lab.fn_scan_status(v.asked_at) s)
        UNION ALL
        (SELECT v.asked_at, s.* FROM (SELECT DISTINCT asked_at FROM scan_sched_utc) v
         CROSS JOIN LATERAL lab.fn_scan_status(v.asked_at) s
         EXCEPT
         SELECT * FROM scan_sched_utc)),
    'the schedule is the same with the session in America/New_York as in UTC');
SET LOCAL TimeZone = 'Pacific/Kiritimati';
SELECT pg_temp.assert(
    NOT EXISTS (
        (SELECT * FROM scan_sched_utc
         EXCEPT
         SELECT v.asked_at, s.* FROM (SELECT DISTINCT asked_at FROM scan_sched_utc) v
         CROSS JOIN LATERAL lab.fn_scan_status(v.asked_at) s)
        UNION ALL
        (SELECT v.asked_at, s.* FROM (SELECT DISTINCT asked_at FROM scan_sched_utc) v
         CROSS JOIN LATERAL lab.fn_scan_status(v.asked_at) s
         EXCEPT
         SELECT * FROM scan_sched_utc))
    AND NOT lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 02:59:59Z')
    AND lab.fn_scan_window_open(pg_temp.scan_dir('sched/night'), '2026-01-10 03:00Z'),
    'the schedule and the window are the same with the session 14 hours ahead of UTC');
SET LOCAL TimeZone = :'scan_tz_before';

-- What is due, the one longest due first; the view is the schedule now.
SELECT pg_temp.assert(
    (SELECT string_agg(f.relative_path, ',' ORDER BY f.ordinality)
     FROM lab.fn_scan_due('2026-06-03 06:30Z') WITH ORDINALITY AS f
     WHERE f.relative_path LIKE 'sched/%')
    = 'sched/late,sched/often,sched/night'
    AND NOT EXISTS (SELECT 1 FROM lab.fn_scan_due('2026-06-03 06:30Z') f WHERE NOT f.is_due)
    AND NOT EXISTS (SELECT 1 FROM lab.fn_scan_due('2026-06-03 06:30Z') f WHERE f.mode = 'off'),
    'fn_scan_due lists what is due at that instant, earliest due_at first: not what is '
    'off, not yet due, or outside its window');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.scan_directory_status) = (SELECT count(*) FROM lab.scan_directory)
    AND NOT EXISTS (SELECT * FROM lab.scan_directory_status
                    EXCEPT SELECT * FROM lab.fn_scan_status(now()))
    AND NOT EXISTS (SELECT * FROM lab.fn_scan_status(NULL)
                    EXCEPT SELECT * FROM lab.fn_scan_status())
    AND NOT EXISTS (SELECT * FROM lab.fn_scan_due()
                    EXCEPT SELECT * FROM lab.scan_directory_status WHERE is_due),
    'scan_directory_status is fn_scan_status at now(), one row per directory; no instant '
    'means now; fn_scan_due is its due rows');

-- ---------------------------------------------------------------------------
-- The scan memory (lab.scan_file, scan_file_latest, scan_held)
-- ---------------------------------------------------------------------------
-- A registered recording under intan_files/Data, to be named by the memory.
INSERT INTO lab.subject (subject_id, project_id) VALUES ('SC1', '00000000-0000-0000-0000-0000000000b1');
INSERT INTO lab.session (session_id, subject_id, label, storage_root_id, relative_path)
VALUES ('00000000-0000-0000-0000-00000005c001', 'SC1', 'SC1_260601_101500', pg_temp.scan_root(),
        'intan_files/Data/SC1/SC1_260601_101500');
INSERT INTO lab.event (event_id, event_type, session_id, occurred_at)
VALUES ('00000000-0000-0000-0000-00000005e001', 'recording',
        '00000000-0000-0000-0000-00000005c001', '2026-06-01 14:15Z');
INSERT INTO lab.recording_event (event_id) VALUES ('00000000-0000-0000-0000-00000005e001');
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path,
                          checksum, session_id)
VALUES ('00000000-0000-0000-0000-00000005a001', '00000000-0000-0000-0000-00000005e001',
        pg_temp.scan_root(), 'intan_files/Data/SC1/SC1_260601_101500/a.rhd', repeat('5a', 32),
        '00000000-0000-0000-0000-00000005c001'),
       ('00000000-0000-0000-0000-00000005a002', '00000000-0000-0000-0000-00000005e001',
        pg_temp.scan_root('nas-scan-2'), 'intan_files/Data/SC1/SC1_260601_101500/a.rhd', repeat('5b', 32),
        '00000000-0000-0000-0000-00000005c001');

-- First run: everything it sees is new. One file is held; one lies beside
-- the directory, at a path a LIKE wildcard would put inside it.
SELECT pg_temp.scan_ran('intan_files/Data', NULL, '2026-06-10 03:00Z', 'ok', '2026-06-10 03:05Z')
       AS mem_run1 \gset
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                           group_key, status, reason_code, reason)
VALUES (:mem_run1, pg_temp.scan_root(), ' intan_files\Data\SC1\SC1_260601_101500\a.rhd ', 1000,
        1780000000123456789, 'SC1_260601_101500', 'pending', NULL, NULL),
       (:mem_run1, pg_temp.scan_root(), 'intan_files/Data/SC1/SC1_260601_101500/b.rhd', 2000,
        1780000060123456789, 'SC1_260601_101500', 'pending', NULL, NULL),
       (:mem_run1, pg_temp.scan_root(), 'intan_files/Data/XX9/XX9_260601_120000/a.rhd', 0,
        1780000000000000001, 'XX9_260601_120000', 'held', 'unknown_subject', 'XX9 is not a subject'),
       (:mem_run1, pg_temp.scan_root(), 'INTAN_FILES/data/SC1/notes.txt', 12,
        1780000000000000002, NULL, 'held', 'unrecognised_file', NULL),
       (:mem_run1, pg_temp.scan_root(), 'intanXfiles/Data/SC1/c.rhd', 5, 5, NULL, 'pending', NULL, NULL),
       (:mem_run1, pg_temp.scan_root(), 'intan_files/Database/d.rhd', 6, 6, NULL, 'held', 'x', NULL),
       (:mem_run1, pg_temp.scan_root('nas-scan-2'), 'intan_files/Data/SC1/e.rhd', 7, 7, NULL,
        'pending', NULL, NULL);
SELECT pg_temp.assert(
    (SELECT relative_path || '|' || mtime_ns FROM lab.scan_file
      WHERE scan_run_id = :mem_run1 AND size_bytes = 1000)
    = 'intan_files/Data/SC1/SC1_260601_101500/a.rhd|1780000000123456789',
    'a memory row: path normalised like an artifact''s, mtime_ns kept to the nanosecond');
SELECT pg_temp.assert(
    (SELECT s.n_pending = 2 AND s.n_held = 2 FROM pg_temp.sched('intan_files/Data', now()) s)
    AND (SELECT s.n_pending = 0 AND s.n_held = 0 FROM pg_temp.sched('epsych_files/Data', now()) s),
    'n_pending and n_held count the latest rows under the directory on its root, without '
    'regard to case, and not a sibling path or one only a LIKE wildcard would match');

-- What a memory row may say.
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                               status, reason_code, artifact_id)
    VALUES (%s, pg_temp.scan_root(), 'intan_files/Data/SC1/SC1_260601_101500/a.rhd', %s)$q$,
    :mem_run1, v.rest), v.pattern)
FROM (VALUES
    ('1, 1, ''seen'', NULL, NULL',                                             'scan_file_status_ck'),
    ('-1, 1, ''pending'', NULL, NULL',                                         'scan_file_size_ck'),
    ('NULL, 1, ''pending'', NULL, NULL',                                       'scan_file_listing_ck'),
    ('1, NULL, ''held'', ''x'', NULL',                                         'scan_file_listing_ck'),
    ('1, 1, ''held'', NULL, NULL',                                             'scan_file_held_ck'),
    ('1, 1, ''held'', ''  '', NULL',                                           'scan_file_held_ck'),
    ('1, 1, ''registered'', NULL, NULL',                                       'scan_file_artifact_ck'),
    ('1, 1, ''known'', NULL, NULL',                                            'scan_file_artifact_ck'),
    ('1, 1, ''pending'', NULL, ''00000000-0000-0000-0000-00000005a001''',      'scan_file_artifact_ck'),
    ('1, 1, ''held'', ''x'', ''00000000-0000-0000-0000-00000005a001''',        'scan_file_artifact_ck'),
    ('NULL, NULL, ''cleared'', NULL, ''00000000-0000-0000-0000-00000005a001''', 'scan_file_artifact_ck'),
    ('1, 1, ''registered'', NULL, ''00000000-0000-0000-0000-0000000000ff''',   'scan_file_artifact_fk')
    ) AS v(rest, pattern);
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns, status)
    VALUES (%s, pg_temp.scan_root(), %L, 1, 1, 'pending')$q$, :mem_run1, v.path), 'scan_file_path_ck')
FROM (VALUES (''), ('/abs/a.rhd'), ('S:/Data/a.rhd'), ('a/../b.rhd'), (E'a/caf\u00e9.rhd'),
             ('a/b?.rhd'), ('a/b<1>.rhd')) AS v(path);
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns, status)
    VALUES (-1, pg_temp.scan_root(), 'a.rhd', 1, 1, 'pending')$q$, 'scan_file_scan_run_id_fkey');
-- A 'registered' or 'known' row names an artifact at its own root and path:
-- not the artifact of another path, of the same path in another case, or of
-- the same path on another root.
SELECT pg_temp.expect_error(format($q$
    INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                               status, artifact_id)
    VALUES (%s, pg_temp.scan_root(%L), %L, 1000, 1, %L, %L)$q$,
    :mem_run1, v.root, v.path, v.status, v.artifact), 'scan_file_artifact_fk')
FROM (VALUES
    ('nas-scan', 'intan_files/Data/SC1/SC1_260601_101500/b.rhd', 'registered',
     '00000000-0000-0000-0000-00000005a001'),
    ('nas-scan', 'intan_files/Data/SC1/SC1_260601_101500/A.rhd', 'known',
     '00000000-0000-0000-0000-00000005a001'),
    ('nas-scan-2', 'intan_files/Data/SC1/SC1_260601_101500/a.rhd', 'registered',
     '00000000-0000-0000-0000-00000005a001'),
    ('nas-scan', 'intan_files/Data/SC1/SC1_260601_101500/a.rhd', 'known',
     '00000000-0000-0000-0000-00000005a002')) AS v(root, path, status, artifact);

-- Second run, a day later: a.rhd is registered; b.rhd has grown and waits
-- again; the unknown subject's file changed and is still held for the same
-- reason; the text file is gone.
SELECT pg_temp.scan_ran('intan_files/Data', NULL, '2026-06-11 03:00Z', 'ok', '2026-06-11 03:05Z')
       AS mem_run2 \gset
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                           group_key, status, reason_code, reason, artifact_id)
VALUES (:mem_run2, pg_temp.scan_root(), 'intan_files/Data/SC1/SC1_260601_101500/a.rhd', 1000,
        1780000000123456789, 'SC1_260601_101500', 'registered', NULL, NULL,
        '00000000-0000-0000-0000-00000005a001'),
       (:mem_run2, pg_temp.scan_root(), 'intan_files/Data/SC1/SC1_260601_101500/b.rhd', 2500,
        1780090000123456789, 'SC1_260601_101500', 'pending', NULL, NULL, NULL),
       (:mem_run2, pg_temp.scan_root(), 'intan_files/Data/XX9/XX9_260601_120000/a.rhd', 64,
        1780090000000000001, 'XX9_260601_120000', 'held', 'unknown_subject', 'XX9 is not a subject', NULL),
       (:mem_run2, pg_temp.scan_root(), 'INTAN_FILES/data/SC1/notes.txt', NULL, NULL, NULL,
        'cleared', NULL, NULL, NULL);
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.scan_file_latest WHERE scan_run_id IN (:mem_run1, :mem_run2)) = 7
    AND (SELECT string_agg(status || ' ' || coalesce(size_bytes::text, '-'), ','
                           ORDER BY relative_path COLLATE "C")
         FROM lab.scan_file_latest
         WHERE storage_root_id = pg_temp.scan_root() AND lower(relative_path) LIKE 'intan\_files/data/%')
        = 'cleared -,registered 1000,pending 2500,held 64'
    AND (SELECT artifact_id FROM lab.scan_file_latest WHERE status = 'registered')
        = '00000000-0000-0000-0000-00000005a001',
    'scan_file_latest is the latest row per storage root and path, by insertion order');
SELECT pg_temp.assert(
    (SELECT s.n_pending = 1 AND s.n_held = 1 FROM pg_temp.sched('intan_files/Data', now()) s),
    'the counts follow the latest rows: a registered and a cleared file are counted no more');
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.scan_held WHERE storage_root = 'nas-scan') = 2
    AND (SELECT h.scan_directory_id = pg_temp.scan_dir('intan_files/Data')
                AND h.scan_run_id = :mem_run2 AND h.storage_root_id = pg_temp.scan_root()
                AND h.size_bytes = 64 AND h.mtime_ns = 1780090000000000001
                AND h.group_key = 'XX9_260601_120000' AND h.reason = 'XX9 is not a subject'
                AND h.held_at = '2026-06-11 03:00Z' AND h.first_held_at = '2026-06-10 03:00Z'
         FROM lab.scan_held h WHERE h.reason_code = 'unknown_subject')
    AND (SELECT h.first_held_at = '2026-06-10 03:00Z' AND h.held_at = '2026-06-10 03:00Z'
         FROM lab.scan_held h WHERE h.relative_path = 'intan_files/Database/d.rhd'),
    'scan_held: the latest rows that are held, with the directory of the run, the root''s '
    'name and when the file was first held for that reason');
-- A hold for another reason, or one that was lifted in between, starts again.
SELECT pg_temp.scan_ran('intan_files/Data', NULL, '2026-06-12 03:00Z', 'ok', '2026-06-12 03:05Z')
       AS mem_run3 \gset
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                           status, reason_code)
VALUES (:mem_run3, pg_temp.scan_root(), 'intan_files/Data/XX9/XX9_260601_120000/a.rhd', 64,
        1780090000000000001, 'held', 'mislabelled_folder'),
       (:mem_run3, pg_temp.scan_root(), 'intan_files/Database/d.rhd', 6, 6, 'pending', NULL);
SELECT pg_temp.scan_ran('intan_files/Data', NULL, '2026-06-13 03:00Z', 'ok', '2026-06-13 03:05Z')
       AS mem_run4 \gset
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, mtime_ns,
                           status, reason_code)
VALUES (:mem_run4, pg_temp.scan_root(), 'intan_files/Database/d.rhd', 6, 6, 'held', 'x');
SELECT pg_temp.assert(
    (SELECT h.first_held_at = '2026-06-12 03:00Z' FROM lab.scan_held h
      WHERE h.reason_code = 'mislabelled_folder')
    AND (SELECT h.first_held_at = '2026-06-13 03:00Z' AND h.scan_run_id = :mem_run4
         FROM lab.scan_held h WHERE h.relative_path = 'intan_files/Database/d.rhd')
    AND NOT EXISTS (SELECT 1 FROM lab.scan_held h WHERE h.reason_code = 'unknown_subject'),
    'first_held_at starts again when the reason changes or the hold was lifted in between');

-- The memory is append-only, and so are the runs and their results.
SELECT pg_temp.expect_error('UPDATE lab.scan_file SET status = ''registered''', 'append-only log');
SELECT pg_temp.expect_error('DELETE FROM lab.scan_file', 'append-only log');
SELECT pg_temp.expect_error('TRUNCATE lab.scan_file', 'not allowed');
SELECT pg_temp.expect_error('UPDATE lab.scan_run SET due_at = NULL', 'append-only log');
SELECT pg_temp.expect_error('DELETE FROM lab.scan_run_result', 'append-only log');

-- Renaming the subject of a registered file leaves the memory as it is: it
-- holds no subject, and the key it refers to is not the subject's.
CREATE TEMP TABLE scan_file_before AS SELECT * FROM lab.scan_file;
SELECT lab.fn_rename_subject('SC1', 'SC1-renamed');
SELECT pg_temp.assert(
    (SELECT a.subject_id FROM lab.scan_file_latest l JOIN lab.artifact a USING (artifact_id)
      WHERE l.status = 'registered') = 'SC1-renamed'
    AND NOT EXISTS (SELECT * FROM scan_file_before EXCEPT SELECT * FROM lab.scan_file)
    AND NOT EXISTS (SELECT * FROM lab.scan_file EXCEPT SELECT * FROM scan_file_before),
    'a subject rename passes through the artifact a memory row names and changes no memory row');

-- ---------------------------------------------------------------------------
-- Integrity: an overlap that got past the trigger is reported
-- ---------------------------------------------------------------------------
ALTER TABLE lab.scan_directory DISABLE TRIGGER trg_scan_directory_policy;
SELECT pg_temp.scan_add('INTAN_FILES/data/SC1');
SELECT pg_temp.scan_add('intanXfiles/Data');
-- Equal paths are refused by the unique index, with or without the trigger.
SELECT pg_temp.expect_error($q$SELECT pg_temp.scan_add('Intan_Files/DATA')$q$, 'uq_scan_directory_path');
ALTER TABLE lab.scan_directory ENABLE TRIGGER trg_scan_directory_policy;
SELECT pg_temp.assert(
    (SELECT string_agg(severity || '|' || subject || '|' || detail, ';')
     FROM lab.fn_check_integrity() WHERE check_name = 'scan_directory_overlap')
    = format('warning|%s|directory intan_files/Data on storage root %s and scan directory %s '
             '(INTAN_FILES/data/SC1) are equal or nested',
             pg_temp.scan_dir('intan_files/Data'), pg_temp.scan_root(),
             pg_temp.scan_dir('INTAN_FILES/data/SC1')),
    'scan_directory_overlap reports a nested pair once, under the lower id, and nothing else');
-- The rows can still be edited apart: turning one off needs no check.
SELECT pg_temp.expect_error($q$UPDATE lab.scan_directory SET notes = 'x'
    WHERE scan_directory_id = pg_temp.scan_dir('INTAN_FILES/data/SC1')$q$, '\(intan_files/Data\) is the same');
UPDATE lab.scan_directory SET mode = 'off', notes = 'overlapped intan_files/Data'
WHERE scan_directory_id = pg_temp.scan_dir('INTAN_FILES/data/SC1');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity() WHERE check_name = 'scan_directory_overlap'),
    'with one of the two off the overlap is gone');

-- ===========================================================================
-- The breeding colony and IACUC protocols (lab.breeder_pair, litter,
-- protocol, protocol_species_limit, protocol_assignment and its withdrawals)
-- ===========================================================================
-- Its own subjects, in the test project: two breeders and a spare sire,
-- two pups, a mouse and an animal with no species recorded.
INSERT INTO lab.subject (subject_id, project_id, species_code, sex) VALUES
    ('BF-T1',    '00000000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus', 'F'),
    ('BM-T1',    '00000000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus', 'M'),
    ('BM-T2',    '00000000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus', 'M'),
    ('PUP-T1',   '00000000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus', 'U'),
    ('PUP-T2',   '00000000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus', 'U'),
    ('MOUSE-T1', '00000000-0000-0000-0000-0000000000b1', 'mus_musculus', 'U'),
    ('NOSP-T1',  '00000000-0000-0000-0000-0000000000b1', NULL, 'U');

-- A pair: its code is held to the subject-id rule, its parents are two
-- subjects, its dates are in order.
INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id, arrived_on, notes)
VALUES ('A', 'BF-T1', 'BM-T1', '2025-01-10', 'from CR');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.breeder_pair (pair_code) VALUES ('B ')$q$, 'breeder_pair_code_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.breeder_pair (pair_code) VALUES ('')$q$, 'breeder_pair_code_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id)
       VALUES ('C', 'BF-T1', 'BF-T1')$q$, 'breeder_pair_parents_distinct_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.breeder_pair (pair_code, arrived_on, retired_on)
       VALUES ('D', '2025-02-01', '2025-01-31')$q$, 'breeder_pair_dates_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.breeder_pair (pair_code, dam_subject_id) VALUES ('E', 'NO-SUCH-ANIMAL')$q$,
    'breeder_pair_dam_subject_id_fkey');

-- A litter of the pair. Its pup count is the record's, kept as given even
-- when it is fewer than the animals filed under the litter (two below).
INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, n_pups, scheduled_wean_on,
                        claimed_by, notes)
VALUES ('LITTER-ID-1', 'A', 1, '2025-05-01', 1, '2025-06-01',
        '00000000-0000-0000-0000-0000000000a1', 'pups verbatim');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.litter (litter_id) VALUES (' LITTER-ID-2')$q$, 'litter_id_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.litter (litter_id, n_pups) VALUES ('LITTER-ID-2', -1)$q$, 'litter_n_pups_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.litter (litter_id, litter_number) VALUES ('LITTER-ID-2', 0)$q$,
    'litter_number_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.litter (litter_id, pair_code, litter_number) VALUES ('LITTER-ID-2', 'A', 1)$q$,
    'uq_litter_pair_number');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.litter (litter_id, pair_code) VALUES ('LITTER-ID-2', 'ZZ')$q$,
    'litter_pair_code_fkey');

-- A birth names a litter that exists, and a litter with births keeps its id.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at) VALUES
    ('00000000-0000-0000-0000-0000000bb0e1', 'birth', 'PUP-T1', '2025-05-01 12:00 America/New_York'),
    ('00000000-0000-0000-0000-0000000bb0e2', 'birth', 'PUP-T2', '2025-05-01 12:00 America/New_York');
INSERT INTO lab.birth_event (event_id, dam_subject_id, sire_subject_id, litter_id) VALUES
    ('00000000-0000-0000-0000-0000000bb0e1', 'BF-T1', 'BM-T1', 'LITTER-ID-1'),
    ('00000000-0000-0000-0000-0000000bb0e2', NULL, NULL, 'LITTER-ID-1');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
       VALUES ('00000000-0000-0000-0000-0000000bb0e3', 'birth', 'PUP-T1', now());
       INSERT INTO lab.birth_event (event_id, litter_id)
       VALUES ('00000000-0000-0000-0000-0000000bb0e3', 'LITTER-ID-404')$q$,
    'birth_event_litter_id_fkey');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.litter SET litter_id = 'LITTER-ID-1b' WHERE litter_id = 'LITTER-ID-1'$q$,
    'birth_event_litter_id_fkey');
SELECT pg_temp.expect_error(
    $q$DELETE FROM lab.litter WHERE litter_id = 'LITTER-ID-1'$q$, 'birth_event_litter_id_fkey');

-- A pair code corrected in place follows into its litters; both edits are
-- recorded.
UPDATE lab.breeder_pair SET pair_code = 'AA' WHERE pair_code = 'A';
SELECT pg_temp.assert(
    (SELECT pair_code FROM lab.litter WHERE litter_id = 'LITTER-ID-1') = 'AA'
    AND (SELECT old_row ->> 'pair_code' || '>' || (new_row ->> 'pair_code') FROM lab.row_history
          WHERE table_name = 'breeder_pair') = 'A>AA'
    AND (SELECT row_key FROM lab.row_history WHERE table_name = 'litter')
        = '{"litter_id": "LITTER-ID-1"}'::jsonb,
    'a pair code changed in place cascades into its litters, and both are in row_history');

-- The births agree with their litter's pair; one that records no parents
-- does not disagree. A new sire on the pair makes the first birth disagree.
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'birth_parents_disagree_with_litter'),
    'births that agree with their litter''s pair, or record no parent, are not reported');
UPDATE lab.breeder_pair SET sire_subject_id = 'BM-T2' WHERE pair_code = 'AA';
SELECT pg_temp.assert(
    (SELECT string_agg(severity || '|' || subject || '|' || detail, '; ')
     FROM lab.fn_check_integrity() WHERE check_name = 'birth_parents_disagree_with_litter')
    = 'warning|00000000-0000-0000-0000-0000000bb0e1|litter LITTER-ID-1 is of pair AA (dam BF-T1, '
      'sire BM-T2), but the birth names dam BF-T1, sire BM-T1',
    'a birth whose sire is not its litter''s pair''s is reported, once');
-- A correction of the birth to the pair's sire clears it: only active
-- births are judged.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, supersedes) VALUES
    ('00000000-0000-0000-0000-0000000bb0e4', 'birth', 'PUP-T1', '2025-05-01 12:00 America/New_York',
     '00000000-0000-0000-0000-0000000bb0e1');
INSERT INTO lab.birth_event (event_id, dam_subject_id, sire_subject_id, litter_id) VALUES
    ('00000000-0000-0000-0000-0000000bb0e4', 'BF-T1', 'BM-T2', 'LITTER-ID-1');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'birth_parents_disagree_with_litter'),
    'the corrected birth agrees, and the superseded one is not judged');

-- Renaming a breeder follows into its pair (an edit row_history records)
-- and into the births that name it.
SELECT lab.fn_rename_subject('BF-T1', 'BF-T1x');
SELECT pg_temp.assert(
    (SELECT dam_subject_id FROM lab.breeder_pair WHERE pair_code = 'AA') = 'BF-T1x'
    AND (SELECT count(*) FROM lab.birth_event WHERE dam_subject_id = 'BF-T1x') = 2
    AND EXISTS (SELECT 1 FROM lab.row_history WHERE table_name = 'breeder_pair'
                AND old_row ->> 'dam_subject_id' = 'BF-T1' AND new_row ->> 'dam_subject_id' = 'BF-T1x'),
    'a breeder rename cascades into breeder_pair (recorded) and birth_event');

-- Protocols and the numbers they are approved for.
INSERT INTO lab.protocol (code, title, description, approved_on, expires_on) VALUES
    ('R-OLD-19', 'Old protocol', 'expired', '2019-06-26', '2022-06-25'),
    ('R-NEW-25', 'New protocol', 'in force', '2025-06-26', '2099-06-25'),
    ('R-UNDATED', 'No dates recorded', NULL, NULL, NULL);
INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n, note)
VALUES ('R-NEW-25', 'meriones_unguiculatus', 2, 'approval letter of 2025-06-26');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.protocol (code) VALUES ('R-X ')$q$, 'protocol_code_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.protocol (code, approved_on, expires_on)
       VALUES ('R-X', '2025-01-02', '2025-01-01')$q$, 'protocol_dates_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n)
       VALUES ('R-OLD-19', 'meriones_unguiculatus', -1)$q$, 'protocol_species_limit_n_ck');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n)
       VALUES ('R-NEW-25', 'meriones_unguiculatus', 3)$q$, 'protocol_species_limit_pkey');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n)
       VALUES ('R-NEW-25', 'no_such_species', 3)$q$, 'protocol_species_limit_species_code_fkey');
UPDATE lab.protocol SET title = 'Old protocol (closed)' WHERE code = 'R-OLD-19';
UPDATE lab.protocol_species_limit SET note = 'approval letter of 26 June 2025'
WHERE protocol_code = 'R-NEW-25';
SELECT pg_temp.assert(
    (SELECT row_key FROM lab.row_history WHERE table_name = 'protocol') = '{"code": "R-OLD-19"}'::jsonb
    AND (SELECT row_key FROM lab.row_history WHERE table_name = 'protocol_species_limit')
        = '{"protocol_code": "R-NEW-25", "species_code": "meriones_unguiculatus"}'::jsonb,
    'edits of a protocol and of an approved number are recorded with their keys');

-- Assignments, through lab.fn_assign_protocol. A date the record does not
-- give is NULL; where the row came from goes in attributes.
SELECT lab.fn_assign_protocol('PUP-T1', 'R-OLD-19') AS pa1 \gset
SELECT lab.fn_assign_protocol('PUP-T2', 'R-OLD-19', NULL, 'from the Master Log',
           '{"import": {"tab": "Master Animal Log", "source_value": "R-OLD-19"}}') AS pa2 \gset
SELECT pg_temp.assert(
    (SELECT assigned_on IS NULL AND assigned_at = now() AND assigned_login = session_user::text
            AND attributes -> 'import' ->> 'source_value' = 'R-OLD-19'
            AND note = 'from the Master Log'
     FROM lab.protocol_assignment WHERE assignment_id = :pa2),
    'an assignment with no date recorded stores NULL, its source, and the database''s time and login');

-- A raw INSERT is held to the same rules: the id, the time and the login
-- are the database's, whatever the client sends.
INSERT INTO lab.protocol_assignment (assignment_id, subject_id, protocol_code, assigned_on,
                                     assigned_at, assigned_login)
    OVERRIDING SYSTEM VALUE
    VALUES (9000000000000000000, 'MOUSE-T1', 'R-NEW-25', '2025-07-01', '2000-01-01Z', 'someone_else');
SELECT pg_temp.assert(
    (SELECT assignment_id < 9000000000000000000 AND assigned_at = now()
            AND assigned_login = session_user::text
     FROM lab.protocol_assignment WHERE subject_id = 'MOUSE-T1'),
    'an assignment''s id, time and login are the database''s');

-- What is refused, whichever way it is written.
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_protocol('NO-SUCH-ANIMAL', 'R-NEW-25')$q$,
    'subject NO-SUCH-ANIMAL does not exist');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_protocol('PUP-T1', 'r-new-25')$q$, 'protocol r-new-25 is not registered');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_protocol('PUP-T1', 'R-OLD-19')$q$,
    'PUP-T1 is already on protocol R-OLD-19');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.protocol_assignment (subject_id, protocol_code) VALUES ('PUP-T1', 'R-OLD-19')$q$,
    'PUP-T1 is already on protocol R-OLD-19');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_protocol(NULL, 'R-NEW-25')$q$, 'a subject id is required');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_protocol('PUP-T1', NULL)$q$, 'a protocol code is required');
SELECT pg_temp.expect_error(
    $q$INSERT INTO lab.protocol_assignment (subject_id, protocol_code, attributes)
       VALUES ('NOSP-T1', 'R-NEW-25', '[]')$q$, 'protocol_assignment_attributes_object_ck');

-- Moved to another protocol: the new row is the subject's protocol now, the
-- earlier one its history.
SELECT lab.fn_assign_protocol('PUP-T1', 'R-NEW-25', DATE '2025-07-01', 'moved') AS pa3 \gset
SELECT pg_temp.assert(
    (SELECT assignment_id || '|' || protocol_code FROM lab.protocol_assignment_current
      WHERE subject_id = 'PUP-T1') = :pa3 || '|R-NEW-25'
    AND (SELECT string_agg(assignment_id || ':' || is_current, ',' ORDER BY assignment_id)
         FROM lab.protocol_assignment_history WHERE subject_id = 'PUP-T1')
        = :pa1 || ':false,' || :pa3 || ':true',
    'the latest assignment is current; the earlier one stays in the history');
-- An assignment dated before the current one would silently become the
-- protocol now: refused. With either date not recorded the order cannot be
-- told, and the row entered last is the latest.
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_protocol('PUP-T1', 'R-OLD-19', DATE '2025-06-30')$q$,
    'which is earlier, would become its protocol now');
SELECT lab.fn_assign_protocol('PUP-T2', 'R-NEW-25', DATE '2020-01-01') AS pa4 \gset

-- Withdrawal: a reason is required, the row stays, the assignment before it
-- is current again, and an assignment is withdrawn once.
SELECT pg_temp.expect_error(
    format($q$SELECT lab.fn_withdraw_protocol_assignment(%s, '  ')$q$, :pa4), 'a reason is required');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_withdraw_protocol_assignment(NULL, 'x')$q$, 'an assignment id is required');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_withdraw_protocol_assignment(-5, 'x')$q$, 'protocol assignment -5 does not exist');
SELECT pg_temp.expect_error(
    format($q$INSERT INTO lab.protocol_assignment_withdrawal (assignment_id, reason)
              VALUES (%s, ' ')$q$, :pa4), 'protocol_assignment_withdrawal_reason_ck');
SELECT lab.fn_withdraw_protocol_assignment(:pa4, 'entered for the wrong animal') AS pw1 \gset
SELECT pg_temp.assert(
    (SELECT assignment_id FROM lab.protocol_assignment_current WHERE subject_id = 'PUP-T2') = :pa2
    AND (SELECT is_withdrawn AND NOT is_current AND withdrawal_id = :pw1
                AND withdrawal_reason = 'entered for the wrong animal'
                AND withdrawn_login = session_user::text AND withdrawn_at = now()
         FROM lab.protocol_assignment_history WHERE assignment_id = :pa4)
    AND EXISTS (SELECT 1 FROM lab.protocol_assignment WHERE assignment_id = :pa4),
    'a withdrawn assignment stays in the log, marked, and the one before it is current again');
SELECT pg_temp.expect_error(
    format($q$SELECT lab.fn_withdraw_protocol_assignment(%s, 'again')$q$, :pa4),
    'is already withdrawn');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_protocol('PUP-T2', 'R-OLD-19')$q$,
    'PUP-T2 is already on protocol R-OLD-19');

-- Both logs are append-only; the error says what to do instead.
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['protocol_assignment', 'protocol_assignment_withdrawal'] LOOP
        PERFORM pg_temp.expect_error(format('DELETE FROM lab.%I', t), 'append-only log');
        PERFORM pg_temp.expect_error(format('TRUNCATE lab.%I CASCADE', t), 'append-only log');
    END LOOP;
    PERFORM pg_temp.expect_error('UPDATE lab.protocol_assignment SET note = ''x''', 'append-only log');
    PERFORM pg_temp.expect_error('UPDATE lab.protocol_assignment_withdrawal SET reason = ''x''',
                                 'append-only log');
    PERFORM pg_temp.expect_error('TRUNCATE lab.protocol CASCADE', 'not allowed');
END;
$$;

-- Usage per protocol and species. PUP-T1 moved from R-OLD-19 to R-NEW-25 and
-- counts on both; PUP-T2's assignment to R-NEW-25 was withdrawn and counts on
-- neither its count nor the alive one. A species with no approved number
-- has approved_n NULL.
SELECT pg_temp.assert(
    (SELECT string_agg(protocol_code || '/' || species_code || ':' || coalesce(approved_n::text, '-')
                       || ':' || n_ever_assigned || ':' || n_current_alive || ':'
                       || coalesce(n_remaining::text, '-'), ' ' ORDER BY protocol_code, species_code)
     FROM lab.protocol_usage WHERE protocol_code IN ('R-OLD-19', 'R-NEW-25'))
    = 'R-NEW-25/meriones_unguiculatus:2:1:1:1 R-NEW-25/mus_musculus:-:1:1:- '
      'R-OLD-19/meriones_unguiculatus:-:2:1:-',
    'protocol_usage counts distinct subjects not withdrawn, and the ones on it now and alive');

-- A subject assigned to a protocol twice counts once; an endpoint takes it
-- out of the alive count only.
SELECT lab.fn_assign_protocol('PUP-T1', 'R-OLD-19', DATE '2025-08-01');
SELECT lab.fn_assign_protocol('PUP-T1', 'R-NEW-25', DATE '2025-09-01');
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000bb0e5', 'endpoint', 'PUP-T1', '2025-10-01 12:00Z');
INSERT INTO lab.endpoint_event (event_id, method) VALUES ('00000000-0000-0000-0000-0000000bb0e5', 'perfusion');
SELECT pg_temp.assert(
    (SELECT n_ever_assigned || ':' || n_current_alive FROM lab.protocol_usage
      WHERE protocol_code = 'R-NEW-25' AND species_code = 'meriones_unguiculatus') = '1:0',
    'a subject assigned twice counts once, and an endpointed one is not alive');

-- Integrity. Over the approved number: an error, per protocol and species.
-- Animals of a species with no approved number, or with no species: a
-- warning. Within the number: nothing.
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'protocol_limit_exceeded' AND severity = 'error'),
    'a protocol within its approved number is not reported');
SELECT lab.fn_assign_protocol('BM-T2', 'R-NEW-25');
SELECT lab.fn_assign_protocol('BF-T1x', 'R-NEW-25');
SELECT lab.fn_assign_protocol('NOSP-T1', 'R-NEW-25');
SELECT pg_temp.assert(
    (SELECT string_agg(severity || '|' || subject || '|' || detail, '; ' ORDER BY severity, detail)
     FROM lab.fn_check_integrity()
     WHERE check_name = 'protocol_limit_exceeded' AND subject IN ('R-OLD-19', 'R-NEW-25'))
    = 'error|R-NEW-25|3 subjects of species meriones_unguiculatus have been assigned to protocol '
      'R-NEW-25, which is approved for 2; '
      'warning|R-NEW-25|1 subjects of species mus_musculus have been assigned to protocol R-NEW-25, '
      'which has no approved number recorded for that species (lab.protocol_species_limit); '
      'warning|R-NEW-25|1 subjects with no species recorded have been assigned to protocol R-NEW-25; '
      'no approved number can apply to them; '
      'warning|R-OLD-19|2 subjects of species meriones_unguiculatus have been assigned to protocol '
      'R-OLD-19, which has no approved number recorded for that species (lab.protocol_species_limit)',
    'protocol_limit_exceeded: an error over the approved number, a warning where none is recorded');
-- Withdrawing the assignment that went over clears the error.
SELECT lab.fn_withdraw_protocol_assignment(
    (SELECT assignment_id FROM lab.protocol_assignment_current WHERE subject_id = 'BF-T1x'),
    'BF-T1x is a breeder, not on this protocol');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'protocol_limit_exceeded' AND severity = 'error'),
    'a withdrawn assignment is not counted against the approved number');

-- A live subject on an expired protocol: an error. PUP-T2 is on R-OLD-19,
-- which ended in 2022; PUP-T1 was there too but is endpointed and has moved
-- on; a protocol with no expiration date recorded is not taken as expired.
SELECT lab.fn_assign_protocol('MOUSE-T1', 'R-UNDATED');
SELECT pg_temp.assert(
    (SELECT string_agg(severity || '|' || subject || '|' || detail, '; ')
     FROM lab.fn_check_integrity()
     WHERE check_name = 'subject_protocol_expired'
       AND subject IN ('PUP-T1', 'PUP-T2', 'MOUSE-T1', 'BM-T2', 'NOSP-T1'))
    = 'error|PUP-T2|on protocol R-OLD-19 (assignment ' || :pa2 || '), whose approval ended on 2022-06-25',
    'a live subject on an expired protocol is reported; an endpointed one or an undated protocol is not');
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('00000000-0000-0000-0000-0000000bb0e6', 'endpoint', 'PUP-T2', '2025-10-01 12:00Z');
INSERT INTO lab.endpoint_event (event_id, method) VALUES ('00000000-0000-0000-0000-0000000bb0e6', 'overdose');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.fn_check_integrity()
                WHERE check_name = 'subject_protocol_expired' AND subject = 'PUP-T2'),
    'an endpointed subject is not reported on an expired protocol');

-- The expiry rule: a protocol is in force through its expiration date, in
-- the lab's zone (America/New_York), whatever the session's TimeZone.
SELECT current_setting('TimeZone') AS tz_saved \gset
SET LOCAL TimeZone = 'Pacific/Kiritimati';
SELECT pg_temp.assert(
    NOT lab.fn_protocol_expired('2022-06-25', '2022-06-26 03:59:59.999999Z')
    AND lab.fn_protocol_expired('2022-06-25', '2022-06-26 04:00Z')
    AND NOT lab.fn_protocol_expired('2026-01-10', '2026-01-11 04:59:59Z')
    AND lab.fn_protocol_expired('2026-01-10', '2026-01-11 05:00Z')
    AND lab.fn_protocol_expired(NULL, '2026-01-11 05:00Z') IS NULL,
    'fn_protocol_expired: the end of the expiration day in New York (EDT, EST), at UTC+14');
SET LOCAL TimeZone = 'Etc/GMT+12';
SELECT pg_temp.assert(
    NOT lab.fn_protocol_expired('2022-06-25', '2022-06-26 03:59:59.999999Z')
    AND lab.fn_protocol_expired('2022-06-25', '2022-06-26 04:00Z')
    AND (SELECT count(*) FROM lab.fn_check_integrity() WHERE check_name = 'subject_protocol_expired'
           AND subject IN ('PUP-T1', 'PUP-T2', 'MOUSE-T1', 'BM-T2', 'NOSP-T1')) = 0,
    'fn_protocol_expired: the same instants, the same answers, at UTC-12');
SET LOCAL TimeZone = :'tz_saved';

-- Renaming a subject with assignments and a withdrawal: the log follows the
-- subject (the rename hatch admits the cascade), and the withdrawal still
-- names its assignment.
SELECT lab.fn_rename_subject('PUP-T2', 'PUP-T2x');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.protocol_assignment WHERE subject_id = 'PUP-T2')
    AND (SELECT string_agg(assignment_id || ':' || is_withdrawn || ':' || is_current, ','
                           ORDER BY assignment_id)
         FROM lab.protocol_assignment_history WHERE subject_id = 'PUP-T2x')
        = :pa2 || ':false:true,' || :pa4 || ':true:false'
    AND (SELECT assignment_id FROM lab.protocol_assignment_withdrawal WHERE withdrawal_id = :pw1)
        = :pa4,
    'a subject rename carries its protocol assignments along, withdrawals included');

-- The pups of a litter, registered in one call (lab.fn_add_litter_pups): a
-- subject and a birth event each, with what the litter and its pair record,
-- or nothing at all.
INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, n_pups)
VALUES ('LITTER-ID-8', 'AA', 8, '2025-07-04', 5), ('LITTER-ID-9', 'AA', 9, NULL, NULL),
       ('LITTER-ID-10', NULL, NULL, '2025-01-15', NULL);
CREATE TEMP TABLE lp_out ON COMMIT DROP AS
SELECT * FROM lab.fn_add_litter_pups('LITTER-ID-8',
    '[{"subject_id": "SUBJ-ID-9002", "sex": "F", "birth_weight_g": "2.90"},
      {"subject_id": "SUBJ-ID-9001"},
      {"subject_id": "SUBJ-ID-9003", "sex": "M", "birth_weight_g": 3.1000000000000000001}]',
    '00000000-0000-0000-0000-0000000000b1', NULL, '00000000-0000-0000-0000-0000000000a1')
    WITH ORDINALITY AS t(subject_id, event_id, n);
SELECT pg_temp.assert(
    (SELECT string_agg(concat_ws('|', o.subject_id, s.sex, s.species_code, s.source, s.date_of_birth,
                                 b.dam_subject_id, b.sire_subject_id, b.litter_id,
                                 coalesce(b.birth_weight_g::text, '-'),
                                 e.occurred_at = '2025-07-04 16:00Z',
                                 e.attributes ->> 'occurred_precision',
                                 s.created_by = e.recorded_by), E'\n' ORDER BY o.n)
     FROM lp_out o JOIN lab.subject s USING (subject_id)
     JOIN lab.event_active e ON e.event_id = o.event_id AND e.subject_id = o.subject_id
     JOIN lab.birth_event b ON b.event_id = o.event_id)
    = 'SUBJ-ID-9002|F|meriones_unguiculatus|bred_in_house|2025-07-04|BF-T1x|BM-T2|LITTER-ID-8|2.90|t|day|t' || E'\n' ||
      'SUBJ-ID-9001|U|meriones_unguiculatus|bred_in_house|2025-07-04|BF-T1x|BM-T2|LITTER-ID-8|-|t|day|t' || E'\n' ||
      'SUBJ-ID-9003|M|meriones_unguiculatus|bred_in_house|2025-07-04|BF-T1x|BM-T2|LITTER-ID-8|3.1000000000000000001|t|day|t',
    'fn_add_litter_pups files each pup with the litter''s date and the pair''s parents, in order');
SELECT pg_temp.assert((SELECT n_pups FROM lab.litter WHERE litter_id = 'LITTER-ID-8') = 5,
    'registering pups leaves the breeding record''s count as it is');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"subject_id": "SUBJ-ID-9004"},
       {"subject_id": "SUBJ-ID-9001"}]', '00000000-0000-0000-0000-0000000000b1')$q$,
    'in the database already: SUBJ-ID-9001');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"subject_id": "SUBJ-ID-9004"},
       {"subject_id": "SUBJ-ID-9004"}]', '00000000-0000-0000-0000-0000000000b1')$q$,
    'named more than once: SUBJ-ID-9004');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"subject_id": "SUBJ-ID-9004"},
       {"subject_id": "subj-id-9001"}]', '00000000-0000-0000-0000-0000000000b1')$q$,
    'in the database already: SUBJ-ID-9001');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"subject_id": "SUBJ-ID-9004"},
       {"subject_id": "subj-id-9004"}]', '00000000-0000-0000-0000-0000000000b1')$q$,
    'named more than once: (SUBJ-ID-9004 = subj-id-9004|subj-id-9004 = SUBJ-ID-9004)');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"subject_id": "SUBJ-ID-9004"},
       {"subject_id": "SUBJ-ID-09001"}]', '00000000-0000-0000-0000-0000000000b1')$q$,
    'in the database already: SUBJ-ID-9001');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"subject_id": "SUBJ-ID-9004"},
       {"subject_id": "SUBJ-ID-09004"}]', '00000000-0000-0000-0000-0000000000b1')$q$,
    'named more than once: SUBJ-ID-0');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"sex": "F"}, {"subject_id": "SUBJ-ID-9004", "sex": "f"},
       {"subject_id": "SUBJ-ID-9005", "birth_weight_g": "1e1"}, {"subject_id": "SUBJ-ID-9006", "strain": "x"}, 7,
       {"subject_id": "SUBJ-ID-9007", "birth_weight_g": 0.0}]',
       '00000000-0000-0000-0000-0000000000b1')$q$,
    'pup 1 has no subject id; pup 2 \(SUBJ-ID-9004\) has the sex "f": it is M, F or U; '
    'pup 3 \(SUBJ-ID-9005\) has the birth weight "1e1": it is a number of grams above 0; '
    'pup 4 has a member other than subject_id, sex and birth_weight_g; pup 5 is not an object; '
    'pup 6 \(SUBJ-ID-9007\) has the birth weight "0.0"');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[]', '00000000-0000-0000-0000-0000000000b1')$q$,
    'at least one object');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"subject_id": "SUBJ-ID-9004"}]', NULL)$q$,
    'a project is required');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-404', '[{"subject_id": "SUBJ-ID-9004"}]',
       '00000000-0000-0000-0000-0000000000b1')$q$, 'there is no litter LITTER-ID-404');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-9', '[{"subject_id": "SUBJ-ID-9004"}]',
       '00000000-0000-0000-0000-0000000000b1')$q$, 'litter LITTER-ID-9 has no date of birth');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-10', '[{"subject_id": "SUBJ-ID-9004"}]',
       '00000000-0000-0000-0000-0000000000b1')$q$, 'give the species of the pups');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_add_litter_pups('LITTER-ID-8', '[{"subject_id": "SUBJ-ID-9004"},
       {"subject_id": "=1+1"}]', '00000000-0000-0000-0000-0000000000b1')$q$, '=1\+1');
SELECT lab.fn_add_litter_pups('LITTER-ID-10', '[{"subject_id": "SUBJ-ID-9005"}]',
    '00000000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.subject WHERE subject_id = 'SUBJ-ID-9004')
    AND (SELECT count(*) FROM lab.event WHERE subject_id LIKE 'SUBJ-ID-90%') = 4
    AND (SELECT e.occurred_at = '2025-01-15 17:00Z' AND b.dam_subject_id IS NULL
                AND b.sire_subject_id IS NULL
         FROM lab.event e JOIN lab.birth_event b USING (event_id)
         WHERE e.subject_id = 'SUBJ-ID-9005'),
    'a refused call registers no pup; a litter of no pair records no parent, at noon EST');

-- ---------------------------------------------------------------------------
-- "Latest" is the database's order: the policy triggers draw the ids
-- ---------------------------------------------------------------------------
-- tag_current, variable_current, artifact_disposition_latest,
-- scan_file_latest and the schedule take the latest row by id. A row sent
-- with OVERRIDING SYSTEM VALUE and an id of its own is given the sequence's
-- next value instead, so the row written after it is still the latest. (Two
-- writers at once: tests/check_schema_concurrency.py.)
SELECT lab.fn_register_tag('topic:forged_order');
INSERT INTO lab.tag_assignment (assignment_id, entity_kind, subject_id, tag, op)
    OVERRIDING SYSTEM VALUE
    VALUES (9000000000000000000, 'subject', 'G2-renamed', 'topic:forged_order', 'add');
SELECT lab.fn_tag('subject', 'G2-renamed', 'topic:forged_order', 'remove');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.tag_current
                WHERE entity_id = 'G2-renamed' AND tag = 'topic:forged_order')
    AND (SELECT max(assignment_id) FROM lab.tag_assignment) < 9000000000000000000,
    'a tag assignment''s id is the database''s: the remove written after is the latest row');

SELECT lab.fn_set_variable('subject', 'G2-renamed', 'forged order', 100, p_units => 'um');
INSERT INTO lab.variable_value (value_id, entity_kind, subject_id, variable, op, value_num)
    OVERRIDING SYSTEM VALUE
    VALUES (9000000000000000000, 'subject', 'G2-renamed', 'forged order', 'set', 999);
SELECT lab.fn_set_variable('subject', 'G2-renamed', 'forged order', 200);
SELECT pg_temp.assert(
    (SELECT value FROM lab.variable_current
      WHERE entity_id = 'G2-renamed' AND variable = 'forged order') = '200'
    AND (SELECT max(value_id) FROM lab.variable_value) < 9000000000000000000,
    'a value''s id is the database''s: the value set after is the current one');

INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('00000000-0000-0000-0000-00000000ee01', 'husbandry', 'G2-renamed', now());
INSERT INTO lab.husbandry_event (event_id, measure, weight_g)
VALUES ('00000000-0000-0000-0000-00000000ee01', 'weight', 61);
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
VALUES ('00000000-0000-0000-0000-00000000ef01', '00000000-0000-0000-0000-00000000ee01',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-test'), 'G2/forged-order.csv',
        repeat('cd', 32));
INSERT INTO lab.artifact_disposition (disposition_id, artifact_id, disposition, occurred_at)
    OVERRIDING SYSTEM VALUE
    VALUES (9000000000000000000, '00000000-0000-0000-0000-00000000ef01', 'deleted', now());
INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
VALUES ('00000000-0000-0000-0000-00000000ef01', 'restored', now());
SELECT pg_temp.assert(
    EXISTS (SELECT 1 FROM lab.artifact_present
            WHERE artifact_id = '00000000-0000-0000-0000-00000000ef01')
    AND (SELECT max(disposition_id) FROM lab.artifact_disposition) < 9000000000000000000,
    'a disposition''s id is the database''s: the file restored after is present');

SELECT pg_temp.scan_add('forged-order/Data', 'report') AS forged_dir \gset
INSERT INTO lab.scan_run (scan_run_id, scan_directory_id, command, mode, started_at)
    OVERRIDING SYSTEM VALUE
    VALUES (9000000000000000000, :forged_dir, 'apply', 'report', '2026-06-01 02:00Z');
INSERT INTO lab.scan_run (scan_directory_id, command, mode) VALUES (:forged_dir, 'apply', 'report');
INSERT INTO lab.scan_file (scan_file_id, scan_run_id, storage_root_id, relative_path, size_bytes,
                           mtime_ns, status)
    OVERRIDING SYSTEM VALUE
    SELECT 9000000000000000000, min(scan_run_id), pg_temp.scan_root(), 'forged-order/Data/a.mat',
           1, 1, 'pending'
    FROM lab.scan_run WHERE scan_directory_id = :forged_dir;
INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, status)
    SELECT max(scan_run_id), pg_temp.scan_root(), 'forged-order/Data/a.mat', 'cleared'
    FROM lab.scan_run WHERE scan_directory_id = :forged_dir;
SELECT pg_temp.assert(
    (SELECT max(scan_run_id) FROM lab.scan_run) < 9000000000000000000
    AND (SELECT last_run_started_at > '2026-06-01 02:00Z' FROM lab.fn_scan_status()
          WHERE scan_directory_id = :forged_dir)
    AND EXISTS (SELECT 1 FROM lab.scan_run
                WHERE scan_directory_id = :forged_dir AND started_at = '2026-06-01 02:00Z')
    AND (SELECT status FROM lab.scan_file_latest
          WHERE relative_path = 'forged-order/Data/a.mat') = 'cleared'
    AND (SELECT max(scan_file_id) FROM lab.scan_file) < 9000000000000000000,
    'the ids of runs and memory rows are the database''s: the ones written after are the latest; '
    'the owner may give a run''s started_at (rows of an earlier day)');

-- ---------------------------------------------------------------------------
-- Project badges
-- ---------------------------------------------------------------------------
-- Every project has its badge from the moment it is created, drawn by the
-- database. The drawing rules of generator_version 1 never change: the digest
-- below is of all 276480 designs for one project id (the text of the lab's
-- generator, checked against it byte for byte when the rules were written),
-- and a change to the rules is a new generator_version, which leaves the
-- badges already drawn alone.
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.project p
                WHERE NOT EXISTS (SELECT 1 FROM lab.project_badge b
                                  WHERE b.project_id = p.project_id))
    AND NOT EXISTS (SELECT 1 FROM lab.project_badge
                    WHERE generator_version <> 1
                       OR svg <> lab.fn_project_badge_svg(project_id, design_no)),
    'every project has a badge, drawn by the version-1 rules from its id and design');
SELECT pg_temp.assert(
    (SELECT md5(string_agg(lab.fn_project_badge_svg('00000000-0000-0000-0000-0000000000b1', d),
                           '' ORDER BY d))
       FROM generate_series(0, 276479) AS d) = 'c835bfbffb40ce8b38c34650111b1b92',
    'the version-1 drawing rules give the text they always gave');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_project_badge_svg('00000000-0000-0000-0000-0000000000b1', 276480)$q$,
    'badge design 276480 is not one of 0 to 276479');
-- The design an attempt draws: the first nine bytes of SHA-256 of the seed
-- text, each modulo its radix, as one number.
SELECT pg_temp.assert(
    lab.fn_project_badge_attempt('00000000-0000-0000-0000-0000000000b1', 0)
      = (SELECT ((((((((get_byte(h, 0) % 5) * 4 + get_byte(h, 1) % 4) * 3 + get_byte(h, 2) % 3)
                      * 2 + get_byte(h, 3) % 2) * 4 + get_byte(h, 4) % 4) * 8 + get_byte(h, 5) % 8)
                   * 6 + get_byte(h, 6) % 6) * 4 + get_byte(h, 7) % 4) * 3 + get_byte(h, 8) % 3
           FROM (SELECT sha256(convert_to('00000000-0000-0000-0000-0000000000b1', 'UTF8')) AS h) AS x)
    AND lab.fn_project_badge_attempt('00000000-0000-0000-0000-0000000000b1', 2)
      = (SELECT ((((((((get_byte(h, 0) % 5) * 4 + get_byte(h, 1) % 4) * 3 + get_byte(h, 2) % 3)
                      * 2 + get_byte(h, 3) % 2) * 4 + get_byte(h, 4) % 4) * 8 + get_byte(h, 5) % 8)
                   * 6 + get_byte(h, 6) % 6) * 4 + get_byte(h, 7) % 4) * 3 + get_byte(h, 8) % 3
           FROM (SELECT sha256(convert_to('00000000-0000-0000-0000-0000000000b1#2', 'UTF8')) AS h) AS x),
    'an attempt''s design comes from SHA-256 of the id, then ''#'' and the attempt after the first');

-- No two projects share a design.
INSERT INTO lab.project (name)
SELECT 'badge test ' || n FROM generate_series(1, 256) AS n;
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.project_badge) = (SELECT count(*) FROM lab.project)
    AND (SELECT count(DISTINCT design_no) FROM lab.project_badge)
      = (SELECT count(*) FROM lab.project_badge),
    'every project has a design no other project has');
SELECT pg_temp.expect_error(
    $q$UPDATE lab.project_badge SET design_no = (SELECT design_no FROM lab.project_badge
                                                  WHERE project_id = '00000000-0000-0000-0000-0000000000b1')
       WHERE project_id <> '00000000-0000-0000-0000-0000000000b1'$q$,
    'duplicate key');

-- A new project takes its first attempt's design, or, when another project has
-- that one, the next attempt's.
SELECT lab.fn_project_badge_attempt('00000000-0000-0000-0000-00000000badc', 0) AS badge_first \gset
SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-0000000000b1', :badge_first);
INSERT INTO lab.project (project_id, name)
VALUES ('00000000-0000-0000-0000-00000000badc', 'badge collision test');
SELECT pg_temp.assert(
    (SELECT design_no FROM lab.project_badge WHERE project_id = '00000000-0000-0000-0000-00000000badc')
      = (SELECT lab.fn_project_badge_attempt('00000000-0000-0000-0000-00000000badc', k)
           FROM generate_series(1, 100) AS k
          WHERE NOT EXISTS (SELECT 1 FROM lab.project_badge b
                            WHERE b.project_id <> '00000000-0000-0000-0000-00000000badc'
                              AND b.design_no = lab.fn_project_badge_attempt(
                                      '00000000-0000-0000-0000-00000000badc', k))
          ORDER BY k LIMIT 1)
    AND (SELECT design_no FROM lab.project_badge
          WHERE project_id = '00000000-0000-0000-0000-00000000badc') <> :badge_first,
    'a design another project has is passed over for the next attempt''s');

-- Asking again gives another design; the owner may also name one that no
-- other project has. Each change is in row_history, and the picture is
-- redrawn.
SELECT design_no AS badge_before FROM lab.project_badge
WHERE project_id = '00000000-0000-0000-0000-00000000badc' \gset
SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-00000000badc') AS badge_again \gset
SELECT pg_temp.assert(
    :badge_again <> :badge_before
    AND (SELECT design_no = :badge_again
                AND svg = lab.fn_project_badge_svg(project_id, design_no)
           FROM lab.project_badge WHERE project_id = '00000000-0000-0000-0000-00000000badc'),
    'asking for a badge again gives another design');
SELECT d AS badge_free FROM generate_series(0, 276479) AS d
WHERE NOT EXISTS (SELECT 1 FROM lab.project_badge WHERE design_no = d) ORDER BY d LIMIT 1 \gset
SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-00000000badc', :badge_free) AS badge_named \gset
SELECT pg_temp.assert(
    :badge_named = :badge_free
    AND (SELECT design_no = :badge_free AND svg = lab.fn_project_badge_svg(project_id, :badge_free)
           FROM lab.project_badge WHERE project_id = '00000000-0000-0000-0000-00000000badc')
    AND (SELECT count(*) FROM lab.row_history
          WHERE table_name = 'project_badge' AND operation = 'UPDATE'
            AND row_key = '{"project_id": "00000000-0000-0000-0000-00000000badc"}') = 2
    AND (SELECT (old_row ->> 'design_no')::integer FROM lab.row_history
          WHERE table_name = 'project_badge'
            AND row_key = '{"project_id": "00000000-0000-0000-0000-00000000badc"}'
          ORDER BY history_id LIMIT 1) = :badge_before,
    'the owner may name a design; every change of a badge is in row_history');
SELECT pg_temp.expect_error(
    format($q$SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-00000000badc', %s)$q$,
           :badge_first),
    format('badge design %s is another project''s', :badge_first));
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-0000000000b1', -1)$q$,
    'badge design -1 is not one of 0 to 276479');
SELECT pg_temp.expect_error(
    $q$SELECT lab.fn_assign_project_badge('00000000-0000-0000-0000-00000000ffff')$q$,
    'project 00000000-0000-0000-0000-00000000ffff does not exist');
-- The trigger function draws badges for lab.project's rows only.
CREATE TEMP TABLE badge_probe (project_id uuid);
CREATE TRIGGER trg_badge_probe AFTER INSERT ON badge_probe
    FOR EACH ROW EXECUTE FUNCTION lab.fn_project_badge_on_insert();
SELECT pg_temp.expect_error(
    $q$INSERT INTO badge_probe VALUES ('00000000-0000-0000-0000-0000000000b1')$q$,
    'is the trigger of lab.project only');
DROP TABLE badge_probe;

-- The row_history trigger function records changes to tables of schema lab
-- only: on any other table it refuses, even for the owner, who may attach it
-- (roles_test.sql: a member may not).
CREATE TEMP TABLE history_probe (subject_id text PRIMARY KEY, notes text);
INSERT INTO history_probe VALUES ('FORGED', 'a');
CREATE TRIGGER trg_history_probe AFTER UPDATE OR DELETE ON history_probe
    FOR EACH ROW EXECUTE FUNCTION lab.fn_log_row_change('subject_id');
SELECT pg_temp.expect_error(
    $q$UPDATE history_probe SET notes = 'b'$q$,
    'records changes to tables of schema lab only, not pg_temp_[0-9]+\.history_probe');
SELECT pg_temp.expect_error(
    $q$DELETE FROM history_probe$q$, 'records changes to tables of schema lab only');
DROP TABLE history_probe;
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.row_history WHERE row_key ->> 'subject_id' = 'FORGED'),
    'no row_history row was written for a table outside schema lab');

-- ---------------------------------------------------------------------------
-- lab.fn_record_event: an event with its detail row, inputs and output files
-- ---------------------------------------------------------------------------
CREATE FUNCTION pg_temp.expect_detail(p_sql text, p_state text, p_pattern text DEFAULT '')
RETURNS text LANGUAGE plpgsql AS $$
DECLARE v_detail text;
BEGIN
    BEGIN
        EXECUTE p_sql;
    EXCEPTION WHEN OTHERS THEN
        GET STACKED DIAGNOSTICS v_detail = PG_EXCEPTION_DETAIL;
        IF SQLSTATE <> p_state OR SQLERRM !~ p_pattern THEN
            RAISE EXCEPTION 'ASSERTION FAILED: % raised % "%", expected % /%/',
                p_sql, SQLSTATE, SQLERRM, p_state, p_pattern;
        END IF;
        RETURN v_detail;
    END;
    RAISE EXCEPTION 'ASSERTION FAILED: % succeeded, expected an error %', p_sql, p_state;
END;
$$;

-- The same, for the statements whose DETAIL nobody reads.
CREATE FUNCTION pg_temp.expect_state(p_sql text, p_state text, p_pattern text DEFAULT '')
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_temp.expect_detail(p_sql, p_state, p_pattern);
END;
$$;

CREATE FUNCTION pg_temp.rec(p_record jsonb, p_digest text, p_skip boolean DEFAULT false)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM lab.fn_record_event(p_record, p_digest, p_skip);
END;
$$;

INSERT INTO lab.storage_root (name) VALUES ('nas-record');
INSERT INTO lab.subject (subject_id, project_id)
VALUES ('RE1', '00000000-0000-0000-0000-0000000000b1'),
       ('RE2', '00000000-0000-0000-0000-0000000000b1');
INSERT INTO lab.session (session_id, subject_id, label, storage_root_id, relative_path)
VALUES ('00000000-0000-0000-0000-0000000e5e01', 'RE1', 's1',
        (SELECT root_id FROM lab.storage_root WHERE name = 'nas-record'), 'RE1/s1');
CREATE TEMP TABLE re_root AS
SELECT root_id AS id FROM lab.storage_root WHERE name = 'nas-record';

SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.acquisition_system WHERE code IN ('mabr', 'epsych')) = 2,
    'MABR and EPsych are seeded acquisition systems');

-- A recording with a raw file, a 20-digit number and a number that is no double.
CREATE TEMP TABLE re_out AS
SELECT lab.fn_record_event(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000001", "event_type": "recording",
    "occurred_at": "2026-11-14T09:30:00.000000-05:00",
    "session_id": "00000000-0000-0000-0000-0000000e5e01",
    "attributes": {"client": "schema_test", "big": 12345678901234567890.5},
    "detail": {"acquisition_system_code": "mabr", "sample_rate_hz": 24414.0625,
               "duration_s": 12345678901234567890, "n_channels": "64.0",
               "hardware_config": {"gain": 1.50}},
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1\\s1\\raw.rhd",
                 "checksum": "%s", "size_bytes": 4096, "role": "raw", "format": "rhd",
                 "artifact_id": "ac000000-0000-0000-0000-000000000001"}]} $r$,
    (SELECT id FROM re_root), repeat('A', 64))::jsonb, repeat('D', 64)) AS r;
SELECT pg_temp.assert((SELECT r->>'outcome' FROM re_out) = 'inserted'
    AND (SELECT r->'outputs'->0->>'artifact_id' FROM re_out) = 'ac000000-0000-0000-0000-000000000001'
    AND (SELECT (r->'outputs'->0->>'unchanged')::boolean FROM re_out) IS FALSE
    AND (SELECT r->'skipped_inputs' FROM re_out) = '[]'
    AND (SELECT r->'skipped_replaces' FROM re_out) = '[]',
    'a first record is inserted and answers its output ids');
SELECT pg_temp.assert(
    (SELECT sample_rate_hz::text || '|' || duration_s::text || '|' || n_channels
            || '|' || acquisition_system_code || '|' || modality || '|' || hardware_config::text
       FROM lab.recording_event WHERE event_id = 'ec000000-0000-0000-0000-000000000001')
    = '24414.0625|12345678901234567890|64|mabr|ephys|{"gain": 1.50}',
    'numbers keep every digit and a column not given takes its default');
SELECT pg_temp.assert(
    (SELECT e.subject_id || '|' || (e.attributes->>'client_digest') || '|' || (e.attributes->>'big')
            || '|' || (e.recorded_login = session_user)
       FROM lab.event e WHERE e.event_id = 'ec000000-0000-0000-0000-000000000001')
    = 'RE1|' || repeat('d', 64) || '|12345678901234567890.5|true',
    'the subject comes from the session, the digest is kept in lower case, the login is stamped');
SELECT pg_temp.assert(
    (SELECT a.relative_path || '|' || a.checksum = 'RE1/s1/raw.rhd|' || repeat('a', 64)
            AND a.subject_id = 'RE1' AND a.session_id = '00000000-0000-0000-0000-0000000e5e01'
            AND a.produced_by_event_id = 'ec000000-0000-0000-0000-000000000001'
            AND a.created_login = session_user
       FROM lab.artifact a WHERE a.artifact_id = 'ac000000-0000-0000-0000-000000000001'),
    'an output is filed as the database writes it, under the event''s subject and session');

-- Sent again (also with the digest in another case): existing, nothing written.
SELECT pg_temp.assert((SELECT count(*) FROM lab.event WHERE event_id = 'ec000000-0000-0000-0000-000000000001') = 1
    AND lab.fn_record_event(format($r$ {
    "event_id": "EC000000-0000-0000-0000-000000000001", "event_type": "recording",
    "occurred_at": "2026-11-14T09:30:00.000000-05:00",
    "session_id": "00000000-0000-0000-0000-0000000e5e01",
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/raw.rhd", "checksum": "%s"}]} $r$,
    (SELECT id FROM re_root), repeat('a', 64))::jsonb, repeat('d', 64))
    = jsonb_build_object('event_id', 'ec000000-0000-0000-0000-000000000001', 'outcome', 'existing',
        'outputs', jsonb_build_array(jsonb_build_object(
            'artifact_id', 'ac000000-0000-0000-0000-000000000001', 'unchanged', false)),
        'skipped_inputs', '[]'::jsonb, 'skipped_replaces', '[]'::jsonb)
    AND (SELECT count(*) FROM lab.event) = (SELECT count(*) FROM lab.event)
    AND (SELECT count(*) FROM lab.artifact WHERE produced_by_event_id = 'ec000000-0000-0000-0000-000000000001') = 1,
    'the same record sent again is existing, answers the ids, and writes nothing');

-- CLB01: the id is another record's.
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000001",
        "event_type": "recording", "occurred_at": "2026-11-14T09:30:00-05:00"}', %L)$q$,
    repeat('e', 64)), 'CLB01',
    '^event ec000000-0000-0000-0000-000000000001 is in the database already as a different record');
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event('{"event_id": "00000000-0000-0000-0000-0000000000e1",
        "event_type": "recording", "occurred_at": "2026-11-14T09:30:00-05:00"}', %L)$q$,
    repeat('e', 64)), 'CLB01', 'digest none');

-- An analysis that consumes the raw file, writes a new file, reuses one, and
-- takes the place of another.
SELECT pg_temp.rec(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000002", "event_type": "analysis",
    "occurred_at": "2026-11-14T10:00:00-05:00", "subject_id": "RE1",
    "detail": {"pipeline_name": "extract", "code_version": "c677202",
               "parameters": {"threshold": 4.5000000000000001},
               "started_at": "2026-11-14T10:00:00-05:00", "finished_at": "2026-11-14T10:30:00-05:00",
               "status": "succeeded"},
    "inputs": [{"artifact_id": "ac000000-0000-0000-0000-000000000001", "role": "raw"}],
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/spikes.mat", "checksum": "%s",
                 "artifact_id": "ac000000-0000-0000-0000-000000000002", "role": "spikes"}]} $r$,
    (SELECT id FROM re_root), repeat('b', 64))::jsonb, repeat('1', 64));
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.event_input WHERE event_id = 'ec000000-0000-0000-0000-000000000002'
        AND artifact_id = 'ac000000-0000-0000-0000-000000000001' AND role = 'raw') = 1
    AND (SELECT parameters::text FROM lab.analysis_event
          WHERE event_id = 'ec000000-0000-0000-0000-000000000002') = '{"threshold": 4.5000000000000001}',
    'an input edge is written and a jsonb number keeps its digits');

-- The same bytes at the same path again: the row is reused, listed as unchanged.
CREATE TEMP TABLE re_reuse AS
SELECT lab.fn_record_event(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000003", "event_type": "analysis",
    "occurred_at": "2026-11-14T11:00:00-05:00", "subject_id": "RE1",
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1\\s1\\spikes.mat", "checksum": "%s",
                 "artifact_id": "ac000000-0000-0000-0000-0000000000ff"}]} $r$,
    (SELECT id FROM re_root), upper(repeat('b', 64)))::jsonb, repeat('2', 64)) AS r;
SELECT pg_temp.assert(
    (SELECT r->'outputs' FROM re_reuse)
        = '[{"artifact_id": "ac000000-0000-0000-0000-000000000002", "unchanged": true}]'
    AND (SELECT e.attributes->'unchanged_outputs' FROM lab.event e
          WHERE e.event_id = 'ec000000-0000-0000-0000-000000000003')
        = '["ac000000-0000-0000-0000-000000000002"]'
    AND NOT EXISTS (SELECT 1 FROM lab.artifact WHERE produced_by_event_id = 'ec000000-0000-0000-0000-000000000003'),
    'a file registered already is reused (paths and checksums as the database writes them) and listed');
-- ... and sent again it still says so.
SELECT pg_temp.assert(lab.fn_record_event(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000003", "event_type": "analysis",
    "occurred_at": "2026-11-14T11:00:00-05:00", "subject_id": "RE1",
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/spikes.mat", "checksum": "%s"}]} $r$,
    (SELECT id FROM re_root), repeat('b', 64))::jsonb, repeat('2', 64))
    -> 'outputs' = '[{"artifact_id": "ac000000-0000-0000-0000-000000000002", "unchanged": true}]',
    'existing reports a reused file as unchanged');

-- Other bytes at the path take its place: the old row is recorded replaced.
SELECT pg_temp.rec(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000004", "event_type": "analysis",
    "occurred_at": "2026-11-15T10:00:00-05:00", "subject_id": "RE1",
    "detail": {"finished_at": "2026-11-15T10:30:00-05:00"},
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/spikes.mat", "checksum": "%s",
                 "artifact_id": "ac000000-0000-0000-0000-000000000004",
                 "replaces": "ac000000-0000-0000-0000-000000000002"}]} $r$,
    (SELECT id FROM re_root), repeat('c', 64))::jsonb, repeat('3', 64));
SELECT pg_temp.assert(
    (SELECT d.disposition || '|' || d.successor_artifact_id || '|' || d.occurred_at
            || '|' || (d.recorded_login = session_user)
       FROM lab.artifact_disposition d WHERE d.artifact_id = 'ac000000-0000-0000-0000-000000000002')
    = 'replaced|ac000000-0000-0000-0000-000000000004|' || '2026-11-15T10:30:00-05:00'::timestamptz::text || '|true',
    'a replaced file is recorded as of the run''s finished_at');
SELECT pg_temp.assert(lab.fn_record_event(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000004", "event_type": "analysis",
    "occurred_at": "2026-11-15T10:00:00-05:00", "subject_id": "RE1",
    "detail": {"finished_at": "2026-11-15T10:30:00-05:00"},
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/spikes.mat", "checksum": "%s",
                 "replaces": "ac000000-0000-0000-0000-000000000002"}]} $r$,
    (SELECT id FROM re_root), repeat('c', 64))::jsonb, repeat('3', 64))->'skipped_replaces' = '[]',
    'a replacement already recorded is not reported again');

-- The same bytes back after a deletion: restored.
INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at)
VALUES ('ac000000-0000-0000-0000-000000000004', 'deleted', '2026-11-16 08:00-05');
SELECT pg_temp.rec(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000005", "event_type": "analysis",
    "occurred_at": "2026-11-17T10:00:00-05:00", "subject_id": "RE1",
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/spikes.mat", "checksum": "%s"}]} $r$,
    (SELECT id FROM re_root), repeat('c', 64))::jsonb, repeat('4', 64));
SELECT pg_temp.assert(
    (SELECT d.disposition || '|' || d.occurred_at FROM lab.artifact_disposition_latest d
      WHERE d.artifact_id = 'ac000000-0000-0000-0000-000000000004')
    = 'restored|' || '2026-11-17T10:00:00-05:00'::timestamptz::text,
    'a file written again after it was recorded as deleted is restored');

-- Inputs and replacements the database does not have yet.
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000006",
        "event_type": "analysis", "occurred_at": "2026-11-18T10:00:00-05:00", "subject_id": "RE1",
        "inputs": [{"artifact_id": "ac000000-0000-0000-0000-0000000000a9"}]}', %L)$q$,
    repeat('5', 64)), '23503');
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.event WHERE event_id = 'ec000000-0000-0000-0000-000000000006'),
    'a refused record writes nothing');
SELECT pg_temp.rec(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000006", "event_type": "analysis",
    "occurred_at": "2026-11-18T10:00:00-05:00", "subject_id": "RE1",
    "inputs": [{"artifact_id": "ac000000-0000-0000-0000-000000000001"},
               {"artifact_id": "ac000000-0000-0000-0000-0000000000a9"}],
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/fig.png", "checksum": "%s",
                 "artifact_id": "ac000000-0000-0000-0000-000000000006",
                 "replaces": "ac000000-0000-0000-0000-0000000000b9"}]} $r$,
    (SELECT id FROM re_root), repeat('6', 64))::jsonb, repeat('5', 64), true);
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.event_input WHERE event_id = 'ec000000-0000-0000-0000-000000000006') = 1
    AND NOT EXISTS (SELECT 1 FROM lab.artifact_disposition
                     WHERE successor_artifact_id = 'ac000000-0000-0000-0000-000000000006'),
    'with p_skip_missing what is not there is left out');
CREATE TEMP TABLE re_again AS
SELECT lab.fn_record_event(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000006", "event_type": "analysis",
    "occurred_at": "2026-11-18T10:00:00-05:00", "subject_id": "RE1",
    "inputs": [{"artifact_id": "ac000000-0000-0000-0000-000000000001"},
               {"artifact_id": "ac000000-0000-0000-0000-0000000000a9"}],
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/fig.png", "checksum": "%s",
                 "replaces": "ac000000-0000-0000-0000-0000000000b9"}]} $r$,
    (SELECT id FROM re_root), repeat('6', 64))::jsonb, repeat('5', 64), true) AS r;
SELECT pg_temp.assert((SELECT r->>'outcome' FROM re_again) = 'existing'
    AND (SELECT r->'skipped_inputs' FROM re_again) = '["ac000000-0000-0000-0000-0000000000a9"]'
    AND (SELECT r->'skipped_replaces' FROM re_again) = '["ac000000-0000-0000-0000-0000000000b9"]',
    'existing reports again what the first send left out');
-- Once the input is registered and its edge added, it is no longer reported.
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
VALUES ('ac000000-0000-0000-0000-0000000000a9', 'ec000000-0000-0000-0000-000000000001',
        (SELECT id FROM re_root), 'RE1/s1/late.rhd', repeat('9', 64));
INSERT INTO lab.event_input (event_id, artifact_id)
VALUES ('ec000000-0000-0000-0000-000000000006', 'ac000000-0000-0000-0000-0000000000a9');
SELECT pg_temp.assert(lab.fn_record_event(format($r$ {
    "event_id": "ec000000-0000-0000-0000-000000000006", "event_type": "analysis",
    "occurred_at": "2026-11-18T10:00:00-05:00", "subject_id": "RE1",
    "inputs": [{"artifact_id": "ac000000-0000-0000-0000-000000000001"},
               {"artifact_id": "ac000000-0000-0000-0000-0000000000a9"}],
    "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/fig.png", "checksum": "%s"}]} $r$,
    (SELECT id FROM re_root), repeat('6', 64))::jsonb, repeat('5', 64))->'skipped_inputs' = '[]',
    'an input that has its edge now is not reported');

-- CLB04: a file only withdrawn rows describe.
SELECT lab.fn_retract('artifact', 'ac000000-0000-0000-0000-000000000006', 'entered in error');
SELECT pg_temp.assert(pg_temp.expect_detail(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000007",
        "event_type": "analysis", "occurred_at": "2026-11-19T10:00:00-05:00", "subject_id": "RE1",
        "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/fig.png", "checksum": "%s"}]}', %L)$q$,
    (SELECT id FROM re_root), repeat('6', 64), repeat('7', 64)), 'CLB04', '^outputs\[0\]: no active row describes the file .*which was retracted')
    LIKE '[{"field": "outputs[0]"%',
    'a withdrawn file is refused, CLB04, with its reason');
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.event WHERE event_id = 'ec000000-0000-0000-0000-000000000007'),
    'a file withdrawn: nothing was written');

-- CLB02: everything wrong is reported together, before anything is written.
CREATE TEMP TABLE re_bad AS
SELECT pg_temp.expect_detail($q$
    SELECT lab.fn_record_event('{"event_id": "not-a-uuid", "event_type": "analysis",
        "occurred_at": "2026-11-14T09:30:00", "bogus": 1,
        "attributes": {"client_digest": "x"},
        "detail": {"started_at": "2026-11-14 09:30:00", "nope": 1, "status": 3},
        "inputs": [{"artifact_id": "ac000000-0000-0000-0000-000000000001", "extra": 1},
                   {"artifact_id": "ac000000-0000-0000-0000-000000000001"}],
        "outputs": [{"storage_root_id": 1.5, "relative_path": "a\\b", "checksum": "ab", "size_bytes": 0.5},
                    {"storage_root_id": 1, "relative_path": "a/b", "checksum": "ab", "checksum_algo": "crc"}]}',
        'xyz')$q$, 'CLB02', '^the record cannot be stored: ') AS detail;
SELECT pg_temp.assert(
    (SELECT (SELECT array_agg(p->>'field' ORDER BY p->>'field') FROM jsonb_array_elements(detail::jsonb) p)
       FROM re_bad)
    = ARRAY['attributes', 'bogus', 'detail.nope', 'detail.started_at', 'detail.status', 'digest',
            'event_id', 'inputs[0].extra', 'inputs[1].artifact_id', 'occurred_at',
            'outputs[0].size_bytes', 'outputs[0].storage_root_id', 'outputs[1].checksum_algo'],
    'a record with many problems reports them all, by name');
SELECT pg_temp.assert(
    (SELECT p->>'problem' FROM re_bad, jsonb_array_elements(detail::jsonb) p WHERE p->>'field' = 'occurred_at')
    LIKE '%offset%'
    AND (SELECT p->>'problem' FROM re_bad, jsonb_array_elements(detail::jsonb) p WHERE p->>'field' = 'outputs[0].size_bytes')
    = 'must be a whole number (got 0.5)',
    'the problems say what is wrong');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008", "event_type": "analysis",
        "occurred_at": "0026-11-14T09:30:00-05:00", "recorded_at": "2200-01-01T00:00:00Z",
        "detail": {"started_at": "1989-12-31T23:59:59Z", "finished_at": "9999-01-01T00:00:00Z"}}',
        repeat('8', 64))$q$,
    'CLB02', 'occurred_at: must lie from 1990-01-01 up to 2200-01-01 UTC \(got 0026-11-14T09:30:00-05:00\)'
             '.*recorded_at: must lie from.*started_at: must lie from.*finished_at: must lie from');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008", "event_type": "analysis",
        "occurred_at": "infinity"}', repeat('8', 64))$q$,
    'CLB02', 'occurred_at: must be a date and time that states its offset');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008", "event_type": "recording",
        "occurred_at": "2026-11-14 09:30:00", "detail": {"n_channels": 64.6}}', repeat('8', 64))$q$,
    'CLB02', 'occurred_at: must be a date and time that states its offset.*detail.n_channels: must be a whole number \(got 64.6\)');
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008", "event_type": "behavior",
        "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1",
        "outputs": [{"storage_root_id": %1$s, "relative_path": "a\\b", "checksum": "%2$s"},
                    {"storage_root_id": %1$s, "relative_path": "a//./b", "checksum": "%3$s"}]}', repeat('8', 64))$q$,
    (SELECT id FROM re_root), repeat('a', 64), repeat('b', 64)),
    'CLB02', 'outputs\[1\].relative_path: names a file \(root and path\)');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008", "event_type": "behavior",
        "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1",
        "detail": {"trials_completed": "12.5"}}', repeat('8', 64))$q$,
    'CLB02', 'trials_completed: must be a whole number');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008", "event_type": "husbandry",
        "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1"}', repeat('8', 64))$q$,
    'CLB02', 'detail.measure: is required');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008", "event_type": "birth",
        "occurred_at": "2026-11-14T09:30:00-05:00"}', repeat('8', 64))$q$,
    'CLB02', 'event_type: must be analysis, recording, behavior or husbandry');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('[1]', repeat('8', 64))$q$, 'CLB02', 'record: must be a JSON object');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event(NULL, repeat('8', 64))$q$, 'CLB02', 'record: must be a JSON object');
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008", "event_type": "behavior",
        "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1"}', 'abc')$q$,
    'CLB02', 'digest: must be 32 to 128 hexadecimal digits');
-- JSON null is "not given".
CREATE TEMP TABLE re_null AS
SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000008",
    "event_type": "behavior", "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1",
    "session_id": null, "notes": null, "detail": {"task": "gap", "performance": "0.8750",
    "trials_completed": 120, "stage": null}, "inputs": null, "outputs": null}', repeat('8', 64)) AS r;
SELECT pg_temp.assert((SELECT r->>'outcome' FROM re_null) = 'inserted'
    AND (SELECT performance::text || '|' || trials_completed FROM lab.behavior_event
          WHERE event_id = 'ec000000-0000-0000-0000-000000000008') = '0.8750|120',
    'JSON null members are not given; a number as text keeps its digits');

-- A husbandry record needs an animal; the database's own check says so.
SELECT pg_temp.expect_state($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000009", "event_type": "husbandry",
        "occurred_at": "2026-11-14T09:30:00-05:00", "detail": {"measure": "weight", "weight_g": 21.5}}',
        repeat('9', 64))$q$, '23514', 'event_subject_required_ck');
CREATE TEMP TABLE re_husb AS
SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-000000000009",
    "event_type": "husbandry", "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE2",
    "recorded_at": "2026-11-14T10:00:00Z",
    "detail": {"measure": "weight", "weight_g": 21.50}}', repeat('9', 64)) AS r;
SELECT pg_temp.assert((SELECT r->>'outcome' FROM re_husb) = 'inserted'
    AND (SELECT weight_g::text FROM lab.husbandry_event WHERE event_id = 'ec000000-0000-0000-0000-000000000009') = '21.50'
    AND (SELECT recorded_at FROM lab.event WHERE event_id = 'ec000000-0000-0000-0000-000000000009')
        = '2026-11-14T10:00:00Z'::timestamptz,
    'a husbandry event with its weight is recorded as given');

-- The tables' own checks apply, and a failure leaves nothing behind.
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-00000000000a", "event_type": "analysis",
        "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1",
        "detail": {"status": "done"},
        "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/x.mat", "checksum": "%s"}]}', %L)$q$,
    (SELECT id FROM re_root), repeat('a', 62) || 'ff', repeat('a', 40)), '23514');
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-00000000000a", "event_type": "analysis",
        "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1",
        "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/x.mat", "checksum": "%s", "role": "no such role"}]}', %L)$q$,
    (SELECT id FROM re_root), repeat('a', 62) || 'ff', repeat('a', 40)), '23503');
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.event WHERE event_id = 'ec000000-0000-0000-0000-00000000000a')
    AND NOT EXISTS (SELECT 1 FROM lab.artifact WHERE relative_path = 'RE1/s1/x.mat'),
    'a record that fails part way leaves nothing behind');
-- An output filed under another subject than its event's is the trigger's refusal.
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-00000000000b", "event_type": "analysis",
        "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1",
        "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/y.mat", "checksum": "%s", "subject_id": "RE2"}]}', %L)$q$,
    (SELECT id FROM re_root), repeat('b', 62) || 'ff', repeat('b', 40)), 'P0001', 'artifact is filed under subject');
-- A path the database cannot store is its own error.
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-00000000000b", "event_type": "analysis",
        "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1",
        "outputs": [{"storage_root_id": %s, "relative_path": "RE1/s1/a?b.mat", "checksum": "%s"}]}', %L)$q$,
    (SELECT id FROM re_root), repeat('b', 62) || 'ff', repeat('b', 40)), '23514', 'artifact_path_ck');

-- A LIMIT 0 probe around the call writes nothing (client metadata probes).
SELECT * FROM (SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-00000000000c",
    "event_type": "behavior", "occurred_at": "2026-11-14T09:30:00-05:00", "subject_id": "RE1"}',
    repeat('c', 64)) AS r) as temp LIMIT 0;
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.event WHERE event_id = 'ec000000-0000-0000-0000-00000000000c'),
    'a LIMIT 0 probe around lab.fn_record_event writes nothing');

-- ---------------------------------------------------------------------------
-- One piece of work recorded by two senders (work_key): the second record,
-- under an id of its own, writes nothing and is told the first one's event.
-- ---------------------------------------------------------------------------
-- A record that names no work has none, and is answered as it always was.
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.event e WHERE e.attributes ? 'work_key'),
    'a record without work_key stores none');

CREATE TEMP TABLE re_work AS
SELECT lab.fn_record_event(format($r$ {
    "event_id": "ec000000-0000-0000-0000-0000000000d1", "event_type": "analysis",
    "occurred_at": "2026-11-20T10:00:00-05:00",
    "session_id": "00000000-0000-0000-0000-0000000e5e01",
    "work_key": "curation:run-0001:2026-11-20T15:00:00.000+00:00",
    "attributes": {"client": "first"},
    "detail": {"pipeline_name": "sorter-review", "finished_at": "2026-11-20T10:30:00-05:00"},
    "inputs": [{"artifact_id": "ac000000-0000-0000-0000-000000000001"}],
    "outputs": [{"storage_root_id": %1$s, "relative_path": "RE1/s1/sort/clusters.npy",
                 "checksum": "%2$s", "artifact_id": "ac000000-0000-0000-0000-0000000000d1"},
                {"storage_root_id": %1$s, "relative_path": "RE1/s1/sort/group.tsv",
                 "checksum": "%3$s", "artifact_id": "ac000000-0000-0000-0000-0000000000d2"}]} $r$,
    (SELECT id FROM re_root), repeat('d1', 32), repeat('d2', 32))::jsonb, repeat('d', 64)) AS r;
SELECT pg_temp.assert(
    (SELECT r->>'outcome' FROM re_work) = 'inserted'
    AND (SELECT e.attributes->>'work_key' FROM lab.event e
          WHERE e.event_id = 'ec000000-0000-0000-0000-0000000000d1')
        = 'curation:run-0001:2026-11-20T15:00:00.000+00:00'
    AND (SELECT e.attributes->>'client' FROM lab.event e
          WHERE e.event_id = 'ec000000-0000-0000-0000-0000000000d1') = 'first',
    'a record that names its work is inserted, with the key in attributes.work_key');

-- The second sender's record of that work: another id, another digest, other
-- words about it; one file the first named, one it did not, an input the
-- event has an edge to and one it has not, a replacement nobody recorded.
CREATE TEMP TABLE re_work_counts AS
SELECT (SELECT count(*) FROM lab.event) AS events, (SELECT count(*) FROM lab.artifact) AS artifacts,
       (SELECT count(*) FROM lab.event_input) AS edges,
       (SELECT count(*) FROM lab.artifact_disposition) AS dispositions;
CREATE FUNCTION pg_temp.second_record(p_extra jsonb DEFAULT '{}') RETURNS jsonb
LANGUAGE sql AS $f$
    SELECT format($r$ {
        "event_id": "ec000000-0000-0000-0000-0000000000d2", "event_type": "analysis",
        "occurred_at": "2026-11-20T10:05:00-05:00",
        "session_id": "00000000-0000-0000-0000-0000000e5e01",
        "work_key": "curation:run-0001:2026-11-20T15:00:00.000+00:00",
        "attributes": {"client": "second"}, "notes": "seen at the next look",
        "detail": {"pipeline_name": "another name for it"},
        "inputs": [{"artifact_id": "ac000000-0000-0000-0000-000000000001"},
                   {"artifact_id": "ac000000-0000-0000-0000-0000000000a9"}],
        "outputs": [{"storage_root_id": %1$s, "relative_path": "RE1\\s1\\sort\\clusters.npy",
                     "checksum": "%2$s", "artifact_id": "ac000000-0000-0000-0000-0000000000e1",
                     "replaces": "ac000000-0000-0000-0000-000000000001"},
                    {"storage_root_id": %1$s, "relative_path": "RE1/s1/sort/info.tsv",
                     "checksum": "%3$s", "artifact_id": "ac000000-0000-0000-0000-0000000000e2"}]} $r$,
        (SELECT id FROM re_root), upper(repeat('d1', 32)), repeat('d3', 32))::jsonb || p_extra;
$f$;
CREATE TEMP TABLE re_same AS
SELECT lab.fn_record_event(pg_temp.second_record(), repeat('e', 64)) AS r;
SELECT pg_temp.assert(
    (SELECT r FROM re_same) = '{
        "event_id": "ec000000-0000-0000-0000-0000000000d1", "outcome": "same_work",
        "outputs": [{"artifact_id": "ac000000-0000-0000-0000-0000000000d1", "unchanged": true},
                    {"artifact_id": null, "unchanged": false}],
        "skipped_inputs": ["ac000000-0000-0000-0000-0000000000a9"],
        "skipped_replaces": ["ac000000-0000-0000-0000-000000000001"]}'::jsonb,
    'a second record of one work is told same_work, the first one''s event and what it lacks: '
    || (SELECT r::text FROM re_same));
SELECT pg_temp.assert(
    (SELECT (c.events, c.artifacts, c.edges, c.dispositions) FROM re_work_counts c)
    = ((SELECT count(*) FROM lab.event), (SELECT count(*) FROM lab.artifact),
       (SELECT count(*) FROM lab.event_input), (SELECT count(*) FROM lab.artifact_disposition))
    AND NOT EXISTS (SELECT 1 FROM lab.event WHERE event_id = 'ec000000-0000-0000-0000-0000000000d2')
    AND (SELECT e.attributes->>'client' || '|' || coalesce(e.notes, '')
           FROM lab.event e WHERE e.event_id = 'ec000000-0000-0000-0000-0000000000d1') = 'first|'
    AND (SELECT d.pipeline_name FROM lab.analysis_event d
          WHERE d.event_id = 'ec000000-0000-0000-0000-0000000000d1') = 'sorter-review',
    'a second record of one work writes nothing, and the first stands as it was sent');
-- Sent again it is told the same; a record that names no session or subject too.
SELECT pg_temp.assert(
    lab.fn_record_event(pg_temp.second_record(), repeat('e', 64)) = (SELECT r FROM re_same)
    AND lab.fn_record_event(pg_temp.second_record() - 'session_id', repeat('e', 64))
        = (SELECT r FROM re_same),
    'same_work is the answer every time the second record is sent');
-- The first record sent again is still its own event.
SELECT pg_temp.assert(lab.fn_record_event(format($r$ {
    "event_id": "ec000000-0000-0000-0000-0000000000d1", "event_type": "analysis",
    "occurred_at": "2026-11-20T10:00:00-05:00",
    "work_key": "curation:run-0001:2026-11-20T15:00:00.000+00:00"} $r$)::jsonb, repeat('d', 64))
    ->> 'outcome' = 'existing', 'the first record of a work, sent again, is existing');
-- The key is per event type: the same text under another type is other work.
SELECT pg_temp.assert(lab.fn_record_event('{
    "event_id": "ec000000-0000-0000-0000-0000000000d3", "event_type": "behavior",
    "occurred_at": "2026-11-20T10:00:00-05:00", "subject_id": "RE1",
    "work_key": "curation:run-0001:2026-11-20T15:00:00.000+00:00"}', repeat('f', 64))
    ->> 'outcome' = 'inserted', 'a work key names work of one event type');

-- CLB14: the record names another subject, or another session.
INSERT INTO lab.session (session_id, subject_id, label, storage_root_id, relative_path)
VALUES ('00000000-0000-0000-0000-0000000e5e02', 'RE1', 's2', (SELECT id FROM re_root), 'RE1/s2');
SELECT pg_temp.assert(pg_temp.expect_detail(format($q$
    SELECT lab.fn_record_event(%L, %L)$q$,
    pg_temp.second_record('{"session_id": "00000000-0000-0000-0000-0000000e5e02"}'), repeat('e', 64)),
    'CLB14', '^the work is recorded already as event ec000000-0000-0000-0000-0000000000d1, and this '
             'record cannot join it: that event is of session 00000000-0000-0000-0000-0000000e5e01, '
             'this record of session 00000000-0000-0000-0000-0000000e5e02$')
    = '[{"field": "work_key", "problem": "that event is of session '
      '00000000-0000-0000-0000-0000000e5e01, this record of session '
      '00000000-0000-0000-0000-0000000e5e02", "event_id": "ec000000-0000-0000-0000-0000000000d1"}]',
    'a second record of a work that names another session is refused, CLB14, with the reason');
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event(%L, %L)$q$,
    (pg_temp.second_record() - 'session_id') || '{"subject_id": "RE2"}', repeat('e', 64)),
    'CLB14', 'cannot join it: that event is of subject RE1, this record of subject RE2$');

-- A correction of the event is still that work: the answer names the version in force.
SELECT lab.fn_supersede_event('ec000000-0000-0000-0000-0000000000d1', '{"notes": "checked"}');
SELECT pg_temp.assert(
    lab.fn_event_current('ec000000-0000-0000-0000-0000000000d1') <> 'ec000000-0000-0000-0000-0000000000d1'
    AND lab.fn_record_event(pg_temp.second_record(), repeat('e', 64))
        = jsonb_set((SELECT r FROM re_same), '{event_id}',
                    to_jsonb(lab.fn_event_current('ec000000-0000-0000-0000-0000000000d1')))
          -- the correction took the first version's files over as rows of its own
          || jsonb_build_object('outputs', jsonb_build_array(
                 jsonb_build_object('artifact_id',
                     (SELECT a.artifact_id FROM lab.artifact_active a
                       WHERE a.relative_path = 'RE1/s1/sort/clusters.npy'), 'unchanged', true),
                 '{"artifact_id": null, "unchanged": false}'::jsonb)),
    'a second record of a work whose event was corrected is told the version in force');
-- A plain INSERT cannot make a second event of the work, nor a key of another shape.
SELECT pg_temp.expect_state($q$
    INSERT INTO lab.event (event_type, subject_id, occurred_at, attributes)
    VALUES ('analysis', 'RE1', '2026-11-20 10:00-05',
            '{"work_key": "curation:run-0001:2026-11-20T15:00:00.000+00:00"}')$q$,
    '23505', 'uq_event_work_key_original');
SELECT pg_temp.expect_state($q$
    INSERT INTO lab.event (event_type, subject_id, occurred_at, attributes)
    VALUES ('analysis', 'RE1', '2026-11-20 10:00-05', '{"work_key": "two words"}')$q$,
    '23514', 'event_work_key_ck');
SELECT pg_temp.expect_state($q$
    INSERT INTO lab.event (event_type, subject_id, occurred_at, attributes)
    VALUES ('analysis', 'RE1', '2026-11-20 10:00-05', '{"work_key": 7}')$q$,
    '23514', 'event_work_key_ck');

-- CLB14: the event was retracted. The work is not entered again behind it.
SELECT lab.fn_retract('event', lab.fn_event_current('ec000000-0000-0000-0000-0000000000d1'),
                      'entered in error');
SELECT pg_temp.expect_state(format($q$
    SELECT lab.fn_record_event(%L, %L)$q$, pg_temp.second_record(), repeat('e', 64)),
    'CLB14', '^the work is recorded already as event [0-9a-f-]{36}, and this record cannot join '
             'it: that event was retracted$');
SELECT pg_temp.assert(
    (SELECT c.events + 2 FROM re_work_counts c) = (SELECT count(*) FROM lab.event)
    AND NOT EXISTS (SELECT 1 FROM lab.event WHERE event_id = 'ec000000-0000-0000-0000-0000000000d2'),
    'a refused second record of a work writes nothing');

-- CLB02: a key of another shape, or given among the attributes.
SELECT pg_temp.assert(pg_temp.expect_detail(format($q$
    SELECT lab.fn_record_event('{"event_id": "ec000000-0000-0000-0000-0000000000d4",
        "event_type": "analysis", "occurred_at": "2026-11-20T10:00:00-05:00", "subject_id": "RE1",
        "work_key": %s, "attributes": {"work_key": "x"}}', %L)$q$, k.given, repeat('1', 64)),
    'CLB02', '^the record cannot be stored: .*work_key')::jsonb
    @> format('[{"field": "attributes", "problem": "work_key is a member of the record itself, '
              'not of attributes"}, {"field": "work_key", "problem": "%s"}]', k.problem)::jsonb,
    'a work key that is ' || left(k.given, 20) || ' is refused, CLB02, with both problems')
FROM (VALUES ('"two words"', 'must be 1 to 200 printable ASCII characters without a space'),
             ('""', 'must be 1 to 200 printable ASCII characters without a space'),
             ('"caf\u00e9"', 'must be 1 to 200 printable ASCII characters without a space'),
             ('"' || repeat('k', 201) || '"',
              'must be 1 to 200 printable ASCII characters without a space'),
             ('7', 'must be text')) k(given, problem);
SELECT pg_temp.assert(lab.fn_record_event(format('{"event_id": "ec000000-0000-0000-0000-0000000000d4",
    "event_type": "analysis", "occurred_at": "2026-11-20T10:00:00-05:00", "subject_id": "RE1",
    "work_key": "%s"}', repeat('k', 200))::jsonb, repeat('1', 64)) ->> 'outcome' = 'inserted',
    'a work key of 200 characters is taken');
-- One definition raises the refusal, and nothing else begins like it.
SELECT pg_temp.assert(
    (SELECT string_agg(proname, ',') FROM pg_proc WHERE pronamespace = 'lab'::regnamespace
        AND (prosrc LIKE '%CLB14%' OR prosrc LIKE '%the work is recorded already as event%'))
    = 'fn_record_event', 'only lab.fn_record_event raises CLB14');

-- Its helpers pin the search path, and the write function is not SECURITY DEFINER.
SELECT pg_temp.assert(
    (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
      WHERE n.nspname = 'lab'
        AND p.proname IN ('fn_record_event', 'fn_record_members', 'fn_record_value_check',
                          'fn_record_file_state')
        AND NOT p.prosecdef
        AND p.proconfig @> ARRAY['search_path=pg_catalog, pg_temp']) = 4,
    'the record-event functions pin search_path and run with the caller''s privileges');

-- ---------------------------------------------------------------------------
-- Corrections, moves and copies, each written whole (lab.fn_supersede_event,
-- fn_supersede_artifact, fn_record_artifact_move, fn_record_artifact_copy)
-- ---------------------------------------------------------------------------
INSERT INTO lab.subject (subject_id, project_id)
VALUES ('SC1', '00000000-0000-0000-0000-0000000000b1'), ('SC2', '00000000-0000-0000-0000-0000000000b1');
INSERT INTO lab.session (session_id, subject_id, label, storage_root_id, relative_path)
SELECT ('00000000-0000-0000-0000-0000005e550' || n)::uuid, 'SC' || n, 's1', (SELECT id FROM re_root),
       'SC' || n || '/s1' FROM generate_series(1, 2) n;
INSERT INTO lab.event (event_id, event_type, session_id, occurred_at, notes, attributes)
VALUES ('5c000000-0000-0000-0000-000000000001', 'recording', '00000000-0000-0000-0000-0000005e5501',
        '2026-11-14 09:30:00.123456-05', 'first', '{"client_digest": "kept", "gain": 0.19500}'),
       ('5c000000-0000-0000-0000-000000000002', 'analysis', NULL, '2026-11-14 10:00-05', NULL, '{}');
INSERT INTO lab.recording_event (event_id, sample_rate_hz, n_channels, duration_s, hardware_config)
VALUES ('5c000000-0000-0000-0000-000000000001', 24414.06250, 64, 12345678901234567890, '{"g": 1.50}');
INSERT INTO lab.analysis_event (event_id, started_at, parameters)
VALUES ('5c000000-0000-0000-0000-000000000002', '2026-11-14 10:00:00.000007-05', '{"th": 4.5000000000000001}');
-- a1, a2 of the recording (a1 without a session), a3 of the analysis, which consumed a1
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum,
                          size_bytes, role, session_id, attributes)
SELECT ('5ca00000-0000-0000-0000-00000000000' || n)::uuid,
       ('5c000000-0000-0000-0000-00000000000' || CASE n WHEN 3 THEN 2 ELSE 1 END)::uuid,
       (SELECT id FROM re_root), 'SC1/s1/f' || n, repeat(n || 'c', 32), 4096, 'raw',
       CASE n WHEN 2 THEN '00000000-0000-0000-0000-0000005e5501'::uuid END, '{"a": 1.50}'
FROM generate_series(1, 3) n;
INSERT INTO lab.event_input (event_id, artifact_id, role)
VALUES ('5c000000-0000-0000-0000-000000000002', '5ca00000-0000-0000-0000-000000000001', 'raw');
SELECT lab.fn_register_tag('topic:sc_old'), lab.fn_register_tag('topic:sc_new');
SELECT lab.fn_tag(k, i, t) FROM (VALUES
    ('event', '5c000000-0000-0000-0000-000000000001', 'topic:sc_old'),
    ('event', '5c000000-0000-0000-0000-000000000001', 'qc:pass'),
    ('artifact', '5ca00000-0000-0000-0000-000000000001', 'topic:sc_old'),
    ('artifact', '5ca00000-0000-0000-0000-000000000001', 'stage:raw'),
    ('artifact', '5ca00000-0000-0000-0000-000000000001', 'topic:sc_new')) v(k, i, t);
SELECT lab.fn_set_variable('event', '5c000000-0000-0000-0000-000000000001', 'sc depth', 12.50, p_units => 'um'),
       lab.fn_set_variable('artifact', '5ca00000-0000-0000-0000-000000000001', 'sc depth', 13.50);
UPDATE lab.tag SET retired_at = now() WHERE tag = 'topic:sc_old';

-- Changes over the old row: a number keeps every digit, a null clears, what
-- is not named is the old row's as stored.
CREATE TEMP TABLE sc AS
SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000001',
    '{"notes": "fixed", "event_id": "5C000000-0000-0000-0000-000000000011"}',
    '{"n_channels": 32.0, "hardware_config": null, "sample_rate_hz": 0.10000000000000000001}',
    p_by => '00000000-0000-0000-0000-0000000000a1') AS r;
SELECT pg_temp.assert(
    (SELECT r->>'event_id' || '|' || (r->>'inputs_carried') || '|' || (r->>'tags_carried') || '|'
            || (r->>'retired_tags') || '|' || jsonb_array_length(r->'artifacts') FROM sc)
    = '5c000000-0000-0000-0000-000000000011|0|["qc:pass"]|["topic:sc_old"]|2'
    AND (SELECT (r->'artifacts'->0) - 'artifact_id' FROM sc)
    = '{"old_artifact_id": "5ca00000-0000-0000-0000-000000000001",
        "tags_carried": ["stage:raw", "topic:sc_new"], "retired_tags": ["topic:sc_old"]}',
    'a correction answers its id, its files and which tags were carried: ' || (SELECT r::text FROM sc));
SELECT pg_temp.assert(
    (SELECT concat_ws('|', e.supersedes, e.subject_id, e.occurred_at = o.occurred_at, e.notes, e.attributes,
                      e.recorded_by, e.recorded_login = session_user, e.recorded_at = now(),
                      d.sample_rate_hz, d.n_channels, d.duration_s, d.modality, d.hardware_config IS NULL)
       FROM lab.event e JOIN lab.recording_event d USING (event_id) JOIN lab.event o ON o.event_id = e.supersedes
      WHERE e.event_id = '5c000000-0000-0000-0000-000000000011')
    = '5c000000-0000-0000-0000-000000000001|SC1|t|fixed|{"gain": 0.19500, "client_digest": "kept"}'
      '|00000000-0000-0000-0000-0000000000a1|t|t|0.10000000000000000001|32|12345678901234567890|ephys|t',
    'a correction stores the changes and carries the rest exactly');
SELECT pg_temp.assert(
    (SELECT string_agg(concat_ws('|', a.supersedes, a.size_bytes, a.role, a.attributes, a.session_id,
                                 a.created_by, a.created_login = session_user), E'\n' ORDER BY a.relative_path)
       FROM lab.artifact_active a WHERE a.produced_by_event_id = '5c000000-0000-0000-0000-000000000011')
    = '5ca00000-0000-0000-0000-000000000001|4096|raw|{"a": 1.50}|00000000-0000-0000-0000-0000005e5501'
      '|00000000-0000-0000-0000-0000000000a1|t' || E'\n' ||
      '5ca00000-0000-0000-0000-000000000002|4096|raw|{"a": 1.50}|00000000-0000-0000-0000-0000005e5501'
      '|00000000-0000-0000-0000-0000000000a1|t'
    AND (SELECT string_agg(v.value, ' ' ORDER BY v.value) FROM lab.variable_current v
          WHERE v.event_id = '5c000000-0000-0000-0000-000000000011'
             OR v.artifact_id IN (SELECT (f->>'artifact_id')::uuid FROM sc, jsonb_array_elements(r->'artifacts') f))
        = '12.50 13.50'
    AND (SELECT count(DISTINCT t.note) FROM lab.tag_current t WHERE t.note = 'carried forward from '
          || '5c000000-0000-0000-0000-000000000001' AND t.applied_by = '00000000-0000-0000-0000-0000000000a1') = 1,
    'the files follow the corrected event, with their variables once');

-- A correction that moves the event moves its files, and the analysis that
-- consumed one keeps its edge; the edges of a corrected event are copied, or not.
CREATE TEMP TABLE sc1 AS
SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000011',
    '{"subject_id": "SC2", "session_id": "00000000-0000-0000-0000-0000005e5502"}') AS r;
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.artifact a, sc1
      WHERE a.produced_by_event_id = (r->>'event_id')::uuid AND a.subject_id = 'SC2' AND a.session_id = '00000000-0000-0000-0000-0000005e5502') = 2,
    'the files of a moved event are filed under its new subject and session');
CREATE TEMP TABLE sc2 AS
SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000002', NULL, '{"parameters": "{\"x\": 2.0}"}') AS r;
SELECT pg_temp.assert(
    (SELECT r->>'inputs_carried' FROM sc2) = '1'
    AND (SELECT i.artifact_id || i.role FROM lab.event_input i, sc2 WHERE i.event_id = (r->>'event_id')::uuid)
        = '5ca00000-0000-0000-0000-000000000001raw'
    AND (SELECT d.parameters::text || d.started_at FROM lab.analysis_event d, sc2 WHERE d.event_id = (r->>'event_id')::uuid)
        = '{"x": 2.0}' || '2026-11-14 10:00:00.000007-05'::timestamptz,
    'the input edges are copied; the JSON text of an object is that object');
-- The whole new record: a column not given, or null, has its default.
CREATE TEMP TABLE sc3 AS
SELECT lab.fn_supersede_event((SELECT (r->>'event_id')::uuid FROM sc2),
    '{"event_type": "analysis", "occurred_at": "2026-11-14T12:00:00-05:00", "subject_id": "SC1"}',
    '{"status": "failed", "parameters": null}', false, false) AS r;
SELECT pg_temp.assert(
    (SELECT concat_ws('|', r->>'inputs_carried', e.attributes, e.notes IS NULL, d.parameters, d.status,
                      d.started_at IS NULL, jsonb_array_length(r->'artifacts'))
       FROM sc3, lab.event e JOIN lab.analysis_event d USING (event_id) WHERE e.event_id = (r->>'event_id')::uuid)
    = '0|{}|t|{}|failed|t|1',
    'a correction given whole takes nothing from the old row but its files');

-- What is refused, before anything is written: all of it at once.
SELECT pg_temp.assert(
    pg_temp.expect_detail($q$SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000002',
        '{"supersedes": null, "recorded_login": "x", "note": "x", "occurred_at": "2026-11-14 09:30",
          "attributes": [1]}',
        '{"event_id": "5c000000-0000-0000-0000-000000000099", "started_at": "0026-11-14T09:30:00-05:00",
          "pipeline_id": "x", "parameters": "{"}')$q$, 'CLB02', '^the record cannot be stored: ')::jsonb
    = '[{"field": "event.attributes", "problem": "must be a JSON object"},
        {"field": "event.note", "problem": "is not a column of lab.event"},
        {"field": "event.occurred_at", "problem": "must be a date and time that states its offset from UTC, e.g. 2026-11-14T09:30:00-05:00"},
        {"field": "event.recorded_login", "problem": "is set by the database, not given"},
        {"field": "event.supersedes", "problem": "is set by the database, not given"},
        {"field": "detail.event_id", "problem": "is set by the database, not given"},
        {"field": "detail.parameters", "problem": "must be a JSON object"},
        {"field": "detail.pipeline_id", "problem": "must be a uuid"},
        {"field": "detail.started_at", "problem": "must lie from 1990-01-01 up to 2200-01-01 UTC (got 0026-11-14T09:30:00-05:00)"}]'::jsonb,
    'every problem of a correction is reported, by name');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000011', '{}',
    '{"n_channels": 64.5}')$q$, 'CLB02', '^the record cannot be stored: detail.n_channels: must be a whole number \(got 64.5\)$');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000011', '[]', '1')$q$,
    'CLB02', '^the record cannot be stored: event: must be a JSON object; detail: must be a JSON object$');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000011', '{}', '{}', false)$q$,
    'CLB02', '^the record cannot be stored: event.event_type: must name one of the event types');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-0000000000ff')$q$,
    'CLB05', '^no event with id 5c000000-0000-0000-0000-0000000000ff$');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event(NULL)$q$, 'CLB05', '^no event with id NULL$');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000001')$q$,
    '23505', 'uq_event_supersedes');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event((SELECT (r->>'event_id')::uuid FROM sc3),
    '{"event_type": "birth"}')$q$, 'P0001', 'must preserve the event type');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event((SELECT (r->>'event_id')::uuid FROM sc3),
    '{"attributes": null}')$q$, '23502', 'attributes');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event((SELECT (r->>'event_id')::uuid FROM sc3), '{}',
    '{"status": "done"}')$q$, '23514', 'analysis_event_status_check');
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('5c000000-0000-0000-0000-000000000004', 'behavior', 'SC1', now());
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000004')$q$,
    'CLB09', '^no detail row for event 5c000000-0000-0000-0000-000000000004 ');
SELECT pg_temp.assert((SELECT count(*) FROM lab.event WHERE supersedes = '5c000000-0000-0000-0000-000000000004') = 0
    AND (SELECT count(*) FROM lab.event_active e, sc3 WHERE e.event_id = (r->>'event_id')::uuid) = 1,
    'a refused correction leaves nothing');

-- Every type of event has its branch: an exact correction differs in what is new only.
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at)
VALUES ('5c000000-0000-0000-0000-000000000005', 'surgery', 'SC1', now()),
       ('5c000000-0000-0000-0000-000000000006', 'histology', 'SC1', now());
INSERT INTO lab.surgery_event (event_id, hemisphere, stereotax_ap_mm)
VALUES ('5c000000-0000-0000-0000-000000000005', 'L', -2.70);
INSERT INTO lab.histology_event (event_id, stain) VALUES ('5c000000-0000-0000-0000-000000000006', 'Nissl');
DO $$
DECLARE v_type text; v_id uuid; v_new uuid; v_same boolean; v_n integer := 0;
BEGIN
    FOR v_type, v_id IN
        SELECT DISTINCT ON (e.event_type) e.event_type, e.event_id FROM lab.event_active e
        WHERE e.event_id <> '5c000000-0000-0000-0000-000000000004' AND NOT EXISTS (
            SELECT 1 FROM lab.fn_check_integrity() c WHERE c.check_name = 'event_missing_detail'
                                                       AND c.subject = e.event_id::text)
        ORDER BY e.event_type, e.event_id
    LOOP
        v_new := (lab.fn_supersede_event(v_id)->>'event_id')::uuid;
        EXECUTE format('SELECT to_jsonb(o) - ''event_id'' = to_jsonb(n) - ''event_id'' FROM lab.%I o, lab.%I n '
                       'WHERE o.event_id = $1 AND n.event_id = $2', v_type || '_event', v_type || '_event')
            INTO v_same USING v_id, v_new;
        PERFORM pg_temp.assert(v_same, 'an exact correction of a ' || v_type || ' event carries its detail');
        v_n := v_n + 1;
    END LOOP;
    PERFORM pg_temp.assert(v_n = (SELECT count(*) FROM lab.event_type),
        format('an exact correction was made of %s of the event types only', v_n));
END;
$$;

-- Retracted, an event of every type but a form entry is restored by its
-- correction; an entry is not.
SAVEPOINT restored;
DO $$
DECLARE v_type text; v_id uuid; v_new uuid; v_n integer := 0;
BEGIN
    FOR v_type, v_id IN
        SELECT DISTINCT ON (e.event_type) e.event_type, e.event_id FROM lab.event_active e
        WHERE NOT EXISTS (
            SELECT 1 FROM lab.fn_check_integrity() c WHERE c.check_name = 'event_missing_detail'
                                                       AND c.subject = e.event_id::text)
        ORDER BY e.event_type, e.event_id
    LOOP
        PERFORM lab.fn_retract('event', v_id, 'test');
        IF v_type = 'observation' THEN
            PERFORM pg_temp.expect_state(format('SELECT lab.fn_supersede_event(%L)', v_id), 'CLB10',
                                         '^entry ' || v_id || ' has been withdrawn, so it cannot be corrected$');
            PERFORM pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.event WHERE supersedes = v_id),
                                   'a refused correction of a withdrawn entry wrote a row');
        ELSE
            v_new := (lab.fn_supersede_event(v_id)->>'event_id')::uuid;
            PERFORM pg_temp.assert(EXISTS (SELECT 1 FROM lab.event_active WHERE event_id = v_new),
                                   'the correction of a retracted ' || v_type || ' event restores it');
        END IF;
        v_n := v_n + 1;
    END LOOP;
    PERFORM pg_temp.assert(v_n = (SELECT count(*) FROM lab.event_type),
        format('only %s of the event types were retracted and corrected', v_n));
END;
$$;
ROLLBACK TO SAVEPOINT restored;

-- lab.fn_record_columns knows the type of every column a correction may set,
-- and the function every NOT NULL column with a default (else a correction
-- given whole would store NULL for one, and fail).
SELECT pg_temp.assert(NOT EXISTS (
    SELECT 1 FROM pg_attribute a
    WHERE a.attrelid IN (SELECT ('lab.' || code || '_event')::regclass FROM lab.event_type
                         UNION ALL SELECT 'lab.event'::regclass UNION ALL SELECT 'lab.artifact'::regclass)
      AND a.attnum > 0 AND NOT a.attisdropped
      AND (format_type(a.atttypid, NULL) NOT IN ('text', 'uuid', 'boolean', 'jsonb', 'numeric', 'smallint',
                                                 'integer', 'bigint', 'timestamp with time zone')
           OR (a.attnotnull AND a.atthasdef AND a.attrelid::regclass::text || '.' || a.attname NOT IN (
                   'lab.event.event_id', 'lab.event.recorded_at', 'lab.event.attributes',
                   'lab.artifact.artifact_id', 'lab.artifact.created_at', 'lab.artifact.attributes',
                   'lab.artifact.checksum_algo', 'lab.recording_event.modality',
                   'lab.analysis_event.parameters')
               AND a.attname <> 'event_type'))),
    'a column of an event, a detail table or lab.artifact is unknown to lab.fn_supersede_event');

-- A new file names an event in force as its producer: one that a correction
-- replaced is refused, but for another place of a file that event still has.
SELECT pg_temp.expect_state(format($q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id,
    relative_path, checksum) VALUES ('5c000000-0000-0000-0000-000000000001', %s, 'SC1/s1/late', '%s')$q$,
    (SELECT id FROM re_root), repeat('1c', 32)), '23514',
    '^event 5c000000-0000-0000-0000-000000000001 was corrected by 5c000000-0000-0000-0000-000000000011: ');
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
VALUES ('5ca00000-0000-0000-0000-000000000005', '5c000000-0000-0000-0000-000000000004',
        (SELECT id FROM re_root), 'SC1/s1/f5', repeat('5c', 32));
SELECT lab.fn_retract('artifact', '5ca00000-0000-0000-0000-000000000005', 'by mistake');
INSERT INTO lab.behavior_event (event_id, task) VALUES ('5c000000-0000-0000-0000-000000000004', 'gap');
SELECT lab.fn_supersede_event('5c000000-0000-0000-0000-000000000004');
CREATE TEMP TABLE sc5 AS SELECT lab.fn_supersede_artifact('5ca00000-0000-0000-0000-000000000005') AS r;
SELECT lab.fn_record_artifact_copy(jsonb_build_object('source_artifact_id', r->'artifact_id',
    'storage_root_id', (SELECT id FROM re_root), 'relative_path', 'SC1/copy/f5')) FROM sc5;
SELECT pg_temp.assert(
    (SELECT string_agg(a.relative_path, ' ' ORDER BY a.relative_path) FROM lab.artifact_active a
      WHERE a.produced_by_event_id = '5c000000-0000-0000-0000-000000000004') = 'SC1/copy/f5 SC1/s1/f5',
    'a file restored after its event was corrected is copied under the producer its row names');

-- An artifact corrected: as stored but for the changes, or given whole.
CREATE TEMP TABLE sc6 AS
SELECT lab.fn_supersede_artifact(lab.fn_artifact_current('5ca00000-0000-0000-0000-000000000003'), '{"role": null, "size_bytes": 7,
    "relative_path": "SC1\\new//f3"}', p_by => '00000000-0000-0000-0000-0000000000a1') AS r;
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_artifact('5ca00000-0000-0000-0000-000000000003')$q$,
    '23505', 'already registers this file|uq_artifact_supersedes');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_artifact('5ca00000-0000-0000-0000-0000000000ff')$q$,
    'CLB06', '^no artifact with id 5ca00000-0000-0000-0000-0000000000ff$');
SELECT pg_temp.expect_state($q$SELECT lab.fn_supersede_artifact('5ca00000-0000-0000-0000-000000000003',
    '{"rol": "raw", "size_bytes": 10.5, "created_login": "x"}')$q$, 'CLB02',
    '^the record cannot be stored: artifact.created_login: .*; artifact.rol: .*; artifact.size_bytes: ');
SELECT pg_temp.assert(
    (SELECT concat_ws('|', a.role IS NULL, a.size_bytes, a.relative_path, a.attributes, a.created_by)
       FROM lab.artifact_active a, sc6 WHERE a.artifact_id = (r->>'artifact_id')::uuid)
    = 't|7|SC1/new/f3|{"a": 1.50}|00000000-0000-0000-0000-0000000000a1',
    'an artifact is corrected as stored but for the changes');
CREATE TEMP TABLE sc7 AS
SELECT lab.fn_supersede_artifact((sc6.r->>'artifact_id')::uuid, jsonb_build_object(
    'produced_by_event_id', sc3.r->'event_id', 'storage_root_id', (SELECT id FROM re_root),
    'relative_path', 'SC1/f3b', 'checksum', repeat('3C', 32)), false) AS r FROM sc3, sc6;
SELECT pg_temp.assert(
    (SELECT concat_ws('|', a.role IS NULL, a.attributes, a.checksum_algo, a.supersedes = (sc6.r->>'artifact_id')::uuid)
       FROM sc6, sc7, lab.artifact a WHERE a.artifact_id = (sc7.r->>'artifact_id')::uuid) = 't|{}|sha256|t',
    'an artifact is corrected by a whole new row');

-- A move and a copy: the row at the new place, the check, the record, and
-- what is carried onto a row that has tags and values of its own.
CREATE TEMP TABLE sc_file AS
SELECT a.artifact_id AS id, a.checksum, a.produced_by_event_id AS producer
FROM lab.artifact_active a WHERE a.relative_path = 'SC1/s1/f1' AND a.produced_by_event_id
     = lab.fn_event_current('5c000000-0000-0000-0000-000000000001');
CREATE FUNCTION pg_temp.sc_place(p_what text, p_id uuid, p_path text, p_more jsonb DEFAULT '{}') RETURNS jsonb
LANGUAGE plpgsql AS $$
DECLARE v jsonb := jsonb_build_object('storage_root_id', (SELECT id FROM re_root), 'relative_path', p_path,
                                      'recorded_by', '00000000-0000-0000-0000-0000000000a1') || p_more;
BEGIN
    IF p_what = 'move' THEN
        RETURN lab.fn_record_artifact_move(
            '{"occurred_at": "2026-11-15T09:00:00-05:00"}' || v || jsonb_build_object('artifact_id', p_id));
    END IF;
    RETURN lab.fn_record_artifact_copy(v || jsonb_build_object('source_artifact_id', p_id));
END;
$$;
CREATE TEMP TABLE sc_copy AS
SELECT pg_temp.sc_place('copy', id, 'SC1\backup\\f1', jsonb_build_object('observed_checksum', upper(checksum),
    'verified_at', '2026-11-15T09:00:00.000009-05:00', 'note', 'backup')) AS r FROM sc_file;
SELECT pg_temp.assert(
    (SELECT r - 'copy_artifact_id' - 'copy_id' - 'verification_id' FROM sc_copy)
    = '{"registered": true, "tags_carried": ["stage:raw", "topic:sc_new"], "variables_carried": 1,
        "not_carried": []}'
    AND (SELECT concat_ws('|', a.relative_path, a.size_bytes, a.attributes, a.supersedes IS NULL,
                          a.produced_by_event_id = f.producer, a.subject_id, a.created_by, c.note,
                          c.source_artifact_id = f.id, v.status, v.verified_at = '2026-11-15 09:00:00.000009-05')
           FROM sc_copy, sc_file f, lab.artifact a, lab.artifact_copy c, lab.artifact_verification v
          WHERE a.artifact_id = (r->>'copy_artifact_id')::uuid AND c.copy_id = (r->>'copy_id')::bigint
            AND c.artifact_id = a.artifact_id AND v.verification_id = (r->>'verification_id')::bigint)
    = 'SC1/backup/f1|4096|{"a": 1.50}|t|t|SC2|00000000-0000-0000-0000-0000000000a1|backup|t|ok|t',
    'a copy is recorded whole: its row, its check, the record, the tags and variables');
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum)
SELECT '5ca00000-0000-0000-0000-000000000006', producer, (SELECT id FROM re_root), 'SC1/there/f1', checksum
FROM sc_file;
SELECT lab.fn_tag('artifact', '5ca00000-0000-0000-0000-000000000006', 'stage:sorted'),
       lab.fn_set_variable('artifact', '5ca00000-0000-0000-0000-000000000006', 'sc depth', 1);
UPDATE lab.tag SET retired_at = now() WHERE tag = 'topic:sc_new';
CREATE TEMP TABLE sc_move AS SELECT pg_temp.sc_place('move', id, 'SC1/there/./f1') AS r FROM sc_file;
SELECT pg_temp.assert(
    (SELECT r - 'disposition_id' FROM sc_move)
    = '{"successor_artifact_id": "5ca00000-0000-0000-0000-000000000006", "registered": false,
        "verification_id": null, "tags_carried": [], "variables_carried": 0, "not_carried": [
        "tag stage:raw: the row at the new place has stage:sorted in that single-valued namespace",
        "tag topic:sc_new: it is retired, and a retired tag cannot be assigned",
        "variable sc depth: the row at the new place has 1 (kept), not 13.50"]}'
    AND (SELECT d.disposition || (d.successor_artifact_id = '5ca00000-0000-0000-0000-000000000006') || d.occurred_at
           FROM sc_move, lab.artifact_disposition d WHERE d.disposition_id = (r->>'disposition_id')::bigint)
        = 'movedtrue' || '2026-11-15 09:00-05'::timestamptz,
    'a move onto a row that is there overwrites nothing of it and says what was not carried: '
    || (SELECT r::text FROM sc_move));

-- What they refuse, by SQLSTATE and beginning.
SELECT pg_temp.expect_state(format($q$SELECT pg_temp.sc_place('move', %L, 'x')$q$, id), 'P0001', 'already recorded as moved')
FROM sc_file;
SELECT pg_temp.expect_state(format($q$SELECT pg_temp.sc_place(%L, '5ca00000-0000-0000-0000-000000000006',
    'SC1\there//f1')$q$, w), 'CLB02',
    '^the record cannot be stored: relative_path: SC1\\there//f1 is the p(ath|lace of) artifact')
FROM unnest(ARRAY['move', 'copy']) w;
SELECT pg_temp.expect_state(format($q$SELECT pg_temp.sc_place(%L, '5ca00000-0000-0000-0000-000000000006', %L)$q$,
    w, 'SC1/s1/f1'), 'CLB08', '^the file is recorded as gone: artifact ')
FROM unnest(ARRAY['move', 'copy']) w;
SELECT pg_temp.expect_state(format($q$SELECT pg_temp.sc_place(%L, '5ca00000-0000-0000-0000-000000000006', 'x',
    '{"observed_checksum": "ab", "verified_at": "2026-11-15T09:00:00Z"}')$q$, w), 'CLB07',
    '^the file at x has checksum ab, not the ')
FROM unnest(ARRAY['move', 'copy']) w;
SELECT pg_temp.expect_state(format($q$SELECT pg_temp.sc_place(%L, '5ca00000-0000-0000-0000-000000000001', 'x')$q$, w),
    'CLB06', '^no active artifact with id 5ca00000-0000-0000-0000-000000000001: a ' || w)
FROM unnest(ARRAY['move', 'copy']) w;
SELECT pg_temp.assert(
    pg_temp.expect_detail($q$SELECT lab.fn_record_artifact_move('{"storage_root_id": 1.5, "relative_path": "x",
        "occurred_at": "2026-11-15 09:00", "observed_checksum": "ab", "source": "x"}')$q$,
        'CLB02', '^the record cannot be stored: ')::jsonb
    @> '[{"field": "source", "problem": "is not a member that is accepted here"},
         {"field": "artifact_id", "problem": "is required"},
         {"field": "storage_root_id", "problem": "must be a whole number (got 1.5)"},
         {"field": "occurred_at"}, {"field": "verified_at"}]'::jsonb,
    'every problem of a move is reported, by name');
SELECT pg_temp.expect_state($q$SELECT lab.fn_record_artifact_copy('{"occurred_at": "2026-11-15T09:00:00Z"}')$q$,
    'CLB02', 'occurred_at: is not a member that is accepted here');
SELECT pg_temp.expect_state($q$SELECT lab.fn_record_artifact_copy(NULL)$q$, 'CLB02', 'record: must be a JSON object');
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.artifact WHERE relative_path = 'x'),
    'a refused move or copy leaves nothing');

-- A LIMIT 0 probe around a call writes nothing (client metadata probes).
CREATE TEMP TABLE sc_probe AS SELECT (SELECT count(*) FROM lab.event) + (SELECT count(*) FROM lab.artifact) AS n;
SELECT * FROM (SELECT lab.fn_supersede_event((SELECT (r->>'event_id')::uuid FROM sc3)) AS r) as temp LIMIT 0;
SELECT * FROM (SELECT pg_temp.sc_place('copy', '5ca00000-0000-0000-0000-000000000006', 'x') AS r) as temp LIMIT 0;
SELECT pg_temp.assert((SELECT count(*) FROM lab.event) + (SELECT count(*) FROM lab.artifact) = (SELECT n FROM sc_probe),
    'a LIMIT 0 probe around a correction or a copy writes nothing');
SELECT pg_temp.assert(
    (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
      WHERE n.nspname = 'lab' AND NOT p.prosecdef AND p.proconfig @> ARRAY['search_path=pg_catalog, pg_temp']
        AND p.proname IN ('fn_supersede_event', 'fn_supersede_artifact', 'fn_record_artifact_move',
                          'fn_record_artifact_copy', 'fn_record_artifact_place', 'fn_record_columns',
                          'fn_record_refuse', 'fn_carry_tags')) = 8,
    'the correction, move and copy functions pin search_path and run with the caller''s privileges');

-- ---------------------------------------------------------------------------
-- Values that are not measurements, names two platforms read differently
-- ---------------------------------------------------------------------------
-- NaN and the infinities pass "> 0" in PostgreSQL (NaN sorts above every
-- number): the numeric detail columns refuse them by name.
DO $do$
DECLARE
    v_bad text;
    v_sql text;
BEGIN
    FOREACH v_bad IN ARRAY ARRAY['NaN', 'Infinity', '-Infinity'] LOOP
        FOREACH v_sql IN ARRAY ARRAY[
            $q$WITH e AS (INSERT INTO lab.event (event_type, subject_id, occurred_at)
                          VALUES ('husbandry', 'G2-renamed', now()) RETURNING event_id)
               INSERT INTO lab.husbandry_event (event_id, measure, weight_g)
               SELECT event_id, 'weight', %L FROM e$q$,
            $q$WITH e AS (INSERT INTO lab.event (event_type, subject_id, occurred_at)
                          VALUES ('husbandry', 'G2-renamed', now()) RETURNING event_id)
               INSERT INTO lab.husbandry_event (event_id, measure, water_ml)
               SELECT event_id, 'water', %L FROM e$q$,
            $q$WITH e AS (INSERT INTO lab.event (event_type, subject_id, occurred_at)
                          VALUES ('surgery', 'G2-renamed', now()) RETURNING event_id)
               INSERT INTO lab.surgery_event (event_id, stereotax_dv_mm)
               SELECT event_id, %L FROM e$q$,
            $q$WITH e AS (INSERT INTO lab.event (event_type, subject_id, occurred_at)
                          VALUES ('birth', 'G2-renamed', now()) RETURNING event_id)
               INSERT INTO lab.birth_event (event_id, birth_weight_g)
               SELECT event_id, %L FROM e$q$]
        LOOP
            PERFORM pg_temp.expect_error(format(v_sql, v_bad), 'violates check constraint');
        END LOOP;
    END LOOP;
END
$do$;
-- Every numeric column of a detail table has the rule (a recording or a
-- behavior event needs a session before its CHECKs are reached, so those are
-- asserted from the catalog with the rest).
SELECT pg_temp.assert(
    (SELECT count(*) FROM pg_attribute a
     JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'lab' AND c.relname LIKE '%\_event' AND c.relkind = 'r'
       AND a.attnum > 0 AND NOT a.attisdropped AND a.atttypid = 'numeric'::regtype
       AND NOT EXISTS (
           SELECT 1 FROM pg_constraint k
           WHERE k.conrelid = c.oid AND k.contype = 'c' AND k.conkey = ARRAY[a.attnum]
             AND pg_get_constraintdef(k.oid) LIKE '%NaN%'
             AND pg_get_constraintdef(k.oid) LIKE '%-Infinity%')) = 0,
    'a numeric column of a detail table takes NaN or an infinity');
SELECT pg_temp.assert(
    (SELECT count(*) FROM pg_attribute a
     JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'lab' AND c.relname LIKE '%\_event' AND c.relkind = 'r'
       AND a.attnum > 0 AND NOT a.attisdropped AND a.atttypid = 'numeric'::regtype) = 9,
    'the numeric detail columns are the nine the rule was written for');
SELECT pg_temp.expect_error($q$
    SELECT lab.fn_record_event(jsonb_build_object(
        'event_id', gen_random_uuid(), 'event_type', 'husbandry', 'occurred_at', now()::text,
        'subject_id', 'G2-renamed',
        'detail', '{"measure": "weight", "weight_g": "Infinity"}'::jsonb), repeat('a', 64))$q$,
    'detail.weight_g');

-- A tag is folded in ASCII only: a letter outside it is neither folded to an
-- ASCII letter (lower() would, depending on the collation) nor accepted.
SELECT pg_temp.assert(
    lab.fn_canonical_tag(' Stage:RAW ') = 'stage:raw'
    AND lab.fn_canonical_tag('Auditory_Cortex') = 'tag:auditory_cortex'
    AND lab.fn_canonical_tag('QC:FA' || chr(304) || 'L') = 'qc:fa' || chr(304) || 'l'
    AND lab.fn_canonical_tag('topic:' || chr(8490) || 'elvin') = 'topic:' || chr(8490) || 'elvin',
    'fn_canonical_tag folds A-Z and nothing else');
SELECT pg_temp.expect_error(
    format('SELECT lab.fn_tag(%L, %L, %L)', 'subject', 'G2-renamed', 'topic:' || chr(8490) || 'elvin'),
    '');
SELECT pg_temp.expect_error(
    format('INSERT INTO lab.tag (tag) VALUES (%L)', 'topic:fa' || chr(304) || 'l'), '');
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.tag WHERE tag IN ('topic:kelvin', 'topic:fail', 'topic:fai' || chr(775) || 'l')),
    'a tag typed with a letter outside ASCII did not become an ASCII tag');

-- A file or folder name does not end in a period or a space: Windows drops
-- both, so the name would be one folder there and two paths here.
DO $do$
DECLARE
    v_root smallint := (SELECT min(root_id) FROM lab.storage_root);
    v_path text;
BEGIN
    FOREACH v_path IN ARRAY ARRAY['WINFOLD-1./sess01', 'WINFOLD-1 /sess01', 'WINFOLD-1/sess01.',
                                  'WINFOLD-1/a ./b', 'WINFOLD-1/.../x'] LOOP
        PERFORM pg_temp.expect_error(format(
            'INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path) '
            'VALUES (%L, %L, %s, %L)', 'G2-renamed', 'winfold ' || v_path, v_root, v_path),
            'session_path_ck');
        PERFORM pg_temp.expect_error(format(
            'INSERT INTO lab.project_artifact (project_id, title, storage_root_id, relative_path) '
            'SELECT project_id, ''winfold'', %s, %L FROM lab.project LIMIT 1', v_root, v_path),
            'project_artifact_path_ck');
    END LOOP;
    -- A name that begins with a period, or has one inside, is an ordinary name;
    -- white space at the ends of the whole path is removed on the way in.
    INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path)
    VALUES ('G2-renamed', 'winfold ok 1', v_root, 'WINFOLD-1/.hidden/v1.2 final'),
           ('G2-renamed', 'winfold ok 2', v_root, '  WINFOLD-1/sess02  ');
    PERFORM pg_temp.assert(
        EXISTS (SELECT 1 FROM lab.session WHERE relative_path = 'WINFOLD-1/sess02'),
        'white space around a path is removed, as before');
END
$do$;

-- A person's name is written into the "Entered by" cells of the forms' CSV
-- files: one a spreadsheet would run as a formula is refused.
SELECT pg_temp.expect_error($q$
    INSERT INTO lab.person (full_name) VALUES ('=HYPERLINK("http://example.invalid","click")')$q$,
    'person name =HYPERLINK');
SELECT pg_temp.expect_error($q$INSERT INTO lab.person (full_name) VALUES ('@SUM(1)')$q$,
                            'which a spreadsheet opening the CSV would run as a formula');
INSERT INTO lab.person (full_name) VALUES ('Formula Guard-Person');
SELECT pg_temp.expect_error($q$
    UPDATE lab.person SET full_name = '+1+1' WHERE full_name = 'Formula Guard-Person'$q$,
    'person name \+1\+1 starts with');
UPDATE lab.person SET email = 'formula.guard@example.invalid' WHERE full_name = 'Formula Guard-Person';

-- An entry's text is held to the formula rule whichever way it is written:
-- lab.fn_set_variable on the entry's event, and a raw INSERT, as well.
DO $do$
DECLARE
    v_entry uuid := (SELECT event_id FROM lab.observation_active LIMIT 1);
    v_other uuid;
BEGIN
    PERFORM pg_temp.assert(v_entry IS NOT NULL, 'the tests above left an active form entry');
    PERFORM pg_temp.expect_error(format(
        'SELECT lab.fn_set_variable(%L, %L, %L, p_text => %L)', 'event', v_entry,
        'formula guard text', '=HYPERLINK("http://example.invalid","x")'),
        'which a spreadsheet opening the CSV would run as a formula');
    PERFORM pg_temp.expect_error(format(
        'SELECT lab.fn_set_variable(%L, %L, %L, p_text => %L)', 'event', v_entry,
        'entry note', '@SUM(1)'),
        'which a spreadsheet opening the CSV would run as a formula');
    -- The rule is about what reaches the CSV: text on another kind of event
    -- is not an entry's.
    INSERT INTO lab.event (event_type, subject_id, occurred_at)
    VALUES ('husbandry', 'G2-renamed', now()) RETURNING event_id INTO v_other;
    INSERT INTO lab.husbandry_event (event_id, measure) VALUES (v_other, 'health_check');
    PERFORM lab.fn_set_variable('event', v_other::text, 'formula guard text', p_text => '=not an entry');
    PERFORM pg_temp.assert(
        lab.fn_variable_text('event', v_other::text, 'formula guard text') = '=not an entry',
        'text on an event that is not an entry is stored as given');
END
$do$;

-- A value belongs to the version in force: once an event is corrected, a
-- value set or unset on the version it replaced is refused, and the values it
-- had are on the correction.
DO $do$
DECLARE
    v_old uuid;
    v_new uuid := gen_random_uuid();
BEGIN
    INSERT INTO lab.event (event_type, subject_id, occurred_at)
    VALUES ('husbandry', 'G2-renamed', now()) RETURNING event_id INTO v_old;
    INSERT INTO lab.husbandry_event (event_id, measure, weight_g) VALUES (v_old, 'weight', 61.50);
    PERFORM lab.fn_set_variable('event', v_old::text, 'superseded guard', 1.50, p_units => 'um');
    INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, supersedes)
    VALUES (v_new, 'husbandry', 'G2-renamed', now(), v_old);
    INSERT INTO lab.husbandry_event (event_id, measure, weight_g) VALUES (v_new, 'weight', 62);
    PERFORM pg_temp.expect_error(format(
        'SELECT lab.fn_set_variable(%L, %L, %L, 2)', 'event', v_old, 'superseded guard'),
        'was corrected by ' || v_new);
    PERFORM pg_temp.expect_error(format(
        'SELECT lab.fn_unset_variable(%L, %L, %L)', 'event', v_old, 'superseded guard'),
        'was corrected by ' || v_new);
    PERFORM pg_temp.assert(
        (SELECT value FROM lab.variable_current WHERE entity_kind = 'event'
           AND entity_id = v_new::text AND variable = 'superseded guard') = '1.50',
        'the correction has the value its predecessor had');
    PERFORM lab.fn_set_variable('event', v_new::text, 'superseded guard', 2.25);
END
$do$;

-- Every function that decides a rule under an advisory lock first requires
-- READ COMMITTED (tests/check_schema_concurrency.py shows the refusal in a
-- REPEATABLE READ transaction, which this one-transaction file cannot open).
SELECT pg_temp.assert(
    NOT EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'lab' AND p.prosrc LIKE '%pg_advisory_xact_lock%'
          AND p.prosrc NOT LIKE '%lab.fn_require_read_committed()%'),
    'a function takes a policy lock without requiring READ COMMITTED: '
    || coalesce((SELECT string_agg(p.proname, ', ') FROM pg_proc p
                 JOIN pg_namespace n ON n.oid = p.pronamespace
                 WHERE n.nspname = 'lab' AND p.prosrc LIKE '%pg_advisory_xact_lock%'
                   AND p.prosrc NOT LIKE '%lab.fn_require_read_committed()%'), ''));
SELECT lab.fn_require_read_committed();

-- ---------------------------------------------------------------------------
-- Where the colony is entered (lab.colony_entry): the switch of the transition
-- ---------------------------------------------------------------------------
-- A fresh install is open. The one row can take one of two values; it cannot
-- be doubled, removed or truncated, by the owner either.
SELECT pg_temp.assert(
    (SELECT array_agg(entered_in) FROM lab.colony_entry) = ARRAY['database'],
    'a fresh install takes colony records in the database');
SELECT pg_temp.expect_error($q$INSERT INTO lab.colony_entry (entered_in) VALUES ('database')$q$,
    'colony_entry_pkey');
SELECT pg_temp.expect_error($q$INSERT INTO lab.colony_entry (only_row) VALUES (false)$q$,
    'colony_entry_only_row_check');
SELECT pg_temp.expect_error($q$UPDATE lab.colony_entry SET entered_in = 'both'$q$,
    'colony_entry_entered_in_ck');
SELECT pg_temp.expect_error($q$UPDATE lab.colony_entry SET entered_in = NULL$q$, 'null value');
SELECT pg_temp.expect_error($q$DELETE FROM lab.colony_entry$q$, 'DELETE on lab.colony_entry is not allowed');
SELECT pg_temp.expect_error($q$TRUNCATE lab.colony_entry$q$, 'TRUNCATE on lab.colony_entry is not allowed');

-- One definition: one function has the refusal's SQLSTATE and its beginning,
-- and every trigger that holds a colony fact is that of the guard.
SELECT pg_temp.assert(
    (SELECT string_agg(proname, ',') FROM pg_proc WHERE pronamespace = 'lab'::regnamespace
        AND prosrc LIKE '%CLB11%') = 'fn_require_colony_entry'
    AND (SELECT string_agg(proname, ',') FROM pg_proc WHERE pronamespace = 'lab'::regnamespace
        AND prosrc LIKE '%colony records are entered in%') = 'fn_require_colony_entry',
    'only lab.fn_require_colony_entry raises CLB11 and says that the colony is entered elsewhere');
SELECT pg_temp.assert(
    (SELECT array_agg(c.relname::text ORDER BY c.relname) FROM pg_trigger t
     JOIN pg_class c ON c.oid = t.tgrelid
     WHERE t.tgfoid = 'lab.fn_colony_entry_guard()'::regprocedure)
    = ARRAY['birth_event', 'breeder_pair', 'endpoint_event', 'event', 'litter', 'protocol',
            'protocol_assignment', 'protocol_assignment_withdrawal', 'retraction', 'subject',
            'variable_value'],
    'the tables with colony facts are guarded, and no other');

-- Run p_sql in a subtransaction that is always undone: 'ok', or its SQLSTATE
-- and message.
CREATE FUNCTION pg_temp.attempt(p_sql text) RETURNS text
LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        EXECUTE p_sql;
        RAISE EXCEPTION USING ERRCODE = 'ZZ001', MESSAGE = 'undone';
    EXCEPTION
        WHEN SQLSTATE 'ZZ001' THEN RETURN 'ok';
        WHEN OTHERS THEN RETURN SQLSTATE || ' ' || SQLERRM;
    END;
END;
$$;

INSERT INTO lab.project (project_id, name) VALUES
    ('c0100000-0000-0000-0000-0000000000b1', 'colony entry'),
    ('c0100000-0000-0000-0000-0000000000b2', 'colony entry, another');
INSERT INTO lab.subject (subject_id, project_id, species_code) VALUES
    ('CE-DAM',  'c0100000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus'),
    ('CE-SIRE', 'c0100000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus'),
    ('CE-1',    'c0100000-0000-0000-0000-0000000000b1', 'meriones_unguiculatus');
INSERT INTO lab.protocol (code) VALUES ('CE-P1'), ('CE-P2');
INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id)
VALUES ('CE-PAIR', 'CE-DAM', 'CE-SIRE');
INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on)
VALUES ('CE-LITTER', 'CE-PAIR', 1, '2026-05-01');
SELECT lab.fn_assign_protocol('CE-1', 'CE-P1') AS ce_pa \gset
INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at) VALUES
    ('c0100000-0000-0000-0000-0000000000e1', 'birth',     'CE-1',    '2026-05-01 12:00-04'),
    ('c0100000-0000-0000-0000-0000000000e2', 'endpoint',  'CE-1',    '2026-11-01 12:00-04'),
    ('c0100000-0000-0000-0000-0000000000e3', 'husbandry', 'CE-1',    '2026-10-01 12:00-04'),
    ('c0100000-0000-0000-0000-0000000000e4', 'birth',     'CE-DAM',  '2025-05-01 12:00-04'),
    ('c0100000-0000-0000-0000-0000000000e5', 'endpoint',  'CE-SIRE', '2026-11-01 12:00-04');
INSERT INTO lab.birth_event (event_id, litter_id) VALUES ('c0100000-0000-0000-0000-0000000000e1', 'CE-LITTER');
INSERT INTO lab.endpoint_event (event_id) VALUES ('c0100000-0000-0000-0000-0000000000e2');
INSERT INTO lab.husbandry_event (event_id, measure, weight_g)
VALUES ('c0100000-0000-0000-0000-0000000000e3', 'weight', 70);
SELECT lab.fn_set_variable('subject', 'CE-1', v.name, p_text => 'x')
FROM unnest(ARRAY['marking', 'lab member', 'slide box', 'housed with which non-littermates',
                  'favourite food']) AS v(name) \g /dev/null
SELECT lab.fn_set_variable('project', 'c0100000-0000-0000-0000-0000000000b1', 'data log number',
                           p_text => '12') \g /dev/null

-- What is held while the master log has the colony, and what the refusal says.
CREATE TEMP TABLE ce_held (stmt text, what text);
INSERT INTO ce_held VALUES
    ($q$INSERT INTO lab.breeder_pair (pair_code) VALUES ('CE-NEW')$q$, 'breeder pair CE-NEW was not added'),
    ($q$UPDATE lab.breeder_pair SET notes = 'x' WHERE pair_code = 'CE-PAIR'$q$, 'breeder pair CE-PAIR was not changed'),
    ($q$INSERT INTO lab.litter (litter_id) VALUES ('CE-NEW')$q$, 'litter CE-NEW was not added'),
    ($q$UPDATE lab.litter SET n_pups = 4 WHERE litter_id = 'CE-LITTER'$q$, 'litter CE-LITTER was not changed'),
    ($q$INSERT INTO lab.protocol (code) VALUES ('CE-NEW')$q$, 'protocol CE-NEW was not added'),
    ($q$UPDATE lab.protocol SET title = 'x' WHERE code = 'CE-P1'$q$, 'protocol CE-P1 was not changed'),
    ($q$SELECT lab.fn_assign_protocol('CE-1', 'CE-P2')$q$, 'subject CE-1 was not put on protocol CE-P2'),
    ($q$INSERT INTO lab.protocol_assignment (subject_id, protocol_code) VALUES ('CE-DAM', 'CE-P2')$q$,
        'subject CE-DAM was not put on protocol CE-P2'),
    (format('SELECT lab.fn_withdraw_protocol_assignment(%s, %L)', :ce_pa, 'wrong animal'),
        format('protocol assignment %s was not withdrawn', :ce_pa)),
    ($q$INSERT INTO lab.subject (subject_id, project_id) VALUES ('CE-NEW', 'c0100000-0000-0000-0000-0000000000b1')$q$,
        'subject CE-NEW was not added'),
    ($q$SELECT * FROM lab.fn_add_litter_pups('CE-LITTER', '[{"subject_id": "CE-PUP"}]',
        'c0100000-0000-0000-0000-0000000000b1')$q$, 'subject CE-PUP was not added'),
    ($q$UPDATE lab.subject SET project_id = 'c0100000-0000-0000-0000-0000000000b2' WHERE subject_id = 'CE-1'$q$,
        'project_id of subject CE-1 was not changed'),
    ($q$UPDATE lab.subject SET sex = 'F' WHERE subject_id = 'CE-1'$q$, 'sex of subject CE-1 was not changed'),
    ($q$UPDATE lab.subject SET date_of_birth = '2026-05-02' WHERE subject_id = 'CE-1'$q$,
        'date_of_birth of subject CE-1 was not changed'),
    ($q$UPDATE lab.subject SET strain = 'x', notes = 'x', sex = 'M' WHERE subject_id = 'CE-1'$q$,
        'sex, notes of subject CE-1 was not changed'),
    ($q$INSERT INTO lab.event (event_type, subject_id, occurred_at) VALUES ('birth', 'CE-SIRE', now())$q$,
        'the birth of subject CE-SIRE was not added'),
    ($q$INSERT INTO lab.event (event_type, subject_id, occurred_at) VALUES ('endpoint', 'CE-DAM', now())$q$,
        'the endpoint of subject CE-DAM was not added'),
    ($q$INSERT INTO lab.birth_event (event_id) VALUES ('c0100000-0000-0000-0000-0000000000e4')$q$,
        'the details of birth event c0100000-0000-0000-0000-0000000000e4 were not added'),
    ($q$INSERT INTO lab.endpoint_event (event_id) VALUES ('c0100000-0000-0000-0000-0000000000e5')$q$,
        'the details of endpoint event c0100000-0000-0000-0000-0000000000e5 were not added'),
    ($q$SELECT lab.fn_supersede_event('c0100000-0000-0000-0000-0000000000e1', '{"notes": "x"}', '{}')$q$,
        'the birth of subject CE-1 was not corrected'),
    ($q$SELECT lab.fn_supersede_event('c0100000-0000-0000-0000-0000000000e2', '{}', '{"method": "x"}')$q$,
        'the endpoint of subject CE-1 was not corrected'),
    ($q$SELECT lab.fn_retract('event', 'c0100000-0000-0000-0000-0000000000e1', 'x')$q$,
        'the birth of subject CE-1 was not withdrawn'),
    ($q$SELECT lab.fn_retract('event', 'c0100000-0000-0000-0000-0000000000e2', 'x')$q$,
        'the endpoint of subject CE-1 was not withdrawn'),
    ($q$SELECT lab.fn_set_variable('subject', 'CE-1', ' Marking', p_text => 'Left')$q$,
        'marking of subject CE-1 was not set'),
    ($q$SELECT lab.fn_unset_variable('subject', 'CE-1', 'marking')$q$, 'marking of subject CE-1 was not cleared'),
    ($q$SELECT lab.fn_set_variable('subject', 'CE-1', 'lab member', p_text => 'y')$q$,
        'lab member of subject CE-1 was not set'),
    ($q$SELECT lab.fn_set_variable('subject', 'CE-1', 'slide box', p_text => 'y')$q$,
        'slide box of subject CE-1 was not set'),
    ($q$SELECT lab.fn_set_variable('subject', 'CE-1', 'housed with which non-littermates', p_text => 'y')$q$,
        'housed with which non-littermates of subject CE-1 was not set'),
    ($q$SELECT lab.fn_set_variable('project', 'c0100000-0000-0000-0000-0000000000b1', 'data log number', p_text => '13')$q$,
        'data log number of project c0100000-0000-0000-0000-0000000000b1 was not set');
-- What is not: other work goes on.
CREATE TEMP TABLE ce_open (stmt text);
INSERT INTO ce_open VALUES
    ($q$INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n) VALUES ('CE-P1', 'meriones_unguiculatus', 9)$q$),
    ($q$INSERT INTO lab.project (name) VALUES ('colony entry, new')$q$),
    ($q$UPDATE lab.project SET notes = 'x' WHERE name = 'colony entry'$q$),
    ($q$INSERT INTO lab.person (full_name) VALUES ('Colony Entry')$q$),
    ($q$INSERT INTO lab.probe (description) VALUES ('colony entry')$q$),
    ($q$UPDATE lab.subject SET strain = 'x', genotype = 'x', source = 'x', species_code = NULL WHERE subject_id = 'CE-1'$q$),
    ($q$UPDATE lab.subject SET notes = notes, sex = sex, strain = 'x' WHERE subject_id = 'CE-1'$q$),
    ($q$UPDATE lab.litter SET n_pups = n_pups WHERE litter_id = 'CE-LITTER'$q$),
    ($q$INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path)
        SELECT 'CE-1', 's1', root_id, 'CE-1/s1' FROM lab.storage_root WHERE name = 'nas-test'$q$),
    ($q$SELECT lab.fn_supersede_event('c0100000-0000-0000-0000-0000000000e3', '{"notes": "x"}', '{}')$q$),
    ($q$SELECT lab.fn_retract('event', 'c0100000-0000-0000-0000-0000000000e3', 'x')$q$),
    ($q$SELECT lab.fn_set_variable('subject', 'CE-1', 'favourite food', p_text => 'seeds')$q$),
    ($q$SELECT lab.fn_set_variable('subject', 'CE-1', 'baseline weight', 71.5)$q$),
    ($q$SELECT lab.fn_set_variable('event', 'c0100000-0000-0000-0000-0000000000e3', 'scale', p_text => 'A')$q$),
    ($q$SELECT lab.fn_tag('subject', 'CE-1', 'topic:colony_entry')$q$),
    ($q$SELECT lab.fn_tag('event', 'c0100000-0000-0000-0000-0000000000e1', 'topic:colony_entry')$q$);
INSERT INTO ce_open
SELECT format('INSERT INTO lab.event (event_type, subject_id, occurred_at) VALUES (%L, %L, now())', t.code, 'CE-1')
FROM lab.event_type t WHERE t.code NOT IN ('birth', 'endpoint');

-- Three logins: a member's rights, the same with the sync's role, and a
-- database that has no role lab_log_sync at all (schema.sql without
-- grants.sql): one that this server has is set aside until the rollback.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lab_log_sync') THEN
        ALTER ROLE lab_log_sync RENAME TO ce_log_sync_set_aside;
    END IF;
END;
$$;
CREATE ROLE ce_writers;
GRANT USAGE ON SCHEMA lab TO ce_writers;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA lab TO ce_writers;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA lab TO ce_writers;
CREATE ROLE ce_member LOGIN IN ROLE ce_writers;
CREATE ROLE ce_sync LOGIN IN ROLE ce_writers;
CREATE ROLE ce_owner_like LOGIN;
DO $$
BEGIN
    EXECUTE format('GRANT %s TO ce_owner_like', (SELECT relowner::regrole::text FROM pg_class
                                                 WHERE oid = 'lab.colony_entry'::regclass));
END;
$$;
GRANT SELECT ON ce_held, ce_open TO PUBLIC;
-- As p_login: every statement of both lists that does not end as it should,
-- one line each; p_refused says whether what is held is refused.
CREATE FUNCTION pg_temp.ce_wrong(p_refused boolean) RETURNS text
LANGUAGE sql AS $$
    SELECT string_agg(x.stmt || ' -> ' || x.got, E'\n')
    FROM (SELECT h.stmt, pg_temp.attempt(h.stmt) AS got,
                 CASE WHEN p_refused THEN 'CLB11 colony records are entered in the master log until cut-over: '
                                          || h.what ELSE 'ok' END AS want
          FROM ce_held h
          UNION ALL SELECT o.stmt, pg_temp.attempt(o.stmt), 'ok' FROM ce_open o) x
    WHERE x.got IS DISTINCT FROM x.want
$$;
CREATE TEMP TABLE ce_wrong (state text, login text, wrong text);
GRANT INSERT, SELECT ON ce_wrong TO PUBLIC;

-- 'database', without the role: open to a member.
SET SESSION AUTHORIZATION ce_member;
INSERT INTO ce_wrong SELECT 'database, no role', session_user, pg_temp.ce_wrong(false);
RESET SESSION AUTHORIZATION;
-- 'master_log', without the role: a member is refused with the reason, not
-- with "role does not exist"; the owner and a role with its privileges write.
UPDATE lab.colony_entry SET entered_in = 'master_log';
INSERT INTO ce_wrong SELECT 'master_log, no role', session_user, pg_temp.ce_wrong(false);
SET SESSION AUTHORIZATION ce_owner_like;
INSERT INTO ce_wrong SELECT 'master_log, no role', session_user, pg_temp.ce_wrong(false);
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION ce_member;
INSERT INTO ce_wrong SELECT 'master_log, no role', session_user, pg_temp.ce_wrong(true);
RESET SESSION AUTHORIZATION;
-- With the role: its member writes, a member of nothing but the same rights
-- does not.
CREATE ROLE lab_log_sync NOLOGIN;
GRANT lab_log_sync TO ce_sync;
SET SESSION AUTHORIZATION ce_member;
INSERT INTO ce_wrong SELECT 'master_log', session_user, pg_temp.ce_wrong(true);
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION ce_sync;
INSERT INTO ce_wrong SELECT 'master_log', session_user, pg_temp.ce_wrong(false);
-- By the login, not by a role taken on: the same rights under another name.
SET ROLE ce_writers;
INSERT INTO ce_wrong SELECT 'master_log, SET ROLE', session_user, pg_temp.ce_wrong(false);
RESET ROLE;
RESET SESSION AUTHORIZATION;
UPDATE lab.colony_entry SET entered_in = 'database';
SET SESSION AUTHORIZATION ce_member;
INSERT INTO ce_wrong SELECT 'database again', session_user, pg_temp.ce_wrong(false);
RESET SESSION AUTHORIZATION;
SELECT pg_temp.assert(
    (SELECT count(*) FROM ce_wrong) = 8
    AND NOT EXISTS (SELECT 1 FROM ce_wrong WHERE wrong IS NOT NULL),
    'colony facts are held while the master log has them, and nothing else: '
    || coalesce((SELECT string_agg(state || ', ' || login || E':\n' || wrong, E'\n') FROM ce_wrong), ''));
-- Who changed the switch, from what to what.
SELECT pg_temp.assert(
    (SELECT string_agg(concat_ws('>', h.old_row ->> 'entered_in', h.new_row ->> 'entered_in'), ' '
                       ORDER BY h.history_id)
     FROM lab.row_history h WHERE h.table_name = 'colony_entry' AND h.changed_by = session_user
       AND h.changed_at IS NOT NULL) = 'database>master_log master_log>database',
    'every change of the switch is in lab.row_history');

-- ---------------------------------------------------------------------------
-- Locked projects (lab.project_lock, lab.fn_project_lock_guard)
-- ---------------------------------------------------------------------------
-- One definition raises the refusal, and every table whose rows can belong to a
-- project is either guarded or here with the reason it is not: a table added
-- later has to be put in one of the two lists.
SELECT pg_temp.assert(
    (SELECT string_agg(proname, ',') FROM pg_proc WHERE pronamespace = 'lab'::regnamespace
        AND (prosrc LIKE '%CLB13%' OR prosrc LIKE '%the project is locked, nothing%'))
    = 'fn_project_lock_guard', 'only lab.fn_project_lock_guard raises CLB13');
SELECT pg_temp.assert(x.wrong IS NULL, 'guarded against a locked project, or a reason not to be: ' || x.wrong)
FROM (SELECT string_agg(c.relname, ', ') AS wrong
      FROM pg_class c
      WHERE c.relnamespace = 'lab'::regnamespace AND c.relkind = 'r'
        AND EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgrelid = c.oid
                    AND t.tgfoid = 'lab.fn_project_lock_guard()'::regprocedure)
         = (c.relname IN (
            -- the lock's own log
            'project_lock',
            -- lab-wide: belongs to no project
            'person', 'storage_root', 'species', 'probe', 'virus', 'rig', 'pipeline', 'event_type',
            'artifact_role', 'acquisition_system', 'scan_layout', 'breeder_pair', 'litter',
            'protocol', 'protocol_species_limit', 'colony_entry', 'tag_namespace', 'tag',
            'variable', 'form', 'form_version', 'scan_directory', 'scan_run', 'scan_run_result',
            -- what is observed of files, and what the database logs itself
            'artifact_verification', 'artifact_verification_repeat', 'scan_file',
            'maintenance_log', 'row_history', 'schema_version'))) x;
SELECT pg_temp.assert(
    (SELECT bool_and(CASE WHEN c.relname IN ('project_member', 'project_artifact', 'project_badge',
                                             'subject', 'session', 'subject_form')
                          THEN t.tgtype = 31                    -- before, row: insert, delete, update
                          WHEN c.relname = 'project' THEN t.tgtype = 27          -- delete, update
                          ELSE t.tgtype = 7 END)                                 -- insert
     FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
     WHERE t.tgfoid = 'lab.fn_project_lock_guard()'::regprocedure),
    'the guard is on every operation a table admits');

-- PL1 is the project to be locked, PL2 another one. PL-A is PL1's animal;
-- PL-B is PL2's and has a form in each of them; PL-C is PL2's only.
INSERT INTO lab.project (project_id, name) VALUES
    ('d0100000-0000-0000-0000-0000000000b1', 'lock me'),
    ('d0100000-0000-0000-0000-0000000000b2', 'leave me open');
INSERT INTO lab.person (person_id, full_name) VALUES ('d0100000-0000-0000-0000-0000000000a1', 'Lock Person');
INSERT INTO lab.project_member (project_id, person_id)
VALUES ('d0100000-0000-0000-0000-0000000000b1', 'd0100000-0000-0000-0000-0000000000a1');
INSERT INTO lab.project_artifact (project_id, title, kind, uri)
VALUES ('d0100000-0000-0000-0000-0000000000b1', 'doc', 'url', 'https://example.org');
INSERT INTO lab.subject (subject_id, project_id) VALUES
    ('PL-A', 'd0100000-0000-0000-0000-0000000000b1'),
    ('PL-B', 'd0100000-0000-0000-0000-0000000000b2'),
    ('PL-C', 'd0100000-0000-0000-0000-0000000000b2');
INSERT INTO lab.session (session_id, subject_id, label, storage_root_id, relative_path)
SELECT v.id::uuid, v.s, 's1', r.root_id, v.s || '/s1' FROM lab.storage_root r,
    (VALUES ('d0100000-0000-0000-0000-0000000000c1', 'PL-A'),
            ('d0100000-0000-0000-0000-0000000000c3', 'PL-C')) v(id, s)
WHERE r.name = 'nas-test';
INSERT INTO lab.event (event_id, event_type, subject_id, session_id, occurred_at) VALUES
    ('d0100000-0000-0000-0000-0000000000e1', 'recording', 'PL-A', 'd0100000-0000-0000-0000-0000000000c1', '2026-10-01 12:00-04'),
    ('d0100000-0000-0000-0000-0000000000e2', 'husbandry', 'PL-A', NULL, '2026-10-01 12:00-04'),
    ('d0100000-0000-0000-0000-0000000000e3', 'husbandry', 'PL-C', NULL, '2026-10-01 12:00-04'),
    ('d0100000-0000-0000-0000-0000000000e4', 'analysis',  NULL,   NULL, '2026-10-01 12:00-04'),
    ('d0100000-0000-0000-0000-0000000000e6', 'recording', 'PL-C', 'd0100000-0000-0000-0000-0000000000c3', '2026-10-01 12:00-04');
INSERT INTO lab.recording_event (event_id) VALUES ('d0100000-0000-0000-0000-0000000000e1'),
                                                  ('d0100000-0000-0000-0000-0000000000e6');
INSERT INTO lab.husbandry_event (event_id, measure, weight_g)
VALUES ('d0100000-0000-0000-0000-0000000000e2', 'weight', 70), ('d0100000-0000-0000-0000-0000000000e3', 'weight', 70);
INSERT INTO lab.analysis_event (event_id) VALUES ('d0100000-0000-0000-0000-0000000000e4');
-- One event of each type without its detail row, for the detail tables.
INSERT INTO lab.event (event_id, event_type, session_id, occurred_at)
SELECT ('d0100000-0000-0000-0001-' || lpad(row_number() OVER (ORDER BY t.code)::text, 12, '0'))::uuid,
       t.code, 'd0100000-0000-0000-0000-0000000000c1', '2026-10-01 12:00-04'
FROM lab.event_type t WHERE t.code <> 'observation';
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum, role)
SELECT v.id::uuid, v.e::uuid, r.root_id, v.path, repeat(v.c, 64), 'raw' FROM lab.storage_root r,
    (VALUES ('d0100000-0000-0000-0000-0000000000f1', 'd0100000-0000-0000-0000-0000000000e1', 'PL-A/s1/a.rhd', 'a'),
            ('d0100000-0000-0000-0000-0000000000f2', 'd0100000-0000-0000-0000-0000000000e1', 'PL-A/s1/b.rhd', 'b'),
            ('d0100000-0000-0000-0000-0000000000f3', 'd0100000-0000-0000-0000-0000000000e6', 'PL-C/s1/a.rhd', 'c')) v(id, e, path, c)
WHERE r.name = 'nas-test';
SELECT lab.fn_define_variable('pl depth', 'number', 'um', 'Depth', NULL, ARRAY['event']) \g /dev/null
SELECT lab.fn_publish_form('pl form',
    '{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "pl depth", "label": "Depth"}]}]}') \g /dev/null
SELECT lab.fn_add_subject_form('PL-B', 'pl form', 'd0100000-0000-0000-0000-0000000000b1') AS pl_sf1 \gset
SELECT lab.fn_add_subject_form('PL-B', 'pl form', 'd0100000-0000-0000-0000-0000000000b2') AS pl_sf2 \gset
SELECT lab.fn_add_subject_form('PL-A', 'pl form', 'd0100000-0000-0000-0000-0000000000b2') AS pl_sf3 \gset
SELECT lab.fn_record_observation('d0100000-0000-0000-0000-0000000000e7', :'pl_sf1',
    '2026-10-02 12:00-04', 'day 1', '{"pl depth": "1200"}', 'note') \g /dev/null
SELECT lab.fn_record_observation('d0100000-0000-0000-0000-0000000000e8', :'pl_sf2',
    '2026-10-02 12:00-04', 'day 1', '{"pl depth": "1200"}', 'note') \g /dev/null
INSERT INTO lab.protocol (code) VALUES ('PL-P1'), ('PL-P2');
SELECT lab.fn_assign_protocol('PL-A', 'PL-P1') AS pl_pa \gset
SELECT lab.fn_tag('project', 'd0100000-0000-0000-0000-0000000000b1', 'topic:pl') \g /dev/null
SELECT lab.fn_set_variable('subject', 'PL-A', 'baseline weight', 71.5) \g /dev/null

SELECT pg_temp.assert(
    lab.fn_entity_projects('event', 'd0100000-0000-0000-0000-0000000000e7')
        = ARRAY['d0100000-0000-0000-0000-0000000000b1', 'd0100000-0000-0000-0000-0000000000b2']::uuid[]
    AND lab.fn_entity_projects('event', 'd0100000-0000-0000-0000-0000000000e4') = '{}'
    AND lab.fn_entity_projects('artifact', 'd0100000-0000-0000-0000-0000000000f1')
        = ARRAY['d0100000-0000-0000-0000-0000000000b1']::uuid[]
    AND lab.fn_entity_projects('session', NULL) = '{}',
    'the projects of an entity: its subject''s, and its subject form''s');

CREATE TEMP TABLE pl_held (stmt text);
INSERT INTO pl_held VALUES
    ($q$UPDATE lab.project SET description = 'x' WHERE project_id = 'd0100000-0000-0000-0000-0000000000b1'$q$),
    ($q$UPDATE lab.project SET is_active = false WHERE project_id = 'd0100000-0000-0000-0000-0000000000b1'$q$),
    ($q$INSERT INTO lab.project_member (project_id, person_id) SELECT 'd0100000-0000-0000-0000-0000000000b1', person_id FROM lab.person WHERE full_name <> 'Lock Person' LIMIT 1$q$),
    ($q$UPDATE lab.project_member SET role = 'x' WHERE project_id = 'd0100000-0000-0000-0000-0000000000b1'$q$),
    ($q$DELETE FROM lab.project_member WHERE project_id = 'd0100000-0000-0000-0000-0000000000b1'$q$),
    ($q$INSERT INTO lab.project_artifact (project_id, title, kind, uri) VALUES ('d0100000-0000-0000-0000-0000000000b1', 'x', 'url', 'x')$q$),
    ($q$UPDATE lab.project_artifact SET title = 'x' WHERE project_id = 'd0100000-0000-0000-0000-0000000000b1'$q$),
    ($q$DELETE FROM lab.project_artifact WHERE project_id = 'd0100000-0000-0000-0000-0000000000b1'$q$),
    ($q$SELECT lab.fn_assign_project_badge('d0100000-0000-0000-0000-0000000000b1')$q$),
    ($q$INSERT INTO lab.subject (subject_id, project_id) VALUES ('PL-NEW', 'd0100000-0000-0000-0000-0000000000b1')$q$),
    ($q$UPDATE lab.subject SET notes = 'x' WHERE subject_id = 'PL-A'$q$),
    ($q$UPDATE lab.subject SET project_id = 'd0100000-0000-0000-0000-0000000000b2' WHERE subject_id = 'PL-A'$q$),
    ($q$UPDATE lab.subject SET project_id = 'd0100000-0000-0000-0000-0000000000b1' WHERE subject_id = 'PL-C'$q$),
    ($q$SELECT lab.fn_rename_subject('PL-A', 'PL-A2')$q$),
    ($q$SELECT lab.fn_rename_subject('PL-B', 'PL-B2')$q$),
    ($q$INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path) SELECT 'PL-A', 's2', root_id, 'PL-A/s2' FROM lab.storage_root WHERE name = 'nas-test'$q$),
    ($q$UPDATE lab.session SET rig = 'x' WHERE session_id = 'd0100000-0000-0000-0000-0000000000c1'$q$),
    ($q$INSERT INTO lab.event (event_type, session_id, occurred_at) VALUES ('behavior', 'd0100000-0000-0000-0000-0000000000c1', now())$q$),
    ($q$SELECT lab.fn_supersede_event('d0100000-0000-0000-0000-0000000000e2', '{"notes": "x"}', '{}')$q$),
    ($q$INSERT INTO lab.event (event_type, subject_id, occurred_at, supersedes) VALUES ('husbandry', 'PL-C', now(), 'd0100000-0000-0000-0000-0000000000e2')$q$),
    ($q$SELECT lab.fn_retract('event', 'd0100000-0000-0000-0000-0000000000e2', 'x')$q$),
    ($q$SELECT lab.fn_retract('artifact', 'd0100000-0000-0000-0000-0000000000f1', 'x')$q$),
    ($q$SELECT lab.fn_supersede_artifact('d0100000-0000-0000-0000-0000000000f1', '{"format": "x"}')$q$),
    ($q$INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum) SELECT 'd0100000-0000-0000-0000-0000000000e1', root_id, 'PL-A/s1/c.rhd', repeat('d', 64) FROM lab.storage_root WHERE name = 'nas-test'$q$),
    ($q$INSERT INTO lab.artifact (produced_by_event_id, subject_id, storage_root_id, relative_path, checksum) SELECT 'd0100000-0000-0000-0000-0000000000e4', 'PL-A', root_id, 'PL-A/s1/d.rhd', repeat('d', 64) FROM lab.storage_root WHERE name = 'nas-test'$q$),
    ($q$INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at) VALUES ('d0100000-0000-0000-0000-0000000000f1', 'deleted', now())$q$),
    ($q$INSERT INTO lab.event_input (event_id, artifact_id) VALUES ('d0100000-0000-0000-0000-0000000000e2', 'd0100000-0000-0000-0000-0000000000f3')$q$),
    ($q$SELECT lab.fn_tag('project', 'd0100000-0000-0000-0000-0000000000b1', 'topic:pl_more')$q$),
    ($q$SELECT lab.fn_tag('project', 'd0100000-0000-0000-0000-0000000000b1', 'topic:pl', 'remove')$q$),
    ($q$SELECT lab.fn_tag('subject', 'PL-A', 'topic:pl')$q$),
    ($q$SELECT lab.fn_tag('session', 'd0100000-0000-0000-0000-0000000000c1', 'topic:pl')$q$),
    ($q$SELECT lab.fn_tag('event', 'd0100000-0000-0000-0000-0000000000e1', 'topic:pl')$q$),
    ($q$SELECT lab.fn_tag('artifact', 'd0100000-0000-0000-0000-0000000000f1', 'topic:pl')$q$),
    ($q$SELECT lab.fn_set_variable('project', 'd0100000-0000-0000-0000-0000000000b1', 'pl note', p_text => 'x')$q$),
    ($q$SELECT lab.fn_set_variable('subject', 'PL-A', 'baseline weight', 72)$q$),
    ($q$SELECT lab.fn_unset_variable('subject', 'PL-A', 'baseline weight')$q$),
    ($q$SELECT lab.fn_set_variable('session', 'd0100000-0000-0000-0000-0000000000c1', 'pl note', p_text => 'x')$q$),
    ($q$SELECT lab.fn_set_variable('event', 'd0100000-0000-0000-0000-0000000000e1', 'pl note', p_text => 'x')$q$),
    ($q$SELECT lab.fn_set_variable('artifact', 'd0100000-0000-0000-0000-0000000000f1', 'pl note', p_text => 'x')$q$),
    ($q$SELECT lab.fn_assign_protocol('PL-A', 'PL-P2')$q$),
    (format('SELECT lab.fn_withdraw_protocol_assignment(%s, %L)', :pl_pa, 'x')),
    ($q$SELECT lab.fn_add_subject_form('PL-C', 'pl form', 'd0100000-0000-0000-0000-0000000000b1')$q$),
    -- the subject's own project is held too: an entry in PL2 about PL1's animal
    (format('UPDATE lab.subject_form SET notes = %L WHERE subject_form_id = %L', 'x', :'pl_sf3')),
    (format('SELECT lab.fn_record_observation(gen_random_uuid(), %L, now(), %L, %L)', :'pl_sf3', 'x', '{"pl depth": "1"}')),
    -- and the subject form's: PL2's animal on PL1's form
    (format('UPDATE lab.subject_form SET retired_at = now() WHERE subject_form_id = %L', :'pl_sf1')),
    (format('SELECT lab.fn_record_observation(gen_random_uuid(), %L, now(), %L, %L)', :'pl_sf1', 'x', '{"pl depth": "1"}')),
    (format('SELECT lab.fn_record_observation(gen_random_uuid(), %L, now(), %L, %L, p_supersedes => %L)', :'pl_sf1', 'x', '{"pl depth": "1"}', 'd0100000-0000-0000-0000-0000000000e7')),
    ($q$SELECT lab.fn_set_entry_note('d0100000-0000-0000-0000-0000000000e7', 'x')$q$),
    ($q$SELECT lab.fn_set_entry_tags('d0100000-0000-0000-0000-0000000000e7', ARRAY['topic:pl'])$q$),
    ($q$SELECT lab.fn_retract('event', 'd0100000-0000-0000-0000-0000000000e7', 'x')$q$);
INSERT INTO pl_held
SELECT format('INSERT INTO lab.%I (event_id%s) VALUES (%L%s)', e.event_type || '_event',
              CASE e.event_type WHEN 'husbandry' THEN ', measure' ELSE '' END, e.event_id,
              CASE e.event_type WHEN 'husbandry' THEN ', ''weight''' ELSE '' END)
FROM lab.event e WHERE e.event_id::text LIKE 'd0100000-0000-0000-0001-%';
-- A copy record alone (its artifact row would be refused first).
INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, relative_path, checksum, role)
SELECT 'd0100000-0000-0000-0000-0000000000f4', 'd0100000-0000-0000-0000-0000000000e1', root_id,
       'PL-A/copy/a.rhd', repeat('a', 64), 'raw' FROM lab.storage_root WHERE name = 'nas-test';
INSERT INTO pl_held VALUES
    ($q$INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id) VALUES ('d0100000-0000-0000-0000-0000000000f4', 'd0100000-0000-0000-0000-0000000000f1')$q$);

CREATE TEMP TABLE pl_open (stmt text);
INSERT INTO pl_open VALUES
    ($q$UPDATE lab.project SET description = 'x' WHERE project_id = 'd0100000-0000-0000-0000-0000000000b2'$q$),
    ($q$UPDATE lab.project SET name = name WHERE project_id = 'd0100000-0000-0000-0000-0000000000b1'$q$),
    ($q$INSERT INTO lab.project (name) VALUES ('lock, new')$q$),
    ($q$INSERT INTO lab.subject (subject_id, project_id) VALUES ('PL-NEW', 'd0100000-0000-0000-0000-0000000000b2')$q$),
    ($q$UPDATE lab.subject SET notes = 'x' WHERE subject_id = 'PL-B'$q$),
    ($q$SELECT lab.fn_rename_subject('PL-C', 'PL-C2')$q$),
    ($q$SELECT lab.fn_set_variable('subject', 'PL-B', 'baseline weight', 72)$q$),
    ($q$SELECT lab.fn_supersede_event('d0100000-0000-0000-0000-0000000000e3', '{"notes": "x"}', '{}')$q$),
    ($q$INSERT INTO lab.event_input (event_id, artifact_id) VALUES ('d0100000-0000-0000-0000-0000000000e4', 'd0100000-0000-0000-0000-0000000000f1')$q$),
    ($q$SELECT lab.fn_tag('event', 'd0100000-0000-0000-0000-0000000000e4', 'topic:pl')$q$),
    ($q$SELECT * FROM lab.fn_record_verification('d0100000-0000-0000-0000-0000000000f1', 'missing')$q$),
    (format('SELECT lab.fn_record_observation(gen_random_uuid(), %L, now(), %L, %L)', :'pl_sf2', 'x', '{"pl depth": "1"}')),
    ($q$SELECT lab.fn_set_entry_note('d0100000-0000-0000-0000-0000000000e8', 'x')$q$),
    -- an entry sent again writes nothing, and is told so
    (format('SELECT lab.fn_record_observation(%L, %L, %L, %L, %L, %L)', 'd0100000-0000-0000-0000-0000000000e7',
            :'pl_sf1', '2026-10-02 12:00-04', 'day 1', '{"pl depth": "1200"}', 'note'));

CREATE FUNCTION pg_temp.pl_wrong(p_locked boolean) RETURNS text LANGUAGE sql AS $$
    SELECT string_agg(x.stmt || ' -> ' || x.got, E'\n')
    FROM (SELECT h.stmt, pg_temp.attempt(h.stmt) AS got,
                 CASE WHEN p_locked THEN 'CLB13 the project is locked, nothing in it can be changed: lock me'
                      ELSE 'ok' END AS want FROM pl_held h
          UNION ALL SELECT o.stmt, pg_temp.attempt(o.stmt), 'ok' FROM pl_open o) x
    WHERE x.got IS DISTINCT FROM x.want
$$;
SELECT pg_temp.assert(x.w IS NULL, 'before the lock everything goes: ' || x.w)
FROM (SELECT pg_temp.pl_wrong(false) AS w) x;
SELECT pg_temp.assert(NOT EXISTS (SELECT 1 FROM lab.project_locked), 'no project is locked until one is');

INSERT INTO lab.project_lock (lock_id, project_id, op, note, set_at, set_by, set_login)
OVERRIDING SYSTEM VALUE
VALUES (1000000, 'd0100000-0000-0000-0000-0000000000b1', 'lock', 'published ', '2001-01-01',
        'd0100000-0000-0000-0000-0000000000a1', 'somebody');
SELECT pg_temp.assert(
    (SELECT count(*) = 1 AND bool_and(l.project_id = 'd0100000-0000-0000-0000-0000000000b1'
            AND l.lock_id <> 1000000 AND l.note = 'published ' AND l.locked_login = session_user
            AND l.locked_by = 'd0100000-0000-0000-0000-0000000000a1'
            AND l.locked_at > now() - interval '1 hour') FROM lab.project_locked l),
    'the lock''s id, time and login are the database''s, its note and person as given');
SELECT pg_temp.assert(x.w IS NULL, 'a locked project is held, and nothing else: ' || x.w)
FROM (SELECT pg_temp.pl_wrong(true) AS w) x;
DO $$
DECLARE v_detail text;
BEGIN
    UPDATE lab.subject SET notes = 'x' WHERE subject_id = 'PL-A';
    RAISE EXCEPTION 'ASSERTION FAILED: not refused';
EXCEPTION WHEN SQLSTATE 'CLB13' THEN
    GET STACKED DIAGNOSTICS v_detail = PG_EXCEPTION_DETAIL;
    PERFORM pg_temp.assert(v_detail ~ '^Locked by Lock Person on \d{4}-\d\d-\d\d: published $',
                           'the refusal says who locked it, when and why: ' || v_detail);
END;
$$;
SELECT pg_temp.expect_error($q$SELECT lab.fn_lock_project('d0100000-0000-0000-0000-0000000000b1')$q$,
    'is locked already');
SELECT pg_temp.expect_error($q$SELECT lab.fn_unlock_project('d0100000-0000-0000-0000-0000000000b2')$q$,
    'is not locked');
SELECT pg_temp.expect_error($q$SELECT lab.fn_lock_project('d0100000-0000-0000-0000-00000000ffff')$q$,
    'does not exist');
SELECT pg_temp.expect_error($q$INSERT INTO lab.project_lock (project_id, op) VALUES
    ('d0100000-0000-0000-0000-0000000000b2', 'hold')$q$, 'project_lock_op_ck');
SELECT pg_temp.expect_error($q$UPDATE lab.project_lock SET op = 'unlock'$q$, 'append-only log');
SELECT pg_temp.expect_error($q$DELETE FROM lab.project_lock$q$, 'append-only log');
SELECT pg_temp.expect_error($q$TRUNCATE lab.project_lock$q$, 'append-only log');

SELECT lab.fn_unlock_project('d0100000-0000-0000-0000-0000000000b1', ' ') \g /dev/null
SELECT pg_temp.assert(
    NOT EXISTS (SELECT 1 FROM lab.project_locked)
    AND (SELECT string_agg(op || ':' || coalesce(note, '-'), ',' ORDER BY lock_id) FROM lab.project_lock)
        = 'lock:published ,unlock:-', 'an unlock is a row, and both stay');
SELECT pg_temp.assert(x.w IS NULL, 'after the lock is removed everything goes again: ' || x.w)
FROM (SELECT pg_temp.pl_wrong(false) AS w) x;

-- ---------------------------------------------------------------------------
-- Client metadata probes
-- ---------------------------------------------------------------------------
-- A client's database driver (MATLAB's Database Toolbox) learns a result's column types by first sending a
-- statement as "SELECT * FROM (<statement>) as temp LIMIT 0". Such a probe
-- around a call of a write function must write nothing.
CREATE TEMP TABLE probe_before AS
SELECT (SELECT count(*) FROM lab.variable_value) AS n_values,
       (SELECT count(*) FROM lab.variable)       AS n_variables,
       (SELECT count(*) FROM lab.tag_assignment) AS n_tags,
       (SELECT count(*) FROM lab.protocol_assignment) AS n_protocol;
SELECT * FROM (SELECT lab.fn_set_variable('subject', 'G2-renamed', 'probe test', 1.0) AS value_id) as temp LIMIT 0;
SELECT * FROM (SELECT 1 AS ok FROM lab.fn_set_variable('subject', 'G2-renamed', 'probe test', 2.0)) as temp LIMIT 0;
SELECT * FROM (SELECT lab.fn_tag('subject', 'G2-renamed', 'topic:probe_test', 'add') AS assignment_id) as temp LIMIT 0;
SELECT * FROM (SELECT lab.fn_assign_protocol('G2-renamed', 'R-NEW-25') AS assignment_id) as temp LIMIT 0;
SELECT pg_temp.assert(
    (SELECT count(*) FROM lab.variable_value) = (SELECT n_values FROM probe_before)
    AND (SELECT count(*) FROM lab.variable) = (SELECT n_variables FROM probe_before)
    AND (SELECT count(*) FROM lab.tag_assignment) = (SELECT n_tags FROM probe_before)
    AND (SELECT count(*) FROM lab.protocol_assignment) = (SELECT n_protocol FROM probe_before),
    'a LIMIT 0 probe around a write function writes nothing');

ROLLBACK;
\echo 'schema_test.sql: all assertions passed'
