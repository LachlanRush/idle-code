"""The walls and idle-code's reach beyond its own folder (SPEC.md §11): mounts, the helper, commits in other projects,
proposed wall changes, and scripts/deploy.sh's check."""
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    shutil.rmtree(engine.APPLYING_DIR, ignore_errors=True)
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
    assert "aren't files it may propose" in db.messages(tid)[-1]["text"]


def test_helper_plan_reads_builds_act(setup, monkeypatch):
    e, cfg, ic, other, script, given = setup
    monkeypatch.setattr(walls, "commands", lambda slug: {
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


def test_commands_live_in_the_walls():
    """music-hunter's commands come from projects/music-hunter/commands.toml, not config.toml or its own code."""
    c = config.commands("music-hunter")
    assert any(s.get("container") and "gradlew" in s["run"] for s in c["deploy"])
    assert all("music-hunter pi" not in s["run"] for s in c["deploy"])            # not its own (changeable) CLI
    assert "pi.py code" in c["check"] and c["step_container"]["show"] == ["android/keystore.properties"]
    assert "pi-revert" in walls.commands("music-hunter")["actions"]
    assert config.commands("no-such-project") == {}


def test_a_project_build_sees_its_commands_read_only(setup, tmp_path):
    e, cfg, ic, other, script, given = setup
    p = config.Project(slug="music-hunter", short="mh", path=other, network="none")
    args = walls.docker_args(cfg, p, "n", "img", tmp_path, readonly=False, hardware=True, attachments=None)
    assert f"{config.REPO / 'projects' / 'music-hunter'}:/idle-commands:ro" in args
    assert "/idle-commands" in claude.COMMANDS_NOTE and ".commands-proposed" in claude.COMMANDS_NOTE


def test_a_project_proposes_its_commands_and_apply_deploys_it_again(setup, monkeypatch):
    e, cfg, ic, other, script, given = setup
    (ic / "projects" / "other").mkdir(parents=True)
    (ic / "projects" / "other" / "commands.toml").write_text('deploy = [{ run = "old" }]\n')
    sh(ic, "git", "add", "-A"); sh(ic, "git", "commit", "-qm", "commands")
    deploys = []

    def deploy(p, sha):
        deploys.append(p.slug)
        return (p.slug != "other" or len(deploys) > 1), "pi.py: no such command"    # works once applied
    monkeypatch.setattr(engine.gitops, "deploy", deploy)
    tid = e.new_ticket("other", "new deploy step", now=True)
    script.append({"data": {"kind": "build", "title": "Step"}})
    e.chat_step()

    def edit():
        (other / "app.txt").write_text("colour = green\n")
        d = other / walls.COMMAND_PROPOSALS
        d.mkdir()
        (d / "commands.toml").write_text('deploy = [{ run = "new" }]\n')
    script.append({"edit": edit, "data": {"reply": "Needs a new step", "finished": True,
                                          "review_point": "Look at it"}})
    e.build_step()
    assert not (other / walls.COMMAND_PROPOSALS).exists()
    assert "green" in sh(other, "git", "show", "HEAD:app.txt")                       # its change is committed …
    assert "commands.toml" not in sh(other, "git", "show", "--stat", "HEAD")         # … without the proposal
    assert db.thread(tid)["state"] == "waiting"                                      # deploy failed: waits for Apply
    said = [(m["author"], m["text"]) for m in db.messages(tid)][-2:]
    assert said[0] == ("claude", "Needs a new step") and "Press Apply" in said[1][1]   # its reply shows, not the log
    assert "no such command" not in said[1][1]
    pending = e.walls_pending()
    assert pending[0]["files"] == ["projects/other/commands.toml"] and pending[0]["what"] == "the commands idle-code runs"
    assert '+deploy = [{ run = "new" }]' in pending[0]["diff"]

    e.apply_walls(tid)
    assert "new" in (ic / "projects" / "other" / "commands.toml").read_text()
    assert sh(ic, "git", "log", "-1", "--format=%s") == f"#{tid} other commands: applied from the page"
    assert deploys == ["other", "ic", "other"]                                        # idle-code, then other again
    assert "deployed again" in db.messages(tid)[-1]["text"]
    t = db.thread(tid)                                                                # and it finishes itself
    assert (t["state"], t["review_state"], t["review_point"]) == ("done", "open", "Look at it")
    assert [m["text"] for m in db.messages(tid)].count("Needs a new step") == 1


def waiting_for_apply(e, other, script, monkeypatch, works):
    """A ticket in other whose deploy failed and that waits for Apply. works(): whether other's deploy works by now."""
    monkeypatch.setattr(engine.gitops, "deploy", lambda p, sha: (p.slug != "other" or works(), "no such command"))
    tid = e.new_ticket("other", "new step", now=True)
    script.append({"data": {"kind": "build", "title": "Step"}})
    e.chat_step()

    def edit():
        (other / "app.txt").write_text(f"colour = {tid}\n")
        (other / walls.COMMAND_PROPOSALS).mkdir()
        (other / walls.COMMAND_PROPOSALS / "commands.toml").write_text('deploy = [{ run = "new" }]\n')
    script.append({"edit": edit, "data": {"reply": "Needs a step", "finished": True, "review_point": None}})
    e.build_step()
    assert db.thread(tid)["state"] == "waiting"
    return tid


def test_still_failing_after_apply_or_discarded_it_waits_for_me(setup, monkeypatch):
    e, cfg, ic, other, script, given = setup
    tid = waiting_for_apply(e, other, script, monkeypatch, lambda: False)
    e.apply_walls(tid)
    assert db.thread(tid)["state"] == "waiting" and "no such command" in db.messages(tid)[-1]["text"]
    tid = waiting_for_apply(e, other, script, monkeypatch, lambda: False)
    e.discard_walls(tid)
    said = db.messages(tid)
    assert db.thread(tid)["state"] == "waiting" and "no such command" in said[-1]["text"]
    e.discard_walls(tid)                                      # pressed twice
    assert len(db.messages(tid)) == len(said) and not e.walls_pending()


def test_written_to_before_apply_its_next_build_finishes_it(setup, monkeypatch):
    e, cfg, ic, other, script, given = setup
    works = []
    tid = waiting_for_apply(e, other, script, monkeypatch, lambda: bool(works))
    e.add_message(tid, "make it blue instead", now=True)
    before = db.thread(tid)["state"]
    works.append(1)
    e.apply_walls(tid)
    assert before != "waiting" and db.thread(tid)["state"] == before


def wait_until(check):
    end = time.time() + 10
    while not check():
        assert time.time() < end
        time.sleep(0.02)


def test_apply_hides_the_bar_at_once_and_needs_one_press(setup, monkeypatch):
    """Pressed during a build: the bar goes, it's applied once, after that build and before the next."""
    e, cfg, ic, other, script, given = setup
    tid = e.new_ticket("other", "x")
    d = engine.WALLS_DIR / str(tid) / "projects" / "other"
    d.mkdir(parents=True)
    (d / "commands.toml").write_text('deploy = []\n')
    with e.lock:                                              # a build is running
        e.apply_walls(tid, background=True)
        assert not e.walls_pending() and "once the current build" in db.messages(tid)[-1]["text"]
        e.apply_walls(tid, background=True)                   # pressed again
        assert len(e.applying) == 1 and not e.build_step()    # and no build starts ahead of it
    wait_until(lambda: not e.applying)
    assert sh(ic, "git", "log", "--format=%s").count("applied from the page") == 1
    assert not list(engine.APPLYING_DIR.iterdir())


def test_apply_carries_on_after_a_restart(setup, monkeypatch):
    e, cfg, ic, other, script, given = setup
    tid = e.new_ticket("other", "x")
    d = engine.APPLYING_DIR / f"{tid}-1" / "projects" / "other"
    d.mkdir(parents=True)
    (d / "commands.toml").write_text('deploy = []\n')
    again = engine.Engine(cfg)
    again.resume_applying()
    wait_until(lambda: not again.applying)
    assert (ic / "projects" / "other" / "commands.toml").exists() and "Applied as" in db.messages(tid)[-1]["text"]

    d.mkdir(parents=True)                                     # cut off after its commit: not committed twice
    (d / "commands.toml").write_text('deploy = []\n')
    again.resume_applying()
    wait_until(lambda: not again.applying)
    assert sh(ic, "git", "log", "--format=%s").count("applied from the page") == 1
    assert "Applied as" in db.messages(tid)[-1]["text"]


def test_a_failed_apply_is_back_in_the_bar(setup, monkeypatch):
    e, cfg, ic, other, script, given = setup
    tid = e.new_ticket("other", "x")
    d = engine.WALLS_DIR / str(tid) / "projects" / "other"
    d.mkdir(parents=True)
    (d / "commands.toml").write_text('deploy = []\n')

    def broken(*a):
        raise RuntimeError("disk full")
    monkeypatch.setattr(walls, "approve", broken)
    e.apply_walls(tid)
    assert [w["thread"] for w in e.walls_pending()] == [tid] and not e.applying
    assert "disk full" in db.messages(tid)[-1]["text"]


def test_a_projects_first_commands_deploy_it_on_apply(setup, monkeypatch):
    """Proposed from idle-code: what the project had committed goes out at once. Later changes wait for its next build."""
    e, cfg, ic, other, script, given = setup
    deploys = []
    monkeypatch.setattr(engine.gitops, "deploy", lambda p, sha: (deploys.append(p.slug) or True, ""))
    tid = e.new_ticket("ic", "restart other after its builds")

    def propose(text):
        d = engine.WALLS_DIR / str(tid) / "projects" / "other"
        d.mkdir(parents=True)
        (d / "commands.toml").write_text(text)
        deploys.clear()
        e.apply_walls(tid)

    propose('deploy = [{ run = "restart" }]\n')
    assert deploys == ["ic", "other"] and "other is deployed with them" in db.messages(tid)[-1]["text"]
    propose('deploy = [{ run = "restart it" }]\n')
    assert deploys == ["ic"]

    sh(ic, "git", "rm", "-q", "projects/other/commands.toml"); sh(ic, "git", "commit", "-qm", "none again")
    (other / "app.txt").write_text("half done\n")
    propose('deploy = [{ run = "restart" }]\n')
    assert deploys == ["ic"] and "uncommitted changes" in db.messages(tid)[-1]["text"]


def test_a_project_may_propose_only_its_own_commands(setup):
    e, cfg, ic, other, script, given = setup
    tid = e.new_ticket("other", "x")
    d = engine.WALLS_DIR / str(tid) / "setup"
    d.mkdir(parents=True)
    (d / "firewall.nft").write_text("open\n")
    e.apply_walls(tid)
    assert (ic / "setup" / "firewall.nft").read_text() == "table inet idle_code {}\n"
    assert "aren't files it may propose" in db.messages(tid)[-1]["text"]


def test_a_proposal_with_links_is_dropped(setup, tmp_path):
    e, cfg, ic, other, script, given = setup
    tid = e.new_ticket("other", "x")
    (tmp_path / "key").write_text("secret\n")
    d = other / walls.COMMAND_PROPOSALS
    d.mkdir()
    (d / "commands.toml").symlink_to(tmp_path / "key")
    assert not e._take_proposal(db.thread(tid), cfg.projects["other"])
    assert not e.walls_pending() and not d.exists()


def test_container_steps_run_in_the_projects_container(setup, monkeypatch, tmp_path):
    e, cfg, ic, other, script, given = setup
    (other / ".env").write_text("TOKEN=x\n")
    (other / "keystore.properties").write_text("k\n")
    jks = tmp_path / "release.jks"
    jks.write_text("key")
    p = config.Project(slug="other", short="ot", path=other, network="idle-other",
                       hide_files=[".env", "keystore.properties"],
                       step_container={"show": ["keystore.properties"], "mounts": [str(jks)],
                                       "files": {"local.properties": "sdk.dir=/opt/sdk\n"}})
    ran = []
    monkeypatch.setattr(claude, "project_image", lambda cfg, p: ("idle-code/ot", ""))
    monkeypatch.setattr(walls.subprocess, "run",
                        lambda args, **kw: ran.append(args) or subprocess.CompletedProcess(args, 0, "built", ""))
    assert engine.gitops.run_step(p, {"run": "make apk", "container": True}) == (True, "built")
    args = ran[0]
    assert args[:3] == ["docker", "run", "--rm"] and "idle-code/ot" in args and args[-1].endswith("make apk")
    assert "--env-file" not in args and "/dev/null:/work/.env:ro" in args             # its secrets stay hidden …
    assert "/dev/null:/work/keystore.properties:ro" not in args                       # … but what it needs is shown
    assert f"{jks}:{jks}:ro" in args and f"{other}/.git:/work/.git:ro" in args
    assert any(a.endswith(":/work/local.properties:ro") for a in args)
    assert args[args.index("--network") + 1] == "idle-other"


def test_the_worker_and_its_packages_run_in_the_projects_container(setup, monkeypatch):
    """music-hunter's PC worker runs its code, so it runs in its container; uv sync happens there, at its start."""
    e, cfg, ic, other, script, given = setup
    c = config.commands("music-hunter")
    assert not any("uv sync" in s["run"] for s in c["deploy"])                     # not on this PC any more
    assert any("restart music-hunter-worker" in s["run"] for s in c["deploy"])
    assert walls.commands("music-hunter")["services"] == ["music-hunter-worker"]
    (other / ".env").write_text("WORKER_TOKEN=x\n")
    (other / "secrets").mkdir()
    (other / "android").mkdir()
    (other / "android" / "keystore.properties").write_text("k\n")
    p = config.Project(slug="music-hunter", short="mh", path=other, network="idle-music-hunter",
                       hide_files=[".env", "android/keystore.properties"], hide_dirs=["secrets", ".venv"])
    monkeypatch.setattr(claude, "project_image", lambda cfg, p: ("idle-code/mh", ""))
    args = walls.service_args(cfg, p, "music-hunter-worker")
    assert args[:3] == ["docker", "run", "--rm"] and "idle-code/mh" in args
    assert args[args.index("--name") + 1] == walls.service_container(p, "music-hunter-worker")
    assert args[args.index("--network") + 1] == "idle-music-hunter" and f"{other}:/work" in args
    assert "/dev/null:/work/.env:ro" not in args and "destination=/work/secrets" not in " ".join(args)   # shown
    assert "/dev/null:/work/android/keystore.properties:ro" in args                  # the rest stays hidden
    assert f"{other}/.git:/work/.git:ro" in args and "--env-file" not in args
    assert "idle-mh-svc-venv:/home/claude/venv" in args and args[-1].endswith("music-hunter worker")
    assert "uv sync" in args[-1]


# --- folders of mine that portfolio may read (walls.FOLDER_READERS) ---

@pytest.fixture
def folders(tmp_path, monkeypatch):
    if not hasattr(walls, "shared_folders"):
        pytest.skip("its change to the walls isn't applied")
    root = tmp_path / "Projects"
    for f in (".env", "app/.env.local", "app/.env.example", "app/deep/er/still/prod.env", "app/main.tf",
              "app/terraform.tfstate.backup", "app/live.tfvars", "app/Secrets/key.txt", "app/env.py", "app/plan.md",
              "app/odd:na,me/server.pem", "app/build/id_ed25519", "app/appsettings.Production.json",
              "app/node_modules/x/cert.pem", "mine/data/options.yaml"):
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("x")
    cfg = config.load(config.REPO / "config.example.toml")
    cfg.projects = {
        "portfolio": config.Project(slug="portfolio", short="pf", path=root / "app", network="none"),
        "mine": config.Project(slug="mine", short="mi", path=root / "mine", network="none",
                               hide_files=["data/options.yaml", "not-there"]),
    }
    monkeypatch.setattr(walls, "FOLDER_READERS", {"portfolio": (str(root), str(tmp_path / "not-there"))})
    return cfg, root


def hidden_in(cfg, root):
    files, dirs = walls.secrets_in(root, cfg)
    return {str(f.relative_to(root)) for f in files}, {str(d.relative_to(root)) for d in dirs}


def test_secrets_in_my_folders_are_hidden(folders):
    cfg, root = folders
    files, dirs = hidden_in(cfg, root)
    assert files == {".env", "app/.env.local", "app/deep/er/still/prod.env", "app/terraform.tfstate.backup",
                     "app/live.tfvars", "app/odd:na,me/server.pem", "app/build/id_ed25519",
                     "app/appsettings.Production.json", "mine/data/options.yaml"}
    assert dirs == {"app/Secrets"}


def test_a_secret_behind_a_link_and_a_login_in_git_are_hidden(folders):
    cfg, root = folders
    (root / "app" / "real-settings").write_text("x")
    (root / "mine" / ".env").symlink_to("../app/real-settings")
    (root / "mine" / ".env.gone").symlink_to("/no/such/file")
    for name, url in (("login", "https://me:hunter2@example.com/r.git"), ("plain", "https://org@dev.azure.com/org/r")):
        sh(root, "git", "init", "-q", name)
        sh(root / name, "git", "remote", "add", "origin", url)
    files, _ = hidden_in(cfg, root)
    assert "app/real-settings" in files and "mine/.env.gone" not in files and "mine/.env" not in files
    assert "login/.git/config" in files and "plain/.git/config" not in files


def test_too_many_secrets_or_an_unreadable_folder_hides_all_of_it(folders, monkeypatch):
    cfg, root = folders
    monkeypatch.setattr(walls, "HIDDEN_MAX", 5)
    files, dirs = hidden_in(cfg, root)
    assert dirs == {"app"} and files == {".env", "mine/data/options.yaml"}
    walk = walls.os.walk

    def refused(top, onerror):
        onerror(PermissionError(13, "no", str(root / "mine")))
        return walk(top)
    monkeypatch.setattr(walls.os, "walk", refused)
    assert "mine" in hidden_in(cfg, root)[1]


def test_only_portfolio_gets_my_folders_and_read_only(folders, tmp_path):
    cfg, root = folders

    def args(slug, name="idle-pf-ask-1", readonly=True):
        return walls.docker_args(cfg, cfg.projects[slug], name, "img", tmp_path, readonly=readonly, hardware=False,
                                 attachments=None)
    for a in (args("portfolio"), args("portfolio", "idle-pf-build-1", readonly=False)):
        assert f"type=bind,source={root},target=/folders/Projects,readonly" in a
        assert "type=bind,source=/dev/null,target=/folders/Projects/.env,readonly" in a
        assert 'type=bind,source=/dev/null,"target=/folders/Projects/app/odd:na,me/server.pem",readonly' in a
        assert "type=tmpfs,target=/folders/Projects/app/Secrets" in a
        assert not any("not-there" in x for x in a)
    assert not any("/folders" in x for x in args("mine") + args("portfolio", "idle-pf-triage-1"))


# --- a project's own saved data, copied for its runs (walls.SAVED_DATA) ---

@pytest.fixture
def saved(tmp_path, monkeypatch):
    if not hasattr(walls, "SAVED_DATA"):
        pytest.skip("its change to the walls isn't applied")
    src = tmp_path / "share" / "goals.db"
    src.parent.mkdir()
    live = sqlite3.connect(src, isolation_level=None)      # as the app has it: open, with its newest rows in the -wal
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("CREATE TABLE items (title TEXT)")
    live.execute("INSERT INTO items VALUES ('Table 7')")
    monkeypatch.setattr(walls, "SAVED_DATA", {"goals": str(src)})
    monkeypatch.setattr(claude, "token", lambda cfg: "t")
    cfg = config.load(config.REPO / "config.example.toml")
    seen = {}

    class FakeDocker:
        returncode = 0

        def __init__(self, cmd, stdout, **kw):
            run_dir = Path(next(a for a in cmd if a.endswith(":/idle:ro"))[:-len(":/idle:ro")])
            seen.update(files=sorted(f.name for f in run_dir.iterdir()), system=(run_dir / "system.md").read_text(),
                        reachable=any(str(src.parent) in a for a in cmd), rows=None)
            if (run_dir / "saved.db").exists():
                c = sqlite3.connect(f"file:{run_dir / 'saved.db'}?mode=ro&immutable=1", uri=True)
                seen["rows"] = c.execute("SELECT title FROM items").fetchall()
                c.close()
            stdout.write('{"type": "result", "subtype": "success", "is_error": false, "result": "ok"}\n')

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(claude.subprocess, "Popen", FakeDocker)

    def run(slug, kind):
        p = config.Project(slug=slug, short="x", path=tmp_path, network="none")
        assert claude.run(cfg, p, kind=kind, prompt="hi", system="sys", model="opus", readonly=kind != "build",
                          log_path=tmp_path / "run.jsonl").ok
        return dict(seen)
    yield run, src
    live.close()


def test_goals_runs_get_a_copy_of_its_saved_data(saved):
    run, src = saved
    for kind in ("ask", "build"):
        got = run("goals", kind)
        assert got["files"] == ["prompt.md", "saved.db", "system.md"] and got["rows"] == [("Table 7",)]
        assert "/idle/saved.db" in got["system"] and not got["reachable"]       # the copy only, never the app's own file
    for slug, kind in (("goals", "triage"), ("music-hunter", "ask")):
        got = run(slug, kind)
        assert got["files"] == ["prompt.md", "system.md"] and "saved.db" not in got["system"]


def test_a_run_goes_ahead_without_saved_data_it_cannot_copy(saved, monkeypatch, tmp_path):
    run, src = saved
    broken = tmp_path / "broken.db"
    broken.write_text("not a database, " * 100)
    for path in (broken, tmp_path / "not-there.db"):
        monkeypatch.setattr(walls, "SAVED_DATA", {"goals": str(path)})
        got = run("goals", "ask")
        assert got["files"] == ["prompt.md", "system.md"] and "saved.db" not in got["system"]
    assert not (tmp_path / "not-there.db").exists()


# --- what a project's containers may use of this PC (walls.DOORS) ---

@pytest.fixture
def door(monkeypatch):
    """A door to a stand-in for llama-server. Gives a client, what reached the server, and the door."""
    if not hasattr(walls, "DOORS"):
        pytest.skip("its change to the walls isn't applied")
    got = []

    class Model(BaseHTTPRequestHandler):
        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            got.append((self.command, self.path, body, self.headers.get("Authorization")))
            out = b'{"ok": true}'
            self.send_response(503 if b"loading" in body else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = answer

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    d = walls.DOORS["focus"] | {"to": f"http://127.0.0.1:{server.server_port}"}
    yield TestClient(helper.create_door_app(d)), got, d
    server.shutdown()
    server.server_close()


def test_a_door_passes_on_only_what_it_allows(door):
    client, got, _ = door
    r = client.post("/v1/chat/completions?x=1", content=b'{"messages": []}', headers={"Authorization": "Bearer s"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert client.get("/health").status_code == 200
    assert got == [("POST", "/v1/chat/completions", b'{"messages": []}', None), ("GET", "/health", b"", None)]
    assert client.post("/v1/chat/completions", content=b"loading").status_code == 503      # the server's own answer
    got.clear()
    for method, path in (("GET", "/slots"), ("GET", "/v1/chat/completions"), ("POST", "/slots/0"), ("GET", "/"),
                         ("GET", "/health/../slots"), ("GET", "/health%2F..%2Fslots"), ("GET", "//health"), ("DELETE", "/health")):
        assert client.request(method, path).status_code in (403, 404), path
    assert client.post("/v1/chat/completions", content=b"x" * (helper.DOOR_BODY_MAX + 1)).status_code == 413
    assert got == []


def test_a_door_passes_on_only_the_query_it_lists(door):
    client, got, d = door
    if not hasattr(walls, "APP_NETWORKS"):
        pytest.skip("its change to the walls isn't applied")
    plan = TestClient(helper.create_door_app(walls.APP_NETWORKS["focus"]["doors"][1] | {"to": d["to"]}))
    assert plan.get("/plan.json?date=2026-12-29%26a%3D1&secret=1").status_code == 200
    assert plan.get("/plan.json").status_code == 200
    assert [g[1] for g in got] == ["/plan.json?date=2026-12-29%26a%3D1", "/plan.json"]
    for method, path in (("GET", "/"), ("POST", "/plan.json"), ("POST", "/tick"), ("GET", "/goals")):
        assert plan.request(method, path).status_code == 403
    assert len(got) == 2


def test_a_door_says_when_its_server_is_down(door):
    _, _, d = door
    client = TestClient(helper.create_door_app(d | {"to": "http://127.0.0.1:9"}))
    assert client.get("/health").status_code == 502


def test_only_a_door_s_own_project_gets_its_address(door, monkeypatch, tmp_path):
    cfg = config.load(config.REPO / "config.example.toml")
    monkeypatch.setattr(walls, "gateway", lambda p: "10.201.7.1")
    focus = config.Project(slug="focus", short="fo", path=tmp_path, network="idle-focus")
    other = config.Project(slug="other", short="ot", path=tmp_path, network="idle-other")
    args = [walls.docker_args(cfg, p, "n", "img", tmp_path, readonly=True, hardware=False, attachments=None)
            for p in (focus, other)]
    assert "IDLE_MODEL_URL=http://10.201.7.1:8782" in args[0] and not any("IDLE_MODEL_URL" in a for a in args[1])
    cfg.projects = {"focus": focus, "other": other}
    assert walls.doors(cfg)[0] == ("10.201.7.1", walls.DOORS["focus"])
    monkeypatch.setattr(walls, "gateway", lambda p: None)       # no network: nothing to listen on
    assert walls.doors(cfg) == []


# --- a project's service on a network of its own (walls.APP_NETWORKS) ---

def test_focus_s_server_runs_apart_from_its_builds(tmp_path, monkeypatch):
    if not hasattr(walls, "APP_NETWORKS"):
        pytest.skip("its change to the walls isn't applied")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(claude, "project_image", lambda cfg, p: ("img", ""))
    monkeypatch.setattr(walls, "time_zone", lambda: "Europe/Berlin")
    made, calls = set(), []

    def docker(cmd, **kw):
        calls.append(cmd)
        if cmd[2] == "create":
            made.add(cmd[3])
        there = cmd[3] in made or cmd[3] == "idle-focus"
        out = {"idle-focus": "10.201.7.1\n", "idle-focus-app": "10.201.50.1\n"}[cmd[3]] if there else ""
        return subprocess.CompletedProcess(cmd, 0 if there else 1, out, "")

    monkeypatch.setattr(walls.subprocess, "run", docker)
    cfg = config.load(config.REPO / "config.example.toml")
    p = config.Project(slug="focus", short="fo", path=tmp_path, network="idle-focus")
    cfg.projects = {"focus": p}
    args = walls.service_args(cfg, p, "focus")
    after = lambda flag: [b for a, b in zip(args, args[1:]) if a == flag]
    assert after("--network") == ["idle-focus-app"] and after("-p") == ["100.68.159.86:8795:8795"]
    assert {"FOCUS_MODEL_URL=http://10.201.50.1:8782", "FOCUS_GOALS_URL=http://10.201.50.1:8783", "FOCUS_HOST=0.0.0.0",
            "FOCUS_DATA=/data", "TZ=Europe/Berlin"} <= set(after("-e"))
    assert f"{tmp_path}:/work:ro" in after("-v") and f"{tmp_path}/.local/share/focus:/data" in after("-v")
    assert (tmp_path / ".local/share/focus").stat().st_mode & 0o777 == 0o700
    assert "--env-file" not in args          # it has no secrets (#198), nor Claude's login
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in args
    # Its builds stay on their own network, and get none of it.
    build = " ".join(walls.docker_args(cfg, p, "n", "img", tmp_path, readonly=False, hardware=True, attachments=None))
    assert "--network idle-focus " in build and not any(x in build for x in ("focus-app", "10.201.50", "share/focus", "FOCUS_"))
    assert [(h, d["port"]) for h, d in walls.doors(cfg)] == [("10.201.7.1", 8782), ("10.201.50.1", 8782), ("10.201.50.1", 8783)]
    assert sum(c[2] == "create" for c in calls) == 1        # made once
    # The addresses in the firewall and setup are these.
    own, rules = walls.APP_NETWORKS["focus"], (config.REPO / "setup" / "firewall.nft").read_text()
    assert f'iifname "{own["bridge"]}" ip daddr 10.201.50.1 tcp dport {{ 8782, 8783 }} accept' in rules
    assert len(own["bridge"]) <= 15 and own["subnet"] == "10.201.50.0/24"


def test_this_pc_s_time_zone(tmp_path):
    if not hasattr(walls, "time_zone"):
        pytest.skip("its change to the walls isn't applied")
    link = tmp_path / "localtime"
    link.symlink_to("/usr/share/zoneinfo/Australia/Sydney")
    assert walls.time_zone(link) == "Australia/Sydney"
    assert walls.time_zone(tmp_path / "none") is None


# --- goals' app in its container (walls.APP_NETWORKS["goals"], projects/goals) ---

needs_goals = pytest.mark.skipif("goals" not in getattr(walls, "APP_NETWORKS", {}), reason="its change to the walls isn't applied")


@needs_goals
def test_goals_app_runs_apart_from_its_builds(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(claude, "project_image", lambda cfg, p: ("img", ""))
    monkeypatch.setattr(walls, "time_zone", lambda: "Europe/Berlin")
    monkeypatch.setattr(walls, "network_gateway", lambda n: {"idle-goals": "10.201.6.1", "idle-goals-app": "10.201.51.1"}[n])
    cfg = config.load(config.REPO / "config.example.toml")
    p = config.Project(slug="goals", short="go", path=tmp_path, network="idle-goals")
    cfg.projects = {"goals": p}
    args = walls.service_args(cfg, p, "goals")
    after = lambda flag: [b for a, b in zip(args, args[1:]) if a == flag]
    assert after("--network") == ["idle-goals-app"]
    assert after("-p") == ["127.0.0.1:8790:8790", "100.68.159.86:8790:8790"]
    assert {"GOALS_LLM_URL=http://10.201.51.1:8782", "GOALS_IDLE_URL=http://10.201.51.1:8784", "GOALS_DATA=/data",
            "TZ=Europe/Berlin", "CLAUDE_CODE_OAUTH_TOKEN"} <= set(after("-e"))       # the login's name only, never itself
    binds = [v for v in after("-v") if v.startswith("/")]
    assert binds == [f"{tmp_path}:/work:ro", f"{tmp_path}/.local/share/goals:/data"]     # nothing else of this PC
    build = " ".join(walls.docker_args(cfg, p, "n", "img", tmp_path, readonly=False, hardware=True, attachments=None))
    assert "--network idle-goals " in build and not any(x in build for x in ("goals-app", "10.201.51", ":/data", "GOALS_"))
    # The addresses in the firewall and its setup are these.
    own, rules = walls.APP_NETWORKS["goals"], (config.REPO / "setup" / "firewall.nft").read_text()
    ports = sorted(d["port"] for d in own["doors"])
    assert f'iifname "{own["bridge"]}" ip daddr 10.201.51.1 tcp dport {{ {ports[0]}, {ports[1]} }} accept' in rules
    script = (config.REPO / "projects/goals/setup.sh").read_text()
    assert f'on {own["bridge"]} ' in script and f"port {ports[0]},{ports[1]} " in script and "doors=10.201.51.1" in script


@pytest.fixture
def serve():
    """Runs an app on a real port (a stream can't be watched through TestClient). Gives its address."""
    import uvicorn
    running = []

    def start(app):
        s = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
        t = threading.Thread(target=s.run, daemon=True)
        t.start()
        while not s.started:
            time.sleep(0.01)
        running.append((s, t))
        return f"http://127.0.0.1:{s.servers[0].sockets[0].getsockname()[1]}"

    yield start
    for s, t in running:
        s.should_exit = s.force_exit = True
        t.join(5)


@needs_goals
def test_a_lesson_streams_through_its_door(serve):
    go, hung_up = threading.Event(), threading.Event()

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if b"no room" in body:
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                self.wfile.write(b"data: one\n\n")
                if b"endless" in body:
                    while True:
                        self.wfile.write(b"data: more\n\n")
                        time.sleep(0.02)
                go.wait(5)
                self.wfile.write(b"data: two\n\n")
            except OSError:
                hung_up.set()

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    d = walls.APP_NETWORKS["goals"]["doors"][0] | {"to": f"http://127.0.0.1:{server.server_port}"}
    url = serve(helper.create_door_app(d)) + "/v1/chat/completions"
    ask = lambda text: urllib.request.urlopen(urllib.request.Request(url, text), timeout=5)
    first, second = ask(b"a"), ask(b"b")                       # two at once
    assert first.readline() == second.readline() == b"data: one\n"      # there before the rest is
    assert helper.doors_busy() and first.headers["Content-Type"].startswith("text/event-stream")
    go.set()
    assert first.read() == second.read() == b"\ndata: two\n\n"
    with pytest.raises(urllib.error.HTTPError) as e:
        ask(b"no room")
    assert e.value.code == 503
    gone = ask(b"endless")                                      # the page is closed halfway
    gone.readline()
    gone.close()
    assert hung_up.wait(5)
    for _ in range(100):
        if not helper.doors_busy():
            break
        time.sleep(0.05)
    assert not helper.doors_busy()
    server.shutdown()
    server.server_close()
    with pytest.raises(urllib.error.HTTPError) as e:
        ask(b"a")
    assert e.value.code == 502 and not helper.doors_busy()


@needs_goals
def test_goals_tickets_only_go_where_they_may(setup, serve, monkeypatch):
    from idle_code import web
    e, cfg, ic, other, script, given = setup
    for slug in ("goals", "bank-security"):
        cfg.projects[slug] = config.Project(slug=slug, short=slug[:2], path=other, network="none")
    monkeypatch.setattr(e, "start", lambda: None)
    page = serve(web.create_app(e))
    client = TestClient(helper.create_door_app(walls.APP_NETWORKS["goals"]["doors"][1] | {"to": page}))
    note = {"project": "goals", "text": "Größer & besser", "now": "true", "tool": "x",
            "context": '{"page": "/week", "title": "Week", "report_of": "ic #1"}'}
    r = client.post("/api/tickets", data=note)
    assert r.status_code == 200
    t, (m,) = db.thread(r.json()["id"]), db.messages(r.json()["id"])
    assert t["project"] == "goals" and not t["now"] and not t["tool"]
    assert m["text"] == "Größer & besser" and m["context"] == {"page": "/week", "title": "Week"}
    assert client.get(f"/api/threads/{t['id']}").status_code == 404                    # sent there, not read there
    tid = client.post("/api/tickets", data={"project": "bank-security", "text": "Build this"}).json()["id"]
    d = client.get(f"/api/threads/{tid}").json()
    assert d["thread"]["project"] == "bank-security" and set(d["thread"]) == {"id", "project", "state"}
    assert d["messages"] == [{"author": "me", "text": "Build this"}]
    assert client.get("/api/threads/99999").status_code == 404
    r = client.post("/api/tickets", data={"project": "other", "text": "x"})
    assert r.status_code == 403 and "bank-security, goals" in r.json()["detail"]
    assert client.post("/api/tickets", data=note | {"context": "[1]"}).status_code in (200, 400)
    assert client.post("/api/tickets", content=b"\xff").status_code in (400, 403)
    for method, path in (("GET", "/"), ("GET", "/api/board"), ("POST", f"/api/walls/{tid}/apply"), ("POST", "/api/projects"),
                         ("POST", f"/api/threads/{tid}/messages"), ("GET", "/api/login"), ("GET", f"/api/threads/{tid}/../../board")):
        assert client.request(method, path).status_code in (403, 404, 405, 422), path
