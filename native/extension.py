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
    _ui.set_busy(True)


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
    """Convert canonical JSON findings into native table rows and details.

    Source spans remain explicitly labelled UTF-8 byte offsets. They are never
    treated as character indexes; source navigation needs a separate byte-to-
    display-position mapping against the exact source snapshot.
    """
    summary = report["summary"]
    diagnostics = report["diagnostics"]
    summary_text = (
        f"Lint completed: {summary['errors']} error(s), "
        f"{summary['warnings']} warning(s), {summary['notes']} note(s), "
        f"{summary['excluded']} excluded finding(s), "
        f"{len(diagnostics)} total diagnostic(s)."
    )
    rows = []
    details = []
    navigation = []

    for diagnostic in diagnostics:
        if not isinstance(diagnostic, dict):
            raise ValueError("The Clippy report contains a malformed diagnostic entry.")
        code = str(diagnostic.get("code") or "UNKNOWN")
        severity = str(diagnostic.get("severity") or "unknown").upper()
        message = str(diagnostic.get("message") or "")
        sheet_path = str(diagnostic.get("sheet_path") or "")
        excluded = bool(diagnostic.get("excluded"))
        rows.append([severity, code, message, sheet_path, "Yes" if excluded else "No"])

        lines = [f"{severity} {code}", message]
        explanation = diagnostic.get("explanation")
        help_text = diagnostic.get("help")
        source = diagnostic.get("source")
        span = diagnostic.get("span")
        location = diagnostic.get("schematic_location")
        related = diagnostic.get("related")

        if explanation:
            lines.extend(["", "Explanation:", str(explanation)])
        if help_text:
            lines.extend(["", "Suggested help:", str(help_text)])
        if source:
            lines.extend(["", f"Source: {source}"])
        if sheet_path:
            lines.append(f"Sheet instance: {sheet_path}")
        if isinstance(span, dict):
            byte_start = span.get("start")
            byte_end = span.get("end")
            if (
                isinstance(byte_start, int)
                and isinstance(byte_end, int)
                and byte_start >= 0
                and byte_end >= byte_start
            ):
                lines.append(
                    f"Source span (half-open UTF-8 byte offsets): [{byte_start}, {byte_end})"
                )
        if isinstance(location, dict):
            x_mm = location.get("x_mm")
            y_mm = location.get("y_mm")
            if isinstance(x_mm, (int, float)) and isinstance(y_mm, (int, float)):
                lines.append(f"Schematic location: X {x_mm:g} mm, Y {y_mm:g} mm")
        diagnostic_navigation = []
        if isinstance(related, list) and related:
            lines.extend(["", "Related items:"])
            for item in related:
                if not isinstance(item, dict):
                    continue
                description = str(item.get("description") or "Related item")
                uuid = item.get("uuid")
                related_text = f"- {description}"
                if uuid:
                    related_text += f" (UUID {uuid})"
                    if isinstance(uuid, str) and uuid and sheet_path:
                        diagnostic_navigation.append([description, uuid, sheet_path])
                related_location = item.get("location")
                if isinstance(related_location, dict):
                    x_mm = related_location.get("x_mm")
                    y_mm = related_location.get("y_mm")
                    if isinstance(x_mm, (int, float)) and isinstance(y_mm, (int, float)):
                        related_text += f" at X {x_mm:g} mm, Y {y_mm:g} mm"
                lines.append(related_text)
        if excluded:
            lines.extend(["", "This finding is marked excluded by KiCad or project configuration."])
        details.append("\n".join(lines))
        navigation.append(diagnostic_navigation)

    return summary_text, rows, details, navigation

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
                summary_text, rows, details, navigation = _format_report(report)
                _ui.render_report(summary_text, rows, details, worker["document_uuid"], navigation)
                _ui.status(summary_text)
        except Exception as error:  # noqa: BLE001 - surface malformed results without breaking timer delivery.
            _LOG.exception("Could not consume KiCad Clippy worker result")
            if _ui is not None:
                _ui.notify(str(error), True)
        finally:
            worker["directory"].cleanup()

    _workers.extend(pending)
    if _ui is not None:
        _ui.set_busy(bool(pending))
        if pending:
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
