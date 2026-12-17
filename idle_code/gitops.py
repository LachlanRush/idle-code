"""git and deploys, done by idle-code on this PC, never by Claude (SPEC.md §7, §8, §11)."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .config import REPO, Project

log = logging.getLogger("idle-code")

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


def put_aside(p: Project, name: str) -> bool:
    """Stash everything uncommitted (untracked files too). The index is cleared first: a build never stages anything,
    and a conflict left in it (unmerged paths) would make git refuse. False if there was nothing, or git refused."""
    if not has_changes(p):
        return False
    git(p, "reset", "-q", check=False)
    r = git(p, "stash", "push", "-q", "-u", "-m", name, check=False)
    if r.returncode != 0:
        log.warning("%s: couldn't stash %s, left in the folder: %s", p.slug, name, r.stderr.strip()[:300])
    return r.returncode == 0


def stash(p: Project, thread_id: int) -> bool:
    return put_aside(p, f"idle-thread-{thread_id}")


def unstash(p: Project, thread_id: int) -> str:
    """Brings a thread's stashed work back. Returns a note for the build if that didn't go cleanly ("" if it did, or
    there was nothing). On a clash with what was committed since, the clashing files keep git's conflict markers for
    the build to resolve (it can't write to .git, so the index is cleared and the stash dropped here)."""
    for line in git(p, "stash", "list", "--format=%gd %s").stdout.splitlines():
        ref, _, subject = line.partition(" ")
        if not subject.endswith(f"idle-thread-{thread_id}"):
            continue
        r = git(p, "stash", "pop", "-q", ref, check=False)
        if r.returncode == 0:
            return ""
        clashed = git(p, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split()
        if not clashed:              # nothing was applied: the stash stays, and the build starts from what's there
            log.warning("%s: couldn't bring back %s: %s", p.slug, ref, (r.stdout + r.stderr).strip()[:300])
            return ("Your earlier work on this ticket couldn't be brought back into /work (git: "
                    f"{(r.stdout + r.stderr).strip()[:300]}). Redo what's missing.\n\n")
        git(p, "reset", "-q", check=False)
        git(p, "stash", "drop", "-q", ref, check=False)
        log.warning("%s: bringing back %s clashed in %s", p.slug, ref, ", ".join(clashed))
        return ("Your earlier work on this ticket is back in /work, but it clashed with changes committed since in: "
                + ", ".join(clashed) + ". Those files have git's conflict markers (<<<<<<< ======= >>>>>>>): resolve "
                "them (a built file: rebuild it).\n\n")
    return ""


def run_step(p: Project, step: dict) -> tuple[bool, str]:
    """A deploy step: on this PC, or (container = true) in the project's container (walls.container_step)."""
    if step.get("container"):
        from .walls import container_step
        return container_step(p, step["run"])
    return sh(p, step["run"])


def sh(p: Project, command: str, timeout: int = 1800, env: dict | None = None, tail: int = 3000) -> tuple[bool, str]:
    """A command on this PC in the project's folder. Returns (ok, the end of its output: tail characters)."""
    env = {**os.environ, "IDLE_PROJECT_PATH": str(p.path), "IDLE_REPO": str(REPO), **(env or {})}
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
        ok, out = run_step(p, step)
        if not ok:
            return False, f"Deploy step failed: {step['run']}\n{out}"
    if p.check:
        ok, out = sh(p, p.check.replace("{sha}", sha))
        if not ok:
            return False, f"After deploying, the check failed: {p.check}\n{out}"
    return True, ""


def release(p: Project, cwd: Path) -> str:
    env = {**os.environ, "IDLE_PROJECT_PATH": str(p.path), "IDLE_REPO": str(REPO)}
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
