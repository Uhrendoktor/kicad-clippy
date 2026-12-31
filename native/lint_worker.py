"""One-shot KUA worker that executes the existing kicad-clippy Rust CLI.

The worker has no KUA host and owns no UI. It captures the Rust process output
to bounded temporary files and atomically publishes a structured result file.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

MAX_STDOUT_BYTES = 8 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_RESULT_BYTES = MAX_STDOUT_BYTES + 128 * 1024
DEFAULT_TIMEOUT_SECONDS = 300


class WorkerError(RuntimeError):
    """An execution or result-contract failure in the isolated worker."""


def _is_executable(path: Path) -> bool:
    if not path.is_file():
        return False
    return os.name == "nt" or os.access(path, os.X_OK)


def resolve_linter(
    *,
    env: dict[str, str] | None = None,
    archive_path: str | os.PathLike[str] | None = None,
) -> Path:
    """Find the packaged executable or honor the explicit development override."""
    environment = os.environ if env is None else env
    configured = environment.get("KICAD_CLIPPY_BIN")
    if configured:
        candidate = Path(configured).expanduser()
        if not candidate.is_file():
            located = shutil.which(configured)
            candidate = Path(located) if located else candidate
        if _is_executable(candidate):
            return candidate.resolve()
        raise WorkerError(f"KICAD_CLIPPY_BIN does not identify an executable: {configured}")

    binary_name = f"kicad-clippy{'.exe' if os.name == 'nt' else ''}"
    archive = Path(archive_path or sys.argv[0]).expanduser().resolve()
    candidates = (
        archive.parent / "bin" / binary_name,
        archive.parent / binary_name,
    )
    for candidate in candidates:
        if _is_executable(candidate):
            return candidate.resolve()

    located = shutil.which("kicad-clippy")
    if located:
        candidate = Path(located)
        if _is_executable(candidate):
            return candidate.resolve()
    raise WorkerError(
        "The kicad-clippy executable was not found. Set KICAD_CLIPPY_BIN for development "
        "or rebuild/reinstall the native extension with its packaged Rust executable."
    )


def _read_tail(path: Path, limit: int) -> str:
    size = path.stat().st_size
    with path.open("rb") as stream:
        if size > limit:
            stream.seek(size - limit)
        payload = stream.read(limit)
    return payload.decode("utf-8", errors="replace").strip()


def _validate_report(report: Any) -> None:
    if not isinstance(report, dict):
        raise WorkerError("kicad-clippy did not emit a JSON object.")
    if report.get("schema_version") != "1":
        raise WorkerError("kicad-clippy emitted an unsupported JSON schema version.")
    if not isinstance(report.get("diagnostics"), list):
        raise WorkerError("The Clippy report has no diagnostics array.")
    summary = report.get("summary")
    if not isinstance(summary, dict):
        raise WorkerError("The Clippy report has no summary object.")
    for key in ("errors", "warnings", "notes", "excluded"):
        value = summary.get(key)
        if type(value) is not int or value < 0:
            raise WorkerError(f"The Clippy report has an invalid summary count: {key}.")


def execute_linter(
    arguments: Sequence[str],
    *,
    executable: str | os.PathLike[str] | None = None,
    command_prefix: Sequence[str] = (),
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    max_stdout_bytes: int = MAX_STDOUT_BYTES,
) -> dict[str, Any]:
    """Run Clippy and preserve a valid JSON report even when findings cause exit code 1.

    command_prefix is injectable for tests; production executes the packaged
    Rust binary directly. stdout and stderr go to files so an unexpectedly large
    process response cannot grow the worker's memory without a bound.
    """
    binary = Path(executable) if executable is not None else resolve_linter()
    if not _is_executable(binary):
        raise WorkerError(f"The kicad-clippy executable is missing or not executable: {binary}")

    command = [str(binary), *command_prefix, *(str(argument) for argument in arguments)]
    with tempfile.TemporaryDirectory(prefix="kicad-clippy-output-") as directory:
        stdout_path = Path(directory) / "stdout.json"
        stderr_path = Path(directory) / "stderr.txt"
        try:
            with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
                completed = subprocess.run(
                    command,
                    stdout=stdout,
                    stderr=stderr,
                    check=False,
                    timeout=timeout_seconds,
                )
        except subprocess.TimeoutExpired as error:
            raise WorkerError(f"kicad-clippy exceeded its {timeout_seconds:g}-second timeout.") from error
        except OSError as error:
            raise WorkerError(f"Could not start kicad-clippy: {error}") from error

        stdout_size = stdout_path.stat().st_size
        if stdout_size > max_stdout_bytes:
            raise WorkerError(
                f"kicad-clippy JSON output exceeded the {max_stdout_bytes}-byte worker limit."
            )
        stdout_bytes = stdout_path.read_bytes()
        try:
            report = json.loads(stdout_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            stderr_text = _read_tail(stderr_path, MAX_STDERR_BYTES)
            detail = f" stderr: {stderr_text}" if stderr_text else ""
            raise WorkerError(
                f"kicad-clippy did not produce valid UTF-8 JSON (exit status {completed.returncode}).{detail}"
            ) from error

        _validate_report(report)
        return {
            "ok": True,
            "exit_code": completed.returncode,
            "report": report,
        }


def write_result(result_file: Path, result: dict[str, Any]) -> None:
    """Atomically publish a bounded reply; a reset may remove the parent directory."""
    payload = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_RESULT_BYTES:
        payload = json.dumps(
            {"ok": False, "error": "The Clippy worker result exceeded its size limit."}
        ).encode("utf-8")
    pending = result_file.with_suffix(result_file.suffix + ".tmp")
    try:
        pending.write_bytes(payload)
        pending.replace(result_file)
    except FileNotFoundError:
        # The editor reset owns the temporary directory and may remove it mid-run.
        return


def main(argv: Sequence[str] | None = None) -> int:
    """Run one linter command and return a worker-process status, not a lint status."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) < 3 or arguments[-2] != "--result-file":
        print("KiCad Clippy worker requires --result-file PATH.", file=sys.stderr)
        return 2

    result_file = Path(arguments[-1])
    linter_arguments = arguments[:-2]
    try:
        result = execute_linter(linter_arguments)
    except WorkerError as error:
        result = {"ok": False, "error": str(error)}
        write_result(result_file, result)
        return 1

    write_result(result_file, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
