"""Headless agent adapters (first-class Antigravity ``agy`` + pluggable custom CLI) and transcript parsers."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from tests.skill_evals.models import RunTrace, ToolStep

_COMMAND_TOOL_NAMES = frozenset({"run_command", "bash", "shell", "execute_command", "terminal"})
_WRITE_TOOL_NAMES = frozenset(
    {"write_to_file", "replace_file_content", "multi_replace_file_content", "edit_file", "write_file", "apply_patch"}
)
_READ_TOOL_NAMES = frozenset({"view_file", "read_file", "open_file"})
_SKILL_TOOL_NAMES = frozenset({"lookup_skill", "lookup_skills"})
_STREAM_JSON_EVENT_TYPES = frozenset({"init", "step_update", "result"})
_PLACEHOLDER_RE = re.compile(r"\{(prompt|cwd|schema_file)\}")


class AgentAdapter(Protocol):
    """Pluggable interface for invoking a coding agent in Tier 1 (structured) or Tier 2 (E2E)."""

    def run_structured(
        self,
        prompt: str,
        *,
        cwd: Path,
        json_schema: dict[str, Any],
        model: str | None = None,
    ) -> RunTrace: ...

    def run_e2e(
        self,
        prompt: str,
        *,
        cwd: Path,
        model: str | None = None,
    ) -> RunTrace: ...


def build_env_with_venv(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Prepend the active Python interpreter's bin directory to ``PATH``.

    Uses ``Path(sys.executable).parent.resolve()`` (NOT ``Path(sys.executable).resolve().parent``)
    so a virtualenv symlink like ``.venv/bin/python -> /opt/pyenv/.../python`` stays inside
    ``.venv/bin`` where project console scripts like ``eidos`` are installed.
    """
    env = dict(os.environ if base_env is None else base_env)
    venv_bin = str(Path(sys.executable).parent.resolve())
    existing_path = env.get("PATH", "")
    parts = [p for p in existing_path.split(os.pathsep) if p and p != venv_bin]
    env["PATH"] = os.pathsep.join([venv_bin, *parts])
    return env


def _normalize_posix_path(path_str: str) -> str:
    return path_str.strip().replace("\\", "/")


def _is_stream_json_text(raw: str) -> bool:
    """Return True iff the text starts with a genuine ``agy`` stream-json NDJSON event object."""
    checked = 0
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        checked += 1
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                obj = None
            if isinstance(obj, dict) and obj.get("event") in _STREAM_JSON_EVENT_TYPES:
                return True
        if checked >= 5:
            break
    return False


def _classify_tool_step(
    step_index: int,
    tool_name: str,
    parameters: dict[str, Any],
    output: str = "",
    error: str | None = None,
    subagent_info: dict[str, Any] | None = None,
) -> ToolStep:
    """Normalize raw tool-call metadata into a canonical ``ToolStep``."""
    lower = tool_name.lower()
    if subagent_info or "subagent" in lower:
        roles = [str(sa.get("role", "")) for sa in (subagent_info or {}).get("subagents", []) if isinstance(sa, dict)]
        summary = ", ".join(r for r in roles if r) or tool_name
        return ToolStep(
            step_index=step_index,
            kind="subagent",
            tool_name=tool_name or "invoke_subagent",
            summary=summary,
            parameters=parameters,
            output=output,
            error=error,
        )

    if lower in _COMMAND_TOOL_NAMES:
        cmd = str(parameters.get("CommandLine") or parameters.get("command") or parameters.get("cmd") or "").strip()
        return ToolStep(
            step_index=step_index,
            kind="command",
            tool_name=tool_name,
            summary=cmd,
            parameters=parameters,
            output=output,
            error=error,
        )

    if lower in _SKILL_TOOL_NAMES:
        names = parameters.get("skill_names") or (
            [parameters.get("skill_name")] if parameters.get("skill_name") else []
        )
        summary = ", ".join(str(n) for n in names if n)
        return ToolStep(
            step_index=step_index,
            kind="skill_load",
            tool_name=tool_name,
            summary=summary,
            parameters=parameters,
            output=output,
            error=error,
        )

    if lower in _WRITE_TOOL_NAMES:
        target = _normalize_posix_path(
            str(parameters.get("TargetFile") or parameters.get("file_path") or parameters.get("path") or "")
        )
        return ToolStep(
            step_index=step_index,
            kind="write_file",
            tool_name=tool_name,
            summary=target,
            parameters=parameters,
            output=output,
            error=error,
        )

    if lower in _READ_TOOL_NAMES:
        target = _normalize_posix_path(
            str(parameters.get("AbsolutePath") or parameters.get("file_path") or parameters.get("path") or "")
        )
        kind = "skill_load" if target.endswith("SKILL.md") else "read_file"
        return ToolStep(
            step_index=step_index,
            kind=kind,
            tool_name=tool_name,
            summary=target,
            parameters=parameters,
            output=output,
            error=error,
        )

    return ToolStep(
        step_index=step_index,
        kind="tool",
        tool_name=tool_name,
        summary=json.dumps(parameters, sort_keys=True) if parameters else tool_name,
        parameters=parameters,
        output=output,
        error=error,
    )


def _extract_usage(raw_usage: Any) -> dict[str, int]:
    if not isinstance(raw_usage, dict):
        return {}
    out: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens"):
        val = raw_usage.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            out[key] = val
    return out


def parse_agy_json_envelope(
    raw_stdout: str,
    *,
    stderr: str = "",
    exit_code: int = 0,
    allow_raw_structured: bool = False,
) -> RunTrace:
    """Parse stdout from ``agy -p ... --output-format json [--json-schema <file>]``.

    When ``allow_raw_structured=True`` (used by ``CustomCommandAdapter``), a valid JSON object
    without ``agy`` envelope metadata keys is treated directly as ``structured_output``.
    """
    text = raw_stdout.strip()
    if not text:
        return RunTrace(
            status="ERROR",
            response="",
            error=stderr.strip() or f"Empty stdout from agent (exit_code={exit_code})",
            stderr=stderr,
            exit_code=exit_code,
        )

    # Tolerate leading non-JSON log lines by parsing the last JSON object line if needed.
    payload: dict[str, Any] | None = None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            payload = parsed
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                candidate = json.loads(line)
                if isinstance(candidate, dict):
                    payload = candidate
                    break
            except json.JSONDecodeError:
                continue

    if payload is None:
        return RunTrace(
            status="ERROR",
            response=text,
            error=f"Unable to parse JSON envelope (exit_code={exit_code})",
            stderr=stderr,
            exit_code=exit_code,
        )

    is_agy_envelope = any(k in payload for k in ("status", "structured_output", "conversation_id", "response"))
    if allow_raw_structured and not is_agy_envelope:
        return RunTrace(
            status="SUCCESS" if exit_code == 0 else "ERROR",
            response=text,
            error=stderr.strip() if exit_code != 0 else None,
            structured_output=payload,
            raw_events=[payload],
            stderr=stderr,
            exit_code=exit_code,
        )

    structured = payload.get("structured_output")
    response_str = str(payload.get("response") or "")
    if structured is None and response_str.strip().startswith("{"):
        try:
            maybe_obj = json.loads(response_str)
            if isinstance(maybe_obj, dict):
                structured = maybe_obj
        except json.JSONDecodeError:
            pass

    return RunTrace(
        status=str(payload.get("status") or ("SUCCESS" if exit_code == 0 else "ERROR")),
        response=response_str,
        conversation_id=str(payload.get("conversation_id") or ""),
        error=str(payload["error"]) if payload.get("error") else None,
        structured_output=structured if isinstance(structured, dict) else None,
        duration_seconds=float(payload.get("duration_seconds") or 0.0),
        num_turns=int(payload.get("num_turns") or 0),
        usage=_extract_usage(payload.get("usage")),
        raw_events=[payload],
        stderr=stderr,
        exit_code=exit_code,
    )


def parse_agy_stream_json(raw_stdout: str, *, stderr: str = "", exit_code: int = 0) -> RunTrace:
    """Parse NDJSON output from ``agy -p ... --output-format stream-json``."""
    raw_events: list[dict[str, Any]] = []
    tool_steps: list[ToolStep] = []
    subagents: list[dict[str, Any]] = []
    seen_done_steps: set[int] = set()
    response_chunks: list[str] = []

    conversation_id = ""
    status = "SUCCESS" if exit_code == 0 else "ERROR"
    response = ""
    error: str | None = None
    structured_output: dict[str, Any] | None = None
    duration_seconds = 0.0
    num_turns = 0
    usage: dict[str, int] = {}
    saw_result = False

    for line in raw_stdout.splitlines():
        stripped = line.strip()
        if not stripped or not stripped.startswith("{"):
            continue
        try:
            event_obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(event_obj, dict):
            continue
        raw_events.append(event_obj)

        ev_type = str(event_obj.get("event") or "")
        if ev_type == "init":
            conversation_id = str(event_obj.get("conversation_id") or conversation_id)
        elif ev_type == "step_update":
            upd = event_obj.get("step_update")
            if not isinstance(upd, dict):
                continue
            conversation_id = str(upd.get("conversation_id") or conversation_id)
            raw_idx = upd.get("step_index")
            step_index = int(raw_idx) if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) else len(tool_steps)
            state = str(upd.get("state") or "")
            step_type = str(upd.get("step_type") or "")

            if step_type == "agent_response" and upd.get("text_delta"):
                response_chunks.append(str(upd["text_delta"]))

            if step_type == "tool" and state == "DONE" and step_index not in seen_done_steps:
                seen_done_steps.add(step_index)
                raw_tool_info = upd.get("tool_info")
                tool_info: dict[str, Any] = raw_tool_info if isinstance(raw_tool_info, dict) else {}
                raw_subagent = upd.get("subagent_info")
                subagent_info: dict[str, Any] | None = raw_subagent if isinstance(raw_subagent, dict) else None
                tool_name = str(upd.get("tool_name") or tool_info.get("name") or "")
                raw_params = tool_info.get("parameters")
                params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
                output = str(tool_info.get("output") or "")
                err_obj = tool_info.get("error")
                err_msg = (
                    str(err_obj.get("message") or err_obj)
                    if isinstance(err_obj, dict)
                    else (str(err_obj) if err_obj else None)
                )
                if subagent_info and isinstance(subagent_info.get("subagents"), list):
                    for sa in subagent_info["subagents"]:
                        if isinstance(sa, dict):
                            subagents.append(sa)
                tool_steps.append(
                    _classify_tool_step(
                        step_index=step_index,
                        tool_name=tool_name,
                        parameters=params,
                        output=output,
                        error=err_msg,
                        subagent_info=subagent_info,
                    )
                )
        elif ev_type == "result":
            res = event_obj.get("result")
            if not isinstance(res, dict):
                continue
            saw_result = True
            conversation_id = str(res.get("conversation_id") or conversation_id)
            status = str(res.get("status") or status)
            response = str(res.get("response") or "")
            if res.get("error"):
                error = str(res["error"])
            if isinstance(res.get("structured_output"), dict):
                structured_output = res["structured_output"]
            duration_seconds = float(res.get("duration_seconds") or duration_seconds)
            num_turns = int(res.get("num_turns") or num_turns)
            usage = _extract_usage(res.get("usage")) or usage

    if not response and response_chunks:
        response = "".join(response_chunks)

    if not raw_events:
        status = "ERROR"
        error = stderr.strip() or f"agy stream-json produced no events (exit_code={exit_code})"
    elif exit_code != 0 and not saw_result:
        status = "ERROR"
        error = stderr.strip() or f"agy stream-json terminated without result event (exit_code={exit_code})"
    elif exit_code != 0 and error is None:
        status = "ERROR" if status == "SUCCESS" else status
        error = stderr.strip() or f"agy exited with code {exit_code}"

    tool_steps.sort(key=lambda s: s.step_index)
    return RunTrace(
        status=status,
        response=response,
        conversation_id=conversation_id,
        error=error,
        structured_output=structured_output,
        duration_seconds=duration_seconds,
        num_turns=num_turns,
        usage=usage,
        tool_steps=tool_steps,
        subagents=subagents,
        raw_events=raw_events,
        stderr=stderr,
        exit_code=exit_code,
    )


_SHELL_LINE_RE = re.compile(r"^\s*(?:\$|\u276f|>)\s+(?P<cmd>.+?)\s*$")
_WRITE_MARKER_RE = re.compile(r"^\s*(?:EDIT|WRITE|MODIFIED|UPDATED)\s*:\s*(?P<path>\S+)\s*$", re.IGNORECASE)


def parse_plain_text_transcript(raw_text: str) -> RunTrace:
    """Fallback parser for plain-text or Markdown session transcripts during offline ``grade`` replay."""
    steps: list[ToolStep] = []
    idx = 0
    for line in raw_text.splitlines():
        m_cmd = _SHELL_LINE_RE.match(line)
        if m_cmd:
            steps.append(ToolStep(step_index=idx, kind="command", tool_name="run_command", summary=m_cmd.group("cmd")))
            idx += 1
            continue
        m_write = _WRITE_MARKER_RE.match(line)
        if m_write:
            steps.append(
                ToolStep(
                    step_index=idx,
                    kind="write_file",
                    tool_name="replace_file_content",
                    summary=_normalize_posix_path(m_write.group("path")),
                )
            )
            idx += 1
            continue
    return RunTrace(status="SUCCESS", response=raw_text, tool_steps=steps)


def load_transcript_file(path: Path) -> RunTrace:
    """Auto-detect and parse an ``agy`` stream-json (``.jsonl``), json envelope, or plain-text transcript."""
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return RunTrace(status="ERROR", response="", error=f"Transcript file is empty: {path}")

    if _is_stream_json_text(raw):
        return parse_agy_stream_json(raw)

    if raw.strip().startswith("{"):
        trace = parse_agy_json_envelope(raw, allow_raw_structured=True)
        if trace.raw_events:
            return trace

    return parse_plain_text_transcript(raw)


@dataclass(frozen=True)
class AgyAdapter:
    """First-class headless runner for Google Antigravity CLI (``agy``)."""

    binary: str = "agy"
    model: str | None = None
    effort: str | None = None
    print_timeout: str | None = "10m"

    def build_structured_argv(
        self,
        prompt: str,
        *,
        schema_file: Path,
        model: str | None = None,
    ) -> list[str]:
        """Build exact verified ``agy`` headless CLI argv for Tier 1 decision evals & LLM judge."""
        argv = [
            self.binary,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--json-schema",
            str(schema_file),
            "--disable-slash-commands",
        ]
        effective_model = model or self.model
        if effective_model:
            argv.extend(["--model", effective_model])
        if self.effort:
            argv.extend(["--effort", self.effort])
        if self.print_timeout:
            argv.extend(["--print-timeout", self.print_timeout])
        return argv

    def build_e2e_argv(self, prompt: str, *, model: str | None = None) -> list[str]:
        """Build exact verified ``agy`` headless CLI argv for Tier 2 isolated-sandbox E2E runs."""
        argv = [
            self.binary,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
        ]
        effective_model = model or self.model
        if effective_model:
            argv.extend(["--model", effective_model])
        if self.effort:
            argv.extend(["--effort", self.effort])
        if self.print_timeout:
            argv.extend(["--print-timeout", self.print_timeout])
        return argv

    def run_structured(
        self,
        prompt: str,
        *,
        cwd: Path,
        json_schema: dict[str, Any],
        model: str | None = None,
    ) -> RunTrace:
        env = build_env_with_venv()
        with tempfile.TemporaryDirectory(prefix="eidos_eval_schema_") as tmp_dir:
            schema_file = Path(tmp_dir) / "schema.json"
            schema_file.write_text(json.dumps(json_schema, indent=2), encoding="utf-8")
            argv = self.build_structured_argv(prompt, schema_file=schema_file, model=model)
            try:
                proc = subprocess.run(
                    argv,
                    cwd=cwd,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
            except FileNotFoundError:
                return RunTrace(
                    status="ERROR",
                    response="",
                    error=f"Agent binary '{self.binary}' not found on PATH.",
                    exit_code=127,
                )
            return parse_agy_json_envelope(proc.stdout, stderr=proc.stderr, exit_code=proc.returncode)

    def run_e2e(
        self,
        prompt: str,
        *,
        cwd: Path,
        model: str | None = None,
    ) -> RunTrace:
        env = build_env_with_venv()
        argv = self.build_e2e_argv(prompt, model=model)
        try:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except FileNotFoundError:
            return RunTrace(
                status="ERROR",
                response="",
                error=f"Agent binary '{self.binary}' not found on PATH.",
                exit_code=127,
            )
        return parse_agy_stream_json(proc.stdout, stderr=proc.stderr, exit_code=proc.returncode)


@dataclass(frozen=True)
class CustomCommandAdapter:
    """Pluggable command-template adapter for external CLIs (``claude``, ``codex``, ``gemini``, etc.).

    Supports ``{prompt}``, ``{cwd}``, and ``{schema_file}`` token placeholders expanded in a single
    pass into an argument vector without ``shell=True``.
    """

    command_template: str

    def build_argv(self, *, prompt: str, cwd: Path, schema_file: Path | None = None) -> list[str]:
        is_windows = os.name == "nt"
        raw_tokens = shlex.split(self.command_template, posix=not is_windows)
        if is_windows:
            raw_tokens = [
                tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"') else tok for tok in raw_tokens
            ]
        replacements = {
            "prompt": prompt,
            "cwd": str(cwd),
            "schema_file": str(schema_file) if schema_file is not None else "",
        }
        return [_PLACEHOLDER_RE.sub(lambda m: replacements[m.group(1)], tok) for tok in raw_tokens]

    def _exec(self, argv: list[str], *, cwd: Path, expect_structured: bool) -> RunTrace:
        if not argv:
            return RunTrace(
                status="ERROR",
                response="",
                error="Empty custom command template.",
                exit_code=2,
            )
        env = build_env_with_venv()
        try:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except FileNotFoundError:
            return RunTrace(
                status="ERROR",
                response="",
                error=f"Custom command binary '{argv[0]}' not found on PATH.",
                exit_code=127,
            )
        if expect_structured:
            return parse_agy_json_envelope(
                proc.stdout,
                stderr=proc.stderr,
                exit_code=proc.returncode,
                allow_raw_structured=True,
            )
        stdout = proc.stdout.strip()
        if _is_stream_json_text(proc.stdout):
            return parse_agy_stream_json(proc.stdout, stderr=proc.stderr, exit_code=proc.returncode)
        if stdout.startswith("{"):
            trace = parse_agy_json_envelope(
                proc.stdout,
                stderr=proc.stderr,
                exit_code=proc.returncode,
                allow_raw_structured=True,
            )
            if trace.raw_events:
                return trace
        trace = parse_plain_text_transcript(proc.stdout)
        trace.stderr = proc.stderr
        trace.exit_code = proc.returncode
        if proc.returncode != 0:
            trace.status = "ERROR"
            trace.error = proc.stderr.strip() or f"Command exited with code {proc.returncode}"
        return trace

    def run_structured(
        self,
        prompt: str,
        *,
        cwd: Path,
        json_schema: dict[str, Any],
        model: str | None = None,
    ) -> RunTrace:
        _ = model
        with tempfile.TemporaryDirectory(prefix="eidos_eval_schema_") as tmp_dir:
            schema_file = Path(tmp_dir) / "schema.json"
            schema_file.write_text(json.dumps(json_schema, indent=2), encoding="utf-8")
            argv = self.build_argv(prompt=prompt, cwd=cwd, schema_file=schema_file)
            return self._exec(argv, cwd=cwd, expect_structured=True)

    def run_e2e(
        self,
        prompt: str,
        *,
        cwd: Path,
        model: str | None = None,
    ) -> RunTrace:
        _ = model
        argv = self.build_argv(prompt=prompt, cwd=cwd, schema_file=None)
        return self._exec(argv, cwd=cwd, expect_structured=False)
