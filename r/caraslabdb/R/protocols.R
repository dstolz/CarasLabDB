# The breeding colony and the IACUC protocols: breeder pairs, litters,
# protocols and the protocol log. Methods of CarasLabDB; see client.R.

# attributes = of an assignment: NULL, a named list, or json_text() (sent as
# written).
protocol_attributes <- function(x) {
  if (!is_provided(x)) return(NULL)
  if (inherits(x, "caraslabdb_json")) return(x)
  if (is.list(x) && (!length(x) || !is.null(names(x)))) return(x)
  invalid("attributes must be a named list or json_text() (a JSON object), not ",
          class(x)[1], ".")
}

# The breeder pairs (lab.breeder_pair), ordered by pair_code. subject_id
# keeps the pairs whose dam or sire that subject is. A filter left out
# (NULL) is not applied.
CarasLabDB$set("public", "get_breeder_pairs", function(pair_code = NULL, subject_id = NULL) {
  bound <- binder()
  extra <- character()
  subject_id <- as_text(subject_id, "subject_id")
  if (!is.null(subject_id)) {
    extra <- paste0("(dam_subject_id = ", bound$text(subject_id), " OR sire_subject_id = ",
                    bound$text(subject_id), ")")
  }
  private$select_from("breeder_pair", list(pair_code = as_text(pair_code, "pair_code")),
                      order_by = "pair_code", bound = bound, extra = extra)
})

# The litters (lab.litter), ordered by pair_code, litter_number, litter_id.
# n_pups is the count the breeding record gives, which can be fewer than the
# animals filed under the litter; scheduled_wean_on is the date the record
# plans, not a wean that happened.
CarasLabDB$set("public", "get_litters", function(litter_id = NULL, pair_code = NULL) {
  private$select_from("litter", list(litter_id = as_text(litter_id, "litter_id"),
                                     pair_code = as_text(pair_code, "pair_code")),
                      order_by = "pair_code, litter_number, litter_id")
})

# The IACUC protocols (lab.protocol), ordered by code. Each row has
# is_expired as well, the database's answer at its now()
# (lab.fn_protocol_expired: in force through expires_on, by the calendar
# date in America/New_York; NA when expires_on is not recorded). The
# approved numbers per species are in get_protocol_usage.
CarasLabDB$set("public", "get_protocols", function(code = NULL) {
  bound <- binder()
  where <- private$where(list(code = as_text(code, "code")), bound)
  sql <- paste0("SELECT p.*, ", private$t("fn_protocol_expired"),
                "(p.expires_on) AS is_expired FROM ", private$t("protocol"), " p", where,
                " ORDER BY p.code")
  private$fetch(sql, bound$values())
})

# Put a subject on an IACUC protocol; returns the assignment_id. Appends a
# row to the protocol log through lab.fn_assign_protocol. The subject's
# protocol now is its latest assignment that has not been withdrawn; the
# earlier ones stay as its history.
#
# assigned_on is the date the animal went onto the protocol, as the record
# says (a Date, or text written YYYY-MM-DD); leave it out when the record
# gives none, and it is stored as not recorded (NULL), never as a date made
# up. attributes (a named list or json_text()) says where the row came from.
# assigned_by defaults to the current person.
#
# The database refuses an unknown subject or protocol, the protocol the
# subject is on now (to correct that assignment, withdraw it and assign
# again), and a date earlier than the current assignment's. It does not
# refuse a protocol that has expired or that would go over its approved
# number: check_integrity reports those.
CarasLabDB$set("public", "assign_protocol", function(subject_id, protocol_code,
                                                     assigned_on = NULL, note = NULL,
                                                     attributes = NULL, assigned_by = NULL) {
  subject_id <- required(as_text(subject_id, "subject_id"), "subject_id")
  protocol_code <- required(as_text(protocol_code, "protocol_code"), "protocol_code")
  bound <- binder()
  sql <- paste0(
    "SELECT ", private$t("fn_assign_protocol"), "(", bound$text(subject_id), ", ",
    bound$text(protocol_code), ", ", bound$text(as_date(assigned_on, "assigned_on"), "::date"),
    ", ", bound$text(as_text(note, "note")), ", ",
    bound$add(protocol_attributes(attributes), "attributes"), ", ",
    bound$text(private$by(assigned_by, "assigned_by"), "::uuid"), ") AS assignment_id")
  as.numeric(private$fetch(sql, bound$values())$assignment_id[1])
})

# Withdraw a protocol assignment entered in error; returns the
# withdrawal_id. Writes a lab.protocol_assignment_withdrawal row through
# lab.fn_withdraw_protocol_assignment. The assignment stays in the log
# (get_protocol_assignments(current_only = FALSE) shows it with
# is_withdrawn), but it is no longer the subject's protocol now and no
# longer counted against the protocol's approved number; withdrawing a
# subject's latest assignment makes the one before it current again. reason
# is required. An assignment is withdrawn once, for good: to put the subject
# back on the protocol, assign it again. withdrawn_by defaults to the
# current person.
CarasLabDB$set("public", "withdraw_protocol_assignment", function(assignment_id, reason,
                                                                  withdrawn_by = NULL) {
  if (!is.character(reason) || length(reason) != 1L || is.na(reason) ||
        !nzchar(trimws(reason))) {
    caras_stop("reasonRequired", "A reason is required to withdraw a protocol assignment: ",
               "say why it was entered in error.")
  }
  assignment_id <- required(as_integer(assignment_id, "assignment_id"), "assignment_id")
  bound <- binder()
  sql <- paste0("SELECT ", private$t("fn_withdraw_protocol_assignment"), "(",
                bound$text(number_text(assignment_id), "::bigint"), ", ", bound$text(reason),
                ", ", bound$text(private$by(withdrawn_by, "withdrawn_by"), "::uuid"),
                ") AS withdrawal_id")
  as.numeric(private$fetch(sql, bound$values())$withdrawal_id[1])
})

# Which protocol each subject is on, or the whole protocol log. With
# current_only = TRUE (the default) reads lab.protocol_assignment_current:
# one row per subject, its protocol now (its latest assignment, in the order
# the database took them, that has not been withdrawn); protocol_code then
# gives the subjects on that protocol now. With current_only = FALSE reads
# lab.protocol_assignment_history: every assignment, withdrawn ones
# included, with is_withdrawn, is_current and the withdrawal (reason, who,
# when). assigned_on is NA where the record gives no date; attributes is
# JSON text. Ordered by subject_id, assignment_id.
CarasLabDB$set("public", "get_protocol_assignments", function(subject_id = NULL,
                                                              protocol_code = NULL,
                                                              current_only = TRUE) {
  current <- flag_or(current_only, "current_only", TRUE)
  table <- if (current) "protocol_assignment_current" else "protocol_assignment_history"
  private$select_from(table, list(subject_id = as_text(subject_id, "subject_id"),
                                  protocol_code = as_text(protocol_code, "protocol_code")),
                      order_by = "subject_id, assignment_id")
})

# How each protocol is used, per species (lab.protocol_usage). One row per
# (protocol, species) with an approved number or an animal assigned:
# approved_n (NA when none is recorded for the species), n_ever_assigned
# (distinct subjects ever assigned and not withdrawn: what the approved number
# counts), n_current_alive (on it now and not endpointed), n_remaining
# (approved_n - n_ever_assigned, below 0 when over) and limit_note. Subjects
# with no species recorded are a row with species_code NA, which a
# species_code filter does not match. Ordered by protocol_code, species_code
# (NA last).
CarasLabDB$set("public", "get_protocol_usage", function(protocol_code = NULL,
                                                        species_code = NULL) {
  private$select_from("protocol_usage",
                      list(protocol_code = as_text(protocol_code, "protocol_code"),
                           species_code = as_text(species_code, "species_code")),
                      order_by = "protocol_code, species_code")
})
