#!/usr/bin/env python3
"""Map git worktrees: branch, dirty state, upstream drift, and age."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

__version__ = "1.0.0"

FAIL_ON_CHOICES = (
    "dirty",
    "stale",
    "detached",
    "prunable",
    "locked",
    "diverged",
    "ahead",
    "behind",
    "conflict",
    "no-upstream",
)


class GitError(Exception):
    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


def run_git(
    args: Sequence[str],
    cwd: Optional[str] = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def git_text(args: Sequence[str], cwd: Optional[str] = None) -> str:
    proc = run_git(args, cwd=cwd)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip() or "git command failed"
        raise GitError(err.splitlines()[-1])
    return proc.stdout


def require_git() -> None:
    if shutil.which("git") is None:
        raise GitError("git was not found on PATH")


def parse_porcelain(text: str) -> List[Dict[str, Any]]:
    """Parse `git worktree list --porcelain`."""
    blocks: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {}

    def flush() -> None:
        nonlocal current
        if current.get("path"):
            blocks.append(current)
        current = {}

    for raw in text.splitlines():
        line = raw.rstrip("\n")
        if not line:
            flush()
            continue
        if line.startswith("worktree "):
            flush()
            current = {
                "path": line[len("worktree ") :],
                "head": None,
                "branch": None,
                "detached": False,
                "bare": False,
                "locked": False,
                "lock_reason": None,
                "prunable": False,
                "prunable_reason": None,
            }
            continue
        if not current:
            continue
        if line.startswith("HEAD "):
            current["head"] = line[len("HEAD ") :].strip() or None
        elif line == "bare":
            current["bare"] = True
        elif line == "detached":
            current["detached"] = True
        elif line.startswith("branch "):
            current["branch"] = line[len("branch ") :].strip() or None
        elif line == "locked":
            current["locked"] = True
        elif line.startswith("locked "):
            current["locked"] = True
            current["lock_reason"] = unquote(line[len("locked ") :].strip())
        elif line == "prunable":
            current["prunable"] = True
        elif line.startswith("prunable "):
            current["prunable"] = True
            current["prunable_reason"] = unquote(line[len("prunable ") :].strip())
    flush()
    if blocks:
        blocks[0]["primary"] = True
        for item in blocks[1:]:
            item["primary"] = False
    return blocks


def unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('\\"', '"').replace("\\n", "\n")
    return value


def short_ref(ref: Optional[str]) -> Optional[str]:
    if not ref:
        return None
    for prefix in ("refs/heads/", "refs/remotes/"):
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return ref


def parse_iso(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def relative_time(iso: Optional[str], now: Optional[datetime] = None) -> Optional[str]:
    if not iso:
        return None
    dt = parse_iso(iso)
    now = now or datetime.now(dt.tzinfo)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.tzinfo)
    else:
        now = now.astimezone(dt.tzinfo)
    seconds = (now - dt).total_seconds()
    if seconds < 0:
        return "in the future"
    minutes = int(seconds // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return "{}m ago".format(minutes)
    hours = minutes // 60
    if hours < 24:
        return "{}h ago".format(hours)
    days = hours // 24
    if days < 45:
        return "{}d ago".format(days)
    months = days // 30
    if days < 365:
        return "{}mo ago".format(months)
    years = days // 365
    return "{}y ago".format(years)


def is_stale(iso: Optional[str], stale_days: int, now: Optional[datetime] = None) -> bool:
    if not iso or stale_days <= 0:
        return False
    dt = parse_iso(iso)
    now = now or datetime.now(dt.tzinfo)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.tzinfo)
    else:
        now = now.astimezone(dt.tzinfo)
    return (now - dt).total_seconds() >= stale_days * 86400


def count_status(text: str) -> Tuple[int, int, int, int]:
    staged = unstaged = untracked = conflict = 0
    for line in text.splitlines():
        if not line:
            continue
        if line.startswith("??"):
            untracked += 1
            continue
        if line.startswith("!!"):
            continue
        xy = line[:2] if len(line) >= 2 else line
        if "U" in xy or xy in {"DD", "AA"}:
            conflict += 1
        x = xy[0] if xy else " "
        y = xy[1] if len(xy) > 1 else " "
        if x not in {" ", "?", "!"}:
            staged += 1
        if y not in {" ", "?", "!"}:
            unstaged += 1
    return staged, unstaged, untracked, conflict


def inspect_entry(entry: Dict[str, Any], stale_days: int) -> Dict[str, Any]:
    rec: Dict[str, Any] = {
        "path": entry["path"],
        "primary": bool(entry.get("primary")),
        "bare": bool(entry.get("bare")),
        "detached": bool(entry.get("detached")),
        "branch": short_ref(entry.get("branch")),
        "branch_ref": entry.get("branch"),
        "head": None,
        "head_short": None,
        "commit_time": None,
        "subject": None,
        "age": None,
        "stale": False,
        "locked": bool(entry.get("locked")),
        "lock_reason": entry.get("lock_reason"),
        "prunable": bool(entry.get("prunable")),
        "prunable_reason": entry.get("prunable_reason"),
        "missing": not os.path.isdir(entry["path"]),
        "staged": 0,
        "unstaged": 0,
        "untracked": 0,
        "conflict": 0,
        "dirty": False,
        "upstream": None,
        "ahead": None,
        "behind": None,
        "flags": [],
    }
    head = entry.get("head")
    if head:
        rec["head"] = head
        rec["head_short"] = head[:7]

    path = entry["path"]
    if rec["bare"] or rec["missing"]:
        if rec["missing"] and not rec["prunable"]:
            rec["prunable"] = True
        rec["flags"] = flags_for(rec)
        return rec

    try:
        log = git_text(
            ["-C", path, "log", "-1", "--format=%H%x09%h%x09%cI%x09%s"],
        ).rstrip("\n")
        if log:
            full, short, when, subject = (log.split("\t", 3) + ["", "", "", ""])[:4]
            rec["head"] = full or rec["head"]
            rec["head_short"] = short or (rec["head"][:7] if rec["head"] else None)
            rec["commit_time"] = when or None
            rec["subject"] = subject
            rec["age"] = relative_time(rec["commit_time"])
            rec["stale"] = is_stale(rec["commit_time"], stale_days)
    except GitError:
        pass

    if not rec["detached"] and not rec["branch"]:
        try:
            symbolic = git_text(["-C", path, "symbolic-ref", "-q", "HEAD"]).strip()
            rec["branch_ref"] = symbolic or rec["branch_ref"]
            rec["branch"] = short_ref(symbolic) or rec["branch"]
        except GitError:
            rec["detached"] = True

    try:
        status = git_text(["-C", path, "status", "--porcelain=v1", "-u"])
        staged, unstaged, untracked, conflict = count_status(status)
        rec["staged"] = staged
        rec["unstaged"] = unstaged
        rec["untracked"] = untracked
        rec["conflict"] = conflict
        rec["dirty"] = bool(staged or unstaged or untracked or conflict)
    except GitError:
        pass

    if rec["branch"] and not rec["detached"]:
        try:
            upstream = git_text(
                ["-C", path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"]
            ).strip()
            rec["upstream"] = upstream or None
        except GitError:
            rec["upstream"] = None
        if rec["upstream"]:
            try:
                counts = git_text(
                    ["-C", path, "rev-list", "--left-right", "--count", "@{upstream}...HEAD"]
                ).strip()
                left, right = counts.replace("\t", " ").split()
                rec["behind"] = int(left)
                rec["ahead"] = int(right)
            except (GitError, ValueError):
                rec["ahead"] = rec["behind"] = None

    rec["flags"] = flags_for(rec)
    return rec


def flags_for(rec: Dict[str, Any]) -> List[str]:
    flags: List[str] = []
    if rec.get("primary"):
        flags.append("main")
    if rec.get("bare"):
        flags.append("bare")
    if rec.get("missing"):
        flags.append("missing")
    if rec.get("prunable"):
        flags.append("prunable")
    if rec.get("locked"):
        flags.append("locked")
    if rec.get("detached"):
        flags.append("detached")
    if rec.get("dirty"):
        flags.append("dirty")
    if rec.get("conflict"):
        flags.append("conflict")
    if rec.get("stale"):
        flags.append("stale")
    ahead = rec.get("ahead") or 0
    behind = rec.get("behind") or 0
    if ahead:
        flags.append("ahead")
    if behind:
        flags.append("behind")
    if (
        rec.get("branch")
        and not rec.get("detached")
        and rec.get("upstream") is None
        and not rec.get("bare")
        and not rec.get("missing")
    ):
        flags.append("no-upstream")
    return flags


def collect(path: str, stale_days: int) -> Dict[str, Any]:
    require_git()
    root = os.path.abspath(path)
    if not os.path.exists(root):
        raise GitError("path does not exist: {}".format(root))

    probe = run_git(["-C", root, "rev-parse", "--is-inside-work-tree"])
    if probe.returncode != 0:
        bare = run_git(["-C", root, "rev-parse", "--is-bare-repository"])
        if bare.returncode != 0 or bare.stdout.strip() != "true":
            err = (probe.stderr or "not a git repository").strip().splitlines()[-1]
            raise GitError(err)

    common = git_text(["-C", root, "rev-parse", "--git-common-dir"]).strip()
    common = os.path.abspath(os.path.join(root, common))
    porcelain = git_text(["-C", root, "worktree", "list", "--porcelain"])
    entries = parse_porcelain(porcelain)
    worktrees = [inspect_entry(entry, stale_days) for entry in entries]

    main_path = next((w["path"] for w in worktrees if w.get("primary")), root)
    return {
        "repo": main_path,
        "git_dir": common,
        "stale_days": stale_days,
        "worktrees": worktrees,
        "warnings": warnings_for(worktrees, stale_days),
    }


def display_paths(worktrees: List[Dict[str, Any]]) -> Dict[str, str]:
    paths = [w["path"] for w in worktrees]
    homes = os.path.expanduser("~")
    labels = []
    for path in paths:
        if homes != "/" and (path == homes or path.startswith(homes + os.sep)):
            labels.append("~" + path[len(homes) :])
        else:
            labels.append(path)
    bases = [os.path.basename(p.rstrip(os.sep)) or p for p in paths]
    if len(set(bases)) == len(bases):
        return {p: b for p, b in zip(paths, bases)}
    return {p: lab for p, lab in zip(paths, labels)}


def dirty_summary(rec: Dict[str, Any]) -> str:
    if rec.get("bare") or rec.get("missing"):
        return "-"
    if not rec.get("dirty"):
        return "clean"
    parts = []
    if rec["staged"]:
        parts.append("{} staged".format(rec["staged"]))
    if rec["unstaged"]:
        parts.append("{} unstaged".format(rec["unstaged"]))
    if rec["untracked"]:
        parts.append("{} untracked".format(rec["untracked"]))
    if rec["conflict"]:
        parts.append("{} conflict".format(rec["conflict"]))
    return ", ".join(parts) or "dirty"


def upstream_summary(rec: Dict[str, Any]) -> str:
    if rec.get("bare") or rec.get("detached") or rec.get("missing"):
        return "-"
    if not rec.get("upstream"):
        return "none"
    ahead = rec.get("ahead")
    behind = rec.get("behind")
    name = rec["upstream"]
    if ahead is None or behind is None:
        return name
    if ahead == 0 and behind == 0:
        return "{} (even)".format(name)
    bits = []
    if ahead:
        bits.append("+{}".format(ahead))
    if behind:
        bits.append("-{}".format(behind))
    return "{} ({})".format(name, " ".join(bits))


def warnings_for(worktrees: List[Dict[str, Any]], stale_days: int) -> List[str]:
    labels = display_paths(worktrees)
    warnings: List[str] = []
    seen_branches: Dict[str, List[str]] = {}
    for rec in worktrees:
        label = labels.get(rec["path"], rec["path"])
        if rec.get("missing"):
            warnings.append("{} is missing on disk (prunable)".format(label))
        elif rec.get("prunable"):
            reason = rec.get("prunable_reason")
            if reason:
                warnings.append("{} is prunable: {}".format(label, reason))
            else:
                warnings.append("{} is prunable".format(label))
        if rec.get("locked"):
            reason = rec.get("lock_reason")
            if reason:
                warnings.append("{} is locked: {}".format(label, reason))
            else:
                warnings.append("{} is locked".format(label))
        if rec.get("conflict"):
            warnings.append(
                "{} has {} unmerged path(s)".format(label, rec["conflict"])
            )
        elif rec.get("dirty"):
            warnings.append("{} is dirty ({})".format(label, dirty_summary(rec)))
        if rec.get("detached") and not rec.get("bare"):
            warnings.append("{} is detached at {}".format(label, rec.get("head_short") or "?"))
        if rec.get("stale") and rec.get("age"):
            warnings.append(
                "{} last commit was {} (threshold {}d)".format(label, rec["age"], stale_days)
            )
        ahead = rec.get("ahead") or 0
        behind = rec.get("behind") or 0
        if ahead or behind:
            bits = []
            if ahead:
                bits.append("ahead {}".format(ahead))
            if behind:
                bits.append("behind {}".format(behind))
            warnings.append(
                "{} is {} of {}".format(label, " and ".join(bits), rec.get("upstream"))
            )
        elif rec.get("branch") and not rec.get("detached") and rec.get("upstream") is None and not rec.get("bare") and not rec.get("missing"):
            warnings.append("{} has no upstream".format(label))
        if rec.get("branch") and not rec.get("detached"):
            seen_branches.setdefault(rec["branch"], []).append(label)
    for branch, names in seen_branches.items():
        if len(names) > 1:
            warnings.append(
                "branch {} is checked out in more than one worktree: {}".format(
                    branch, ", ".join(names)
                )
            )
    return warnings


def format_table(report: Dict[str, Any]) -> str:
    worktrees: List[Dict[str, Any]] = report["worktrees"]
    labels = display_paths(worktrees)
    rows = []
    for rec in worktrees:
        branch = rec["branch"] or ("(bare)" if rec["bare"] else "(detached)")
        rows.append(
            [
                labels.get(rec["path"], rec["path"]),
                branch,
                rec.get("head_short") or "-",
                rec.get("age") or "-",
                dirty_summary(rec),
                upstream_summary(rec),
                ",".join(rec.get("flags") or []) or "-",
            ]
        )
    headers = ["PATH", "BRANCH", "HEAD", "WHEN", "DIRTY", "UPSTREAM", "FLAGS"]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(row: List[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row))

    lines = [
        "Found {} worktree{} · repo {}".format(
            len(worktrees),
            "" if len(worktrees) == 1 else "s",
            report["repo"],
        ),
        "",
        fmt(headers),
        "  ".join("-" * w for w in widths),
    ]
    lines.extend(fmt(row) for row in rows)
    warnings = report.get("warnings") or []
    if warnings:
        lines.append("")
        lines.append("Warnings:")
        for item in warnings:
            lines.append("- {}".format(item))
    return "\n".join(lines) + "\n"


def fail_reasons(report: Dict[str, Any], wanted: List[str]) -> List[str]:
    wanted_set = set(wanted)
    hits: List[str] = []
    for rec in report["worktrees"]:
        flags = set(rec.get("flags") or [])
        for name in (
            "dirty",
            "stale",
            "detached",
            "prunable",
            "locked",
            "ahead",
            "behind",
            "conflict",
            "no-upstream",
        ):
            if name in wanted_set and name in flags:
                hits.append(name)
        if "diverged" in wanted_set and ("ahead" in flags or "behind" in flags):
            hits.append("diverged")
    # unique, stable order
    order = list(wanted)
    seen = set()
    out: List[str] = []
    for name in order:
        if name in hits and name not in seen:
            out.append(name)
            seen.add(name)
    return out


def parse_fail_on(value: Optional[str]) -> List[str]:
    if not value:
        return []
    items = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [item for item in items if item not in FAIL_ON_CHOICES]
    if unknown:
        raise GitError(
            "unknown --fail-on value(s): {}. choose from {}".format(
                ", ".join(unknown), ", ".join(FAIL_ON_CHOICES)
            )
        )
    return items


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="List git worktrees with branch, dirty state, upstream drift, and age.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="a worktree or repository path (default: current directory)",
    )
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    parser.add_argument(
        "--stale-days",
        type=int,
        default=14,
        metavar="N",
        help="mark a worktree stale when its HEAD commit is at least N days old (default: 14; 0 disables)",
    )
    parser.add_argument(
        "--fail-on",
        metavar="LIST",
        help="comma-separated conditions that exit 1: {}".format(", ".join(FAIL_ON_CHOICES)),
    )
    parser.add_argument("--version", action="version", version="wt-map {}".format(__version__))
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.stale_days < 0:
            raise GitError("--stale-days must be >= 0")
        fail_on = parse_fail_on(args.fail_on)
        report = collect(args.path, stale_days=args.stale_days)
    except GitError as exc:
        sys.stderr.write("wt-map: {}\n".format(exc))
        return exc.code
    except subprocess.TimeoutExpired:
        sys.stderr.write("wt-map: git command timed out\n")
        return 2

    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(format_table(report))

    hits = fail_reasons(report, fail_on)
    if hits:
        sys.stderr.write("wt-map: fail-on: {}\n".format(", ".join(hits)))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
