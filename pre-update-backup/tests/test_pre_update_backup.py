import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
SCRIPT = COMPONENT / "pre_update_backup.py"
PBC_SCRIPT = COMPONENT.parent / "pbc" / "pbc_backup_data.py"
DUMP = b"PGDMP\x00\xff\r\n"
FAKE_DOCKER = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
is_immich = os.environ.get("TEST_PROJECT") == "immich"
is_wordpress = os.environ.get("TEST_PROJECT") == "wordpress"
if args[0] == "ps":
    project = os.environ.get("TEST_PROJECT", "paperless-ngx")
    assert args[-1] == f"label=com.docker.compose.project={project}"
    if os.environ.get("DUMP_MODE") == "replace" and Path("dump-started").exists():
        print("new-database\\nwebserver")
    else:
        print("database\\nwebserver")
elif args[:2] == ["container", "inspect"]:
    assert args[-2:] == ["database", "webserver"]
    if is_wordpress:
        print(json.dumps({"container_id": "database", "image_id": "sha256:mariadb",
                          "reference": "mariadb:11.8", "service": "db"}))
    elif is_immich:
        print(json.dumps({"container_id": "database", "image_id": "sha256:immich-db",
                          "reference": "immich-postgres:14-vectorchord",
                          "service": "database"}))
    else:
        print(json.dumps({"container_id": "database", "image_id": "sha256:old",
                          "reference": "postgres:15.19", "service": "paperless-db"}))
    print(json.dumps({"container_id": "webserver", "image_id": "sha256:web",
                      "reference": "paperless:2", "service": "paperless-webserver"}))
elif args[:2] == ["image", "inspect"]:
    print('["postgres@sha256:digest"]' if args[-1] == "sha256:old" else "null")
elif args[:2] == ["exec", "database"]:
    assert args[2:4] == ["sh", "-c"]
    os.execvp(args[2], args[2:])
elif args[:3] == ["exec", "-i", "database"]:
    assert args[-2:] == ["pg_restore", "--list"]
    os.execvp(args[3], args[3:])
else:
    raise AssertionError(args)
"""
FAKE_DUMP = """#!/usr/bin/env python3
import os
import sys
import time
from pathlib import Path

assert "--no-password" in sys.argv and "--format=custom" in sys.argv
assert f"--username={os.environ['POSTGRES_USER']}" in sys.argv
assert f"--dbname={os.environ['POSTGRES_DB']}" in sys.argv
assert "fixture-password" not in " ".join(sys.argv)
assert os.environ["PGPASSWORD"] == "fixture-password"
assert not sys.stdin.isatty() and sys.stdin.read() == ""
mode = os.environ.get("DUMP_MODE")
Path("dump-started").touch()
if mode == "hang":
    while True:
        time.sleep(0.1)
if mode != "empty":
    sys.stdout.buffer.write(b"PGDMP\\x00\\xff\\r\\n")
    print("fixture-password", file=sys.stderr)
if mode == "fail":
    sys.exit(7)
"""
FAKE_RESTORE = """#!/usr/bin/env python3
import os
import sys

assert sys.argv[1:] == ["--list"]
assert sys.stdin.buffer.read() == b"PGDMP\\x00\\xff\\r\\n"
sys.exit(8 if os.environ.get("DUMP_MODE") == "bad-catalog" else 0)
"""
FAKE_MARIADB = """#!/usr/bin/env python3
import os
import sys

assert "--database=wordpress" in sys.argv and "--skip-column-names" in sys.argv
assert "information_schema.ENGINES" in sys.argv[-1]
assert os.environ["MYSQL_PWD"] == "fixture-password"
assert "fixture-password" not in " ".join(sys.argv)
if os.environ["DUMP_MODE"] == "engine-check-fails":
    sys.exit(9)
print("InnoDB\\tYES\\t12")
if os.environ["DUMP_MODE"] == "myisam":
    print("MyISAM\\tNO\\t1")
"""
FAKE_MARIADB_DUMP = """#!/usr/bin/env python3
import os
import sys
from pathlib import Path

assert sys.argv[-2:] == ["--", "wordpress"]
assert "--single-transaction" in sys.argv and "--routines" in sys.argv and "--events" in sys.argv
assert os.environ["MYSQL_PWD"] == "fixture-password"
assert "fixture-password" not in " ".join(sys.argv)
assert not sys.stdin.isatty() and not sys.stdin.read()
Path("dump-started").touch()
mode = os.environ["DUMP_MODE"]
if mode != "empty":
    print("-- MariaDB dump")
    if mode != "truncated":
        print("-- Dump completed on 2026-12-19 18:00:00")
if mode == "fail":
    print("fixture-password", file=sys.stderr)
    sys.exit(7)
"""


class BackupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / "profiles.json"
        self.profiles = json.loads((COMPONENT / "profiles.json.example").read_text())
        for profile in self.profiles.values():
            profile["backup_root"] = str(self.root)
            profile["dump_timeout_seconds"] = 20
        self.config.write_text(json.dumps(self.profiles))
        self.output = self.root / "paperless-ngx"
        self.environment = {
            **os.environ,
            "PATH": f"{self.root}:{os.environ['PATH']}",
            "POSTGRES_USER": "paperless",
            "POSTGRES_DB": "paperless",
            "POSTGRES_PASSWORD": "fixture-password",
            "MARIADB_DATABASE": "wordpress",
            "MARIADB_ROOT_PASSWORD": "fixture-password",
            "PGPASSFILE": "",
            "PGPASSWORD": "",
        }
        for name, code in (
            ("docker", FAKE_DOCKER),
            ("pg_dump", FAKE_DUMP),
            ("pg_restore", FAKE_RESTORE),
            ("mariadb", FAKE_MARIADB),
            ("mariadb-dump", FAKE_MARIADB_DUMP),
        ):
            executable = self.root / name
            executable.write_text(code)
            executable.chmod(0o700)

    def invoke(self, *args: str, mode: str = "", application: str = "paperless-ngx"):
        environment = {
            **self.environment,
            "DUMP_MODE": mode,
            "TEST_PROJECT": application,
        }
        if application == "immich":
            environment.update(POSTGRES_USER="postgres", POSTGRES_DB="immich")
        return subprocess.run(
            self.command(*args, application=application),
            capture_output=True,
            check=False,
            text=True,
            cwd=self.root,
            env=environment,
            timeout=10,
        )

    def command(self, *args: str, application: str = "paperless-ngx") -> list[str]:
        return [
            sys.executable,
            str(SCRIPT),
            application,
            "--config",
            str(self.config),
            *args,
        ]

    def run_pbc(self, mode: str = ""):
        source = self.root / "PBC source"
        source.mkdir(exist_ok=True)
        client = self.root / "proxmox-backup-client"
        client.write_text(
            "#!/usr/bin/env bash\n"
            "set -eu\n"
            'touch "$CLIENT_STARTED"\n'
            'cd -- "$SOURCE_DIR"/pbc-pre-update-backup/paperless-ngx/20*\n'
            "sha256sum -c checksums.sha256\n"
            "test -s database.dump\n"
        )
        client.chmod(0o700)
        mailer = self.root / "msmtp"
        mailer.write_text("#!/usr/bin/env bash\ncat >/dev/null\n")
        mailer.chmod(0o700)
        log = self.root / "pbc.log"
        marker = self.root / "client-started"
        environment = {
            # Keep the entire fixture off PBS and the notification network.
            "PATH": self.environment["PATH"],
            "POSTGRES_USER": self.environment["POSTGRES_USER"],
            "POSTGRES_DB": self.environment["POSTGRES_DB"],
            "POSTGRES_PASSWORD": self.environment["POSTGRES_PASSWORD"],
            "DUMP_MODE": mode,
            "SOURCE_DIR": str(source),
            "REPO": "unused.example.test:fixture",
            "BACKUP_NAME": "fixture.pxar",
            "RECIPIENT_EMAIL": "to@example.test",
            "SENDER_EMAIL": "from@example.test",
            "MSMTP_ACCOUNT": "fixture",
            "LOGFILE": str(log),
            "CLIENT_STARTED": str(marker),
            "PRE_BACKUP_HOOK": str(COMPONENT / "pbc-pre-backup.sh"),
            "POST_BACKUP_HOOK": str(COMPONENT / "pbc-post-backup.sh"),
            "PRE_UPDATE_BACKUP_APPLICATION": "paperless-ngx",
            "PRE_UPDATE_BACKUP_CONFIG": str(self.config),
        }
        result = subprocess.run(
            [sys.executable, str(PBC_SCRIPT)],
            capture_output=True,
            check=False,
            text=True,
            cwd=self.root,
            env=environment,
            timeout=10,
        )
        return result, log.read_text(), marker

    def test_pbc_pre_hook_stages_validated_dump_and_post_hook_cleans_up(self):
        result, log, marker = self.run_pbc()
        self.assertEqual(result.returncode, 0, log)
        self.assertTrue(marker.exists())
        self.assertIn("database.dump: OK", log)
        self.assertIn("Post-backup hook exit code: 0", log)
        self.assertFalse((self.root / "PBC source" / "pbc-pre-update-backup").exists())
        self.assertFalse(self.output.exists())

    def test_pbc_skips_client_when_the_dump_fails(self):
        result, log, marker = self.run_pbc(mode="fail")
        self.assertEqual(result.returncode, 1, log)
        self.assertIn("PostgreSQL dump failed (exit 7)", log)
        self.assertIn("Backup not started", log)
        self.assertFalse(marker.exists())
        self.assertFalse((self.root / "PBC source" / "pbc-pre-update-backup").exists())

    def test_pbc_refuses_an_existing_stage_without_removing_it(self):
        stage = self.root / "PBC source" / "pbc-pre-update-backup"
        stage.mkdir(parents=True)
        sentinel = stage / "existing-data"
        sentinel.touch()
        result, log, marker = self.run_pbc()
        self.assertEqual(result.returncode, 1, log)
        self.assertIn("Cannot reserve", log)
        self.assertFalse(marker.exists())
        self.assertTrue(sentinel.exists())

    def test_records_deployed_images_and_archived_compose(self):
        current = self.root / "docker-compose.yml"
        current.write_text("services:\n  paperless-db:\n    image: postgres:15.20\n")
        previous = self.root / "previous.yml"
        previous.write_text("services:\n  paperless-db:\n    image: postgres:15.19\n")

        result = self.invoke("--deployed-compose", str(previous))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("fixture-password", result.stdout + result.stderr)
        (saved,) = self.output.glob("20*")
        self.assertEqual(saved.stat().st_mode & 0o777, 0o700)
        self.assertTrue(
            all(path.stat().st_mode & 0o777 == 0o600 for path in saved.iterdir())
        )
        self.assertEqual((saved / "database.dump").read_bytes(), DUMP)
        self.assertEqual(
            (saved / "docker-compose.yml").read_text(), previous.read_text()
        )
        images = json.loads((saved / "images.json").read_text())
        self.assertEqual(images[0]["reference"], "postgres:15.19")
        self.assertEqual(images[0]["image_id"], "sha256:old")
        self.assertEqual(images[0]["repo_digests"], ["postgres@sha256:digest"])
        self.assertEqual(images[1]["repo_digests"], [])
        metadata = json.loads((saved / "metadata.json").read_text())
        self.assertEqual(metadata["recovery_status"], "complete")
        checksums = (saved / "checksums.sha256").read_text().splitlines()
        self.assertEqual(len(checksums), 4)
        for checksum in checksums:
            digest, file_name = checksum.split("  ", 1)
            self.assertEqual(
                hashlib.sha256((saved / file_name).read_bytes()).hexdigest(), digest
            )

    def test_marks_missing_historical_compose_as_partial(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("previous Compose definition unavailable", result.stdout)
        (saved,) = self.output.glob("20*")
        self.assertFalse((saved / "docker-compose.yml").exists())
        metadata = json.loads((saved / "metadata.json").read_text())
        self.assertEqual(metadata["recovery_status"], "partial")

    def test_immich_profile_preserves_the_deployed_extension_image(self):
        result = self.invoke(application="immich")
        self.assertEqual(result.returncode, 0, result.stderr)
        (saved,) = (self.root / "immich").glob("20*")
        self.assertEqual((saved / "database.dump").read_bytes(), DUMP)
        images = json.loads((saved / "images.json").read_text())
        self.assertEqual(images[0]["service"], "database")
        self.assertEqual(images[0]["reference"], "immich-postgres:14-vectorchord")
        self.assertEqual(images[0]["image_id"], "sha256:immich-db")

    def test_wordpress_backup_records_the_innodb_check(self):
        result = self.invoke(application="wordpress")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("12 transactional InnoDB tables", result.stdout)
        (saved,) = (self.root / "wordpress").glob("20*")
        self.assertIn("-- Dump completed on ", (saved / "database.sql").read_text())
        metadata = json.loads((saved / "metadata.json").read_text())
        self.assertEqual(metadata["engine"], "mariadb")
        self.assertEqual(metadata["innodb_tables"], 12)
        self.assertIn("database.sql", (saved / "checksums.sha256").read_text())

    def test_wordpress_refuses_to_dump_if_table_check_fails(self):
        for mode, message in (
            ("myisam", "requires transactional InnoDB tables"),
            ("engine-check-fails", "engine check failed (exit 9)"),
        ):
            with self.subTest(mode=mode):
                result = self.invoke(mode=mode, application="wordpress")
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertFalse((self.root / "dump-started").exists())
                self.assertEqual(
                    [path.name for path in (self.root / "wordpress").iterdir()],
                    [".lock"],
                )

    def test_wordpress_discards_unsuccessful_or_incomplete_dumps(self):
        for mode, message in (
            ("fail", "dump failed (exit 7)"),
            ("empty", "dump is empty"),
            ("truncated", "missing its completion footer"),
        ):
            with self.subTest(mode=mode):
                result = self.invoke(mode=mode, application="wordpress")
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertNotIn("fixture-password", result.stdout + result.stderr)
                self.assertEqual(
                    [path.name for path in (self.root / "wordpress").iterdir()],
                    [".lock"],
                )

    def test_discards_failed_empty_or_unreadable_dump(self):
        for mode, message in (
            ("fail", "dump failed (exit 7)"),
            ("empty", "dump is empty"),
            ("bad-catalog", "catalog validation failed (exit 8)"),
        ):
            with self.subTest(mode=mode):
                result = self.invoke(mode=mode)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertNotIn("fixture-password", result.stdout + result.stderr)
                self.assertEqual(
                    sorted(path.name for path in self.output.iterdir()), [".lock"]
                )

    def test_bounds_a_dump_that_produces_no_data(self):
        self.profiles["paperless-ngx"]["dump_timeout_seconds"] = 1
        self.config.write_text(json.dumps(self.profiles))
        result = self.invoke(mode="hang")
        self.assertEqual(result.returncode, 1)
        self.assertIn("dump reached its time limit", result.stderr)
        self.assertEqual(sorted(path.name for path in self.output.iterdir()), [".lock"])

    def test_discards_dump_if_compose_containers_change(self):
        result = self.invoke(mode="replace")
        self.assertEqual(result.returncode, 1)
        self.assertIn("containers changed", result.stderr)
        self.assertEqual(sorted(path.name for path in self.output.iterdir()), [".lock"])

    def test_reports_stalled_dump_and_refuses_concurrent_backup_then_cancels(self):
        progress_file = self.root / "progress.log"
        with (
            progress_file.open("wb") as progress,
            subprocess.Popen(
                self.command(),
                stdout=progress,
                stderr=subprocess.PIPE,
                text=True,
                cwd=self.root,
                env={**self.environment, "DUMP_MODE": "hang"},
            ) as process,
        ):
            try:
                marker = self.root / "dump-started"
                deadline = time.monotonic() + 10
                while (
                    not marker.exists()
                    and process.poll() is None
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.05)
                self.assertTrue(marker.exists(), "The dump did not start")
                other = self.invoke()
                self.assertEqual(other.returncode, 1)
                self.assertIn("already running", other.stderr)
                while time.monotonic() < deadline:
                    if "0 bytes after" in progress_file.read_text():
                        break
                    time.sleep(0.05)
                else:
                    self.fail("No progress while the dump was blocked")
                process.send_signal(signal.SIGTERM)
                _, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 143)
                self.assertIn("Backup cancelled (SIGTERM)", stderr)
                self.assertNotIn("Backup saved", progress_file.read_text())
                self.assertEqual(
                    sorted(path.name for path in self.output.iterdir()), [".lock"]
                )
                self.assertEqual(self.invoke().returncode, 0)
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGTERM)
                    process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
