# Helpers of the tests that need a database.
#
# Those tests are skipped unless CARASLABDB_TEST_DB names a scratch database
# that already has design_docs/schema.sql and design_docs/grants.sql applied;
# the rest of the connection comes from the PG* environment:
#
#   createdb lab_rclient
#   psql -X -q -v ON_ERROR_STOP=1 -d lab_rclient -f design_docs/schema.sql -f design_docs/grants.sql
#   CARASLABDB_TEST_DB=lab_rclient Rscript -e 'testthat::test_local("r/caraslabdb")'
#
# The tests commit what they write (each makes its own person, storage root,
# project, subject and session under random names), so give them a database
# of their own. The login must be a superuser: one test creates a throw-away
# login in lab_rw and drops it again.
#
# CARASLABDB_TEST_DRIVER=RPostgreSQL runs them through a connection opened by
# the RPostgreSQL package and handed to the client (connection =), for
# computers where RPostgres is not installed. CI uses RPostgres.

test_db <- Sys.getenv("CARASLABDB_TEST_DB", "")
other_driver <- identical(Sys.getenv("CARASLABDB_TEST_DRIVER", ""), "RPostgreSQL")

skip_without_db <- function() {
  testthat::skip_if(!nzchar(test_db), "CARASLABDB_TEST_DB not set")
}

# A client on the test database, disconnected when the calling test ends.
# Warnings are left to the caller.
new_client <- function(..., user = NULL, password = NULL, .env = parent.frame()) {
  if (other_driver) {
    args <- list(drv = RPostgreSQL::PostgreSQL(), dbname = test_db)
    if (!is.null(user)) {
      args$user <- user
      args$password <- password
    }
    connection <- do.call(DBI::dbConnect, args)
    withr::defer(try(DBI::dbDisconnect(connection), silent = TRUE), envir = .env)
    return(CarasLabDB$new(connection = connection, ...))
  }
  client <- CarasLabDB$new(dbname = test_db, user = user, password = password, ...)
  withr::defer(client$disconnect(), envir = .env)
  client
}

# The same, with the "no current person" warning (expected here) muffled.
connect <- function(..., .env = parent.frame()) {
  withCallingHandlers(new_client(..., .env = .env), CarasLabDB_noCurrentPerson = function(w) {
    invokeRestart("muffleWarning")
  })
}

uniq <- function(prefix = "") {
  paste0(prefix, paste(sample(c(letters, 0:9), 10, replace = TRUE), collapse = ""))
}

new_id <- function() {
  hex <- sample(c(0:9, letters[1:6]), 32, replace = TRUE)
  hex[13] <- "4"
  hex[17] <- sample(c("8", "9", "a", "b"), 1)
  text <- paste(hex, collapse = "")
  paste(substring(text, c(1, 9, 13, 17, 21), c(8, 12, 16, 20, 32)), collapse = "-")
}

sha <- function(text) digest::digest(text, algo = "sha256", serialize = FALSE)

# A time on 2026-07-<day>, New York.
when <- function(hour = 10, minute = 0, micro = 0, day = 2) {
  as.POSIXct(sprintf("2026-07-%02d %02d:%02d:00", day, hour, minute),
             tz = "America/New_York") + micro / 1e6
}

same_instant <- function(a, b) {
  length(a) == length(b) && all(abs(as.numeric(a) - as.numeric(b)) < 1e-6)
}

# An error of this client with the given identifier.
expect_caras <- function(object, identifier) {
  testthat::expect_error(object, class = paste0("CarasLabDB_", identifier))
}

# An error the database raised: not one of this client's.
expect_db_error <- function(object, pattern = NULL) {
  caught <- tryCatch({
    force(object)
    NULL
  }, error = function(e) e)
  testthat::expect_true(inherits(caught, "error"), info = "the database refused it")
  testthat::expect_false(inherits(caught, "CarasLabDBError"))
  if (!is.null(pattern) && inherits(caught, "error")) {
    testthat::expect_match(conditionMessage(caught), pattern)
  }
  invisible(caught)
}

# One test's own rows: a person (the current one), a root, a project, a
# subject and a session.
new_world <- function(.env = parent.frame()) {
  db <- connect(.env = .env)
  w <- list(db = db)
  w$person <- db$add_person(full_name = paste("Tester", uniq()),
                            email = paste0(uniq("t"), "@lab.test"))
  db$set_person(person_id = w$person)
  w$root <- db$add_storage_root(name = uniq("root-"))
  w$project <- db$add_project(name = uniq("project-"))
  w$subject <- uniq("G-")
  db$add_subject(subject_id = w$subject, project_id = w$project,
                 species_code = "meriones_unguiculatus", sex = "F")
  w$session <- db$add_session(subject_id = w$subject, label = "s1", storage_root_id = w$root,
                              relative_path = paste0(w$subject, "/s1"))
  w$recording <- function(...) {
    args <- utils::modifyList(
      list(subject_id = w$subject, session_id = w$session, occurred_at = when(),
           acquisition_system_code = "intan_rhx", sample_rate_hz = 30000, n_channels = 64),
      list(...))
    do.call(db$add_recording_event, args)
  }
  w$analysis <- function(...) {
    args <- utils::modifyList(
      list(subject_id = w$subject, session_id = w$session, occurred_at = when(11),
           pipeline_name = "kilosort4", status = "succeeded"), list(...))
    do.call(db$add_analysis_event, args)
  }
  w$artifact <- function(event_id, name, content = NULL, ...) {
    args <- utils::modifyList(
      list(produced_by_event_id = event_id, storage_root_id = w$root,
           relative_path = paste0(w$subject, "/s1/", name),
           checksum = sha(content %||% paste0(w$subject, name)), session_id = w$session),
      list(...))
    do.call(db$add_artifact, args)
  }
  # One value, as the text the database prints for it.
  w$text <- function(sql, ...) db$run_query(sql, list(...))$v[1]
  w$count <- function(table) db$run_query(paste0("SELECT count(*) AS v FROM lab.", table))$v[1]
  w
}
