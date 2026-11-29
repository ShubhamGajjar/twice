from twice.mine import mine, turns_from_session
from twice.sources import claude_code


def _sessions(root):
    return [claude_code.load_session(p) for p in claude_code.discover(root)]


def _by_text(turns):
    return {t.text: t for t in turns}


def test_first_message_is_never_a_turn(demo_root):
    turns = mine(_sessions(demo_root))
    texts = {t.text for t in turns}
    assert "Add a login page with a short welcome message" not in texts
    assert "Write the release notes" not in texts


def test_corrections_flagged_and_others_not(demo_root):
    turns = _by_text(mine(_sessions(demo_root)))
    assert turns["No, I said never use em dashes in UI copy. Use commas."].is_candidate
    assert turns["Again with the em dashes. Never use em dashes, use commas instead."].is_candidate
    assert turns["Why did you delete the test? Don't delete tests, fix them."].is_candidate
    assert not turns["great, thanks"].is_candidate
    assert not turns["Can you also bump the version to 1.2.0?"].is_candidate


def test_denial_feedback_becomes_its_own_turn(demo_root):
    turns = _by_text(mine(_sessions(demo_root)))
    turn = turns["Don't touch the tests folder, only the component."]
    assert turn.is_candidate and "denial" in turn.signals
    assert "rejected a Edit call" in turn.context


def test_interrupt_counts_for_next_message(demo_root):
    turns = _by_text(mine(_sessions(demo_root)))
    turn = turns["Run the test suite before pushing anything."]
    assert "interrupt" in turn.signals and turn.is_candidate
    assert "Bash git push origin main" in turn.context


def test_context_describes_agent_activity(demo_root):
    turns = _by_text(mine(_sessions(demo_root)))
    ctx = turns["No, I said never use em dashes in UI copy. Use commas."].context
    assert "Write /work/webapp/src/login.tsx" in ctx
    assert "uses em dashes" in ctx


def test_secrets_are_redacted(demo_root):
    turns = mine(_sessions(demo_root))
    joined = " ".join(t.text for t in turns)
    assert "sk-ant-api03" not in joined
    assert "[REDACTED:anthropic_key]" in joined


def test_turn_ids_are_stable(demo_root):
    first = [t.id for t in mine(_sessions(demo_root))]
    second = [t.id for t in mine(_sessions(demo_root))]
    assert first == second and len(set(first)) == len(first)


def test_threshold_controls_flagging(demo_root):
    session = _sessions(demo_root)[0]
    strict = turns_from_session(session, threshold=99)
    assert not any(t.is_candidate for t in strict)


def test_pasted_material_does_not_count():
    from twice.mine import own_words
    from twice.model import ASSISTANT, HUMAN, Event, Session

    pasted = "<pasted_content id=\"a1\">Meeting notes: no, don't do that again. I said stop.</pasted_content id=\"a1\">"
    assert own_words(pasted + " summarize this") == "[pasted text] summarize this"
    assert own_words("[Pasted text #2 +40 lines] what does this mean?") == "[pasted text] what does this mean?"
    assert own_words("<pasted_content id=b>cut off, never closed again") == "[pasted text]"
    assert own_words("No, I said never.") == "No, I said never."
    session = Session(id="s", path="", source="t", project="/p", git_branch="", events=[
        Event(kind=HUMAN, uuid="1", timestamp="t1", text="start"),
        Event(kind=ASSISTANT, uuid="2", timestamp="t2", text="ok"),
        Event(kind=HUMAN, uuid="3", timestamp="t3", text=pasted + " summarize this"),
        Event(kind=ASSISTANT, uuid="4", timestamp="t4", text="done"),
        Event(kind=HUMAN, uuid="5", timestamp="t5", text=pasted + " no, I said keep it short"),
    ])
    first, second = turns_from_session(session)
    assert not first.is_candidate and first.text == "[pasted text] summarize this"
    assert second.is_candidate and "i_said" in second.signals


def test_cost_of_the_response_is_recorded(tmp_path):
    from tests.conftest import SessionWriter

    usage = {"input_tokens": 10, "cache_creation_input_tokens": 90, "cache_read_input_tokens": 1000, "output_tokens": 50}
    w = SessionWriter("sess-cost", "/work/app")
    # Every record is one minute apart; each API call below writes 2 records (thinking, then text or tool).
    w.human("Write the welcome copy")
    w.assistant("Here it is, with an em dash.", usage=usage)
    w.human("No, I said no em dashes.")  # minute 4
    w.assistant(tools=[("t1", "Edit", {"file_path": "/work/app/copy.txt"})], usage=usage)
    w.tool_ok("t1")
    w.assistant("Fixed: commas instead.", usage=usage)  # ends at minute 9
    w.human("thanks")
    session = claude_code.load_session(w.write(tmp_path))
    correction, thanks = turns_from_session(session)
    assert correction.text == "No, I said no em dashes."
    cost = correction.cost
    assert (cost.calls, cost.input_tokens, cost.cached_tokens, cost.output_tokens) == (2, 200, 2000, 100)
    assert cost.tokens == 2300
    assert cost.seconds == 300.0
    assert thanks.cost.calls == 0 and thanks.cost.seconds == 0.0


def test_turns_without_cost_still_load():
    from twice.model import Turn

    row = {"id": "s:1", "session_id": "s", "source": "t", "project": "", "git_branch": "", "timestamp": "",
           "text": "no", "context": "", "signals": [], "score": 1.0, "is_candidate": True}
    assert Turn.from_dict(row).cost.tokens == 0
    turn = Turn.from_dict({**row, "cost": {"calls": 1, "output_tokens": 5, "seconds": 2.0}})
    assert Turn.from_dict(turn.to_dict()).cost.output_tokens == 5
