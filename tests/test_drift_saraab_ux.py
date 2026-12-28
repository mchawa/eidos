"""Regression tests for Saraab trial drift UX fixes (#3, #4, #5) and unresolved JS/TS import warnings.

Covers:
- Fix #5: Full violation evidence in evaluate_import_boundaries / drift --json + explicit truncation indicators
  in Rich CLI, remediation suggestions, remediation prompt, drift warn mode, and SpecValidator.
- Fix #3: drift.checks.spec_coverage (error | warn | off) in eidos.yaml + eidos drift --boundaries-only.
- Fix #4: Advisory unanalyzed_owned_files surfacing changed non-AST files (e.g. .sql migrations) inside
  active container/component source_paths in JSON and Rich output without failing drift.
- Unresolved JS/TS import warning hook in drift Stage 4 (advisory validation_warnings, Rich + JSON).
"""

from __future__ import annotations

import os
import subprocess
import types
from pathlib import Path
from typing import Any

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.drift_commands import _render_rich_drift_report
from eidos.cli.main import app
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.boundary_validator import evaluate_import_boundaries, format_evidence_preview
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import (
    CONFIG_ENV_VARS,
    CONFIG_FILENAME,
    get_config_schema_info,
    load_repo_config_with_sources,
    validate_config_data,
)
from eidos.vcs.drift import detect_drift
from eidos.vcs.report import generate_remediation_prompt

runner = CliRunner()


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Eidos Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Eidos Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )


def _clear_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for item in CONFIG_ENV_VARS:
        monkeypatch.delenv(item["env_var"], raising=False)


def _build_two_tier_repo(
    repo: Path,
    *,
    ratchet_max: int | None = None,
    with_public_surface: bool = True,
) -> Path:
    """Create a clean governed Git repo with CNT-UI (presentation) denied from importing CNT-DB (persistence)."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Eidos Test")

    init_repository(repo, title="Saraab Trial Repo")
    eidos_dir = repo / "eidos"

    (repo / "src" / "ui").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "db").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "ui" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "db" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "ui" / "page.py").write_text(
        '"""UI page."""\n\n\ndef render_page() -> str:\n    return "ok"\n',
        encoding="utf-8",
    )
    (repo / "src" / "db" / "store.py").write_text(
        '"""DB store."""\n\n\ndef load_row() -> int:\n    return 1\n',
        encoding="utf-8",
    )

    (eidos_dir / "domains" / "core").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n# Core\n",
        encoding="utf-8",
    )

    ratchet_block = ""
    if ratchet_max is not None:
        ratchet_block = (
            "  ratchet_baseline:\n"
            "    - source: CNT-UI\n"
            "      target: CNT-DB\n"
            f"      max_imports: {ratchet_max}\n"
            "      reason: Legacy coupling budget\n"
        )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-DEMO\n"
        "title: Demo Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    presentation:\n"
        "      deny:\n"
        "        - persistence\n"
        f"{ratchet_block}"
        "---\n# Demo Architecture\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "containers" / "ui.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-UI\n"
        "title: UI Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/ui\n"
        "tier: presentation\n"
        "domain: DOM-CORE\n"
        "---\n# UI Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "db.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-DB\n"
        "title: DB Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/db\n"
        "tier: persistence\n"
        "domain: DOM-CORE\n"
        "---\n# DB Container\n",
        encoding="utf-8",
    )

    ps_section = "\n## Public Surface\n* `render_page() -> str`\n" if with_public_surface else ""
    (eidos_dir / "architecture" / "components" / "ui-page.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-UI-PAGE\n"
        "title: UI Page\n"
        "container: CNT-UI\n"
        "status: active\n"
        "source_path: src/ui/page.py\n"
        "---\n# UI Page\n\n## Responsibility\nRenders pages.\n"
        f"{ps_section}",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "db-store.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DB-STORE\n"
        "title: DB Store\n"
        "container: CNT-DB\n"
        "status: active\n"
        "source_path: src/db/store.py\n"
        "---\n# DB Store\n\n## Responsibility\nLoads rows.\n\n## Public Surface\n* `load_row() -> int`\n",
        encoding="utf-8",
    )

    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial clean baseline")
    return eidos_dir


def test_fix5_full_evidence_and_explicit_truncation_indicators(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Fix #5: >10 offending imports emit full evidence + total_evidence in JSON and explicit truncation notices in previews."""
    _clear_config_env(monkeypatch)
    repo = tmp_path / "evidence_repo"
    eidos_dir = _build_two_tier_repo(repo)

    # Create 15 distinct db modules and import all 15 from src/ui/page.py
    import_lines: list[str] = []
    call_terms: list[str] = []
    for i in range(1, 16):
        mod_name = f"m_{i:02d}"
        (repo / "src" / "db" / f"{mod_name}.py").write_text(
            f"def get_{mod_name}() -> int:\n    return {i}\n",
            encoding="utf-8",
        )
        import_lines.append(f"from src.db.{mod_name} import get_{mod_name}")
        call_terms.append(f"get_{mod_name}()")

    (repo / "src" / "ui" / "page.py").write_text(
        "\n".join(import_lines) + "\n\n\ndef render_page() -> str:\n    return str(" + " + ".join(call_terms) + ")\n",
        encoding="utf-8",
    )

    # 1. Direct evaluate_import_boundaries returns all 15 evidence items + total_evidence == 15
    violations, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo)
    assert len(violations) == 1
    viol = violations[0]
    assert viol["observed_imports"] == 15
    assert viol["total_evidence"] == 15
    assert len(viol["evidence"]) == 15
    assert viol["evidence"] == sorted(
        viol["evidence"], key=lambda s: (s.split(":", 1)[0], int(s.split(":", 1)[1].split(" ", 1)[0]), s)
    )

    # 2. Ratchet baseline exceedance (max_imports: 12, observed: 15) also preserves all 15 items + total_evidence
    arch_file = eidos_dir / "architecture" / "system-architecture.md"
    orig_arch = arch_file.read_text(encoding="utf-8")
    arch_file.write_text(
        orig_arch.replace(
            "        - persistence\n",
            "        - persistence\n  ratchet_baseline:\n    - source: CNT-UI\n      target: CNT-DB\n      max_imports: 12\n      reason: Legacy\n",
        ),
        encoding="utf-8",
    )
    ratchet_viols, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo)
    assert len(ratchet_viols) == 1
    assert ratchet_viols[0]["max_imports"] == 12
    assert ratchet_viols[0]["total_evidence"] == 15
    assert len(ratchet_viols[0]["evidence"]) == 15
    arch_file.write_text(orig_arch, encoding="utf-8")

    # 3. `eidos drift --uncommitted --json` returns full 15 evidence items + total_evidence
    res_json = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_json.exit_code == 1, res_json.output
    payload = orjson.loads(res_json.stdout)
    assert len(payload["boundary_violations"]) == 1
    bv_json = payload["boundary_violations"][0]
    assert bv_json["total_evidence"] == 15
    assert len(bv_json["evidence"]) == 15

    # 4. `eidos drift --uncommitted` Rich output includes explicit `... and 10 more (15 total)` (5 shown)
    res_rich = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert res_rich.exit_code == 1, res_rich.output
    assert "... and 10 more (15 total)" in res_rich.stdout
    # Remediation bullet inside Rich output also truncates at 3 with `... and 12 more (15 total)`
    assert "... and 12 more (15 total)" in res_rich.stdout

    # 5. build_drift_remediation and generate_remediation_prompt include explicit truncation indicator
    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert any("... and 12 more (15 total)" in s for s in dr.remediation_suggestions)
    prompt_text = generate_remediation_prompt(dr)
    assert "... and 12 more (15 total)" in prompt_text

    # 6. SpecValidator (error and warn) and detect_drift (import_boundaries: warn) include explicit truncation indicator
    val_err = SpecValidator().validate_directory(eidos_dir)
    flat_val_errs = " ".join(msg for msgs in val_err.schema_errors.values() for msg in msgs)
    assert "... and 12 more (15 total)" in flat_val_errs

    cfg_path = eidos_dir / CONFIG_FILENAME
    cfg_path.write_text("version: 1\ndrift:\n  checks:\n    import_boundaries: warn\n", encoding="utf-8")
    val_warn = SpecValidator().validate_directory(eidos_dir)
    assert any("... and 12 more (15 total)" in w for w in val_warn.warnings)

    dr_warn = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert any("... and 12 more (15 total)" in w for w in dr_warn.validation_warnings)

    # 7. format_evidence_preview edge cases: no suffix when len <= cap, handles empty list
    assert format_evidence_preview([], max_items=3) == ""
    assert format_evidence_preview(["a", "b"], max_items=3) == "a; b"
    assert format_evidence_preview(["a", "b", "c", "d"], max_items=2) == "a; b; ... and 2 more (4 total)"


def test_fix3_spec_coverage_config_schema_and_severities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Fix #3 config: drift.checks.spec_coverage (error | warn | off) schema validation and runtime behavior."""
    _clear_config_env(monkeypatch)

    # 1. Schema validation & introspection
    for sev in ("error", "warn", "off"):
        assert validate_config_data({"version": 1, "drift": {"checks": {"spec_coverage": sev}}}) == []
    bad_errs = validate_config_data({"version": 1, "drift": {"checks": {"spec_coverage": "strict"}}})
    assert bad_errs, "Expected invalid drift.checks.spec_coverage value to be rejected"

    schema_info = get_config_schema_info()
    key_map = {item["key"]: item for item in schema_info["keys"]}
    assert "drift.checks.spec_coverage" in key_map
    assert key_map["drift.checks.spec_coverage"]["default"] == "error"
    assert key_map["drift.checks.spec_coverage"]["enum"] == ["error", "warn", "off"]

    repo = tmp_path / "spec_cov_repo"
    eidos_dir = _build_two_tier_repo(repo)
    cfg_path = eidos_dir / CONFIG_FILENAME

    # Edit exported code without updating specs AND add an unmapped file
    (repo / "src" / "ui" / "page.py").write_text(
        '"""UI page."""\n\n\ndef render_page() -> str:\n    return "ok"\n\n\ndef render_banner() -> str:\n    return "hi"\n',
        encoding="utf-8",
    )
    (repo / "src" / "unowned_mod.py").write_text("def extra_util() -> int:\n    return 7\n", encoding="utf-8")

    # 2. Default (spec_coverage: error) -> fails drift
    dr_err = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr_err.is_clean is False
    assert dr_err.drift_detected is True
    res_err = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_err.exit_code == 1

    # 3. spec_coverage: warn -> passes exit 0 with advisory warnings, escalates under --fail-on-warnings
    cfg_path.write_text("version: 1\ndrift:\n  checks:\n    spec_coverage: warn\n", encoding="utf-8")
    loaded_cfg, _, loaded_sources = load_repo_config_with_sources(eidos_dir=eidos_dir, repo_root=repo, env={})
    assert loaded_cfg.drift.checks.spec_coverage == "warn"
    assert loaded_sources["drift.checks.spec_coverage"] == "file"

    dr_warn = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr_warn.is_clean is True
    assert dr_warn.drift_detected is False
    assert any("Spec coverage warning:" in w for w in dr_warn.validation_warnings)
    assert any("unmapped" in w.lower() for w in dr_warn.validation_warnings)

    res_warn = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_warn.exit_code == 0, res_warn.output
    warn_payload = orjson.loads(res_warn.stdout)
    assert warn_payload["is_clean"] is True
    assert any("Spec coverage warning:" in w for w in warn_payload["validation_warnings"])

    res_warn_fail = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_warn_fail.exit_code == 1

    # 4. spec_coverage: off -> passes exit 0 with zero spec-coverage warnings (even under --fail-on-warnings)
    cfg_path.write_text("version: 1\ndrift:\n  checks:\n    spec_coverage: off\n", encoding="utf-8")
    dr_off = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr_off.is_clean is True
    assert dr_off.drift_detected is False
    assert dr_off.validation_warnings == []
    assert dr_off.unmapped_code_files == []

    res_off_fow = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_off_fow.exit_code == 0, res_off_fow.output

    # 5. Adding a forbidden import STILL fails under both spec_coverage: warn and spec_coverage: off!
    (repo / "src" / "ui" / "page.py").write_text(
        '"""UI page."""\n\nfrom src.db.store import load_row\n\n\ndef render_page() -> str:\n    return str(load_row())\n',
        encoding="utf-8",
    )
    for sev in ("warn", "off"):
        cfg_path.write_text(f"version: 1\ndrift:\n  checks:\n    spec_coverage: {sev}\n", encoding="utf-8")
        dr_viol = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert dr_viol.is_clean is False, f"Expected import boundary violation to fail when spec_coverage={sev}"
        assert dr_viol.drift_detected is True
        assert len(dr_viol.boundary_violations) == 1
        res_cli_viol = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
        assert res_cli_viol.exit_code == 1


def test_fix3_boundaries_only_cli_and_engine_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS (Fix #3 CLI): `eidos drift --boundaries-only` skips spec-coverage/public-surface/contract/invariant drift while enforcing import boundaries."""
    _clear_config_env(monkeypatch)
    repo = tmp_path / "boundaries_only_repo"
    eidos_dir = _build_two_tier_repo(repo, ratchet_max=2)

    # Add a capability with an uncovered invariant AND a contract to verify --boundaries-only skips them
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "capabilities" / "ui.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-UI\n"
        "title: UI Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-UI]\n"
        "  components: [CMP-UI-PAGE]\n"
        "  invariants:\n"
        "    - id: INV-UI-MISSING-TEST\n"  # eidos:fixture
        "      rule: Missing test binding should not block boundaries-only.\n"
        '      test_binding: "tests/nonexistent.py::test_missing"\n'
        "---\n# UI Capability\n",
        encoding="utf-8",
    )
    # Add 1 allowed legacy coupling under ratchet_max=2 so ratchet_shrink_candidates is surfaced
    (repo / "src" / "ui" / "page.py").write_text(
        '"""UI page."""\n\nfrom src.db.store import load_row\n\n\ndef render_page() -> str:\n    return str(load_row())\n',
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "baseline with 1 legacy import and ratchet=2")

    # 1. PR renames exported symbol (breaking ## Public Surface + spec coverage) and adds unmapped file,
    #    while staying within ratchet_max=2 (only 1 import) -> normal drift FAILS, --boundaries-only PASSES!
    (repo / "src" / "ui" / "page.py").write_text(
        '"""UI page."""\n\nfrom src.db.store import load_row\n\n\ndef render_page_v2() -> str:\n    return str(load_row())\n',
        encoding="utf-8",
    )
    (repo / "src" / "new_feature.py").write_text("def feature() -> bool:\n    return True\n", encoding="utf-8")

    res_normal = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_normal.exit_code == 1

    res_bo_json = runner.invoke(
        app, ["drift", "--boundaries-only", "--uncommitted", "--path", str(eidos_dir), "--json"]
    )
    assert res_bo_json.exit_code == 0, res_bo_json.output
    bo_payload = orjson.loads(res_bo_json.stdout)
    assert bo_payload["is_clean"] is True
    assert bo_payload["drift_detected"] is False
    assert bo_payload["boundaries_only"] is True
    assert bo_payload["boundary_violations"] == []
    assert len(bo_payload["ratchet_shrink_candidates"]) == 1
    assert bo_payload["ratchet_shrink_candidates"][0]["suggested_max_imports"] == 1

    res_bo_rich = runner.invoke(app, ["drift", "--boundaries-only", "--uncommitted", "--path", str(eidos_dir)])
    assert res_bo_rich.exit_code == 0, res_bo_rich.output
    assert "Boundaries-Only Mode" in res_bo_rich.stdout
    assert "Architectural import boundaries are clean." in res_bo_rich.stdout
    assert "Ratchet Tightening Opportunities" in res_bo_rich.stdout

    # 2. Exceed ratchet (3 imports > max 2) -> --boundaries-only FAILS with exit 1
    (repo / "src" / "db" / "extra_a.py").write_text("def a() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "src" / "db" / "extra_b.py").write_text("def b() -> int:\n    return 2\n", encoding="utf-8")
    (repo / "src" / "ui" / "page.py").write_text(
        "from src.db.store import load_row\n"
        "from src.db.extra_a import a\n"
        "from src.db.extra_b import b\n\n"
        "def render_page_v2() -> str:\n"
        "    return str(load_row() + a() + b())\n",
        encoding="utf-8",
    )

    res_bo_fail_json = runner.invoke(
        app, ["drift", "--boundaries-only", "--uncommitted", "--path", str(eidos_dir), "--json"]
    )
    assert res_bo_fail_json.exit_code == 1, res_bo_fail_json.output
    fail_payload = orjson.loads(res_bo_fail_json.stdout)
    assert fail_payload["is_clean"] is False
    assert fail_payload["drift_detected"] is True
    assert fail_payload["boundaries_only"] is True
    assert len(fail_payload["boundary_violations"]) == 1
    assert fail_payload["boundary_violations"][0]["observed_imports"] == 3
    assert fail_payload["boundary_violations"][0]["total_evidence"] == 3

    res_bo_fail_rich = runner.invoke(app, ["drift", "--boundaries-only", "--uncommitted", "--path", str(eidos_dir)])
    assert res_bo_fail_rich.exit_code == 1, res_bo_fail_rich.output
    assert "ARCHITECTURAL BOUNDARY DRIFT DETECTED" in res_bo_fail_rich.stdout
    assert "Architectural Import Boundary Violations" in res_bo_fail_rich.stdout

    # 3. `--boundaries-only --warn-only` exits 0 while reporting the full boundary violation
    res_bo_warn = runner.invoke(
        app, ["drift", "--boundaries-only", "--warn-only", "--uncommitted", "--path", str(eidos_dir), "--json"]
    )
    assert res_bo_warn.exit_code == 0, res_bo_warn.output
    warn_payload = orjson.loads(res_bo_warn.stdout)
    assert warn_payload["is_clean"] is False
    assert warn_payload["boundaries_only"] is True
    assert len(warn_payload["boundary_violations"]) == 1

    # 4. Explicit CLI `--boundaries-only` and direct `SpecValidator.validate_directory(..., boundaries_only=True)`
    #    still enforce boundaries as error even if eidos.yaml sets import_boundaries: warn or off
    cfg_path = eidos_dir / CONFIG_FILENAME
    for cfg_sev in ("off", "warn"):
        cfg_path.write_text(f"version: 1\ndrift:\n  checks:\n    import_boundaries: {cfg_sev}\n", encoding="utf-8")
        res_bo_override = runner.invoke(
            app, ["drift", "--boundaries-only", "--uncommitted", "--path", str(eidos_dir), "--json"]
        )
        assert res_bo_override.exit_code == 1, res_bo_override.output
        assert len(orjson.loads(res_bo_override.stdout)["boundary_violations"]) == 1

        val_bo = SpecValidator().validate_directory(eidos_dir, boundaries_only=True)
        assert val_bo.is_clean is False, f"Expected SpecValidator(boundaries_only=True) to block when config={cfg_sev}"
        flat_val_bo = " ".join(msg for msgs in val_bo.schema_errors.values() for msg in msgs)
        assert "Import boundary violation" in flat_val_bo
        assert val_bo.warnings == []
    cfg_path.unlink()

    # 5. Commit-range isolation: --boundaries-only --base main~1 --head HEAD ignores dirty working-tree violation
    res_head_iso = runner.invoke(
        app,
        ["drift", "--boundaries-only", "--base", "HEAD~1", "--head", "HEAD", "--path", str(eidos_dir), "--json"],
    )
    assert res_head_iso.exit_code == 0, res_head_iso.output
    assert orjson.loads(res_head_iso.stdout)["boundary_violations"] == []


def test_fix4_unanalyzed_owned_files_advisory_in_json_and_rich(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Fix #4: changed non-AST files (e.g. .sql migrations) inside active source_paths surface advisories without failing drift."""
    _clear_config_env(monkeypatch)
    repo = tmp_path / "sql_migrations_repo"
    eidos_dir = _build_two_tier_repo(repo)

    # Add an active container owning supabase/migrations and a deprecated container owning legacy/migrations
    (repo / "supabase" / "migrations").mkdir(parents=True, exist_ok=True)
    (repo / "supabase" / "migrations" / "0001_init.sql").write_text(
        "CREATE TABLE stories (id int);\n", encoding="utf-8"
    )
    (repo / "legacy" / "migrations").mkdir(parents=True, exist_ok=True)
    (repo / "legacy" / "migrations" / "0001_old.sql").write_text("CREATE TABLE old_tbl (id int);\n", encoding="utf-8")

    (eidos_dir / "architecture" / "containers" / "migrations.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-MIGRATIONS\n"
        "title: Database Migrations\n"
        "status: active\n"
        "container_type: database\n"
        "runtime: PostgreSQL / Supabase\n"
        "source_path: supabase/migrations\n"
        "tier: persistence\n"
        "domain: DOM-CORE\n"
        "---\n# Database Migrations\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "legacy-migrations.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-LEGACY-MIGRATIONS\n"
        "title: Legacy Migrations\n"
        "status: deprecated\n"
        "container_type: database\n"
        "runtime: PostgreSQL\n"
        "source_path: legacy/migrations\n"
        "tier: persistence\n"
        "domain: DOM-CORE\n"
        "---\n# Legacy Migrations\n",
        encoding="utf-8",
    )
    (eidos_dir / CONFIG_FILENAME).write_text(
        "version: 1\nworkspace:\n  exclude:\n    - 'supabase/migrations/ignored_*.sql'\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "add migrations container")

    # Add uncommitted changes:
    # - Owned active .sql migration -> MUST surface
    # - Owned bracketed .sql migration -> MUST surface safely in Rich (no MarkupError)
    # - Owned .prisma schema -> MUST surface
    # - Excluded by workspace.exclude -> MUST NOT surface
    # - Lockfiles & repo/editor meta files (.gitkeep, .DS_Store, .gitignore, .env.example, bun.lock) -> MUST NOT surface
    # - Static media/font/binary assets (.png, .svg, .ico, .woff2, .pdf) inside owned source_paths -> MUST NOT surface
    # - Deprecated container .sql -> MUST NOT surface
    # - Unowned .sql outside source_path -> MUST NOT surface
    # - eidos/ metadata file -> MUST NOT surface
    (repo / "supabase" / "migrations" / "20261228_add_chapters.sql").write_text(
        "CREATE TABLE chapters (id uuid primary key);\n", encoding="utf-8"
    )
    (repo / "supabase" / "migrations" / "[id]_add_tags.sql").write_text(
        "CREATE TABLE tags (id uuid primary key);\n", encoding="utf-8"
    )
    (repo / "supabase" / "migrations" / "schema.prisma").write_text("model Story { id Int @id }\n", encoding="utf-8")
    (repo / "supabase" / "migrations" / "ignored_seed.sql").write_text(
        "INSERT INTO stories VALUES (1);\n", encoding="utf-8"
    )
    (repo / "supabase" / "migrations" / "package-lock.json").write_text("{}\n", encoding="utf-8")
    (repo / "supabase" / "migrations" / "bun.lock").write_text("{}\n", encoding="utf-8")
    (repo / "supabase" / "migrations" / ".gitkeep").write_text("", encoding="utf-8")
    (repo / "src" / "ui" / ".env.example").write_text("API_URL=http://localhost\n", encoding="utf-8")
    (repo / "src" / "ui" / ".DS_Store").write_bytes(b"\x00\x01")
    (repo / "src" / "ui" / ".editorconfig").write_text("root = true\n", encoding="utf-8")
    (repo / "src" / "ui" / "favicon.ico").write_bytes(b"\x00\x00\x01\x00")
    (repo / "src" / "ui" / "icon.svg").write_text("<svg></svg>\n", encoding="utf-8")
    (repo / "src" / "ui" / "logo.png").write_bytes(b"\x89PNG\r\n")
    (repo / "src" / "ui" / "brand.woff2").write_bytes(b"wOF2")
    (repo / "src" / "ui" / "guide.pdf").write_bytes(b"%PDF-1.7\n")
    (repo / "legacy" / "migrations" / "20261228_legacy.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (repo / "scratch").mkdir(parents=True, exist_ok=True)
    (repo / "scratch" / "adhoc.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (eidos_dir / "notes.txt").write_text("metadata\n", encoding="utf-8")

    # 1. detect_drift remains strictly clean (advisory only)
    dr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr.is_clean is True
    assert dr.drift_detected is False
    paths_found = [item["path"] for item in dr.unanalyzed_owned_files]
    assert paths_found == [
        "supabase/migrations/20261228_add_chapters.sql",
        "supabase/migrations/[id]_add_tags.sql",
        "supabase/migrations/schema.prisma",
    ]
    entry = dr.unanalyzed_owned_files[0]
    assert entry["extension"] == ".sql"
    assert entry["owner_id"] == "CNT-MIGRATIONS"
    assert entry["owner_name"] == "Database Migrations"
    assert "not AST-analyzed" in entry["reason"]

    # 2. CLI JSON & Rich (including --fail-on-warnings!) exit 0 and surface unanalyzed_owned_files
    res_json = runner.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--path", str(eidos_dir), "--json"])
    assert res_json.exit_code == 0, res_json.output
    payload = orjson.loads(res_json.stdout)
    assert payload["is_clean"] is True
    assert [u["path"] for u in payload["unanalyzed_owned_files"]] == paths_found

    res_rich = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert res_rich.exit_code == 0, res_rich.output
    assert "Unanalyzed Changed Files Inside Owned source_paths (3, Advisory)" in res_rich.stdout
    assert "20261228_add_chapters.sql" in res_rich.stdout
    assert "schema.prisma" in res_rich.stdout
    assert "CNT-MIGRATIONS" in res_rich.stdout
    assert "does not AST-analyze" in res_rich.stdout

    # 3. Commit the first migration and verify commit-range mode sees only committed migration (not uncommitted second one)
    _git(repo, "add", "supabase/migrations/20261228_add_chapters.sql")
    _git(repo, "commit", "-q", "-m", "commit chapter migration")
    dr_range = detect_drift(repo_root=repo, base_ref="HEAD~1", head_ref="HEAD", eidos_dir=eidos_dir, uncommitted=False)
    assert dr_range.is_clean is True
    assert [u["path"] for u in dr_range.unanalyzed_owned_files] == ["supabase/migrations/20261228_add_chapters.sql"]


def test_unresolved_js_ts_import_warning_hook_in_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify drift Stage 4 surfaces unresolved JS/TS import warnings in validation_warnings (Rich & JSON) and respects import_boundaries: off."""
    _clear_config_env(monkeypatch)
    repo = tmp_path / "ts_warn_repo"
    eidos_dir = _build_two_tier_repo(repo)

    class _FakeSummary:
        def __init__(self, msg: str | None) -> None:
            self._msg = msg
            self.unresolved_count = 3 if msg else 0

        def format_warning(self) -> str | None:
            return self._msg

    called_args: list[dict[str, Any]] = []

    def _fake_collect(repo_root: Path | None, **kwargs: Any) -> _FakeSummary:
        called_args.append({"repo_root": repo_root, **kwargs})
        return _FakeSummary(
            "3 unresolved JS/TS alias/local import(s) detected (e.g. '@/lib/db'); "
            "import boundary checks may miss unindexed couplings — verify tsconfig.json/jsconfig.json paths."
        )

    import eidos.core.index.sync.polyglot_imports as poly_mod

    monkeypatch.setattr(poly_mod, "collect_unresolved_js_ts_imports", _fake_collect, raising=False)

    # 1. Default drift surfaces the advisory warning in validation_warnings (JSON + Rich) without failing exit code
    res_json = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_json.exit_code == 0, res_json.output
    payload = orjson.loads(res_json.stdout)
    assert payload["is_clean"] is True
    assert any("unresolved JS/TS" in w and "tsconfig.json" in w for w in payload["validation_warnings"])
    assert len(called_args) >= 1
    assert called_args[-1]["conn"] is not None

    res_rich = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert res_rich.exit_code == 0, res_rich.output
    assert "Advisory Validation Warnings" in res_rich.stdout
    assert "unresolved JS/TS" in res_rich.stdout

    # 2. `--boundaries-only` also surfaces the unresolved JS/TS import warning
    res_bo = runner.invoke(app, ["drift", "--boundaries-only", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_bo.exit_code == 0, res_bo.output
    assert any("unresolved JS/TS" in w for w in orjson.loads(res_bo.stdout)["validation_warnings"])

    # 3. `drift.checks.import_boundaries: off` skips the boundary-scoped unresolved import warning
    (eidos_dir / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  checks:\n    import_boundaries: off\n", encoding="utf-8"
    )
    dr_off = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr_off.validation_warnings == []

    # 4. Rich renderer safely handles >15 unanalyzed_owned_files truncation notice and markup-escaped strings
    fake_result = types.SimpleNamespace(
        is_clean=True,
        drift_detected=False,
        workflow_mode="direct",
        boundaries_only=True,
        classification=types.SimpleNamespace(code_files=[], spec_files=[], delta_files=[], test_files=[]),
        structural_code_files=[],
        body_only_code_files=[],
        touched_components=[],
        uncovered_invariants=[],
        orphan_invariants=[],
        remediation_suggestions=[],
        validation_report=types.SimpleNamespace(
            is_clean=True, valid_docs=1, total_docs=1, schema_errors={}, broken_references=[]
        ),
        boundary_violations=[],
        ratchet_shrink_candidates=[],
        validation_warnings=[],
        ready_to_apply_deltas=[],
        untouched_consumers=[],
        cross_layer_review=[],
        affected_memories=[],
        affected_tests=[],
        unanalyzed_owned_files=[
            {
                "path": f"supabase/migrations/[{i:02d}]_step.sql",
                "extension": ".sql",
                "owner_id": "CNT-DB",
                "owner_name": "DB [/cyan]",
                "reason": "not AST-analyzed",
            }
            for i in range(18)
        ],
    )
    _render_rich_drift_report(fake_result, eff_fail_on_warnings=False)


def test_end_to_end_unresolved_ts_alias_warning_and_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end integration with collect_unresolved_js_ts_imports: warns when @/ alias lacks tsconfig.json, then enforces boundary once tsconfig.json is added."""
    _clear_config_env(monkeypatch)
    repo = tmp_path / "saraab_ts_e2e"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Eidos Test")
    init_repository(repo, title="Saraab TS")
    eidos_dir = repo / "eidos"

    (repo / "src" / "components").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "lib" / "supabase").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "lib" / "supabase" / "admin.ts").write_text(
        "export function getAdminClient() { return {}; }\n", encoding="utf-8"
    )
    (repo / "src" / "components" / "StoryView.tsx").write_text(
        "import { getAdminClient } from '@/lib/supabase/admin';\nexport function StoryView() { return getAdminClient(); }\n",
        encoding="utf-8",
    )

    (eidos_dir / "domains" / "stories").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "stories" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-STORIES\ntitle: Stories\nstatus: active\nclassification: core\n---\n# Stories\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-SARAAB\n"
        "title: Saraab Arch\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    presentation:\n"
        "      deny:\n"
        "        - persistence\n"
        "---\n# Saraab Arch\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "ui.md").write_text(
        "---\ntype: tech/container\nid: CNT-UI\ntitle: UI\nstatus: active\ncontainer_type: web_app\n"
        "runtime: Next.js\nsource_path: src/components\ntier: presentation\ndomain: DOM-STORIES\n---\n# UI\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "db.md").write_text(
        "---\ntype: tech/container\nid: CNT-DB\ntitle: DB\nstatus: active\ncontainer_type: library\n"
        "runtime: TypeScript\nsource_path: src/lib/supabase\ntier: persistence\ndomain: DOM-STORIES\n---\n# DB\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init ts repo without tsconfig")

    # 1. Without tsconfig.json: boundary check cannot resolve @/lib/supabase/admin -> surfaces actionable advisory warning!
    res_no_ts = runner.invoke(app, ["drift", "--boundaries-only", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_no_ts.exit_code == 0, res_no_ts.output
    payload_no_ts = orjson.loads(res_no_ts.stdout)
    assert payload_no_ts["boundary_violations"] == []
    assert any(
        "Unresolved local/alias JS/TS imports" in w and "@/lib/supabase/admin" in w and "tsconfig.json" in w
        for w in payload_no_ts["validation_warnings"]
    )

    # 2. Add tsconfig.json with @/* -> ./src/*: unresolved warning clears AND forbidden CNT-UI -> CNT-DB coupling is caught!
    (repo / "tsconfig.json").write_text(
        '{\n  "compilerOptions": {\n    "paths": {\n      "@/*": ["./src/*"]\n    }\n  }\n}\n',
        encoding="utf-8",
    )
    res_with_ts = runner.invoke(
        app, ["drift", "--boundaries-only", "--uncommitted", "--path", str(eidos_dir), "--json"]
    )
    assert res_with_ts.exit_code == 1, res_with_ts.output
    payload_with_ts = orjson.loads(res_with_ts.stdout)
    assert not any("Unresolved local/alias JS/TS imports" in w for w in payload_with_ts["validation_warnings"])
    assert len(payload_with_ts["boundary_violations"]) == 1
    bv = payload_with_ts["boundary_violations"][0]
    assert bv["source"] == "CNT-UI"
    assert bv["target"] == "CNT-DB"
    assert bv["total_evidence"] == 1
    assert any("StoryView.tsx" in ev for ev in bv["evidence"])


def test_monorepo_boundaries_only_and_unanalyzed_owned_files_aggregation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify monorepo multi-project JSON aggregation includes boundaries_only and prefixed unanalyzed_owned_files."""
    _clear_config_env(monkeypatch)
    mono = tmp_path / "mono_saraab"
    mono.mkdir(parents=True)
    _git(mono, "init", "-b", "main")
    _git(mono, "config", "user.email", "test@example.com")
    _git(mono, "config", "user.name", "Eidos Test")

    pkg_a = mono / "packages" / "app_a"
    pkg_b = mono / "packages" / "app_b"
    for pkg, title in ((pkg_a, "App A"), (pkg_b, "App B")):
        init_repository(pkg, title=title)
        ed = pkg / "eidos"
        (pkg / "src").mkdir(parents=True, exist_ok=True)
        (pkg / "src" / "mod.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
        (pkg / "db" / "migrations").mkdir(parents=True, exist_ok=True)
        (pkg / "db" / "migrations" / "0001_init.sql").write_text("SELECT 1;\n", encoding="utf-8")
        (ed / "domains" / "core").mkdir(parents=True, exist_ok=True)
        (ed / "domains" / "core" / "domain.md").write_text(
            "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
            encoding="utf-8",
        )
        (ed / "architecture" / "containers" / "app.md").write_text(
            "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: library\n"
            "runtime: Python\nsource_path: src\ntier: core\ndomain: DOM-CORE\n---\n# App\n",
            encoding="utf-8",
        )
        (ed / "architecture" / "containers" / "db.md").write_text(
            "---\ntype: tech/container\nid: CNT-DB\ntitle: DB Migrations\nstatus: active\ncontainer_type: database\n"
            "runtime: SQL\nsource_path: db/migrations\ntier: persistence\ndomain: DOM-CORE\n---\n# DB\n",
            encoding="utf-8",
        )

    _git(mono, "add", ".")
    _git(mono, "commit", "-q", "-m", "init monorepo")

    # Dirty both subprojects: SQL migration in app_a + unspec'd code change in app_b
    (pkg_a / "db" / "migrations" / "0002_add_idx.sql").write_text("CREATE INDEX idx_a ON t(id);\n", encoding="utf-8")
    (pkg_b / "src" / "mod.py").write_text(
        "def run() -> int:\n    return 1\n\ndef extra() -> int:\n    return 2\n", encoding="utf-8"
    )

    monkeypatch.chdir(mono)
    res_mono = runner.invoke(app, ["drift", "--boundaries-only", "--uncommitted", "--json"])
    assert res_mono.exit_code == 0, res_mono.output
    agg = orjson.loads(res_mono.stdout)
    assert agg["is_clean"] is True
    assert agg["boundaries_only"] is True
    assert [u["path"] for u in agg["unanalyzed_owned_files"]] == ["packages/app_a/db/migrations/0002_add_idx.sql"]
    assert agg["unanalyzed_owned_files"][0]["owner_id"] == "CNT-DB"
