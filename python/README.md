# caraslabdb — Python client for the Caras Lab metadata database

Read and write the lab's PostgreSQL schema (`lab`) from Python with the
methods of the MATLAB class `@CarasLabDB`, under `snake_case` names:

```python
from datetime import datetime
from caraslabdb import CarasLabDB

db = CarasLabDB(host="nas-main.lab", dbname="lab", user="jdoe")   # password from ~/.pgpass
session = db.add_session(subject_id="G-0421", label="2026-07-02_pen1",
                         storage_root_id=1, relative_path="G-0421/2026-07-02_pen1")
event = db.add_recording_event(subject_id="G-0421", session_id=session,
                               occurred_at=datetime.now().astimezone(),
                               sample_rate_hz=30000, n_channels=64)
files = db.get_artifacts(subject_id="G-0421", tags="stage:raw")    # a list of dicts
frame = files.to_frame()                                            # a pandas DataFrame
```

Install from a checkout of the repository with `pip install -e python`
(add `[pandas]` for `to_frame()`). It needs Python 3.10 or later and
psycopg 3.

The guide — connecting, the naming rule, what a read returns and a write
takes, and what differs from the MATLAB class — is
[design_docs/python-r-clients.md](../design_docs/python-r-clients.md). A
script that walks through the main paths is
[examples/caraslabdb_demo.py](../examples/caraslabdb_demo.py).

Tests (`python/tests`): `python -m pytest python/tests` runs the ones that
need no database; set `CARASLABDB_TEST_DB` to a scratch database that has
`design_docs/schema.sql` and `design_docs/grants.sql` applied to run the
rest (see `python/tests/conftest.py`).
