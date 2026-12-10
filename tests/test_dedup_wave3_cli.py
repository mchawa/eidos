"""Regression tests for Wave 3 CLI deduplication and routing (INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING)."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import Any

import orjson
import pytest
import typer
from typer.testing import CliRunner

from eidos.cli._shared import (
    ensure_single_subproject_hints,
    fail_cli,
    normalize_cli_repo_paths,
    prefix_project_item,
    prefix_project_path,
    resolve_cli_repo_root,
    resolve_cli_spec_target_and_dir,
    resolve_eidos_rel_prefix,
    route_git_diff_subproject,
)
from eidos.cli.config_commands import _resolve_repo_root_for_eidos
from eidos.cli.main import app
from eidos.core.lifecycle.initializer import init_repository

runner = CliRunner()


def _git(cwd: Path, *args: str) -> None:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "GIT_AUTHOR_NAME": "Acme Bot",
            "GIT_AUTHOR_EMAIL": "bot@acme.example",
            "GIT_COMMITTER_NAME": "Acme Bot",
            "GIT_COMMITTER_EMAIL": "bot@acme.example",
        },
    )
    assert res.returncode == 0, f"git {' '.join(args)} failed: {res.stderr}"


def _scaffold_acme_project(project_dir: Path, *, sys_id: str = "SYS-ACME", cnt_id: str = "CNT-BILLING") -> Path:
    """Create a minimal generic Acme repository with TypeScript/TSX sources, invariant binding, and archived delta."""
    project_dir.mkdir(parents=True, exist_ok=True)
    ok, msg, _ = init_repository(project_dir, title="Acme Billing Platform", force=True)
    assert ok, msg
    eidos_dir = project_dir / "eidos"

    (eidos_dir / "system.adoc").write_text(
        f"---\ntype: product/system\nid: {sys_id}\ntitle: Acme Billing Platform\nstatus: active\n"
        "archetypes:\n  - core\n---\n"
        "= System: Acme Billing Platform\n\n== Overview\nGeneric Acme platform.\n",
        encoding="utf-8",
    )
    dom_dir = eidos_dir / "domains" / "billing"
    (dom_dir / "capabilities").mkdir(parents=True, exist_ok=True)
    (dom_dir / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing Domain\nstatus: active\n"
        "classification: core\n---\n"
        "= Domain: Billing\n\n== Boundary\nHandles Acme ledger billing.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "billing.adoc").write_text(
        f"---\ntype: tech/container\nid: {cnt_id}\ntitle: Billing Service\nstatus: active\n"
        "container_type: api_service\nruntime: TypeScript / Node 22\nsource_path: src\ndomain: DOM-BILLING\n---\n"
        "= Container: Billing Service\n\n== Responsibility\nExecutes ledger postings.\n\n"
        "== Public Surface\n* `postCharge`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "ledger.adoc").write_text(
        f"---\ntype: tech/component\nid: CMP-LEDGER\ntitle: LedgerEngine\ncontainer: {cnt_id}\nstatus: active\n"
        "source_path: src/ledger\ndomain: DOM-BILLING\n---\n"
        "= Component: LedgerEngine\n\n== Responsibility\nComputes ledger totals.\n\n"
        "== Public Surface\n* `postCharge`\n* `LedgerBadge`\n",
        encoding="utf-8",
    )
    (dom_dir / "capabilities" / "invoicing.adoc").write_text(
        "---\ntype: product/capability\nid: CAP-INVOICING\ntitle: Ledger Invoicing\ndomain: DOM-BILLING\n"
        "status: active\nversion: '1.0.0'\n"
        "technical:\n"
        f"  containers:\n    - {cnt_id}\n"
        "  components:\n    - CMP-LEDGER\n"
        "  invariants:\n"
        "    - id: INV-LEDGER-ACCURACY\n"
        "      rule: Ledger postings must balance debits and credits.\n"
        "      test_binding: tests/test_ledger.py::test_ledger_balance\n---\n"
        "= Capability: Ledger Invoicing\n\n== Job To Be Done\nPost accurate invoices (`INV-LEDGER-ACCURACY`).\n",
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
    (archive_dir / "dlt-2026-001-bootstrap-ledger-a1b2.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001-BOOTSTRAP-LEDGER-A1B2\n"
        "title: Bootstrap Acme Ledger\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Initial Acme ledger setup.\n"
        "mutations:\n  - operation: add\n    target: CMP-LEDGER\n    details: Add LedgerEngine component.\n---\n"
        "= SpecDelta: Bootstrap Acme Ledger\n\n== Summary\nHistorical applied SpecDelta.\n",
        encoding="utf-8",
    )
    return eidos_dir


def test_inv_cli_unified_error_and_workspace_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING across CLI JSON/Rich errors, brace globs, archived deltas, custom spec roots, and validate parity."""
    # 1. Static AST check: zero raw `orjson.dumps(...)` inside `typer.echo(...)` across `src/eidos/cli/*.py`
    #    outside `_shared.py:echo_json`.
    cli_src_dir = Path(__file__).resolve().parents[1] / "src" / "eidos" / "cli"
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
    (custom_specs / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-ACME-CUSTOM\ntitle: Custom Acme\nstatus: active\n"
        "archetypes:\n  - core\n---\n"
        "= System: Custom Acme\n",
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
    (eidos_b / "architecture" / "components" / "ledger.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-LEDGER\ntitle: ShippingLedger\ncontainer: CNT-MISSING\nstatus: active\n"
        "source_path: src/pages/[id]/missing\n---\n= Component: ShippingLedger\n\n== Public Surface\n* `postCharge`\n",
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
        "services/alpha/eidos/architecture/components/ledger.adoc",
        None,
    )
    assert resolved_dir == eidos_a.resolve()
    assert norm_target == "architecture/components/ledger.adoc"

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
) -> None:
    """Verify drift GitResolutionError fail_cli/warn-only handling ([id] bracket safety) and hybrid monorepo routing."""
    import eidos.cli.drift_commands as drift_cmds
    from eidos.vcs import GitResolutionError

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
) -> None:
    """Verify Rich markup escaping and fail_cli on [id], [mermaid], and [/bad] inputs across portal, init, delta verify, and plugin validate."""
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
    fail_delta_path = deltas_dir / "dlt-2026-050-markup-safety-c3d4.adoc"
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
        "= SpecDelta: Verify Markup Escaping\n",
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
    pass_delta_path = deltas_dir / "dlt-2026-051-markup-pass-e5f6.adoc"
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
        "= SpecDelta: Passing Markup SpecDelta\n",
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

    # 4. `eidos plugin validate`: warnings & errors containing [id], [mermaid], and [/bad]
    bad_plugin_dir = tmp_path / "plugins" / "[id]" / "bundle"
    (bad_plugin_dir / "skills" / "[mermaid]").mkdir(parents=True)  # triggers missing SKILL.md warning with [mermaid]
    broken_skill_dir = bad_plugin_dir / "skills" / "acme-skill"
    broken_skill_dir.mkdir(parents=True)
    (broken_skill_dir / "SKILL.md").write_text(
        '---\nname: "bad-[id]-[/bad]"\n---\n# Broken Acme Skill\n',
        encoding="utf-8",
    )
    res_plugin_val = runner.invoke(app, ["plugin", "validate", str(bad_plugin_dir)])
    assert res_plugin_val.exit_code == 1
    assert "Warnings:" in res_plugin_val.output
    assert "[mermaid]" in res_plugin_val.output
    assert "Validation Errors:" in res_plugin_val.output
    assert "[id]" in res_plugin_val.output
    assert "[/bad]" in res_plugin_val.output


def test_py312_recursive_glob_and_symlink_loop_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify trailing /** and bare ** globs plus cyclic symlink ELOOP guards across Python 3.11-3.15."""
    import contextlib
    import sqlite3

    import eidos.core.workspace.project as project_mod
    from eidos.cli._shared import _dir_matches_glob_variants, _glob_with_py312_recursive_star
    from eidos.cli.index_commands import _expand_affected_test_file_targets
    from eidos.core.index.context.globs import _expand_single_context_file_pattern
    from eidos.core.index.context.memories import _check_target_paths
    from eidos.core.index.graph.storage import ensure_cache_schema
    from eidos.core.spec.surface_validator import _safe_glob
    from eidos.core.workspace.project import (
        _safe_is_dir,
        _safe_is_file,
        _safe_resolve_or_none,
        discover_polyglot_test_files,
        is_test_binding_path_allowed,
    )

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
    assert _safe_resolve_or_none(Path("bad\x00path")) is None
    assert _safe_is_file(Path("bad\x00path")) is False
    assert _safe_is_dir(Path("bad\x00path")) is False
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
            assert _safe_is_file(f_unreadable) is False
            assert _safe_is_dir(f_unreadable) is False
            assert _dir_matches_glob_variants(ws, ["src/**"], want_files=True) is True
            assert _dir_matches_glob_variants(ws, ["src/**"], want_files=False) is True
            assert "src/nested/handler.py" in _expand_affected_test_file_targets(["src/**"], ws.resolve(), ())
            assert "src/nested/handler.py" in _expand_single_context_file_pattern(
                ws.resolve(), conn, "src/**", existing_only=True
            )
            assert "tests/test_handler.py" in discover_polyglot_test_files(ws)

    found_tests = discover_polyglot_test_files(ws)
    assert "tests/test_handler.py" in found_tests
    assert _safe_resolve_or_none(cyc_a) is None
    assert is_test_binding_path_allowed("cyc_a/test_loop.py", ws) == (False, None)

    # Verify sibling callers across project, surface_validator, design_validation, sync, portal generator & server
    import http.client
    import threading

    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.index.sync import _extract_test_include_targets, sync_index
    from eidos.core.spec.design_validation import validate_design_systems
    from eidos.core.spec.models import ValidationReport
    from eidos.core.spec.surface_validator import PublicSurfaceValidator
    from eidos.core.workspace.project import check_not_symlink, is_polyglot_test_file
    from eidos.portal.generator import _to_repo_rel_posix, get_portal_data
    from eidos.portal.server import EidosPortalHandler, PortalThreadingHTTPServer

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
    ds_path = ds_dir / "ds-loop.adoc"
    ds_path.write_text(
        "---\ntype: design/system\nid: DS-LOOP\ntitle: Loop DS\nstatus: active\nextends: cyc_a/base.adoc\n"
        "tokens:\n  manifest: cyc_a\n---\n= Loop DS\n",
        encoding="utf-8",
    )
    ds_drive_path = ds_dir / "ds-drive.adoc"
    ds_drive_path.write_text(
        "---\ntype: design/system\nid: DS-DRIVE\ntitle: Drive DS\nstatus: active\n"
        "tokens:\n  manifest: C:tokens.json\n---\n= Drive DS\n",
        encoding="utf-8",
    )
    from eidos.core.spec.parser import parse_spec_file

    rep = ValidationReport(documents=[parse_spec_file(ds_path), parse_spec_file(ds_drive_path)])
    validate_design_systems(rep, ws / "eidos")
    assert any("cyc_a" in b for b in rep.broken_references)
    assert any("C:tokens.json" in b for b in rep.broken_references)

    dirs_out, files_out = _extract_test_include_targets(
        ws.resolve(), ("cyc_a/**", "cyc_a/mod.py", "**/handler.py", "src/nested"), set(), ()
    )
    assert any(p.endswith("src/nested") for p in dirs_out)
    assert any(p.endswith("handler.py") for p in files_out)

    ds_default_path = ds_dir / "ds-default.adoc"
    ds_default_path.write_text(
        "---\ntype: design/system\nid: DS-DEFAULT\ntitle: Default DS\nstatus: active\n---\n= Default DS\n",
        encoding="utf-8",
    )
    cap_dir = ws / "eidos" / "domains" / "core" / "capabilities"
    cap_dir.mkdir(parents=True, exist_ok=True)
    inv_loop_id = "INV" + "-LOOP-001"
    inv_ok_id = "INV" + "-OK-001"
    (cap_dir / "cap-loop.adoc").write_text(
        "---\ntype: domain/capability\nid: CAP-LOOP\ntitle: Loop Cap\ndomain: DOM-CORE\nstatus: active\n"
        f"invariants:\n  - id: {inv_loop_id}\n    statement: Must not crash on loop.\n"
        "    test_binding: cyc_a/test_loop.py::test_x\n"
        f"  - id: {inv_ok_id}\n    statement: Valid binding.\n"
        "    test_binding: tests/test_handler.py::test_handle\n---\n= Loop Cap\n",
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

    from eidos.core.workspace.config import validate_config_data

    orig_resolve = Path.resolve

    def _raise_eloop_on_handler(self: Path, strict: bool = False) -> Path:
        if self.name in ("handler.py", "dist"):
            raise RuntimeError(f"Symlink loop from {self}")
        return orig_resolve(self, strict=strict)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", _raise_eloop_on_handler)
        assert _safe_resolve_or_none(f_one) is None
        cfg_errs = validate_config_data({"version": 1, "portal": {"build": {"out_dir": "dist"}}}, repo_root=ws)
        assert any("portal.build.out_dir" in e for e in cfg_errs)
