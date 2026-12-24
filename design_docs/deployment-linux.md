# Deploying CarasLabDB on Linux

> **The lab's production deployment is on Windows 11**: see
> [deployment-windows.md](deployment-windows.md), which is the complete
> guide (roles, TLS, the dashboard behind a reverse proxy, scheduled jobs,
> restore and upgrade runbooks). This guide is the Linux alternative and
> follows the same role model; for anything it covers only briefly, the
> Windows guide's section of the same name applies.

This guide walks through standing up the parts of the system on a Linux
server or workstation (Debian/Ubuntu and RHEL/Rocky/Fedora commands are both
given):

1. **The PostgreSQL database**: applies `design_docs/schema.sql` and
   `design_docs/grants.sql` to a running Postgres 17+ server. This is the
   actual data store.
2. **The clients** (CarasLabDB-client) and **the MATLAB app**
   (CarasLabDB-app): the tools researchers use to read and write metadata.
   Not part of this repository (§2).
3. **The web dashboard** (`web/lab-dashboard.html`): a standalone, static
   visualization page. It runs on synthetic in-page data and does **not** talk
   to the database, so it can be deployed by itself if that is all you need.
   A **live** variant (`web/live/`) that reads the real database is also
   covered.
4. **Backups and scheduled checks**: `tools/backup_lab.py`,
   `tools/restore_lab.py`, `tools/verify_artifacts.py` and
   `lab.fn_check_integrity()`.

You do not need all of them on every machine. A researcher's workstation
typically needs #2 (MATLAB) plus network access to a shared database server. A
lab server hosts #1 (and often the live dashboard). The static dashboard (#3)
can live anywhere a browser or static file server can reach it.

Commands below are for **bash**. Lines prefixed with `sudo` need root; the rest
run as your normal login user. The SQL, the `psql` commands and the Python
tools were run on Ubuntu 24.04 with PostgreSQL 16; package installation,
`systemd` units, firewalls, cron and the reverse proxy are marked *(not
verified in this repository's testing)*.

---

## 0. Prerequisites overview

| Component | Requires | Where it runs |
|-----------|----------|---------------|
| Database  | PostgreSQL 17 or newer | Lab server (or localhost for testing) |
| Clients and MATLAB app | See CarasLabDB-client and CarasLabDB-app | Each researcher workstation |
| Web dashboard | Any modern browser; Python 3 (optional, only to serve it) | Anywhere |
| Live dashboard, backups, checks | Python 3; the PostgreSQL client programs; `psycopg` for the verifier | The lab server |

The database and a client can both live on one machine for a single-user
or evaluation setup. For lab use, run Postgres on a shared server and point
each workstation's client at it over the network.

This guide assumes the repo is checked out at `/srv/CarasLabDB` on the server;
substitute your actual path throughout. The logins it uses are those of
[deployment-windows.md](deployment-windows.md) §0.1: a non-superuser owner
`lab_admin`, the group roles `lab_rw` and `lab_ro` (never logins), one login
per lab member, and the service logins `lab_dashboard`, `lab_mcp` (both in
`lab_ro`), `lab_verifier` and `lab_scanner` (both in `lab_rw`); and, while the
lab still keeps its master log in the Google Sheet, `lab_master_log` (in
`lab_log_sync`).

---

## 1. Deploy the PostgreSQL database

### 1.1 Install PostgreSQL

*(Not verified in this repository's testing.)*

PostgreSQL 17 is the minimum. A distribution's own package may be older (Ubuntu
24.04 ships 16): look before you install it, and otherwise use the official PGDG
repository, <https://www.postgresql.org/download/linux/>, as here.

**Debian / Ubuntu**: the package auto-creates a cluster and starts the service:

```bash
sudo apt update
sudo apt install -y postgresql-common
sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh
sudo apt install -y postgresql-17 postgresql-client-17
```

**RHEL / Rocky / Fedora**: you must initialize the data directory and enable
the service yourself. With the PGDG repository added (the page above gives the
command for your release), the service is `postgresql-17`, which stands for
`postgresql` in the commands of this guide:

```bash
sudo dnf install -y postgresql17-server postgresql17
sudo /usr/pgsql-17/bin/postgresql-17-setup initdb
sudo systemctl enable --now postgresql-17
```

On RHEL-family systems the initial `pg_hba.conf` authenticates TCP
connections from `127.0.0.1` / `::1` with `ident`, not with a password, so
`psql -h localhost -U lab_admin` and the live dashboard fail until those
lines are changed to `scram-sha-256` (§1.5). Debian/Ubuntu already use
`scram-sha-256` there.

Confirm the service is running (both families use systemd):

```bash
systemctl status postgresql
```

On Linux, `psql`, `createdb`, and friends are installed on the system `PATH` by
the client package.

**Before anything is stored**, set `max_locks_per_transaction = 1024` in
`postgresql.conf` (§1.5 says where it is) and restart
(`sudo systemctl restart postgresql`):
every transaction takes advisory locks for each file it writes, from a table all connections
share, so at the default of 64 a correction of about 1,200 files or a record of about 3,000
fails with `out of shared memory` and can make another member's small write fail meanwhile.

### 1.2 Create the owner role and the database

Local socket connections use **peer authentication**, so the superuser is
reached as the `postgres` OS user. Create a dedicated, non-superuser owner
(the owner can drop the immutability triggers, so it should not be
`postgres`) and the database it owns:

```bash
sudo -u postgres psql -c "CREATE ROLE lab_admin LOGIN CREATEROLE PASSWORD 'CHANGE_ME_ADMIN';"
sudo -u postgres psql -c "CREATE DATABASE lab OWNER lab_admin;"
sudo -u postgres psql -c "REVOKE ALL ON DATABASE lab FROM PUBLIC;"
sudo -u postgres psql -d lab -c "REVOKE CREATE ON SCHEMA public FROM PUBLIC;"
```

The last line changes nothing on a new cluster. It matters on one upgraded
from PostgreSQL 14, which let every role create objects in schema `public`
(see `grants.sql`).

Put the administrator's password in their own `~/.pgpass` (mode `600`):
`localhost:5432:*:lab_admin:CHANGE_ME_ADMIN`.

### 1.3 Apply the schema and the grants as the owner

From the repo root (`/srv/CarasLabDB`):

```bash
psql -X -v ON_ERROR_STOP=1 -h localhost -U lab_admin -d lab -f design_docs/schema.sql
psql -X -v ON_ERROR_STOP=1 -h localhost -U lab_admin -d lab -f design_docs/grants.sql
psql -X -h localhost -U lab_admin -d lab -c "SELECT max(version) FROM lab.schema_version;"   # 1
```

`schema.sql` prints `NOTICE: trigger ... does not exist, skipping` lines;
they are expected. It creates the `lab` schema, all tables, triggers, views
and functions. No extension is needed.

`grants.sql` creates the group roles `lab_rw` and `lab_ro` without `LOGIN` if
they do not exist, and sets the privileges every deployment uses: both read
everything; `lab_rw` inserts everywhere except the logs the database writes
itself, and may edit in place only `session`, the project tables, the tag
vocabulary, the variable definitions and the descriptive columns of
`subject` (not `subject_id`); it may not edit `lab.person` or set its
`db_login`, and may not add event types. `UPDATE`/`DELETE` on the event log,
artifacts, provenance edges and logs are blocked by triggers whatever is
granted. Run it as `lab_admin` (a `CREATEROLE` role may
manage only roles it created), and again after every migration.

### 1.4 Logins: members and services

As `lab_admin` (`psql -h localhost -U lab_admin -d lab`). Each lab member gets
their own login and a `lab.person` row that maps it:

```sql
CREATE ROLE jdoe LOGIN PASSWORD 'initial-password' IN ROLE lab_rw;
INSERT INTO lab.person (full_name, email, role, db_login)
VALUES ('Jane Doe', 'jdoe@example.edu', 'student', 'jdoe');

CREATE ROLE lab_dashboard LOGIN PASSWORD 'CHANGE_ME_DASH' IN ROLE lab_ro;
CREATE ROLE lab_mcp       LOGIN PASSWORD 'CHANGE_ME_MCP'  IN ROLE lab_ro;
CREATE ROLE lab_verifier  LOGIN PASSWORD 'CHANGE_ME_VER'  IN ROLE lab_rw;
CREATE ROLE lab_scanner   LOGIN PASSWORD 'CHANGE_ME_SCAN' IN ROLE lab_rw;
GRANT INSERT ON lab.scan_run, lab.scan_run_result, lab.scan_file TO lab_scanner;
```

`lab_scanner` runs the scheduled NAS search (§5); it needs the `GRANT`
because `grants.sql` withholds the scan logs from `lab_rw`. To let a member
manage the list of directories it searches, `GRANT INSERT, UPDATE ON
lab.scan_directory TO jdoe;` ([nas-import.md](nas-import.md) §3.3).

The database stamps the connected login on every row a client writes and
uses `lab.person.db_login` (through `lab.fn_current_person()`) to fill
`recorded_by` and the other person columns when the client names nobody.
Offboarding disables the login and never drops it, because its name is in
the log:

```sql
ALTER ROLE jdoe NOLOGIN;
UPDATE lab.person SET is_active = false WHERE db_login = 'jdoe';
```

The forms page ends the member's session at their next request, whatever the
session had left: that request is not carried out, the page signs out and says
why, and entries not yet sent stay in that browser. A connection another program
has open goes on until it is closed (as a superuser: `SELECT
pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'jdoe';`).

Seed your reference rows (`storage_root`, `species`, ...) before real use;
members may add them, but only `lab_admin` can edit them afterwards. Renaming a subject is `SELECT lab.fn_rename_subject('old',
'new')` as `lab_admin`; `lab_rw` cannot change a `subject_id`.

### 1.5 Allow network connections (only if the DB serves other machines)

*(Not verified in this repository's testing.)*

If MATLAB will run on the **same** machine as Postgres, only the
`localhost` lines below matter.

For a shared server, edit the two config files. Their location differs by
distribution:

- Debian/Ubuntu: `/etc/postgresql/17/main/`
- RHEL/Rocky/Fedora: `/var/lib/pgsql/17/data/`

(`sudo -u postgres psql -c 'SHOW config_file;'` prints the exact path.)

- **`postgresql.conf`**: set `listen_addresses = '*'` (or the specific server
  IP).
- **`pg_hba.conf`**: allow the lab's logins from your lab subnet with
  password authentication, by group (`+lab_rw` is any member of `lab_rw`):

  ```
  host    lab    lab_admin   127.0.0.1/32      scram-sha-256
  host    lab    +lab_ro     127.0.0.1/32      scram-sha-256
  host    lab    +lab_rw     127.0.0.1/32      scram-sha-256
  host    lab    +lab_rw     192.168.1.0/24    scram-sha-256
  host    lab    +lab_ro     192.168.1.0/24    scram-sha-256
  ```

  On RHEL-family systems also change the default `ident` lines for
  `127.0.0.1/32` and `::1/128` to `scram-sha-256`. For TLS, set `ssl = on`
  with a certificate and use `hostssl` for the subnet lines, as in
  [deployment-windows.md](deployment-windows.md) §1.6 (including the check
  that MATLAB actually negotiates it).

Then restart the service and open the firewall port:

```bash
sudo systemctl restart postgresql
```

**Firewall: ufw (Debian/Ubuntu):**

```bash
sudo ufw allow from 192.168.1.0/24 to any port 5432 proto tcp
```

**Firewall: firewalld (RHEL/Rocky/Fedora):**

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.1.0/24" port port="5432" protocol="tcp" accept'
sudo firewall-cmd --reload
```

Restrict the firewall rule and `pg_hba.conf` to trusted subnets; do not expose
5432 to the open internet.

---

## 2. The clients and the MATLAB app (not deployed from this repository)

This repository is the server only. The MATLAB, Python and R clients are in
CarasLabDB-client (<https://github.com/dstolz/CarasLabDB-client>; a program
uses it as a git submodule, never this repository) and the MATLAB desktop app
in CarasLabDB-app. Their own guides say how to install and run them. The
server gives each member a login of their own (§1.4) and network access
(§1.5); a client refuses a database at a schema version it was not written for
(§6 of deployment-windows.md), so the database and the clients move together.

---

## 3. Deploy the web dashboard

### 3.1 Static (offline) dashboard

The dashboard is a single self-contained file, `web/lab-dashboard.html`
(Chart.js is loaded from a CDN; all data is generated in-page). It has **no
backend** and does not connect to Postgres.

**Serve it over HTTP (matches the repo's launch config):**

```bash
python3 -m http.server 8777 --directory web
```

Then browse to <http://localhost:8777/lab-dashboard.html>. This mirrors the
`lab-web` configuration already defined in `.claude/launch.json`. Without
network access to the CDN the page shows a notice in place of the charts.

For a persistent internal deployment, copy `lab-dashboard.html` to the web
root of any static host (nginx, Apache, a network share opened in a browser,
etc.); no server-side runtime is required.

### 3.2 Live dashboard (reads the real database)

`web/live/server.py` serves the generated `lab-dashboard-live.html` plus a
single `/api/data` endpoint that runs `web/live/lab_data.sql` against the `lab`
schema in a read-only transaction. A finished answer is reused for 5 seconds,
so page loads and refreshes inside that window share one query; after that the
export is run again only when the database has changed (or once it is an hour
old), so the page reflects current data. It needs only Python 3 (standard library)
and access to Postgres. Connection settings come from the standard libpq
environment variables (`PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, a password
file). It uses `psycopg`/`psycopg2` if importable, otherwise shells out to
`psql`.

It has **no authentication**. Run it bound to `127.0.0.1` (the default) as
`lab_dashboard`, a login that inherits `lab_ro`, and put a reverse proxy
that provides HTTPS and login in front of it. Do not pass `--host 0.0.0.0`.

Run it directly:

```bash
PGHOST=localhost PGDATABASE=lab PGUSER=lab_dashboard python3 web/live/server.py --port 8778
# then open http://127.0.0.1:8778/
```

The pages' Help links go to the lab's wiki on GitHub; `--help-url URL` (`https://`
or a relative path) names a copy of its pages, and `--help-url ""` leaves them
out on a network without internet access (the forms server takes the same
option).

**Run it as a systemd service** *(not verified in this repository's
testing)*. Keep the password out of the unit: put it in a password file
readable only by the service user, e.g. `/etc/caraslabdb/pgpass` owned by
`labweb`, mode `600`, containing `localhost:5432:lab:lab_dashboard:CHANGE_ME_DASH`.
Then create `/etc/systemd/system/caraslabdb-live.service`:

```ini
[Unit]
Description=Caras Lab live dashboard
After=network.target postgresql.service

[Service]
Type=simple
User=labweb
WorkingDirectory=/srv/CarasLabDB
Environment=PGHOST=localhost PGPORT=5432 PGDATABASE=lab PGUSER=lab_dashboard
Environment=PGPASSFILE=/etc/caraslabdb/pgpass
ExecStart=/usr/bin/python3 /srv/CarasLabDB/web/live/server.py --host 127.0.0.1 --port 8778
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Then enable and start it:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now caraslabdb-live
systemctl status caraslabdb-live
```

**Reverse proxy** *(not verified in this repository's testing)*. Serve it
through nginx or Apache with a TLS certificate for the dashboard's host name
and an authentication layer (campus single sign-on where available, or at
least HTTP basic authentication over HTTPS), proxying to
`http://127.0.0.1:8778/`. For nginx, the core of the server block is:

```nginx
server {
    listen 443 ssl;
    server_name labdash.example.edu;
    ssl_certificate     /etc/ssl/certs/labdash.crt;
    ssl_certificate_key /etc/ssl/private/labdash.key;
    auth_basic           "Caras Lab";
    auth_basic_user_file /etc/nginx/caraslabdb.htpasswd;
    location / { proxy_pass http://127.0.0.1:8778; }
}
```

Open 443 (not 8778) to the lab subnets in the firewall, as in §1.5.

---

## 4. Quick verification checklist

- [ ] `systemctl status postgresql` shows the service **active (running)**.
- [ ] `psql -h localhost -U lab_admin -d lab -c "\dt lab.*"` lists the schema
      tables, and `SELECT max(version) FROM lab.schema_version` returns 1.
- [ ] A member's own login (in `lab_rw`) can `SELECT`/`INSERT`, cannot
      `UPDATE lab.person` or an event, and `SELECT lab.fn_current_person()`
      returns their person.
- [ ] A client (CarasLabDB-client) connects with a member's login.
- [ ] `lab-dashboard.html` renders charts in the browser.
- [ ] (If deployed) `curl -s http://127.0.0.1:8778/api/data` on the server
      returns JSON, not an error object, and the dashboard is reachable from
      other machines only through the proxy.
- [ ] The backup job has produced a set and `--check` succeeds (§5).

---

## 5. Backups and maintenance

The event log is append-only and correction history is meaningful, so back up
the whole database, with its roles, using `tools/backup_lab.py`. It writes a
dump, the roles (`.globals.sql`: every login, its password hash and its
memberships) and a manifest of every table's row count and content digest,
taken in the dump's own snapshot, with the SHA-256 of the two files; reads
the dump back to its end before keeping it; copies and verifies the set with
`--copy-to`; and prunes sets older than `--keep-days` (default 30, keeping
the first set of each of the last `--keep-monthly` 12 months) only after all
of that succeeded. A set in which an append-only table has fewer rows than in
the set before fails the run and prunes nothing
([deployment-windows.md](deployment-windows.md) §4.1). It
runs as the `postgres` superuser (peer authentication as the `postgres` OS
user) into a directory that user can write:

```bash
sudo install -d -o postgres -g postgres -m 700 /var/backups/caraslabdb
sudo -u postgres python3 /srv/CarasLabDB/tools/backup_lab.py -d lab \
    --copy-to /mnt/offsite/caraslabdb --log-file /var/backups/caraslabdb/backup.log \
    /var/backups/caraslabdb
sudo -u postgres python3 /srv/CarasLabDB/tools/backup_lab.py --check 26 -d lab /var/backups/caraslabdb
sudo -u postgres python3 /srv/CarasLabDB/tools/backup_lab.py --check 26 --second-copy -d lab /mnt/offsite/caraslabdb
```

Add `--also-copy /etc/postgresql/17/main` (and the TLS certificate and key,
the dashboard's systemd unit, the proxy's configuration and a saved `crontab
-l`; on RHEL the two `.conf` files in the data directory) so that the set
also holds what rebuilds the server: files the `postgres` user can read,
listed with their SHA-256 in the manifest and checked by `--check`. A path
that is not there fails the backup
([deployment-windows.md](deployment-windows.md) §4.1). The copies include
keys as they are: the folder's permissions protect them. Leave a password
file (`.pgpass`) out, as that section says.

`--copy-to` must be storage off the machine (an NFS or SMB mount the
`postgres` user can write). `--check HOURS` takes no backup and succeeds only
if a dump newer than that exists, has the SHA-256 its manifest lists and
reads to its end: use it for monitoring, of the backup directory and, with
`--second-copy`, of the copy. What the `postgres` user can write it can also
spoil: keep one copy it cannot change, by snapshots of the mount or by
`backup_lab.py --pull-from` run on another machine as another account
([deployment-windows.md](deployment-windows.md) §4.1, *A copy the server
cannot change*).

Schedule them with cron *(not verified in this repository's testing)*. As the
`postgres` user (`sudo -u postgres crontab -e`):

```cron
30 2 * * * python3 /srv/CarasLabDB/tools/backup_lab.py -d lab --copy-to /mnt/offsite/caraslabdb --log-file /var/backups/caraslabdb/backup.log /var/backups/caraslabdb
0  8 * * * python3 /srv/CarasLabDB/tools/backup_lab.py --check 26 -d lab /var/backups/caraslabdb || echo "CarasLabDB backup is stale" | mail -s "CarasLabDB backup" admin@example.edu
10 8 * * * python3 /srv/CarasLabDB/tools/backup_lab.py --check 26 --second-copy -d lab /mnt/offsite/caraslabdb || echo "CarasLabDB second copy is stale" | mail -s "CarasLabDB backup copy" admin@example.edu
0  5 * * 6 python3 /srv/CarasLabDB/tools/restore_lab.py --drill /mnt/offsite/caraslabdb -d lab --no-roles >> /var/backups/caraslabdb/restore-drill.log 2>&1 || echo "CarasLabDB restore drill failed" | mail -s "CarasLabDB restore drill" admin@example.edu
```

(`mail` stands for whatever alerting you use.)

**Restore** with `tools/restore_lab.py`, as `postgres`, into a **new**
database; it creates the roles from the set that do not exist yet (existing
ones are left as they are), restores the dump in one transaction and reports
every table's row count and content digest against the manifest:

```bash
sudo -u postgres python3 /srv/CarasLabDB/tools/restore_lab.py \
    /var/backups/caraslabdb/lab_20261113_023000.dump lab_restored
```

Exit 0 means the counts and the content match. `--drill BACKUP_DIR` (the
weekly cron line above) restores the newest set into a database of its own,
compares it and drops it again. To put a restored copy into service, stop the
clients and swap names (`ALTER DATABASE lab RENAME TO lab_broken; ALTER
DATABASE lab_restored RENAME TO lab;`), then re-run `grants.sql`; the full
runbook is [deployment-windows.md](deployment-windows.md) §5. Test a restore
after setup and periodically.

**Point-in-time recovery** (continuous WAL archiving and weekly base backups,
`tools/pitr_lab.py`; why, and what each step checks, is in
[deployment-windows.md](deployment-windows.md) §4.5 and §5.1). The tool and
the drill were run on Linux with PostgreSQL 16 (`tests/check_pitr.py`, on a
cluster whose configuration files are in its data directory); cron, mounts
and a Debian cluster with its configuration in `/etc` were not. The archive
folder and the base-backup folder belong on another disk or a mount of
another machine, owned by `postgres`, mode `700`: they hold a complete copy
of the database. The server runs `archive_command` as `postgres`, and the
helper adds each file with a hard link (so that it never replaces one): the
folder's file system must allow hard links (local file systems and NFS do;
check an SMB mount with the drill). On Debian/Ubuntu `pg_verifybackup` and
`pg_ctl` are not on the `PATH`, hence `--pg-bin`. Once:

```bash
sudo -u postgres python3 /srv/CarasLabDB/tools/pitr_lab.py init-archive /mnt/offsite/caraslabdb-wal
```

It prints the lines for `postgresql.conf` (Debian/Ubuntu:
`/etc/postgresql/17/main/postgresql.conf`), here:

```
archive_mode = on
archive_timeout = 300
archive_command = '/usr/bin/python3 /srv/CarasLabDB/tools/pitr_lab.py archive-wal /mnt/offsite/caraslabdb-wal "%p" "%f"'
```

then `sudo systemctl restart postgresql`. Base backups weekly and the check
every hour, from the `postgres` crontab:

```cron
15 4 * * 0 python3 /srv/CarasLabDB/tools/pitr_lab.py base-backup --pg-bin /usr/lib/postgresql/17/bin --archive-dir /mnt/offsite/caraslabdb-wal --log-file /var/backups/caraslabdb/base-backup.log /mnt/offsite/caraslabdb-base
5  * * * * python3 /srv/CarasLabDB/tools/pitr_lab.py check --pg-bin /usr/lib/postgresql/17/bin --archive-dir /mnt/offsite/caraslabdb-wal --verify-base-every 20 --status-stale-hours 3 /mnt/offsite/caraslabdb-base || echo "CarasLabDB WAL archive needs attention" | mail -s "CarasLabDB WAL archive" admin@example.edu
```

To recover to a moment, build a new data directory and start it on another
port (it pauses at the target; `SELECT pg_wal_replay_resume();` opens it),
then take the database out with `backup_lab.py --port 5433` and
`restore_lab.py` as in [deployment-windows.md](deployment-windows.md) §5.1:

```bash
sudo -u postgres python3 /srv/CarasLabDB/tools/pitr_lab.py prepare-restore \
    --pg-bin /usr/lib/postgresql/17/bin --archive-dir /mnt/offsite/caraslabdb-wal \
    --target-time 2026-11-29T14:05:00-05:00 --new-port 5433 \
    /mnt/offsite/caraslabdb-base /var/lib/postgresql/pitr_1405
sudo -u postgres /usr/lib/postgresql/17/bin/pg_ctl -D /var/lib/postgresql/pitr_1405 \
    -l /var/lib/postgresql/pitr_1405/restore.log start
```

A base backup of a Debian cluster has no `postgresql.conf` or `pg_hba.conf`
(they are in `/etc`); `prepare-restore` then writes ones that accept local
connections only (peer over the socket, passwords over 127.0.0.1), and every
other setting is PostgreSQL's default. A setting raised in `/etc`
(`max_locks_per_transaction`, `max_connections`) must be repeated in the new folder's
`postgresql.conf` before it starts, or replay may stop with "insufficient
parameter settings".

**Status files for the dashboard.** Give the backup, backup check,
second-copy check, restore drill, verifier,
integrity report, NAS search, NAS search check, base-backup and WAL check
jobs `--status-dir /var/lib/caraslabdb/status` (a folder that exists,
writable by the accounts that run them and readable by the dashboard's);
each writes `<task>.json` there when it ends, whatever the outcome
([deployment-windows.md](deployment-windows.md) §4.6). The folder holds no
secrets. `tools/task_status.py check --status-dir
/var/lib/caraslabdb/status`, run daily from cron (with `--mail-to` and
`--smtp`), says which job failed or did not run; what it does and does not
see, and `--expect` for a deployment that does not run every task (the NAS
search is optional; the dashboard server takes `--expect` too), are in
[deployment-windows.md](deployment-windows.md) §4.8.

**File verification and integrity report.** On a machine that mounts the NAS,
as `lab_verifier` (it needs `pip install "psycopg[binary]"`):

```bash
PGHOST=dbhost PGDATABASE=lab PGUSER=lab_verifier \
    python3 /srv/CarasLabDB/tools/verify_artifacts.py --root nas-main=/mnt/nas-main
```

and the integrity report, as any login in `lab_ro` (e.g. `lab_dashboard`):

```bash
PGHOST=dbhost PGDATABASE=lab PGUSER=lab_dashboard \
    python3 /srv/CarasLabDB/tools/check_integrity.py \
    --log-file /var/log/caraslabdb/integrity.log --status-dir /var/lib/caraslabdb/status
```

It prints each row of `lab.fn_check_integrity()` and exits 0 when none is an
error (warnings are printed and counted), 1 when one is, and 2 on a usage,
connection or database error
([deployment-windows.md](deployment-windows.md) §4.3). Schedule the verifier
weekly and the integrity report daily from cron, with the password in that OS
user's `~/.pgpass`, and alert on either's non-zero exit; the verifier's are 1
a file missing or mismatched, 3 a file it could not check, 2 an error
([deployment-windows.md](deployment-windows.md) §4.2).

**Searching the NAS for new files.** `tools/import_nas_files.py` registers the
files on the NAS that the database does not know yet, in the directories the
administrator lists in `lab.scan_directory` ([nas-import.md](nas-import.md)).
On a machine that mounts the NAS, as `lab_scanner` (it needs `pip install
"psycopg[binary]"`), `run` wakes every 15 minutes and searches only the
directories that are due, and `check` exits 1 when a search failed in the last
26 hours or a directory is overdue. Register
the storage root, put its `.caraslabdb-root.json` marker in it, and list the
directories in `report` mode first. Cron *(not verified in this repository's
testing)*, with the password in that user's `~/.pgpass`; `flock -n` keeps a
slow search from piling up processes (the tool also takes a lock per
directory):

```cron
*/15 * * * * PGHOST=dbhost PGDATABASE=lab PGUSER=lab_scanner flock -n /var/lock/caraslabdb-nas-search.lock python3 /srv/CarasLabDB/tools/import_nas_files.py run --root nas-rig3=/mnt/nas-rig3 --status-dir /var/lib/caraslabdb/status --report-dir /var/lib/caraslabdb/nas-reports --cache-file /var/lib/caraslabdb/nas-headers.json --log-file /var/log/caraslabdb/nas-search.log
15 8 * * *   PGHOST=dbhost PGDATABASE=lab PGUSER=lab_scanner python3 /srv/CarasLabDB/tools/import_nas_files.py check --root nas-rig3=/mnt/nas-rig3 --status-dir /var/lib/caraslabdb/status --log-file /var/log/caraslabdb/nas-check.log || echo "CarasLabDB NAS search needs attention" | mail -s "CarasLabDB NAS search" admin@example.edu
```

`run` exits 1 when a directory ended `failed` or `unreachable`, or a report
could not be written, and 2 on a usage or connection error; alert on both.
The folder of `--log-file` must exist; a `--cache-file` that cannot be written
is only a warning. `scan` and `apply`, which resolve what `run` holds for a
person, are run by hand, not from cron ([nas-import.md](nas-import.md)
§10.3). [deployment-windows.md](deployment-windows.md) §4.4 describes the
exit codes, the status files and the first run.

**The master log sync**, during the transition only: `tools/sync_master_log.py
sync`, daily, as `lab_master_log`, copies the colony from the lab's Google Sheet
into the database, once `lab_admin` has set `lab.colony_entry` to `master_log`
(members' colony entries are refused from then on). That, the login, the service
account, the cron line, `--expect master_log_sync` and the cut-over are in [master-log-sync.md](master-log-sync.md)
(it needs `pip install "psycopg[binary]" cryptography`).

**Schema upgrades** (from launch on) follow [deployment-windows.md](deployment-windows.md) §6:
back up, stop the clients, apply the migration as `lab_admin` with
`psql -X -v ON_ERROR_STOP=1 -1 -h localhost -U lab_admin -d lab -f
design_docs/migrations/<script>.sql`, re-run `grants.sql`, check, and update
the clients and the MCP server everywhere.
