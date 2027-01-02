"""Tests for optional repository configuration (eidos/eidos.yaml), schema validation, precedence,
drift/validator/index enforcement, head-snapshot isolation, and context/memory/hook/plugin/portal overrides.

Covers invariants:
- INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE
- INV-DRIFT-CONFIG-ENFORCEMENT-AND-SNAPSHOT-ISOLATION
- INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES
"""

from __future__ import annotations

import glob
import io
import json
import urllib.request
from pathlib import Path
from typing import Any

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli._shared import resolve_param_from_config
from eidos.cli.main import app
from eidos.core.index.context.memories import evaluate_memory_freshness, resolve_memory_freshness_batch
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.semantic import setup_semantic_model
from eidos.core.index.sync import check_index_dirty, sync_index
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.assets import get_config_schema_path
from eidos.core.workspace.config import (
    CONFIG_ENV_VARS,
    CONFIG_FILENAME,
    DEFAULT_CONFIG,
    ConfigValidationError,
    find_config_file,
    get_config_schema_info,
    init_config_file,
    load_repo_config,
    load_repo_config_with_errors,
    load_repo_config_with_sources,
    parse_config_yaml_text,
    validate_config_data,
    validate_config_file,
)
from eidos.core.workspace.project import (
    discover_nested_subproject_roots,
    get_tracked_files,
    is_polyglot_test_file,
    load_project,
)
from eidos.plugin.version import check_cli_update_status
from eidos.vcs.diff import _resolve_base_ref, classify_changed_files
from eidos.vcs.drift import detect_drift
from eidos.vcs.invariants import detect_orphan_invariants, extract_invariants_and_verify
from tests._helpers import init_git_repo
from tests._helpers import run_git as _git

runner = CliRunner()


def _clear_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for item in CONFIG_ENV_VARS:
        monkeypatch.delenv(item["env_var"], raising=False)


def _write_minimal_governed_repo(repo: Path, *, with_git: bool = True) -> Path:
    """Create a minimal clean governed repository with system, domain, capability, container, component, and test."""
    repo.mkdir(parents=True, exist_ok=True)
    if with_git:
        init_git_repo(repo)

    eidos_dir = repo / "eidos"
    init_repository(repo, title="Demo System")

    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.py").write_text(
        '"""App module."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 1\n',
        encoding="utf-8",
    )
    (repo / "src" / "helper.py").write_text(
        '"""Helper module."""\n\n\ndef helper_fn() -> str:\n    return "ok"\n',
        encoding="utf-8",
    )
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "test_app.py").write_text(
        'from src.app import compute_total\n\n\ndef test_app_invariant():\n    """Verifies INV-APP-001."""\n    assert compute_total(1) == 2\n',  # eidos:fixture
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "tier: core\n"
        "domain: DOM-CORE\n"
        "---\n"
        "# Container: App\n\n"
        "## Architectural Boundary\n"
        "Owns application code under `src/`.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "app.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-APP\n"
        "title: App Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/app.py\n"
        "---\n"
        "# Component: App\n\n"
        "## Responsibility\n"
        "Computes totals.\n\n"
        "## Public Surface\n"
        "* `compute_total(x: int) -> int`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "helper.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-HELPER\n"
        "title: Helper Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/helper.py\n"
        "---\n"
        "# Component: Helper\n\n"
        "## Responsibility\n"
        "Provides helper routines.\n\n"
        "## Public Surface\n"
        "* `helper_fn() -> str`\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-CORE\n"
        "title: Core Domain\n"
        "status: active\n"
        "classification: core\n"
        "---\n"
        "# Domain: Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "capabilities" / "app.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-APP\n"
        "title: App Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-APP\n"
        "  components:\n"
        "    - CMP-APP\n"
        "    - CMP-HELPER\n"
        "  invariants:\n"
        "    - id: INV-APP-001\n"  # eidos:fixture
        "      rule: compute_total increments inputs deterministically.\n"
        '      test_binding: "tests/test_app.py::test_app_invariant"\n'
        "---\n"
        "# Capability: App\n\n"
        "## Intent\n"
        "Verifies `INV-APP-001`.\n",  # eidos:fixture
        encoding="utf-8",
    )

    if with_git:
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "initial clean repo")

    return eidos_dir


def test_repo_config_schema_precedence_and_subproject_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE: closed Draft 2020-12 schema outside assets/schemas/v1/,
    security containment & upgrade hints, CLI > EIDOS_* env > eidos/eidos.yaml > defaults precedence,
    monorepo sub-project isolation, zero-config eidos init preservation, and eidos config CLI commands.
    """
    _clear_config_env(monkeypatch)

    # 1. Schema isolation: config schema lives outside assets/schemas/v1/ (preserving 18 canonical schemas)
    schema_path = get_config_schema_path()
    assert schema_path.is_file()
    assert schema_path.name == "eidos-config.v1.schema.yaml"
    assert "v1" not in schema_path.parts
    repo_root_real = Path(__file__).parent.parent
    v1_schemas = glob.glob(str(repo_root_real / "assets/schemas/v1/**/*.schema.yaml"), recursive=True)
    assert len(v1_schemas) == 18

    # 2. Zero-config defaults & strict <eidos_dir>/eidos.yaml placement (ignoring outer repo-root eidos.yaml)
    ws = tmp_path / "ws"
    eidos_dir = ws / "eidos"
    eidos_dir.mkdir(parents=True)
    (ws / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    assert find_config_file(eidos_dir=eidos_dir) is None
    assert find_config_file(repo_root=ws) is None
    cfg_absent, cfg_path_absent, sources_absent = load_repo_config_with_sources(eidos_dir=eidos_dir, env={})
    assert cfg_absent == DEFAULT_CONFIG
    assert cfg_path_absent is None
    assert all(v == "default" for v in sources_absent.values())
    assert DEFAULT_CONFIG.context.budgets.as_dict() == {"anchor": 300, "guardrails": 1000, "deep": 2500}
    assert DEFAULT_CONFIG.context.index.remote_url is None
    assert DEFAULT_CONFIG.context.index.repo_id is None
    assert DEFAULT_CONFIG.context.index.token_env == "EIDOS_INDEX_REMOTE_TOKEN"
    assert DEFAULT_CONFIG.context.index.encoding == "zstd"
    assert DEFAULT_CONFIG.context.index.auto_seed is False
    assert DEFAULT_CONFIG.context.semantic.remote_embed_url is None
    assert DEFAULT_CONFIG.context.semantic.remote_embed_docs is False
    assert DEFAULT_CONFIG.memory.tier_caps.as_dict() == {"anchor": (2, 0), "guardrails": (3, 2), "deep": (5, 3)}

    # 3. Closed schema validation, future version & unknown-key upgrade hints, URL & out_dir containment
    assert validate_config_data(None) == []
    assert any("YAML mapping" in e for e in validate_config_data(["not", "a", "dict"]))

    future_errs = validate_config_data({"version": 2})
    assert any("unsupported eidos.yaml schema version 2" in e and "upgrade eidos" in e.lower() for e in future_errs)

    unknown_errs = validate_config_data({"version": 1, "unknown_section": True})
    assert any("eidos config schema" in e and "upgrade eidos" in e.lower() for e in unknown_errs)

    nested_unknown = validate_config_data({"version": 1, "drift": {"made_up_key": 1}})
    assert any("eidos config schema" in e for e in nested_unknown)

    # Retired plugin: section (both updates_check and targets) fails closed under additionalProperties: false (zero backward compatibility)
    assert validate_config_data({"version": 1, "plugin": {"updates_check": False}}), (
        "Expected retired plugin: section to fail closed"
    )
    stale_targets_errs = validate_config_data({"version": 1, "plugin": {"targets": ["claude"]}})
    assert stale_targets_errs, "Expected retired plugin.targets to fail closed"

    # portal.build.out_dir repo-root containment (rejects '.', abs, '..', empty, and symlink escape)
    outside_dir = tmp_path / "outside_escape"
    outside_dir.mkdir()
    escape_link = ws / "escape_link"
    escape_link.symlink_to(outside_dir)
    for bad_out in ("", ".", "./", "/tmp/abs-site", "../outside", "sub/../../outside", "escape_link/out"):
        errs = validate_config_data({"version": 1, "portal": {"build": {"out_dir": bad_out}}}, repo_root=ws)
        assert errs, f"Expected portal.build.out_dir={bad_out!r} to be rejected"
    assert validate_config_data({"version": 1, "portal": {"build": {"out_dir": "dist/portal"}}}, repo_root=ws) == []

    # context.semantic.model_mirror_url strictly http:// or https:// without credentials or whitespace
    for bad_url in (
        "",
        "file:///etc/passwd",
        "ftp://mirror.internal/harrier",
        "https://user:secret@mirror.internal/harrier",
        "https://mirror.internal/has space",
        "https://",
    ):
        errs = validate_config_data(
            {"version": 1, "context": {"semantic": {"model_mirror_url": bad_url}}}, repo_root=ws
        )
        assert errs, f"Expected model_mirror_url={bad_url!r} to be rejected"
    assert (
        validate_config_data(
            {"version": 1, "context": {"semantic": {"model_mirror_url": "https://mirror.internal/harrier"}}},
            repo_root=ws,
        )
        == []
    )
    assert (
        validate_config_data(
            {"version": 1, "context": {"semantic": {"model_mirror_url": "http://localhost:8080/harrier"}}},
            repo_root=ws,
        )
        == []
    )

    # validate_config_file error paths: missing, broken symlink, invalid UTF-8, invalid YAML
    assert validate_config_file(eidos_dir / "missing.yaml")
    broken_link = eidos_dir / "broken.yaml"
    broken_link.symlink_to(tmp_path / "does-not-exist.yaml")
    assert any("broken symbolic link" in e for e in validate_config_file(broken_link))
    bad_utf8 = eidos_dir / "bad_utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    assert any("Could not read" in e for e in validate_config_file(bad_utf8))
    bad_yaml = eidos_dir / "bad_syntax.yaml"
    bad_yaml.write_text("version: [unclosed\n", encoding="utf-8")
    assert any("Invalid YAML syntax" in e for e in validate_config_file(bad_yaml))
    broken_link.unlink()
    bad_utf8.unlink()
    bad_yaml.unlink()

    # Broken symlink at canonical eidos/eidos.yaml surfaces cleanly in load_repo_config_with_errors
    canonical_cfg = eidos_dir / CONFIG_FILENAME
    canonical_cfg.symlink_to(tmp_path / "nonexistent_target.yaml")
    assert find_config_file(eidos_dir=eidos_dir) == canonical_cfg
    _, broken_errs = load_repo_config_with_errors(eidos_dir=eidos_dir, env={})
    assert any("broken symbolic link" in e for e in broken_errs)
    canonical_cfg.unlink()

    # Invalid UTF-8 & invalid YAML syntax in canonical eidos/eidos.yaml
    canonical_cfg.write_bytes(b"\xff\xfe")
    _, utf8_errs = load_repo_config_with_errors(eidos_dir=eidos_dir, env={})
    assert any("Could not read" in e for e in utf8_errs)
    canonical_cfg.write_text("drift: [bad\n", encoding="utf-8")
    _, yaml_errs = load_repo_config_with_errors(eidos_dir=eidos_dir, env={})
    assert any("Invalid YAML syntax" in e for e in yaml_errs)

    # parse_config_yaml_text invalid syntax & valid parsing
    _, txt_errs, _ = parse_config_yaml_text("version: [broken", env={})
    assert any("Invalid YAML syntax" in e for e in txt_errs)
    _, txt_schema_errs, _ = parse_config_yaml_text("version: 99\n", env={})
    assert txt_schema_errs
    parsed_cfg, ok_errs, ok_sources = parse_config_yaml_text(
        "version: 1\ndrift:\n  strict: true\n  base_ref: develop\n",
        env={"EIDOS_DRIFT_BASE_REF": "release/1.0"},
    )
    assert ok_errs == []
    assert parsed_cfg.drift.strict is True
    assert ok_sources["drift.strict"] == "file"
    assert parsed_cfg.drift.base_ref == "release/1.0"
    assert ok_sources["drift.base_ref"] == "env"

    # 4. Full valid 7-section config + EIDOS_* env precedence + fail-closed invalid env values
    full_yaml = (
        "version: 1\n"
        "workspace:\n"
        "  exclude: ['generated/**']\n"
        "  tests:\n"
        "    include: ['qa/specs/**']\n"
        "    exclude: ['tests/fixtures/**']\n"
        "  subprojects_exclude: ['examples/**']\n"
        "drift:\n"
        "  base_ref: develop\n"
        "  strict: true\n"
        "  warn_only: false\n"
        "  fail_on_warnings: true\n"
        "  ignore_paths: ['scripts/dev/**']\n"
        "  checks:\n"
        "    mermaid: warn\n"
        "    import_boundaries: warn\n"
        "    public_surface: off\n"
        "    contract_parity: warn\n"
        "    deprecated_references: error\n"
        "context:\n"
        "  default_tier: anchor\n"
        "  budgets:\n"
        "    anchor: 250\n"
        "    guardrails: 900\n"
        "    deep: 2000\n"
        "  repo_map_max_tokens: 1200\n"
        "  semantic:\n"
        "    enabled: false\n"
        "    variant: fp16\n"
        "    model_mirror_url: https://mirror.corp.example/harrier\n"
        "memory:\n"
        "  commit_drift_threshold: 3\n"
        "  tier_caps:\n"
        "    anchor: [1, 0]\n"
        "    guardrails: [2, 1]\n"
        "    deep: [4, 2]\n"
        "  default_expiry_days: 45\n"
        "lifecycle:\n"
        "  archive:\n"
        "    keep_recent: 7\n"
        "    include_explorations: false\n"
        "doctor:\n"
        "  updates_check: false\n"
        "portal:\n"
        "  serve:\n"
        "    host: 0.0.0.0\n"
        "    port: 4000\n"
        "    open_browser: true\n"
        "  build:\n"
        "    out_dir: dist/portal\n"
        "    single_file: true\n"
    )
    canonical_cfg.write_text(full_yaml, encoding="utf-8")
    assert validate_config_file(canonical_cfg, repo_root=ws) == []

    loaded_cfg, loaded_path, loaded_sources = load_repo_config_with_sources(eidos_dir=eidos_dir, repo_root=ws, env={})
    assert loaded_path == canonical_cfg.resolve()
    assert loaded_cfg.workspace.exclude == ("generated/**",)
    assert loaded_cfg.workspace.tests.include == ("qa/specs/**",)
    assert loaded_cfg.workspace.tests.exclude == ("tests/fixtures/**",)
    assert loaded_cfg.workspace.subprojects_exclude == ("examples/**",)
    assert loaded_cfg.drift.base_ref == "develop"
    assert loaded_cfg.drift.checks.deprecated_references == "error"
    assert loaded_cfg.context.budgets.anchor == 250
    assert loaded_cfg.memory.default_expiry_days == 45
    assert loaded_cfg.lifecycle.archive.keep_recent == 7
    assert loaded_cfg.doctor.updates_check is False
    assert loaded_cfg.portal.build.out_dir == "dist/portal"
    assert loaded_sources["drift.base_ref"] == "file"
    assert loaded_sources["portal.build.out_dir"] == "file"

    # Every EIDOS_* env var overrides file values and records "env" provenance
    env_override = {
        "EIDOS_DRIFT_BASE_REF": "origin/trunk",
        "EIDOS_DRIFT_STRICT": "0",
        "EIDOS_DRIFT_WARN_ONLY": "yes",
        "EIDOS_DRIFT_FAIL_ON_WARNINGS": "off",
        "EIDOS_CONTEXT_TIER": "DEEP",
        "EIDOS_SEMANTIC_ENABLED": "true",
        "EIDOS_SEMANTIC_VARIANT": "FP32",
        "EIDOS_SEMANTIC_MIRROR_URL": "https://env-mirror.example/harrier",
        "EIDOS_FORCE_UPDATE_CHECK": "1",
    }
    env_cfg, _, env_sources = load_repo_config_with_sources(eidos_dir=eidos_dir, repo_root=ws, env=env_override)
    assert env_cfg.drift.base_ref == "origin/trunk"
    assert env_cfg.drift.strict is False
    assert env_cfg.drift.warn_only is True
    assert env_cfg.drift.fail_on_warnings is False
    assert env_cfg.context.default_tier == "deep"
    assert env_cfg.context.semantic.enabled is True
    assert env_cfg.context.semantic.variant == "fp32"
    assert env_cfg.context.semantic.model_mirror_url == "https://env-mirror.example/harrier"
    assert env_cfg.doctor.updates_check is True  # EIDOS_FORCE_UPDATE_CHECK beats file updates_check: false
    for k in (
        "drift.base_ref",
        "drift.strict",
        "drift.warn_only",
        "drift.fail_on_warnings",
        "context.default_tier",
        "context.semantic.enabled",
        "context.semantic.variant",
        "context.semantic.model_mirror_url",
        "doctor.updates_check",
    ):
        assert env_sources[k] == "env"

    # EIDOS_NO_UPDATE_CHECK wins over EIDOS_FORCE_UPDATE_CHECK
    no_upd_cfg = load_repo_config(
        eidos_dir=eidos_dir,
        repo_root=ws,
        env={"EIDOS_NO_UPDATE_CHECK": "true", "EIDOS_FORCE_UPDATE_CHECK": "true"},
    )
    assert no_upd_cfg.doctor.updates_check is False

    # Fail-closed on invalid env values
    for bad_env in (
        {"EIDOS_DRIFT_STRICT": "maybe"},
        {"EIDOS_CONTEXT_TIER": "ultra"},
        {"EIDOS_SEMANTIC_ENABLED": "notabool"},
        {"EIDOS_SEMANTIC_VARIANT": "int4"},
        {"EIDOS_SEMANTIC_MIRROR_URL": "file:///local/model"},
        {"EIDOS_NO_UPDATE_CHECK": "wat"},
        {"EIDOS_FORCE_UPDATE_CHECK": "wat"},
    ):
        with pytest.raises(ConfigValidationError):
            load_repo_config(eidos_dir=eidos_dir, repo_root=ws, env=bad_env)

    # 5. Monorepo sub-project isolation & workspace.subprojects_exclude
    mono = tmp_path / "monorepo"
    mono.mkdir()
    _git(mono, "init", "-b", "main")
    init_repository(mono, title="Root Mono")
    # Zero-config check: eidos init never creates eidos/eidos.yaml by default
    assert not (mono / "eidos" / CONFIG_FILENAME).exists()

    # Pre-existing eidos/eidos.yaml inside a fresh directory does not block eidos init and is preserved untouched
    pre_ws = tmp_path / "pre_existing_cfg_repo"
    (pre_ws / "eidos").mkdir(parents=True)
    pre_cfg_content = "version: 1\ndrift:\n  base_ref: develop\n"
    (pre_ws / "eidos" / CONFIG_FILENAME).write_text(pre_cfg_content, encoding="utf-8")
    init_ok, _, _ = init_repository(pre_ws, title="Pre Config Repo")
    assert init_ok is True
    assert (pre_ws / "eidos" / CONFIG_FILENAME).read_text(encoding="utf-8") == pre_cfg_content

    # Root monorepo config sets base_ref=root-main and excludes examples/**
    (mono / "eidos" / CONFIG_FILENAME).write_text(
        "version: 1\nworkspace:\n  subprojects_exclude: ['examples/**']\ndrift:\n  base_ref: root-main\n",
        encoding="utf-8",
    )
    init_repository(mono / "packages" / "svc", title="Svc")
    init_repository(mono / "examples" / "fixture", title="Example Fixture")
    (mono / "packages" / "svc" / "eidos" / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  base_ref: svc-develop\n  strict: true\n",
        encoding="utf-8",
    )

    nested = discover_nested_subproject_roots(mono)
    assert (mono / "packages" / "svc").resolve() in nested
    assert (mono / "examples" / "fixture").resolve() not in nested

    root_proj = load_project(mono / "eidos")
    svc_proj = load_project(mono / "packages" / "svc" / "eidos")
    assert root_proj.repo_config.drift.base_ref == "root-main"
    assert root_proj.repo_config.drift.strict is False
    assert root_proj.base_ref_candidates[0] == "root-main"
    assert svc_proj.repo_config.drift.base_ref == "svc-develop"
    assert svc_proj.repo_config.drift.strict is True
    assert svc_proj.base_ref_candidates[0] == "svc-develop"

    # 6. CLI commands: eidos config schema, show, init (Rich + --json + error paths)
    schema_info = get_config_schema_info()
    assert schema_info["schema_version"] == 1
    assert len(schema_info["sections"]) == 7
    assert len(schema_info["env_vars"]) == 17
    key_desc = {entry["key"]: entry["description"] for entry in schema_info["keys"]}
    assert "source_ownership" in key_desc["workspace.tests.exclude"]
    assert "workspace.exclude" in key_desc["workspace.tests.exclude"]
    assert "helper scripts" in key_desc["workspace.exclude"]

    res_schema_rich = runner.invoke(app, ["config", "schema"])
    assert res_schema_rich.exit_code == 0
    assert "eidos/eidos.yaml" in res_schema_rich.stdout
    assert "EIDOS_DRIFT" in res_schema_rich.stdout

    res_schema_json = runner.invoke(app, ["config", "schema", "--json"])
    assert res_schema_json.exit_code == 0
    schema_payload = orjson.loads(res_schema_json.stdout)
    assert schema_payload["canonical_path"] == "eidos/eidos.yaml"
    assert len(schema_payload["sections"]) == 7
    assert any(item["env_var"] == "EIDOS_DRIFT_BASE_REF" for item in schema_payload["env_vars"])

    cli_repo = tmp_path / "cli_cfg_repo"
    init_repository(cli_repo, title="CLI Config Repo")
    cli_eidos = cli_repo / "eidos"

    # show when absent (Rich & JSON)
    res_show_absent_json = runner.invoke(app, ["config", "show", "--path", str(cli_eidos), "--json"])
    assert res_show_absent_json.exit_code == 0
    show_absent = orjson.loads(res_show_absent_json.stdout)
    assert show_absent["status"] == "absent"
    assert show_absent["config_file"] is None
    assert show_absent["sources"]["drift.strict"] == "default"
    assert runner.invoke(app, ["config", "show", "--path", str(cli_eidos)]).exit_code == 0

    # init (Rich & JSON), overwrite refusal without --force, overwrite with --force, missing dir error
    res_init_json = runner.invoke(app, ["config", "init", "--path", str(cli_eidos), "--json"])
    assert res_init_json.exit_code == 0
    assert orjson.loads(res_init_json.stdout)["created"] is True
    assert (cli_eidos / CONFIG_FILENAME).is_file()

    res_init_dup = runner.invoke(app, ["config", "init", "--path", str(cli_eidos)])
    assert res_init_dup.exit_code == 1
    res_init_dup_json = runner.invoke(app, ["config", "init", "--path", str(cli_eidos), "--json"])
    assert res_init_dup_json.exit_code == 1
    assert "already exists" in orjson.loads(res_init_dup_json.stdout)["error"]

    res_init_force = runner.invoke(app, ["config", "init", "--force", "--path", str(cli_eidos)])
    assert res_init_force.exit_code == 0

    missing_eidos = tmp_path / "no_such_eidos"
    assert runner.invoke(app, ["config", "init", "--path", str(missing_eidos), "--json"]).exit_code == 1
    with pytest.raises(FileNotFoundError):
        init_config_file(missing_eidos)

    # show when loaded with env override (Rich & JSON)
    (cli_eidos / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    monkeypatch.setenv("EIDOS_CONTEXT_TIER", "anchor")
    res_show_loaded = runner.invoke(app, ["config", "show", "--path", str(cli_eidos), "--json"])
    assert res_show_loaded.exit_code == 0
    show_loaded = orjson.loads(res_show_loaded.stdout)
    assert show_loaded["status"] == "loaded"
    assert show_loaded["sources"]["drift.strict"] == "file"
    assert show_loaded["sources"]["context.default_tier"] == "env"
    assert runner.invoke(app, ["config", "show", "--path", str(cli_eidos)]).exit_code == 0

    # show fails closed on invalid config (Rich & JSON)
    (cli_eidos / CONFIG_FILENAME).write_text("version: 1\nbogus_key: 123\n", encoding="utf-8")
    res_show_err_json = runner.invoke(app, ["config", "show", "--path", str(cli_eidos), "--json"])
    assert res_show_err_json.exit_code == 1
    err_payload = orjson.loads(res_show_err_json.stdout)
    assert "errors" in err_payload and len(err_payload["errors"]) >= 1
    assert runner.invoke(app, ["config", "show", "--path", str(cli_eidos)]).exit_code == 1

    # resolve_param_from_config outside Click/Typer context preserves cli_value
    assert resolve_param_from_config("strict", False, True) is False
    assert resolve_param_from_config("strict", True, False) is True

    # 7. Cover context.index.* / context.semantic.remote_embed_* / EIDOS_INDEX_AUTO_SEED rules under the bound test
    test_context_index_and_remote_embed_config_schema_validation_and_env_precedence(
        tmp_path / "context_index_remote",
        monkeypatch,
    )


def test_drift_and_validator_config_enforcement_and_head_snapshot_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify INV-DRIFT-CONFIG-ENFORCEMENT-AND-SNAPSHOT-ISOLATION:
    fail-closed SpecValidator eidos/eidos.yaml validation, all 5 drift.checks severities (error/warn/off),
    other_files routing of eidos/eidos.yaml, code-only drift.ignore_paths, workspace.exclude & workspace.tests
    across diff/invariants/sync (with repo_config_sha256 reclassification), CLI dual negation flags,
    and --head / eval_root commit-range snapshot isolation.
    """
    _clear_config_env(monkeypatch)
    repo = tmp_path / "drift_cfg_repo"
    eidos_dir = _write_minimal_governed_repo(repo, with_git=True)
    cfg_path = eidos_dir / CONFIG_FILENAME

    # 1. SpecValidator fails closed on invalid eidos/eidos.yaml
    cfg_path.write_text("version: 1\nunknown_drift_knob: true\n", encoding="utf-8")
    val_bad = SpecValidator().validate_directory(eidos_dir)
    assert val_bad.is_clean is False
    assert "eidos/eidos.yaml" in val_bad.schema_errors
    cfg_path.unlink()

    # 2. All 5 drift.checks severities: mermaid, public_surface, contract_parity, deprecated_references, import_boundaries
    # Add a deprecated policy referenced by CAP-APP, an invalid mermaid block, a public surface drift,
    # a contract parity drift, and an ARCH import boundary violation.
    (eidos_dir / "policies" / "old-policy.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-OLD\n"
        "title: Old Policy\n"
        "status: deprecated\n"
        "category: quality\n"
        "invariants:\n"
        "  - id: INV-POL-OLD\n"  # eidos:fixture
        "    rule: Deprecated legacy rule.\n"
        "---\n"
        "# Policy: Old\n",
        encoding="utf-8",
    )
    cap_path = eidos_dir / "domains" / "core" / "capabilities" / "app.md"
    cap_orig = cap_path.read_text(encoding="utf-8")
    cap_path.write_text(
        cap_orig.replace(
            "technical:\n",
            "business:\n  policies:\n    - eidos/policies/old-policy.md\ntechnical:\n",
        )
        + "\n```mermaid\ngraph TD\n  A -->\n```\n",
        encoding="utf-8",
    )
    # Public surface phantom symbol on CMP-HELPER
    helper_spec = eidos_dir / "architecture" / "components" / "helper.md"
    helper_spec_orig = helper_spec.read_text(encoding="utf-8")
    helper_spec.write_text(helper_spec_orig + "* `phantom_missing_symbol() -> None`\n", encoding="utf-8")

    # Contract parity mismatch on a json_schema contract
    schema_file = repo / "src" / "payload.schema.json"
    schema_file.write_text(
        json.dumps({"type": "object", "properties": {"id": {"type": "string"}, "amount": {"type": "number"}}}),
        encoding="utf-8",
    )
    ctr_path = eidos_dir / "architecture" / "contracts" / "payload.md"
    ctr_path.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-PAYLOAD\n"
        "title: Payload Schema\n"
        "status: active\n"
        "version: '1.0.0'\n"
        "protocol: json_schema\n"
        "container: CNT-APP\n"
        "specification_file: src/payload.schema.json\n"
        "---\n"
        "# Contract: Payload\n\n"
        "## Fields\n"
        "* `id`\n",
        encoding="utf-8",
    )

    # Default severities: mermaid=error, public_surface=error, contract_parity=error, deprecated_references=warn
    rep_err = SpecValidator().validate_directory(eidos_dir)
    assert rep_err.is_clean is False
    assert any("Mermaid" in msg for errs in rep_err.schema_errors.values() for msg in errs)
    assert any("phantom_missing_symbol" in b for b in rep_err.broken_references)
    assert any("amount" in b for b in rep_err.broken_references)
    assert any("POL-OLD" in w for w in rep_err.warnings)

    # Downgrade mermaid, public_surface, contract_parity to warn; upgrade deprecated_references to error
    cfg_path.write_text(
        "version: 1\n"
        "drift:\n"
        "  checks:\n"
        "    mermaid: warn\n"
        "    public_surface: warn\n"
        "    contract_parity: warn\n"
        "    deprecated_references: error\n",
        encoding="utf-8",
    )
    rep_mixed = SpecValidator().validate_directory(eidos_dir)
    assert rep_mixed.is_clean is False  # because deprecated_references=error
    assert any("POL-OLD" in b for b in rep_mixed.broken_references)
    assert not any("Mermaid" in msg for errs in rep_mixed.schema_errors.values() for msg in errs)
    assert any("Mermaid" in w for w in rep_mixed.warnings)
    assert any("phantom_missing_symbol" in w for w in rep_mixed.warnings)
    assert any("amount" in w for w in rep_mixed.warnings)

    # Downgrade all to warn -> is_clean is True, warnings populated; validate --fail-on-warnings vs --no-fail-on-warnings
    cfg_path.write_text(
        "version: 1\n"
        "drift:\n"
        "  fail_on_warnings: true\n"
        "  checks:\n"
        "    mermaid: warn\n"
        "    public_surface: warn\n"
        "    contract_parity: warn\n"
        "    deprecated_references: warn\n",
        encoding="utf-8",
    )
    rep_warn = SpecValidator().validate_directory(eidos_dir)
    assert rep_warn.is_clean is True
    assert len(rep_warn.warnings) >= 4
    # eidos validate honors drift.fail_on_warnings: true, overridden by --no-fail-on-warnings
    assert runner.invoke(app, ["validate", str(eidos_dir), "--json"]).exit_code == 1
    res_val_nofail = runner.invoke(app, ["validate", str(eidos_dir), "--no-fail-on-warnings", "--json"])
    assert res_val_nofail.exit_code == 0
    assert orjson.loads(res_val_nofail.stdout)["is_clean"] is True

    # Turn all 4 checks off -> 0 warnings and 0 errors
    cfg_path.write_text(
        "version: 1\n"
        "drift:\n"
        "  checks:\n"
        "    mermaid: off\n"
        "    public_surface: off\n"
        "    contract_parity: off\n"
        "    deprecated_references: off\n",
        encoding="utf-8",
    )
    rep_off = SpecValidator().validate_directory(eidos_dir)
    assert rep_off.is_clean is True
    assert rep_off.warnings == []

    # Missing source_path / specification_file on disk MUST stay blocking even when checks are off
    ctr_path.write_text(
        ctr_path.read_text(encoding="utf-8").replace("src/payload.schema.json", "src/does_not_exist.json"),
        encoding="utf-8",
    )
    rep_missing_spec = SpecValidator().validate_directory(eidos_dir)
    assert rep_missing_spec.is_clean is False
    assert any("does_not_exist.json" in b for b in rep_missing_spec.broken_references)

    # Restore clean specs before testing import_boundaries & diff/drift/snapshot
    cap_path.write_text(cap_orig, encoding="utf-8")
    helper_spec.write_text(helper_spec_orig, encoding="utf-8")
    ctr_path.unlink()
    schema_file.unlink()
    (eidos_dir / "policies" / "old-policy.md").unlink()
    cfg_path.unlink()

    # 3. import_boundaries check severity (error | warn | off) in both SpecValidator and detect_drift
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
        "    core:\n"
        "      allow: [core]\n"
        "---\n"
        "# Architecture\n",
        encoding="utf-8",
    )
    # CMP-HELPER denies imports from CMP-APP; add forbidden import in src/helper.py
    helper_spec.write_text(
        helper_spec_orig.replace(
            "source_path: src/helper.py\n",
            "source_path: src/helper.py\nimport_boundary:\n  deny:\n    - CMP-APP\n",
        ),
        encoding="utf-8",
    )
    (repo / "src" / "helper.py").write_text(
        '"""Helper module."""\n\nfrom src.app import compute_total\n\n\ndef helper_fn() -> str:\n    return str(compute_total(1))\n',
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add import boundary violation")

    # Default import_boundaries: error -> detect_drift blocks
    dr_ib_err = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr_ib_err.is_clean is False
    assert len(dr_ib_err.boundary_violations) >= 1

    # import_boundaries: warn -> routed to validation_warnings, boundary_violations cleared, is_clean True
    cfg_path.write_text("version: 1\ndrift:\n  checks:\n    import_boundaries: warn\n", encoding="utf-8")
    dr_ib_warn = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr_ib_warn.is_clean is True
    assert dr_ib_warn.boundary_violations == []
    assert any(
        "import" in w.lower() or "boundary" in w.lower() or "CMP-HELPER" in w for w in dr_ib_warn.validation_warnings
    )

    # import_boundaries: off -> skipped completely
    cfg_path.write_text("version: 1\ndrift:\n  checks:\n    import_boundaries: off\n", encoding="utf-8")
    dr_ib_off = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr_ib_off.is_clean is True
    assert dr_ib_off.boundary_violations == []
    assert dr_ib_off.validation_warnings == []

    # Remove forbidden import and commit clean baseline
    (repo / "src" / "helper.py").write_text(
        '"""Helper module."""\n\n\ndef helper_fn() -> str:\n    return "ok"\n',
        encoding="utf-8",
    )
    helper_spec.write_text(helper_spec_orig, encoding="utf-8")
    cfg_path.unlink()
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "clean baseline")

    # 4. classify_changed_files: eidos/eidos.yaml -> other_files (never spec_files or code_files),
    #    drift.ignore_paths -> code_files only, workspace.exclude, workspace.tests.{include,exclude}
    cfg_cls = load_repo_config(eidos_dir=eidos_dir, repo_root=repo, env={})
    assert cfg_cls == DEFAULT_CONFIG
    cfg_path.write_text(
        "version: 1\n"
        "workspace:\n"
        "  exclude: ['generated/**']\n"
        "  tests:\n"
        "    include: ['qa/specs/**']\n"
        "    exclude: ['tests/fixtures/**']\n"
        "drift:\n"
        "  ignore_paths:\n"
        "    - 'scripts/dev/**'\n"
        "    - 'eidos/**'\n"
        "    - 'tests/test_app.py'\n"
        "    - 'AGENTS.md'\n",
        encoding="utf-8",
    )
    cfg_loaded = load_repo_config(eidos_dir=eidos_dir, repo_root=repo, env={})
    classified = classify_changed_files(
        [
            "eidos/eidos.yaml",
            "eidos/system.md",
            "eidos/deltas/dlt-2026-001.md",
            "eidos/memory/mem-note.md",
            "AGENTS.md",
            "scripts/dev/bench.py",
            "generated/auto.py",
            "qa/specs/check_flow.py",
            "tests/fixtures/test_sample.py",
            "tests/test_app.py",
            "src/app.py",
        ],
        eidos_dir=eidos_dir,
        repo_root=repo,
        repo_config=cfg_loaded,
    )
    assert "eidos/eidos.yaml" in classified.other_files
    assert "eidos/eidos.yaml" not in classified.spec_files
    assert "eidos/eidos.yaml" not in classified.code_files
    assert "generated/auto.py" not in classified.code_files
    assert "scripts/dev/bench.py" not in classified.code_files  # suppressed by drift.ignore_paths
    # drift.ignore_paths MUST NOT suppress specs, deltas, memories, tests, or onboarding files
    assert "eidos/system.md" in classified.spec_files
    assert "eidos/deltas/dlt-2026-001.md" in classified.delta_files
    assert "eidos/memory/mem-note.md" in classified.memory_files
    assert "AGENTS.md" in classified.onboarding_files
    assert "tests/test_app.py" in classified.test_files
    # workspace.tests.include promotes qa/specs/**; workspace.tests.exclude demotes tests/fixtures/**
    assert "qa/specs/check_flow.py" in classified.test_files
    assert "tests/fixtures/test_sample.py" not in classified.test_files
    assert "tests/fixtures/test_sample.py" in classified.code_files
    assert is_polyglot_test_file("qa/specs/check_flow.py", repo_config=cfg_loaded) is True
    assert is_polyglot_test_file("tests/fixtures/test_sample.py", repo_config=cfg_loaded) is False

    # Editing eidos/eidos.yaml + structural code edit still triggers drift (eidos.yaml never masks code drift!)
    (repo / "src" / "app.py").write_text(
        '"""App module."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 1\n\n\ndef unmapped_new_api() -> int:\n    return 42\n',
        encoding="utf-8",
    )
    dr_no_mask = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert dr_no_mask.drift_detected is True
    assert "eidos/eidos.yaml" in dr_no_mask.classification.other_files
    assert "eidos/eidos.yaml" not in dr_no_mask.classification.spec_files

    # Restore app.py and test CLI dual negation flags on body-only edit (--no-strict, --no-warn-only, --no-fail-on-warnings)
    (repo / "src" / "app.py").write_text(
        '"""App module."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 2\n',
        encoding="utf-8",
    )
    cfg_path.write_text(
        "version: 1\ndrift:\n  strict: true\n  warn_only: true\n  fail_on_warnings: true\n",
        encoding="utf-8",
    )
    # strict=true causes drift, warn_only=true makes exit code 0; --no-warn-only escalates to exit code 1!
    res_warn_only = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_warn_only.exit_code == 0
    assert orjson.loads(res_warn_only.stdout)["drift_detected"] is True
    res_no_warn = runner.invoke(app, ["drift", "--uncommitted", "--no-warn-only", "--path", str(eidos_dir), "--json"])
    assert res_no_warn.exit_code == 1
    # --no-strict overrides drift.strict: true so body-only edit is clean!
    res_no_strict = runner.invoke(
        app, ["drift", "--uncommitted", "--no-strict", "--no-warn-only", "--path", str(eidos_dir), "--json"]
    )
    assert res_no_strict.exit_code == 0
    assert orjson.loads(res_no_strict.stdout)["drift_detected"] is False

    # Restore clean working tree
    _git(repo, "checkout", "--", "src/app.py")
    cfg_path.unlink()

    # 5. workspace.exclude & workspace.tests in invariants.py (Git + non-Git) and sync.py (repo_config_sha256)
    (repo / "qa" / "specs").mkdir(parents=True, exist_ok=True)
    (repo / "qa" / "specs" / "custom_check.py").write_text(
        'def check_inv():\n    """INV-APP-001 custom qa check."""\n    return True\n',  # eidos:fixture
        encoding="utf-8",
    )
    (repo / "generated").mkdir(exist_ok=True)
    (repo / "generated" / "gen_test.py").write_text(
        'def test_gen():\n    """INV-ORPHAN-999"""\n    assert True\n',  # eidos:fixture
        encoding="utf-8",
    )
    (repo / "tests" / "fixtures").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "fixtures" / "test_excluded_fixture.py").write_text(
        'def test_fixture():\n    """INV-ORPHAN-888"""\n    assert True\n',  # eidos:fixture
        encoding="utf-8",
    )
    cfg_path.write_text(
        "version: 1\n"
        "workspace:\n"
        "  exclude: ['generated/**']\n"
        "  tests:\n"
        "    include: ['qa/specs/**']\n"
        "    exclude: ['tests/fixtures/**']\n"
        "context:\n"
        "  semantic:\n"
        "    enabled: false\n",
        encoding="utf-8",
    )
    cfg_ws = load_repo_config(eidos_dir=eidos_dir, repo_root=repo, env={})
    tracked = get_tracked_files(repo, repo_config=cfg_ws)
    assert "generated/gen_test.py" not in tracked

    # Orphans inside workspace.exclude and workspace.tests.exclude are ignored
    orphans = detect_orphan_invariants(repo, {"INV-APP-001"}, repo_config=cfg_ws)  # eidos:fixture
    assert "INV-ORPHAN-999" not in orphans  # eidos:fixture
    assert "INV-ORPHAN-888" not in orphans  # eidos:fixture

    # Non-Git os.walk fallback in invariants.py respects workspace.exclude & workspace.tests
    nongit_repo = tmp_path / "nongit_inv_repo"
    nongit_eidos = _write_minimal_governed_repo(nongit_repo, with_git=False)
    (nongit_repo / "tests" / "test_app.py").unlink()
    (nongit_repo / "qa" / "specs").mkdir(parents=True)
    (nongit_repo / "qa" / "specs" / "custom_inv.py").write_text(
        'def test_app_invariant():\n    """INV-APP-001"""\n    assert True\n',  # eidos:fixture
        encoding="utf-8",
    )
    (nongit_repo / "generated").mkdir()
    (nongit_repo / "generated" / "test_ignored.py").write_text(
        'def test_ignored():\n    """INV-GHOST-1"""\n    assert True\n',  # eidos:fixture
        encoding="utf-8",
    )
    (nongit_eidos / CONFIG_FILENAME).write_text(
        "version: 1\nworkspace:\n  exclude: ['generated/**']\n  tests:\n    include: ['qa/specs/**']\n",
        encoding="utf-8",
    )
    nongit_cap = nongit_eidos / "domains" / "core" / "capabilities" / "app.md"
    nongit_cap.write_text(
        nongit_cap.read_text(encoding="utf-8").replace(
            "tests/test_app.py::test_app_invariant", "qa/specs/custom_inv.py::test_app_invariant"
        ),
        encoding="utf-8",
    )
    ng_cfg = load_repo_config(eidos_dir=nongit_eidos, repo_root=nongit_repo, env={})
    ng_invs = extract_invariants_and_verify(nongit_eidos, nongit_repo, repo_config=ng_cfg)
    assert any(i.invariant_id == "INV-APP-001" and i.has_test_coverage for i in ng_invs)  # eidos:fixture
    ng_orphans = detect_orphan_invariants(nongit_repo, {"INV-APP-001"}, repo_config=ng_cfg)  # eidos:fixture
    assert "INV-GHOST-1" not in ng_orphans  # eidos:fixture

    # sync.py: repo_config_sha256 dirty detection, no indexed_files pollution, bidirectional code/source <-> code/test,
    # strictly structural sync_index, and context.semantic.max_inline_refresh / EIDOS_SEMANTIC_MAX_INLINE_REFRESH overrides
    (repo / "src" / "custom_qa_check.py").write_text("def check_custom():\n    return True\n", encoding="utf-8")
    (repo / "src" / "tests").mkdir(exist_ok=True)
    (repo / "src" / "tests" / "test_fixture_like.py").write_text(
        "def test_fixture():\n    return True\n", encoding="utf-8"
    )
    cfg_path.write_text(
        "version: 1\n"
        "workspace:\n"
        "  exclude: ['generated/**']\n"
        "  tests:\n"
        "    include: ['qa/specs/**', 'src/custom_qa_check.py']\n"
        "    exclude: ['tests/fixtures/**', 'src/tests/test_fixture_like.py']\n"
        "context:\n"
        "  semantic:\n"
        "    enabled: false\n",
        encoding="utf-8",
    )
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        conn = idx._get_connection()
        import eidos.core.index.semantic as sem_mod

        with monkeypatch.context() as mp:
            sync_index(idx, force=True)
            # context.semantic.max_inline_refresh: 0 disables query-time inline refresh; positive value enables it
            unit_vec = sem_mod.pack_embedding_f32([1.0] + [0.0] * (sem_mod.HARRIER_EMBEDDING_DIM - 1))
            conn.execute(
                "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
                ("CNT-CORE", "stale", sem_mod.HARRIER_MODEL_ID, unit_vec),
            )
            conn.commit()
            refreshed_batches: list[int] = []

            class _FakeEngine:
                def encode_texts(self, texts: list[str], *, is_query: bool = False) -> list[bytes]:
                    refreshed_batches.append(len(texts))
                    return [unit_vec for _ in texts]

            mp.setattr(sem_mod, "get_semantic_engine", lambda _d: _FakeEngine())
            saved_cfg = cfg_path.read_text(encoding="utf-8")
            try:
                cfg_path.write_text(saved_cfg + "    max_inline_refresh: 0\n", encoding="utf-8")
                assert sem_mod._refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
                assert refreshed_batches == []

                # EIDOS_SEMANTIC_MAX_INLINE_REFRESH env var overrides eidos.yaml
                mp.setenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", "25")
                cfg_override, cfg_errs = load_repo_config_with_errors(eidos_dir)
                assert cfg_errs == []
                assert cfg_override.context.semantic.max_inline_refresh == 25
                assert sem_mod._refresh_stale_embeddings_for_query(conn, eidos_dir) > 0
                assert sum(refreshed_batches) > 0

                # Invalid negative/non-int EIDOS_SEMANTIC_MAX_INLINE_REFRESH fails closed with validation error
                mp.setenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", "-1")
                _, neg_errs = load_repo_config_with_errors(eidos_dir)
                assert any("EIDOS_SEMANTIC_MAX_INLINE_REFRESH" in e for e in neg_errs)
                mp.setenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", "not-an-int")
                _, bad_errs = load_repo_config_with_errors(eidos_dir)
                assert any("EIDOS_SEMANTIC_MAX_INLINE_REFRESH" in e for e in bad_errs)
            finally:
                cfg_path.write_text(saved_cfg, encoding="utf-8")
                conn.execute("DELETE FROM spec_embeddings;")
                conn.commit()

        # eidos/eidos.yaml is tracked in metadata['repo_config_sha256'], NOT in indexed_files
        sha_row = conn.execute("SELECT value FROM metadata WHERE key = 'repo_config_sha256'").fetchone()
        assert sha_row is not None and len(sha_row[0]) == 64
        indexed_map = {
            row["rel_path"]: row["doc_type"]
            for row in conn.execute("SELECT rel_path, doc_type FROM indexed_files").fetchall()
        }
        assert "eidos/eidos.yaml" not in indexed_map
        assert "generated/gen_test.py" not in indexed_map
        assert indexed_map.get("qa/specs/custom_check.py") == "code/test"
        assert indexed_map.get("src/custom_qa_check.py") == "code/test"
        assert indexed_map.get("src/tests/test_fixture_like.py") == "code/source"
        assert check_index_dirty(idx)[0] is False

        # Flip workspace.tests rules -> check_index_dirty detects repo_config_sha256 change and reclassifies bidirectionally
        cfg_path.write_text("version: 1\nworkspace:\n  exclude: ['generated/**']\n", encoding="utf-8")
        dirty_now, _changed, _deleted = check_index_dirty(idx)
        assert dirty_now is True
        sync_index(idx, force=False)
        indexed_map_after = {
            row["rel_path"]: row["doc_type"]
            for row in conn.execute("SELECT rel_path, doc_type FROM indexed_files").fetchall()
        }
        assert indexed_map_after.get("src/custom_qa_check.py") == "code/source"
        assert indexed_map_after.get("src/tests/test_fixture_like.py") == "code/test"
    finally:
        idx.close()

    # Clean up extra test files before commit-range snapshot isolation test
    (repo / "src" / "custom_qa_check.py").unlink()
    (repo / "src" / "tests" / "test_fixture_like.py").unlink()
    (repo / "src" / "tests").rmdir()
    (repo / "qa" / "specs" / "custom_check.py").unlink()
    (repo / "generated" / "gen_test.py").unlink()
    (repo / "tests" / "fixtures" / "test_excluded_fixture.py").unlink()
    cfg_path.unlink()

    # 6. Commit-range --head / eval_root snapshot isolation (INV-DRIFT-CONFIG-ENFORCEMENT-AND-SNAPSHOT-ISOLATION)
    # Create a custom base branch `develop`, then a feature branch committing:
    # - drift.base_ref: develop and drift.strict: true in eidos/eidos.yaml
    # - a body-only edit to src/app.py
    _git(repo, "branch", "develop")
    _git(repo, "checkout", "-b", "feat/snapshot-test")
    cfg_path.write_text(
        "version: 1\ndrift:\n  base_ref: develop\n  strict: true\n",
        encoding="utf-8",
    )
    (repo / "src" / "app.py").write_text(
        '"""App module."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 10\n',
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "commit strict config and body-only edit")

    # Verify drift.base_ref resolves develop ahead of main
    assert (
        _resolve_base_ref(repo, repo_config=load_repo_config(eidos_dir=eidos_dir, repo_root=repo, env={})) == "develop"
    )

    # Now poison the UNCOMMITTED working-tree eidos/eidos.yaml with strict: false AND invalid YAML!
    # Commit-range detect_drift(uncommitted=False) MUST load strictly from --head / eval_root, ignoring working tree!
    cfg_path.write_text("version: 1\ndrift:\n  strict: false\n  warn_only: true\n", encoding="utf-8")
    dr_head = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=None, head_ref="HEAD", uncommitted=False)
    assert dr_head.drift_detected is True  # HEAD's strict=true enforced, working tree's strict=false ignored!
    assert "eidos/eidos.yaml" not in (dr_head.validation_errors or [])

    # CLI commit-range drift also honors HEAD's warn_only=false (exits 1), ignoring working tree's warn_only=true!
    res_cli_head = runner.invoke(app, ["drift", "--head", "HEAD", "--path", str(eidos_dir), "--json"])
    assert res_cli_head.exit_code == 1
    assert orjson.loads(res_cli_head.stdout)["drift_detected"] is True

    # Even if working-tree eidos/eidos.yaml has invalid YAML syntax, commit-range run uses HEAD's valid config cleanly!
    cfg_path.write_text("version: [broken_working_tree\n", encoding="utf-8")
    dr_head_broken_wt = detect_drift(
        repo_root=repo, eidos_dir=eidos_dir, base_ref="develop", head_ref="HEAD", uncommitted=False, strict=False
    )
    assert dr_head_broken_wt.is_clean is True


def test_context_memory_hook_plugin_and_portal_config_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES:
    context defaults/budgets/repo_map_max_tokens/semantic mirror + unconditional HARRIER_ARTIFACT_MANIFEST,
    memory commit_drift_threshold/tier_caps/default_expiry_days (--expires none),
    lifecycle.archive defaults, doctor.updates_check + fail-closed rejection of retired plugin: section,
    eidos doctor checks.repo_config, portal serve/build defaults + dual negation flags,
    and eidos context never applying drift.base_ref.
    """
    _clear_config_env(monkeypatch)
    repo = tmp_path / "overrides_repo"
    eidos_dir = _write_minimal_governed_repo(repo, with_git=True)
    cfg_path = eidos_dir / CONFIG_FILENAME

    # 1. context.* overrides + eidos context explicitly NOT applying drift.base_ref
    cfg_path.write_text(
        "version: 1\n"
        "drift:\n"
        "  base_ref: nonexistent-branch-never-used-by-context\n"
        "context:\n"
        "  default_tier: anchor\n"
        "  budgets:\n"
        "    anchor: 280\n"
        "    guardrails: 950\n"
        "    deep: 2100\n"
        "  repo_map_max_tokens: 400\n"
        "  semantic:\n"
        "    enabled: false\n"
        "    variant: fp16\n"
        "    model_mirror_url: https://mirror.internal.example/harrier\n"
        "memory:\n"
        "  commit_drift_threshold: 1\n"
        "  tier_caps:\n"
        "    anchor: [1, 0]\n"
        "    guardrails: [1, 1]\n"
        "    deep: [2, 1]\n"
        "  default_expiry_days: 30\n"
        "lifecycle:\n"
        "  archive:\n"
        "    keep_recent: 2\n"
        "    include_explorations: false\n",
        encoding="utf-8",
    )

    # eidos context picks up default_tier=anchor and ignores drift.base_ref when --base is not passed
    res_ctx_default = runner.invoke(app, ["context", "-c", "CMP-APP", "--path", str(eidos_dir), "--json"])
    assert res_ctx_default.exit_code == 0
    ctx_data = orjson.loads(res_ctx_default.stdout)
    assert ctx_data["tier"] == "anchor"

    # Non-vacuous context.budgets verification: tightening anchor budget actually drives _enforce_token_budget pruning
    from eidos.core.index.context import build_tiered_context_slice
    from eidos.core.index.graph.graph_index import ArchitecturalIndex as _ArchIdx

    _b_idx = _ArchIdx(repo_root=repo, eidos_dir=eidos_dir)
    try:
        slice_280 = build_tiered_context_slice(_b_idx, component="CMP-APP")
        assert slice_280.tier == "anchor"
        assert slice_280.token_estimate <= 280
        assert slice_280._drop_anchor_decisions is False
        # ArchitecturalIndex.get_tiered_context_slice facade also honors config default_tier & budgets
        facade_slice = _b_idx.get_tiered_context_slice(component="CMP-APP")
        assert facade_slice.tier == "anchor"
        assert facade_slice.token_estimate <= 280
        assert facade_slice._drop_anchor_decisions is False

        # Tightening context.budgets.anchor below slice size forces anchor budget compaction/pruning
        orig_cfg_text = cfg_path.read_text(encoding="utf-8")
        cfg_path.write_text(orig_cfg_text.replace("anchor: 280", "anchor: 10"), encoding="utf-8")
        slice_tight = _b_idx.get_tiered_context_slice(component="CMP-APP")
        assert slice_tight.tier == "anchor"
        assert slice_tight._compact_decisions is True
        assert slice_tight._drop_anchor_decisions is True
        cfg_path.write_text(orig_cfg_text, encoding="utf-8")
    finally:
        _b_idx.close()

    # Explicit CLI --tier deep overrides context.default_tier
    res_ctx_cli = runner.invoke(app, ["context", "-c", "CMP-APP", "--tier", "deep", "--path", str(eidos_dir), "--json"])
    assert res_ctx_cli.exit_code == 0
    assert orjson.loads(res_ctx_cli.stdout)["tier"] == "deep"

    # eidos index repo-map picks up context.repo_map_max_tokens and index sync supports --semantic/--no-semantic
    res_rm = runner.invoke(app, ["index", "repo-map", "--path", str(eidos_dir), "--json"])
    assert res_rm.exit_code == 0
    assert orjson.loads(res_rm.stdout)["max_tokens"] == 400
    res_rm_cli = runner.invoke(app, ["index", "repo-map", "--max-tokens", "777", "--path", str(eidos_dir), "--json"])
    assert res_rm_cli.exit_code == 0
    assert orjson.loads(res_rm_cli.stdout)["max_tokens"] == 777
    res_sync_no_sem = runner.invoke(app, ["index", "sync", "--path", str(eidos_dir), "--json"])
    assert res_sync_no_sem.exit_code == 0
    assert orjson.loads(res_sync_no_sem.stdout)["semantic_enabled"] is False
    res_sync_sem = runner.invoke(app, ["index", "sync", "--semantic", "--path", str(eidos_dir), "--json"])
    assert res_sync_sem.exit_code == 0
    assert orjson.loads(res_sync_sem.stdout)["semantic_enabled"] is True

    # Verify context.semantic.max_inline_refresh YAML override, EIDOS_SEMANTIC_MAX_INLINE_REFRESH env override,
    # and fail-closed schema validation against bool / negative / float / string / null values
    orig_sem_cfg = cfg_path.read_text(encoding="utf-8")
    try:
        cfg_path.write_text(
            orig_sem_cfg.replace("variant: fp16", "variant: fp16\n    max_inline_refresh: 3"),
            encoding="utf-8",
        )
        cfg_mir, mir_errs = load_repo_config_with_errors(eidos_dir)
        assert mir_errs == [] and cfg_mir.context.semantic.max_inline_refresh == 3

        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", "0")
            cfg_mir_env, mir_env_errs = load_repo_config_with_errors(eidos_dir)
            assert mir_env_errs == [] and cfg_mir_env.context.semantic.max_inline_refresh == 0
    finally:
        cfg_path.write_text(orig_sem_cfg, encoding="utf-8")

    for bad_mir in (True, False, -1, 1.5, "10", None):
        bad_errs = validate_config_data({"version": 1, "context": {"semantic": {"max_inline_refresh": bad_mir}}})
        assert bad_errs, f"Expected validation error for max_inline_refresh={bad_mir!r}"

    # Non-vacuous index search & index semantic setup CLI config-override verification
    import eidos.cli.index_commands as _idx_cmd_mod

    seen_search_sem: list[bool] = []
    _orig_query_fts = _ArchIdx.query_fts

    def _spy_query_fts(self: Any, *a: Any, **kw: Any) -> Any:
        seen_search_sem.append(bool(kw.get("use_semantic", True)))
        return _orig_query_fts(self, *a, **kw)

    monkeypatch.setattr(_ArchIdx, "query_fts", _spy_query_fts)
    assert runner.invoke(app, ["index", "search", "App", "--path", str(eidos_dir), "--json"]).exit_code == 0
    assert seen_search_sem[-1] is False
    assert (
        runner.invoke(app, ["index", "search", "App", "--semantic", "--path", str(eidos_dir), "--json"]).exit_code == 0
    )
    assert seen_search_sem[-1] is True

    seen_setup_variants: list[str | None] = []
    monkeypatch.setattr(
        _ArchIdx,
        "setup_semantic",
        lambda self, variant=None, force=False, progress_cb=None: (
            seen_setup_variants.append(variant)
            or {"variant": variant or "quantized", "model_dir": str(eidos_dir), "downloaded": [], "skipped": []}
        ),
    )
    assert runner.invoke(app, ["index", "semantic", "setup", "--path", str(eidos_dir), "--json"]).exit_code == 0
    assert seen_setup_variants[-1] == "fp16"
    assert (
        runner.invoke(
            app, ["index", "semantic", "setup", "--model", "quantized", "--path", str(eidos_dir), "--json"]
        ).exit_code
        == 0
    )
    assert seen_setup_variants[-1] == "quantized"
    assert _idx_cmd_mod is not None

    # 2. setup_semantic_model: resolves variant + model_mirror_url from config, unconditionally enforces
    #    HARRIER_ARTIFACT_MANIFEST SHA-256 verification (failing on mismatched mirror bytes!), and rejects file://
    class _BadMirrorResp:
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)
            self.headers = {"Content-Length": str(len(data))}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    requested_urls: list[str] = []

    def _fake_urlopen(req: Any, timeout: int = 60) -> _BadMirrorResp:
        url_str = req.full_url if hasattr(req, "full_url") else str(req)
        requested_urls.append(url_str)
        return _BadMirrorResp(b"tampered-mirror-payload")

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    with pytest.raises(ValueError, match=r"SHA-256|Size mismatch|mismatch"):
        setup_semantic_model(eidos_dir, variant=None, force=True)
    assert any(u.startswith("https://mirror.internal.example/harrier/") for u in requested_urls)

    import hashlib

    from eidos.core.index.semantic import _METADATA_FILES, _VARIANT_FILES

    requested_urls.clear()
    payload_bytes = b"tampered-mirror-payload"
    fp16_manifest = {
        fname: (len(payload_bytes), hashlib.sha256(payload_bytes).hexdigest())
        for fname in (*_METADATA_FILES, *_VARIANT_FILES["fp16"])
    }
    res_fp16 = setup_semantic_model(eidos_dir, variant=None, force=True, expected_manifest=fp16_manifest)
    assert res_fp16["variant"] == "fp16"
    assert any("model_fp16" in u and u.startswith("https://mirror.internal.example/harrier/") for u in requested_urls)

    with pytest.raises(ValueError, match=r"http://|https://"):
        setup_semantic_model(eidos_dir, variant="quantized", base_url="file:///etc/passwd")

    # 3. memory.*: default_expiry_days + --expires none opt-out, commit_drift_threshold=1, tier_caps
    res_mem_default = runner.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Auto Expiring Note",
            "--summary",
            "Expires automatically from memory.default_expiry_days.",
            "--entity",
            "CMP-APP",
            "--file",
            "src/app.py",
            "--path",
            str(eidos_dir),
            "--json",
        ],
    )
    assert res_mem_default.exit_code == 0
    mem1 = orjson.loads(res_mem_default.stdout)
    assert mem1["expires_at"] is not None

    res_mem_perm = runner.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Permanent Note",
            "--summary",
            "Explicitly opts out of memory.default_expiry_days with --expires none.",
            "--entity",
            "CMP-APP",
            "--file",
            "src/app.py",
            "--expires",
            "none",
            "--path",
            str(eidos_dir),
            "--json",
        ],
    )
    assert res_mem_perm.exit_code == 0
    mem2 = orjson.loads(res_mem_perm.stdout)
    assert mem2["expires_at"] is None

    # Context memory tier_caps: anchor allows max 1 anchored, 0 global -> only 1 of the 2 anchored memories attaches!
    res_ctx_mem = runner.invoke(app, ["context", "-c", "CMP-APP", "--path", str(eidos_dir), "--json"])
    assert res_ctx_mem.exit_code == 0
    ctx_mems = orjson.loads(res_ctx_mem.stdout).get("memories", [])
    assert len(ctx_mems) == 1

    # Make 1 commit touching src/app.py -> commit_drift_threshold=1 marks mem1 stale automatically (with default None)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "commit memories")
    (repo / "src" / "app.py").write_text(
        '"""App module."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 3\n',
        encoding="utf-8",
    )
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-m", "touch app.py once")

    from eidos.core.spec.parser import parse_spec_file

    mem_doc = parse_spec_file(Path(mem1["path"]))
    fresh_status, _fresh_reason = evaluate_memory_freshness(repo, mem_doc.frontmatter, {"CMP-APP"}, eidos_dir=eidos_dir)
    assert fresh_status == "stale"

    batch = resolve_memory_freshness_batch(repo, [(mem1["id"], mem_doc.frontmatter)], {"CMP-APP"}, eidos_dir=eidos_dir)
    assert batch[mem1["id"]][0] == "stale"

    # Non-vacuous memory search & memory audit CLI semantic config-override verification
    import eidos.cli.memory_commands as _mem_cmd_mod

    seen_mem_search_sem: list[bool] = []
    _orig_search_mem = _mem_cmd_mod.search_memories

    def _spy_search_mem(*a: Any, **kw: Any) -> Any:
        seen_mem_search_sem.append(bool(kw.get("use_semantic", True)))
        return _orig_search_mem(*a, **kw)

    seen_mem_audit_sem: list[bool] = []
    _orig_audit_mem = _mem_cmd_mod.audit_memories

    def _spy_audit_mem(*a: Any, **kw: Any) -> Any:
        seen_mem_audit_sem.append(bool(kw.get("use_semantic", False)))
        return _orig_audit_mem(*a, **kw)

    monkeypatch.setattr(_mem_cmd_mod, "search_memories", _spy_search_mem)
    monkeypatch.setattr(_mem_cmd_mod, "audit_memories", _spy_audit_mem)
    assert runner.invoke(app, ["memory", "search", "Permanent", "--path", str(eidos_dir), "--json"]).exit_code == 0
    assert seen_mem_search_sem[-1] is False
    assert (
        runner.invoke(
            app, ["memory", "search", "Permanent", "--semantic", "--path", str(eidos_dir), "--json"]
        ).exit_code
        == 0
    )
    assert seen_mem_search_sem[-1] is True
    assert runner.invoke(app, ["memory", "audit", "--path", str(eidos_dir), "--json"]).exit_code == 0
    assert seen_mem_audit_sem[-1] is False
    assert runner.invoke(app, ["memory", "audit", "--semantic", "--path", str(eidos_dir), "--json"]).exit_code == 0
    assert seen_mem_audit_sem[-1] is True

    # 4. lifecycle.archive defaults in eidos delta archive (non-vacuous include_explorations=false vs --explorations)
    exp_dir = eidos_dir / "explorations"
    exp_dir.mkdir(exist_ok=True)
    (exp_dir / "exp-2026-999.md").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-999\ntitle: Archived Spike\nstatus: adopted\n---\n# Spike\n",
        encoding="utf-8",
    )
    res_arch = runner.invoke(app, ["delta", "archive", "--dry-run", "--path", str(eidos_dir), "--json"])
    assert res_arch.exit_code == 0
    arch_data = orjson.loads(res_arch.stdout)
    assert arch_data["keep_recent"] == 2
    assert arch_data["explorations"]["archived_ids"] == []

    # Even with --keep-recent 0, config include_explorations=false still skips archiving explorations
    res_arch_k0 = runner.invoke(
        app, ["delta", "archive", "--dry-run", "--keep-recent", "0", "--path", str(eidos_dir), "--json"]
    )
    assert res_arch_k0.exit_code == 0
    assert orjson.loads(res_arch_k0.stdout)["explorations"]["archived_ids"] == []

    # Explicit --explorations CLI flag overrides lifecycle.archive.include_explorations=false
    res_arch_exp = runner.invoke(
        app,
        ["delta", "archive", "--dry-run", "--keep-recent", "0", "--explorations", "--path", str(eidos_dir), "--json"],
    )
    assert res_arch_exp.exit_code == 0
    arch_exp_data = orjson.loads(res_arch_exp.stdout)
    assert "EXP-2026-999" in arch_exp_data["explorations"]["archived_ids"]
    (exp_dir / "exp-2026-999.md").unlink()

    # 5. doctor.updates_check + EIDOS_NO_UPDATE_CHECK / EIDOS_FORCE_UPDATE_CHECK
    upd_disabled = check_cli_update_status(allow_network=False)
    assert upd_disabled["status"] == "offline"
    assert "Update check skipped" in upd_disabled["status_text"]
    assert upd_disabled["update_available"] is False

    monkeypatch.setenv("EIDOS_NO_UPDATE_CHECK", "1")
    upd_env_no = check_cli_update_status(allow_network=True)
    assert upd_env_no["status"] == "offline"
    assert "Update check skipped" in upd_env_no["status_text"]
    monkeypatch.delenv("EIDOS_NO_UPDATE_CHECK")

    # EIDOS_FORCE_UPDATE_CHECK=1 overrides allow_network=False when EIDOS_NO_UPDATE_CHECK is unset
    monkeypatch.setenv("EIDOS_FORCE_UPDATE_CHECK", "1")
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=2.0: _BadMirrorResp(orjson.dumps({"info": {"version": "99.0.0"}})),
    )
    upd_forced = check_cli_update_status(current_version="0.28.0", allow_network=False)
    assert upd_forced["status"] == "update_available"
    assert upd_forced["latest_version"] == "99.0.0"
    monkeypatch.delenv("EIDOS_FORCE_UPDATE_CHECK")

    # 6. doctor.updates_check=false and fail-closed rejection of retired plugin: section
    cfg_path.write_text(
        "version: 1\ndoctor:\n  updates_check: false\n",
        encoding="utf-8",
    )

    # eidos doctor surfaces checks.repo_config=valid, cli_update=offline/skipped, and clean agent_plugin keys
    res_doc_pre = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_doc_pre.exit_code == 0
    doc_pre = orjson.loads(res_doc_pre.stdout)
    assert doc_pre["checks"]["repo_config"]["status"] == "valid"
    assert doc_pre["checks"]["repo_config"]["ok"] is True
    assert doc_pre["checks"]["cli_update"]["status"] == "offline"
    assert doc_pre["checks"]["cli_update"]["latest_version"] is None
    assert doc_pre["checks"]["cli_update"]["update_available"] is False
    assert doc_pre["checks"]["agent_plugin"]["status"] == "not_installed"
    assert "missing_configured_targets" not in doc_pre["checks"]["agent_plugin"]
    assert runner.invoke(app, ["doctor", "--path", str(eidos_dir)]).exit_code == 0

    # Retired plugin: section in eidos/eidos.yaml fails closed (exit code 1)
    cfg_path.write_text("version: 1\nplugin:\n  updates_check: false\n", encoding="utf-8")
    res_doc_stale = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_doc_stale.exit_code == 1
    assert orjson.loads(res_doc_stale.stdout)["checks"]["repo_config"]["status"] == "invalid"

    # Doctor fails closed (exit code 1) when eidos/eidos.yaml has unknown top-level key
    cfg_path.write_text("version: 1\nnot_a_key: 1\n", encoding="utf-8")
    res_doc_bad = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_doc_bad.exit_code == 1
    assert orjson.loads(res_doc_bad.stdout)["checks"]["repo_config"]["status"] == "invalid"
    assert runner.invoke(app, ["doctor", "--path", str(eidos_dir)]).exit_code == 1

    # 8. portal.serve.* (--open/--no-open) and portal.build.* (--single-file/--no-single-file, out_dir)
    cfg_path.write_text(
        "version: 1\n"
        "portal:\n"
        "  serve:\n"
        "    host: 0.0.0.0\n"
        "    port: 4321\n"
        "    open_browser: true\n"
        "  build:\n"
        "    out_dir: custom_portal_out\n"
        "    single_file: true\n",
        encoding="utf-8",
    )

    captured_serve: list[dict[str, Any]] = []
    captured_build: list[dict[str, Any]] = []
    import eidos.cli.portal_commands as portal_cmd_mod

    monkeypatch.setattr(
        portal_cmd_mod,
        "run_portal_server",
        lambda eidos_dir, host, port, open_browser: captured_serve.append(
            {"host": host, "port": port, "open_browser": open_browser}
        ),
    )
    monkeypatch.setattr(
        portal_cmd_mod,
        "build_static_portal",
        lambda eidos_dir, output_dir, single_file=False: (
            captured_build.append({"out_dir": Path(output_dir), "single_file": single_file}) or Path(output_dir)
        ),
    )

    assert runner.invoke(app, ["portal", "serve", "--path", str(eidos_dir)]).exit_code == 0
    assert captured_serve[-1] == {"host": "0.0.0.0", "port": 4321, "open_browser": True}

    assert (
        runner.invoke(app, ["portal", "serve", "--path", str(eidos_dir), "--no-open", "--port", "9090"]).exit_code == 0
    )
    assert captured_serve[-1] == {"host": "0.0.0.0", "port": 9090, "open_browser": False}

    assert runner.invoke(app, ["portal", "build", "--path", str(eidos_dir)]).exit_code == 0
    assert captured_build[-1]["out_dir"] == repo.resolve() / "custom_portal_out"
    assert captured_build[-1]["single_file"] is True

    assert (
        runner.invoke(
            app,
            ["portal", "build", "--path", str(eidos_dir), "--no-single-file", "--out", str(tmp_path / "override_out")],
        ).exit_code
        == 0
    )
    assert captured_build[-1]["out_dir"] == tmp_path / "override_out"
    assert captured_build[-1]["single_file"] is False


def test_config_cli_shared_and_sync_edge_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise load_cli_repo_config Rich/JSON error handling, custom spec-root resolution, and sync include helpers."""
    _clear_config_env(monkeypatch)
    import typer

    from eidos.cli._shared import load_cli_repo_config
    from eidos.cli.config_commands import _resolve_repo_root_for_eidos
    from eidos.core.index.sync import _compute_repo_config_sha256, _extract_test_include_targets

    # 1. load_cli_repo_config with custom non-"eidos" dir, missing dir, and Rich/JSON ConfigValidationError
    custom_repo = tmp_path / "custom_ws"
    custom_specs = custom_repo / "specs"
    custom_specs.mkdir(parents=True)
    (custom_specs / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-CUST\ntitle: Custom\nstatus: active\nversion: '1.0.0'\n---\n# Custom\n",
        encoding="utf-8",
    )
    assert load_cli_repo_config(custom_specs) == DEFAULT_CONFIG
    assert _resolve_repo_root_for_eidos(custom_specs) == custom_repo.resolve()
    missing_specs = custom_repo / "absent_specs"
    assert load_cli_repo_config(missing_specs) == DEFAULT_CONFIG
    assert _resolve_repo_root_for_eidos(missing_specs).exists()

    (custom_specs / CONFIG_FILENAME).write_text("version: 1\nunknown_bad_key: true\n", encoding="utf-8")
    with pytest.raises(typer.Exit) as exc_rich:
        load_cli_repo_config(custom_specs, json_output=False)
    assert exc_rich.value.exit_code == 1
    with pytest.raises(typer.Exit) as exc_json:
        load_cli_repo_config(custom_specs, json_output=True)
    assert exc_json.value.exit_code == 1

    # Also invoke CLI context with invalid config to verify end-to-end exit code 1 (Rich & JSON)
    assert runner.invoke(app, ["context", "-c", "SYS-CUST", "--path", str(custom_specs)]).exit_code == 1
    res_ctx_err = runner.invoke(app, ["context", "-c", "SYS-CUST", "--path", str(custom_specs), "--json"])
    assert res_ctx_err.exit_code == 1
    assert "errors" in orjson.loads(res_ctx_err.stdout)

    # 2. _compute_repo_config_sha256 on broken symlink returns ""
    broken_eidos = tmp_path / "broken_sha_repo" / "eidos"
    broken_eidos.mkdir(parents=True)
    (broken_eidos / CONFIG_FILENAME).symlink_to(tmp_path / "nonexistent_cfg.yaml")
    assert _compute_repo_config_sha256(broken_eidos, broken_eidos.parent) == ""

    # 3. _extract_test_include_targets covers ./ prefix, empty, bare wildcard, excluded prefix/file, nested dir, literal dir & file
    root = tmp_path / "inc_root"
    (root / "qa_dir").mkdir(parents=True)
    (root / "excluded_dir").mkdir(parents=True)
    (root / "nested_sub").mkdir(parents=True)
    (root / "standalone_test.py").write_text("pass\n", encoding="utf-8")
    (root / "excluded_file.py").write_text("pass\n", encoding="utf-8")
    dirs, files = _extract_test_include_targets(
        root,
        (
            "",
            "/",
            "*.py",
            "./excluded_dir/**",
            "./qa_dir/**",
            "./qa_dir",
            "./nested_sub",
            "excluded_file.py",
            "./standalone_test.py",
        ),
        {str((root / "nested_sub").resolve())},
        ("excluded_dir/**", "excluded_file.py"),
    )
    assert str((root / "qa_dir").resolve()) in dirs
    assert str((root / "standalone_test.py").resolve()) in files
    assert str((root / "excluded_dir").resolve()) not in dirs
    assert str((root / "nested_sub").resolve()) not in dirs
    assert str((root / "excluded_file.py").resolve()) not in files

    # 4. Exercise workspace.exclude directory pruning inside sync_index / reconcile_code_ownership
    prune_repo = tmp_path / "sync_prune_repo"
    prune_eidos = _write_minimal_governed_repo(prune_repo, with_git=False)
    (prune_repo / "src" / "generated_sub").mkdir(parents=True)
    (prune_repo / "src" / "generated_sub" / "auto_gen.py").write_text("X = 1\n", encoding="utf-8")
    (prune_repo / "excluded_pkg").mkdir(parents=True)
    (prune_repo / "excluded_pkg" / "skip.py").write_text("Y = 2\n", encoding="utf-8")
    (prune_eidos / "architecture" / "containers" / "excluded.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-EXCL\n"
        "title: Excluded Container\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: excluded_pkg\n"
        "tier: core\n"
        "domain: DOM-CORE\n"
        "---\n"
        "# Container: Excluded\n",
        encoding="utf-8",
    )
    (prune_eidos / CONFIG_FILENAME).write_text(
        "version: 1\nworkspace:\n  exclude: ['src/generated_sub/**', 'excluded_pkg/**']\n",
        encoding="utf-8",
    )
    prune_idx = ArchitecturalIndex(repo_root=prune_repo, eidos_dir=prune_eidos)
    try:
        sync_index(prune_idx, force=True)
        p_conn = prune_idx._get_connection()
        rels = {r[0] for r in p_conn.execute("SELECT rel_path FROM indexed_files").fetchall()}
        assert "src/app.py" in rels
        assert "src/generated_sub/auto_gen.py" not in rels
        assert "excluded_pkg/skip.py" not in rels
        assert check_index_dirty(prune_idx)[0] is False
    finally:
        prune_idx.close()


def test_repo_config_security_containment_isolation_and_audit_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression suite covering DLT-2026-178 security, isolation, glob, hook, sync, and CLI audit findings."""
    _clear_config_env(monkeypatch)
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.index.sync import sync_index
    from eidos.core.spec.validator import SpecValidator
    from eidos.core.workspace.config import (
        CONFIG_FILENAME,
        DEFAULT_CONFIG,
        init_config_file,
        load_repo_config,
        load_repo_config_with_errors,
        parse_config_yaml_text,
        validate_config_data,
        validate_config_file,
    )
    from eidos.core.workspace.project import (
        _is_dir_excluded_by_patterns,
        discover_nested_subproject_roots,
        is_excluded_by_config,
        is_polyglot_test_file,
    )
    from eidos.vcs.diff import _resolve_base_and_merge_base, classify_changed_files
    from eidos.vcs.drift import detect_drift

    # 1. portal.build.out_dir: POSIX backslash normalization, null-byte/long-segment fail-closed, symlinked config root
    sec_repo = tmp_path / "sec_repo"
    sec_eidos = _write_minimal_governed_repo(sec_repo, with_git=False)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    assert validate_config_data({"version": 1, "portal": {"build": {"out_dir": "site\x00evil"}}}, repo_root=sec_repo)
    assert validate_config_data({"version": 1, "portal": {"build": {"out_dir": "a" * 300}}}, repo_root=sec_repo)
    cfg_norm, errs_norm, _ = parse_config_yaml_text(
        "version: 1\nportal:\n  build:\n    out_dir: docs\\\\portal\n",
        repo_root=sec_repo,
        env={},
    )
    assert errs_norm == []
    assert cfg_norm.portal.build.out_dir == "docs/portal"

    # External symlink at eidos/eidos.yaml is rejected outright without reading or leaking host file contents
    ext_cfg = outside / "shared.yaml"
    ext_cfg.write_text("version: 1\nsecret_token: super_secret_123\ndrift:\n  warn_only: true\n", encoding="utf-8")
    (sec_eidos / CONFIG_FILENAME).symlink_to(ext_cfg)
    sym_errs = validate_config_file(sec_eidos / CONFIG_FILENAME)
    assert any("symbolic link" in e for e in sym_errs)
    assert not any("secret_token" in e for e in sym_errs)
    cfg_sym_res, sym_load_errs = load_repo_config_with_errors(eidos_dir=sec_eidos, repo_root=sec_repo, env={})
    assert any("symbolic link" in e for e in sym_load_errs)
    assert cfg_sym_res.drift.warn_only is False
    # SpecValidator._schema_error_key uses 'eidos/eidos.yaml' (not raw absolute path) for symlinked configs
    val_rep_sym = SpecValidator().validate_directory(sec_eidos)
    assert "eidos/eidos.yaml" in val_rep_sym.schema_errors
    (sec_eidos / CONFIG_FILENAME).unlink()

    # 2. model_mirror_url: malformed IPv6, hostless, @-userinfo, invalid/empty port, query/fragment/params/backslash, redirect guards
    for bad_url in (
        "https://[::1/models",
        "https://:8080/models",
        "https://@mirror.internal/models",
        "https://:@mirror.internal/models",
        "https://mirror.internal:0/models",
        "https://mirror.internal:/models",
        "https://mirror.internal:99999/models",
        "https://mirror.internal:notaport/models",
        "https://mirror.internal/models?k=v#frag",
        "https://mirror.internal/models?",
        "https://mirror.internal/models#",
        "https://mirror.internal/models;param=1",
        "https://evil.com\\foo/models",
        "https://mirror.internal/models\n",
    ):
        errs_u = validate_config_data({"version": 1, "context": {"semantic": {"model_mirror_url": bad_url}}})
        assert errs_u, f"Expected mirror URL validation failure for {bad_url!r}"
    assert (
        validate_config_data(
            {"version": 1, "context": {"semantic": {"model_mirror_url": "HTTPS://mirror.internal/models"}}}
        )
        == []
    )
    from eidos.core.index.semantic import _SafeHTTPSRedirectHandler

    redir_handler = _SafeHTTPSRedirectHandler()
    req_https = urllib.request.Request("https://mirror.internal/model.onnx")
    with pytest.raises(ValueError, match="unsupported URL scheme"):
        redir_handler.redirect_request(req_https, None, 302, "Found", {}, "ftp://evil.internal/model.onnx")
    with pytest.raises(ValueError, match="HTTPS-to-HTTP"):
        redir_handler.redirect_request(req_https, None, 302, "Found", {}, "http://mirror.internal/model.onnx")

    # 3. Non-finite YAML floats (.inf, .nan), float future version (2.0), and bounded brace expansion DoS guard
    for nf_val in (".inf", "-.inf", ".nan"):
        _, nf_errs, _ = parse_config_yaml_text(
            f"version: 1\ncontext:\n  budgets:\n    anchor: {nf_val}\n",
            env={},
        )
        assert any("non-finite" in e for e in nf_errs)
    assert any("Upgrade Eidos" in e for e in validate_config_data({"version": 2.0}))
    from eidos.core.workspace.project import expand_brace_globs

    assert len(expand_brace_globs("{a,b}" * 12)) == 256
    assert any(
        "brace expansion limit" in e
        for e in validate_config_data({"version": 1, "workspace": {"exclude": ["{a,b}" * 10]}})
    )

    # 4. init_config_file refuses broken symlinks (force=False) and unlinks live symlinks instead of overwriting external targets (force=True)
    broken_target = outside / "never_created.yaml"
    (sec_eidos / CONFIG_FILENAME).symlink_to(broken_target)
    with pytest.raises(FileExistsError):
        init_config_file(sec_eidos, force=False)
    assert not broken_target.exists()

    live_ext = outside / "protected_external.yaml"
    live_ext.write_text("KEEP_ME\n", encoding="utf-8")
    (sec_eidos / CONFIG_FILENAME).unlink()
    (sec_eidos / CONFIG_FILENAME).symlink_to(live_ext)
    init_config_file(sec_eidos, force=True)
    assert not (sec_eidos / CONFIG_FILENAME).is_symlink()
    assert live_ext.read_text(encoding="utf-8") == "KEEP_ME\n"
    (sec_eidos / CONFIG_FILENAME).unlink()

    # Directory at eidos/eidos.yaml fails closed in load_repo_config_with_errors, SpecValidator, AND init_config_file
    (sec_eidos / CONFIG_FILENAME).mkdir()
    _, dir_errs = load_repo_config_with_errors(eidos_dir=sec_eidos, repo_root=sec_repo, env={})
    assert any("regular file" in e for e in dir_errs)
    val_rep_dir_explicit = SpecValidator().validate_directory(sec_eidos, repo_config=DEFAULT_CONFIG)
    assert "eidos/eidos.yaml" in val_rep_dir_explicit.schema_errors
    with pytest.raises(IsADirectoryError):
        init_config_file(sec_eidos, force=True)
    assert runner.invoke(app, ["config", "init", "--force", "--path", str(sec_eidos), "--json"]).exit_code == 1
    (sec_eidos / CONFIG_FILENAME).rmdir()

    # 5. Trailing-slash directory globs (including inside braces) & is_polyglot_test_file(abs_path, eidos_dir=...) & non-code filtering
    assert is_excluded_by_config("examples", ["examples/"]) is True
    assert is_excluded_by_config("examples/", ["examples/"]) is True
    assert _is_dir_excluded_by_patterns("examples", ["examples/"]) is True
    assert is_excluded_by_config("generated/foo.py", ["generated/**/"]) is True
    assert is_excluded_by_config("examples/a.py", ["{examples/,fixtures/}"]) is True
    assert is_excluded_by_config("fixtures", ["{examples/,fixtures/}"]) is True
    sub_demo = sec_repo / "examples" / "demo" / "eidos"
    sub_demo.mkdir(parents=True)
    (sub_demo / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-D\ntitle: D\nstatus: active\n---\n# D\n", encoding="utf-8"
    )
    (sec_eidos / CONFIG_FILENAME).write_text(
        "version: 1\nworkspace:\n  subprojects_exclude: ['examples/*/']\n", encoding="utf-8"
    )
    assert discover_nested_subproject_roots(sec_repo) == []

    (sec_eidos / CONFIG_FILENAME).write_text(
        "version: 1\nworkspace:\n  tests:\n    include: ['qa/**']\n    exclude: ['tests/helpers/**']\n",
        encoding="utf-8",
    )
    assert is_polyglot_test_file(sec_repo / "qa" / "spec.py", eidos_dir=sec_eidos) is True
    assert is_polyglot_test_file(sec_repo / "qa" / "README.md", eidos_dir=sec_eidos) is False
    assert is_polyglot_test_file(sec_repo / "tests" / "helpers" / "test_util.py", eidos_dir=sec_eidos) is False
    cls_docs = classify_changed_files(
        ["qa/README.md", "qa/spec.py"],
        repo_root=sec_repo,
        eidos_dir=sec_eidos,
        repo_config=load_repo_config(eidos_dir=sec_eidos, repo_root=sec_repo, env={}),
    )
    assert cls_docs.test_files == ["qa/spec.py"]
    assert "qa/README.md" not in cls_docs.test_files

    # 6. sync_index leading-wildcard, trailing-slash & brace-glob workspace.tests.include, containment, orphan cleanup, and test_binding exclusion
    from eidos.core.index.sync import _extract_test_include_targets
    from eidos.vcs.invariants import _verify_single_invariant

    (outside / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")
    (sec_repo / "escape_link").symlink_to(outside)
    (sec_repo / "qa").mkdir(exist_ok=True)
    (sec_repo / "qa" / "link.e2e.py").symlink_to(outside / "secret.py")
    (sec_repo / "e2e_web").mkdir(exist_ok=True)
    (sec_repo / "e2e_web" / "smoke.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
    inc_dirs, inc_files = _extract_test_include_targets(
        sec_repo,
        ("../outside/**", "../outside/secret.py", "escape_link/**", "escape_link/secret.py", "**/*.e2e.py", "e2e_*/"),
        set(),
        (),
    )
    assert all(Path(p).resolve().is_relative_to(sec_repo.resolve()) for p in (*inc_dirs, *inc_files))
    assert not any(p.endswith("link.e2e.py") for p in inc_files)
    assert any(p.endswith("e2e_web/smoke.py") for p in inc_files)
    assert is_polyglot_test_file("qa/link.e2e.py", repo_root=sec_repo, eidos_dir=sec_eidos) is False
    (sec_repo / "qa" / "link.e2e.py").unlink()
    (sec_repo / "escape_link").unlink()

    (sec_repo / "qa" / "login.e2e.py").write_text(
        'def test_login():\n    """Covers INV-APP-001."""\n    assert True\n',  # eidos:fixture
        encoding="utf-8",
    )
    (sec_repo / "scripts").mkdir(exist_ok=True)
    (sec_repo / "scripts" / "login_e2e.py").write_text("def test_s():\n    assert True\n", encoding="utf-8")
    (sec_repo / "scripts" / "helper.py").write_text("def not_a_test():\n    return 1\n", encoding="utf-8")
    (sec_repo / "e2e").mkdir(exist_ok=True)
    (sec_repo / "e2e" / "checkout.py").write_text("def test_checkout():\n    assert True\n", encoding="utf-8")
    (sec_repo / "tests" / "helpers").mkdir(parents=True, exist_ok=True)
    (sec_repo / "tests" / "helpers" / "test_util.py").write_text(
        "def test_util():\n    assert True\n", encoding="utf-8"
    )
    (sec_eidos / CONFIG_FILENAME).write_text(
        "version: 1\nworkspace:\n  tests:\n    include: ['**/*.e2e.py', '{e2e,qa}/checkout.py', 'e2e_*/', 'scripts/*_e2e.py']\n    exclude: ['tests/helpers/**']\n",
        encoding="utf-8",
    )
    s_idx = ArchitecturalIndex(repo_root=sec_repo, eidos_dir=sec_eidos)
    try:
        sync_index(s_idx, force=True)
        conn = s_idx._get_connection()
        test_rels = {
            r[0] for r in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/test';").fetchall()
        }
        all_indexed = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert "qa/login.e2e.py" in test_rels
        assert "e2e/checkout.py" in test_rels
        assert "e2e_web/smoke.py" in test_rels
        assert "scripts/login_e2e.py" in test_rels
        assert "scripts/helper.py" not in all_indexed
        assert "tests/helpers/test_util.py" not in test_rels

        # Excluding tests/test_app.py (even with simultaneous edit + explicit test_binding) clears coverage & symbol_mappings
        (sec_repo / "tests" / "test_app.py").write_text(
            'from src.app import compute_total\n\n\ndef test_app_invariant():\n    """Verifies INV-APP-001 (edited)."""\n    assert compute_total(1) == 2\n',  # eidos:fixture
            encoding="utf-8",
        )
        (sec_eidos / CONFIG_FILENAME).write_text(
            "version: 1\nworkspace:\n  tests:\n    exclude: ['tests/test_app.py']\n",
            encoding="utf-8",
        )
        sync_index(s_idx, force=False)
        inv_row = conn.execute("SELECT data_json FROM entities WHERE id = 'INV-APP-001';").fetchone()  # eidos:fixture
        assert inv_row is not None and orjson.loads(inv_row[0])["has_test_coverage"] is False
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM symbol_mappings WHERE symbol = 'tests/test_app.py' AND kind = 'test_binding';"
            ).fetchone()[0]
            == 0
        )
        traces_excl = extract_invariants_and_verify(sec_eidos, sec_repo)
        assert all(t.has_test_coverage is False for t in traces_excl)
        inv_fixture_id = "INV-APP-001"  # eidos:fixture
        assert _verify_single_invariant(inv_fixture_id, "../../outside/secret.py::test_x", sec_repo, {}, {}) == []

        # Temporarily excluding src/app.py preserves spec-declared mappings so removing exclusion rediscovers it
        (sec_eidos / CONFIG_FILENAME).write_text(
            "version: 1\nworkspace:\n  exclude: ['src/app.py']\n",
            encoding="utf-8",
        )
        sync_index(s_idx, force=False)
        assert conn.execute("SELECT 1 FROM indexed_files WHERE rel_path = 'src/app.py';").fetchone() is None

        # Removing eidos/eidos.yaml deletes unowned qa/login.e2e.py AND rediscovers src/app.py cleanly without --force
        (sec_eidos / CONFIG_FILENAME).unlink()
        sync_index(s_idx, force=False)
        all_rels = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert "src/app.py" in all_rels
        assert "qa/login.e2e.py" not in all_rels
        assert "e2e/checkout.py" not in all_rels
        assert "e2e_web/smoke.py" not in all_rels
        assert "scripts/login_e2e.py" not in all_rels
        assert "scripts/helper.py" not in all_rels
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM symbol_mappings WHERE symbol = 'qa/login.e2e.py' AND kind = 'test_binding';"
            ).fetchone()[0]
            == 0
        )
    finally:
        s_idx.close()

    # 7. Commit-range isolation: uncommitted working-tree eidos.yaml never leaks into --base/--head runs,
    #    and invalid --head eidos.yaml with drift.warn_only: true + symlink out_dir exits 1!
    iso_repo = tmp_path / "iso_repo"
    iso_eidos = _write_minimal_governed_repo(iso_repo, with_git=True)
    sub_e = iso_repo / "sub" / "eidos"
    sub_e.mkdir(parents=True)
    (sub_e / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-S\ntitle: S\nstatus: active\n---\n# S\n", encoding="utf-8"
    )
    (iso_repo / "sub" / "worker.py").write_text("X = 1\n", encoding="utf-8")
    _git(iso_repo, "add", ".")
    _git(iso_repo, "commit", "-m", "add sub")
    _git(iso_repo, "branch", "develop")
    _git(iso_repo, "checkout", "-b", "feat")
    (iso_repo / "src" / "app.py").write_text(
        '"""App."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 10\n', encoding="utf-8"
    )
    (iso_repo / "sub" / "worker.py").write_text("X = 2\n", encoding="utf-8")
    _git(iso_repo, "add", ".")
    _git(iso_repo, "commit", "-m", "feat edit")

    # Write uncommitted working-tree eidos/eidos.yaml (HEAD still has none!)
    (iso_eidos / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  base_ref: develop\nworkspace:\n  subprojects_exclude: ['sub/**']\n",
        encoding="utf-8",
    )
    resolved_base, _, _ = _resolve_base_and_merge_base(
        iso_repo, None, "HEAD", repo_config=DEFAULT_CONFIG, eidos_dir=iso_eidos
    )
    assert resolved_base == "main"
    dr_iso = detect_drift(iso_repo, base_ref="main", head_ref="HEAD", eidos_dir=iso_eidos, uncommitted=False)
    assert "sub/worker.py" not in dr_iso.classification.code_files
    (iso_eidos / CONFIG_FILENAME).unlink()

    # Commit nested symlink nested/out_link -> outside + drift.warn_only: true on branch evil_outlink, then checkout clean main!
    _git(iso_repo, "checkout", "-b", "evil_outlink")
    (iso_repo / "nested").mkdir(exist_ok=True)
    (iso_repo / "nested" / "out_link").symlink_to(outside)
    (iso_eidos / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  warn_only: true\nportal:\n  build:\n    out_dir: nested/out_link/site\n",
        encoding="utf-8",
    )
    _git(iso_repo, "add", "nested/out_link", "eidos/eidos.yaml")
    _git(iso_repo, "commit", "-m", "commit bad symlink out_dir with warn_only")
    _git(iso_repo, "checkout", "main")
    assert not (iso_repo / "nested" / "out_link").exists()
    assert not (iso_eidos / CONFIG_FILENAME).exists()
    res_sym_drift = runner.invoke(
        app, ["drift", "--base", "main", "--head", "evil_outlink", "--path", str(iso_eidos), "--json"]
    )
    assert res_sym_drift.exit_code == 1
    assert orjson.loads(res_sym_drift.stdout)["is_clean"] is False
    # GitResolutionError also fails closed (exit 1) when --head has symlink-invalid out_dir + warn_only: true
    res_sym_giterr = runner.invoke(
        app, ["drift", "--base", "nonexistent-ref-xyz", "--head", "evil_outlink", "--path", str(iso_eidos), "--json"]
    )
    assert res_sym_giterr.exit_code == 1

    # Direct unit tests for snapshot symlink-extraction & head-tree symlink guards
    import io as _io
    import tarfile as _tarfile

    from eidos.vcs.snapshot import _head_tree_has_symlink, _load_head_commit_config, _safe_extract_member

    assert _head_tree_has_symlink(iso_repo, "evil_outlink", "", "") is False
    assert _head_tree_has_symlink(iso_repo, "nonexistent-ref-xyz", "", "nested/out_link") is False
    _git(iso_repo, "checkout", "-b", "bad_cfg_branch")
    (iso_eidos / CONFIG_FILENAME).write_text("version: 1\nunknown_head_key: 1\n", encoding="utf-8")
    _git(iso_repo, "add", "eidos/eidos.yaml")
    _git(iso_repo, "commit", "-m", "commit invalid eidos.yaml")
    _git(iso_repo, "checkout", "main")
    assert _load_head_commit_config(iso_repo, iso_repo, "eidos", "bad_cfg_branch") == DEFAULT_CONFIG
    # Invalid HEAD eidos.yaml still preserves valid EIDOS_* env overrides in _load_head_commit_config
    monkeypatch.setenv("EIDOS_DRIFT_BASE_REF", "develop")
    assert _load_head_commit_config(iso_repo, iso_repo, "eidos", "bad_cfg_branch").drift.base_ref == "develop"
    monkeypatch.delenv("EIDOS_DRIFT_BASE_REF")

    # Committed Git symlink at eidos/eidos.yaml with YAML payload in target is rejected (never grants warn_only=True)
    _git(iso_repo, "checkout", "-b", "symlink_cfg_branch")
    (iso_eidos / CONFIG_FILENAME).symlink_to("version: 1\ndrift:\n  warn_only: true\n")
    _git(iso_repo, "add", "eidos/eidos.yaml")
    _git(iso_repo, "commit", "-m", "commit symlink eidos.yaml with yaml target")
    _git(iso_repo, "checkout", "main")
    assert _load_head_commit_config(iso_repo, iso_repo, "eidos", "symlink_cfg_branch").drift.warn_only is False

    # Unrelated root symlink named 'site' does NOT discard valid HEAD eidos.yaml when portal.build.out_dir is omitted
    _git(iso_repo, "checkout", "-b", "root_site_symlink_branch")
    (iso_repo / "docs_real").mkdir(exist_ok=True)
    (iso_repo / "docs_real" / "index.md").write_text("# docs\n", encoding="utf-8")
    (iso_repo / "site").symlink_to("docs_real")
    (iso_eidos / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  base_ref: develop\n  strict: true\n", encoding="utf-8"
    )
    _git(iso_repo, "add", "docs_real", "site", "eidos/eidos.yaml")
    _git(iso_repo, "commit", "-m", "commit valid config alongside unrelated root site symlink")
    _git(iso_repo, "checkout", "main")
    site_sym_cfg = _load_head_commit_config(iso_repo, iso_repo, "eidos", "root_site_symlink_branch")
    assert site_sym_cfg.drift.base_ref == "develop"
    assert site_sym_cfg.drift.strict is True

    # Commit-range detect_drift ignores uncommitted working-tree .gitattributes & nested eidos/ subprojects
    (iso_repo / ".gitattributes").write_text("src/app.py linguist-generated\n", encoding="utf-8")
    dr_wt_attr = detect_drift(iso_repo, base_ref="main", head_ref="feat", eidos_dir=iso_eidos, uncommitted=False)
    assert "src/app.py" in dr_wt_attr.classification.code_files
    (iso_repo / ".gitattributes").unlink()

    snap_unit = tmp_path / "snap_unit"
    snap_unit.mkdir()
    buf = _io.BytesIO()
    with _tarfile.open(fileobj=buf, mode="w") as tw:
        ti_hard = _tarfile.TarInfo("hard_esc")
        ti_hard.type = _tarfile.LNKTYPE
        ti_hard.linkname = "../../outside"
        tw.addfile(ti_hard)
        ti_badname = _tarfile.TarInfo("../escape_sym")
        ti_badname.type = _tarfile.SYMTYPE
        ti_badname.linkname = "/etc/passwd"
        tw.addfile(ti_badname)
        ti_symparent = _tarfile.TarInfo("p_link/child_sym")
        ti_symparent.type = _tarfile.SYMTYPE
        ti_symparent.linkname = "/etc/passwd"
        tw.addfile(ti_symparent)
    (snap_unit / "p_link").symlink_to(outside)
    buf.seek(0)
    with _tarfile.open(fileobj=buf, mode="r") as tr:
        for bad_member in tr.getmembers():
            with pytest.raises(_tarfile.TarError):
                _safe_extract_member(tr, bad_member, snap_unit, snap_unit.resolve())

    # 8. Single-commit non-main branch fallback to uncommitted mode honors working-tree drift.warn_only consistently
    fb_repo = tmp_path / "fb_repo"
    fb_eidos = _write_minimal_governed_repo(fb_repo, with_git=True)
    _git(fb_repo, "branch", "-m", "topic")
    (fb_repo / "src" / "app.py").write_text(
        '"""App."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 1\n\n\ndef extra_fn() -> int:\n    return 2\n',
        encoding="utf-8",
    )
    (fb_eidos / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    res_fb_default = runner.invoke(app, ["drift", "--path", str(fb_eidos), "--json"])
    res_fb_uncomm = runner.invoke(app, ["drift", "--uncommitted", "--path", str(fb_eidos), "--json"])
    assert res_fb_default.exit_code == 0
    assert res_fb_uncomm.exit_code == 0

    # 9. Monorepo sub-project setup for read-only CLI invalid-config & doctor checks
    mono = tmp_path / "mono_cfg"
    mono.mkdir()
    _git(mono, "init")
    _git(mono, "config", "user.email", "t@example.com")
    _git(mono, "config", "user.name", "T")
    sub_pkg = mono / "packages" / "svc"
    sub_eidos = _write_minimal_governed_repo(sub_pkg, with_git=False)
    (sub_eidos / CONFIG_FILENAME).write_text("version: 1\n", encoding="utf-8")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "init mono")
    (sub_eidos / CONFIG_FILENAME).write_text("version: 1\ninvalid_sub_key: true\n", encoding="utf-8")

    # 10. Read-only CLI commands fail closed on invalid eidos/eidos.yaml, portal build starter preserves CWD out_dir,
    #     and config schema Rich output includes 'version' without duplicated enum lists
    for bad_cmd in (
        ["index", "status", "--path", str(sub_eidos), "--json"],
        ["index", "health", "--path", str(sub_eidos), "--json"],
        ["index", "blast-radius", "CMP-APP", "--path", str(sub_eidos), "--json"],
        ["index", "find-symbol", "compute_total", "--path", str(sub_eidos), "--json"],
        ["memory", "list", "--path", str(sub_eidos), "--json"],
        ["memory", "show", "MEM-ANY", "--path", str(sub_eidos), "--json"],
        ["memory", "verify", "MEM-ANY", "--path", str(sub_eidos), "--json"],
        ["memory", "archive", "MEM-ANY", "--path", str(sub_eidos), "--json"],
        ["memory", "promote", "MEM-ANY", "--to", "policy", "--spec-id", "POL-1", "--path", str(sub_eidos), "--json"],
        ["delta", "conflicts", "--path", str(sub_eidos), "--json"],
        ["delta", "audit", "DLT-ANY", "--path", str(sub_eidos), "--json"],
        ["spec", "discover", "--path", str(sub_pkg), "--json"],
    ):
        r_bad = runner.invoke(app, bad_cmd)
        assert r_bad.exit_code == 1, f"Expected exit 1 for {bad_cmd}"

    # Starter eidos/eidos.yaml ('version: 1' only) keeps default portal build out_dir = Path('site')
    (sub_eidos / CONFIG_FILENAME).write_text("version: 1\n", encoding="utf-8")
    built_dirs: list[Path] = []
    import eidos.cli.portal_commands as _portal_mod

    monkeypatch.setattr(
        _portal_mod,
        "build_static_portal",
        lambda eidos_dir, output_dir, single_file=False: built_dirs.append(Path(output_dir)) or Path(output_dir),
    )
    assert runner.invoke(app, ["portal", "build", "--path", str(sub_eidos)]).exit_code == 0
    assert built_dirs[-1] == Path("site")

    # config schema Rich output includes top-level 'version' and does not duplicate enum(...) values
    res_schema_rich = runner.invoke(app, ["config", "schema"])
    assert res_schema_rich.exit_code == 0
    assert "version" in res_schema_rich.stdout
    assert "enum(error | warn | off) (error, warn, off)" not in res_schema_rich.stdout

    # eidos doctor surfaces OUTDATED badge (exit code 1) when an installed skill in .claude/skills/eidos/ is stale
    (sub_eidos / CONFIG_FILENAME).write_text(
        "version: 1\ndoctor:\n  updates_check: false\n",
        encoding="utf-8",
    )
    claude_skill_md = mono / ".claude" / "skills" / "eidos" / "SKILL.md"
    claude_skill_md.parent.mkdir(parents=True, exist_ok=True)
    claude_skill_md.write_text(
        '---\nname: eidos\ndescription: Eidos skill\nmetadata:\n  version: "0.0.1"\n---\n# Eidos\n',
        encoding="utf-8",
    )
    res_doc_outdated = runner.invoke(app, ["doctor", "--path", str(sub_eidos)])
    assert res_doc_outdated.exit_code == 1
    assert "OUTDATED" in res_doc_outdated.stdout


def test_context_index_and_remote_embed_config_schema_validation_and_env_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE for context.index.* and context.semantic.remote_embed_*."""
    _clear_config_env(monkeypatch)
    ws = tmp_path / "remote_cfg_ws"
    eidos_dir = ws / "eidos"
    eidos_dir.mkdir(parents=True)

    # 1. Backward compatibility: version: 1 YAML without context.index or remote_embed_* keeps safe defaults
    cfg_min, errs_min, src_min = parse_config_yaml_text("version: 1\ncontext:\n  default_tier: anchor\n", env={})
    assert errs_min == []
    assert cfg_min.context.index.remote_url is None
    assert cfg_min.context.index.repo_id is None
    assert cfg_min.context.index.token_env == "EIDOS_INDEX_REMOTE_TOKEN"
    assert cfg_min.context.index.encoding == "zstd"
    assert cfg_min.context.index.auto_seed is False
    assert cfg_min.context.semantic.remote_embed_url is None
    assert cfg_min.context.semantic.remote_embed_docs is False
    for k in (
        "context.index.remote_url",
        "context.index.repo_id",
        "context.index.token_env",
        "context.index.encoding",
        "context.index.auto_seed",
        "context.semantic.remote_embed_url",
        "context.semantic.remote_embed_docs",
    ):
        assert src_min[k] == "default"

    # 2. Closed schema additionalProperties: false on context.index and context.semantic
    assert validate_config_data({"version": 1, "context": {"index": {"unknown_key": 1}}})
    assert validate_config_data({"version": 1, "context": {"semantic": {"unknown_key": 1}}})

    # 3. URL validation for context.index.remote_url and context.semantic.remote_embed_url
    valid_urls = (
        None,
        "https://index.example.com",
        "http://127.0.0.1:8081",
        "https://index.example.com:8443/v1/embed",
        "HTTPS://[::1]:8082/v1/embed",
    )
    bad_urls: tuple[Any, ...] = (
        "",
        "   ",
        "file:///etc/passwd",
        "ftp://index.example.com",
        "https://user:secret@index.example.com",
        "https://@index.example.com",
        "https://index.example.com?foo=bar",
        "https://index.example.com#frag",
        "https://index.example.com;param=1",
        "https://index.example.com\\path",
        "https://index.example.com/has space",
        "https://index.example.com\n",
        "https://index.example.com\x00",
        "https://index.example.com\x80",
        "https://index.example.com\x85",
        "https://index.example.com:0",
        "https://index.example.com:99999",
        "https://index.example.com:",
        "https://",
        123,
        True,
    )
    for good in valid_urls:
        assert validate_config_data({"version": 1, "context": {"index": {"remote_url": good}}}) == []
        assert validate_config_data({"version": 1, "context": {"semantic": {"remote_embed_url": good}}}) == []
    for bad in bad_urls:
        assert validate_config_data({"version": 1, "context": {"index": {"remote_url": bad}}}), f"remote_url={bad!r}"
        assert validate_config_data({"version": 1, "context": {"semantic": {"remote_embed_url": bad}}}), (
            f"remote_embed_url={bad!r}"
        )

    # 4. repo_id validation (nullable positive int 1..9007199254740991)
    for good_id in (None, 1, 42, 9_007_199_254_740_991):
        assert validate_config_data({"version": 1, "context": {"index": {"repo_id": good_id}}}) == []
    for bad_id in (0, -1, 1.5, True, False, "42", 9_007_199_254_740_992):
        assert validate_config_data({"version": 1, "context": {"index": {"repo_id": bad_id}}}), f"repo_id={bad_id!r}"

    # 5. token_env validation (strict ^[A-Z_][A-Z0-9_]*$, rejecting trailing newline/lowercase/leading digit/null)
    for good_env in ("EIDOS_INDEX_REMOTE_TOKEN", "_CUSTOM_TOKEN_1", "A", "MY_TOKEN_2027"):
        assert validate_config_data({"version": 1, "context": {"index": {"token_env": good_env}}}) == []
    for bad_env in (
        "",
        None,
        123,
        "eidos_token",
        "1TOKEN",
        "EIDOS-TOKEN",
        "EIDOS TOKEN",
        "EIDOS_TOKEN\n",
        " EIDOS_TOKEN ",
        "EIDOS_TOKEN\x00",
        "EIDOS.TOKEN",
    ):
        assert validate_config_data({"version": 1, "context": {"index": {"token_env": bad_env}}}), (
            f"token_env={bad_env!r}"
        )

    # 6. encoding, auto_seed, and remote_embed_docs validation
    for good_enc in ("zstd", "gzip"):
        assert validate_config_data({"version": 1, "context": {"index": {"encoding": good_enc}}}) == []
    for bad_enc in ("brotli", "ZSTD", "", None, 1):
        assert validate_config_data({"version": 1, "context": {"index": {"encoding": bad_enc}}})
    for bad_bool in ("true", 1, 0, None):
        assert validate_config_data({"version": 1, "context": {"index": {"auto_seed": bad_bool}}})
        assert validate_config_data({"version": 1, "context": {"semantic": {"remote_embed_docs": bad_bool}}})

    # 7. Full YAML file loading + EIDOS_* env precedence + blank env fallback + fail-closed invalid env
    cfg_path = eidos_dir / CONFIG_FILENAME
    cfg_path.write_text(
        "version: 1\n"
        "context:\n"
        "  index:\n"
        "    remote_url: https://index.example.com\n"
        "    repo_id: 42\n"
        "    token_env: CUSTOM_REMOTE_TOKEN\n"
        "    encoding: gzip\n"
        "    auto_seed: true\n"
        "  semantic:\n"
        "    remote_embed_url: https://index.example.com/v1/embed\n"
        "    remote_embed_docs: true\n",
        encoding="utf-8",
    )
    loaded, _, src_file = load_repo_config_with_sources(eidos_dir=eidos_dir, repo_root=ws, env={})
    assert loaded.context.index.remote_url == "https://index.example.com"
    assert loaded.context.index.repo_id == 42
    assert loaded.context.index.token_env == "CUSTOM_REMOTE_TOKEN"
    assert loaded.context.index.encoding == "gzip"
    assert loaded.context.index.auto_seed is True
    assert loaded.context.semantic.remote_embed_url == "https://index.example.com/v1/embed"
    assert loaded.context.semantic.remote_embed_docs is True
    for k in (
        "context.index.remote_url",
        "context.index.repo_id",
        "context.index.token_env",
        "context.index.encoding",
        "context.index.auto_seed",
        "context.semantic.remote_embed_url",
        "context.semantic.remote_embed_docs",
    ):
        assert src_file[k] == "file"

    env_overrides = {
        "EIDOS_INDEX_REMOTE_URL": "  http://127.0.0.1:8081  ",
        "EIDOS_INDEX_REMOTE_REPO_ID": "007",
        "EIDOS_INDEX_AUTO_SEED": "off",
        "EIDOS_SEMANTIC_MIRROR_URL": "  https://mirror.internal/harrier  ",
        "EIDOS_SEMANTIC_REMOTE_EMBED_URL": "  http://127.0.0.1:8082/v1/embed  ",
        "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "off",
    }
    env_cfg, _, src_env = load_repo_config_with_sources(eidos_dir=eidos_dir, repo_root=ws, env=env_overrides)
    assert env_cfg.context.index.remote_url == "http://127.0.0.1:8081"
    assert env_cfg.context.index.repo_id == 7
    assert env_cfg.context.index.auto_seed is False
    assert env_cfg.context.semantic.model_mirror_url == "https://mirror.internal/harrier"
    assert env_cfg.context.semantic.remote_embed_url == "http://127.0.0.1:8082/v1/embed"
    assert env_cfg.context.semantic.remote_embed_docs is False
    for k in (
        "context.index.remote_url",
        "context.index.repo_id",
        "context.index.auto_seed",
        "context.semantic.model_mirror_url",
        "context.semantic.remote_embed_url",
        "context.semantic.remote_embed_docs",
    ):
        assert src_env[k] == "env"

    # EIDOS_INDEX_AUTO_SEED truthy override beats default/YAML false
    for truthy_val in ("1", "true", "YES", "on"):
        cfg_true, _, src_true = parse_config_yaml_text(
            "version: 1\ncontext:\n  index:\n    auto_seed: false\n",
            env={"EIDOS_INDEX_AUTO_SEED": truthy_val},
        )
        assert cfg_true.context.index.auto_seed is True
        assert src_true["context.index.auto_seed"] == "env"
    for falsy_val in ("0", "false", "NO", "off"):
        cfg_false, _, src_false = parse_config_yaml_text(
            "version: 1\ncontext:\n  index:\n    auto_seed: true\n",
            env={"EIDOS_INDEX_AUTO_SEED": falsy_val},
        )
        assert cfg_false.context.index.auto_seed is False
        assert src_false["context.index.auto_seed"] == "env"

    # Pure space/tab blank env vars are ignored and preserve file values
    blank_env_cfg, _, src_blank = load_repo_config_with_sources(
        eidos_dir=eidos_dir,
        repo_root=ws,
        env={
            "EIDOS_INDEX_REMOTE_URL": "   ",
            "EIDOS_INDEX_REMOTE_REPO_ID": "",
            "EIDOS_INDEX_AUTO_SEED": " \t ",
            "EIDOS_SEMANTIC_MIRROR_URL": " \t ",
            "EIDOS_SEMANTIC_REMOTE_EMBED_URL": "\t",
            "EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": " ",
        },
    )
    assert blank_env_cfg.context.index.remote_url == "https://index.example.com"
    assert blank_env_cfg.context.index.repo_id == 42
    assert blank_env_cfg.context.index.auto_seed is True
    assert blank_env_cfg.context.semantic.remote_embed_url == "https://index.example.com/v1/embed"
    assert blank_env_cfg.context.semantic.remote_embed_docs is True
    assert src_blank["context.index.remote_url"] == "file"
    assert src_blank["context.index.auto_seed"] == "file"

    # Fail-closed on invalid env values (including 0, negative, huge digit DoS string, credential URL,
    # invalid EIDOS_INDEX_AUTO_SEED, and trailing/raw control chars on all URL env vars before stripping)
    url_control_char_bad_envs: list[dict[str, str]] = []
    for url_var in ("EIDOS_INDEX_REMOTE_URL", "EIDOS_SEMANTIC_MIRROR_URL", "EIDOS_SEMANTIC_REMOTE_EMBED_URL"):
        for bad_val in (
            "https://index.example.com\n",
            "https://index.example.com\r",
            "https://index.example.com\r\n",
            "https://index.example.com\t",
            "https://index.example.com\x00",
            "https://index.example.com\x7f",
            "https://index.example.com\x85",
            "https://index.example.com\x9f",
            "\n",
            "\r\n",
            "\x85",
        ):
            url_control_char_bad_envs.append({url_var: bad_val})

    for bad_env_map in (
        {"EIDOS_INDEX_REMOTE_URL": "https://user:pass@index.example.com"},
        {"EIDOS_INDEX_REMOTE_URL": "https://user:SUPERSECRET@index.example.com?q=1"},
        {"EIDOS_INDEX_REMOTE_URL": "https://user:SUPERSECRET@[::1/bad"},
        {"EIDOS_INDEX_REMOTE_URL": "https://index.example.com?q=1"},
        {"EIDOS_INDEX_REMOTE_URL": "file:///tmp/index.db"},
        {"EIDOS_INDEX_REMOTE_REPO_ID": "0"},
        {"EIDOS_INDEX_REMOTE_REPO_ID": "-5"},
        {"EIDOS_INDEX_REMOTE_REPO_ID": "abc"},
        {"EIDOS_INDEX_REMOTE_REPO_ID": "9007199254740992"},
        {"EIDOS_INDEX_REMOTE_REPO_ID": "9" * 5000},
        {"EIDOS_INDEX_AUTO_SEED": "maybe"},
        {"EIDOS_INDEX_AUTO_SEED": "2"},
        {"EIDOS_SEMANTIC_REMOTE_EMBED_URL": "https://user:pass@embed.internal/v1/embed"},
        {"EIDOS_SEMANTIC_REMOTE_EMBED_URL": "https://embed.internal/v1/embed#frag"},
        {"EIDOS_SEMANTIC_REMOTE_EMBED_DOCS": "maybe"},
        *url_control_char_bad_envs,
    ):
        with pytest.raises(ConfigValidationError) as exc_info:
            load_repo_config(eidos_dir=eidos_dir, repo_root=ws, env=bad_env_map)
        assert "SUPERSECRET" not in str(exc_info.value)

    # Zero-config (no eidos.yaml) fast path MUST still fail closed on control-char-only URL env vars
    no_file_ws = tmp_path / "no_file_ctrl_ws"
    no_file_eidos = no_file_ws / "eidos"
    no_file_eidos.mkdir(parents=True)
    for url_var in ("EIDOS_INDEX_REMOTE_URL", "EIDOS_SEMANTIC_MIRROR_URL", "EIDOS_SEMANTIC_REMOTE_EMBED_URL"):
        for ctrl_only in ("\n", "\r\n", "\x85", "https://index.example.com\r\n"):
            with pytest.raises(ConfigValidationError):
                load_repo_config(eidos_dir=no_file_eidos, repo_root=no_file_ws, env={url_var: ctrl_only})
        # Pure space/tab blank still takes zero-config default cleanly
        assert load_repo_config(eidos_dir=no_file_eidos, repo_root=no_file_ws, env={url_var: " \t "}) == DEFAULT_CONFIG

    # 8. Schema introspection exposes all 7 keys and 5 new env vars (17 total)
    info = get_config_schema_info()
    assert len(info["env_vars"]) == 17
    keys_by_name = {row["key"]: row for row in info["keys"]}
    assert keys_by_name["context.index.remote_url"]["default"] is None
    assert keys_by_name["context.index.remote_url"]["env_vars"] == ["EIDOS_INDEX_REMOTE_URL"]
    assert keys_by_name["context.index.repo_id"]["default"] is None
    assert keys_by_name["context.index.repo_id"]["env_vars"] == ["EIDOS_INDEX_REMOTE_REPO_ID"]
    assert keys_by_name["context.index.token_env"]["default"] == "EIDOS_INDEX_REMOTE_TOKEN"
    assert keys_by_name["context.index.encoding"]["default"] == "zstd"
    assert keys_by_name["context.index.encoding"]["enum"] == ["zstd", "gzip"]
    assert keys_by_name["context.index.auto_seed"]["default"] is False
    assert keys_by_name["context.index.auto_seed"]["env_vars"] == ["EIDOS_INDEX_AUTO_SEED"]
    assert keys_by_name["context.semantic.remote_embed_url"]["default"] is None
    assert keys_by_name["context.semantic.remote_embed_url"]["env_vars"] == ["EIDOS_SEMANTIC_REMOTE_EMBED_URL"]
    assert keys_by_name["context.semantic.remote_embed_docs"]["default"] is False
    assert keys_by_name["context.semantic.remote_embed_docs"]["env_vars"] == ["EIDOS_SEMANTIC_REMOTE_EMBED_DOCS"]
