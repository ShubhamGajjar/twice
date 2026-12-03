"""Codex, Antigravity CLI, OpenCode and Gemini CLI adapters, on synthetic logs shaped like the real ones."""

import json
import sqlite3

from twice import sources
from twice.cli import main
from twice.mine import turns_from_session
from twice.model import ASSISTANT, DENIAL, HUMAN, INTERRUPT, TOOL_RESULT
from twice.sources import antigravity, codex, gemini, opencode
from twice.store import read_jsonl

# --- Codex -----------------------------------------------------------------


def _codex_rollout(home, session_id="019d0000-aaaa-7000-8000-000000000001", cwd="/work/api"):
    def rec(minute, rtype, payload):
        return json.dumps({"timestamp": f"2026-11-20T10:{minute:02d}:00.000Z", "type": rtype, "payload": payload})

    usage = {"input_tokens": 5000, "cached_input_tokens": 4000, "cache_write_input_tokens": 0, "output_tokens": 60,
             "reasoning_output_tokens": 0, "total_tokens": 5060}
    lines = [
        rec(0, "session_meta", {"id": session_id, "cwd": cwd, "git": {"branch": "main", "commit_hash": "abc"}}),
        rec(0, "turn_context", {"cwd": cwd, "model": "gpt-test"}),
        rec(1, "response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}),
        rec(1, "event_msg", {"type": "user_message", "message": "Add a health check endpoint"}),
        rec(2, "response_item", {"type": "function_call", "name": "exec_command", "arguments": json.dumps({"cmd": "git push origin main"}), "call_id": "c1"}),
        rec(2, "event_msg", {"type": "token_count", "info": {"total_token_usage": usage, "last_token_usage": usage}}),
        rec(2, "event_msg", {"type": "token_count", "info": {"total_token_usage": usage, "last_token_usage": usage}}),  # repeated
        rec(3, "response_item", {"type": "function_call_output", "call_id": "c1", "output": "exec command rejected by user"}),
        rec(4, "event_msg", {"type": "user_message", "message": "No, never push without asking me first."}),
        rec(5, "response_item", {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch\n*** Update File: app/health.py\n@@\n+ok\n*** End Patch", "call_id": "c2"}),
        rec(5, "response_item", {"type": "custom_tool_call_output", "call_id": "c2", "output": "Success"}),
        rec(6, "response_item", {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Added the endpoint."}]}),
        rec(6, "event_msg", {"type": "token_count", "info": {"total_token_usage": {**usage, "total_tokens": 10120}, "last_token_usage": usage}}),
        rec(7, "event_msg", {"type": "turn_aborted", "reason": "interrupted"}),
        rec(8, "event_msg", {"type": "user_message", "message": "Stop, I said don't touch the tests."}),
    ]
    path = home / "sessions" / "2026" / "11" / "20" / f"rollout-2026-11-20T10-00-00-{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def test_codex_session_events(tmp_path):
    path = _codex_rollout(tmp_path)
    assert codex.discover(tmp_path) == [path]
    session = codex.load_session(path)
    assert (session.id, session.project, session.git_branch, session.model) == (
        "019d0000-aaaa-7000-8000-000000000001", "/work/api", "main", "gpt-test")
    kinds = [e.kind for e in session.events]
    assert kinds == [HUMAN, ASSISTANT, DENIAL, HUMAN, ASSISTANT, TOOL_RESULT, ASSISTANT, INTERRUPT, HUMAN]
    assert session.events[0].text == "Add a health check endpoint"  # injected context is not a message
    assert session.events[1].tool_calls[0].target == "git push origin main"
    assert session.events[1].cost.calls == 1  # the repeated token count is counted once
    assert (session.events[1].cost.input_tokens, session.events[1].cost.cached_tokens) == (1000, 4000)
    assert session.events[4].tool_calls[0].target == "app/health.py"


def test_codex_corrections_are_found(tmp_path):
    session = codex.load_session(_codex_rollout(tmp_path))
    turns = turns_from_session(session)
    texts = {t.text: t for t in turns}
    push = texts["No, never push without asking me first."]
    assert push.is_candidate and "denial" in push.signals and push.source == "codex"
    tests = texts["Stop, I said don't touch the tests."]
    assert tests.is_candidate and "interrupt" in tests.signals


# --- Gemini CLI ------------------------------------------------------------


def _gemini_chat(home, project="/work/site"):
    folder = home / "tmp" / "site"
    (folder / "chats").mkdir(parents=True)
    (folder / ".project_root").write_text(project)
    tokens = {"input": 3000, "output": 40, "cached": 2000, "thoughts": 10, "tool": 0, "total": 3050}
    messages = [
        {"id": "m1", "timestamp": "2026-11-20T09:00:00Z", "type": "user", "content": [{"text": "Write the about page"}]},
        {"id": "m2", "timestamp": "2026-11-20T09:01:00Z", "type": "gemini", "content": "Here it is.", "model": "gemini-test",
         "tokens": tokens, "toolCalls": [{"id": "t1", "name": "write_file", "args": {"file_path": "about.md"}, "status": "success"}]},
        {"id": "m3", "timestamp": "2026-11-20T09:02:00Z", "type": "user", "content": [{"text": "/stats"}]},
        {"id": "m4", "timestamp": "2026-11-20T09:03:00Z", "type": "user", "content": [{"text": "No, you used em dashes again."}]},
        {"id": "m5", "timestamp": "2026-11-20T09:04:00Z", "type": "gemini", "content": "", "model": "gemini-test", "tokens": tokens,
         "toolCalls": [{"id": "t2", "name": "run_shell_command", "args": {"command": "rm -rf build"}, "status": "cancelled"}]},
        {"id": "m6", "timestamp": "2026-11-20T09:05:00Z", "type": "info", "content": "Request cancelled."},
        {"id": "m7", "timestamp": "2026-11-20T09:06:00Z", "type": "user", "content": [{"text": "Don't delete the build folder."}]},
    ]
    path = folder / "chats" / "session-2026-11-20T09-00-ab12cd34.json"
    path.write_text(json.dumps({"sessionId": "ab12cd34-0000-4000-8000-000000000000", "startTime": "2026-11-20T09:00:00Z", "messages": messages}))
    return path


def test_gemini_session_events(tmp_path):
    path = _gemini_chat(tmp_path)
    assert gemini.discover(tmp_path) == [path]
    session = gemini.load_session(path)
    assert session.project == "/work/site" and session.model == "gemini-test"
    kinds = [e.kind for e in session.events]
    assert kinds == [HUMAN, ASSISTANT, TOOL_RESULT, HUMAN, ASSISTANT, DENIAL, INTERRUPT, HUMAN]  # /stats is skipped
    cost = session.events[1].cost
    assert (cost.input_tokens, cost.cached_tokens, cost.output_tokens) == (1000, 2000, 50)
    turns = {t.text: t for t in turns_from_session(session)}
    assert turns["No, you used em dashes again."].is_candidate
    assert {"denial", "interrupt"} <= set(turns["Don't delete the build folder."].signals)


# --- Antigravity CLI (agy) -------------------------------------------------


def _agy_conversation(home, conversation="44c22b38-dfb5-4220-920d-200fd650a326", project="/work/site", parent=""):
    """One agy conversation: the transcript under brain/, the project folder in the summary database."""
    product = home / "antigravity-cli"
    logs = product / "brain" / conversation / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)

    def step(i, source, kind, **fields):
        return {"step_index": i, "source": source, "type": kind, "status": fields.pop("status", "DONE"),
                "created_at": f"2026-11-29T18:{40 + i:02d}:00Z", **fields}

    def request(text, settings=False):
        extra = "\n<USER_SETTINGS_CHANGE>\nThe user changed setting `Model Selection`.\n</USER_SETTINGS_CHANGE>" if settings else ""
        return f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: now.\n</ADDITIONAL_METADATA>{extra}"

    usage = {"input_tokens": 1000, "cache_read_tokens": 9000, "output_tokens": 50}
    steps = [
        step(0, "USER_EXPLICIT", "USER_INPUT", content=request("Write the landing page copy.", settings=True)),
        step(1, "MODEL", "PLANNER_RESPONSE", model="gemini-test", tool_calls=[{"name": "edit_file", "args": {"Path": "/work/site/index.html"}}], **usage),
        step(2, "MODEL", "GENERIC", content="Made 1 replacement."),
        step(3, "MODEL", "PLANNER_RESPONSE", model="gemini-test", content="Done \u2014 the copy is in.", **usage),
        step(4, "USER_EXPLICIT", "USER_INPUT", content=request("No, you used em dashes again.")),
        step(5, "SYSTEM", "SYSTEM_MESSAGE", content="<SYSTEM_MESSAGE>server restart</SYSTEM_MESSAGE>"),
        step(6, "MODEL", "PLANNER_RESPONSE", model="gemini-test", tool_calls=[{"name": "run_command", "args": {"CommandLine": "rm -rf build"}}], **usage),
        step(7, "MODEL", "GENERIC", status="ERROR", error="permission check failed for unsandboxed \"rm -rf build\": user denied permission to run command:\nrm -rf build"),
        step(8, "MODEL", "PLANNER_RESPONSE", model="gemini-test", status="CANCELED"),
        step(9, "USER_IMPLICIT", "USER_INPUT", content="(opened file index.html)"),
        step(10, "USER_EXPLICIT", "USER_INPUT", content=request("/compact")),
        step(11, "USER_EXPLICIT", "USER_INPUT", content=request("Don't delete the build folder.")),
    ]
    path = logs / "transcript_full.jsonl"
    path.write_text("".join(json.dumps(s) + "\n" for s in steps))
    db = sqlite3.connect(product / "conversation_summaries.db")
    db.execute("create table if not exists conversation_summaries (conversation_id text primary key, workspace_uris text not null,"
               " parent_conversation_id text not null default '', nesting_depth integer not null default 0)")
    db.execute("insert or replace into conversation_summaries values (?, ?, ?, ?)",
               (conversation, json.dumps([f"file://{project.replace(' ', '%20')}"]), parent, 1 if parent else 0))
    db.commit()
    db.close()
    return path


def test_antigravity_conversation_events(tmp_path):
    path = _agy_conversation(tmp_path, project="/work/my site")
    assert antigravity.discover(tmp_path) == [path]
    assert antigravity.discover(tmp_path / "antigravity-cli") == [path]  # pointed straight at the product folder
    session = antigravity.load_session(path)
    assert session.id == "44c22b38-dfb5-4220-920d-200fd650a326" and session.project == "/work/my site" and session.model == "gemini-test"
    kinds = [e.kind for e in session.events]
    # implicit input, the system message and /compact are skipped
    assert kinds == [HUMAN, ASSISTANT, TOOL_RESULT, ASSISTANT, HUMAN, ASSISTANT, DENIAL, INTERRUPT, HUMAN]
    assert session.events[0].text == "Write the landing page copy."  # agy's metadata blocks are dropped
    assert session.events[1].tool_calls[0].target == "/work/site/index.html"
    assert session.events[6].tool_name == "run_command" and session.events[6].text == ""  # agy's message isn't the developer's
    cost = session.events[1].cost
    assert (cost.input_tokens, cost.cached_tokens, cost.output_tokens) == (1000, 9000, 50)
    turns = {t.text: t for t in turns_from_session(session)}
    assert turns["No, you used em dashes again."].is_candidate
    assert {"denial", "interrupt"} <= set(turns["Don't delete the build folder."].signals)


def test_antigravity_skips_subagents_and_finds_the_folder_without_the_database(tmp_path):
    sub = _agy_conversation(tmp_path, conversation="5ub00000-0000-0000-0000-000000000000", parent="44c22b38")
    assert antigravity.load_sessions(sub) == []
    other = tmp_path / "other"
    path = _agy_conversation(other)
    (other / "antigravity-cli" / "conversation_summaries.db").unlink()
    (other / "antigravity-cli" / "cache").mkdir()
    (other / "antigravity-cli" / "cache" / "last_conversations.json").write_text(json.dumps({"/work/elsewhere": "44c22b38-dfb5-4220-920d-200fd650a326"}))
    assert antigravity.load_session(path).project == "/work/elsewhere"
    # deleted in agy (`agy conversations clean`): the transcript stays, but it's no longer the developer's history
    (other / "antigravity-cli" / "conversations").mkdir()
    assert antigravity.load_sessions(path) == []
    (other / "antigravity-cli" / "conversations" / "44c22b38-dfb5-4220-920d-200fd650a326.db").write_bytes(b"")
    assert antigravity.load_sessions(path) != []


# --- OpenCode --------------------------------------------------------------


def _opencode_db(root):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "opencode.db")
    db.executescript("""
        create table session_v2 (id text primary key, project_id text, parent_id text, slug text, directory text,
                                 title text, version text, time_created integer, time_updated integer);
        create table session_message (id text primary key, session_id text, type text, seq integer,
                                      time_created integer, time_updated integer, data text);
        create table session (id text primary key, project_id text, parent_id text, slug text, directory text,
                              title text, version text, time_created integer, time_updated integer);
        create table message (id text primary key, session_id text, time_created integer, time_updated integer, data text);
        create table part (id text primary key, message_id text, session_id text, time_created integer, time_updated integer, data text);
    """)
    t0 = 1795900000000
    db.execute("insert into session_v2 values ('ses_new', 'p', null, 's', '/work/cli', 't', '2', ?, ?)", (t0, t0))
    db.execute("insert into session_v2 values ('ses_child', 'p', 'ses_new', 's', '/work/cli', 't', '2', ?, ?)", (t0, t0))
    tokens = {"input": 40, "output": 30, "reasoning": 5, "cache": {"read": 9000, "write": 100}}
    rows = [
        ("user", {"text": "Rename the config flag", "files": []}),
        ("assistant", {"content": [{"type": "tool", "id": "c1", "name": "edit", "state": {"status": "completed", "input": {"path": "cli.py"}}}],
                       "tokens": tokens, "model": {"id": "qwen-test", "providerID": "ollama"}}),
        ("user", {"text": "No, keep the old flag as an alias.", "files": []}),
        ("assistant", {"content": [{"type": "tool", "id": "c2", "name": "bash", "state": {"status": "error", "input": {"command": "npm publish"},
                       "error": {"type": "permission.rejected", "message": "The user rejected permission to use this specific tool call with the following feedback: never publish from here"}}}],
                       "tokens": tokens, "model": {"id": "qwen-test", "providerID": "ollama"}}),
        ("assistant", {"content": [{"type": "tool", "id": "c3", "name": "bash", "state": {"status": "error", "input": {"command": "curl x"},
                       "error": {"type": "permission.denied", "message": "The user has specified a rule which prevents you from using this tool"}}}],
                       "tokens": tokens, "model": {"id": "qwen-test", "providerID": "ollama"}}),
    ]
    for seq, (kind, data) in enumerate(rows):
        db.execute("insert into session_message values (?, 'ses_new', ?, ?, ?, ?, ?)",
                   (f"msg{seq}", kind, seq, t0 + seq * 60000, t0 + seq * 60000, json.dumps({"time": {"created": t0 + seq * 60000}, **data})))
    # an older session in the earlier layout
    db.execute("insert into session values ('ses_old', 'p', null, 's', '/work/old', 't', '1', ?, ?)", (t0, t0))
    legacy = [
        ("m1", {"role": "user", "time": {"created": t0}}, [{"type": "text", "text": "Summarize the README"}]),
        ("m2", {"role": "assistant", "modelID": "gemma-test", "time": {"created": t0 + 1000, "completed": t0 + 2000},
                "error": {"name": "MessageAbortedError", "data": {"message": "Aborted"}}},
         [{"type": "text", "text": "The README says"}, {"type": "step-finish", "tokens": tokens}]),
        ("m3", {"role": "user", "time": {"created": t0 + 3000}}, [{"type": "text", "text": "Stop, that's the wrong file."}]),
    ]
    for msg_id, data, parts in legacy:
        db.execute("insert into message values (?, 'ses_old', ?, ?, ?)", (msg_id, data["time"]["created"], 0, json.dumps(data)))
        for i, part in enumerate(parts):
            db.execute("insert into part values (?, ?, 'ses_old', 0, 0, ?)", (f"{msg_id}p{i}", msg_id, json.dumps(part)))
    db.commit()
    db.close()
    return root / "opencode.db"


def test_opencode_both_layouts(tmp_path):
    path = _opencode_db(tmp_path / "opencode")
    assert opencode.discover(tmp_path / "opencode") == [path]
    sessions = {s.id: s for s in opencode.load_sessions(path)}
    assert set(sessions) == {"ses_new", "ses_old"}  # the subagent session is skipped
    new = sessions["ses_new"]
    assert new.project == "/work/cli" and new.model == "qwen-test"
    kinds = [e.kind for e in new.events]
    assert kinds == [HUMAN, ASSISTANT, TOOL_RESULT, HUMAN, ASSISTANT, DENIAL, ASSISTANT, TOOL_RESULT]
    denial = new.events[5]
    assert denial.text == "never publish from here" and denial.tool_name == "bash"
    assert new.events[7].is_error  # a permission rule said no, not the developer
    cost = new.events[4].cost
    assert (cost.calls, cost.input_tokens, cost.cached_tokens, cost.output_tokens) == (1, 140, 9000, 35)
    old = sessions["ses_old"]
    assert [e.kind for e in old.events] == [HUMAN, ASSISTANT, INTERRUPT, HUMAN]
    turn = turns_from_session(old)[0]
    assert turn.is_candidate and "interrupt" in turn.signals


# --- All of them -----------------------------------------------------------


def test_mine_reads_every_agent_and_skips_replays(tmp_path, workdir, capsys):
    codex_home, gemini_home, opencode_home = tmp_path / "codex", tmp_path / "gemini", tmp_path / "opencode"
    _codex_rollout(codex_home)
    _codex_rollout(codex_home, session_id="019d0000-bbbb-7000-8000-000000000002", cwd="/work/.twice-replays/case-none-1-x")
    _gemini_chat(gemini_home)
    _agy_conversation(gemini_home)  # agy and Gemini CLI share ~/.gemini
    _agy_conversation(gemini_home, conversation="2e9a0000-0000-0000-0000-000000000000", project="/work/.twice-replays/case-file-1-y")
    _opencode_db(opencode_home)
    args = ["--codex-dir", str(codex_home), "--antigravity-dir", str(gemini_home), "--gemini-dir", str(gemini_home),
            "--opencode-dir", str(opencode_home)]
    assert main(["sources", *args]) == 0
    out = capsys.readouterr().out
    assert "Codex            2 session files" in out and "OpenCode         1 database" in out
    assert "Antigravity CLI  2 conversations" in out
    assert main(["mine", *args, "--workdir", str(workdir)]) == 0
    turns = read_jsonl(workdir / "turns.jsonl")
    assert {t["source"] for t in turns} == {"codex", "antigravity", "gemini", "opencode"}
    assert not any(".twice-replays" in t["project"] for t in turns)  # twice's own replays are never mined
    meta = json.loads((workdir / "meta.json").read_text())
    assert meta["sources"] == {"codex": 1, "antigravity": 1, "gemini": 1, "opencode": 2}
    assert main(["mine", "--source", "gemini", *args, "--workdir", str(workdir)]) == 0
    assert {t["source"] for t in read_jsonl(workdir / "turns.jsonl")} == {"gemini"}


def test_find_session_for_case_prompts(tmp_path):
    _codex_rollout(tmp_path / "codex")
    found = sources.find_session("codex", tmp_path / "codex", "019d0000-aaaa-7000-8000-000000000001")
    assert found is not None and found.source == "codex"
    assert sources.find_session("codex", tmp_path / "codex", "missing") is None
    _agy_conversation(tmp_path / "gemini")
    found = sources.find_session("antigravity", tmp_path / "gemini", "44c22b38-dfb5-4220-920d-200fd650a326")
    assert found is not None and found.events[0].text == "Write the landing page copy."
    assert sources.is_replay("/x/.twice-replays/c-1") and not sources.is_replay("/x/app")


def test_settings_from_before_other_agents_still_read_every_agent(tmp_path):
    from twice.pipeline import roots_from_meta

    roots = roots_from_meta({"root": str(tmp_path / "claude")})
    assert roots["claude-code"] == tmp_path / "claude" and {"codex", "antigravity", "gemini", "opencode"} <= set(roots)
    assert roots_from_meta({"roots": {"codex": str(tmp_path)}}) == {"codex": tmp_path}
