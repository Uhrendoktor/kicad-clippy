"""Per-editor Python entry for the KUA-native KiCad Clippy extension.

Visible UI remains in C++/wxWidgets. This module owns only copied editor
identity, worker coordination and the hand-off to the Rust CLI.
"""

from __future__ import annotations

import json
import logging
import tempfile
import time
from pathlib import Path

import kua

_LOG = logging.getLogger(__name__)
_native = None
_ui = None
_workers = []
_WORKER_TIMEOUT_SECONDS = 330.0
_RESULT_LIMIT_BYTES = 9 * 1024 * 1024


def initialize(native):
    """Retain this interpreter's native binding before editor notifications."""
    global _native
    _native = native


def on_editor_created():
    """Install the Clippy menu only in Eeschema."""
    global _ui
    editor = kua.current_editor
    if editor is None or editor.kind() != kua.EditorKind.schematic:
        return
    _ui = _native.Editor(on_command)


def on_command(action, value):
    """Handle native menu and timer events in the owning editor interpreter."""
    del value
    if action == "tick":
        _poll_workers()
        return
    if action != "lint" or _ui is None:
        return
    try:
        _start_lint()
    except Exception as error:  # noqa: BLE001 - contain failures at the native UI boundary.
        _LOG.exception("Could not start KiCad Clippy")
        if _ui is not None:
            _ui.notify(str(error), True)


def _start_lint():
    """Launch a worker for the current saved, unmodified schematic."""
    editor = kua.current_editor
    if editor is None or editor.kind() != kua.EditorKind.schematic:
        raise RuntimeError("The active editor is not Eeschema.")

    path_text = editor.path()
    if not path_text:
        raise ValueError("Save the schematic before running KiCad Clippy.")
    if editor.modified():
        raise ValueError("The schematic has unsaved changes. Save it before running KiCad Clippy.")

    schematic = Path(path_text)
    if not schematic.is_absolute() or schematic.suffix != ".kicad_sch" or not schematic.is_file():
        raise ValueError("KUA did not provide an existing absolute .kicad_sch path.")

    # Copy the editor-owned identity before starting the process. The worker
    # never receives a live KUA handle, wx object or selection index.
    document_uuid = editor.document_uuid()
    if not document_uuid:
        raise RuntimeError("KUA could not provide the root schematic document UUID.")
    sheet_path = editor.sheet_path()
    selection_uuids = tuple(str(item.uuid) for item in editor.selection())
    source_stat = schematic.stat()

    directory = tempfile.TemporaryDirectory(prefix="kicad-clippy-worker-")
    result_file = Path(directory.name) / "result.json"
    arguments = [
        "lint",
        str(schematic),
        "--format",
        "json",
        "--result-file",
        str(result_file),
    ]
    try:
        pid = _native.launch_worker(arguments)
    except Exception:
        directory.cleanup()
        raise

    _workers.append(
        {
            "directory": directory,
            "result_file": result_file,
            "started": time.monotonic(),
            "pid": pid,
            "path": str(schematic),
            "document_uuid": document_uuid,
            # Retained as copied values for later sheet-scoped diagnostic navigation.
            "sheet_path": sheet_path,
            "selection_uuids": selection_uuids,
            "source_size": source_stat.st_size,
            "source_mtime_ns": source_stat.st_mtime_ns,
        }
    )
    _ui.status("KiCad Clippy is linting the active schematic…")
    _ui.schedule(100)


def _same_document(worker):
    """Reject a late result when the user has switched to another document."""
    try:
        editor = kua.current_editor
        if (
            editor is None
            or editor.kind() != kua.EditorKind.schematic
            or editor.modified()
            or editor.path() != worker["path"]
            or editor.document_uuid() != worker["document_uuid"]
        ):
            return False

        # A document can be saved again while the worker is running. Do not
        # display findings for bytes that no longer match the linted snapshot.
        source_stat = Path(worker["path"]).stat()
        return (
            source_stat.st_size == worker["source_size"]
            and source_stat.st_mtime_ns == worker["source_mtime_ns"]
        )
    except Exception:  # noqa: BLE001 - stale editor contexts are not actionable.
        return False


def _format_report(report):
    """Render a compact first-spike summary; the full report stays in structured JSON."""
    summary = report["summary"]
    lines = [
        f"Lint completed: {summary['errors']} error(s), "
        f"{summary['warnings']} warning(s), {summary['notes']} note(s), "
        f"{summary['excluded']} excluded finding(s)."
    ]
    diagnostics = report["diagnostics"]
    for diagnostic in diagnostics[:8]:
        code = str(diagnostic.get("code", "UNKNOWN"))
        severity = str(diagnostic.get("severity", "unknown")).upper()
        message = str(diagnostic.get("message", ""))
        lines.append(f"{severity} {code}: {message}")
    remaining = len(diagnostics) - min(len(diagnostics), 8)
    if remaining:
        lines.append(f"… and {remaining} more diagnostic(s).")
    return "\n".join(lines)


def _poll_workers():
    """Consume atomic worker replies and discard results for stale documents."""
    pending = []
    active = list(_workers)
    _workers.clear()

    for worker in active:
        result_file = worker["result_file"]
        if not result_file.is_file():
            if time.monotonic() - worker["started"] < _WORKER_TIMEOUT_SECONDS:
                pending.append(worker)
            else:
                if _ui is not None:
                    _ui.notify("The KiCad Clippy worker did not return a result before its timeout.", True)
                worker["directory"].cleanup()
            continue

        try:
            if result_file.stat().st_size > _RESULT_LIMIT_BYTES:
                raise ValueError("The Clippy worker result exceeded the native UI size limit.")
            envelope = json.loads(result_file.read_text(encoding="utf-8"))
            if not isinstance(envelope, dict):
                raise ValueError("The Clippy worker returned a non-object result.")
            if envelope.get("ok") is not True:
                message = envelope.get("error", "The Clippy worker returned an unsuccessful result.")
                raise RuntimeError(str(message))
            report = envelope.get("report")
            if not isinstance(report, dict) or report.get("schema_version") != "1":
                raise ValueError("The worker returned an unsupported Clippy JSON report.")
            if not _same_document(worker):
                _LOG.info("Discarding Clippy result for a document that is no longer active")
                continue
            if _ui is not None:
                _ui.notify(_format_report(report), report["summary"]["errors"] > 0)
        except Exception as error:  # noqa: BLE001 - surface malformed results without breaking timer delivery.
            _LOG.exception("Could not consume KiCad Clippy worker result")
            if _ui is not None:
                _ui.notify(str(error), True)
        finally:
            worker["directory"].cleanup()

    _workers.extend(pending)
    if pending and _ui is not None:
        _ui.schedule(100)


def on_editor_reset():
    """Release editor UI and private result directories before context revocation."""
    global _ui
    if _ui is not None:
        _ui.close()
        _ui = None
    for worker in _workers:
        worker["directory"].cleanup()
    _workers.clear()


def shutdown():
    """Make final teardown idempotent after editor reset."""
    on_editor_reset()
