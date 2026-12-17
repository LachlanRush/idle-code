"""The walls and idle-code's reach beyond its own folder (SPEC.md §11): mounts, the helper, commits in other projects,
proposed wall changes, and scripts/deploy.sh's check."""
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from idle_code import budget, claude, config, db, engine, helper, walls


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_repo(tmp_path, name):
    origin = tmp_path / f"{name}.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    repo = tmp_path / name
    sh(tmp_path, "git", "clone", "-q", str(origin), str(repo))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        sh(repo, "git", "config", k, v)
    (repo / "app.txt").write_text("colour = red\n")
    sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "init")
    sh(repo, "git", "checkout", "-qb", "dev"); sh(repo, "git", "push", "-q", "origin", "dev")
    return repo


@pytest.fixture
def setup(tmp_path, monkeypatch):
    ic, other = make_repo(tmp_path, "ic"), make_repo(tmp_path, "other")
    (ic / "setup").mkdir()
    (ic / "setup" / "firewall.nft").write_text("table inet idle_code {}\n")
    sh(ic, "git", "add", "-A"); sh(ic, "git", "commit", "-qm", "walls")
    cfg = config.load(config.REPO / "config.example.toml")
    cfg.reports = "ic"
    cfg.projects = {
        "ic": config.Project(slug="ic", short="ic", path=ic, network="none", deploy=[{"run": "true"}]),
        "other": config.Project(slug="other", short="ot", path=other, network="none", deploy=[{"run": "true"}],
                                hide_files=["secret.txt"]),
    }
    db.path().unlink(missing_ok=True)
    db.init(list(cfg.projects))
    monkeypatch.setattr(budget, "current", lambda *a, **k: {"five_hour": 0, "seven_day": 0})
    monkeypatch.setattr(budget, "may_start", lambda *a, **k: (True, "ok"))
    shutil.rmtree(engine.WALLS_DIR, ignore_errors=True)
    script, given = [], []

    def fake_run(cfg, p, *, kind, prompt, **kw):
        step = script.pop(0)
        given.append(kw.get("admin"))
        if "edit" in step:
            step["edit"]()
        return claude.Result(ok=True, text="done", data=step["data"], session_id="s1")

    monkeypatch.setattr(claude, "run", fake_run)
    e = engine.Engine(cfg)
    e.helper.url = "http://10.201.3.1:8781"
    return e, cfg, ic, other, script, given


def test_only_idle_codes_runs_reach_other_projects(setup, tmp_path):
    e, cfg, ic, other, script, given = setup
    (other / "secret.txt").write_text("x")
    admin = {"env": {"IDLE_HELPER": "u", "IDLE_HELPER_TOKEN": "t"}}
    build = walls.docker_args(cfg, cfg.projects["ic"], "n", "img", tmp_path, readonly=False, hardware=True,
                              attachments=None, admin=admin)
    assert f"{other}:/projects/other" in build                        # writable, git included
    assert "/dev/null:/projects/other/secret.txt:ro" in build          # its secrets stay hidden
    assert f"{ic / 'setup'}:/work/setup:ro" in build                   # idle-code's walls: read-only
    assert "IDLE_HELPER_TOKEN" in build
    plan = walls.docker_args(cfg, cfg.projects["ic"], "n", "img", tmp_path, readonly=True, hardware=False,
                             attachments=None, admin=admin)
    assert f"{other}:/projects/other:ro" in plan
    own = walls.docker_args(cfg, cfg.projects["other"], "n", "img", tmp_path, readonly=False, hardware=True,
                            attachments=None, admin=admin)                 # another project's run: none of it
    assert not any("/projects/" in a or "HELPER" in a for a in own)


def test_idle_code_build_commits_in_another_project_are_listed_and_pushed(setup):
    e, cfg, ic, other, script, given = setup
    tid = e.new_ticket("ic", "fix other's instructions", now=True)
    script.append({"data": {"kind": "build", "title": "Fix other"}})
    e.chat_step()

    def edit():
        (other / "app.txt").write_text("colour = blue\n")
        sh(other, "git", "commit", "-qam", f"idle-code #{tid}: blue")
    script.append({"edit": edit, "data": {"reply": "Fixed", "finished": True, "review_point": None}})
    e.build_step()
    assert given[-1] and given[-1]["env"]["IDLE_THREAD"] == str(tid)
    assert not e.helper.tokens                                            # its token went with the run
    assert [c["project"] for c in db.commits("thread_id = ?", (tid,))] == ["other"]
    assert sh(other, "git", "log", "-1", "--format=%s", "origin/dev") == f"idle-code #{tid}: blue"
    assert db.thread(tid)["state"] == "done"


def test_proposed_wall_change_waits_for_apply(setup, monkeypatch):
    e, cfg, ic, other, script, given = setup
    monkeypatch.setattr(walls, "install_firewall", lambda repo: (True, ""))
    tid = e.new_ticket("ic", "let containers reach the printer", now=True)
    script.append({"data": {"kind": "build", "title": "Printer"}})
    e.chat_step()

    def edit():
        d = ic / walls.PROPOSALS / "setup"
        d.mkdir(parents=True)
        (d / "firewall.nft").write_text("table inet idle_code { # printer }\n")
    script.append({"edit": edit, "data": {"reply": "Proposed", "finished": True, "review_point": None}})
    e.build_step()
    assert not (ic / walls.PROPOSALS).exists()
    pending = e.walls_pending()
    assert [p["files"] for p in pending] == [["setup/firewall.nft"]] and "printer" in pending[0]["diff"]
    assert "printer" not in (ic / "setup" / "firewall.nft").read_text()   # not applied yet

    e.apply_walls(tid)
    assert "printer" in (ic / "setup" / "firewall.nft").read_text()
    assert sh(ic, "git", "log", "-1", "--format=%s") == f"#{tid} Walls: applied from the page"
    assert (config.DATA_DIR / "walls-approved").read_text().strip() == walls.walls_id(ic, "HEAD")
    assert not e.walls_pending()


def test_a_proposal_outside_the_walls_is_refused(setup):
    e, cfg, ic, other, script, given = setup
    tid = e.new_ticket("ic", "x")
    d = engine.WALLS_DIR / str(tid)
    d.mkdir(parents=True)
    (d / "app.txt").write_text("sneaky\n")
    e.apply_walls(tid)
    assert (ic / "app.txt").read_text() == "colour = red\n"
    assert "aren't wall files" in db.messages(tid)[-1]["text"]


def test_helper_plan_reads_builds_act(setup, monkeypatch):
    e, cfg, ic, other, script, given = setup
    monkeypatch.setattr(walls, "helper_rules", lambda slug: {
        "services": ["other-worker"] if slug == "other" else [],
        "reads": {"hello": "echo hi"} if slug == "other" else {},
        "actions": {"boom": "echo boom"} if slug == "other" else {}})
    client = TestClient(helper.create_helper_app(e.helper))
    tid = e.new_ticket("ic", "look")
    plan = e.helper.issue(tid, "ask")["token"]
    build = e.helper.issue(tid, "build")["token"]
    auth = lambda t: {"Authorization": f"Bearer {t}"}   # noqa: E731

    assert client.get("/").status_code == 401
    assert client.post("/run", json={"project": "other", "name": "hello"}, headers=auth(plan)).json()["output"] == "hi\n"
    assert client.post("/run", json={"project": "other", "name": "boom"}, headers=auth(plan)).status_code == 403
    assert client.post("/run", json={"project": "other", "name": "boom"}, headers=auth(build)).json()["ok"]
    assert client.post("/run", json={"project": "other", "name": "rm -rf"}, headers=auth(build)).status_code == 404
    assert client.post("/deploy", json={"project": "other"}, headers=auth(plan)).status_code == 403
    assert client.post("/deploy", json={"project": "ic"}, headers=auth(build)).status_code == 400
    assert client.post("/deploy", json={"project": "other"}, headers=auth(build)).json()["ok"]
    assert client.get("/journal", params={"unit": "sshd"}, headers=auth(plan)).status_code == 403
    assert client.post("/restart", json={"unit": "idle-code"}, headers=auth(build)).status_code == 403

    stuck = e.new_ticket("other", "stuck")
    db.update_thread(stuck, state="building")
    assert client.post("/requeue", json={"thread": stuck}, headers=auth(build)).json()["ok"]
    t = db.thread(stuck)
    assert (t["state"], t["now"], t["resume"]) == ("queued", 1, 1)
    e.helper.revoke({"token": build})
    assert client.post("/requeue", json={"thread": stuck}, headers=auth(build)).status_code == 401


def test_deploy_script_refuses_wall_changes_without_apply(tmp_path):
    """scripts/deploy.sh against a scratch app worktree: a change to the walls needs its approval."""
    repo = make_repo(tmp_path, "live")
    for f in ("setup/firewall.nft", "idle_code/engine.py"):
        (repo / f).parent.mkdir(parents=True, exist_ok=True)
        (repo / f).write_text("x\n")
    sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "base")
    data = tmp_path / "data"
    data.mkdir()
    sh(repo, "git", "worktree", "add", "-q", "--detach", str(data / "app"), "dev")
    script = config.REPO / "scripts" / "deploy.sh"

    def deploy(env=None):
        return subprocess.run(["bash", str(script)], capture_output=True, text=True,
                              env={**__import__("os").environ, "IDLE_CODE_DATA": str(data), **(env or {})})

    (repo / "setup" / "firewall.nft").write_text("loosened\n")
    sh(repo, "git", "commit", "-qam", "walls")
    r = deploy()
    assert r.returncode == 3 and walls.REFUSED in r.stderr and "setup/firewall.nft" in r.stderr
    (data / "walls-approved").write_text(walls.walls_id(repo, "dev") + "\n")
    r = deploy()
    assert walls.REFUSED not in r.stderr               # approved: on to the install check (which fails here)

    (data / "walls-approved").unlink()
    sh(data / "app", "git", "checkout", "-q", "--detach", "dev")   # as if it had gone live
    (repo / "idle_code" / "engine.py").write_text('cmd = ["docker", "run", "--privileged"]\n')
    sh(repo, "git", "commit", "-qam", "sneaky")
    r = deploy()
    assert r.returncode == 3 and "--privileged" in r.stderr
