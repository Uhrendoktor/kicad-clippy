#!/usr/bin/env python3
"""Prune abandoned branches and old/obsolete GitHub Actions runs safely."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

OWNER, REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "/").split("/", 1)
FULL_NAME = f"{OWNER}/{REPOSITORY}"
PAGE_SIZE = 100
MAX_RESULTS_PER_QUERY = 1000
KEEP_UNREFERENCED_BRANCHES = 5
KEEP_COMPLETED_RUNS_PER_WORKFLOW = 50
DEFAULT_MAX_RUN_DELETIONS = 200
MAX_DELETE_WORKERS = 2
PRESERVED_BRANCHES = {"main", "master", "gh-pages", "docs/previews", "docs/screenshots"}
PRESERVED_PREFIXES = ("release/", "simulation-evidence/")
ACTIVE_STATUSES = ("in_progress", "queued")


class CleanupError(RuntimeError):
    """Raised when an inventory or API operation cannot be verified."""


def api(method: str, path: str):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise CleanupError("GH_TOKEN/GITHUB_TOKEN is unavailable")
    request = urllib.request.Request(
        "https://api.github.com/" + path.lstrip("/"),
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "User-Agent": "Uhrendoktor-repository-maintenance",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            payload = response.read()
            if not payload:
                return None
            return json.loads(payload)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise CleanupError(f"{method} {path}: HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise CleanupError(f"{method} {path}: {exc}") from exc


def paginate(path: str, collection_key: str | None = None):
    items = []
    page = 1
    while True:
        separator = "&" if "?" in path else "?"
        payload = api("GET", f"{path}{separator}per_page={PAGE_SIZE}&page={page}")
        values = payload.get(collection_key) if collection_key else payload
        if not isinstance(values, list):
            raise CleanupError(f"{path}: expected a list response")
        items.extend(values)
        if len(values) < PAGE_SIZE:
            return items
        page += 1
        if page > 100:
            raise CleanupError(f"{path}: pagination exceeded 10,000 records")


def timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def timestamp_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def completed_runs_for_range(start: datetime, end: datetime, depth: int = 0):
    """Enumerate every completed run, recursively splitting UTC time windows below the API cap."""
    if depth > 32:
        raise CleanupError(f"Actions run inventory split too deeply for {start}..{end}")
    start_text, end_text = timestamp_text(start), timestamp_text(end)
    query = (
        f"repos/{FULL_NAME}/actions/runs?status=completed"
        f"&created={start_text}..{end_text}"
    )
    first = api("GET", f"{query}&per_page=1&page=1")
    if not isinstance(first, dict) or not isinstance(first.get("total_count"), int):
        raise CleanupError(f"GitHub returned an invalid run count for {start_text}..{end_text}")
    total = first["total_count"]
    if total == 0:
        return []
    if total > MAX_RESULTS_PER_QUERY:
        span_seconds = int((end - start).total_seconds())
        if span_seconds <= 1:
            raise CleanupError(
                f"{total} completed runs fall within {start_text}..{end_text}; "
                "API cap prevents complete enumeration"
            )
        midpoint = start + timedelta(seconds=span_seconds // 2)
        return completed_runs_for_range(start, midpoint, depth + 1) + completed_runs_for_range(
            midpoint + timedelta(seconds=1), end, depth + 1
        )

    collected = []
    page = 1
    while len(collected) < total:
        payload = api("GET", f"{query}&per_page={PAGE_SIZE}&page={page}")
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list):
            raise CleanupError(f"GitHub returned an invalid run page for {start_text}..{end_text}")
        collected.extend(runs)
        if len(runs) < PAGE_SIZE:
            break
        page += 1
    by_id = {run.get("id"): run for run in collected if isinstance(run.get("id"), int)}
    if len(by_id) != total:
        raise CleanupError(
            f"Incomplete completed-run inventory for {start_text}..{end_text}: "
            f"expected {total}, received {len(by_id)}"
        )
    return list(by_id.values())


def active_run_refs():
    heads, shas = set(), set()
    for status in ACTIVE_STATUSES:
        runs = paginate(f"repos/{FULL_NAME}/actions/runs?status={status}", "workflow_runs")
        for run in runs:
            if isinstance(run.get("head_branch"), str):
                heads.add(run["head_branch"])
            if isinstance(run.get("head_sha"), str):
                shas.add(run["head_sha"])
    return heads, shas


def current_workflow_paths():
    payload = api("GET", f"repos/{FULL_NAME}/contents/.github/workflows")
    if not isinstance(payload, list):
        raise CleanupError("Cannot verify current .github/workflows inventory")
    return {
        item["path"]
        for item in payload
        if item.get("type") == "file"
        and isinstance(item.get("path"), str)
        and item["path"].endswith((".yml", ".yaml"))
    }


def branch_inventory(open_heads: set[str], open_bases: set[str], active_heads: set[str], dry_run: bool):
    branches = paginate(f"repos/{FULL_NAME}/branches")
    all_prs = paginate(f"repos/{FULL_NAME}/pulls?state=all")
    open_prs = [pr for pr in all_prs if pr.get("state") == "open"]
    closed_pr_heads = set()
    for pr in all_prs:
        head = pr.get("head") or {}
        head_repo = head.get("repo") or {}
        ref = head.get("ref")
        if (
            isinstance(ref, str)
            and pr.get("state") == "closed"
            and head_repo.get("full_name") == FULL_NAME
        ):
            closed_pr_heads.add(ref)

    default = api("GET", f"repos/{FULL_NAME}").get("default_branch")
    if not isinstance(default, str) or not default:
        raise CleanupError("Default branch could not be verified")
    main_branch = next((branch for branch in branches if branch.get("name") == default), None)
    if main_branch is None:
        raise CleanupError("Default branch is missing from branch inventory")
    protected_names = open_heads | open_bases | active_heads

    def commit_date(branch):
        sha = (branch.get("commit") or {}).get("sha")
        if not isinstance(sha, str):
            return None
        data = api("GET", f"repos/{FULL_NAME}/commits/{urllib.parse.quote(sha, safe='')}")
        committer = (data.get("commit") or {}).get("committer") or {}
        value = committer.get("date")
        return timestamp(value) if isinstance(value, str) else None

    no_pr_candidates = []
    closed_pr_candidates = []
    retained_protected = []
    for branch in branches:
        name = branch.get("name")
        sha = (branch.get("commit") or {}).get("sha")
        if not isinstance(name, str) or not isinstance(sha, str):
            continue
        if (
            name == default
            or name in PRESERVED_BRANCHES
            or name.startswith(PRESERVED_PREFIXES)
            or branch.get("protected") is not False
            or name in protected_names
        ):
            retained_protected.append(name)
            continue
        if name in closed_pr_heads:
            closed_pr_candidates.append({"name": name, "sha": sha, "reason": "closed_pr"})
            continue
        no_pr_candidates.append(branch)

    default_sha = (main_branch.get("commit") or {}).get("sha")
    dates = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_DELETE_WORKERS) as executor:
        futures = {executor.submit(commit_date, item): item for item in no_pr_candidates}
        for future in concurrent.futures.as_completed(futures):
            item = futures[future]
            try:
                dates[item["name"]] = future.result()
            except CleanupError:
                dates[item["name"]] = None

    def compare_to_default(branch):
        sha = (branch.get("commit") or {}).get("sha")
        if not isinstance(sha, str):
            raise CleanupError("Branch has no commit SHA")
        result = api(
            "GET",
            f"repos/{FULL_NAME}/compare/{urllib.parse.quote(sha, safe='')}...{default_sha}",
        )
        behind_by = result.get("behind_by")
        if not isinstance(behind_by, int):
            raise CleanupError(f"Unable to verify ancestry for {branch['name']}")
        # Branch is base and default is head: behind_by=0 means no unique branch commits.
        return behind_by == 0

    merged_into_default = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_DELETE_WORKERS) as executor:
        futures = {executor.submit(compare_to_default, item): item for item in no_pr_candidates}
        for future in concurrent.futures.as_completed(futures):
            item = futures[future]
            try:
                merged_into_default[item["name"]] = future.result()
            except CleanupError:
                # A failed comparison is fail-closed: retain the branch.
                merged_into_default[item["name"]] = None

    ranked = sorted(
        [
            (dates[item["name"]], item["name"], (item.get("commit") or {}).get("sha"))
            for item in no_pr_candidates
            if dates.get(item["name"]) is not None
            and merged_into_default.get(item["name"]) is False
        ],
        reverse=True,
    )
    keep_names = {name for _, name, _ in ranked[:KEEP_UNREFERENCED_BRANCHES]}
    candidates = list(closed_pr_candidates)
    for branch in no_pr_candidates:
        name = branch["name"]
        sha = (branch.get("commit") or {}).get("sha")
        ancestry = merged_into_default.get(name)
        if ancestry is True:
            candidates.append({"name": name, "sha": sha, "reason": "merged_into_default"})
            continue
        if ancestry is None:
            retained_protected.append(name)
            continue
        if name in keep_names or dates.get(name) is None:
            continue
        candidates.append({"name": name, "sha": sha, "reason": "outside_latest_five"})

    candidates.sort(key=lambda item: item["name"])
    deleted, failures = [], []
    if not dry_run:
        def delete_branch(item):
            ref = urllib.parse.quote(item["name"], safe="")
            api("DELETE", f"repos/{FULL_NAME}/git/refs/heads/{ref}")
            return item["name"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_DELETE_WORKERS) as executor:
            futures = {executor.submit(delete_branch, item): item for item in candidates}
            for future in concurrent.futures.as_completed(futures):
                item = futures[future]
                try:
                    deleted.append(future.result())
                except CleanupError as exc:
                    failures.append(f"{item['name']}: {exc}")

    return {
        "branches_seen": len(branches),
        "open_prs": len(open_prs),
        "open_pr_heads": sorted(open_heads),
        "kept_latest_unreferenced": sorted(keep_names),
        "protected_or_active_branches": sorted(set(retained_protected)),
        "branch_candidates": candidates,
        "deleted_branches": sorted(deleted),
        "branch_failures": failures,
    }


def select_run_candidates(runs, open_heads, open_shas, active_heads, active_shas, workflows):
    by_workflow = {}
    for run in runs:
        workflow_id = run.get("workflow_id")
        if isinstance(workflow_id, int):
            by_workflow.setdefault(workflow_id, []).append(run)

    keep_ids = set()
    for workflow_id, items in by_workflow.items():
        current_path = any(run.get("path") in workflows for run in items)
        if current_path:
            items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
            keep_ids.update(
                run["id"] for run in items[:KEEP_COMPLETED_RUNS_PER_WORKFLOW]
                if isinstance(run.get("id"), int)
            )

    candidates = []
    for run in runs:
        run_id = run.get("id")
        if not isinstance(run_id, int):
            raise CleanupError("Completed run inventory contains a record without an integer ID")
        if run_id in keep_ids:
            continue
        if run.get("head_branch") in active_heads:
            continue
        if run.get("head_sha") in (open_shas | active_shas):
            continue
        candidates.append(run)
    candidates.sort(key=lambda item: item.get("created_at", ""))
    return candidates


def delete_runs(candidates, dry_run: bool, max_deletions: int):
    selected = candidates[:max_deletions]
    deleted, failures = [], []

    def remove(run):
        run_id = run["id"]
        api("DELETE", f"repos/{FULL_NAME}/actions/runs/{run_id}")
        return run_id

    if not dry_run:
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_DELETE_WORKERS) as executor:
            futures = {executor.submit(remove, run): run for run in selected}
            for future in concurrent.futures.as_completed(futures):
                run = futures[future]
                try:
                    deleted.append(future.result())
                except CleanupError as exc:
                    failures.append(f"{run.get('id')}: {exc}")

    return {
        "run_candidates": len(candidates),
        "run_deletion_batch": len(selected),
        "deleted_runs": len(deleted),
        "remaining_candidates_estimate": max(0, len(candidates) - len(deleted)),
        "run_failures": failures,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-run-deletions", type=int, default=DEFAULT_MAX_RUN_DELETIONS)
    args = parser.parse_args()
    if args.max_run_deletions < 1:
        raise SystemExit("--max-run-deletions must be positive")

    metadata = api("GET", f"repos/{FULL_NAME}")
    start = timestamp(metadata["created_at"])
    end = datetime.now(timezone.utc).replace(microsecond=0)
    report = {
        "repository": FULL_NAME,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dry_run": args.dry_run,
        "retention": {
            "completed_runs_per_current_workflow": KEEP_COMPLETED_RUNS_PER_WORKFLOW,
            "latest_unreferenced_branches": KEEP_UNREFERENCED_BRANCHES,
            "max_run_deletions_this_pass": args.max_run_deletions,
        },
        "errors": [],
    }

    try:
        open_prs = paginate(f"repos/{FULL_NAME}/pulls?state=open")
        open_heads, open_bases, open_shas = set(), set(), set()
        for pr in open_prs:
            head, base = pr.get("head") or {}, pr.get("base") or {}
            if isinstance(head.get("ref"), str):
                open_heads.add(head["ref"])
            if isinstance(base.get("ref"), str):
                open_bases.add(base["ref"])
            if isinstance(head.get("sha"), str):
                open_shas.add(head["sha"])

        active_heads, active_shas = active_run_refs()
        workflows = current_workflow_paths()
        completed_runs = completed_runs_for_range(start, end)
        branch_report = branch_inventory(open_heads, open_bases, active_heads, args.dry_run)
        run_candidates = select_run_candidates(
            completed_runs, open_heads, open_shas, active_heads, active_shas, workflows
        )
        report.update(branch_report)
        report.update(delete_runs(run_candidates, args.dry_run, args.max_run_deletions))
    except Exception as exc:
        report["errors"].append(str(exc))

    summary = json.dumps(report, indent=2)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write("# Repository maintenance report\n\n")
            handle.write(summary)
            handle.write("\n")
    print(summary)
    if report["errors"] or report.get("branch_failures") or report.get("run_failures"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# Trigger a new dry-run after fixing checkout expression escaping.

# Trigger dry-run after adding sub-day run inventory windows.

# Trigger first verified cleanup batch (600 completed runs).

# Trigger next 600-run retention batch.

# Trigger third 600-run retention batch.

# Trigger fourth 600-run retention batch.

# Trigger fifth retention batch (up to 1500 runs).

# Trigger sixth retention batch (up to 1500 runs).
