# The directories tools/import_nas_files.py searches for new files, and its
# logs. Methods of CarasLabDB; see client.R.

SCAN_MODES <- c("off", "report", "register")

# Check a directory's search window before anything is sent. Both or
# neither; each a time of day written HH:mm, 00:00 to 23:59, and not the same
# time. Returned trimmed, as the text the time columns are sent. Raises
# CarasLabDB_invalidWindow.
scan_window <- function(start, end) {
  start <- as_text(start, "window_start")
  end <- as_text(end, "window_end")
  if (is.null(start) != is.null(end)) {
    caras_stop("invalidWindow", "Give both window_start and window_end, or neither: the ",
               "window is [start, end) in the directory's time zone.")
  }
  if (is.null(start)) return(list(start = NULL, end = NULL))
  start <- trimws(start)
  end <- trimws(end)
  given <- c(window_start = start, window_end = end)
  for (name in names(given)) {
    if (!grepl("^([01][0-9]|2[0-3]):[0-5][0-9]$", given[[name]])) {
      caras_stop("invalidWindow", name, " must be a time of day written HH:mm, 00:00 to ",
                 "23:59 (got '", given[[name]], "').")
    }
  }
  if (start == end) {
    caras_stop("invalidWindow", "window_start and window_end are both ", start,
               ", which leaves no time to search. For any time of day give neither.")
  }
  list(start = start, end = end)
}

# The layouts a listed directory can have (lab.scan_layout): code, label.
CarasLabDB$set("public", "get_scan_layouts", function() {
  private$select_from("scan_layout", order_by = "code")
})

# Whether this login may add / change listed directories. Returns a list:
# insert (INSERT on lab.scan_directory), update (UPDATE on it) and login (the
# role the answer is for: current_user, whose privileges PostgreSQL checks
# when a statement runs). design_docs/grants.sql withholds both from lab_rw;
# a member reads the list all the same.
CarasLabDB$set("public", "can_edit_scan_directories", function() {
  table <- private$t("scan_directory")
  row <- private$fetch(paste0(
    "SELECT has_table_privilege(current_user, $1, 'INSERT') AS can_insert, ",
    "has_table_privilege(current_user, $2, 'UPDATE') AS can_update, ",
    "current_user::text AS login"), list(table, table))
  list(insert = isTRUE(row$can_insert[1]), update = isTRUE(row$can_update[1]),
       login = row$login[1])
})

# The directories searched for new files, with their schedule. Reads
# lab.scan_directory_status: one row per listed directory, as
# lab.fn_scan_status gives it at the database's now() (due_at, is_due,
# is_overdue, is_running, n_pending, n_held, the latest run ...). The window
# comes back as 'HH:mm' text (window_start_text, window_end_text). No client
# does arithmetic on the schedule. Ordered by storage root name, path and id.
CarasLabDB$set("public", "get_scan_directories", function(scan_directory_id = NULL,
                                                          storage_root_id = NULL, mode = NULL) {
  check_member(mode, SCAN_MODES, "mode")
  private$select_from(
    "scan_directory_status",
    list(scan_directory_id = as_integer(scan_directory_id, "scan_directory_id"),
         storage_root_id = as_integer(storage_root_id, "storage_root_id"),
         mode = as_text(mode, "mode")),
    order_by = "storage_root, relative_path, scan_directory_id")
})

# List a directory to be searched for new files; returns its
# scan_directory_id. Only the schema owner, or a login the owner grants
# INSERT on lab.scan_directory to, may do this (can_edit_scan_directories);
# for anyone else the database refuses it. layout is a code of
# lab.scan_layout; time_zone a name the server knows ("America/New_York");
# scan_interval_min whole minutes between searches; window_start /
# window_end the hours it may be searched as "HH:mm" text, both or neither;
# min_age_min the minutes a group must be seen unchanged; mode "off",
# "report" (the default) or "register".
#
# The window, the mode and the whole-minute numbers are checked here. The
# rest is the database's: a directory equal to or nested with another one of
# the root that is not 'off', an unknown time zone, layout or root.
CarasLabDB$set("public", "add_scan_directory", function(
    storage_root_id, relative_path, layout, time_zone, scan_interval_min,
    window_start = NULL, window_end = NULL, min_age_min = NULL, mode = NULL, rig = NULL,
    pair_with = NULL, notes = NULL, created_by = NULL) {
  check_member(mode, SCAN_MODES, "mode")
  window <- scan_window(window_start, window_end)
  values <- list(
    storage_root_id = required(as_integer(storage_root_id, "storage_root_id"),
                               "storage_root_id"),
    relative_path = required(as_text(relative_path, "relative_path"), "relative_path"),
    layout = required(as_text(layout, "layout"), "layout"),
    time_zone = required(as_text(time_zone, "time_zone"), "time_zone"),
    scan_interval_min = required(as_integer(scan_interval_min, "scan_interval_min",
                                            minimum = 1), "scan_interval_min"))
  # The window goes as text ('01:00'), which the time columns read.
  values <- set_if(values, "window_start", window$start)
  values <- set_if(values, "window_end", window$end)
  values <- set_if(values, "min_age_min", as_integer(min_age_min, "min_age_min", minimum = 0))
  values <- set_if(values, "mode", as_text(mode, "mode"))
  values <- set_if(values, "rig", as_text(rig, "rig"))
  values <- set_if(values, "pair_with", as_integer(pair_with, "pair_with"))
  values <- set_if(values, "notes", as_text(notes, "notes"))
  values <- set_if(values, "created_by", private$by(created_by, "created_by"))
  as.numeric(private$insert_returning("scan_directory", values, "scan_directory_id"))
})

# Change a listed directory in place (lab.row_history records the change).
# Only the arguments supplied are changed. clear = names what to set to NULL,
# any of "window" (both window times: search at any time of day), "rig",
# "pair_with", "notes". Once the directory has been searched, its storage
# root, path, layout and time zone are frozen: the database refuses to change
# them. An id that matches no directory raises
# CarasLabDB_scanDirectoryNotFound.
CarasLabDB$set("public", "update_scan_directory", function(
    scan_directory_id, storage_root_id = NULL, relative_path = NULL, layout = NULL,
    time_zone = NULL, scan_interval_min = NULL, window_start = NULL, window_end = NULL,
    min_age_min = NULL, mode = NULL, rig = NULL, pair_with = NULL, notes = NULL,
    clear = NULL) {
  check_member(mode, SCAN_MODES, "mode")
  window <- scan_window(window_start, window_end)
  clearable <- c("window", "rig", "pair_with", "notes")
  to_clear <- unique(clear %||% character())
  if (!is.character(to_clear) || anyNA(to_clear) || !all(to_clear %in% clearable)) {
    invalid("clear must name columns from: ", paste(clearable, collapse = ", "), ".")
  }
  columns <- unlist(lapply(to_clear, function(name) {
    if (name == "window") c("window_start", "window_end") else name
  }))

  values <- list()
  values <- set_if(values, "storage_root_id", as_integer(storage_root_id, "storage_root_id"))
  values <- set_if(values, "relative_path", as_text(relative_path, "relative_path"))
  values <- set_if(values, "layout", as_text(layout, "layout"))
  values <- set_if(values, "time_zone", as_text(time_zone, "time_zone"))
  values <- set_if(values, "scan_interval_min",
                   as_integer(scan_interval_min, "scan_interval_min", minimum = 1))
  values <- set_if(values, "window_start", window$start)
  values <- set_if(values, "window_end", window$end)
  values <- set_if(values, "min_age_min", as_integer(min_age_min, "min_age_min", minimum = 0))
  values <- set_if(values, "mode", as_text(mode, "mode"))
  values <- set_if(values, "rig", as_text(rig, "rig"))
  values <- set_if(values, "pair_with", as_integer(pair_with, "pair_with"))
  values <- set_if(values, "notes", as_text(notes, "notes"))
  values <- apply_clear(values, columns,
                        c("window_start", "window_end", "rig", "pair_with", "notes"))
  scan_directory_id <- required(as_integer(scan_directory_id, "scan_directory_id"),
                                "scan_directory_id")
  changed <- private$update("scan_directory", values, "scan_directory_id", scan_directory_id)
  if (identical(as.integer(changed), 0L)) {
    caras_stop("scanDirectoryNotFound", "No scan directory with id ",
               number_text(scan_directory_id), ".")
  }
  invisible(NULL)
})

# The runs of the directory search, each with its result, newest first.
# Reads lab.scan_run (one row when a run of one directory starts) with its
# lab.scan_run_result (one row when it ends). has_result says whether the run
# has ended; is_running that it has no result yet and started less than 24
# hours ago; the result columns are NA for a run that has none. details is
# JSON text. limit caps the number of rows (default 100; NULL or 0 = no cap).
CarasLabDB$set("public", "get_scan_runs", function(scan_directory_id = NULL, limit = 100) {
  bound <- binder()
  where <- ""
  if (is_provided(scan_directory_id)) {
    where <- paste0(" WHERE r.scan_directory_id = ",
                    bound$add(as_integer(scan_directory_id, "scan_directory_id")))
  }
  sql <- paste0(
    "SELECT r.scan_run_id, r.scan_directory_id, r.command, r.mode, r.due_at, ",
    "r.started_at, r.tool_version, r.host, r.run_login, ",
    "(x.scan_run_id IS NOT NULL) AS has_result, ",
    "(x.scan_run_id IS NULL AND r.started_at > now() - make_interval(mins => 24 * 60)) ",
    "AS is_running, ",
    "x.finished_at, x.outcome, x.files_listed, x.files_unchanged, x.files_pending, ",
    "x.files_registered, x.files_known, x.files_held, x.files_ignored, x.files_cleared, ",
    "x.groups_registered, x.groups_waiting, x.groups_held, x.bytes_read, x.message, ",
    "x.details::text AS details FROM ", private$t("scan_run"), " r LEFT JOIN ",
    private$t("scan_run_result"), " x ON x.scan_run_id = r.scan_run_id", where,
    " ORDER BY r.scan_run_id DESC")
  limit <- as_integer(limit, "limit", minimum = 0)
  if (!is.null(limit) && limit > 0) sql <- paste0(sql, " LIMIT ", number_text(limit))
  private$fetch(sql, bound$values())
})

# The scan memory: what the directory search last saw of each file. With
# latest_per_file = TRUE (the default) reads lab.scan_file_latest: one row
# per (storage root, path), its latest row. With FALSE reads the whole log,
# lab.scan_file. status is 'pending', 'registered', 'known', 'held' or
# 'cleared'; reason_code and reason say why a file is held. path_prefix keeps
# paths that start with that text, compared exactly. mtime_ns comes back as
# text: it is a whole number of nanoseconds that a double cannot hold
# exactly. Ordered by storage root, path and scan_file_id.
CarasLabDB$set("public", "get_scan_files", function(
    storage_root_id = NULL, path_prefix = NULL, status = NULL, scan_run_id = NULL,
    latest_per_file = TRUE) {
  check_member(status, c("pending", "registered", "known", "held", "cleared"), "status")
  bound <- binder()
  clauses <- character()
  if (is_provided(storage_root_id)) {
    clauses <- c(clauses, paste0("f.storage_root_id = ",
                                 bound$add(as_integer(storage_root_id, "storage_root_id"))))
  }
  if (is_provided(path_prefix)) {
    # starts_with, never LIKE: '_' and '%' are ordinary characters in a path.
    clauses <- c(clauses, paste0("starts_with(f.relative_path, ",
                                 bound$text(as_text(path_prefix, "path_prefix")), ")"))
  }
  if (is_provided(status)) {
    clauses <- c(clauses, paste0("f.status = ", bound$text(status)))
  }
  if (is_provided(scan_run_id)) {
    clauses <- c(clauses, paste0("f.scan_run_id = ",
                                 bound$add(as_integer(scan_run_id, "scan_run_id"))))
  }
  latest <- flag_or(latest_per_file, "latest_per_file", TRUE)
  source <- private$t(if (latest) "scan_file_latest" else "scan_file")
  where <- if (length(clauses)) paste0(" WHERE ", paste(clauses, collapse = " AND ")) else ""
  private$fetch(paste0(
    "SELECT f.scan_file_id, f.scan_run_id, f.storage_root_id, f.relative_path, ",
    "f.size_bytes, f.mtime_ns::text AS mtime_ns, f.group_key, f.status, f.reason_code, ",
    "f.reason, f.artifact_id, r.scan_directory_id, r.started_at AS seen_at FROM ", source,
    " f JOIN ", private$t("scan_run"), " r ON r.scan_run_id = f.scan_run_id", where,
    " ORDER BY f.storage_root_id, f.relative_path, f.scan_file_id"), bound$values())
})
