# Values on their way to the database, and the helpers that need no database.
#
# Everything here mirrors a static helper of the MATLAB class (@CarasLabDB)
# and of the Python client (python/src/caraslabdb/_values.py): normalize_tag /
# parse_tag / display_tag mirror lab.fn_canonical_tag,
# normalize_variable_name mirrors lab.fn_canonical_variable, json_text is
# CarasLabDB.jsonText, file_checksum is CarasLabDB.fileChecksum and
# record_event_columns is CarasLabDB.recordEventColumns. Keep them in step.
#
# A value is never formatted into SQL text. bind_value turns it into the
# text of a bound parameter and the cast PostgreSQL needs to read it; the
# text of a statement holds only identifiers this package supplies itself.

ENTITY_KINDS <- c("event", "artifact", "subject", "session", "project")

# The id column of each taggable kind: also the column of that kind in
# lab.tag_assignment / lab.tag_current and in the variable tables. A caller's
# kind can only select one of these five identifiers, never become one.
ENTITY_PK <- c(event = "event_id", artifact = "artifact_id", subject = "subject_id",
               session = "session_id", project = "project_id")

# The event types that have a detail table ('observation' is an entry made on
# a form; it is here so that supersede_event and the readers can handle one).
EVENT_TYPES <- c("birth", "surgery", "recording", "behavior", "husbandry",
                 "endpoint", "histology", "analysis", "observation")

RECORD_EVENT_COLUMNS <- list(
  analysis = c("pipeline_id", "pipeline_name", "code_version", "parameters",
               "environment", "started_at", "finished_at", "status"),
  recording = c("acquisition_system_code", "probe_id", "modality", "sample_rate_hz",
                "n_channels", "duration_s", "stimulus_protocol", "hardware_config"),
  behavior = c("task", "paradigm", "stage", "trials_completed", "performance", "reward"),
  husbandry = c("measure", "weight_g", "water_ml", "health_status"))

IDENTIFIER_RE <- "^[a-z_][a-z0-9_]*$"
UUID_RE <- paste0("^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-",
                  "[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")
TAG_NAMESPACE_RE <- "^[a-z][a-z0-9_]{0,31}$"
TAG_VALUE_RE <- "^[a-z0-9][a-z0-9_.-]{0,63}$"
VARIABLE_RE <- "^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$"

`%||%` <- function(a, b) if (is.null(a)) b else a

# ---------------------------------------------------------------------------
# "Provided" values
# ---------------------------------------------------------------------------

# Whether a value is to be written (rather than left to the default / NULL).
# NULL, a zero-length vector and a single NA (NA, NA_character_, NaN, a
# missing date) all mean "not given". A list is a JSON value, also when it
# is empty: list() is the empty object, not a missing one.
is_provided <- function(x) {
  if (is.null(x)) return(FALSE)
  if (inherits(x, "POSIXlt")) x <- as.POSIXct(x)       # a list underneath
  if (is.list(x)) return(TRUE)
  if (length(x) == 0L) return(FALSE)
  if (inherits(x, c("caraslabdb_json", "caraslabdb_text"))) return(TRUE)
  !(length(x) == 1L && is.na(x))
}

# Whether two values are the same single piece of text. Not identical():
# that is FALSE for equal strings as soon as one of them carries a name
# (digests["run1"], sapply's results), and a correct call would be refused.
same_text <- function(a, b) {
  length(a) == 1L && length(b) == 1L && !is.na(a) && !is.na(b) &&
    as.character(a) == as.character(b)
}

# NAME = VALUE added to the list VALUES only if VALUE is provided, so that
# the database default (or NULL) applies otherwise.
set_if <- function(values, name, value) {
  if (is_provided(value)) values[name] <- list(value)
  values
}

# NAME = VALUE added whatever VALUE is; NULL stays in the list and is
# written as SQL NULL.
put <- function(values, name, value) {
  values[name] <- list(value)
  values
}

scalar <- function(x, what) {
  if (length(x) != 1L) invalid(what, " must be one value, not ", length(x), ".")
  x
}

# ---------------------------------------------------------------------------
# Typed arguments
# ---------------------------------------------------------------------------

as_text <- function(x, what) {
  if (!is_provided(x)) return(NULL)
  if (is.factor(x)) x <- as.character(x)
  if (!is.character(x)) invalid(what, " must be text, not ", class(x)[1], ".")
  as.character(scalar(x, what))             # without names or other attributes
}

as_integer <- function(x, what, minimum = NULL) {
  if (!is_provided(x)) return(NULL)
  if (!is.numeric(x) || inherits(x, c("POSIXt", "Date", "difftime"))) {
    invalid(what, " must be a whole number, not ", class(x)[1], ".")
  }
  x <- as.numeric(scalar(x, what))
  if (!is.finite(x) || x != floor(x)) invalid(what, " must be a whole number (got ", x, ").")
  if (!is.null(minimum) && x < minimum) {
    invalid(what, " must be at least ", minimum, " (got ", number_text(x), ").")
  }
  x
}

as_number <- function(x, what) {
  if (!is_provided(x)) return(NULL)
  if (!is.numeric(x) || inherits(x, c("POSIXt", "Date", "difftime"))) {
    invalid(what, " must be a number, not ", class(x)[1], ".")
  }
  x <- as.numeric(scalar(x, what))
  if (!is.finite(x)) {
    caras_stop("nonFiniteValue", "Cannot write a non-finite number (", x, ") as ", what, ".")
  }
  x
}

as_flag <- function(x, what) {
  if (!is_provided(x)) return(NULL)
  if (!is.logical(x)) invalid(what, " must be TRUE or FALSE, not ", class(x)[1], ".")
  as.logical(scalar(x, what))
}

# A TRUE / FALSE argument that has a default: DEFAULT when the flag is not
# given (NULL or NA, as for every argument of this client), else the flag.
# Not isTRUE(x): that makes NA mean FALSE, so active_only = NA would read the
# full history and carry_inputs = NA drop a correction's inputs.
flag_or <- function(x, what, default) {
  value <- as_flag(x, what)
  if (is.null(value)) default else value
}

# A text argument that has a default, in the same way: DEFAULT when it is
# not given (NULL or NA).
text_or <- function(x, what, default) {
  value <- as_text(x, what)
  if (is.null(value)) default else value
}

# A calendar date for a date column: a Date, the date part of a date-time
# (in its own zone), or text written YYYY-MM-DD.
as_date <- function(x, what) {
  if (!is_provided(x)) return(NULL)
  scalar(x, what)
  if (inherits(x, "Date")) return(x)
  if (inherits(x, "POSIXt")) return(as.Date(format(x, "%Y-%m-%d")))
  if (is.character(x) && grepl("^\\s*[0-9]{4}-[0-9]{2}-[0-9]{2}\\s*$", x)) {
    parsed <- tryCatch(as.Date(trimws(x), format = "%Y-%m-%d"), error = function(e) NA)
    if (!is.na(parsed)) return(parsed)
  }
  invalid(what, " must be a date (a Date, or text written YYYY-MM-DD).")
}

# An instant for a timestamptz column: a POSIXct (or POSIXlt). Text is
# refused: it would be read in whatever zone the session happens to have.
as_time <- function(x, what) {
  if (!is_provided(x)) return(NULL)
  if (inherits(x, "POSIXlt")) x <- as.POSIXct(x)
  if (!inherits(x, "POSIXct")) {
    invalid(what, " must be a date-time (POSIXct), e.g. Sys.time() or ",
            "as.POSIXct(\"2026-07-02 10:00:00\", tz = \"America/New_York\"), not ",
            class(x)[1], ".")
  }
  scalar(x, what)
}

check_member <- function(x, allowed, what) {
  if (is_provided(x) && !(length(x) == 1L && x %in% allowed)) {
    invalid(what, " must be one of: ", paste(allowed, collapse = ", "),
            " (got '", paste(format(x), collapse = ", "), "').")
  }
  invisible(x)
}

# A caller-minted id, checked to be a uuid and lower-cased; NULL when not given.
check_uuid <- function(x, what) {
  if (!is_provided(x)) return(NULL)
  if (!is.character(x) || length(x) != 1L || !grepl(UUID_RE, x)) {
    invalid(what, " must be a uuid (8-4-4-4-12 hexadecimal digits), not '",
            paste(format(x), collapse = ", "), "'.")
  }
  tolower(as.character(x))
}

# A column name that is safe to put into a statement, or an error.
check_identifier <- function(name, what) {
  if (!is.character(name) || length(name) != 1L || is.na(name) ||
        !grepl(IDENTIFIER_RE, name)) {
    invalid(what, " must be a database column name, not '",
            paste(format(name), collapse = ", "), "'.")
  }
  name
}

check_kind <- function(kind) {
  if (!is.character(kind) || length(kind) != 1L || is.na(kind) || !(kind %in% ENTITY_KINDS)) {
    shown <- if (is_provided(kind)) paste(format(kind), collapse = ", ") else "<missing>"
    caras_stop("unknownEntityKind", "Entity kind '", shown, "' is not one of: ",
               paste(ENTITY_KINDS, collapse = ", "), ".")
  }
  kind
}

# The detail table of an event type, from the fixed list of nine.
detail_table <- function(event_type) {
  if (!is.character(event_type) || length(event_type) != 1L || is.na(event_type) ||
        !(event_type %in% EVENT_TYPES)) {
    caras_stop("unknownEventType", "Event type '", paste(format(event_type), collapse = ", "),
               "' has no detail table (expected one of: ",
               paste(EVENT_TYPES, collapse = ", "), ").")
  }
  paste0(event_type, "_event")
}

# Columns that hold an instant, by the schema's naming rule: every column
# whose name ends in "_at" is a timestamptz.
is_time_column <- function(name) endsWith(name, "_at")

# Columns that hold a whole number and can be named by a caller (an
# override, a record_event detail or output). PostgreSQL would round a
# fraction sent to one of them without a word.
WHOLE_NUMBER_COLUMNS <- c("n_channels", "trials_completed", "form_version", "size_bytes",
                          "storage_root_id")

# A value a caller gave for a column by its name, held to the column's kind.
# The named arguments of the add_* methods are checked one by one; this is
# the same check where the column arrives as a name (overrides of a
# correction, record_event's detail and outputs). An instant must be a
# date-time -- text would be read in whatever zone the session has -- and a
# whole-number column takes a whole number.
column_value <- function(name, value, what) {
  if (inherits(value, "caraslabdb_text") || !is_provided(value)) return(value)
  label <- paste0(what, "$", name)
  if (is_time_column(name)) return(as_time(value, label))
  if (name %in% WHOLE_NUMBER_COLUMNS) return(as_integer(value, label))
  value
}

# Refuse a name that is not one of ALLOWED: names become column names.
only_names <- function(x, allowed, what) {
  given <- names(x)
  if (length(x) > 0L && (is.null(given) || any(is.na(given)) || any(given == ""))) {
    invalid(what, " must be a named list: its names are column names.")
  }
  if (anyDuplicated(given)) invalid(what, " names ", given[duplicated(given)][1], " twice.")
  bad <- setdiff(given, allowed)
  if (length(bad)) {
    invalid(what, " cannot set ", paste(bad, collapse = ", "), " (allowed: ",
            paste(allowed, collapse = ", "), ").")
  }
  invisible(x)
}

# ---------------------------------------------------------------------------
# Numbers and times as text
# ---------------------------------------------------------------------------

# A finite number as the shortest decimal that reads back as the same
# double: 71.9 as "71.9", never "71.900000000000006". A numeric column
# stores that text digit for digit, and PostgreSQL reads it back as the same
# double.
#
# Whether a text reads back as the double is decided here by exact decimal
# arithmetic (reads_back), not by asking R to parse it: as.numeric() is not
# correctly rounded, and takes some 16-digit texts for a double they are not
# the nearest decimal of. PostgreSQL, which rounds correctly, would then
# store the neighbouring double. With 17 significant digits there is nothing
# to decide: they always identify one double.
#
# The digits are the package's own, worked out from the double's exact
# expansion (exact_digits), never sprintf's: the C library's printf is not
# exact everywhere (R on Windows prints 2^70 as 1180591620717411303444 and
# rounds some 16- and 17-digit texts wrongly).
number_text <- function(x) {
  sign <- if (x < 0 || (x == 0 && 1 / x < 0)) "-" else ""
  value <- abs(x)
  if (value == floor(value) && value < 2^53) {
    return(paste0(sign, paste(whole_digits(value), collapse = "")))
  }
  exponent <- binary_exponent(value)
  places <- max(0, 53 - exponent)
  expansion <- exact_digits(value, exponent)
  # A normal double is identified by at most 17 digits, and when 15 or
  # fewer do, its rounding to 15 is those digits with zeros after. A
  # subnormal one has fewer binary digits, so fewer decimal ones may do.
  first <- if (value >= 2^-1022) 15L else 1L
  # At a power of two the doubles below are twice as dense as above, so the
  # nearest text may miss where the one above it reads back.
  edge <- value == 2^exponent && exponent > -1022
  for (digits in first:16) {
    text <- paste0(sign, rounded_text(expansion, places, digits))
    if (reads_back(text, x)) return(text)
    if (edge) {
      text <- paste0(sign, rounded_text(expansion, places, digits, up = TRUE))
      if (reads_back(text, x)) return(text)
    }
  }
  paste0(sign, rounded_text(expansion, places, 17L))
}

# The exponent e of a positive finite double, 2^e <= value < 2^(e + 1),
# but at least -1022: below it (the subnormals) the spacing stays 2^-1074.
binary_exponent <- function(value) {
  exponent <- floor(log2(value))
  if (2^exponent > value) exponent <- exponent - 1
  if (exponent < 1023 && 2^(exponent + 1) <= value) exponent <- exponent + 1
  max(exponent, -1022)
}

# The decimal digits of a whole number below 2^54 held in a double, exactly:
# it is split into two halves below 2^27, which as.integer() and the
# printing of an integer give exactly.
whole_digits <- function(m) {
  high <- floor(m / 2^27)
  low <- m - high * 2^27
  int_digits <- function(n) as.integer(strsplit(as.character(as.integer(n)), "", fixed = TRUE)[[1]])
  big_times(big_add(big_times(int_digits(high), 2^27), int_digits(low)), 1)
}

# A whole number given as a vector of decimal digits times a whole K below
# 2^31, without leading zeros. Every intermediate stays far below 2^53, so
# the double arithmetic is exact.
big_times <- function(a, k) {
  v <- as.numeric(a) * k
  while (any(v > 9)) {
    carry <- floor(v / 10)
    v <- c(0, v - 10 * carry) + c(carry, 0)
  }
  digits <- as.integer(v)
  first <- which(digits != 0L)
  if (length(first)) digits[first[1]:length(digits)] else 0L
}

# NUMBER times 10^places as decimal digits, exactly, where NUMBER is a
# non-negative whole multiple of 2^(exponent - 53) below 2^1024 and places
# is max(0, 53 - exponent). NUMBER = m * 2^(exponent - 53) with a whole m
# below 2^54, so the digits are those of m * 5^(53 - exponent), or of
# m * 2^(exponent - 53) for an exponent above 53: built with big_times, so
# nothing depends on how the platform prints a double.
exact_digits <- function(number, exponent) {
  shift <- 53 - exponent
  half <- shift %/% 2
  # In two steps, since 2^1075 is not a double; scaling by a power of two is
  # exact while the result stays a normal double, which it does here.
  digits <- whole_digits(number * 2^half * 2^(shift - half))
  factor <- if (shift > 0) 5 else 2
  step <- if (shift > 0) 13 else 30                # 5^13 and 2^30 are below 2^31
  times <- abs(shift)
  while (times > 0) {
    n <- min(times, step)
    digits <- big_times(digits, factor^n)
    times <- times - n
  }
  digits
}

# A positive double, given as its EXPANSION (exact_digits) and PLACES,
# rounded to DIGITS significant digits, half to even, and written as C's
# printf("%.*g") writes it: positional when the leading digit's power of
# ten is from -4 to DIGITS - 1, else with an exponent of at least two
# digits; no trailing zeros and no point without a fraction. UP rounds
# away from zero instead (the next decimal above when any digit is cut).
rounded_text <- function(expansion, places, digits, up = FALSE) {
  power <- length(expansion) - 1L - places        # of the leading digit
  kept <- expansion[seq_len(min(digits, length(expansion)))]
  if (length(expansion) > digits) {
    rest <- expansion[(digits + 1L):length(expansion)]
    if (if (up) any(rest != 0L) else
          rest[1] > 5L || (rest[1] == 5L && (any(rest[-1] != 0L) || kept[digits] %% 2L == 1L))) {
      kept <- big_add(kept, c(integer(digits - 1L), 1L))
      if (kept[1] == 0L) {
        kept <- kept[-1]
      } else {
        kept <- kept[seq_len(digits)]              # 99..9 became 100..0
        power <- power + 1L
      }
    }
  }
  nonzero <- which(kept != 0L)
  kept <- kept[seq_len(max(1L, nonzero))]
  text <- paste(kept, collapse = "")
  if (power < -4L || power >= digits) {
    if (length(kept) > 1L) text <- paste0(substr(text, 1L, 1L), ".", substring(text, 2L))
    return(paste0(text, "e", if (power < 0L) "-" else "+",
                  if (abs(power) < 10L) "0" else "", as.character(as.integer(abs(power)))))
  }
  if (power < 0L) return(paste0("0.", strrep("0", -power - 1L), text))
  if (length(kept) <= power + 1L) return(paste0(text, strrep("0", power + 1L - length(kept))))
  paste0(substr(text, 1L, power + 1L), ".", substring(text, power + 2L))
}

# Sum of two non-negative whole numbers given as vectors of decimal digits.
big_add <- function(a, b) {
  n <- max(length(a), length(b)) + 1L
  total <- c(integer(n - length(a)), a) + c(integer(n - length(b)), b)
  for (i in n:2) {
    if (total[i] > 9L) {
      total[i] <- total[i] - 10L
      total[i - 1L] <- total[i - 1L] + 1L
    }
  }
  total
}

# -1, 0 or 1 as the whole number a is below, equal to or above b.
big_compare <- function(a, b) {
  n <- max(length(a), length(b))
  difference <- c(integer(n - length(a)), a) - c(integer(n - length(b)), b)
  first <- which(difference != 0L)
  if (length(first)) sign(difference[first[1]]) else 0L
}

# Whether the decimal TEXT (as rounded_text writes it) is nearer to the
# double X than to either of X's neighbours, so that a correctly rounding
# reader -- PostgreSQL -- gets X from it. Exact: X and its neighbours are
# written out in full (a double is a finite decimal), and 2 * TEXT is
# compared with the sums X + neighbour, i.e. TEXT with the two midpoints. A
# text exactly on a midpoint counts as not reading back.
reads_back <- function(text, x) {
  value <- abs(x)
  if (!is.finite(value) || value == 0) return(FALSE)
  exponent <- binary_exponent(value)
  spacing <- 2^(exponent - 52)
  above <- value + spacing
  # Just below a power of two the doubles are twice as dense.
  below <- if (value == 2^exponent && exponent > -1022) value - spacing / 2 else value - spacing
  if (!is.finite(above)) return(FALSE)
  # Every one of the three is a whole multiple of 2^(exponent - 53), which
  # has this many decimal places.
  places <- max(0, 53 - exponent)
  digits_of <- function(number) exact_digits(number, exponent)
  parts <- regmatches(text, regexec("^-?([0-9]+)(?:\\.([0-9]+))?(?:e([+-][0-9]+))?$", text,
                                    perl = TRUE))[[1]]
  if (length(parts) != 4L) return(FALSE)
  mantissa <- paste0(parts[2], parts[3])
  # Decimal places of the text once its exponent is written out.
  text_places <- nchar(parts[3]) - (if (nzchar(parts[4])) as.integer(parts[4]) else 0L)
  if (text_places > places) {
    # More places than the double has: only trailing zeros can be dropped.
    extra <- text_places - places
    if (extra >= nchar(mantissa) ||
          grepl("[1-9]", substring(mantissa, nchar(mantissa) - extra + 1L))) {
      return(FALSE)
    }
    mantissa <- substring(mantissa, 1L, nchar(mantissa) - extra)
    text_places <- places
  }
  candidate <- as.integer(strsplit(paste0(mantissa, strrep("0", places - text_places)), "",
                                   fixed = TRUE)[[1]])
  here <- digits_of(value)
  twice <- big_add(candidate, candidate)
  big_compare(big_add(digits_of(below), here), twice) < 0L &&
    big_compare(twice, big_add(here, digits_of(above))) < 0L
}

# An instant as text with microseconds and an explicit UTC offset.
# timestamptz stores microseconds; a POSIXct holds a few more binary digits
# than that, so the value is rounded to the microsecond it stands for. The
# fields are written one by one, so the text does not depend on how the
# platform formats a year.
time_text <- function(x) {
  seconds <- as.numeric(x)
  whole <- floor(seconds)
  micro <- round((seconds - whole) * 1e6)
  if (micro >= 1e6) {
    whole <- whole + 1
    micro <- 0
  }
  fields <- as.POSIXlt(as.POSIXct(whole, origin = "1970-01-01", tz = "UTC"), tz = "UTC")
  year <- fields$year + 1900
  if (is.na(year) || year < 1 || year > 9999) {
    invalid("A date-time must be in the years 1 to 9999 (got year ", year, ").")
  }
  sprintf("%04d-%02d-%02d %02d:%02d:%02d.%06d+00", as.integer(year), fields$mon + 1L,
          fields$mday, fields$hour, fields$min, as.integer(fields$sec), as.integer(micro))
}

# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

json_string <- function(s) {
  s <- enc2utf8(s)
  s <- gsub("\\", "\\\\", s, fixed = TRUE)
  s <- gsub("\"", "\\\"", s, fixed = TRUE)
  s <- gsub("\n", "\\n", s, fixed = TRUE)
  s <- gsub("\r", "\\r", s, fixed = TRUE)
  s <- gsub("\t", "\\t", s, fixed = TRUE)
  if (grepl("[\x01-\x1f]", s, perl = TRUE, useBytes = TRUE)) {
    codes <- utf8ToInt(s)
    pieces <- vapply(codes, function(code) {
      if (code < 32L) sprintf("\\u%04x", code) else intToUtf8(code)
    }, character(1))
    s <- paste(pieces, collapse = "")
  }
  paste0("\"", s, "\"")
}

json_atom <- function(x) {
  # Before is.numeric(), which is TRUE for it: as.numeric() would round a
  # bit64 integer64 to a double. bit64's as.character() writes every digit.
  if (inherits(x, "integer64")) {
    text <- as.character(x)
    return(if (is.na(text)) "null" else text)
  }
  if (is.na(x)) {
    if (is.numeric(x) && is.nan(x)) {
      caras_stop("invalidJson", "NaN cannot be written as JSON.")
    }
    return("null")
  }
  if (is.logical(x)) return(if (x) "true" else "false")
  if (inherits(x, "POSIXct")) {
    return(json_string(sub(" ", "T", sub("\\+00$", "+00:00", time_text(x)))))
  }
  if (inherits(x, "Date")) return(json_string(format(x, "%Y-%m-%d")))
  if (is.numeric(x)) {
    x <- as.numeric(x)
    if (!is.finite(x)) caras_stop("invalidJson", "Infinite numbers cannot be written as JSON.")
    return(number_text(x))
  }
  if (is.character(x)) return(json_string(x))
  caras_stop("invalidJson", "A ", class(x)[1], " cannot be written as JSON.")
}

# JSON text of an R value, with every number's digits kept.
#
# A named list is an object, an unnamed list an array; an atomic vector of
# length one is a scalar (wrap it in I() for a one-element array) and a
# longer one an array. NULL and NA are null. A number is written as the
# shortest decimal that reads back as the same double; a date-time as ISO
# 8601 text. json_text() values are inserted as written. NaN and infinities
# are refused: they are not JSON.
json_encode <- function(x) {
  if (is.null(x)) return("null")
  if (inherits(x, "caraslabdb_json")) return(unclass(x))
  if (is.data.frame(x)) {
    caras_stop("invalidJson", "A data frame cannot be written as JSON here; ",
               "give a list (of lists).")
  }
  if (is.factor(x)) x <- as.character(x)
  if (inherits(x, "POSIXlt")) x <- as.POSIXct(x)
  if (is.list(x)) {
    keys <- names(x)
    if (is.null(keys)) {
      return(paste0("[", paste(vapply(x, json_encode, character(1)), collapse = ", "), "]"))
    }
    if (any(is.na(keys)) || any(keys == "")) {
      caras_stop("invalidJson", "A list written as a JSON object needs a name for every element.")
    }
    members <- vapply(seq_along(x), function(i) {
      paste0(json_string(keys[i]), ": ", json_encode(x[[i]]))
    }, character(1))
    return(paste0("{", paste(members, collapse = ", "), "}"))
  }
  if (!is.atomic(x)) caras_stop("invalidJson", "A ", class(x)[1], " cannot be written as JSON.")
  boxed <- inherits(x, "AsIs")
  if (boxed) class(x) <- setdiff(class(x), "AsIs")
  if (length(x) == 1L && !boxed) return(json_atom(x))
  atoms <- vapply(seq_along(x), function(i) json_atom(x[i]), character(1))
  paste0("[", paste(atoms, collapse = ", "), "]")
}

#' JSON text for a jsonb value, sent to PostgreSQL as written
#'
#' A list given for a jsonb value is encoded by this package; a `json_text()`
#' value holds the text itself, so a document read from a file reaches the
#' database character for character. (jsonb itself drops insignificant white
#' space, orders an object's keys and keeps the last of duplicate keys.)
#'
#' @param text One string of JSON.
#' @return The text, marked as JSON.
#' @export
json_text <- function(text) {
  if (!is.character(text) || length(text) != 1L || is.na(text) || !nzchar(trimws(text))) {
    caras_stop("invalidJson", "JSON text is missing or blank.")
  }
  if (inherits(text, "caraslabdb_json")) return(text)
  ok <- jsonlite::validate(text)
  if (!isTRUE(ok)) {
    caras_stop("invalidJson", "The text is not valid JSON: ", attr(ok, "err") %||% "")
  }
  structure(unclass(text), class = "caraslabdb_json")
}

#' @export
format.caraslabdb_json <- function(x, ...) unclass(x)

#' @export
print.caraslabdb_json <- function(x, ...) {
  cat("<JSON text> ", unclass(x), "\n", sep = "")
  invisible(x)
}

json_parse <- function(text) jsonlite::fromJSON(text, simplifyVector = FALSE)

json_is_object <- function(text) {
  startsWith(trimws(unclass(text)), "{")
}

# The JSON object TEXT with member NAME = VALUE added at the front. Only the
# text is edited: the member goes in after the opening brace and the rest is
# kept character for character. VALUE is one string, or with array = TRUE a
# character vector sent as a JSON array.
json_with_member <- function(text, name, value, array = FALSE) {
  if (!grepl(IDENTIFIER_RE, name)) {
    invalid("A member name must be a lower-case identifier, not '", name, "'.")
  }
  if (!is.character(value) || anyNA(value)) {
    invalid("Member ", name, " takes text.")
  }
  if (!array && length(value) != 1L) {
    invalid("Member ", name, " takes one string; pass array = TRUE for a list.")
  }
  body <- trimws(unclass(text))
  if (!json_is_object(body)) {
    caras_stop("invalidJson", "Member ", name, " can only be added to a JSON object.")
  }
  decoded <- json_parse(body)
  if (name %in% names(decoded)) {
    caras_stop("invalidJson", "The JSON object already has a member ", name, ".")
  }
  value_text <- if (array) {
    paste0("[", paste(vapply(value, json_string, character(1)), collapse = ","), "]")
  } else {
    json_string(value)
  }
  member <- paste0(json_string(name), ":", value_text)
  rest <- substring(body, 2L)                 # everything after the "{"
  json_text(paste0("{", member, if (length(decoded)) "," else "", rest))
}

# ---------------------------------------------------------------------------
# Binding
# ---------------------------------------------------------------------------

# A value read from the database as text, to be written back as that text.
# Used by the corrections: a column carried forward is read as the text
# PostgreSQL prints for it and bound as a parameter of unknown type, which
# PostgreSQL casts into the column's type, so it never passes through an R
# double or date-time.
as_stored <- function(text) structure(text, class = "caraslabdb_text")

stored_text <- function(x) if (is.null(x)) NULL else unclass(x)

# The text of the bound parameter for one value and the cast it needs.
# Returns NULL for a value that is not provided (written as SQL NULL).
bind_value <- function(x, what = "value") {
  if (!is_provided(x)) return(NULL)
  if (inherits(x, "caraslabdb_text")) return(list(text = unclass(x), cast = ""))
  if (inherits(x, "caraslabdb_json")) return(list(text = unclass(x), cast = "::jsonb"))
  if (inherits(x, "json")) return(list(text = unclass(json_text(as.character(x))),
                                       cast = "::jsonb"))
  # Before the test for a list: a POSIXlt is one.
  if (inherits(x, "POSIXlt")) x <- as.POSIXct(x)
  if (is.list(x)) {
    # An empty list is the empty object: R cannot tell {} from [], and the
    # jsonb columns of the schema hold objects.
    return(list(text = if (length(x)) json_encode(x) else "{}", cast = "::jsonb"))
  }
  if (is.factor(x)) x <- as.character(x)
  if (length(x) != 1L) {
    caras_stop("scalarExpected", what, " must be one value, not ", length(x), ".")
  }
  if (inherits(x, "POSIXct")) return(list(text = time_text(x), cast = "::timestamptz"))
  if (inherits(x, "Date")) return(list(text = format(x, "%Y-%m-%d"), cast = "::date"))
  if (is.logical(x)) return(list(text = if (x) "true" else "false", cast = "::boolean"))
  if (inherits(x, "integer64")) return(list(text = as.character(x), cast = "::bigint"))
  if (is.numeric(x)) {
    x <- as.numeric(x)
    if (!is.finite(x)) {
      caras_stop("nonFiniteValue", "Cannot write a non-finite number (", x, ") as ", what, ".")
    }
    whole <- x == floor(x) && abs(x) < 2^53
    return(list(text = number_text(x), cast = if (whole) "::bigint" else "::numeric"))
  }
  if (is.character(x)) return(list(text = enc2utf8(x), cast = ""))
  invalid(what, " is a ", class(x)[1], ", which this client cannot write.")
}

# Collects the bound parameters of one statement and hands out placeholders.
binder <- function() {
  values <- character()
  list(
    add = function(x, what = "value") {
      bound <- bind_value(x, what)
      if (is.null(bound)) return("NULL")
      values[length(values) + 1L] <<- bound$text
      paste0("$", length(values), bound$cast)
    },
    # One text parameter with a cast of the caller's choosing; NULL when not given.
    text = function(x, cast = "") {
      if (!is_provided(x)) return(paste0("NULL", cast))
      values[length(values) + 1L] <<- enc2utf8(as.character(x))
      paste0("$", length(values), cast)
    },
    values = function() values)
}

# A PostgreSQL array literal of text elements.
array_literal <- function(x) {
  quoted <- gsub("\"", "\\\"", gsub("\\", "\\\\", x, fixed = TRUE), fixed = TRUE)
  paste0("{", paste0("\"", quoted, "\"", collapse = ","), "}")
}

# ---------------------------------------------------------------------------
# Tags and variable names
# ---------------------------------------------------------------------------

#' Split a tag into its namespace and value, after normalizing it
#'
#' Mirrors `lab.fn_canonical_tag`: lower case, surrounding spaces removed, a
#' tag with no colon placed in the reserved `tag` namespace. Nothing else is
#' rewritten: a namespace that does not match `^[a-z][a-z0-9_]{0,31}$` or a
#' value that does not match `^[a-z0-9][a-z0-9_.-]{0,63}$` is an error
#' (`CarasLabDB_invalidTag`).
#'
#' @param tag One tag, e.g. `"Stage:Raw"` or `"auditory_cortex"`.
#' @param allow_wildcard Also accept the value `*` ("any tag of the
#'   namespace"), which only tag filters understand.
#' @return A list with `namespace` and `value`.
#' @export
parse_tag <- function(tag, allow_wildcard = FALSE) {
  if (!is.character(tag) || length(tag) != 1L || is.na(tag)) {
    caras_stop("invalidTag", "A tag is required (got <missing>).")
  }
  text <- tolower(trimws(tag, whitespace = " "))       # btrim() strips spaces only
  colon <- regexpr(":", text, fixed = TRUE)
  if (colon > 0L) {
    namespace <- substring(text, 1L, colon - 1L)
    value <- substring(text, colon + 1L)
  } else {
    namespace <- "tag"
    value <- text
  }
  if (!grepl(TAG_NAMESPACE_RE, namespace)) {
    caras_stop("invalidTag", "Invalid tag '", tag, "': the namespace '", namespace,
               "' must be a lower-case letter followed by at most 31 of a-z, 0-9 and _.")
  }
  if (!(allow_wildcard && value == "*") && !grepl(TAG_VALUE_RE, value)) {
    caras_stop("invalidTag", "Invalid tag '", tag, "': the value '", value,
               "' must start with a-z or 0-9 and have at most 64 characters of ",
               "a-z, 0-9, _, . and -.")
  }
  list(namespace = namespace, value = value)
}

#' Canonical spelling of one or more tags, validated locally
#'
#' `normalize_tag(" Stage:Raw ")` is `"stage:raw"`;
#' `normalize_tag("Auditory_Cortex")` is `"tag:auditory_cortex"`.
#'
#' @param tags A character vector of tags.
#' @param allow_wildcard See [parse_tag()].
#' @return The canonical tags.
#' @export
normalize_tag <- function(tags, allow_wildcard = FALSE) {
  if (is.null(tags)) caras_stop("invalidTag", "A tag is required (got <missing>).")
  out <- character(length(tags))
  for (i in seq_along(tags)) {
    parts <- parse_tag(tags[i], allow_wildcard = allow_wildcard)
    out[i] <- paste0(parts$namespace, ":", parts$value)
  }
  out
}

#' A tag as people write it: a bare tag shows without `tag:`
#'
#' @param tags A character vector of canonical tags.
#' @return The tags, the `tag:` prefix of bare ones removed.
#' @export
display_tag <- function(tags) {
  bare <- startsWith(tags, "tag:")
  tags[bare] <- substring(tags[bare], 5L)
  tags
}

# Tag-filter tokens as a validated, canonical vector; blank ones dropped.
tag_tokens <- function(tokens) {
  if (is.null(tokens)) return(character())
  if (!is.character(tokens)) caras_stop("invalidTag", "Tags are text.")
  tokens <- tokens[!is.na(tokens) & nzchar(trimws(tokens, whitespace = " "))]
  if (!length(tokens)) return(character())
  normalize_tag(tokens, allow_wildcard = TRUE)
}

# A validated applies_to list: the five known words only, in a fixed order.
applies_to_kinds <- function(kinds) {
  if (!is.character(kinds) || !length(kinds) || anyNA(kinds) || !all(kinds %in% ENTITY_KINDS)) {
    invalid("applies_to must be a non-empty list of: ", paste(ENTITY_KINDS, collapse = ", "), ".")
  }
  ENTITY_KINDS[ENTITY_KINDS %in% kinds]
}

# White space in a variable name: the ASCII white space only, as
# lab.fn_canonical_variable folds it. Nothing outside ASCII is folded (the
# database's lower() and \s would follow its collation, tolower() the R
# session's locale), so a name with such a character is refused, never turned
# into another.
VARIABLE_SPACE <- "[ \t\n\r\f\v]+"

#' Canonical spelling of one or more variable names, validated locally
#'
#' Mirrors `lab.fn_canonical_variable`: the ASCII letters A-Z in lower case,
#' every run of ASCII white space (space, tab, LF, CR, FF, VT) reduced to one
#' space, the spaces at either end removed, so `" Probe   Depth "` and
#' `"probe depth"` are one variable. Nothing outside ASCII is folded: a
#' no-break space or an accented letter is refused, never replaced. A name
#' that then is not words of the ASCII letters a-z, 0-9, _ and - separated by
#' single spaces and starting with a letter, or is longer than 63 characters,
#' is an error (`CarasLabDB_invalidVariableName`).
#'
#' @param names A character vector of names.
#' @return The canonical names.
#' @export
normalize_variable_name <- function(names) {
  if (!is.character(names) || !length(names)) {
    caras_stop("invalidVariableName", "A variable name is required (got <missing>).")
  }
  out <- character(length(names))
  for (i in seq_along(names)) {
    raw <- names[i]
    if (is.na(raw)) {
      caras_stop("invalidVariableName", "A variable name is required (got <missing>).")
    }
    text <- enc2utf8(raw)
    text <- trimws(gsub(VARIABLE_SPACE, " ",
                        chartr("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz", text)),
                   whitespace = " ")
    if (!isTRUE(all(utf8ToInt(text) <= 126L)) || nchar(text) > 63L ||
        !grepl(VARIABLE_RE, text)) {
      caras_stop("invalidVariableName", "Invalid variable name '", raw,
                 "': use words of the ASCII letters a-z, 0-9, _ and -, separated by single ",
                 "spaces and starting with a letter, at most 63 characters (for example ",
                 "'probe depth').")
    }
    out[i] <- text
  }
  out
}

#' The detail columns `record_event` may write for an event type
#'
#' @param event_type `"analysis"`, `"recording"`, `"behavior"` or `"husbandry"`.
#' @return A character vector of column names.
#' @export
record_event_columns <- function(event_type) {
  if (!is.character(event_type) || length(event_type) != 1L ||
        !(event_type %in% names(RECORD_EVENT_COLUMNS))) {
    invalid("event_type must be one of: ", paste(names(RECORD_EVENT_COLUMNS), collapse = ", "),
            " (got '", paste(format(event_type), collapse = ", "), "').")
  }
  RECORD_EVENT_COLUMNS[[event_type]]
}

# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

#' Checksum of a file's contents as lower-case hex
#'
#' The file is read in pieces, so a recording of any size fits in memory.
#' The result is the form `lab.artifact.checksum` stores.
#'
#' @param file_path The file.
#' @param algo `"sha256"` (the default, 64 characters) or `"md5"` (32).
#' @return The checksum.
#' @export
file_checksum <- function(file_path, algo = "sha256") {
  if (!is.character(algo) || length(algo) != 1L || !(algo %in% c("sha256", "md5"))) {
    invalid("algo must be one of: sha256, md5 (got '", paste(format(algo), collapse = ", "), "').")
  }
  if (!is.character(file_path) || length(file_path) != 1L || is.na(file_path) ||
        !file.exists(file_path) || dir.exists(file_path)) {
    caras_stop("fileNotFound", "No file at ", paste(format(file_path), collapse = ", "), ".")
  }
  digest::digest(file_path, algo = algo, file = TRUE, serialize = FALSE)
}

# An absolute path without following symbolic links (as the Python client
# and the MATLAB class take it); on Windows the path as it is on disk.
absolute_path <- function(path) {
  if (.Platform$OS.type == "windows") {
    return(normalizePath(path, winslash = "\\", mustWork = TRUE))
  }
  if (!startsWith(path, "/")) path <- file.path(getwd(), path)
  kept <- character()
  for (part in strsplit(path, "/", fixed = TRUE)[[1]]) {
    if (part == "" || part == ".") next
    if (part == "..") {
      kept <- utils::head(kept, -1L)
    } else {
      kept <- c(kept, part)
    }
  }
  paste0("/", paste(kept, collapse = "/"))
}

# list(file = absolute file path, relative = path relative to ROOT_PATH with
# forward slashes). ROOT_PATH is where a storage root is mounted on this
# computer. On Windows the comparison ignores letter case.
relative_to_root <- function(file_path, root_path) {
  if (!is.character(file_path) || length(file_path) != 1L || is.na(file_path) ||
        !file.exists(file_path) || dir.exists(file_path)) {
    caras_stop("fileNotFound", "No file at ", paste(format(file_path), collapse = ", "), ".")
  }
  if (!is.character(root_path) || length(root_path) != 1L || is.na(root_path) ||
        !dir.exists(root_path)) {
    caras_stop("rootNotFound", "root_path ", paste(format(root_path), collapse = ", "),
               " is not a folder on this computer.")
  }
  windows <- .Platform$OS.type == "windows"
  separator <- if (windows) "\\" else "/"
  file_abs <- absolute_path(file_path)
  root_abs <- sub(if (windows) "\\\\+$" else "/+$", "", absolute_path(root_path))
  prefix <- paste0(root_abs, separator)
  under <- if (windows) {
    startsWith(tolower(file_abs), tolower(prefix))
  } else {
    startsWith(file_abs, prefix)
  }
  if (!under) {
    caras_stop("fileNotUnderRoot", file_abs, " is not under root_path ", root_abs,
               ", so it has no path relative to that storage root.")
  }
  relative <- substring(file_abs, nchar(prefix) + 1L)
  if (windows) relative <- gsub("\\", "/", relative, fixed = TRUE)
  list(file = file_abs, relative = relative)
}
