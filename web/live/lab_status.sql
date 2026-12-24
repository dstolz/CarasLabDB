-- ============================================================================
-- lab_status.sql — the database's part of the live dashboard's System status
-- panel: WAL archiving and the NAS search.
-- ============================================================================
-- Emits a SINGLE row / SINGLE column of JSON:
--
--   { "computed_at": "...Z",
--     "cluster": { "server_version", "data_checksums": "on"|"off" },
--     "archive": { "mode": "off"|"on"|"always", "timeout": "<archive_timeout>",
--                  "archived_count", "last_archived_wal", "last_archived_time",
--                  "failed_count", "last_failed_wal", "last_failed_time",
--                  "stats_reset" },
--     "scan_directories": [ one row of lab.scan_directory_status per
--                           directory, the columns the panel shows ] }
--
-- cluster is two preset settings any login reads: the server's version and
-- whether the cluster has data checksums (without them a damaged page is
-- read, dumped and copied into a base backup unnoticed). The Backups page
-- shows both as they are.
--
-- archive is current_setting('archive_mode') and current_setting(
-- 'archive_timeout') with the one row of pg_stat_archiver: both are readable
-- by any login, the dashboard's lab_ro login included (pg_stat_archiver is
-- granted to PUBLIC, and neither setting is restricted to superusers). The
-- counts are since stats_reset. The panel judges from them only what they
-- show: archiving is off, it failed after its last success, or nothing has
-- been archived since the reset. Whether archiving keeps up is not judged
-- here (a quiet server archives nothing for hours, archive_timeout or not):
-- the scheduled wal_check task reports that in its status file.
--
-- scan_directories is lab.scan_directory_status, the schedule as
-- lab.fn_scan_status defines it (due, overdue, running): the panel does no
-- interval arithmetic of its own. Ordered as the view orders it. Each row
-- also carries the message its latest run ended with
-- (lab.scan_run_result.message), as the tool wrote it.
--
-- Timestamps are UTC ISO-8601 ("...Z"), as in lab_data.sql. server.py runs
-- this on its own cache (DB_STATUS_CACHE_SECONDS) and adds the result to the
-- payload as status.database; it is kept out of lab_data.sql so that a
-- failure here never takes the whole export down. Standalone:
--   PGTZ=UTC psql -tAXq -v ON_ERROR_STOP=1 -d lab -f web/live/lab_status.sql
-- This file is a single statement.
-- ============================================================================

SELECT json_build_object(
    'computed_at', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
    'cluster', json_build_object(
        'server_version', current_setting('server_version'),
        'data_checksums', current_setting('data_checksums')),
    'archive', (
        SELECT json_build_object(
            'mode',               current_setting('archive_mode'),
            'timeout',            current_setting('archive_timeout'),
            'archived_count',     a.archived_count,
            'last_archived_wal',  a.last_archived_wal,
            'last_archived_time', to_char(a.last_archived_time AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
            'failed_count',       a.failed_count,
            'last_failed_wal',    a.last_failed_wal,
            'last_failed_time',   to_char(a.last_failed_time AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
            'stats_reset',        to_char(a.stats_reset AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'))
        FROM pg_catalog.pg_stat_archiver a),
    'scan_directories', coalesce((
        SELECT json_agg(json_build_object(
            'scan_directory_id',    s.scan_directory_id,
            'storage_root',         s.storage_root,
            'relative_path',        s.relative_path,
            'layout',               s.layout,
            'rig',                  s.rig,
            'mode',                 s.mode,
            'scan_interval_min',    s.scan_interval_min,
            'last_run_id',          s.last_run_id,
            'last_run_command',     s.last_run_command,
            'last_run_started_at',  to_char(s.last_run_started_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            'last_run_outcome',     s.last_run_outcome,
            'last_run_finished_at', to_char(s.last_run_finished_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            'last_run_message',     x.message,
            'last_ok_finished_at',  to_char(s.last_ok_finished_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            'due_at',               to_char(s.due_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            'is_due',               s.is_due,
            'is_overdue',           s.is_overdue,
            'is_running',           s.is_running,
            'n_pending',            s.n_pending,
            'n_held',               s.n_held
        ) ORDER BY s.storage_root, s.relative_path, s.scan_directory_id)
        FROM lab.scan_directory_status s
        LEFT JOIN lab.scan_run_result x ON x.scan_run_id = s.last_run_id
    ), '[]'::json)
) AS lab_status;
