#' Read and write the Caras Lab metadata database (schema `lab`) from R
#'
#' The R counterpart of the MATLAB class `@CarasLabDB` and of the Python
#' client: the same methods under snake_case names (`addRecordingEvent` is
#' `add_recording_event`, `SubjectId=` is `subject_id =`), the same SQL, the
#' same write paths (`lab.fn_tag`, `lab.fn_set_variable`, `lab.fn_retract`,
#' supersede for corrections). See `design_docs/python-r-clients.md` in the
#' repository for the guide and the full list of methods.
#'
#' @section Connection:
#' `user`, `password`, `host`, `port` and `dbname` are passed to libpq
#' through RPostgres; one that is not given comes from the `PG*` environment
#' variables, the password also from the password file (`~/.pgpass`), so a
#' script need not hold it. `dbname` falls back to `PGDATABASE` and then to
#' `"lab"`. Every lab member connects with a login of their own.
#' `connection =` takes an open DBI connection instead, which must not be
#' inside a transaction. `connect_timeout`, `statement_timeout` and
#' `lock_timeout` are in seconds; `time_zone` is the zone timestamps are
#' shown in (default: this computer's).
#'
#' @section The current person:
#' `person_id`, `person_email` or `person_name` names the person written to
#' `recorded_by` / `created_by`; with none of them it is the person the
#' database login is mapped to (`lab.person.db_login`). When that is nobody
#' either, a warning (`CarasLabDB_noCurrentPerson`) says rows will be written
#' with a NULL `recorded_by`; the database still stamps the login.
#'
#' @section Reading:
#' The `get_*` methods return a data frame. By default they read the
#' `*_active` views (rows neither superseded nor retracted); pass
#' `active_only = FALSE`, or construct with `use_active_views = FALSE`, for
#' full history. A uuid is its text, a jsonb value its JSON text
#' (`jsonlite::fromJSON` parses it), a timestamp a `POSIXct`, `numeric` and
#' `bigint` columns doubles.
#'
#' @section Writing:
#' A number is sent as the shortest decimal that reads back as the same
#' double (71.9 is stored as 71.9). A timestamp is a `POSIXct`, sent with
#' microseconds. A jsonb value is a list (encoded by this package) or
#' [json_text()] (sent as written); an empty `list()` is the empty object.
#' `NULL` and `NA` mean "not given": the column is left to its default. Text
#' is not taken for a timestamp, nor a fraction for a whole-number column.
#'
#' @section Errors:
#' This client raises conditions of class `CarasLabDBError` and
#' `CarasLabDB_<identifier>` (`CarasLabDB_eventNotFound`,
#' `CarasLabDB_invalidValue`, `CarasLabDB_idConflict`, ...; the MATLAB
#' identifiers). What the database refuses reaches the caller as the driver's
#' error with the database's message.
#'
#' @examples
#' \dontrun{
#' db <- CarasLabDB$new(host = "nas-main.lab", dbname = "lab", user = "jdoe")
#' pid <- db$add_project(name = "Gerbil AC plasticity")
#' db$add_subject(subject_id = "G-0421", project_id = pid, sex = "M")
#' sid <- db$add_session(subject_id = "G-0421", label = "2026-07-02_pen1",
#'                       storage_root_id = 1, relative_path = "G-0421/2026-07-02_pen1")
#' eid <- db$add_recording_event(subject_id = "G-0421", session_id = sid,
#'                               occurred_at = Sys.time(), sample_rate_hz = 30000,
#'                               n_channels = 64)
#' out <- db$add_artifact_from_file("/mnt/data/G-0421/2026-07-02_pen1/raw.dat",
#'                                  produced_by_event_id = eid, storage_root_id = 1,
#'                                  root_path = "/mnt/data", role = "raw")
#' files <- db$get_artifacts(subject_id = "G-0421")
#' db$disconnect()
#' }
#' @export
CarasLabDB <- R6::R6Class(
  "CarasLabDB",
  cloneable = FALSE,
  public = list(
    #' @field connection The DBI connection.
    connection = NULL,
    #' @field schema The PostgreSQL schema that owns the tables.
    schema = "lab",
    #' @field use_active_views Whether reads default to the `*_active` views.
    use_active_views = TRUE,
    #' @field schema_version `max(lab.schema_version.version)`; `NA` if none.
    schema_version = NA_real_,
    #' @field current_person_id The person written to the provenance columns; `NA` if none.
    current_person_id = NA_character_,
    #' @field schema_version_expected The schema version this client is written for.
    schema_version_expected = 1,

    #' @description Connect. See the sections above for the arguments.
    #' @param user,password,host,port,dbname Connection settings (libpq).
    #' @param schema The schema that owns the tables.
    #' @param person_id,person_email,person_name The current person.
    #' @param use_active_views Default for `active_only`.
    #' @param allow_schema_mismatch Warn instead of failing on another schema version.
    #' @param time_zone The zone timestamps are shown in.
    #' @param connect_timeout,statement_timeout,lock_timeout Seconds.
    #' @param connection An open DBI connection to use instead of opening one.
    initialize = function(user = NULL, password = NULL, host = NULL, port = NULL,
                          dbname = NULL, schema = "lab", person_id = NULL,
                          person_email = NULL, person_name = NULL, use_active_views = TRUE,
                          allow_schema_mismatch = FALSE, time_zone = NULL,
                          connect_timeout = NULL, statement_timeout = NULL,
                          lock_timeout = NULL, connection = NULL) {
      # The schema name is the one identifier that comes from a caller and
      # is put into every statement, so it is held to a plain lower-case
      # identifier before it is ever used.
      if (!is.character(schema) || length(schema) != 1L || is.na(schema) ||
            !grepl(IDENTIFIER_RE, schema)) {
        caras_stop("invalidSchema", "schema must be a plain lower-case identifier ",
                   "(a-z, 0-9 and _, not starting with a digit).")
      }
      self$schema <- schema
      self$use_active_views <- flag_or(use_active_views, "use_active_views", TRUE)

      if (!is.null(connection)) {
        self$connection <- connection
        private$owns_connection <- FALSE
      } else {
        database <- dbname %||% Sys.getenv("PGDATABASE", "")
        if (!nzchar(database)) database <- "lab"     # libpq would use the login's name
        zone <- time_zone %||% Sys.timezone()
        if (is.null(zone) || is.na(zone) || !nzchar(zone)) zone <- "UTC"
        args <- list(drv = RPostgres::Postgres(), dbname = database, bigint = "numeric",
                     timezone = "UTC", timezone_out = zone)
        for (name in c("user", "password", "host", "port", "connect_timeout")) {
          value <- get(name, inherits = FALSE)
          if (!is.null(value)) args[[name]] <- value
        }
        self$connection <- do.call(DBI::dbConnect, args)
        private$owns_connection <- TRUE
      }

      ok <- FALSE
      on.exit(if (!ok && private$owns_connection) {
        # A refused construction (schema version, unknown person) must not
        # leave behind a connection this object opened.
        try(DBI::dbDisconnect(self$connection), silent = TRUE)
      }, add = TRUE)
      private$init_session(isTRUE(allow_schema_mismatch))
      private$set_timeouts(statement_timeout, lock_timeout)
      self$current_person_id <- private$resolve_person(person_id, person_email, person_name)
      ok <- TRUE
      private$warn_no_person()
      invisible(self)
    },

    #' @description `TRUE` if the connection is open.
    is_open = function() {
      if (is.null(self$connection) || private$closed) return(FALSE)
      if (isTRUE(tryCatch(DBI::dbIsValid(self$connection), error = function(e) FALSE))) {
        return(TRUE)
      }
      # Not every driver answers dbIsValid; a statement that reaches the
      # server does.
      isTRUE(tryCatch(nrow(private$fetch("SELECT 1 AS alive")) == 1L,
                      error = function(e) FALSE))
    },

    #' @description Close the database connection.
    disconnect = function() {
      if (self$is_open()) DBI::dbDisconnect(self$connection)
      private$closed <- TRUE
      invisible(NULL)
    },

    #' @description Change the current person. With no argument: the person
    #'   the database login is mapped to.
    #' @param person_id,person_email,person_name One of them, or none.
    set_person = function(person_id = NULL, person_email = NULL, person_name = NULL) {
      self$current_person_id <- private$resolve_person(person_id, person_email, person_name)
      private$warn_no_person()
      invisible(self$current_person_id)
    },

    #' @description Execute one row-returning statement; a data frame.
    #' @param sql The statement, with `$1`, `$2`, ... for parameters.
    #' @param params The parameters, bound by the driver (never paste a
    #'   value into the text).
    run_query = function(sql, params = NULL) {
      private$fetch(sql, private$given(params))
    },

    #' @description Execute one statement that returns no rows.
    #' @param sql,params As for `run_query`.
    run_command = function(sql, params = NULL) {
      invisible(private$run(sql, private$given(params)))
    },

    #' @description Execute one row-returning statement inside a READ ONLY
    #'   transaction that is always rolled back: any write in it is refused
    #'   by the database, and it may run for at most 60 seconds. The path
    #'   for SQL typed by a person. It stops writes on this connection's
    #'   transaction, not a statement that opens a connection of its own;
    #'   the durable boundary is a login that holds SELECT only.
    #' @param sql,params As for `run_query`.
    run_read_only_query = function(sql, params = NULL) {
      if (private$in_transaction || private$foreign_transaction()) {
        # The rollback below would discard the caller's uncommitted work.
        caras_stop("transactionInProgress", "Another transaction is in progress on this ",
                   "connection. Commit or roll it back first.")
      }
      private$in_transaction <- TRUE
      on.exit({
        private$in_transaction <- FALSE
        try(private$run("ROLLBACK"), silent = TRUE)
      }, add = TRUE)
      private$run("BEGIN TRANSACTION READ ONLY")
      private$run("SET LOCAL statement_timeout = '60s'")
      rows <- private$fetch(sql, private$given(params))
      # Both settings last only as long as the transaction they were made
      # in; if the statement ended it, this says so.
      state <- private$fetch("SELECT current_setting('transaction_read_only') AS read_only")
      if (!same_text(state$read_only[1], "on")) {
        caras_stop("notReadOnly", "The statement did not run inside the read-only ",
                   "transaction, so its result is withheld. Anything it changed has ",
                   "been rolled back.")
      }
      rows
    },

    #' @description A one-line summary.
    #' @param ... Ignored.
    print = function(...) {
      cat("<CarasLabDB> schema ", self$schema, ", version ", self$schema_version,
          ", person ", self$current_person_id, if (self$is_open()) " (open)" else " (closed)",
          "\n", sep = "")
      invisible(self)
    }
  ),

  private = list(
    owns_connection = TRUE,
    in_transaction = FALSE,
    probes = 0,
    closed = FALSE,

    finalize = function() {
      # Closes the connection only if this object opened it.
      if (isTRUE(private$owns_connection)) try(self$disconnect(), silent = TRUE)
    },

    # Schema-qualified identifier: t("event") is "lab.event".
    t = function(name) paste0(self$schema, ".", name),

    # Whether a read is of the *_active views: active_only, or when it is
    # not given (NULL or NA) the client's use_active_views.
    active = function(active_only) {
      flag_or(active_only, "active_only", self$use_active_views)
    },

    # A driver that does not know the uuid and jsonb types says so with a
    # warning per column; the values are read as text all the same.
    quiet = function(expr) {
      withCallingHandlers(expr, warning = function(w) {
        if (grepl("unrecognized PostgreSQL field type", conditionMessage(w), fixed = TRUE)) {
          invokeRestart("muffleWarning")
        }
      })
    },

    send = function(sender, sql, params) {
      # The text first: where a caller builds it while binding its
      # parameters, the parameters are complete only once it exists.
      force(sql)
      if (!length(params)) return(private$quiet(sender(self$connection, sql)))
      params <- unname(as.list(params))
      if (!inherits(self$connection, "PqConnection")) {
        # A driver without dbBind takes the parameters with the statement.
        return(private$quiet(sender(self$connection, sql, params = params)))
      }
      # RPostgres: prepare, then bind. Binding is what executes the
      # statement, and when the database refuses it there the result object
      # has to be cleared here, because the caller never receives it. Left
      # open, it makes the next statement on the connection warn "Closing
      # open result set, cancelling previous query".
      result <- sender(self$connection, sql)
      bound <- FALSE
      on.exit(if (!bound) try(DBI::dbClearResult(result), silent = TRUE), add = TRUE)
      DBI::dbBind(result, params)
      bound <- TRUE
      result
    },

    # The parameters a caller gave to run_query / run_command, as the text
    # this client sends for each value (a number with the digits that read
    # back as the same double, a date-time with microseconds and its
    # offset); NULL and NA are SQL NULL. The statement supplies the casts.
    given = function(params) {
      if (!length(params)) return(NULL)
      lapply(unname(as.list(params)), function(value) {
        bound <- bind_value(value, "a parameter")
        if (!is.null(bound)) return(bound$text)
        if (!inherits(self$connection, "PqConnection")) {
          invalid("This connection's driver cannot bind NULL as a parameter; ",
                  "write NULL in the statement.")
        }
        NA_character_
      })
    },

    # One statement that returns rows (a read, or a write with RETURNING).
    fetch = function(sql, params = NULL) {
      result <- private$send(DBI::dbSendQuery, sql, params)
      on.exit(DBI::dbClearResult(result), add = TRUE)
      private$tidy(private$quiet(DBI::dbFetch(result, n = -1)))
    },

    # One statement that returns nothing; the number of rows it affected.
    run = function(sql, params = NULL) {
      result <- private$send(DBI::dbSendStatement, sql, params)
      on.exit(DBI::dbClearResult(result), add = TRUE)
      DBI::dbGetRowsAffected(result)
    },

    # Columns as plain R types, whatever the driver marks them with: text
    # the driver tags with the PostgreSQL type (jsonb, an array) as plain
    # character, a time of day as "HH:MM:SS" text.
    tidy = function(rows) {
      rows <- as.data.frame(rows, stringsAsFactors = FALSE)
      for (j in seq_along(rows)) {
        column <- rows[[j]]
        if (inherits(column, "difftime")) {
          seconds <- as.numeric(column, units = "secs")
          text <- sprintf("%02d:%02d:%02d", as.integer(seconds %/% 3600),
                          as.integer((seconds %% 3600) %/% 60), as.integer(seconds %% 60))
          text[is.na(seconds)] <- NA_character_
          rows[[j]] <- text
        } else if (inherits(column, "integer64")) {
          # A connection handed over may read bigint as integer64; this
          # client's own connections read it as double, and so does this.
          rows[[j]] <- as.double(column)
        } else if (is.character(column) && !identical(class(column), "character")) {
          rows[[j]] <- as.character(unclass(column))
        }
      }
      rows
    },

    # Whether the connection is inside a transaction this object did not
    # open. A setting made "local" lasts as long as the transaction it is
    # made in: outside one that is the statement itself, so only inside a
    # transaction is it still there for the next statement. (Comparing
    # transaction_timestamp() with statement_timestamp() does not work: a
    # prepared statement's Bind and Execute each count as a statement.)
    foreign_transaction = function() {
      if (private$owns_connection) return(FALSE)
      private$probes <- private$probes + 1
      marker <- paste0("probe-", Sys.getpid(), "-", private$probes)
      private$fetch("SELECT set_config('caraslabdb.probe', $1, true) AS value", list(marker))
      found <- private$fetch("SELECT current_setting('caraslabdb.probe', true) AS value")
      same_text(found$value[1], marker)
    },

    # Run CODE() as one transaction: committed on success, rolled back on
    # error or interrupt. Every write of more than one statement goes
    # through here, so none of them can commit half its rows. Inside a
    # transaction of this object CODE() simply joins it.
    transact = function(code) {
      if (private$in_transaction) return(code())
      if (private$foreign_transaction()) {
        # The commit below would commit somebody else's uncommitted work.
        caras_stop("transactionInProgress", "Another transaction is in progress on this ",
                   "connection. Commit or roll it back first.")
      }
      # Registered before BEGIN is sent, so that an error or an interrupt at
      # any point from here on leaves no transaction open and no flag set.
      committed <- FALSE
      private$in_transaction <- TRUE
      on.exit({
        private$in_transaction <- FALSE
        if (!committed) try(private$run("ROLLBACK"), silent = TRUE)
      }, add = TRUE)
      private$run("BEGIN")
      out <- code()
      private$run("COMMIT")
      committed <- TRUE
      out
    },

    # Column names and placeholders of a column -> value list.
    columns = function(values, bound) {
      names <- names(values)
      if (length(values) && (is.null(names) || any(names == ""))) {
        invalid("Columns must be named.")
      }
      placeholders <- character(length(values))
      for (i in seq_along(values)) {
        check_identifier(names[i], "A column")
        placeholders[i] <- bound$add(values[[i]], names[i])
      }
      list(names = names, placeholders = placeholders)
    },

    # INSERT one row from a column -> value list. With returning =, the
    # value of that column in the new row (NULL when the statement inserted
    # nothing, e.g. ON CONFLICT DO NOTHING).
    insert = function(table, values, returning = NULL, suffix = "") {
      bound <- binder()
      cols <- private$columns(values, bound)
      sql <- if (length(cols$names)) {
        paste0("INSERT INTO ", private$t(table), " (", paste(cols$names, collapse = ", "),
               ") VALUES (", paste(cols$placeholders, collapse = ", "), ")", suffix)
      } else {
        paste0("INSERT INTO ", private$t(table), " DEFAULT VALUES", suffix)
      }
      if (is.null(returning)) {
        private$run(sql, bound$values())
        return(invisible(NULL))
      }
      rows <- private$fetch(paste0(sql, " RETURNING ", returning), bound$values())
      if (nrow(rows)) rows[[returning]][1] else NULL
    },

    insert_returning = function(table, values, returning) {
      out <- private$insert(table, values, returning = returning)
      if (is.null(out)) {
        caras_stop("insertFailed", "Insert into ", private$t(table), " returned no rows.")
      }
      out
    },

    # UPDATE the row whose KEY_COLUMN is KEY_VALUE; the number of rows
    # changed. NA, with a warning, when VALUES is empty and nothing was
    # sent: reporting success for a call that changed nothing is how a
    # caller ends up believing an edit was saved when it was not.
    update = function(table, values, key_column, key_value) {
      if (!length(values)) {
        caras_warn("nothingToUpdate", "No columns were supplied; ", private$t(table),
                   " was not changed.")
        return(NA_integer_)
      }
      bound <- binder()
      cols <- private$columns(values, bound)
      assignments <- paste(paste0(cols$names, " = ", cols$placeholders), collapse = ", ")
      key <- bound$add(key_value, key_column)
      rows <- private$fetch(
        paste0("UPDATE ", private$t(table), " SET ", assignments, " WHERE ", key_column,
               " = ", key, " RETURNING ", key_column), bound$values())
      nrow(rows)
    },

    # A WHERE clause of ANDed equality tests from a column -> value list,
    # plus clauses this package built (EXTRA, already bound through BOUND).
    where = function(filters, bound, extra = character()) {
      clauses <- extra
      for (name in names(filters)) {
        value <- filters[[name]]
        if (is_provided(value)) clauses <- c(clauses, paste0(name, " = ", bound$add(value, name)))
      }
      if (!length(clauses)) return("")
      paste0(" WHERE ", paste(clauses, collapse = " AND "))
    },

    # SELECT * FROM table with equality filters, ORDER BY and LIMIT.
    # order_by and extra are built by this package, never from a caller's
    # text. Every getter passes an order_by whose columns together are
    # unique, so the order is total and a limit returns the same rows on
    # every call.
    select_from = function(table, filters = list(), order_by, limit = NULL,
                           bound = binder(), extra = character()) {
      sql <- paste0("SELECT * FROM ", private$t(table), private$where(filters, bound, extra),
                    " ORDER BY ", order_by)
      limit <- as_integer(limit, "limit", minimum = 0)
      if (!is.null(limit) && limit > 0) sql <- paste0(sql, " LIMIT ", number_text(limit))
      private$fetch(sql, bound$values())
    },

    # Rows as lists of exact text values (NULL = SQL NULL), ordered by
    # ID_COLUMN. Each column comes back as the text PostgreSQL itself prints
    # for it (jsonb_each_text(to_jsonb(row))): numeric with its stored digits
    # and scale, timestamptz as ISO 8601 with an explicit offset, jsonb as
    # its JSON text, '' distinct from NULL. Bound again as parameters those
    # strings are cast into the same column types, so a value carried
    # forward by a correction is stored exactly as it was. WHERE refers to
    # the row as alias r and to the id as $1.
    rows_as_text = function(table, where, id, id_column) {
      found <- private$fetch(
        paste0("SELECT r.", id_column, "::text AS row_id, j.key, j.value FROM ",
               private$t(table), " r CROSS JOIN LATERAL jsonb_each_text(to_jsonb(r)) j WHERE ",
               where, " ORDER BY r.", id_column, ", j.key"), list(id))
      rows <- list()
      for (row_id in unique(found$row_id)) {
        part <- found[found$row_id == row_id, , drop = FALSE]
        row <- list()
        for (i in seq_len(nrow(part))) {
          value <- part$value[i]
          row[part$key[i]] <- list(if (is.na(value)) NULL else as_stored(value))
        }
        rows[[length(rows) + 1L]] <- row
      }
      rows
    },

    # ------------------------------------------------------------------
    # Session and person
    # ------------------------------------------------------------------
    init_session = function(allow_mismatch) {
      # The first pre-launch schema had no schema_version table. Probe for
      # it rather than letting the SELECT fail.
      present <- private$fetch("SELECT to_regclass($1) IS NOT NULL AS present",
                               list(private$t("schema_version")))$present[1]
      self$schema_version <- NA_real_
      if (isTRUE(present)) {
        self$schema_version <- as.numeric(private$fetch(
          paste0("SELECT max(version) AS v FROM ", private$t("schema_version")))$v[1])
      }
      if (!isTRUE(self$schema_version == self$schema_version_expected)) {
        found <- if (is.na(self$schema_version)) {
          "unknown (no schema_version table: a pre-launch prototype)"
        } else {
          number_text(self$schema_version)
        }
        message <- paste0(
          "Database schema version is ", found, "; this client is written for version ",
          number_text(self$schema_version_expected), ". Upgrade the database with the ",
          "scripts in design_docs/migrations/, or use a matching client.")
        if (allow_mismatch) {
          caras_warn("schemaVersionMismatch", message)
        } else {
          # The table and column names of the expected version are
          # hard-coded throughout this client, so against any other version
          # a write can fail half-way or land in the wrong column.
          caras_stop("schemaVersionMismatch", message,
                     " (Pass allow_schema_mismatch = TRUE to connect anyway.)")
        }
      }
    },

    # statement_timeout / lock_timeout of the session, in seconds (0 = no limit).
    set_timeouts = function(statement_seconds, lock_seconds) {
      settings <- list(statement_timeout = statement_seconds, lock_timeout = lock_seconds)
      for (name in names(settings)) {
        seconds <- settings[[name]]
        if (is.null(seconds)) next
        if (!is.numeric(seconds) || length(seconds) != 1L || is.na(seconds) || seconds < 0) {
          invalid(name, " must be a number of seconds, zero or more.")
        }
        private$fetch("SELECT set_config($1, $2, false) AS value",
                      list(name, number_text(round(1000 * seconds))))
      }
    },

    # A person_id from an id, an email or a full name; else the login's person.
    resolve_person = function(person_id, email, name) {
      person_id <- check_uuid(person_id, "person_id")
      email <- as_text(email, "person_email")
      name <- as_text(name, "person_name")
      person <- private$t("person")
      if (!is.null(person_id)) {
        # Checked now: an id that names no one would otherwise surface only
        # as a foreign-key error on the first insert.
        found <- private$fetch(
          paste0("SELECT person_id::text AS person_id FROM ", person, " WHERE person_id = $1"),
          list(person_id))
        if (!nrow(found)) caras_stop("personNotFound", "No person with id ", person_id, ".")
        return(found$person_id[1])
      }
      if (!is.null(email)) {
        # Case-insensitive, like the unique index on lower(email).
        found <- private$fetch(
          paste0("SELECT person_id::text AS person_id FROM ", person,
                 " WHERE lower(email) = lower($1) ORDER BY person_id LIMIT 2"), list(email))
      } else if (!is.null(name)) {
        found <- private$fetch(
          paste0("SELECT person_id::text AS person_id FROM ", person,
                 " WHERE full_name = $1 ORDER BY person_id LIMIT 2"), list(name))
      } else {
        return(private$login_person())
      }
      if (!nrow(found)) {
        caras_stop("personNotFound", "No person matches the supplied identity.")
      }
      if (nrow(found) > 1L) {
        caras_stop("personAmbiguous", "More than one person matches the supplied identity. ",
                   "Use person_email = or person_id =, which are unique.")
      }
      found$person_id[1]
    },

    # The person the connected database login is mapped to (lab.person.db_login).
    login_person = function() {
      if (!isTRUE(self$schema_version >= 1)) return(NA_character_)
      found <- private$fetch(paste0("SELECT ", private$t("fn_current_person"),
                                    "()::text AS person_id"))
      if (!nrow(found) || is.na(found$person_id[1])) NA_character_ else found$person_id[1]
    },

    warn_no_person = function() {
      if (is.na(self$current_person_id)) {
        caras_warn(
          "noCurrentPerson",
          "No current person: no person_email =, person_id = or person_name = was given and ",
          "this database login is not mapped to a lab person (lab.person.db_login). Rows ",
          "will be written with a NULL recorded_by / created_by; the database still records ",
          "the login. Name a person, call set_person, or ask the database administrator to ",
          "map the login.")
      }
    },

    # A created_by / recorded_by value: the one given, else the current
    # person (NULL when there is none).
    by = function(provided, what = "person") {
      provided <- check_uuid(provided, what)
      if (!is.null(provided)) return(provided)
      if (is.na(self$current_person_id)) NULL else self$current_person_id
    },

    # ------------------------------------------------------------------
    # Tag filters (shared by the getters)
    # ------------------------------------------------------------------
    # A text[] parameter; no token is NULL, which the tag functions read as
    # "no constraint".
    text_array = function(tokens, bound) {
      if (!length(tokens)) return("NULL::text[]")
      bound$text(array_literal(tokens), "::text[]")
    },

    # Refuse a tag filter that cannot mean what it says.
    # lab.fn_tag_match treats an unknown token as "nothing carries it", so a
    # typo is silent: not_tags = "qc:fial" excludes nothing and returns the
    # failed recordings. lab.fn_tag_filter_problems reports a namespace that
    # does not exist, one whose tags cannot be put on KIND, and a tag that
    # is not registered.
    check_tag_filter = function(kind, tokens) {
      tokens <- unique(tokens)
      if (!length(tokens)) return(invisible(NULL))
      found <- private$fetch(
        paste0("SELECT token, problem FROM ", private$t("fn_tag_filter_problems"),
               "($1, $2::text[])"), list(kind, array_literal(tokens)))
      if (nrow(found)) {
        caras_stop("tagFilterProblem", "The tag filter cannot match ", kind,
                   " rows as written:\n  ",
                   paste(paste0(found$token, ": ", found$problem), collapse = "\n  "),
                   "\nCorrect the tag, or see get_tags / get_tag_namespaces for the vocabulary.")
      }
      invisible(NULL)
    },

    # The lab.fn_tag_match clause for tags / any_tags / not_tags (none: no clause).
    tag_where = function(kind, tags, any_tags, not_tags, bound) {
      pk <- ENTITY_PK[[check_kind(kind)]]
      groups <- list(tag_tokens(tags), tag_tokens(any_tags), tag_tokens(not_tags))
      if (!any(lengths(groups) > 0L)) return(character())
      private$check_tag_filter(kind, unlist(groups))
      kind_placeholder <- bound$text(kind)
      arrays <- vapply(groups, function(g) private$text_array(g, bound), character(1))
      paste0(private$t("fn_tag_match"), "(", kind_placeholder, ", ", pk, "::text, ",
             paste(arrays, collapse = ", "), ")")
    }
  )
)
