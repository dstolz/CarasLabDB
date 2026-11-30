\name{CarasLabDB}
\alias{CarasLabDB}
\docType{class}
\title{Read and write the Caras Lab metadata database from R}
\description{
An R6 class that connects to the lab's PostgreSQL schema (\code{lab}) and has
the methods of the MATLAB class \code{CarasLabDB} under names in snake_case:
\code{addRecordingEvent(SubjectId=...)} is
\code{db$add_recording_event(subject_id = ...)}. It writes through the same
paths as the MATLAB class and the Python client (corrections by superseding
rows, \code{lab.fn_tag}, \code{lab.fn_set_variable}, \code{lab.fn_retract}).
The guide is \code{design_docs/python-r-clients.md} in the repository, and
each method is described in the comment above it in the package's \code{R/}
folder.
}
\usage{
CarasLabDB$new(user = NULL, password = NULL, host = NULL, port = NULL,
               dbname = NULL, schema = "lab", person_id = NULL,
               person_email = NULL, person_name = NULL,
               use_active_views = TRUE, allow_schema_mismatch = FALSE,
               time_zone = NULL, connect_timeout = NULL,
               statement_timeout = NULL, lock_timeout = NULL,
               connection = NULL)
}
\arguments{
\item{user, password, host, port, dbname}{Connection settings, passed to
  libpq through RPostgres. One that is not given comes from the \code{PG*}
  environment variables, the password also from the password file
  (\code{~/.pgpass}). \code{dbname} falls back to \code{PGDATABASE} and then
  to \code{"lab"}.}
\item{schema}{The schema that owns the tables.}
\item{person_id, person_email, person_name}{The current person, written to
  \code{recorded_by} / \code{created_by}. With none of them it is the person
  the database login is mapped to (\code{lab.person.db_login}).}
\item{use_active_views}{Whether the \code{get_*} methods read the
  \code{*_active} views by default (\code{active_only = FALSE} per call for
  full history).}
\item{allow_schema_mismatch}{Warn instead of failing when the database is at
  another schema version than the client is written for.}
\item{time_zone}{The zone timestamps are shown in (default: this
  computer's).}
\item{connect_timeout, statement_timeout, lock_timeout}{Seconds.}
\item{connection}{An open DBI connection to use instead of opening one. It
  must not be inside a transaction.}
}
\section{Methods}{
\describe{
\item{Connection}{\code{is_open}, \code{disconnect}, \code{set_person},
  \code{run_query}, \code{run_command}, \code{run_read_only_query}.}
\item{Reference tables}{\code{add_person}, \code{add_storage_root},
  \code{add_species}, \code{add_probe}, \code{add_pipeline},
  \code{add_event_type}, \code{add_artifact_role},
  \code{add_acquisition_system} and the matching \code{get_*}.}
\item{Projects, subjects, sessions}{\code{add_project},
  \code{update_project}, \code{add_project_member},
  \code{update_project_member}, \code{remove_project_member},
  \code{add_project_artifact}, \code{update_project_artifact},
  \code{remove_project_artifact}, \code{add_subject},
  \code{add_session}, \code{update_subject}, \code{update_session},
  \code{get_projects}, \code{get_project_members},
  \code{get_project_artifacts}, \code{get_project_badge}, \code{get_subjects},
  \code{get_subject_current}, \code{get_sessions}.}
\item{Events}{\code{add_birth_event}, \code{add_surgery_event},
  \code{add_recording_event}, \code{add_behavior_event},
  \code{add_husbandry_event}, \code{add_endpoint_event},
  \code{add_histology_event}, \code{add_analysis_event},
  \code{add_husbandry_batch}, \code{record_event}, \code{supersede_event},
  \code{get_events}, \code{get_event_detail}, \code{add_event_input},
  \code{get_event_inputs}.}
\item{Artifacts}{\code{add_artifact}, \code{add_artifact_from_file},
  \code{supersede_artifact}, \code{get_artifacts}, \code{artifact_lineage},
  \code{get_provenance_edges}, \code{add_artifact_verification},
  \code{get_artifact_verifications}, \code{add_artifact_disposition},
  \code{get_artifact_dispositions}, \code{record_artifact_move}.}
\item{Tags}{\code{add_tag}, \code{remove_tag}, \code{set_tag},
  \code{get_entity_tags}, \code{find_by_tags}, \code{get_tag_namespaces},
  \code{get_tags}, \code{add_tag_namespace}, \code{update_tag_namespace},
  \code{register_tag}, \code{retire_tag}.}
\item{Variables}{\code{set_variable}, \code{unset_variable},
  \code{get_variables}, \code{get_variable_values},
  \code{get_variable_definitions}, \code{define_variable},
  \code{update_variable_definition}, \code{retire_variable}.}
\item{Retraction and integrity}{\code{retract_event},
  \code{retract_artifact}, \code{get_retractions}, \code{check_integrity}.}
\item{Directory searches}{\code{get_scan_layouts},
  \code{can_edit_scan_directories}, \code{get_scan_directories},
  \code{add_scan_directory}, \code{update_scan_directory},
  \code{get_scan_runs}, \code{get_scan_files}.}
\item{Breeding colony and protocols}{\code{get_breeder_pairs},
  \code{get_litters}, \code{get_protocols}, \code{assign_protocol},
  \code{withdraw_protocol_assignment}, \code{get_protocol_assignments},
  \code{get_protocol_usage}.}
}
}
\section{Values}{
A \code{get_*} method returns a data frame: a uuid is its text, a jsonb value
its JSON text, a timestamp a \code{POSIXct}, \code{numeric} and \code{bigint}
columns doubles. On the way in, a number is sent as the shortest decimal that
reads back as the same double, a \code{POSIXct} with its microseconds, a
named list as JSON (\code{\link{json_text}} sends JSON text as written; an
empty \code{list()} is the empty object), and \code{NULL} or \code{NA} mean
"not given". Text is not taken for a timestamp, nor a fraction for a
whole-number column.
}
\section{Errors}{
The client's own errors are conditions of class \code{CarasLabDBError} and
\code{CarasLabDB_<identifier>}, e.g. \code{CarasLabDB_eventNotFound}. What the
database refuses reaches the caller as the driver's error with the database's
message.
}
\examples{
\dontrun{
db <- CarasLabDB$new(host = "nas-main.lab", dbname = "lab", user = "jdoe")
files <- db$get_artifacts(subject_id = "G-0421", tags = "stage:raw")
db$set_variable("session", files$session_id[1], "probe depth", 1200, units = "um")
db$disconnect()
}
}
\seealso{\code{\link{json_text}}, \code{\link{normalize_tag}},
  \code{\link{file_checksum}}}
