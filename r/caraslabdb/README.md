# caraslabdb — R client for the Caras Lab metadata database

Read and write the lab's PostgreSQL schema (`lab`) from R with the methods of
the MATLAB class `@CarasLabDB`, under `snake_case` names:

```r
library(caraslabdb)

db <- CarasLabDB$new(host = "nas-main.lab", dbname = "lab", user = "jdoe")  # password from ~/.pgpass
session <- db$add_session(subject_id = "G-0421", label = "2026-07-02_pen1",
                          storage_root_id = 1, relative_path = "G-0421/2026-07-02_pen1")
event <- db$add_recording_event(subject_id = "G-0421", session_id = session,
                                occurred_at = Sys.time(), sample_rate_hz = 30000,
                                n_channels = 64)
files <- db$get_artifacts(subject_id = "G-0421", tags = "stage:raw")       # a data frame
db$disconnect()
```

Install from a checkout of the repository with
`install.packages("r/caraslabdb", repos = NULL, type = "source")`, or with
`remotes::install_github("dstolz/CarasLabDB", subdir = "r/caraslabdb")`. It
needs R 4.1 or later and the packages DBI, RPostgres, R6, jsonlite and
digest.

The guide — connecting, the naming rule, what a read returns and a write
takes, and what differs from the MATLAB class — is
[design_docs/python-r-clients.md](../../design_docs/python-r-clients.md). A
script that walks through the main paths is
[examples/caraslabdb_demo.R](../../examples/caraslabdb_demo.R). Each method
is described in the comment above it in `R/`.

The client is written against DBI and uses RPostgres, the driver it is
tested with in CI. Tests (`tests/testthat`): `Rscript
tests/run_r_client_tests.R` from the repository root, after `R CMD INSTALL
r/caraslabdb`; set `CARASLABDB_TEST_DB` to a scratch database that has
`design_docs/schema.sql` and `design_docs/grants.sql` applied to run the ones
that need a database (see `tests/testthat/helper-db.R`).
