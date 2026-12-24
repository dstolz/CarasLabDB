# Migrations

Until launch there are none: the schema is version 1 and every change is
made in `design_docs/schema.sql` directly. `pre-launch/` archives the upgrade
scripts of the numbering used before launch; nothing applies or tests them
(see its README).

From launch on, every change to the schema is made twice: in `schema.sql`,
which installs the current version on a fresh database, and in a numbered
script here, which brings a database at the previous version to the same
place. `tests/check_migrations.py` checks that the two agree, in CI on
PostgreSQL 17 and 18.

## At launch, once

The comparison starts from the schema as launched, kept in `launch/`. With
`schema.sql` and `grants.sql` committed as they are launched (version 1):

```
python tests/check_migrations.py --freeze-launch
```

It copies the two files, as committed at `HEAD`, to `launch/schema.sql` and
`launch/grants.sql` and writes `launch/launch.json`: the version, the commit
and the SHA-256 of each copy. Commit the folder. It is never edited: the
check compares each copy with its SHA-256 and with the file at that commit,
so it needs the repository's history (CI checks out with `fetch-depth: 0`).

The copies are in the repository, rather than read from a git tag, so that a
change to them is a reviewed commit (a tag can be moved without one) and the
check works in any checkout, shallow ones included, as long as it can read the
named commit.

**If the freeze is forgotten.** Without `launch/` the check only compares
version numbers, so a later edit of `schema.sql` with no migration would
pass. To stop that, `tests/check_migrations.py` holds a date, `FREEZE_DUE`
(2027-02-01): from that day on the check fails until `launch/` is committed.
If the database has been launched, run `--freeze-launch` and commit the
folder; it freezes the files at `HEAD`, so when `schema.sql` or `grants.sql`
changed since the server was installed, run it on the commit that was
installed and make the later change migration `002`. If the launch has
slipped, move `FREEZE_DUE` in a commit of its own.

The check also prints the schema-version constants of the three clients and
fails when one differs, if a CarasLabDB-client checkout is beside this
repository (or `--client-dir DIR` names one); CI has none, so run it that way
on a computer that has both before a release.

## Writing a migration

A migration is `NNN_name.sql` directly in this folder: three digits, numbered
from `002` without a gap, a lower-case name. Nothing else belongs here but
this README, `pre-launch/` and `launch/`; the check fails on anything else
rather than overlook a misnamed script.

1. Change `schema.sql` and raise the version it seeds
   (`INSERT INTO lab.schema_version ... VALUES (N, ...)`) to the new number.
   A column added to an existing table goes last in its `CREATE TABLE`, where
   `ALTER TABLE ... ADD COLUMN` puts it.
2. Write `NNN_name.sql`. It starts by refusing any version but the one it
   upgrades, makes the change, and ends by inserting its own version row:

   ```sql
   -- 002_event_source.sql: <what changes, and anything to do afterwards>.
   DO $$
   BEGIN
       IF (SELECT max(version) FROM lab.schema_version) IS DISTINCT FROM 1 THEN
           RAISE EXCEPTION 'this script upgrades schema version 1, not %',
               (SELECT max(version) FROM lab.schema_version);
       END IF;
   END;
   $$;

   ALTER TABLE lab.event ADD COLUMN source text;
   -- ... every function and view that changes, copied from schema.sql ...

   INSERT INTO lab.schema_version (version, description) VALUES
       (2, 'event.source');
   ```

   - Every function and view it defines is copied from `schema.sql` byte for
     byte, from its name to its semicolon (`CREATE OR REPLACE` may stand for
     `CREATE`).
   - A view that selects `x.*` from a table that gains a column is defined
     again, or it keeps its old columns. When other columns follow the `x.*`
     (as in `lab.event_version`), `CREATE OR REPLACE VIEW` cannot add one
     before them: drop the view, and the views that depend on it, and create
     them again.
   - Rows `schema.sql` seeds (an event type, a tag namespace, ...) are
     inserted or changed here too.
   - A helper the script needs only while it runs goes in a `DO` block or in
     `pg_temp`, not in `lab`.
   - It runs in one transaction (`psql -1`, as the upgrade runbook applies
     it), so it cannot use a command that refuses one.
3. Change `grants.sql` if the new objects need anything beyond what its
   `ALL TABLES` lines and default privileges give. It is run again after
   every migration (deployment-windows.md §6, step 4), and it takes back
   what an earlier version of it granted and should no longer be granted:
   the upgraded database keeps every grant otherwise.
4. Raise the version the servers here check to `N`:
   `SCHEMA_VERSION` (`mcp-server/src/caraslabdb_mcp/db.py`) and
   `SCHEMA_VERSION` (`web/forms/server.py`), and the tests that name the
   version. The clients check it too (in CarasLabDB-client): a change they
   must follow is a separate pull request there, merged with this one.
5. Run the check, as a PostgreSQL superuser (it creates two scratch
   databases, and `grants.sql` creates roles):

   ```
   python tests/check_migrations.py [--pg-exec CMD] [--diff-file FILE]
   ```

## What the check compares

On one new database it applies `launch/schema.sql`, `launch/grants.sql`,
every migration in order and then the current `grants.sql`; on another,
`schema.sql` and `grants.sql`. It fails when:

- `pg_dump --schema-only` of the two differs, privileges included, after
  leaving out only what is not schema (the version lines and the random key
  lines of the dump's header and end) and comparing the grants on one object
  in any order (they come in the order they were made). Entries must come in
  the same order, columns in the same position. It prints a unified diff;
  `--diff-file` writes all of it;
- any lab table but `schema_version` and `row_history` holds other rows
  after the upgrade than after a fresh install (the columns whose default is
  the clock are left out). Rows a migration wrote to `row_history` are
  reported, not compared;
- after a migration `lab.schema_version` does not hold exactly the versions
  from the launched one to that migration's number, or the fresh install
  holds anything but `schema.sql`'s version;
- `schema.sql`'s version is not the last migration's number, or a client
  constant is not that number;
- a function or view a migration defines (its last definition, unless a later
  `DROP` removes it) is not byte for byte `schema.sql`'s: `pg_dump` shows a
  function's body as written, but not a view's text;
- the migrations are not numbered from `002` without a gap, or `launch/` is
  missing, edited, or not the files of the commit it names.

What it does not check: an upgrade of a database that holds rows (it
upgrades an empty launched install), the versions of `grants.sql` between
launch and now (it applies the launched one and the current one), that a
script refuses the wrong version, and anything on a PostgreSQL version CI
does not run. Read a migration with those in mind.

On the server, `tools/check_schema_drift.py` compares the deployed database
with the checkout's `schema.sql` and `grants.sql` (deployment-windows.md
§4.7); update the checkout with every migration, or it reports the
difference.
