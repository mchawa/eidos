"""Tests for first-class HCL (OpenTofu/Terraform/Vault) and dual-mode YAML structural extraction & drift detection (DLT-2026-242)."""

from __future__ import annotations

import ast
import sqlite3
import subprocess
from pathlib import Path

from eidos.core.index.ast.iac import (
    IAC_CONFIG_EXTS,
    IAC_CONFIG_SYMBOL_KINDS,
    STRUCTURAL_CONFIG_EXTS,
    YAML_CONFIG_EXTS,
    _compact_ws,
    _is_iac_config_symbol_kind,
    extract_iac_config_symbols,
)
from eidos.core.index.ast.indexer import (
    AST_DIFF_EXTS,
    boundary_symbol_map,
    diff_public_symbols,
    has_structural_changes,
    public_symbol_map,
)
from eidos.core.index.ast.lexers import _SUPPORTED_SG_LANGS
from eidos.core.index.graph.fts_query import find_symbol_in_db, generate_repo_map_from_db
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.traversal import resolve_symbol_or_path_in_db
from eidos.core.index.sync.code_graph import (
    _CODE_EXTS,
    build_module_to_file_map,
    restore_code_mappings,
)
from eidos.core.index.sync.dirty import check_index_dirty
from eidos.core.workspace.config import (
    DEFAULT_CONFIG,
    load_repo_config,
    load_repo_config_with_sources,
)
from eidos.core.workspace.config_validation import validate_config_data
from eidos.vcs.diff import (
    _discover_leaf_config_source_patterns,
    _is_leaf_config_source_pattern,
    classify_changed_files,
)
from eidos.vcs.drift import detect_drift
from eidos.vcs.structural import (
    _clean_symbol_name,
    _filter_sibling_relocated_symbols,
    _SpecDiffInspector,
    _SymbolMapCache,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_git_repo(root: Path) -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@eidos.dev")
    _git(root, "config", "user.name", "Eidos Test")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _seed_minimal_eidos_project(root: Path) -> Path:
    """Create a minimal valid Eidos workspace with HCL, Vault, GitLab CI, K8s, Helm, and Python files."""
    eidos_dir = root / "eidos"
    _write(
        eidos_dir / "architecture" / "containers" / "platform.adoc",
        "---\n"
        "id: CNT-PLATFORM\n"
        "type: tech/container\n"
        "title: Platform Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: OpenTofu / Kubernetes / Python\n"
        "source_path: src\n"
        "---\n"
        "= Platform Container\n\n"
        "Owns infrastructure, Kubernetes manifests, CI pipelines, and application code.\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "infra.adoc",
        "---\n"
        "id: CMP-INFRA\n"
        "type: tech/component\n"
        "title: Infrastructure & CI Component\n"
        "status: active\n"
        "container: CNT-PLATFORM\n"
        "source_path:\n"
        "  - infra/main.tf\n"
        "  - vault/policy.hcl\n"
        "  - .gitlab-ci.yml\n"
        "  - .gitlab/ci/*.yml\n"
        "---\n"
        "= Infrastructure & CI Component\n\n"
        "Manages `module.vpc`, `resource.aws_s3_bucket.logs`, `removed.aws_s3_bucket.old[0]`, "
        "`path:secret/data/*`, `path:pki/issue/*`, `build:docker`, and `deploy:prod`.\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "k8s.adoc",
        "---\n"
        "id: CMP-K8S\n"
        "type: tech/component\n"
        "title: Kubernetes & Helm Component\n"
        "status: active\n"
        "container: CNT-PLATFORM\n"
        "source_path:\n"
        "  - k8s/deploy.yaml\n"
        "  - charts/\n"
        "---\n"
        "= Kubernetes & Helm Component\n\n"
        "Deploys `Deployment.api-server`, `Service.api-svc`, and Helm values (`replicaCount`, `image`).\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "app.adoc",
        "---\n"
        "id: CMP-APP\n"
        "type: tech/component\n"
        "title: Application Component\n"
        "status: active\n"
        "container: CNT-PLATFORM\n"
        "source_path:\n"
        "  - src/app.py\n"
        "---\n"
        "= Application Component\n\n"
        "Exposes `run_service`.\n",
    )
    _write(
        root / "infra" / "main.tf",
        'resource "aws_s3_bucket" "logs" {\n'
        '  bucket = "app-logs"\n'
        "}\n\n"
        'module "vpc" {\n'
        '  source = "./modules/vpc"\n'
        '  cidr   = "10.0.0.0/16"\n'
        "}\n\n"
        "removed {\n"
        "  from = aws_s3_bucket.old[0]\n"
        "  lifecycle {\n"
        "    destroy = false\n"
        "  }\n"
        "}\n",
    )
    _write(
        root / "vault" / "policy.hcl",
        'path "secret/data/*" {\n'
        '  capabilities = ["read", "create"]\n'
        "}\n\n"
        'path "pki/issue/*" {\n'
        '  capabilities = ["update"]\n'
        "}\n",
    )
    _write(
        root / ".gitlab-ci.yml",
        "stages:\n"
        "  - build\n"
        "  - deploy\n\n"
        "build:docker:\n"
        "  stage: build\n"
        "  image: docker:27\n"
        "  script:\n"
        "    - docker build .\n",
    )
    _write(
        root / ".gitlab" / "ci" / "deploy.yml",
        "deploy:prod:\n  stage: deploy\n  script:\n    - ./deploy.sh\n",
    )
    _write(
        root / "k8s" / "deploy.yaml",
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        "  name: api-server\n"
        "  namespace: prod\n"
        "spec:\n"
        "  replicas: 2\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: api-svc, namespace: prod}\n"
        "spec:\n"
        "  type: ClusterIP\n",
    )
    _write(
        root / "charts" / "api" / "values.yaml",
        "replicaCount: 2\nimage:\n  repository: ghcr.io/org/api\n  tag: v1.0.0\n",
    )
    _write(
        root / "src" / "app.py",
        "def run_service() -> int:\n    return 200\n",
    )
    return eidos_dir


def test_inv_ast_iac_config_extraction(tmp_path: Path) -> None:
    """Verify INV-AST-IAC-CONFIG-EXTRACTION across HCL/YAML extraction, chokepoint, sync, FTS, backfill, and repo-map."""
    # 1. Chokepoint, LOC cap, and disjointness guardrails
    assert "hcl" in _SUPPORTED_SG_LANGS
    assert "yaml" in _SUPPORTED_SG_LANGS

    iac_src_path = REPO_ROOT / "src" / "eidos" / "core" / "index" / "ast" / "iac.py"
    iac_source = iac_src_path.read_text(encoding="utf-8")
    assert len(iac_source.splitlines()) < 1200
    tree = ast.parse(iac_source)
    direct_sgroot_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "SgRoot")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "SgRoot")
        )
    ]
    assert direct_sgroot_calls == [], "ast/iac.py must route exclusively through parse_sg_root"

    assert frozenset({".tf", ".tofu", ".hcl"}) == IAC_CONFIG_EXTS
    assert frozenset({".yaml", ".yml"}) == YAML_CONFIG_EXTS
    assert STRUCTURAL_CONFIG_EXTS == (IAC_CONFIG_EXTS | YAML_CONFIG_EXTS)
    assert STRUCTURAL_CONFIG_EXTS.isdisjoint(AST_DIFF_EXTS)
    assert STRUCTURAL_CONFIG_EXTS.isdisjoint(_CODE_EXTS)
    assert _is_iac_config_symbol_kind("hcl_module") is True
    assert _is_iac_config_symbol_kind("function") is False
    assert _is_iac_config_symbol_kind(None) is False
    assert _compact_ws("a   " + "x" * 260, max_len=240).endswith("...")

    # 2. Comprehensive HCL (.tf, .tofu, .hcl) extraction
    hcl_src = (
        "# Top-level OpenTofu/Terraform & Vault declarations\n"
        'resource "aws_s3_bucket" "logs" {\n'
        '  bucket = "app-logs"\n'
        "}\n\n"
        'data "aws_caller_identity" "current" {}\n\n'
        'ephemeral "aws_secretsmanager_secret_version" "db" {\n'
        '  secret_id = "prod/db"\n'
        "}\n\n"
        'module "vpc" {\n'
        '  source = "./modules/vpc"\n'
        "}\n\n"
        'variable "region" {\n'
        "  type = string\n"
        '  default = "us-east-1"\n'
        "}\n\n"
        'output "vpc_id" {\n'
        "  value = module.vpc.id\n"
        "}\n\n"
        'provider "aws" {\n'
        "  region = var.region\n"
        "}\n\n"
        'provider "aws" {\n'
        '  alias  = "west"\n'
        '  region = "us-west-2"\n'
        "}\n\n"
        'check "health" {\n'
        "  assert {\n"
        "    condition = true\n"
        "  }\n"
        "}\n\n"
        "removed {\n"
        "  from = aws_s3_bucket.old[0]\n"
        "  lifecycle { destroy = false }\n"
        "}\n\n"
        "moved {\n"
        "  from = aws_s3_bucket.a\n"
        "  to   = aws_s3_bucket.b\n"
        "}\n\n"
        "import {\n"
        "  to = aws_iam_role.admin\n"
        '  id = "admin"\n'
        "}\n\n"
        'path "secret/data/*" {\n'
        '  capabilities = ["update", "read", "create", "read"]\n'
        "}\n"
    )
    for ext in (".tf", ".tofu", ".hcl"):
        syms = extract_iac_config_symbols(f"infra/all{ext}", content=hcl_src)
        by_name = {s.name: s for s in syms}
        assert set(by_name.keys()) == {
            "resource.aws_s3_bucket.logs",
            "data.aws_caller_identity.current",
            "ephemeral.aws_secretsmanager_secret_version.db",
            "module.vpc",
            "variable.region",
            "output.vpc_id",
            "provider.aws",
            "provider.aws.west",
            "check.health",
            "removed.aws_s3_bucket.old[0]",
            "moved.aws_s3_bucket.a->aws_s3_bucket.b",
            "import.aws_iam_role.admin",
            "path:secret/data/*",
        }
        assert by_name["resource.aws_s3_bucket.logs"].kind == "hcl_resource"
        assert by_name["data.aws_caller_identity.current"].kind == "hcl_data"
        assert by_name["ephemeral.aws_secretsmanager_secret_version.db"].kind == "hcl_ephemeral"
        assert by_name["module.vpc"].kind == "hcl_module"
        assert by_name["module.vpc"].signature == "source=./modules/vpc"
        assert by_name["variable.region"].kind == "hcl_variable"
        assert by_name["variable.region"].signature == "type=string"
        assert by_name["output.vpc_id"].kind == "hcl_output"
        assert by_name["provider.aws"].kind == "hcl_provider"
        assert by_name["provider.aws.west"].kind == "hcl_provider"
        assert by_name["check.health"].kind == "hcl_check"
        assert by_name["removed.aws_s3_bucket.old[0]"].kind == "hcl_removed"
        assert by_name["moved.aws_s3_bucket.a->aws_s3_bucket.b"].kind == "hcl_moved"
        assert by_name["import.aws_iam_role.admin"].kind == "hcl_import"
        assert by_name["path:secret/data/*"].kind == "vault_policy_path"
        assert by_name["path:secret/data/*"].signature == "capabilities=[create,read,update]"
        assert all(s.is_public and s.is_boundary_export and s.kind in IAC_CONFIG_SYMBOL_KINDS for s in syms)

    # Edge cases: missing file, unsupported extension, empty/whitespace, disk read
    assert extract_iac_config_symbols(tmp_path / "missing.tf") == []
    assert extract_iac_config_symbols("foo.py", content="x = 1\n") == []
    assert extract_iac_config_symbols("empty.tf", content="   \n# just comment\n") == []
    disk_tf = _write(tmp_path / "disk.tofu", 'output "ok" {\n  value = 1\n}\n')
    disk_syms = extract_iac_config_symbols(disk_tf)
    assert [(s.kind, s.name) for s in disk_syms] == [("hcl_output", "output.ok")]

    # 3. Dual-mode YAML extraction: K8s (block & flow metadata), GitLab CI, GitHub Actions, Helm values vs templates, symlinks
    k8s_multi = (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        "  name: api-server\n"
        "  namespace: prod\n"
        "spec:\n"
        "  replicas: 3\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: api-svc}\n"
        "spec:\n"
        "  type: ClusterIP\n"
    )
    k8s_syms = extract_iac_config_symbols("k8s/stack.yaml", content=k8s_multi)
    assert [(s.kind, s.name, s.signature) for s in k8s_syms] == [
        ("k8s_resource", "Deployment.api-server", "apiVersion=apps/v1,namespace=prod"),
        ("k8s_resource", "Service.api-svc", "apiVersion=v1"),
    ]
    assert all(s.is_public and s.is_boundary_export for s in k8s_syms)

    # GitLab CI: nested id_tokens: changes parent key signature; merge key << skipped; null scalar ignored
    gitlab_old = (
        ".defaults: &defaults\n"
        "  image: python:3.12\n\n"
        "build:docker:\n"
        "  <<: *defaults\n"
        "  stage: build\n"
        "  script:\n"
        "    - echo hello\n"
        "empty_val: null\n"
    )
    gitlab_script_edit = gitlab_old.replace("echo hello", "echo world")
    gitlab_with_oidc = gitlab_old.replace(
        "  stage: build\n",
        "  stage: build\n  id_tokens:\n    VAULT_ID_TOKEN:\n      aud: https://vault.example\n",
    )
    gl_syms = {s.name: s for s in extract_iac_config_symbols(".gitlab-ci.yml", content=gitlab_old)}
    assert "<<" not in gl_syms
    assert gl_syms["build:docker"].kind == "config_key"
    assert gl_syms["build:docker"].signature == "keys=[script,stage]"
    assert gl_syms["empty_val"].signature == ""
    assert has_structural_changes(gitlab_old, gitlab_script_edit, ".gitlab-ci.yml") == (False, [])
    changed_gl, reasons_gl = has_structural_changes(gitlab_old, gitlab_with_oidc, ".gitlab-ci.yml")
    assert changed_gl is True
    assert any("build:docker" in r for r in reasons_gl)

    # GitHub Actions: preserves ${{ ... }} expressions and detects added job under jobs:
    gha_old = (
        "name: CI\non: [push]\njobs:\n  test:\n    if: ${{ github.event_name == 'push' }}\n    runs-on: ubuntu-latest\n"
    )
    gha_new = gha_old + "  deploy:\n    runs-on: ubuntu-latest\n"
    gha_syms = {s.name: s for s in extract_iac_config_symbols(".github/workflows/ci.yml", content=gha_old)}
    assert gha_syms["jobs"].signature == "keys=[test]"
    gha_changed, gha_reasons = has_structural_changes(gha_old, gha_new, ".github/workflows/ci.yml")
    assert gha_changed is True
    assert any("jobs" in r for r in gha_reasons)

    # Helm Go templates, malformed YAML, and bare scalar / symlink target strings gracefully return []
    helm_tmpl_block = (
        "{{- if .Values.enabled }}\n"
        "apiVersion: v1\n"
        "kind: ConfigMap\n"
        "metadata:\n"
        "  name: {{ .Release.Name }}-cfg\n"
        "{{- end }}\n"
    )
    helm_tmpl_inline = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {{ .Release.Name }}\n"
    assert extract_iac_config_symbols("charts/api/templates/cm.yaml", content=helm_tmpl_block) == []
    assert extract_iac_config_symbols("charts/api/templates/cm.yaml", content=helm_tmpl_inline) == []
    assert extract_iac_config_symbols("broken.yaml", content="a: [1, 2\n") == []
    assert extract_iac_config_symbols("symlink.yaml", content="../shared/base.yaml") == []

    # 4. Index sync, symbol_mappings, FTS, traversal, repo-map exclusion, backfill, and ownership reconciliation
    ws = tmp_path / "ws"
    eidos_dir = _seed_minimal_eidos_project(ws)
    idx = ArchitecturalIndex(repo_root=ws, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Check ast_iac_config_indexed marker
        marker_row = conn.execute("SELECT value FROM metadata WHERE key = 'ast_iac_config_indexed'").fetchone()
        assert marker_row is not None and marker_row["value"] == "1"

        # Check code_symbols persisted for HCL, Vault, dot-file .gitlab-ci.yml, dot-dir .gitlab/ci/deploy.yml, K8s
        sym_rows = conn.execute("SELECT file_path, symbol, kind FROM code_symbols").fetchall()
        sym_triples = {(r["file_path"], r["symbol"], r["kind"]) for r in sym_rows}
        assert ("infra/main.tf", "module.vpc", "hcl_module") in sym_triples
        assert ("infra/main.tf", "removed.aws_s3_bucket.old[0]", "hcl_removed") in sym_triples
        assert ("vault/policy.hcl", "path:secret/data/*", "vault_policy_path") in sym_triples
        assert (".gitlab-ci.yml", "build:docker", "config_key") in sym_triples
        assert (".gitlab/ci/deploy.yml", "deploy:prod", "config_key") in sym_triples
        assert ("k8s/deploy.yaml", "Deployment.api-server", "k8s_resource") in sym_triples
        assert ("k8s/deploy.yaml", "Service.api-svc", "k8s_resource") in sym_triples
        # Coarse directory `charts/` without drift.structural_globs does NOT index charts/api/values.yaml
        assert not any(r["file_path"] == "charts/api/values.yaml" for r in sym_rows)

        # Check source_path symbol_mappings
        mapped_files = {
            (r["entity_id"], r["symbol"])
            for r in conn.execute("SELECT entity_id, symbol FROM symbol_mappings WHERE kind = 'source_path'")
        }
        assert ("CMP-INFRA", "infra/main.tf") in mapped_files
        assert ("CMP-INFRA", "vault/policy.hcl") in mapped_files
        assert ("CMP-INFRA", ".gitlab-ci.yml") in mapped_files
        assert ("CMP-INFRA", ".gitlab/ci/deploy.yml") in mapped_files
        assert ("CMP-K8S", "k8s/deploy.yaml") in mapped_files

        # Check specs_fts projection, find_symbol_in_db, resolve_symbol_or_path_in_db
        fts_infra = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CMP-INFRA'").fetchone()["symbols"]
        assert "module.vpc" in fts_infra
        assert "path:secret/data/*" in fts_infra
        assert "build:docker" in fts_infra

        found_mod = find_symbol_in_db(conn, "module.vpc")
        assert any(item["symbol"] == "module.vpc" and item["entity_id"] == "CMP-INFRA" for item in found_mod)
        resolved = resolve_symbol_or_path_in_db(conn, "Deployment.api-server")
        assert resolved and resolved[0]["entity_id"] == "CMP-K8S"
        resolved_vault = resolve_symbol_or_path_in_db(conn, "path:secret/data/*")
        assert resolved_vault and resolved_vault[0]["entity_id"] == "CMP-INFRA"

        # Check generate_repo_map_from_db excludes IAC_CONFIG_SYMBOL_KINDS and emits no empty file headers
        repo_map = generate_repo_map_from_db(conn, max_tokens=2000)
        assert "run_service" in repo_map
        assert "infra/main.tf" not in repo_map
        assert "vault/policy.hcl" not in repo_map
        assert ".gitlab-ci.yml" not in repo_map
        assert "k8s/deploy.yaml" not in repo_map

        # Verify restore_code_mappings preserves .tf and .yaml mappings
        conn.execute("DELETE FROM symbol_mappings WHERE entity_id = 'CMP-INFRA' AND kind = 'source_path'")
        restore_code_mappings(conn, "CMP-INFRA")
        restored = {
            r["symbol"]
            for r in conn.execute(
                "SELECT symbol FROM symbol_mappings WHERE entity_id = 'CMP-INFRA' AND kind = 'source_path'"
            )
        }
        assert {"infra/main.tf", "vault/policy.hcl", ".gitlab-ci.yml", ".gitlab/ci/deploy.yml"} <= restored

        # Verify non-destructive ast_iac_config_indexed backfill preserves spec_embeddings
        conn.execute(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) "
            "VALUES ('CMP-INFRA', 'abc123', 'test-model', ?)",
            (sqlite3.Binary(b"\x00\x00\x80?\x00\x00\x00@"),),
        )
        conn.execute("DELETE FROM metadata WHERE key = 'ast_iac_config_indexed'")
        conn.execute("DELETE FROM code_symbols WHERE file_path = 'infra/main.tf'")
        conn.commit()

        is_dirty, _, _ = check_index_dirty(idx)
        assert is_dirty is True
        idx.sync(force=False)
        conn = idx._get_connection()
        assert (
            conn.execute("SELECT value FROM metadata WHERE key = 'ast_iac_config_indexed'").fetchone()["value"] == "1"
        )
        assert (
            conn.execute(
                "SELECT 1 FROM code_symbols WHERE file_path = 'infra/main.tf' AND symbol = 'module.vpc'"
            ).fetchone()
            is not None
        )
        emb = conn.execute("SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-INFRA'").fetchone()
        assert emb is not None and emb["content_sha256"] == "abc123"

        # Verify reconcile_code_ownership re-indexes newly opted-in YAML when eidos.yaml adds drift.structural_globs
        _write(
            eidos_dir / "eidos.yaml",
            'version: 1\ndrift:\n  structural_globs:\n    - "charts/**/values.yaml"\n',
        )
        is_dirty_after_cfg, _, _ = check_index_dirty(idx)
        assert is_dirty_after_cfg is True
        idx.sync(force=False)
        conn = idx._get_connection()
        chart_syms = {
            r["symbol"]
            for r in conn.execute("SELECT symbol FROM code_symbols WHERE file_path = 'charts/api/values.yaml'")
        }
        assert {"replicaCount", "image"} <= chart_syms
    finally:
        idx.close()

    # Verify .tf does not shadow .ts in build_module_to_file_map
    mod_map = build_module_to_file_map(["src/shared.tf", "src/shared.ts"])
    assert mod_map["src/shared"] == "src/shared.ts"


def test_inv_drift_iac_config_structural(tmp_path: Path) -> None:
    """Verify INV-DRIFT-IAC-CONFIG-STRUCTURAL across config, diff classification, anchoring, stale removal, and Git drift."""
    # 1. Config schema, defaults, provenance, and 256-expansion brace-glob DoS guard
    assert DEFAULT_CONFIG.drift.structural_globs == ()
    assert DEFAULT_CONFIG.to_dict()["drift"]["structural_globs"] == []

    assert (
        validate_config_data(
            {"version": 1, "drift": {"structural_globs": ["charts/**/values.yaml", ".gitlab/ci/*.yml"]}}
        )
        == []
    )
    assert validate_config_data({"version": 1, "drift": {"structural_globs": "not-a-list"}})
    dos_errors = validate_config_data(
        {
            "version": 1,
            "drift": {"structural_globs": ["{a,b}/{c,d}/{e,f}/{g,h}/{i,j}/{k,l}/{m,n}/{o,p}/{q,r}.yaml"]},
        }
    )
    assert dos_errors and any("structural_globs" in err for err in dos_errors)

    cfg_ws = tmp_path / "cfg_ws"
    _write(
        cfg_ws / "eidos" / "eidos.yaml",
        'version: 1\ndrift:\n  structural_globs:\n    - "charts/**/values.yaml"\n',
    )
    loaded_cfg, _cfg_path, sources = load_repo_config_with_sources(cfg_ws / "eidos")
    assert loaded_cfg.drift.structural_globs == ("charts/**/values.yaml",)
    assert sources["drift.structural_globs"] == "file"

    # 2. Leaf-YAML pattern helper and classify_changed_files scoping
    assert _is_leaf_config_source_pattern("k8s/deploy.yaml") is True
    assert _is_leaf_config_source_pattern(".gitlab/ci/*.yml") is True
    assert _is_leaf_config_source_pattern("charts/**/values.yaml") is True
    assert _is_leaf_config_source_pattern("k8s/") is False
    assert _is_leaf_config_source_pattern("assets/schemas") is False
    assert _is_leaf_config_source_pattern("src/**") is False
    assert _is_leaf_config_source_pattern("infra/*.tf") is False

    cfg_with_globs = load_repo_config(cfg_ws / "eidos")
    classified = classify_changed_files(
        [
            "infra/main.tf",
            "infra/net.tofu",
            "vault/policy.hcl",
            "tests/fixtures/sample.tf",
            "charts/api/values.yaml",
            "k8s/deploy.yaml",
            "random/config.yaml",
            "pnpm-lock.yaml",
            "eidos/eidos.yaml",
            "docs/values.yaml",
        ],
        repo_config=cfg_with_globs,
        owned_yaml_patterns=("k8s/deploy.yaml",),
    )
    assert {"infra/main.tf", "infra/net.tofu", "vault/policy.hcl", "charts/api/values.yaml", "k8s/deploy.yaml"} <= set(
        classified.code_files
    )
    assert "tests/fixtures/sample.tf" in classified.other_files
    assert "random/config.yaml" in classified.other_files
    assert "pnpm-lock.yaml" in classified.other_files
    assert "eidos/eidos.yaml" in classified.other_files
    assert "docs/values.yaml" in classified.doc_files

    # Even with wildcard structural_globs, lockfiles, eidos/**, docs/**, and drift.ignore_paths stay excluded
    _write(
        cfg_ws / "eidos" / "eidos.yaml",
        'version: 1\ndrift:\n  structural_globs:\n    - "**/*.yaml"\n    - "**/*.yml"\n  ignore_paths:\n    - "ignored/**"\n',
    )
    wide_cfg = load_repo_config(cfg_ws / "eidos")
    wide_cls = classify_changed_files(
        ["pnpm-lock.yaml", "eidos/eidos.yaml", "docs/guide.yaml", "ignored/app.yaml", "app/config.yaml"],
        repo_config=wide_cfg,
    )
    assert "app/config.yaml" in wide_cls.code_files
    assert "pnpm-lock.yaml" in wide_cls.other_files
    assert "eidos/eidos.yaml" in wide_cls.other_files
    assert "docs/guide.yaml" in wide_cls.doc_files
    assert "ignored/app.yaml" in wide_cls.other_files

    # 3. public_symbol_map, boundary_symbol_map, overload-strip exemptions, anchoring, stale-symbol checks, LOC caps
    for rel in ("src/eidos/core/index/ast/iac.py", "src/eidos/vcs/structural.py", "src/eidos/vcs/drift_stages.py"):
        assert len((REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()) < 1200

    tf_txt = 'module "vpc" {\n  source = "./vpc"\n}\n'
    pub_map = public_symbol_map(tf_txt, "infra/main.tf")
    bnd_map = boundary_symbol_map(tf_txt, "infra/main.tf")
    assert ("hcl_module", "", "module.vpc") in pub_map
    assert ("hcl_module", "", "module.vpc") in bnd_map

    vault_old = (
        'path "secret/data/*" {\n  capabilities = ["read"]\n}\npath "pki/issue/*" {\n  capabilities = ["update"]\n}\n'
    )
    vault_new = 'path "pki/issue/*" {\n  capabilities = ["update"]\n}\n'
    vdiff = diff_public_symbols(vault_old, vault_new, "vault/policy.hcl")
    assert vdiff.removed == [("vault_policy_path", "", "path:secret/data/*")]
    assert _clean_symbol_name(vdiff, ("vault_policy_path", "", "path:secret/data/*")) == "path:secret/data/*"
    assert _clean_symbol_name(vdiff, ("config_key", "", "build:docker")) == "build:docker"
    assert (
        _clean_symbol_name(vdiff, ("hcl_removed", "", "removed.aws_s3_bucket.old[0]")) == "removed.aws_s3_bucket.old[0]"
    )

    vault_cache = _SymbolMapCache(
        {
            "vault/policy.hcl": (vault_old, vault_new),
            "vault/sibling.hcl": (vault_new, vault_new),
        }
    )
    rem_after_filter = _filter_sibling_relocated_symbols(
        ["path:secret/data/*"],
        cf="vault/policy.hcl",
        cid="CMP-INFRA",
        all_comp_mappings=[
            ("vault/policy.hcl", "CMP-INFRA", "eidos/architecture/components/infra.adoc"),
            ("vault/sibling.hcl", "CMP-INFRA", "eidos/architecture/components/infra.adoc"),
        ],
        smap=vault_cache,
    )
    assert rem_after_filter == ["path:secret/data/*"]

    spec_versions = {
        "spec_hyphen.adoc": (
            "---\nid: CMP-X\n---\nOld line.\n",
            "---\nid: CMP-X\n---\nOld line.\nUses build-system for packaging.\n",
        ),
        "spec_build.adoc": (
            "---\nid: CMP-X\n---\nOld line.\n",
            "---\nid: CMP-X\n---\nOld line.\nDefines `build` stage in pipeline.\n",
        ),
        "spec_vault.adoc": (
            "---\nid: CMP-X\n---\nOld line.\n",
            "---\nid: CMP-X\n---\nOld line.\nManages `path:secret/data/*`.\n",
        ),
        "spec_stale_vault.adoc": (None, "---\nid: CMP-X\n---\nManages `path:secret/data/*` and `path:pki/issue/*`.\n"),
        "spec_clean_vault.adoc": (None, "---\nid: CMP-X\n---\nManages `path:pki/issue/*` only.\n"),
        "spec_stale_removed.adoc": (None, "---\nid: CMP-X\n---\nTracks `removed.aws_s3_bucket.old[0]` migration.\n"),
        "spec_stale_ci.adoc": (None, "---\nid: CMP-X\n---\nRuns `build:docker` and `build:binary`.\n"),
    }
    inspector = _SpecDiffInspector(tmp_path, None, "HEAD", True, versions_fn=lambda s: spec_versions[s])
    # Short YAML key must NOT false-anchor on hyphenated compound `build-system`
    assert inspector.is_anchored("spec_hyphen.adoc", "ci.yml", ["build"]) is False
    assert inspector.is_anchored("spec_build.adoc", "ci.yml", ["build"]) is True
    assert inspector.is_anchored("spec_vault.adoc", "vault/policy.hcl", ["path:secret/data/*"]) is True
    assert inspector.has_stale_removed_symbols("spec_stale_vault.adoc", ["path:secret/data/*"]) is True
    assert inspector.has_stale_removed_symbols("spec_clean_vault.adoc", ["path:secret/data/*"]) is False
    assert inspector.has_stale_removed_symbols("spec_stale_removed.adoc", ["removed.aws_s3_bucket.old[0]"]) is True
    assert inspector.has_stale_removed_symbols("spec_stale_ci.adoc", ["build:docker"]) is True

    # Verify _SymbolMapCache handles STRUCTURAL_CONFIG_EXTS cleanly
    cache = _SymbolMapCache({"infra/main.tf": (tf_txt, tf_txt + 'output "x" { value = 1 }\n')})
    assert cache.supports("infra/main.tf") is True
    assert cache.diff("infra/main.tf").added == [("hcl_output", "", "output.x")]
    assert ("hcl_output", "", "output.x") in cache.get_boundary("infra/main.tf", 1)

    # 4. End-to-end Git detect_drift scenarios (uncommitted + --base/--head snapshot isolation)
    repo = tmp_path / "git_repo"
    eidos_dir = _seed_minimal_eidos_project(repo)
    _write(
        eidos_dir / "eidos.yaml",
        'version: 1\ndrift:\n  structural_globs:\n    - "charts/**/values.yaml"\n',
    )
    # Confirm _discover_leaf_config_source_patterns picks up only explicit leaf YAML patterns (not charts/)
    discovered = _discover_leaf_config_source_patterns(eidos_dir)
    assert {".gitlab-ci.yml", ".gitlab/ci/*.yml", "k8s/deploy.yaml"} <= set(discovered)
    assert "charts/" not in discovered

    _init_git_repo(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    c1 = _git(repo, "rev-parse", "HEAD")

    # 4a. Scalar/comment/script-only edits stay body-only -> is_clean=True
    _write(
        repo / "infra" / "main.tf",
        (repo / "infra" / "main.tf").read_text(encoding="utf-8").replace("10.0.0.0/16", "10.1.0.0/16")
        + "\n# benign comment\n",
    )
    _write(
        repo / ".gitlab-ci.yml",
        (repo / ".gitlab-ci.yml").read_text(encoding="utf-8").replace("docker build .", "docker build --pull ."),
    )
    body_report = detect_drift(repo, uncommitted=True)
    assert body_report.is_clean is True
    assert "infra/main.tf" in body_report.body_only_code_files
    assert ".gitlab-ci.yml" in body_report.body_only_code_files

    # 4b. Structural HCL module addition + GitLab CI id_tokens: addition without spec update -> drift!
    _write(
        repo / "infra" / "main.tf",
        (repo / "infra" / "main.tf").read_text(encoding="utf-8") + '\nmodule "kms" {\n  source = "./modules/kms"\n}\n',
    )
    _write(
        repo / ".gitlab-ci.yml",
        (repo / ".gitlab-ci.yml")
        .read_text(encoding="utf-8")
        .replace(
            "  stage: build\n",
            "  stage: build\n  id_tokens:\n    VAULT_ID_TOKEN:\n      aud: https://vault.example\n",
        ),
    )
    drift_report = detect_drift(repo, uncommitted=True)
    assert drift_report.is_clean is False
    assert drift_report.drift_detected is True
    assert "infra/main.tf" in drift_report.structural_code_files
    assert ".gitlab-ci.yml" in drift_report.structural_code_files
    assert "CMP-INFRA" in drift_report.touched_components

    # 4c. 1-hop container spec update without anchoring new boundary symbol -> rejected as trivially covered
    plat_path = eidos_dir / "architecture" / "containers" / "platform.adoc"
    plat_orig = plat_path.read_text(encoding="utf-8")
    _write(plat_path, plat_orig + "\nGeneral platform notes updated without naming the new module.\n")
    unanchored_report = detect_drift(repo, uncommitted=True)
    assert unanchored_report.is_clean is False
    assert any(item["file"] == "infra/main.tf" for item in unanchored_report.trivially_covered_files)

    # Restore platform.adoc and anchor in owning CMP-INFRA -> clean!
    _write(plat_path, plat_orig)
    infra_spec = eidos_dir / "architecture" / "components" / "infra.adoc"
    infra_orig = infra_spec.read_text(encoding="utf-8")
    _write(
        infra_spec,
        infra_orig + "\nAdds `module.kms` and OIDC `id_tokens` on `build:docker`.\n",
    )
    clean_report = detect_drift(repo, uncommitted=True)
    assert clean_report.is_clean is True

    # 4d. Removing Vault path:secret/data/* while leaving it documented in CMP-INFRA -> stale_removed_symbol!
    _write(
        repo / "vault" / "policy.hcl",
        'path "pki/issue/*" {\n  capabilities = ["update"]\n}\n',
    )
    stale_report = detect_drift(repo, uncommitted=True)
    assert stale_report.is_clean is False
    assert any(
        item["file"] == "vault/policy.hcl" and item.get("rule") == "stale_removed_symbol"
        for item in stale_report.trivially_covered_files
    )

    # Removing stale reference from CMP-INFRA clears drift
    _write(
        infra_spec,
        infra_spec.read_text(encoding="utf-8").replace("`path:secret/data/*`, ", ""),
    )
    cleared_report = detect_drift(repo, uncommitted=True)
    assert cleared_report.is_clean is True

    # 4e. Commit-range --base/--head snapshot isolation for drift.structural_globs and owned YAML patterns
    _git(repo, "checkout", "--", ".")
    # Commit c2: modify an unowned YAML file `ops/extra.yaml` (not in committed structural_globs) AND add key in charts/api/values.yaml (in committed structural_globs)
    _write(repo / "ops" / "extra.yaml", "enabled: true\n")
    _write(
        repo / "charts" / "api" / "values.yaml",
        (repo / "charts" / "api" / "values.yaml").read_text(encoding="utf-8") + "ingress:\n  enabled: true\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chart ingress key and unowned ops yaml")
    c2 = _git(repo, "rev-parse", "HEAD")

    # Dirty working-tree eidos.yaml tries to widen structural_globs to ops/*.yaml AND remove charts/**/values.yaml
    _write(
        eidos_dir / "eidos.yaml",
        'version: 1\ndrift:\n  structural_globs:\n    - "ops/*.yaml"\n',
    )
    range_report = detect_drift(repo, base_ref=c1, head_ref=c2)
    assert range_report.is_clean is False
    # Evaluated strictly against c2's committed eidos.yaml:
    assert "charts/api/values.yaml" in range_report.structural_code_files
    assert "ops/extra.yaml" not in range_report.structural_code_files
    assert "ops/extra.yaml" not in range_report.body_only_code_files


def test_iac_config_adversarial_regressions(tmp_path: Path) -> None:
    """Regression suite covering adversarial diff review edge cases (DLT-2026-242)."""
    # 1. Evicting stale YAML symbols & mappings when removed from drift.structural_globs,
    #    and keeping coarse-directory YAML unmapped across restore_code_mappings + dotfiles in allowed dot-dirs
    ws = tmp_path / "evict_ws"
    eidos_dir = _seed_minimal_eidos_project(ws)
    _write(ws / ".gitlab" / "ci" / ".common.yml", ".shared_job:\n  stage: test\n")
    _write(eidos_dir / "eidos.yaml", 'version: 1\ndrift:\n  structural_globs:\n    - "charts/**/values.yaml"\n')

    idx = ArchitecturalIndex(repo_root=ws, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        assert (
            conn.execute(
                "SELECT 1 FROM code_symbols WHERE file_path = 'charts/api/values.yaml' AND symbol = 'replicaCount'"
            ).fetchone()
            is not None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM code_symbols WHERE file_path = '.gitlab/ci/.common.yml' AND symbol = '.shared_job'"
            ).fetchone()
            is not None
        )

        # Remove structural_globs -> incremental sync MUST evict stale YAML code_symbols and source_path mapping
        _write(eidos_dir / "eidos.yaml", "version: 1\ndrift:\n  structural_globs: []\n")
        idx.sync(force=False)
        conn = idx._get_connection()
        assert conn.execute("SELECT 1 FROM code_symbols WHERE file_path = 'charts/api/values.yaml'").fetchone() is None
        assert (
            conn.execute(
                "SELECT 1 FROM symbol_mappings WHERE symbol = 'charts/api/values.yaml' AND kind = 'source_path'"
            ).fetchone()
            is None
        )

        # Edit prose in CMP-K8S (coarse source_path: charts/) -> restore_code_mappings must NOT fabricate charts/api/values.yaml
        k8s_spec = eidos_dir / "architecture" / "components" / "k8s.adoc"
        _write(k8s_spec, k8s_spec.read_text(encoding="utf-8") + "\nUpdated K8s deployment prose.\n")
        idx.sync(force=False)
        conn = idx._get_connection()
        assert (
            conn.execute(
                "SELECT 1 FROM symbol_mappings WHERE symbol = 'charts/api/values.yaml' AND kind = 'source_path'"
            ).fetchone()
            is None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM symbol_mappings WHERE symbol = 'k8s/deploy.yaml' AND kind = 'source_path'"
            ).fetchone()
            is not None
        )
    finally:
        idx.close()

    # 2. Symlinked eidos/architecture/components pointing outside repo_root is rejected by _discover_leaf_config_source_patterns
    ext_dir = tmp_path / "external_specs"
    _write(
        ext_dir / "evil.adoc",
        "---\nid: CMP-EVIL\ntype: tech/component\nstatus: active\nsource_path: ['secrets/*.yaml']\n---\n= Evil\n",
    )
    sym_repo = tmp_path / "sym_repo"
    (sym_repo / "eidos" / "architecture").mkdir(parents=True)
    (sym_repo / "eidos" / "architecture" / "components").symlink_to(ext_dir)
    assert _discover_leaf_config_source_patterns(sym_repo / "eidos", repo_root=sym_repo) == ()

    # 3. Right-hand regex boundaries (: / * [ and unbackticked hyphen prose)
    spec_versions = {
        "spec_colon_sib.adoc": (None, "---\nid: CMP-X\n---\nRuns `build:docker:prod` only.\n"),
        "spec_build_colon.adoc": ("---\nid: CMP-X\n---\nOld.\n", "---\nid: CMP-X\n---\nOld.\nRuns `build:docker`.\n"),
        "spec_vault_glob.adoc": (None, "---\nid: CMP-X\n---\nGrants `path:secret/data/**`.\n"),
        "spec_tf_idx.adoc": (None, "---\nid: CMP-X\n---\nUses `removed.aws_s3_bucket.old[0]`.\n"),
        "spec_prose_hyphen.adoc": (None, "---\nid: CMP-X\n---\nSupports read-only mode.\n"),
        "spec_tick_hyphen.adoc": (None, "---\nid: CMP-X\n---\nConfigures `read-only` flag.\n"),
    }
    inspector = _SpecDiffInspector(tmp_path, None, "HEAD", True, versions_fn=lambda s: spec_versions[s])
    assert inspector.has_stale_removed_symbols("spec_colon_sib.adoc", ["build:docker"]) is False
    assert inspector.is_anchored("spec_build_colon.adoc", "ci.yml", ["build"]) is False
    assert inspector.has_stale_removed_symbols("spec_vault_glob.adoc", ["path:secret/data/*"]) is False
    assert inspector.has_stale_removed_symbols("spec_tf_idx.adoc", ["removed.aws_s3_bucket.old"]) is False
    assert inspector.has_stale_removed_symbols("spec_prose_hyphen.adoc", ["read-only"]) is False
    assert inspector.has_stale_removed_symbols("spec_tick_hyphen.adoc", ["read-only"]) is True

    # 4. Mixed-extension brace globs, coarse owned_yaml_patterns rejection, case-insensitive lockfile, owned test-dir .tf
    brace_repo = tmp_path / "brace_repo"
    _write(
        brace_repo / "eidos" / "architecture" / "components" / "mix.adoc",
        "---\nid: CMP-MIX\ntype: tech/component\nstatus: active\nsource_path:\n  - 'src/**/*.{py,yaml}'\n---\n= Mix\n",
    )
    brace_pats = _discover_leaf_config_source_patterns(brace_repo / "eidos", repo_root=brace_repo)
    assert "src/**/*.yaml" in brace_pats
    assert "src/**/*.py" not in brace_pats

    cls_direct = classify_changed_files(
        ["charts/api/values.yaml", "Pnpm-Lock.yaml", "tests/fixtures/owned.tf", "src/cfg.yaml"],
        owned_yaml_patterns=("charts/", "tests/fixtures/owned.tf", "src/**/*.{py,yaml}"),
    )
    assert "charts/api/values.yaml" in cls_direct.other_files
    assert "Pnpm-Lock.yaml" in cls_direct.other_files
    assert "tests/fixtures/owned.tf" in cls_direct.code_files
    assert "src/cfg.yaml" in cls_direct.code_files

    # 5. Multi-doc K8s duplicate names across namespaces: zero key-shift & clean #2 stripping
    k8s_dup_old = (
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app-cfg\n  namespace: prod\n---\n"
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app-cfg\n  namespace: staging\n"
    )
    k8s_dup_edit_prod = k8s_dup_old.replace(
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app-cfg\n  namespace: prod",
        "apiVersion: v2\nkind: ConfigMap\nmetadata:\n  name: app-cfg\n  namespace: prod",
    )
    dup_edit_diff = diff_public_symbols(k8s_dup_old, k8s_dup_edit_prod, "k8s/cm.yaml")
    assert len(dup_edit_diff.changed) == 1
    assert not dup_edit_diff.added and not dup_edit_diff.removed

    k8s_dup_del_staging = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app-cfg\n  namespace: prod\n"
    dup_del_diff = diff_public_symbols(k8s_dup_old, k8s_dup_del_staging, "k8s/cm.yaml")
    assert len(dup_del_diff.removed) == 1
    assert not dup_del_diff.changed
    assert _clean_symbol_name(dup_del_diff, dup_del_diff.removed[0]) == "ConfigMap.app-cfg"

    # 6. HCL comment-only edit inside multiline variable.type, YAML block_scalar, Windows file_path, and remaining HCL blocks
    hcl_var_old = 'variable "cfg" {\n  type = object({\n    # old comment\n    name = string\n  })\n}\n'
    hcl_var_new = hcl_var_old.replace("# old comment", "# updated comment")
    assert has_structural_changes(hcl_var_old, hcl_var_new, "infra/vars.tf") == (False, [])

    k8s_block_scalar = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: |-\n    my-cm\n"
    assert not any(
        s.kind == "k8s_resource" for s in extract_iac_config_symbols("k8s/bs.yaml", content=k8s_block_scalar)
    )

    win_syms = extract_iac_config_symbols(r"infra\sub\main.tf", content='output "id" {\n  value = 1\n}\n')
    assert win_syms and win_syms[0].file_path == "infra/sub/main.tf"

    hcl_extra_old = 'provider "aws" {\n  alias = "east"\n}\n'
    hcl_extra_new = (
        hcl_extra_old
        + "moved {\n  from = aws_s3_bucket.a\n  to = aws_s3_bucket.b\n}\n"
        + 'import {\n  to = aws_iam_role.r\n  id = "r"\n}\n'
        + 'check "c" {\n  assert { condition = true }\n}\n'
        + 'ephemeral "aws_secret" "s" {}\n'
    )
    extra_diff = diff_public_symbols(hcl_extra_old, hcl_extra_new, "infra/extra.tofu")
    added_names = {k[2] for k in extra_diff.added}
    assert {
        "moved.aws_s3_bucket.a->aws_s3_bucket.b",
        "import.aws_iam_role.r",
        "check.c",
        "ephemeral.aws_secret.s",
    } <= added_names
