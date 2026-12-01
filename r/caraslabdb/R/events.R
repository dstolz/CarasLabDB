# Events: the append-only log, its corrections, retraction and the integrity
# report. Methods of CarasLabDB; see client.R.

OUTPUT_COLUMNS <- c("artifact_id", "storage_root_id", "relative_path", "checksum",
                    "checksum_algo", "size_bytes", "role", "format", "subject_id",
                    "session_id", "attributes")

# A jsonb object value with member NAME = VALUE added. ATTRIBUTES is NULL
# (none yet), a named list or json_text(). A list gains an element; JSON text
# is edited, the rest kept as written. A member that is there already is an
# error: only record_event sets it.
add_json_member <- function(attributes, name, value, as_array) {
  if (!is_provided(attributes)) attributes <- list()
  if (inherits(attributes, "caraslabdb_json")) {
    return(json_with_member(attributes, name, value, array = as_array))
  }
  if (!is.list(attributes) || (length(attributes) && is.null(names(attributes)))) {
    invalid("attributes must be a named list or json_text(), not ", class(attributes)[1], ".")
  }
  if (name %in% names(attributes)) {
    invalid("attributes cannot set ", name, ": record_event sets it.")
  }
  attributes[name] <- list(if (as_array) I(as.character(value)) else value)
  if (is.null(names(attributes))) names(attributes) <- name
  attributes
}

# A list of named lists from what a caller gave for inputs / outputs: a list
# of named lists, one named list, or a data frame (one row each).
as_records <- function(x, what) {
  if (is.null(x) || length(x) == 0L) return(list())
  if (is.data.frame(x)) {
    return(lapply(seq_len(nrow(x)), function(i) {
      row <- lapply(x, function(column) column[[i]])
      row[vapply(row, is_provided, logical(1))]
    }))
  }
  if (!is.list(x)) invalid(what, " must be a list of named lists.")
  if (!is.null(names(x)) && all(names(x) != "")) return(list(x))    # one record
  for (item in x) {
    if (!is.list(item)) invalid(what, " must be a list of named lists.")
  }
  unname(x)
}

is_digest <- function(text) grepl("^[0-9a-f]{32,128}$", text)

# ---------------------------------------------------------------------------
# Private: the one write path of every event
# ---------------------------------------------------------------------------

# The lab.event insert list shared by all event types.
CarasLabDB$set("private", "event_base", function(
    event_type, occurred_at, event_id = NULL, subject_id = NULL, session_id = NULL,
    notes = NULL, attributes = NULL, recorded_by = NULL, recorded_at = NULL,
    supersedes = NULL) {
  base <- list(event_type = event_type)
  base <- set_if(base, "event_id", check_uuid(event_id, "event_id"))
  base$occurred_at <- required(as_time(occurred_at, "occurred_at"), "occurred_at")
  base <- set_if(base, "subject_id", as_text(subject_id, "subject_id"))
  base <- set_if(base, "session_id", check_uuid(session_id, "session_id"))
  base <- set_if(base, "notes", as_text(notes, "notes"))
  base <- set_if(base, "attributes", attributes)
  base <- set_if(base, "supersedes", check_uuid(supersedes, "supersedes"))
  base <- set_if(base, "recorded_by", private$by(recorded_by, "recorded_by"))
  base <- set_if(base, "recorded_at", as_time(recorded_at, "recorded_at"))
  base
})

# Insert the base event and its detail row in one transaction.
#
# When BASE sets supersedes the new event is a correction, and it takes over
# the superseded event's provenance in the same transaction: its event_input
# edges are copied (unless carry_inputs is FALSE), every active artifact it
# produced is superseded by a row produced by the new event and filed under
# the new event's subject and session, and its current tags, and each
# re-pointed artifact's, are copied onto the new rows. A correction can
# therefore never commit an event whose edges, files or tags are only half
# carried.
CarasLabDB$set("private", "insert_event", function(base, table, detail, carry_inputs = TRUE) {
  private$transact(function() {
    inputs <- list()
    artifacts <- list()
    old <- stored_text(base$supersedes)
    if (is_provided(old)) {
      if (flag_or(carry_inputs, "carry_inputs", TRUE)) {
        inputs <- private$rows_as_text("event_input", "r.event_id = $1::uuid", old,
                                       "artifact_id")
        inputs <- lapply(inputs, function(edge) edge[names(edge) != "event_id"])
      }
      artifacts <- lapply(
        private$rows_as_text("artifact_active", "r.produced_by_event_id = $1::uuid", old,
                             "artifact_id"),
        function(row) private$artifact_successor(row))
    }
    private$insert_event_rows(base, table, detail, inputs, artifacts)
  })
})

# The writes of insert_event. Run only inside a transaction.
CarasLabDB$set("private", "insert_event_rows", function(base, table, detail, inputs,
                                                        artifacts) {
  event_id <- private$insert_returning("event", base, "event_id")
  detail <- put(detail, "event_id", event_id)
  if (!("event_type" %in% names(detail))) detail <- put(detail, "event_type", base$event_type)
  private$insert(table, detail)
  for (edge in inputs) {
    private$insert("event_input", put(edge, "event_id", event_id))
  }
  old <- stored_text(base$supersedes)
  if (is_provided(old)) private$carry_tags("event", old, event_id)
  if (!length(artifacts)) return(event_id)
  # The files follow the corrected event. The new event's subject and
  # session are read back as stored, i.e. after the database has derived the
  # subject from the session, and each re-pointed file is filed under them;
  # where the event names none the file keeps its own. A correction that
  # moves an event to another animal or session thus moves its files too.
  stored <- private$rows_as_text("event", "r.event_id = $1::uuid", event_id, "event_id")
  for (artifact in artifacts) {
    artifact <- put(artifact, "produced_by_event_id", event_id)
    if (length(stored)) {
      for (column in c("subject_id", "session_id")) {
        if (!is.null(stored[[1]][[column]])) {
          artifact <- put(artifact, column, stored[[1]][[column]])
        }
      }
    }
    private$insert_artifact(artifact)
  }
  event_id
})

# Copy the current tags of a superseded event / artifact to its successor.
#
# A correction is a new row, so without this it would start with no tags and
# drop out of every tag filter the original matched. One INSERT ... SELECT
# writes an 'add' row per current tag of OLD_ID, noted "carried forward from
# <OLD_ID>". Retired tags cannot be assigned and are skipped with a
# CarasLabDB_retiredTagsNotCarried warning; lab.fn_check_integrity() keeps
# reporting tag_not_carried_forward until someone re-tags the successor.
# Runs inside the transaction of the successor's insert.
CarasLabDB$set("private", "carry_tags", function(kind, old_id, new_id) {
  pk <- ENTITY_PK[[kind]]
  source <- function(kind_at, old_at) {
    paste0(" FROM ", private$t("tag_current"), " c JOIN ", private$t("tag"),
           " t ON t.tag = c.tag WHERE c.entity_kind = ", kind_at, " AND c.", pk, " = ",
           old_at, "::uuid")
  }
  retired <- private$fetch(
    paste0("SELECT c.tag", source("$1", "$2"), " AND t.retired_at IS NOT NULL ORDER BY c.tag"),
    list(kind, old_id))
  if (nrow(retired)) {
    caras_warn("retiredTagsNotCarried", kind, " ", new_id, " supersedes ", old_id,
               ", whose retired tag(s) ", paste(retired$tag, collapse = ", "),
               " were not carried forward (a retired tag cannot be assigned); ",
               "lab.fn_check_integrity() reports this as tag_not_carried_forward.")
  }
  bound <- binder()
  select <- paste0("SELECT ", bound$text(kind, "::text"), ", ", bound$text(new_id, "::uuid"),
                   ", c.tag, 'add', ",
                   bound$text(paste0("carried forward from ", old_id), "::text"), ", ",
                   bound$text(private$by(NULL), "::uuid"))
  from <- source(bound$text(kind), bound$text(old_id))
  private$run(paste0("INSERT INTO ", private$t("tag_assignment"), " (entity_kind, ", pk,
                     ", tag, op, note, applied_by) ", select, from,
                     " AND t.retired_at IS NULL ORDER BY c.tag"), bound$values())
  invisible(NULL)
})

# ---------------------------------------------------------------------------
# Event inserts, one per event type
#
# Common to every add_*_event method: occurred_at (required, a POSIXct),
# event_id (a uuid the caller minted; default: generated by the database),
# subject_id, session_id, notes, attributes (a named list or json_text()),
# recorded_by (default: the current person), recorded_at and supersedes.
#
# supersedes = old_event_id makes the event a correction of that one. It
# then takes over the old event's provenance in the same transaction, as
# supersede_event does: the input edges are copied (carry_inputs = FALSE
# copies none), every active artifact the old event produced is re-pointed
# at this event and filed under its subject and session, and the current
# tags are carried forward. Each returns the event_id.
# ---------------------------------------------------------------------------

CarasLabDB$set("public", "add_birth_event", function(
    occurred_at, event_id = NULL, subject_id = NULL, session_id = NULL, notes = NULL,
    attributes = NULL, recorded_by = NULL, recorded_at = NULL, supersedes = NULL,
    carry_inputs = TRUE, dam_subject_id = NULL, sire_subject_id = NULL, litter_id = NULL,
    birth_weight_g = NULL) {
  base <- private$event_base("birth", occurred_at, event_id, subject_id, session_id, notes,
                             attributes, recorded_by, recorded_at, supersedes)
  detail <- list()
  detail <- set_if(detail, "dam_subject_id", as_text(dam_subject_id, "dam_subject_id"))
  detail <- set_if(detail, "sire_subject_id", as_text(sire_subject_id, "sire_subject_id"))
  detail <- set_if(detail, "litter_id", as_text(litter_id, "litter_id"))
  detail <- set_if(detail, "birth_weight_g", as_number(birth_weight_g, "birth_weight_g"))
  private$insert_event(base, "birth_event", detail, carry_inputs)
})

# hemisphere is "L", "R" or "bilateral".
CarasLabDB$set("public", "add_surgery_event", function(
    occurred_at, event_id = NULL, subject_id = NULL, session_id = NULL, notes = NULL,
    attributes = NULL, recorded_by = NULL, recorded_at = NULL, supersedes = NULL,
    carry_inputs = TRUE, procedure = NULL, surgeon_id = NULL, anesthesia = NULL,
    target_region = NULL, hemisphere = NULL, stereotax_ap_mm = NULL, stereotax_ml_mm = NULL,
    stereotax_dv_mm = NULL, probe_id = NULL, outcome = NULL) {
  check_member(hemisphere, c("L", "R", "bilateral"), "hemisphere")
  base <- private$event_base("surgery", occurred_at, event_id, subject_id, session_id, notes,
                             attributes, recorded_by, recorded_at, supersedes)
  detail <- list()
  detail <- set_if(detail, "procedure", as_text(procedure, "procedure"))
  detail <- set_if(detail, "surgeon_id", check_uuid(surgeon_id, "surgeon_id"))
  detail <- set_if(detail, "anesthesia", as_text(anesthesia, "anesthesia"))
  detail <- set_if(detail, "target_region", as_text(target_region, "target_region"))
  detail <- set_if(detail, "hemisphere", as_text(hemisphere, "hemisphere"))
  detail <- set_if(detail, "stereotax_ap_mm", as_number(stereotax_ap_mm, "stereotax_ap_mm"))
  detail <- set_if(detail, "stereotax_ml_mm", as_number(stereotax_ml_mm, "stereotax_ml_mm"))
  detail <- set_if(detail, "stereotax_dv_mm", as_number(stereotax_dv_mm, "stereotax_dv_mm"))
  detail <- set_if(detail, "probe_id", check_uuid(probe_id, "probe_id"))
  detail <- set_if(detail, "outcome", as_text(outcome, "outcome"))
  private$insert_event(base, "surgery_event", detail, carry_inputs)
})

# A recording event must reference a session: the database rejects the
# insert without session_id. modality is "ephys", "video", "behavior" or
# "multimodal"; hardware_config is a named list or json_text().
CarasLabDB$set("public", "add_recording_event", function(
    occurred_at, event_id = NULL, subject_id = NULL, session_id = NULL, notes = NULL,
    attributes = NULL, recorded_by = NULL, recorded_at = NULL, supersedes = NULL,
    carry_inputs = TRUE, acquisition_system_code = NULL, probe_id = NULL, modality = NULL,
    sample_rate_hz = NULL, n_channels = NULL, duration_s = NULL, stimulus_protocol = NULL,
    hardware_config = NULL) {
  check_member(modality, c("ephys", "video", "behavior", "multimodal"), "modality")
  base <- private$event_base("recording", occurred_at, event_id, subject_id, session_id, notes,
                             attributes, recorded_by, recorded_at, supersedes)
  detail <- list()
  detail <- set_if(detail, "acquisition_system_code",
                   as_text(acquisition_system_code, "acquisition_system_code"))
  detail <- set_if(detail, "probe_id", check_uuid(probe_id, "probe_id"))
  detail <- set_if(detail, "modality", as_text(modality, "modality"))
  detail <- set_if(detail, "sample_rate_hz", as_number(sample_rate_hz, "sample_rate_hz"))
  detail <- set_if(detail, "n_channels", as_integer(n_channels, "n_channels"))
  detail <- set_if(detail, "duration_s", as_number(duration_s, "duration_s"))
  detail <- set_if(detail, "stimulus_protocol", as_text(stimulus_protocol, "stimulus_protocol"))
  detail <- set_if(detail, "hardware_config", hardware_config)
  private$insert_event(base, "recording_event", detail, carry_inputs)
})

CarasLabDB$set("public", "add_behavior_event", function(
    occurred_at, event_id = NULL, subject_id = NULL, session_id = NULL, notes = NULL,
    attributes = NULL, recorded_by = NULL, recorded_at = NULL, supersedes = NULL,
    carry_inputs = TRUE, task = NULL, paradigm = NULL, stage = NULL, trials_completed = NULL,
    performance = NULL, reward = NULL) {
  base <- private$event_base("behavior", occurred_at, event_id, subject_id, session_id, notes,
                             attributes, recorded_by, recorded_at, supersedes)
  detail <- list()
  detail <- set_if(detail, "task", as_text(task, "task"))
  detail <- set_if(detail, "paradigm", as_text(paradigm, "paradigm"))
  detail <- set_if(detail, "stage", as_text(stage, "stage"))
  detail <- set_if(detail, "trials_completed", as_integer(trials_completed, "trials_completed"))
  detail <- set_if(detail, "performance", as_number(performance, "performance"))
  detail <- set_if(detail, "reward", as_text(reward, "reward"))
  private$insert_event(base, "behavior_event", detail, carry_inputs)
})

# measure says what was measured ('weight', 'health_check',
# 'water_restriction', ...) and is required.
CarasLabDB$set("public", "add_husbandry_event", function(
    occurred_at, measure, event_id = NULL, subject_id = NULL, session_id = NULL, notes = NULL,
    attributes = NULL, recorded_by = NULL, recorded_at = NULL, supersedes = NULL,
    carry_inputs = TRUE, weight_g = NULL, water_ml = NULL, health_status = NULL) {
  base <- private$event_base("husbandry", occurred_at, event_id, subject_id, session_id, notes,
                             attributes, recorded_by, recorded_at, supersedes)
  detail <- list(measure = required(as_text(measure, "measure"), "measure"))
  detail <- set_if(detail, "weight_g", as_number(weight_g, "weight_g"))
  detail <- set_if(detail, "water_ml", as_number(water_ml, "water_ml"))
  detail <- set_if(detail, "health_status", as_text(health_status, "health_status"))
  private$insert_event(base, "husbandry_event", detail, carry_inputs)
})

CarasLabDB$set("public", "add_endpoint_event", function(
    occurred_at, event_id = NULL, subject_id = NULL, session_id = NULL, notes = NULL,
    attributes = NULL, recorded_by = NULL, recorded_at = NULL, supersedes = NULL,
    carry_inputs = TRUE, method = NULL, perfusion_fixative = NULL, tissue_collected = NULL,
    disposition = NULL) {
  base <- private$event_base("endpoint", occurred_at, event_id, subject_id, session_id, notes,
                             attributes, recorded_by, recorded_at, supersedes)
  detail <- list()
  detail <- set_if(detail, "method", as_text(method, "method"))
  detail <- set_if(detail, "perfusion_fixative",
                   as_text(perfusion_fixative, "perfusion_fixative"))
  detail <- set_if(detail, "tissue_collected", as_flag(tissue_collected, "tissue_collected"))
  detail <- set_if(detail, "disposition", as_text(disposition, "disposition"))
  private$insert_event(base, "endpoint_event", detail, carry_inputs)
})

CarasLabDB$set("public", "add_histology_event", function(
    occurred_at, event_id = NULL, subject_id = NULL, session_id = NULL, notes = NULL,
    attributes = NULL, recorded_by = NULL, recorded_at = NULL, supersedes = NULL,
    carry_inputs = TRUE, technique = NULL, target_region = NULL, stain = NULL,
    microscope = NULL) {
  base <- private$event_base("histology", occurred_at, event_id, subject_id, session_id, notes,
                             attributes, recorded_by, recorded_at, supersedes)
  detail <- list()
  detail <- set_if(detail, "technique", as_text(technique, "technique"))
  detail <- set_if(detail, "target_region", as_text(target_region, "target_region"))
  detail <- set_if(detail, "stain", as_text(stain, "stain"))
  detail <- set_if(detail, "microscope", as_text(microscope, "microscope"))
  private$insert_event(base, "histology_event", detail, carry_inputs)
})

# To wire inputs (which artifacts the run consumed) call add_event_input
# afterwards; to register outputs call add_artifact with produced_by_event_id
# set to the returned id. parameters and environment are a named list or
# json_text(); status is "running", "succeeded" or "failed".
CarasLabDB$set("public", "add_analysis_event", function(
    occurred_at, event_id = NULL, subject_id = NULL, session_id = NULL, notes = NULL,
    attributes = NULL, recorded_by = NULL, recorded_at = NULL, supersedes = NULL,
    carry_inputs = TRUE, pipeline_id = NULL, pipeline_name = NULL, code_version = NULL,
    parameters = NULL, environment = NULL, started_at = NULL, finished_at = NULL,
    status = NULL) {
  check_member(status, c("running", "succeeded", "failed"), "status")
  base <- private$event_base("analysis", occurred_at, event_id, subject_id, session_id, notes,
                             attributes, recorded_by, recorded_at, supersedes)
  detail <- list()
  detail <- set_if(detail, "pipeline_id", check_uuid(pipeline_id, "pipeline_id"))
  detail <- set_if(detail, "pipeline_name", as_text(pipeline_name, "pipeline_name"))
  detail <- set_if(detail, "code_version", as_text(code_version, "code_version"))
  detail <- set_if(detail, "parameters", parameters)
  detail <- set_if(detail, "environment", environment)
  detail <- set_if(detail, "started_at", as_time(started_at, "started_at"))
  detail <- set_if(detail, "finished_at", as_time(finished_at, "finished_at"))
  detail <- set_if(detail, "status", as_text(status, "status"))
  private$insert_event(base, "analysis_event", detail, carry_inputs)
})

# Record one sheet of husbandry readings, one event per row, all or none.
#
#   sheet <- data.frame(subject_id = c("G-0421", "G-0422", "G-0423"),
#                       weight_g = c(71.9, NA, 68.2))
#   ids <- db$add_husbandry_batch(sheet, occurred_at = Sys.time())
#
# ROWS is a data frame with a column subject_id and any of weight_g (grams,
# > 0), water_ml (millilitres, >= 0), health_status (text) and notes (text,
# stored on that row's event); NA and blank text mean "no value", and other
# columns are ignored. One husbandry event is written for every row that has
# at least one of those four values; a row with none is skipped.
#
# Everything is validated before anything is written, and the events are
# inserted in one transaction, so a failure on any row -- a subject_id that
# does not exist, say -- leaves none of them behind. Returns the new event
# ids, one per row, NA for a skipped row.
CarasLabDB$set("public", "add_husbandry_batch", function(
    rows, occurred_at = NULL, measure = "weight", notes = NULL, recorded_by = NULL) {
  if (!is.data.frame(rows)) invalid("rows must be a data frame.")
  value_columns <- c("weight_g", "water_ml", "health_status", "notes")
  if (!("subject_id" %in% names(rows))) invalid("rows need a subject_id column.")
  if (!any(value_columns %in% names(rows))) {
    invalid("rows need at least one of the columns ", paste(value_columns, collapse = ", "), ".")
  }
  measure <- as_text(measure, "measure")
  if (is.null(measure) || !nzchar(trimws(measure))) invalid("measure must not be blank.")
  occurred_at <- as_time(occurred_at %||% Sys.time(), "occurred_at")
  if (is.null(occurred_at)) invalid("occurred_at must be a date and time, not NA.")

  count <- nrow(rows)
  text_column <- function(name) {
    if (!(name %in% names(rows))) return(rep(NA_character_, count))
    column <- rows[[name]]
    if (is.factor(column)) column <- as.character(column)
    if (all(is.na(column))) return(rep(NA_character_, count))
    if (!is.character(column)) invalid("rows$", name, " must hold text.")
    column[!is.na(column) & !nzchar(trimws(column))] <- NA_character_
    column
  }
  number_column <- function(name) {
    if (!(name %in% names(rows))) return(rep(NA_real_, count))
    column <- rows[[name]]
    if (all(is.na(column))) return(rep(NA_real_, count))
    if (!is.numeric(column)) {
      invalid("rows$", name, " must be a numeric column (NA where there is no value).")
    }
    as.numeric(column)
  }
  refuse <- function(bad, problem) {
    if (any(bad)) {
      invalid("Row(s) ", paste(which(bad), collapse = ", "), " of rows ", problem,
              ". Nothing was written.")
    }
  }
  subject <- text_column("subject_id")
  weight <- number_column("weight_g")
  water <- number_column("water_ml")
  health <- text_column("health_status")
  note <- text_column("notes")
  has_value <- !is.na(weight) | !is.na(water) | !is.na(health) | !is.na(note)
  refuse(has_value & is.na(subject), "have a value but no subject_id")
  refuse(!is.na(weight) & !(is.finite(weight) & weight > 0),
         "have a weight_g that is not a positive number")
  refuse(!is.na(water) & !(is.finite(water) & water >= 0),
         "have a water_ml that is not zero or a positive number")

  ids <- rep(NA_character_, count)
  to_write <- which(has_value)
  if (!length(to_write)) return(ids)
  by <- private$by(recorded_by, "recorded_by")
  default_note <- as_text(notes, "notes")
  private$transact(function() {
    for (i in to_write) {
      base <- list(event_type = "husbandry", occurred_at = occurred_at,
                   subject_id = subject[i])
      base <- set_if(base, "notes", if (is.na(note[i])) default_note else note[i])
      base <- set_if(base, "recorded_by", by)
      detail <- list(measure = measure)
      detail <- set_if(detail, "weight_g", weight[i])
      detail <- set_if(detail, "water_ml", water[i])
      detail <- set_if(detail, "health_status", health[i])
      ids[i] <<- private$insert_event_rows(base, "husbandry_event", detail, list(), list())
    }
  })
  ids
})

# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------

# Correct an event by inserting a superseding copy; returns the new event_id.
#
#   new <- db$supersede_event(old)                                # exact re-log
#   new <- db$supersede_event(old, notes = "corrected weight")
#   new <- db$supersede_event(old, detail_overrides = list(weight_g = 71.9))
#   new <- db$supersede_event(old, event_overrides = list(session_id = sid))
#   new <- db$supersede_event(old, detail_overrides = list(water_ml = NA))  # clear
#
# The schema is append-only: to "edit" an event a new event of the same type
# is inserted whose supersedes column points at the row it replaces, and the
# event_active view then hides the old row. The names of event_overrides /
# detail_overrides are column names of lab.event / the detail table; a value
# of NULL or NA sets the column to NULL. Every column not overridden is
# carried forward exactly as stored -- read as the text PostgreSQL prints
# for it and written back as that text, so numbers keep their digits and
# timestamps their instant and microseconds. recorded_by is the current
# person; recorded_at is regenerated and recorded_login is stamped by the
# database.
#
# In the same transaction the correction takes over the event's provenance:
# its event_input edges are copied (carry_inputs = FALSE copies none: declare
# the right ones with add_event_input), every active artifact it produced is
# superseded by a copy produced by the new event and filed under its subject
# and session, and the current tags of the event and of each re-pointed
# artifact are copied (retired tags are skipped with a warning). The current
# variables are copied by the database itself.
CarasLabDB$set("public", "supersede_event", function(
    old_event_id, occurred_at = NULL, notes = NULL, event_overrides = list(),
    detail_overrides = list(), carry_inputs = TRUE) {
  if ("supersedes" %in% names(event_overrides)) {
    caras_stop("supersedesNotOverridable",
               "supersedes is set by this method and cannot be overridden.")
  }
  old_id <- required(check_uuid(old_event_id, "old_event_id"), "old_event_id")
  found <- private$rows_as_text("event", "r.event_id = $1::uuid", old_id, "event_id")
  if (!length(found)) caras_stop("eventNotFound", "No event with id ", old_event_id, ".")
  old_event <- found[[1]]
  event_type <- stored_text(old_event$event_type)
  table <- detail_table(event_type)
  found <- private$rows_as_text(table, "r.event_id = $1::uuid", old_id, "event_id")
  if (!length(found)) {
    caras_stop("detailNotFound", "No ", event_type, " detail row for event ", old_event_id, ".")
  }
  old_detail <- found[[1]]
  # Override names become column names, so they must be columns the row has.
  only_names(event_overrides, names(old_event), "event_overrides")
  only_names(detail_overrides, names(old_detail), "detail_overrides")

  # The new base event: every column carried forward except the ones
  # regenerated for the new row, then the overrides.
  base <- old_event[!(names(old_event) %in% c("event_id", "recorded_at", "recorded_by",
                                              "recorded_login", "supersedes"))]
  if (is_provided(occurred_at)) base <- put(base, "occurred_at", as_time(occurred_at, "occurred_at"))
  if (is_provided(notes)) base <- put(base, "notes", as_text(notes, "notes"))
  base <- set_if(base, "recorded_by", private$by(NULL))
  for (name in names(event_overrides)) {
    base <- put(base, name, column_value(name, event_overrides[[name]], "event_overrides"))
  }
  base <- put(base, "supersedes", old_id)        # always the row being replaced

  detail <- old_detail[!(names(old_detail) %in% c("event_id", "event_type"))]
  for (name in names(detail_overrides)) {
    detail <- put(detail, name, column_value(name, detail_overrides[[name]],
                                             "detail_overrides"))
  }
  private$insert_event(base, table, detail, carry_inputs)
})

# ---------------------------------------------------------------------------
# A record that is safe to send twice
# ---------------------------------------------------------------------------

# Write an event, its input edges and its output files once, as one transaction.
#
#   out <- db$record_event(
#     "analysis", event_id = eid, digest = d, occurred_at = t, session_id = sid,
#     detail = list(pipeline_name = "my_toolbox/signals", code_version = "c677202",
#                   parameters = json_text(options_json), status = "succeeded"),
#     inputs = list(list(artifact_id = raw_id, role = "raw")),
#     outputs = list(list(artifact_id = aid, storage_root_id = 1,
#                         relative_path = "G-0421/s1/s1_extract.mat",
#                         checksum = sha256_hex, size_bytes = n, role = "lfp")))
#
# For a client that records work while the database may be out of reach: it
# mints the event's id (and its files' ids) itself and sends the record when
# it can, possibly more than once. In one transaction:
#   1. An event with id event_id whose attributes.client_digest equals digest
#      is this same record, sent before: nothing is written (outcome
#      "existing"), and what that send left out is reported again:
#      skipped_inputs lists the inputs the event still has no edge to,
#      skipped_replaces the "replaces" rows still not recorded as replaced by
#      the output (so a caller that lost the first answer can still add
#      them). One with another digest is a different record under that id:
#      CarasLabDB_idConflict.
#   2. An output file already registered with exactly those bytes at that
#      path (storage root, relative path, checksum; the path compared as
#      lab.fn_normalized_path writes it, so 'S1\s1\a.mat' is 'S1/s1/a.mat')
#      is not registered again: the output keeps the file's active row,
#      "unchanged" says so and the event lists it in
#      attributes.unchanged_outputs. A file whose rows are all withdrawn
#      (retracted, or corrected to describe another file) is refused
#      (CarasLabDB_fileWithdrawn).
#   3. The event (attributes gain client_digest) and its detail row.
#   4. Its input edges. An input artifact the database does not have is an
#      error, or with missing_inputs = "skip" it is left out and listed in
#      skipped_inputs, to be added later with
#      add_event_input(..., if_exists = "skip").
#   5. The new output files, produced by this event. An output that names no
#      subject or session is filed under the event's.
#   6. What became of the files the outputs took the place of: an output
#      whose "replaces" names the row of the bytes it overwrote at the same
#      path records that row as 'replaced' by it; a file already registered
#      (step 2) that had been recorded as gone is 'restored'. Both as of
#      detail$finished_at, else occurred_at.
# Any failure rolls the whole transaction back.
#
# event_type is "analysis", "recording", "behavior" or "husbandry"; detail
# holds that type's detail columns (record_event_columns). digest is the
# caller's digest of what it records, 32 to 128 hexadecimal digits. inputs
# are named lists with artifact_id and optionally role; outputs are named
# lists with storage_root_id, relative_path and checksum, and optionally
# artifact_id, checksum_algo, size_bytes, role, format, subject_id,
# session_id, attributes and replaces. Any other name is an error: names
# become column names.
#
# Returns a list: event_id, outcome ("inserted" or "existing"), output_ids
# (one per output: the row that now describes that file; NA if none),
# unchanged (one logical per output), skipped_inputs, skipped_replaces.
CarasLabDB$set("public", "record_event", function(
    event_type, event_id, digest, occurred_at, subject_id = NULL, session_id = NULL,
    notes = NULL, attributes = NULL, recorded_by = NULL, recorded_at = NULL,
    detail = list(), inputs = list(), outputs = list(), missing_inputs = "error") {
  columns <- record_event_columns(event_type)
  if (!is.character(missing_inputs) || length(missing_inputs) != 1L ||
        !(missing_inputs %in% c("error", "skip"))) {
    invalid("missing_inputs must be one of: error, skip.")
  }
  event_id <- check_uuid(event_id, "event_id")
  if (is.null(event_id)) invalid("event_id is required: the caller mints the event's id.")
  cleaned <- if (is.character(digest) && length(digest) == 1L && !is.na(digest)) {
    tolower(trimws(as.character(digest)))
  } else {
    ""
  }
  if (!is_digest(cleaned)) {
    invalid("digest must be 32 to 128 hexadecimal digits (got '",
            paste(format(digest), collapse = ", "), "').")
  }

  detail <- detail %||% list()
  if (!is.list(detail)) invalid("detail must be a named list.")
  only_names(detail, columns, "detail")
  detail <- detail[vapply(detail, is_provided, logical(1))]
  # Held to the column's kind; a POSIXlt time becomes the POSIXct it is.
  for (name in names(detail)) {
    detail <- put(detail, name, column_value(name, detail[[name]], "detail"))
  }
  if (event_type == "analysis") {
    check_member(detail$status, c("running", "succeeded", "failed"), "detail$status")
  }

  edges <- list()
  for (item in as_records(inputs, "inputs")) {
    only_names(item, c("artifact_id", "role"), "inputs")
    artifact_id <- check_uuid(item$artifact_id, "inputs artifact_id")
    if (is.null(artifact_id)) invalid("inputs[[", length(edges) + 1L, "]] has no artifact_id.")
    edge <- list(artifact_id = artifact_id)
    edges[[length(edges) + 1L]] <- set_if(edge, "role", as_text(item$role, "inputs role"))
  }
  input_ids <- vapply(edges, function(e) e$artifact_id, character(1))
  if (anyDuplicated(input_ids)) invalid("inputs names an artifact more than once.")

  files <- list()
  replaces <- character()
  for (item in as_records(outputs, "outputs")) {
    index <- length(files) + 1L
    only_names(item, c(OUTPUT_COLUMNS, "replaces"), "outputs")
    row <- item[vapply(item, is_provided, logical(1))]
    for (name in names(row)) row <- put(row, name, column_value(name, row[[name]], "outputs"))
    for (needed in c("storage_root_id", "relative_path", "checksum")) {
      if (!(needed %in% names(row))) invalid("outputs[[", index, "]] has no ", needed, ".")
    }
    if ("artifact_id" %in% names(row)) {
      row$artifact_id <- check_uuid(row$artifact_id, "outputs artifact_id")
    }
    replaces[index] <- check_uuid(row$replaces, "outputs replaces") %||% NA_character_
    row$replaces <- NULL
    check_member(row$checksum_algo, c("sha256", "md5", "blake3"), "outputs checksum_algo")
    row$storage_root_id <- as_integer(row$storage_root_id, "outputs storage_root_id")
    row$relative_path <- as_text(row$relative_path, "outputs relative_path")
    # As the database stores it (trg_artifact_normalize).
    row$checksum <- tolower(trimws(as_text(row$checksum, "outputs checksum")))
    files[[index]] <- row
  }
  places <- vapply(files, function(f) paste0(number_text(f$storage_root_id), ":",
                                             f$relative_path), character(1))
  if (anyDuplicated(places)) invalid("outputs names one file (root and path) more than once.")

  # The digest goes into the event's attributes, where step 1 of a later
  # send finds it.
  attributes <- add_json_member(attributes, "client_digest", cleaned, FALSE)
  base <- private$event_base(event_type, occurred_at, event_id, subject_id, session_id,
                             notes, NULL, recorded_by, recorded_at, NULL)
  # Bound here, so a value that cannot be written fails before any statement.
  private$columns(detail, binder())
  for (row in files) private$columns(row, binder())

  private$transact(function() {
    private$record_event_rows(event_type, base, detail, cleaned, attributes, edges, files,
                              replaces, missing_inputs == "skip")
  })
})

# The writes of record_event. Run only inside a transaction.
CarasLabDB$set("private", "record_event_rows", function(
    event_type, base, detail, digest, attributes, inputs, outputs, replaces, skip_missing) {
  event_id <- base$event_id
  count <- length(outputs)
  out <- list(event_id = event_id, outcome = "inserted",
              output_ids = rep(NA_character_, count), unchanged = rep(FALSE, count),
              skipped_inputs = character(), skipped_replaces = character())

  # 1. This record sent before, or another record under this id.
  found <- private$fetch(
    paste0("SELECT coalesce(attributes->>'client_digest', '') AS client_digest, ",
           "coalesce(attributes->'unchanged_outputs', '[]'::jsonb)::text AS unchanged_outputs ",
           "FROM ", private$t("event"), " WHERE event_id = $1::uuid"), list(event_id))
  if (nrow(found)) {
    stored <- found$client_digest[1]
    if (!same_text(stored, digest)) {
      caras_stop("idConflict", "Event ", event_id, " is in the database already as a ",
                 "different record (digest '", stored, "', not ", digest,
                 "). Nothing was written.")
    }
    out$outcome <- "existing"
    listed <- as.character(unlist(json_parse(found$unchanged_outputs[1])))
    for (k in seq_len(count)) {
      out$output_ids[k] <- private$current_file_row(outputs[[k]])$id
      out$unchanged[k] <- !is.na(out$output_ids[k]) && out$output_ids[k] %in% listed
    }
    # What the first send left out (missing_inputs = "skip") stays out until
    # it is added: it is reported again, so a caller that lost the answer to
    # that send can still add it later. An input is left out while the event
    # has no edge to it; a "replaces" row while it has no 'replaced'
    # disposition naming a version of the output's row (a correction of the
    # event since gives the file a new row).
    if (length(inputs)) {
      ids <- vapply(inputs, function(e) e$artifact_id, character(1))
      have <- private$fetch(
        paste0("SELECT artifact_id::text AS artifact_id FROM ", private$t("event_input"),
               " WHERE event_id = $1::uuid"), list(event_id))$artifact_id
      out$skipped_inputs <- ids[!(ids %in% have)]
    }
    for (k in seq_len(count)) {
      replaced <- replaces[k]
      if (is.na(replaced) || same_text(replaced, out$output_ids[k])) next
      recorded <- FALSE
      if (!is.na(out$output_ids[k])) {
        recorded <- nrow(private$fetch(
          paste0("SELECT 1 AS recorded FROM ", private$t("artifact_disposition"),
                 " WHERE artifact_id = $1::uuid AND disposition = 'replaced'",
                 " AND successor_artifact_id IN (SELECT ",
                 private$t("fn_artifact_versions"), "($2::uuid))"),
          list(replaced, out$output_ids[k]))) > 0L
      }
      if (!recorded) out$skipped_replaces <- c(out$skipped_replaces, replaced)
    }
    return(out)
  }

  # 2. Output files registered already with these bytes at this path: the
  # file's active row is reused. A file whose rows have all been withdrawn
  # (retracted, or corrected to describe another file) is refused: its row
  # must not be reused, and a second original row for it cannot be
  # registered. The paths are compared as the database writes them, here
  # too: two outputs that are one file ('S1\a.mat', 'S1/a.mat') are refused.
  looked_up <- lapply(outputs, function(row) private$current_file_row(row))
  places <- vapply(seq_len(count), function(k) {
    paste0(number_text(outputs[[k]]$storage_root_id), ":", looked_up[[k]]$path)
  }, character(1))
  if (anyDuplicated(places)) invalid("outputs names one file (root and path) more than once.")
  for (k in seq_len(count)) {
    if (!is.na(looked_up[[k]]$id)) {
      out$output_ids[k] <- looked_up[[k]]$id
      out$unchanged[k] <- TRUE
    } else if (!is.na(looked_up[[k]]$gone)) {
      row <- outputs[[k]]
      caras_stop("fileWithdrawn", "outputs[[", k, "]]: no active row describes the file ",
                 row$relative_path, " (storage root ", number_text(row$storage_root_id),
                 ", checksum ", row$checksum, "); it is registered only by ",
                 looked_up[[k]]$gone, ". Nothing was written: a withdrawn row is not reused, ",
                 "and the file cannot be registered a second time. To register it again, ",
                 "supersede that row's current version (supersede_artifact).")
    }
  }
  if (any(out$unchanged)) {
    attributes <- add_json_member(attributes, "unchanged_outputs",
                                  out$output_ids[out$unchanged], TRUE)
  }
  base <- put(base, "attributes", attributes)

  # 3. The event and its detail row.
  private$insert_event_rows(base, detail_table(event_type), detail, list(), list())

  # 4. Its input edges.
  if (skip_missing && length(inputs)) {
    ids <- vapply(inputs, function(e) e$artifact_id, character(1))
    present <- private$fetch(
      paste0("SELECT artifact_id::text AS artifact_id FROM ", private$t("artifact"),
             " WHERE artifact_id = ANY($1::uuid[])"), list(array_literal(ids)))$artifact_id
    out$skipped_inputs <- ids[!(ids %in% present)]
    inputs <- inputs[ids %in% present]
  }
  for (edge in inputs) private$insert("event_input", put(edge, "event_id", event_id))

  # 5. The new output files. One that names no subject or session takes the
  # event's as stored (after the database derived the subject from the
  # session); one that names others is left for the database to refuse -- it
  # is never re-filed here.
  by <- private$by(base$recorded_by, "recorded_by")
  stored <- list()
  if (!all(out$unchanged)) {
    stored <- private$rows_as_text("event", "r.event_id = $1::uuid", event_id, "event_id")
  }
  for (k in seq_len(count)) {
    if (out$unchanged[k]) next
    artifact <- put(outputs[[k]], "produced_by_event_id", event_id)
    for (column in c("subject_id", "session_id")) {
      if (!(column %in% names(artifact)) && length(stored) && !is.null(stored[[1]][[column]])) {
        artifact <- put(artifact, column, stored[[1]][[column]])
      }
    }
    artifact <- set_if(artifact, "created_by", by)
    out$output_ids[k] <- private$insert_artifact(artifact)
  }

  # 6. What became of the files the outputs took the place of, as of when
  # the run finished.
  done_at <- base$occurred_at
  if (inherits(detail$finished_at, "POSIXct")) done_at <- detail$finished_at
  for (k in which(out$unchanged)) {
    # The same bytes written again: if the file had been recorded as gone,
    # it is back.
    latest <- private$fetch(
      paste0("SELECT disposition FROM ", private$t("artifact_disposition_latest"),
             " WHERE artifact_id = $1::uuid"), list(out$output_ids[k]))
    if (nrow(latest) && !same_text(latest$disposition[1], "restored")) {
      values <- list(artifact_id = out$output_ids[k], disposition = "restored",
                     occurred_at = done_at)
      private$insert("artifact_disposition", set_if(values, "recorded_by", by))
    }
  }
  for (k in seq_len(count)) {
    replaced <- replaces[k]
    if (is.na(replaced) || same_text(replaced, out$output_ids[k])) next
    if (skip_missing) {
      there <- private$fetch(paste0("SELECT 1 AS present FROM ", private$t("artifact"),
                                    " WHERE artifact_id = $1::uuid"), list(replaced))
      if (!nrow(there)) {
        out$skipped_replaces <- c(out$skipped_replaces, replaced)
        next
      }
    }
    values <- list(artifact_id = replaced, disposition = "replaced",
                   successor_artifact_id = out$output_ids[k], occurred_at = done_at)
    private$insert("artifact_disposition", set_if(values, "recorded_by", by))
  }
  out
})

# The file ARTIFACT describes, as a list: id (its active row, or NA), gone
# (when the file has rows but none is active -- retracted, or superseded by a
# correction that describes another file -- the last of them and what became
# of it; else NA) and path. The path is compared as the database writes it,
# lab.fn_normalized_path(<given>), the one definition ('S1\a.mat' is
# 'S1/a.mat'); path is that text. trg_artifact_unique_active allows one
# active row per (root, path, checksum).
CarasLabDB$set("private", "current_file_row", function(artifact) {
  bound <- binder()
  path <- bound$add(artifact$relative_path)
  root <- bound$add(artifact$storage_root_id)
  checksum <- bound$add(artifact$checksum)
  sql <- paste0(
    "SELECT p.relative_path, coalesce(v.artifact_id::text, '') AS artifact_id, ",
    "CASE WHEN v.artifact_id IS NULL THEN 'none' WHEN v.is_current THEN 'active' ",
    "WHEN v.is_retracted THEN 'retracted' ELSE 'superseded' END AS state, ",
    "coalesce(v.superseded_by::text, '') AS superseded_by ",
    "FROM (SELECT ", private$t("fn_normalized_path"), "(", path, ") AS relative_path) p ",
    "LEFT JOIN ", private$t("artifact_version"), " v ON v.storage_root_id = ", root,
    " AND v.relative_path = p.relative_path AND v.checksum = ", checksum,
    " ORDER BY v.is_current DESC, (v.superseded_by IS NULL) DESC, ",
    "v.created_at DESC, v.artifact_id")
  found <- private$fetch(sql, bound$values())
  out <- list(id = NA_character_, gone = NA_character_, path = found$relative_path[1])
  state <- found$state[1]
  if (same_text(state, "active")) {
    out$id <- found$artifact_id[1]
  } else if (same_text(state, "retracted")) {
    out$gone <- paste0("artifact ", found$artifact_id[1], ", which was retracted")
  } else if (same_text(state, "superseded")) {
    out$gone <- paste0("artifact ", found$artifact_id[1], ", which was superseded by artifact ",
                       found$superseded_by[1])
  }
  out
})

# ---------------------------------------------------------------------------
# Provenance edges
# ---------------------------------------------------------------------------

# Record that an event consumed an artifact (event_input edge). An edge that
# is already recorded is an error, or with if_exists = "skip" is left as it
# is (the result is then FALSE). Edges are immutable: a skipped edge keeps
# its own role.
CarasLabDB$set("public", "add_event_input", function(event_id, artifact_id, role = NULL,
                                                     if_exists = "error") {
  if (!is.character(if_exists) || length(if_exists) != 1L ||
        !(if_exists %in% c("error", "skip"))) {
    invalid("if_exists must be one of: error, skip.")
  }
  values <- list(event_id = required(check_uuid(event_id, "event_id"), "event_id"),
                 artifact_id = required(check_uuid(artifact_id, "artifact_id"), "artifact_id"))
  values <- set_if(values, "role", as_text(role, "role"))
  if (if_exists == "error") {
    private$insert("event_input", values)
    return(TRUE)
  }
  !is.null(private$insert("event_input", values, returning = "event_id",
                          suffix = " ON CONFLICT (event_id, artifact_id) DO NOTHING"))
})

CarasLabDB$set("public", "get_event_inputs", function(event_id = NULL, artifact_id = NULL) {
  private$select_from(
    "event_input", list(event_id = check_uuid(event_id, "event_id"),
                        artifact_id = check_uuid(artifact_id, "artifact_id")),
    order_by = "event_id, artifact_id")
})

# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------

# Base event rows, newest first (occurred_at DESC, event_id).
#
# By default only active rows are returned: events that have been neither
# superseded nor retracted. active_only = FALSE reads lab.event_version
# instead, i.e. every version of every event, with the columns
# superseded_by, is_retracted and is_current.
#
# tags / any_tags / not_tags are character vectors of tags ("stage:raw", a
# bare tag such as "auditory_cortex", or a wildcard "ns:*"). A row is kept
# when it currently carries every tag in tags, at least one in any_tags
# (when given) and none in not_tags; the semantics are lab.fn_tag_match's.
# A token that names a namespace or tag that does not exist raises
# CarasLabDB_tagFilterProblem instead of matching nothing.
CarasLabDB$set("public", "get_events", function(
    event_id = NULL, event_type = NULL, subject_id = NULL, session_id = NULL,
    active_only = NULL, limit = NULL, tags = NULL, any_tags = NULL, not_tags = NULL) {
  bound <- binder()
  private$select_from(
    if (private$active(active_only)) "event_active" else "event_version",
    list(event_id = check_uuid(event_id, "event_id"),
         event_type = as_text(event_type, "event_type"),
         subject_id = as_text(subject_id, "subject_id"),
         session_id = check_uuid(session_id, "session_id")),
    order_by = "occurred_at DESC, event_id", limit = limit, bound = bound,
    extra = private$tag_where("event", tags, any_tags, not_tags, bound))
})

# A base event joined to its type-specific detail table (one row). Reads
# event_active unless active_only = FALSE, so a superseded or retracted
# event is reported as not found (CarasLabDB_eventNotFound) rather than
# returned as if it were current.
CarasLabDB$set("public", "get_event_detail", function(event_id, active_only = NULL) {
  source <- private$t(if (private$active(active_only)) "event_active" else "event")
  event_id <- required(check_uuid(event_id, "event_id"), "event_id")
  found <- private$fetch(paste0("SELECT event_type FROM ", source,
                                " WHERE event_id = $1::uuid"), list(event_id))
  if (!nrow(found)) caras_stop("eventNotFound", "No event with id ", event_id, ".")
  table <- private$t(detail_table(found$event_type[1]))
  # JOIN ... USING emits event_id and event_type once, then the other
  # lab.event columns, then the other detail columns.
  private$fetch(paste0("SELECT * FROM ", source, " e JOIN ", table,
                       " d USING (event_id, event_type) WHERE event_id = $1::uuid"),
                list(event_id))
})

# ---------------------------------------------------------------------------
# Retraction and the integrity report
# ---------------------------------------------------------------------------

# Withdraw an event that should never have been recorded; returns the
# retraction_id. A correction (supersede_event) replaces a statement of fact
# with a better one; a retraction withdraws a row that should not exist at
# all. The event stays in the database, but event_active -- and so the
# readers by default -- stop returning it. Only the current version of an
# event can be retracted, and only once. The files the event produced are
# not retracted with it: check_integrity reports them as
# artifact_producer_retracted until each is retracted or re-pointed.
CarasLabDB$set("public", "retract_event", function(event_id, reason, retracted_by = NULL) {
  private$retract("event", event_id, reason, retracted_by)
})

# Withdraw an artifact (file registration) made by mistake; returns the
# retraction_id. The row stays, and artifact_active -- so get_artifacts by
# default -- stops returning it. Nothing on disk is touched.
CarasLabDB$set("public", "retract_artifact", function(artifact_id, reason,
                                                      retracted_by = NULL) {
  private$retract("artifact", artifact_id, reason, retracted_by)
})

CarasLabDB$set("private", "retract", function(kind, entity_id, reason, by) {
  if (!is.character(reason) || length(reason) != 1L || is.na(reason) ||
        !nzchar(trimws(reason))) {
    caras_stop("reasonRequired", "A reason is required to retract an ", kind,
               ": say why the row is withdrawn.")
  }
  entity_id <- required(check_uuid(entity_id, paste0(kind, "_id")), paste0(kind, "_id"))
  bound <- binder()
  sql <- paste0("SELECT ", private$t("fn_retract"), "(", bound$text(kind), ", ",
                bound$text(entity_id, "::uuid"), ", ", bound$text(reason), ", ",
                bound$text(private$by(by, "retracted_by"), "::uuid"), ") AS retraction_id")
  as.numeric(private$fetch(sql, bound$values())$retraction_id[1])
})

# The retraction log, oldest first: which events and artifacts were
# withdrawn, and why.
CarasLabDB$set("public", "get_retractions", function(kind = NULL, event_id = NULL,
                                                     artifact_id = NULL) {
  check_member(kind, c("event", "artifact"), "kind")
  private$select_from(
    "retraction", list(entity_kind = as_text(kind, "kind"),
                       event_id = check_uuid(event_id, "event_id"),
                       artifact_id = check_uuid(artifact_id, "artifact_id")),
    order_by = "retraction_id")
})

# The database's integrity report (lab.fn_check_integrity()). One row per
# finding, errors first: severity ('error' or 'warning'), check_name, subject
# (the id of the row concerned) and detail. No rows means nothing needs
# attention.
CarasLabDB$set("public", "check_integrity", function() {
  private$fetch(paste0(
    "SELECT severity, check_name, subject, detail FROM ", private$t("fn_check_integrity"),
    "() ORDER BY (severity = 'error') DESC, severity, check_name, subject"))
})
