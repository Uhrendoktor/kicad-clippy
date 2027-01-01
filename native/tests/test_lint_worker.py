"""Unit tests for the isolated Rust CLI worker contract."""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

NATIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(NATIVE))

import lint_worker  # noqa: E402


def sample_report() -> dict:
    return {
        "schema_version": "1",
        "tool_version": "0.1.0",
        "schematic": "fixture.kicad_sch",
        "syntax_valid": True,
        "erc_skipped": False,
        "kicad_version": "10.99.0",
        "diagnostics": [
            {
                "code": "SCH001",
                "severity": "error",
                "message": "wire is not orthogonal",
            }
        ],
        "summary": {"errors": 1, "warnings": 0, "notes": 0, "excluded": 0},
    }


class LintWorkerTests(unittest.TestCase):
    def _fake_cli(self, output: bytes, *, exit_code: int = 0, stderr: bytes = b"") -> Path:
        directory = Path(self.temp.name)
        script = directory / "fake_cli.py"
        script.write_text(
            "import sys\n"
            f"sys.stdout.buffer.write({output!r})\n"
            f"sys.stderr.buffer.write({stderr!r})\n"
            f"raise SystemExit({exit_code})\n",
            encoding="utf-8",
        )
        return script

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="clippy-worker-test-")

    def tearDown(self):
        self.temp.cleanup()

    def _execute(self, script: Path, **kwargs):
        return lint_worker.execute_linter(
            ["lint", "fixture.kicad_sch", "--format", "json"],
            executable=sys.executable,
            command_prefix=[str(script)],
            **kwargs,
        )

    def test_valid_json_with_nonzero_lint_exit_is_a_completed_run(self):
        output = json.dumps(sample_report()).encode("utf-8")
        script = self._fake_cli(output, exit_code=1)

        result = self._execute(script)

        self.assertTrue(result["ok"])
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(result["report"]["summary"]["errors"], 1)

    def test_valid_json_with_zero_exit_is_a_completed_run(self):
        output = json.dumps(sample_report()).encode("utf-8")
        script = self._fake_cli(output)

        result = self._execute(script)

        self.assertTrue(result["ok"])
        self.assertEqual(result["exit_code"], 0)

    def test_invalid_json_includes_bounded_stderr_context(self):
        script = self._fake_cli(b"not-json", exit_code=2, stderr=b"failed to parse input")

        with self.assertRaisesRegex(lint_worker.WorkerError, "failed to parse input"):
            self._execute(script)

    def test_oversized_stdout_is_rejected_before_json_parsing(self):
        script = self._fake_cli(b"x" * 100)

        with self.assertRaisesRegex(lint_worker.WorkerError, "exceeded the 32-byte"):
            self._execute(script, max_stdout_bytes=32)

    def test_timeout_is_reported_as_worker_failure(self):
        script = Path(self.temp.name) / "slow_cli.py"
        script.write_text(
            "import time\ntime.sleep(2)\n",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(lint_worker.WorkerError, "timeout"):
            self._execute(script, timeout_seconds=0.05)

    def test_subprocess_startup_failure_is_reported(self):
        with patch("lint_worker.subprocess.run", side_effect=OSError("exec format error")):
            with self.assertRaisesRegex(lint_worker.WorkerError, "Could not start kicad-clippy: exec format error"):
                self._execute(Path(self.temp.name) / "unused.py")

    def test_crashed_cli_process_is_reported_with_exit_status_and_stderr(self):
        script = self._fake_cli(b"", exit_code=139, stderr=b"simulated fatal crash")

        with self.assertRaisesRegex(lint_worker.WorkerError, r"exit status 139.*simulated fatal crash"):
            self._execute(script)

    @unittest.skipIf(os.name == "nt", "POSIX execute permissions are not meaningful on Windows")
    def test_non_executable_binary_is_rejected(self):
        binary = Path(self.temp.name) / "not-executable"
        binary.write_text("#!/bin/sh\\nexit 0\\n", encoding="utf-8")
        binary.chmod(0o644)

        with self.assertRaisesRegex(lint_worker.WorkerError, "missing or not executable"):
            lint_worker.execute_linter(["lint"], executable=binary)

    @unittest.skipUnless(os.name == "posix", "POSIX preserves non-UTF-8 argv with surrogateescape")
    def test_non_utf8_path_argument_is_forwarded_without_loss(self):
        raw_path = b"fixture-\\xff.kicad_sch"
        script = Path(self.temp.name) / "echo_path.py"
        report_json = json.dumps(sample_report())
        script.write_text(
            "import base64, json, os, sys\\n"
            f"report = json.loads({report_json!r})\\n"
            "report['path_b64'] = base64.b64encode(os.fsencode(sys.argv[-1])).decode('ascii')\\n"
            "sys.stdout.write(json.dumps(report))\\n",
            encoding="utf-8",
        )

        result = lint_worker.execute_linter(
            [os.fsdecode(raw_path)],
            executable=sys.executable,
            command_prefix=[str(script)],
        )

        self.assertEqual(base64.b64decode(result["report"]["path_b64"]), raw_path)

    def test_report_summary_is_validated(self):
        report = sample_report()
        report["summary"]["errors"] = True
        script = self._fake_cli(json.dumps(report).encode("utf-8"))

        with self.assertRaisesRegex(lint_worker.WorkerError, "invalid summary count"):
            self._execute(script)

    def test_environment_override_must_resolve_to_an_executable(self):
        with patch.dict(os.environ, {"KICAD_CLIPPY_BIN": str(Path(self.temp.name) / "missing")}):
            with self.assertRaisesRegex(lint_worker.WorkerError, "KICAD_CLIPPY_BIN"):
                lint_worker.resolve_linter(archive_path=Path(self.temp.name) / "extension.python.zip")

    def test_packaged_binary_is_resolved_relative_to_the_worker_archive(self):
        binary_name = f"kicad-clippy{'.exe' if os.name == 'nt' else ''}"
        binary = Path(self.temp.name) / "bin" / binary_name
        binary.parent.mkdir()
        binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binary.chmod(0o755)

        resolved = lint_worker.resolve_linter(
            env={},
            archive_path=Path(self.temp.name) / "extension.python.zip",
        )

        self.assertEqual(resolved, binary.resolve())

    def test_result_file_is_written_as_an_atomic_json_envelope(self):
        result_file = Path(self.temp.name) / "result.json"
        envelope = {"ok": True, "exit_code": 1, "report": sample_report()}

        lint_worker.write_result(result_file, envelope)

        self.assertEqual(json.loads(result_file.read_text(encoding="utf-8")), envelope)
        self.assertFalse(result_file.with_suffix(".json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
