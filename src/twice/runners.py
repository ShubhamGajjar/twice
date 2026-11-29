"""Run Codex, OpenCode or Gemini CLI headless for a replay. Claude Code's runner is in `agent.py`.

Every runner takes the same `--model` forms: the agent's own model name, or `ollama/<model>`
to run a local model through Ollama, which costs nothing (Codex, OpenCode and Claude Code).

Isolation, per agent:

- **Codex:** `codex exec --ephemeral` (no session saved), `--ignore-user-config` (no MCP
  servers or profiles from your config.toml), `--ignore-rules`, and the `workspace-write`
  sandbox: commands can only write inside the copy, with no network. Your global
  `~/.codex/AGENTS.md` still loads, like Claude Code's global CLAUDE.md.
- **OpenCode:** `opencode run --standalone` (a private server, not your background one),
  `--archived`, and a permission config that allows edits, denies web tools, and allows
  shell commands only if the case lists `Bash`. With a local model, sessions go to a
  throwaway data folder; with a hosted one they use your login and land in your
  OpenCode history, where `twice mine` skips them.
- **Gemini CLI:** `-e none` (no extensions), edits approved automatically (`--approval-mode
  auto_edit`, or `yolo` if the case lists `Bash`). Gemini saves every session; the runner
  deletes the ones it created.

Tool calls are reported under Claude Code's names ("Bash", "Edit", "Write", "Read") so one
`tool_call` check works for every agent; the agent's own name is kept as `raw_name`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from twice.agent import AgentRun, ClaudeCodeAgent, local_model

CANONICAL = {
    # Codex
    "command_execution": "Bash", "exec_command": "Bash", "shell": "Bash", "local_shell_call": "Bash",
    "file_change": "Edit", "apply_patch": "Edit", "web_search": "WebSearch",
    # OpenCode
    "bash": "Bash", "edit": "Edit", "write": "Write", "read": "Read", "glob": "Glob", "grep": "Grep",
    "list": "LS", "patch": "Edit", "multiedit": "Edit", "webfetch": "WebFetch", "websearch": "WebSearch",
    # Gemini CLI
    "run_shell_command": "Bash", "replace": "Edit", "write_file": "Write", "read_file": "Read",
    "read_many_files": "Read", "search_file_content": "Grep", "grep_search": "Grep", "list_directory": "LS",
    "web_fetch": "WebFetch", "google_web_search": "WebSearch",
}


def canonical(name: str) -> str:
    return CANONICAL.get(name, CANONICAL.get(name.lower(), name))


def call(raw_name: str, tool_input) -> dict:
    return {"name": canonical(raw_name), "raw_name": raw_name, "input": tool_input if isinstance(tool_input, dict) else {}}


class _Runner:
    name = ""
    label = ""
    executable = ""
    rules_files: tuple[str, ...] = ("AGENTS.md",)
    supports_system = False
    supports_local = False
    needs_trust = False

    def __init__(self, model: str | None = None, max_budget_usd: float | None = None, timeout: int = 900, executable: str | None = None):
        self.model = model
        self.max_budget_usd = max_budget_usd  # only Claude Code can enforce a cap; recorded for the others
        self.timeout = timeout
        self.executable = executable or self.executable

    @property
    def local(self) -> str | None:
        return local_model(self.model)

    def available(self) -> bool:
        return shutil.which(self.executable) is not None

    def rules_file(self, copy: Path) -> Path:
        """The instructions file this agent reads in `copy`: the first that exists, else the first choice."""
        for name in self.rules_files:
            if (copy / name).exists():
                return copy / name
        return copy / self.rules_files[0]

    def problem(self) -> str | None:
        """Why this runner can't run as configured, or None."""
        if not self.available():
            return f"{self.executable} is not installed"
        if self.local and not self.supports_local:
            return f"{self.label} can't run local models; drop the ollama/ prefix"
        return None

    def _exec(self, cmd: list[str], cwd: Path, env: dict[str, str] | None = None, stdin: str | None = None) -> tuple[int, str, str, bool]:
        env = dict(env or os.environ)
        env["PWD"] = str(cwd)  # OpenCode takes its project folder from PWD, not the process's directory
        try:
            proc = subprocess.run(cmd, check=False, input=stdin, cwd=cwd, env=env,
                                  capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return 124, out, "", True
        except OSError as exc:
            return 127, "", str(exc), False
        return proc.returncode, proc.stdout, proc.stderr, False

    def _finish(self, run: AgentRun, exit_code: int, stderr: str, timed_out: bool) -> AgentRun:
        run.exit_code = exit_code
        run.stderr = stderr[-2000:]
        if timed_out:
            run.timed_out = True
            run.error = f"timed out after {self.timeout}s"
        elif exit_code != 0 and not run.error:
            run.error = (stderr.strip().splitlines() or [f"exit {exit_code}"])[-1][:300]
        if self.local:
            run.cost_usd = 0.0
        return run


class CodexAgent(_Runner):
    name = "codex"
    label = "Codex"
    executable = "codex"
    rules_files = ("AGENTS.override.md", "AGENTS.md")
    supports_system = True
    supports_local = True

    def rules_file(self, copy: Path) -> Path:
        override = copy / "AGENTS.override.md"
        return override if override.exists() else copy / "AGENTS.md"

    def command(self, cwd: Path, system_rule: str | None) -> list[str]:
        cmd = [
            self.executable, "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
            "--skip-git-repo-check", "--sandbox", "workspace-write", "--cd", str(cwd),
        ]
        if self.local:
            cmd += ["--oss", "--local-provider", "ollama", "--model", self.local]
        elif self.model:
            cmd += ["--model", self.model]
        if system_rule:
            cmd += ["--config", f"developer_instructions={json.dumps(system_rule)}"]
        return [*cmd, "-"]  # the prompt comes on stdin

    def preview(self, cwd: Path, system_rule: str | None, tools: list[str]) -> list[str]:
        return self.command(cwd, system_rule)

    def run(self, cwd: Path, prompt: str, system_rule: str | None, tools: list[str]) -> AgentRun:
        code, out, err, timed_out = self._exec(self.command(cwd, system_rule), cwd, stdin=prompt)
        run = parse_codex(out.splitlines())
        run.model = self.local or self.model or "codex default"
        return self._finish(run, code, err, timed_out)


def parse_codex(lines: list[str]) -> AgentRun:
    """Read `codex exec --json` output."""
    run = AgentRun(exit_code=0, transcript=list(lines))
    texts: list[str] = []
    tokens = 0
    finished = False
    for event in _events(lines):
        etype = event.get("type")
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if etype == "item.completed":
            kind = item.get("type")
            if kind == "agent_message" and item.get("text"):
                texts.append(str(item["text"]))
            elif kind == "command_execution":
                run.tool_calls.append(call("command_execution", {"command": item.get("command", "")}))
            elif kind == "file_change":
                for change in item.get("changes") or []:
                    if isinstance(change, dict):
                        run.tool_calls.append(call("file_change", {"file_path": change.get("path", ""), "kind": change.get("kind", "")}))
            elif kind == "mcp_tool_call":
                run.tool_calls.append(call(str(item.get("tool") or "mcp"), item.get("arguments")))
            elif kind == "web_search":
                run.tool_calls.append(call("web_search", {"query": item.get("query", "")}))
        elif etype == "turn.completed":
            finished = True
            usage = event.get("usage") or {}
            tokens += sum(v for k, v in usage.items() if isinstance(v, int) and k in ("input_tokens", "output_tokens"))
        elif etype in ("turn.failed", "error"):
            run.is_error = True
            error = event.get("error") if isinstance(event.get("error"), dict) else event
            run.error = str(error.get("message") or etype)[:300]
    run.assistant_text = "\n".join(texts)
    run.final_text = texts[-1] if texts else ""
    run.tokens = tokens or None
    if not finished and not run.error:
        run.is_error = True
        run.error = "no turn.completed event"
    return run


class OpenCodeAgent(_Runner):
    name = "opencode"
    label = "OpenCode"
    executable = "opencode"
    rules_files = ("AGENTS.md", "CLAUDE.md")  # OpenCode reads CLAUDE.md only when there is no AGENTS.md
    supports_local = True

    def config(self, tools: list[str]) -> dict:
        config: dict = {"permission": {"edit": "allow", "bash": "allow" if "Bash" in tools else "deny",
                                       "webfetch": "deny", "websearch": "deny"}}
        if self.local:
            config["provider"] = {"ollama": {
                "npm": "@ai-sdk/openai-compatible", "name": "Ollama",
                "options": {"baseURL": os.environ.get("OLLAMA_OPENAI_URL", "http://localhost:11434/v1")},
                "models": {self.local: {"name": self.local, "tool_call": True}},
            }}
        return config

    def command(self, prompt: str) -> list[str]:
        cmd = [self.executable, "run", "--standalone", "--archived", "--format", "json", "--auto"]
        if self.model:
            cmd += ["--model", f"ollama/{self.local}" if self.local else self.model]
        return [*cmd, prompt]

    def preview(self, cwd: Path, system_rule: str | None, tools: list[str]) -> list[str]:
        return self.command("<prompt>")

    def run(self, cwd: Path, prompt: str, system_rule: str | None, tools: list[str]) -> AgentRun:
        env = dict(os.environ)
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(self.config(tools))
        scratch = None
        if self.local:  # no login needed, so keep these sessions out of your OpenCode history entirely
            scratch = tempfile.mkdtemp(prefix="twice-opencode-")
            env["XDG_DATA_HOME"] = scratch
        try:
            code, out, err, timed_out = self._exec(self.command(prompt), cwd, env=env)
        finally:
            if scratch:
                shutil.rmtree(scratch, ignore_errors=True)
        run = parse_opencode(out.splitlines())
        run.model = run.model or self.local or self.model or "opencode default"
        return self._finish(run, code, err, timed_out)


def parse_opencode(lines: list[str]) -> AgentRun:
    """Read `opencode run --format json` output."""
    run = AgentRun(exit_code=0, transcript=list(lines))
    texts: list[str] = []
    tokens = 0
    cost = 0.0
    finished = False
    for event in _events(lines):
        etype = event.get("type")
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        if etype == "text" and part.get("text"):
            texts.append(str(part["text"]))
        elif etype == "tool_use":
            state = part.get("state") or {}
            run.tool_calls.append(call(str(part.get("tool") or "tool"), state.get("input")))
            error = state.get("error")
            message = str(error.get("message") if isinstance(error, dict) else error or "")
            if state.get("status") == "error" and ("rejected" in message or "specified a rule" in message):
                run.denials.append({"tool_name": canonical(str(part.get("tool") or "")), "message": message[:200]})
        elif etype == "step_finish":
            finished = finished or part.get("reason") == "stop"
            usage = part.get("tokens") or {}
            tokens += sum(int(usage.get(k) or 0) for k in ("input", "output", "reasoning"))
            tokens += sum(int(v or 0) for v in (usage.get("cache") or {}).values())
            cost += float(part.get("cost") or 0)
        elif etype == "error":
            error = event.get("error") if isinstance(event.get("error"), dict) else {}
            run.is_error = True
            run.error = str(error.get("message") or error.get("type") or "error")[:300]
    run.assistant_text = "\n".join(texts)
    run.final_text = texts[-1] if texts else ""
    run.tokens = tokens or None
    run.cost_usd = cost
    if not finished and not run.error:
        run.is_error = True
        run.error = "the run did not finish"
    return run


class GeminiAgent(_Runner):
    name = "gemini"
    label = "Gemini CLI"
    executable = "gemini"
    rules_files = ("GEMINI.md",)

    def command(self, prompt: str, tools: list[str]) -> list[str]:
        cmd = [self.executable, "--output-format", "stream-json", "--skip-trust", "--extensions", "none",
               "--approval-mode", "yolo" if "Bash" in tools else "auto_edit"]
        if self.model:
            cmd += ["--model", self.model]
        return [*cmd, "--prompt", prompt]

    def preview(self, cwd: Path, system_rule: str | None, tools: list[str]) -> list[str]:
        return self.command("<prompt>", tools)

    def run(self, cwd: Path, prompt: str, system_rule: str | None, tools: list[str]) -> AgentRun:
        code, out, err, timed_out = self._exec(self.command(prompt, tools), cwd, stdin="")
        _forget_gemini_sessions(cwd)
        run = parse_gemini(out.splitlines())
        return self._finish(run, code, err, timed_out)


def parse_gemini(lines: list[str]) -> AgentRun:
    """Read `gemini --output-format stream-json` output."""
    run = AgentRun(exit_code=0, transcript=list(lines))
    chunks: list[str] = []
    finished = False
    for event in _events(lines):
        etype = event.get("type")
        if etype == "init":
            run.model = str(event.get("model") or "")
        elif etype == "message" and event.get("role") == "assistant":
            chunks.append(str(event.get("content") or ""))
        elif etype == "tool_use":
            run.tool_calls.append(call(str(event.get("tool_name") or "tool"), event.get("parameters")))
        elif etype == "result":
            finished = True
            stats = event.get("stats") or {}
            total = stats.get("total_tokens")
            run.tokens = int(total) if isinstance(total, (int, float)) else None
            if event.get("status") not in (None, "success"):
                run.is_error = True
                error = event.get("error") if isinstance(event.get("error"), dict) else {}
                run.error = str(error.get("message") or event.get("status"))[:300]
        elif etype == "error":
            run.is_error = True
            run.error = str(event.get("message") or "error")[:300]
    run.assistant_text = "".join(chunks)
    run.final_text = run.assistant_text
    if not finished and not run.error:
        run.is_error = True
        run.error = "no result event"
    return run


def _forget_gemini_sessions(cwd: Path) -> None:
    """Gemini CLI always saves a session; delete the folder it made for this replay copy."""
    from twice.sources import gemini

    tmp = gemini.default_root() / "tmp"
    if not tmp.is_dir():
        return
    for marker in tmp.glob("*/.project_root"):
        try:
            if marker.read_text(encoding="utf-8").strip() in (str(cwd), str(Path(cwd).resolve())):
                shutil.rmtree(marker.parent, ignore_errors=True)
        except OSError:
            continue


def _events(lines: list[str]):
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


RUNNERS = {"claude-code": ClaudeCodeAgent, "codex": CodexAgent, "opencode": OpenCodeAgent, "gemini": GeminiAgent}


def make_agent(name: str, model: str | None = None, max_budget_usd: float | None = None, timeout: int = 900):
    if name not in RUNNERS:
        raise ValueError(f"unknown agent {name!r} (use one of: {', '.join(RUNNERS)})")
    return RUNNERS[name](model=model, max_budget_usd=max_budget_usd, timeout=timeout)
