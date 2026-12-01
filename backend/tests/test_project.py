import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from scripts import project, runtime
from secrets import token_urlsafe
from urllib.parse import quote, urlunsplit


SYNTHETIC_PASSWORD = "synthetic@%" + token_urlsafe(18)
SYNTHETIC_URL = urlunsplit((
    'postgresql', f"s00-fixture:{quote(SYNTHETIC_PASSWORD, safe='')}@127.0.0.1:5433",
    '/sentinel_dev', "", "",
))


class LocalConfigTests(unittest.TestCase):
    def test_reads_literal_config_values(self):
        settings = "\n".join(f"{key}={value}" for key, value in runtime.LOCAL_SETTINGS.items())
        with patch.object(Path, "read_text", return_value=f"# Synthetic fixture\n{settings}\nDATABASE_URL={SYNTHETIC_URL}\n"):
            config = runtime.read_local_config(Path(".env.local"))
        login = runtime.database_login(config, "DATABASE_URL")
        self.assertEqual(login.username, "s00-fixture")
        self.assertEqual(login.password, SYNTHETIC_PASSWORD)
        self.assertEqual(repr(login), "DatabaseLogin()")

    def test_rejects_duplicate_settings(self):
        with patch.object(Path, "read_text", return_value="DATABASE_URL=synthetic\nDATABASE_URL=duplicate"):
            with self.assertRaisesRegex(runtime.PrerequisiteError, "duplicate .* on line 2"):
                runtime.read_local_config(Path(".env.local"))

    def test_rejects_other_targets_and_url_options_without_echoing_credentials(self):
        cases = (
            SYNTHETIC_URL.replace("127.0.0.1", "192.0.2.1"),
            SYNTHETIC_URL.replace("5433", "5432"),
            SYNTHETIC_URL.replace("sentinel_dev", "postgres"),
            SYNTHETIC_URL + "?host=192.0.2.1",
            "postgresql://[malformed",
            "",
        )
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(runtime.PrerequisiteError) as error:
                    runtime.database_login({"DATABASE_URL": case}, "DATABASE_URL")
                self.assertNotIn("p%40ss%25word", str(error.exception))


class DatabaseProbeTests(unittest.TestCase):
    def test_uses_explicit_read_only_target_and_keeps_password_out_of_arguments(self):
        output = json.dumps({"database": "sentinel_dev", "host": "127.0.0.1", "port": 5433,
                             "version": 170012, "read_only": True})
        login = runtime.DatabaseLogin("s00-fixture", "synthetic-secret")
        with (patch.dict(os.environ, {"PGSERVICE": "wrong", "PGHOSTADDR": "192.0.2.1"}),
              patch.object(runtime, "executable", return_value="psql"),
              patch.object(runtime, "capture", return_value=output) as capture):
            runtime.inspect_database(login, "DATABASE_URL")
        args = capture.call_args.args[0]
        env = capture.call_args.kwargs["env"]
        self.assertTrue({"-X", "--no-password", "--set=ON_ERROR_STOP=1"}.issubset(args))
        self.assertNotIn(login.password, " ".join(args))
        self.assertNotIn("PGSERVICE", env)
        self.assertNotIn("PGHOSTADDR", env)
        self.assertEqual(env["PGHOST"], "127.0.0.1")
        self.assertEqual(env["PGDATABASE"], "sentinel_dev")
        self.assertIn("default_transaction_read_only=on", env["PGOPTIONS"])

    def test_rejects_bypass_role(self):
        with patch.object(runtime, "inspect_database", return_value={"ordinary": False}):
            with self.assertRaisesRegex(runtime.PrerequisiteError, "SUPERUSER or BYPASSRLS"):
                runtime.runtime_database({"DATABASE_URL": SYNTHETIC_URL})


class CommandTests(unittest.TestCase):
    def test_missing_config_exits_nonzero(self):
        stderr = io.StringIO()
        with (patch("sys.argv", ["project", "smoke"]),
              patch.object(Path, "read_text", side_effect=FileNotFoundError),
              redirect_stderr(stderr)):
            self.assertEqual(project.main(), 1)
        self.assertIn("Provide a readable .env.local", stderr.getvalue())

    def test_missing_executable_exits_nonzero(self):
        stderr = io.StringIO()
        with (patch("sys.argv", ["project", "doctor"]),
              patch.object(runtime.shutil, "which", return_value=None),
              redirect_stderr(stderr)):
            self.assertEqual(project.main(), 1)
        self.assertIn("missing from PATH", stderr.getvalue())

    def test_database_failure_exits_nonzero_and_suppresses_client_output(self):
        stderr = io.StringIO()
        config = {"DATABASE_URL": SYNTHETIC_URL}
        failure = subprocess.CalledProcessError(2, "psql", stderr="synthetic-private-diagnostic")
        with (patch("sys.argv", ["project", "smoke"]),
              patch.object(project, "read_local_config", return_value=config),
              patch.object(runtime, "executable", return_value="psql"),
              patch.object(runtime.subprocess, "run", side_effect=failure),
              redirect_stderr(stderr)):
            self.assertEqual(project.main(), 1)
        self.assertIn("PostgreSQL check failed for DATABASE_URL", stderr.getvalue())
        self.assertNotIn("synthetic-private-diagnostic", stderr.getvalue())

    def test_missing_application_entry_points_exit_nonzero(self):
        for command in project.APPLICATION_MODULES:
            with self.subTest(command=command):
                stderr = io.StringIO()
                with (patch("sys.argv", ["project", command]),
                      patch.object(Path, "is_file", return_value=False),
                      redirect_stderr(stderr)):
                    self.assertEqual(project.main(), 1)
                self.assertIn("has not been implemented", stderr.getvalue())

    def test_application_exit_code_is_propagated(self):
        with (patch("sys.argv", ["project", "worker"]),
              patch.object(Path, "is_file", return_value=True),
              patch.object(project, "run", return_value=7)):
            self.assertEqual(project.main(), 7)
