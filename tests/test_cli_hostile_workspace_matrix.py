"""CLI workspace chokepoint AST guardrail and auto-discovered hostile workspace matrix tests."""

from __future__ import annotations

import ast
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

import eidos.cli._shared as cli_shared
import eidos.cli._workspace as cli_workspace
from eidos.cli.main import app

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_DIR = REPO_ROOT / "src" / "eidos" / "cli"

FORBIDDEN_CLI_COMMAND_CALLS: frozenset[str] = frozenset(
    {
        "load_repo_config",
        "load_repo_config_with_errors",
        "load_repo_config_with_sources",
        "find_config_file",
        "_find_symlink_parent_for_config",
        "find_symlink_ancestor",
        "validate_config_file",
        "load_cli_repo_config",
        "load_cli_repo_config_with_sources",
        "_resolve_portal_roots",
        "_resolve_portal_safe_roots",
        "_detect_cli_eidos_symlink_error",
        "resolve_spec_and_repo_roots",
        "find_repo_root",
        "load_project",
        "resolve_cli_eidos_dir",
        "require_cli_eidos_dir",
        "resolve_cli_repo_root",
        "_resolve_cli_config_roots",
        "resolve_cli_spec_target_and_dir",
        "reject_symlinked_cli_eidos_dir",
        "route_git_diff_subproject",
        "resolve_git_diff_workspace_eidos_dirs",
        "resolve_uncommitted_workspace_eidos_dirs",
    }
)

NON_WORKSPACE_COMMANDS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("info",),
        ("config", "schema"),
        ("spec", "schema"),
    }
)


def _discover_cli_leaf_commands() -> list[tuple[str, ...]]:
    """Introspect ``typer.main.get_command(app)`` recursively to return every registered CLI leaf command."""
    root = typer.main.get_command(app)
    leaves: list[tuple[str, ...]] = []

    def _walk(cmd: Any, prefix: tuple[str, ...]) -> None:
        if hasattr(cmd, "list_commands") and hasattr(cmd, "get_command"):
            ctx = cmd.make_context(cmd.name or "eidos", [], resilient_parsing=True)
            for name in cmd.list_commands(ctx):
                sub = cmd.get_command(ctx, name)
                if sub is not None:
                    _walk(sub, (*prefix, name))
        else:
            leaves.append(prefix)

    _walk(root, ())
    return leaves


def _build_workspace_command_args(
    cmd: tuple[str, ...],
    target_path: Path,
    *,
    out_dir: Path,
    json_mode: bool = False,
) -> list[str]:
    """Build minimal valid CLI arguments for any workspace-aware leaf command so Click never exits with code 2."""
    tp = str(target_path)
    builders: dict[tuple[str, ...], Callable[[], list[str]]] = {
        ("doctor",): lambda: ["doctor", "-p", tp, *(["--json"] if json_mode else [])],
        ("init",): lambda: ["init", tp],
        ("validate",): lambda: ["validate", tp, *(["--json"] if json_mode else [])],
        ("drift",): lambda: ["drift", "-p", tp, "-u", *(["--json"] if json_mode else [])],
        ("context",): lambda: ["context", "-p", tp, "-t", "architecture", *(["--json"] if json_mode else [])],
        ("config", "init"): lambda: ["config", "init", "-p", tp, *(["--json"] if json_mode else [])],
        ("config", "show"): lambda: ["config", "show", "-p", tp, *(["--json"] if json_mode else [])],
        ("spec", "list"): lambda: ["spec", "list", "-p", tp, *(["--json"] if json_mode else [])],
        ("spec", "show"): lambda: ["spec", "show", "SYS-DEMO", "-p", tp],
        ("spec", "create"): lambda: ["spec", "create", "domain", "DOM-PROBE", "-t", "Probe Domain", "-p", tp],
        ("spec", "delete"): lambda: ["spec", "delete", "SYS-DEMO", "-p", tp],
        ("spec", "discover"): lambda: ["spec", "discover", "-p", tp, *(["--json"] if json_mode else [])],
        ("delta", "list"): lambda: ["delta", "list", "-p", tp, *(["--json"] if json_mode else [])],
        ("delta", "show"): lambda: ["delta", "show", "DLT-2026-001", "-p", tp, *(["--json"] if json_mode else [])],
        ("delta", "create"): lambda: ["delta", "create", "auto", "-t", "Probe Delta", "-p", tp],
        ("delta", "verify"): lambda: [
            "delta",
            "verify",
            "DLT-2026-001",
            "-p",
            tp,
            *(["--json"] if json_mode else []),
        ],
        ("delta", "audit"): lambda: ["delta", "audit", "DLT-2026-001", "-p", tp, *(["--json"] if json_mode else [])],
        ("delta", "apply"): lambda: ["delta", "apply", "DLT-2026-001", "-p", tp, *(["--json"] if json_mode else [])],
        ("delta", "status"): lambda: ["delta", "status", "-p", tp, *(["--json"] if json_mode else [])],
        ("delta", "conflicts"): lambda: ["delta", "conflicts", "-p", tp, *(["--json"] if json_mode else [])],
        ("delta", "delete"): lambda: ["delta", "delete", "DLT-2026-001", "-p", tp],
        ("delta", "changelog"): lambda: ["delta", "changelog", "-p", tp, "--stdout"],
        ("delta", "archive"): lambda: ["delta", "archive", "-p", tp, "--dry-run", *(["--json"] if json_mode else [])],
        ("index", "status"): lambda: ["index", "status", "-p", tp, *(["--json"] if json_mode else [])],
        ("index", "sync"): lambda: ["index", "sync", "-p", tp, "--no-semantic", *(["--json"] if json_mode else [])],
        ("index", "search"): lambda: ["index", "search", "demo", "-p", tp, *(["--json"] if json_mode else [])],
        ("index", "blast-radius"): lambda: [
            "index",
            "blast-radius",
            "SYS-DEMO",
            "-p",
            tp,
            *(["--json"] if json_mode else []),
        ],
        ("index", "repo-map"): lambda: ["index", "repo-map", "-p", tp, *(["--json"] if json_mode else [])],
        ("index", "find-symbol"): lambda: [
            "index",
            "find-symbol",
            "demo",
            "-p",
            tp,
            *(["--json"] if json_mode else []),
        ],
        ("index", "find-references"): lambda: [
            "index",
            "find-references",
            "demo",
            "-p",
            tp,
            *(["--json"] if json_mode else []),
        ],
        ("index", "semantic"): lambda: ["index", "semantic", "status", "-p", tp, *(["--json"] if json_mode else [])],
        ("index", "health"): lambda: ["index", "health", "-p", tp, *(["--json"] if json_mode else [])],
        ("index", "eval"): lambda: ["index", "eval", "-p", tp, *(["--json"] if json_mode else [])],
        ("index", "affected-tests"): lambda: [
            "index",
            "affected-tests",
            "-f",
            "src/app.py",
            "-p",
            tp,
            *(["--json"] if json_mode else []),
        ],
        ("memory", "add"): lambda: [
            "memory",
            "add",
            "-t",
            "Probe Memory",
            "-g",
            "Keep tests deterministic.",
            "-p",
            tp,
            *(["--json"] if json_mode else []),
        ],
        ("memory", "update"): lambda: [
            "memory",
            "update",
            "MEM-DEMO",
            "-t",
            "Updated Probe",
            "-p",
            tp,
            *(["--json"] if json_mode else []),
        ],
        ("memory", "list"): lambda: ["memory", "list", "-p", tp, *(["--json"] if json_mode else [])],
        ("memory", "search"): lambda: ["memory", "search", "probe", "-p", tp, *(["--json"] if json_mode else [])],
        ("memory", "show"): lambda: ["memory", "show", "MEM-DEMO", "-p", tp, *(["--json"] if json_mode else [])],
        ("memory", "verify"): lambda: ["memory", "verify", "MEM-DEMO", "-p", tp, *(["--json"] if json_mode else [])],
        ("memory", "archive"): lambda: ["memory", "archive", "MEM-DEMO", "-p", tp, *(["--json"] if json_mode else [])],
        ("memory", "audit"): lambda: ["memory", "audit", "-p", tp, *(["--json"] if json_mode else [])],
        ("memory", "promote"): lambda: [
            "memory",
            "promote",
            "MEM-DEMO",
            "--to",
            "policy",
            "--spec-id",
            "POL-DEMO",
            "-p",
            tp,
            *(["--json"] if json_mode else []),
        ],
        ("portal", "serve"): lambda: ["portal", "serve", "-p", tp],
        ("portal", "build"): lambda: ["portal", "build", "-p", tp, "-o", str(out_dir)],
    }
    assert cmd in builders, f"Unregistered CLI workspace command discovered: {' '.join(cmd)}"
    return builders[cmd]()


def _write_minimal_specs(eidos_dir: Path, *, system_id: str = "SYS-DEMO") -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        f"---\ntype: product/system\nid: {system_id}\ntitle: Demo System\nstatus: active\n"
        "archetypes:\n  - library\n---\n# System: Demo\n\nBody.\n",
        encoding="utf-8",
    )


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            snap[p.relative_to(root).as_posix()] = p.read_bytes()
    return snap


def _init_git_repo(repo_root: Path) -> None:
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_root), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_root), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo_root), check=True)


def test_inv_cli_workspace_chokepoint_ast_guardrail() -> None:
    """INV-CLI-WORKSPACE-CHOKEPOINT-ENFORCEMENT: All CLI command modules route workspace/config resolution through _workspace.py."""
    cli_files = sorted(CLI_DIR.glob("*.py"))
    command_files = [p for p in cli_files if p.name not in ("__init__.py", "_shared.py", "_workspace.py", "main.py")]
    assert len(command_files) == 13, f"Expected 13 CLI command modules, found {[p.name for p in command_files]}"

    index_delegating_modules = frozenset(
        {
            "index_commands.py",
            "index_query_commands.py",
            "index_analytics_commands.py",
        }
    )

    violations: list[str] = []
    index_helper_delegates_to_chokepoint = False
    for mod_path in [*command_files, CLI_DIR / "main.py"]:
        source = mod_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(mod_path))
        calls_chokepoint = False
        imports_index_workspace_helper = False
        calls_index_workspace_helper = False

        if mod_path.name == "index_helpers.py":
            for stmt in tree.body:
                if isinstance(stmt, ast.FunctionDef) and stmt.name == "_resolve_index_workspace":
                    for sub in ast.walk(stmt):
                        if isinstance(sub, ast.Call):
                            sub_fn = sub.func
                            sub_name = (
                                sub_fn.id
                                if isinstance(sub_fn, ast.Name)
                                else (sub_fn.attr if isinstance(sub_fn, ast.Attribute) else "")
                            )
                            if sub_name == "resolve_cli_workspace":
                                index_helper_delegates_to_chokepoint = True

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module == "eidos.cli.index_helpers" and any(
                    a.name == "_resolve_index_workspace" for a in node.names
                ):
                    imports_index_workspace_helper = True
                for alias in node.names:
                    if alias.name == "*":
                        violations.append(f"{mod_path.name}:{node.lineno} uses wildcard import from {node.module}")
                    if alias.name in FORBIDDEN_CLI_COMMAND_CALLS:
                        violations.append(f"{mod_path.name}:{node.lineno} imports forbidden helper '{alias.name}'")
            elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_CLI_COMMAND_CALLS:
                violations.append(f"{mod_path.name}:{node.lineno} references forbidden helper '.{node.attr}'")
            elif isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
                if name in FORBIDDEN_CLI_COMMAND_CALLS:
                    violations.append(f"{mod_path.name}:{node.lineno} calls forbidden helper '{name}()'")
                if name in ("resolve_cli_workspace", "route_git_diff_workspaces"):
                    calls_chokepoint = True
                if name == "_resolve_index_workspace" or (
                    isinstance(func, ast.Call)
                    and isinstance(func.func, ast.Name)
                    and func.func.id == "_resolve_facade"
                    and len(func.args) >= 2
                    and isinstance(func.args[0], ast.Constant)
                    and func.args[0].value == "_resolve_index_workspace"
                    and isinstance(func.args[1], ast.Name)
                    and func.args[1].id == "_resolve_index_workspace"
                ):
                    calls_index_workspace_helper = True

        if mod_path.name != "main.py":
            if mod_path.name in index_delegating_modules:
                if not (calls_chokepoint or (imports_index_workspace_helper and calls_index_workspace_helper)):
                    violations.append(
                        f"{mod_path.name} must route through index_helpers._resolve_index_workspace() "
                        "or call resolve_cli_workspace()/route_git_diff_workspaces()"
                    )
            elif not calls_chokepoint:
                violations.append(f"{mod_path.name} never calls resolve_cli_workspace() or route_git_diff_workspaces()")

    if not index_helper_delegates_to_chokepoint:
        violations.append("index_helpers.py::_resolve_index_workspace must call resolve_cli_workspace() directly")

    assert not violations, "CLI workspace chokepoint AST guardrail violations:\n" + "\n".join(violations)

    # Enforce modular size ceilings on _shared.py (< 800 LOC) and _workspace.py (< 1,200 LOC).
    shared_lines = len((CLI_DIR / "_shared.py").read_text(encoding="utf-8").splitlines())
    workspace_lines = len((CLI_DIR / "_workspace.py").read_text(encoding="utf-8").splitlines())
    assert shared_lines < 800, f"src/eidos/cli/_shared.py exceeded 800 LOC ({shared_lines})"
    assert workspace_lines < 1200, f"src/eidos/cli/_workspace.py exceeded 1,200 LOC ({workspace_lines})"

    # Verify PEP 562 __dir__ discovery and exact identity parity across reload on _shared.py.
    import importlib

    shared_dir = dir(cli_shared)
    for name in cli_shared._WORKSPACE_REEXPORTS:
        assert name in shared_dir, f"eidos.cli._shared.__dir__() missing '{name}'"
        assert getattr(cli_shared, name) is getattr(cli_workspace, name), (
            f"eidos.cli._shared.{name} does not preserve exact identity with eidos.cli._workspace.{name}"
        )
    importlib.reload(cli_workspace)
    assert cli_shared.resolve_cli_workspace is cli_workspace.resolve_cli_workspace


def test_inv_cli_hostile_workspace_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-CLI-HOSTILE-WORKSPACE-MATRIX: Auto-discovered CLI matrix fails closed (exit_code == 1) on hostile symlinks/loops and succeeds on benign mounts/custom dirs."""
    discovered = _discover_cli_leaf_commands()
    assert len(discovered) >= 48, f"Expected >= 48 CLI leaf commands, discovered {len(discovered)}"

    workspace_commands = [cmd for cmd in discovered if cmd not in NON_WORKSPACE_COMMANDS]
    # Verify every non-workspace classification corresponds to a real registered command
    for non_ws in NON_WORKSPACE_COMMANDS:
        assert non_ws in discovered, f"Stale NON_WORKSPACE_COMMANDS entry: {non_ws}"

    # Verify every discovered workspace command has a registered valid minimal-arg builder
    probe_out = tmp_path / "probe_out"
    for cmd in workspace_commands:
        args = _build_workspace_command_args(cmd, tmp_path / "eidos", out_dir=probe_out)
        assert args[: len(cmd)] == list(cmd)

    # ------------------------------------------------------------------
    # Fixtures 1 & 2 (POSIX symlinks): symlinked eidos/ -> /outside & symlink loop eidos -> eidos
    # ------------------------------------------------------------------
    if os.name != "nt":
        outside = tmp_path / "outside_secret"
        _write_minimal_specs(outside / "eidos", system_id="SYS-OUTSIDE")
        (outside / "eidos" / "eidos.yaml").write_text(
            "version: 1\ndrift:\n  warn_only: true\n",
            encoding="utf-8",
        )
        outside_before = _snapshot_tree(outside)

        repo_sym = tmp_path / "hostile_sym_repo"
        _init_git_repo(repo_sym)
        (repo_sym / "src").mkdir()
        (repo_sym / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo_sym / "eidos").symlink_to(outside / "eidos")

        repo_loop = tmp_path / "hostile_loop_repo"
        _init_git_repo(repo_loop)
        (repo_loop / "src").mkdir()
        (repo_loop / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

        monkeypatch.chdir(repo_sym)
        for cmd in workspace_commands:
            args = _build_workspace_command_args(cmd, repo_sym / "eidos", out_dir=tmp_path / "sym_site")
            res = runner.invoke(app, args)
            assert res.exit_code == 1, (
                f"Expected exit_code == 1 on symlinked eidos/ for {cmd} ({args}), "
                f"got {res.exit_code}; output:\n{res.output}"
            )
            assert res.exception is None or isinstance(res.exception, SystemExit), (
                f"Uncaught exception on symlinked eidos/ for {cmd}: {res.exception!r}"
            )
            out_low = res.output.lower()
            assert "symbolic link" in out_low or "symlink" in out_low, (
                f"Missing symlink rejection diagnostic for {cmd}; output:\n{res.output}"
            )

        # Also verify --json hostile output produces valid JSON error envelopes (exit_code == 1)
        for cmd in (("validate",), ("drift",), ("context",), ("config", "show"), ("spec", "list"), ("doctor",)):
            j_args = _build_workspace_command_args(
                cmd, repo_sym / "eidos", out_dir=tmp_path / "sym_site", json_mode=True
            )
            j_res = runner.invoke(app, j_args)
            assert j_res.exit_code == 1, f"Expected exit_code == 1 in JSON mode for {cmd}:\n{j_res.output}"
            parsed_err = json.loads(j_res.stdout)
            assert isinstance(parsed_err, dict)
            if cmd == ("doctor",):
                assert parsed_err["checks"]["living_specs"]["exists"] is False

        # Doctor table on symlink loop must display FAIL (not UNINITIALIZED)
        res_doc_loop = runner.invoke(app, ["doctor", "-p", str(repo_loop / "eidos")])
        assert res_doc_loop.exit_code == 1
        assert "UNINITIALIZED" not in res_doc_loop.output
        assert "FAIL" in res_doc_loop.output

        # Stage 2 P0 regression: portal build/serve -p <repo_root> when repo has design/ + symlinked eidos/ -> /outside
        evil_portal_repo = tmp_path / "evil_portal_repo"
        _init_git_repo(evil_portal_repo)
        (evil_portal_repo / "design").mkdir()
        (evil_portal_repo / "eidos").symlink_to(outside / "eidos")
        for p_args in (
            ["portal", "build", "-p", str(evil_portal_repo), "-o", str(tmp_path / "evil_site")],
            ["portal", "serve", "-p", str(evil_portal_repo)],
        ):
            res_ep = runner.invoke(app, p_args)
            assert res_ep.exit_code == 1, (
                f"Portal bypass via repo root with design/ + symlinked eidos/: {res_ep.output}"
            )
            assert "symbolic link" in res_ep.output.lower() or "symlink" in res_ep.output.lower()
        assert _snapshot_tree(outside) == outside_before

        # Stage 2 P1 regression: global -p + subcommand doctor -p . must still reject symlinked ./eidos
        monkeypatch.chdir(repo_sym)
        res_doc_bypass = runner.invoke(app, ["-p", str(tmp_path), "doctor", "-p", "."])
        assert res_doc_bypass.exit_code == 1, f"Doctor global -p bypass: {res_doc_bypass.output}"
        assert "symbolic link" in res_doc_bypass.output.lower() or "symlink" in res_doc_bypass.output.lower()

        # Verify zero writes/mutations inside /outside
        assert _snapshot_tree(outside) == outside_before, "Hostile symlink run mutated files outside repo_root!"

        # Also test symlink loop eidos -> eidos across EVERY workspace-aware command
        monkeypatch.chdir(repo_loop)
        for cmd in workspace_commands:
            args = _build_workspace_command_args(cmd, repo_loop / "eidos", out_dir=tmp_path / "loop_site")
            res = runner.invoke(app, args)
            assert res.exit_code == 1, (
                f"Expected exit_code == 1 on symlink loop for {cmd} ({args}), "
                f"got {res.exit_code}; output:\n{res.output}"
            )
            assert res.exception is None or isinstance(res.exception, SystemExit), (
                f"Uncaught exception on symlink loop for {cmd}: {res.exception!r}"
            )
            out_low = res.output.lower()
            assert "symbolic link" in out_low or "symlink" in out_low or "loop" in out_low, (
                f"Missing symlink loop diagnostic for {cmd}; output:\n{res.output}"
            )

        # Subdirectory ascent test on symlinked eidos/ (portal & context)
        for ascent_args in (
            ["portal", "build", "-p", str(repo_sym / "src"), "-o", str(tmp_path / "asc_site")],
            ["portal", "serve", "-p", str(repo_sym / "src")],
            ["context", "-p", str(repo_sym / "src"), "-t", "demo", "--json"],
        ):
            res_asc = runner.invoke(app, ascent_args)
            assert res_asc.exit_code == 1, (
                f"Subdirectory ascent failed to reject symlink: {ascent_args}\n{res_asc.output}"
            )
            assert "symbolic link" in res_asc.output.lower() or "symlink" in res_asc.output.lower()

        # ------------------------------------------------------------------
        # Fixture 3: Valid non-git project under benign symlinked mount parent (/mnt_link/service/eidos)
        # ------------------------------------------------------------------
        real_mount = tmp_path / "real_mount"
        service_dir = real_mount / "service"
        _write_minimal_specs(service_dir / "eidos", system_id="SYS-MOUNT")
        (service_dir / "eidos" / "eidos.yaml").write_text(
            "version: 1\ndrift:\n  fail_on_warnings: false\n",
            encoding="utf-8",
        )
        (service_dir / "src").mkdir(parents=True, exist_ok=True)
        (service_dir / "src" / "main.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")

        mnt_link = tmp_path / "mnt_link"
        mnt_link.symlink_to(real_mount)
        mnt_eidos = mnt_link / "service" / "eidos"
        monkeypatch.chdir(mnt_link / "service")

        served_calls: list[Path] = []
        monkeypatch.setattr(
            "eidos.cli.portal_commands.run_portal_server",
            lambda eidos_dir, host, port, open_browser: served_calls.append(Path(eidos_dir)),
        )

        mount_smoke_commands: list[list[str]] = [
            ["config", "show", "-p", str(mnt_eidos), "--json"],
            ["validate", str(mnt_eidos), "--json"],
            ["context", "-p", str(mnt_eidos), "-t", "demo", "--json"],
            ["portal", "build", "-p", str(mnt_eidos), "-o", str(tmp_path / "mnt_site")],
            ["portal", "serve", "-p", str(mnt_eidos)],
            ["spec", "list", "-p", str(mnt_eidos), "--json"],
            ["spec", "show", "SYS-MOUNT", "-p", str(mnt_eidos)],
            ["spec", "discover", "-p", str(mnt_eidos), "--json"],
            ["delta", "list", "-p", str(mnt_eidos), "--json"],
            ["delta", "status", "-p", str(mnt_eidos), "--json"],
            ["memory", "list", "-p", str(mnt_eidos), "--json"],
            ["index", "status", "-p", str(mnt_eidos), "--json"],
        ]
        for ok_args in mount_smoke_commands:
            res_ok = runner.invoke(app, ok_args)
            assert res_ok.exit_code == 0, f"Benign mount symlink failed for {ok_args}:\n{res_ok.output}"
        assert len(served_calls) == 1

        # Doctor on non-git benign mount: git check fails (expected), but config & living specs checks MUST pass
        res_doc = runner.invoke(app, ["doctor", "-p", str(mnt_eidos), "--json"])
        doc_data = json.loads(res_doc.stdout)
        assert doc_data["checks"]["repo_config"]["ok"] is True
        assert doc_data["checks"]["living_specs"]["ok"] is True
        assert doc_data["checks"]["living_specs"]["valid"] is True

        # Stage 2 P1 regressions on benign mount parents: config init, global -p init, global -p spec discover
        res_cfg_init = runner.invoke(app, ["config", "init", "-p", str(mnt_eidos), "--force", "--json"])
        assert res_cfg_init.exit_code == 0, f"config init failed on benign mount parent:\n{res_cfg_init.output}"
        new_mnt_svc = real_mount / "new_svc_global"
        new_mnt_svc.mkdir(parents=True)
        res_glob_disc = runner.invoke(app, ["-p", str(mnt_link / "new_svc_global"), "spec", "discover", "--json"])
        assert res_glob_disc.exit_code == 0, f"global -p spec discover failed on benign mount:\n{res_glob_disc.output}"
        assert Path(json.loads(res_glob_disc.stdout)["repo_root"]).resolve() == new_mnt_svc.resolve()
        res_glob_init = runner.invoke(app, ["-p", str(mnt_link / "new_svc_global"), "init"])
        assert res_glob_init.exit_code == 0, f"global -p init failed on benign mount:\n{res_glob_init.output}"
        assert (new_mnt_svc / "eidos" / "system.md").is_file()

        # Stage 2 P1 regression: normalize_cli_repo_paths must not strip repo_root for escaping symlinks
        esc_repo = tmp_path / "esc_norm_repo"
        esc_repo.mkdir()
        (esc_repo / "evil_link").symlink_to(outside / "eidos" / "system.md")
        norm_esc = cli_shared.normalize_cli_repo_paths([str(esc_repo / "evil_link")], esc_repo)
        assert norm_esc != ["evil_link"], f"Escaping symlink stripped to repo-relative: {norm_esc}"

        # Drift on a git repo beneath the benign mount symlink must succeed cleanly
        git_service = real_mount / "git_service"
        _init_git_repo(git_service)
        _write_minimal_specs(git_service / "eidos", system_id="SYS-MNTGIT")
        subprocess.run(["git", "add", "."], cwd=str(git_service), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(git_service), check=True)
        res_drift = runner.invoke(app, ["drift", "-p", str(mnt_link / "git_service" / "eidos"), "-u", "--json"])
        assert res_drift.exit_code == 0, f"Drift failed on benign mount git repo:\n{res_drift.output}"
        assert json.loads(res_drift.stdout)["is_clean"] is True

    # ------------------------------------------------------------------
    # Fixture 4: Custom spec dir (-p custom_specs) & eidos_dir == repo_root
    # ------------------------------------------------------------------
    custom_repo = tmp_path / "custom_repo"
    _init_git_repo(custom_repo)
    custom_specs = custom_repo / "custom_specs"
    _write_minimal_specs(custom_specs, system_id="SYS-CUSTOM")
    (custom_specs / "eidos.yaml").write_text("version: 1\ncontext:\n  default_tier: anchor\n", encoding="utf-8")

    ws_custom = cli_workspace.resolve_cli_workspace(custom_specs, strict_config=True)
    assert ws_custom.repo_root == custom_repo.resolve()
    assert ws_custom.eidos_dir == custom_specs.resolve()
    assert ws_custom.config.context.default_tier == "anchor"
    assert cli_workspace.resolve_eidos_rel_prefix(ws_custom.eidos_dir, ws_custom.repo_root) == "custom_specs"

    for custom_args in (
        ["validate", str(custom_specs), "--json"],
        ["config", "show", "-p", str(custom_specs), "--json"],
        ["spec", "list", "-p", str(custom_specs), "--json"],
        ["index", "status", "-p", str(custom_specs), "--json"],
        ["context", "-p", str(custom_specs), "-t", "demo", "--json"],
    ):
        res_c = runner.invoke(app, custom_args)
        assert res_c.exit_code == 0, f"Custom spec dir failed for {custom_args}:\n{res_c.output}"

    # eidos_dir == repo_root (spec files placed directly at repository root)
    root_spec_repo = tmp_path / "root_spec_repo"
    _init_git_repo(root_spec_repo)
    _write_minimal_specs(root_spec_repo, system_id="SYS-ROOTONLY")
    ws_root = cli_workspace.resolve_cli_workspace(root_spec_repo, strict_config=True)
    assert ws_root.repo_root == root_spec_repo.resolve()
    assert ws_root.eidos_dir == root_spec_repo.resolve()
    assert cli_workspace.resolve_eidos_rel_prefix(ws_root.eidos_dir, ws_root.repo_root) == ""
    res_root_val = runner.invoke(app, ["validate", str(root_spec_repo), "--json"])
    assert res_root_val.exit_code == 0, res_root_val.output
    assert json.loads(res_root_val.stdout)["is_clean"] is True


def test_workspace_chokepoint_modes_and_routing_edges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise resolve_cli_workspace and route_git_diff_workspaces edge cases (missing dirs, non-dirs, multi-root, bad config)."""
    # Missing directory with require_exists=True exits with code 1
    with pytest.raises(typer.Exit) as exc_missing:
        cli_workspace.resolve_cli_workspace(tmp_path / "does_not_exist", require_exists=True, strict_config=False)
    assert exc_missing.value.exit_code == 1

    # Regular file with require_exists=True exits with code 1
    not_a_dir = tmp_path / "plain_file.txt"
    not_a_dir.write_text("hi", encoding="utf-8")
    with pytest.raises(typer.Exit) as exc_file:
        cli_workspace.resolve_cli_workspace(not_a_dir, require_exists=True, strict_config=False)
    assert exc_file.value.exit_code == 1

    # Invalid YAML fails closed when strict_config=True, and collects config_errors when strict_config=False
    bad_repo = tmp_path / "bad_cfg_repo"
    _write_minimal_specs(bad_repo / "eidos")
    (bad_repo / "eidos" / "eidos.yaml").write_text("version: 999\nunknown_bad_key: true\n", encoding="utf-8")

    with pytest.raises(typer.Exit) as exc_bad_cfg:
        cli_workspace.resolve_cli_workspace(bad_repo / "eidos", strict_config=True)
    assert exc_bad_cfg.value.exit_code == 1

    ws_non_strict = cli_workspace.resolve_cli_workspace(bad_repo / "eidos", strict_config=False)
    assert ws_non_strict.config_errors
    assert ws_non_strict.config_path == bad_repo / "eidos" / "eidos.yaml"

    # Explicit path routing via route_git_diff_workspaces
    routed, all_dirs = cli_workspace.route_git_diff_workspaces(bad_repo / "eidos", strict_config=False)
    assert len(routed) == 1
    assert routed[0].eidos_dir == (bad_repo / "eidos").resolve()
    assert all_dirs == []

    # Monorepo allow_multi routing with clean working tree returns all nested projects when rootless
    mono = tmp_path / "mono_routing"
    _init_git_repo(mono)
    _write_minimal_specs(mono / "svc_a" / "eidos", system_id="SYS-SVCA")
    _write_minimal_specs(mono / "svc_b" / "eidos", system_id="SYS-SVCB")
    subprocess.run(["git", "add", "."], cwd=str(mono), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init mono"], cwd=str(mono), check=True)
    monkeypatch.chdir(mono)
    multi_ws, discovered_dirs = cli_workspace.route_git_diff_workspaces(
        None,
        uncommitted=True,
        allow_multi=True,
        strict_config=False,
    )
    assert len(multi_ws) == 2
    assert len(discovered_dirs) == 2

    # Dirtying only svc_a narrows allow_multi routing to svc_a alone
    (mono / "svc_a" / "README.md").write_text("changed\n", encoding="utf-8")
    dirty_ws, _ = cli_workspace.route_git_diff_workspaces(
        None,
        uncommitted=True,
        allow_multi=True,
        strict_config=False,
    )
    assert len(dirty_ws) == 1
    assert dirty_ws[0].eidos_dir == (mono / "svc_a" / "eidos").resolve()

    # Monorepo with BOTH root eidos/ and nested svc_a/eidos: clean working tree defaults to root eidos/
    _write_minimal_specs(mono / "eidos", system_id="SYS-MONOROOT")
    subprocess.run(["git", "add", "."], cwd=str(mono), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add root eidos"], cwd=str(mono), check=True)
    clean_root_ws, _ = cli_workspace.route_git_diff_workspaces(
        None,
        uncommitted=True,
        allow_multi=True,
        strict_config=False,
    )
    assert len(clean_root_ws) == 1
    assert clean_root_ws[0].eidos_dir == (mono / "eidos").resolve()

    # Renamed file and .cache-only uncommitted changes handling
    (mono / "svc_b" / "eidos" / ".cache").mkdir(parents=True, exist_ok=True)
    (mono / "svc_b" / "eidos" / ".cache" / "ignored.tmp").write_text("x", encoding="utf-8")
    assert cli_workspace.resolve_uncommitted_workspace_eidos_dirs(mono) == []
    subprocess.run(["git", "mv", "svc_a/README.md", "svc_a/README_MOVED.md"], cwd=str(mono), check=True)
    renamed_dirs = cli_workspace.resolve_uncommitted_workspace_eidos_dirs(mono)
    assert [d.resolve() for d in renamed_dirs] == [(mono / "svc_a" / "eidos").resolve()]

    # Non-git directory returns empty uncommitted list and non-git commit-range fallback loads local config
    non_git = tmp_path / "plain_nongit"
    _write_minimal_specs(non_git / "eidos", system_id="SYS-NONGIT")
    assert cli_workspace.resolve_uncommitted_workspace_eidos_dirs(non_git) == []
    assert (
        cli_workspace.resolve_git_diff_workspace_eidos_dirs(
            non_git,
            base_ref=None,
            head_ref="HEAD",
            uncommitted=False,
            eidos_dirs=[non_git / "eidos"],
        )
        == []
    )
    from eidos.vcs.diff import GitResolutionError

    with pytest.raises(GitResolutionError):
        cli_workspace.resolve_git_diff_workspace_eidos_dirs(
            mono,
            base_ref="nonexistent_ref_xyz",
            head_ref="HEAD",
            uncommitted=False,
            eidos_dirs=[mono / "eidos"],
        )

    # Repo literally named "eidos" with .git inside it resolves repo_root == itself
    named_eidos_repo = tmp_path / "eidos"
    _init_git_repo(named_eidos_repo)
    assert cli_workspace.resolve_cli_repo_root(named_eidos_repo) == named_eidos_repo.resolve()

    # Fallback start used when eidos_dir does not exist
    assert cli_workspace.resolve_cli_repo_root(tmp_path / "nonexistent_spec_dir", fallback_start=mono) == mono.resolve()

    # Direct wrappers: load_cli_repo_config, resolve_cli_spec_target_and_dir, resolve_hint_eidos_dirs
    loaded_cfg = cli_workspace.load_cli_repo_config(mono / "eidos", repo_root=mono)
    assert loaded_cfg is not None
    assert cli_workspace.resolve_hint_eidos_dirs([]) == []
    assert cli_workspace.resolve_hint_eidos_dirs(["", "   "]) == []
    monkeypatch.chdir(non_git)
    assert cli_workspace.resolve_hint_eidos_dirs(["eidos/system.md"]) == [(non_git / "eidos").resolve()]
    assert cli_workspace.resolve_hint_eidos_dirs(["eidos"]) == [(non_git / "eidos").resolve()]
    # Portal spec root detection on custom dir containing system.md
    assert cli_workspace._is_portal_spec_root(non_git / "eidos") is True
    custom_sys = tmp_path / "custom_sys_dir"
    _write_minimal_specs(custom_sys, system_id="SYS-PORTALCUSTOM")
    assert cli_workspace._is_portal_spec_root(custom_sys) is True
    monkeypatch.chdir(custom_sys)
    assert cli_workspace.resolve_cli_eidos_dir(None) == Path(".")
    spec_dir, norm_t = cli_workspace.resolve_cli_spec_target_and_dir("SYS-NONGIT", non_git / "eidos")
    assert spec_dir == non_git / "eidos"
    assert norm_t == "SYS-NONGIT"

    # resolve_eidos_rel_prefix when outside repo or symlinked
    assert cli_workspace.resolve_eidos_rel_prefix(custom_sys, mono) == "custom_sys_dir"
    if os.name != "nt":
        sym_prefix_repo = tmp_path / "sym_prefix_repo"
        sym_prefix_repo.mkdir()
        ext_target = tmp_path / "ext_target_dir"
        ext_target.mkdir()
        sym_sub = sym_prefix_repo / "sub"
        sym_sub.mkdir()
        sym_ed = sym_sub / "eidos"
        sym_ed.symlink_to(ext_target)
        assert cli_workspace.resolve_eidos_rel_prefix(sym_ed, sym_prefix_repo) == "sub/eidos"
        assert cli_workspace.resolve_eidos_rel_prefix(sym_ed, sym_ed) == ""
        assert cli_workspace.resolve_eidos_rel_prefix(sym_ed, mono) == "eidos"

        # Symlink loop beneath a non-existent child resolves repo root safely above the loop
        loop_parent = tmp_path / "loop_parent_link"
        loop_parent.symlink_to(loop_parent)
        assert (
            cli_workspace.resolve_cli_repo_root(loop_parent / "sub" / "eidos", fallback_start=mono)
            == tmp_path.resolve()
        )

        # Nested symlinked eidos/ beneath explicit repo root caught by resolve_cli_workspace
        nested_sym_repo = tmp_path / "nested_sym_repo"
        _init_git_repo(nested_sym_repo)
        _write_minimal_specs(ext_target / "real_eidos", system_id="SYS-EXT")
        (nested_sym_repo / "eidos").symlink_to(ext_target / "real_eidos")
        ws_nested_warn = cli_workspace.resolve_cli_workspace(
            nested_sym_repo,
            strict_config=False,
            require_eidos=False,
            reject_symlinks=False,
        )
        assert ws_nested_warn.symlink_error is not None
        with pytest.raises(typer.Exit) as exc_nested:
            cli_workspace.resolve_cli_workspace(
                nested_sym_repo,
                strict_config=False,
                require_eidos=False,
                reject_symlinks=True,
            )
        assert exc_nested.value.exit_code == 1

    # Stage 2 P1 regressions (cross-platform): spec discover rejects regular files, keeps non-Eidos specs/ pinned, honors global -p
    plain_f = mono / "plain.txt"
    plain_f.write_text("hi\n", encoding="utf-8")
    res_disc_file = runner.invoke(app, ["spec", "discover", "-p", str(plain_f), "--json"])
    assert res_disc_file.exit_code == 1, f"spec discover accepted regular file:\n{res_disc_file.output}"

    ruby_pkg = mono / "ruby_svc"
    (ruby_pkg / "specs").mkdir(parents=True)
    (ruby_pkg / "specs" / "foo_spec.rb").write_text("# test\n", encoding="utf-8")
    res_disc_ruby = runner.invoke(app, ["spec", "discover", "-p", str(ruby_pkg), "--json"])
    assert res_disc_ruby.exit_code == 0, res_disc_ruby.output
    assert Path(json.loads(res_disc_ruby.stdout)["repo_root"]).resolve() == ruby_pkg.resolve()

    res_disc_global = runner.invoke(app, ["-p", str(ruby_pkg), "spec", "discover", "--json"])
    assert res_disc_global.exit_code == 0, res_disc_global.output
    assert Path(json.loads(res_disc_global.stdout)["repo_root"]).resolve() == ruby_pkg.resolve()

    # resolve_cli_workspace(Path(".") / "eidos", explicit_target=True, require_eidos=False) inside uninitialized subdir must NOT ascend to parent repo's invalid eidos.yaml
    (mono / "eidos" / "eidos.yaml").write_text("version: 999\n", encoding="utf-8")
    monkeypatch.chdir(ruby_pkg)
    ws_local = cli_workspace.resolve_cli_workspace(
        Path(".") / "eidos",
        explicit_target=True,
        require_eidos=False,
        strict_config=True,
    )
    assert ws_local.repo_root == ruby_pkg.resolve()
    assert ws_local.config_path is None
    (mono / "eidos" / "eidos.yaml").unlink()
