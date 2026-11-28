# Runs the R client's tests (r/caraslabdb/tests/testthat) against the
# installed package, from the root of the repository:
#
#   R CMD INSTALL r/caraslabdb
#   CARASLABDB_TEST_DB=lab_rclient Rscript tests/run_r_client_tests.R
#
# CARASLABDB_TEST_DB names a scratch database that has design_docs/schema.sql
# and design_docs/grants.sql applied; the rest of the connection comes from
# the PG* environment (see r/caraslabdb/tests/testthat/helper-db.R). Without
# it only the tests that need no database run.
#
# Exits 1 when a test fails or warns, and also when CARASLABDB_TEST_DB is set
# and a test was skipped: in CI a skipped database test would otherwise look
# like a passing one. A warning the tests do not expect is a defect too: the
# first run with RPostgres passed every test while a refused statement left
# its result object open on the connection, and only the warnings said so.

library(testthat)

folder <- file.path("r", "caraslabdb", "tests", "testthat")
if (!dir.exists(folder)) stop("Run this from the root of the repository.")

results <- as.data.frame(test_dir(folder, package = "caraslabdb", load_package = "installed",
                                  reporter = "check", stop_on_failure = FALSE))
failed <- sum(results$failed) + sum(results$error)
skipped <- sum(results$skipped)
warned <- sum(results$warning)
with_database <- nzchar(Sys.getenv("CARASLABDB_TEST_DB", ""))
cat(sprintf("run_r_client_tests: %d tests, %d failed, %d warnings, %d skipped%s\n",
            nrow(results), failed, warned, skipped,
            if (with_database) "" else " (no database: CARASLABDB_TEST_DB not set)"))
if (failed > 0 || warned > 0 || (with_database && skipped > 0)) quit(status = 1)
cat("run_r_client_tests: OK\n")
