import json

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
