# Reference tables, projects, subjects and sessions (the mutable tables).
# Methods of CarasLabDB; see client.R.

# "column = NULL" added to VALUES for each column named in CLEAR. The names
# must come from CLEARABLE, the fixed list of nullable columns the calling
# method edits, so a caller's text can only select one of those identifiers.
# A column that is also set raises CarasLabDB_clearAndSet.
apply_clear <- function(values, clear, clearable) {
  columns <- unique(clear %||% character())
  if (!is.character(columns) || anyNA(columns) || !all(columns %in% clearable)) {
    invalid("clear must name columns from: ", paste(clearable, collapse = ", "), ".")
  }
  both <- intersect(columns, names(values))
  if (length(both)) {
    caras_stop("clearAndSet", "A column cannot be both cleared and set: ",
               paste(both, collapse = ", "), ".")
  }
  for (column in columns) values <- put(values, column, NULL)
  values
}

required <- function(value, what) {
  if (!is_provided(value)) invalid(what, " is required.")
  value
}

# ---------------------------------------------------------------------------
# Reference / lookup inserts
# ---------------------------------------------------------------------------

CarasLabDB$set("public", "add_person", function(full_name, email = NULL, role = NULL,
                                                is_active = TRUE) {
  values <- list(full_name = required(as_text(full_name, "full_name"), "full_name"))
  values <- set_if(values, "email", as_text(email, "email"))
  values <- set_if(values, "role", as_text(role, "role"))
  values$is_active <- required(as_flag(is_active, "is_active"), "is_active")
  private$insert_returning("person", values, "person_id")
})

CarasLabDB$set("public", "add_storage_root", function(name, description = NULL) {
  values <- list(name = required(as_text(name, "name"), "name"))
  values <- set_if(values, "description", as_text(description, "description"))
  as.numeric(private$insert_returning("storage_root", values, "root_id"))
})

CarasLabDB$set("public", "add_species", function(code, common_name) {
  private$insert("species", list(
    code = required(as_text(code, "code"), "code"),
    common_name = required(as_text(common_name, "common_name"), "common_name")))
  code
})

CarasLabDB$set("public", "add_probe", function(manufacturer = NULL, model = NULL,
                                               n_channels = NULL, geometry = NULL,
                                               description = NULL) {
  values <- list()
  values <- set_if(values, "manufacturer", as_text(manufacturer, "manufacturer"))
  values <- set_if(values, "model", as_text(model, "model"))
  values <- set_if(values, "n_channels", as_integer(n_channels, "n_channels"))
  values <- set_if(values, "geometry", geometry)
  values <- set_if(values, "description", as_text(description, "description"))
  private$insert_returning("probe", values, "probe_id")
})

CarasLabDB$set("public", "add_pipeline", function(name, description = NULL, repo_url = NULL) {
  values <- list(name = required(as_text(name, "name"), "name"))
  values <- set_if(values, "description", as_text(description, "description"))
  values <- set_if(values, "repo_url", as_text(repo_url, "repo_url"))
  private$insert_returning("pipeline", values, "pipeline_id")
})

# For the schema owner only: design_docs/grants.sql withholds INSERT on
# lab.event_type from lab_rw, because every event type is one of the
# schema's detail tables and a new one arrives with a migration.
CarasLabDB$set("public", "add_event_type", function(code, label) {
  private$insert("event_type", list(code = required(as_text(code, "code"), "code"),
                                    label = required(as_text(label, "label"), "label")))
  code
})

CarasLabDB$set("public", "add_artifact_role", function(code, label) {
  private$insert("artifact_role", list(code = required(as_text(code, "code"), "code"),
                                       label = required(as_text(label, "label"), "label")))
  code
})

CarasLabDB$set("public", "add_acquisition_system", function(code, label) {
  private$insert("acquisition_system", list(
    code = required(as_text(code, "code"), "code"),
    label = required(as_text(label, "label"), "label")))
  code
})

# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

# protocol_ids is the approvals the work is done under (the animal-use
# protocol, a biosafety registration), as written on them; several are
# separated by commas. Who works on the project is add_project_member, its
# documents and logs add_project_artifact. A project is changed with
# update_project.
CarasLabDB$set("public", "add_project", function(name, description = NULL, started_on = NULL,
                                                 is_active = TRUE, created_by = NULL,
                                                 protocol_ids = NULL, notes = NULL) {
  values <- list(name = required(as_text(name, "name"), "name"))
  values <- set_if(values, "description", as_text(description, "description"))
  values <- set_if(values, "started_on", as_date(started_on, "started_on"))
  values$is_active <- required(as_flag(is_active, "is_active"), "is_active")
  values <- set_if(values, "created_by", private$by(created_by, "created_by"))
  values <- set_if(values, "protocol_ids", as_text(protocol_ids, "protocol_ids"))
  values <- set_if(values, "notes", as_text(notes, "notes"))
  private$insert_returning("project", values, "project_id")
})

# In-place update of a project row (lab.row_history records the change).
# Only the arguments supplied are changed. clear = names columns to set to
# NULL, any of description, protocol_ids, started_on, notes (name and
# is_active cannot be NULL). is_active = FALSE marks a finished project: it is
# no longer offered for new subjects. The project_id and who created the
# project are never changed. Who works on it and its documents are rows of
# their own (update_project_member, update_project_artifact, remove_*).
CarasLabDB$set("public", "update_project", function(
    project_id, name = NULL, description = NULL, protocol_ids = NULL, started_on = NULL,
    is_active = NULL, notes = NULL, clear = NULL) {
  name <- as_text(name, "name")
  if (!is.null(name) && !nzchar(trimws(name))) invalid("name cannot be blank.")
  values <- list()
  values <- set_if(values, "name", name)
  values <- set_if(values, "description", as_text(description, "description"))
  values <- set_if(values, "protocol_ids", as_text(protocol_ids, "protocol_ids"))
  values <- set_if(values, "started_on", as_date(started_on, "started_on"))
  values <- set_if(values, "is_active", as_flag(is_active, "is_active"))
  values <- set_if(values, "notes", as_text(notes, "notes"))
  values <- apply_clear(values, clear, c("description", "protocol_ids", "started_on", "notes"))
  # A wrong project_id would otherwise update zero rows and report success.
  changed <- private$update("project", values, "project_id",
                            required(check_uuid(project_id, "project_id"), "project_id"))
  if (identical(as.integer(changed), 0L)) {
    caras_stop("projectNotFound", "No project with id ", project_id, ".")
  }
  invisible(NULL)
})

# role is free text: "PI", "lead", "experimenter", "analyst", ...
CarasLabDB$set("public", "add_project_member", function(project_id, person_id, role = NULL) {
  values <- list(project_id = required(check_uuid(project_id, "project_id"), "project_id"),
                 person_id = required(check_uuid(person_id, "person_id"), "person_id"))
  values <- set_if(values, "role", as_text(role, "role"))
  private$insert("project_member", values)
  invisible(NULL)
})

# Change the role of a person in a project. Without role (or with a blank
# one) the role is cleared: the role is the only thing a membership row holds
# besides its key. The previous row is kept in lab.row_history.
# CarasLabDB_projectMemberNotFound when the person is not a member.
CarasLabDB$set("public", "update_project_member", function(project_id, person_id, role = NULL) {
  role <- as_text(role, "role")
  if (!is.null(role) && !nzchar(trimws(role))) role <- NULL   # a blank role is no role
  bound <- binder()
  set_role <- bound$add(role, "role")
  key <- project_member_key(project_id, person_id, bound)
  rows <- private$fetch(paste0("UPDATE ", private$t("project_member"), " SET role = ",
                               set_role, " WHERE ", key, " RETURNING project_id"),
                        bound$values())
  if (!nrow(rows)) {
    caras_stop("projectMemberNotFound", "Person ", person_id, " is not a member of project ",
               project_id, ".")
  }
  invisible(NULL)
})

# Take a person off a project: deletes the membership row (a current-state
# fact, not a log). The removed row, and the login that removed it, are kept
# in lab.row_history; nothing the person recorded changes.
# CarasLabDB_projectMemberNotFound when the person is not a member.
CarasLabDB$set("public", "remove_project_member", function(project_id, person_id) {
  bound <- binder()
  key <- project_member_key(project_id, person_id, bound)
  rows <- private$fetch(paste0("DELETE FROM ", private$t("project_member"), " WHERE ", key,
                               " RETURNING project_id"), bound$values())
  if (!nrow(rows)) {
    caras_stop("projectMemberNotFound", "Person ", person_id, " is not a member of project ",
               project_id, ".")
  }
  invisible(NULL)
})

# The WHERE clause naming one lab.project_member row, its values bound
# through BOUND; both ids are required.
project_member_key <- function(project_id, person_id, bound) {
  project <- required(check_uuid(project_id, "project_id"), "project_id")
  person <- required(check_uuid(person_id, "person_id"), "person_id")
  paste0("project_id = ", bound$add(project, "project_id"),
         " AND person_id = ", bound$add(person, "person_id"))
}

# kind = "file" requires storage_root_id + relative_path (a NAS file); every
# other kind (google_doc / google_sheet / url / other) requires uri. The
# database CHECK enforces this.
CarasLabDB$set("public", "add_project_artifact", function(
    project_id, title, kind = "file", content_type = NULL, uri = NULL,
    storage_root_id = NULL, relative_path = NULL, description = NULL, created_by = NULL) {
  check_member(kind, c("file", "google_doc", "google_sheet", "url", "other"), "kind")
  values <- list(project_id = required(check_uuid(project_id, "project_id"), "project_id"),
                 title = required(as_text(title, "title"), "title"),
                 kind = required(as_text(kind, "kind"), "kind"))
  values <- set_if(values, "content_type", as_text(content_type, "content_type"))
  values <- set_if(values, "uri", as_text(uri, "uri"))
  values <- set_if(values, "storage_root_id", as_integer(storage_root_id, "storage_root_id"))
  values <- set_if(values, "relative_path", as_text(relative_path, "relative_path"))
  values <- set_if(values, "description", as_text(description, "description"))
  values <- set_if(values, "created_by", private$by(created_by, "created_by"))
  private$insert_returning("project_artifact", values, "project_artifact_id")
})

# In-place update of a project document or link (lab.row_history records the
# change). Only the arguments supplied are changed. clear = names columns to
# set to NULL, any of content_type, uri, storage_root_id, relative_path,
# description. The id, the project and who created the row are never
# changed. A "file" is located by storage_root_id + relative_path and has no
# uri; every other kind by uri alone, so changing the kind between the two
# takes the new location and a clear of the old one in the same call:
#   db$update_project_artifact(aid, kind = "url", uri = "https://...",
#                              clear = c("storage_root_id", "relative_path"))
CarasLabDB$set("public", "update_project_artifact", function(
    project_artifact_id, title = NULL, kind = NULL, content_type = NULL, uri = NULL,
    storage_root_id = NULL, relative_path = NULL, description = NULL, clear = NULL) {
  check_member(kind, c("file", "google_doc", "google_sheet", "url", "other"), "kind")
  title <- as_text(title, "title")
  if (!is.null(title) && !nzchar(trimws(title))) invalid("title cannot be blank.")
  values <- list()
  values <- set_if(values, "title", title)
  values <- set_if(values, "kind", as_text(kind, "kind"))
  values <- set_if(values, "content_type", as_text(content_type, "content_type"))
  values <- set_if(values, "uri", as_text(uri, "uri"))
  values <- set_if(values, "storage_root_id", as_integer(storage_root_id, "storage_root_id"))
  values <- set_if(values, "relative_path", as_text(relative_path, "relative_path"))
  values <- set_if(values, "description", as_text(description, "description"))
  values <- apply_clear(values, clear, c("content_type", "uri", "storage_root_id",
                                         "relative_path", "description"))
  changed <- private$update("project_artifact", values, "project_artifact_id",
                            required(check_uuid(project_artifact_id, "project_artifact_id"),
                                     "project_artifact_id"))
  if (identical(as.integer(changed), 0L)) {
    caras_stop("projectArtifactNotFound", "No project document with id ",
               project_artifact_id, ".")
  }
  invisible(NULL)
})

# Take a document or link off its project: deletes the lab.project_artifact
# row; the file or page it points at is not touched. The removed row, and the
# login that removed it, are kept in lab.row_history.
# CarasLabDB_projectArtifactNotFound when there is no such row.
CarasLabDB$set("public", "remove_project_artifact", function(project_artifact_id) {
  bound <- binder()
  id <- bound$add(required(check_uuid(project_artifact_id, "project_artifact_id"),
                           "project_artifact_id"), "project_artifact_id")
  rows <- private$fetch(paste0("DELETE FROM ", private$t("project_artifact"),
                               " WHERE project_artifact_id = ", id,
                               " RETURNING project_artifact_id"), bound$values())
  if (!nrow(rows)) {
    caras_stop("projectArtifactNotFound", "No project document with id ",
               project_artifact_id, ".")
  }
  invisible(NULL)
})

# ---------------------------------------------------------------------------
# Subjects and sessions
# ---------------------------------------------------------------------------

CarasLabDB$set("public", "add_subject", function(
    subject_id, project_id, species_code = NULL, sex = "U", strain = NULL, genotype = NULL,
    source = NULL, date_of_birth = NULL, notes = NULL, created_by = NULL) {
  check_member(sex, c("M", "F", "U"), "sex")
  values <- list(subject_id = required(as_text(subject_id, "subject_id"), "subject_id"),
                 project_id = required(check_uuid(project_id, "project_id"), "project_id"),
                 sex = required(as_text(sex, "sex"), "sex"))
  values <- set_if(values, "species_code", as_text(species_code, "species_code"))
  values <- set_if(values, "strain", as_text(strain, "strain"))
  values <- set_if(values, "genotype", as_text(genotype, "genotype"))
  values <- set_if(values, "source", as_text(source, "source"))
  values <- set_if(values, "date_of_birth", as_date(date_of_birth, "date_of_birth"))
  values <- set_if(values, "notes", as_text(notes, "notes"))
  values <- set_if(values, "created_by", private$by(created_by, "created_by"))
  private$insert("subject", values)
  subject_id
})

# session_id = inserts the session under a uuid the caller minted; by default
# the database generates one.
CarasLabDB$set("public", "add_session", function(
    subject_id, label, storage_root_id, relative_path, session_id = NULL, started_at = NULL,
    ended_at = NULL, rig = NULL, notes = NULL, created_by = NULL) {
  values <- list(
    subject_id = required(as_text(subject_id, "subject_id"), "subject_id"),
    label = required(as_text(label, "label"), "label"),
    storage_root_id = required(as_integer(storage_root_id, "storage_root_id"),
                               "storage_root_id"),
    relative_path = required(as_text(relative_path, "relative_path"), "relative_path"))
  values <- set_if(values, "session_id", check_uuid(session_id, "session_id"))
  values <- set_if(values, "started_at", as_time(started_at, "started_at"))
  values <- set_if(values, "ended_at", as_time(ended_at, "ended_at"))
  values <- set_if(values, "rig", as_text(rig, "rig"))
  values <- set_if(values, "notes", as_text(notes, "notes"))
  values <- set_if(values, "created_by", private$by(created_by, "created_by"))
  private$insert_returning("session", values, "session_id")
})

# In-place update of a subject row (lab.row_history records the change).
# Only the arguments supplied are changed. clear = names columns to set to
# NULL, any of species_code, strain, genotype, source, date_of_birth, notes.
# The natural key subject_id is never changed here: renaming an animal is an
# administrator's lab.fn_rename_subject.
CarasLabDB$set("public", "update_subject", function(
    subject_id, project_id = NULL, species_code = NULL, sex = NULL, strain = NULL,
    genotype = NULL, source = NULL, date_of_birth = NULL, notes = NULL, clear = NULL) {
  check_member(sex, c("M", "F", "U"), "sex")
  values <- list()
  values <- set_if(values, "project_id", check_uuid(project_id, "project_id"))
  values <- set_if(values, "species_code", as_text(species_code, "species_code"))
  values <- set_if(values, "sex", as_text(sex, "sex"))
  values <- set_if(values, "strain", as_text(strain, "strain"))
  values <- set_if(values, "genotype", as_text(genotype, "genotype"))
  values <- set_if(values, "source", as_text(source, "source"))
  values <- set_if(values, "date_of_birth", as_date(date_of_birth, "date_of_birth"))
  values <- set_if(values, "notes", as_text(notes, "notes"))
  values <- apply_clear(values, clear, c("species_code", "strain", "genotype", "source",
                                         "date_of_birth", "notes"))
  # subject_id is a hand-typed natural key, so a typo would otherwise update
  # zero rows and report success.
  changed <- private$update("subject", values, "subject_id",
                            required(as_text(subject_id, "subject_id"), "subject_id"))
  if (identical(as.integer(changed), 0L)) {
    caras_stop("subjectNotFound", "No subject with id ", subject_id, ".")
  }
  invisible(NULL)
})

# In-place update of a session row. clear = names columns to set to NULL,
# any of started_at, ended_at, rig, notes. The session_id and the owning
# subject_id are never changed.
CarasLabDB$set("public", "update_session", function(
    session_id, label = NULL, storage_root_id = NULL, relative_path = NULL,
    started_at = NULL, ended_at = NULL, rig = NULL, notes = NULL, clear = NULL) {
  values <- list()
  values <- set_if(values, "label", as_text(label, "label"))
  values <- set_if(values, "storage_root_id", as_integer(storage_root_id, "storage_root_id"))
  values <- set_if(values, "relative_path", as_text(relative_path, "relative_path"))
  values <- set_if(values, "started_at", as_time(started_at, "started_at"))
  values <- set_if(values, "ended_at", as_time(ended_at, "ended_at"))
  values <- set_if(values, "rig", as_text(rig, "rig"))
  values <- set_if(values, "notes", as_text(notes, "notes"))
  values <- apply_clear(values, clear, c("started_at", "ended_at", "rig", "notes"))
  changed <- private$update("session", values, "session_id",
                            required(check_uuid(session_id, "session_id"), "session_id"))
  if (identical(as.integer(changed), 0L)) {
    caras_stop("sessionNotFound", "No session with id ", session_id, ".")
  }
  invisible(NULL)
})

# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------

# email is matched without regard to case.
CarasLabDB$set("public", "get_persons", function(person_id = NULL, email = NULL,
                                                 full_name = NULL, is_active = NULL) {
  bound <- binder()
  extra <- character()
  if (is_provided(email)) {
    extra <- paste0("lower(email) = lower(", bound$text(as_text(email, "email")), ")")
  }
  private$select_from(
    "person", list(person_id = check_uuid(person_id, "person_id"),
                   full_name = as_text(full_name, "full_name"),
                   is_active = as_flag(is_active, "is_active")),
    order_by = "full_name, person_id", bound = bound, extra = extra)
})

CarasLabDB$set("public", "get_species", function() {
  private$select_from("species", order_by = "code")
})

CarasLabDB$set("public", "get_storage_roots", function() {
  private$select_from("storage_root", order_by = "root_id")
})

CarasLabDB$set("public", "get_probes", function(probe_id = NULL) {
  private$select_from("probe", list(probe_id = check_uuid(probe_id, "probe_id")),
                      order_by = "probe_id")
})

CarasLabDB$set("public", "get_pipelines", function(pipeline_id = NULL, name = NULL) {
  private$select_from("pipeline", list(pipeline_id = check_uuid(pipeline_id, "pipeline_id"),
                                       name = as_text(name, "name")), order_by = "name")
})

CarasLabDB$set("public", "get_event_types", function() {
  private$select_from("event_type", order_by = "code")
})

CarasLabDB$set("public", "get_artifact_roles", function() {
  private$select_from("artifact_role", order_by = "code")
})

CarasLabDB$set("public", "get_acquisition_systems", function() {
  private$select_from("acquisition_system", order_by = "code")
})

# tags / any_tags / not_tags filter on current tags (see get_events).
CarasLabDB$set("public", "get_projects", function(project_id = NULL, name = NULL,
                                                  is_active = NULL, tags = NULL,
                                                  any_tags = NULL, not_tags = NULL) {
  bound <- binder()
  private$select_from(
    "project", list(project_id = check_uuid(project_id, "project_id"),
                    name = as_text(name, "name"),
                    is_active = as_flag(is_active, "is_active")),
    order_by = "name", bound = bound,
    extra = private$tag_where("project", tags, any_tags, not_tags, bound))
})

CarasLabDB$set("public", "get_project_members", function(project_id = NULL, person_id = NULL) {
  private$select_from(
    "project_member", list(project_id = check_uuid(project_id, "project_id"),
                           person_id = check_uuid(person_id, "person_id")),
    order_by = "project_id, person_id")
})

CarasLabDB$set("public", "get_project_artifacts", function(project_artifact_id = NULL,
                                                           project_id = NULL, kind = NULL) {
  private$select_from(
    "project_artifact",
    list(project_artifact_id = check_uuid(project_artifact_id, "project_artifact_id"),
         project_id = check_uuid(project_id, "project_id"), kind = as_text(kind, "kind")),
    order_by = "project_id, created_at, project_artifact_id")
})

# A project's badge: its picture, as SVG text, exactly as the database stores
# it. The database draws every project's badge when the project is created
# (lab.project_badge). file = also writes the text to that path, byte for
# byte (an existing file is replaced). The badge is not an identifier (the
# name is). Errors: CarasLabDB_projectNotFound.
CarasLabDB$set("public", "get_project_badge", function(project_id, file = NULL) {
  checked <- required(check_uuid(project_id, "project_id"), "project_id")
  bound <- binder()
  sql <- paste0("SELECT svg FROM ", private$t("project_badge"),
                " WHERE project_id = ", bound$text(checked, "::uuid"))
  rows <- private$fetch(sql, bound$values())
  if (!nrow(rows)) caras_stop("projectNotFound", "No project with id ", project_id, ".")
  svg <- rows$svg[1]
  if (is_provided(file)) writeBin(charToRaw(enc2utf8(svg)), file)
  svg
})

CarasLabDB$set("public", "get_subjects", function(subject_id = NULL, project_id = NULL,
                                                  species_code = NULL, sex = NULL, tags = NULL,
                                                  any_tags = NULL, not_tags = NULL) {
  bound <- binder()
  private$select_from(
    "subject", list(subject_id = as_text(subject_id, "subject_id"),
                    project_id = check_uuid(project_id, "project_id"),
                    species_code = as_text(species_code, "species_code"),
                    sex = as_text(sex, "sex")),
    order_by = "subject_id", bound = bound,
    extra = private$tag_where("subject", tags, any_tags, not_tags, bound))
})

# The subject dimension with each animal's latest weight and endpoint (a view).
CarasLabDB$set("public", "get_subject_current", function(subject_id = NULL) {
  private$select_from("subject_current", list(subject_id = as_text(subject_id, "subject_id")),
                      order_by = "subject_id")
})

# relative_path is compared as the database writes it (lab.fn_normalized_path:
# 'S1\s1' and 'S1/s1/' find 'S1/s1').
CarasLabDB$set("public", "get_sessions", function(session_id = NULL, subject_id = NULL,
                                                  label = NULL, storage_root_id = NULL,
                                                  relative_path = NULL, tags = NULL,
                                                  any_tags = NULL, not_tags = NULL) {
  bound <- binder()
  extra <- private$tag_where("session", tags, any_tags, not_tags, bound)
  relative_path <- as_text(relative_path, "relative_path")
  if (!is.null(relative_path)) extra <- c(extra, private$path_where(relative_path, bound))
  private$select_from(
    "session", list(session_id = check_uuid(session_id, "session_id"),
                    subject_id = as_text(subject_id, "subject_id"),
                    label = as_text(label, "label"),
                    storage_root_id = as_integer(storage_root_id, "storage_root_id")),
    order_by = "subject_id, label", bound = bound, extra = extra)
})
