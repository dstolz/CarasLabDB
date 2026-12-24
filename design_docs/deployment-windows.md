# Deploying CarasLabDB on Windows 11

This is the lab's **production deployment guide**. The lab runs CarasLabDB on
a Windows 11 machine managed by the university through **Microsoft Endpoint
Configuration Manager (MECM)**, used as the lab's server. The Linux and
Synology guides ([deployment-linux.md](deployment-linux.md),
[deployment-synology.md](deployment-synology.md)) describe alternatives.

The guide covers, end to end:

1. **The PostgreSQL database**: PostgreSQL 17+ installed on the server,
   `design_docs/schema.sql` and `design_docs/grants.sql` applied by a
   dedicated, non-superuser owner role, one login per lab member, network
   access, TLS (§1).
2. **The clients** (CarasLabDB-client) and **the MATLAB app**
   (CarasLabDB-app) on each researcher's workstation: not part of this
   repository (§2).
3. **The live dashboard** (`web/live/server.py`), started at boot, behind a
   reverse proxy that provides HTTPS and login (§3), and the static demo
   dashboard (§3.5).
4. **Scheduled jobs**: backups, backup monitoring, file verification and the
   integrity report (§4), continuous WAL archiving with base backups (§4.5)
   and the status files the dashboard reads (§4.6).
5. **Runbooks**: restore (§5), point-in-time recovery (§5.1), upgrade (§6),
   onboarding and offboarding (§1.4), renaming a subject (§7).
6. **For IT**: what a MECM-managed machine means for all of the above (§9).

Commands are for **PowerShell**. Run an elevated (Administrator) PowerShell
only where noted.

**At launch**, and just after it, follow the checklist in
[LAUNCH.md](../LAUNCH.md).

> **What has been tested.** The SQL in this guide (roles, grants, onboarding,
> offboarding, the maintenance lock-out, the upgrade and the integrity
> report) and the Python tools (`tools\backup_lab.py`, `tools\restore_lab.py`,
> `tools\verify_artifacts.py`, `tools\pitr_lab.py`, `web\live\server.py`) were
> run on Linux against PostgreSQL 16. CI also runs the Python tools on Windows
> (the `windows` job: the NAS importer, the master log sync, the verifier, the
> integrity report, backup and restore, the drift check, the forms server and
> its page, and the recovery drill of `tools\pitr_lab.py`), but not
> `web\live\server.py` or the SQL assertions. Steps that only exist on Windows (the
> installer, services, Task Scheduler, Windows Firewall, file ACLs, IIS) and
> anything MECM does are marked *(not verified in this repository's
> testing)*. Check those on the machine, and where this guide says **confirm
> with IT**, do.

---

## 0. Prerequisites overview

| Component | Requires | Where it runs |
|-----------|----------|---------------|
| Database  | PostgreSQL 17 or newer | The lab server |
| Live dashboard | Python 3; `psql` on the PATH, or the `psycopg` package | The lab server, bound to 127.0.0.1 |
| Forms server | Python 3 with the `psycopg` package | The lab server, bound to 127.0.0.1 |
| Reverse proxy | IIS with URL Rewrite and Application Request Routing (ARR) | The lab server |
| Scheduled jobs | Python 3; the PostgreSQL client programs; `psycopg` for the verifier and the NAS search | The lab server (the verifier and the NAS search on any machine that mounts the NAS) |
| Clients and MATLAB app | See CarasLabDB-client and CarasLabDB-app | Each researcher workstation |
| Static demo dashboard | Any modern browser | Anywhere |

### 0.1 Who is who

PostgreSQL logins (roles) used throughout. Every name is a suggestion; keep
whatever you choose consistent.

| Login | Kind | Used by | Privileges |
|---|---|---|---|
| `postgres` | superuser, created by the installer | the backup jobs (§4.1, §4.5), the schema drift check (§4.7) and the restore runbooks only | everything |
| `lab_admin` | login, **not** a superuser, `CREATEROLE` | the lab's database administrator: owns the database and schema, applies migrations, creates and disables logins, renames subjects | owner of `lab` |
| `lab_rw` | group role, never a login | inherited by every lab member, by the verifier and by the NAS search | read, append, edit the descriptive tables ([`grants.sql`](grants.sql)) |
| `lab_ro` | group role, never a login | inherited by the dashboard and the MCP server | read only |
| `jdoe`, ... | one login per lab member, `IN ROLE lab_rw` | that person's clients and app | those of `lab_rw` |
| `lab_dashboard` | login, `IN ROLE lab_ro` | the live dashboard | those of `lab_ro` |
| `lab_mcp` | login, `IN ROLE lab_ro` | the MCP server ([mcp-server.md](mcp-server.md)) | those of `lab_ro` |
| `lab_forms` | login, `IN ROLE lab_ro` | the forms server's CSV rewrites (§3.6); members enter data under their own logins | those of `lab_ro` |
| `lab_verifier` | login, `IN ROLE lab_rw` | `tools\verify_artifacts.py` | those of `lab_rw` |
| `lab_scanner` | login, `IN ROLE lab_rw` | the scheduled NAS search, `tools\import_nas_files.py run`, and `apply` of a reviewed plan (§4.4, [nas-import.md](nas-import.md)) | those of `lab_rw`, plus `INSERT` on `lab.scan_run`, `lab.scan_run_result` and `lab.scan_file`, which `grants.sql` withholds from `lab_rw` |
| `lab_log_sync` | group role, never a login | marks the one login of the master log sync, for the transition only ([master-log-sync.md](master-log-sync.md)) | those of `lab_rw` |
| `lab_master_log` | login, `IN ROLE lab_log_sync`; needs a `lab.person` row with `db_login` | `tools\sync_master_log.py sync`, while the lab still keeps its master log in the Google Sheet (§4.9) | those of `lab_rw` |

Why a separate owner: the owner of the schema can drop the immutability
triggers, and a subject rename cascades into the append-only tables with the
owner's privileges, so the owner should be a role used only for
administration and not the `postgres` superuser.

Why one login per person: the database stamps the connected login on every
row a client writes (`event.recorded_login`, `artifact.created_login`,
`artifact_verification.verified_login`, `tag_assignment.applied_login`,
`variable_value.set_login`, `retraction.retracted_login`,
`event_input.recorded_login`, `subject.created_login`,
`session.created_login`) and on every edit
(`row_history.changed_by`), whatever the client sends. A shared login makes
all of that meaningless.

Windows accounts. The jobs and the dashboard run under a low-privileged
Windows account, not under an administrator's own account, so that they keep
running when nobody is signed in and the credentials they need live in one
place. This guide calls it `LAB\svc-caraslabdb`; whether that is a domain
account, a managed service account or a local account is **confirm with IT**
(§9).

---

## 1. Deploy the PostgreSQL database

### 1.1 Install PostgreSQL

*(Not verified in this repository's testing.)*

On a MECM-managed machine the installation is usually done by IT, from
Software Center or as a package they deploy (§9). Ask for one PostgreSQL
**major version, 17 or newer, pinned**: a new major
version needs the upgrade in §6.1 and must not arrive as an automatic update.
The schema is tested on 17 and 18 only, and this guide's paths show 17.

If you install it yourself, use the EDB Windows installer from
<https://www.postgresql.org/download/windows/>:

- Set and record a password for the `postgres` superuser. Keep it where the
  lab keeps admin credentials; after setup it is used only by the backup
  jobs and for restores.
- Keep the default port **5432** unless it is in use.
- Skip Stack Builder.

The installer registers PostgreSQL as an automatically started Windows
service (`postgresql-x64-17` for version 17). Confirm:

```powershell
Get-Service postgresql*
```

Put the client programs on the PATH (adjust `17`):

```powershell
$env:Path += ";C:\Program Files\PostgreSQL\17\bin"          # this session
[Environment]::SetEnvironmentVariable(
    "Path",
    [Environment]::GetEnvironmentVariable("Path","User") + ";C:\Program Files\PostgreSQL\17\bin",
    "User")                                                 # permanently, for you
```

The data directory is `C:\Program Files\PostgreSQL\17\data` by default; it
holds `postgresql.conf` and `pg_hba.conf`.

**Before anything is stored**, set in `postgresql.conf`

```
max_locks_per_transaction = 1024
```

and restart the service (elevated: `Restart-Service postgresql-x64-17`):
every transaction takes advisory locks for each file it writes, from a table all connections
share, so at the default of 64 a correction of about 1,200 files or a record of about 3,000
fails with `out of shared memory` and can make another member's small write fail meanwhile.

**Data checksums** *(the commands are not verified on Windows in this
repository's testing)*. With them the server notices a page of the database
that the disk gave back damaged; without them it reads the page as it is,
and the dump and the base backup copy it. PostgreSQL 18 turns them on when a
cluster is made, 17 does not. Look:

```powershell
psql -X -U postgres -h localhost -d postgres -c "SHOW data_checksums;"
```

If it says `off`, turn them on before anything is stored, with the service
stopped (elevated; it rewrites every page, which takes seconds on a new
cluster):

```powershell
Stop-Service postgresql-x64-17
& "C:\Program Files\PostgreSQL\17\bin\pg_checksums.exe" --enable -D "C:\Program Files\PostgreSQL\17\data"
Start-Service postgresql-x64-17
```

The dashboard's Backups page shows the setting, and the WAL archive check
(§4.5) notes it when it is off.

### 1.2 Create the owner role and the database

As `postgres`, once (you are prompted for its password):

```powershell
psql -U postgres -d postgres -c "CREATE ROLE lab_admin LOGIN CREATEROLE PASSWORD 'CHANGE_ME_ADMIN';"
psql -U postgres -d postgres -c "CREATE DATABASE lab OWNER lab_admin;"
psql -U postgres -d postgres -c "REVOKE ALL ON DATABASE lab FROM PUBLIC;"
psql -U postgres -d lab -c "REVOKE CREATE ON SCHEMA public FROM PUBLIC;"
```

A password typed on a command line stays in the PowerShell history. To set
it without that, start `psql -U postgres -d postgres` and type
`\password lab_admin` at its prompt.

- `CREATEROLE` lets `lab_admin` create `lab_rw` / `lab_ro` (in the next step)
  and the members' logins, and disable them, without the superuser. A
  `CREATEROLE` role may manage only the roles it
  created or was given `ADMIN OPTION` on, which is why `grants.sql` should be
  run by `lab_admin` and not by `postgres`.
- `REVOKE ALL ... FROM PUBLIC` means only roles granted `CONNECT` (by
  `grants.sql`: `lab_rw` and `lab_ro`, and so every login in them) can
  connect to `lab`. §6 relies on it to lock clients out during an upgrade.
- `REVOKE CREATE ON SCHEMA public FROM PUBLIC` stops a member from creating
  objects in schema `public`, where a function could be found before a
  built-in through a privileged caller's search path. A new cluster already
  withholds it (the command is then harmless); one upgraded from PostgreSQL
  14 may still grant it.

### 1.3 Apply the schema and the grants as the owner

From the repo root (`C:\src\CarasLabDB`), connecting as `lab_admin` over
TCP:

```powershell
psql -X -v ON_ERROR_STOP=1 -h localhost -U lab_admin -d lab -f design_docs/schema.sql
psql -X -v ON_ERROR_STOP=1 -h localhost -U lab_admin -d lab -f design_docs/grants.sql
```

`schema.sql` prints a series of `NOTICE: trigger ... does not exist,
skipping` lines; they are expected. With `ON_ERROR_STOP=1` any real error
stops it with a non-zero exit. It installs schema version 1:

```powershell
psql -X -h localhost -U lab_admin -d lab -c "SELECT max(version) FROM lab.schema_version;"   # 1
psql -X -h localhost -U lab_admin -d lab -c "\dt lab.*"
```

`grants.sql` creates the group roles `lab_rw` and `lab_ro` (without `LOGIN`)
if they do not exist and sets every privilege. In short: both read
everything; `lab_rw` inserts everywhere except the logs the database writes
itself; it may edit in place only `session`, the project tables, the tag
vocabulary, the variable definitions and the descriptive columns of
`subject` (not `subject_id`); it may not edit `lab.person` or set
`lab.person.db_login`, and may not add rows to `lab.event_type`. `UPDATE` and
`DELETE` on the event log, artifacts, provenance edges and every log table
are blocked by triggers whatever is granted. Re-run it after every migration.

### 1.4 Logins: lab members and services (onboarding, offboarding)

Connect as the administrator for all of this:

```powershell
psql -X -h localhost -U lab_admin -d lab
```

**Onboarding a lab member** is two steps: a login that inherits `lab_rw`,
and a `lab.person` row whose `db_login` names it.

```sql
CREATE ROLE jdoe LOGIN PASSWORD 'initial-password' IN ROLE lab_rw;

-- A new person:
INSERT INTO lab.person (full_name, email, role, db_login)
VALUES ('Jane Doe', 'jdoe@example.edu', 'student', 'jdoe');
-- or, for a person row that already exists:
UPDATE lab.person SET db_login = 'jdoe' WHERE lower(email) = 'jdoe@example.edu';
```

Ask the member to change the password at their first connection
(`\password` in psql, or ask the administrator to set one). The mapping
matters: `lab.fn_current_person()` returns the person whose `db_login` is
the connected login. The database uses it to fill `recorded_by`,
`created_by`, `verified_by`, `applied_by`, `retracted_by` and `set_by` when
the client names nobody, and the clients use it to resolve the current
person. Only the administrator can set `db_login`: whoever could set it
could sign entries as someone else.

**Service logins**, once:

```sql
CREATE ROLE lab_dashboard LOGIN PASSWORD 'CHANGE_ME_DASH' IN ROLE lab_ro;
CREATE ROLE lab_mcp       LOGIN PASSWORD 'CHANGE_ME_MCP'  IN ROLE lab_ro;
CREATE ROLE lab_forms     LOGIN PASSWORD 'CHANGE_ME_FORMS' IN ROLE lab_ro;
CREATE ROLE lab_verifier  LOGIN PASSWORD 'CHANGE_ME_VER'  IN ROLE lab_rw;
CREATE ROLE lab_scanner   LOGIN PASSWORD 'CHANGE_ME_SCAN' IN ROLE lab_rw;
GRANT INSERT ON lab.scan_run, lab.scan_run_result, lab.scan_file TO lab_scanner;
```

They need no `lab.person` row. A login mapped to nobody is still stamped on
every row it writes; `fn_current_person()` is then NULL. For `lab_scanner` a
row with `db_login = 'lab_scanner'` is optional: without it `recorded_by` is
NULL on what the NAS search registers, and `recorded_login` still says who
wrote it. The `GRANT` is needed because the scan logs decide what the search
does next, so `grants.sql` withholds them from `lab_rw`.

The login of the master log sync, `lab_master_log`, is made only while the
transition lasts, and unlike these it needs a person row
([master-log-sync.md](master-log-sync.md) §3.2). `lab_admin` then also tells the
database that the colony is entered in the Sheet (§4.9), before members sign in.

The list of directories the NAS search covers (`lab.scan_directory`) is
the owner's to edit. To let a lab member manage it, grant it to that
member's login by name, and take it back the same way
([nas-import.md](nas-import.md) §3.3):

```sql
GRANT INSERT, UPDATE ON lab.scan_directory TO jdoe;
REVOKE INSERT, UPDATE ON lab.scan_directory FROM jdoe;
```

**Offboarding** disables the login; it never drops it, because the name is
in the log of every row that person wrote:

```sql
ALTER ROLE jdoe NOLOGIN;
UPDATE lab.person SET is_active = false WHERE db_login = 'jdoe';
```

It takes effect at once for a new connection. The forms page ends the member's
session at their next request, whatever the session had left: that request is
not carried out, the page signs out and says why, and entries not yet sent stay
in that browser. A connection another program has open (MATLAB, Python, R,
`psql`) goes on until it is closed; close it as `postgres` with

```sql
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'jdoe';
```

`ALTER ROLE jdoe LOGIN` re-enables it. The privileges live on `lab_rw`, so
no grant changes are needed either way.

Seed the reference rows (`storage_root`, `species`, ...) before real use.
Members may add rows to the reference tables, but only the owner can edit
them afterwards (`lab_rw` has no `UPDATE` there).

### 1.5 Network access: `pg_hba.conf` and Windows Firewall

*(The `pg_hba.conf` and firewall steps are not verified in this repository's
testing.)*

In `postgresql.conf` set `listen_addresses = '*'` (the EDB installer usually
already has it) or the server's address. Keep
`password_encryption = scram-sha-256`, the default since PostgreSQL 14.

In `pg_hba.conf` the first matching line wins. Replace any broad `all all`
network lines with rules for the lab's subnets (`10.1.2.0/24` stands for the
lab subnet and the VPN pool: **confirm with IT**). `+name` means "any member
of the role":

```
# TYPE    DATABASE  USER           ADDRESS          METHOD
host      lab       lab_admin      127.0.0.1/32     scram-sha-256
host      lab       lab_dashboard  127.0.0.1/32     scram-sha-256
host      lab       +lab_ro        127.0.0.1/32     scram-sha-256
host      lab       +lab_rw        127.0.0.1/32     scram-sha-256
hostssl   lab       +lab_rw        10.1.2.0/24      scram-sha-256
hostssl   lab       +lab_ro        10.1.2.0/24      scram-sha-256
```

Keep the installer's `host all all 127.0.0.1/32 scram-sha-256` (and `::1`)
lines for local administration by `postgres`. `lab_admin` is accepted only
from the server itself. Until TLS is set up (§1.6), write `host` instead of
`hostssl` for the two subnet lines.

Restart the service (elevated):

```powershell
Restart-Service postgresql-x64-17
```

Open the port to the same subnets only, scoped with `-RemoteAddress`
(elevated):

```powershell
New-NetFirewallRule -DisplayName "PostgreSQL 5432 (CarasLabDB)" -Direction Inbound `
    -Protocol TCP -LocalPort 5432 -RemoteAddress 10.1.2.0/24 -Profile Domain -Action Allow
```

On a managed machine the firewall may be set by Group Policy or MECM, which
then overrides or removes a local rule; request the rule from IT instead
(§9). Never expose 5432 to the internet.

### 1.6 Encryption in transit (TLS)

*(Not verified in this repository's testing; whether MATLAB uses TLS must be
confirmed on site.)*

1. Get a server certificate for the server's DNS name from IT (campus CA) and
   put the certificate and its key in the data directory as `server.crt` and
   `server.key`. Restrict the key file to the service account and
   Administrators.
2. In `postgresql.conf`:

   ```
   ssl = on
   ssl_cert_file = 'server.crt'
   ssl_key_file  = 'server.key'
   ```

3. Use `hostssl` for the network lines in `pg_hba.conf` (§1.5) and restart
   the service. A client that does not negotiate TLS is then refused.

Check from a workstation with `psql "host=labdb.example.edu dbname=lab
user=jdoe sslmode=require"`: `\conninfo` should report an SSL connection.
For full verification of the server's identity a client uses
`sslmode=verify-full` with the campus CA certificate as its root
certificate.

MATLAB's native `postgresql()` interface does not obviously expose an SSL
option, so whether it negotiates TLS with a `hostssl`-only server must be
checked on site before anyone relies on it. With a client connected,
run as the administrator:

```sql
SELECT a.usename, a.client_addr, a.application_name, s.ssl, s.version
FROM pg_stat_activity a JOIN pg_stat_ssl s USING (pid)
WHERE a.datname = 'lab';
```

`ssl = t` on the MATLAB row confirms it. If MATLAB cannot connect at all
under `hostssl`, keep `host` for the workstation subnet and raise it with IT.

---

## 2. The clients and the MATLAB app (not deployed from this repository)

This repository is the server only. What the lab's computers run lives in
other repositories, and nothing here is installed on a workstation:

- **CarasLabDB-client** (<https://github.com/dstolz/CarasLabDB-client>): the
  MATLAB, Python and R clients. A program uses it as a git submodule, never
  this repository (its `INTEGRATING.md`).
- **CarasLabDB-app**: the MATLAB desktop app.

What the server must give them is in §1: a login of their own for each member
(§1.4), network access (§1.5) and, where required, TLS (§1.6). Each client
checks the schema version at connect time and refuses a database at another
version, so the database and the clients move together (§6). Their own
guides say how to install and run them, and what to do when the connection
fails (`schemaVersionMismatch`, `personNotFound`, ...).

---

## 3. The live dashboard

`web/live/server.py` serves the dashboard page and one JSON endpoint,
`/api/data`, which runs `web/live/lab_data.sql` in a read-only transaction. A
finished export is reused for 5 seconds, so a burst of page loads costs one
query, and after that while the database is unchanged (for up to an hour). Only the page and `/api/data` are served, and it has **no
authentication**: it must be bound to `127.0.0.1` (its default) and reached
only through the reverse proxy in §3.4.

It needs Python 3 and either `psql` on the PATH or `psycopg`; connection
settings come from the standard libpq variables (`PGHOST`, `PGPORT`,
`PGDATABASE`, `PGUSER`, a password file).

### 3.1 Try it by hand

```powershell
$env:PGHOST = "localhost"; $env:PGDATABASE = "lab"; $env:PGUSER = "lab_dashboard"
python web\live\server.py --host 127.0.0.1 --port 8778
# open http://127.0.0.1:8778/ on the server
```

### 3.2 Credentials for the service account

*(Not verified in this repository's testing.)*

libpq reads passwords from `%APPDATA%\postgresql\pgpass.conf` of the account
that runs the program; a scheduled task must not carry a password in its
command line. One line per login, `host:port:database:user:password`. For
`LAB\svc-caraslabdb`, which runs the dashboard and the jobs in §4:

```
localhost:5432:lab:lab_dashboard:CHANGE_ME_DASH
localhost:5432:lab:lab_forms:CHANGE_ME_FORMS
localhost:5432:lab:lab_verifier:CHANGE_ME_VER
localhost:5432:lab:lab_scanner:CHANGE_ME_SCAN
localhost:5432:lab:lab_master_log:CHANGE_ME_MLOG
localhost:5432:*:postgres:POSTGRES_PASSWORD
```

The `postgres` line is for the backup jobs (§4.1, §4.5) and the schema drift
check (§4.7) only. Create the file in
that account's profile (`C:\Users\svc-caraslabdb\AppData\Roaming\postgresql\pgpass.conf`;
the profile exists once the account has signed in or run a task) and
restrict it, because libpq on Windows does not check the file's
permissions (elevated):

```powershell
$f = "C:\Users\svc-caraslabdb\AppData\Roaming\postgresql\pgpass.conf"
icacls $f /inheritance:r /grant:r "LAB\svc-caraslabdb:(R)" "BUILTIN\Administrators:(F)"
```

If the task runs without the profile loaded, point libpq at the file
explicitly with the `PGPASSFILE` variable in the launcher below.

### 3.3 Start it at boot without a signed-in user

*(Not verified in this repository's testing.)*

Use a Task Scheduler task with an **At startup** trigger, run as the
low-privileged service account whether or not anyone is signed in. (A
Windows service needs a service wrapper such as WinSW or NSSM, which is
third-party software and on a managed machine needs IT's approval; Task
Scheduler is built in.)

A launcher, `C:\src\CarasLabDB\deploy\run-dashboard.cmd` (a file of your
own; it is not in the repository):

```bat
@echo off
set PGHOST=localhost
set PGPORT=5432
set PGDATABASE=lab
set PGUSER=lab_dashboard
rem set PGPASSFILE=C:\Users\svc-caraslabdb\AppData\Roaming\postgresql\pgpass.conf
"C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\web\live\server.py --host 127.0.0.1 --port 8778 --status-dir C:\ProgramData\CarasLabDB\status >> C:\ProgramData\CarasLabDB\dashboard.log 2>&1
```

`--status-dir` is the folder the scheduled jobs of §4 write their status
files to (one `<task>.json` each); the Overview's *System status* panel
reads it every 5 minutes and lists every expected task, its file there or
not, and *Needs attention* the ones that failed, are overdue or do not
report. The service account needs read access to it. Without the option
the panel says the folder is not configured. The expected tasks are all of
those of §4; a deployment that does not run one (the NAS search of §4.4 is
optional) names the ones it runs with `--expect TASK ...`, as for the status
check (§4.8). The panel also shows WAL
archiving (`pg_stat_archiver`, which `lab_dashboard` may read) and the NAS
search. The Overview links the forms page (§3.6) as `forms/`, relative to
the dashboard, which is where the proxy below serves it; give
`--forms-url URL` if it is elsewhere (`--forms-url ""` leaves the link out),
and `--link LABEL=URL` for another page. Its Help links go to the lab's wiki on
GitHub; `--help-url URL` (`https://` or a relative path) names a copy of the
pages, and `--help-url ""` leaves them out on a network without internet access.

Register it (elevated; the account needs the "Log on as a batch job" right,
§9):

```powershell
New-Item -ItemType Directory -Force C:\ProgramData\CarasLabDB | Out-Null
$action   = New-ScheduledTaskAction -Execute "C:\src\CarasLabDB\deploy\run-dashboard.cmd"
$trigger  = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
                -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
$cred     = Get-Credential "LAB\svc-caraslabdb"
Register-ScheduledTask -TaskName "CarasLabDB dashboard" -Action $action -Trigger $trigger `
    -Settings $settings -User $cred.UserName -Password $cred.GetNetworkCredential().Password `
    -RunLevel Limited
Start-ScheduledTask -TaskName "CarasLabDB dashboard"
```

`ExecutionTimeLimit` zero means no time limit (the default would stop the
server after 72 hours). The service account needs read access to the repo
and write access to `C:\ProgramData\CarasLabDB`. Reboot once and check that
`http://127.0.0.1:8778/` answers before anyone signs in.

### 3.4 HTTPS and login in front of it: IIS

*(Not verified in this repository's testing.)*

On a domain-joined machine the natural reverse proxy is IIS with **URL
Rewrite** and **Application Request Routing (ARR)**, using **Windows
Authentication** so that campus accounts are the login. URL Rewrite and ARR
are separate Microsoft downloads; on a managed machine IT installs them
(§9).

1. Install IIS with Windows Authentication (elevated):

   ```powershell
   Enable-WindowsOptionalFeature -Online -FeatureName IIS-WebServerRole, IIS-WindowsAuthentication
   ```

   Then install URL Rewrite and ARR.
2. In IIS Manager, server node, **Application Request Routing Cache →
   Server Proxy Settings**: tick **Enable proxy**.
3. On the site: an **HTTPS binding** with the certificate IT issues for the
   dashboard's DNS name; **Authentication**: Windows Authentication on,
   Anonymous off; **Authorization Rules**: allow only the lab's AD group.
4. A reverse-proxy rule in the site's `web.config`:

   ```xml
   <configuration>
     <system.webServer>
       <rewrite>
         <rules>
           <rule name="CarasLabDB dashboard" stopProcessing="true">
             <match url="(.*)" />
             <action type="Rewrite" url="http://127.0.0.1:8778/{R:1}" />
           </rule>
         </rules>
       </rewrite>
     </system.webServer>
   </configuration>
   ```

5. Open 443 in the firewall to the lab subnets only, as in §1.5, and keep
   8778 closed (the server listens on 127.0.0.1 anyway).

Browsers need outbound access to `cdn.jsdelivr.net` for the chart library;
without it the page shows a notice in place of the charts.

### 3.5 The static demo dashboard

`web/lab-dashboard.html` is a self-contained page with synthetic data and no
backend. Open it in a browser, or serve the folder:

```powershell
python -m http.server 8777 --directory web
# http://localhost:8777/lab-dashboard.html
```

### 3.6 The forms server

*(CI runs the server's end-to-end check and the page in a browser on Linux and
on Windows. IIS in front of it, and the service, are not verified in this
repository's testing.)*

`web/forms/server.py` is the browser page for entering one session of one
subject on a form, and for building the form templates
([forms.md](forms.md)). Unlike the dashboard it **writes**: each lab member
signs in on the page with their own database login, and the server connects
as that login, so every entry carries the member's login exactly as it would
from MATLAB. The server keeps the connection in memory for the browser
session and never writes the password anywhere; the database client library
(libpq) keeps it inside that open connection, in the server's memory, until
the session ends. It needs the `psycopg` package
(`python -m pip install "psycopg[binary]"`).

After every change it rewrites the subject's CSV file for the project under
its CSV root: one file per subject per project (`<project>/<subject>.csv`).
It does so in the background, after the member has been answered, so a slow
or unreachable share delays the files and never a save. The files are read
from the database as the launcher's `PGUSER` (`lab_forms`): if that login
cannot connect, entries are saved but no CSV file is written, and the log
and the page say so.
Choose the CSV root and give the service account **write** access to it
(it otherwise has read access only to the NAS share, §9):

- a folder on the NAS, given as a UNC path (`\\nas\data\forms`; a mapped
  drive letter belongs to a signed-in user's session and does not exist for
  the task), or
- a local folder (`D:\LabForms`) that people reach through a share.

A launcher, `C:\src\CarasLabDB\deploy\run-forms.cmd` (a file of your own):

```bat
@echo off
set PGHOST=localhost
set PGPORT=5432
set PGDATABASE=lab
rem The login the CSV files are read from the database with (lab_ro):
set PGUSER=lab_forms
"C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\web\forms\server.py --host 127.0.0.1 --port 8779 --csv-root \\nas\data\forms --csv-time-zone America/New_York --public-origin https://labserver.example.edu >> C:\ProgramData\CarasLabDB\forms.log 2>&1
```

`--public-origin` is the address people open the page at (scheme and host,
no path), which the server checks every change request against.
`--csv-time-zone` is the zone the CSV files give times in, with their UTC
offset; without it, the zone the database gives the login that writes the
file (its `ALTER DATABASE` or `ALTER ROLE` setting, else the server's
`timezone` in `postgresql.conf`); giving it keeps the files' zone from
depending on those settings. The page's Help links go to the lab's wiki on
GitHub; `--help-url URL` (`https://` or a relative path) names a copy, and
`--help-url ""` leaves them out. Register it as a task
exactly like the dashboard (§3.3), named "CarasLabDB forms", with the
launcher above.

Put it behind IIS on the same site as the dashboard, under `/forms/`. The
forms rule goes **before** the dashboard's catch-all rule:

```xml
<rule name="CarasLabDB forms" stopProcessing="true">
  <match url="^forms/(.*)" />
  <action type="Rewrite" url="http://127.0.0.1:8779/{R:1}" />
</rule>
<rule name="CarasLabDB forms, no slash" stopProcessing="true">
  <match url="^forms$" />
  <action type="Redirect" url="forms/" />
</rule>
```

People then open `https://<server>/forms/`. The page and its API use only
relative addresses, so the prefix is all it needs. Keep 8779 closed (the
server listens on 127.0.0.1 anyway).

- **Passwords cross the network only inside HTTPS.** IIS terminates TLS and
  passes the sign-in to 127.0.0.1; `pg_hba.conf` already accepts `+lab_rw`
  from 127.0.0.1 with `scram-sha-256` (§1.5). Never use `trust` there: the
  sign-in would then accept any password.
- **The session cookie** is `Secure`, `HttpOnly` and `SameSite=Strict`. A
  member is signed out after 30 minutes without a request (`--idle-minutes`)
  and 12 hours after sign-in (`--max-hours`), and at the next request once
  their login has been disabled (§1.4). What was not yet saved stays in
  the browser.
- **Browsers keep unsent entries** (when the server cannot be reached) in the
  page's storage until they are sent. Ask IT not to clear site data for this
  address when the browser closes (§9).
- **The page opens while the server is down** ([forms.md](forms.md) §7): the
  browser keeps a copy of it through a service worker (`forms-sw.js`), which
  browsers allow only over HTTPS (or on `localhost`), so through IIS as
  above, never over plain `http://<server>`. It is served from the page's
  folder (`/forms/forms-sw.js`) and needs nothing else of IIS: the same
  rewrite rule carries it, and the browser fetches it with the member's own
  Windows Authentication. While the server cannot be reached, a member can
  make entries for as long as their sign-in had left when the server last
  answered (`--idle-minutes`, `--max-hours`); raise `--idle-minutes` only if
  that is too short, knowing that it is also how long an unattended
  signed-in browser stays signed in.
- **A CSV file open in Excel is locked** on Windows. The entry is still saved
  in the database; the server rewrites the file once it is closed (it tries
  every minute, as `lab_forms`, and looks at every file when it starts). A file someone edited by hand is renamed
  `<subject>.edited-<UTC time>.csv` before the new one is written, never
  overwritten. The database is the record; the CSV files can always be
  rebuilt from it, also while the server runs (the two take the same lock,
  `_manifest.lock` in the CSV root, so the service account needs to create
  that file there):

  ```powershell
  $env:PGUSER = "lab_forms"
  python web\forms\server.py --csv-root \\nas\data\forms --csv-time-zone America/New_York --rebuild-csv --status-dir C:\ProgramData\CarasLabDB\status
  ```

  With `--status-dir` the rebuild leaves `forms_csv_rebuild.json` in that
  folder when it finishes, whatever the outcome (format
  `caraslabdb-task-status/1`: exit code, `ok`, a one-line summary, and
  `stale_after_hours`, 26 by default, `--status-stale-hours` to change it),
  for monitoring to alert on a failed or a missing run. The folder must
  exist and the service account must be able to write in it; a file that
  cannot be written is a warning in the log and does not change the exit
  code.

---

## 4. Scheduled jobs

*(The Task Scheduler registration is not verified in this repository's
testing; the commands each task runs were run on Linux, and in CI those of the
tools named at the top of this guide on Windows too.)*

All of them run as `LAB\svc-caraslabdb` with the password file of §3.2,
whether or not anyone is signed in. Nobody reads a scheduled task's console,
so each job either logs to a file or is redirected to one, and each exits
non-zero on failure. Task Scheduler does not tell anybody: §4.8 does.

| Task | Trigger | Runs |
|---|---|---|
| Backup | daily 02:30 | `tools\backup_lab.py` (§4.1) |
| Backup check | daily 08:00 | `tools\backup_lab.py --check 26` (§4.1) |
| Backup check, second copy | daily 08:10 | `tools\backup_lab.py --check 26 --second-copy` on the `--copy-to` share (§4.1) |
| Restore drill | weekly, Saturday 05:00 | `tools\restore_lab.py --drill` as `postgres` (§5): the newest set of the share restored into a database of its own, compared, dropped |
| Base backup | weekly, Sunday 04:15 | `tools\pitr_lab.py base-backup` as `postgres` (§4.5) |
| WAL archive check | every hour | `tools\pitr_lab.py check` as `postgres` (§4.5) |
| File verification | weekly | `tools\verify_artifacts.py` (§4.2) |
| Integrity report | daily | `tools\check_integrity.py` (§4.3) |
| NAS search | every 15 minutes, do not start a new instance | `tools\import_nas_files.py run` as `lab_scanner` (§4.4) |
| NAS search check | daily | `tools\import_nas_files.py check` (§4.4) |
| Forms CSV rebuild | daily 03:30 | `web\forms\server.py --rebuild-csv --status-dir C:\ProgramData\CarasLabDB\status` as `lab_forms` (§3.6): picks up corrections and withdrawals of form entries made from MATLAB, and leaves its status file |
| Schema drift check | daily 07:30 | `tools\check_schema_drift.py` as `postgres` (§4.7): `lab` still has the repository's schema and privileges |
| Master log sync | daily 06:45, during the transition only | `tools\sync_master_log.py sync` as `lab_master_log` (§4.9): brings the colony in line with the Google Sheet |
| Status check | daily 09:00 | `tools\task_status.py check` (§4.8): tells somebody which job failed or did not run |
| Status report | weekly, Monday 09:05 | `tools\task_status.py check --mail-always` (§4.8): a report although nothing is wrong, so that its absence says the check or the mail stopped |

One more belongs on **another computer**, under another account: the backup
pull (§4.1, *A copy the server cannot change*).

**Registering them.** Each job is a launcher of your own,
`C:\src\CarasLabDB\deploy\<name>.cmd`, holding the command of its section (in
a `.cmd` file a line goes on with `^`, and the leading `&` is left out),
ending in `exit /b %ERRORLEVEL%`. Register them all with this one function
(elevated): a job missed while the machine was off or rebooting for
maintenance runs afterwards, each has a time limit of its own, and a job that
failed is not restarted over and over (the settings of §3.3 are for the two
servers, which run for ever):

```powershell
$cred = Get-Credential "LAB\svc-caraslabdb"
function Register-LabJob($Name, $Launcher, $Trigger, $LimitHours) {
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
                    -ExecutionTimeLimit (New-TimeSpan -Hours $LimitHours)
    Register-ScheduledTask -TaskName "CarasLabDB $Name" -Trigger $Trigger -Settings $settings `
        -Action (New-ScheduledTaskAction -Execute "C:\src\CarasLabDB\deploy\$Launcher") `
        -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited
}
$daily = { param($at) New-ScheduledTaskTrigger -Daily -At $at }
$weekly = { param($at, $day = "Sunday") New-ScheduledTaskTrigger -Weekly -DaysOfWeek $day -At $at }
$every15 = New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration (New-TimeSpan -Days 3650)
$hourly = New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 3650)

Register-LabJob "backup"             run-backup.cmd         (& $daily 2:30am)  6
Register-LabJob "backup check"       check-backup.cmd       (& $daily 8:00am)  6
Register-LabJob "backup copy check"  check-backup-copy.cmd  (& $daily 8:10am)  6
Register-LabJob "restore drill"      restore-drill.cmd      (& $weekly 5:00am Saturday) 6
Register-LabJob "base backup"        base-backup.cmd        (& $weekly 4:15am) 12
Register-LabJob "WAL check"          check-wal.cmd          $hourly            1
Register-LabJob "file verification"  verify-files.cmd       (& $weekly 6:00pm) 36
Register-LabJob "integrity report"   check-integrity.cmd    (& $daily 6:45am)  4
Register-LabJob "NAS search"         run-nas-search.cmd     $every15           72
Register-LabJob "NAS search check"   check-nas-search.cmd   (& $daily 8:15am)  1
Register-LabJob "forms CSV rebuild"  rebuild-forms-csv.cmd  (& $daily 3:30am)  4
Register-LabJob "schema drift check" check-schema-drift.cmd (& $daily 7:30am)  2
Register-LabJob "status check"       check-status.cmd       (& $daily 9:00am)  1
Register-LabJob "status report"      report-status.cmd      (& $weekly 9:05am Monday) 1
```

A job the limit stops writes no status file and is reported as stale, so
raise the limit of one that comes close to it.

### 4.1 Backups

`tools\backup_lab.py` writes a set of three files to a backup directory: the
database (`pg_dump`, custom format), every role with its password hash and
memberships (`.globals.sql`) and a manifest: the schema version and, for
every table, its row count and a digest of its content, taken in the
snapshot the dump is taken in (so the two agree whatever is written
meanwhile); when that snapshot was taken; the code version and commit of the
checkout; and the SHA-256 of the dump and of the roles file. It reads the
dump back to its end (every data block, not only its table of contents)
before moving the set into place, copies it to `--copy-to` and verifies the
copy, and prunes only after all of that succeeded. It runs as the `postgres`
superuser, because only a superuser can read the role password hashes.
Standard library only.

- **Retention.** A set older than `--keep-days` (default 30) is pruned,
  except the first set of each of the last `--keep-monthly` months (default
  12; `0` for none): damage nobody notices for a month is still recoverable
  from a set taken before it. The sets are small, so a larger number costs
  little.
- **Fewer rows.** The append-only tables (events, files, the logs) only grow.
  When one of them has fewer rows than in the newest set before, the backup
  still writes and copies the set, but prunes nothing and **fails** (exit 1),
  naming each table, and it fails again the next night against the same
  earlier set: the older sets stay until somebody has looked. The one good
  reason is a restore to an earlier moment (§5, §5.1); after it, run the
  backup once by hand with `--accept-fewer-rows`.

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\backup_lab.py `
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost -d lab `
    --copy-to \\fileserver\labshare\caraslabdb-backups `
    --log-file C:\ProgramData\CarasLabDB\backup.log `
    --status-dir C:\ProgramData\CarasLabDB\status `
    D:\CarasLabDB\backups
```

- Both directories must exist before the first run (the script does not
  create them).
- `D:\CarasLabDB\backups` should be on a different disk from the PostgreSQL
  data directory if possible; the `--copy-to` directory must be **off the
  machine** (a file share the service account can write, or wherever IT
  keeps backups: **confirm with IT**).
- Restrict both directories to the service account and Administrators: the
  `.globals.sql` file holds the password hashes of every login.

The monitoring task succeeds only if the directory holds a readable dump of
`lab` newer than the given number of hours. It compares the dump and the
roles file with the SHA-256 in the manifest (one changed byte fails it) and
reads the dump to its end, as the backup does:

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\backup_lab.py `
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" --check 26 -d lab `
    --status-dir C:\ProgramData\CarasLabDB\status D:\CarasLabDB\backups
```

**The second copy is checked the same way, as a task of its own**: the copy
is compared with its source when it is written, and nothing else would notice
that it was damaged or removed afterwards.

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\backup_lab.py `
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" --check 26 --second-copy -d lab `
    --status-dir C:\ProgramData\CarasLabDB\status \\fileserver\labshare\caraslabdb-backups
```

It writes `backup_copy_check.json`. On a computer without the PostgreSQL
programs, `--digest-only` compares the SHA-256 alone.

**A copy the server cannot change.** *(Not verified in this repository's
testing beyond the tool itself, which CI runs.)* The service account writes
the backup directory, the share, the WAL archive and the base backups (§4.5),
so whoever holds that account, or a program that encrypts what it can reach,
can spoil every copy at once. Keep one that the server's accounts cannot
write. Either or both of:

- **Pull the sets from another computer**, as another account that may read
  the share and write a folder of its own, which no account of the server may
  write:

  ```powershell
  & "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\backup_lab.py `
      --pull-from \\fileserver\labshare\caraslabdb-backups -d lab `
      --status-dir \\labserver\caraslabdb-status `
      --log-file E:\caraslabdb-pulled\pull.log E:\caraslabdb-pulled
  ```

  It copies every complete set the folder does not have yet, compares each
  file with the SHA-256 in the set's manifest, and never replaces or removes
  a set because the source changed or lost it (a source set that is no longer
  the one pulled is reported, exit 1). It needs Python and a checkout of this
  repository, no PostgreSQL and no database login, keeps sets by its own
  `--keep-days` and `--keep-monthly`, and fails when its newest set is older
  than `--pull-max-age` hours (26). Schedule it daily after the backup
  (03:30). Its status file is `backup_pull.json`: writing it needs a status
  folder that account may write (its own, read by the status check of §4.8
  on that computer), and the dashboard lists the task when it is named with
  `--expect`.
- **Snapshots or versioning of the share**, kept by the file server where the
  server's accounts cannot delete them. Whether the share has them, how long
  they are kept and who may remove them: **confirm with IT** (§9). The WAL
  archive and the base backups have no pull of their own: this is what
  protects them.

**The server's own files.** No dump holds what it takes to rebuild the
server (§5.2). Give the backup task `--also-copy PATH` for each of them; a
file or a folder is copied into the set's `config_lab_<stamp>` folder, listed
with its SHA-256 in the manifest, copied to `--copy-to`, verified by
`--check` and pruned with the set:

```powershell
    --also-copy "C:\Program Files\PostgreSQL\17\data\postgresql.conf" `
    --also-copy "C:\Program Files\PostgreSQL\17\data\postgresql.auto.conf" `
    --also-copy "C:\Program Files\PostgreSQL\17\data\pg_hba.conf" `
    --also-copy "C:\Program Files\PostgreSQL\17\data\server.crt" `
    --also-copy "C:\Program Files\PostgreSQL\17\data\server.key" `
    --also-copy C:\src\CarasLabDB\deploy `
    --also-copy C:\ProgramData\CarasLabDB\expected-grants.txt `
    --also-copy C:\ProgramData\CarasLabDB\tasks `
    --also-copy C:\inetpub\wwwroot\web.config `
```

These are lines to add to the command above, before the backup directory.
Adjust the paths to the machine (the IIS site's `web.config`; the NAS
search's overrides file, `C:\ProgramData\CarasLabDB\nas-overrides.csv`, once
there is one). `tasks` holds the scheduled tasks' definitions, exported after
they are registered and again after any change (§4):

```powershell
New-Item -ItemType Directory -Force C:\ProgramData\CarasLabDB\tasks | Out-Null
Get-ScheduledTask -TaskName "CarasLabDB*" | ForEach-Object {
    Export-ScheduledTask -TaskName $_.TaskName |
        Set-Content "C:\ProgramData\CarasLabDB\tasks\$($_.TaskName).xml" }
```

- A path that does not exist, a folder with no file in it and a file that
  cannot be read **fail the whole backup**, so that a key file never goes
  missing unnoticed: list only what is there, and watch the first run.
- The service account needs Read on each file, and the data directory
  normally does not give it: `icacls <file> /grant "LAB\svc-caraslabdb:(R)"`
  (elevated; *not verified in this repository's testing*). A renewed
  certificate or key may need the grant again, which the backup then says.
- The files are copied as they are. The backup folders now hold the private
  key besides the password hashes, so their permissions (above) are what
  protects them.
- **The service account's password file (`pgpass.conf`) is left out on
  purpose**: it holds the `postgres` password and the service logins'
  passwords in clear, and a copy on the share would give the database to
  whoever can read the share. A rebuilt server does not need it: the logins
  come back from `.globals.sql` with their passwords, the administrator knows
  the `postgres` password (§5.2 step 5), and a service login whose password is
  recorded nowhere else is given a new one (`ALTER ROLE ... PASSWORD`, §1.4).
  Whether the TLS key should be in the set at all, or be issued again for a
  new server, is the same question: **confirm with IT**.

### 4.2 File verification

`tools\verify_artifacts.py` reads every active artifact's file under the
storage roots you name, recomputes its checksum and appends one row per
file checked to `lab.artifact_verification` (`ok`, `mismatch` or
`missing`). It needs a login inheriting `lab_rw` (`lab_verifier`), a mount of the NAS, and `psycopg`
(`pip install "psycopg[binary]"`). Each `--root` maps a `lab.storage_root`
name to where it is mounted on this machine:

```bat
set PGHOST=localhost
set PGDATABASE=lab
set PGUSER=lab_verifier
"C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\verify_artifacts.py --root nas-main=\\nas\data ^
    --older-than-days 28 --max-hours 24 ^
    --log-file C:\ProgramData\CarasLabDB\verify.log ^
    --status-dir C:\ProgramData\CarasLabDB\status
exit /b %ERRORLEVEL%
```

Reading every file can take days
([performance-estimates.md](performance-estimates.md) estimates 22 to 223
hours after five years), so a weekly run stops by itself after `--max-hours`,
well inside its task's 36-hour limit, which leaves room to finish the file in
hand; what is left is read first the next week (the oldest check comes
first), and `--older-than-days 28` leaves alone what was read in the last
four weeks. Stopping for time is not a failure; the status file says how many
files remain. If that number stays high, run the task more often.

The service account needs read access to the share; a mapped drive letter
such as `Z:\` belongs to a signed-in user's session, so use the UNC path. A
root whose directory is missing or empty is refused, so an unmounted share
does not record every file as missing. A file is recorded `missing` only
when its path is not found and the root still looks as it did at the start
(there, not empty, the same device): if the share drops during the run, the
root's remaining files are skipped (a `STOP` line). A file the account cannot
reach or read (permission denied, an I/O error) is listed as `SKIP` and
nothing is recorded for it. Only present files are checked: one
recorded as replaced, moved or deleted (`lab.artifact_disposition`) is not
where its row says, by design. `--older-than-days N` checks only files not
verified in the last N days, `--limit N` and `--max-hours H` cap one run, and
`--log-file` keeps the `SKIP`, `STOP`, `MISMATCH` and `MISSING` lines, the
only record of a file that could not be read. Exit code
1 means at least one file is missing or mismatched; 3 that none is, but a
file could not be checked (the `SKIP` and `STOP` lines say which and why: fix
the access and run it again); 2 a usage, connection or database error (rows
recorded before a database error stay recorded).

### 4.3 Integrity report

`tools\check_integrity.py` calls `lab.fn_check_integrity()`, which returns
one row per problem (20 checks; see
[database-design.md](database-design.md) §4.2), and prints every row as
`time|severity|check|subject|detail`, errors first, then a line with the
number of each severity. It only reads; any login in `lab_ro` can run it, so
use `lab_dashboard`. It needs `psycopg`, as the verifier does. The task's
launcher, `C:\src\CarasLabDB\deploy\check-integrity.cmd` (a file of your
own):

```bat
@echo off
set PGHOST=localhost
set PGDATABASE=lab
set PGUSER=lab_dashboard
"C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\check_integrity.py ^
    --log-file C:\ProgramData\CarasLabDB\integrity.log ^
    --status-dir C:\ProgramData\CarasLabDB\status >> C:\ProgramData\CarasLabDB\integrity.out 2>&1
exit /b %ERRORLEVEL%
```

It exits 0 when no row is an `error`, 1 when one is, and 2 on a usage,
connection or database error. Errors (a typed event with no detail row, a
failed file check) fail the task, and §4.8 tells somebody. Warnings (an
unverified file, a correction that dropped a tag) do not: they are counted
and named in the status file and the dashboard, and are worth a weekly look
in `integrity.log`.

### 4.4 Searching the NAS for new files

`tools\import_nas_files.py` looks at the NAS directories listed in
`lab.scan_directory` and registers the files it has not seen: a session, the
event that produced them and one artifact per file. What it does, what it
holds for a person and how to read its reports are in
[nas-import.md](nas-import.md). Two tasks:

- `run` wakes every 15 minutes and searches only the directories that are
  **due** (the database decides, by each directory's own interval and hours),
  so most wakes end in a second;
- `check` runs once a day and exits 1 when a search of a directory ended
  `failed` or `unreachable` in the last 26 hours (`--failed-within`;
  [nas-import.md](nas-import.md) §10.2), when a directory is overdue, when two
  listed directories overlap, when more than one directory that is not `off`
  names the same directory in `pair_with`, or when a due directory's storage
  root was not given with `--root`. A root that is not mounted here (missing
  or empty) ends it with 2.

`scan` and `apply` (what the unattended `run` holds for a person: a
correction, a changed file, a copy of part of a recording) are run by hand,
not scheduled, as `lab_scanner` or the owner; `scan` only reads and writes a
plan to a folder, and `apply` writes exactly that plan
([nas-import.md](nas-import.md) §10.3). Keep the plan folder where only the
people who review plans can write: the plan's digest catches an accident, not
a person who can write the plan.

Before the first run, once, as the owner:

1. Register the storage root (`INSERT INTO lab.storage_root ...`), and put a
   file `.caraslabdb-root.json` holding `{"name": "nas-rig3"}` in that folder
   of the NAS, so that one folder cannot be searched under two root names.
2. List the directories (`lab.scan_directory`) in `report` mode, which
   searches and reports and registers nothing, and switch one to `register`
   only after reading its report ([nas-import.md](nas-import.md) §3 and §4).
3. Create `lab_scanner` and its `pgpass.conf` line (§1.4, §3.2).

The tool needs `psycopg` (`pip install "psycopg[binary]"`) and read access to
the share for the service account. Each `--root` maps a `lab.storage_root`
name to where it is mounted on this machine. Use the UNC path: a mapped
drive letter belongs to a signed-in user's session. A root whose directory is
missing or empty is refused, so an unmounted share does not look like an
empty one.

A launcher, `C:\src\CarasLabDB\deploy\run-nas-search.cmd` (a file of your
own; it is not in the repository):

```bat
@echo off
set PGHOST=localhost
set PGPORT=5432
set PGDATABASE=lab
set PGUSER=lab_scanner
rem set PGPASSFILE=C:\Users\svc-caraslabdb\AppData\Roaming\postgresql\pgpass.conf
rem add --overrides C:\ProgramData\CarasLabDB\nas-overrides.csv when there is a reviewed one
"C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\import_nas_files.py run ^
    --root "nas-rig3=\\nas\data\RIG3_Backup_2025" ^
    --status-dir C:\ProgramData\CarasLabDB\status ^
    --report-dir C:\ProgramData\CarasLabDB\nas-reports ^
    --cache-file C:\ProgramData\CarasLabDB\nas-headers.json ^
    --log-file C:\ProgramData\CarasLabDB\nas-search.log >> C:\ProgramData\CarasLabDB\nas-search.out 2>&1
exit /b %ERRORLEVEL%
```

and `check-nas-search.cmd`, which only reads and so uses `lab_dashboard`:

```bat
@echo off
set PGHOST=localhost
set PGDATABASE=lab
set PGUSER=lab_dashboard
"C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\import_nas_files.py check ^
    --root "nas-rig3=\\nas\data\RIG3_Backup_2025" ^
    --status-dir C:\ProgramData\CarasLabDB\status ^
    --log-file C:\ProgramData\CarasLabDB\nas-check.log >> C:\ProgramData\CarasLabDB\nas-check.out 2>&1
exit /b %ERRORLEVEL%
```

Register both with the function at the start of §4. The search task must not
start a second instance while one is still running (`IgnoreNew`; the first
search of a large tree reads every file once and can take hours).

- The folder of `--log-file` must exist (`C:\ProgramData\CarasLabDB` does,
  from §3.3); `--report-dir` is created. A cache file that cannot be written
  is only a warning in the run's line. Reports are written only for a run in
  which something happened.
- If the task is stopped, nothing is half written: each group of files is
  registered in one transaction, and a run with no result row does not move
  the schedule.
- **Exit codes.** `run`: 0 when every directory searched ended `ok` or
  `partial`; 1 when one ended `failed` or `unreachable` (a folder that could
  not be listed, a share that is not mounted), or a report could not be
  written; 2 on a usage or connection error, including a login that may not
  write the scan logs. `check`: 0, or
  1 for a problem, or 2 on a usage or connection error. Files held for a
  person do not fail either task: read them in the dialog, the reports or
  `lab.scan_held` ([nas-import.md](nas-import.md) §9).
- **Status files.** With `--status-dir`, `run` leaves `nas_search.json` and
  `check` leaves `nas_search_check.json` (stale after 26 hours), which §4.8
  and the dashboard read. `nas_search.json` is the latest wake's: the next
  wake, 15 minutes later, replaces the file of a failed search. The daily
  `check` reads the failed searches from the database's log, names each
  directory that had one in the last 26 hours and whether it was searched
  successfully since, and exits 1, so §4.8 mails it. The first search of a
  large tree writes no file until it ends, so the task can show as missing or
  stale until then. A deployment that does not run the NAS search leaves both
  tasks out with `--expect` (§3.4, §4.8).
- `--now --directory ID` searches one directory at once, by hand, whether or
  not it is due; it does not move the schedule. `--dry-run` writes nothing.
  Neither writes a status file, so a run by hand never stands for the
  scheduled one.

### 4.5 Continuous archiving and base backups (point-in-time recovery)

*(The folder permissions and the tasks are not verified on Windows in this
repository's testing. `tools\pitr_lab.py` and the restore drill run in CI on
Linux and on Windows (`tests/check_pitr.py`, on clusters of its own, not an
installed service).)*

The daily dump (§4.1) holds the database as it was at 02:30. What is written
after it is only in the server's write-ahead log (WAL) until the next dump: a
disk lost at 17:00 takes that day's entries with it, and the forms page
deletes an entry from the browser once the server has confirmed it (§3.6), so
those entries are nowhere else. With continuous archiving the server hands
every completed WAL segment to `tools\pitr_lab.py archive-wal`, which copies
it into an archive folder; with `archive_timeout = 300` a segment is
completed, and archived, at least every 5 minutes while anything is written.
A weekly **base backup** (a copy of the whole cluster) and the archived WAL
after it can be replayed to any moment since that base backup (§5.1). Losing
the server's disk then costs at most the last 5 minutes.

**The two folders.** The archive folder (WAL segments) and the base-backup
folder must survive the loss of the server's disk: a share on another machine
(`\\fileserver\labshare\caraslabdb-wal` and `\\fileserver\labshare\caraslabdb-base`
below), or at least another physical disk of the server. Each holds a complete
copy of the database, the password hashes of every login included: restrict
them like the backup folders.

- The archive folder is written by **the account the PostgreSQL service runs
  as**, since the server runs `archive_command` itself. `Get-CimInstance
  Win32_Service -Filter "Name='postgresql-x64-17'" | Select-Object StartName`
  shows it; the EDB installer uses `NT AUTHORITY\NetworkService`, which
  reaches a share on another machine as the server's computer account
  (`LAB\<server>$`): **confirm with IT**. That account needs Modify on the
  folder, and read access to `C:\src\CarasLabDB` and to Python (an all-users
  install). `LAB\svc-caraslabdb` needs Modify too: the base-backup task
  removes old segments.
- The base-backup folder is written by `LAB\svc-caraslabdb` only.

For folders on a local disk (elevated; on a share IT grants the same, with
the computer account in place of `NetworkService`):

```powershell
New-Item -ItemType Directory -Force E:\CarasLabDB\wal-archive, E:\CarasLabDB\base-backups | Out-Null
icacls E:\CarasLabDB\wal-archive /inheritance:r /grant:r "NT AUTHORITY\NetworkService:(OI)(CI)M" `
    "LAB\svc-caraslabdb:(OI)(CI)M" "BUILTIN\Administrators:(OI)(CI)F"
icacls E:\CarasLabDB\base-backups /inheritance:r /grant:r "LAB\svc-caraslabdb:(OI)(CI)M" `
    "BUILTIN\Administrators:(OI)(CI)F"
```

**Once, as an administrator**, mark the archive folder as this server's:

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\pitr_lab.py init-archive `
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost `
    \\fileserver\labshare\caraslabdb-wal
```

It refuses a folder that is not empty, writes `.caraslabdb-wal-archive.json`
with the server's system identifier, and prints the lines for
`postgresql.conf`, quoted for this machine. The helper refuses a folder
without that file (which is what an unmounted share looks like) or with
another server's identifier, so a segment never lands on the wrong disk or in
another server's archive. Add the lines at the end of `postgresql.conf` in
the data directory:

```
archive_mode = on
archive_timeout = 300
archive_command = '"C:\\Program Files\\Python312\\python.exe" "C:\\src\\CarasLabDB\\tools\\pitr_lab.py" archive-wal "\\\\fileserver\\labshare\\caraslabdb-wal" "%p" "%f"'
```

- In `postgresql.conf` a string is in single quotes and **every backslash is
  written twice** (so the UNC path starts with four); the double quotes are
  for `cmd.exe`, which runs the command. PostgreSQL fills in `%p` (the
  segment's path, relative to the data directory) and `%f` (its name). A
  path that holds `%` or `"` cannot be used. `wal_level` stays at its
  default, `replica`.
- `archive_mode` takes effect at a restart of the service (elevated:
  `Restart-Service postgresql-x64-17`). Then force a segment and see it
  arrive in the folder:

  ```powershell
  psql -X -U postgres -h localhost -d postgres -c "SELECT pg_switch_wal();"
  psql -X -U postgres -h localhost -d postgres -c "SELECT last_archived_wal, last_archived_time, failed_count, last_failed_wal FROM pg_stat_archiver;"
  ```

  A failure is in the server log (`C:\Program Files\PostgreSQL\17\data\log`)
  as a `pitr_lab: ERROR: ...` line.
- A segment that cannot be archived stays in the data directory's `pg_wal`
  folder and the server tries again every minute: nothing is lost, but
  `pg_wal` grows until archiving works again (the check below alerts on it).
  A segment already in the archive with the same bytes counts as archived;
  one with other bytes is never overwritten (archiving stops and the check
  fails).
- Space: a forced switch writes a full 16 MB segment, so a day with
  something written in every 5-minute window archives up to 288 segments
  (4.5 GB); a quiet hour archives nothing. Segments are kept from the
  oldest kept base backup on.

**The base-backup task**, weekly, as `postgres` (the password file of §3.2).
`pg_basebackup` makes a replication connection, which the installer's
`pg_hba.conf` accepts from 127.0.0.1 (`host replication all 127.0.0.1/32
scram-sha-256`; keep that line):

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\pitr_lab.py base-backup `
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost `
    --archive-dir \\fileserver\labshare\caraslabdb-wal --keep 2 `
    --log-file C:\ProgramData\CarasLabDB\base-backup.log `
    --status-dir C:\ProgramData\CarasLabDB\status `
    \\fileserver\labshare\caraslabdb-base
```

It writes `base_<stamp>`: the cluster in `pg_basebackup`'s plain format with
its own WAL and a SHA-256 manifest, and `backup.json` (what was backed up,
when by the server's clock, from which WAL segment). Every file is read back
with `pg_verifybackup` before the folder is moved into place. It then waits
(up to `--archive-wait`, 300 seconds) until the archive holds the backup's
last WAL segment, and only then removes base backups beyond the newest
`--keep` and the archived segments older than the oldest kept one; if the
segment does not arrive it exits 1, keeping the new backup and removing
nothing. With weekly backups and `--keep 2` the archive reaches back one to
two weeks; the daily dumps reach back 30 days. Plain format and not tar,
because `pg_verifybackup` of PostgreSQL 17 checks only a plain backup,
and a restore uses the folder as it is.

**The check task**, every hour, also as `postgres` (it reads settings only a
superuser reads). Archiving that stopped is the one failure that takes away
the "last 5 minutes": a check once a day would leave it unnoticed for up to a
day.

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\pitr_lab.py check `
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost `
    --archive-dir \\fileserver\labshare\caraslabdb-wal `
    --verify-base-every 20 --status-stale-hours 3 `
    --log-file C:\ProgramData\CarasLabDB\wal-check.log `
    --status-dir C:\ProgramData\CarasLabDB\status `
    \\fileserver\labshare\caraslabdb-base
```

It exits 0 when all of this holds, and 1, listing every problem, when not:
`archive_mode` on, `archive_command` set, `archive_timeout` on and not longer
than `--max-wal-wait` (60 minutes); the folder is this server's archive; no
archiving failure since the last success; no WAL waiting longer than 60
minutes for the archive (an idle server archives nothing, which is fine: what
counts is that everything written is archived, or that something was
archived within the hour); the server's last archived file is in the folder;
no segment missing after the oldest base backup, and each one there, by its
header, the segment its name says, of this server, and whole; and the newest
base backup no older than `--max-base-age` (192 hours) and passing
`pg_verifybackup` again. That last step reads the whole base backup, so
`--verify-base-every 20` does it once a day (when the last reading that passed
is more than 20 hours old; the time is in the backup's folder,
`verified.json`), and a reading that failed is repeated at every check.
`--status-stale-hours 3` makes the dashboard call the task overdue after
three hours without a run, not 26. When data checksums are off (§1.1) the
check says so, as a note. Exit 2 is a usage error.

Register both with the function at the start of §4.

### 4.6 Status files for the dashboard

The backup, backup check, second-copy check, restore drill, file
verification, integrity report, NAS search, NAS search check, base-backup and
WAL check tasks above are given
`--status-dir C:\ProgramData\CarasLabDB\status`, and each writes one file
there when it finishes, whatever the outcome: `backup.json`,
`backup_check.json`, `backup_copy_check.json`, `restore_drill.json`,
`verify_artifacts.json`, `integrity_check.json`,
`nas_search.json`, `nas_search_check.json`, `base_backup.json` and
`wal_check.json`. Each is a small JSON object (format
`caraslabdb-task-status/1`: the task, the host, when it started and finished
in UTC, the exit code, `ok`, a one-line summary, and after how many hours
without a new file the task counts as stale, 26, or 192 for the weekly
verification and base backup; `--status-stale-hours H` changes that). The
live dashboard reads the folder; [`tools/task_status.py`](../tools/task_status.py)
describes the format.

- Create the folder once (`New-Item -ItemType Directory -Force
  C:\ProgramData\CarasLabDB\status`); the tools do not create it.
  `LAB\svc-caraslabdb` runs the tasks and the dashboard, so it needs Modify
  there. Other tasks of the system write their own files to the same folder
  (`forms_csv_rebuild.json`, `schema_drift.json`, and during the transition
  `master_log_sync.json`, §4.9).
- **The backup tasks also leave `<task>.detail.json`** (format
  `caraslabdb-task-detail/1`): the set and its size, rows and SHA-256, the
  sets kept, the base backups, what the restore drill compared. The
  dashboard's **Backups** page (`#page=backups`, key `b`, and the one line
  under *Needs attention* on the Overview) shows them as written, beside each
  task's state. A run that fails before it has anything to tell leaves the
  earlier file, and the page says which run the details are of.
- **The folder holds no secrets**: the summaries and details name files,
  folders, sizes, counts and errors, never a password. Only the service
  account and Administrators need to write it.
- A file is replaced in one step (written beside it, then renamed), so the
  dashboard never reads half of one. A status file that cannot be written is
  a warning in the task's output and never changes its exit code; the file
  then grows old, which §4.8 reports.

### 4.7 Schema drift check

`tools\check_schema_drift.py` checks that `lab` still has the schema and the
privileges that `design_docs\schema.sql` and `grants.sql` of the checkout
(`C:\src\CarasLabDB`) give: that nobody changed a table, a function or a
grant by hand, and that no upgrade was left half done. It creates a scratch
database (`lab_drift_<UTC time>`; a database that already has the name is
neither used nor dropped), sets it up as §1.2 and §1.3 set up `lab`, with
the two scripts applied as the owner of `lab`'s schema (`lab_admin`),
compares `pg_dump --schema-only` of the two, privileges included, and the
privileges on the two databases, and drops the scratch database. It writes
nothing to `lab`. Standard library only, with the PostgreSQL programs.

It runs as `postgres`, like the backup: it creates a database, applies the
scripts there as `lab_admin` (`SET ROLE`). `lab_admin` given `CREATEDB` can run it instead, but then
its password has to be in the service account's password file.

**Grants by name.** §1.4 and §7 grant some privileges to logins by name,
which `grants.sql` cannot know. The check lists every grant to a role other
than `lab_rw`, `lab_ro`, `PUBLIC` and the owner as *deployment-specific*, and
each must be in the file given with `--expected-grants`, one per line as the
check prints it: one that is not, and a line of the file that is not
granted, fail the check like any other difference. With the logins of §1.4,
`C:\ProgramData\CarasLabDB\expected-grants.txt` is:

```
# Grants by name (deployment-windows.md §1.4, §7). Change this file when you grant or revoke one.
GRANT INSERT ON TABLE lab.scan_file TO lab_scanner;
GRANT INSERT ON TABLE lab.scan_run TO lab_scanner;
GRANT INSERT ON TABLE lab.scan_run_result TO lab_scanner;
```

with a line more for a member who manages the directory list
(`GRANT INSERT,UPDATE ON TABLE lab.scan_directory TO jdoe;`) or renames
subjects (`GRANT ALL ON FUNCTION lab.fn_rename_subject(p_old text, p_new text) TO jdoe;`).
The first run prints every such grant: check each, then put it in the file.

A launcher, `C:\src\CarasLabDB\deploy\check-schema-drift.cmd` (a file of your
own; `C:\ProgramData\CarasLabDB\status` must exist, `--report-dir` is
created):

```bat
@echo off
set PGHOST=localhost
set PGPORT=5432
set PGUSER=postgres
"C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\check_schema_drift.py ^
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" -d lab ^
    --expected-grants C:\ProgramData\CarasLabDB\expected-grants.txt ^
    --report-dir C:\ProgramData\CarasLabDB\drift-reports ^
    --status-dir C:\ProgramData\CarasLabDB\status ^
    --log-file C:\ProgramData\CarasLabDB\schema-drift.log >> C:\ProgramData\CarasLabDB\schema-drift.out 2>&1
exit /b %ERRORLEVEL%
```

Register it with the function at the start of §4.

- **Exit codes.** 0 the same; 1 a difference: the output names each one and
  the report in `--report-dir` (the list and a unified diff of the two
  dumps); 2 a usage or connection error, a scratch name already taken, or a
  scratch database that could not be dropped (the message names it: drop it
  by hand).
- **After an upgrade** (§6) `lab` is compared with the checkout: update the
  checkout in the same window (step 6), or the next run reports the new
  version as a difference.
- **Any other difference** means `lab` was changed outside a migration. Read
  the report, put `lab` (or the repository) right, and run the check by hand.
- `--status-dir` writes `schema_drift.json` (format
  `caraslabdb-task-status/1`) when each run ends, for monitoring.

### 4.8 Somebody is told when a job fails

`tools\task_status.py check` reads the status folder (§4.6) and prints one
line per task: ok, failed (with its exit code and summary), stale (no new
file for its `stale_after_hours`), missing or unreadable. It exits 0 when
every expected task is ok and 1 when one is not, and with `--mail-to` sends
the report then, and only then, by plain SMTP without a sign-in (`--starttls`
encrypts it; which server the university lets this use: **confirm with IT**).
Standard library only:

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\task_status.py check `
    --status-dir \\labserver\caraslabdb-status `
    --mail-to lab-admin@example.edu --smtp smtp.example.edu:25
```

A check that writes only when something is wrong cannot say that it has
stopped itself, or that its mail no longer arrives. Once a week, run the same
command with `--mail-always`: it sends the report although every task is ok,
and a Monday without that mail is the sign.

Run it daily on a **second machine** that reads the status folder over a
read-only share (`\\labserver\caraslabdb-status`; a server that is off or
stopped cannot report itself), and on the server too (with the local folder)
if there is no other. It expects every task that writes a file (`--expect
TASK ...` names fewer, say while a job is not set up yet). A deployment
without the NAS search, for instance:

```powershell
    --expect backup backup_check backup_copy_check restore_drill verify_artifacts `
        base_backup wal_check forms_csv_rebuild schema_drift integrity_check
```

What it covers of the integrity report and the NAS search: a report with an
error, one that did not run, a `check` that found a problem (a search that
failed in the last day or an overdue directory among them) and either NAS
task that stopped running. What it does not: the dashboard and forms servers
write no status file; and the warnings of the integrity report and the files
the NAS search holds for a person fail no task. Watch the two servers with the proxy's health monitoring,
or open `https://<server>/` and `/forms/` as part of a weekly look; read the
warnings in `integrity.log`, the held files and `nas-search.log` then too.

### 4.9 The master log sync (during the transition)

While lab members still keep the colony in the Google Sheet,
`tools\sync_master_log.py sync` copies it into the database once a day, one
way. [master-log-sync.md](master-log-sync.md) is its guide: what the Sheet must
look like, the service account at Google (§3.1), the login (§3.2), the launcher
and the folders with their permissions (§3.4), how to read a report (§4), and
the cut-over (§8), after which the task is removed. It needs, besides `psycopg`,
`pip install cryptography`, and HTTPS to `oauth2.googleapis.com` and
`sheets.googleapis.com`.

- **It writes only while the database says that the Sheet has the colony.** As
  `lab_admin`, before the first sync and before members enter anything:
  `UPDATE lab.colony_entry SET entered_in = 'master_log';`. Members' colony
  entries are refused from then on, with the reason (§1 there). `database`, the
  value of a fresh install, is set again as the last step of the cut-over.
- It writes `master_log_sync.json` to the status folder. The status check and
  the dashboard do not expect that task by default: add it to both `--expect`
  lists (§3.4, §4.8) with the other tasks you run, and take it out at the
  cut-over.
- **Exit codes**: 0 nothing needs a person; 1 something was refused, held or
  reported, or the Sheet is not as it must be or `lab.colony_entry` says
  `database` and nothing was written; 2 it could not run.
- The snapshot and report folders hold people's names and the log's notes. They
  stay on this machine, readable by the service account and the administrators,
  as does the key file.
- **Disk use.** About one snapshot a day of 3.5 MB; those not read for 90 days
  are removed after a run (`--keep-snapshots DAYS`, 0 keeps all), so about
  300 MB. Reports are not removed. [master-log-sync.md](master-log-sync.md)
  §3.5.
- The first run by hand: `check`, whose message says what is wrong with the
  access and what to do (§3.6 there).

---

## 5. Restore runbook

`tools\restore_lab.py` restores a backup set into a **new** database and
never overwrites one. It creates the roles from the set's `.globals.sql` that
do not exist on this server (existing roles are left exactly as they are,
so a drill on the live server cannot re-enable a disabled login), creates
the database with its original owner and privileges, restores the dump in
one transaction, and prints a report: schema version, every table's row
count and content digest compared with the manifest, owners, grants and
`fn_check_integrity()`. Exit code 0 means that the restored database is the
manifest's, table by table, in count and in content (the digest is of every
row as text: the same number of rows with one value changed is a difference);
3 means restored but different, which needs investigating (the manifest was
taken in the dump's own snapshot). A set made before the manifest had digests
is compared by its counts, and the report says so. Restored into a newer
PostgreSQL major version, a digest that differs while its count is the same
may come from a type written differently there: look at that first. Run it as
`postgres`.

**The password.** The tool calls `psql` with `-w` and never prompts, and only
the service account has a password file. Either give the administrator's own
account one, `%APPDATA%\postgresql\pgpass.conf` with the line
`localhost:5432:*:postgres:POSTGRES_PASSWORD`, or set it for the one window
and remove it afterwards:

```powershell
$env:PGPASSWORD = (Get-Credential postgres).GetNetworkCredential().Password
# ... the restore commands ...
Remove-Item Env:PGPASSWORD
```

**The scheduled drill**, weekly, as `postgres`: the newest set of the folder
is restored into a new database `lab_drill_<UTC time>`, compared as above,
and the database is dropped again, whatever the comparison said. It first
compares the set's files with the SHA-256 in its manifest. Pointed at the
share, it is also a full read of the copy that matters when the server is
gone:

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\restore_lab.py `
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost `
    --drill \\fileserver\labshare\caraslabdb-backups -d lab --no-roles `
    --status-dir C:\ProgramData\CarasLabDB\status >> C:\ProgramData\CarasLabDB\restore-drill.log 2>&1
```

- `--no-roles`: every role the dump names is on this server already, and a
  drill must not bring back one that was removed on purpose. A drill on
  another machine leaves it out, to create them.
- It exits 0 only when the restored database is the manifest's, and writes
  `restore_drill.json` (stale after 192 hours). The dashboard's Backups page
  shows what it compared.
- The database is as large as `lab` for the minutes the drill takes, and its
  rows pass through the WAL archive once (§4.5): on a small database neither
  matters. `--keep-drill` leaves the database for a look.

A scheduled drill shows that a set can be restored; it does not show that a
person can do it. **A restore drill by hand** (after setup, then every few
months), on the server or a spare machine with the same PostgreSQL major
version or newer:

```powershell
& "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\restore_lab.py `
    --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost `
    D:\CarasLabDB\backups\lab_20261113_023000.dump lab_restored
psql -U postgres -d postgres -c "DROP DATABASE lab_restored;"
```

**Recovering the live database:**

1. Stop the clients: disable the dashboard task
   (`Stop-ScheduledTask "CarasLabDB dashboard"`), tell the lab to close
   MATLAB, and lock them out (§6, step 2).
2. Restore the newest good set into `lab_restored` as above and read the
   report.
3. Swap the names (as `postgres`; nobody may be connected to either
   database):

   ```sql
   ALTER DATABASE lab RENAME TO lab_broken;
   ALTER DATABASE lab_restored RENAME TO lab;
   ```

4. Re-run `grants.sql` as `lab_admin` (it re-grants `CONNECT`), restart the
   dashboard task, and tell the lab. Entries made after the backup was taken
   (the manifest's `snapshot_at` line says when) are not in it and must be
   re-entered.
5. Run the backup once by hand with `--accept-fewer-rows` (§4.1): the
   database now has fewer rows than the newest set, and the nightly backup
   would fail until somebody says that this is meant.
6. Keep `lab_broken` until you are sure; then drop it.

On a new server, follow §5.2.

### 5.1 Point-in-time recovery

*(Run in this repository's testing on Linux and Windows, by
`tests/check_pitr.py`, on throw-away clusters; the commands below, with their
folders and accounts, are not verified as typed.)*

A point-in-time recovery builds a **new cluster** from a base backup and the
WAL archive (§4.5), stopped at a moment you choose, on another port; nothing
of the running server is touched. A cluster holds every database and role, so
the `lab` database is then taken out of it with `backup_lab.py` and put into
production with `restore_lab.py`, as in §5. Use it

- after the server's disk is lost: recover **to the end of the archive**
  (everything up to the last archived segment, at most `archive_timeout`
  before the loss);
- after a mistake whose time is known (a wrong import, say): recover **to a
  moment just before it**.

1. Build the new data directory, as an administrator. The folder must not
   exist, or be empty; nothing is ever written into one that holds anything:

   ```powershell
   & "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\pitr_lab.py prepare-restore `
       --pg-bin "C:\Program Files\PostgreSQL\17\bin" `
       --archive-dir \\fileserver\labshare\caraslabdb-wal `
       --target-time 2026-11-29T14:05:00-05:00 --new-port 5433 `
       \\fileserver\labshare\caraslabdb-base D:\CarasLabDB\pitr\lab_1405
   ```

   The time needs its UTC offset (`-05:00`, `+01:00` or `Z`); one without is
   refused, never guessed. `--end-of-archive` in place of `--target-time`
   recovers everything archived (it refuses an archive with a segment
   missing after the base backup, where replay would stop without an error).
   It takes the newest base backup that ended before the target
   (`--backup base_<stamp>` names one), copies it, checks the copy with
   `pg_verifybackup`, and adds `recovery.signal` and, at the end of
   `postgresql.auto.conf`, the recovery settings, port 5433, `localhost`
   only and `archive_mode = off` (the copy never writes into the archive).
   At the target it pauses (`--target-action pause`, the default).
2. Start it. `pg_ctl` runs the server without the Administrators group, so
   the account that starts it needs access by name: `prepare-restore` grants
   the account that runs it full control of the new data directory (run both
   as the same account), and that account needs read access to the archive
   folder, which the permissions of §4.5 give only through Administrators
   (on a share, IT grants the same):

   ```powershell
   icacls E:\CarasLabDB\wal-archive /grant "$(whoami):(OI)(CI)RX"
   ```


   ```powershell
   & "C:\Program Files\PostgreSQL\17\bin\pg_ctl.exe" -D D:\CarasLabDB\pitr\lab_1405 `
       -l D:\CarasLabDB\pitr\lab_1405\restore.log start
   ```

   It replays the WAL to the target and pauses; its log says `recovery
   stopping before commit of transaction ...` and `pausing at the end of
   recovery`. A target later than anything archived ends with `recovery
   ended before configured recovery target was reached`, and the server
   stops: choose an earlier time, or `--end-of-archive`.
3. Look before keeping it (`psql` needs a password-file line for port 5433,
   `localhost:5433:*:postgres:...`, beside the one of §3.2):

   ```powershell
   psql -X -h localhost -p 5433 -U postgres -d lab -c "SELECT pg_is_in_recovery(), pg_get_wal_replay_pause_state(), pg_last_xact_replay_timestamp();"
   psql -X -h localhost -p 5433 -U postgres -d lab -c "SELECT * FROM lab.fn_check_integrity();"
   ```

   The first gives `t`, `paused` and the time of the last commit replayed
   (at or before the target). Check the rows you expect. To recover further
   instead, stop it, set a later `recovery_target_time` at the end of its
   `postgresql.auto.conf` and start it again (replay only goes forward; for
   an earlier moment, build a new folder).
4. Open it: `SELECT pg_wal_replay_resume();` as `postgres` on port 5433. It
   leaves recovery and accepts writes, on a new timeline, still not
   archiving.
5. Take the database out, then follow §5 from step 1 (stop the clients),
   with this set in step 2:

   ```powershell
   & "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\backup_lab.py `
       --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost --port 5433 `
       -d lab D:\CarasLabDB\pitr\out
   & "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\restore_lab.py `
       --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost --port 5432 `
       D:\CarasLabDB\pitr\out\lab_<stamp>.dump lab_restored
   ```

   (`D:\CarasLabDB\pitr\out` must exist.) Entries made after the target are
   not in it and must be entered again.
6. Once the restored database is in service, stop the recovered cluster
   (`pg_ctl.exe -D D:\CarasLabDB\pitr\lab_1405 stop`) and delete its folder.

After a lost disk, on the repaired or new server, install PostgreSQL first
(§1.1, **the same major version**: a base backup and its WAL are read by no
other) and recover as above (§5.2 has the whole list). The installer's new cluster has another system
identifier: give it a new, empty archive folder (`init-archive` refuses the
old one, which stays as it is until you are done) and take a base backup at
once.

**A restore drill** (after setup, then every few months): steps 1 to 4 to a
moment of yesterday, a look at an entry you know, then step 6.
`tests/check_pitr.py` runs the same drill end to end on throw-away clusters.

### 5.2 The server is gone

*(Not verified in this repository's testing on Windows.)*

From a bare Windows machine to a working server, in this order. It needs the
newest backup set with its `config_lab_<stamp>` folder (§4.1, the `--copy-to`
share) and, for what was written after it, the base backups and the WAL
archive (§4.5).

1. [ ] Have IT set up the machine as in §9: domain, service account, firewall,
       certificate (for the new name, if it has one).
2. [ ] Install Python 3 with `psycopg`, and PostgreSQL (§1.1): **the same
       major version** for a point-in-time recovery; a restore of the dump
       alone also takes a newer one.
3. [ ] Check out this repository to `C:\src\CarasLabDB` at the commit the lost
       server ran: the set's manifest names it (`code_commit|...`, with
       `code_version|...`). The schema drift check compares against it.
4. [ ] Put back the copied files from the newest `config_lab_<stamp>` (the
       manifest's `copied_from|<n>|<path>` lines say where folder `<n>` came
       from): `postgresql.conf`, `postgresql.auto.conf` and `pg_hba.conf`,
       then the certificate and key, into the new data directory; `deploy\`,
       `expected-grants.txt`, the overrides file and `web.config`. Read them
       before use: paths, subnets and names of the old machine may not hold.
       Restart the PostgreSQL service. The service account's `pgpass.conf` is
       not in the set (§4.1): write it again (§3.2), with a new password for a
       service login whose password is recorded nowhere.
5. [ ] Set the `postgres` password in your password file (§5, *The
       password*).
6. [ ] Bring the data back. **Do not** rename anything: there is no `lab` on a
       new server, so §5 step 3 does not apply and the restore makes `lab`
       itself. With the WAL archive, recover to its end (§5.1 steps 1 to 4),
       take the set with `backup_lab.py` and restore that with target `lab`.
       Without it, restore the newest set from the share:

       ```powershell
       & "C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\restore_lab.py `
           --pg-bin "C:\Program Files\PostgreSQL\17\bin" -U postgres --host localhost `
           \\fileserver\labshare\caraslabdb-backups\lab_<stamp>.dump lab
       ```

       Keep the role step (no `--no-roles`): the `.globals.sql` brings back
       every login with its password. It must end with `restore_lab: OK`.
7. [ ] If the sets on the share cannot be trusted (the server was taken over,
       not only lost), restore from the copy the server could not change
       (§4.1): the pulled folder, or a snapshot of the share.
8. [ ] Redo what a new machine does not have: network access and firewall
       (§1.5), TLS (§1.6), continuous archiving with a **new, empty** archive
       folder and a base backup at once (§4.5), the dashboard and forms tasks
       (§3.3, §3.6), IIS (§3.4, §3.6) and the scheduled jobs (§4; the exported
       XML in `tasks\` shows what each was).
9. [ ] Go through §8, run the backup (with `--accept-fewer-rows` when the
       recovered moment is earlier than the newest set), its checks and §4.8
       once by hand, and tell the lab what was entered after the recovered
       moment.

**Drill it before launch**: run steps 2 to 6 on a spare machine or virtual
machine from the copies on the share alone, as if the server did not exist.

---

## 6. Upgrade runbook (schema migrations)

This runbook applies from launch on; until then the schema stays at version
1 and there are no migrations. A new schema version arrives as a numbered
script in `design_docs/migrations/` (from `002`)
together with matching versions of the MCP server and the forms server (the
clients, in CarasLabDB-client, follow in a pull request of their own). A client
refuses to connect to a database at a schema version it was not written for,
so the database and every client move together.

1. **Back up** (§4.1, by hand) and note the set's name.
2. **Stop the clients.** Announce a window; stop the dashboard task; then, as
   `lab_admin`, lock out everyone but the administrator, and as `postgres`
   end the sessions still open:

   ```sql
   REVOKE CONNECT ON DATABASE lab FROM lab_rw, lab_ro;      -- as lab_admin
   SELECT pg_terminate_backend(pid) FROM pg_stat_activity   -- as postgres
   WHERE datname = 'lab' AND pid <> pg_backend_pid();
   ```

3. **Apply the migration as the owner**, in one transaction (`-1`),
   stopping on the first error. A script refuses to run against any version
   but the one it upgrades; apply each newer script in order:

   ```powershell
   psql -X -v ON_ERROR_STOP=1 -1 -h localhost -U lab_admin -d lab `
       -f design_docs/migrations/<NNN>_<name>.sql
   ```

   Read the script's header first: it says what changes and what to do
   afterwards (for instance, setting `lab.person.db_login` for every member,
   §1.4).
4. **Re-run `grants.sql`** as `lab_admin` (§1.3). This also gives `CONNECT`
   back to `lab_rw` and `lab_ro`.
5. **Check.** `SELECT max(version) FROM lab.schema_version;` and
   `SELECT * FROM lab.fn_check_integrity();` on the upgraded database. For
   the privileges, run `tests\roles_test.sql` as `postgres` against a
   scratch database freshly built from the new `schema.sql` and
   `grants.sql` (it creates and acts as test logins and expects an empty
   database, so it is not run against `lab` or a copy of it; it rolls itself
   back):

   ```powershell
   createdb -U postgres lab_rolecheck
   psql -X -q -v ON_ERROR_STOP=1 -U postgres -d lab_rolecheck -f design_docs/schema.sql
   psql -X -q -v ON_ERROR_STOP=1 -U postgres -d lab_rolecheck -f design_docs/grants.sql
   psql -X -v ON_ERROR_STOP=1 -U postgres -d lab_rolecheck -f tests/roles_test.sql
   dropdb -U postgres lab_rolecheck
   ```

   It ends with `roles_test.sql: all assertions passed`.
6. **Update the clients everywhere**: the repo on the server (dashboard),
   the clients on every workstation, and the MCP server wherever it is
   installed. Restart the dashboard task and tell the lab.

If step 3 fails, nothing was changed (one transaction); re-run `grants.sql`
to let clients back in, and investigate. If a problem shows after step 4,
restore the backup from step 1 (§5).

### 6.1 PostgreSQL major-version upgrades

*(Not verified in this repository's testing.)*

A new PostgreSQL major version (16 to 17, say) cannot read the old data
directory. The simplest path here is dump and restore: install the new
version alongside the old one on another port (the EDB installer offers
5433), restore the latest backup set into it with `tools\restore_lab.py
--port 5433 ... lab` (the `.globals.sql` brings the roles), check the
report, stop the old service and set it to Manual, move the new one to port
5432, and update the `--pg-bin` paths in the scheduled tasks. `pg_upgrade` is
faster for large clusters but more involved. On a managed machine the new
version is installed by IT (§9).

---

## 7. Renaming a subject (who may run `lab.fn_rename_subject`)

`subject_id` is the natural key every append-only table refers to, so
renaming an animal is identity maintenance, not an edit: `lab_rw` may not
change it, and `trg_subject_id_guard` refuses the change from any role that
may not execute `lab.fn_rename_subject`. The function is revoked from
`PUBLIC`; the owner (`lab_admin`) can run it:

```sql
SELECT lab.fn_rename_subject('SUBJ-ID-0422', 'SUBJ-ID-0423');   -- as lab_admin
```

Every rename is recorded in `lab.maintenance_log`, with the login that ran
it in `performed_by`. To delegate it to another administrator, grant
`EXECUTE` on the function to that person's login only, never to `lab_rw`:

```sql
GRANT EXECUTE ON FUNCTION lab.fn_rename_subject(text, text) TO jdoe;   -- as lab_admin
```

That grant is the whole permission. The function is `SECURITY DEFINER`: it
changes the subject id and writes `lab.maintenance_log` with the owner's
privileges, so the delegate needs nothing else. Do not also grant them
`UPDATE` on `lab.subject` or `INSERT` on `lab.maintenance_log`: with those
they could rename an animal with a plain `UPDATE`, which leaves no
`maintenance_log` row, or write `maintenance_log` rows of their own. To take
the permission back: `REVOKE EXECUTE ON FUNCTION lab.fn_rename_subject(text,
text) FROM jdoe;`.

---

## 8. Verification checklist

- [ ] `Get-Service postgresql*` shows the service **Running**, start type
      Automatic.
- [ ] The schema and grants were applied by `lab_admin`, and
      `SELECT max(version) FROM lab.schema_version` returns the version the
      clients expect (1).
- [ ] A member's own login can connect from a workstation, insert, and
      `SELECT lab.fn_current_person()` returns their `person_id`; the same
      login cannot `UPDATE lab.person` and cannot rename a subject.
- [ ] `lab_dashboard` can read and cannot insert.
- [ ] From a workstation, `\conninfo` reports SSL (if TLS is required), and
      the `pg_stat_ssl` query in §1.6 shows `ssl = t` for a MATLAB session.
- [ ] After a reboot with nobody signed in, the dashboard answers through
      IIS over HTTPS with campus login, and `http://<server>:8778/` is not
      reachable from another machine.
- [ ] Through IIS, `https://<server>/forms/` signs a member in with their own
      login; an entry saved there appears in `lab.observation_active` with
      `recorded_login` = that login, and in the subject's CSV under the CSV
      root. `http://<server>:8779/` is not reachable from another machine.
      With the "CarasLabDB forms" task stopped, the page still opens there
      (its *Unsent* tab says the page is kept in the browser), an entry made
      is kept, and it is sent once the task runs again and the member signs
      in.
- [ ] The backup task has produced a set in the backup directory and in the
      `--copy-to` directory, and the check task and the second-copy check
      succeed (§4.1).
- [ ] A copy of the sets exists that no account of the server can write: the
      pull task ran on the other computer, or IT has confirmed the share's
      snapshots (§4.1).
- [ ] A restore drill by hand (§5) ended with `restore_lab: OK`, and the
      scheduled drill ran and exits 0.
- [ ] `SHOW data_checksums;` says `on` (§1.1).
- [ ] The dashboard's Backups page (`#page=backups`) shows every backup task
      `ok`, with the set, the sets kept and the base backups.
- [ ] `pg_stat_archiver` shows segments archived into the archive folder, the
      WAL check task exits 0, and a point-in-time drill (§5.1) paused at its
      target with the rows expected.
- [ ] `C:\ProgramData\CarasLabDB\status` holds a status file of each task
      given `--status-dir` (§4.6).
- [ ] The verifier and integrity tasks ran and logged (the integrity report
      exits 0, §4.3).
- [ ] `SHOW max_locks_per_transaction;` says 1024 (§1.1).
- [ ] The backup set has its `config_lab_<stamp>` folder (§4.1), and the
      server-loss drill of §5.2 was run.
- [ ] The status check (§4.8) exits 0, a report of a failure arrives (try
      it once with `--expect no_such_task`), and the weekly report with
      `--mail-always` arrives.
- [ ] The NAS search task ran and logged, its runs ended `ok`
      (`lab.scan_directory_status.last_run_outcome`), and the check task
      exits 0. A login that is only in `lab_rw` is refused by `run` at start
      with exit 2 (§4.4).
- [ ] A client (CarasLabDB-client) connects with a member's login and the
      MATLAB app (CarasLabDB-app) opens through its login dialog.

---

## 9. For IT: MECM-managed Windows 11

A summary the lab can hand to IT. Each item is stated only as far as the lab
can be sure of it; where it says **confirm with IT**, the answer is yours.

- **Software installation and updates are controlled by MECM.** The server
  needs PostgreSQL (one major version, 17 or newer, pinned: a major-version
  change needs the dump-and-restore in §6.1 and must not happen as an
  automatic update; minor updates within the version are routine), Python 3
  with the `psycopg` package for the verifier and the forms server, and, for
  the dashboard and forms proxy, IIS with URL Rewrite and ARR. Whether these are packaged by IT, available
  in Software Center, or installed by the lab with approval: **confirm with
  IT**.
- **Firewall rules** may be owned by Group Policy or MECM, in which case a
  local rule (§1.5) is overridden or removed; the lab then needs inbound TCP
  5432 and 443 opened to the lab subnets and VPN pool only. **Confirm with
  IT** how such rules are requested.
- **Reboots happen in maintenance windows**, so every component must start
  unattended: the PostgreSQL service (automatic start, installed that way),
  the dashboard and the forms server (At-startup tasks, §3.3 and §3.6) and the scheduled jobs (which run
  whether or not anyone is signed in). The lab should be told when windows
  are, because clients cannot record metadata while the server is down.
- **The machine must not sleep or hibernate**; it is a server. Whether the
  power plan is set by policy: **confirm with IT**.
- **Antivirus real-time scanning** of the PostgreSQL data directory
  (`C:\Program Files\PostgreSQL\<version>\data`) should be excluded: the
  PostgreSQL project's guidance for Windows warns that antivirus scanning of
  the data directory can cause failures and corruption. The backup directory
  may stay scanned. **Confirm with IT** how exclusions are requested.
- **Service accounts.** The dashboard and the scheduled jobs run as one
  low-privileged account (`LAB\svc-caraslabdb` in this guide) that needs the
  **"Log on as a batch job"** right for Task Scheduler tasks that run
  without a signed-in user; the PostgreSQL service account (and any account
  run as a Windows service) needs **"Log on as a service"**. It needs read
  access to the repo and the NAS share and write access to the backup
  directories and to the forms CSV folder (§3.6). Whether a domain account, a group-managed service account or
  a local account fits your policy, and whether these rights are granted by
  Group Policy: **confirm with IT**.
- **The clock is synchronised by the domain** (domain-joined machines take
  their time from the domain hierarchy). The database stamps every entry
  with the server's time and those timestamps are part of the lab's
  permanent record, so the clock must stay synchronised.
- **Backups** go to a directory on the server and to an off-machine share
  (`--copy-to`, §4.1); 30 days are kept by default. The WAL archive and the
  base backups (§4.5) go to a share off the machine as well, which the
  PostgreSQL service's account (with the EDB installer, `NetworkService`: the
  computer account on the network) must be able to write. Where the
  off-machine copies should live and whether they are themselves backed up:
  **confirm with IT**. Everything the server's accounts can write, they can
  also spoil, so the lab needs **one copy those accounts cannot change**:
  snapshots or versioning of the share that only the file server's
  administrators can remove, or a folder on another computer into which
  another account pulls the sets (§4.1). Which of the two, the retention of
  the snapshots, and a second computer with Python for the pull and the
  status check (§4.8): **confirm with IT**.
- **Credentials** on the machine: the `postgres` password (backup jobs, the
  restore drill and the schema drift check), and
  the dashboard and verifier passwords, in the service account's password
  file with an ACL restricted to that account and Administrators (§3.2).
  The `lab_admin` password is held by the lab's administrator. Where IT
  expects such credentials to be kept: **confirm with IT**.
- **Certificates** for PostgreSQL TLS (§1.6) and for the dashboard's HTTPS
  binding (§3.4), for the server's DNS names, from the campus CA.
- **Browser storage for the forms page.** The forms page (§3.6) keeps an
  entry in the browser until the server confirms it, and a copy of the page
  and of what it read (a service worker's cache and IndexedDB) so that it
  works while the server is down. A browser policy that clears site data
  when the browser closes would delete an entry not yet sent, and the copy;
  exempt the forms address from it, and do not block service workers for
  it. The page is served over HTTPS
  with Windows Authentication, so the site should be in the browsers'
  intranet zone (or `AuthServerAllowlist`) for sign-on without a prompt.
  **Confirm with IT.**

See [deployment-requirements.md](deployment-requirements.md) for the
plain-language summary of what the system needs.
