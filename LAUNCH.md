# Launch checklist

The launch is January 2027. Work down the list; each item says how, and what
notices if it is left out. "Nothing" means only this list does. Section numbers
(§) are those of [deployment-windows.md](design_docs/deployment-windows.md).

## Decide first (the repository's owner)

- [ ] **The existing animals and litters, and the transition.**
      `tools/sync_master_log.py` copies them from the master log, and goes on
      doing so while other members still edit the Sheet
      ([master-log-sync.md](design_docs/master-log-sync.md)). Before the first
      real sync: the open decisions (§9 there), and in the Sheet the frozen id
      columns (§2) and the experiment titles and members' names that end in a space. Until the
      animals are there, the NAS search holds their files (`unknown_subject`: it
      never creates a subject), and the forms page would give new pups ids from
      `SUBJ-ID-0001` on, which the lab's animals already have. *Noticed by:* a
      sync that stops or reports; held files in the search reports; nothing for
      the pup ids.
- [ ] **Colony entry during the transition.** Tell every member: animals,
      litters, pairs, deaths and protocols go into the Sheet only, until the
      cut-over; the database refuses them with that reason once it is told so
      (below, *Before anything is stored*). *Noticed by:* the first member who
      tries.
- [ ] **What becomes of `design_docs/migrations/pre-launch/`** (archived,
      untested, applied by nothing): keep or delete. *Noticed by:* nothing.
- [ ] **Public repositories.** Confirm that all three should stay public. What
      is removed from a file stays in the git history. No password that was
      ever written into a repository is used on the server. *Noticed by:*
      nothing.

## Before anything is stored

- [ ] Install PostgreSQL, one pinned major version, and set
      `max_locks_per_transaction = 1024` in `postgresql.conf`, then restart
      (§1.1). *Noticed by:* nothing until a large record or correction fails
      with `out of shared memory`.
- [ ] Create the owner and the database, then apply the schema and the grants
      as the owner (§1.2, §1.3):
      `psql -X -v ON_ERROR_STOP=1 -h localhost -U lab_admin -d lab -f design_docs/schema.sql`
      and the same with `design_docs/grants.sql`. Write down the commit.
      *Noticed by:* the clients refuse to connect; the drift check (§4.7).
- [ ] One login per member and per service, never a shared one (§1.4), and the
      reference rows (`storage_root`, `species`, ...). Whoever leaves is
      disabled with `ALTER ROLE ... NOLOGIN` (§1.4), which takes effect on the
      forms page at their next request. *Noticed by:* nothing for a shared
      login.
- [ ] **Begin the transition**, as `lab_admin`, before a member's first sign-in:
      `UPDATE lab.colony_entry SET entered_in = 'master_log';`
      ([master-log-sync.md](design_docs/master-log-sync.md) §1). A fresh install
      says `database`: members could then give an animal an id the Sheet gives
      too. *Noticed by:* the sync, which writes nothing and exits 1.
- [ ] Network access and TLS (§1.5, §1.6); the dashboard and forms servers
      behind IIS (§3). Sign in to `/forms/` through IIS from another
      workstation: that path has not been tried. *Noticed by:* the first person
      who cannot sign in.
- [ ] Only administrators can write `C:\src\CarasLabDB` (tasks run its code
      with the database passwords): check with `icacls C:\src\CarasLabDB`.
      *Noticed by:* nothing.
- [ ] No demo or example script of the clients is run against `lab`: what it
      writes is permanent. *Noticed by:* nothing.

## Jobs, backups and drills

- [ ] Register the scheduled jobs and the status check (§4, §4.8). Run each
      once by hand, then this must exit 0:
      `python tools\task_status.py check --status-dir C:\ProgramData\CarasLabDB\status`.
      A lab that does not run a task (the NAS search is optional) names the
      others with `--expect` (§4.8), for the dashboard too. *Noticed by:* the status check, once it is itself running (on a
      second machine).
- [ ] The master log sync, for the transition
      ([master-log-sync.md](design_docs/master-log-sync.md) §3): the service
      account and its key, the login `lab_master_log` with its person row, a
      `check` and a first `sync` on a restored copy, then the daily task, and
      `master_log_sync` in both `--expect` lists. The read from Google has been
      tested against a stand-in only. It ends with the cut-over (§8 there),
      whose last step is `entered_in = 'database'`. *Noticed by:* the status
      check.
- [ ] First backup, with `--also-copy` (§4.1), its check, and a look at the
      off-machine copy (`icacls` on one file: the right people can read it).
      *Noticed by:* the backup check.
- [ ] Continuous archiving on, and the first base backup (§4.5). *Noticed by:*
      the WAL check.
- [ ] A restore drill (§5), a point-in-time drill (§5.1) and the server-loss
      drill on a spare machine (§5.2). *Noticed by:* nothing.
- [ ] §8, the verification checklist, on the Windows server: CI's `windows` job
      runs the server tools and the forms checks on Windows, but not the
      installer, the services, Task Scheduler, the firewall, IIS, the dashboard
      server or the point-in-time recovery. *Noticed by:* nothing.

## At launch (when the lab starts entering real data)

- [ ] **Freeze the launched schema**, on the commit the server was installed
      from, and commit what it writes:
      `python tests/check_migrations.py --freeze-launch`
      ([migrations/README.md](design_docs/migrations/README.md)).
      *Noticed by:* `tests/check_migrations.py` fails from 2027-02-01 while
      `design_docs/migrations/launch/` is missing.
- [ ] **One schema version everywhere**: `schema.sql`'s seed, the MCP server's
      and the forms server's `SCHEMA_VERSION`, and the MATLAB, Python and R
      clients' constants (in CarasLabDB-client):
      `python tests/check_migrations.py --client-dir ../CarasLabDB-client`.
      *Noticed by:* CI for this repository's; a client that differs from the
      database refuses to connect.
- [ ] **Code version 27A** in all three repositories
      (`python tools/code_version.py`; only the owner advances it). *Noticed
      by:* CI, for places that disagree within one repository.
- [ ] **Tag** the released commit of CarasLabDB, CarasLabDB-client and
      CarasLabDB-app: `git tag -a 27A -m 27A <commit>`, then
      `git push origin 27A`. *Noticed by:* nothing.
- [ ] **Protect the default branches** (`master` here, `main` in the client and
      the app; GitHub, Settings, Branches): pull request and passing checks
      required, no force push. *Noticed by:* nothing.
- [ ] **Retire the "not live yet" sentences** (no compatibility code, changes in
      `schema.sql` alone): in CarasLabDB-client `CLAUDE.md` and
      `docs/architecture.md`; in CarasLabDB-app `CLAUDE.md`; here `CLAUDE.md`,
      `README.md`, `database-design.md`, `deployment-requirements.md`,
      `migrations/README.md`, and the header comment of `schema.sql` (that file
      is frozen: change it before freezing, or leave it). *Noticed by:*
      nothing.

## Just after

- [ ] Every schema change is made in `schema.sql` and as a migration numbered
      from `002` ([migrations/README.md](design_docs/migrations/README.md)).
      *Noticed by:* `tests/check_migrations.py` in CI, once frozen.
- [ ] Switch a NAS directory from `report` to `register` only after reading its
      report (§4.4). *Noticed by:* nothing; registrations are permanent.
- [ ] After a week: the status check is quiet, the weekly verification wrote its
      status file, and `verify.log` has no `SKIP` lines. *Noticed by:* the
      status check (not the `SKIP` lines).
