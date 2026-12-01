# The database-free parts of the client: values, tags, names, JSON, files.

matlab_class <- function() {
  # The MATLAB class, when the tests run inside a checkout of the repository.
  folder <- normalizePath(testthat::test_path(), mustWork = FALSE)
  for (i in 1:8) {
    candidate <- file.path(folder, "@CarasLabDB", "CarasLabDB.m")
    if (file.exists(candidate)) return(candidate)
    folder <- dirname(folder)
  }
  NULL
}

test_that("tags are normalised like lab.fn_canonical_tag", {
  expect_equal(normalize_tag(" Stage:Raw "), "stage:raw")
  expect_equal(normalize_tag(c("Auditory_Cortex", "tag:pilot", "topic:a1.b-2")),
               c("tag:auditory_cortex", "tag:pilot", "topic:a1.b-2"))
  expect_equal(parse_tag("Stage:Raw"), list(namespace = "stage", value = "raw"))
  expect_equal(parse_tag("auditory_cortex"), list(namespace = "tag", value = "auditory_cortex"))
  expect_equal(display_tag(c("tag:auditory_cortex", "stage:raw")),
               c("auditory_cortex", "stage:raw"))
  bad <- list("", "  ", "stage:", ":raw", "9ns:x", "stage:raw:x", "a b", "stage:*",
              "\tstage:raw", paste0(strrep("n", 33), ":x"), paste0("tag:", strrep("v", 65)),
              NA_character_, 7, NULL)
  for (tag in bad) expect_caras(normalize_tag(tag), "invalidTag")
})

test_that("a wildcard is for filters only", {
  expect_equal(normalize_tag("QC:*", allow_wildcard = TRUE), "qc:*")
  expect_equal(tag_tokens(c("qc:*", NA, "  ", "Pilot")), c("qc:*", "tag:pilot"))
  expect_equal(tag_tokens(NULL), character())
  expect_equal(applies_to_kinds(c("session", "event", "session")), c("event", "session"))
  expect_caras(applies_to_kinds(character()), "invalidValue")
  expect_caras(applies_to_kinds("events"), "invalidValue")
})

test_that("variable names are normalised like lab.fn_canonical_variable", {
  expect_equal(normalize_variable_name(" Probe   Depth "), "probe depth")
  expect_equal(normalize_variable_name(c("ISI_ms", "a\tb\n c", " A\vB\fC\r ")),
               c("isi_ms", "a b c", "a b c"))
  # Nothing outside ASCII is folded (the database folds nothing outside it): a
  # no-break space, other Unicode white space, a letter whose lower case is ASCII
  # under some collations (U+0130, the Kelvin sign) and accented letters are refused.
  for (name in list("", "9lives", "probe.depth", strrep("a", 64), "naïve", NA_character_,
                    "probe\u200bdepth", "Probe\u00a0Depth", "\u3000probe",
                    "probe\u2003depth", "depth\u0085", "\u0130d", "\u212aelvin",
                    "\u00c9TAT")) {
    expect_caras(normalize_variable_name(name), "invalidVariableName")
  }
})

test_that("the column lists and patterns are the MATLAB class's", {
  path <- matlab_class()
  skip_if(is.null(path), "not inside a checkout of the repository")
  source_text <- paste(readLines(path, encoding = "UTF-8", warn = FALSE), collapse = "\n")
  body <- sub("^.*function cols = recordEventColumns", "", source_text)
  body <- sub("function tags = normalizeTag.*$", "", body)
  cases <- regmatches(body, gregexpr('case "[a-z]+"[^;]*;', body))[[1]]
  expect_length(cases, 4)
  for (case in cases) {
    words <- regmatches(case, gregexpr('"[a-z_]+"', case))[[1]]
    words <- gsub('"', "", words, fixed = TRUE)
    expect_equal(record_event_columns(words[1]), words[-1])
  }
  known <- sub('^.*known = \\["birth"', '"birth"', source_text)
  known <- sub("\\];.*$", "", known)
  expect_equal(gsub('"', "", regmatches(known, gregexpr('"[a-z]+"', known))[[1]], fixed = TRUE),
               EVENT_TYPES)
  for (pattern in c(TAG_NAMESPACE_RE, TAG_VALUE_RE, VARIABLE_RE)) {
    expect_true(grepl(paste0("'", pattern, "'"), source_text, fixed = TRUE))
  }
  expect_caras(record_event_columns("surgery"), "invalidValue")
  expect_equal(detail_table("husbandry"), "husbandry_event")
  expect_caras(detail_table("event; DROP TABLE lab.event"), "unknownEventType")
})

test_that("numbers are written with the digits that read back as the same double", {
  expect_equal(number_text(71.9), "71.9")
  expect_equal(number_text(0.1 + 0.2), "0.30000000000000004")
  expect_equal(number_text(1 / 3), "0.3333333333333333")
  expect_equal(number_text(64), "64")
  expect_equal(number_text(12000000000), "12000000000")
  expect_equal(number_text(-4.2), "-4.2")
  expect_equal(number_text(2^53 - 1), "9007199254740991")
  for (x in c(71.9, 0.1 + 0.2, 1 / 3, 1e-7, 123456.789, 2^60, -0.001)) {
    expect_identical(as.numeric(number_text(x)), x)
  }
  expect_equal(bind_value(71.9), list(text = "71.9", cast = "::numeric"))
  expect_equal(bind_value(64L), list(text = "64", cast = "::bigint"))
  expect_equal(bind_value(TRUE), list(text = "true", cast = "::boolean"))
  expect_null(bind_value(NULL))
  expect_null(bind_value(NA))
  expect_null(bind_value(NaN))
  expect_null(bind_value(NA_character_))
  expect_caras(bind_value(Inf), "nonFiniteValue")
  expect_caras(bind_value(c(1, 2)), "scalarExpected")
  expect_equal(bind_value(""), list(text = "", cast = ""))
  expect_equal(bind_value(as.Date("2026-07-02")), list(text = "2026-07-02", cast = "::date"))
})

# The double with this bit pattern (16 hexadecimal digits, sign bit first).
from_bits <- function(bits) {
  bytes <- strtoi(substring(bits, seq(1, 15, 2), seq(2, 16, 2)), 16L)
  readBin(as.raw(bytes), "double", n = 1, size = 8, endian = "big")
}

test_that("a number's text is one a correctly rounding reader takes back", {
  # The digits are the package's own, so this holds on every platform; R's
  # sprintf on Windows does not print every double exactly (2^70 below).
  # Each text was checked with Python's float(), which rounds correctly, to
  # read back as the double with these bits. For the first seven R's
  # as.numeric() also takes a 16-digit text back as that double, which a
  # correct reader (PostgreSQL) reads as its neighbour. The next two lie
  # exactly half-way to a shorter decimal; they are written with all digits
  # rather than rely on how a reader breaks the tie.
  cases <- c(
    "401df00615680000" = "7.4843982071615756",
    "41b2628e324788be" = "308448818.27943027",
    "8899371b3fae5d0a" = "-3.0546911145238222e-267",
    "805d20761ce681c2" = "-6.4809286289985844e-307",
    "371a41a5bb685298" = "2.9434481770460528e-43",
    "6a89d03359bffa98" = "1.6186401787565889e+205",
    "5dad11b4eeaf2e8e" = "1.7723951196184829e+143",
    "44b52d02c7e14af6" = "9.999999999999999e+22",
    "436ed2208d7c9890" = "69402292446872704",
    "4051f9999999999a" = "71.9",
    "3fd3333333333334" = "0.30000000000000004",
    "3fd5555555555555" = "0.3333333333333333",
    "3e7ad7f29abcaf48" = "1e-07",
    "40fe240c9fbe76c9" = "123456.789",
    "43b0000000000000" = "1.152921504606847e+18",
    "0010000000000000" = "2.2250738585072014e-308",
    "7fefffffffffffff" = "1.7976931348623157e+308",
    "4480f0cf064dd592" = "1e+22",
    "4340000000000000" = "9007199254740992",
    "4011666666666666" = "4.35",
    "3f0a36e2eb1c432d" = "5e-05",
    "430c6bf526340004" = "1000000000000000.5",
    "3ff0000000000001" = "1.0000000000000002",
    # The subnormals have fewer digits, and their shortest texts are shorter.
    "0000000000000001" = "5e-324",
    "0000000000000003" = "1.5e-323",
    "00000000000007e8" = "1e-320",
    "000fffffffffffff" = "2.225073858507201e-308",
    "0010000000000001" = "2.225073858507202e-308",
    # Where R's sprintf on Windows is wrong: it prints 2^70 as
    # 1180591620717411303444, gets most long expansions ("%.*f") wrong in
    # their last digits, and rounds some 16- and 17-digit texts wrongly.
    "4450000000000000" = "1.1805916207174113e+21",
    "3fb999999999999a" = "0.1",
    "3fc8f5c28f5c28f6" = "0.195",
    "7fe0000000000000" = "8.98846567431158e+307",
    "4340000000000001" = "9007199254740994",
    "0059865a0a1fb43b" = "5.6794590577103515e-307",
    "4324a42f43d27c0d" = "2905011221249542.5",
    "080cb401a0506098" = "6.791464827523362e-270",
    "764d45296457abc6" = "7.2006447960023764e+261",
    # Powers of two (2^-24, 2^89): the nearest 16-digit text lies on the
    # dense side below and misses; the one above reads back.
    "3e70000000000000" = "5.960464477539063e-08",
    "4580000000000000" = "6.189700196426902e+26")
  for (bits in names(cases)) expect_equal(number_text(from_bits(bits)), cases[[bits]])
  expect_identical(from_bits("4051f9999999999a"), 71.9)
  expect_equal(number_text(-0), "-0")
  expect_equal(number_text(-71.9), "-71.9")
  expect_equal(number_text(2^70), "1.1805916207174113e+21")
  # The exact expansions the decision rests on, worked out without sprintf.
  expect_equal(paste(exact_digits(2^70, 70), collapse = ""), "1180591620717411303424")
  # 0.1 times 10^57 (57 = 53 - its binary exponent, -4).
  expect_equal(paste(exact_digits(0.1, -4), collapse = ""),
               "100000000000000005551115123125782702118158340454101562500")
  expect_equal(paste(whole_digits(2^54), collapse = ""), "18014398509481984")
  # A whole number is written without a fraction or an exponent.
  expect_equal(number_text(72), "72")
  expect_equal(number_text(-3e15), "-3000000000000000")
})

test_that("a timestamp is sent with its microseconds and a UTC offset", {
  t <- as.POSIXct("2026-07-02 10:00:00", tz = "America/New_York") + 0.123456
  expect_equal(time_text(t), "2026-07-02 14:00:00.123456+00")
  expect_equal(bind_value(t), list(text = "2026-07-02 14:00:00.123456+00",
                                   cast = "::timestamptz"))
  expect_equal(time_text(as.POSIXct("2026-12-31 23:59:59", tz = "UTC") + 0.9999996),
               "2027-01-01 00:00:00.000000+00")
  expect_equal(time_text(as.POSIXct("1969-12-31 23:59:59.5", tz = "UTC")),
               "1969-12-31 23:59:59.500000+00")
  expect_equal(bind_value(as.POSIXlt(t))$text, "2026-07-02 14:00:00.123456+00")
  # Every field has its width, also in a year before 1000.
  expect_equal(time_text(as.POSIXct("0999-03-04 05:06:07", tz = "UTC")),
               "0999-03-04 05:06:07.000000+00")
  expect_caras(time_text(as.POSIXct("9999-12-31 23:59:59", tz = "UTC") + 1), "invalidValue")
  expect_caras(as_time("2026-07-02 10:00", "occurred_at"), "invalidValue")
  expect_null(as_time(NULL, "occurred_at"))
  expect_null(as_time(as.POSIXct(NA), "occurred_at"))
})

test_that("JSON text is kept as written", {
  text <- '{"Th": [9, 3], "fs": 30000.0, "gain": 0.19500}'
  expect_equal(unclass(json_text(text)), text)
  expect_equal(bind_value(json_text(text)), list(text = text, cast = "::jsonb"))
  for (bad in list("", "  ", "{", '{"a": NaN}', NA_character_, 5)) {
    expect_caras(json_text(bad), "invalidJson")
  }
  j <- json_text(' {"fs": 30000.0, "b": [1,  2]} ')
  expect_equal(unclass(json_with_member(j, "client_digest", "ab")),
               '{"client_digest":"ab","fs": 30000.0, "b": [1,  2]}')
  expect_equal(unclass(json_with_member(json_text("{}"), "ids", "x", array = TRUE)),
               '{"ids":["x"]}')
  expect_equal(unclass(json_with_member(json_text("{ }"), "ids", character(), array = TRUE)),
               '{"ids":[] }')
  expect_caras(json_with_member(j, "fs", "x"), "invalidJson")
  expect_caras(json_with_member(json_text("[1]"), "a", "x"), "invalidJson")
  expect_caras(json_with_member(j, "Bad Name", "x"), "invalidValue")
})

test_that("a list is encoded as JSON with every digit", {
  value <- list(gain = 0.1 + 0.2, n = 2^52, ok = TRUE, none = NULL, list = list(1, "a"),
                vec = c(9, 3), one = I(5), d = as.Date("2026-07-02"), s = "ü\n\"q\"")
  expect_equal(json_encode(value),
               paste0('{"gain": 0.30000000000000004, "n": 4503599627370496, "ok": true, ',
                      '"none": null, "list": [1, "a"], "vec": [9, 3], "one": [5], ',
                      '"d": "2026-07-02", "s": "ü\\n\\"q\\""}'))
  expect_equal(json_encode(list()), "[]")
  expect_equal(json_encode(setNames(list(), character())), "{}")
  expect_equal(json_encode(list(a = NA, b = c(1, NA))), '{"a": null, "b": [1, null]}')
  expect_equal(json_encode(list(gain = 0.195, w = 71.9)), '{"gain": 0.195, "w": 71.9}')
  # A bit64 integer64 (RPostgres's bigint, so bit64 is always installed with
  # this package) keeps every digit; as.numeric() would round it.
  big <- bit64::as.integer64("9007199254740993")
  expect_equal(json_encode(big), "9007199254740993")
  expect_equal(json_encode(list(n = big, v = bit64::as.integer64(c("-9223372036854775807", NA)),
                                none = bit64::NA_integer64_, one = I(big))),
               paste0('{"n": 9007199254740993, "v": [-9223372036854775807, null], ',
                      '"none": null, "one": [9007199254740993]}'))
  expect_equal(bind_value(list(id = big))$text, '{"id": 9007199254740993}')
  expect_equal(json_encode(list(t = as.POSIXct("2026-07-02 14:00:00", tz = "UTC") + 0.5)),
               '{"t": "2026-07-02T14:00:00.500000+00:00"}')
  expect_equal(json_encode(list(inner = json_text('{"x": 1.50}'))), '{"inner": {"x": 1.50}}')
  expect_true(jsonlite::validate(json_encode(list(s = "tab\there \001 back\\slash"))))
  expect_equal(bind_value(list(a = 1))$cast, "::jsonb")
  # A list given for a JSON column is a value, also when it is empty: the
  # empty object, not "nothing given".
  expect_true(is_provided(list()))
  expect_equal(bind_value(list()), list(text = "{}", cast = "::jsonb"))
  expect_equal(bind_value(list(a = list()))$text, '{"a": []}')
  for (bad in list(list(x = NaN), list(x = Inf), list(1, b = 2), list(f = sum))) {
    expect_caras(json_encode(bad), "invalidJson")
  }
})

test_that("typed arguments are checked", {
  expect_equal(as_integer(64, "n"), 64)
  expect_null(as_integer(NULL, "n"))
  expect_null(as_integer(NA, "n"))
  for (bad in list(64.5, "64", TRUE, c(1, 2))) expect_caras(as_integer(bad, "n"), "invalidValue")
  expect_caras(as_integer(-1, "n", minimum = 0), "invalidValue")
  expect_equal(as_date("2026-07-02", "d"), as.Date("2026-07-02"))
  expect_equal(as_date(as.POSIXct("2026-07-02 23:30:00", tz = "America/New_York"), "d"),
               as.Date("2026-07-02"))
  expect_caras(as_date("07/02/2026", "d"), "invalidValue")
  expect_caras(as_date("2026-13-45", "d"), "invalidValue")
  expect_equal(check_uuid("0190D7A4-7C4A-7B1E-9D3C-0123456789AB", "id"),
               "0190d7a4-7c4a-7b1e-9d3c-0123456789ab")
  for (bad in list("not-a-uuid", "0190d7a47c4a7b1e9d3c0123456789ab", 5)) {
    expect_caras(check_uuid(bad, "id"), "invalidValue")
  }
  expect_caras(check_identifier("weight_g; DROP", "column"), "invalidValue")
  expect_caras(check_kind("events"), "unknownEntityKind")
  expect_caras(only_names(list(a = 1, b = 2), "a", "overrides"), "invalidValue")
  expect_caras(only_names(list(1), "a", "overrides"), "invalidValue")
  expect_equal(array_literal(c("stage:raw", 'a"b\\c')), '{"stage:raw","a\\"b\\\\c"}')
  for (given in list("", 0, FALSE, list(a = 1), list())) expect_true(is_provided(given))
  for (missing in list(NULL, NA, NaN, NA_character_, character(), as.Date(NA))) {
    expect_false(is_provided(missing))
  }
})

test_that("a value that carries a name is the same value", {
  # digests["run1"], sapply() and unlist() give values with names.
  id <- "0190d7a4-7c4a-7b1e-9d3c-0123456789ab"
  expect_identical(as_text(c(run1 = "abc"), "digest"), "abc")
  expect_identical(check_uuid(c(first = toupper(id)), "id"), id)
  expect_identical(as_flag(c(a = TRUE), "flag"), TRUE)
  expect_true(same_text(c(run1 = "abc"), "abc"))
  expect_true(same_text(as_stored("abc"), "abc"))
  for (other in list("abd", NA_character_, character(), NULL, c("abc", "abc"))) {
    expect_false(same_text(other, "abc"))
  }
})

test_that("a flag that is not given takes its default", {
  # NA says "not given", as for every argument; isTRUE() would make it FALSE.
  for (missing in list(NULL, NA)) {
    expect_identical(flag_or(missing, "flag", TRUE), TRUE)
    expect_identical(flag_or(missing, "flag", FALSE), FALSE)
  }
  expect_identical(flag_or(FALSE, "flag", TRUE), FALSE)
  expect_identical(flag_or(c(a = TRUE), "flag", FALSE), TRUE)
  expect_caras(flag_or("yes", "flag", TRUE), "invalidValue")
  expect_caras(flag_or(c(TRUE, FALSE), "flag", TRUE), "invalidValue")
  # A text argument with a default (add_subject's sex, add_project_artifact's
  # kind) in the same way.
  for (missing in list(NULL, NA, NA_character_)) {
    expect_identical(text_or(missing, "sex", "U"), "U")
  }
  expect_identical(text_or(c(a = "F"), "sex", "U"), "F")
  expect_caras(text_or(1, "sex", "U"), "invalidValue")
})

test_that("a column named by the caller is held to its kind", {
  t <- as.POSIXct("2026-07-02 10:00:00", tz = "America/New_York") + 0.25
  held <- column_value("finished_at", as.POSIXlt(t), "detail")
  expect_s3_class(held, "POSIXct")
  expect_equal(time_text(held), "2026-07-02 14:00:00.250000+00")
  expect_equal(column_value("occurred_at", t, "event_overrides"), t)
  for (name in c("occurred_at", "recorded_at", "started_at", "finished_at", "created_at")) {
    expect_caras(column_value(name, "2026-07-02 10:00", "detail"), "invalidValue")
    expect_caras(column_value(name, 20260702, "detail"), "invalidValue")
  }
  for (name in WHOLE_NUMBER_COLUMNS) {
    expect_equal(column_value(name, 64, "detail"), 64)
    expect_caras(column_value(name, 64.5, "detail"), "invalidValue")
    expect_caras(column_value(name, "64", "detail"), "invalidValue")
  }
  # Another column is passed on as given; so is text taken from the database
  # and a value that means "set to NULL".
  expect_equal(column_value("weight_g", 64.5, "detail"), 64.5)
  expect_equal(column_value("notes", "2026-07-02 10:00", "detail"), "2026-07-02 10:00")
  stored <- as_stored("2026-07-02 14:00:00.25+00")
  expect_identical(column_value("occurred_at", stored, "detail"), stored)
  expect_null(column_value("finished_at", NULL, "detail"))
  expect_true(is.na(column_value("n_channels", NA, "detail")))
})

test_that("file checksums match known hashes", {
  folder <- withr::local_tempdir()
  abc <- file.path(folder, "abc.bin")
  writeBin(charToRaw("abc"), abc)
  expect_equal(file_checksum(abc),
               "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
  expect_equal(file_checksum(abc, algo = "md5"), "900150983cd24fb0d6963f7d28e17f72")
  empty <- file.path(folder, "empty.bin")
  file.create(empty)
  expect_equal(file_checksum(empty),
               "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
  # Longer than 8 MiB: the bytes 0..255 repeated, then five more.
  big <- file.path(folder, "big.bin")
  out <- file(big, "wb")
  writeBin(rep(as.raw(0:255), 8 * 2^20 / 256), out)
  writeBin(charToRaw("12345"), out)
  close(out)
  expect_equal(file.size(big), 8 * 2^20 + 5)
  expect_equal(file_checksum(big),
               "f4b7b91456afe86788f1af12f913715cdd2dde7b2d64c1a41b7a14f55755fa40")
  expect_caras(file_checksum(file.path(folder, "nope.bin")), "fileNotFound")
  expect_caras(file_checksum(abc, algo = "sha1"), "invalidValue")
})

test_that("a path is taken relative to where the storage root is mounted", {
  folder <- withr::local_tempdir()
  root <- file.path(folder, "data")
  dir.create(file.path(root, "G-0421", "s 1"), recursive = TRUE)
  dir.create(file.path(folder, "database"))
  inside <- file.path(root, "G-0421", "s 1", "raw_100%.dat")
  outside <- file.path(folder, "database", "x.dat")
  writeBin(as.raw(1), inside)
  writeBin(as.raw(1), outside)
  place <- relative_to_root(inside, paste0(root, .Platform$file.sep))
  expect_equal(place$relative, "G-0421/s 1/raw_100%.dat")
  expect_equal(relative_to_root(file.path(root, "G-0421", ".", "s 1", "..", "s 1",
                                          "raw_100%.dat"), root)$relative,
               "G-0421/s 1/raw_100%.dat")
  # "data" is not the parent of "database".
  expect_caras(relative_to_root(outside, root), "fileNotUnderRoot")
  expect_caras(relative_to_root(file.path(root, "missing.dat"), root), "fileNotFound")
  expect_caras(relative_to_root(inside, file.path(folder, "nope")), "rootNotFound")
})
