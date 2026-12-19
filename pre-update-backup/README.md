# Pre-update backup

Run this utility on the Docker host before recreating a Compose deployment.
The example profiles cover Paperless-ngx and Immich with PostgreSQL and
WordPress with MariaDB. The backup stores a logical database dump, the running
images and the previous Compose definition when you supply it. Continue using
PBS or your regular backups for application files, credentials and recovery
testing.

## Configure

Use Linux with Python 3.11 or later and access to the local Docker daemon. The
database container must provide `sh` and GNU `timeout`.

- PostgreSQL needs `pg_dump` and `pg_restore`. Set `POSTGRES_USER` and
  `POSTGRES_DB` in the container. The script uses `PGPASSWORD`, `PGPASSFILE` or
  `POSTGRES_PASSWORD` when PostgreSQL requires a password.
- MariaDB needs `mariadb` and `mariadb-dump`. The client uses the local socket
  and the database and root credentials already configured in
  `MARIADB_DATABASE` and `MARIADB_ROOT_PASSWORD`. The utility passes the
  password in the client's environment inside the container.

Copy `profiles.json.example` to `/etc/pre-update-backup/profiles.json` or pass
`--config` with a path to your private profile. Restrict changes to the profile
and its parent directory to the operator. Set the actual Compose project name
and database service. Create the configured `backup_root` outside the repository
on a local filesystem, owned by the account running the utility with mode
`0700`. Use a consistent destination for each application so that all calls
share its lock. Set `dump_timeout_seconds` to cover the longest expected dump
and catalog read. Executing native tools inside the container also puts a time
limit on them if the Docker client disconnects.

## Take a backup

From the repository root, before deploying the new images:

```bash
sudo python3 pre-update-backup/pre_update_backup.py paperless-ngx \
    --deployed-compose /path/to/previous/docker-compose.yml
```

For Immich, use the `immich` profile and supply the previous Immich Compose
definition. Its Compose project defaults to `immich` and the database service
is `database`. For WordPress, use the `wordpress` profile with the previous
WordPress Compose definition. Its defaults are the project `wordpress` and
the database service `db`.

Supply the Compose definition from the actual previous deployment. For example,
if you recorded its Git commit before pulling an update, extract the tracked
definition with `git show <deployed-commit>:paperless-ngx/docker-compose.yml`.
Keep placeholders in the copied definition and retain its private environment
and any host-specific overrides separately. Use the same backup date to
identify those prerequisites. Verify the source yourself before passing it to
the utility.

The command writes a dated directory containing `database.dump` for PostgreSQL
or `database.sql` for MariaDB, plus `images.json`, `metadata.json`,
`checksums.sha256` and, when supplied, `docker-compose.yml`.
`images.json` records the running services with their configured image
references, image IDs and repository digests when available. Keep the old
images locally until you have validated the update, especially when a digest
is missing or an image is unavailable from the registry.

The recovery status in `metadata.json` is `complete` when you supplied the
previous definition and `partial` when the validated dump has no matching
definition. A `partial` result succeeds with a warning. A `complete` result
still requires the related files and credentials to recover the application.

The command reports phases, bytes and elapsed time. The dump runs without a
TTY or password prompt. The command keeps Docker and database stderr out of
its logs and reports the failing phase and exit status. Ctrl-C and SIGTERM
cancel the run and clean the staging directory. A database command whose
Docker connection closes may keep running in the container until its timeout.
After a forced kill or power loss, check for stray `.partial-*` directories
before removing them manually. Published directories have mode `0700` and
files mode `0600`.

## Verify and restore

Run `sha256sum -c checksums.sha256` from the saved directory. The backup
already checks that the dump exists, has content and has a readable
`pg_restore --list` catalog. To check that the data can be restored, use an
isolated Compose project with fresh database storage, compatible client tools,
and the previous PostgreSQL image. Set up the database and roles from the
deployment's private configuration. From the saved directory, for example:

```bash
docker exec -i <disposable-postgres-container> \
    pg_restore --no-password --exit-on-error --username=<role> --dbname=<empty-db> \
    < database.dump
```

Recreate the Paperless service with the deployed application image and verify
that it can open representative documents. Take the files for
`PAPERLESS_MEDIA_DIR` and `PAPERLESS_DATA_DIR` from a compatible backup. Preserve
pending files in `PAPERLESS_CONSUME_DIR` where needed. The logical dump covers
one PostgreSQL database. It excludes PostgreSQL cluster-wide roles, Redis
queue state, application files and the private deployment environment.
Coordinate the database and file recovery points if writes or imports are
ongoing.

### Restore Immich

Use the Immich server and PostgreSQL images recorded in `images.json`. The
PostgreSQL image must provide the same major PostgreSQL version and the
extension versions used by the dump. The repository's database image bundles
VectorChord, pgvector and pgvecto.rs. A plain PostgreSQL image lacks those
extensions.

Restore `UPLOAD_LOCATION` from the corresponding filesystem backup, and
provide any external libraries at the same paths inside the container. Start
only the database and Valkey in the recovery project. Wait for PostgreSQL to
finish initializing, then run `pg_restore` into the fresh Immich database
before starting the Immich server. In a disposable project named
`immich-restore` with the example database credentials, run from the project
directory:

```bash
docker compose -p immich-restore exec -T database \
    pg_restore --no-password --single-transaction --exit-on-error \
    --username=postgres --dbname=immich < /path/to/database.dump
```

Use separate container names, data directories and a local-only port for a
test project. Start Immich after the restore, then sign in and open a
representative photo. The custom-format archive is restored using
`pg_restore` on the command line.

See the [Immich backup and restore guide](https://docs.immich.app/administration/backup-and-restore/)
for storage layout and version compatibility.

### Restore WordPress

The MariaDB backup checks the configured database's table engines using the
server's information schema. It refuses to run unless every table uses InnoDB
with transaction support. The dump uses `--single-transaction` and includes
views, triggers, routines and events. Keep schema changes, including plugin
updates that run migrations, paused from the engine check until the dump
finishes. See the [MariaDB dump documentation](https://mariadb.com/docs/server/clients-and-utilities/backup-restore-and-import-clients/mariadb-dump).

The utility checks the dump size, exit status and completion footer. Test the
SQL itself by loading it into a fresh database. Use the MariaDB image recorded
in `images.json` so the client understands the SQL emitted by the dump.
Start only the database (`db`) in a disposable Compose project with dedicated
container names, database and file paths, and import the dump from the
project directory:

```bash
docker compose -p wordpress-restore exec -T db sh -c '
    set -eu
    export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
    exec mariadb --no-defaults --user=root --protocol=socket --database="$MARIADB_DATABASE"
' < /path/to/database.sql
```

Restore `DATA_DIR` from the corresponding filesystem backup, including
`wp-content/uploads`, configuration, plugins and themes. The SQL archive
covers one database and excludes accounts and grants, so create the
application user through the private Compose configuration when preparing the
fresh database. Configure the recovery URL if it differs from the original,
start WordPress, then open a post and its uploaded media.

## Proxmox Backup Client

[PBC](../pbc/README.md) can stage a fresh logical backup next to the files
included in a periodic backup. Enable both hooks in the private PBC instance
profile. For example:

```bash
PRE_BACKUP_HOOK=/path/to/self-hosted/pre-update-backup/pbc-pre-backup.sh
POST_BACKUP_HOOK=/path/to/self-hosted/pre-update-backup/pbc-post-backup.sh
PRE_UPDATE_BACKUP_APPLICATION=immich
PRE_UPDATE_BACKUP_CONFIG=/etc/pre-update-backup/profiles.json
# Optional archived Compose definition from the running deployment
# PRE_UPDATE_BACKUP_COMPOSE=/path/to/previous/docker-compose.yml
```

The PBC service user needs local Docker access and permission to create
`pbc-pre-update-backup` directly under `SOURCE_DIR`. Reserve that name for the
hooks and include it in the archive alongside the application files. The
pre-hook creates the directory exclusively with mode `0700` and uses it
instead of the application's manual backup destination. It leaves the
validated bundle in place for PBC. If the dump fails, the pre-hook removes its
staging directory and returns the failure, so PBC skips the client.

The post-hook removes the staging directory after the client exits, including
on client failure. If an interruption leaves the directory behind, subsequent
pre-hooks stop with an error. Verify that neither the existing backup nor its
hooks are still running, then inspect and remove the leftover staging directory
before retrying. Keep manual pre-update copies in their own destination.
