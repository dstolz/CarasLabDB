# CarasLabDB from R -- usage walkthrough.
#
# The R counterpart of examples/carasLabDB_demo.m: connect, reference data, a
# subject and a session, a recording and its file, tags, variables, an
# analysis that consumes the file, retrieval, lineage, a correction and a
# retraction. A script for reading and adapting. It assumes a reachable
# database whose schema was created from design_docs/schema.sql, and writes
# to it: point it at a scratch database, not at the lab's.
#
#   R CMD INSTALL r/caraslabdb        # from a checkout of the repository
#   PGHOST=localhost PGDATABASE=lab_test PGUSER=jdoe Rscript examples/caraslabdb_demo.R
#
# Every name it creates ends in a random suffix, so it can be run again.

library(caraslabdb)

suffix <- paste(sample(c(letters, 0:9), 8, replace = TRUE), collapse = "")
sha256 <- function(text) digest::digest(text, algo = "sha256", serialize = FALSE)

# --- Connect ----------------------------------------------------------------
# Host, database, login and password come from the PG* environment variables
# and the password file (~/.pgpass); any of them can be given here instead
# (host =, dbname =, user =, password =). With a login of your own that the
# administrator has mapped to you (lab.person.db_login) the current person is
# taken from the login; otherwise name one with person_email =.
db <- suppressWarnings(CarasLabDB$new())      # "no current person", set below
stopifnot(db$is_open())

person <- db$add_person(full_name = paste("Demo Person", suffix),
                        email = paste0("demo.", suffix, "@lab.test"))
invisible(db$set_person(person_id = person))

# --- Reference rows, a project, a subject and a session ---------------------
root <- db$add_storage_root(name = paste0("nas-demo-", suffix),
                            description = "demo storage root")
invisible(db$add_probe(manufacturer = "Cambridge NeuroTech", model = "H6", n_channels = 64,
             geometry = list(layout = "linear", pitch_um = 20)))

project <- db$add_project(name = paste("Gerbil AC plasticity", suffix),
                          started_on = as.Date("2026-01-01"))
invisible(db$add_project_member(project_id = project, person_id = db$current_person_id,
                                role = "PI"))
invisible(db$add_project_artifact(project_id = project, title = "Grant aims", kind = "google_doc",
                        uri = "https://docs.google.com/document/d/abc123/edit"))

subject <- paste0("G-", suffix)
invisible(db$add_subject(subject_id = subject, project_id = project,
               species_code = "meriones_unguiculatus", sex = "M",
               date_of_birth = as.Date("2026-01-15")))

now <- Sys.time()                              # a POSIXct is an instant
folder <- paste0(subject, "/2026-07-02_pen1")
session <- db$add_session(subject_id = subject, label = "2026-07-02_pen1",
                          storage_root_id = root, relative_path = folder, started_at = now,
                          rig = "rig-A")

# --- A recording event (it must reference a session) and its raw file -------
recording <- db$add_recording_event(
  subject_id = subject, session_id = session, occurred_at = now,
  acquisition_system_code = "intan_rhx", sample_rate_hz = 30000, n_channels = 64,
  duration_s = 1800, hardware_config = list(gain = 200, reference = "common_median"))

raw <- db$add_artifact(
  produced_by_event_id = recording, storage_root_id = root, session_id = session,
  relative_path = paste0(folder, "/raw.dat"), checksum = sha256(paste("raw", suffix)),
  size_bytes = 12000000000, role = "raw", format = "dat")
# A file that is on disk is registered from its path instead; the size, the
# SHA-256 and the path relative to the storage root's mount are worked out:
#   db$add_artifact_from_file("/mnt/data/G-0421/2026-07-02_pen1/raw.dat",
#                             produced_by_event_id = recording, storage_root_id = root,
#                             root_path = "/mnt/data", role = "raw", session_id = session)

# --- Tags ---------------------------------------------------------------------
invisible(db$set_tag("artifact", raw, "stage:raw"))
stopifnot(!db$set_tag("artifact", raw, "stage:raw")$changed)      # already set
invisible(db$add_tag("artifact", raw, c("topic:tonotopy", "pilot"),
                     note = "first penetration"))
invisible(db$set_tag("subject", subject, "cohort:a"))
invisible(db$set_tag("artifact", raw, "stage:preprocessed"))     # replaces stage:raw
cat("tags:", db$get_entity_tags("artifact", raw)$tag, "\n")
cat("preprocessed files of the session:",
    nrow(db$get_artifacts(session_id = session, tags = "stage:preprocessed",
                          not_tags = "qc:fail")), "\n")

# --- Variables ---------------------------------------------------------------
invisible(db$set_variable("session", session, "Probe Depth", 1200, units = "um"))
invisible(db$set_variable("session", session, "probe depth", 1350))    # an update
cat("probe depth:", db$get_variables("session", session)$value, "um\n")

# --- An analysis run that consumes the raw file and produces spikes ---------
analysis <- db$add_analysis_event(
  subject_id = subject, session_id = session, occurred_at = now, pipeline_name = "kilosort4",
  code_version = "v4.0.1", parameters = json_text('{"Th": [9, 3], "nblocks": 5}'),
  started_at = now, finished_at = now + 40 * 60, status = "succeeded")
invisible(db$add_event_input(event_id = analysis, artifact_id = raw, role = "raw"))
spikes <- db$add_artifact(
  produced_by_event_id = analysis, storage_root_id = root, session_id = session,
  relative_path = paste0(folder, "/spikes.npy"), checksum = sha256(paste("spikes", suffix)),
  role = "spikes", format = "npy")

# --- Retrieval (the *_active views by default) ------------------------------
events <- db$get_events(subject_id = subject)              # a data frame
print(events[, c("event_type", "occurred_at")])
detail <- db$get_event_detail(event_id = recording)
cat("recording:", detail$sample_rate_hz, "Hz,", detail$n_channels, "channels\n")
lineage <- db$artifact_lineage(spikes, direction = "up")
cat("spikes derive from:", lineage$artifact_id[lineage$depth > 0], "\n")

# --- Husbandry: one sheet, one transaction ----------------------------------
ids <- db$add_husbandry_batch(data.frame(subject_id = subject, weight_g = 71.9),
                              occurred_at = now)

# --- A correction: a superseding copy, never an UPDATE ----------------------
corrected <- db$supersede_event(ids[1], detail_overrides = list(weight_g = 72.4),
                                notes = "scale re-read")
stopifnot(nrow(db$get_events(event_id = ids[1])) == 0)      # the old row is history now
stopifnot(db$get_events(event_id = ids[1], active_only = FALSE)$superseded_by == corrected)

# --- A retraction: a row that should never have been recorded ---------------
twice <- db$add_husbandry_event(subject_id = subject, occurred_at = now, measure = "weight",
                                weight_g = 72.4)
invisible(db$retract_event(twice, "entered twice"))

report <- db$check_integrity()
cat("integrity findings for this demo's files:",
    sort(unique(report$check_name[report$subject %in% c(raw, spikes)])), "\n")
db$disconnect()
cat("demo finished for subject", subject, "\n")
