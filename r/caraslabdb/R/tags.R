# Tags: the vocabulary, the assignment log and the filters.
# Methods of CarasLabDB; see client.R.

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

# Tag namespaces and their policies, ordered by namespace. applies_to = keeps
# the namespaces whose tags can be put on that kind of row. The applies_to
# column comes back as comma-separated text ("event,artifact"), as in the
# MATLAB class.
CarasLabDB$set("public", "get_tag_namespaces", function(namespace = NULL, applies_to = NULL) {
  bound <- binder()
  extra <- character()
  if (is_provided(applies_to)) {
    extra <- paste0(bound$text(check_kind(applies_to)), " = ANY (applies_to)")
  }
  where <- private$where(list(namespace = as_text(namespace, "namespace")), bound, extra)
  private$fetch(paste0(
    "SELECT namespace, description, mutability, cardinality, open_vocabulary, ",
    "array_to_string(applies_to, ',') AS applies_to, created_at, created_by FROM ",
    private$t("tag_namespace"), where, " ORDER BY namespace"), bound$values())
})

# Registered tags (the vocabulary), ordered by namespace, value. Retired tags
# are left out unless include_retired = TRUE.
CarasLabDB$set("public", "get_tags", function(namespace = NULL, include_retired = FALSE) {
  private$select_from("tag", list(namespace = as_text(namespace, "namespace")),
                      order_by = "namespace, value",
                      extra = if (isTRUE(include_retired)) character() else "retired_at IS NULL")
})

# Create a tag namespace and the policy its tags obey; returns the namespace.
#
# namespace: a lower-case letter followed by at most 31 of a-z, 0-9 and _
# (not normalised: "Probe_Site" is rejected). mutability: "mutable" (a tag
# can later be removed or replaced) or "immutable" (once on a row it is
# permanent). cardinality: "single" (at most one current tag of the
# namespace per row) or "multi". applies_to: the kinds of row its tags may be
# put on. open_vocabulary = TRUE lets add_tag / set_tag create a new value on
# first use; FALSE requires register_tag first, so a typo cannot become
# vocabulary.
#
# Choose the policy carefully: once any tag of the namespace has been
# assigned, the database freezes mutability and cardinality and lets
# applies_to only grow.
CarasLabDB$set("public", "add_tag_namespace", function(
    namespace, mutability, cardinality, applies_to, open_vocabulary = TRUE,
    description = NULL, created_by = NULL) {
  if (!is.character(namespace) || length(namespace) != 1L || is.na(namespace) ||
        !grepl(TAG_NAMESPACE_RE, namespace)) {
    invalid("namespace '", paste(format(namespace), collapse = ", "), "' must be a ",
            "lower-case letter followed by at most 31 of a-z, 0-9 and _.")
  }
  required(mutability, "mutability")
  required(cardinality, "cardinality")
  check_member(mutability, c("mutable", "immutable"), "mutability")
  check_member(cardinality, c("single", "multi"), "cardinality")
  kinds <- applies_to_kinds(applies_to)
  bound <- binder()
  names <- c("namespace", "mutability", "cardinality", "open_vocabulary", "applies_to")
  placeholders <- c(bound$text(namespace), bound$text(mutability), bound$text(cardinality),
                    bound$add(required(as_flag(open_vocabulary, "open_vocabulary"),
                                       "open_vocabulary")),
                    bound$text(array_literal(kinds), "::text[]"))
  optional <- list(description = as_text(description, "description"),
                   created_by = private$by(created_by, "created_by"))
  for (name in names(optional)) {
    if (!is.null(optional[[name]])) {
      names <- c(names, name)
      placeholders <- c(placeholders, bound$text(optional[[name]]))
    }
  }
  private$run(paste0("INSERT INTO ", private$t("tag_namespace"), " (",
                     paste(names, collapse = ", "), ") VALUES (",
                     paste(placeholders, collapse = ", "), ")"), bound$values())
  namespace
})

# Edit a tag namespace in place (lab.row_history records the change). Only
# the arguments supplied are changed; applies_to is the complete new list of
# kinds. Once any tag of the namespace has been assigned the database
# freezes its policy: mutability and cardinality can no longer change and
# applies_to may only grow.
CarasLabDB$set("public", "update_tag_namespace", function(
    namespace, description = NULL, open_vocabulary = NULL, applies_to = NULL,
    mutability = NULL, cardinality = NULL) {
  check_member(mutability, c("mutable", "immutable"), "mutability")
  check_member(cardinality, c("single", "multi"), "cardinality")
  bound <- binder()
  assignments <- character()
  if (is_provided(description)) {
    assignments <- c(assignments, paste0("description = ",
                                         bound$text(as_text(description, "description"))))
  }
  if (is_provided(open_vocabulary)) {
    assignments <- c(assignments, paste0("open_vocabulary = ",
                                         bound$add(as_flag(open_vocabulary, "open_vocabulary"))))
  }
  if (length(applies_to)) {
    assignments <- c(assignments, paste0(
      "applies_to = ", bound$text(array_literal(applies_to_kinds(applies_to)), "::text[]")))
  }
  if (is_provided(mutability)) {
    assignments <- c(assignments, paste0("mutability = ", bound$text(mutability)))
  }
  if (is_provided(cardinality)) {
    assignments <- c(assignments, paste0("cardinality = ", bound$text(cardinality)))
  }
  if (!length(assignments)) {
    caras_warn("nothingToUpdate", "No columns were supplied; ", private$t("tag_namespace"),
               " was not changed.")
    return(invisible(NULL))
  }
  found <- private$fetch(
    paste0("UPDATE ", private$t("tag_namespace"), " SET ", paste(assignments, collapse = ", "),
           " WHERE namespace = ", bound$text(required(as_text(namespace, "namespace"),
                                                      "namespace")),
           " RETURNING namespace"), bound$values())
  if (!nrow(found)) caras_stop("tagNamespaceNotFound", "No tag namespace ", namespace, ".")
  invisible(NULL)
})

# Add a tag to the vocabulary without putting it on anything; returns the
# canonical tag. The deliberate way to add a value to a namespace with a
# closed vocabulary (stage, qc), where add_tag / set_tag refuse to create
# values. Registering a tag that already exists changes nothing; if that tag
# is retired a CarasLabDB_tagRetired warning says so.
CarasLabDB$set("public", "register_tag", function(tag, description = NULL, created_by = NULL) {
  namespace <- parse_tag(tag)$namespace
  tag <- normalize_tag(tag)
  present <- private$fetch(paste0("SELECT 1 AS present FROM ", private$t("tag_namespace"),
                                  " WHERE namespace = $1"), list(namespace))
  if (!nrow(present)) {
    caras_stop("tagNamespaceNotFound", "Tag namespace ", namespace, " does not exist (tag ",
               tag, "). Create it with add_tag_namespace, or write the tag without a colon ",
               "to use the default 'tag' namespace.")
  }
  values <- list(tag = tag)
  values <- set_if(values, "description", as_text(description, "description"))
  values <- set_if(values, "created_by", private$by(created_by, "created_by"))
  inserted <- private$insert("tag", values, returning = "tag",
                             suffix = " ON CONFLICT (tag) DO NOTHING")
  if (is.null(inserted)) {
    found <- private$fetch(paste0("SELECT (retired_at IS NOT NULL) AS is_retired FROM ",
                                  private$t("tag"), " WHERE tag = $1"), list(tag))
    if (nrow(found) && isTRUE(found$is_retired[1])) {
      caras_warn("tagRetired", "Tag ", tag, " is already registered but retired, so it ",
                 "cannot be assigned. Use retire_tag(..., unretire = TRUE) to bring it back.")
    }
  }
  tag
})

# Retire a tag (no new assignments), or bring it back. A tag is never
# renamed or deleted, because the assignment log refers to it by name: retire
# it and register the replacement. Rows that carry it keep it until it is
# removed. Retiring a tag that is already retired (or un-retiring a live one)
# changes nothing.
CarasLabDB$set("public", "retire_tag", function(tag, unretire = FALSE) {
  tag <- normalize_tag(tag)
  found <- private$fetch(paste0("SELECT (retired_at IS NOT NULL) AS is_retired FROM ",
                                private$t("tag"), " WHERE tag = $1"), list(tag))
  if (!nrow(found)) caras_stop("tagNotFound", "No registered tag ", tag, ".")
  if (isTRUE(found$is_retired[1]) != isTRUE(unretire)) return(invisible(NULL))
  private$update("tag", list(retired_at = if (isTRUE(unretire)) NULL else Sys.time()),
                 "tag", tag)
  invisible(NULL)
})

# ---------------------------------------------------------------------------
# Tags on rows
# ---------------------------------------------------------------------------

# Put one or more tags on an event, artifact, subject, session or project.
#
#   db$add_tag("artifact", aid, "topic:tonotopy")
#   db$add_tag("subject", "G-0421", c("cohort:a", "auditory_cortex"))
#
# Each tag is normalised and validated locally (normalize_tag), duplicates
# are dropped, and each is written with lab.fn_tag, so the database applies
# the namespace's policy: a new value of an open namespace is registered on
# first use; in a mutable single-valued namespace the new tag replaces the
# current one; a tag already current on the row, a second value of an
# immutable single-valued namespace, a retired tag or a kind outside the
# namespace's applies_to raise the database's error. Several tags are
# written in one transaction: all or none. Returns the assignment_id of each
# tag's 'add' row.
CarasLabDB$set("public", "add_tag", function(kind, entity_id, tags, note = NULL,
                                             applied_by = NULL) {
  private$apply_tags(kind, entity_id, tags, "add", note, applied_by)
})

# Take one or more tags off a row; returns the assignment_id of each
# 'remove' row. The earlier 'add' is kept as history. The database refuses
# to remove a tag the row does not currently carry, or any tag of an
# immutable namespace.
CarasLabDB$set("public", "remove_tag", function(kind, entity_id, tags, note = NULL,
                                                applied_by = NULL) {
  private$apply_tags(kind, entity_id, tags, "remove", note, applied_by)
})

# Set the value of a single-valued namespace on a row ("stage is now X").
#
#   db$set_tag("artifact", aid, "stage:raw")
#   db$set_tag("artifact", aid, "stage:preprocessed")   # replaces stage:raw
#
# Only accepts a single-valued namespace (CarasLabDB_notSingleValued
# otherwise: setting a tag of a multi-valued namespace would silently add a
# value instead of replacing one), and is idempotent: when TAG is already
# the row's current value nothing is written. Otherwise it writes through
# lab.fn_tag, so the namespace's policy still applies. Returns a list:
# assignment_id (of the row that makes TAG current) and changed.
CarasLabDB$set("public", "set_tag", function(kind, entity_id, tag, note = NULL,
                                             applied_by = NULL) {
  pk <- ENTITY_PK[[check_kind(kind)]]
  namespace <- parse_tag(tag)$namespace
  tag <- normalize_tag(tag)
  entity_id <- required(as_text(entity_id, "entity_id"), "entity_id")
  found <- private$fetch(paste0("SELECT cardinality FROM ", private$t("tag_namespace"),
                                " WHERE namespace = $1"), list(namespace))
  if (!nrow(found)) {
    caras_stop("tagNamespaceNotFound", "Tag namespace ", namespace, " does not exist (tag ",
               tag, ").")
  }
  if (!identical(found$cardinality[1], "single")) {
    caras_stop("notSingleValued", "set_tag replaces the one current value of a ",
               "single-valued namespace, but namespace ", namespace,
               " is multi-valued. Use add_tag / remove_tag for ", tag, ".")
  }
  current <- private$fetch(
    paste0("SELECT assignment_id, tag FROM ", private$t("tag_current"),
           " WHERE entity_kind = $1 AND ", pk, " = $2 AND namespace = $3 ORDER BY tag"),
    list(kind, entity_id, namespace))
  hit <- which(current$tag == tag)
  if (length(hit)) {
    return(list(assignment_id = as.numeric(current$assignment_id[hit[1]]), changed = FALSE))
  }
  assignment_id <- private$fn_tag(kind, entity_id, tag, "add", as_text(note, "note"),
                                  private$by(applied_by, "applied_by"))
  list(assignment_id = assignment_id, changed = TRUE)
})

# The tags of one event, artifact, subject, session or project.
# history = FALSE (the default) reads lab.tag_current: one row per tag the
# row carries now, ordered by tag. history = TRUE reads the
# lab.tag_assignment log: every 'add' and 'remove' ever written for it,
# oldest first.
CarasLabDB$set("public", "get_entity_tags", function(kind, entity_id, history = FALSE) {
  pk <- ENTITY_PK[[check_kind(kind)]]
  where <- paste0(" WHERE x.entity_kind = $1 AND x.", pk, " = $2")
  params <- list(kind, required(as_text(entity_id, "entity_id"), "entity_id"))
  if (isTRUE(history)) {
    return(private$fetch(paste0(
      "SELECT x.assignment_id, x.tag, ",
      "CASE WHEN t.namespace = 'tag' THEN t.value ELSE t.tag END AS display_tag, ",
      "x.op, x.applied_at, x.applied_by, x.note FROM ", private$t("tag_assignment"),
      " x JOIN ", private$t("tag"), " t ON t.tag = x.tag", where,
      " ORDER BY x.applied_at, x.assignment_id"), params))
  }
  private$fetch(paste0(
    "SELECT x.tag, x.display_tag, x.namespace, x.value, x.applied_at, x.applied_by, ",
    "x.note, x.assignment_id FROM ", private$t("tag_current"), " x", where,
    " ORDER BY x.tag"), params)
})

# Ids of every row of KIND matching a tag filter (lab.fn_find_by_tags), in
# id order. A row matches when it currently carries every tag in tags, at
# least one in any_tags (when given) and none in not_tags. Untagged rows are
# candidates too, so a not_tags-only filter finds them, and a call with no
# tokens returns every row of the kind. active_only (default:
# use_active_views) skips superseded and retracted events and artifacts. A
# token that names an unknown namespace or tag raises
# CarasLabDB_tagFilterProblem.
CarasLabDB$set("public", "find_by_tags", function(kind, tags = NULL, any_tags = NULL,
                                                  not_tags = NULL, active_only = NULL) {
  check_kind(kind)
  groups <- list(tag_tokens(tags), tag_tokens(any_tags), tag_tokens(not_tags))
  private$check_tag_filter(kind, unlist(groups))
  bound <- binder()
  kind_placeholder <- bound$text(kind)
  arrays <- vapply(groups, function(g) private$text_array(g, bound), character(1))
  active <- bound$add(private$active(active_only))
  found <- private$fetch(paste0(
    "SELECT entity_id FROM ", private$t("fn_find_by_tags"), "(", kind_placeholder, ", ",
    paste(arrays, collapse = ", "), ", ", active, ") ORDER BY entity_id"), bound$values())
  as.character(found$entity_id)
})

# ---------------------------------------------------------------------------
# Private
# ---------------------------------------------------------------------------

CarasLabDB$set("private", "apply_tags", function(kind, entity_id, tags, op, note, applied_by) {
  check_kind(kind)
  entity_id <- required(as_text(entity_id, "entity_id"), "entity_id")
  if (!is.character(tags) || !length(tags)) invalid("At least one tag is required.")
  # Canonical first, then de-duplicated, so "Pilot" and "pilot" are one write.
  tags <- unique(normalize_tag(tags))
  note <- as_text(note, "note")
  by <- private$by(applied_by, "applied_by")
  write <- function() {
    vapply(tags, function(tag) private$fn_tag(kind, entity_id, tag, op, note, by),
           numeric(1), USE.NAMES = FALSE)
  }
  if (length(tags) == 1L) write() else private$transact(write)
})

# One call of lab.fn_tag; returns the assignment_id it wrote.
CarasLabDB$set("private", "fn_tag", function(kind, entity_id, tag, op, note, by) {
  bound <- binder()
  sql <- paste0("SELECT ", private$t("fn_tag"), "(", bound$text(kind), ", ",
                bound$text(entity_id), ", ", bound$text(tag), ", ", bound$text(op), ", ",
                bound$text(note), ", ", bound$text(by, "::uuid"), ") AS assignment_id")
  as.numeric(private$fetch(sql, bound$values())$assignment_id[1])
})
