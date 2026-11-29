import io
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from twice import auto, pipeline, store
from twice.agent import pick_replay_root
from twice.cli import main

REPO = Path(__file__).resolve().parents[1]
FROZEN = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)  # a few days after the demo sessions


@pytest.fixture
def mined(demo_root, workdir, monkeypatch):
    monkeypatch.setattr(auto, "now", lambda: FROZEN)
    turns, meta, _ = pipeline.mine_into(workdir, demo_root)
    pipeline.write_report(workdir, turns, meta)
    return workdir


def test_meta_records_latest_model(mined):
    assert store.read_json(mined / store.META)["latest_model"] == "claude-test-1"


def test_pending_finds_the_repeated_correction(mined):
    items = auto.pending(mined, cwd="/work/webapp")
    assert len(items) == 1
    item = items[0]
    assert item["sessions"] == 2 and item["this_project"]
    assert any("em dashes" in e for e in item["examples"])
    assert item["latest_turn"].startswith("sess-b:")
    assert not auto.pending(mined, cwd="/elsewhere")[0]["this_project"]


def test_old_corrections_are_not_raised(mined, monkeypatch):
    monkeypatch.setattr(auto, "now", lambda: datetime(2027, 3, 1, tzinfo=timezone.utc))
    assert auto.pending(mined) == []
    assert auto.pending(mined, recent_days=None)


def test_note_is_given_once(mined, monkeypatch):
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    note = auto.session_start_note(mined, "/work/webapp")
    assert note.startswith("[twice]")
    assert "2 sessions" in note and "(this project)" in note
    assert "Run twice with:" in note
    assert auto.session_start_note(mined, "/work/webapp") is None
    assert auto.pending(mined, include_surfaced=True)


def test_pending_command_still_lists_raised_corrections(mined, capsys):
    auto.session_start_note(mined, None)  # the note marks it as raised
    assert main(["pending", "--json", "--workdir", str(mined)]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1  # the skill can still act on it


def test_dismiss_stops_it(mined, capsys):
    item = auto.pending(mined)[0]
    assert main(["dismiss", "--turns", *item["turn_ids"], "--workdir", str(mined)]) == 0
    assert "won't raise them again" in capsys.readouterr().out
    assert auto.pending(mined) == []
    assert auto.session_start_note(mined, None) is None


def test_model_change_note(mined):
    auto.mark(mined, "surfaced", [i for item in auto.pending(mined) for i in item["turn_ids"]])
    state = auto.load_state(mined)
    state["rules_tested_with"] = "claude-old-1"
    auto.save_state(mined, state)
    note = auto.session_start_note(mined, None)
    assert "claude-old-1" in note and "claude-test-1" in note
    assert auto.session_start_note(mined, None) is None  # only once per model


def test_refresh_is_throttled_and_locked(demo_root, workdir, monkeypatch):
    monkeypatch.setattr(auto, "now", lambda: FROZEN)
    store.ensure_workdir(workdir)
    store.write_json(workdir / store.META, {"root": str(demo_root)})
    assert auto.refresh(workdir) is True
    assert (workdir / store.REPORT_JSON).exists()
    assert auto.refresh(workdir) is False  # ran less than a minute ago
    with store.lock(workdir) as got:
        assert got
        assert auto.refresh(workdir, force=True) is False  # another process holds the lock
    assert auto.refresh(workdir, force=True) is True
    assert not auto.is_stale(workdir)


def _hook(monkeypatch, capsys, workdir, payload):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert main(["hook", "session-start", "--workdir", str(workdir)]) == 0
    return capsys.readouterr().out


def test_session_start_hook_output(mined, monkeypatch, capsys):
    monkeypatch.setattr(auto, "refresh_in_background", lambda: None)
    assert _hook(monkeypatch, capsys, mined, {"source": "resume", "cwd": "/work/webapp"}) == ""
    out = json.loads(_hook(monkeypatch, capsys, mined, {"source": "startup", "cwd": "/work/webapp"}))
    context = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "em dashes" in context
    assert _hook(monkeypatch, capsys, mined, {"source": "startup"}) == ""  # already raised


def test_hooks_never_fail(workdir, monkeypatch, capsys):
    store.ensure_workdir(workdir)
    (workdir / store.REPORT_JSON).write_text("{not json")
    (workdir / auto.STATE).write_text("[]")
    monkeypatch.setattr(auto, "refresh_in_background", lambda: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("garbage"))
    assert main(["hook", "session-start", "--workdir", str(workdir)]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert main(["hook", "session-end", "--workdir", str(workdir / "missing" / "deeper")]) == 0


def test_pending_command(mined, capsys):
    assert main(["pending", "--workdir", str(mined), "--cwd", "/work/webapp"]) == 0
    out = capsys.readouterr().out
    assert "2 sessions" in out and "latest turn:" in out
    assert main(["pending", "--json", "--workdir", str(mined)]) == 0
    assert json.loads(capsys.readouterr().out)[0]["sessions"] == 2


def test_pick_replay_root(tmp_path):
    from conftest import make_repo

    trusted_dir = tmp_path / "code"
    repo = trusted_dir / "app"
    make_repo(repo, {"a.txt": "a"})
    config = tmp_path / "claude.json"
    config.write_text(json.dumps({"projects": {str(trusted_dir.resolve()): {"hasTrustDialogAccepted": True}}}))
    default = tmp_path / "home" / ".twice" / "replays"
    assert pick_replay_root(default, [str(repo)], config) == trusted_dir.resolve() / ".twice-replays"
    config.write_text(json.dumps({"projects": {str(default): {"hasTrustDialogAccepted": True}}}))
    assert pick_replay_root(default, [str(repo)], config) == default
    config.write_text(json.dumps({"projects": {}}))
    assert pick_replay_root(default, [str(repo)], config) is None


def test_case_new_with_check_and_prompt(tmp_path, workdir, capsys):
    from test_cli import _case_setup

    _case_setup(tmp_path, workdir)
    check = json.dumps({"type": "diff_regex", "pattern": "\\u2014"})
    args = ["case", "new", "--lesson", "1", "--rule", "No em dashes.", "--check", check,
            "--prompt", "Write the welcome message. Keep it short.", "--id", "dash", "--workdir", str(workdir)]
    assert main(args) == 0
    assert "Next: twice replay dash" in capsys.readouterr().out
    case = json.loads((workdir / "cases" / "dash.json").read_text())
    assert case["checks"] == [{"type": "diff_regex", "pattern": "\\u2014"}]
    assert case["prompt"] == "Write the welcome message. Keep it short."
    assert main(["case", "new", "--lesson", "1", "--check", "{bad", "--workdir", str(workdir)]) == 1


def test_launcher_runs_bundled_source(tmp_path):
    script = REPO / "scripts" / "twice"
    out = subprocess.run(["bash", str(script), "--version"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert out.returncode == 0 and out.stdout.startswith("twice ")
    hook = subprocess.run(
        ["bash", str(script), "hook", "session-start", "--workdir", str(tmp_path / "w")],
        input='{"source": "resume"}', cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert hook.returncode == 0 and hook.stdout == ""


def test_plugin_files_are_consistent():
    plugin = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text())
    hooks = json.loads((REPO / "hooks" / "hooks.json").read_text())["hooks"]
    import twice

    assert plugin["name"] == "twice" == market["plugins"][0]["name"]
    assert plugin["version"] == twice.__version__
    assert set(hooks) == {"SessionStart", "SessionEnd"}
    for entries in hooks.values():
        for command in (h["command"] for entry in entries for h in entry["hooks"]):
            assert "${CLAUDE_PLUGIN_ROOT}/scripts/twice" in command
    skill = (REPO / "skills" / "twice" / "SKILL.md").read_text()
    assert skill.startswith("---\nname: twice\ndescription: ")


def test_note_and_pending_say_what_the_corrections_cost(mined, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    report = store.read_json(mined / store.REPORT_JSON)
    report["lessons"][0]["cost"] = {"calls": 6, "input_tokens": 20_000, "cached_tokens": 1_400_000, "output_tokens": 9_000, "seconds": 400}
    store.write_json(mined / store.REPORT_JSON, report)
    assert "took 7 min, 6 calls, 1.4M tokens (most of it cached context)" in auto.session_start_note(mined, None)
    assert main(["pending", "--workdir", str(mined)]) == 0
    assert "the agent's replies to it took 7 min" in capsys.readouterr().out


def test_cost_description():
    from twice.model import Cost

    assert Cost(calls=1, input_tokens=900, output_tokens=150, seconds=42).describe() == "42 s, 1 call, 1.1k tokens"
    assert Cost(calls=3, cached_tokens=2_500_000, output_tokens=4_000, seconds=125).describe() == (
        "2 min, 3 calls, 2.5M tokens (most of it cached context)"
    )
