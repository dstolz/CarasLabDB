# The client against a real database (see helper-db.R for how to run these).

# ---------------------------------------------------------------------------
# Connection, schema version, the current person
# ---------------------------------------------------------------------------

test_that("it connects and reads the schema version", {
  skip_without_db()
  db <- connect()
  expect_true(db$is_open())
  expect_equal(db$schema_version, db$schema_version_expected)
  expect_equal(db$run_query("SELECT $1::int + 1 AS n", list(41))$n, 42)
  # NA is "not given": the default, TRUE, and not FALSE.
  expect_true(connect(use_active_views = NA)$use_active_views)
  expect_false(connect(use_active_views = FALSE)$use_active_views)
  db$disconnect()
  expect_false(db$is_open())
  expect_caras(CarasLabDB$new(dbname = test_db, schema = "lab; DROP SCHEMA lab"),
               "invalidSchema")
})

test_that("the current person is resolved, or the lack of one is said", {
  skip_without_db()
  db <- connect()
  name <- paste("Dana", uniq())
  email <- paste0(uniq("Dana."), "@Lab.Test")
  person <- db$add_person(full_name = name, email = email)
  expect_no_warning(by_email <- new_client(person_email = toupper(email)))
  expect_equal(by_email$current_person_id, person)
  expect_equal(connect(person_name = name)$current_person_id, person)
  expect_equal(connect(person_id = toupper(person))$current_person_id, person)
  expect_caras(connect(person_email = "nobody@lab.test"), "personNotFound")
  expect_caras(connect(person_id = new_id()), "personNotFound")
  db$add_person(full_name = name)
  expect_caras(connect(person_name = name), "personAmbiguous")
  expect_warning(nobody <- new_client(), class = "CarasLabDB_noCurrentPerson")
  expect_true(is.na(nobody$current_person_id))
  expect_equal(db$get_persons(email = tolower(email))$person_id, person)
  expect_caras(by_email$set_person(person_name = name), "personAmbiguous")
})

test_that("a login mapped to a person needs to name nobody, and lab_rw has its limits", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  login <- uniq("rtest_")
  person <- db$add_person(full_name = paste("Mapped", login))
  db$run_command(paste0("CREATE ROLE ", login, " LOGIN PASSWORD 'pw-", login,
                        "' IN ROLE lab_rw"))
  withr::defer({
    db$run_command("UPDATE lab.person SET db_login = NULL WHERE person_id = $1", list(person))
    db$run_command(paste0("REVOKE ALL ON DATABASE ", test_db, " FROM ", login))
    db$run_command(paste0("DROP ROLE ", login))
  })
  db$run_command("UPDATE lab.person SET db_login = $1 WHERE person_id = $2",
                 list(login, person))
  expect_no_warning(member <- new_client(user = login, password = paste0("pw-", login)))
  expect_equal(member$current_person_id, person)
  event <- member$add_husbandry_event(subject_id = w$subject, occurred_at = when(),
                                      measure = "weight", weight_g = 70)
  row <- member$get_events(event_id = event)
  expect_equal(row$recorded_by, person)
  expect_equal(row$recorded_login, login)

  # lab_rw may read the list of directories to search, not change it.
  expect_equal(member$can_edit_scan_directories(),
               list(insert = FALSE, update = FALSE, login = login))
  expect_db_error(member$add_scan_directory(
    storage_root_id = w$root, relative_path = "rig1/x", layout = "epsych",
    time_zone = "America/New_York", scan_interval_min = 60), "permission denied")
  expect_s3_class(member$get_scan_directories(), "data.frame")
})

test_that("another schema version is refused", {
  skip_without_db()
  Other <- R6::R6Class("Other", inherit = CarasLabDB, cloneable = FALSE,
                       public = list(schema_version_expected = 999))
  make <- function(...) {
    if (other_driver) {
      connection <- DBI::dbConnect(RPostgreSQL::PostgreSQL(), dbname = test_db)
      withr::defer(try(DBI::dbDisconnect(connection), silent = TRUE), envir = parent.frame())
      Other$new(connection = connection, ...)
    } else {
      Other$new(dbname = test_db, ...)
    }
  }
  expect_caras(make(), "schemaVersionMismatch")
  caught <- character()
  client <- withCallingHandlers(make(allow_schema_mismatch = TRUE), warning = function(w) {
    caught <<- c(caught, class(w)[1])
    invokeRestart("muffleWarning")
  })
  expect_true("CarasLabDB_schemaVersionMismatch" %in% caught)
  client$disconnect()
})

test_that("timeouts are set for the session", {
  skip_without_db()
  db <- connect(statement_timeout = 2.5, lock_timeout = 0)
  expect_equal(db$run_query("SHOW statement_timeout")$statement_timeout, "2500ms")
  expect_equal(db$run_query("SHOW lock_timeout")$lock_timeout, "0")
  expect_caras(connect(statement_timeout = -1), "invalidValue")
})

# ---------------------------------------------------------------------------
# Reference tables, projects, subjects, sessions
# ---------------------------------------------------------------------------

test_that("reference tables are written and read", {
  skip_without_db()
  db <- connect()
  code <- uniq("sp_")
  expect_equal(db$add_species(code = code, common_name = "Test species"), code)
  expect_true(code %in% db$get_species()$code)
  probe <- db$add_probe(manufacturer = "NeuroNexus", model = "A1x32", n_channels = 32,
                        geometry = list(pitch_um = 50, shanks = I(1)))
  row <- db$get_probes(probe_id = probe)
  expect_equal(row$n_channels, 32)
  expect_equal(jsonlite::fromJSON(row$geometry), list(shanks = 1L, pitch_um = 50L))
  expect_true(is.na(db$get_probes(probe_id = db$add_probe())$model))
  name <- uniq("pipe-")
  pipeline <- db$add_pipeline(name = name, repo_url = "https://example.org/repo")
  expect_equal(db$get_pipelines(name = name)$pipeline_id, pipeline)
  role <- uniq("role_")
  db$add_artifact_role(code = role, label = "A role")
  system <- uniq("sys_")
  db$add_acquisition_system(code = system, label = "A system")
  expect_true(role %in% db$get_artifact_roles()$code)
  expect_true(system %in% db$get_acquisition_systems()$code)
  expect_true("observation" %in% db$get_event_types()$code)
  expect_equal(names(db$get_storage_roots())[1:2], c("root_id", "name"))
  expect_caras(db$add_species(code = code, common_name = NULL), "invalidValue")
})

test_that("projects, members and documents", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  project <- db$get_projects(project_id = w$project)
  expect_equal(project$created_by, w$person)
  expect_true(project$is_active)
  other <- db$add_project(name = uniq("project-"), started_on = as.Date("2026-01-02"),
                          is_active = FALSE)
  expect_equal(db$get_projects(project_id = other)$started_on, as.Date("2026-01-02"))
  expect_false(other %in% db$get_projects(is_active = TRUE)$project_id)
  db$add_project_member(project_id = w$project, person_id = w$person, role = "lead")
  expect_equal(db$get_project_members(project_id = w$project)$role, "lead")
  link <- db$add_project_artifact(project_id = w$project, title = "Protocol", kind = "url",
                                  uri = "https://example.org/protocol")
  document <- db$add_project_artifact(project_id = w$project, title = "Notes",
                                      storage_root_id = w$root, relative_path = "notes.docx")
  expect_setequal(db$get_project_artifacts(project_id = w$project)$project_artifact_id,
                  c(link, document))
  expect_equal(db$get_project_artifacts(project_id = w$project, kind = "url")$title, "Protocol")
  expect_caras(db$add_project_artifact(project_id = w$project, title = "x", kind = "pdf"),
               "invalidValue")
  expect_db_error(db$add_project_artifact(project_id = w$project, title = "x", kind = "url"))
})

test_that("projects, their people and their documents are edited in place", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  name <- uniq("project-")
  pid <- db$add_project(name = name, description = "first", protocol_ids = "R-JAN-25-03",
                        notes = "pilot", started_on = as.Date("2026-01-05"))
  row <- db$get_projects(project_id = pid)
  expect_equal(c(row$protocol_ids, row$notes), c("R-JAN-25-03", "pilot"))

  db$update_project(pid, name = paste(name, "b"), protocol_ids = "R-JAN-25-03, IBC-1187",
                    is_active = FALSE, clear = c("notes", "started_on"))
  row <- db$get_projects(project_id = pid)
  expect_equal(c(row$name, row$protocol_ids, row$description),
               c(paste(name, "b"), "R-JAN-25-03, IBC-1187", "first"))
  expect_false(row$is_active)
  expect_true(is.na(row$notes) && is.na(row$started_on))
  expect_caras(db$update_project(pid, notes = "x", clear = "notes"), "clearAndSet")
  expect_caras(db$update_project(pid, clear = "name"), "invalidValue")
  expect_caras(db$update_project(pid, name = "  "), "invalidValue")
  expect_caras(db$update_project(new_id(), notes = "x"), "projectNotFound")
  expect_warning(db$update_project(pid), class = "CarasLabDB_nothingToUpdate")

  # People: add, change the role, clear it, remove.
  db$add_project_member(project_id = pid, person_id = w$person, role = "experimenter")
  db$update_project_member(project_id = pid, person_id = w$person, role = "lead")
  expect_equal(db$get_project_members(project_id = pid)$role, "lead")
  db$update_project_member(project_id = pid, person_id = w$person, role = " ")
  expect_true(is.na(db$get_project_members(project_id = pid)$role))
  db$remove_project_member(project_id = pid, person_id = w$person)
  expect_equal(nrow(db$get_project_members(project_id = pid)), 0L)
  expect_caras(db$remove_project_member(project_id = pid, person_id = w$person),
               "projectMemberNotFound")
  expect_caras(db$update_project_member(project_id = pid, person_id = w$person, role = "lead"),
               "projectMemberNotFound")
  expect_caras(db$remove_project_member(project_id = pid, person_id = NULL), "invalidValue")

  # Documents: a link becomes a file on lab storage.
  aid <- db$add_project_artifact(project_id = pid, title = "Surgery log", kind = "google_sheet",
                                 uri = "https://docs.google.com/spreadsheets/d/x")
  db$update_project_artifact(aid, title = "Surgery log 2026",
                             description = "one row per surgery")
  db$update_project_artifact(aid, kind = "file", storage_root_id = w$root,
                             relative_path = "surgery-log.xlsx", clear = "uri")
  row <- db$get_project_artifacts(project_artifact_id = aid)
  expect_equal(c(row$title, row$kind, row$relative_path),
               c("Surgery log 2026", "file", "surgery-log.xlsx"))
  expect_true(is.na(row$uri))
  expect_db_error(db$update_project_artifact(aid, kind = "url"))
  expect_caras(db$update_project_artifact(aid, kind = "pdf"), "invalidValue")
  db$remove_project_artifact(aid)
  expect_equal(nrow(db$get_project_artifacts(project_id = pid)), 0L)
  expect_caras(db$remove_project_artifact(aid), "projectArtifactNotFound")
  expect_caras(db$update_project_artifact(aid, title = "x"), "projectArtifactNotFound")

  # What was removed is kept in the history the database keeps.
  removed <- db$run_query(paste0(
    "SELECT table_name FROM lab.row_history WHERE operation = 'DELETE' AND ",
    "(row_key->>'project_id' = $1 OR row_key->>'project_artifact_id' = $2) ",
    "ORDER BY table_name"), list(pid, aid))
  expect_equal(removed$table_name, c("project_artifact", "project_member"))
})

test_that("a project's badge is the text the database stores", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  svg <- db$get_project_badge(w$project)
  expect_identical(svg, w$text("SELECT svg AS v FROM lab.project_badge WHERE project_id = $1",
                               w$project))
  expect_identical(svg, w$text(paste("SELECT lab.fn_project_badge_svg(project_id, design_no) AS v",
                                     "FROM lab.project_badge WHERE project_id = $1"), w$project))
  expect_true(startsWith(svg, "<svg ") && endsWith(svg, "</svg>"))
  path <- tempfile(fileext = ".svg")
  writeBin(charToRaw("an older file"), path)
  expect_identical(db$get_project_badge(toupper(w$project), file = path), svg)
  expect_identical(readBin(path, "raw", file.size(path)), charToRaw(enc2utf8(svg)))
  expect_caras(db$get_project_badge(new_id()), "projectNotFound")
  expect_caras(db$get_project_badge("not a uuid"), "invalidValue")
  expect_caras(db$get_project_badge(NULL), "invalidValue")
})

test_that("subjects and sessions are added and edited in place", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  subject <- db$get_subjects(subject_id = w$subject)
  expect_equal(subject$sex, "F")
  expect_true(is.na(subject$date_of_birth))
  db$update_subject(w$subject, strain = "Long-Evans", date_of_birth = "2026-01-05",
                    notes = "re-typed", sex = "M")
  subject <- db$get_subjects(subject_id = w$subject)
  expect_equal(c(subject$strain, subject$sex, subject$notes), c("Long-Evans", "M", "re-typed"))
  expect_equal(subject$date_of_birth, as.Date("2026-01-05"))
  db$update_subject(w$subject, clear = c("notes", "date_of_birth"))
  subject <- db$get_subjects(subject_id = w$subject)
  expect_true(is.na(subject$notes) && is.na(subject$date_of_birth))
  expect_equal(subject$strain, "Long-Evans")
  expect_caras(db$update_subject(w$subject, notes = "x", clear = "notes"), "clearAndSet")
  expect_caras(db$update_subject(w$subject, clear = "project_id"), "invalidValue")
  expect_caras(db$update_subject(w$subject, sex = "X"), "invalidValue")
  expect_caras(db$update_subject("no-such-animal", strain = "x"), "subjectNotFound")
  expect_warning(db$update_subject(w$subject), class = "CarasLabDB_nothingToUpdate")
  # The change is in the history the database keeps.
  expect_equal(w$text(paste0("SELECT count(*) AS v FROM lab.row_history WHERE table_name = ",
                             "'subject' AND row_key->>'subject_id' = $1"), w$subject), 2)

  minted <- new_id()
  session <- db$add_session(session_id = toupper(minted), subject_id = w$subject, label = "s2",
                            storage_root_id = w$root,
                            relative_path = paste0(w$subject, "/s2"), started_at = when(9),
                            ended_at = when(10), rig = "rig-A")
  expect_equal(session, minted)
  db$update_session(session, rig = "rig-B", notes = "moved")
  db$update_session(session, clear = "ended_at")
  row <- db$get_sessions(session_id = session)
  expect_equal(c(row$rig, row$notes), c("rig-B", "moved"))
  expect_true(is.na(row$ended_at))
  expect_true(same_instant(row$started_at, when(9)))
  expect_equal(db$get_sessions(subject_id = w$subject)$label, c("s1", "s2"))
  expect_equal(db$get_sessions(storage_root_id = w$root,
                               relative_path = paste0(w$subject, "/s2"))$session_id, session)
  expect_caras(db$update_session(new_id(), rig = "x"), "sessionNotFound")
  expect_caras(db$add_subject(subject_id = uniq("G-"), project_id = w$project, sex = "male"),
               "invalidValue")
})

# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

test_that("every event type writes its base and detail row", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  probe <- db$add_probe(model = "A1x32")
  litter <- uniq("L-")       # a birth's litter is a row of lab.litter
  db$run_command("INSERT INTO lab.litter (litter_id) VALUES ($1)", list(litter))
  made <- c(
    birth = db$add_birth_event(subject_id = w$subject, occurred_at = when(), litter_id = litter,
                               birth_weight_g = 4.2),
    surgery = db$add_surgery_event(subject_id = w$subject, occurred_at = when(),
                                   procedure = "craniotomy", hemisphere = "R",
                                   stereotax_ap_mm = -4.2, surgeon_id = w$person,
                                   probe_id = probe),
    recording = db$add_recording_event(subject_id = w$subject, occurred_at = when(),
                                       session_id = w$session, modality = "ephys",
                                       sample_rate_hz = 30000, n_channels = 64,
                                       duration_s = 1800.5, probe_id = probe,
                                       hardware_config = list(gain = 0.195)),
    behavior = db$add_behavior_event(subject_id = w$subject, occurred_at = when(),
                                     task = "2AFC", trials_completed = 240, performance = 0.78),
    husbandry = db$add_husbandry_event(subject_id = w$subject, occurred_at = when(),
                                       measure = "weight", weight_g = 72.4),
    endpoint = db$add_endpoint_event(subject_id = w$subject, occurred_at = when(),
                                     method = "perfusion", tissue_collected = TRUE),
    histology = db$add_histology_event(subject_id = w$subject, occurred_at = when(),
                                       technique = "immunostain", stain = "DAPI"),
    analysis = db$add_analysis_event(subject_id = w$subject, occurred_at = when(),
                                     pipeline_name = "kilosort4", code_version = "v4.0.1",
                                     parameters = list(Th = c(9, 3)), started_at = when(10),
                                     finished_at = when(11), status = "succeeded"))
  for (event_type in names(made)) {
    row <- db$get_event_detail(event_id = made[[event_type]])
    expect_equal(nrow(row), 1)
    expect_equal(names(row)[1:2], c("event_id", "event_type"))
    expect_equal(row$event_type, event_type)
    expect_equal(row$recorded_by, w$person)
    expect_true(same_instant(row$occurred_at, when()))
    expect_true(nzchar(row$recorded_login))
  }
  expect_equal(db$get_event_detail(event_id = made[["surgery"]])$stereotax_ap_mm, -4.2)
  expect_true(db$get_event_detail(event_id = made[["endpoint"]])$tissue_collected)
  expect_equal(db$get_event_detail(event_id = made[["analysis"]])$parameters, '{"Th": [9, 3]}')
  expect_equal(db$get_event_detail(event_id = made[["recording"]])$hardware_config,
               '{"gain": 0.195}')

  events <- db$get_events(subject_id = w$subject)
  expect_setequal(events$event_id, unname(made))
  expect_equal(db$get_events(subject_id = w$subject, event_type = "birth")$event_id,
               made[["birth"]])
  expect_equal(nrow(db$get_events(subject_id = w$subject, limit = 3)), 3)
  expect_equal(db$get_events(session_id = w$session)$event_id, made[["recording"]])
  full <- db$get_events(subject_id = w$subject, active_only = FALSE)
  expect_true(all(c("superseded_by", "is_current", "is_retracted") %in% names(full)))

  expect_caras(db$add_surgery_event(subject_id = w$subject, occurred_at = when(),
                                    hemisphere = "left"), "invalidValue")
  expect_caras(db$add_surgery_event(subject_id = w$subject, occurred_at = when(),
                                    surgeon_id = "not-a-uuid"), "invalidValue")
  expect_caras(db$add_recording_event(subject_id = w$subject, occurred_at = when(),
                                      session_id = w$session, n_channels = 64.5),
               "invalidValue")
  expect_caras(db$add_husbandry_event(subject_id = w$subject, measure = "weight",
                                      occurred_at = "2026-07-02 10:00"), "invalidValue")
  expect_caras(db$get_event_detail(event_id = new_id()), "eventNotFound")
  # The database's own rule: a recording needs a session.
  expect_db_error(db$add_recording_event(subject_id = w$subject, occurred_at = when()),
                  "session")
})

test_that("values are stored exactly as given", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  moment <- when(10, 30, 123456)
  event <- db$add_husbandry_event(subject_id = w$subject, occurred_at = moment,
                                  measure = "weight", weight_g = 71.9, water_ml = 0.1 + 0.2,
                                  attributes = json_text('{"scale": "B", "tare": 0.1000}'))
  detail <- "FROM lab.husbandry_event WHERE event_id = $1"
  expect_equal(w$text(paste("SELECT weight_g::text AS v", detail), event), "71.9")
  expect_equal(w$text(paste("SELECT water_ml::text AS v", detail), event),
               "0.30000000000000004")
  expect_equal(w$text(paste0("SELECT to_char(occurred_at AT TIME ZONE 'UTC', ",
                             "'YYYY-MM-DD HH24:MI:SS.US') AS v FROM lab.event ",
                             "WHERE event_id = $1"), event), "2026-07-02 14:30:00.123456")
  expect_equal(w$text("SELECT attributes::text AS v FROM lab.event WHERE event_id = $1", event),
               '{"tare": 0.1000, "scale": "B"}')
  row <- db$get_event_detail(event_id = event)
  expect_equal(row$weight_g, 71.9)
  expect_true(same_instant(row$occurred_at, moment))
  expect_equal(row$attributes, '{"tare": 0.1000, "scale": "B"}')
  # A timestamp read back and written again keeps its microseconds.
  again <- db$add_husbandry_event(subject_id = w$subject, occurred_at = row$occurred_at,
                                  measure = "weight", weight_g = 70)
  expect_equal(w$text(paste0("SELECT to_char(occurred_at AT TIME ZONE 'UTC', ",
                             "'YYYY-MM-DD HH24:MI:SS.US') AS v FROM lab.event ",
                             "WHERE event_id = $1"), again), "2026-07-02 14:30:00.123456")
  # A whole number is stored as one.
  expect_equal(w$text(paste("SELECT weight_g::text AS v", detail), again), "70")
})

test_that("the database reads a number's text as the double it was", {
  skip_without_db()
  db <- connect()
  # The bits of the double PostgreSQL makes of the text this client sends.
  bits_stored <- function(x) {
    db$run_query("SELECT encode(float8send($1::float8), 'hex') AS v", list(x))$v[1]
  }
  # The first four are doubles for which R's as.numeric() takes a shorter
  # text back that PostgreSQL reads as the neighbouring double.
  for (bits in c("401df00615680000", "41b2628e324788be", "371a41a5bb685298",
                 "6a89d03359bffa98", "44b52d02c7e14af6", "436ed2208d7c9890",
                 "4051f9999999999a", "3fd3333333333334", "0010000000000000",
                 "7fefffffffffffff", "0000000000000001", "c35dedc9cd614ab8")) {
    x <- readBin(as.raw(strtoi(substring(bits, seq(1, 15, 2), seq(2, 16, 2)), 16L)),
                 "double", n = 1, size = 8, endian = "big")
    expect_equal(bits_stored(x), bits)
  }
})

test_that("an empty list is the empty JSON object", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  event <- w$analysis(environment = list(), attributes = list())
  detail <- "FROM lab.analysis_event WHERE event_id = $1"
  expect_equal(w$text(paste("SELECT environment::text AS v", detail), event), "{}")
  expect_equal(w$text("SELECT attributes::text AS v FROM lab.event WHERE event_id = $1", event),
               "{}")
  # Not given at all, the column is left to the database.
  plain <- w$analysis()
  expect_true(w$text(paste("SELECT environment IS NULL AS v", detail), plain))
  # In a correction it empties the column; NA sets it to NULL.
  filled <- w$analysis(parameters = list(fs = 30000), environment = list(host = "rig1"))
  emptied <- db$supersede_event(filled, detail_overrides = list(parameters = list(),
                                                                environment = NA))
  expect_equal(w$text(paste("SELECT parameters::text AS v", detail), emptied), "{}")
  expect_true(w$text(paste("SELECT environment IS NULL AS v", detail), emptied))
})

test_that("an event is written whole or not at all", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  minted <- new_id()
  expect_equal(db$add_behavior_event(event_id = minted, subject_id = w$subject,
                                     occurred_at = when(), task = "2AFC"), minted)
  expect_db_error(db$add_behavior_event(event_id = minted, subject_id = w$subject,
                                        occurred_at = when(), task = "2AFC"))
  expect_caras(db$add_behavior_event(event_id = "abc", subject_id = w$subject,
                                     occurred_at = when()), "invalidValue")
  before <- w$count("event")
  # The detail row is refused: the base row must not stay.
  expect_db_error(db$add_husbandry_event(subject_id = w$subject, occurred_at = when(),
                                         measure = "weight", weight_g = -1))
  expect_caras(db$add_husbandry_event(subject_id = w$subject, occurred_at = when(),
                                      measure = "weight", weight_g = Inf), "nonFiniteValue")
  expect_equal(w$count("event"), before)
  # The connection is not left inside a transaction.
  db$update_subject(w$subject, notes = "still writable")
  expect_equal(connect()$get_subjects(subject_id = w$subject)$notes, "still writable")
})

test_that("a sheet of husbandry readings is one transaction", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  second <- uniq("G-")
  db$add_subject(subject_id = second, project_id = w$project)
  sheet <- data.frame(subject_id = c(w$subject, second, second), weight_g = c(71.9, NA, NaN),
                      water_ml = c(NA, NA, 2.5), health_status = c(NA, NA, " "),
                      notes = c(NA, NA, "thin"), ignored = 1:3)
  ids <- db$add_husbandry_batch(sheet, occurred_at = when(8), notes = "week 3")
  expect_true(is.na(ids[2]) && !is.na(ids[1]) && !is.na(ids[3]))
  first <- db$get_event_detail(event_id = ids[1])
  third <- db$get_event_detail(event_id = ids[3])
  expect_equal(c(first$weight_g, first$notes, first$measure), c("71.9", "week 3", "weight"))
  expect_true(is.na(third$weight_g) && is.na(third$health_status))
  expect_equal(c(third$water_ml, third$notes), c("2.5", "thin"))
  expect_true(same_instant(first$occurred_at, when(8)))
  expect_equal(first$recorded_by, w$person)
  expect_equal(db$get_subject_current(subject_id = w$subject)$latest_weight_g, 71.9)

  before <- w$count("event")
  # All or none.
  expect_db_error(db$add_husbandry_batch(data.frame(
    subject_id = c(w$subject, "no-such-animal"), weight_g = c(70, 70))))
  bad <- tryCatch(db$add_husbandry_batch(data.frame(
    subject_id = c(w$subject, second, second), weight_g = c(70, 0, -3))), error = function(e) e)
  expect_s3_class(bad, "CarasLabDB_invalidValue")
  expect_match(conditionMessage(bad), "Row(s) 2, 3 ", fixed = TRUE)
  for (sheet in list(data.frame(weight_g = 70), data.frame(subject_id = w$subject),
                     data.frame(subject_id = NA_character_, weight_g = 70),
                     data.frame(subject_id = w$subject, water_ml = -1),
                     data.frame(subject_id = w$subject, weight_g = "70"))) {
    expect_caras(db$add_husbandry_batch(sheet), "invalidValue")
  }
  expect_caras(db$add_husbandry_batch(list(subject_id = w$subject)), "invalidValue")
  expect_equal(w$count("event"), before)
  expect_equal(db$add_husbandry_batch(data.frame(subject_id = character(),
                                                 weight_g = numeric())), character())
  expect_equal(db$add_husbandry_batch(data.frame(subject_id = w$subject, weight_g = NA_real_)),
               NA_character_)
})

# ---------------------------------------------------------------------------
# Artifacts, verification, lineage
# ---------------------------------------------------------------------------

test_that("artifacts are registered and found", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  recording <- w$recording()
  checksum <- sha(paste("raw bytes of", w$subject))
  path <- paste0(w$subject, "/s1/raw_100%.dat")
  artifact <- db$add_artifact(produced_by_event_id = recording, storage_root_id = w$root,
                              relative_path = path,
                              checksum = paste0("  ", toupper(checksum), " "), role = "raw",
                              format = "dat", size_bytes = 12000000000,
                              session_id = w$session, attributes = list(channels = 64))
  row <- db$get_artifacts(artifact_id = artifact)
  expect_equal(c(row$checksum, row$subject_id, row$created_by, row$checksum_algo),
               c(checksum, w$subject, w$person, "sha256"))
  expect_equal(row$size_bytes, 12000000000)
  expect_equal(row$attributes, '{"channels": 64}')
  other <- w$artifact(recording, "raw_100x.dat")
  expect_equal(db$get_artifacts(checksum = paste0(toupper(checksum), "  "))$artifact_id,
               artifact)
  expect_setequal(db$get_artifacts(produced_by_event_id = recording)$artifact_id,
                  c(artifact, other))
  # '%' and '_' in a prefix are ordinary characters.
  expect_equal(db$get_artifacts(storage_root_id = w$root,
                                path_prefix = paste0(w$subject, "/s1/raw_100%"))$artifact_id,
               artifact)
  expect_equal(db$get_artifacts(storage_root_id = w$root, relative_path = path, role = "raw",
                                subject_id = w$subject, session_id = w$session,
                                limit = 5)$artifact_id, artifact)
  expect_caras(db$get_artifacts(present_only = TRUE, active_only = FALSE), "invalidValue")
  expect_caras(w$artifact(recording, "x.dat", checksum_algo = "crc32"), "invalidValue")
  expect_caras(w$artifact(recording, "x.dat", size_bytes = -1), "invalidValue")
  expect_db_error(w$artifact(recording, "y.dat", checksum = "abc123"))   # truncated
  expect_db_error(db$add_artifact(produced_by_event_id = recording, storage_root_id = w$root,
                                  relative_path = "/abs/raw.dat", checksum = sha("z")))
})

test_that("a file is registered from its path", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  mount <- file.path(withr::local_tempdir(), "mount")
  folder <- file.path(mount, w$subject, "s1")
  dir.create(folder, recursive = TRUE)
  path <- file.path(folder, "Raw.DAT")
  writeBin(charToRaw("abc"), path)
  recording <- w$recording()
  minted <- new_id()
  out <- db$add_artifact_from_file(path, produced_by_event_id = recording,
                                   storage_root_id = w$root, root_path = mount, role = "raw",
                                   session_id = w$session, artifact_id = minted)
  expect_equal(out, list(
    artifact_id = minted,
    checksum = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    checksum_algo = "sha256", size_bytes = 3,
    relative_path = paste0(w$subject, "/s1/Raw.DAT")))
  row <- db$get_artifacts(artifact_id = minted)
  expect_equal(c(row$format, row$relative_path, row$role),
               c("dat", out$relative_path, "raw"))
  expect_equal(row$size_bytes, 3)
  before <- nrow(db$get_artifacts(produced_by_event_id = recording))
  elsewhere <- file.path(dirname(mount), "elsewhere")
  dir.create(elsewhere)
  expect_caras(db$add_artifact_from_file(path, produced_by_event_id = recording,
                                         storage_root_id = w$root, root_path = elsewhere),
               "fileNotUnderRoot")
  expect_caras(db$add_artifact_from_file(file.path(folder, "missing.dat"),
                                         produced_by_event_id = recording,
                                         storage_root_id = w$root, root_path = mount),
               "fileNotFound")
  expect_equal(nrow(db$get_artifacts(produced_by_event_id = recording)), before)
})

test_that("provenance edges and lineage", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  recording <- w$recording()
  raw <- w$artifact(recording, "raw.dat", role = "raw")
  analysis <- w$analysis()
  expect_true(db$add_event_input(event_id = analysis, artifact_id = raw, role = "raw"))
  expect_false(db$add_event_input(event_id = analysis, artifact_id = raw, if_exists = "skip"))
  expect_db_error(db$add_event_input(event_id = analysis, artifact_id = raw))
  spikes <- w$artifact(analysis, "spikes.npy", role = "spikes")
  edges <- db$get_event_inputs(event_id = analysis)
  expect_equal(c(edges$artifact_id, edges$role), c(raw, "raw"))

  up <- db$artifact_lineage(spikes)
  expect_equal(names(up), c("depth", "event_id", "artifact_id"))
  expect_setequal(paste(up$depth, up$artifact_id), paste(c(0, 1), c(spikes, raw)))
  expect_setequal(up$event_id, c(analysis, recording))
  down <- db$artifact_lineage(raw, direction = "down")
  expect_setequal(paste(down$depth, down$artifact_id), paste(c(0, 1), c(raw, spikes)))
  expect_equal(unique(db$get_provenance_edges(to_id = spikes)$edge_type), "produces")
  expect_equal(db$get_provenance_edges(from_id = raw, edge_type = "consumes")$to_id, analysis)
  expect_caras(db$artifact_lineage(raw, direction = "sideways"), "invalidValue")

  # A correction of the recording: lineage follows it by default.
  corrected <- db$supersede_event(recording, detail_overrides = list(n_channels = 32))
  current_raw <- db$get_artifacts(produced_by_event_id = corrected)$artifact_id
  followed <- db$artifact_lineage(spikes)
  expect_true(corrected %in% followed$event_id && current_raw %in% followed$artifact_id)
  as_recorded <- db$artifact_lineage(spikes, follow_corrections = FALSE)
  expect_true(recording %in% as_recorded$event_id && raw %in% as_recorded$artifact_id)
})

test_that("verifications belong to the file", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  artifact <- w$artifact(w$recording(), "raw.dat")
  checksum <- db$get_artifacts(artifact_id = artifact)$checksum
  first <- db$add_artifact_verification(artifact_id = artifact, status = "ok",
                                        observed_checksum = checksum, verified_at = when(12))
  expect_type(first, "double")
  successor <- db$supersede_artifact(artifact, overrides = list(role = "raw"))
  second <- db$add_artifact_verification(artifact_id = successor, status = "mismatch",
                                         observed_checksum = sha("other"))
  expect_equal(db$get_artifact_verifications(artifact_id = successor)$verification_id, second)
  by_file <- db$get_artifact_verifications(artifact_id = successor, by_file = TRUE)
  expect_setequal(by_file$verification_id, c(first, second))
  expect_equal(unique(by_file$verified_by), w$person)
  expect_caras(db$add_artifact_verification(artifact_id = artifact, status = "fine"),
               "invalidValue")
  expect_caras(db$get_artifact_verifications(by_file = TRUE), "invalidValue")
  report <- db$check_integrity()
  expect_true("artifact_verification_failed" %in% report$check_name[report$subject == successor])
})

# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------

test_that("a superseding event carries every value exactly", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  moment <- when(10, 30, 123456)
  # Written in SQL, so that the weight has trailing zeros a double would not keep.
  old <- db$run_query(paste0(
    "INSERT INTO lab.event (event_type, subject_id, occurred_at, notes, attributes) VALUES ",
    "('husbandry', $1, $2::timestamptz, 'first', $3::jsonb) RETURNING event_id::text AS id"),
    list(w$subject, moment, '{"tare": 0.1000}'))$id
  db$run_command(paste0(
    "INSERT INTO lab.husbandry_event (event_id, event_type, measure, weight_g, water_ml) ",
    "VALUES ($1::uuid, 'husbandry', 'weight', '71.900', 2)"), list(old))
  db$set_variable("event", old, "cage temp", 21.5, units = "C")
  new <- db$supersede_event(old, detail_overrides = list(water_ml = NA), notes = "corrected")
  expect_false(identical(new, old))
  detail <- "FROM lab.husbandry_event WHERE event_id = $1"
  expect_equal(w$text(paste("SELECT weight_g::text AS v", detail), new), "71.900")
  expect_true(w$text(paste("SELECT water_ml IS NULL AS v", detail), new))
  row <- db$get_events(event_id = new)
  expect_true(same_instant(row$occurred_at, moment))
  expect_equal(c(row$notes, row$supersedes, row$recorded_by), c("corrected", old, w$person))
  expect_equal(w$text(paste0("SELECT to_char(occurred_at AT TIME ZONE 'UTC', ",
                             "'YYYY-MM-DD HH24:MI:SS.US') AS v FROM lab.event ",
                             "WHERE event_id = $1"), new), "2026-07-02 14:30:00.123456")
  expect_equal(row$attributes, '{"tare": 0.1000}')
  # The old row leaves the active view and says what replaced it.
  expect_equal(nrow(db$get_events(event_id = old)), 0)
  # active_only = NA is not given: the active view, not the full history.
  expect_equal(nrow(db$get_events(event_id = old, active_only = NA)), 0)
  expect_caras(db$get_event_detail(event_id = old, active_only = NA), "eventNotFound")
  history <- db$get_events(event_id = old, active_only = FALSE)
  expect_equal(history$superseded_by, new)
  expect_false(history$is_current)
  expect_caras(db$get_event_detail(event_id = old), "eventNotFound")
  expect_equal(db$get_event_detail(event_id = old, active_only = FALSE)$notes, "first")
  # The database carries the variables.
  expect_equal(db$get_variables("event", new)$value, "21.5")

  moved <- db$supersede_event(new, occurred_at = when(9), event_overrides = list(notes = NULL),
                              detail_overrides = list(weight_g = 72.4, measure = "weigh-in"))
  row <- db$get_event_detail(event_id = moved)
  expect_true(same_instant(row$occurred_at, when(9)))
  expect_true(is.na(row$notes))
  expect_equal(row$weight_g, 72.4)
  expect_equal(row$measure, "weigh-in")

  expect_caras(db$supersede_event(moved, event_overrides = list(supersedes = old)),
               "supersedesNotOverridable")
  expect_caras(db$supersede_event(moved, detail_overrides = list(weight = 70)), "invalidValue")
  # An instant is a date-time, never text the session would have to read.
  for (bad in list("2026-07-02 09:00", 20260702)) {
    expect_caras(db$supersede_event(moved, event_overrides = list(recorded_at = bad)),
                 "invalidValue")
  }
  stamped <- db$supersede_event(moved,
                                event_overrides = list(recorded_at = as.POSIXlt(when(12))))
  expect_true(same_instant(db$get_events(event_id = stamped)$recorded_at, when(12)))
  moved <- stamped
  expect_caras(db$supersede_event(moved, detail_overrides = list(notes = "x")), "invalidValue")
  bad <- list("x")
  names(bad) <- "notes; DROP TABLE lab.event"
  expect_caras(db$supersede_event(moved, event_overrides = bad), "invalidValue")
  expect_caras(db$supersede_event(new_id()), "eventNotFound")
  expect_db_error(db$supersede_event(old))     # only the current version can be corrected
  expect_equal(db$get_events(subject_id = w$subject)$event_id, moved)
})

test_that("a correction takes over the event's provenance", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  recording <- w$recording()
  raw <- w$artifact(recording, "raw.dat", role = "raw", size_bytes = 10)
  video <- w$artifact(recording, "cam.mp4", role = "video")
  analysis <- w$analysis()
  db$add_event_input(event_id = analysis, artifact_id = raw, role = "raw")
  result <- w$artifact(analysis, "spikes.npy", role = "spikes")
  db$add_tag("event", analysis, c("qc:pass", "topic:tonotopy"))
  db$add_tag("artifact", result, c("topic:tonotopy", "pilot"))
  db$set_variable("artifact", result, "n units", 42)

  corrected <- db$supersede_event(analysis, detail_overrides = list(code_version = "v2"))
  expect_equal(db$get_event_inputs(event_id = corrected)$artifact_id, raw)
  tags <- db$get_entity_tags("event", corrected)
  expect_equal(tags$tag, c("qc:pass", "topic:tonotopy"))
  expect_equal(tags$note[1], paste("carried forward from", analysis))
  files <- db$get_artifacts(produced_by_event_id = corrected)
  expect_equal(files$supersedes, result)
  expect_equal(files$checksum,
               db$get_artifacts(artifact_id = result, active_only = FALSE)$checksum)
  expect_equal(db$get_entity_tags("artifact", files$artifact_id)$tag,
               db$get_entity_tags("artifact", result)$tag)
  expect_equal(db$get_variables("artifact", files$artifact_id)$value, "42")
  expect_equal(nrow(db$get_artifacts(produced_by_event_id = analysis)), 0)

  # carry_inputs = NA is not given: the inputs are carried, as by default.
  kept <- db$supersede_event(corrected, carry_inputs = NA)
  expect_equal(db$get_event_inputs(event_id = kept)$artifact_id, raw)
  # carry_inputs = FALSE: the inputs themselves were wrong.
  again <- db$supersede_event(kept, carry_inputs = FALSE)
  expect_equal(nrow(db$get_event_inputs(event_id = again)), 0)
  db$add_event_input(event_id = again, artifact_id = video)

  # A correction that moves the event to another session moves its files.
  other <- db$add_session(subject_id = w$subject, label = "s2", storage_root_id = w$root,
                          relative_path = paste0(w$subject, "/s2"))
  moved <- db$supersede_event(recording, event_overrides = list(session_id = other))
  files <- db$get_artifacts(produced_by_event_id = moved)
  expect_equal(unique(files$session_id), other)
  expect_setequal(files$supersedes, c(raw, video))
  expect_equal(w$text("SELECT size_bytes::text AS v FROM lab.artifact WHERE supersedes = $1",
                      raw), "10")
  report <- db$check_integrity()
  problems <- report$check_name[report$subject %in% c(corrected, kept, again, moved)]
  expect_false("tag_not_carried_forward" %in% problems)

  # supersedes = on an add method is the same correction.
  newer <- db$add_analysis_event(subject_id = w$subject, session_id = w$session,
                                 occurred_at = when(12), pipeline_name = "kilosort4",
                                 status = "succeeded", supersedes = again)
  expect_equal(db$get_event_inputs(event_id = newer)$artifact_id, video)
  expect_equal(db$get_entity_tags("event", newer)$tag, c("qc:pass", "topic:tonotopy"))
  expect_equal(nrow(db$get_artifacts(produced_by_event_id = newer)), 1)
})

test_that("an artifact is corrected by a superseding row", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  recording <- w$recording()
  old <- w$artifact(recording, "raw.dat", role = "raw", size_bytes = 10, format = "dat",
                    attributes = json_text('{"a": 1.50}'))
  db$add_tag("artifact", old, c("stage:raw", "pilot"))
  db$set_variable("artifact", old, "n channels", 64)
  new <- db$supersede_artifact(old, overrides = list(role = "derived", format = NA))
  row <- db$get_artifacts(artifact_id = new)
  expect_equal(c(row$role, row$supersedes), c("derived", old))
  expect_true(is.na(row$format))
  expect_equal(row$size_bytes, 10)
  expect_equal(row$attributes, '{"a": 1.50}')
  expect_equal(nrow(db$get_artifacts(artifact_id = old)), 0)
  expect_equal(db$get_artifacts(artifact_id = old, active_only = FALSE)$superseded_by, new)
  expect_equal(db$get_entity_tags("artifact", new)$tag, c("stage:raw", "tag:pilot"))
  expect_equal(db$get_variables("artifact", new)$value_num, 64)
  expect_caras(db$supersede_artifact(new, overrides = list(supersedes = old)),
               "supersedesNotOverridable")
  expect_caras(db$supersede_artifact(new, overrides = list(rol = "raw")), "invalidValue")
  # PostgreSQL would round a fraction to a whole number of bytes without a word.
  expect_caras(db$supersede_artifact(new, overrides = list(size_bytes = 10.5)), "invalidValue")
  expect_caras(db$supersede_artifact(new, overrides = list(created_at = "2026-07-02 09:00")),
               "invalidValue")
  expect_equal(db$get_artifacts(artifact_id = new)$artifact_id, new)
  expect_caras(db$supersede_artifact(new_id()), "artifactNotFound")
  # supersedes = on add_artifact carries the tags too.
  third <- db$add_artifact(produced_by_event_id = recording, storage_root_id = w$root,
                           relative_path = row$relative_path, checksum = sha("new bytes"),
                           session_id = w$session, supersedes = new)
  expect_equal(db$get_entity_tags("artifact", third)$tag, c("stage:raw", "tag:pilot"))
})

test_that("a retired tag is not carried forward, and the client says so", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  tag <- paste0("topic:", uniq("t"))
  event <- w$analysis()
  db$add_tag("event", event, c(tag, "qc:pass"))
  db$retire_tag(tag)
  expect_warning(new <- db$supersede_event(event), class = "CarasLabDB_retiredTagsNotCarried")
  expect_equal(db$get_entity_tags("event", new)$tag, "qc:pass")
  report <- db$check_integrity()
  expect_true("tag_not_carried_forward" %in% report$check_name[report$subject == new])
  db$retire_tag(tag, unretire = TRUE)
})

# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

test_that("tags are put on rows through the database's policy", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  artifact <- w$artifact(w$recording(), "raw.dat")
  first <- db$set_tag("artifact", artifact, "stage:raw")
  expect_true(first$changed)
  expect_equal(db$set_tag("artifact", artifact, " Stage:RAW "),
               list(assignment_id = first$assignment_id, changed = FALSE))
  stage <- paste0("stage:", uniq("s"))
  db$register_tag(stage, description = "made for a test")
  expect_true(db$set_tag("artifact", artifact, stage)$changed)
  ids <- db$add_tag("artifact", artifact, c("topic:a1", "Auditory_Cortex", "auditory_cortex"),
                    note = "at registration")
  expect_length(ids, 2)
  current <- db$get_entity_tags("artifact", artifact)
  expect_equal(current$tag, c(stage, "tag:auditory_cortex", "topic:a1"))
  expect_equal(current$display_tag[2], "auditory_cortex")
  expect_equal(c(current$note[3], current$applied_by[3]), c("at registration", w$person))
  expect_length(db$remove_tag("artifact", artifact, "topic:a1", note = "wrong"), 1)
  history <- db$get_entity_tags("artifact", artifact, history = TRUE)
  expect_equal(history$op, c("add", "remove", "add", "add", "add", "remove"))
  expect_equal(names(history), c("assignment_id", "tag", "display_tag", "op", "applied_at",
                                 "applied_by", "note"))

  db$add_tag("subject", w$subject, "cohort:a")
  expect_db_error(db$add_tag("subject", w$subject, "cohort:b"))      # immutable
  expect_db_error(db$remove_tag("subject", w$subject, "cohort:a"))
  expect_db_error(db$add_tag("artifact", artifact, "auditory_cortex"))   # already current
  expect_db_error(db$add_tag("artifact", artifact, paste0("qc:", uniq("x"))))   # closed
  expect_db_error(db$add_tag("subject", w$subject, "stage:raw"))     # not for subjects
  expect_caras(db$set_tag("artifact", artifact, "topic:a1"), "notSingleValued")
  expect_caras(db$set_tag("artifact", artifact, paste0(uniq("ns"), ":x")),
               "tagNamespaceNotFound")
  expect_caras(db$add_tag("artifact", artifact, "bad tag"), "invalidTag")
  expect_caras(db$add_tag("probe", artifact, "pilot"), "unknownEntityKind")
  expect_caras(db$add_tag("artifact", artifact, character()), "invalidValue")

  # Several tags are all or none.
  before <- nrow(db$get_entity_tags("artifact", artifact, history = TRUE))
  expect_db_error(db$add_tag("artifact", artifact, c("topic:b2", paste0("qc:", uniq("x")))))
  expect_equal(nrow(db$get_entity_tags("artifact", artifact, history = TRUE)), before)
})

test_that("tag filters mean what lab.fn_tag_match means", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  recording <- w$recording()
  a <- w$artifact(recording, "a.dat")
  b <- w$artifact(recording, "b.dat")
  c3 <- w$artifact(recording, "c.dat")
  topic <- paste0("topic:", uniq("t"))
  db$set_tag("artifact", a, "stage:raw")
  db$set_tag("artifact", b, "stage:raw")
  db$add_tag("artifact", b, c("qc:fail", topic))
  db$add_tag("artifact", c3, topic)
  ids <- function(...) db$get_artifacts(produced_by_event_id = recording, ...)$artifact_id
  expect_setequal(ids(tags = "stage:raw"), c(a, b))
  expect_setequal(ids(tags = "stage:raw", not_tags = "qc:fail"), a)
  expect_setequal(ids(any_tags = c("qc:*", topic)), c(b, c3))
  expect_setequal(ids(tags = c("stage:raw", topic)), b)
  expect_setequal(ids(not_tags = "stage:*"), c3)
  expect_setequal(ids(tags = c(NA, " ")), c(a, b, c3))     # blank tokens: no filter
  expect_equal(db$find_by_tags("artifact", tags = topic), sort(c(b, c3), method = "radix"))
  expect_equal(db$find_by_tags("artifact", tags = topic, not_tags = "qc:fail"), c3)
  problem <- tryCatch(db$get_artifacts(not_tags = "qc:fial"), error = function(e) e)
  expect_s3_class(problem, "CarasLabDB_tagFilterProblem")
  expect_match(conditionMessage(problem), "qc:fial", fixed = TRUE)
  expect_caras(db$find_by_tags("subject", tags = "stage:raw"), "tagFilterProblem")
  expect_caras(db$get_events(tags = paste0(uniq("ns"), ":x")), "tagFilterProblem")
  expect_caras(db$get_artifacts(tags = "bad tag"), "invalidTag")

  db$add_tag("subject", w$subject, "cohort:a")
  db$add_tag("session", w$session, "qc:pass")
  db$add_tag("project", w$project, "pilot")
  db$add_tag("event", recording, "qc:pass")
  expect_true(w$subject %in% db$get_subjects(tags = "cohort:a")$subject_id)
  expect_equal(db$get_sessions(subject_id = w$subject, tags = "qc:pass")$session_id, w$session)
  expect_true(w$project %in% db$get_projects(tags = "pilot")$project_id)
  expect_equal(db$get_events(subject_id = w$subject, tags = "qc:pass")$event_id, recording)
  # A superseded artifact is not a match unless history is asked for.
  newer <- db$supersede_artifact(c3)
  expect_setequal(db$find_by_tags("artifact", tags = topic), c(b, newer))
  expect_setequal(db$find_by_tags("artifact", tags = topic, active_only = FALSE),
                  c(b, c3, newer))
})

test_that("the tag vocabulary is managed", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  namespace <- uniq("ns")
  expect_equal(db$add_tag_namespace(namespace = namespace, mutability = "mutable",
                                    cardinality = "single", applies_to = c("session", "event"),
                                    open_vocabulary = FALSE, description = "for a test"),
               namespace)
  row <- db$get_tag_namespaces(namespace = namespace)
  expect_equal(c(row$applies_to, row$cardinality, row$created_by),
               c("event,session", "single", w$person))
  expect_false(row$open_vocabulary)
  expect_true(namespace %in% db$get_tag_namespaces(applies_to = "session")$namespace)
  expect_false(namespace %in% db$get_tag_namespaces(applies_to = "artifact")$namespace)
  db$update_tag_namespace(namespace, description = "changed", open_vocabulary = TRUE,
                          applies_to = c("event", "session", "artifact"))
  row <- db$get_tag_namespaces(namespace = namespace)
  expect_equal(c(row$description, row$applies_to), c("changed", "event,artifact,session"))
  expect_true(row$open_vocabulary)
  expect_caras(db$update_tag_namespace(uniq("ns"), description = "x"), "tagNamespaceNotFound")
  expect_warning(db$update_tag_namespace(namespace), class = "CarasLabDB_nothingToUpdate")
  base <- list(namespace = uniq("ns"), mutability = "mutable", cardinality = "multi",
               applies_to = "event")
  for (bad in list(list(namespace = "Bad_Name"), list(mutability = "sometimes"),
                   list(cardinality = "few"), list(applies_to = "probe"),
                   list(applies_to = character()))) {
    expect_caras(do.call(db$add_tag_namespace, utils::modifyList(base, bad)), "invalidValue")
  }

  tag <- paste0(namespace, ":first")
  expect_equal(db$register_tag(paste0(" ", toupper(tag)), description = "one"), tag)
  expect_equal(db$register_tag(tag, description = "not overwritten"), tag)
  row <- db$get_tags(namespace = namespace)
  expect_equal(c(row$tag, row$description, row$value), c(tag, "one", "first"))
  db$retire_tag(tag)
  db$retire_tag(tag)                                  # already retired: nothing changes
  expect_equal(nrow(db$get_tags(namespace = namespace)), 0)
  expect_equal(db$get_tags(namespace = namespace, include_retired = TRUE)$tag, tag)
  expect_warning(db$register_tag(tag), class = "CarasLabDB_tagRetired")
  db$retire_tag(tag, unretire = TRUE)
  expect_equal(db$get_tags(namespace = namespace)$tag, tag)
  expect_caras(db$retire_tag(paste0(namespace, ":nope")), "tagNotFound")
  expect_caras(db$register_tag(paste0(uniq("ns"), ":x")), "tagNamespaceNotFound")
})

# ---------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------

test_that("variables are set, updated and cleared", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  name <- uniq("depth ")
  first <- db$set_variable("session", w$session, paste0("  ", toupper(name), " "), 1200,
                           units = "um", label = "Probe Depth",
                           description = "below the pia", note = "first pass")
  second <- db$set_variable("session", w$session, name, 1350.25)
  expect_gt(second, first)
  housing <- uniq("housing ")
  db$set_variable("subject", w$subject, housing, "pair")
  exact <- uniq("exact ")
  db$set_variable("session", w$session, exact, 0.1 + 0.2)

  current <- db$get_variables("session", w$session)
  expect_setequal(current$variable, c(name, exact))
  row <- current[current$variable == name, ]
  expect_equal(c(row$value, row$units, row$value_type, row$label, row$set_by),
               c("1350.25", "um", "number", "Probe Depth", w$person))
  expect_equal(row$value_num, 1350.25)
  expect_equal(current$value[current$variable == exact], "0.30000000000000004")
  text <- db$get_variables("subject", w$subject)
  expect_equal(c(text$value, text$value_text, text$value_type), c("pair", "pair", "text"))
  expect_true(is.na(text$value_num))
  history <- db$get_variables("session", w$session, history = TRUE)
  expect_equal(history$value_num[history$variable == name], c(1200, 1350.25))
  expect_equal(c(history$note[1], history$op[1]), c("first pass", "set"))
  # The log's values as the text stored, as the current values have them.
  expect_equal(history$value[history$variable == name], c("1200", "1350.25"))
  expect_equal(history$value[history$variable == exact], "0.30000000000000004")

  values <- db$get_variable_values(toupper(name))
  expect_equal(c(values$entity_id, values$units), c(w$session, "um"))
  expect_equal(nrow(db$get_variable_values(name, kind = "subject")), 0)

  unset <- db$unset_variable("session", w$session, name, note = "wrong probe")
  expect_gt(unset, second)
  expect_false(name %in% db$get_variables("session", w$session)$variable)
  last <- utils::tail(db$get_variables("session", w$session, history = TRUE), 1)
  expect_equal(last$op, "unset")
  expect_true(is.na(last$value))
  expect_db_error(db$unset_variable("session", w$session, name))         # nothing to unset
  expect_db_error(db$set_variable("session", w$session, name, 1.2, units = "mm"))
  expect_db_error(db$set_variable("session", w$session, name, "deep"))
  for (bad in list(NaN, Inf, NA, "  ", NULL, c(1, 2), TRUE, list(1))) {
    expect_caras(db$set_variable("session", w$session, name, bad), "invalidVariableValue")
  }
  expect_caras(db$set_variable("session", w$session, "9 lives", 1), "invalidVariableName")
  expect_caras(db$set_variable("probe", w$session, name, 1), "unknownEntityKind")
})

test_that("variable definitions are managed", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  name <- uniq("isi ")
  expect_equal(db$define_variable(paste0("  ", toupper(name)), units = "ms",
                                  applies_to = c("event", "session"),
                                  description = "inter-stimulus interval"), name)
  row <- db$get_variable_definitions(name = name)
  expect_equal(c(row$units, row$value_type, row$applies_to, row$label, row$created_by),
               c("ms", "number", "event,session", name, w$person))
  expect_equal(db$define_variable(name, units = "ms"), name)     # the same meaning
  expect_db_error(db$define_variable(name, value_type = "text"))
  expect_db_error(db$set_variable("subject", w$subject, name, 5))        # not for subjects
  db$update_variable_definition(name, label = "ISI", description = "changed")
  row <- db$get_variable_definitions(name = name)
  expect_equal(c(row$label, row$description), c("ISI", "changed"))
  expect_caras(db$update_variable_definition(uniq("nope "), label = "x"), "variableNotFound")
  db$retire_variable(name)
  db$retire_variable(name)
  db$retire_variable(name, retired = NA)      # not given: retire, as by default
  expect_equal(nrow(db$get_variable_definitions(name = name)), 0)
  expect_false(is.na(db$get_variable_definitions(name = name,
                                                 include_retired = TRUE)$retired_at))
  expect_db_error(db$set_variable("session", w$session, name, 5))
  db$retire_variable(name, retired = FALSE)
  expect_gt(db$set_variable("session", w$session, name, 5), 0)
  expect_caras(db$retire_variable(uniq("nope ")), "variableNotFound")
  expect_caras(db$define_variable(uniq("v "), value_type = "date"), "invalidValue")
  text_name <- uniq("housing ")
  db$define_variable(text_name, value_type = "text", applies_to = "subject")
  expect_equal(db$get_variable_definitions(name = text_name)$applies_to, "subject")

  # A corrected event carries its values; active_only lists the current row only.
  event <- w$analysis()
  db$set_variable("event", event, name, 7)
  newer <- db$supersede_event(event)
  expect_equal(db$get_variable_values(name, kind = "event")$entity_id, newer)
  expect_setequal(db$get_variable_values(name, kind = "event", active_only = FALSE)$entity_id,
                  c(event, newer))
})

# ---------------------------------------------------------------------------
# Retraction, dispositions, moves
# ---------------------------------------------------------------------------

test_that("events and artifacts are retracted with a reason", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  recording <- w$recording()
  artifact <- w$artifact(recording, "raw.dat")
  twice <- w$analysis()
  retraction <- db$retract_event(twice, "entered twice")
  expect_type(retraction, "double")
  expect_equal(nrow(db$get_events(event_id = twice)), 0)
  expect_true(db$get_events(event_id = twice, active_only = FALSE)$is_retracted)
  log <- db$get_retractions(event_id = twice)
  expect_equal(c(log$reason, log$retracted_by, log$entity_kind),
               c("entered twice", w$person, "event"))
  expect_true(retraction %in% db$get_retractions(kind = "event")$retraction_id)
  db$retract_artifact(artifact, "registered under the wrong path")
  expect_equal(nrow(db$get_artifacts(artifact_id = artifact)), 0)
  expect_equal(db$get_retractions(artifact_id = artifact)$entity_kind, "artifact")
  for (reason in list("", "   ", NA_character_, NULL)) {
    expect_caras(db$retract_event(recording, reason), "reasonRequired")
  }
  expect_db_error(db$retract_event(twice, "again"))       # only once
  expect_caras(db$get_retractions(kind = "subject"), "invalidValue")
})

test_that("what became of a file is recorded", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  artifact <- w$artifact(w$recording(), "raw.dat")
  expect_equal(db$get_artifacts(artifact_id = artifact, present_only = TRUE)$artifact_id,
               artifact)
  deleted <- db$add_artifact_disposition(artifact_id = artifact, disposition = "deleted",
                                         occurred_at = when(15), note = "disk cleaned",
                                         attributes = list(by = "script"))
  expect_equal(nrow(db$get_artifacts(artifact_id = artifact, present_only = TRUE)), 0)
  expect_equal(db$get_artifacts(artifact_id = artifact)$artifact_id, artifact)
  expect_db_error(db$add_artifact_disposition(artifact_id = artifact, disposition = "deleted",
                                              occurred_at = when(16)))     # already gone
  restored <- db$add_artifact_disposition(artifact_id = artifact, disposition = "restored",
                                          occurred_at = when(17))
  log <- db$get_artifact_dispositions(artifact_id = artifact)
  expect_equal(log$disposition_id, c(restored, deleted))
  expect_equal(c(log$note[2], log$recorded_by[2], log$attributes[2]),
               c("disk cleaned", w$person, '{"by": "script"}'))
  expect_equal(db$get_artifact_dispositions(artifact_id = artifact,
                                            latest_per_file = TRUE)$disposition, "restored")
  expect_equal(db$get_artifact_dispositions(artifact_id = artifact,
                                            disposition = "deleted")$disposition_id, deleted)
  expect_caras(db$add_artifact_disposition(artifact_id = artifact, disposition = "lost",
                                           occurred_at = when()), "invalidValue")
  expect_caras(db$add_artifact_disposition(artifact_id = artifact, disposition = "deleted",
                                           occurred_at = "2026-07-02"), "invalidValue")
})

test_that("a moved file is recorded in one transaction", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  recording <- w$recording()
  artifact <- w$artifact(recording, "raw.dat", role = "raw", size_bytes = 10,
                         attributes = json_text('{"a": 1.50}'))
  db$add_tag("artifact", artifact, "pilot")
  row <- db$get_artifacts(artifact_id = artifact)
  there <- paste0(w$subject, "/archive/raw.dat")
  out <- db$record_artifact_move(artifact, storage_root_id = w$root, relative_path = there,
                                 occurred_at = when(15),
                                 observed_checksum = toupper(row$checksum),
                                 verified_at = when(16), note = "found by its checksum")
  expect_true(out$registered)
  expect_false(is.na(out$verification_id) || is.na(out$disposition_id))
  moved <- db$get_artifacts(artifact_id = out$successor_artifact_id)
  expect_equal(c(moved$relative_path, moved$checksum, moved$role, moved$produced_by_event_id,
                 moved$created_by), c(there, row$checksum, "raw", recording, w$person))
  expect_true(is.na(moved$supersedes))
  expect_equal(moved$size_bytes, 10)
  expect_equal(moved$attributes, '{"a": 1.50}')
  expect_equal(nrow(db$get_entity_tags("artifact", moved$artifact_id)), 0)   # not a correction
  check <- db$get_artifact_verifications(artifact_id = moved$artifact_id)
  expect_equal(c(check$status, check$observed_checksum), c("ok", row$checksum))
  expect_true(same_instant(check$verified_at, when(16)))
  latest <- db$get_artifact_dispositions(artifact_id = artifact, latest_per_file = TRUE)
  expect_equal(c(latest$disposition, latest$successor_artifact_id),
               c("moved", moved$artifact_id))
  logged <- db$get_artifact_dispositions(artifact_id = artifact)
  expect_equal(logged$disposition_id, out$disposition_id)
  expect_equal(logged$note, "found by its checksum")
  expect_true(same_instant(logged$occurred_at, when(15)))
  # The old row stays active; its file is no longer present there.
  expect_equal(db$get_artifacts(artifact_id = artifact)$artifact_id, artifact)
  expect_equal(nrow(db$get_artifacts(artifact_id = artifact, present_only = TRUE)), 0)

  # A second file moving to a path whose row exists uses that row, also when
  # the path is spelt another way (compared as lab.fn_normalized_path writes it).
  other <- w$artifact(recording, "copy.dat", content = paste0(w$subject, "raw.dat"))
  count <- w$count("artifact")
  again <- db$record_artifact_move(other, storage_root_id = w$root,
                                   relative_path = paste0(gsub("/", "\\\\", there), "\\"),
                                   occurred_at = when(18))
  expect_equal(again$successor_artifact_id, moved$artifact_id)
  expect_false(again$registered)
  expect_true(is.na(again$verification_id))
  expect_equal(w$count("artifact"), count)

  third <- w$artifact(recording, "third.dat")
  move <- function(id = third, ...) {
    db$record_artifact_move(id, storage_root_id = w$root, occurred_at = when(19),
                            relative_path = paste0(w$subject, "/archive/third.dat"), ...)
  }
  expect_caras(move(observed_checksum = sha("other bytes"), verified_at = when(20)),
               "checksumMismatch")
  expect_caras(move(observed_checksum = sha("x")), "invalidValue")
  expect_caras(move(verified_at = when(20)), "invalidValue")
  expect_caras(db$record_artifact_move(third, storage_root_id = w$root,
                                       occurred_at = when(19),
                                       relative_path = paste0(w$subject, "/s1/third.dat")),
               "invalidValue")
  expect_caras(db$record_artifact_move(third, storage_root_id = w$root,   # ... spelt another way
                                       occurred_at = when(19),
                                       relative_path = paste0(w$subject, "\\s1\\./third.dat")),
               "invalidValue")
  expect_caras(move(id = new_id()), "artifactNotFound")
  expect_db_error(db$record_artifact_move(artifact, storage_root_id = w$root,
                                          occurred_at = when(21),
                                          relative_path = paste0(w$subject, "/elsewhere/raw.dat")))
  expect_equal(w$count("artifact"), count + 1)
  expect_equal(nrow(db$get_artifact_dispositions(artifact_id = third)), 0)
})

# ---------------------------------------------------------------------------
# record_event: a record that is safe to send twice
# ---------------------------------------------------------------------------

send_record <- function(w, event_id, digest, ...) {
  args <- utils::modifyList(
    list(event_type = "analysis", event_id = event_id, digest = digest, occurred_at = when(11),
         session_id = w$session,
         detail = list(pipeline_name = "toolbox/signals", code_version = "c677202",
                       parameters = json_text('{"fs": 30000.0}'), started_at = when(10),
                       finished_at = when(11, 30), status = "succeeded")), list(...))
  do.call(w$db$record_event, args)
}

test_that("record_event is safe to send again", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  raw <- w$artifact(w$recording(), "raw.dat")
  event <- new_id()
  digest <- sha("record 1")
  output <- new_id()
  files <- list(list(artifact_id = output, storage_root_id = w$root,
                     relative_path = paste0(w$subject, "/s1/extract.mat"),
                     checksum = toupper(sha("v1")), size_bytes = 5, role = "lfp",
                     format = "mat", attributes = list(n = 1)))
  inputs <- list(list(artifact_id = raw, role = "raw"))
  out <- send_record(w, event, toupper(digest), inputs = inputs, outputs = files,
                     attributes = list(host = "rig1"))
  expect_equal(out, list(event_id = event, outcome = "inserted", output_ids = output,
                         unchanged = FALSE, skipped_inputs = character(),
                         skipped_replaces = character()))
  row <- db$get_event_detail(event_id = event)
  expect_equal(jsonlite::fromJSON(row$attributes), list(host = "rig1", client_digest = digest))
  expect_equal(c(row$subject_id, row$recorded_by, row$parameters),
               c(w$subject, w$person, '{"fs": 30000.0}'))
  expect_true(same_instant(row$finished_at, when(11, 30)))
  expect_equal(db$get_event_inputs(event_id = event)$artifact_id, raw)
  file_row <- db$get_artifacts(artifact_id = output)
  expect_equal(c(file_row$subject_id, file_row$session_id, file_row$checksum,
                 file_row$created_by), c(w$subject, w$session, sha("v1"), w$person))

  counts <- function() vapply(c("event", "artifact", "event_input", "artifact_disposition"),
                              w$count, numeric(1))
  before <- counts()
  again <- send_record(w, event, digest, inputs = inputs, outputs = files)
  expect_equal(c(again$outcome, again$output_ids), c("existing", output))
  expect_false(again$unchanged)
  expect_equal(counts(), before)
  expect_caras(send_record(w, event, sha("another record"), inputs = inputs, outputs = files),
               "idConflict")
  expect_equal(counts(), before)
  # Values that carry names (digests["run 1"], sapply's results) are the same values.
  named <- send_record(w, c(id = event), c("run 1" = digest),
                       inputs = list(list(artifact_id = c(raw = raw), role = "raw")),
                       outputs = files)
  expect_equal(named$outcome, "existing")
  expect_equal(counts(), before)
})

test_that("record_event takes its times as date-times of either class", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  path <- paste0(w$subject, "/s1/extract.mat")
  file <- function(content, ...) {
    c(list(storage_root_id = w$root, relative_path = path, checksum = sha(content)), list(...))
  }
  first <- send_record(w, new_id(), sha("lt 1"), outputs = list(file("v1")))
  # finished_at as POSIXlt: the replaced file is gone as of then, not as of
  # the event's occurred_at (11:00).
  event <- new_id()
  second <- send_record(w, event, sha("lt 2"),
                        detail = list(finished_at = as.POSIXlt(when(11, 45, 250000))),
                        outputs = list(file("v2", replaces = c(old = first$output_ids))))
  expect_equal(second$outcome, "inserted")
  expect_equal(w$text(paste0("SELECT to_char(finished_at AT TIME ZONE 'UTC', ",
                             "'YYYY-MM-DD HH24:MI:SS.US') AS v FROM lab.analysis_event ",
                             "WHERE event_id = $1"), event), "2026-07-02 15:45:00.250000")
  gone <- db$get_artifact_dispositions(artifact_id = first$output_ids, latest_per_file = TRUE)
  expect_equal(c(gone$disposition, gone$successor_artifact_id),
               c("replaced", second$output_ids))
  expect_true(same_instant(gone$occurred_at, when(11, 45, 250000)))
  # attributes = NA is "not given", as it is everywhere else.
  third <- new_id()
  expect_equal(send_record(w, third, sha("lt 3"), attributes = NA)$outcome, "inserted")
  expect_equal(db$get_events(event_id = third)$attributes,
               paste0('{"client_digest": "', sha("lt 3"), '"}'))
})

test_that("record_event records what became of replaced files", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  path <- paste0(w$subject, "/s1/extract.mat")
  file <- function(content, ...) {
    c(list(storage_root_id = w$root, relative_path = path, checksum = sha(content)), list(...))
  }
  first <- send_record(w, new_id(), sha("run 1"), outputs = list(file("v1")))
  old_file <- first$output_ids

  # New bytes at the same path: the old row is recorded as replaced by the new one.
  second <- send_record(w, new_id(), sha("run 2"),
                        outputs = list(file("v2", replaces = old_file)))
  new_file <- second$output_ids
  latest <- db$get_artifact_dispositions(artifact_id = old_file, latest_per_file = TRUE)
  expect_equal(c(latest$disposition, latest$successor_artifact_id), c("replaced", new_file))
  expect_true(same_instant(latest$occurred_at, when(11, 30)))
  expect_equal(db$get_artifacts(storage_root_id = w$root, relative_path = path,
                                present_only = TRUE)$artifact_id, new_file)

  # The first bytes written again: the same row, listed as unchanged, and restored.
  third_id <- new_id()
  outputs <- list(file("v1", replaces = new_file),
                  list(storage_root_id = w$root, relative_path = paste0(path, ".log"),
                       checksum = sha("log")))
  third <- send_record(w, third_id, sha("run 3"), outputs = outputs)
  expect_equal(third$output_ids[1], old_file)
  expect_equal(third$unchanged, c(TRUE, FALSE))
  attributes <- jsonlite::fromJSON(db$get_events(event_id = third_id)$attributes)
  expect_equal(attributes$unchanged_outputs, old_file)
  expect_equal(db$get_artifact_dispositions(artifact_id = old_file,
                                            latest_per_file = TRUE)$disposition, "restored")
  expect_equal(db$get_artifact_dispositions(artifact_id = new_file,
                                            latest_per_file = TRUE)$disposition, "replaced")
  resent <- send_record(w, third_id, sha("run 3"), outputs = outputs)
  expect_equal(resent$outcome, "existing")
  expect_equal(resent$unchanged, c(TRUE, FALSE))
  expect_equal(resent$output_ids, third$output_ids)
})

test_that("record_event can leave out what the database does not have yet", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  missing <- new_id()
  gone <- new_id()
  raw <- w$artifact(w$recording(), "raw.dat")
  event <- new_id()
  inputs <- list(list(artifact_id = raw), list(artifact_id = missing))
  outputs <- list(list(storage_root_id = w$root, checksum = sha("o"),
                       relative_path = paste0(w$subject, "/s1/o.mat"), replaces = gone))
  expect_db_error(send_record(w, event, sha("r"), inputs = inputs, outputs = outputs))
  expect_equal(nrow(db$get_events(event_id = event)), 0)        # nothing half written
  out <- send_record(w, event, sha("r"), inputs = inputs, outputs = outputs,
                     missing_inputs = "skip")
  expect_equal(out$skipped_inputs, missing)
  expect_equal(out$skipped_replaces, gone)
  expect_equal(db$get_event_inputs(event_id = event)$artifact_id, raw)

  # Sent again (the answer to the first send was lost): what that send left
  # out is still out, and is said again, so the caller can still add it.
  again <- send_record(w, event, sha("r"), inputs = inputs, outputs = outputs,
                       missing_inputs = "skip")
  expect_equal(again$outcome, "existing")
  expect_equal(again$skipped_inputs, missing)
  expect_equal(again$skipped_replaces, gone)
  # Once the input's file is there and its edge added, it is no longer left out.
  db$add_artifact(artifact_id = missing, produced_by_event_id = w$recording(),
                  storage_root_id = w$root, relative_path = paste0(w$subject, "/s1/late.dat"),
                  checksum = sha("late input"), session_id = w$session)
  expect_equal(send_record(w, event, sha("r"), inputs = inputs, outputs = outputs,
                           missing_inputs = "skip")$skipped_inputs, missing)   # no edge yet
  db$add_event_input(event_id = event, artifact_id = missing, if_exists = "skip")
  done <- send_record(w, event, sha("r"), inputs = inputs, outputs = outputs,
                      missing_inputs = "skip")
  expect_equal(done$skipped_inputs, character())
  expect_equal(done$skipped_replaces, gone)
})

test_that("record_event compares paths as the database writes them", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  windows <- paste0(w$subject, "\\s1\\paths\\out.mat")          # fullfile on Windows
  stored <- paste0(w$subject, "/s1/paths/out.mat")
  output <- list(storage_root_id = w$root, relative_path = windows, checksum = sha("p1"))
  event <- new_id()
  first <- send_record(w, event, sha("paths 1"), outputs = list(output))
  expect_equal(w$text("SELECT relative_path AS v FROM lab.artifact WHERE artifact_id = $1",
                      first$output_ids), stored)
  # Sent again: the file it registered is found under the path as given.
  again <- send_record(w, event, sha("paths 1"), outputs = list(output))
  expect_equal(c(again$outcome, again$output_ids), c("existing", first$output_ids))
  # Another record of the same bytes, spelt another way: the same row, unchanged.
  for (spelling in c(windows, paste0(stored, "/"),
                     paste0(" ", w$subject, "//s1/./paths/out.mat\t"))) {
    out <- send_record(w, new_id(), sha(paste("paths", spelling)),
                       outputs = list(utils::modifyList(output, list(relative_path = spelling))))
    expect_equal(out$output_ids, first$output_ids)
    expect_true(out$unchanged)
  }
  # Two outputs that are one file are refused, also when spelt differently.
  count <- w$count("event")
  expect_caras(send_record(w, new_id(), sha("paths twice"), outputs = list(
    utils::modifyList(output, list(checksum = sha("p2"))),
    utils::modifyList(output, list(relative_path = stored, checksum = sha("p3"))))),
    "invalidValue")
  expect_equal(w$count("event"), count)
  # The getters compare the same way.
  expect_equal(db$get_artifacts(storage_root_id = w$root, relative_path = windows)$artifact_id,
               first$output_ids)
  expect_equal(db$get_sessions(storage_root_id = w$root,
                               relative_path = paste0(w$subject, "\\s1\\"))$session_id,
               w$session)
})

test_that("record_event refuses a file whose rows are withdrawn", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  output <- list(storage_root_id = w$root, relative_path = paste0(w$subject, "/s1/withdrawn.mat"),
                 checksum = sha("w1"))
  row <- send_record(w, new_id(), sha("w run 1"), outputs = list(output))$output_ids
  before <- w$count("event")

  # Retracted: the row is not reused (the new event would produce nothing,
  # and no active row would describe the file).
  db$retract_artifact(row, "a bad run")
  refused <- tryCatch(send_record(w, new_id(), sha("w run 2"), outputs = list(output)),
                      error = function(e) e)
  expect_s3_class(refused, "CarasLabDB_fileWithdrawn")
  expect_match(conditionMessage(refused), row, fixed = TRUE)
  expect_match(conditionMessage(refused), "retracted", fixed = TRUE)
  expect_equal(w$count("event"), before)

  # Corrected to describe another file: the row there is not this file's.
  other <- list(storage_root_id = w$root, relative_path = paste0(w$subject, "/s1/moved.mat"),
                checksum = sha("w2"))
  moved_from <- send_record(w, new_id(), sha("w run 3"), outputs = list(other))$output_ids
  before <- w$count("event")
  moved_to <- db$supersede_artifact(moved_from, overrides = list(
    relative_path = paste0(w$subject, "/s1/elsewhere/moved.mat")))
  refused <- tryCatch(send_record(w, new_id(), sha("w run 4"), outputs = list(other)),
                      error = function(e) e)
  expect_s3_class(refused, "CarasLabDB_fileWithdrawn")
  expect_match(conditionMessage(refused), moved_from, fixed = TRUE)
  expect_match(conditionMessage(refused), moved_to, fixed = TRUE)
  expect_equal(w$count("event"), before)

  # Superseding the retracted row restores it: then it is reused.
  restored <- db$supersede_artifact(row)
  out <- send_record(w, new_id(), sha("w run 5"), outputs = list(output))
  expect_equal(out$output_ids, restored)
  expect_true(out$unchanged)
})

test_that("record_event checks everything before it writes", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  before <- w$count("event")
  output <- list(storage_root_id = w$root, relative_path = "a/b.mat", checksum = sha("b"))
  same <- new_id()
  bad_calls <- list(
    list(digest = "xyz"),
    list(event_id = "not-a-uuid"),
    list(detail = list(weight_g = 70)),
    list(detail = list(status = "done")),
    list(inputs = list(list(role = "raw"))),
    list(inputs = list(list(artifact_id = new_id(), weight = 1))),
    list(outputs = list(list(storage_root_id = w$root, checksum = sha("b")))),
    list(outputs = list(c(output, list(produced_by_event_id = new_id())))),
    list(outputs = list(c(output, list(checksum_algo = "crc32")))),
    list(outputs = list(output, utils::modifyList(output, list(checksum = sha("c"))))),
    list(missing_inputs = "ignore"),
    list(attributes = list(client_digest = "mine")),
    list(detail = list(started_at = "2026-07-02 10:00")),
    list(detail = list(finished_at = 20260702)),
    list(outputs = list(c(output, list(size_bytes = 5.5)))),
    list(outputs = list(c(output, list(created_at = "2026-07-02 10:00")))),
    list(attributes = "{}"),
    list(inputs = list(list(artifact_id = same), list(artifact_id = toupper(same)))))
  for (bad in bad_calls) {
    args <- utils::modifyList(list(w = w, event_id = new_id(), digest = sha("d")), bad)
    expect_caras(do.call(send_record, args), "invalidValue")
  }
  expect_caras(send_record(w, new_id(), sha("d"), occurred_at = "2026-07-02 10:00"),
               "invalidValue")
  expect_caras(db$record_event("surgery", event_id = new_id(), digest = sha("d"),
                               occurred_at = when()), "invalidValue")
  for (detail in list(list(n_channels = 4.5), list(n_channels = "4"))) {
    expect_caras(db$record_event("recording", event_id = new_id(), digest = sha("d"),
                                 occurred_at = when(), session_id = w$session,
                                 detail = detail), "invalidValue")
  }
  expect_equal(w$count("event"), before)

  details <- list(recording = list(modality = "ephys", n_channels = 4),
                  behavior = list(task = "2AFC", trials_completed = 10),
                  husbandry = list(measure = "weight", weight_g = 70.5))
  for (event_type in names(details)) {
    event <- new_id()
    out <- db$record_event(event_type, event_id = event, digest = sha(event_type),
                           occurred_at = when(), session_id = w$session,
                           detail = details[[event_type]])
    expect_equal(out$outcome, "inserted")
    expect_equal(db$get_event_detail(event_id = event)$event_type, event_type)
  }
})

# ---------------------------------------------------------------------------
# Directory searches
# ---------------------------------------------------------------------------

test_that("the list of directories to search is read and edited", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  expect_true(db$can_edit_scan_directories()$insert)
  expect_true(all(c("epsych", "intan") %in% db$get_scan_layouts()$code))
  first <- db$add_scan_directory(storage_root_id = w$root, relative_path = "rig1/epsych",
                                 layout = "epsych", time_zone = "America/New_York",
                                 scan_interval_min = 60)
  second <- db$add_scan_directory(storage_root_id = w$root, relative_path = "rig1/intan",
                                  layout = "intan", time_zone = "America/New_York",
                                  scan_interval_min = 1440, window_start = " 01:00",
                                  window_end = "05:00", min_age_min = 720, mode = "register",
                                  rig = "rig1", pair_with = first, notes = "nightly")
  rows <- db$get_scan_directories(storage_root_id = w$root)
  expect_equal(rows$scan_directory_id, c(first, second))
  expect_equal(c(rows$mode[1], rows$created_by[1]), c("report", w$person))
  expect_equal(rows$min_age_min[1], 1440)
  expect_true(is.na(rows$window_start_text[1]))
  expect_equal(c(rows$window_start_text[2], rows$window_end_text[2], rows$rig[2]),
               c("01:00", "05:00", "rig1"))
  expect_equal(c(rows$pair_with[2], rows$scan_interval_min[2]), c(first, 1440))
  expect_type(rows$is_due, "logical")
  expect_equal(db$get_scan_directories(storage_root_id = w$root,
                                       mode = "register")$scan_directory_id, second)

  db$update_scan_directory(second, mode = "off", scan_interval_min = 30,
                           window_start = "22:00", window_end = "04:00")
  db$update_scan_directory(second, clear = c("window", "rig", "pair_with", "notes"))
  row <- db$get_scan_directories(scan_directory_id = second)
  expect_equal(row$mode, "off")
  expect_equal(row$scan_interval_min, 30)
  expect_true(is.na(row$window_start_text) && is.na(row$rig) && is.na(row$pair_with) &&
                is.na(row$notes))
  expect_caras(db$update_scan_directory(2000000000, mode = "off"), "scanDirectoryNotFound")
  expect_caras(db$update_scan_directory(second, rig = "x", clear = "rig"), "clearAndSet")
  expect_caras(db$update_scan_directory(second, clear = "mode"), "invalidValue")
  add <- function(...) {
    do.call(db$add_scan_directory, utils::modifyList(
      list(storage_root_id = w$root, relative_path = "rig2/x", layout = "epsych",
           time_zone = "America/New_York", scan_interval_min = 60), list(...)))
  }
  expect_caras(add(window_start = "01:00"), "invalidWindow")
  expect_caras(add(window_start = "1:00", window_end = "05:00"), "invalidWindow")
  expect_caras(add(window_start = "24:00", window_end = "05:00"), "invalidWindow")
  expect_caras(add(window_start = "03:00", window_end = "03:00"), "invalidWindow")
  expect_caras(add(mode = "on"), "invalidValue")
  expect_caras(add(scan_interval_min = 0), "invalidValue")
  expect_caras(add(scan_interval_min = 1.5), "invalidValue")
  expect_caras(add(min_age_min = -1), "invalidValue")
  # The database's own refusals reach the caller with its message.
  expect_db_error(add(relative_path = "rig1/epsych/sub"))       # nested in rig1/epsych
  expect_db_error(add(time_zone = "EST5"))
  expect_equal(nrow(db$get_scan_directories(storage_root_id = w$root)), 2)

  runs <- db$get_scan_runs(scan_directory_id = first)
  expect_equal(nrow(runs), 0)
  expect_true(all(c("is_running", "details") %in% names(runs)))
  files <- db$get_scan_files(storage_root_id = w$root, path_prefix = "rig1/epsych/",
                             status = "held")
  expect_equal(nrow(files), 0)
  expect_true("mtime_ns" %in% names(files))
  expect_caras(db$get_scan_files(status = "lost"), "invalidValue")
})

test_that("the scan logs are read as stored", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  directory <- db$add_scan_directory(storage_root_id = w$root, relative_path = "rig3/epsych",
                                     layout = "epsych", time_zone = "America/New_York",
                                     scan_interval_min = 60)
  run <- db$run_query(paste0(
    "INSERT INTO lab.scan_run (scan_directory_id, command, mode, tool_version, host) ",
    "VALUES ($1::int, 'run', 'report', 'test', 'here') RETURNING scan_run_id"),
    list(directory))$scan_run_id
  mtime <- "1764300000123456789"                 # more digits than a double holds
  db$run_command(paste0(
    "INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, ",
    "mtime_ns, group_key, status, reason_code, reason) VALUES ($1::bigint, $2::int, $3, 12, ",
    "$4::bigint, 'g', 'held', 'would_correct', 'a person must look')"),
    list(run, w$root, "rig3/epsych/a_b%.mat", mtime))
  files <- db$get_scan_files(storage_root_id = w$root, path_prefix = "rig3/epsych/a_b%",
                             status = "held")
  expect_equal(nrow(files), 1)
  expect_identical(files$mtime_ns, mtime)
  expect_equal(c(files$size_bytes, files$scan_directory_id), c(12, directory))
  expect_equal(files$reason_code, "would_correct")
  expect_equal(db$get_scan_files(scan_run_id = run, latest_per_file = FALSE)$relative_path,
               "rig3/epsych/a_b%.mat")
  expect_equal(nrow(db$get_scan_files(storage_root_id = w$root,
                                      path_prefix = "rig3/epsych/a_bX")), 0)
  runs <- db$get_scan_runs(scan_directory_id = directory, limit = 5)
  expect_equal(runs$scan_run_id, run)
  expect_false(runs$has_result)
  expect_true(runs$is_running)
  expect_true(is.na(runs$outcome))
  expect_equal(db$get_scan_directories(scan_directory_id = directory)$n_held, 1)
  # Once searched, the directory's place is frozen by the database.
  expect_db_error(db$update_scan_directory(directory, relative_path = "rig3/elsewhere"))
  # latest_per_file = NA is not given: the latest row of each file, as by default.
  db$run_command(paste0(
    "INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, status) ",
    "VALUES ($1::bigint, $2::int, $3, 'cleared')"), list(run, w$root, "rig3/epsych/a_b%.mat"))
  expect_equal(db$get_scan_files(scan_run_id = run, latest_per_file = FALSE)$status,
               c("held", "cleared"))
  expect_equal(db$get_scan_files(scan_run_id = run, latest_per_file = NA)$status, "cleared")
})

# ---------------------------------------------------------------------------
# The breeding colony and IACUC protocols
# ---------------------------------------------------------------------------

test_that("breeder pairs, litters and protocols are read", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  dam <- uniq("BF-")
  sire <- uniq("BM-")
  pair <- uniq("P-")
  litter <- uniq("L-")
  code <- uniq("R-")
  for (subject in c(dam, sire)) {
    db$add_subject(subject_id = subject, project_id = w$project,
                   species_code = "meriones_unguiculatus")
  }
  db$run_command(paste0("INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, ",
                        "sire_subject_id, arrived_on) VALUES ($1, $2, $3, '2025-01-10')"),
                 list(pair, dam, sire))
  db$run_command(paste0("INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, ",
                        "n_pups) VALUES ($1, $2, 1, '2025-05-01', 3)"), list(litter, pair))
  db$run_command(paste0("INSERT INTO lab.protocol (code, title, approved_on, expires_on) ",
                        "VALUES ($1, 'Test protocol', '2019-06-26', '2022-06-25')"), list(code))

  expect_equal(db$get_breeder_pairs(pair_code = pair)$dam_subject_id, dam)
  expect_equal(db$get_breeder_pairs(subject_id = sire)$pair_code, pair)
  expect_equal(nrow(db$get_breeder_pairs(subject_id = dam, pair_code = uniq("P-"))), 0)
  litters <- db$get_litters(pair_code = pair)
  expect_equal(litters$litter_id, litter)
  expect_equal(litters$n_pups, 3)
  expect_equal(litters$born_on, as.Date("2025-05-01"))
  expect_equal(db$get_litters(litter_id = litter)$pair_code, pair)
  protocol <- db$get_protocols(code = code)
  expect_equal(names(protocol)[ncol(protocol)], "is_expired")
  expect_true(protocol$is_expired)
  expect_equal(protocol$expires_on, as.Date("2022-06-25"))

  # A birth names a litter that exists.
  event <- db$add_birth_event(subject_id = w$subject, occurred_at = when(), litter_id = litter,
                              dam_subject_id = dam, sire_subject_id = sire)
  expect_equal(db$get_event_detail(event_id = event)$litter_id, litter)
  expect_db_error(db$add_birth_event(subject_id = w$subject, occurred_at = when(),
                                     litter_id = uniq("NO-")), "litter")
})

test_that("protocol assignments are a log with withdrawals", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  old <- uniq("R-OLD-")
  new <- uniq("R-NEW-")
  db$run_command(paste0("INSERT INTO lab.protocol (code, expires_on) VALUES ($1, '2022-06-25'), ",
                        "($2, '2099-06-25')"), list(old, new))
  db$run_command(paste0("INSERT INTO lab.protocol_species_limit (protocol_code, species_code, ",
                        "approved_n, note) VALUES ($1, 'meriones_unguiculatus', 1, 'letter')"),
                 list(new))

  # The Master Log gives no date: the assignment says so, and where it came from.
  first <- db$assign_protocol(w$subject, old, attributes = list(import = list(source_value = old)))
  second <- db$assign_protocol(w$subject, new, assigned_on = as.Date("2025-07-01"),
                               note = "moved")
  expect_true(is.numeric(first) && second > first)
  now <- db$get_protocol_assignments(subject_id = w$subject)
  expect_equal(now$assignment_id, second)
  expect_equal(now$protocol_code, new)
  expect_equal(now$assigned_on, as.Date("2025-07-01"))
  expect_equal(now$assigned_by, w$person)
  expect_true(nzchar(now$assigned_login))
  expect_equal(db$get_protocol_assignments(protocol_code = new)$subject_id, w$subject)
  history <- db$get_protocol_assignments(subject_id = w$subject, current_only = FALSE)
  expect_equal(history$assignment_id, c(first, second))
  expect_equal(history$is_current, c(FALSE, TRUE))
  expect_true(is.na(history$assigned_on[1]))
  expect_equal(jsonlite::fromJSON(history$attributes[1]), list(import = list(source_value = old)))
  expect_equal(w$text(paste0("SELECT assigned_on::text AS v FROM lab.protocol_assignment ",
                             "WHERE assignment_id = $1::bigint"), second), "2025-07-01")
  # current_only = NA is not given: the subjects' protocols now, as by default.
  expect_equal(db$get_protocol_assignments(subject_id = w$subject, current_only = NA)$assignment_id,
               second)

  # What the database refuses reaches the caller with its message.
  expect_db_error(db$assign_protocol(w$subject, new), "is already on protocol")
  expect_db_error(db$assign_protocol(w$subject, old, assigned_on = "2025-06-30"),
                  "which is earlier")
  expect_db_error(db$assign_protocol(w$subject, tolower(new)), "is not registered")
  # What is refused here, before anything is sent.
  expect_caras(db$assign_protocol(w$subject, new, attributes = "{}"), "invalidValue")
  expect_caras(db$assign_protocol(w$subject, new, attributes = list("unnamed")), "invalidValue")
  expect_caras(db$assign_protocol(w$subject, new, assigned_on = "1 July 2025"), "invalidValue")
  expect_caras(db$withdraw_protocol_assignment(second, "  "), "reasonRequired")
  expect_caras(db$withdraw_protocol_assignment(1.5, "a fraction is no id"), "invalidValue")

  # Withdrawn: it stays in the log, marked; the one before is current again
  # and only that one is counted.
  withdrawal <- db$withdraw_protocol_assignment(second, "entered for the wrong animal")
  expect_equal(db$get_protocol_assignments(subject_id = w$subject)$assignment_id, first)
  row <- db$get_protocol_assignments(subject_id = w$subject, current_only = FALSE)[2, ]
  expect_equal(row$assignment_id, second)
  expect_true(row$is_withdrawn)
  expect_false(row$is_current)
  expect_equal(row$withdrawal_id, withdrawal)
  expect_equal(row$withdrawal_reason, "entered for the wrong animal")
  expect_equal(row$withdrawn_by, w$person)
  expect_db_error(db$withdraw_protocol_assignment(second, "again"), "already withdrawn")

  usage <- db$get_protocol_usage(protocol_code = new)
  expect_equal(nrow(usage), 1)
  expect_equal(usage$species_code, "meriones_unguiculatus")
  expect_equal(c(usage$approved_n, usage$n_ever_assigned, usage$n_current_alive,
                 usage$n_remaining), c(1, 0, 0, 1))
  expect_equal(usage$limit_note, "letter")
  usage <- db$get_protocol_usage(protocol_code = old, species_code = "meriones_unguiculatus")
  expect_true(is.na(usage$approved_n))
  expect_equal(c(usage$n_ever_assigned, usage$n_current_alive), c(1, 1))

  # The subject is alive on a protocol that has expired.
  report <- db$check_integrity()
  found <- report[report$check_name == "subject_protocol_expired" & report$subject == w$subject, ]
  expect_equal(found$severity, "error")
  expect_equal(found$detail, paste0("on protocol ", old, " (assignment ", sprintf("%.0f", first),
                                    "), whose approval ended on 2022-06-25"))
})

# ---------------------------------------------------------------------------
# Raw SQL and the integrity report
# ---------------------------------------------------------------------------

test_that("a read-only query cannot write", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  rows <- db$run_read_only_query("SELECT subject_id FROM lab.subject WHERE subject_id = $1",
                                 list(w$subject))
  expect_equal(rows$subject_id, w$subject)
  expect_db_error(db$run_read_only_query(
    "UPDATE lab.subject SET notes = 'x' WHERE subject_id = $1 RETURNING subject_id",
    list(w$subject)), "read-only")
  if (!other_driver) {
    # RPostgres sends one prepared statement; several commands in one text
    # are refused by the server.
    expect_db_error(db$run_read_only_query(
      "SELECT 1; COMMIT; UPDATE lab.subject SET notes = 'x'"))
  }
  expect_true(is.na(db$get_subjects(subject_id = w$subject)$notes))
  expect_equal(db$run_query("SHOW transaction_read_only")$transaction_read_only, "off")
  db$update_subject(w$subject, notes = "still writable")
  expect_equal(db$get_subjects(subject_id = w$subject)$notes, "still writable")
})

test_that("a statement the database refuses leaves nothing open on the connection", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  warned <- character()
  quietly <- function(code) {
    withCallingHandlers(code, warning = function(w) {
      warned <<- c(warned, conditionMessage(w))
      invokeRestart("muffleWarning")
    })
  }
  # Refused when it is executed, inside a transaction of several statements ...
  quietly(expect_db_error(db$add_husbandry_event(subject_id = w$subject, occurred_at = when(),
                                                 measure = "weight", weight_g = -1)))
  quietly(expect_equal(nrow(db$get_subjects(subject_id = w$subject)), 1))
  # ... as one statement on its own ...
  quietly(expect_db_error(db$add_tag("subject", w$subject, "stage:raw")))
  quietly(expect_equal(nrow(db$get_entity_tags("subject", w$subject)), 0))
  # ... and a read refused at execution.
  quietly(expect_db_error(db$run_query("SELECT 1 / $1::int AS x", list(0))))
  quietly(expect_equal(db$run_query("SELECT $1::int AS x", list(7))$x, 7))
  quietly(db$disconnect())
  expect_equal(warned, character())
})

test_that("a connection handed over is never used inside its owner's transaction", {
  skip_without_db()
  w <- new_world()
  # Opened with the driver's own defaults, not this client's.
  connection <- if (other_driver) {
    DBI::dbConnect(RPostgreSQL::PostgreSQL(), dbname = test_db)
  } else {
    DBI::dbConnect(RPostgres::Postgres(), dbname = test_db)
  }
  withr::defer(try(DBI::dbDisconnect(connection), silent = TRUE))
  db <- CarasLabDB$new(connection = connection, person_id = w$person)
  weigh <- function(grams) {
    db$add_husbandry_event(subject_id = w$subject, occurred_at = when(), measure = "weight",
                           weight_g = grams)
  }
  weights <- function() {
    db$run_query(paste0("SELECT h.weight_g::text AS v FROM lab.husbandry_event h ",
                        "JOIN lab.event e USING (event_id) WHERE e.subject_id = $1 ",
                        "ORDER BY h.weight_g"), list(w$subject))$v
  }
  # A write of several statements is a transaction of the client's own ...
  weigh(70.5)
  expect_equal(weights(), "70.5")
  # ... and inside the owner's it is refused, rather than committed with it
  # (a write) or rolled back with it (a read-only query).
  DBI::dbBegin(connection)
  expect_caras(weigh(71), "transactionInProgress")
  expect_caras(db$run_read_only_query("SELECT 1 AS n"), "transactionInProgress")
  DBI::dbRollback(connection)
  expect_equal(weights(), "70.5")
  weigh(71.5)
  expect_equal(weights(), c("70.5", "71.5"))
  expect_equal(db$run_read_only_query("SELECT 1 AS n")$n, 1)
  # bigint is a double here whatever the connection's driver reads it as.
  file <- db$add_artifact(produced_by_event_id = w$recording(), storage_root_id = w$root,
                          relative_path = paste0(w$subject, "/s1/big.dat"),
                          checksum = sha(paste(w$subject, "big")), session_id = w$session,
                          size_bytes = 2^40 + 1)
  row <- db$get_artifacts(artifact_id = file)
  expect_type(row$size_bytes, "double")
  expect_equal(row$size_bytes, 2^40 + 1)
})

test_that("the integrity report and empty results keep their columns", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  artifact <- w$artifact(w$recording(), "raw.dat")
  report <- db$check_integrity()
  expect_equal(names(report), c("severity", "check_name", "subject", "detail"))
  mine <- report[report$subject == artifact, ]
  expect_true("artifact_never_verified" %in% mine$check_name)
  expect_equal(unique(mine$severity), "warning")
  none <- db$get_events(event_id = new_id())
  expect_equal(nrow(none), 0)
  expect_equal(names(none), names(db$get_events(subject_id = w$subject)))
})

test_that("columns come back as the R types the guide lists", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  recording <- w$recording(duration_s = 1800.5, hardware_config = list(gain = 0.195))
  artifact <- w$artifact(recording, "raw.dat", size_bytes = 12000000000)
  db$update_subject(w$subject, date_of_birth = as.Date("2026-01-05"))
  event <- db$get_event_detail(event_id = recording)
  expect_type(event$event_id, "character")                  # uuid
  expect_identical(class(event$event_id), "character")
  expect_s3_class(event$occurred_at, "POSIXct")             # timestamptz
  expect_type(event$n_channels, "integer")                  # integer
  expect_type(event$duration_s, "double")                   # numeric
  expect_equal(event$duration_s, 1800.5)
  expect_identical(class(event$hardware_config), "character")   # jsonb, as JSON text
  expect_identical(class(event$attributes), "character")
  expect_true(is.na(event$probe_id) && is.character(event$probe_id))
  file <- db$get_artifacts(artifact_id = artifact)
  expect_type(file$size_bytes, "double")                    # bigint
  expect_equal(file$size_bytes, 12000000000)
  expect_type(file$storage_root_id, "integer")              # smallint
  subject <- db$get_subjects(subject_id = w$subject)
  expect_s3_class(subject$date_of_birth, "Date")            # date
  expect_type(db$get_projects(project_id = w$project)$is_active, "logical")
  tagged <- db$set_tag("artifact", artifact, "stage:raw")
  expect_type(tagged$assignment_id, "double")
  expect_type(db$get_entity_tags("artifact", artifact)$assignment_id, "double")
})

test_that("the demo script runs", {
  skip_without_db()
  skip_if(other_driver, "the demo opens its own connection, with RPostgres")
  folder <- normalizePath(testthat::test_path(), mustWork = FALSE)
  demo <- NULL
  for (i in 1:8) {
    candidate <- file.path(folder, "examples", "caraslabdb_demo.R")
    if (file.exists(candidate)) demo <- candidate
    folder <- dirname(folder)
  }
  skip_if(is.null(demo), "not inside a checkout of the repository")
  withr::local_envvar(PGDATABASE = test_db)
  output <- utils::capture.output(source(demo, local = new.env()))
  expect_true(any(grepl("demo finished for subject G-", output, fixed = TRUE)))
})

test_that("record_event sent again after a correction still knows the replaced file", {
  # The disposition names the output's row at the time; after the event is
  # corrected the file's current row is a new one of its correction chain,
  # and the 'replaced' row is still recorded: not reported as skipped.
  skip_without_db()
  w <- new_world()
  db <- w$db
  path <- paste0(w$subject, "/s1/corrected.mat")
  old_file <- send_record(w, new_id(), sha("before"),
                          outputs = list(list(storage_root_id = w$root, relative_path = path,
                                              checksum = sha("c v1"))))$output_ids
  event <- new_id()
  digest <- sha("replacing run")
  files <- list(list(storage_root_id = w$root, relative_path = path, checksum = sha("c v2"),
                     replaces = old_file))
  first <- send_record(w, event, digest, outputs = files)
  expect_equal(first$skipped_replaces, character())
  db$supersede_event(event, detail_overrides = list(code_version = "v2"))
  again <- send_record(w, event, digest, outputs = files)
  expect_equal(again$outcome, "existing")
  expect_false(identical(again$output_ids, first$output_ids))     # the corrected row
  expect_equal(again$skipped_replaces, character())
})
