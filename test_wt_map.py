#!/usr/bin/env python3
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

import wt_map


def git(repo: str, args: Sequence[str], date: Optional[str] = None, check: bool = True) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = "Dev Example"
    env["GIT_AUTHOR_EMAIL"] = "dev@example.com"
    env["GIT_COMMITTER_NAME"] = "Dev Example"
    env["GIT_COMMITTER_EMAIL"] = "dev@example.com"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["HOME"] = repo
    if date:
        env["GIT_AUTHOR_DATE"] = date
        env["GIT_COMMITTER_DATE"] = date
    proc = subprocess.run(
        ["git", "-C", repo, *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        raise AssertionError(
            "git {} failed: {}{}".format(" ".join(args), proc.stdout, proc.stderr)
        )
    return proc


def init_repo(path: str) -> None:
    os.makedirs(path, exist_ok=True)
    git(path, ["init", "-b", "main"])
    git(path, ["config", "user.name", "Dev Example"])
    git(path, ["config", "user.email", "dev@example.com"])
    with open(os.path.join(path, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("# Acme Widget\n")
    git(path, ["add", "README.md"])
    git(path, ["commit", "-m", "Add readme"])


class ParseAndHelpersTests(unittest.TestCase):
    def test_parse_porcelain(self):
        text = """worktree /tmp/acme
HEAD abcdef0123456789
branch refs/heads/main

worktree /tmp/acme-login
HEAD 1234567890abcdef
branch refs/heads/feature/login
locked work in progress

worktree /tmp/acme-hotfix
HEAD fedcba9876543210
detached
prunable gitdir gone
"""
        items = wt_map.parse_porcelain(text)
        self.assertEqual(len(items), 3)
        self.assertTrue(items[0]["primary"])
        self.assertEqual(items[0]["path"], "/tmp/acme")
        self.assertEqual(items[0]["branch"], "refs/heads/main")
        self.assertFalse(items[0]["locked"])
        self.assertEqual(items[1]["path"], "/tmp/acme-login")
        self.assertTrue(items[1]["locked"])
        self.assertEqual(items[1]["lock_reason"], "work in progress")
        self.assertFalse(items[1]["primary"])
        self.assertTrue(items[2]["detached"])
        self.assertTrue(items[2]["prunable"])
        self.assertEqual(items[2]["prunable_reason"], "gitdir gone")

    def test_short_ref_and_status(self):
        self.assertEqual(wt_map.short_ref("refs/heads/main"), "main")
        self.assertEqual(wt_map.short_ref("refs/remotes/origin/main"), "origin/main")
        staged, unstaged, untracked, conflict = wt_map.count_status(
            "M  a.txt\n"
            " M b.txt\n"
            "MM c.txt\n"
            "?? d.txt\n"
            "UU e.txt\n"
        )
        self.assertEqual(staged, 3)  # M , MM, UU (U is not space)
        self.assertEqual(unstaged, 3)  #  M, MM, UU
        self.assertEqual(untracked, 1)
        self.assertEqual(conflict, 1)

    def test_relative_time_and_stale(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        recent = (now - timedelta(hours=3)).isoformat()
        old = (now - timedelta(days=20)).isoformat()
        self.assertEqual(wt_map.relative_time(recent, now=now), "3h ago")
        self.assertEqual(wt_map.relative_time(old, now=now), "20d ago")
        self.assertFalse(wt_map.is_stale(recent, 14, now=now))
        self.assertTrue(wt_map.is_stale(old, 14, now=now))
        self.assertFalse(wt_map.is_stale(old, 0, now=now))


class WorktreeRepoTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="wt-map-")
        self.main = os.path.join(self.root, "acme")
        init_repo(self.main)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_single_clean_worktree(self):
        report = wt_map.collect(self.main, stale_days=14)
        self.assertEqual(len(report["worktrees"]), 1)
        rec = report["worktrees"][0]
        self.assertTrue(rec["primary"])
        self.assertEqual(rec["branch"], "main")
        self.assertFalse(rec["dirty"] or rec["detached"])
        self.assertIn("no-upstream", rec["flags"])

    def test_second_dirty_worktree_and_json(self):
        feature = os.path.join(self.root, "acme-login")
        git(self.main, ["worktree", "add", "-b", "feature/login", feature])
        with open(os.path.join(feature, "login.py"), "w", encoding="utf-8") as fh:
            fh.write("print('hello')\n")
        report = wt_map.collect(self.main, stale_days=14)
        self.assertEqual(len(report["worktrees"]), 2)
        by_branch = {w["branch"]: w for w in report["worktrees"]}
        self.assertIn("feature/login", by_branch)
        rec = by_branch["feature/login"]
        self.assertTrue(rec["dirty"])
        self.assertEqual(rec["untracked"], 1)
        self.assertFalse(rec["primary"])
        text = wt_map.format_table(report)
        self.assertIn("feature/login", text)
        self.assertIn("untracked", text)
        payload = json.loads(json.dumps(report))
        self.assertEqual(payload["repo"], self.main)

    def test_ahead_behind_and_fail_on(self):
        feature = os.path.join(self.root, "acme-login")
        git(self.main, ["worktree", "add", "-b", "feature/login", feature])
        git(feature, ["branch", "--set-upstream-to=main"])
        with open(os.path.join(feature, "login.py"), "w", encoding="utf-8") as fh:
            fh.write("print('login')\n")
        git(feature, ["add", "login.py"])
        git(feature, ["commit", "-m", "Add login page"])
        rec = {w["branch"]: w for w in wt_map.collect(self.main, stale_days=14)["worktrees"]}[
            "feature/login"
        ]
        self.assertEqual(rec["upstream"], "main")
        self.assertEqual(rec["ahead"], 1)
        self.assertEqual(rec["behind"], 0)
        code = wt_map.main([self.main, "--fail-on", "ahead,dirty"])
        self.assertEqual(code, 1)

        with open(os.path.join(self.main, "README.md"), "a", encoding="utf-8") as fh:
            fh.write("more\n")
        git(self.main, ["add", "README.md"])
        git(self.main, ["commit", "-m", "Tweak readme"])
        rec = {w["branch"]: w for w in wt_map.collect(feature, stale_days=14)["worktrees"]}[
            "feature/login"
        ]
        self.assertEqual(rec["ahead"], 1)
        self.assertEqual(rec["behind"], 1)

    def test_stale_detached_locked_prunable(self):
        stale_wt = os.path.join(self.root, "acme-old")
        git(self.main, ["worktree", "add", "-b", "chore/docs", stale_wt])
        old = "2026-06-01T09:00:00+08:00"
        with open(os.path.join(stale_wt, "NOTES.md"), "w", encoding="utf-8") as fh:
            fh.write("notes\n")
        git(stale_wt, ["add", "NOTES.md"])
        git(stale_wt, ["commit", "-m", "Old notes"], date=old)

        detached = os.path.join(self.root, "acme-detach")
        sha = git(self.main, ["rev-parse", "HEAD"]).stdout.strip()
        git(self.main, ["worktree", "add", "--detach", detached, sha])

        locked = os.path.join(self.root, "acme-lock")
        git(self.main, ["worktree", "add", "-b", "fix/lock", locked])
        git(self.main, ["worktree", "lock", locked, "--reason", "agent still running"])

        gone = os.path.join(self.root, "acme-gone")
        git(self.main, ["worktree", "add", "-b", "tmp/gone", gone])
        shutil.rmtree(gone)

        report = wt_map.collect(self.main, stale_days=14)
        by_path = {w["path"]: w for w in report["worktrees"]}

        self.assertTrue(by_path[stale_wt]["stale"])
        self.assertEqual(by_path[stale_wt]["branch"], "chore/docs")

        self.assertTrue(by_path[detached]["detached"])
        self.assertIsNone(by_path[detached]["branch"])

        self.assertTrue(by_path[locked]["locked"])
        self.assertEqual(by_path[locked]["lock_reason"], "agent still running")

        self.assertTrue(by_path[gone]["missing"] or by_path[gone]["prunable"])

        self.assertEqual(
            wt_map.main([self.main, "--fail-on", "stale,detached,prunable,locked"]),
            1,
        )
        # stale-days 0 disables the stale flag
        stale_off = {
            w["path"]: w for w in wt_map.collect(self.main, stale_days=0)["worktrees"]
        }
        self.assertFalse(stale_off[stale_wt]["stale"])

    def test_not_a_repo_and_missing_path(self):
        empty = os.path.join(self.root, "not-git")
        os.makedirs(empty)
        self.assertEqual(wt_map.main([empty]), 2)
        self.assertEqual(wt_map.main([os.path.join(self.root, "no-such")]), 2)

    def test_json_cli_success(self):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = wt_map.main([self.main, "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["repo"], self.main)
        self.assertEqual(len(payload["worktrees"]), 1)
        self.assertIn("flags", payload["worktrees"][0])


if __name__ == "__main__":
    unittest.main()
