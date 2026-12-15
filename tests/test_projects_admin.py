"""＋ next to the tabs: new projects and existing repos, with git for real (GitHub is a folder of bare repos here) and
docker / gh replaced."""
import subprocess
import tomllib
from pathlib import Path

import pytest

from idle_code import config, db, engine, gitops
from idle_code import projects_admin as pa


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for f in ("Projects", "TomorrowLabs", "University"):
        (home / f).mkdir(parents=True)
    github = tmp_path / "github"                       # "GitHub": bare repos, reached through git's insteadOf
    github.mkdir()
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(f'[user]\n\tname = t\n\temail = t@t\n[init]\n\tdefaultBranch = main\n'
                         f'[url "{github}/"]\n\tinsteadOf = https://github.com/\n\tinsteadOf = git@github.com:\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(pa.Path, "home", lambda: home)

    calls = []

    def fake_docker(*args):
        calls.append(("docker", *args))
        if args[:2] == ("network", "inspect") and args[2].startswith("idle-"):
            return subprocess.CompletedProcess(args, 1, "", "no such network")
        if args[:2] == ("network", "ls"):
            return subprocess.CompletedProcess(args, 0, "abc\n", "")
        if args[:2] == ("network", "inspect"):
            return subprocess.CompletedProcess(args, 0, "172.17.0.0/16 10.201.1.0/24 \n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def fake_gh(*args, cwd=None):
        calls.append(("gh", *args))
        if args[:2] == ("repo", "create"):
            sh(github, "git", "init", "-q", "--bare", f"me/{args[2]}.git")
            sh(cwd, "git", "remote", "add", "origin", f"https://github.com/me/{args[2]}.git")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(pa, "docker", fake_docker)
    monkeypatch.setattr(pa, "gh", fake_gh)
    monkeypatch.setattr(pa, "_gh_cache", (0.0, False, ""))
    home_dir = tmp_path / "config"
    home_dir.mkdir()
    (home_dir / "config.toml").write_text((config.REPO / "config.example.toml").read_text())
    monkeypatch.setattr(config, "HOME_DIR", home_dir)
    cfg = config.load(home_dir / "config.toml")
    cfg.folders = [str(home / f) for f in ("Projects", "TomorrowLabs", "University")]
    for p in cfg.projects.values():
        p.path = tmp_path / "elsewhere" / p.slug
    return cfg, home, github, calls


def remote_repo(github, name, branches=("main",)):
    """A repo on "GitHub" with a commit on each branch."""
    bare = github / "owner" / f"{name}.git"
    sh(github, "git", "init", "-q", "--bare", str(bare))
    work = github.parent / f"seed-{name}"
    sh(github.parent, "git", "clone", "-q", str(bare), str(work))
    (work / "app.txt").write_text("hi\n")
    (work / ".env").write_text("KEY=1\n")
    (work / ".env.example").write_text("KEY=\n")
    sh(work, "git", "add", "app.txt", ".env.example")
    sh(work, "git", "commit", "-qm", "init")
    sh(work, "git", "branch", "-M", branches[0])
    for b in branches:
        sh(work, "git", "push", "-q", "origin", f"{branches[0]}:{b}")
    sh(github, "git", "--git-dir", str(bare), "symbolic-ref", "HEAD", f"refs/heads/{branches[0]}")
    return bare


def test_links_mean_the_same_repo():
    forms = ["https://github.com/Owner/Thing", "https://github.com/owner/thing.git", "git@github.com:owner/thing.git",
             "ssh://git@github.com/owner/thing", "github.com/owner/thing/", "https://www.github.com/owner/thing/tree/dev"]
    assert {pa.norm_link(f) for f in forms} == {"github.com/owner/thing"}
    assert pa.repo_name("git@github.com:owner/Thing.git") == "thing"
    assert all(pa.is_link(f) for f in forms) and not pa.is_link("My Thing")
    assert pa.tidy_name("  My Cool_Project!! ") == "my-cool-project"


def test_path_box_completes_like_a_terminal(env):
    cfg, home, *_ = env
    for d in ("COMP3000", "COMP3100", "Maths", ".hidden"):
        (home / "University" / d).mkdir()
    sh(home / "University" / "Maths", "git", "init", "-q")          # a repo: listed, but marked
    names = lambda r: [o["name"] for o in r["options"]]
    assert names(pa.complete(cfg, "")) == ["Projects", "TomorrowLabs", "University"]     # Tab in the empty box
    r = pa.complete(cfg, "u")
    assert names(r) == ["University"] and r["root"] is None and not r["exists"]
    r = pa.complete(cfg, "University/COMP")
    assert names(r) == ["COMP3000", "COMP3100"] and r["base"] == "University/" and not r["exists"]
    assert names(pa.complete(cfg, "university/comp30")) == ["COMP3000"]
    assert pa.complete(cfg, "~/University/")["options"] == [
        {"name": n, "repo": n == "Maths"} for n in ("COMP3000", "COMP3100", "Maths")]
    r = pa.complete(cfg, "University/COMP3000/")
    assert r["exists"] and r["base"] == "University/COMP3000/" and r["options"] == [] and r["root"] == "University"
    assert pa.complete(cfg, "University/Maths/sub")["in_repo"]
    assert pa.split_where(cfg, "~/university/COMP3000/") == ("University", "COMP3000/")
    for bad in ("University/../Projects", "Downloads/", "/etc/"):
        with pytest.raises(pa.Refused):
            pa.complete(cfg, bad)


def test_new_project(env):
    cfg, home, github, calls = env
    req = pa.Request(text="Assignment 2", where="University/COMP3000/", branch="dev", private=True)
    pl = pa.plan(cfg, req)
    assert pl.warnings == ["Create a private GitHub repo assignment-2 on your account, and push main and dev to it"]
    assert not (home / "University" / "COMP3000").exists()           # nothing made by checking
    p = pa.create(cfg, req)
    dest = home / "University" / "COMP3000" / "assignment-2"
    assert p.path == dest and p.dev_branch == "dev" and p.main_branch == "main" and p.short == "a2"
    assert sh(dest, "git", "rev-parse", "--abbrev-ref", "HEAD") == "dev"
    assert sh(github / "me" / "assignment-2.git", "git", "for-each-ref", "--format=%(refname:short)").split() == ["dev", "main"]
    assert ("gh", "repo", "create", "assignment-2", "--private", "--source", str(dest), "--remote", "origin") in calls
    net = next(c for c in calls if c[:3] == ("docker", "network", "create"))
    assert net[3] == "idle-assignment-2" and "10.201.2.0/24" in net and "com.docker.network.bridge.name=idl-a2" in net
    raw = tomllib.loads((config.HOME_DIR / "config.toml").read_text())
    added = raw["projects"][-1]
    assert added["slug"] == "assignment-2" and added["path"].endswith("COMP3000/assignment-2")
    assert added["hide_files"] == [".env"] and "push" not in added
    assert config.load(config.HOME_DIR / "config.toml").projects["assignment-2"].short == "a2"
    with pytest.raises(pa.Refused, match="already"):
        pa.plan(cfg, pa.Request(text="assignment-2", root="University", path="COMP3000"))


def test_new_project_failure_undoes(env, monkeypatch):
    cfg, home, github, calls = env
    before = (config.HOME_DIR / "config.toml").read_text()

    def broken_gh(*args, cwd=None):
        return subprocess.CompletedProcess(args, 1, "", "name already exists on this account")

    monkeypatch.setattr(pa, "gh", lambda *a, cwd=None: broken_gh(*a) if a[:2] == ("repo", "create")
                        else subprocess.CompletedProcess(a, 0, "", ""))
    with pytest.raises(pa.Refused, match="already exists on this account"):
        pa.create(cfg, pa.Request(text="thing", root="Projects", path="new/deeper"))
    assert not (home / "Projects" / "new").exists()
    assert ("docker", "network", "rm", "idle-thing") in calls
    assert (config.HOME_DIR / "config.toml").read_text() == before


def test_existing_repo_found_on_this_pc(env):
    cfg, home, github, calls = env
    remote_repo(github, "thing", ("master",))
    here = home / "TomorrowLabs" / "clients" / "thing"
    sh(home, "git", "clone", "-q", "git@github.com:owner/thing.git", str(here))
    (here / ".env").write_text("KEY=1\n")                           # ignored by git? no: it's untracked
    info = pa.lookup(cfg, "https://github.com/Owner/Thing")
    assert info["found"] == "~/TomorrowLabs/clients/thing" and "error" in info   # .env is an uncommitted change
    (here / ".gitignore").write_text(".env\n")
    sh(here, "git", "add", ".gitignore"); sh(here, "git", "commit", "-qm", "ignore")
    info = pa.lookup(cfg, "https://github.com/Owner/Thing")
    assert "error" not in info and info["main"] == "master" and info["current"] == "master"

    req = pa.Request(text="https://github.com/Owner/Thing", root="Projects", path="ignored", branch="dev")
    pl = pa.plan(cfg, req)
    assert pl.dest == here and not pl.clone and pl.new_branch
    assert pl.warnings == ["Create branch dev from master in thing and push it to GitHub",
                           "Switch ~/TomorrowLabs/clients/thing from master to dev (idle-code keeps it on dev)"]
    p = pa.create(cfg, req)
    assert p.path == here and p.main_branch == "master" and p.dev_branch == "dev"
    assert not (home / "Projects" / "ignored").exists()
    assert sh(here, "git", "rev-parse", "--abbrev-ref", "HEAD") == "dev"
    assert "dev" in sh(github / "owner" / "thing.git", "git", "branch")
    assert ".env" in p.hide_files and ".env.example" not in p.hide_files
    cfg.projects[p.slug] = p
    assert "already the project thing" in pa.lookup(cfg, "git@github.com:owner/thing")["error"]


def test_existing_repo_cloned_on_its_branch(env):
    cfg, home, github, calls = env
    remote_repo(github, "site", ("main", "dev"))
    req = pa.Request(text="github.com/owner/site", root="Projects", path="web", branch="dev", push=False,
                     hide_secrets=False)
    pl = pa.plan(cfg, req)
    assert pl.clone and not pl.new_branch and pl.warnings == []
    p = pa.create(cfg, req)
    assert p.path == home / "Projects" / "web" / "site" and not p.push and p.hide_files == []
    assert sh(p.path, "git", "rev-parse", "--abbrev-ref", "HEAD") == "dev"
    added = tomllib.loads((config.HOME_DIR / "config.toml").read_text())["projects"][-1]
    assert added["push"] is False


def test_engine_adds_the_tab_and_a_look_over_chat(env, monkeypatch):
    cfg, home, github, calls = env
    remote_repo(github, "tool", ("main",))
    db.path().unlink(missing_ok=True)
    db.init(list(cfg.projects))
    e = engine.Engine(cfg)
    req = pa.Request(text="https://github.com/owner/tool", root="Projects", branch="main")
    assert "Commit straight to main" in e.add_project(req, confirm=False)["warnings"][0]
    r = e.add_project(req, confirm=True)
    assert "tool" in e.cfg.projects and db.project_order()[-1] == "tool"
    t = db.thread(r["thread"])
    assert t["project"] == "tool" and t["state"] == "discussing" and t["mode"] == "ask"


def test_working_straight_on_main_and_not_pushing(tmp_path):
    origin = tmp_path / "o.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    repo = tmp_path / "r"
    sh(tmp_path, "git", "clone", "-q", str(origin), str(repo))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        sh(repo, "git", "config", k, v)
    (repo / "a").write_text("1")
    sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "one")
    p = config.Project(slug="x", short="x", path=repo, network="none", dev_branch="main", main_branch="main",
                       push=False)
    assert gitops.push(p, "main") == (True, "")
    assert sh(origin, "git", "branch") == ""                         # nothing pushed
    sha = sh(repo, "git", "rev-parse", "--short", "HEAD")
    assert gitops.to_main(p, [(1, sha), (1, sha), (2, sha)]) == ([1, 2], {}, "")


TEA_TIMER = '''# A test project for trying idle-code out (setup: projects/tea-timer/). Its "GitHub" is a bare repo on this PC, and
# "deployed" means copied to a folder served at http://<PC Tailscale address>:8790.
[[projects]]
slug = "tea-timer"
short = "tt"                         # bridge idl-tt
path = "~/Projects/tea-timer"
network = "idle-tea-timer"
dev_branch = "dev"
main_branch = "main"
deploy = [
  { run = "rsync -a --delete ./ ~/x/ && git rev-parse --short HEAD > ~/x/VERSION" },
]
check = "curl -sf http://127.0.0.1:8790/VERSION | grep -q {sha}"

'''


def config_with_tea_timer(tmp_path, monkeypatch):
    example = (config.REPO / "config.example.toml").read_text()
    at = example.index("# idle-code itself")
    home_dir = tmp_path / "config"
    home_dir.mkdir()
    (home_dir / "config.toml").write_text(example[:at] + TEA_TIMER + example[at:])
    monkeypatch.setattr(config, "HOME_DIR", home_dir)
    return home_dir / "config.toml", example


def test_remove_from_config_takes_out_just_that_project(tmp_path, monkeypatch):
    path, example = config_with_tea_timer(tmp_path, monkeypatch)
    before = path.read_text()
    assert pa.remove_from_config("tea-timer") == path
    assert path.read_text() == example                       # everything else as it was, comments and all
    assert path.with_name("config.toml.before-removing-tea-timer").read_text() == before
    assert pa.remove_from_config("tea-timer") is None        # not there any more: nothing to do


def test_removed_project_goes_once_at_start(tmp_path, monkeypatch):
    path, example = config_with_tea_timer(tmp_path, monkeypatch)
    db.path().unlink(missing_ok=True)
    cfg = config.load(path)
    db.init(list(cfg.projects))
    e = engine.Engine(cfg)
    e.drop_removed_projects()
    assert "tea-timer" not in e.cfg.projects and "tea-timer" not in config.load(path).projects
    path.write_text(example.replace("# idle-code itself", TEA_TIMER + "# idle-code itself"))   # added again later
    e.cfg = config.load(path)
    e.drop_removed_projects()
    assert "tea-timer" in e.cfg.projects and "tea-timer" in config.load(path).projects


# --- − next to ＋: removing a project from the page, and adding it back (#75) ----------------------------------------

def test_remove_keeps_everything_and_adds_back_as_it_was(env, monkeypatch):
    cfg, home, github, calls = env
    monkeypatch.setenv("HOME", str(home))                 # config.toml has the folder as ~/Projects/thing
    remote_repo(github, "thing")
    here = home / "Projects" / "thing"
    sh(home, "git", "clone", "-q", "git@github.com:owner/thing.git", str(here))
    (here / ".gitignore").write_text(".env\n")
    sh(here, "git", "add", ".gitignore"); sh(here, "git", "commit", "-qm", "ignore")
    db.path().unlink(missing_ok=True)
    db.init(list(cfg.projects))
    e = engine.Engine(cfg)
    e.add_project(pa.Request(text="https://github.com/owner/thing", branch="dev", look_over=False), True)
    path = config.HOME_DIR / "config.toml"
    path.write_text(path.read_text() + 'check = "true"   # added by hand\n')       # a setting ＋ never writes
    with_it = path.read_text()
    e.cfg.projects["thing"].check = "true"
    tid = db.new_thread("thing", "waiting", "A chat")
    order = db.project_order()

    with pytest.raises(pa.Refused, match="itself"):
        e.remove_project(cfg.reports)
    db.update_thread(tid, state="building")
    with pytest.raises(pa.Refused, match="running"):
        e.remove_project("thing")
    db.update_thread(tid, state="waiting")
    e.remove_project("thing")
    assert "thing" not in e.cfg.projects and "thing" not in config.load(path).projects
    assert (here / ".git").is_dir() and db.thread(tid)["project"] == "thing"      # nothing deleted
    assert not any(c[:3] == ("docker", "network", "rm") for c in calls)
    assert pa.removed(e.cfg) == [{"slug": "thing", "path": "~/Projects/thing"}]
    assert pa.lookup(e.cfg, "")["removed"] == [{"slug": "thing", "path": "~/Projects/thing"}]

    # ＋ offers it back, by its link or its name; the ordinary Add refuses it
    back = {"kind": "removed", "name": "thing", "found": "~/Projects/thing"}
    assert pa.lookup(e.cfg, "https://github.com/Owner/Thing") == back
    assert pa.lookup(e.cfg, "Thing") == back
    with pytest.raises(pa.Refused, match="add it back"):
        pa.plan(e.cfg, pa.Request(text="https://github.com/owner/thing"))

    e.add_back_project("thing")
    assert path.read_text() == with_it                                           # its settings exactly as they were
    assert e.cfg.projects["thing"].check == "true" and db.project_order() == order
    assert pa.removed(e.cfg) == [] and pa.lookup(e.cfg, "")["removed"] == []
    with pytest.raises(pa.Refused):
        e.add_back_project("thing")


def test_removed_project_whose_folder_went_isnt_offered(env):
    cfg, home, github, calls = env
    gone = pa.removed_dir()
    gone.mkdir()
    (gone / "old.toml").write_text('[[projects]]\nslug = "old"\nshort = "o"\npath = "~/Projects/old"\nnetwork = "idle-old"\n')
    assert pa.removed(cfg) == []
    with pytest.raises(pa.Refused, match="isn't on this PC"):
        pa.add_back(cfg, "old")
