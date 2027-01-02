"""Per-editor Python entry for the KUA-native KiCad Clippy extension.

Visible UI and background Rust execution are owned by the native C++ binding.
Python keeps only copied document identity and validates the Rust JSON hand-off.
"""

from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path

import kua

_LOG = logging.getLogger(__name__)
_native = None
_ui = None
_active_lint = None
_RESULT_LIMIT_BYTES = 9 * 1024 * 1024
_SOURCE_POSITION_LIMIT_BYTES = 16 * 1024 * 1024
_LIVE_SMOKE_ENV = "KICAD_CLIPPY_LIVE_SMOKE"
_LIVE_REPORT_PATH_ENV = "KICAD_CLIPPY_LIVE_REPORT_PATH"
_LIVE_SMOKE_RETRY_INTERVAL_MS = 250
_LIVE_SMOKE_RETRY_LIMIT = 480
_live_smoke_retry_attempts = 0
_live_smoke_waiting_for_load_progress = False


def _live_smoke_enabled():
    """Return whether the opt-in exact-KiCad integration probe is active."""
    return os.environ.get(_LIVE_SMOKE_ENV) == "1"


def _live_smoke_log(message):
    """Emit a machine-readable breadcrumb only during the opt-in live smoke."""
    if not _live_smoke_enabled():
        return
    try:
        kua.host.core().log(1, f"KiCad Clippy live smoke: {message}")
    except Exception:  # noqa: BLE001 - smoke breadcrumbs must not alter extension lifecycle.
        _LOG.exception("Could not emit a live Eeschema smoke breadcrumb")


def _persist_live_smoke_report(report):
    """Atomically save the exact Rust report for the opt-in CLI parity check."""
    if not _live_smoke_enabled():
        return
    report_path = os.environ.get(_LIVE_REPORT_PATH_ENV)
    if not report_path:
        return
    target = Path(report_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.tmp")
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary.replace(target)


def initialize(native):
    """Retain this interpreter's native binding before editor notifications."""
    global _native
    _native = native
    _live_smoke_log("extension initialized")


def _kua_live_smoke_ui_state():
    """Read KUA's real-editor acceptance marker before opening Clippy's diagnostics pane."""
    log_path = os.environ.get("KUA_SMOKE_LOG")
    if not log_path:
        return "ready"
    try:
        content = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "waiting"
    if "native-ui-failed|editor=1|" in content:
        return "failed"
    if "native-ui-ready|editor=1|" in content:
        return "ready"
    return "waiting"


def _try_start_live_smoke_lint():
    """Wait for KiCad document loading and KUA UI acceptance before starting lint."""
    global _live_smoke_retry_attempts, _live_smoke_waiting_for_load_progress
    if not _live_smoke_enabled() or _ui is None:
        return

    if _ui.defer_until_load_progress_closed():
        if not _live_smoke_waiting_for_load_progress:
            _live_smoke_log("waiting for KiCad load progress dialog to close")
        _live_smoke_waiting_for_load_progress = True
        return
    if _live_smoke_waiting_for_load_progress:
        _live_smoke_log("KiCad load progress dialog closed; waiting for KUA native UI smoke")
    _live_smoke_waiting_for_load_progress = False

    kua_ui_state = _kua_live_smoke_ui_state()
    if kua_ui_state == "failed":
        _live_smoke_log("KUA native UI smoke failed; not starting auto-lint")
        return
    if kua_ui_state != "ready":
        if _live_smoke_retry_attempts >= _LIVE_SMOKE_RETRY_LIMIT:
            _live_smoke_log("KUA native UI smoke did not reach ready state before the auto-lint deadline")
            return
        _live_smoke_retry_attempts += 1
        if _live_smoke_retry_attempts == 1 or _live_smoke_retry_attempts % 20 == 0:
            _live_smoke_log(
                f"waiting for KUA native UI smoke completion attempt={_live_smoke_retry_attempts}"
            )
        _ui.schedule(1000)
        return
    _live_smoke_retry_attempts = 0
    # In live acceptance KUA's own UI/input probe runs first. Registering Clippy
    # earlier would change the shared wx handler order before its right-click test.
    _ui.activate_canvas_input()

    try:
        editor = kua.current_editor
        path_text = _ui.root_schematic_path()
        path = Path(path_text) if path_text else None
        ready = (
            editor is not None
            and editor.kind() == kua.EditorKind.schematic
            and bool(editor.document_uuid())
            and not editor.modified()
            and path is not None
            and path.is_absolute()
            and path.suffix == ".kicad_sch"
            and path.is_file()
        )
    except Exception:  # noqa: BLE001 - KUA document capabilities may be unavailable while the file is opening.
        ready = False

    if not ready:
        if _live_smoke_retry_attempts >= _LIVE_SMOKE_RETRY_LIMIT:
            _live_smoke_log(
                "lint start failed: Eeschema did not publish a saved root schematic "
                f"within {_LIVE_SMOKE_RETRY_LIMIT * _LIVE_SMOKE_RETRY_INTERVAL_MS} ms"
            )
            return
        _live_smoke_retry_attempts += 1
        if _live_smoke_retry_attempts == 1 or _live_smoke_retry_attempts % 40 == 0:
            _live_smoke_log(
                f"waiting for saved root schematic attempt={_live_smoke_retry_attempts}"
            )
        _ui.schedule(_LIVE_SMOKE_RETRY_INTERVAL_MS)
        return

    _live_smoke_retry_attempts = 0
    _live_smoke_log("root schematic ready; starting auto-lint")
    _start_lint('{"skip_erc":true}')


def on_editor_created():
    """Install the Clippy menu only in Eeschema."""
    global _ui
    editor = kua.current_editor
    if editor is None or editor.kind() != kua.EditorKind.schematic:
        return
    _ui = _native.Editor(on_command)
    _live_smoke_log("Eeschema native menu ready")
    if _live_smoke_enabled():
        try:
            _try_start_live_smoke_lint()
        except Exception as error:  # noqa: BLE001 - keep the editor session alive on smoke startup errors.
            _live_smoke_log(f"lint start failed: {error}")
    else:
        _ui.activate_canvas_input()


def on_command(action, value):
    """Handle native menu, deferred smoke and Rust-result events."""
    if action == "lint_complete":
        _consume_lint_result(value)
        return
    if action == "scheduled":
        try:
            _try_start_live_smoke_lint()
        except Exception as error:  # noqa: BLE001 - contain deferred smoke errors in the editor process.
            _live_smoke_log(f"lint start failed: {error}")
        return
    if action != "lint" or _ui is None:
        return
    try:
        _start_lint(value or "{}")
    except Exception as error:  # noqa: BLE001 - contain failures at the native UI boundary.
        _LOG.exception("Could not start KiCad Clippy")
        if _ui is not None:
            _ui.notify(str(error), True)


def _build_lint_request(schematic_path, options_json="{}"):
    """Validate native dialog values and build the canonical Rust request."""
    if not isinstance(options_json, str):
        raise ValueError("KiCad Clippy options must be a JSON string.")
    try:
        options = json.loads(options_json or "{}")
    except json.JSONDecodeError as error:
        raise ValueError(f"KiCad Clippy options are not valid JSON: {error}") from error
    if not isinstance(options, dict):
        raise ValueError("KiCad Clippy options must be a JSON object.")

    allowed = {"skip_erc", "strict", "kicad_cli", "project", "profile", "policy", "board"}
    unknown = sorted(set(options) - allowed)
    if unknown:
        raise ValueError(f"Unknown KiCad Clippy option(s): {', '.join(unknown)}")

    skip_erc = options.get("skip_erc", False)
    strict = options.get("strict", False)
    if type(skip_erc) is not bool:
        raise ValueError("skip_erc must be a boolean.")
    if type(strict) is not bool:
        raise ValueError("strict must be a boolean.")

    request = {"schematic": str(schematic_path), "skip_erc": skip_erc}
    for key in ("kicad_cli", "project", "profile", "policy", "board"):
        value = options.get(key, "")
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"{key} must be a path or command string.")
        value = value.strip()
        if value:
            request[key] = value

    if strict and "profile" not in request:
        raise ValueError("Strict profile validation requires a component-intent profile.")
    if "board" in request and "profile" not in request:
        raise ValueError("Board checks require a component-intent profile.")
    if strict:
        request["strict"] = True
    return request


def _start_lint(options_json="{}"):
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
    request = _build_lint_request(str(schematic), options_json)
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


def _read_snapshot_source(snapshot):
    """Read the root schematic bytes only while its lint-start snapshot still matches."""
    path = Path(snapshot["path"])
    try:
        before = path.stat()
        if (
            before.st_size != snapshot["source_size"]
            or before.st_mtime_ns != snapshot["source_mtime_ns"]
            or before.st_size > _SOURCE_POSITION_LIMIT_BYTES
        ):
            return None
        source_bytes = path.read_bytes()
        after = path.stat()
        if (
            len(source_bytes) != snapshot["source_size"]
            or after.st_size != snapshot["source_size"]
            or after.st_mtime_ns != snapshot["source_mtime_ns"]
        ):
            return None
        return source_bytes
    except OSError:
        return None


def _byte_offset_to_line_column(source_bytes, byte_offset):
    """Map a UTF-8 byte boundary to a 1-based line and Unicode-code-point column."""
    if type(byte_offset) is not int or byte_offset < 0 or byte_offset > len(source_bytes):
        return None
    try:
        prefix = source_bytes[:byte_offset].decode("utf-8")
    except UnicodeDecodeError:
        # A byte offset in the middle of a multibyte character has no display column.
        return None
    normalized = prefix.replace("\r\n", "\n").replace("\r", "\n")
    line = normalized.count("\n") + 1
    column = len(normalized.rsplit("\n", 1)[-1]) + 1
    return line, column


def _is_root_source(diagnostic_source, report, root_source_path):
    """Only map spans from the exact root source whose bytes were snapshotted."""
    candidate = diagnostic_source or report.get("schematic")
    if not isinstance(candidate, str) or not candidate:
        return False
    try:
        return Path(candidate).resolve() == Path(root_source_path).resolve()
    except OSError:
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


def _format_report(report, root_source_path=None, root_source_bytes=None):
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
                type(byte_start) is int
                and type(byte_end) is int
                and byte_start >= 0
                and byte_end >= byte_start
            ):
                lines.append(
                    f"Source span (half-open UTF-8 byte offsets): [{byte_start}, {byte_end})"
                )
                if (
                    root_source_path
                    and root_source_bytes is not None
                    and _is_root_source(source, report, root_source_path)
                ):
                    start_position = _byte_offset_to_line_column(root_source_bytes, byte_start)
                    end_position = _byte_offset_to_line_column(root_source_bytes, byte_end)
                    if start_position and end_position:
                        lines.append(
                            "Source position (1-based line:Unicode-code-point column): "
                            f"{start_position[0]}:{start_position[1]} to "
                            f"{end_position[0]}:{end_position[1]}"
                        )
        diagnostic_point = _finite_mm(location)
        if diagnostic_point:
            lines.append(f"Schematic location: X {diagnostic_point[0]:g} mm, Y {diagnostic_point[1]:g} mm")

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
                if related_point:
                    related_text += f" at X {related_point[0]:g} mm, Y {related_point[1]:g} mm"
                lines.append(related_text)

                if uuid or related_point:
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

        # Preserve the diagnostic-level point when related UUID entries have
        # no coordinate. KUA may not resolve a UUID to a usable native box;
        # the concrete rule location is then the safe fallback marker.
        has_related_coordinate = any(mark[9] and mark[10] for mark in diagnostic_marks)
        if diagnostic_point and not has_related_coordinate:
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
        marks.extend(diagnostic_marks)

    return summary_text, rows, details, marks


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
        root_source_bytes = _read_snapshot_source(snapshot)
        if not _same_document(snapshot):
            _LOG.info("Discarding Rust lint results because the source changed while resolving byte-span positions")
            return
        summary_text, rows, details, marks = _format_report(
            report,
            root_source_path=snapshot["path"],
            root_source_bytes=root_source_bytes,
        )
        if not _same_document(snapshot):
            _LOG.info("Discarding Rust lint results because the source changed while formatting details")
            return
        if _ui is not None:
            overlay_count = _ui.render_report(
                summary_text, rows, details, snapshot["document_uuid"], marks
            )
            _ui.status(summary_text)
            if _live_smoke_enabled():
                _persist_live_smoke_report(report)
                _live_smoke_log(
                    f"lint complete diagnostics={len(report['diagnostics'])} "
                    f"overlay_marks={overlay_count}"
                )
    except Exception as error:  # noqa: BLE001 - contain malformed library replies at the native boundary.
        _LOG.exception("Could not consume Rust lint library response")
        if _ui is not None:
            _ui.notify(str(error), True)


def on_editor_reset():
    """Release editor UI and invalidate any pending result callback."""
    global _ui, _active_lint, _live_smoke_retry_attempts, _live_smoke_waiting_for_load_progress
    _active_lint = None
    _live_smoke_retry_attempts = 0
    _live_smoke_waiting_for_load_progress = False
    if _ui is not None:
        _ui.close()
        _ui = None


def shutdown():
    """Make final teardown idempotent after editor reset."""
    on_editor_reset()
    _live_smoke_log("shutdown")
