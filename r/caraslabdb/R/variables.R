# Variables: user-defined named values on events, artifacts, subjects,
# sessions and projects. Methods of CarasLabDB; see client.R.

# The value argument of lab.fn_set_variable: list(argument = "p_number" or
# "p_text", text = the parameter, cast = its cast). One finite number or one
# non-blank string; anything else raises CarasLabDB_invalidVariableValue. A
# number is sent as the shortest decimal that reads back as the same double,
# so the numeric column stores the digits typed (71.9, not
# 71.900000000000006).
variable_value_argument <- function(name, value) {
  refuse <- function(...) caras_stop("invalidVariableValue", "Variable '", name, "' ", ...)
  if (is.factor(value)) value <- as.character(value)
  if (is.null(value) || is.list(value) || length(value) != 1L ||
        inherits(value, c("POSIXt", "Date", "difftime"))) {
    refuse("takes one number or one string, not ",
           if (is.null(value)) "NULL" else paste0("a ", class(value)[1], " of length ",
                                                   length(value)), ".")
  }
  if (is.numeric(value)) {
    number <- as.numeric(value)
    if (!is.finite(number)) {
      refuse("needs a finite number; NA, NaN and Inf are not stored. ",
             "Use unset_variable to clear a value.")
    }
    return(list(argument = "p_number", text = number_text(number), cast = "::numeric"))
  }
  if (is.character(value)) {
    if (is.na(value) || !nzchar(trimws(value))) {
      refuse("needs a non-blank string. Use unset_variable to clear a value.")
    }
    return(list(argument = "p_text", text = unclass(value), cast = "::text"))
  }
  refuse("takes one number or one string, not a ", class(value)[1], ".")
}

# Set a named value on an event, artifact, subject, session or project.
#
#   db$set_variable("session", sid, "Probe Depth", 1200, units = "um")
#   db$set_variable("session", sid, "probe depth", 1350)      # an update
#   db$set_variable("subject", "G-0421", "housing", "pair")   # a string
#
# NAME is canonicalised and validated locally (normalize_variable_name), so
# "Probe  Depth" and "probe depth" are one variable. VALUE is one finite
# number or one non-blank string. The write goes through
# lab.fn_set_variable: a variable used for the first time is defined on the
# spot -- as a number or as text according to VALUE -- with the units, label
# and description given here; for a variable that exists those three are not
# changed, a number where it holds text (or the reverse) is an error, and
# units that differ from its definition are an error. Setting a variable
# again is how it is updated: each call appends a row to the value log.
# Returns the value_id of the log row written.
CarasLabDB$set("public", "set_variable", function(
    kind, entity_id, name, value, units = NULL, label = NULL, description = NULL, note = NULL,
    set_by = NULL) {
  check_kind(kind)
  name <- normalize_variable_name(scalar(name, "name"))
  argument <- variable_value_argument(name, value)
  bound <- binder()
  sql <- paste0(
    "SELECT ", private$t("fn_set_variable"), "(", bound$text(kind), ", ",
    bound$text(required(as_text(entity_id, "entity_id"), "entity_id")), ", ", bound$text(name),
    ", ", argument$argument, " => ", bound$text(argument$text, argument$cast),
    ", p_units => ", bound$text(as_text(units, "units")),
    ", p_label => ", bound$text(as_text(label, "label")),
    ", p_description => ", bound$text(as_text(description, "description")),
    ", p_note => ", bound$text(as_text(note, "note")),
    ", p_by => ", bound$text(private$by(set_by, "set_by"), "::uuid"), ") AS value_id")
  as.numeric(private$fetch(sql, bound$values())$value_id[1])
})

# Clear a variable on a row; returns the value_id of the 'unset' row. The
# earlier values stay in the log (get_variables(history = TRUE)). The
# database refuses to unset a variable the row has no current value for. To
# change a value, set it again with set_variable.
CarasLabDB$set("public", "unset_variable", function(kind, entity_id, name, note = NULL,
                                                    set_by = NULL) {
  check_kind(kind)
  name <- normalize_variable_name(scalar(name, "name"))
  bound <- binder()
  sql <- paste0(
    "SELECT ", private$t("fn_unset_variable"), "(", bound$text(kind), ", ",
    bound$text(required(as_text(entity_id, "entity_id"), "entity_id")), ", ", bound$text(name),
    ", ", bound$text(as_text(note, "note")), ", ",
    bound$text(private$by(set_by, "set_by"), "::uuid"), ") AS value_id")
  as.numeric(private$fetch(sql, bound$values())$value_id[1])
})

# The variables of one event, artifact, subject, session or project.
# history = FALSE (the default) reads lab.variable_current: one row per
# variable the row has a value for now, ordered by variable, with columns
# variable, label, value (the value as text, exact digits), value_num,
# value_text, units, value_type, note, set_at, set_by, set_login.
# history = TRUE reads the lab.variable_value log: every 'set' and 'unset'
# ever written for the row, oldest first, with columns value_id, variable,
# op, value (the value as text, exact digits; NA for an 'unset'), value_num,
# value_text, note, set_at, set_by, set_login.
CarasLabDB$set("public", "get_variables", function(kind, entity_id, history = FALSE) {
  pk <- ENTITY_PK[[check_kind(kind)]]
  where <- paste0(" WHERE x.entity_kind = $1 AND x.", pk, " = $2")
  params <- list(kind, required(as_text(entity_id, "entity_id"), "entity_id"))
  if (isTRUE(history)) {
    return(private$fetch(paste0(
      "SELECT x.value_id, x.variable, x.op, ",
      "coalesce(x.value_text, x.value_num::text) AS value, x.value_num, x.value_text, ",
      "x.note, x.set_at, x.set_by, x.set_login FROM ", private$t("variable_value"), " x",
      where, " ORDER BY x.value_id"), params))
  }
  private$fetch(paste0(
    "SELECT x.variable, x.label, x.value, x.value_num, x.value_text, x.units, x.value_type, ",
    "x.note, x.set_at, x.set_by, x.set_login FROM ", private$t("variable_current"), " x",
    where, " ORDER BY x.variable"), params)
})

# The current value of one variable on every row that has one. Reads
# lab.variable_current, ordered by entity_kind, entity_id: entity_kind,
# entity_id, value (text, exact digits), value_num, value_text, units,
# set_at. kind = keeps one kind of row. active_only (default:
# use_active_views) leaves out superseded and retracted events and
# artifacts; a correction carries its predecessor's values, so without it a
# corrected row would be listed twice.
CarasLabDB$set("public", "get_variable_values", function(name, kind = NULL,
                                                         active_only = NULL) {
  name <- normalize_variable_name(scalar(name, "name"))
  bound <- binder()
  clauses <- paste0("c.variable = ", bound$text(name))
  if (is_provided(kind)) {
    clauses <- c(clauses, paste0("c.entity_kind = ", bound$text(check_kind(kind))))
  }
  if (private$active(active_only)) {
    clauses <- c(
      clauses,
      paste0("(c.entity_kind <> 'event' OR c.event_id IN (SELECT event_id FROM ",
             private$t("event_active"), "))"),
      paste0("(c.entity_kind <> 'artifact' OR c.artifact_id IN (SELECT artifact_id FROM ",
             private$t("artifact_active"), "))"))
  }
  private$fetch(paste0(
    "SELECT c.entity_kind, c.entity_id, c.value, c.value_num, c.value_text, c.units, ",
    "c.set_at FROM ", private$t("variable_current"), " c WHERE ",
    paste(clauses, collapse = " AND "), " ORDER BY c.entity_kind, c.entity_id"),
    bound$values())
})

# The defined variables, ordered by name: name, label, description, units,
# value_type ('number' or 'text'), applies_to (comma-separated text),
# retired_at, created_at, created_by. Retired variables are left out unless
# include_retired = TRUE.
CarasLabDB$set("public", "get_variable_definitions", function(name = NULL,
                                                              include_retired = FALSE) {
  bound <- binder()
  filters <- list()
  if (is_provided(name)) filters$name <- normalize_variable_name(scalar(name, "name"))
  where <- private$where(filters, bound,
                         if (isTRUE(include_retired)) character() else "retired_at IS NULL")
  private$fetch(paste0(
    "SELECT name, label, description, units, value_type, ",
    "array_to_string(applies_to, ',') AS applies_to, retired_at, created_at, created_by FROM ",
    private$t("variable"), where, " ORDER BY name"), bound$values())
})

# Define a variable without setting it on anything; returns the canonical
# name. set_variable defines a variable on first use, so this is only needed
# to fix a variable's meaning ahead of the data: its value type ("number" or
# "text"), its units, and the kinds of row it may be set on (applies_to;
# default: all five). Defining a variable that already exists changes
# nothing, provided the value type and units asked for are the ones it has;
# otherwise the database raises an error.
CarasLabDB$set("public", "define_variable", function(
    name, value_type = "number", units = NULL, label = NULL, description = NULL,
    applies_to = NULL, created_by = NULL) {
  name <- normalize_variable_name(scalar(name, "name"))
  if (!is.character(value_type) || length(value_type) != 1L ||
        !(value_type %in% c("number", "text"))) {
    invalid("value_type must be one of: number, text.")
  }
  bound <- binder()
  kinds <- if (length(applies_to)) {
    bound$text(array_literal(applies_to_kinds(applies_to)), "::text[]")
  } else {
    "NULL::text[]"
  }
  sql <- paste0(
    "SELECT ", private$t("fn_define_variable"), "(", bound$text(name), ", ",
    bound$text(value_type), ", p_units => ", bound$text(as_text(units, "units")),
    ", p_label => ", bound$text(as_text(label, "label")),
    ", p_description => ", bound$text(as_text(description, "description")),
    ", p_applies_to => ", kinds,
    ", p_by => ", bound$text(private$by(created_by, "created_by"), "::uuid"), ") AS name")
  private$fetch(sql, bound$values())
  name
})

# Edit a variable's label or description (lab.row_history records the
# change). The name never changes, and the value type and units are fixed
# once the variable has a value: for other units, define another variable.
CarasLabDB$set("public", "update_variable_definition", function(name, label = NULL,
                                                                description = NULL) {
  name <- normalize_variable_name(scalar(name, "name"))
  values <- list()
  values <- set_if(values, "label", as_text(label, "label"))
  values <- set_if(values, "description", as_text(description, "description"))
  changed <- private$update("variable", values, "name", name)
  if (identical(as.integer(changed), 0L)) {
    caras_stop("variableNotFound", "No variable named ", name, ".")
  }
  invisible(NULL)
})

# Retire a variable (no new values), or bring it back with retired = FALSE.
# A variable is never renamed or deleted, because the value log refers to it
# by name. Rows keep the values they have, and a correction still carries
# them forward; set_variable refuses new ones. Retiring a variable that is
# already retired changes nothing.
CarasLabDB$set("public", "retire_variable", function(name, retired = TRUE) {
  name <- normalize_variable_name(scalar(name, "name"))
  retired <- flag_or(retired, "retired", TRUE)
  found <- private$fetch(paste0("SELECT (retired_at IS NOT NULL) AS is_retired FROM ",
                                private$t("variable"), " WHERE name = $1"), list(name))
  if (!nrow(found)) caras_stop("variableNotFound", "No variable named ", name, ".")
  if (isTRUE(found$is_retired[1]) == retired) return(invisible(NULL))
  private$update("variable", list(retired_at = if (retired) Sys.time() else NULL),
                 "name", name)
  invisible(NULL)
})
