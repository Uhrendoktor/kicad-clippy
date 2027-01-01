"""Per-editor Python entry for the KUA-native KiCad Clippy extension.

Visible UI and background Rust execution are owned by the native C++ binding.
Python keeps only copied document identity and validates the Rust JSON hand-off.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import kua

_LOG = logging.getLogger(__name__)
_native = None
_ui = None
_active_lint = None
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
    """Handle native menu and Rust-result events in the owning editor interpreter."""
    if action == "lint_complete":
        _consume_lint_result(value)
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
    """Call the linked Rust library for the current saved root schematic."""
    global _active_lint
    editor = kua.current_editor
    if editor is None or editor.kind() != kua.EditorKind.schematic:
        raise RuntimeError("The active editor is not Eeschema.")
    if _active_lint is not None:
        raise RuntimeError("KiCad Clippy is already linting this schematic.")

    path_text = _ui.root_schematic_path()
    if not path_text:
        raise ValueError("Save the root schematic before running KiCad Clippy.")
    if editor.modified():
        raise ValueError("The schematic has unsaved changes. Save it before running KiCad Clippy.")

    schematic = Path(path_text)
    if not schematic.is_absolute() or schematic.suffix != ".kicad_sch" or not schematic.is_file():
        raise ValueError("KUA did not provide an existing absolute root .kicad_sch path.")

    document_uuid = editor.document_uuid()
    if not document_uuid:
        raise RuntimeError("KUA could not provide the root schematic document UUID.")
    sheet_path = editor.sheet_path()
    source_stat = schematic.stat()

    snapshot = {
        "path": str(schematic),
        "document_uuid": str(document_uuid),
        "sheet_path": str(sheet_path or ""),
        "source_size": source_stat.st_size,
        "source_mtime_ns": source_stat.st_mtime_ns,
    }
    request = {
        "schematic": str(schematic),
        "skip_erc": False,
    }
    request_json = json.dumps(request, ensure_ascii=False, separators=(",", ":"))

    # Store a value-only identity snapshot before starting the native thread.
    _active_lint = snapshot
    try:
        _ui.status("KiCad Clippy is linting the root schematic with the linked Rust library…")
        _ui.start_lint(request_json)
    except Exception:
        _active_lint = None
        raise


def _same_document(snapshot):
    """Reject late results when the active editor or root source snapshot changed."""
    try:
        editor = kua.current_editor
        if (
            editor is None
            or editor.kind() != kua.EditorKind.schematic
            or editor.modified()
            or _ui is None
            or _ui.root_schematic_path() != snapshot["path"]
            or editor.document_uuid() != snapshot["document_uuid"]
        ):
            return False

        source_stat = Path(snapshot["path"]).stat()
        return (
            source_stat.st_size == snapshot["source_size"]
            and source_stat.st_mtime_ns == snapshot["source_mtime_ns"]
        )
    except Exception:  # noqa: BLE001 - stale editor contexts are not actionable.
        return False


def _finite_mm(location):
    """Return a finite millimetre coordinate pair, or None for absent/invalid data."""
    if not isinstance(location, dict):
        return None
    x_mm = location.get("x_mm")
    y_mm = location.get("y_mm")
    if (
        isinstance(x_mm, bool)
        or isinstance(y_mm, bool)
        or not isinstance(x_mm, (int, float))
        or not isinstance(y_mm, (int, float))
        or not math.isfinite(float(x_mm))
        or not math.isfinite(float(y_mm))
    ):
        return None
    return float(x_mm), float(y_mm)


def _format_report(report):
    """Convert the JSON report into native rows, detail text and overlay candidates.

    Source spans remain explicitly labelled UTF-8 byte offsets. Overlay
    candidates retain millimetre source coordinates and optional item UUIDs;
    the native layer resolves UUID geometry through the exact KUA sheet scope.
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
    marks = []

    for diagnostic_index, diagnostic in enumerate(diagnostics):
        if not isinstance(diagnostic, dict):
            raise ValueError("The Clippy report contains a malformed diagnostic entry.")
        code = str(diagnostic.get("code") or "UNKNOWN")
        severity = str(diagnostic.get("severity") or "unknown").upper()
        message = str(diagnostic.get("message") or "")
        sheet_path = str(diagnostic.get("sheet_path") or "")
        excluded = bool(diagnostic.get("excluded"))
        rows.append([severity, code, message, sheet_path, "Yes" if excluded else "No"])

        lines = [f"{severity} {code}", message]
        explanation = str(diagnostic.get("explanation") or "")
        help_text = str(diagnostic.get("help") or "")
        source = diagnostic.get("source")
        span = diagnostic.get("span")
        location = diagnostic.get("schematic_location")
        related = diagnostic.get("related")

        if explanation:
            lines.extend(["", "Explanation:", explanation])
        if help_text:
            lines.extend(["", "Suggested help:", help_text])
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
        diagnostic_point = _finite_mm(location)
        if diagnostic_point:
            lines.append(f"Schematic location: X {diagnostic_point[0]:g} mm, Y {diagnostic_point[1]:g} mm")

        diagnostic_navigation = []
        diagnostic_marks = []
        if isinstance(related, list) and related:
            lines.extend(["", "Related items:"])
            for item in related:
                if not isinstance(item, dict):
                    continue
                description = str(item.get("description") or "Related item")
                uuid = item.get("uuid")
                uuid = uuid if isinstance(uuid, str) and uuid else ""
                related_point = _finite_mm(item.get("location"))
                related_text = f"- {description}"
                if uuid:
                    related_text += f" (UUID {uuid})"
                    if sheet_path:
                        diagnostic_navigation.append([description, uuid, sheet_path])
                if related_point:
                    related_text += f" at X {related_point[0]:g} mm, Y {related_point[1]:g} mm"
                lines.append(related_text)

                if sheet_path and (uuid or related_point):
                    diagnostic_marks.append([
                        str(diagnostic_index),
                        severity,
                        code,
                        message,
                        explanation,
                        help_text,
                        sheet_path,
                        "1" if excluded else "0",
                        uuid,
                        "" if related_point is None else format(related_point[0], ".12g"),
                        "" if related_point is None else format(related_point[1], ".12g"),
                        description,
                    ])

        # A rule-level location is useful when there is no related item
        # geometry. Never infer a sheet path for a diagnostic that omitted one.
        if not diagnostic_marks and sheet_path and diagnostic_point:
            diagnostic_marks.append([
                str(diagnostic_index),
                severity,
                code,
                message,
                explanation,
                help_text,
                sheet_path,
                "1" if excluded else "0",
                "",
                format(diagnostic_point[0], ".12g"),
                format(diagnostic_point[1], ".12g"),
                "",
            ])

        if excluded:
            lines.extend(["", "This finding is marked excluded by KiCad or project configuration."])
        details.append("\n".join(lines))
        navigation.append(diagnostic_navigation)
        marks.extend(diagnostic_marks)

    return summary_text, rows, details, navigation, marks


def _consume_lint_result(response_text):
    """Validate a Rust FFI response and publish only results for the same source snapshot."""
    global _active_lint
    snapshot = _active_lint
    _active_lint = None
    if not isinstance(response_text, str):
        if _ui is not None:
            _ui.notify("The Rust lint library returned a non-text response.", True)
        return
    if len(response_text.encode("utf-8")) > _RESULT_LIMIT_BYTES:
        if _ui is not None:
            _ui.notify("The Rust lint response exceeded the native UI size limit.", True)
        return

    try:
        envelope = json.loads(response_text)
        if not isinstance(envelope, dict):
            raise ValueError("The Rust lint library returned a non-object response.")
        if envelope.get("ok") is not True:
            raise RuntimeError(str(envelope.get("error") or "The Rust lint library reported an error."))
        report = envelope.get("report")
        if not isinstance(report, dict) or report.get("schema_version") != "1":
            raise ValueError("The Rust library returned an unsupported Clippy JSON report.")
        if snapshot is None or not _same_document(snapshot):
            _LOG.info("Discarding Rust lint results for a document/source snapshot that is no longer active")
            return
        summary_text, rows, details, navigation, marks = _format_report(report)
        if _ui is not None:
            _ui.render_report(
                summary_text, rows, details, snapshot["document_uuid"], navigation, marks
            )
            _ui.status(summary_text)
    except Exception as error:  # noqa: BLE001 - contain malformed library replies at the native boundary.
        _LOG.exception("Could not consume Rust lint library response")
        if _ui is not None:
            _ui.notify(str(error), True)


def on_editor_reset():
    """Release editor UI and invalidate any pending result callback."""
    global _ui, _active_lint
    _active_lint = None
    if _ui is not None:
        _ui.close()
        _ui = None


def shutdown():
    """Make final teardown idempotent after editor reset."""
    on_editor_reset()
