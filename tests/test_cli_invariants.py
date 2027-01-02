"""CLI safe-FS chokepoint, uniform JSON error harness, workspace routing, and flag parity invariant tests.

Consolidates executable guardrails for:
- INV-CLI-SAFE-FS-CHOKEPOINT
- INV-CLI-UNIFORM-JSON-ERROR-HARNESS
- INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING
- INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT
"""

from __future__ import annotations

import ast
import contextlib
import http.client
import json
import os
import shutil
import sqlite3
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import orjson
import pytest
import typer

import eidos.cli.drift_commands as drift_cmds
from eidos.cli._shared import (
    DEFAULT_WORKSPACE_PATH_HELP,
    _safe_exists,
    _safe_is_dir,
    _safe_is_file,
    _safe_is_symlink,
    _safe_resolve,
    _safe_resolve_or_none,
    ensure_single_subproject_hints,
    fail_cli,
    normalize_cli_repo_paths,
    prefix_project_item,
    prefix_project_path,
    resolve_cli_repo_root,
    resolve_cli_spec_target_and_dir,
    resolve_eidos_rel_prefix,
    route_git_diff_subproject,
    workspace_path_option,
)
from eidos.cli.config_commands import _resolve_repo_root_for_eidos
from eidos.cli.main import app
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.config import CONFIG_FILENAME
from eidos.vcs import GitResolutionError
from tests._helpers import commit_all, inv_id
from tests._helpers import init_git_repo as _init_git_repo
from tests._helpers import run_git as _git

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
        ("index", "pull"): lambda: [*g_flags, "index", "pull", *p_flags, "--json"],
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


def _parse_json(res: Any) -> dict[str, Any]:
    assert res.exception is None or isinstance(res.exception, SystemExit), f"Unhandled exception: {res.exception!r}"
    assert res.stdout.strip(), f"Expected JSON stdout, got empty (exit_code={res.exit_code}, output={res.output!r})"
    parsed = json.loads(res.stdout)
    assert isinstance(parsed, dict)
    return parsed


def _init_clean_git_repo(repo: Path) -> Path:
    _init_git_repo(repo)
    ok, msg, _ = init_repository(repo, title="Uniformity Demo")
    assert ok, msg
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    commit_all(repo, "initial")
    return repo / "eidos"


def _scaffold_clean_project(
    repo: Path,
    *,
    sys_id: str = "SYS-DEMO",
    title: str = "Demo System",
    with_git: bool = True,
) -> Path:
    """Create a minimal clean Eidos project (no synthetic INV-* needed)."""
    repo.mkdir(parents=True, exist_ok=True)
    if with_git:
        _init_git_repo(repo)
    ok, msg, _ = init_repository(repo, title=title)
    assert ok, msg
    eidos_dir = repo / "eidos"
    (eidos_dir / "system.md").write_text(
        f"---\ntype: product/system\nid: {sys_id}\ntitle: {title}\nstatus: active\narchetypes:\n  - library\n---\n"
        f"# System: {title}\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (eidos_dir / "domains" / "core").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\ndomain: DOM-CORE\n---\n"
        "# Container: App\n\n## Public Surface\n* `run`\n",
        encoding="utf-8",
    )
    if with_git:
        commit_all(repo, "initial commit")
    return eidos_dir


def _scaffold_acme_project(project_dir: Path, *, sys_id: str = "SYS-ACME", cnt_id: str = "CNT-BILLING") -> Path:
    """Create a minimal generic Acme repository with TypeScript/TSX sources, invariant binding, and archived delta."""
    project_dir.mkdir(parents=True, exist_ok=True)
    ok, msg, _ = init_repository(project_dir, title="Acme Billing Platform", force=True)
    assert ok, msg
    eidos_dir = project_dir / "eidos"

    (eidos_dir / "system.md").write_text(
        f"---\ntype: product/system\nid: {sys_id}\ntitle: Acme Billing Platform\nstatus: active\n"
        "archetypes:\n  - core\n---\n"
        "# System: Acme Billing Platform\n\n## Overview\nGeneric Acme platform.\n",
        encoding="utf-8",
    )
    dom_dir = eidos_dir / "domains" / "billing"
    (dom_dir / "capabilities").mkdir(parents=True, exist_ok=True)
    (dom_dir / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing Domain\nstatus: active\n"
        "classification: core\n---\n"
        "# Domain: Billing\n\n## Boundary\nHandles Acme ledger billing.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "billing.md").write_text(
        f"---\ntype: tech/container\nid: {cnt_id}\ntitle: Billing Service\nstatus: active\n"
        "container_type: api_service\nruntime: TypeScript / Node 22\nsource_path: src\ndomain: DOM-BILLING\n---\n"
        "# Container: Billing Service\n\n## Responsibility\nExecutes ledger postings.\n\n"
        "## Public Surface\n* `postCharge`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "ledger.md").write_text(
        f"---\ntype: tech/component\nid: CMP-LEDGER\ntitle: LedgerEngine\ncontainer: {cnt_id}\nstatus: active\n"
        "source_path: src/ledger\ndomain: DOM-BILLING\n---\n"
        "# Component: LedgerEngine\n\n## Responsibility\nComputes ledger totals.\n\n"
        "## Public Surface\n* `postCharge`\n* `LedgerBadge`\n",
        encoding="utf-8",
    )
    (dom_dir / "capabilities" / "invoicing.md").write_text(
        "---\ntype: product/capability\nid: CAP-INVOICING\ntitle: Ledger Invoicing\ndomain: DOM-BILLING\n"
        "status: active\nversion: '1.0.0'\n"
        "technical:\n"
        f"  containers:\n    - {cnt_id}\n"
        "  components:\n    - CMP-LEDGER\n"
        "  invariants:\n"
        "    - id: INV-LEDGER-ACCURACY\n"
        "      rule: Ledger postings must balance debits and credits.\n"
        "      test_binding: tests/test_ledger.py::test_ledger_balance\n---\n"
        "# Capability: Ledger Invoicing\n\n## Job To Be Done\nPost accurate invoices (`INV-LEDGER-ACCURACY`).\n",
        encoding="utf-8",
    )

    (project_dir / "src" / "ledger").mkdir(parents=True, exist_ok=True)
    (project_dir / "src" / "ledger" / "charge.ts").write_text(
        "export function postCharge(cents: number): number {\n  return cents;\n}\n",
        encoding="utf-8",
    )
    (project_dir / "src" / "ledger" / "LedgerBadge.tsx").write_text(
        "export function LedgerBadge(): string {\n  return 'ok';\n}\n",
        encoding="utf-8",
    )
    (project_dir / "src" / "pages" / "[id]").mkdir(parents=True, exist_ok=True)
    (project_dir / "src" / "pages" / "[id]" / "page.tsx").write_text(
        "import { LedgerBadge } from '../../ledger/LedgerBadge';\n"
        "export function InvoicePage(): string {\n  return LedgerBadge();\n}\n",
        encoding="utf-8",
    )

    (project_dir / "tests").mkdir(parents=True, exist_ok=True)
    (project_dir / "tests" / "test_ledger.py").write_text(
        "def test_ledger_balance() -> None:\n    # Verifies INV-LEDGER-ACCURACY\n    assert 100 == 100\n",
        encoding="utf-8",
    )
    (project_dir / "tests" / "charge.test.ts").write_text(
        "import { postCharge } from '../src/ledger/charge';\nif (postCharge(50) !== 50) throw new Error('mismatch');\n",
        encoding="utf-8",
    )
    (project_dir / "tests" / "route_page.test.tsx").write_text(
        "import { InvoicePage } from '../src/pages/[id]/page';\nif (!InvoicePage()) throw new Error('empty');\n",
        encoding="utf-8",
    )

    archive_dir = eidos_dir / "deltas" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    (archive_dir / "dlt-2026-001-bootstrap-ledger-a1b2.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001-BOOTSTRAP-LEDGER-A1B2\n"
        "title: Bootstrap Acme Ledger\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Initial Acme ledger setup.\n"
        "mutations:\n  - operation: add\n    target: CMP-LEDGER\n    details: Add LedgerEngine component.\n---\n"
        "# SpecDelta: Bootstrap Acme Ledger\n\n## Summary\nHistorical applied SpecDelta.\n",
        encoding="utf-8",
    )
    return eidos_dir


# ---------------------------------------------------------------------------
# Safe-FS Chokepoint & Uniform Hostile JSON Error Harness
# (INV-CLI-SAFE-FS-CHOKEPOINT, INV-CLI-UNIFORM-JSON-ERROR-HARNESS)
# ---------------------------------------------------------------------------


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
    cli_runner: Any,
) -> None:
    """INV-CLI-UNIFORM-JSON-ERROR-HARNESS: Uniform None/readable=False path options & valid JSON across all hostile states."""
    runner = cli_runner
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
    cli_runner: Any,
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

    runner = cli_runner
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


# ---------------------------------------------------------------------------
# Unified CLI Error Handling, Rich Escaping, Globbing & Workspace Routing
# (INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING)
# ---------------------------------------------------------------------------


def test_inv_cli_unified_error_and_workspace_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cli_runner: Any,
) -> None:
    """Verify INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING across CLI JSON/Rich errors, brace globs, archived deltas, custom spec roots, and validate parity."""
    runner = cli_runner

    # 1. Static AST check: zero raw `orjson.dumps(...)` inside `typer.echo(...)` across `src/eidos/cli/*.py`
    #    outside `_shared.py:echo_json`.
    cli_src_dir = CLI_DIR
    bypass_sites: list[str] = []
    for py_file in sorted(cli_src_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "typer"
                and node.func.attr == "echo"
            ):
                if py_file.name == "_shared.py":
                    continue
                call_src = ast.unparse(node)
                if "orjson.dumps" in call_src:
                    bypass_sites.append(f"{py_file.name}:{node.lineno}: {call_src}")
    assert bypass_sites == [], (
        f"INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING violated by raw orjson echo: {bypass_sites}"
    )

    # 2. Direct fail_cli checks: Rich bracket preservation (`[id]`, `[a-z]`, `[bold]`) & indented ANSI-free JSON
    with pytest.raises(typer.Exit) as exc_rich:
        fail_cli("Route 'src/pages/[id]/[...slug].tsx' failed [a-z] check", label="Route [id] Error", exit_code=2)
    assert exc_rich.value.exit_code == 2
    rich_out = capsys.readouterr().out
    assert "Route [id] Error:" in rich_out
    assert "src/pages/[id]/[...slug].tsx" in rich_out
    assert "[a-z]" in rich_out

    with pytest.raises(typer.Exit) as exc_json:
        fail_cli(
            "Missing directory 'src/pages/[id]'",
            json_output=True,
            extra_json={"is_clean": False, "discovered_subprojects": ["apps/web/eidos"]},
        )
    assert exc_json.value.exit_code == 1
    json_raw = capsys.readouterr().out
    assert "\x1b[" not in json_raw
    assert "\n  " in json_raw  # indented via OPT_INDENT_2
    parsed_err = orjson.loads(json_raw)
    assert parsed_err == {
        "error": "Missing directory 'src/pages/[id]'",
        "is_clean": False,
        "discovered_subprojects": ["apps/web/eidos"],
    }

    # 3. End-to-end CLI Rich error bracket preservation, affected-tests brace-aware `--file`, and archived `delta status`
    acme_repo = tmp_path / "acme_repo"
    eidos_dir = _scaffold_acme_project(acme_repo)
    _git(acme_repo, "init")
    _git(acme_repo, "add", ".")
    _git(acme_repo, "commit", "-m", "chore: bootstrap acme repo")

    res_sync = runner.invoke(app, ["index", "sync", "--no-semantic", "--path", str(eidos_dir), "--json"])
    assert res_sync.exit_code == 0, res_sync.output
    assert orjson.loads(res_sync.stdout)["status"] in ("synchronized", "rebuilt", "clean")

    # End-to-end Rich bracket preservation across validate, context, spec show, and delta status
    missing_bracket_dir = acme_repo / "src" / "pages" / "[id]" / "missing_specs"
    res_val_missing = runner.invoke(app, ["validate", str(missing_bracket_dir)])
    assert res_val_missing.exit_code == 1
    assert "[id]" in res_val_missing.output

    res_val_missing_json = runner.invoke(app, ["validate", str(missing_bracket_dir), "--json"])
    assert res_val_missing_json.exit_code == 1
    val_err_json = orjson.loads(res_val_missing_json.stdout)
    assert "[id]" in val_err_json["error"] and val_err_json["is_clean"] is False

    res_spec_bracket = runner.invoke(app, ["spec", "show", "CMP-[id]-MISSING", "--path", str(eidos_dir)])
    assert res_spec_bracket.exit_code == 1
    assert "CMP-[id]-MISSING" in res_spec_bracket.output

    # Brace-aware `--file` splitting & expansion in `eidos index affected-tests`
    monkeypatch.chdir(acme_repo)
    res_aff_brace = runner.invoke(
        app,
        ["index", "affected-tests", "-f", "src/ledger/*.{ts,tsx}", "--json"],
    )
    assert res_aff_brace.exit_code == 0, res_aff_brace.output
    aff_payload = orjson.loads(res_aff_brace.stdout)
    assert aff_payload["changed_files"] == ["src/ledger/LedgerBadge.tsx", "src/ledger/charge.ts"]
    aff_targets = {item["target"] for item in aff_payload["tests"]}
    assert "tests/test_ledger.py::test_ledger_balance" in aff_targets
    assert "tests/charge.test.ts" in aff_targets

    # Literal Next.js `[id]` route file + brace/wildcard globs in `affected-tests -f` must NOT fracture or fail globbing
    res_aff_nextjs = runner.invoke(
        app,
        ["index", "affected-tests", "-f", "src/pages/[id]/page.tsx,src/ledger/*.{ts,tsx}", "--json"],
    )
    assert res_aff_nextjs.exit_code == 0, res_aff_nextjs.output
    aff_next_payload = orjson.loads(res_aff_nextjs.stdout)
    assert "src/pages/[id]/page.tsx" in aff_next_payload["changed_files"]
    assert "tests/route_page.test.tsx" in {item["target"] for item in aff_next_payload["tests"]}

    res_aff_id_brace = runner.invoke(
        app,
        ["index", "affected-tests", "-f", "src/pages/[id]/page.{ts,tsx}", "--json"],
    )
    assert res_aff_id_brace.exit_code == 0, res_aff_id_brace.output
    aff_id_brace_payload = orjson.loads(res_aff_id_brace.stdout)
    assert aff_id_brace_payload["changed_files"] == ["src/pages/[id]/page.tsx"]
    assert "tests/route_page.test.tsx" in {item["target"] for item in aff_id_brace_payload["tests"]}

    res_aff_id_wild = runner.invoke(
        app,
        ["index", "affected-tests", "-f", "src/pages/[id]/*.tsx", "--json"],
    )
    assert res_aff_id_wild.exit_code == 0, res_aff_id_wild.output
    aff_id_wild_payload = orjson.loads(res_aff_id_wild.stdout)
    assert aff_id_wild_payload["changed_files"] == ["src/pages/[id]/page.tsx"]
    assert "tests/route_page.test.tsx" in {item["target"] for item in aff_id_wild_payload["tests"]}

    # `-f "."` skips root directory cleanly with zero changed files
    res_aff_dot = runner.invoke(app, ["index", "affected-tests", "-f", ".", "--json"])
    assert res_aff_dot.exit_code == 0, res_aff_dot.output
    aff_dot_payload = orjson.loads(res_aff_dot.stdout)
    assert aff_dot_payload["changed_files"] == []
    assert aff_dot_payload["count"] == 0

    # Directory matches, STANDARD_EXCLUDED_DIRS (`__pycache__`), and `workspace.exclude` filtering in `affected-tests -f`
    (acme_repo / "src" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (acme_repo / "src" / "__pycache__" / "cached_mod.py").write_text("X = 1\n", encoding="utf-8")
    (acme_repo / "src" / "ignored_gen.ts").write_text("export const IGN = 1;\n", encoding="utf-8")
    cfg_yaml = eidos_dir / "eidos.yaml"
    cfg_yaml.write_text('version: 1\nworkspace:\n  exclude:\n    - "src/ignored_gen.ts"\n', encoding="utf-8")
    try:
        res_aff_excl = runner.invoke(
            app,
            [
                "index",
                "affected-tests",
                "-f",
                "src/**,src/**/__pycache__/*.py,src/ignored_gen.{ts,tsx}",
                "--json",
            ],
        )
        assert res_aff_excl.exit_code == 0, res_aff_excl.output
        aff_excl_payload = orjson.loads(res_aff_excl.stdout)
        assert aff_excl_payload["changed_files"] == [
            "src/ledger/LedgerBadge.tsx",
            "src/ledger/charge.ts",
            "src/pages/[id]/page.tsx",
        ]
    finally:
        cfg_yaml.unlink(missing_ok=True)
        (acme_repo / "src" / "ignored_gen.ts").unlink(missing_ok=True)
        (acme_repo / "src" / "__pycache__" / "cached_mod.py").unlink(missing_ok=True)
        (acme_repo / "src" / "__pycache__").rmdir()

    # Subdirectory CWD `eidos memory add -f pages/[id]/page.tsx` resolves literal `[id]` path relative to repo_root
    monkeypatch.chdir(acme_repo / "src")
    res_mem_id = runner.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Next.js [id] Route Gotcha",
            "--category",
            "project",
            "--summary",
            "Resolve subdirectory [id] paths against repo root.",
            "--guidance",
            "Keep literal [id] segments intact when normalizing CWD-relative CLI paths.",
            "-f",
            "pages/[id]/page.tsx",
            "--no-semantic",
            "--json",
        ],
    )
    assert res_mem_id.exit_code == 0, res_mem_id.output
    mem_id_payload = orjson.loads(res_mem_id.stdout)
    assert mem_id_payload["targets"]["paths"] == ["src/pages/[id]/page.tsx"]
    assert "CNT-BILLING" in mem_id_payload["inferred_entities"]
    monkeypatch.chdir(acme_repo)

    # Planned (non-existent) brace glob fallback in `affected-tests -f` still resolves component owner
    res_aff_planned = runner.invoke(
        app,
        ["index", "affected-tests", "-f", "src/ledger/*.{go,rs}", "--json"],
    )
    assert res_aff_planned.exit_code == 0, res_aff_planned.output
    aff_planned_payload = orjson.loads(res_aff_planned.stdout)
    assert aff_planned_payload["changed_files"] == ["src/ledger/*.go", "src/ledger/*.rs"]
    assert "tests/test_ledger.py::test_ledger_balance" in {item["target"] for item in aff_planned_payload["tests"]}

    # Archived SpecDelta parity between `eidos delta show` and `eidos delta status` (prefix, full ID, Rich & JSON)
    res_show_arch = runner.invoke(app, ["delta", "show", "DLT-2026-001", "--path", str(eidos_dir), "--json"])
    assert res_show_arch.exit_code == 0, res_show_arch.output
    show_arch_data = orjson.loads(res_show_arch.stdout)
    assert show_arch_data["id"] == "DLT-2026-001-BOOTSTRAP-LEDGER-A1B2"
    assert show_arch_data["is_archived"] is True

    res_status_arch_json = runner.invoke(app, ["delta", "status", "DLT-2026-001", "--path", str(eidos_dir), "--json"])
    assert res_status_arch_json.exit_code == 0, res_status_arch_json.output
    status_arch_data = orjson.loads(res_status_arch_json.stdout)
    assert status_arch_data["id"] == show_arch_data["id"]
    assert status_arch_data["status"] == "applied"
    assert "archive" in status_arch_data["path"]

    res_status_arch_rich = runner.invoke(app, ["delta", "status", "DLT-2026-001", "--path", str(eidos_dir)])
    assert res_status_arch_rich.exit_code == 0, res_status_arch_rich.output
    assert "DLT-2026-001-BOOTSTRAP-LEDGER-A1B2" in res_status_arch_rich.output
    assert "applied" in res_status_arch_rich.output

    # 4. Custom spec-directory repo-root resolution via `resolve_cli_repo_root`
    custom_ws = tmp_path / "custom_acme_ws"
    custom_specs = custom_ws / "architecture_specs"
    custom_specs.mkdir(parents=True)
    (custom_ws / "src").mkdir()
    (custom_specs / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-ACME-CUSTOM\ntitle: Custom Acme\nstatus: active\n"
        "archetypes:\n  - core\n---\n"
        "# System: Custom Acme\n",
        encoding="utf-8",
    )
    assert resolve_cli_repo_root(custom_specs) == custom_ws.resolve()
    assert _resolve_repo_root_for_eidos(custom_specs) == custom_ws.resolve()
    assert resolve_eidos_rel_prefix(custom_specs, custom_ws) == "architecture_specs"
    assert resolve_eidos_rel_prefix(custom_ws, custom_ws) == ""
    assert resolve_eidos_rel_prefix(custom_specs, tmp_path / "unrelated_root") == "architecture_specs"
    fallback_probe = tmp_path / "uninitialized_ws"
    fallback_probe.mkdir()
    assert resolve_cli_repo_root(fallback_probe / "nonexistent_specs", fallback_start=fallback_probe) == (
        fallback_probe.resolve()
    )

    # 5. Monorepo vs single-project `eidos validate` parity (JSON keys, warning/error prefixes, Rich output)
    monorepo = tmp_path / "acme_monorepo"
    sub_a = monorepo / "packages" / "billing"
    sub_b = monorepo / "packages" / "shipping"
    eidos_a = _scaffold_acme_project(sub_a, sys_id="SYS-ACME-BILLING", cnt_id="CNT-BILLING")
    eidos_b = _scaffold_acme_project(sub_b, sys_id="SYS-ACME-SHIPPING", cnt_id="CNT-SHIPPING")
    # Introduce a broken cross-reference + `[id]` source_path error in sub_b to verify Rich bracket safety & prefix parity
    (eidos_b / "architecture" / "components" / "ledger.md").write_text(
        "---\ntype: tech/component\nid: CMP-LEDGER\ntitle: ShippingLedger\ncontainer: CNT-MISSING\nstatus: active\n"
        "source_path: src/pages/[id]/missing\n---\n# Component: ShippingLedger\n\n## Public Surface\n* `postCharge`\n",
        encoding="utf-8",
    )
    _git(monorepo, "init")
    monkeypatch.chdir(monorepo)

    single_a_json_res = runner.invoke(app, ["validate", str(eidos_a), "--json"])
    assert single_a_json_res.exit_code == 0, single_a_json_res.output
    single_a_json = orjson.loads(single_a_json_res.stdout)

    single_b_json_res = runner.invoke(app, ["validate", str(eidos_b), "--json"])
    assert single_b_json_res.exit_code == 1
    single_b_json = orjson.loads(single_b_json_res.stdout)
    assert single_b_json["is_clean"] is False
    assert single_b_json["broken_references"]

    mono_json_res = runner.invoke(app, ["validate", "--json"])
    assert mono_json_res.exit_code == 1
    mono_json = orjson.loads(mono_json_res.stdout)
    assert mono_json["is_clean"] is False
    assert mono_json["total_docs"] == single_a_json["total_docs"] + single_b_json["total_docs"]
    assert mono_json["valid_docs"] == single_a_json["valid_docs"] + single_b_json["valid_docs"]
    assert any(ref.startswith("[packages/shipping] ") for ref in mono_json["broken_references"])
    assert len(mono_json["monorepo_projects"]) == 2
    for proj_entry in mono_json["monorepo_projects"]:
        base_keys = set(single_a_json.keys())
        assert base_keys.issubset(proj_entry.keys())

    mono_rich_res = runner.invoke(app, ["validate"])
    assert mono_rich_res.exit_code == 1
    assert "=== Project: packages/billing" in mono_rich_res.output
    assert "=== Project: packages/shipping" in mono_rich_res.output
    assert "Broken Cross-References:" in mono_rich_res.output
    assert "src/pages/[id]/missing" in mono_rich_res.output


def test_shared_routing_and_path_normalization_helpers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise shared prefix, path normalization, spec target resolution, and monorepo diff/hint routers."""
    assert prefix_project_item("", "msg") == "msg"
    assert prefix_project_item(".", "msg") == "msg"
    assert prefix_project_item("packages/billing", "msg") == "[packages/billing] msg"
    assert prefix_project_path("", "src/a.ts") == "src/a.ts"
    assert prefix_project_path(".", "src/a.ts") == "src/a.ts"
    assert prefix_project_path("packages/billing", "src/a.ts") == "packages/billing/src/a.ts"

    monorepo = tmp_path / "routing_mono"
    sub_a = monorepo / "services" / "alpha"
    sub_b = monorepo / "services" / "beta"
    eidos_a = _scaffold_acme_project(sub_a, sys_id="SYS-ALPHA", cnt_id="CNT-ALPHA")
    _scaffold_acme_project(sub_b, sys_id="SYS-BETA", cnt_id="CNT-BETA")
    _git(monorepo, "init")
    _git(monorepo, "add", ".")
    _git(monorepo, "commit", "-m", "chore: init monorepo")

    monkeypatch.chdir(monorepo)
    assert normalize_cli_repo_paths([], sub_a) == []
    assert normalize_cli_repo_paths(
        ["  ", f"{sub_a.as_posix()}/src/ledger/*.{{ts,tsx}}", "./services/alpha/src/ledger/charge.ts"],
        sub_a,
    ) == ["src/ledger/*.{ts,tsx}", "src/ledger/charge.ts"]

    # CWD literal + glob fallback from nested subdirectory (`src/pages` -> `[id]/page.tsx`, `[id]/*.tsx`, `[id]/page.{ts,tsx}`)
    monkeypatch.chdir(sub_a / "src" / "pages")
    assert normalize_cli_repo_paths(["[id]/page.tsx"], sub_a) == ["src/pages/[id]/page.tsx"]
    assert normalize_cli_repo_paths(["[id]/page.tsx"], sub_a, allow_cwd_glob_fallback=True) == [
        "src/pages/[id]/page.tsx"
    ]
    assert normalize_cli_repo_paths(["[id]/*.tsx", "[id]/page.{ts,tsx}"], sub_a, allow_cwd_glob_fallback=True) == [
        "src/pages/[id]/*.tsx",
        "src/pages/[id]/page.{ts,tsx}",
    ]
    assert normalize_cli_repo_paths(["../ledger/*.{ts,tsx}"], sub_a, allow_cwd_glob_fallback=True) == [
        "src/ledger/*.{ts,tsx}"
    ]

    # Multi-subproject hint guard & spec target resolution from monorepo root
    monkeypatch.chdir(monorepo)
    assert ensure_single_subproject_hints(["services/alpha/src/ledger/charge.ts"]) == [eidos_a.resolve()]
    with pytest.raises(typer.Exit) as span_exc:
        ensure_single_subproject_hints(
            ["services/alpha/src/ledger/charge.ts", "services/beta/src/ledger/charge.ts"],
            json_output=True,
        )
    assert span_exc.value.exit_code == 1

    resolved_dir, norm_target = resolve_cli_spec_target_and_dir(
        "services/alpha/eidos/architecture/components/ledger.md",
        None,
    )
    assert resolved_dir == eidos_a.resolve()
    assert norm_target == "architecture/components/ledger.md"

    # Clean monorepo -> route_git_diff_subproject returns (None, [eidos_a, eidos_b])
    routed_clean, ws_dirs = route_git_diff_subproject(None, uncommitted=True)
    assert routed_clean is None and len(ws_dirs) == 2

    # Dirty single sub-project -> routes to eidos_a
    (sub_a / "src" / "ledger" / "charge.ts").write_text(
        "export function postCharge(cents: number): number {\n  return cents + 1;\n}\n",
        encoding="utf-8",
    )
    routed_single, _ = route_git_diff_subproject(None, uncommitted=True)
    assert routed_single == eidos_a.resolve()

    # Dirty two sub-projects -> fails closed via fail_cli
    (sub_b / "src" / "ledger" / "charge.ts").write_text(
        "export function postCharge(cents: number): number {\n  return cents + 2;\n}\n",
        encoding="utf-8",
    )
    with pytest.raises(typer.Exit) as dirty_span_exc:
        route_git_diff_subproject(None, uncommitted=True, json_output=True)
    assert dirty_span_exc.value.exit_code == 1


def test_drift_git_resolution_error_and_hybrid_monorepo_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """Verify drift GitResolutionError fail_cli/warn-only handling ([id] bracket safety) and hybrid monorepo routing."""
    runner = cli_runner

    # 1. Single-project `eidos drift --base bad-[id]-ref` (fail_cli + --warn-only Rich & JSON)
    single_repo = tmp_path / "single_acme"
    eidos_single = _scaffold_acme_project(single_repo)
    _git(single_repo, "init")
    _git(single_repo, "add", ".")
    _git(single_repo, "commit", "-m", "chore: initial commit")

    res_fail_rich = runner.invoke(app, ["drift", "--base", "missing-[id]-branch", "--path", str(eidos_single)])
    assert res_fail_rich.exit_code == 1
    assert "missing-[id]-branch" in res_fail_rich.output

    res_fail_json = runner.invoke(
        app, ["drift", "--base", "missing-[id]-branch", "--path", str(eidos_single), "--json"]
    )
    assert res_fail_json.exit_code == 1
    assert orjson.loads(res_fail_json.stdout)["is_clean"] is False

    res_warn_rich = runner.invoke(
        app, ["drift", "--base", "missing-[id]-branch", "--warn-only", "--path", str(eidos_single)]
    )
    assert res_warn_rich.exit_code == 0
    assert "missing-[id]-branch" in res_warn_rich.output

    res_warn_json = runner.invoke(
        app, ["drift", "--base", "missing-[id]-branch", "--warn-only", "--path", str(eidos_single), "--json"]
    )
    assert res_warn_json.exit_code == 0
    assert orjson.loads(res_warn_json.stdout)["is_clean"] is False

    # 2. Hybrid monorepo (root eidos/ + nested sub-projects): clean working tree falls back to root,
    #    and --base missing-[id]-branch with --warn-only exits 0 cleanly
    hybrid = tmp_path / "hybrid_acme"
    _scaffold_acme_project(hybrid, sys_id="SYS-HYBRID-ROOT", cnt_id="CNT-ROOT")
    _scaffold_acme_project(hybrid / "packages" / "sub1", sys_id="SYS-SUB1", cnt_id="CNT-SUB1")
    _scaffold_acme_project(hybrid / "packages" / "sub2", sys_id="SYS-SUB2", cnt_id="CNT-SUB2")
    _git(hybrid, "init")
    _git(hybrid, "add", ".")
    _git(hybrid, "commit", "-m", "chore: init hybrid")
    monkeypatch.chdir(hybrid)

    res_hybrid_clean = runner.invoke(app, ["drift", "--uncommitted", "--json"])
    assert res_hybrid_clean.exit_code == 0
    assert orjson.loads(res_hybrid_clean.stdout)["is_clean"] is True

    res_hybrid_warn_rich = runner.invoke(app, ["drift", "--base", "missing-[id]-ref", "--warn-only"])
    assert res_hybrid_warn_rich.exit_code == 0
    assert "missing-[id]-ref" in res_hybrid_warn_rich.output

    res_hybrid_warn_json = runner.invoke(app, ["drift", "--base", "missing-[id]-ref", "--warn-only", "--json"])
    assert res_hybrid_warn_json.exit_code == 0
    assert orjson.loads(res_hybrid_warn_json.stdout)["is_clean"] is False

    # 3. Rootless multi-subproject clean affected-tests & per-project GitResolutionError aggregation (Rich & JSON)
    rootless = tmp_path / "rootless_acme"
    _scaffold_acme_project(rootless / "apps" / "one", sys_id="SYS-ONE", cnt_id="CNT-ONE")
    _scaffold_acme_project(rootless / "apps" / "two", sys_id="SYS-TWO", cnt_id="CNT-TWO")
    _git(rootless, "init")
    _git(rootless, "add", ".")
    _git(rootless, "commit", "-m", "chore: init rootless")
    monkeypatch.chdir(rootless)

    res_rootless_aff_rich = runner.invoke(app, ["index", "affected-tests"])
    assert res_rootless_aff_rich.exit_code == 0, res_rootless_aff_rich.output
    assert "No changed files found; 0 affected tests." in res_rootless_aff_rich.output

    res_rootless_aff_paths = runner.invoke(app, ["index", "affected-tests", "--format", "paths"])
    assert res_rootless_aff_paths.exit_code == 0, res_rootless_aff_paths.output
    assert res_rootless_aff_paths.stdout.strip() == ""

    orig_eval = drift_cmds._evaluate_project_drift

    def _boom_on_two(ed: Path, **kw: Any) -> Any:
        if "two" in ed.as_posix():
            raise GitResolutionError("bad ref [two]")
        return orig_eval(ed, **kw)

    monkeypatch.setattr(drift_cmds, "_evaluate_project_drift", _boom_on_two)
    res_mp_err_rich = runner.invoke(app, ["drift", "--uncommitted"])
    assert res_mp_err_rich.exit_code == 1
    assert "bad ref [two]" in res_mp_err_rich.output

    res_mp_err_json = runner.invoke(app, ["drift", "--uncommitted", "--json"])
    assert res_mp_err_json.exit_code == 1
    mp_payload = orjson.loads(res_mp_err_json.stdout)
    assert mp_payload["is_clean"] is False
    assert any(p.get("error") == "bad ref [two]" for p in mp_payload["monorepo_projects"])


def test_cli_rich_markup_escaping_across_portal_init_delta_verify_and_plugin_validate(
    tmp_path: Path,
    cli_runner: Any,
) -> None:
    """Verify Rich markup escaping and fail_cli on [id], [mermaid], and [/bad] inputs across portal, init, delta verify, and plugin validate."""
    runner = cli_runner

    # 1. `eidos portal build` & `eidos portal serve`: missing spec directory containing [id] and [/bad]
    missing_portal_specs = tmp_path / "routes" / "[id]" / "[/bad]" / "eidos"
    res_portal_build = runner.invoke(app, ["portal", "build", "--path", str(missing_portal_specs)])
    assert res_portal_build.exit_code == 1
    assert res_portal_build.exception is None or isinstance(res_portal_build.exception, SystemExit)
    assert "[id]" in res_portal_build.output
    assert "[/bad]" in res_portal_build.output

    res_portal_serve = runner.invoke(app, ["portal", "serve", "--path", str(missing_portal_specs)])
    assert res_portal_serve.exit_code == 1
    assert "[id]" in res_portal_serve.output
    assert "[/bad]" in res_portal_serve.output

    # 2. `eidos init`: ValueError (--ci invalid with [/bad]) and already-populated [id] directory without --force
    init_bracket_dir = tmp_path / "apps" / "[id]"
    res_init_bad_ci = runner.invoke(app, ["init", str(init_bracket_dir), "--ci", "ci-[mermaid]-[/bad]"])
    assert res_init_bad_ci.exit_code == 1
    assert "✗ Initialization Failed:" in res_init_bad_ci.output
    assert "[mermaid]" in res_init_bad_ci.output
    assert "[/bad]" in res_init_bad_ci.output

    res_init_ok = runner.invoke(app, ["init", str(init_bracket_dir), "--title", "Acme [id] Service"])
    assert res_init_ok.exit_code == 0, res_init_ok.output
    assert "[id]" in res_init_ok.output

    # Also test a path specifically padded to cross Rich's default 80-col width boundary on `[id]`
    pad_len = max(1, 79 - len("Initializing empty Eidos skeleton in: ") - len(str(tmp_path.resolve())) - 2)
    col80_bracket_dir = tmp_path / ("p" * pad_len) / "[id]"
    res_init_col80 = runner.invoke(app, ["init", str(col80_bracket_dir), "--title", "Col80 [id]"])
    assert res_init_col80.exit_code == 0, res_init_col80.output
    assert "[id]" in res_init_col80.output

    col80_portal_out = col80_bracket_dir / "dist" / "[id]"
    res_portal_col80 = runner.invoke(
        app, ["portal", "build", "--path", str(col80_bracket_dir / "eidos"), "--out", str(col80_portal_out)]
    )
    assert res_portal_col80.exit_code == 0, res_portal_col80.output
    assert "[id]" in res_portal_col80.output

    res_init_dup = runner.invoke(app, ["init", str(init_bracket_dir)])
    assert res_init_dup.exit_code == 1
    assert "✗ Initialization Failed:" in res_init_dup.output
    assert "[id]" in res_init_dup.output

    # `eidos validate` & `eidos config init` inside a directory path containing `[id]` and `[/bad]`
    bracket_proj_dir = tmp_path / "routes" / "[id]" / "[/bad]" / "service"
    bracket_eidos_dir = _scaffold_acme_project(bracket_proj_dir)
    res_val_bracket_ok = runner.invoke(app, ["validate", str(bracket_eidos_dir)])
    assert res_val_bracket_ok.exit_code == 0, res_val_bracket_ok.output
    assert "[id]" in res_val_bracket_ok.output
    assert "[/bad]" in res_val_bracket_ok.output

    res_cfg_init_bracket = runner.invoke(app, ["config", "init", "--path", str(bracket_eidos_dir)])
    assert res_cfg_init_bracket.exit_code == 0, res_cfg_init_bracket.output
    assert "✓ Created repository configuration:" in res_cfg_init_bracket.output
    assert "[id]" in res_cfg_init_bracket.output
    assert "[/bad]" in res_cfg_init_bracket.output

    # 3. `eidos delta verify`: SpecDelta with [mermaid], [id], and [/bad] in details and expect failure_reason
    acme_ws = tmp_path / "delta_markup_ws"
    eidos_dir = _scaffold_acme_project(acme_ws)
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    fail_delta_path = deltas_dir / "dlt-2026-050-markup-safety-c3d4.md"
    fail_delta_path.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-050-MARKUP-SAFETY-C3D4\n"
        "title: Verify [mermaid] and [/bad] Escaping\n"
        "status: approved\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Ensure [id], [mermaid], and [/bad] tokens never break Rich CLI tables.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-LEDGER\n"
        '    details: "Preserve [id] and [mermaid] and [/bad] inside mutation details summary"\n'
        "    expect:\n"
        "      body:\n"
        "        contains:\n"
        '          - "LedgerBadge"\n'
        "  - operation: modify\n"
        "    target: CNT-BILLING\n"
        '    details: "Enforce [mermaid] diagram fence and [/bad] closing tag guard"\n'
        "    expect:\n"
        "      body:\n"
        "        contains:\n"
        '          - "missing-[mermaid]-[id]-[/bad]-token"\n'
        "---\n"
        "# SpecDelta: Verify Markup Escaping\n",
        encoding="utf-8",
    )
    res_verify_fail = runner.invoke(
        app,
        ["delta", "verify", "DLT-2026-050", "--path", str(eidos_dir)],
    )
    assert res_verify_fail.exit_code == 1
    assert "[id]" in res_verify_fail.output
    assert "[mermaid]" in res_verify_fail.output
    assert "[/bad]" in res_verify_fail.output
    assert "✗ Verification Incomplete:" in res_verify_fail.output

    # `eidos delta status DLT-2026-050` (1-arg & 0-arg) and `delta list` with `[mermaid]` and `[/bad]` in title
    res_status_one = runner.invoke(
        app,
        ["delta", "status", "DLT-2026-050", "--path", str(eidos_dir)],
    )
    assert res_status_one.exit_code == 0, res_status_one.output
    assert "DLT-2026-050-MARKUP-SAFETY-C3D4" in res_status_one.output
    assert "[mermaid]" in res_status_one.output
    assert "[/bad]" in res_status_one.output

    res_status_all = runner.invoke(app, ["delta", "status", "--path", str(eidos_dir)])
    assert res_status_all.exit_code == 0, res_status_all.output
    assert "[/bad]" in res_status_all.output

    res_delta_list = runner.invoke(app, ["delta", "list", "--path", str(eidos_dir)])
    assert res_delta_list.exit_code == 0, res_delta_list.output
    assert "[/bad]" in res_delta_list.output

    # Passing SpecDelta with [mermaid] / [id] / [/bad] in details (<= 50 chars so none is truncated)
    pass_delta_path = deltas_dir / "dlt-2026-051-markup-pass-e5f6.md"
    pass_delta_path.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-051-MARKUP-PASS-E5F6\n"
        "title: Passing [mermaid] SpecDelta\n"
        "status: approved\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Check passing verify row.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-LEDGER\n"
        '    details: "Keep [id] [mermaid] [/bad] intact"\n'
        "    expect:\n"
        "      body:\n"
        "        contains:\n"
        '          - "LedgerBadge"\n'
        "---\n"
        "# SpecDelta: Passing Markup SpecDelta\n",
        encoding="utf-8",
    )
    res_verify_pass = runner.invoke(
        app,
        ["delta", "verify", "DLT-2026-051", "--path", str(eidos_dir)],
    )
    assert res_verify_pass.exit_code == 0, res_verify_pass.output
    assert "[id]" in res_verify_pass.output
    assert "[mermaid]" in res_verify_pass.output
    assert "[/bad]" in res_verify_pass.output
    assert "✓ Verification Passed:" in res_verify_pass.output

    # 4. `eidos doctor`: invalid skill metadata containing [id], [mermaid], and [/bad] escapes Rich markup cleanly
    bad_doc_repo = tmp_path / "doctor_markup"
    (bad_doc_repo / "eidos").mkdir(parents=True)
    (bad_doc_repo / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (bad_doc_repo / ".agents" / "skills" / "eidos" / "SKILL.md").write_text(
        '---\nname: eidos\ndescription: Broken\nmetadata:\n  version: "bad-[id]-[mermaid]-[/bad]"\n---\n# Broken\n',
        encoding="utf-8",
    )
    res_doc_bad = runner.invoke(app, ["doctor", "--path", str(bad_doc_repo)])
    assert res_doc_bad.exit_code == 1
    assert "[id]" in res_doc_bad.output
    assert "[mermaid]" in res_doc_bad.output
    assert "[/bad]" in res_doc_bad.output


def test_py312_recursive_glob_and_symlink_loop_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """Verify trailing /** and bare ** globs plus cyclic symlink ELOOP guards across Python 3.11-3.15."""
    import eidos.core.workspace.project as project_mod
    from eidos.cli._shared import _dir_matches_glob_variants, _glob_with_py312_recursive_star
    from eidos.cli.index_commands import _expand_affected_test_file_targets
    from eidos.core.index.context.globs import _expand_single_context_file_pattern
    from eidos.core.index.context.memories import _check_target_paths
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.index.graph.storage import ensure_cache_schema
    from eidos.core.index.sync import _extract_test_include_targets, sync_index
    from eidos.core.spec.design_validation import validate_design_systems
    from eidos.core.spec.models import ValidationReport
    from eidos.core.spec.parser import parse_spec_file
    from eidos.core.spec.surface_validator import PublicSurfaceValidator, _safe_glob
    from eidos.core.workspace.config import validate_config_data
    from eidos.core.workspace.project import (
        _safe_is_dir as _proj_safe_is_dir,
    )
    from eidos.core.workspace.project import (
        _safe_is_file as _proj_safe_is_file,
    )
    from eidos.core.workspace.project import (
        _safe_resolve_or_none as _proj_safe_resolve_or_none,
    )
    from eidos.core.workspace.project import (
        check_not_symlink,
        discover_polyglot_test_files,
        is_polyglot_test_file,
        is_test_binding_path_allowed,
    )
    from eidos.portal.generator import _to_repo_rel_posix, get_portal_data
    from eidos.portal.server import EidosPortalHandler, PortalThreadingHTTPServer

    runner = cli_runner
    ws = tmp_path / "glob_ws"
    (ws / "src" / "nested").mkdir(parents=True)
    (ws / ".hidden_skip").mkdir()
    (ws / "node_modules").mkdir()
    f_one = ws / "src" / "nested" / "handler.py"
    f_one.write_text("def handle(): return 1\n", encoding="utf-8")
    f_unreadable = ws / "src" / "unreadable.py"
    f_unreadable.write_text("def blocked(): return 0\n", encoding="utf-8")
    outside_py = tmp_path / "outside.py"
    outside_py.write_text("OUT = 1\n", encoding="utf-8")
    (ws / "src" / "out_escape.py").symlink_to(outside_py)
    (ws / "routes" / "[id]").mkdir(parents=True)
    f_route = ws / "routes" / "[id]" / "page.tsx"
    f_route.write_text("export default function Page() { return null; }\n", encoding="utf-8")
    (ws / "tests").mkdir()
    t_one = ws / "tests" / "test_handler.py"
    t_one.write_text("def test_handle(): assert True\n", encoding="utf-8")

    # Cyclic directory symlink inside non-Git workspace must be rejected identically across Python 3.11-3.15
    cyc_a = ws / "cyc_a"
    cyc_b = ws / "cyc_b"
    cyc_a.symlink_to("cyc_b")
    cyc_b.symlink_to("cyc_a")

    assert f_one in _glob_with_py312_recursive_star(ws, "**")
    assert f_one in _glob_with_py312_recursive_star(ws, "src/**")
    assert _glob_with_py312_recursive_star(ws, "src/nested/*.py") == [f_one]
    with monkeypatch.context() as mp_ver:
        mp_ver.setattr(project_mod.sys, "version_info", (3, 12, 0))
        assert f_one in _glob_with_py312_recursive_star(ws, "**")
        assert f_one in _glob_with_py312_recursive_star(ws, "src/**")
        assert _glob_with_py312_recursive_star(ws, "src/nested/*.py") == [f_one]

    assert f_one in _safe_glob(ws, "**")
    assert f_one in _safe_glob(ws, "src/**")
    assert _safe_glob(ws, "C:*.py") == []
    assert _safe_glob(ws, "\\Users\\Public\\*") == []
    assert is_test_binding_path_allowed("C:tests/test_handler.py", ws) == (False, None)
    assert is_test_binding_path_allowed("\\tests\\test_handler.py", ws) == (False, None)
    assert is_test_binding_path_allowed("tests/bad\x00.py", ws) == (False, None)
    assert _proj_safe_resolve_or_none(Path("bad\x00path")) is None
    assert _proj_safe_is_file(Path("bad\x00path")) is False
    assert _proj_safe_is_dir(Path("bad\x00path")) is False
    assert f_route in _safe_glob(ws, "routes/[id]/**")
    assert _dir_matches_glob_variants(ws, ["routes/[id]/**"], want_files=True)
    expanded_routes = _expand_affected_test_file_targets(["routes/[id]/**"], ws.resolve(), ())
    assert "routes/[id]/page.tsx" in expanded_routes

    missing_mem_paths, mem_specs = _check_target_paths(ws, ["src/**", "**"])
    assert missing_mem_paths == []
    assert ":(glob)src/**" in mem_specs

    with contextlib.closing(sqlite3.connect(":memory:")) as conn:
        ensure_cache_schema(conn)
        assert "src/nested/handler.py" in _expand_single_context_file_pattern(
            ws.resolve(), conn, "**", existing_only=True
        )
        assert "src/nested/handler.py" in _expand_single_context_file_pattern(
            ws.resolve(), conn, "src/**", existing_only=True
        )

        # CDR-02: PermissionError on a single entry must not abort sibling file discovery
        orig_is_file = Path.is_file
        orig_is_dir = Path.is_dir

        def _deny_unreadable_file(self: Path) -> bool:
            if self.name == "unreadable.py":
                raise PermissionError("EACCES simulated")
            return orig_is_file(self)

        def _deny_unreadable_dir(self: Path) -> bool:
            if self.name == "unreadable.py":
                raise PermissionError("EACCES simulated")
            return orig_is_dir(self)

        with monkeypatch.context() as mp_perm:
            mp_perm.setattr(Path, "is_file", _deny_unreadable_file)
            mp_perm.setattr(Path, "is_dir", _deny_unreadable_dir)
            assert _proj_safe_is_file(f_unreadable) is False
            assert _proj_safe_is_dir(f_unreadable) is False
            assert _dir_matches_glob_variants(ws, ["src/**"], want_files=True) is True
            assert _dir_matches_glob_variants(ws, ["src/**"], want_files=False) is True
            assert "src/nested/handler.py" in _expand_affected_test_file_targets(["src/**"], ws.resolve(), ())
            assert "src/nested/handler.py" in _expand_single_context_file_pattern(
                ws.resolve(), conn, "src/**", existing_only=True
            )
            assert "tests/test_handler.py" in discover_polyglot_test_files(ws)

    found_tests = discover_polyglot_test_files(ws)
    assert "tests/test_handler.py" in found_tests
    assert _proj_safe_resolve_or_none(cyc_a) is None
    assert is_test_binding_path_allowed("cyc_a/test_loop.py", ws) == (False, None)

    # Verify sibling callers across project, surface_validator, design_validation, sync, portal generator & server
    assert is_polyglot_test_file(Path("cyc_a/test_loop.py"), repo_root=ws) is False
    assert is_polyglot_test_file((ws / "cyc_a" / "test_loop.py").absolute()) is False
    assert is_polyglot_test_file(t_one.resolve()) is True
    check_not_symlink(f_one, root=ws, stop_at=ws)

    assert PublicSurfaceValidator._extract_cached_public_surface_symbols(ws / "cyc_a" / "loop.py") == (
        set(),
        set(),
        set(),
        {},
        {},
    )
    assert PublicSurfaceValidator._extract_cached_public_surface_symbols(f_one)[0] == {"handle"}

    assert _to_repo_rel_posix(ws / "cyc_a" / "loop.py", ws.resolve()) == "cyc_a/loop.py"
    assert _to_repo_rel_posix(f_one.resolve(), ws.resolve()) == "src/nested/handler.py"

    # Build a minimal governed repo inside ws to exercise sync, design_validation, portal generator, and portal server
    runner.invoke(app, ["init", str(ws), "--title", "Sibling Loop Test", "--force"])
    ds_dir = ws / "eidos" / "design" / "systems"
    ds_dir.mkdir(parents=True, exist_ok=True)
    ds_path = ds_dir / "ds-loop.md"
    ds_path.write_text(
        "---\ntype: design/system\nid: DS-LOOP\ntitle: Loop DS\nstatus: active\nextends: cyc_a/base.md\n"
        "tokens:\n  manifest: cyc_a\n---\n# Loop DS\n",
        encoding="utf-8",
    )
    ds_drive_path = ds_dir / "ds-drive.md"
    ds_drive_path.write_text(
        "---\ntype: design/system\nid: DS-DRIVE\ntitle: Drive DS\nstatus: active\n"
        "tokens:\n  manifest: C:tokens.json\n---\n# Drive DS\n",
        encoding="utf-8",
    )

    rep = ValidationReport(documents=[parse_spec_file(ds_path), parse_spec_file(ds_drive_path)])
    validate_design_systems(rep, ws / "eidos")
    assert any("cyc_a" in b for b in rep.broken_references)
    assert any("C:tokens.json" in b for b in rep.broken_references)

    dirs_out, files_out = _extract_test_include_targets(
        ws.resolve(), ("cyc_a/**", "cyc_a/mod.py", "**/handler.py", "src/nested"), set(), ()
    )
    assert any(p.endswith("src/nested") for p in dirs_out)
    assert any(p.endswith("handler.py") for p in files_out)

    ds_default_path = ds_dir / "ds-default.md"
    ds_default_path.write_text(
        "---\ntype: design/system\nid: DS-DEFAULT\ntitle: Default DS\nstatus: active\n---\n# Default DS\n",
        encoding="utf-8",
    )
    cap_dir = ws / "eidos" / "domains" / "core" / "capabilities"
    cap_dir.mkdir(parents=True, exist_ok=True)
    inv_loop_id = inv_id("LOOP-001")
    inv_ok_id = inv_id("OK-001")
    (cap_dir / "cap-loop.md").write_text(
        "---\ntype: domain/capability\nid: CAP-LOOP\ntitle: Loop Cap\ndomain: DOM-CORE\nstatus: active\n"
        f"invariants:\n  - id: {inv_loop_id}\n    statement: Must not crash on loop.\n"
        "    test_binding: cyc_a/test_loop.py::test_x\n"
        f"  - id: {inv_ok_id}\n    statement: Valid binding.\n"
        "    test_binding: tests/test_handler.py::test_handle\n---\n# Loop Cap\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=ws, eidos_dir=ws / "eidos")
    try:
        sync_index(idx, force=True)
    finally:
        idx.close()

    pdata = get_portal_data(ws / "eidos")
    assert isinstance(pdata, dict)

    static_dir_path = tmp_path / "static_portal"
    static_dir_path.mkdir()
    (static_dir_path / "ok.js").write_text("console.log(1);\n", encoding="utf-8")
    denied_js = static_dir_path / "denied.js"
    denied_js.write_text("secret();\n", encoding="utf-8")
    (static_dir_path / "cyc_a").symlink_to("cyc_b")
    (static_dir_path / "cyc_b").symlink_to("cyc_a")

    class _TestPortalHandler(EidosPortalHandler):
        eidos_dir = ws / "eidos"
        static_dir = static_dir_path

    httpd = PortalThreadingHTTPServer(("127.0.0.1", 0), _TestPortalHandler)
    httpd.portal_bound_host = "127.0.0.1"
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    try:
        port = httpd.server_address[1]
        hc = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        hc.request("GET", "/ok.js")
        assert hc.getresponse().status == 200
        hc.close()
        orig_read_bytes = Path.read_bytes

        def _deny_read(self: Path) -> bytes:
            if self.name == "denied.js":
                raise PermissionError("EACCES on static file")
            return orig_read_bytes(self)

        with monkeypatch.context() as mp_rb:
            mp_rb.setattr(Path, "read_bytes", _deny_read)
            hc = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            hc.request("GET", "/denied.js")
            assert hc.getresponse().status == 403
            hc.close()
        hc = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        hc.request("GET", "/cyc_a/app.js")
        assert hc.getresponse().status == 400
        hc.close()
        hc = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        hc.request(
            "POST",
            "/api/validate",
            body=b'{"dir": "cyc_a"}',
            headers={"Content-Type": "application/json", "Content-Length": "16"},
        )
        assert hc.getresponse().status == 400
        hc.close()
        nul_body = b'{"dir": "eidos\\u0000evil"}'
        hc = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        hc.request(
            "POST",
            "/api/validate",
            body=nul_body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(nul_body))},
        )
        assert hc.getresponse().status == 400
        hc.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    orig_resolve = Path.resolve

    def _raise_eloop_on_handler(self: Path, strict: bool = False) -> Path:
        if self.name in ("handler.py", "dist"):
            raise RuntimeError(f"Symlink loop from {self}")
        return orig_resolve(self, strict=strict)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", _raise_eloop_on_handler)
        assert _proj_safe_resolve_or_none(f_one) is None
        cfg_errs = validate_config_data({"version": 1, "portal": {"build": {"out_dir": "dist"}}}, repo_root=ws)
        assert any("portal.build.out_dir" in e for e in cfg_errs)


# ---------------------------------------------------------------------------
# CLI UX, Fail-Closed Error Handling & Flag Parity (D11, D14, D15, D18, D19)
# (INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT)
# ---------------------------------------------------------------------------


def test_d14_single_project_git_resolution_error_honors_config_and_env_warn_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """D14: GitResolutionError honors committed drift.warn_only and EIDOS_DRIFT_WARN_ONLY, while --no-warn-only exits 1."""
    runner = cli_runner
    repo = tmp_path / "d14_single"
    eidos_dir = _scaffold_clean_project(repo)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("EIDOS_DRIFT_WARN_ONLY", raising=False)

    # 1. Default (warn_only=false): GitResolutionError exits 1
    res_default = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_default.exit_code == 1
    assert _parse_json(res_default)["is_clean"] is False

    # 2. Uncommitted working-tree eidos.yaml MUST NOT leak into commit-range --base run
    (eidos_dir / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    res_uncommitted_cfg = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_uncommitted_cfg.exit_code == 1
    (eidos_dir / CONFIG_FILENAME).unlink()

    # 3. EIDOS_DRIFT_WARN_ONLY=1 exits 0 on GitResolutionError (both missing --base and missing/unsafe --head)
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        res_env_json = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_env_json.exit_code == 0, res_env_json.output
        payload = _parse_json(res_env_json)
        assert payload["is_clean"] is False
        assert "error" in payload

        res_env_rich = runner.invoke(app, ["drift", "--base", "no-such-ref"])
        assert res_env_rich.exit_code == 0, res_env_rich.output
        assert "Git Resolution Error" in res_env_rich.output

        # Missing --head and unsafe --head still honor EIDOS_DRIFT_WARN_ONLY=1
        res_bad_head = runner.invoke(app, ["drift", "--base", "main", "--head", "no-such-head", "--json"])
        assert res_bad_head.exit_code == 0, res_bad_head.output
        res_unsafe_head = runner.invoke(app, ["drift", "--base", "main", "--head", "-unsafe-ref", "--json"])
        assert res_unsafe_head.exit_code == 0, res_unsafe_head.output

        # Explicit --no-warn-only overrides EIDOS_DRIFT_WARN_ONLY=1 and exits 1
        res_cli_override = runner.invoke(app, ["drift", "--base", "no-such-ref", "--no-warn-only", "--json"])
        assert res_cli_override.exit_code == 1
        assert _parse_json(res_cli_override)["is_clean"] is False

    # 4. Committed eidos/eidos.yaml with drift.warn_only: true exits 0 on GitResolutionError
    (eidos_dir / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(repo, "add", "eidos/eidos.yaml")
    _git(repo, "commit", "-m", "enable drift.warn_only")

    res_cfg_json = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_cfg_json.exit_code == 0, res_cfg_json.output
    cfg_payload = _parse_json(res_cfg_json)
    assert cfg_payload["is_clean"] is False
    assert "error" in cfg_payload

    res_cfg_rich = runner.invoke(app, ["drift", "--base", "no-such-ref"])
    assert res_cfg_rich.exit_code == 0, res_cfg_rich.output
    assert "Git Resolution Error" in res_cfg_rich.output

    # Explicit --no-warn-only overrides eidos.yaml drift.warn_only: true -> exits 1
    res_no_warn = runner.invoke(app, ["drift", "--base", "no-such-ref", "--no-warn-only", "--json"])
    assert res_no_warn.exit_code == 1

    # EIDOS_DRIFT_WARN_ONLY=0 overrides eidos.yaml drift.warn_only: true -> exits 1
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "0")
        res_env_false = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_env_false.exit_code == 1


def test_d14_git_resolution_error_fails_closed_on_config_errors_and_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """D14: Config validation errors, invalid env vars, non-UTF-8 config, or symlinks always fail closed (exit 1)."""
    runner = cli_runner
    repo = tmp_path / "d14_invalid_cfg"
    eidos_dir = _scaffold_clean_project(repo)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("EIDOS_DRIFT_WARN_ONLY", raising=False)

    # 1. Committed invalid eidos.yaml fails closed even with EIDOS_DRIFT_WARN_ONLY=1
    (eidos_dir / CONFIG_FILENAME).write_text(
        "version: 1\nunknown_bad_key: true\ndrift:\n  warn_only: true\n",
        encoding="utf-8",
    )
    _git(repo, "add", "eidos/eidos.yaml")
    _git(repo, "commit", "-m", "commit invalid config")

    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        res_invalid_yaml = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_invalid_yaml.exit_code == 1

        # Explicit CLI --warn-only still overrides
        res_explicit_warn = runner.invoke(app, ["drift", "--base", "no-such-ref", "--warn-only", "--json"])
        assert res_explicit_warn.exit_code == 0

    # 2. Valid committed eidos.yaml + invalid EIDOS_DRIFT_WARN_ONLY env value fails closed
    (eidos_dir / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(repo, "add", "eidos/eidos.yaml")
    _git(repo, "commit", "-m", "commit valid warn_only config")

    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "not-a-bool")
        res_bad_env = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_bad_env.exit_code == 1

    # 3. Committed non-UTF-8 eidos.yaml fails closed even with EIDOS_DRIFT_WARN_ONLY=1
    (eidos_dir / CONFIG_FILENAME).write_bytes(b"version: 1\n# \xff\xfe\n")
    _git(repo, "add", "eidos/eidos.yaml")
    _git(repo, "commit", "-m", "commit non-utf8 config")
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        assert runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"]).exit_code == 1

    # 4. Committed symlinked eidos.yaml and symlinked portal.build.out_dir fail closed
    if os.name != "nt":
        outside = tmp_path / "outside_dir"
        outside.mkdir()
        (eidos_dir / CONFIG_FILENAME).unlink()
        (eidos_dir / CONFIG_FILENAME).symlink_to("version: 1\ndrift:\n  warn_only: true\n")
        _git(repo, "add", "eidos/eidos.yaml")
        _git(repo, "commit", "-m", "commit symlink config")
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
            assert runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"]).exit_code == 1

        # Symlinked portal.build.out_dir
        (eidos_dir / CONFIG_FILENAME).unlink()
        (repo / "out_link").symlink_to(outside)
        (eidos_dir / CONFIG_FILENAME).write_text(
            "version: 1\ndrift:\n  warn_only: true\nportal:\n  build:\n    out_dir: out_link/site\n",
            encoding="utf-8",
        )
        _git(repo, "add", "out_link", "eidos/eidos.yaml")
        _git(repo, "commit", "-m", "commit symlink out_dir")
        assert runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"]).exit_code == 1

        # Working-tree symlinked eidos/ fails closed in _resolve_project_cfg_warn_only
        sym_repo = tmp_path / "sym_eidos_repo"
        _init_git_repo(sym_repo)
        (outside / "eidos").mkdir()
        (outside / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
        (sym_repo / "eidos").symlink_to(outside / "eidos")
        assert drift_cmds._resolve_project_cfg_warn_only(sym_repo / "eidos", head="HEAD", uncommitted=True) is False

    # 5. Defensive unit checks for _load_head_commit_warn_only / _resolve_project_cfg_warn_only fail-closed branches
    assert drift_cmds._load_head_commit_warn_only(repo, repo, "eidos\x00bad", "HEAD") is False
    with monkeypatch.context() as mp:
        mp.setattr(drift_cmds, "resolve_cli_workspace", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
        assert drift_cmds._resolve_project_cfg_warn_only(eidos_dir, head="HEAD", uncommitted=True) is False

    with monkeypatch.context() as mp:
        calls = {"n": 0}

        def _fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
            calls["n"] += 1
            if cmd[1:3] == ["-c", "core.quotePath=false"] and "ls-tree" in cmd:
                if calls["n"] == 1:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=b"040000 tree abc\teidos/eidos.yaml\x00", stderr=b""
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout=b"100644 blob abc\teidos/eidos.yaml\x00", stderr=b"")
            return subprocess.CompletedProcess(cmd, 128, stdout=b"", stderr=b"show failed")

        mp.setattr(subprocess, "run", _fake_run)
        mp.setattr("eidos.vcs.snapshot._head_tree_has_symlink", lambda *a, **kw: False)
        assert drift_cmds._load_head_commit_warn_only(repo, repo, "eidos", "HEAD") is False
        assert drift_cmds._load_head_commit_warn_only(repo, repo, "eidos", "HEAD") is False


def test_d14_monorepo_route_and_multi_project_git_resolution_error_warn_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """D14: Monorepo route_git_diff_workspaces and multi-project loop GitResolutionError honor config/env warn_only."""
    runner = cli_runner
    mono = tmp_path / "d14_mono"
    _init_git_repo(mono)
    ed_a = _scaffold_clean_project(mono / "packages" / "a", sys_id="SYS-A", title="Pkg A", with_git=False)
    ed_b = _scaffold_clean_project(mono / "packages" / "b", sys_id="SYS-B", title="Pkg B", with_git=False)
    (ed_a / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "init mono with partial warn_only")
    monkeypatch.chdir(mono)
    monkeypatch.delenv("EIDOS_DRIFT_WARN_ONLY", raising=False)

    # Site 1 (route_git_diff_workspaces): only pkg A has warn_only=true -> pkg B requires exit 1
    res_partial = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_partial.exit_code == 1

    # Site 1: EIDOS_DRIFT_WARN_ONLY=1 covers both valid sub-projects -> exits 0
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        res_mono_env = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_mono_env.exit_code == 0, res_mono_env.output
        assert _parse_json(res_mono_env)["is_clean"] is False

    # Site 1: both pkg A and pkg B commit drift.warn_only: true -> exits 0 (and --no-warn-only exits 1)
    (ed_b / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(mono, "add", "packages/b/eidos/eidos.yaml")
    _git(mono, "commit", "-m", "enable warn_only on pkg b")

    res_both_cfg = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_both_cfg.exit_code == 0, res_both_cfg.output
    assert _parse_json(res_both_cfg)["is_clean"] is False

    res_both_no_warn = runner.invoke(app, ["drift", "--base", "no-such-ref", "--no-warn-only", "--json"])
    assert res_both_no_warn.exit_code == 1

    # Site 2 (multi-project loop _evaluate_project_drift raises GitResolutionError on pkg b in --uncommitted mode)
    orig_eval = drift_cmds._evaluate_project_drift

    def _boom_on_b(ed: Path, **kw: Any) -> Any:
        if ed.as_posix().endswith("packages/b/eidos"):
            raise GitResolutionError("simulated pkg-b git failure")
        return orig_eval(ed, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(drift_cmds, "_evaluate_project_drift", _boom_on_b)

        # pkg b working-tree config has warn_only: true -> exits 0
        res_mp_ok = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_mp_ok.exit_code == 0, res_mp_ok.output
        mp_data = _parse_json(res_mp_ok)
        assert mp_data["is_clean"] is False
        assert any(p.get("error") == "simulated pkg-b git failure" for p in mp_data["monorepo_projects"])

        # Explicit --no-warn-only -> exits 1
        res_mp_no_warn = runner.invoke(app, ["drift", "--uncommitted", "--no-warn-only", "--json"])
        assert res_mp_no_warn.exit_code == 1

        # Invalid working-tree config in pkg b -> fails closed with exit 1
        (ed_b / CONFIG_FILENAME).write_text("version: 1\nbad_uncommitted_key: 1\n", encoding="utf-8")
        res_mp_bad_cfg = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_mp_bad_cfg.exit_code == 1


def test_d15_config_init_uninitialized_dirs_fail_cleanly_without_orphaned_yaml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """D15: config init -p <uninit_subproject> and -p . fail cleanly with eidos-dir missing error and write nothing."""
    runner = cli_runner

    # 1. Git monorepo with initialized root eidos/ and uninitialized packages/svc/
    mono = tmp_path / "d15_mono"
    _scaffold_clean_project(mono, sys_id="SYS-MONO", title="Mono")
    svc_dir = mono / "packages" / "svc"
    svc_dir.mkdir(parents=True)
    (svc_dir / "pyproject.toml").write_text('[project]\nname = "svc"\n', encoding="utf-8")
    monkeypatch.chdir(mono)

    res_sub = runner.invoke(app, ["config", "init", "-p", "packages/svc", "--json"])
    assert res_sub.exit_code == 1
    sub_err = _parse_json(res_sub)["error"]
    assert "does not exist" in sub_err
    assert "Run 'eidos init' first." in sub_err
    assert "eidos" in sub_err
    assert not (svc_dir / CONFIG_FILENAME).exists()
    assert not (mono / "eidos" / CONFIG_FILENAME).exists()

    # Global -p behaves identically
    res_global_sub = runner.invoke(app, ["-p", "packages/svc", "config", "init", "--json"])
    assert res_global_sub.exit_code == 1
    assert "Run 'eidos init' first." in _parse_json(res_global_sub)["error"]
    assert not (svc_dir / CONFIG_FILENAME).exists()

    # 2. Empty non-git directory with `-p .`
    empty_nongit = tmp_path / "d15_empty_nongit"
    empty_nongit.mkdir()
    monkeypatch.chdir(empty_nongit)

    res_dot_json = runner.invoke(app, ["config", "init", "-p", ".", "--json"])
    assert res_dot_json.exit_code == 1
    dot_err = _parse_json(res_dot_json)["error"]
    assert "does not exist" in dot_err
    assert "Run 'eidos init' first." in dot_err
    assert not (empty_nongit / CONFIG_FILENAME).exists()

    res_dot_rich = runner.invoke(app, ["config", "init", "-p", "."])
    assert res_dot_rich.exit_code == 1
    assert "Run 'eidos init' first." in res_dot_rich.output
    assert not (empty_nongit / CONFIG_FILENAME).exists()

    # 3. Uninitialized directory with unrelated specs/ and .spec/ folders (no Eidos markers)
    unrelated_dir = tmp_path / "d15_unrelated"
    (unrelated_dir / "specs").mkdir(parents=True)
    (unrelated_dir / "specs" / "openapi.yaml").write_text("openapi: 3.1.0\n", encoding="utf-8")
    (unrelated_dir / ".spec").mkdir(parents=True)
    (unrelated_dir / ".spec" / "notes.md").write_text("# plain notes\n", encoding="utf-8")
    res_unrel = runner.invoke(app, ["config", "init", "-p", str(unrelated_dir), "--json"])
    assert res_unrel.exit_code == 1
    assert not (unrelated_dir / CONFIG_FILENAME).exists()
    assert not (unrelated_dir / "specs" / CONFIG_FILENAME).exists()
    assert not (unrelated_dir / ".spec" / CONFIG_FILENAME).exists()

    # 4. Positive controls: initialized subproject, custom spec dir, .spec/, specs/, empty eidos/ dir
    ok, msg, _ = init_repository(svc_dir, title="Svc")
    assert ok, msg
    res_svc_ok = runner.invoke(app, ["config", "init", "-p", str(svc_dir), "--json"])
    assert res_svc_ok.exit_code == 0, res_svc_ok.output
    assert (svc_dir / "eidos" / CONFIG_FILENAME).is_file()
    assert not (svc_dir / CONFIG_FILENAME).exists()

    custom_specs = tmp_path / "d15_custom_specs"
    custom_specs.mkdir()
    (custom_specs / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-CUSTOM\ntitle: Custom\nstatus: active\n---\n# Custom\n",
        encoding="utf-8",
    )
    res_custom_ok = runner.invoke(app, ["config", "init", "-p", str(custom_specs), "--json"])
    assert res_custom_ok.exit_code == 0, res_custom_ok.output
    assert (custom_specs / CONFIG_FILENAME).is_file()

    # Empty dir named `eidos` (not a git repo) with `-p .` succeeds inside eidos/
    plain_eidos_dir = tmp_path / "d15_plain_holder" / "eidos"
    plain_eidos_dir.mkdir(parents=True)
    monkeypatch.chdir(plain_eidos_dir)
    res_eidos_dot = runner.invoke(app, ["config", "init", "-p", ".", "--json"])
    assert res_eidos_dot.exit_code == 0, res_eidos_dot.output
    assert (plain_eidos_dir / CONFIG_FILENAME).is_file()

    # Uninitialized git repo literally named `eidos` with `-p .` still fails closed
    repo_named_eidos = tmp_path / "d15_repo_holder" / "eidos"
    _init_git_repo(repo_named_eidos)
    monkeypatch.chdir(repo_named_eidos)
    res_named_git = runner.invoke(app, ["config", "init", "-p", ".", "--json"])
    assert res_named_git.exit_code == 1
    assert not (repo_named_eidos / CONFIG_FILENAME).exists()


@_SKIP_POSIX_CHMOD
def test_d18_spec_show_and_delta_fail_closed_on_unreadable_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """D18.1 & D18.2: chmod 000 living spec / SpecDelta fail closed with real read errors."""
    runner = cli_runner
    repo = tmp_path / "d18_unreadable"
    eidos_dir = _scaffold_clean_project(repo, with_git=False)
    monkeypatch.chdir(repo)

    sys_file = eidos_dir / "system.md"
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    dlt_file = deltas_dir / "dlt-2026-001.md"
    dlt_file.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Demo\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Test.\n"
        "mutations:\n  - operation: add\n    target: CMP-NONE\n    details: test\n---\n# Demo\n",
        encoding="utf-8",
    )

    os.chmod(sys_file, 0o000)
    os.chmod(dlt_file, 0o000)
    try:
        res_spec = runner.invoke(app, ["spec", "show", "eidos/system.md"])
        assert res_spec.exit_code == 1, f"Expected exit 1 on unreadable spec, got 0:\n{res_spec.output}"
        assert "Type: unknown" not in res_spec.output
        assert "permission denied" in res_spec.output.lower() or "failed to read" in res_spec.output.lower()

        res_dlt_show = runner.invoke(app, ["delta", "show", "eidos/deltas/dlt-2026-001.md", "--json"])
        assert res_dlt_show.exit_code == 1
        show_err = _parse_json(res_dlt_show)["error"]
        assert "living specification" not in show_err.lower()
        assert "permission denied" in show_err.lower() or "failed to read" in show_err.lower()

        res_dlt_status = runner.invoke(app, ["delta", "status", "eidos/deltas/dlt-2026-001.md", "--json"])
        assert res_dlt_status.exit_code == 1
        status_err = _parse_json(res_dlt_status)["error"]
        assert "living specification" not in status_err.lower()
        assert "permission denied" in status_err.lower() or "failed to read" in status_err.lower()
    finally:
        os.chmod(sys_file, 0o644)
        os.chmod(dlt_file, 0o644)


def test_d18_corrupt_spec_unknown_delta_and_rejected_status_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """D18.1, D18.2 & D18.3: Corrupt specs/deltas fail closed and rejected delta status preserves actual on-disk status."""
    runner = cli_runner
    repo = tmp_path / "d18_corrupt_and_status"
    eidos_dir = _scaffold_clean_project(repo, with_git=False)
    monkeypatch.chdir(repo)

    # 1. Corrupt YAML frontmatter & invalid UTF-8 fail closed in `spec show`
    bad_spec = eidos_dir / "architecture" / "containers" / "broken.md"
    bad_spec.write_text("---\n: [broken yaml\n---\n# Broken\n", encoding="utf-8")
    res_bad_spec = runner.invoke(app, ["spec", "show", str(bad_spec), "-p", str(eidos_dir)])
    assert res_bad_spec.exit_code == 1
    assert "parse error" in res_bad_spec.output.lower()

    non_utf8_spec = eidos_dir / "architecture" / "containers" / "bin.md"
    non_utf8_spec.write_bytes(b"\xff\xfe\x00invalid")
    res_bin_spec = runner.invoke(app, ["spec", "show", str(non_utf8_spec), "-p", str(eidos_dir)])
    assert res_bin_spec.exit_code == 1
    assert "utf-8" in res_bin_spec.output.lower()

    # 2. Corrupt & missing-type deltas fail closed without misclassifying as living specification (unknown)
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    bad_delta = deltas_dir / "dlt-2026-002.md"
    bad_delta.write_text("---\n: [invalid\n---\n# Bad Delta\n", encoding="utf-8")
    res_bad_dlt = runner.invoke(app, ["delta", "show", str(bad_delta), "-p", str(eidos_dir), "--json"])
    assert res_bad_dlt.exit_code == 1
    bad_dlt_err = _parse_json(res_bad_dlt)["error"]
    assert "living specification" not in bad_dlt_err.lower()
    assert "parse error" in bad_dlt_err.lower()

    notype_delta = deltas_dir / "dlt-2026-003.md"
    notype_delta.write_text("---\nid: DLT-2026-003\ntitle: No Type\n---\n# Missing Type\n", encoding="utf-8")
    res_notype_dlt = runner.invoke(app, ["delta", "show", str(notype_delta), "-p", str(eidos_dir), "--json"])
    assert res_notype_dlt.exit_code == 1
    notype_err = _parse_json(res_notype_dlt)["error"]
    assert "living specification" not in notype_err.lower()
    assert "unrecognized specification type" in notype_err.lower()

    # Positive control: genuine living spec still reports living specification redirect
    res_living = runner.invoke(app, ["delta", "show", "SYS-DEMO", "-p", str(eidos_dir), "--json"])
    assert res_living.exit_code == 1
    assert "living specification (product/system)" in _parse_json(res_living)["error"]

    # 3. Rejected `delta status <ID> applied --json` reports actual on-disk status + requested_status
    unverified_delta = deltas_dir / "dlt-2026-001.md"
    unverified_delta.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Unverified\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Test.\n"
        "mutations:\n  - operation: add\n    target: CMP-MISSING\n    details: Not created yet\n---\n# Unverified\n",
        encoding="utf-8",
    )

    res_rej = runner.invoke(app, ["delta", "status", "DLT-2026-001", "applied", "-p", str(eidos_dir), "--json"])
    assert res_rej.exit_code == 1
    rej_payload = _parse_json(res_rej)
    assert rej_payload["success"] is False
    assert rej_payload["previous_status"] == "proposed"
    assert rej_payload["status"] == "proposed"
    assert rej_payload["requested_status"] == "applied"

    # Invalid status value reports status=None and requested_status="bogus"
    res_bogus = runner.invoke(app, ["delta", "status", "DLT-2026-001", "BOGUS", "-p", str(eidos_dir), "--json"])
    assert res_bogus.exit_code == 1
    bogus_payload = _parse_json(res_bogus)
    assert bogus_payload["success"] is False
    assert bogus_payload["previous_status"] is None
    assert bogus_payload["status"] is None
    assert bogus_payload["requested_status"] == "bogus"

    # Valid transition reports new status and omits requested_status
    res_ok = runner.invoke(app, ["delta", "status", "DLT-2026-001", "in_review", "-p", str(eidos_dir), "--json"])
    assert res_ok.exit_code == 0, res_ok.output
    ok_payload = _parse_json(res_ok)
    assert ok_payload["success"] is True
    assert ok_payload["previous_status"] == "proposed"
    assert ok_payload["status"] == "in_review"
    assert "requested_status" not in ok_payload


def test_d19_validate_path_option_parity_and_conflict_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT (D19): validate supports -p/--path, global -p, positional, default, override precedence, and conflict rejection."""
    runner = cli_runner

    # 1. Single-project repo: all 5 valid invocations succeed; positional + --path fails closed
    single = tmp_path / "d19_single"
    _scaffold_clean_project(single, with_git=False)
    monkeypatch.chdir(single)

    for argv in (
        ["validate", "-p", "eidos", "--json"],
        ["validate", "--path", "eidos", "--json"],
        ["-p", "eidos", "validate", "--json"],
        ["validate", "eidos", "--json"],
        ["validate", "--json"],
    ):
        res = runner.invoke(app, argv)
        assert res.exit_code == 0, f"{argv} failed:\n{res.output}"
        data = _parse_json(res)
        assert data["is_clean"] is True
        assert data["total_docs"] >= 3

    # Conflicting positional + --path/-p fails closed in both JSON and Rich modes
    res_conflict_json = runner.invoke(app, ["validate", "eidos", "-p", "eidos", "--json"])
    assert res_conflict_json.exit_code == 1
    conflict_payload = _parse_json(res_conflict_json)
    assert conflict_payload["is_clean"] is False
    assert "cannot combine" in conflict_payload["error"].lower()

    res_conflict_rich = runner.invoke(app, ["validate", "eidos", "--path", "other"])
    assert res_conflict_rich.exit_code == 1
    assert "cannot combine" in res_conflict_rich.output.lower()

    # 2. Hybrid monorepo: root eidos/ (clean), packages/api/eidos (broken), packages/billing/eidos (clean)
    mono = tmp_path / "d19_mono"
    _init_git_repo(mono)
    _scaffold_clean_project(mono, sys_id="SYS-ROOT", title="Root", with_git=False)
    api_ed = _scaffold_clean_project(mono / "packages" / "api", sys_id="SYS-API", title="API", with_git=False)
    _scaffold_clean_project(mono / "packages" / "billing", sys_id="SYS-BILL", title="Billing", with_git=False)

    # Break packages/api/eidos/system.md
    (api_ed / "system.md").write_text(
        "---\ntype: product/system\nid: BAD_ID\ntitle: Broken API\nstatus: active\n---\n# Broken\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(mono)

    # Default `eidos validate --json` aggregates all 3 projects and fails due to broken api
    res_all = runner.invoke(app, ["validate", "--json"])
    assert res_all.exit_code == 1
    all_payload = _parse_json(res_all)
    assert "monorepo_projects" in all_payload
    assert len(all_payload["monorepo_projects"]) == 3

    # `eidos validate -p eidos --json` scopes strictly to root eidos (clean!)
    res_root_p = runner.invoke(app, ["validate", "-p", "eidos", "--json"])
    assert res_root_p.exit_code == 0, res_root_p.output
    root_payload = _parse_json(res_root_p)
    assert root_payload["is_clean"] is True
    assert "monorepo_projects" not in root_payload

    # `eidos validate -p packages/api/eidos --json` scopes strictly to broken api -> exits 1
    res_api_p = runner.invoke(app, ["validate", "-p", "packages/api/eidos", "--json"])
    assert res_api_p.exit_code == 1
    api_payload = _parse_json(res_api_p)
    assert api_payload["is_clean"] is False
    assert "monorepo_projects" not in api_payload

    # `eidos -p packages/api/eidos validate --json` uses global -p -> exits 1
    res_global_api = runner.invoke(app, ["-p", "packages/api/eidos", "validate", "--json"])
    assert res_global_api.exit_code == 1
    assert _parse_json(res_global_api)["is_clean"] is False

    # Subcommand `-p` overrides global `-p` (api broken, billing clean -> exits 0!)
    res_sub_override = runner.invoke(
        app,
        ["-p", "packages/api/eidos", "validate", "-p", "packages/billing/eidos", "--json"],
    )
    assert res_sub_override.exit_code == 0, res_sub_override.output
    sub_ov_payload = _parse_json(res_sub_override)
    assert sub_ov_payload["is_clean"] is True
    assert "monorepo_projects" not in sub_ov_payload

    # Positional overrides global `-p` (api broken, billing clean -> exits 0!)
    res_pos_override = runner.invoke(
        app,
        ["-p", "packages/api/eidos", "validate", "packages/billing/eidos", "--json"],
    )
    assert res_pos_override.exit_code == 0, res_pos_override.output
    assert _parse_json(res_pos_override)["is_clean"] is True

    # 3. Rootless monorepo with a single nested sub-project auto-routes `eidos validate --json` cleanly
    single_nested = tmp_path / "d19_single_nested"
    _init_git_repo(single_nested)
    _scaffold_clean_project(single_nested / "services" / "solo", sys_id="SYS-SOLO", title="Solo", with_git=False)
    monkeypatch.chdir(single_nested)
    res_solo = runner.invoke(app, ["validate", "--json"])
    assert res_solo.exit_code == 0, res_solo.output
    solo_payload = _parse_json(res_solo)
    assert solo_payload["is_clean"] is True
    assert "monorepo_projects" not in solo_payload


def test_d11_spec_create_cli_renders_clean_warning_without_raw_python_stackline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """Wave F D11: CLI spec create captures create_spec UserWarning into clean Rich warning output without Python stacklines."""
    runner = cli_runner
    repo = tmp_path / "d11_cli_warn"
    repo.mkdir()
    monkeypatch.chdir(repo)
    res_init = runner.invoke(app, ["init", "--title", "Demo App", "--no-agents-md"])
    assert res_init.exit_code == 0, res_init.output

    res_create = runner.invoke(app, ["spec", "create", "capability", "CAP-CHECKOUT", "--title", "Checkout"])
    assert res_create.exit_code == 0, res_create.output
    assert "Warning:" in res_create.output
    assert "DOM-DEMO-APP" in res_create.output
    assert "UserWarning:" not in res_create.output
