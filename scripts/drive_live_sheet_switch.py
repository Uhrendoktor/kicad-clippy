#!/usr/bin/env python3
"""Drive a real Eeschema root -> child -> root transition while Clippy overlays are visible."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

SCOPE_MARKER = "KICAD_CLIPPY_SCOPE|"
LINT_MARKER = "KiCad Clippy live smoke: lint complete diagnostics="


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def fields_after(line: str, marker: str) -> dict[str, str]:
    offset = line.find(marker)
    if offset < 0:
        return {}
    result: dict[str, str] = {}
    for part in line[offset + len(marker):].strip().split("|"):
        if "=" in part:
            key, value = part.split("=", 1)
            result[key] = value
    return result


def wait_until(predicate, description: str, timeout: float, runner=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        if runner is not None and runner.poll() is not None:
            raise RuntimeError(f"KUA smoke runner exited early ({runner.returncode}) waiting for {description}")
        time.sleep(0.1)
    raise RuntimeError(f"Timed out after {timeout:.1f}s waiting for {description}")


def xdotool(*args: str) -> str:
    result = subprocess.run(
        ["xdotool", *args], check=True, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    return result.stdout.strip()


def visible_window_ids() -> list[str]:
    """Collect mapped top-level windows by both WM_NAME and WM_CLASS."""
    windows: set[str] = set()
    for selector in ("--name", "--class"):
        try:
            windows.update(xdotool("search", "--onlyvisible", selector, ".*").splitlines())
        except subprocess.CalledProcessError:
            continue
    return sorted(windows)


def visible_window_snapshot() -> list[str]:
    """Return diagnostic descriptions of currently mapped X11 windows."""
    descriptions = []
    for window in visible_window_ids():
        try:
            title = xdotool("getwindowname", window)
            cls = xdotool("getwindowclassname", window)
            geometry = xdotool("getwindowgeometry", "--shell", window).replace("\n", ",")
        except subprocess.CalledProcessError:
            continue
        descriptions.append(f"id={window}|title={title!r}|class={cls!r}|{geometry}")
    return descriptions


def find_editor_window() -> str | None:
    """Find a visible Eeschema window using either its title, class, or client size."""
    candidates = []
    for window in visible_window_ids():
        try:
            title = xdotool("getwindowname", window)
            cls = xdotool("getwindowclassname", window)
            geometry = xdotool("getwindowgeometry", "--shell", window)
        except subprocess.CalledProcessError:
            continue
        identity = f"{title} {cls}".lower()
        score = 0
        if "clippy_live_sheet_switch" in identity:
            score += 140
        if "issue10926_1" in identity:
            score += 100
        if "eeschema" in identity:
            score += 80
        if "schematic" in identity:
            score += 60
        if "kicad" in identity:
            score += 20
        dims = {}
        for line in geometry.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                dims[key] = value
        area = int(dims.get("WIDTH", "0")) * int(dims.get("HEIGHT", "0"))
        if score or area >= 800 * 600:
            candidates.append((score * 10_000_000 + area, window, title))
    if not candidates:
        return None
    _, window, title = max(candidates)
    print(f"Eeschema X11 window: id={window} title={title!r}")
    return window


def find_target(extension_log: Path):
    content = read_text(extension_log)
    failed = "sheet-switch-target-failed|editor=1|"
    if failed in content:
        line = next(line for line in content.splitlines() if failed in line)
        raise RuntimeError(f"KUA could not compute sheet click coordinates: {line}")
    marker = "sheet-switch-target-ready|editor=1|"
    for line in content.splitlines():
        if marker not in line:
            continue
        values = fields_after(line, marker)
        try:
            x, y = int(values["x"]), int(values["y"])
            child_path, root_path = values["child_path"], values["root_path"]
        except (KeyError, ValueError) as error:
            raise RuntimeError(f"Malformed KUA sheet target record: {line}") from error
        if not (0 <= x < 1920 and 0 <= y < 1080):
            raise RuntimeError(f"KUA returned off-screen sheet target ({x}, {y}): {line}")
        if not root_path or not child_path.startswith(root_path + "/"):
            raise RuntimeError(f"Child path is not a direct descendant of root path: {line}")
        return {"x": x, "y": y, "child_path": child_path, "root_path": root_path, "line": line}
    return None


def lint_has_overlay(process_log: Path) -> bool:
    for line in read_text(process_log).splitlines():
        if LINT_MARKER not in line:
            continue
        match = re.search(r"diagnostics=(\d+)\s+overlay_marks=(\d+)", line)
        if match and int(match.group(1)) > 0 and int(match.group(2)) > 0:
            return True
    return False


def scope_rebuild(process_log: Path, sheet_path: str, count: int):
    for line in read_text(process_log).splitlines():
        values = fields_after(line, SCOPE_MARKER)
        if values.get("action") == "rebuild" and values.get("sheet_path") == sheet_path:
            if values.get("overlay_marks") == str(count):
                return line
    return None


def terminate_runner(process):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGINT)
        process.wait(timeout=8)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=4)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner-python", type=Path, required=True)
    parser.add_argument("--runner-script", type=Path, required=True)
    parser.add_argument("--eeschema-install-dir", type=Path, required=True)
    parser.add_argument("--pcbnew-install-dir", type=Path, required=True)
    parser.add_argument("--proxy-dir", type=Path, required=True)
    parser.add_argument("--smoke-extension", type=Path, required=True)
    parser.add_argument("--eeschema", type=Path, required=True)
    parser.add_argument("--pcbnew", type=Path, required=True)
    parser.add_argument("--diagnostics-dir", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=45.0)
    args = parser.parse_args()

    if not os.environ.get("DISPLAY"):
        raise RuntimeError("Requires the X11 DISPLAY supplied by xvfb-run.")
    try:
        subprocess.run(["xdotool", "version"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (FileNotFoundError, subprocess.CalledProcessError) as error:
        raise RuntimeError("xdotool is required for native Eeschema mouse/keyboard input.") from error

    diagnostics = args.diagnostics_dir.resolve()
    diagnostics.mkdir(parents=True, exist_ok=True)
    ui_fixture = diagnostics / "sheet-switch-fixture" / "clippy_live_sheet_switch.kicad_sch"
    prepare_script = Path.cwd() / "scripts" / "prepare_live_sheet_switch_fixture.py"
    subprocess.run(
        [sys.executable, str(prepare_script), "--minimal-output", str(ui_fixture)], check=True
    )
    if not ui_fixture.is_file():
        raise RuntimeError(f"Minimal live Eeschema fixture was not created: {ui_fixture}")
    runner_log = diagnostics / "sheet-switch-runner.log"
    extension_log = diagnostics / "eeschema-extension.log"
    process_log = diagnostics / "eeschema-process.log"

    runner_command = [
        str(args.runner_python.absolute()), str(args.runner_script.resolve()),
        "--eeschema-install-dir", str(args.eeschema_install_dir.resolve()),
        "--pcbnew-install-dir", str(args.pcbnew_install_dir.resolve()),
        "--proxy-dir", str(args.proxy_dir.resolve()),
        "--smoke-extension", str(args.smoke_extension.resolve()),
        "--eeschema", str(args.eeschema.resolve()),
        "--pcbnew", str(args.pcbnew.resolve()),
        "--eeschema-arg", str(ui_fixture),
        "--diagnostics-dir", str(diagnostics),
        "--timeout", "180",
        "--graceful-exit",
        "--shutdown-timeout", "90",
        "--allow-existing-extensions",
    ]
    environment = os.environ.copy()
    environment["KUA_SMOKE_SHEET_SWITCH_ONLY"] = "1"

    with runner_log.open("w", encoding="utf-8") as output:
        runner = subprocess.Popen(
            runner_command, cwd=Path.cwd(), env=environment,
            stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            def target_and_lint_ready():
                target = find_target(extension_log)
                return target if target and lint_has_overlay(process_log) else None

            target = wait_until(
                target_and_lint_ready,
                "KUA sheet click coordinates and a non-empty Clippy root overlay",
                args.timeout, runner,
            )
            print(target["line"])
            window = wait_until(
                find_editor_window,
                "visible Eeschema X11 window",
                min(args.timeout, 20.0),
                runner,
            )
            xdotool("windowfocus", "--sync", window)
            xdotool(
                "mousemove", "--sync", str(target["x"]), str(target["y"]),
                "click", "--repeat", "2", "--delay", "120", "1",
            )
            print(f"Sent native double-click to sheet symbol at ({target['x']}, {target['y']}).")

            child_line = wait_until(
                lambda: scope_rebuild(process_log, target["child_path"], 0),
                "child sheet path with zero Clippy overlay hits",
                min(args.timeout, 15.0), runner,
            )
            print(f"Observed child sheet: {child_line}")
            time.sleep(0.4)
            xdotool("key", "--clearmodifiers", "alt+Up")
            root_line = wait_until(
                lambda: scope_rebuild(process_log, target["root_path"], 1),
                "root sheet path with one restored Clippy overlay hit",
                min(args.timeout, 15.0), runner,
            )
            print(f"Observed return to root: {root_line}")

            try:
                result = runner.wait(timeout=100.0)
            except subprocess.TimeoutExpired as error:
                raise RuntimeError("KUA runner did not complete its graceful close.") from error
            if result != 0:
                raise RuntimeError(f"KUA smoke runner exited with status {result}.")
        except Exception as error:
            terminate_runner(runner)
            raise RuntimeError(
                f"{error}\nVisible X11 windows:\n{chr(10).join(visible_window_snapshot())}\n"
                f"Runner log:\n{read_text(runner_log)[-8000:]}\n"
                f"KUA extension log:\n{read_text(extension_log)[-12000:]}\n"
                f"Eeschema process log:\n{read_text(process_log)[-16000:]}"
            ) from error

    print("PASS: Eeschema root -> child -> root; Clippy overlay hit count 1 -> 0 -> 1.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
