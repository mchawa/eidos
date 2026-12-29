"""Phase 1.2 CLI Safe-FS Chokepoint & Uniform Hostile JSON Error Harness tests.

Executable guardrails for:
- INV-CLI-SAFE-FS-CHOKEPOINT
- INV-CLI-UNIFORM-JSON-ERROR-HARNESS
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from eidos.cli._shared import (
    DEFAULT_WORKSPACE_PATH_HELP,
    _safe_exists,
    _safe_is_dir,
    _safe_is_file,
    _safe_is_symlink,
    _safe_resolve,
    _safe_resolve_or_none,
    workspace_path_option,
)
from eidos.cli.main import app
from eidos.core.lifecycle.initializer import init_repository

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_DIR = REPO_ROOT / "src" / "eidos" / "cli"

_RAW_PATH_FS_METHODS: frozenset[str] = frozenset({"exists", "is_dir", "is_file", "is_symlink", "resolve"})
_RAW_OS_PATH_FUNCS: frozenset[str] = frozenset({"exists", "isdir", "isfile", "islink", "realpath"})
_ALLOWED_SHARED_FS_WRAPPERS: frozenset[str] = frozenset(
    {
        "_safe_exists",
        "_safe_is_dir",
        "_safe_is_file",
        "_safe_is_symlink",
        "_safe_resolve_or_none",
    }
)
_NON_WORKSPACE_COMMANDS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("info",),
        ("config", "schema"),
        ("spec", "schema"),
    }
)
_SKIP_POSIX_CHMOD = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX non-root chmod permission enforcement required",
)


def _scan_cli_source_for_raw_fs_calls(
    source: str,
    rel: str,
    *,
    allowed_functions: frozenset[str] = frozenset(),
) -> list[str]:
    """AST-scan Python CLI source for raw Path/os.path filesystem checks outside allowed safe wrappers."""
    tree = ast.parse(source, filename=rel)
    violations: list[str] = []

    os_aliases: set[str] = {"os"}
    os_path_aliases: set[str] = set()
    imported_bare_os_path: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name
                if alias.name == "os":
                    os_aliases.add(local)
                elif alias.name == "os.path":
                    os_path_aliases.add(local)
        elif isinstance(node, ast.ImportFrom) and node.module == "os.path":
            for alias in node.names:
                if alias.name == "*":
                    violations.append(f"{rel}:{node.lineno} uses wildcard import from os.path")
                    continue
                if alias.name in _RAW_OS_PATH_FUNCS:
                    imported_bare_os_path.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                if alias.name == "path":
                    os_path_aliases.add(alias.asname or alias.name)

    def _visit(node: ast.AST, current_fn: str | None) -> None:
        next_fn = current_fn
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            next_fn = node.name
        if isinstance(node, ast.Call) and current_fn not in allowed_functions:
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr in _RAW_PATH_FS_METHODS:
                violations.append(f"{rel}:{node.lineno} calls raw .{fn.attr}()")
            elif isinstance(fn, ast.Attribute) and fn.attr in _RAW_OS_PATH_FUNCS:
                target = fn.value
                is_os_path_attr = (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in os_aliases
                    and target.attr == "path"
                )
                is_os_path_alias = isinstance(target, ast.Name) and target.id in os_path_aliases
                if is_os_path_attr or is_os_path_alias:
                    violations.append(f"{rel}:{node.lineno} calls raw os.path.{fn.attr}()")
            elif isinstance(fn, ast.Name) and fn.id in imported_bare_os_path:
                violations.append(f"{rel}:{node.lineno} calls raw {fn.id}() imported from os.path")
            elif (
                isinstance(fn, ast.Name)
                and fn.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
                and node.args[1].value in (_RAW_PATH_FS_METHODS | _RAW_OS_PATH_FUNCS)
            ):
                violations.append(f"{rel}:{node.lineno} dynamically resolves raw .{node.args[1].value}() via getattr")
        for child in ast.iter_child_nodes(node):
            _visit(child, next_fn)

    _visit(tree, None)
    return violations


def _discover_cli_leaf_commands() -> list[tuple[tuple[str, ...], Any]]:
    """Introspect ``typer.main.get_command(app)`` recursively to return ``(cmd_path, click_cmd)`` for every leaf."""
    root = typer.main.get_command(app)
    leaves: list[tuple[tuple[str, ...], Any]] = []

    def _walk(cmd: Any, prefix: tuple[str, ...]) -> None:
        if hasattr(cmd, "list_commands") and hasattr(cmd, "get_command"):
            ctx = cmd.make_context(cmd.name or "eidos", [], resilient_parsing=True)
            for name in cmd.list_commands(ctx):
                sub = cmd.get_command(ctx, name)
                if sub is not None:
                    _walk(sub, (*prefix, name))
        else:
            leaves.append((prefix, cmd))

    _walk(root, ())
    return leaves


def _is_path_param(param: Any) -> bool:
    """Return True when ``param`` is a Typer/Click filesystem ``Path`` parameter."""
    td = getattr(param, "type_descriptor", None)
    if td is not None and getattr(td, "annotation", None) is Path:
        return True
    if hasattr(param, "bare_type") and param.bare_type() == "PATH":
        return True
    param_type = getattr(param, "type", None)
    return param_type is not None and "Path" in type(param_type).__name__


def _param_readable_flag(param: Any) -> bool | None:
    """Extract the Typer/Click ``readable`` flag across Typer <0.29 and >=0.29."""
    td = getattr(param, "type_descriptor", None)
    if td is not None and getattr(td, "parameter_info", None) is not None:
        return getattr(td.parameter_info, "readable", None)
    param_type = getattr(param, "type", None)
    if param_type is not None:
        return getattr(param_type, "readable", None)
    return None


def _build_json_command_args(
    cmd: tuple[str, ...],
    *,
    target_path: Path | str | None = None,
    global_path: Path | str | None = None,
    target_arg: str | None = None,
) -> list[str]:
    """Build valid CLI invocation args for any ``--json``-capable command so Click never exits with code 2."""
    g_flags = ["-p", str(global_path)] if global_path is not None else []
    p_flags = ["-p", str(target_path)] if target_path is not None else []
    dlt_tgt = target_arg or "DLT-2026-001"
    mem_tgt = target_arg or "MEM-DEMO"
    br_tgt = target_arg or "SYS-DEMO"
    builders: dict[tuple[str, ...], Callable[[], list[str]]] = {
        ("doctor",): lambda: [*g_flags, "doctor", *p_flags, "--json"],
        ("validate",): lambda: [*g_flags, "validate", *p_flags, "--json"],
        ("drift",): lambda: [*g_flags, "drift", *p_flags, "-u", "--json"],
        ("context",): lambda: [*g_flags, "context", *p_flags, "-t", "demo", "--json"],
        ("config", "init"): lambda: [*g_flags, "config", "init", *p_flags, "--json"],
        ("config", "show"): lambda: [*g_flags, "config", "show", *p_flags, "--json"],
        ("config", "schema"): lambda: ["config", "schema", "--json"],
        ("spec", "list"): lambda: [*g_flags, "spec", "list", *p_flags, "--json"],
        ("spec", "schema"): lambda: ["spec", "schema", "--json"],
        ("spec", "discover"): lambda: [*g_flags, "spec", "discover", *p_flags, "--json"],
        ("delta", "list"): lambda: [*g_flags, "delta", "list", *p_flags, "--json"],
        ("delta", "show"): lambda: [*g_flags, "delta", "show", dlt_tgt, *p_flags, "--json"],
        ("delta", "verify"): lambda: [*g_flags, "delta", "verify", dlt_tgt, *p_flags, "--json"],
        ("delta", "audit"): lambda: [*g_flags, "delta", "audit", dlt_tgt, *p_flags, "--json"],
        ("delta", "apply"): lambda: [*g_flags, "delta", "apply", dlt_tgt, *p_flags, "--json"],
        ("delta", "status"): lambda: [*g_flags, "delta", "status", *p_flags, "--json"],
        ("delta", "conflicts"): lambda: [*g_flags, "delta", "conflicts", *p_flags, "--json"],
        ("delta", "archive"): lambda: [*g_flags, "delta", "archive", *p_flags, "--dry-run", "--json"],
        ("index", "status"): lambda: [*g_flags, "index", "status", *p_flags, "--json"],
        ("index", "sync"): lambda: [*g_flags, "index", "sync", *p_flags, "--no-semantic", "--json"],
        ("index", "search"): lambda: [*g_flags, "index", "search", "demo", *p_flags, "--json"],
        ("index", "blast-radius"): lambda: [*g_flags, "index", "blast-radius", br_tgt, *p_flags, "--json"],
        ("index", "repo-map"): lambda: [*g_flags, "index", "repo-map", *p_flags, "--json"],
        ("index", "find-symbol"): lambda: [*g_flags, "index", "find-symbol", "run", *p_flags, "--json"],
        ("index", "find-references"): lambda: [*g_flags, "index", "find-references", "run", *p_flags, "--json"],
        ("index", "semantic"): lambda: [*g_flags, "index", "semantic", "status", *p_flags, "--json"],
        ("index", "health"): lambda: [*g_flags, "index", "health", *p_flags, "--json"],
        ("index", "eval"): lambda: [*g_flags, "index", "eval", *p_flags, "--json"],
        ("index", "affected-tests"): lambda: [
            *g_flags,
            "index",
            "affected-tests",
            "-f",
            "src/app.py",
            *p_flags,
            "--json",
        ],
        ("memory", "add"): lambda: [
            *g_flags,
            "memory",
            "add",
            "-t",
            "Probe",
            "-g",
            "Rule.",
            *p_flags,
            "--no-semantic",
            "--json",
        ],
        ("memory", "update"): lambda: [
            *g_flags,
            "memory",
            "update",
            mem_tgt,
            "-t",
            "Updated",
            *p_flags,
            "--no-semantic",
            "--json",
        ],
        ("memory", "list"): lambda: [*g_flags, "memory", "list", *p_flags, "--json"],
        ("memory", "search"): lambda: [*g_flags, "memory", "search", "probe", *p_flags, "--no-semantic", "--json"],
        ("memory", "show"): lambda: [*g_flags, "memory", "show", mem_tgt, *p_flags, "--json"],
        ("memory", "verify"): lambda: [*g_flags, "memory", "verify", mem_tgt, *p_flags, "--json"],
        ("memory", "archive"): lambda: [*g_flags, "memory", "archive", mem_tgt, *p_flags, "--json"],
        ("memory", "audit"): lambda: [*g_flags, "memory", "audit", *p_flags, "--json"],
        ("memory", "promote"): lambda: [
            *g_flags,
            "memory",
            "promote",
            mem_tgt,
            "--to",
            "policy",
            "--spec-id",
            "POL-DEMO",
            *p_flags,
            "--json",
        ],
    }
    assert cmd in builders, f"Unregistered --json CLI command discovered: {' '.join(cmd)}"
    return builders[cmd]()


def _assert_valid_json_result(res: Any, *, context: str) -> dict[str, Any]:
    """Assert CLI invocation emitted a valid JSON object without uncaught exceptions or Click exit code 2."""
    assert res.exception is None or isinstance(res.exception, SystemExit), (
        f"[{context}] Unhandled exception: {res.exception!r}\noutput={res.output!r}"
    )
    assert res.exit_code != 2, f"[{context}] Unexpected Click usage exit_code=2:\noutput={res.output!r}"
    assert res.stdout.strip(), f"[{context}] Empty stdout (exit_code={res.exit_code}, output={res.output!r})"
    parsed = json.loads(res.stdout)
    assert isinstance(parsed, dict), f"[{context}] Expected JSON object, got {type(parsed).__name__}"
    return parsed


def _init_clean_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Eidos Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Eidos Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True, env=env)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True, env=env)
    subprocess.run(["git", "config", "user.name", "Eidos Test"], cwd=str(repo), check=True, env=env)
    ok, msg, _ = init_repository(repo, title="Uniformity Demo")
    assert ok, msg
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=str(repo), check=True, env=env)
    return repo / "eidos"


def test_inv_cli_safe_fs_chokepoint_guardrail(tmp_path: Path) -> None:
    """INV-CLI-SAFE-FS-CHOKEPOINT: Every CLI module outside _shared.py safe wrappers must avoid raw Path/os.path FS calls."""
    violations: list[str] = []
    scanned_files = sorted(CLI_DIR.rglob("*.py"))
    assert len(scanned_files) >= 13

    for py_path in scanned_files:
        rel = py_path.relative_to(REPO_ROOT).as_posix()
        source = py_path.read_text(encoding="utf-8")
        allowed = _ALLOWED_SHARED_FS_WRAPPERS if py_path.name == "_shared.py" else frozenset()
        violations.extend(_scan_cli_source_for_raw_fs_calls(source, rel, allowed_functions=allowed))

    assert not violations, "Raw CLI filesystem call violations (INV-CLI-SAFE-FS-CHOKEPOINT):\n" + "\n".join(violations)

    # Self-verify AST scanner catches synthetic raw Path, os.path, and getattr bypasses.
    bad_samples = (
        "def f(p):\n    return p.exists()\n",
        "def f(p):\n    return p.is_dir()\n",
        "def f(p):\n    return p.is_file()\n",
        "def f(p):\n    return p.is_symlink()\n",
        "def f(p):\n    return p.resolve()\n",
        "import os\ndef f(p):\n    return os.path.exists(p)\n",
        "import os.path as op\ndef f(p):\n    return op.realpath(p)\n",
        "from os.path import isfile\ndef f(p):\n    return isfile(p)\n",
        "from os.path import *\n",
        'def f(p):\n    return getattr(p, "resolve")()\n',
    )
    for sample in bad_samples:
        assert _scan_cli_source_for_raw_fs_calls(sample, "synthetic.py"), f"Scanner missed: {sample!r}"

    # Verify centralized safe FS helpers on valid, missing, null-byte, ENAMETOOLONG, and symlink-loop paths.
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    real_file = real_dir / "item.txt"
    real_file.write_text("ok", encoding="utf-8")
    missing = tmp_path / "missing_entry"
    null_path = Path("bad\x00path")
    long_path = tmp_path / ("A" * 300)

    assert _safe_exists(real_dir) is True
    assert _safe_is_dir(real_dir) is True
    assert _safe_is_file(real_dir) is False
    assert _safe_is_file(real_file) is True
    assert _safe_is_dir(real_file) is False
    assert _safe_exists(missing) is False
    assert _safe_is_dir(missing) is False
    assert _safe_is_file(missing) is False
    assert _safe_is_symlink(real_file) is False
    assert _safe_resolve_or_none(real_file) == real_file.resolve()
    assert _safe_resolve(real_file) == real_file.resolve()

    for hostile in (null_path, long_path):
        assert _safe_exists(hostile) is False
        assert _safe_is_dir(hostile) is False
        assert _safe_is_file(hostile) is False
        assert _safe_is_symlink(hostile) is False

    assert _safe_resolve_or_none(null_path) is None
    assert _safe_resolve(null_path) == null_path

    if os.name != "nt":
        loop_link = tmp_path / "loop_link"
        loop_link.symlink_to(loop_link)
        assert _safe_is_symlink(loop_link) is True
        assert _safe_exists(loop_link) is False
        assert _safe_resolve_or_none(loop_link) is None
        assert _safe_resolve(loop_link) == loop_link

    # Verify workspace_path_option factory defaults
    opt = workspace_path_option()
    assert opt.default is None
    assert opt.param_decls == ("--path", "-p")
    assert opt.help == DEFAULT_WORKSPACE_PATH_HELP
    assert opt.readable is False


def test_inv_cli_uniform_json_error_and_hostile_harness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INV-CLI-UNIFORM-JSON-ERROR-HARNESS: Uniform None/readable=False path options & valid JSON across all hostile states."""
    leaves = _discover_cli_leaf_commands()
    assert len(leaves) >= 48, f"Expected >= 48 CLI leaf commands, discovered {len(leaves)}"

    # 1. Verify root global --path/-p and every workspace command's path param defaults to None with readable=False.
    root_cmd = typer.main.get_command(app)
    root_path_params = [p for p in root_cmd.params if any(o in ("-p", "--path") for o in p.opts)]
    assert len(root_path_params) == 1
    assert root_path_params[0].default is None
    assert _param_readable_flag(root_path_params[0]) is False

    json_workspace_cmds: list[tuple[str, ...]] = []
    json_offline_cmds: list[tuple[str, ...]] = []

    for cmd_path, cmd_obj in leaves:
        has_json = any("--json" in p.opts for p in cmd_obj.params)
        if cmd_path in _NON_WORKSPACE_COMMANDS:
            if has_json:
                json_offline_cmds.append(cmd_path)
            continue

        path_opts = [p for p in cmd_obj.params if any(o in ("-p", "--path") for o in p.opts)]
        pos_path_args = [p for p in cmd_obj.params if type(p).__name__ == "TyperArgument" and _is_path_param(p)]
        assert path_opts or pos_path_args, f"Workspace command {' '.join(cmd_path)} missing -p/--path or path argument"
        for p in [*path_opts, *pos_path_args]:
            assert p.default is None, f"{' '.join(cmd_path)} param '{p.name}' must default to None, got {p.default!r}"
            assert _param_readable_flag(p) is False, (
                f"{' '.join(cmd_path)} param '{p.name}' must set readable=False so chmod 000 enters error boundaries"
            )
        if has_json:
            json_workspace_cmds.append(cmd_path)

    assert len(json_workspace_cmds) >= 36, f"Expected >= 36 JSON workspace commands, found {len(json_workspace_cmds)}"
    assert set(json_offline_cmds) == {("config", "schema"), ("spec", "schema")}

    # Verify offline schema commands emit valid JSON
    for off_cmd in json_offline_cmds:
        res_off = runner.invoke(app, _build_json_command_args(off_cmd))
        assert res_off.exit_code == 0, res_off.output
        _assert_valid_json_result(res_off, context=f"offline {' '.join(off_cmd)}")

    repo = tmp_path / "harness_repo"
    eidos_dir = _init_clean_git_repo(repo)
    monkeypatch.chdir(repo)

    # 2a. ENAMETOOLONG (-p "A" * 300) across EVERY --json workspace command
    long_path = "A" * 300
    for cmd_path in json_workspace_cmds:
        res = runner.invoke(app, _build_json_command_args(cmd_path, target_path=long_path))
        payload = _assert_valid_json_result(res, context=f"ENAMETOOLONG {' '.join(cmd_path)}")
        assert res.exit_code == 1, f"Expected exit_code=1 on ENAMETOOLONG for {cmd_path}: {payload}"
        assert "error" in payload

    # 2b. ENAMETOOLONG positional target arg ("X" * 300) across target-accepting --json commands
    long_target = "X" * 300
    for tgt_cmd in (
        ("delta", "show"),
        ("delta", "verify"),
        ("delta", "audit"),
        ("delta", "apply"),
        ("index", "blast-radius"),
        ("memory", "update"),
        ("memory", "show"),
        ("memory", "verify"),
        ("memory", "archive"),
        ("memory", "promote"),
    ):
        res_t = runner.invoke(app, _build_json_command_args(tgt_cmd, target_path=eidos_dir, target_arg=long_target))
        _assert_valid_json_result(res_t, context=f"POS_ENAMETOOLONG {' '.join(tgt_cmd)}")

    # 2c. POSIX chmod 000 unreadable eidos/ (explicit -p, global -p, and ambient) + read-only .cache/index.db (444/555)
    if os.name != "nt" and not (hasattr(os, "geteuid") and os.geteuid() == 0):
        # Unreadable eidos/ (chmod 000)
        unreadable_repo = tmp_path / "unreadable_repo"
        unreadable_eidos = _init_clean_git_repo(unreadable_repo)
        monkeypatch.chdir(unreadable_repo)
        os.chmod(unreadable_eidos, 0o000)
        try:
            for cmd_path in json_workspace_cmds:
                res_p = runner.invoke(app, _build_json_command_args(cmd_path, target_path=unreadable_eidos))
                _assert_valid_json_result(res_p, context=f"chmod000 -p {' '.join(cmd_path)}")

                res_amb = runner.invoke(app, _build_json_command_args(cmd_path))
                _assert_valid_json_result(res_amb, context=f"chmod000 ambient {' '.join(cmd_path)}")

            # Spot-check global -p with chmod 000 across root & subcommand groups
            for g_cmd in (("spec", "list"), ("delta", "list"), ("index", "status"), ("memory", "list"), ("validate",)):
                res_g = runner.invoke(app, _build_json_command_args(g_cmd, global_path=unreadable_eidos))
                _assert_valid_json_result(res_g, context=f"chmod000 global-p {' '.join(g_cmd)}")
        finally:
            os.chmod(unreadable_eidos, 0o755)

        # Read-only pre-synced .cache/index.db (444) + .cache (555) + eidos (555)
        ro_repo = tmp_path / "ro_synced_repo"
        ro_eidos = _init_clean_git_repo(ro_repo)
        monkeypatch.chdir(ro_repo)
        sync_res = runner.invoke(app, ["index", "sync", "-p", str(ro_eidos), "--no-semantic", "--json"])
        assert sync_res.exit_code == 0, sync_res.output
        cache_dir = ro_eidos / ".cache"
        sidecars = [p for p in cache_dir.iterdir() if p.is_file()]
        for sf in sidecars:
            os.chmod(sf, 0o444)
        os.chmod(cache_dir, 0o555)
        os.chmod(ro_eidos, 0o555)
        try:
            for cmd_path in json_workspace_cmds:
                res_ro = runner.invoke(app, _build_json_command_args(cmd_path, target_path=ro_eidos))
                _assert_valid_json_result(res_ro, context=f"RO_SYNCED {' '.join(cmd_path)}")
        finally:
            os.chmod(ro_eidos, 0o755)
            os.chmod(cache_dir, 0o755)
            for sf in sidecars:
                os.chmod(sf, 0o644)

        # Unsynced read-only eidos/ (chmod 555, no .cache/index.db)
        ro_unsynced_repo = tmp_path / "ro_unsynced_repo"
        ro_unsynced_eidos = _init_clean_git_repo(ro_unsynced_repo)
        shutil.rmtree(ro_unsynced_eidos / ".cache", ignore_errors=True)
        monkeypatch.chdir(ro_unsynced_repo)
        os.chmod(ro_unsynced_eidos, 0o555)
        try:
            for cmd_path in json_workspace_cmds:
                res_rou = runner.invoke(app, _build_json_command_args(cmd_path, target_path=ro_unsynced_eidos))
                _assert_valid_json_result(res_rou, context=f"RO_UNSYNCED {' '.join(cmd_path)}")
        finally:
            os.chmod(ro_unsynced_eidos, 0o755)


def test_cli_hardened_error_boundaries_emit_structured_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify newly hardened cli_error_boundary sites across config, spec, doctor, context, delta, index, memory, init."""
    import eidos.cli.config_commands as config_cmds
    import eidos.cli.context_command as ctx_cmd
    import eidos.cli.delta_commands as delta_cmds
    import eidos.cli.doctor_commands as doc_cmds
    import eidos.cli.index_commands as idx_cmds
    import eidos.cli.memory_commands as mem_cmds
    import eidos.cli.spec_commands as spec_cmds
    from eidos.core.workspace.config import ConfigValidationError

    repo = tmp_path / "err_repo"
    eidos_dir = _init_clean_git_repo(repo)
    monkeypatch.chdir(repo)

    # 1. config init ValueError & ConfigValidationError, config schema OSError
    with monkeypatch.context() as mp:
        mp.setattr(config_cmds, "init_config_file", lambda *a, **kw: (_ for _ in ()).throw(ValueError("symlink write")))
        res_ci = runner.invoke(app, ["config", "init", "-p", str(eidos_dir), "--json"])
        assert res_ci.exit_code == 1
        assert "symlink write" in _assert_valid_json_result(res_ci, context="config init ValueError")["error"]

        mp.setattr(
            config_cmds,
            "init_config_file",
            lambda *a, **kw: (_ for _ in ()).throw(ConfigValidationError(["bad schema key"])),
        )
        res_cve = runner.invoke(app, ["config", "init", "-p", str(eidos_dir), "--json"])
        assert res_cve.exit_code == 1
        payload_cve = _assert_valid_json_result(res_cve, context="config init ConfigValidationError")
        assert payload_cve["errors"] == ["bad schema key"]

        mp.setattr(
            config_cmds, "get_config_schema_info", lambda *a, **kw: (_ for _ in ()).throw(OSError("schema unreadable"))
        )
        res_cs = runner.invoke(app, ["config", "schema", "--json"])
        assert res_cs.exit_code == 1
        assert "schema unreadable" in _assert_valid_json_result(res_cs, context="config schema OSError")["error"]

    # 2. spec schema OSError
    with monkeypatch.context() as mp:
        mp.setattr(spec_cmds, "get_spec_schema_info", lambda *a, **kw: (_ for _ in ()).throw(OSError("spec io err")))
        res_ss = runner.invoke(app, ["spec", "schema", "--json"])
        assert res_ss.exit_code == 1
        assert "spec io err" in _assert_valid_json_result(res_ss, context="spec schema OSError")["error"]

    # 3. doctor SpecValidator sqlite3.OperationalError emits valid JSON error envelope
    with monkeypatch.context() as mp:
        mp.setattr(
            doc_cmds.SpecValidator,
            "validate_directory",
            lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("readonly validate")),
        )
        res_doc = runner.invoke(app, ["doctor", "-p", str(eidos_dir), "--json"])
        assert res_doc.exit_code == 1
        assert "readonly validate" in _assert_valid_json_result(res_doc, context="doctor sqlite error")["error"]

    # 4. context --uncommitted route_git_diff_workspaces & get_git_diff_files OSError
    with monkeypatch.context() as mp:
        mp.setattr(ctx_cmd, "route_git_diff_workspaces", lambda *a, **kw: (_ for _ in ()).throw(OSError("route boom")))
        res_ctx_r = runner.invoke(app, ["context", "--uncommitted", "--json"])
        assert res_ctx_r.exit_code == 1
        assert "route boom" in _assert_valid_json_result(res_ctx_r, context="context route OSError")["error"]

    with monkeypatch.context() as mp:
        mp.setattr("eidos.vcs.diff.get_git_diff_files", lambda *a, **kw: (_ for _ in ()).throw(OSError("diff boom")))
        res_ctx_d = runner.invoke(app, ["context", "--uncommitted", "-p", str(eidos_dir), "--json"])
        assert res_ctx_d.exit_code == 1
        assert "diff boom" in _assert_valid_json_result(res_ctx_d, context="context diff OSError")["error"]

    # 5. memory add --from-diff route_git_diff_workspaces & get_git_diff_files OSError
    with monkeypatch.context() as mp:
        mp.setattr(mem_cmds, "route_git_diff_workspaces", lambda *a, **kw: (_ for _ in ()).throw(OSError("mem route")))
        res_mr = runner.invoke(app, ["memory", "add", "-t", "T", "-g", "G", "--from-diff", "--no-semantic", "--json"])
        assert res_mr.exit_code == 1
        assert "mem route" in _assert_valid_json_result(res_mr, context="memory route OSError")["error"]

    with monkeypatch.context() as mp:
        mp.setattr("eidos.vcs.diff.get_git_diff_files", lambda *a, **kw: (_ for _ in ()).throw(OSError("mem diff")))
        res_md = runner.invoke(
            app,
            ["memory", "add", "-t", "T", "-g", "G", "--from-diff", "-p", str(eidos_dir), "--no-semantic", "--json"],
        )
        assert res_md.exit_code == 1
        assert "mem diff" in _assert_valid_json_result(res_md, context="memory diff OSError")["error"]

    # 6. index affected-tests route_git_diff_workspaces & get_git_diff_files OSError
    with monkeypatch.context() as mp:
        mp.setattr(idx_cmds, "route_git_diff_workspaces", lambda *a, **kw: (_ for _ in ()).throw(OSError("at route")))
        res_atr = runner.invoke(app, ["index", "affected-tests", "--uncommitted", "--json"])
        assert res_atr.exit_code == 1
        assert "at route" in _assert_valid_json_result(res_atr, context="affected-tests route OSError")["error"]

    with monkeypatch.context() as mp:
        mp.setattr("eidos.vcs.diff.get_git_diff_files", lambda *a, **kw: (_ for _ in ()).throw(OSError("at diff")))
        res_atd = runner.invoke(app, ["index", "affected-tests", "--uncommitted", "-p", str(eidos_dir), "--json"])
        assert res_atd.exit_code == 1
        assert "at diff" in _assert_valid_json_result(res_atd, context="affected-tests diff OSError")["error"]

    # 7. delta show parse_spec_file OSError & delta changelog ChangelogGenerator OSError
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    dlt_file = eidos_dir / "deltas" / "dlt-2026-001.md"
    dlt_file.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Demo\nstatus: proposed\n---\n", encoding="utf-8"
    )
    with monkeypatch.context() as mp:
        mp.setattr(delta_cmds, "parse_spec_file", lambda *a, **kw: (_ for _ in ()).throw(OSError("parse unreadable")))
        res_ds = runner.invoke(app, ["delta", "show", "DLT-2026-001", "-p", str(eidos_dir), "--json"])
        assert res_ds.exit_code == 1
        assert "parse unreadable" in _assert_valid_json_result(res_ds, context="delta show parse OSError")["error"]

    with monkeypatch.context() as mp:
        mp.setattr(delta_cmds, "ChangelogGenerator", lambda *a, **kw: (_ for _ in ()).throw(OSError("changelog io")))
        res_cl = runner.invoke(app, ["delta", "changelog", "--stdout", "-p", str(eidos_dir)])
        assert res_cl.exit_code == 1
        assert res_cl.exception is None or isinstance(res_cl.exception, SystemExit)
        assert "changelog io" in res_cl.output

    # 8. init AGENTS.md RuntimeError fails cleanly without unhandled traceback
    new_proj = tmp_path / "init_err_proj"
    new_proj.mkdir()
    with monkeypatch.context() as mp:
        mp.setattr(
            "eidos.plugin.agents_md.resolve_plugin_root",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("plugin root err")),
        )
        res_init = runner.invoke(app, ["init", str(new_proj)])
        assert res_init.exit_code == 1
        assert res_init.exception is None or isinstance(res_init.exception, SystemExit)
        assert "plugin root err" in res_init.output
