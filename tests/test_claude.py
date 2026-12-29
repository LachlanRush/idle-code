import json

from idle_code import claude
from idle_code.claude import final_json, parse_stream, without_json


def test_final_json_fenced_and_bare():
    assert final_json('Done.\n```json\n{"summary": "x", "review_point": null}\n```') == {"summary": "x", "review_point": None}
    assert final_json('Done. {"a": {"b": 1}}') == {"a": {"b": 1}}
    assert final_json("no json here") is None


def test_without_json():
    assert without_json('Reply text.\n\n```json\n{"ready_to_build": false}\n```\n') == "Reply text."


def test_parse_stream_reads_session_usage_and_result():
    lines = [json.dumps(x) for x in [
        {"type": "system", "subtype": "init", "session_id": "s1"},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
            "five_hour": {"utilization": 0.09, "resetsAt": 1}, "seven_day": {"utilization": 0.01, "resetsAt": 2}}}},
        {"type": "result", "subtype": "success", "is_error": False, "result": 'ok\n```json\n{"summary": "s"}\n```',
         "total_cost_usd": 1.5, "num_turns": 3, "session_id": "s1"}]]
    r = parse_stream(lines)
    assert r.ok and r.session_id == "s1" and r.data == {"summary": "s"} and r.turns == 3
    assert r.reading["five_hour"] == 0.09 and r.reading["seven_day"] == 0.01 and not r.limit_hit


def test_parse_stream_limit():
    lines = [json.dumps({"type": "result", "subtype": "error", "is_error": True,
                         "result": "You've hit your session limit · resets 3:45pm"})]
    r = parse_stream(lines)
    assert not r.ok and r.limit_hit


def test_parse_stream_limit_plain_wording():
    lines = [json.dumps({"type": "result", "subtype": "error", "is_error": True,
                         "result": "You've hit your limit · resets 7pm (Europe/Berlin)"})]
    assert parse_stream(lines).limit_hit


# --- following a run's log ---

def log_line(kind, *blocks, **more):
    return json.dumps({"type": kind, "message": {"content": list(blocks)}, **more}) + "\n"


def call(id, name="Bash", **given):
    return {"type": "tool_use", "id": id, "name": name, "input": given}


def test_run_log_says_what_claude_is_doing_now(tmp_path):
    path = tmp_path / "run.jsonl"
    log = claude.RunLog(path)
    assert log.step() == ""                                            # not started yet

    def write(text):
        with path.open("a") as f:
            f.write(text)
        return log.step()

    assert write("[claude-code:odd] not json\n[1]\n") == ""
    assert write(log_line("assistant", call("a", command="ls", description="List\n the  files"))) == "List the files"
    assert write(log_line("assistant", call("b", "WebSearch", query="tea"))) == "Searching the web"     # alongside it
    assert write(log_line("user", {"type": "tool_result", "tool_use_id": "b"})) == "List the files"
    assert write(log_line("user", {"type": "tool_result", "tool_use_id": "a"})) == ""       # done: thinking again
    line = log_line("assistant", call("c", "Read", file_path="/work/src/app.py"))
    assert write(line[:40]) == ""                                      # half written
    assert write(line[40:]) == "Reading app.py"
    assert write(log_line("assistant", call("d", "ToolSearch", query="x"))) == "Reading app.py"          # says nothing
    assert write(log_line("user", {"type": "tool_result", "tool_use_id": "c"})) == ""
    assert write(log_line("assistant", call("e", command="ls"))) == "Running a command"


def test_run_log_background_job(tmp_path):
    path = tmp_path / "run.jsonl"
    jobs = lambda *d: json.dumps({"type": "system", "subtype": "background_tasks_changed",
                                  "tasks": [{"description": x} for x in d]}) + "\n"
    log = claude.RunLog(path)
    path.write_text(jobs("Look up the songs"))
    assert log.waiting() and log.step() == ""                          # Claude is still going itself
    with path.open("a") as f:
        f.write('{"type": "result", "subtype": "success"}\n')
    assert log.step() == "Look up the songs"                           # its turn is over: that's what it waits for
    with path.open("a") as f:
        f.write(jobs())
    assert not log.waiting() and log.step() == ""


class FakeRun:
    """A process on a clock of its own: `at(seconds)` writes to the log as time goes by, and it ends at `ends`."""
    def __init__(self, monkeypatch, ends=None, at=lambda s: None):
        self.t, self.ends, self.at = 0.0, ends, at
        monkeypatch.setattr(claude.time, "monotonic", lambda: self.t)

    def wait(self, timeout=None):
        self.t += timeout
        self.at(self.t)
        if self.ends and self.t >= self.ends:
            return 0
        raise claude.subprocess.TimeoutExpired("docker", timeout)


def test_only_a_silent_run_is_hung(tmp_path, monkeypatch):
    path = tmp_path / "run.jsonl"
    path.write_text("")

    def beat(until):
        def at(s):
            if s <= until and s % 30 == 0:
                with path.open("a") as f:
                    f.write('{"type": "tool_progress"}\n')
        return at

    wait = lambda run, timeout=None, stall=900: claude.wait_for(run, claude.RunLog(path), timeout, stall)
    assert wait(FakeRun(monkeypatch, ends=7200, at=beat(7200))) == ""                     # two hours, still going: left alone
    hung = FakeRun(monkeypatch, at=beat(3600))
    assert wait(hung) == "no sign of life for 15 minutes" and 4500 <= hung.t < 4530
    assert wait(FakeRun(monkeypatch, at=beat(9999)), timeout=1200, stall=None) == "stopped after 20 minutes"
    path.write_text(json.dumps({"type": "system", "subtype": "background_tasks_changed",
                                "tasks": [{"description": "Serve the app"}]}) + "\n")
    assert wait(FakeRun(monkeypatch, ends=3000)) == ""                                    # quiet, but waiting for a job


# --- messages sent while a run is going ---

def test_parse_stream_takes_the_last_turn():
    turn = lambda text, **k: json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text,
                                         "num_turns": 2, "total_cost_usd": 1.0} | k)
    r = parse_stream([turn('{"reply": "one"}'), turn('{"reply": "one and two"}', total_cost_usd=1.5)])
    assert r.ok and r.data == {"reply": "one and two"} and r.turns == 4 and r.cost == 1.5
    r = parse_stream([turn("Overloaded", is_error=True), turn('{"reply": "both"}')])
    assert r.ok and not r.error


def inbox_run(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(claude.time, "monotonic", lambda: clock[0])
    path, log = tmp_path / "inbox.jsonl", tmp_path / "run.jsonl"
    log.write_text("")
    box, runlog = claude.Inbox(), claude.RunLog(log)

    def says(*events):
        with log.open("a") as f:
            f.writelines(json.dumps(e) + "\n" for e in events)
        box.check(runlog)
        return path.read_text().endswith("END\n")
    return box, path, says, clock


def took_in(box, mid):
    uid = next(u for u, m in box.sent.items() if m == mid)
    return {"type": "user", "uuid": uid, "isReplay": True, "message": {"role": "user", "content": "x"}}


DONE = {"type": "result", "subtype": "success"}


def test_inbox_passes_messages_on_and_closes_when_all_are_answered(tmp_path, monkeypatch):
    box, path, says, clock = inbox_run(tmp_path, monkeypatch)
    assert box.send(1, "while the container starts")
    box.open(path, "the prompt")
    assert box.send(2, "mid-way")
    texts = [json.loads(x)["message"]["content"] for x in path.read_text().splitlines()]
    assert texts[0] == "the prompt" and texts[1].startswith("while the") and texts[2].startswith("mid-way")
    assert not says(took_in(box, 1), took_in(box, 2)) and box.given == [1, 2]
    assert box.send(3, "as it writes its reply")
    assert not says(DONE)                                              # another turn is coming, for that one
    assert not says({"type": "system", "subtype": "init"}, took_in(box, 3))
    assert says(DONE) and box.given == [1, 2, 3]
    assert not box.send(4, "after it's done") and says()               # for the next run


def test_inbox_never_holds_a_run_up_for_good(tmp_path, monkeypatch):
    jobs = lambda *kinds: {"type": "system", "subtype": "background_tasks_changed",
                           "tasks": [{"description": "x", "task_type": k} for k in kinds]}
    box, path, says, clock = inbox_run(tmp_path, monkeypatch)
    box.open(path, "p")
    box.send(1, "never taken in")
    assert not says(DONE)
    clock[0] = claude.TAKE_IN_S
    assert says() and box.given == []

    for d in ("server", "agent"):
        (tmp_path / d).mkdir()
    box, path, says, clock = inbox_run(tmp_path / "server", monkeypatch)
    box.open(path, "p")
    assert says(jobs("local_bash"), DONE)                              # a server left running
    box, path, says, clock = inbox_run(tmp_path / "agent", monkeypatch)
    box.open(path, "p")
    assert not says(jobs("local_agent"), DONE)                         # an agent: I can still add something
    assert not says(jobs(), {"type": "system", "subtype": "init"})
    assert says(DONE)
