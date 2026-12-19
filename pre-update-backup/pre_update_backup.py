#!/usr/bin/env python3
"""Create a manual recovery point for a running Compose application."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO


class BackupError(Exception):
    pass


class Cancelled(Exception):
    pass


INSPECT_FORMAT = (
    '{"container_id":{{json .Id}},"image_id":{{json .Image}},'
    '"reference":{{json .Config.Image}},'
    '"service":{{json (index .Config.Labels "com.docker.compose.service")}}}'
)
POSTGRES_DUMP = r"""
set -eu
: "${POSTGRES_USER:?POSTGRES_USER is missing}" "${POSTGRES_DB:?POSTGRES_DB is missing}"
if [ -z "${PGPASSWORD:-}" ] && [ -z "${PGPASSFILE:-}" ] && [ -n "${POSTGRES_PASSWORD:-}" ]; then
    export PGPASSWORD="$POSTGRES_PASSWORD"
fi
exec timeout --kill-after=5s "$1" pg_dump --no-password --format=custom \
    --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"
"""
MARIADB_CLIENT = r"""
set -eu
: "${MARIADB_DATABASE:?MARIADB_DATABASE is missing}" "${MARIADB_ROOT_PASSWORD:?MARIADB_ROOT_PASSWORD is missing}"
export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
"""
MARIADB_TABLES = """
SELECT COALESCE(t.ENGINE, 'UNKNOWN'), COALESCE(e.TRANSACTIONS, 'NO'), COUNT(*)
FROM information_schema.TABLES AS t
LEFT JOIN information_schema.ENGINES AS e ON e.ENGINE = t.ENGINE
WHERE t.TABLE_SCHEMA = DATABASE() AND t.TABLE_TYPE <> 'VIEW'
GROUP BY t.ENGINE, e.TRANSACTIONS
"""


received_signal: signal.Signals | None = None


def request_cancel(signum: int, _frame: object) -> None:
    global received_signal
    if received_signal is None:
        received_signal = signal.Signals(signum)


def check_cancelled() -> None:
    if received_signal is not None:
        raise Cancelled(received_signal)


def run(
    command: list[str],
    phase: str,
    *,
    timeout: int = 30,
    stdout: BinaryIO | None = None,
    stdin: BinaryIO | None = None,
    progress: bool = False,
) -> None:
    check_cancelled()
    start = time.monotonic()
    next_report = start + 5
    with subprocess.Popen(
        command,
        stdin=stdin if stdin is not None else subprocess.DEVNULL,
        stdout=stdout if stdout is not None else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as process:
        try:
            while process.poll() is None:
                check_cancelled()
                now = time.monotonic()
                if now >= start + timeout:
                    raise BackupError(f"{phase} timed out after {timeout} seconds")
                if progress and stdout is not None and now >= next_report:
                    size = os.fstat(stdout.fileno()).st_size
                    print(
                        f"{phase}: {size} bytes after {now - start:.0f} seconds",
                        flush=True,
                    )
                    next_report = now + 5
                try:
                    process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    continue
            check_cancelled()
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
        if process.returncode == 124:
            raise BackupError(f"{phase} reached its time limit")
        if process.returncode:
            raise BackupError(f"{phase} failed (exit {process.returncode})")


def capture(command: list[str], phase: str) -> str:
    with tempfile.TemporaryFile() as output:
        run(command, phase, stdout=output)
        output.seek(0)
        return output.read().decode()


def running_containers(project: str) -> list[str]:
    return sorted(
        capture(
            [
                "docker",
                "ps",
                "--no-trunc",
                "--quiet",
                "--filter",
                f"label=com.docker.compose.project={project}",
            ],
            "Find running Compose containers",
        ).split()
    )


def inspect_images(containers: list[str]) -> list[dict[str, object]]:
    images = []
    for line in capture(
        ["docker", "container", "inspect", "--format", INSPECT_FORMAT, *containers],
        "Inspect Compose containers",
    ).splitlines():
        image = json.loads(line)
        image["repo_digests"] = (
            json.loads(
                capture(
                    [
                        "docker",
                        "image",
                        "inspect",
                        "--format",
                        "{{json .RepoDigests}}",
                        image["image_id"],
                    ],
                    "Read deployed image digests",
                )
            )
            or []
        )
        images.append(image)
    return images


def write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def dump_database(
    work: Path, container: str, engine: str, timeout: int
) -> tuple[int, dict[str, object]]:
    exec_command = ["docker", "exec", container, "sh", "-c"]
    details: dict[str, object] = {}
    if engine == "postgresql":
        name, filename = "PostgreSQL", "database.dump"
        script = POSTGRES_DUMP
    else:
        name, filename = "MariaDB", "database.sql"
        print("Checking MariaDB table engines", flush=True)
        query = (
            MARIADB_CLIENT
            + r"""
exec timeout --kill-after=5s 20 mariadb --no-defaults --user=root --protocol=socket \
    --database="$MARIADB_DATABASE" --batch --skip-column-names --execute="$1"
"""
        )
        rows = capture(
            [*exec_command, query, "mariadb-check", MARIADB_TABLES],
            "MariaDB table engine check",
        )
        table_count = 0
        for row in rows.splitlines():
            storage_engine, transactions, count = row.split("\t")
            if storage_engine != "InnoDB" or transactions != "YES":
                raise BackupError(
                    "MariaDB requires transactional InnoDB tables for this backup"
                )
            table_count += int(count)
        print(f"Checked {table_count} transactional InnoDB tables", flush=True)
        details["innodb_tables"] = table_count
        script = (
            MARIADB_CLIENT
            + r"""
exec timeout --kill-after=5s "$1" mariadb-dump --no-defaults --user=root --protocol=socket \
    --single-transaction --quick --routines --events --triggers --comments --dump-date \
    -- "$MARIADB_DATABASE"
"""
        )

    print(f"Dumping {name} (0 bytes)", flush=True)
    dump = work / filename
    with dump.open("wb") as output:
        run(
            [*exec_command, script, "database-dump", str(timeout)],
            f"{name} dump",
            timeout=timeout + 10,
            stdout=output,
            progress=True,
        )
    size = dump.stat().st_size
    if not size:
        raise BackupError(f"{name} dump is empty")

    with dump.open("rb") as source:
        if engine == "postgresql":
            print(f"Validating the PostgreSQL catalog ({size} bytes)", flush=True)
            run(
                [
                    "docker",
                    "exec",
                    "-i",
                    container,
                    "timeout",
                    "--kill-after=5s",
                    str(timeout),
                    "pg_restore",
                    "--list",
                ],
                "PostgreSQL catalog validation",
                stdin=source,
                timeout=timeout + 10,
            )
            details["validation"] = "pg_restore --list"
        else:
            print(f"Checking the MariaDB dump footer ({size} bytes)", flush=True)
            source.seek(max(0, size - 512))
            last_line = source.read().rstrip().rpartition(b"\n")[2]
            if not last_line.startswith(b"-- Dump completed on "):
                raise BackupError("MariaDB dump is missing its completion footer")
            details["validation"] = "mariadb-dump completion footer"
    return size, details


def backup(
    directory: Path,
    project: str,
    database_service: str,
    engine: str,
    timeout: int,
    compose: Path | None,
) -> None:
    started = time.monotonic()
    timestamp = datetime.now(UTC)
    print("Inspecting the running Compose project", flush=True)
    containers = running_containers(project)
    if not containers:
        raise BackupError("No running containers found for the configured project")
    images = inspect_images(containers)
    databases = [
        image["container_id"]
        for image in images
        if image["service"] == database_service
    ]
    if len(databases) != 1 or not isinstance(databases[0], str):
        raise BackupError(
            "Expected exactly one running container for the database service"
        )
    container = databases[0]

    with tempfile.TemporaryDirectory(prefix=".partial-", dir=directory) as staging:
        work = Path(staging)
        if compose is not None:
            shutil.copyfile(compose, work / "docker-compose.yml")
        else:
            print(
                "Warning: previous Compose definition unavailable; recovery status is partial",
                flush=True,
            )

        size, dump_details = dump_database(work, container, engine, timeout)
        write_json(work / "images.json", images)
        write_json(
            work / "metadata.json",
            {
                "compose_project": project,
                "database_service": database_service,
                "engine": engine,
                "dump_bytes": size,
                "recovery_status": "complete" if compose else "partial",
                "compose_source": "operator-supplied" if compose else None,
                "started_at": timestamp.isoformat(),
                **dump_details,
            },
        )
        print("Calculating checksums", flush=True)
        with (work / "checksums.sha256").open("x", encoding="utf-8") as checksums:
            for path in sorted(work.iterdir()):
                if path.name == "checksums.sha256":
                    continue
                digest = hashlib.sha256()
                with path.open("rb") as data:
                    while chunk := data.read(1024 * 1024):
                        check_cancelled()
                        digest.update(chunk)
                checksums.write(f"{digest.hexdigest()}  {path.name}\n")

        if running_containers(project) != containers:
            raise BackupError("Running Compose containers changed during the backup")
        final = directory / timestamp.strftime("%Y%m%dT%H%M%S.%fZ")
        check_cancelled()
        work.rename(final)

    print(
        f"Backup saved to {final} ({size} bytes, {time.monotonic() - started:.1f} seconds)"
    )


def private_directory(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise BackupError("Create backup_root with mode 0700 before running") from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise BackupError(
            "Backup directories must be owned by this user with mode 0700"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application")
    parser.add_argument(
        "--config", type=Path, default=Path("/etc/pre-update-backup/profiles.json")
    )
    parser.add_argument("--deployed-compose", type=Path)
    parser.add_argument(
        "--backup-root", type=Path, help="Override the profile's backup destination"
    )
    args = parser.parse_args()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, request_cancel)
    os.umask(0o077)
    try:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.application):
            raise BackupError("Invalid application name")
        try:
            profile = json.loads(args.config.read_text(encoding="utf-8"))[
                args.application
            ]
            project = profile["compose_project"]
            service = profile["database_service"]
            timeout = profile["dump_timeout_seconds"]
            destination = args.backup_root or Path(profile["backup_root"])
            engine = profile["engine"]
        except (OSError, ValueError, KeyError, TypeError):
            raise BackupError(
                "Cannot load the configured application profile"
            ) from None
        if engine not in ("postgresql", "mariadb"):
            raise BackupError("The supported engines are postgresql and mariadb")
        for value in (project, service):
            if not isinstance(value, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]*", value
            ):
                raise BackupError("Invalid Compose project or database service")
        if type(timeout) is not int or timeout < 1:
            raise BackupError("dump_timeout_seconds must be a positive integer")
        if not destination.is_absolute() or destination.resolve().is_relative_to(
            Path(__file__).resolve().parents[1]
        ):
            raise BackupError(
                "backup_root must be an absolute path outside the repository"
            )
        if args.deployed_compose is not None and (
            not args.deployed_compose.is_file()
            or not args.deployed_compose.stat().st_size
        ):
            raise BackupError(
                "The previous Compose definition must be a non-empty regular file"
            )
        if shutil.which("docker") is None:
            raise BackupError("The Docker CLI is required")
        private_directory(destination)
        directory = destination / args.application
        directory.mkdir(mode=0o700, exist_ok=True)
        private_directory(directory)
        with (directory / ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BackupError(
                    "A backup for this application is already running"
                ) from None
            backup(directory, project, service, engine, timeout, args.deployed_compose)
        return 0
    except Cancelled as error:
        received = signal.Signals(error.args[0])
        print(f"Backup cancelled ({received.name})", file=sys.stderr)
        return 128 + received.value
    except BackupError as error:
        print(f"Backup failed: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Docker output, invalid profile input and subprocess stderr can contain secrets.
        print(f"Backup failed: {type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
