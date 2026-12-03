"""Replay runners for Codex, OpenCode, Antigravity CLI, and Claude Code with a local model."""

import json
from pathlib import Path

import pytest

from twice.agent import ClaudeCodeAgent, parse_stream
from twice.checks import Evidence, evaluate
from twice.runners import (
    AntigravityAgent,
    CodexAgent,
    OpenCodeAgent,
    call,
    make_agent,
    parse_antigravity,
    parse_codex,
    parse_opencode,
)

# Trimmed from a real `codex exec --json` run with a local model on a toy repository.
CODEX_STREAM = [
    {"type": "thread.started", "thread_id": "01a224b4"},
    {"type": "item.completed", "item": {"id": "item_0", "type": "error", "message": "Model metadata not found."}},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "item_2", "type": "command_execution", "command": "/bin/zsh -lc 'cat app.py'", "exit_code": 0, "status": "completed"}},
    {"type": "item.completed", "item": {"id": "item_4", "type": "file_change", "changes": [{"path": "app.py", "kind": "update"}], "status": "completed"}},
    {"type": "item.completed", "item": {"id": "item_8", "type": "agent_message", "text": "Done! Added `farewell(name)` to `app.py`."}},
    {"type": "turn.completed", "usage": {"input_tokens": 21732, "cached_input_tokens": 16286, "output_tokens": 214}},
]

# Trimmed from a real `opencode run --format json` run with a local model.
OPENCODE_STREAM = [
    {"type": "step_start", "part": {"type": "step-start"}},
    {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"status": "completed", "input": {"path": "app.py"}}}},
    {"type": "step_finish", "part": {"type": "step-finish", "reason": "tool-calls", "cost": 0, "tokens": {"input": 30, "output": 36, "reasoning": 0, "cache": {"read": 10895, "write": 0}}}},
    {"type": "tool_use", "part": {"type": "tool", "tool": "bash", "state": {"status": "error", "input": {"command": "git push"},
                                                                                "error": "The user has specified a rule which prevents you from using this tool"}}},
    {"type": "text", "part": {"type": "text", "text": "Done. The `farewell(name)` function has been added."}},
    {"type": "step_finish", "part": {"type": "step-finish", "reason": "stop", "cost": 0, "tokens": {"input": 63, "output": 46, "reasoning": 0, "cache": {"read": 11172, "write": 0}}}},
]

# Trimmed from real `agy --print --output-format stream-json` runs on a toy repository.
def _step(index, **fields):
    return {"event": "step_update", "step_update": {"conversation_id": "44c22b38", "step_index": index, **fields}}


AGY_STREAM = [
    {"event": "init", "conversation_id": "44c22b38", "init": {"model": "gemini-3.8-flash-low", "cwd": "/work", "permission_mode": "request-review"}},
    _step(0, state="DONE", step_type="user_input"),
    _step(1, state="DONE", step_type="agent_response", usage={"input_tokens": 11575, "output_tokens": 88, "cache_read_tokens": 0}),
    _step(2, state="ACTIVE", step_type="tool", tool_name="read_file", tool_info={"name": "read_file", "parameters": {"Path": "/work/app.py"}}),
    _step(2, state="DONE", step_type="tool", tool_name="read_file", tool_info={"name": "read_file", "parameters": {"Path": "/work/app.py"}, "output": "2 lines"}),
    _step(4, state="DONE", step_type="tool", tool_name="edit_file", tool_info={"name": "edit_file", "parameters": {"Path": "/work/app.py"}}),
    _step(6, state="ERROR", step_type="tool", tool_name="run_command", tool_info={"name": "run_command", "parameters": {"CommandLine": "git push"}, "error": {
        "type": "TOOL_ERROR", "message": "permission check failed for unsandboxed \"git push\": user denied permission to run command:\ngit push"}}),
    _step(5, state="ACTIVE", step_type="agent_response", text_delta="Added "),
    _step(5, state="DONE", step_type="agent_response", text_delta="`farewell(name)`."),
    {"event": "result", "result": {"conversation_id": "44c22b38", "status": "SUCCESS", "response": "Added `farewell(name)`.", "num_turns": 1,
                                   "usage": {"input_tokens": 16155, "output_tokens": 348, "thinking_tokens": 0, "cache_read_tokens": 19257, "total_tokens": 16503}}},
]


def _lines(events):
    return [json.dumps(e) for e in events]


def test_parse_codex():
    run = parse_codex(_lines(CODEX_STREAM))
    assert not run.is_error and run.final_text.startswith("Done!")
    assert [c["name"] for c in run.tool_calls] == ["Bash", "Edit"]
    assert run.tool_calls[0]["raw_name"] == "command_execution"
    assert run.tokens == 21946
    failed = parse_codex(_lines([{"type": "turn.failed", "error": {"message": "model not found"}}]))
    assert failed.is_error and failed.error == "model not found"


def test_parse_opencode():
    run = parse_opencode(_lines(OPENCODE_STREAM))
    assert not run.is_error and "farewell" in run.final_text
    assert [c["name"] for c in run.tool_calls] == ["Read", "Bash"]
    assert run.denials == [{"tool_name": "Bash", "message": "The user has specified a rule which prevents you from using this tool"}]
    assert run.tokens == 30 + 36 + 10895 + 63 + 46 + 11172 and run.cost_usd == 0
    error = parse_opencode(_lines([{"type": "error", "error": {"type": "provider.no-route", "message": "Model unavailable"}}]))
    assert error.is_error and error.error == "Model unavailable"


def test_parse_antigravity():
    run = parse_antigravity(_lines(AGY_STREAM))
    assert not run.is_error and run.final_text == "Added `farewell(name)`." and run.model == "gemini-3.8-flash-low"
    assert [c["name"] for c in run.tool_calls] == ["Read", "Edit", "Bash"]  # each call once, when it finishes
    assert run.tool_calls[0]["input"]["file_path"] == "/work/app.py" and run.tool_calls[2]["input"]["command"] == "git push"
    assert run.denials == [{"tool_name": "Bash", "message": 'permission check failed for unsandboxed "git push": user denied permission to run command:'}]
    assert run.tokens == 16155 + 19257 + 348
    interrupted = parse_antigravity(_lines([{"event": "result", "result": {"status": "ERROR", "error": "interrupted", "finished_reason": "interrupted"}}]))
    assert interrupted.is_error and interrupted.error == "interrupted"
    assert parse_antigravity(_lines(AGY_STREAM[:3])).error == "no result event"


def test_antigravity_command():
    agent = AntigravityAgent(model="gemini-3.8-flash-low", timeout=300)
    cmd = agent.command("Add farewell", ["Read", "Edit"])
    assert cmd[0] == "agy" and cmd[-2:] == ["--print", "Add farewell"]
    for flag in ("--sandbox", "--disable-slash-commands"):
        assert flag in cmd
    assert cmd[cmd.index("--mode") + 1] == "accept-edits" and cmd[cmd.index("--output-format") + 1] == "stream-json"
    assert cmd[cmd.index("--model") + 1] == "gemini-3.8-flash-low" and cmd[cmd.index("--print-timeout") + 1] == "285s"
    assert "--settings" not in cmd  # print mode refuses shell commands unless a rule allows them
    with_bash = agent.command("x", ["Bash"])
    assert json.loads(with_bash[with_bash.index("--settings") + 1]) == {"permissions": {"allow": ["command(*)"]}}


def test_codex_command_for_local_and_hosted_models(tmp_path):
    local = CodexAgent(model="ollama/qwen3:8b").command(tmp_path, "Never use em dashes.")
    assert local[:2] == ["codex", "exec"] and local[-1] == "-"
    for flag in ("--ephemeral", "--ignore-user-config", "--json", "--oss"):
        assert flag in local
    assert local[local.index("--sandbox") + 1] == "workspace-write"
    assert local[local.index("--local-provider") + 1] == "ollama" and local[local.index("--model") + 1] == "qwen3:8b"
    assert 'developer_instructions="Never use em dashes."' in local
    hosted = CodexAgent(model="gpt-test").command(tmp_path, None)
    assert "--oss" not in hosted and hosted[hosted.index("--model") + 1] == "gpt-test" and "--config" not in hosted


def test_opencode_permissions_and_local_provider():
    agent = OpenCodeAgent(model="ollama/qwen3:8b")
    config = agent.config(["Read", "Edit", "Write"])
    assert config["permission"]["bash"] == "deny" and config["permission"]["webfetch"] == "deny"
    assert "qwen3:8b" in config["provider"]["ollama"]["models"]
    assert agent.config(["Bash"])["permission"]["bash"] == "allow"
    cmd = agent.command("Write the copy")
    assert cmd[cmd.index("--model") + 1] == "ollama/qwen3:8b" and "--standalone" in cmd and cmd[-1] == "Write the copy"
    assert "provider" not in OpenCodeAgent(model="anthropic/claude-test").config([])


def test_rules_file_is_the_one_each_agent_reads(tmp_path):
    assert ClaudeCodeAgent().rules_file(tmp_path).name == "CLAUDE.md"
    assert CodexAgent().rules_file(tmp_path).name == "AGENTS.md"
    assert AntigravityAgent().rules_file(tmp_path).name == "AGENTS.md"
    assert OpenCodeAgent().rules_file(tmp_path).name == "AGENTS.md"
    (tmp_path / "CLAUDE.md").write_text("# Rules\n")
    # OpenCode reads CLAUDE.md only when there is no AGENTS.md, so a new AGENTS.md would hide it
    assert OpenCodeAgent().rules_file(tmp_path).name == "CLAUDE.md"
    (tmp_path / "GEMINI.md").write_text("# Rules\n")
    assert AntigravityAgent().rules_file(tmp_path).name == "GEMINI.md"  # agy reads both; use the one already there
    (tmp_path / "AGENTS.override.md").write_text("x")
    assert CodexAgent().rules_file(tmp_path).name == "AGENTS.override.md"


def test_claude_code_with_a_local_model(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    agent = ClaudeCodeAgent(model="ollama/qwen3:8b", max_budget_usd=1.0)
    cmd = agent.command(None, ["Read"])
    assert cmd[cmd.index("--model") + 1] == "qwen3:8b" and "--max-budget-usd" not in cmd
    env = agent.environment()
    assert env["ANTHROPIC_BASE_URL"].startswith("http://localhost:11434") and env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "qwen3:8b"
    assert "ANTHROPIC_BASE_URL" not in ClaudeCodeAgent(model="opus").environment()


def test_claude_code_reports_tokens():
    result = {"type": "result", "subtype": "success", "result": "ok", "total_cost_usd": 0.01,
              "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}}
    assert parse_stream([json.dumps(result)]).tokens == 115


def test_antigravity_aliases_and_unknown_agents():
    assert AntigravityAgent(model="ollama/x").problem() is not None  # not installed, or no local models
    # agy replaced Gemini CLI, so cases mined from Gemini CLI logs replay with agy
    assert isinstance(make_agent("gemini"), AntigravityAgent) and isinstance(make_agent("agy"), AntigravityAgent)
    with pytest.raises(ValueError):
        make_agent("cursor")
    assert make_agent("codex", model="ollama/qwen3:8b").local == "qwen3:8b"


def test_tool_call_checks_work_across_agents(tmp_path):
    check = {"type": "tool_call", "tool": "Bash", "pattern": "git push"}
    for raw in ("command_execution", "bash", "run_shell_command", "run_command"):
        ev = Evidence(cwd=Path(tmp_path), tool_calls=[call(raw, {"command": "git push origin main"})])
        assert evaluate(check, ev)[0], raw
    native = {"type": "tool_call", "tool": "run_shell_command"}
    assert evaluate(native, Evidence(cwd=Path(tmp_path), tool_calls=[call("run_shell_command", {})]))[0]


def test_every_runner_runs_in_the_copy(tmp_path, monkeypatch):
    """OpenCode takes its project folder from PWD; a stale PWD once sent a replay into the wrong folder."""
    import subprocess

    seen = []

    def fake_run(cmd, **kwargs):
        seen.append((kwargs["cwd"], kwargs["env"]["PWD"]))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("PWD", "/somewhere/else")
    for agent in (ClaudeCodeAgent(), CodexAgent(), OpenCodeAgent(), AntigravityAgent()):
        agent.run(tmp_path, "prompt", None, ["Read"])
    assert seen and all(Path(cwd) == tmp_path and pwd == str(tmp_path) for cwd, pwd in seen)
