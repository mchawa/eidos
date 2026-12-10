"""Tests for diff-scoped 4-tier affected test selection and drift advisory surfacing (DLT-2026-196)."""

from __future__ import annotations

import ast
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.graph.affected_tests import (
    TIER_AST_TEST_CONSUMER,
    TIER_DIRECT_INVARIANT,
    TIER_DOWNSTREAM_INVARIANT,
    TIER_GIT_COCHANGE_SIBLING_TESTS,
    compute_affected_tests,
    format_affected_tests,
)
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.vcs.drift import detect_drift
from eidos.vcs.report import generate_remediation_prompt

runner = CliRunner()


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Eidos Test")
    _git(repo, "config", "user.email", "test@eidos.local")


def _commit_all(repo: Path, msg: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", msg, "--quiet")


def _build_affected_tests_repo(repo: Path) -> Path:
    """Create a Git repo exercising all 4 affected-test selection tiers."""
    eidos_dir = repo / "eidos"
    for sub in (
        "architecture/containers",
        "architecture/components",
        "domains/core/capabilities",
        "personas",
        "policies",
    ):
        (eidos_dir / sub).mkdir(parents=True, exist_ok=True)
    for src_sub in ("src/core", "src/consumer", "src/sibling", "tests"):
        (repo / src_sub).mkdir(parents=True, exist_ok=True)

    inv_direct = "INV" + "-AFF-DIRECT"
    inv_down = "INV" + "-AFF-DOWNSTREAM"
    inv_sib = "INV" + "-AFF-SIBLING"

    (eidos_dir / "personas" / "eng.adoc").write_text(
        "---\ntype: product/persona\nid: PER-ENG\ntitle: Engineer\nstatus: active\nrole_type: human\n---\n= Engineer\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n= Core Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system.adoc").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-AFF\n"
        "title: Affected Test Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: [PER-ENG]\n"
        "  external_systems: []\n"
        "---\n"
        "= Architecture\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "core.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Container\n"
        "status: active\n"
        "tier: core\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/core\n"
        "---\n"
        "= Core Container\n\n== Public Surface\n* `compute_alpha`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "consumer.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CONSUMER\n"
        "title: Consumer Container\n"
        "status: active\n"
        "tier: service\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/consumer\n"
        "---\n"
        "= Consumer Container\n\n== Public Surface\n* `run_consumer`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "sibling.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SIBLING\n"
        "title: Sibling Container\n"
        "status: active\n"
        "tier: service\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/sibling\n"
        "---\n"
        "= Sibling Container\n\n== Public Surface\n* `run_sibling`\n",
        encoding="utf-8",
    )

    # Components
    (eidos_dir / "architecture" / "components" / "alpha.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-ALPHA\n"
        "title: Alpha Engine\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/core/alpha.py\n"
        "invariants:\n"
        f"  - id: {inv_direct}\n"
        '    rule: "Alpha returns non-negative integers."\n'
        '    test_binding: "tests/test_alpha_inv.py::test_alpha_invariant"\n'
        "---\n"
        "= Alpha Engine\n\n== Public Surface\n* `compute_alpha`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "consumer.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CONSUMER\n"
        "title: Downstream Consumer\n"
        "container: CNT-CONSUMER\n"
        "status: active\n"
        "source_path: src/consumer/worker.py\n"
        "invariants:\n"
        f"  - id: {inv_down}\n"
        '    rule: "Consumer forwards alpha results cleanly."\n'
        '    test_binding: "tests/test_consumer_inv.py::test_consumer_invariant"\n'
        "---\n"
        "= Downstream Consumer\n\n== Public Surface\n* `run_consumer`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "sibling.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-SIBLING\n"
        "title: Cochange Sibling\n"
        "container: CNT-SIBLING\n"
        "status: active\n"
        "source_path: src/sibling/partner.py\n"
        "invariants:\n"
        f"  - id: {inv_sib}\n"
        '    rule: "Sibling stays synchronized with alpha."\n'
        '    test_binding: "tests/test_sibling_inv.py::test_sibling_invariant"\n'
        "---\n"
        "= Cochange Sibling\n\n== Public Surface\n* `run_sibling`\n",
        encoding="utf-8",
    )

    # Source files
    (repo / "src/core/alpha.py").write_text(
        "def compute_alpha(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    # Downstream consumer statically imports alpha.py
    (repo / "src/consumer/worker.py").write_text(
        "from src.core.alpha import compute_alpha\n\n"
        "def run_consumer(x: int) -> int:\n    return compute_alpha(x) * 2\n",
        encoding="utf-8",
    )
    # Co-change sibling has NO static import of alpha.py, only Git co-change history
    (repo / "src/sibling/partner.py").write_text(
        "def run_sibling(x: int) -> int:\n    return x + 10\n",
        encoding="utf-8",
    )

    # Tests:
    # 1. Bound direct invariant test (Tier 1)
    (repo / "tests/test_alpha_inv.py").write_text(
        f"def test_alpha_invariant():\n    # {inv_direct}\n    assert True\n",
        encoding="utf-8",
    )
    # 2. AST test consumer importing src/core/alpha.py (Tier 2)
    (repo / "tests/test_alpha_unit.py").write_text(
        "from src.core.alpha import compute_alpha\n\ndef test_alpha_basic():\n    assert compute_alpha(1) == 2\n",
        encoding="utf-8",
    )
    # 3. Bound downstream invariant test (Tier 3)
    (repo / "tests/test_consumer_inv.py").write_text(
        f"def test_consumer_invariant():\n    # {inv_down}\n    assert True\n",
        encoding="utf-8",
    )
    # 4. Bound sibling invariant test (Tier 4a) + reverse-importing sibling test (Tier 4b)
    (repo / "tests/test_sibling_inv.py").write_text(
        f"def test_sibling_invariant():\n    # {inv_sib}\n    assert True\n",
        encoding="utf-8",
    )
    (repo / "tests/test_sibling_unit.py").write_text(
        "from src.sibling.partner import run_sibling\n\ndef test_sibling_unit():\n    assert run_sibling(1) == 11\n",
        encoding="utf-8",
    )

    _init_git_repo(repo)
    _commit_all(repo, "initial commit")

    # 5 co-change commits touching src/core/alpha.py + src/sibling/partner.py
    for i in range(1, 6):
        (repo / "src/core/alpha.py").write_text(
            f"def compute_alpha(x: int) -> int:\n    return x + {i + 1}\n",
            encoding="utf-8",
        )
        (repo / "src/sibling/partner.py").write_text(
            f"def run_sibling(x: int) -> int:\n    return x + {10 + i}\n",
            encoding="utf-8",
        )
        _commit_all(repo, f"cochange alpha and sibling #{i}")

    # Extra unrelated commits so lift >= 5.0 for file-level co-change (COCHANGE_FILE_MIN_LIFT = 5.0)
    for i in range(1, 35):
        (repo / "NOTES.txt").write_text(f"unrelated note {i}\n", encoding="utf-8")
        _commit_all(repo, f"unrelated note #{i}")

    return eidos_dir


def test_affected_test_selection_tiers_formatting_and_drift_advisory(tmp_path: Path, monkeypatch) -> None:
    """INV-DRIFT-AFFECTED-TESTS: deterministic 4-tier affected test selection, formatting, monorepo aggregation, and non-blocking drift advisory."""
    # 0. Architectural boundary guard: affected_tests.py MUST have zero vcs/cli/portal/plugin imports
    aff_src = (
        Path(__file__).resolve().parent.parent / "src" / "eidos" / "core" / "index" / "graph" / "affected_tests.py"
    )
    tree = ast.parse(aff_src.read_text(encoding="utf-8"))
    forbidden_prefixes = ("eidos.vcs", "eidos.cli", "eidos.portal", "eidos.plugin")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden_prefixes), f"Forbidden import: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden_prefixes), f"Forbidden import: {node.module}"

    # 1. Build 4-tier Git fixture
    repo = tmp_path / "aff_repo"
    repo.mkdir()
    eidos_dir = _build_affected_tests_repo(repo)
    idx = get_architectural_index(eidos_dir=eidos_dir, repo_root=repo, force_new=True)
    idx.sync(force=True)

    # Full 4-tier query for src/core/alpha.py
    affected = idx.get_affected_tests(["src/core/alpha.py"], include_cochange=True)
    by_target = {item["target"]: item for item in affected}

    assert by_target["tests/test_alpha_inv.py::test_alpha_invariant"]["tier"] == TIER_DIRECT_INVARIANT
    assert by_target["tests/test_alpha_unit.py"]["tier"] == TIER_AST_TEST_CONSUMER
    assert by_target["tests/test_consumer_inv.py::test_consumer_invariant"]["tier"] == TIER_DOWNSTREAM_INVARIANT
    assert by_target["tests/test_sibling_inv.py::test_sibling_invariant"]["tier"] == TIER_GIT_COCHANGE_SIBLING_TESTS
    assert by_target["tests/test_sibling_unit.py"]["tier"] == TIER_GIT_COCHANGE_SIBLING_TESTS

    # Verify strict tier ordering (1 <= 2 <= 3 <= 4)
    ranks = [item["tier_rank"] for item in affected]
    assert ranks == sorted(ranks)

    # --no-cochange (include_cochange=False) drops Tier 4 cleanly
    no_cc = idx.get_affected_tests(["src/core/alpha.py"], include_cochange=False)
    assert all(item["tier"] != TIER_GIT_COCHANGE_SIBLING_TESTS for item in no_cc)
    assert any(item["tier"] == TIER_DIRECT_INVARIANT for item in no_cc)
    assert any(item["tier"] == TIER_AST_TEST_CONSUMER for item in no_cc)
    assert any(item["tier"] == TIER_DOWNSTREAM_INVARIANT for item in no_cc)

    # 2. Runner formatting across json, paths, pytest, vitest, go
    polyglot_sample = [
        *affected,
        {"target": "web/ui.test.ts", "file": "web/ui.test.ts", "test_name": None, "tier": TIER_AST_TEST_CONSUMER},
        {
            "target": "pkg/api/handler_test.go",
            "file": "pkg/api/handler_test.go",
            "test_name": None,
            "tier": TIER_AST_TEST_CONSUMER,
        },
        {"target": "root_test.go", "file": "root_test.go", "test_name": None, "tier": TIER_AST_TEST_CONSUMER},
    ]
    fmt_json = json.loads(format_affected_tests(polyglot_sample, "json", changed_files=["src/core/alpha.py"]))
    assert fmt_json["count"] == len(polyglot_sample)
    assert fmt_json["tier_counts"][TIER_DIRECT_INVARIANT] >= 1

    fmt_paths = format_affected_tests(polyglot_sample, "paths")
    assert "tests/test_alpha_inv.py" in fmt_paths.splitlines()
    assert "web/ui.test.ts" in fmt_paths.splitlines()

    fmt_pytest = format_affected_tests(polyglot_sample, "pytest")
    assert fmt_pytest.startswith("pytest ")
    assert "tests/test_alpha_inv.py::test_alpha_invariant" in fmt_pytest
    assert "tests/test_alpha_unit.py" in fmt_pytest
    assert "web/ui.test.ts" not in fmt_pytest
    assert "handler_test.go" not in fmt_pytest

    fmt_vitest = format_affected_tests(polyglot_sample, "vitest")
    assert fmt_vitest == "vitest run web/ui.test.ts"

    fmt_go = format_affected_tests(polyglot_sample, "go")
    assert fmt_go == "go test ./pkg/api ."

    with pytest.raises(ValueError, match="Unsupported format"):
        format_affected_tests(affected, "unknown_runner")

    # 3. Uncommitted body-only edit to src/core/alpha.py -> CLI default --uncommitted, --json precedence, and non-blocking drift
    (repo / "src/core/alpha.py").write_text(
        "def compute_alpha(x: int) -> int:\n    return x + 99\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(repo)

    # Default (no --file / --uncommitted / --base) uses --uncommitted; --json takes precedence over --format paths
    res_cli_json = runner.invoke(app, ["index", "affected-tests", "--format", "paths", "--json"])
    assert res_cli_json.exit_code == 0, res_cli_json.output
    cli_payload = json.loads(res_cli_json.output)
    assert "src/core/alpha.py" in cli_payload["changed_files"]
    assert cli_payload["count"] >= 5

    res_cli_pytest = runner.invoke(app, ["index", "affected-tests", "--format", "pytest", "--no-cochange"])
    assert res_cli_pytest.exit_code == 0, res_cli_pytest.output
    assert "pytest " in res_cli_pytest.output
    assert "test_sibling" not in res_cli_pytest.output

    res_cli_rich = runner.invoke(app, ["index", "affected-tests", "--file", "src/core/alpha.py"])
    assert res_cli_rich.exit_code == 0, res_cli_rich.output
    assert "Diff-Scoped Affected Tests" in res_cli_rich.output

    res_cli_bad_fmt = runner.invoke(app, ["index", "affected-tests", "--format", "bogus", "--json"])
    assert res_cli_bad_fmt.exit_code == 1

    res_cli_bad_base = runner.invoke(app, ["index", "affected-tests", "--base", "refs/heads/nonexistent", "--json"])
    assert res_cli_bad_base.exit_code == 1

    # Strictly non-blocking advisory affected_tests in detect_drift, drift_cmd (Rich + JSON), and remediation prompt
    drift_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert drift_res.is_clean is True
    assert drift_res.drift_detected is False
    assert len(drift_res.affected_tests) >= 5
    prompt_md = generate_remediation_prompt(drift_res)
    assert "Affected Tests to Run (Advisory):" in prompt_md
    assert "tests/test_alpha_inv.py::test_alpha_invariant" in prompt_md

    res_drift_json = runner.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--json"])
    assert res_drift_json.exit_code == 0, res_drift_json.output
    drift_json = json.loads(res_drift_json.output)
    assert drift_json["is_clean"] is True
    assert len(drift_json["affected_tests"]) >= 5

    res_drift_rich = runner.invoke(app, ["drift", "--uncommitted"])
    assert res_drift_rich.exit_code == 0, res_drift_rich.output
    assert "Affected Tests to Run (Advisory):" in res_drift_rich.output

    # Commit-range snapshot (--base HEAD~1 --head HEAD) degrades Tier 4 gracefully without crashing
    _commit_all(repo, "body edit alpha")
    snap_drift = detect_drift(
        repo_root=repo, eidos_dir=eidos_dir, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False
    )
    assert snap_drift.is_clean is True
    assert any(t["tier"] == TIER_DIRECT_INVARIANT for t in snap_drift.affected_tests)

    # 4. Graceful empty fallback when co-change tables are missing in a bare SQLite connection
    bare = sqlite3.connect(":memory:")
    bare.row_factory = sqlite3.Row
    assert compute_affected_tests(bare, repo, eidos_dir, ["src/core/alpha.py"]) == []
    bare.close()


def test_affected_tests_monorepo_routing_and_drift_aggregation(tmp_path: Path, monkeypatch) -> None:
    """Verify monorepo sub-project routing for 'eidos index affected-tests' and 'eidos drift' aggregation."""
    mono = tmp_path / "mono_repo"
    mono.mkdir()
    _init_git_repo(mono)

    for pkg in ("pkg_a", "pkg_b"):
        pkg_root = mono / "packages" / pkg
        eidos_dir = pkg_root / "eidos"
        for sub in ("architecture/containers", "architecture/components", "personas"):
            (eidos_dir / sub).mkdir(parents=True, exist_ok=True)
        (pkg_root / "src").mkdir(parents=True, exist_ok=True)
        (pkg_root / "tests").mkdir(parents=True, exist_ok=True)
        inv_id = "INV" + f"-{pkg.replace('_', '').upper()}-CORE"

        (eidos_dir / "personas" / "dev.adoc").write_text(
            "---\ntype: product/persona\nid: PER-DEV\ntitle: Dev\nstatus: active\nrole_type: human\n---\n= Dev\n",
            encoding="utf-8",
        )
        (eidos_dir / "architecture" / "system.adoc").write_text(
            "---\ntype: tech/architecture\nid: ARCH-PKG\ntitle: Pkg Arch\nstatus: active\nc4_context:\n  actors: [PER-DEV]\n  external_systems: []\n---\n= Arch\n",
            encoding="utf-8",
        )
        (eidos_dir / "architecture" / "containers" / "main.adoc").write_text(
            "---\ntype: tech/container\nid: CNT-MAIN\ntitle: Main\nstatus: active\ntier: core\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n= Main\n\n== Public Surface\n* `run_pkg`\n",
            encoding="utf-8",
        )
        (eidos_dir / "architecture" / "components" / "mod.adoc").write_text(
            "---\n"
            "type: tech/component\n"
            "id: CMP-MOD\n"
            "title: Mod\n"
            "container: CNT-MAIN\n"
            "status: active\n"
            "source_path: src/mod.py\n"
            "invariants:\n"
            f"  - id: {inv_id}\n"
            '    rule: "Mod runs cleanly."\n'
            '    test_binding: "tests/test_mod.py::test_mod_inv"\n'
            "---\n"
            "= Mod\n\n== Public Surface\n* `run_pkg`\n",
            encoding="utf-8",
        )
        (pkg_root / "src/mod.py").write_text("def run_pkg() -> int:\n    return 1\n", encoding="utf-8")
        (pkg_root / "tests/test_mod.py").write_text(
            f"from src.mod import run_pkg\n\ndef test_mod_inv():\n    # {inv_id}\n    assert run_pkg() == 1\n",
            encoding="utf-8",
        )

    _commit_all(mono, "init monorepo")
    monkeypatch.chdir(mono)

    # Clean rootless monorepo returns 0 with empty affected tests
    res_clean = runner.invoke(app, ["index", "affected-tests", "--json"])
    assert res_clean.exit_code == 0, res_clean.output
    assert json.loads(res_clean.output)["count"] == 0

    # --file hint auto-routes to packages/pkg_a/eidos
    res_file = runner.invoke(app, ["index", "affected-tests", "--file", "packages/pkg_a/src/mod.py", "--json"])
    assert res_file.exit_code == 0, res_file.output
    data_a = json.loads(res_file.output)
    assert data_a["changed_files"] == ["src/mod.py"]
    assert any(t["target"] == "tests/test_mod.py::test_mod_inv" for t in data_a["tests"])

    # Multi-subproject --file fails closed with discovered_subprojects
    res_multi_file = runner.invoke(
        app,
        [
            "index",
            "affected-tests",
            "--file",
            "packages/pkg_a/src/mod.py",
            "--file",
            "packages/pkg_b/src/mod.py",
            "--json",
        ],
    )
    assert res_multi_file.exit_code == 1
    assert len(json.loads(res_multi_file.output)["discovered_subprojects"]) == 2
    res_multi_file_text = runner.invoke(
        app,
        ["index", "affected-tests", "--file", "packages/pkg_a/src/mod.py,packages/pkg_b/src/mod.py"],
    )
    assert res_multi_file_text.exit_code == 1

    # Single dirty sub-project auto-routes on default --uncommitted
    (mono / "packages/pkg_a/src/mod.py").write_text("def run_pkg() -> int:\n    return 2\n", encoding="utf-8")
    res_single = runner.invoke(app, ["index", "affected-tests", "--json"])
    assert res_single.exit_code == 0, res_single.output
    assert any(t["target"] == "tests/test_mod.py::test_mod_inv" for t in json.loads(res_single.output)["tests"])

    # Multi-dirty sub-projects fail closed for affected-tests with discovered_subprojects,
    # while eidos drift --uncommitted --json aggregates prefixed affected_tests across monorepo_projects!
    (mono / "packages/pkg_b/src/mod.py").write_text("def run_pkg() -> int:\n    return 3\n", encoding="utf-8")
    res_multi = runner.invoke(app, ["index", "affected-tests", "--json"])
    assert res_multi.exit_code == 1
    multi_err = json.loads(res_multi.output)
    assert len(multi_err["discovered_subprojects"]) == 2
    assert runner.invoke(app, ["index", "affected-tests"]).exit_code == 1

    res_mono_drift = runner.invoke(app, ["drift", "--uncommitted", "--json"])
    assert res_mono_drift.exit_code == 0, res_mono_drift.output
    mono_drift = json.loads(res_mono_drift.output)
    assert mono_drift["is_clean"] is True
    agg_targets = {item["target"] for item in mono_drift["affected_tests"]}
    assert "packages/pkg_a/tests/test_mod.py::test_mod_inv" in agg_targets
    assert "packages/pkg_b/tests/test_mod.py::test_mod_inv" in agg_targets


def test_affected_tests_edge_cases_and_regression_guards(tmp_path: Path, monkeypatch) -> None:
    """Verify sibling isolation, unsynced spec-only drift, deleted test exclusion, Go same-package tests, C# namespaces, symbol_references, and formatters."""
    from eidos.core.index.graph.affected_tests import (
        _normalize_test_binding,
        _parse_json_dict,
    )
    from eidos.core.index.graph.storage import open_cache_connection

    assert _parse_json_dict(None) == {}
    assert _parse_json_dict("{invalid") == {}
    assert _parse_json_dict("[]") == {}
    assert _normalize_test_binding("N/A") is None
    assert _normalize_test_binding("./tests/test_x.py::Cls::test_m") == (
        "tests/test_x.py::Cls::test_m",
        "tests/test_x.py",
        "Cls::test_m",
    )
    assert _normalize_test_binding("./tests/test_x.py") == ("tests/test_x.py", "tests/test_x.py", None)

    # Formatter edge cases: conftest.py & helpers.ts excluded, whole-file dedup, space quoting
    edge_items = [
        {"target": "tests/conftest.py", "file": "tests/conftest.py", "test_name": None, "tier": TIER_AST_TEST_CONSUMER},
        {
            "target": "tests/test_my mod.py::test_a",
            "file": "tests/test_my mod.py",
            "test_name": "test_a",
            "tier": TIER_DIRECT_INVARIANT,
        },
        {
            "target": "tests/test_dup.py::test_1",
            "file": "tests/test_dup.py",
            "test_name": "test_1",
            "tier": TIER_DIRECT_INVARIANT,
        },
        {"target": "tests/test_dup.py", "file": "tests/test_dup.py", "test_name": None, "tier": TIER_AST_TEST_CONSUMER},
        {"target": "web/helpers.ts", "file": "web/helpers.ts", "test_name": None, "tier": TIER_AST_TEST_CONSUMER},
        {
            "target": "web/widget.spec.tsx",
            "file": "web/widget.spec.tsx",
            "test_name": None,
            "tier": TIER_AST_TEST_CONSUMER,
        },
    ]
    py_cmd = format_affected_tests(edge_items, "pytest")
    assert "conftest.py" not in py_cmd
    assert "'tests/test_my mod.py::test_a'" in py_cmd
    assert "tests/test_dup.py" in py_cmd
    assert "tests/test_dup.py::test_1" not in py_cmd
    assert format_affected_tests(edge_items, "vitest") == "vitest run web/widget.spec.tsx"
    assert format_affected_tests([], "pytest") == ""
    assert format_affected_tests([], "go") == ""

    # Synthetic SQLite DB covering:
    # 1. Sibling CMP-BETA and deprecated CMP-OLD in shared CNT-CORE must NOT leak onto CMP-ALPHA (Blocker #1)
    # 2. Deleted test file must NOT be emitted as runnable target (Blocker #3)
    # 3. Deleted .adoc must NOT pollute changed_source_files
    # 4. Go same-package *_test.go (Warning #4), C# namespace test import, unique top-level symbol_references, matching_tests fallback
    db_path = tmp_path / "edge_aff.db"
    conn = open_cache_connection(db_path)
    try:
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            [
                ("CNT-CORE", "tech/container", "Core", "active", "", "eidos/cnt.adoc", json.dumps({"id": "CNT-CORE"})),
                (
                    "CMP-ALPHA",
                    "tech/component",
                    "Alpha",
                    "active",
                    "",
                    "eidos/a.adoc",
                    json.dumps({"id": "CMP-ALPHA", "container": "CNT-CORE", "source_path": "src/a.py"}),
                ),
                (
                    "CMP-BETA",
                    "tech/component",
                    "Beta",
                    "active",
                    "",
                    "eidos/b.adoc",
                    json.dumps({"id": "CMP-BETA", "container": "CNT-CORE", "source_path": "src/b.py"}),
                ),
                (
                    "CMP-OLD",
                    "tech/component",
                    "Old",
                    "deprecated",
                    "",
                    "eidos/old.adoc",
                    json.dumps({"id": "CMP-OLD", "container": "CNT-CORE"}),
                ),
                (
                    "POL-SEC",
                    "product/policy",
                    "Security",
                    "active",
                    "",
                    "eidos/pol.adoc",
                    json.dumps({"id": "POL-SEC"}),
                ),
                # Sibling CMP-BETA invariant with container_id=CNT-CORE (must NOT leak to CMP-ALPHA!)
                (
                    "INV" + "-SIBLING-BETA",
                    "invariant",
                    "Beta inv",
                    "active",
                    "",
                    "eidos/b.adoc",
                    json.dumps(
                        {
                            "id": "INV" + "-SIBLING-BETA",
                            "source_id": "CMP-BETA",
                            "component_id": "CMP-BETA",
                            "container_id": "CNT-CORE",
                            "test_binding": "tests/test_beta.py::test_beta",
                        }
                    ),
                ),
                # Deprecated CMP-OLD invariant with container_id=CNT-CORE (must NOT leak!)
                (
                    "INV" + "-OLD-COMP",
                    "invariant",
                    "Old inv",
                    "active",
                    "",
                    "eidos/old.adoc",
                    json.dumps(
                        {
                            "id": "INV" + "-OLD-COMP",
                            "source_id": "CMP-OLD",
                            "component_id": "CMP-OLD",
                            "container_id": "CNT-CORE",
                            "test_binding": "tests/test_old.py::test_old",
                        }
                    ),
                ),
                # Policy invariant using matching_tests fallback (no test_binding)
                (
                    "INV" + "-POL-FALLBACK",
                    "invariant",
                    "Pol inv",
                    "active",
                    "",
                    "eidos/pol.adoc",
                    json.dumps(
                        {
                            "id": "INV" + "-POL-FALLBACK",
                            "policy_id": "POL-SEC",
                            "matching_tests": ["tests/test_pol.py::TestPol::test_sec"],
                        }
                    ),
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO edges (source_id, target_id, rel_type, provenance, evidence) VALUES (?, ?, ?, ?, ?);",
            [
                ("CMP-ALPHA", "CNT-CORE", "part_of", "declared_spec", ""),
                ("CMP-BETA", "CNT-CORE", "part_of", "declared_spec", ""),
                ("CMP-ALPHA", "POL-SEC", "governed_by", "declared_spec", ""),
            ],
        )
        conn.executemany(
            "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
            [
                ("src/a.py", "CMP-ALPHA", "source_path"),
                ("src/b.py", "CMP-BETA", "source_path"),
            ],
        )
        conn.executemany(
            "INSERT INTO indexed_files (rel_path, doc_type, doc_id, mtime, sha256) VALUES (?, ?, ?, ?, ?);",
            [
                ("src/a.py", "code/source", "CMP-ALPHA", 1.0, "h1"),
                ("pkg/svc/handler.go", "code/source", "CMP-ALPHA", 1.0, "h2"),
                ("pkg/svc/handler_test.go", "code/test", "test", 1.0, "h3"),
                ("src/Service.cs", "code/source", "CMP-ALPHA", 1.0, "h4"),
                ("tests/ServiceTests.cs", "code/test", "test", 1.0, "h5"),
                ("tests/test_unique_ref.py", "code/test", "test", 1.0, "h6"),
                ("eidos/pol.adoc", "product/policy", "POL-SEC", 1.0, "h7"),
            ],
        )
        conn.executemany(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
            [
                (
                    "src/a.py",
                    "unique_alpha_entrypoint",
                    "function",
                    "",
                    1,
                    2,
                    "def unique_alpha_entrypoint()",
                    "CMP-ALPHA",
                    1,
                    0,
                ),
                ("src/a.py", "run", "method", "Alpha", 4, 5, "def run(self)", "CMP-ALPHA", 1, 0),
                ("src/Service.cs", "Acme.Core", "namespace", "", 1, 1, "namespace Acme.Core", "CMP-ALPHA", 1, 0),
                ("tests/ServiceTests.cs", "Acme.Core.Sub", "import", "", 1, 1, "using Acme.Core.Sub;", "test", 1, 1),
            ],
        )
        conn.executemany(
            "INSERT INTO symbol_references (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test) VALUES (?, ?, ?, ?, ?, ?, ?);",
            [
                ("tests/test_unique_ref.py", "test", "test_u", "unique_alpha_entrypoint", "call", 3, 1),
                ("tests/test_unrelated.py", "test", "test_x", "run", "call", 3, 1),  # Short method -> must NOT match!
            ],
        )
        conn.commit()

        # Verify empty changed_files -> []
        assert compute_affected_tests(conn, tmp_path, tmp_path / "eidos", []) == []

        # Query changed files including deleted test, deleted spec, Go source, C# source, and src/a.py
        res = compute_affected_tests(
            conn,
            tmp_path,
            tmp_path / "eidos",
            [
                "src/a.py",
                "pkg/svc/handler.go",
                "src/Service.cs",
                "tests/test_deleted_gone.py",
                "eidos/deleted_spec.adoc",
            ],
            include_cochange=False,
        )
        targets = {r["target"]: r for r in res}
        # Sibling CMP-BETA & deprecated CMP-OLD invariants MUST NOT leak!
        assert "tests/test_beta.py::test_beta" not in targets
        assert "tests/test_old.py::test_old" not in targets
        # Deleted test file MUST NOT be emitted!
        assert "tests/test_deleted_gone.py" not in targets
        # Short unimported method 'run' MUST NOT trigger test_unrelated.py!
        assert "tests/test_unrelated.py" not in targets
        # Policy matching_tests fallback, Go same-package test, C# namespace test, and unique top-level symbol_reference ALL matched!
        assert targets["tests/test_pol.py::TestPol::test_sec"]["tier"] == TIER_DIRECT_INVARIANT
        assert targets["pkg/svc/handler_test.go"]["tier"] == TIER_AST_TEST_CONSUMER
        assert targets["tests/ServiceTests.cs"]["tier"] == TIER_AST_TEST_CONSUMER
        assert targets["tests/test_unique_ref.py"]["tier"] == TIER_AST_TEST_CONSUMER

        # Invalid eidos.yaml must fall back cleanly to DEFAULT_CONFIG instead of crashing
        bad_eidos = tmp_path / "bad_eidos"
        bad_eidos.mkdir()
        (bad_eidos / "eidos.yaml").write_text("version: 1\nunknown_bad_key: true\n", encoding="utf-8")
        res_bad_cfg = compute_affected_tests(conn, tmp_path, bad_eidos, ["src/a.py"], include_cochange=False)
        assert any(r["target"] == "tests/test_unique_ref.py" for r in res_bad_cfg)
    finally:
        conn.close()

    # Unsynced detect_drift on uncommitted spec-only edit still populates affected_tests (Blocker #2)
    repo = tmp_path / "unsynced_repo"
    repo.mkdir()
    eidos_dir = _build_affected_tests_repo(repo)
    # Remove any cached index.db so the index starts completely cold/unsynced
    cache_db = eidos_dir / ".cache" / "index.db"
    if cache_db.exists():
        cache_db.unlink()
    alpha_spec = eidos_dir / "architecture" / "components" / "alpha.adoc"
    alpha_spec.write_text(alpha_spec.read_text(encoding="utf-8") + "\n// updated note\n", encoding="utf-8")
    cold_drift = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert cold_drift.is_clean is True
    assert any(t["target"] == "tests/test_alpha_inv.py::test_alpha_invariant" for t in cold_drift.affected_tests)

    # CLI non-JSON error paths & config context.cochange.enabled: false inheritance
    (eidos_dir / "eidos.yaml").write_text("version: 1\ncontext:\n  cochange:\n    enabled: false\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    res_cfg = runner.invoke(app, ["index", "affected-tests", "--file", "src/core/alpha.py", "--json"])
    assert res_cfg.exit_code == 0, res_cfg.output
    assert json.loads(res_cfg.output)["include_cochange"] is False
    assert runner.invoke(app, ["index", "affected-tests", "--format", "[red]bad"]).exit_code == 1
    assert runner.invoke(app, ["index", "affected-tests", "--base", "refs/heads/nope"]).exit_code == 1
    assert runner.invoke(app, ["index", "affected-tests", "--file", "NOTES.txt"]).exit_code == 0
