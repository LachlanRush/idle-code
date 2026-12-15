"""git and deploys, done by idle-code on this PC, never by Claude (SPEC.md §7, §8, §11)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .config import REPO, Project

TRAILER = "\n\nCo-Authored-By: Claude <noreply@anthropic.com>"


def git(p: Project | Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    cwd = p.path if isinstance(p, Project) else p
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


def ensure_dev(p: Project) -> None:
    if git(p, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != p.dev_branch:
        git(p, "checkout", "-q", p.dev_branch)


def has_changes(p: Project) -> bool:
    return bool(git(p, "status", "--porcelain").stdout.strip())


def head(p: Project) -> str:
    return git(p, "rev-parse", "HEAD", check=False).stdout.strip()


def undo_commits(p: Project, start: str) -> bool:
    """A build committed itself (git is read-only in its container, so only if that ever fails): its commits become
    uncommitted changes again, for idle-code to commit, push and deploy as usual. False if HEAD didn't move on from
    start (nothing to undo, or history went somewhere else, which is left alone)."""
    now = head(p)
    if not start or now == start:
        return False
    if git(p, "merge-base", "--is-ancestor", start, now, check=False).returncode != 0:
        return False
    git(p, "reset", "-q", "--soft", start)
    return True


def commit(p: Project, thread_id: int, title: str, summary: str) -> str:
    git(p, "add", "-A")
    msg = f"#{thread_id} {title}".strip()
    if summary and summary != title:
        msg += "\n\n" + summary
    git(p, "commit", "-q", "-m", msg + TRAILER)
    return git(p, "rev-parse", "--short", "HEAD").stdout.strip()


def push(p: Project, branch: str) -> tuple[bool, str]:
    if not p.push:                                  # added with "Push to GitHub" off: commits stay on this PC
        return True, ""
    r = git(p, "push", "-q", "origin", branch, check=False)
    return r.returncode == 0, r.stderr


def changed_paths(p: Project, sha: str) -> list[str]:
    return git(p, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).stdout.split()


def stash(p: Project, thread_id: int) -> bool:
    if not has_changes(p):
        return False
    git(p, "stash", "push", "-q", "-u", "-m", f"idle-thread-{thread_id}")
    return True


def unstash(p: Project, thread_id: int) -> bool:
    for line in git(p, "stash", "list", "--format=%gd %s").stdout.splitlines():
        ref, _, subject = line.partition(" ")
        if subject.endswith(f"idle-thread-{thread_id}"):
            return git(p, "stash", "pop", "-q", ref, check=False).returncode == 0
    return False


def sh(p: Project, command: str, timeout: int = 1800) -> tuple[bool, str]:
    env = {**os.environ, "IDLE_PROJECT_PATH": str(p.path), "IDLE_REPO": str(REPO)}
    command = command.replace("{idle}", str(REPO))
    try:
        r = subprocess.run(["bash", "-c", command], cwd=p.path, capture_output=True, text=True, env=env,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout} s"
    return r.returncode == 0, (r.stdout + r.stderr)[-3000:]


def deploy(p: Project, sha: str) -> tuple[bool, str]:
    """The project's deploy steps for this commit, then its check. Returns (ok, what failed and its output)."""
    changed = changed_paths(p, sha)
    for step in p.deploy:
        when = step.get("when")
        if when and not any(c.startswith(w) for c in changed for w in when):
            continue
        ok, out = sh(p, step["run"])
        if not ok:
            return False, f"Deploy step failed: {step['run']}\n{out}"
    if p.check:
        ok, out = sh(p, p.check.replace("{sha}", sha))
        if not ok:
            return False, f"After deploying, the check failed: {p.check}\n{out}"
    return True, ""


def release(p: Project, cwd: Path) -> str:
    env = {**os.environ, "IDLE_PROJECT_PATH": str(p.path)}
    r = subprocess.run(["bash", "-c", p.release.replace("{idle}", str(REPO))], cwd=cwd,
                       capture_output=True, text=True, env=env, timeout=1800)
    return (r.stdout + r.stderr)[-3000:]


def to_main(p: Project, shas: list[tuple[int, str]]) -> tuple[list[int], dict[int, str], str]:
    """Cherry-pick (thread, sha) pairs onto main, in order, in a temporary worktree; push; run the release.

    Returns the threads moved, the threads that couldn't be (with why), and the release output."""
    if p.dev_branch == p.main_branch:                   # worked on straight on main: already there, nothing to copy
        moved = list(dict.fromkeys(t for t, _ in shas))
        return moved, {}, release(p, p.path) if p.release else ""
    tmp = Path(tempfile.mkdtemp(prefix="idle-main-"))
    moved, held = [], {}
    try:
        git(p, "worktree", "add", "-q", str(tmp), p.main_branch)
        order: list[int] = []
        by_thread: dict[int, list[str]] = {}
        for thread_id, sha in shas:
            if thread_id not in by_thread:
                order.append(thread_id)
            by_thread.setdefault(thread_id, []).append(sha)
        for thread_id in order:                                 # a thread goes in whole, or not at all
            before = git(tmp, "rev-parse", "HEAD").stdout.strip()
            for sha in by_thread[thread_id]:
                r = git(tmp, "cherry-pick", "-x", sha, check=False)
                if r.returncode != 0:
                    if "empty" in (r.stdout + r.stderr):        # already on main
                        git(tmp, "cherry-pick", "--skip", check=False)
                        continue
                    git(tmp, "cherry-pick", "--abort", check=False)
                    git(tmp, "reset", "-q", "--hard", before)
                    held[thread_id] = "doesn't apply cleanly yet: it builds on work that isn't approved"
                    break
            else:
                moved.append(thread_id)
        release_out = ""
        if moved:
            r = git(tmp, "push", "-q", "origin", f"HEAD:{p.main_branch}", check=False) if p.push else None
            if r and r.returncode != 0:
                git(tmp, "reset", "-q", "--hard", f"origin/{p.main_branch}", check=False)
                return [], {t: "push to main failed: " + r.stderr for t in moved}, ""
            if p.release:
                release_out = release(p, tmp)
        return moved, held, release_out
    finally:
        git(p, "worktree", "remove", "--force", str(tmp), check=False)
        shutil.rmtree(tmp, ignore_errors=True)
