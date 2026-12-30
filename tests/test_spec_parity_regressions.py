"""Consolidated regression tests for spec validation, public surface, import boundaries, Mermaid, and contract parity."""

from __future__ import annotations

import ast
import os
import time
from pathlib import Path

import pytest

import eidos.core.index.graph.storage as storage_mod
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.sync import sync_index
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.contracts.cli import (
    _extract_python_cli_model,
    _is_typer_registrar_function,
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.contracts.parity import ContractParityValidator, _strip_route_query_string
from eidos.core.spec.contracts.schema import (
    _match_triple_or_raw_quote_end,
    check_forward_and_reverse_symbols,
    iter_markdown_section_rows,
    iter_section_lines_with_auth_column,
    split_markdown_table_cells,
    strip_c_comments,
    verify_avro_contract,
    verify_sql_ddl_contract,
    verify_wsdl_contract,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_brace_body,
    _extract_rust_clap_arg_flags,
    _extract_signalr_hub_methods_ast,
    _extract_trpc_procedures_from_chunk,
    _extract_trpc_procedures_with_paths,
    _skip_rust_raw_string,
    _strip_brace_blocks,
    extract_mcp_symbols_from_text,
    verify_code_interface_contract,
    verify_mcp_contract,
    verify_polyglot_cli_contract,
    verify_trpc_contract,
    verify_websocket_contract,
)
from eidos.core.spec.mermaid_validator import (
    _is_quickjs_available,
    extract_mermaid_blocks,
    validate_mermaid_diagram,
)
from eidos.core.spec.models import (
    SpecDocument,
    ValidationReport,
    infer_entity_type_from_path,
)
from eidos.core.spec.parser import (
    extract_markdown_section_summary,
    parse_spec_file,
    scan_markdown_h2_sections,
)
from eidos.core.spec.surface_validator import (
    PUBLIC_SURFACE_EXTRACTOR_VERSION,
    PublicSurfaceValidator,
    _safe_glob,
    resolve_all_source_paths,
)
from eidos.core.spec.validator import SpecValidator, is_entity_id
from eidos.core.workspace.config import EidosConfig
from tests._helpers import make_contract_doc, write_text

# ---------------------------------------------------------------------------
# Section 1: Spec validation, entity IDs, path inference, symlinks & H2 parser
# ---------------------------------------------------------------------------


def test_is_entity_id_and_check_eidos_ref_non_id_strings(tmp_path: Path) -> None:
    """is_entity_id() and _check_eidos_ref() require valid whitespace-free uppercase entity ID token syntax."""
    assert is_entity_id("Per-user Settings") is False
    assert is_entity_id("Sys-tray App") is False
    assert is_entity_id("Scr-reader view") is False
    assert is_entity_id("per-user") is False
    assert is_entity_id("sys-tray") is False
    assert is_entity_id("PER-") is False
    assert is_entity_id("CNT-API extra") is False
    assert is_entity_id("PER-ADMIN") is True
    assert is_entity_id("SYS-APP") is True
    assert is_entity_id("SCR-LOGIN") is True
    assert is_entity_id("CLT-WEB-01") is True

    # Full SpecValidator flow with allow_non_id_string: true fields (steps[].screen and steps[].client)
    eidos_dir = tmp_path / "eidos"
    write_text(
        eidos_dir / "system.md",
        "---\ntype: product/system\nid: SYS-FLOW\ntitle: Flow Sys\nstatus: active\narchetypes: [web_app]\n---\n# Sys\n",
    )
    flow_path = write_text(
        eidos_dir / "design" / "flows" / "onboarding.md",
        "---\n"
        "type: design/flow\n"
        "id: FLOW-ONBOARDING\n"
        "title: Onboarding\n"
        "status: active\n"
        "steps:\n"
        "  - step: 1\n"
        "    title: Configure settings\n"
        "    screen: Per-user Settings\n"
        "    client: Sys-tray App\n"
        "  - step: 2\n"
        "    title: Reader preview\n"
        "    screen: Scr-reader view\n"
        "    client: clt-desktop\n"
        "---\n# Onboarding\n",
    )
    validator = SpecValidator()
    rep = validator.validate_directory(eidos_dir, check_import_boundaries=False)
    assert rep.is_clean, f"Expected non-ID strings to pass allow_non_id_string: {rep.broken_references}"

    # Real uppercase entity IDs that are missing or have wrong prefix MUST still fail
    write_text(
        flow_path,
        "---\n"
        "type: design/flow\n"
        "id: FLOW-ONBOARDING\n"
        "title: Onboarding\n"
        "status: active\n"
        "steps:\n"
        "  - step: 1\n"
        "    title: Missing screen\n"
        "    screen: SCR-MISSING\n"
        "    client: PER-WRONG\n"
        "---\n# Onboarding\n",
    )
    bad_rep = validator.validate_directory(eidos_dir, check_import_boundaries=False)
    joined = "\n".join(bad_rep.broken_references)
    assert "SCR-MISSING" in joined
    assert "PER-WRONG" in joined and "must start with CLT-" in joined


def test_infer_entity_type_from_path_slugs_subdirs_and_client_flows() -> None:
    """infer_entity_type_from_path handles 'eidos' slugs, custom roots, subdir precedence, and client-scoped flows."""
    # 'eidos' entity slugs and custom spec roots under repos named 'eidos'
    assert infer_entity_type_from_path("design/systems/eidos/system.md") == ("DS-", "design/system", "DS-EIDOS")
    assert infer_entity_type_from_path("design/systems/eidos/components/button.md") == (
        "UIC-",
        "design/ui-component",
        "UIC-BUTTON",
    )
    assert infer_entity_type_from_path("domains/eidos/domain.md") == ("DOM-", "product/domain", "DOM-EIDOS")
    assert infer_entity_type_from_path("/workspaces/eidos/specs/domains/auth/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-AUTH",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/specs/domains/eidos/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-EIDOS",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/eidos/domains/eidos/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-EIDOS",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/eidos/design/systems/eidos/system.md") == (
        "DS-",
        "design/system",
        "DS-EIDOS",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/eidos/system.md") == (
        "SYS-",
        "product/system",
        "SYS-SYSTEM",
    )
    assert infer_entity_type_from_path("/workspaces/memory/myrepo/eidos/system.md") == (
        "SYS-",
        "product/system",
        "SYS-SYSTEM",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/specs/memory/deltas/mem-x.md") == (
        "MEM-",
        "agent/memory",
        "MEM-X",
    )
    assert infer_entity_type_from_path("systems/eidos/system.md") == ("DS-", "design/system", "DS-EIDOS")
    assert infer_entity_type_from_path("clients/eidos/client.md") == ("CLT-", "design/client", "CLT-EIDOS")

    # Top-level Eidos directory and first-child subdir precedence
    assert infer_entity_type_from_path("eidos/architecture/components/flows/worker.md") == (
        "CMP-",
        "tech/component",
        "CMP-WORKER",
    )
    assert infer_entity_type_from_path("eidos/architecture/components/systems/foo.md") == (
        "CMP-",
        "tech/component",
        "CMP-FOO",
    )
    assert infer_entity_type_from_path("eidos/design/clients/systems/client.md") == (
        "CLT-",
        "design/client",
        "CLT-SYSTEMS",
    )
    assert infer_entity_type_from_path("eidos/design/clients/systems/screens/home.md") == (
        "SCR-",
        "design/screen",
        "SCR-HOME",
    )
    assert infer_entity_type_from_path("eidos/design/systems/flows/system.md") == (
        "DS-",
        "design/system",
        "DS-FLOWS",
    )
    assert infer_entity_type_from_path("eidos/design/systems/flows/components/card.md") == (
        "UIC-",
        "design/ui-component",
        "UIC-CARD",
    )
    assert infer_entity_type_from_path("eidos/design/flows/systems/checkout.md") == (
        "FLOW-",
        "design/flow",
        "FLOW-CHECKOUT",
    )
    assert infer_entity_type_from_path("eidos/design/clients/screens/client.md") == (
        "CLT-",
        "design/client",
        "CLT-SCREENS",
    )
    assert infer_entity_type_from_path("eidos/architecture/containers/flows/api.md") == (
        "CNT-",
        "tech/container",
        "CNT-API",
    )
    assert infer_entity_type_from_path("eidos/architecture/contracts/clients/v1.md") == (
        "CTR-",
        "tech/contract",
        "CTR-V1",
    )
    assert infer_entity_type_from_path("/workspaces/myrepo/specs/architecture/components/memory/worker.md") == (
        "CMP-",
        "tech/component",
        "CMP-WORKER",
    )

    # Client-scoped flows resolve to FLOW-* while clients/flows/client.md stays CLT-FLOWS
    assert infer_entity_type_from_path("eidos/design/clients/web-portal/flows/spec-exploration.md") == (
        "FLOW-",
        "design/flow",
        "FLOW-SPEC-EXPLORATION",
    )
    assert infer_entity_type_from_path("eidos/design/clients/flows/client.md") == (
        "CLT-",
        "design/client",
        "CLT-FLOWS",
    )
    assert infer_entity_type_from_path("eidos/design/clients/flows/checkout.md") == (
        "FLOW-",
        "design/flow",
        "FLOW-CHECKOUT",
    )
    assert infer_entity_type_from_path("eidos/design/clients/flows/screens/home.md") == (
        "SCR-",
        "design/screen",
        "SCR-HOME",
    )
    assert infer_entity_type_from_path("eidos/design/clients/screens/flows/checkout.md") == (
        "FLOW-",
        "design/flow",
        "FLOW-CHECKOUT",
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_validator_rejects_symlinked_eidos_and_ancestor_dirs_with_config(tmp_path: Path) -> None:
    """SpecValidator.validate_directory preserves unresolved paths so symlinked eidos/ fails closed on eidos.yaml."""
    # 1. External symlink: repo/eidos -> outside/eidos (with valid eidos.yaml)
    outside_eidos = tmp_path / "outside" / "eidos"
    write_text(
        outside_eidos / "system.md",
        "---\ntype: product/system\nid: SYS-EXT\ntitle: External\nstatus: active\narchetypes: [service]\n---\n# External\n",
    )
    write_text(outside_eidos / "eidos.yaml", "version: 1\n")

    repo_ext = tmp_path / "repo_ext"
    repo_ext.mkdir()
    (repo_ext / ".git").mkdir()
    (repo_ext / "eidos").symlink_to(outside_eidos, target_is_directory=True)

    validator = SpecValidator()
    rep_ext = validator.validate_directory(repo_ext / "eidos")
    assert not rep_ext.is_clean
    assert "eidos/eidos.yaml" in rep_ext.schema_errors
    assert any("symbolic link" in msg.lower() for msg in rep_ext.schema_errors["eidos/eidos.yaml"])

    # Also fails closed when explicit repo_config is passed
    rep_ext_explicit = validator.validate_directory(repo_ext / "eidos", repo_config=EidosConfig())
    assert not rep_ext_explicit.is_clean
    assert "eidos/eidos.yaml" in rep_ext_explicit.schema_errors
    assert any("symbolic link" in msg.lower() for msg in rep_ext_explicit.schema_errors["eidos/eidos.yaml"])

    # Also fails closed when caller passes repo root directly
    rep_ext_root = validator.validate_directory(repo_ext)
    assert not rep_ext_root.is_clean
    assert "eidos/eidos.yaml" in rep_ext_root.schema_errors

    # 2. In-repo symlink: repo/eidos -> repo/real_eidos (with valid eidos.yaml)
    repo_in = tmp_path / "repo_in"
    (repo_in / ".git").mkdir(parents=True)
    real_eidos = repo_in / "real_eidos"
    write_text(
        real_eidos / "system.md",
        "---\ntype: product/system\nid: SYS-IN\ntitle: Internal\nstatus: active\narchetypes: [service]\n---\n# Internal\n",
    )
    write_text(real_eidos / "eidos.yaml", "version: 1\n")
    (repo_in / "eidos").symlink_to(real_eidos, target_is_directory=True)

    rep_in = validator.validate_directory(repo_in / "eidos")
    assert not rep_in.is_clean
    assert "eidos/eidos.yaml" in rep_in.schema_errors
    assert any("symbolic link" in msg.lower() for msg in rep_in.schema_errors["eidos/eidos.yaml"])

    # 3. Symlinked ancestor inside repo: repo/link_sub -> repo/real_sub
    repo_anc = tmp_path / "repo_anc"
    (repo_anc / ".git").mkdir(parents=True)
    real_sub_eidos = repo_anc / "real_sub" / "eidos"
    write_text(
        real_sub_eidos / "system.md",
        "---\ntype: product/system\nid: SYS-ANC\ntitle: Ancestor\nstatus: active\narchetypes: [service]\n---\n# Ancestor\n",
    )
    write_text(real_sub_eidos / "eidos.yaml", "version: 1\n")
    (repo_anc / "link_sub").symlink_to(repo_anc / "real_sub", target_is_directory=True)

    rep_anc = validator.validate_directory(repo_anc / "link_sub" / "eidos")
    assert not rep_anc.is_clean
    assert any("symbolic link" in msg.lower() for msgs in rep_anc.schema_errors.values() for msg in msgs)

    # 4. Normal non-symlink repo (including under an ambient symlinked parent above .git) passes cleanly
    real_ambient = tmp_path / "real_ambient"
    norm_repo_real = real_ambient / "repo_norm"
    (norm_repo_real / ".git").mkdir(parents=True)
    write_text(
        norm_repo_real / "eidos" / "system.md",
        "---\ntype: product/system\nid: SYS-NORM\ntitle: Normal\nstatus: active\narchetypes: [service]\n---\n# Normal\n",
    )
    write_text(norm_repo_real / "eidos" / "eidos.yaml", "version: 1\n")
    sym_ambient = tmp_path / "sym_ambient"
    sym_ambient.symlink_to(real_ambient, target_is_directory=True)

    rep_norm = validator.validate_directory(sym_ambient / "repo_norm" / "eidos")
    assert rep_norm.schema_errors == {}
    assert rep_norm.is_clean

    # 5. Normal non-symlink repo without .git directly under tmp_path passes cleanly
    plain_repo = tmp_path / "plain_repo"
    write_text(
        plain_repo / "eidos" / "system.md",
        "---\ntype: product/system\nid: SYS-PLAIN\ntitle: Plain\nstatus: active\narchetypes: [service]\n---\n# Plain\n",
    )
    write_text(plain_repo / "eidos" / "eidos.yaml", "version: 1\n")
    rep_plain = validator.validate_directory(plain_repo / "eidos")
    assert rep_plain.schema_errors == {}
    assert rep_plain.is_clean


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_validator_symlink_mount_git_root_and_zero_config_symlinks(tmp_path: Path) -> None:
    """Valid symlinked mount parents & git roots pass; symlinked eidos/ fails closed even without eidos.yaml."""
    validator = SpecValidator()
    sys_md = (
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\narchetypes: [service]\n---\n"
        "# Test System\n"
    )

    # 1. Valid non-git repo under symlinked mount parent (BOTH with and without eidos.yaml)
    real_amb = tmp_path / "real_amb"
    plain_with_cfg = real_amb / "plain_with_cfg"
    write_text(plain_with_cfg / "eidos" / "system.md", sys_md)
    write_text(plain_with_cfg / "eidos" / "eidos.yaml", "version: 1\n")
    plain_no_cfg = real_amb / "plain_no_cfg"
    write_text(plain_no_cfg / "eidos" / "system.md", sys_md)
    sym_amb = tmp_path / "sym_amb"
    sym_amb.symlink_to(real_amb, target_is_directory=True)

    for target in (
        sym_amb / "plain_with_cfg" / "eidos",
        sym_amb / "plain_with_cfg",
        sym_amb / "plain_no_cfg" / "eidos",
        sym_amb / "plain_no_cfg",
    ):
        rep = validator.validate_directory(target)
        assert rep.schema_errors == {}, f"Unexpected errors for {target}: {rep.schema_errors}"
        assert rep.is_clean

    # 2. Valid symlinked git repo root (BOTH with and without eidos.yaml, passing root or eidos/)
    real_git_cfg = tmp_path / "real_git_cfg"
    (real_git_cfg / ".git").mkdir(parents=True)
    write_text(real_git_cfg / "eidos" / "system.md", sys_md)
    write_text(real_git_cfg / "eidos" / "eidos.yaml", "version: 1\n")
    sym_git_cfg = tmp_path / "sym_git_cfg"
    sym_git_cfg.symlink_to(real_git_cfg, target_is_directory=True)

    real_git_nocfg = tmp_path / "real_git_nocfg"
    (real_git_nocfg / ".git").mkdir(parents=True)
    write_text(real_git_nocfg / "eidos" / "system.md", sys_md)
    sym_git_nocfg = tmp_path / "sym_git_nocfg"
    sym_git_nocfg.symlink_to(real_git_nocfg, target_is_directory=True)

    for target in (sym_git_cfg, sym_git_cfg / "eidos", sym_git_nocfg, sym_git_nocfg / "eidos"):
        rep = validator.validate_directory(target)
        assert rep.schema_errors == {}, f"Unexpected errors for {target}: {rep.schema_errors}"
        assert rep.is_clean

    # 3. External symlink: repo/eidos -> outside/eidos (WITH and WITHOUT eidos.yaml)
    outside_nocfg = tmp_path / "outside_nocfg" / "eidos"
    write_text(outside_nocfg / "system.md", sys_md)
    repo_ext_nocfg = tmp_path / "repo_ext_nocfg"
    (repo_ext_nocfg / ".git").mkdir(parents=True)
    (repo_ext_nocfg / "eidos").symlink_to(outside_nocfg, target_is_directory=True)

    for target in (repo_ext_nocfg / "eidos", repo_ext_nocfg):
        rep = validator.validate_directory(target)
        assert not rep.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep.schema_errors.values() for msg in msgs)
        rep_explicit = validator.validate_directory(target, repo_config=EidosConfig())
        assert not rep_explicit.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_explicit.schema_errors.values() for msg in msgs)

    # Also non-git repo under symlinked mount parent with an internal symlink escaping outside
    bad_plain = real_amb / "bad_plain"
    bad_plain.mkdir(parents=True)
    (bad_plain / "eidos").symlink_to(outside_nocfg, target_is_directory=True)
    rep_bad_plain = validator.validate_directory(sym_amb / "bad_plain" / "eidos")
    assert not rep_bad_plain.is_clean
    assert any("symbolic link" in msg.lower() for msgs in rep_bad_plain.schema_errors.values() for msg in msgs)

    # 4. In-repo eidos symlink: repo/eidos -> repo/real_eidos (WITHOUT eidos.yaml)
    repo_in_nocfg = tmp_path / "repo_in_nocfg"
    (repo_in_nocfg / ".git").mkdir(parents=True)
    write_text(repo_in_nocfg / "real_eidos" / "system.md", sys_md)
    (repo_in_nocfg / "eidos").symlink_to(repo_in_nocfg / "real_eidos", target_is_directory=True)

    for target in (repo_in_nocfg / "eidos", repo_in_nocfg):
        rep = validator.validate_directory(target)
        assert not rep.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep.schema_errors.values() for msg in msgs)

    # 5. In-repo ancestor symlink: repo/link_sub -> repo/real_sub (WITHOUT eidos.yaml)
    repo_anc_nocfg = tmp_path / "repo_anc_nocfg"
    (repo_anc_nocfg / ".git").mkdir(parents=True)
    write_text(repo_anc_nocfg / "real_sub" / "eidos" / "system.md", sys_md)
    (repo_anc_nocfg / "link_sub").symlink_to(repo_anc_nocfg / "real_sub", target_is_directory=True)

    rep_anc = validator.validate_directory(repo_anc_nocfg / "link_sub" / "eidos")
    assert not rep_anc.is_clean
    assert any("symbolic link" in msg.lower() for msgs in rep_anc.schema_errors.values() for msg in msgs)

    # 6. Self-loop: repo/eidos -> repo/eidos (both repo/eidos and repo root, with & without repo_config)
    repo_loop = tmp_path / "repo_loop"
    (repo_loop / ".git").mkdir(parents=True)
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    for target in (repo_loop / "eidos", repo_loop):
        rep_loop = validator.validate_directory(target)
        assert not rep_loop.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_loop.schema_errors.values() for msg in msgs)
        rep_loop_explicit = validator.validate_directory(target, repo_config=EidosConfig())
        assert not rep_loop_explicit.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_loop_explicit.schema_errors.values() for msg in msgs)

    # 7. Broken symlink at repo/eidos -> nonexistent (both repo/eidos and repo root) fails closed
    repo_broken = tmp_path / "repo_broken"
    (repo_broken / ".git").mkdir(parents=True)
    (repo_broken / "eidos").symlink_to(tmp_path / "does_not_exist")
    for target in (repo_broken / "eidos", repo_broken):
        rep_brk = validator.validate_directory(target)
        assert not rep_brk.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_brk.schema_errors.values() for msg in msgs)

    # 8. External symlink in non-git repo pointing to directory where spec_root == resolved_repo_root fails closed
    outside_flat = tmp_path / "outside_flat"
    (outside_flat / "src").mkdir(parents=True)
    write_text(outside_flat / "system.md", sys_md)
    repo_nogit_ext = tmp_path / "repo_nogit_ext"
    repo_nogit_ext.mkdir()
    (repo_nogit_ext / "eidos").symlink_to(outside_flat, target_is_directory=True)
    rep_flat_ext = validator.validate_directory(repo_nogit_ext / "eidos")
    assert not rep_flat_ext.is_clean
    assert any("symbolic link" in msg.lower() for msgs in rep_flat_ext.schema_errors.values() for msg in msgs)

    # 9. Outermost-.git containment: a symlink strictly inside an outer .git directory
    # MUST fail closed even when its target contains a nested .git marker (blocking repo/evil -> victim_git_repo).
    outer_git = tmp_path / "outer_git"
    (outer_git / ".git").mkdir(parents=True)
    nested_real_git = outer_git / "nested_real_git"
    (nested_real_git / ".git").mkdir(parents=True)
    write_text(nested_real_git / "eidos" / "system.md", sys_md)
    write_text(nested_real_git / "eidos" / "eidos.yaml", "version: 1\n")
    nested_sym_git = outer_git / "nested_sym_git"
    nested_sym_git.symlink_to(nested_real_git, target_is_directory=True)
    for target in (nested_sym_git, nested_sym_git / "eidos"):
        rep_nested = validator.validate_directory(target)
        assert not rep_nested.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_nested.schema_errors.values() for msg in msgs)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_spec_references_enforce_repo_root_containment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """_check_eidos_ref and _check_dict_references reject escaping paths without reading or caching them."""
    outside_secret = write_text(
        tmp_path / "outside" / "secret.md",
        "---\ntype: tech/container\nid: CNT-SECRET\ntitle: Secret\nstatus: active\n"
        "container_type: service\nruntime: Python\n---\n# Secret\n",
    )

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = repo / "eidos"
    write_text(
        eidos_dir / "system.md",
        "---\ntype: product/system\nid: SYS-APP\ntitle: App\nstatus: active\n---\n# App\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\n---\n# API\n",
    )
    # Symlink inside eidos/ pointing outside repo_root
    escape_link = eidos_dir / "architecture" / "containers" / "escape_link.md"
    escape_link.symlink_to(outside_secret)

    # Valid relative component reference inside repo_root
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-valid.md",
        "---\ntype: tech/component\nid: CMP-VALID\ntitle: Valid\nstatus: active\n"
        "container: ../containers/cnt-api.md\n---\n# Valid\n",
    )
    # Attack 1: Absolute path outside repo_root
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-abs.md",
        f"---\ntype: tech/component\nid: CMP-ABS\ntitle: Abs\nstatus: active\n"
        f"container: {outside_secret}\n---\n# Abs\n",
    )
    # Attack 2: Relative traversal escaping repo_root
    rel_escape = os.path.relpath(outside_secret, eidos_dir / "architecture" / "components").replace("\\", "/")
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-trav.md",
        f"---\ntype: tech/component\nid: CMP-TRAV\ntitle: Trav\nstatus: active\ncontainer: {rel_escape}\n---\n# Trav\n",
    )
    # Attack 3: Symlink inside repo escaping outside repo_root
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-sym.md",
        "---\ntype: tech/component\nid: CMP-SYM\ntitle: Sym\nstatus: active\n"
        "container: ../containers/escape_link.md\n---\n# Sym\n",
    )
    # Missing in-repo relative reference should report normal 'cannot locate'
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-miss.md",
        "---\ntype: tech/component\nid: CMP-MISS\ntitle: Miss\nstatus: active\n"
        "container: ../containers/does-not-exist.md\n---\n# Miss\n",
    )

    real_get_cached = storage_mod.get_cached_spec_document
    read_targets: list[Path] = []

    def _spy_get_cached(path: Path, *args, **kwargs):
        read_targets.append(Path(path).resolve())
        return real_get_cached(path, *args, **kwargs)

    monkeypatch.setattr(storage_mod, "get_cached_spec_document", _spy_get_cached)

    validator = SpecValidator()
    report = validator.validate_directory(eidos_dir, check_import_boundaries=False)

    assert outside_secret.resolve() not in read_targets
    assert any("cmp-abs.md" in e and "outside repository root" in e for e in report.broken_references)
    assert any("cmp-trav.md" in e and "outside repository root" in e for e in report.broken_references)
    assert any("cmp-sym.md" in e and "outside repository root" in e for e in report.broken_references)
    assert any("cmp-miss.md" in e and "cannot locate" in e for e in report.broken_references)
    assert not any("cmp-valid.md" in e for e in report.broken_references)

    # Direct _check_eidos_ref call also rejects escaping path without calling get_cached_spec_document
    direct_report = ValidationReport()
    direct_doc = SpecDocument(
        file_path=eidos_dir / "architecture" / "components" / "cmp-direct.md",
        doc_id="CMP-DIRECT",
        doc_type="tech/component",
        frontmatter={"type": "tech/component", "id": "CMP-DIRECT", "container": str(outside_secret)},
        body="",
    )
    validator._check_eidos_ref(
        {"target_types": ["tech/container"], "entity_label": "container"},
        str(outside_secret),
        "container",
        direct_doc,
        set(),
        direct_report,
        root_dir=eidos_dir,
    )
    assert outside_secret.resolve() not in read_targets
    assert any("outside repository root" in e for e in direct_report.broken_references)


def test_test_symbol_exists_dotted_class_method_parity(tmp_path: Path) -> None:
    """SpecValidator._test_symbol_exists supports non-PHP dotted Class.Method and nested Outer.Inner.method bindings."""
    cs_test = write_text(
        tmp_path / "AuthTests.cs",
        "namespace Acme.Tests;\npublic class AuthTests {\n    [Fact]\n    public void VerifyToken() {}\n}\n",
    )
    java_test = write_text(
        tmp_path / "OrderTests.java",
        "public class OrderTests {\n"
        "    @Nested\n"
        "    class RefundTests {\n"
        "        @Test\n"
        "        void shouldRefund() {}\n"
        "    }\n"
        "}\n",
    )
    py_test = write_text(
        tmp_path / "test_auth.py",
        "class TestAuth:\n    def test_verify(self):\n        assert True\n",
    )
    php_test = write_text(
        tmp_path / "AuthTest.php",
        "<?php\nclass AuthTest {\n    public function testVerify() {}\n}\n",
    )

    assert SpecValidator._test_symbol_exists(cs_test, ["AuthTests.VerifyToken"]) is True
    assert SpecValidator._test_symbol_exists(cs_test, ["AuthTests", "VerifyToken"]) is True
    assert SpecValidator._test_symbol_exists(cs_test, ["WrongTests.VerifyToken"]) is False

    assert SpecValidator._test_symbol_exists(java_test, ["OrderTests.RefundTests.shouldRefund"]) is True
    assert SpecValidator._test_symbol_exists(java_test, ["OrderTests", "RefundTests.shouldRefund"]) is True
    assert SpecValidator._test_symbol_exists(java_test, ["WrongTests.RefundTests.shouldRefund"]) is False

    assert SpecValidator._test_symbol_exists(py_test, ["TestAuth.test_verify"]) is True
    assert SpecValidator._test_symbol_exists(py_test, ["WrongClass.test_verify"]) is False

    # PHP remains strict :: only
    assert SpecValidator._test_symbol_exists(php_test, ["AuthTest.testVerify"]) is False


def test_extract_markdown_section_summary_skips_table_only_sections() -> None:
    """extract_markdown_section_summary skips matching H2 sections with only tables/code blocks."""
    # 1. Table-only first matching H2 falls through to second matching H2 with prose
    body_two_h2 = "# Spec\n\n## Overview\n| Key | Value |\n| --- | --- |\n| A | B |\n\n## Summary\nReal prose summary paragraph.\n"
    assert extract_markdown_section_summary(body_two_h2, r"Overview|Summary") == "Real prose summary paragraph."

    # 2. Code-block-only matching H2 falls through to bullet_label_pattern fallback
    body_bullet_fb = (
        "# Spec\n\n## Overview\n```text\ncode only\n```\n\n## Notes\n- **Summary:** Bullet fallback summary.\n"
    )
    assert (
        extract_markdown_section_summary(
            body_bullet_fb,
            r"Overview",
            bullet_label_pattern=r"Summary",
        )
        == "Bullet fallback summary."
    )

    # 3. first_paragraph_only=False still returns raw content of the first matching section
    raw_res = extract_markdown_section_summary(body_two_h2, r"Overview|Summary", first_paragraph_only=False)
    assert "| Key | Value |" in raw_res


def test_scan_markdown_h2_sections_skips_fenced_headings_and_bullet_fallback() -> None:
    """scan_markdown_h2_sections skips H2 headings inside fenced code blocks and masks code in bullet fallback."""
    body = (
        "# Document Title\n\n"
        "## Overview\n"
        "```markdown\n"
        "## Fake Heading Inside Fence\n"
        "- **Summary:** Fake summary inside fence.\n"
        "```\n\n"
        "## Details\n"
        "Real details body.\n"
        "- **Summary:** Real summary outside fence.\n"
    )
    sections, has_h2 = scan_markdown_h2_sections(body)
    assert has_h2 is True
    headings = [h for h, _ in sections]
    assert headings == ["Overview", "Details"]
    assert "## Fake Heading Inside Fence" in sections[0][1]

    # extract_markdown_section_summary bullet fallback ignores fenced code blocks too
    summary = extract_markdown_section_summary(
        body,
        r"Overview",
        bullet_label_pattern=r"Summary",
    )
    assert summary == "Real summary outside fence."


# ---------------------------------------------------------------------------
# Section 2: Import boundaries & ratchet baselines
# ---------------------------------------------------------------------------


def test_import_boundary_component_deny_ratchet_granularity(tmp_path: Path) -> None:
    """CMP-*.import_boundary.deny honors complementary component/container ratchet_baseline entries without contradiction."""

    def _build_repo(
        repo: Path,
        *,
        cmp_a_deny: str,
        ratchet_target: str,
        ratchet_max: int,
        cmp_a_src: str,
        extra_b2: bool | str = False,
    ) -> tuple[list[dict], list[dict]]:
        ed = repo / "eidos"
        write_text(
            ed / "system.md",
            "---\ntype: product/system\nid: SYS-BOUND\ntitle: Boundary Sys\nstatus: active\narchetypes: [library]\n---\n# Sys\n",
        )
        write_text(
            ed / "architecture" / "arch-core.md",
            f"---\n"
            f"type: tech/architecture\n"
            f"id: ARCH-CORE\n"
            f"title: Core Arch\n"
            f"status: active\n"
            f"system: SYS-BOUND\n"
            f"import_boundaries:\n"
            f"  ratchet_baseline:\n"
            f"    - source: CMP-A\n"
            f"      target: {ratchet_target}\n"
            f"      max_imports: {ratchet_max}\n"
            f"      reason: Legacy migration\n"
            f"---\n# Arch\n",
        )
        write_text(
            ed / "architecture" / "containers" / "cnt-a.md",
            "---\ntype: tech/container\nid: CNT-A\ntitle: Cnt A\nstatus: active\ncontainer_type: library\nruntime: python\nsource_path: src/a\n---\n# A\n",
        )
        write_text(
            ed / "architecture" / "containers" / "cnt-b.md",
            "---\ntype: tech/container\nid: CNT-B\ntitle: Cnt B\nstatus: active\ncontainer_type: library\nruntime: python\nsource_path: src/b\n---\n# B\n",
        )
        write_text(
            ed / "architecture" / "components" / "cmp-a.md",
            f"---\n"
            f"type: tech/component\n"
            f"id: CMP-A\n"
            f"title: Cmp A\n"
            f"status: active\n"
            f"container: CNT-A\n"
            f"source_path: src/a\n"
            f"import_boundary:\n"
            f"  deny: [{cmp_a_deny}]\n"
            f"---\n# Cmp A\n",
        )
        write_text(
            ed / "architecture" / "components" / "cmp-b.md",
            "---\ntype: tech/component\nid: CMP-B\ntitle: Cmp B\nstatus: active\ncontainer: CNT-B\nsource_path: src/b/mod_b.py\n---\n# Cmp B\n",
        )
        write_text(repo / "src" / "b" / "mod_b.py", "def helper_b() -> int:\n    return 1\n")
        if extra_b2 is True:
            write_text(
                ed / "architecture" / "components" / "cmp-b2.md",
                "---\ntype: tech/component\nid: CMP-B2\ntitle: Cmp B2\nstatus: active\ncontainer: CNT-B\nsource_path: src/b/mod_b2.py\n---\n# Cmp B2\n",
            )
            write_text(repo / "src" / "b" / "mod_b2.py", "def helper_b2() -> int:\n    return 2\n")
        write_text(repo / "src" / "a" / "mod_a.py", cmp_a_src)
        if isinstance(extra_b2, str):
            write_text(repo / "src" / "a" / "mod_a2.py", extra_b2)

        idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
        try:
            idx.sync(force=True)
            return evaluate_import_boundaries(ed, repo_root=repo)
        finally:
            idx.close()

    # Case A: deny [CNT-B] with component-level ratchet (CMP-A -> CMP-B, max_imports: 2), 1 import -> zero violations, 1 shrink
    viol_a, shrink_a = _build_repo(
        tmp_path / "case_a",
        cmp_a_deny="CNT-B",
        ratchet_target="CMP-B",
        ratchet_max=2,
        cmp_a_src="from src.b.mod_b import helper_b\n\ndef run() -> int:\n    return helper_b()\n",
    )
    assert viol_a == [], f"Unexpected violation when component ratchet covers container deny: {viol_a}"
    assert len(shrink_a) == 1
    assert shrink_a[0]["source"] == "CMP-A" and shrink_a[0]["target"] == "CMP-B"
    assert shrink_a[0]["observed_imports"] == 1 and shrink_a[0]["suggested_max_imports"] == 1

    # Case B: deny [CNT-B] with component-level ratchet max_imports: 1, 2 imports -> violation, zero shrink
    viol_b, shrink_b = _build_repo(
        tmp_path / "case_b",
        cmp_a_deny="CNT-B",
        ratchet_target="CMP-B",
        ratchet_max=1,
        cmp_a_src="from src.b.mod_b import helper_b\n\ndef run() -> int:\n    return helper_b()\n",
        extra_b2="from src.b.mod_b import helper_b\n\ndef run2() -> int:\n    return helper_b()\n",
    )
    assert len(viol_b) == 1
    assert viol_b[0]["source"] == "CMP-A" and viol_b[0]["target"] == "CMP-B"
    assert viol_b[0]["observed_imports"] == 2 and viol_b[0]["max_imports"] == 1
    assert shrink_b == []

    # Case C: deny [CMP-B] with container-level ratchet (CMP-A -> CNT-B, max_imports: 2), 1 import -> zero violations, 1 shrink
    viol_c, shrink_c = _build_repo(
        tmp_path / "case_c",
        cmp_a_deny="CMP-B",
        ratchet_target="CNT-B",
        ratchet_max=2,
        cmp_a_src="from src.b.mod_b import helper_b\n\ndef run() -> int:\n    return helper_b()\n",
    )
    assert viol_c == [], f"Unexpected violation when container ratchet covers component deny: {viol_c}"
    assert len(shrink_c) == 1
    assert shrink_c[0]["source"] == "CMP-A" and shrink_c[0]["target"] == "CNT-B"
    assert shrink_c[0]["observed_imports"] == 1

    # Case D: deny [CNT-B] with ratchet for CMP-B only, importing BOTH CMP-B (ratcheted) and CMP-B2 (unratcheted)
    viol_d, shrink_d = _build_repo(
        tmp_path / "case_d",
        cmp_a_deny="CNT-B",
        ratchet_target="CMP-B",
        ratchet_max=2,
        cmp_a_src=(
            "from src.b.mod_b import helper_b\n"
            "from src.b.mod_b2 import helper_b2\n\n"
            "def run() -> int:\n"
            "    return helper_b() + helper_b2()\n"
        ),
        extra_b2=True,
    )
    assert len(viol_d) == 1 and viol_d[0]["target"] == "CNT-B" and viol_d[0]["observed_imports"] == 1
    assert len(shrink_d) == 1 and shrink_d[0]["target"] == "CMP-B" and shrink_d[0]["observed_imports"] == 1


def test_import_boundary_cmp_aggregates_deny_and_allow_for_ratchet(tmp_path: Path) -> None:
    """CMP import_boundary aggregates deny + allow couplings per target_key before ratchet evaluation."""
    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"

    write_text(
        eidos_dir / "system.md",
        "---\ntype: product/system\nid: SYS-APP\ntitle: App\nstatus: active\n---\n# App\n",
    )
    arch_path = write_text(
        eidos_dir / "architecture" / "architecture.md",
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-APP\n"
        "title: Architecture\n"
        "status: active\n"
        "import_boundaries:\n"
        "  ratchet_baseline:\n"
        "    - source: CMP-SRC\n"
        "      target: CNT-OTHER\n"
        "      max_imports: 2\n"
        '      reason: "Legacy coupling ceiling"\n'
        "---\n# Architecture\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\n---\n# API\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "ok.md",
        "---\ntype: tech/container\nid: CNT-OK\ntitle: OK\nstatus: active\n"
        "container_type: library\nruntime: Python\nsource_path: src/ok\n---\n# OK\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "other.md",
        "---\ntype: tech/container\nid: CNT-OTHER\ntitle: Other\nstatus: active\n"
        "container_type: library\nruntime: Python\nsource_path: src/other\n---\n# Other\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "src.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-SRC\n"
        "title: Src\n"
        "status: active\n"
        "container: CNT-API\n"
        "source_path: src/api/src_mod.py\n"
        "import_boundary:\n"
        "  allow:\n"
        "    - CNT-OK\n"
        "  deny:\n"
        "    - CMP-BAD\n"
        "---\n# Src\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "bad.md",
        "---\ntype: tech/component\nid: CMP-BAD\ntitle: Bad\nstatus: active\n"
        "container: CNT-OTHER\nsource_path: src/other/bad_mod.py\n---\n# Bad\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "extra.md",
        "---\ntype: tech/component\nid: CMP-EXTRA\ntitle: Extra\nstatus: active\n"
        "container: CNT-OTHER\nsource_path: src/other/extra_mod.py\n---\n# Extra\n",
    )
    write_text(repo / "src" / "api" / "src_mod.py", "X = 1\n")
    write_text(repo / "src" / "other" / "bad_mod.py", "Y = 1\n")
    write_text(repo / "src" / "other" / "extra_mod.py", "Z = 1\n")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    try:
        sync_index(idx)
        conn = idx._get_connection()

        def _set_couplings(rows: list[tuple[str, str, str, str, str, str, int, str]]) -> None:
            conn.execute("DELETE FROM code_couplings;")
            conn.executemany(
                "INSERT INTO code_couplings "
                "(source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, "
                "provenance, src_file, line_start, target_ref) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
                rows,
            )
            conn.commit()

        def _load_docs_with_max(max_imports: int) -> list[SpecDocument]:
            docs = [parse_spec_file(fp) for fp in sorted(eidos_dir.rglob("*.md"))]
            out: list[SpecDocument] = []
            for d in docs:
                if d.file_path.resolve() == arch_path.resolve():
                    fm = dict(d.frontmatter)
                    fm["import_boundaries"] = {
                        "ratchet_baseline": [
                            {
                                "source": "CMP-SRC",
                                "target": "CNT-OTHER",
                                "max_imports": max_imports,
                                "reason": "Legacy coupling ceiling",
                            }
                        ]
                    }
                    out.append(
                        SpecDocument(
                            file_path=d.file_path,
                            frontmatter=fm,
                            body=d.body,
                            doc_type=d.doc_type,
                            doc_id=d.doc_id,
                            title=d.title,
                        )
                    )
                else:
                    out.append(d)
            return out

        # 1. Combined deny (2) + allow (2) = 4 exceeds max_imports=2 -> single violation, zero shrink candidates
        _set_couplings(
            [
                ("CMP-SRC", "CMP-BAD", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 1, "bad_a"),
                ("CMP-SRC", "CMP-BAD", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 2, "bad_b"),
                ("CMP-SRC", "CMP-EXTRA", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 3, "extra_a"),
                ("CMP-SRC", "CMP-EXTRA", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 4, "extra_b"),
            ]
        )
        violations, shrinks = evaluate_import_boundaries(eidos_dir, repo_root=repo, documents=_load_docs_with_max(2))
        assert len(violations) == 1
        assert violations[0]["source"] == "CMP-SRC"
        assert violations[0]["target"] == "CNT-OTHER"
        assert violations[0]["observed_imports"] == 4
        assert violations[0]["max_imports"] == 2
        assert "CMP-SRC.import_boundary.deny" in violations[0]["rule"]
        assert "CMP-SRC.import_boundary.allow" in violations[0]["rule"]
        assert shrinks == []

        # 2. Combined deny (1) + allow (2) == max_imports=3 -> zero violations, zero false shrink candidates
        _set_couplings(
            [
                ("CMP-SRC", "CMP-BAD", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 1, "bad_a"),
                ("CMP-SRC", "CMP-EXTRA", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 2, "extra_a"),
                ("CMP-SRC", "CMP-EXTRA", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 3, "extra_b"),
            ]
        )
        violations_eq, shrinks_eq = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_docs_with_max(3)
        )
        assert violations_eq == []
        assert shrinks_eq == []

        # 3. Combined deny (1) + allow (2) = 3 < max_imports=5 -> single deduplicated shrink candidate (not two)
        violations_sh, shrinks_sh = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_docs_with_max(5)
        )
        assert violations_sh == []
        assert len(shrinks_sh) == 1
        assert shrinks_sh[0]["observed_imports"] == 3
        assert shrinks_sh[0]["suggested_max_imports"] == 3

        # 4. Single-rule buckets retain exact rule name
        _set_couplings(
            [
                ("CMP-SRC", "CMP-BAD", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 1, "bad_a"),
                ("CMP-SRC", "CMP-BAD", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 2, "bad_b"),
                ("CMP-SRC", "CMP-BAD", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 3, "bad_c"),
            ]
        )
        violations_deny, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo, documents=_load_docs_with_max(2))
        assert len(violations_deny) == 1
        assert violations_deny[0]["rule"] == "CMP-SRC.import_boundary.deny"

        _set_couplings(
            [
                ("CMP-SRC", "CMP-EXTRA", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 1, "extra_a"),
                ("CMP-SRC", "CMP-EXTRA", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 2, "extra_b"),
                ("CMP-SRC", "CMP-EXTRA", "CNT-API", "CNT-OTHER", "ast_import", "src/api/src_mod.py", 3, "extra_c"),
            ]
        )
        violations_allow, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo, documents=_load_docs_with_max(2))
        assert len(violations_allow) == 1
        assert violations_allow[0]["rule"] == "CMP-SRC.import_boundary.allow"
    finally:
        idx.close()


def test_import_boundary_ratchet_deduplicates_same_import_site(tmp_path: Path) -> None:
    """Multiple code_couplings rows from one import statement (e.g. C# namespace fan-out) count as one site."""
    repo = tmp_path / "csharp_ratchet_dedup_repo"
    eidos_dir = repo / "eidos"

    write_text(
        eidos_dir / "system.md",
        "---\ntype: product/system\nid: SYS-CS\ntitle: CS App\nstatus: active\n---\n# CS App\n",
    )
    arch_path = write_text(
        eidos_dir / "architecture" / "architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-CS\ntitle: Arch\nstatus: active\n---\n# Arch\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "gateways.md",
        "---\n"
        "id: CNT-GW\n"
        "type: tech/container\n"
        "title: Gateways\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: .NET\n"
        "tier: service\n"
        "source_path: src/gw\n"
        "---\n\n# Gateways\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "core.md",
        "---\n"
        "id: CNT-CORE\n"
        "type: tech/container\n"
        "title: Core\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: .NET\n"
        "tier: core\n"
        "source_path: src/core\n"
        "---\n\n# Core\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "gw-helper.md",
        "---\n"
        "id: CMP-GW-HELPER\n"
        "type: tech/component\n"
        "title: GW Helper\n"
        "status: active\n"
        "container: CNT-GW\n"
        "source_path: src/gw/helper.cs\n"
        "---\n\n# GW Helper\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "core-kernel.md",
        "---\n"
        "id: CMP-CORE-KERNEL\n"
        "type: tech/component\n"
        "title: Core Kernel\n"
        "status: active\n"
        "container: CNT-CORE\n"
        "source_path: src/core/kernel.cs\n"
        "---\n\n# Core Kernel\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "core-models.md",
        "---\n"
        "id: CMP-CORE-MODELS\n"
        "type: tech/component\n"
        "title: Core Models\n"
        "status: active\n"
        "container: CNT-CORE\n"
        "source_path: src/core/models.cs\n"
        "---\n\n# Core Models\n",
    )
    write_text(repo / "src" / "gw" / "helper.cs", "namespace Gw;\n")
    write_text(repo / "src" / "core" / "kernel.cs", "namespace Core.Common;\n")
    write_text(repo / "src" / "core" / "models.cs", "namespace Core.Common;\n")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    try:
        sync_index(idx)
        conn = idx._get_connection()

        # Single `using Core.Common;` at helper.cs:4 fans out to 3 target entities inside CNT-CORE,
        # plus one distinct site at helper.cs:5 (`namespace:Core.Other`).
        conn.execute("DELETE FROM code_couplings;")
        conn.executemany(
            "INSERT INTO code_couplings "
            "(source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, "
            "provenance, src_file, line_start, target_ref) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
            [
                (
                    "CMP-GW-HELPER",
                    "CMP-CORE-KERNEL",
                    "CNT-GW",
                    "CNT-CORE",
                    "ast_import",
                    "src/gw/helper.cs",
                    4,
                    "namespace:Core.Common",
                ),
                (
                    "CMP-GW-HELPER",
                    "CMP-CORE-MODELS",
                    "CNT-GW",
                    "CNT-CORE",
                    "ast_import",
                    "src/gw/helper.cs",
                    4,
                    "namespace:Core.Common",
                ),
                (
                    "CMP-GW-HELPER",
                    "CNT-CORE",
                    "CNT-GW",
                    "CNT-CORE",
                    "ast_import",
                    "src/gw/helper.cs",
                    4,
                    "namespace:Core.Common",
                ),
                (
                    "CMP-GW-HELPER",
                    "CMP-CORE-KERNEL",
                    "CNT-GW",
                    "CNT-CORE",
                    "ast_import",
                    "src/gw/helper.cs",
                    5,
                    "namespace:Core.Other",
                ),
            ],
        )
        conn.commit()

        def _load_docs(
            *,
            max_imports: int,
            enforce_tier_deny: bool = True,
            cmp_deny_core: bool = False,
        ) -> list[SpecDocument]:
            docs = [parse_spec_file(fp) for fp in sorted(eidos_dir.rglob("*.md"))]
            out: list[SpecDocument] = []
            for d in docs:
                if d.file_path.resolve() == arch_path.resolve():
                    fm = dict(d.frontmatter)
                    ib_cfg: dict[str, object] = {
                        "ratchet_baseline": [
                            {
                                "source": "CNT-GW",
                                "target": "CNT-CORE",
                                "max_imports": max_imports,
                                "reason": "Legacy namespace coupling",
                            }
                        ]
                    }
                    if enforce_tier_deny:
                        ib_cfg["tier_rules"] = {"service": {"deny": ["core"]}}
                    fm["import_boundaries"] = ib_cfg
                    out.append(
                        SpecDocument(
                            file_path=d.file_path,
                            frontmatter=fm,
                            body=d.body,
                            doc_type=d.doc_type,
                            doc_id=d.doc_id,
                            title=d.title,
                        )
                    )
                elif cmp_deny_core and d.doc_id == "CMP-GW-HELPER":
                    fm = dict(d.frontmatter)
                    fm["import_boundary"] = {"deny": ["CNT-CORE"]}
                    out.append(
                        SpecDocument(
                            file_path=d.file_path,
                            frontmatter=fm,
                            body=d.body,
                            doc_type=d.doc_type,
                            doc_id=d.doc_id,
                            title=d.title,
                        )
                    )
                else:
                    out.append(d)
            return out

        # 1. Container-level ratchet: 4 raw rows collapse to 2 distinct import sites
        v_ok, s_ok = evaluate_import_boundaries(eidos_dir, repo_root=repo, documents=_load_docs(max_imports=2))
        assert v_ok == []
        assert s_ok == []

        v_over, s_over = evaluate_import_boundaries(eidos_dir, repo_root=repo, documents=_load_docs(max_imports=1))
        assert len(v_over) == 1
        assert v_over[0]["observed_imports"] == 2
        assert v_over[0]["evidence"] == [
            "src/gw/helper.cs:4 -> namespace:Core.Common",
            "src/gw/helper.cs:5 -> namespace:Core.Other",
        ]
        assert s_over == []

        v_shrink, s_shrink = evaluate_import_boundaries(eidos_dir, repo_root=repo, documents=_load_docs(max_imports=3))
        assert v_shrink == []
        assert len(s_shrink) == 1
        assert s_shrink[0]["observed_imports"] == 2
        assert s_shrink[0]["suggested_max_imports"] == 2

        # 2. Component-level CMP-*.import_boundary.deny against CNT-CORE also deduplicates to 2 sites
        v_cmp, _ = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_docs(max_imports=2, enforce_tier_deny=False, cmp_deny_core=True)
        )
        assert len(v_cmp) == 1
        assert v_cmp[0]["source"] == "CMP-GW-HELPER"
        assert v_cmp[0]["target"] == "CNT-CORE"
        assert v_cmp[0]["observed_imports"] == 2

        # 3. Active-violation shrink-candidate deduplication (enforce_tier_deny=True, max_imports=3)
        # must count 2 distinct sites (not 4 raw rows), while removing the deny rule (enforce_tier_deny=False)
        # makes the ratchet entry stale and emits action='remove_entry' with observed_imports=0.
        v_dedup, s_dedup = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_docs(max_imports=3, enforce_tier_deny=True)
        )
        assert v_dedup == []
        assert len(s_dedup) == 1
        assert s_dedup[0]["observed_imports"] == 2
        assert s_dedup[0]["suggested_max_imports"] == 2

        v_fb, s_fb = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_docs(max_imports=3, enforce_tier_deny=False)
        )
        assert v_fb == []
        assert len(s_fb) == 1
        assert s_fb[0]["observed_imports"] == 0
        assert s_fb[0]["suggested_max_imports"] == 0
        assert s_fb[0]["action"] == "remove_entry"

        # 4. Stale CMP-source ratchet entries (when no deny rule forbids CMP-GW-HELPER -> CNT-CORE,
        # or when explicitly allowed) emit observed_imports=0 and action='remove_entry'.
        def _load_cmp_ratchet_docs(*, max_imports: int, allow_only_unrelated: bool = False) -> list[SpecDocument]:
            docs = [parse_spec_file(fp) for fp in sorted(eidos_dir.rglob("*.md"))]
            out: list[SpecDocument] = []
            for d in docs:
                if d.file_path.resolve() == arch_path.resolve():
                    fm = dict(d.frontmatter)
                    fm["import_boundaries"] = {
                        "ratchet_baseline": [
                            {
                                "source": "CMP-GW-HELPER",
                                "target": "CNT-CORE",
                                "max_imports": max_imports,
                                "reason": "Legacy component namespace coupling",
                            }
                        ]
                    }
                    out.append(
                        SpecDocument(
                            file_path=d.file_path,
                            frontmatter=fm,
                            body=d.body,
                            doc_type=d.doc_type,
                            doc_id=d.doc_id,
                            title=d.title,
                        )
                    )
                elif allow_only_unrelated and d.doc_id == "CMP-GW-HELPER":
                    fm = dict(d.frontmatter)
                    fm["import_boundary"] = {"allow": ["CNT-CORE"]}
                    out.append(
                        SpecDocument(
                            file_path=d.file_path,
                            frontmatter=fm,
                            body=d.body,
                            doc_type=d.doc_type,
                            doc_id=d.doc_id,
                            title=d.title,
                        )
                    )
                else:
                    out.append(d)
            return out

        v_cmp_fb, s_cmp_fb = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_cmp_ratchet_docs(max_imports=3)
        )
        assert v_cmp_fb == []
        assert len(s_cmp_fb) == 1
        assert s_cmp_fb[0]["observed_imports"] == 0
        assert s_cmp_fb[0]["suggested_max_imports"] == 0
        assert s_cmp_fb[0]["action"] == "remove_entry"

        v_cmp_allow_fb, s_cmp_allow_fb = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_cmp_ratchet_docs(max_imports=3, allow_only_unrelated=True)
        )
        assert v_cmp_allow_fb == []
        assert len(s_cmp_allow_fb) == 1
        assert s_cmp_allow_fb[0]["observed_imports"] == 0
        assert s_cmp_allow_fb[0]["action"] == "remove_entry"
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Section 3: Public surface & source path containment
# ---------------------------------------------------------------------------


def test_public_surface_ts_js_and_rust_reexports(tmp_path: Path) -> None:
    """PublicSurfaceValidator resolves TS/JS barrel/aliased/namespace/type/CJS re-exports and Rust pub use re-exports."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 4
    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()

    repo = tmp_path / "reexport_repo"
    eidos_dir = repo / "eidos"
    write_text(
        eidos_dir / "system.md",
        "---\ntype: product/system\nid: SYS-REEXP\ntitle: Reexport Sys\nstatus: active\narchetypes: [library]\n---\n# Sys\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "cnt-sdk.md",
        "---\ntype: tech/container\nid: CNT-SDK\ntitle: SDK\nstatus: active\ncontainer_type: library\nruntime: polyglot\nsource_path: src\n---\n# SDK\n",
    )

    # TS barrel file with aliased re-exports, local re-exports, type re-exports, and namespace re-export
    write_text(
        repo / "src" / "index.ts",
        'export { createClient, publicRun as runApp, default as DefaultClient } from "./impl";\n'
        'export type { UserRecord, RawOrder as Order } from "./types";\n'
        'export { type SessionToken, type InternalId as PublicId } from "./auth";\n'
        'export * as implNs from "./ns";\n'
        "function localHelper(): void {}\n"
        "const secretVal = 42;\n"
        "export { localHelper, secretVal as exposedVal };\n",
    )
    write_text(
        repo / "src" / "cjs_barrel.js",
        "const rawFn = () => 1;\n"
        "const makeStore = () => ({});\n"
        "module.exports = { makeStore, aliasFn: rawFn };\n"
        "exports.extraExport = true;\n",
    )
    write_text(
        repo / "src" / "lib.rs",
        "pub use crate::engine::Engine;\n"
        "pub use crate::engine::OldName as NewName;\n"
        "pub use crate::core::{Alpha, Beta as Gamma, nested::{Delta, Eps as Zeta}, self};\n"
        "pub(crate) use crate::internal::CrateHelper;\n"
        "pub use crate::traits::MyTrait as _;\n"
        "use crate::private::SecretItem;\n",
    )

    write_text(
        eidos_dir / "architecture" / "components" / "cmp-web.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-WEB\n"
        "title: Web Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/index.ts\n"
        "---\n"
        "# Web Barrel\n\n"
        "## Public Surface\n\n"
        "* `createClient()`\n"
        "* `runApp()`\n"
        "* `DefaultClient`\n"
        "* `UserRecord`\n"
        "* `Order`\n"
        "* `SessionToken`\n"
        "* `PublicId`\n"
        "* `implNs`\n"
        "* `localHelper()`\n"
        "* `exposedVal`\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-cjs.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-CJS\n"
        "title: CJS Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/cjs_barrel.js\n"
        "---\n"
        "# CJS Barrel\n\n"
        "## Public Surface\n\n"
        "* `makeStore()`\n"
        "* `aliasFn()`\n"
        "* `extraExport`\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-rs.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-RS\n"
        "title: Rust Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/lib.rs\n"
        "---\n"
        "# Rust Barrel\n\n"
        "## Public Surface\n\n"
        "* `Engine`\n"
        "* `NewName`\n"
        "* `Alpha`\n"
        "* `Gamma`\n"
        "* `Delta`\n"
        "* `Zeta`\n"
        "* `core`\n"
        "* `CrateHelper`\n",
    )

    validator = SpecValidator()
    rep = validator.validate_directory(eidos_dir, check_import_boundaries=False)
    assert rep.is_clean, f"Expected clean re-export Public Surface validation: {rep.broken_references}"

    # Negative check: original pre-alias names and private Rust `use` must STILL trigger drift
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-web.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-WEB\n"
        "title: Web Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/index.ts\n"
        "---\n"
        "# Web Barrel\n\n"
        "## Public Surface\n\n"
        "* `publicRun()`\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-rs.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-RS\n"
        "title: Rust Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/lib.rs\n"
        "---\n"
        "# Rust Barrel\n\n"
        "## Public Surface\n\n"
        "* `SecretItem`\n"
        "* `OldName`\n",
    )
    bad_rep = validator.validate_directory(eidos_dir, check_import_boundaries=False)
    joined = "\n".join(bad_rep.broken_references)
    assert "publicRun" in joined
    assert "SecretItem" in joined
    assert "OldName" in joined


def test_public_surface_ts_and_ruby_polyglot_base_classes(tmp_path: Path) -> None:
    """PublicSurfaceValidator extracts TS abstract/extends+implements and Ruby '< Super' base classes."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 5

    ts_src = (
        "export class BaseController { handle(): void {} }\n"
        "export interface Disposable { dispose(): void; }\n"
        "export abstract class UserCtrl extends BaseController implements Disposable {\n"
        "  abstract run(): void;\n"
        "}\n"
    )
    ts_bases = PublicSurfaceValidator._extract_polyglot_base_classes(ts_src, ".ts")
    assert ts_bases.get("UserCtrl") == {"BaseController", "Disposable"}

    rb_src = "class BaseCtrl\n  def render\n  end\nend\n\nclass UserCtrl < BaseCtrl\n  def show\n  end\nend\n"
    rb_bases = PublicSurfaceValidator._extract_polyglot_base_classes(rb_src, ".rb")
    assert rb_bases.get("UserCtrl") == {"BaseCtrl"}

    # End-to-end PublicSurfaceValidator check with Ruby inherited method
    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
    repo = tmp_path / "rb_repo"
    ed = repo / "eidos"
    write_text(repo / "src" / "ctrl.rb", rb_src)
    cmp_doc = SpecDocument(
        file_path=ed / "architecture" / "components" / "cmp-rb.md",
        frontmatter={
            "type": "tech/component",
            "id": "CMP-RB",
            "title": "Ruby Controller",
            "container": "CNT-WEB",
            "status": "active",
            "source_path": "src/ctrl.rb",
        },
        body="# Ruby Controller\n\n## Public Surface\n* `UserCtrl.show`\n* `UserCtrl.render`\n",
        doc_type="tech/component",
        doc_id="CMP-RB",
    )
    rep = ValidationReport(documents=[cmp_doc])
    PublicSurfaceValidator()._verify_entity_public_surface(cmp_doc, repo, ed, rep)
    assert rep.broken_references == []


def test_public_surface_rust_use_visibility_distinguishes_pub_crate_and_self(tmp_path: Path) -> None:
    """Rust pub use -> CNT+CMP, pub(crate)/pub(super)/pub(in ...) -> CMP only, pub(self)/pub(in self) -> neither."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 6
    assert PublicSurfaceValidator._PUBLIC_SURFACE_EXTRACTOR_VERSION == PUBLIC_SURFACE_EXTRACTOR_VERSION

    rs_file = write_text(
        tmp_path / "src" / "lib.rs",
        "pub use crate::inner::PublicExport;\n"
        "pub(crate) use crate::inner::CrateInternalExport;\n"
        "pub(super) use crate::inner::SuperInternalExport;\n"
        "pub(in crate::core) use crate::inner::InPathExport;\n"
        "pub(self) use crate::inner::SelfPrivateExport;\n"
        "pub(in self) use crate::inner::InSelfPrivateExport;\n"
        "pub ( in self ) use crate::inner::SpacedInSelfExport;\n"
        "use crate::inner::PlainPrivateImport;\n",
    )

    pub_syms, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_file, include_component_internal=False
    )
    cmp_syms, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_file, include_component_internal=True
    )

    # Container-public surface (CNT-*): ONLY plain `pub use`
    assert "PublicExport" in pub_syms
    assert "CrateInternalExport" not in pub_syms
    assert "SuperInternalExport" not in pub_syms
    assert "InPathExport" not in pub_syms
    assert "SelfPrivateExport" not in pub_syms
    assert "InSelfPrivateExport" not in pub_syms
    assert "SpacedInSelfExport" not in pub_syms
    assert "PlainPrivateImport" not in pub_syms

    # Component surface (CMP-*): plain `pub use` + crate/super/in-path, NEVER `pub(self)` / `pub(in self)` / plain `use`
    assert "PublicExport" in cmp_syms
    assert "CrateInternalExport" in cmp_syms
    assert "SuperInternalExport" in cmp_syms
    assert "InPathExport" in cmp_syms
    assert "SelfPrivateExport" not in cmp_syms
    assert "InSelfPrivateExport" not in cmp_syms
    assert "SpacedInSelfExport" not in cmp_syms
    assert "PlainPrivateImport" not in cmp_syms


def test_public_surface_rust_cfg_test_and_private_mod_pub_use_excluded(tmp_path: Path) -> None:
    """#[cfg(test)] and private/pub(self) mod `pub use` re-exports do not leak into ## Public Surface."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 7
    assert PublicSurfaceValidator._PUBLIC_SURFACE_EXTRACTOR_VERSION == PUBLIC_SURFACE_EXTRACTOR_VERSION

    rs_file = write_text(
        tmp_path / "src" / "lib.rs",
        "pub use crate::inner::TopLevelPub;\n"
        "pub mod api {\n"
        "    pub use crate::inner::PubInPubMod;\n"
        "}\n"
        "pub(crate) mod crate_internal {\n"
        "    pub use crate::inner::PubInCrateMod;\n"
        "}\n"
        "#[cfg(test)]\n"
        "pub use crate::inner::CfgTestDirectReexport;\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    pub use crate::inner::PubUseInCfgTestMod;\n"
        "}\n"
        "#[cfg(test)]\n"
        "pub mod pub_tests {\n"
        "    pub use crate::inner::PubUseInCfgTestPubMod;\n"
        "}\n"
        "pub mod inner_attr_tests {\n"
        "    #![cfg(test)]\n"
        "    pub use crate::inner::PubUseInInnerCfgTestMod;\n"
        "}\n"
        "mod private_mod {\n"
        "    pub use crate::inner::PubUseInPrivateMod;\n"
        "}\n"
        "pub(self) mod self_mod {\n"
        "    pub use crate::inner::PubUseInSelfMod;\n"
        "}\n"
        "pub(in self) mod in_self_mod {\n"
        "    pub use crate::inner::PubUseInInSelfMod;\n"
        "}\n",
    )

    pub_syms, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_file, include_component_internal=False
    )
    cmp_syms, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_file, include_component_internal=True
    )

    # Container-public surface: top-level `pub use` + `pub mod { pub use }` ONLY
    assert "TopLevelPub" in pub_syms
    assert "PubInPubMod" in pub_syms
    assert "PubInCrateMod" not in pub_syms

    # Component surface includes `pub(crate) mod { pub use }` too
    assert "TopLevelPub" in cmp_syms
    assert "PubInPubMod" in cmp_syms
    assert "PubInCrateMod" in cmp_syms

    # Test-gated and private/pub(self) module re-exports must be excluded from BOTH scopes
    excluded = (
        "CfgTestDirectReexport",
        "PubUseInCfgTestMod",
        "PubUseInCfgTestPubMod",
        "PubUseInInnerCfgTestMod",
        "PubUseInPrivateMod",
        "PubUseInSelfMod",
        "PubUseInInSelfMod",
    )
    for leaked in excluded:
        assert leaked not in pub_syms, f"{leaked} leaked into pub_syms"
        assert leaked not in cmp_syms, f"{leaked} leaked into cmp_syms"

    # File-level `#![cfg(test)]` suppresses all `pub use` in the file
    rs_test_file = write_text(
        tmp_path / "src" / "test_only.rs",
        "#![cfg(test)]\npub use crate::inner::FileCfgTestReexport;\n",
    )
    pub_t, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_test_file, include_component_internal=False
    )
    cmp_t, _, _, _, _ = PublicSurfaceValidator._extract_cached_public_surface_symbols(
        rs_test_file, include_component_internal=True
    )
    assert "FileCfgTestReexport" not in pub_t
    assert "FileCfgTestReexport" not in cmp_t


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_source_path_traversal_symlink_containment_and_nonexistent_roots(tmp_path: Path) -> None:
    """resolve_all_source_paths and _safe_glob reject absolute/traversal/external symlinks, handle loops and repo-internal links."""
    # Defensive edge case: nonexistent roots do not crash
    missing = tmp_path / "does_not_exist"
    assert resolve_all_source_paths(missing, missing / "eidos", "src/a.py") == []

    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    eidos_dir.mkdir(parents=True)
    ok_file = write_text(repo / "src" / "ok.py", "def run(): pass\n")
    outside_file = write_text(tmp_path / "outside_secret.py", "SECRET = 1\n")

    # External symlink inside repo
    ext_link = repo / "src" / "leak.py"
    ext_link.symlink_to(outside_file)

    # Valid internal symlink inside repo
    in_link = repo / "src" / "alias.py"
    in_link.symlink_to(ok_file)

    # Symlink loop inside repo (MEM-GUARD-PYTHON-3-11-3-12-PATH-RESOLVE-F969)
    loop_a = repo / "src" / "loop_a.py"
    loop_b = repo / "src" / "loop_b.py"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    # Absolute paths and traversal attempts must return []
    assert resolve_all_source_paths(repo, eidos_dir, "/etc/hosts") == []
    assert resolve_all_source_paths(repo, eidos_dir, str(outside_file)) == []
    assert resolve_all_source_paths(repo, eidos_dir, "../outside_secret.py") == []
    assert resolve_all_source_paths(repo, eidos_dir, "../../etc/hosts") == []
    assert resolve_all_source_paths(repo, eidos_dir, "../../etc/hos*") == []
    assert resolve_all_source_paths(repo, eidos_dir, "../outside_*.py") == []
    assert resolve_all_source_paths(repo, eidos_dir, "src/../outside_secret.py") == []
    assert resolve_all_source_paths(repo, eidos_dir, r"C:\Windows\win.ini") == []
    assert resolve_all_source_paths(repo, eidos_dir, r"\\server\share\file.py") == []
    assert _safe_glob(repo, "../outside_*.py") == []
    assert _safe_glob(repo, "../../etc/hos*") == []
    assert _safe_glob(repo, "/etc/hos*") == []

    # External symlink and symlink loops must be rejected without crashing
    assert resolve_all_source_paths(repo, eidos_dir, "src/leak.py") == []
    assert resolve_all_source_paths(repo, eidos_dir, "src/loop_a.py") == []
    glob_matches = resolve_all_source_paths(repo, eidos_dir, "src/*.py")
    assert ok_file in glob_matches
    assert in_link in glob_matches
    assert ext_link not in glob_matches
    assert loop_a not in glob_matches

    # Brace glob mixing unsafe and safe items returns only the safe in-repo match
    mixed = resolve_all_source_paths(repo, eidos_dir, "{/etc/hosts,../outside_secret.py,src/ok.py}")
    assert mixed == [ok_file]

    # Repo-internal symlinks inside eidos/ pointing into repo_root match consistently for literal and glob patterns
    linked_dir = eidos_dir / "linked"
    linked_dir.mkdir(parents=True)
    internal_link = linked_dir / "ok.py"
    internal_link.symlink_to(ok_file)
    external_link = linked_dir / "leak.py"
    external_link.symlink_to(outside_file)

    assert resolve_all_source_paths(repo, eidos_dir, "linked/ok.py") == [internal_link]
    assert resolve_all_source_paths(repo, eidos_dir, "linked/*.py") == [internal_link]
    assert resolve_all_source_paths(repo, eidos_dir, "linked/leak.py") == []
    assert _safe_glob(eidos_dir, "linked/*.py") == []
    assert _safe_glob(eidos_dir, "linked/*.py", allowed_roots=(repo,)) == [internal_link]


# ---------------------------------------------------------------------------
# Section 4: Mermaid extraction & QuickJS URL polyfill
# ---------------------------------------------------------------------------


def test_extract_mermaid_blocks_inline_and_unclosed_fences() -> None:
    """extract_mermaid_blocks ignores line-leading inline backtick spans, comments, and nested outer fences."""
    inline_body = "```mermaid``` is Markdown syntax.\n\n```mermaid\nflowchart TD\n  A --> --> B\n```\n"
    inline_blocks = extract_mermaid_blocks(inline_body)
    assert len(inline_blocks) == 1
    assert "A --> --> B" in inline_blocks[0].code

    commented_body = "<!--\n```mermaid\nflowchart TD\n  X -.- Y\n```\n-->\n\n```mermaid\nflowchart TD\n  P --> Q\n```\n"
    commented_blocks = extract_mermaid_blocks(commented_body)
    assert len(commented_blocks) == 1
    assert "P --> Q" in commented_blocks[0].code

    tilde_body = "~~~mermaid\nflowchart TD\n  L --> M\n~~~\n"
    assert len(extract_mermaid_blocks(tilde_body)) == 1

    # Properly closed outer Markdown fences MUST skip embedded mermaid examples
    closed_md_body = "````markdown\n```mermaid\nflowchart TD\n  A --> B\n```\n````\n"
    assert extract_mermaid_blocks(closed_md_body) == []


def test_mermaid_quickjs_url_polyfill_and_whatwg_edge_cases() -> None:
    """QuickJS Mermaid validator accepts valid click/link URLs, rejects syntax errors, and handles WHATWG URL edge cases."""
    assert _is_quickjs_available(), "quickjs-ng must be installed in test environment"

    flowchart = 'flowchart LR\n  A[Start] --> B[End]\n  click A "https://example.com/docs?ref=1#top"\n'
    class_diag = 'classDiagram\n  class Shape\n  link Shape "https://example.com" "Tip"\n'
    gantt_diag = (
        "gantt\n"
        "  title Release Plan\n"
        "  section Build\n"
        "  Task A :a1, 2026-01-01, 3d\n"
        '  click a1 href "https://example.com/tasks/a1"\n'
    )
    rel_click = 'flowchart TD\n  A --> B\n  click A "/docs/overview"\n'

    assert validate_mermaid_diagram(flowchart) == (True, "")
    assert validate_mermaid_diagram(class_diag) == (True, "")
    assert validate_mermaid_diagram(gantt_diag) == (True, "")
    assert validate_mermaid_diagram(rel_click) == (True, "")

    ok_bad, err_bad = validate_mermaid_diagram("flowchart LR\n  A --> --> B\n")
    assert not ok_bad and err_bad

    # Verify the URL polyfill directly inside QuickJS
    import quickjs

    from eidos.core.spec.mermaid_validator import _QUICKJS_DOM_SHIM

    ctx = quickjs.Context()
    ctx.eval(_QUICKJS_DOM_SHIM)
    assert ctx.eval('new URL("https://example.com:8443/a/b/../c?k=v#h").href') == "https://example.com:8443/a/c?k=v#h"
    assert ctx.eval('new URL("https://example.com:443/x").origin') == "https://example.com"
    assert ctx.eval('new URL("sub/page.html", "https://example.com/docs/index.html").href') == (
        "https://example.com/docs/sub/page.html"
    )
    assert ctx.eval('new URL("http://example.com/p").toString()') == "http://example.com/p"
    assert (
        ctx.eval(
            '(() => { try { new URL("not a valid url"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )
    assert (
        ctx.eval(
            '(() => { try { new URL("https://"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )

    # Empty input & same-scheme empty rest with base
    assert ctx.eval('new URL("", "https://example.com/a/b").href') == "https://example.com/a/b"
    assert ctx.eval('new URL("https:", "https://example.com/a/b").href') == "https://example.com/a/b"
    assert (
        ctx.eval('(() => { try { new URL(""); return false; } catch (e) { return e instanceof TypeError; } })()')
        is True
    )

    # Preserve empty internal path segments during dot-segment normalization
    assert ctx.eval('new URL("https://example.com/a//b").href') == "https://example.com/a//b"
    assert ctx.eval('new URL("https://example.com/a//").href') == "https://example.com/a//"
    assert ctx.eval('new URL("https://example.com/a//../b").href') == "https://example.com/a/b"

    # Relative resolution against opaque non-hierarchical base throws TypeError (except #fragment)
    assert (
        ctx.eval(
            '(() => { try { new URL("foo", "mailto:user@example.com"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )
    assert (
        ctx.eval(
            '(() => { try { new URL("", "mailto:user@example.com"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )
    assert ctx.eval('new URL("#frag", "mailto:user@example.com").href') == "mailto:user@example.com#frag"

    # Reject unbracketed colons in hostnames; preserve IPv6 and empty-username password authorities
    assert (
        ctx.eval(
            '(() => { try { new URL("http://a:b:80/"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )
    assert ctx.eval('new URL("http://[::1]:8080/a").href') == "http://[::1]:8080/a"
    assert ctx.eval('new URL("http://:secret@example.com/").href') == "http://:secret@example.com/"


# ---------------------------------------------------------------------------
# Section 5: Markdown tables & comment/brace/raw-string scanners
# ---------------------------------------------------------------------------


def test_markdown_tables_across_contract_protocols(tmp_path: Path) -> None:
    """GFM pipe tables work across shared parity, OpenAPI, REST HTTP, JSON-RPC, WSDL, SQL, and WebSocket."""
    # 1. Low-level iter_markdown_section_rows edge cases: escaped \|, backtick code, GFM tables
    complex_tbl = (
        "| Method | Path | Auth |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/items` | Required |\n"
        "| `POST` | `/items` | Admin \\| Owner |\n"
    )
    rows = [(cells, in_d, is_first) for _, cells, in_d, is_first in iter_markdown_section_rows(complex_tbl) if cells]
    assert rows == [
        (["Method", "Path", "Auth"], True, True),
        (["GET", "/items", "Required"], True, False),
        (["POST", "/items", "Admin | Owner"], True, False),
    ]

    # Single-line row with inline escaped `\|` must stay 3 cells without splitting on `\|`
    escaped_single = "| Method | Path | Notes |\n| --- | --- | --- |\n| `GET` | `/items` | Accepts a \\| b values |\n"
    esc_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(escaped_single) if cells]
    assert esc_rows == [["Method", "Path", "Notes"], ["GET", "/items", "Accepts a | b values"]]

    # Standard 2-column GFM table
    ml_hdr_tbl = (
        "| Operation | Description |\n| --- | --- |\n| `CreateOrder` | Creates order |\n| `GhostOp` | Removed |\n"
    )
    hdr_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(ml_hdr_tbl) if cells]
    assert hdr_rows == [
        ["Operation", "Description"],
        ["CreateOrder", "Creates order"],
        ["GhostOp", "Removed"],
    ]

    # 2. check_forward_and_reverse_symbols (used by WSDL, Avro, SQL, JSON Schema, code_interface, tRPC, WS, MCP, CLI)
    wsdl = write_text(
        tmp_path / "svc.wsdl",
        '<definitions xmlns="http://schemas.xmlsoap.org/wsdl/">'
        '<portType name="OrderPort"><operation name="CreateOrder"/></portType>'
        '<service name="OrderService"/>'
        "</definitions>\n",
    )
    wsdl_doc = make_contract_doc(
        tmp_path,
        "CTR-WSDL-ML",
        "wsdl",
        "svc.wsdl",
        "# Order WSDL\n\n## Operations\n"
        "| Operation | Notes |\n"
        "| --- | --- |\n"
        "| `OrderService` | Root SOAP service |\n"
        "| `CreateOrder` | Creates an order |\n"
        "| `PhantomSoapOp` | Stale entry |\n",
    )
    wsdl_rep = ValidationReport()
    verify_wsdl_contract(wsdl_doc, wsdl, wsdl_rep)
    assert any("PhantomSoapOp" in e for e in wsdl_rep.broken_references)
    assert not any("CreateOrder" in e for e in wsdl_rep.broken_references)

    # SQL DDL with GFM table
    sql = write_text(tmp_path / "schema.sql", "CREATE TABLE orders (id INT);\n")
    sql_doc = make_contract_doc(
        tmp_path,
        "CTR-SQL-ML",
        "sql_ddl",
        "schema.sql",
        "# DB Schema\n\n## Tables\n"
        "| Table | Purpose |\n"
        "| --- | --- |\n"
        "| `orders` | Stores orders |\n"
        "| `ghost_table` | Removed table |\n",
    )
    sql_rep = ValidationReport()
    verify_sql_ddl_contract(sql_doc, sql, sql_rep)
    assert any("ghost_table" in e for e in sql_rep.broken_references)
    assert not any("'orders'" in e for e in sql_rep.broken_references)

    # 3. OpenAPI GFM table catches phantom route
    openapi = write_text(
        tmp_path / "openapi.yaml",
        "openapi: 3.0.0\ninfo:\n  title: API\n  version: 1.0.0\npaths:\n  /users:\n    get:\n      summary: List\n",
    )
    oas_doc = make_contract_doc(
        tmp_path,
        "CTR-OAS-ML",
        "openapi",
        "openapi.yaml",
        "# API\n\n## Endpoints\n"
        "| Method | Path | Summary |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/users` | List users |\n"
        "| `DELETE` | `/phantom` | Removed |\n",
    )
    oas_rep = ValidationReport()
    ContractParityValidator()._verify_rest_openapi_contract(oas_doc, openapi, oas_rep)
    assert any("/phantom" in e for e in oas_rep.broken_references)
    assert not any("/users" in e for e in oas_rep.broken_references)

    # 4. REST HTTP GFM table preserves auth column
    routes = ContractParityValidator()._extract_documented_rest_http_routes(
        "## Endpoints\n"
        "| Method | Path | Auth |\n"
        "| --- | --- | --- |\n"
        '| `GET` | `/orders` | `[Authorize(Roles = "Admin")]` |\n'
        "| `GET` | `/health` | Public |\n"
    )
    assert routes[("GET", "/orders")] == ("authorize", (), ("Admin",))
    assert routes[("GET", "/health")] == ("allow_anonymous", (), ())

    # 5. JSON-RPC GFM table catches phantom method
    rpc_manifest = write_text(tmp_path / "openrpc.json", '{"methods": [{"name": "ledger.balance"}]}\n')
    rpc_doc = make_contract_doc(
        tmp_path,
        "CTR-RPC-ML",
        "json_rpc_stdio",
        "openrpc.json",
        "# RPC\n\n## Methods\n"
        "| Method | Description |\n"
        "| --- | --- |\n"
        "| `ledger.balance` | Returns balance |\n"
        "| `ledger.ghost` | Stale RPC |\n",
    )
    rpc_rep = ValidationReport()
    ContractParityValidator()._verify_json_rpc_stdio_contract(rpc_doc, rpc_manifest, rpc_rep)
    assert any("ledger.ghost" in e for e in rpc_rep.broken_references)
    assert not any("ledger.balance" in e for e in rpc_rep.broken_references)

    # 6. Check direct check_forward_and_reverse_symbols with clean table produces zero drift
    clean_rep = ValidationReport()
    check_forward_and_reverse_symbols(
        wsdl_doc,
        "svc.wsdl",
        "| Operation | Notes |\n| --- | --- |\n| `CreateOrder` | Ok |\n",
        ["CreateOrder"],
        entity_label="WSDL symbol",
        table_header_re=r"\boperation\b",
        backtick_prefixes=("operation",),
        report=clean_rep,
    )
    assert clean_rep.broken_references == []


def test_markdown_table_headerless_row1_and_auth_column_not_poisoned() -> None:
    """Headerless tables keep row 1 and never assign auth_col_idx from row 1 description containing auth/security/access."""
    headerless_body = "| `GET` | `/api/auth/login` | User auth login |\n| --- | --- | --- |\n| `POST` | `/api/keys` | Public key rotation |\n"
    rows = list(
        iter_section_lines_with_auth_column(
            headerless_body,
            lambda cells, _line: any(c.startswith("/") for c in cells),
        )
    )
    assert len(rows) == 2
    assert rows[0][1] == ["GET", "/api/auth/login", "User auth login"]
    assert rows[0][2] == ""  # auth_col_idx was NOT assigned from "User auth login"
    assert rows[1][1] == ["POST", "/api/keys", "Public key rotation"]
    assert rows[1][2] == ""  # row 2 description "Public key rotation" does NOT become auth_cell="Public..."

    routes = ContractParityValidator()._extract_documented_rest_http_routes(headerless_body)
    assert ("GET", "/api/auth/login") in routes
    assert ("POST", "/api/keys") in routes
    assert routes[("GET", "/api/auth/login")] is None
    assert routes[("POST", "/api/keys")] is None

    # Headerless GFM table with "security" / "authorization" in row 1 description
    ml_headerless = (
        "| `GET` | `/api/auth/login` | User authorization and security flow |\n"
        "| --- | --- | --- |\n"
        "| `POST` | `/api/tokens` | Public token exchange |\n"
    )
    ml_routes = ContractParityValidator()._extract_documented_rest_http_routes(ml_headerless)
    assert ("GET", "/api/auth/login") in ml_routes and ml_routes[("GET", "/api/auth/login")] is None
    assert ("POST", "/api/tokens") in ml_routes and ml_routes[("POST", "/api/tokens")] is None


def test_markdown_table_empty_trailing_cells_and_escaped_pipes(tmp_path: Path) -> None:
    """split_markdown_table_cells and iter_markdown_section_rows preserve escaped pipes, backtick pipes, and empty trailing cells."""
    assert split_markdown_table_cells("| `realMethod` |  |") == ["`realMethod`", ""]
    assert split_markdown_table_cells("| `GET` | `/a` |  |") == ["`GET`", "`/a`", ""]
    assert split_markdown_table_cells(r"| GET | a \| b | Notes |") == ["GET", "a | b", "Notes"]
    assert split_markdown_table_cells("| GET | `a | b` | Notes |") == ["GET", "`a | b`", "Notes"]
    assert split_markdown_table_cells("| GET | `/users` |  |") == ["GET", "`/users`", ""]
    assert split_markdown_table_cells("| GET | `/users` |") == ["GET", "`/users`"]

    # Standard 2-column GFM table where rows have empty 2nd cell must NOT merge rows
    empty_trailing_tbl = "| Method | Description |\n| --- | --- |\n| `realMethod` |  |\n| `phantomMethod` |  |\n"
    parsed_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(empty_trailing_tbl) if cells]
    assert parsed_rows == [
        ["Method", "Description"],
        ["realMethod", ""],
        ["phantomMethod", ""],
    ]

    # End-to-end check_forward_and_reverse_symbols catches phantomMethod instead of merging it into Description
    doc = make_contract_doc(tmp_path, "CTR-EMPTY-CELL", "wsdl", "svc.wsdl", empty_trailing_tbl)
    rep = ValidationReport()
    check_forward_and_reverse_symbols(
        doc,
        "svc.wsdl",
        empty_trailing_tbl,
        ["realMethod"],
        entity_label="WSDL symbol",
        table_header_re=r"\bmethod\b",
        backtick_prefixes=("method",),
        report=rep,
    )
    assert any("phantomMethod" in e for e in rep.broken_references)

    # Markdown-style closing pipes on all rows still strip the single closing pipe cleanly
    md_pipe_tbl = (
        "| Method | Path | Notes |\n| --- | --- | --- |\n| `GET` | `/items` | Lists items |\n| `POST` | `/items` |  |\n"
    )
    md_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(md_pipe_tbl) if cells]
    assert md_rows == [
        ["Method", "Path", "Notes"],
        ["GET", "/items", "Lists items"],
        ["POST", "/items", ""],
    ]

    # Headerless 3-column GFM table where row 1 has empty 3rd cell and row 2 has filled 3rd cell
    hdrless_3col = "| `GET` | `/a` |  |\n| --- | --- | --- |\n| `POST` | `/b` | Required |\n"
    hdrless_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(hdrless_3col) if cells]
    assert hdrless_rows == [["GET", "/a", ""], ["POST", "/b", "Required"]]

    # End-to-end GFM table with multi-sentence notes and genuine empty trailing cell
    tbl = (
        "## Endpoints\n"
        "| Method | Path | Notes |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/users` | Lists users. Second sentence. |\n"
        "| `POST` | `/users` |  |\n"
    )
    rows = [cells for _, cells, _, _ in iter_markdown_section_rows(tbl) if cells]
    assert rows == [
        ["Method", "Path", "Notes"],
        ["GET", "/users", "Lists users. Second sentence."],
        ["POST", "/users", ""],
    ]
    routes = ContractParityValidator()._extract_documented_rest_http_routes(tbl)
    assert ("GET", "/users") in routes
    assert ("POST", "/users") in routes


def test_markdown_table_auth_annotations_and_fenced_code_preservation(tmp_path: Path) -> None:
    """GFM pipe tables preserve C# [Authorize]/[AllowAnonymous]/[HttpGet] annotations while skipping fenced code."""
    parity = ContractParityValidator()

    # 1. GFM pipe table with inline Authorize attribute annotation in Auth cell
    auth_tbl = (
        "## Endpoints\n"
        "| Method | Path | Auth |\n"
        "| --- | --- | --- |\n"
        '| `GET` | `/orders` | Requires authenticated session. Enforces `[Authorize(Roles = "Auditor")]`. |\n'
        "| `POST` | `/orders` | Public |\n"
    )
    rows = [cells for _, cells, _, _ in iter_markdown_section_rows(auth_tbl) if cells]
    assert rows == [
        ["Method", "Path", "Auth"],
        ["GET", "/orders", 'Requires authenticated session. Enforces `[Authorize(Roles = "Auditor")]`.'],
        ["POST", "/orders", "Public"],
    ]
    routes = parity._extract_documented_rest_http_routes(auth_tbl)
    assert routes[("GET", "/orders")] == ("authorize", (), ("Auditor",))
    assert routes[("POST", "/orders")] == ("allow_anonymous", (), ())

    # 2. GFM pipe table with parameterized path and auth column
    acct_tbl = (
        "## Endpoints\n"
        "| Method | Path | Auth |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/accounts` | Required |\n"
        "| `DELETE` | `/accounts/{id}` | Public |\n"
    )
    sep_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(acct_tbl) if cells]
    assert sep_rows == [
        ["Method", "Path", "Auth"],
        ["GET", "/accounts", "Required"],
        ["DELETE", "/accounts/{id}", "Public"],
    ]
    sep_routes = parity._extract_documented_rest_http_routes(acct_tbl)
    assert sep_routes[("GET", "/accounts")] == ("authorize", (), ())
    assert sep_routes[("DELETE", "/accounts/{*}")] == ("allow_anonymous", (), ())

    # 3. GFM table with multi-sentence Notes cell
    mid_tbl = "| Method | Notes | Auth |\n| --- | --- | --- |\n| `GET` | First detail. Second detail. | Required |\n"
    mid_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(mid_tbl) if cells]
    assert mid_rows == [
        ["Method", "Notes", "Auth"],
        ["GET", "First detail. Second detail.", "Required"],
    ]

    # 4. Fenced code block before table is skipped; auth and non-auth C# attributes in table cells preserved
    tbl_body = (
        "## Endpoints\n\n"
        "```csharp\n"
        '[Authorize(Policy = "FakeInFence")]\n'
        "```\n\n"
        "| Method | Path | Auth |\n"
        "| --- | --- | --- |\n"
        '| `GET` | `/orders` | Requires admin policy. `[Authorize(Policy = "Admin")]` |\n'
        '| `POST` | `/deploy` | `[Authorize(Roles = "Ops")]` |\n'
        "| `GET` | `/health` | `[AllowAnonymous]` |\n"
    )
    fenced_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(tbl_body) if cells]
    assert fenced_rows == [
        ["Method", "Path", "Auth"],
        ["GET", "/orders", 'Requires admin policy. `[Authorize(Policy = "Admin")]`'],
        ["POST", "/deploy", '[Authorize(Roles = "Ops")]'],
        ["GET", "/health", "[AllowAnonymous]"],
    ]

    http_attr_tbl = '| Endpoint | Attribute |\n| --- | --- |\n| Orders | `[HttpGet("/orders")]` |\n'
    http_rows = [cells for _, cells, _, _ in iter_markdown_section_rows(http_attr_tbl) if cells]
    assert http_rows == [["Endpoint", "Attribute"], ["Orders", '[HttpGet("/orders")]']]

    fenced_routes = parity._extract_documented_rest_http_routes(tbl_body)
    assert fenced_routes[("GET", "/orders")] == ("authorize", ("Admin",), ())
    assert fenced_routes[("POST", "/deploy")] == ("authorize", (), ("Ops",))
    assert fenced_routes[("GET", "/health")] == ("allow_anonymous", (), ())

    # End-to-end ASP.NET Core auth drift check: contradictions on table attributes MUST be caught
    cs_ctrl = write_text(
        tmp_path / "ContinuationAuthController.cs",
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.Mvc;\n\n"
        "[ApiController]\n"
        "public class ContinuationAuthController : ControllerBase\n"
        "{\n"
        "    [AllowAnonymous]\n"
        '    [HttpGet("/orders")]\n'
        "    public IActionResult ListOrders() => Ok();\n\n"
        '    [Authorize(Roles = "Ops")]\n'
        '    [HttpPost("/deploy")]\n'
        "    public IActionResult Deploy() => Ok();\n\n"
        "    [Authorize]\n"
        '    [HttpGet("/health")]\n'
        "    public IActionResult Health() => Ok();\n"
        "}\n",
    )
    doc_drift = make_contract_doc(
        tmp_path,
        "CTR-REST-F18",
        "rest_http",
        "ContinuationAuthController.cs",
        tbl_body,
    )
    rep_drift = ValidationReport()
    parity._verify_rest_http_contract(doc_drift, cs_ctrl, rep_drift)
    assert any("GET /orders" in e and "[Authorize]" in e for e in rep_drift.broken_references)
    assert any("GET /health" in e and "[AllowAnonymous]" in e for e in rep_drift.broken_references)
    assert not any("POST /deploy" in e for e in rep_drift.broken_references)


def test_strip_c_comments_go_raw_text_blocks_and_rust_br_cr(tmp_path: Path) -> None:
    """strip_c_comments handles Go raw backticks ending in '\\', Java/Kotlin/C# triple-quoted text blocks, and Rust br#/cr#."""
    # Go raw backtick ending in backslash
    go_src = "const dir = `C:\\foo\\` // real comment\nconst url = `https://a//b`\n"
    go_clean = strip_c_comments(go_src, is_go=True)
    assert "real comment" not in go_clean
    assert "https://a//b" in go_clean
    assert r"`C:\foo\`" in go_clean

    # End-to-end Go code_interface with raw backtick ending in `\` before interface
    go_file = write_text(
        tmp_path / "store.go",
        "package store\n"
        "const rootPath = `C:\\data\\`\n"
        "// type FakeIface interface { Fake() }\n"
        "type Store interface {\n"
        "    Load(id string) error\n"
        "}\n",
    )
    go_doc = make_contract_doc(
        tmp_path,
        "CTR-GO",
        "code_interface",
        "store.go",
        "# Go Store\n\n* `interface Store`\n* `method Load`\n",
    )
    go_rep = ValidationReport()
    verify_code_interface_contract(go_doc, go_file, go_rep)
    assert go_rep.broken_references == []

    # Java/Kotlin/C# triple-quoted text blocks
    java_src = (
        'String q = """\n'
        '  "url": "https://api.example.com//v1"\n'
        '  escaped \\"\\"\\" and \\""" /* keep */\n'
        '  """; // strip this\n'
        "int ok = 1;\n"
    )
    java_clean = strip_c_comments(java_src)
    assert "https://api.example.com//v1" in java_clean
    assert "/* keep */" in java_clean
    assert "strip this" not in java_clean
    assert "int ok = 1;" in java_clean

    # Rust br# and cr# raw strings
    rust_src = (
        'let a = br#"https://bytes.example.com//keep /* keep */"#; // strip a\n'
        'let b = cr##"https://cstr.example.com//keep "# still keep"##; // strip b\n'
        'let c = br"plain//keep"; // strip c\n'
    )
    rust_clean = strip_c_comments(rust_src, is_rust=True)
    assert "bytes.example.com//keep /* keep */" in rust_clean
    assert 'cstr.example.com//keep "# still keep' in rust_clean
    assert "plain//keep" in rust_clean
    assert "strip a" not in rust_clean and "strip b" not in rust_clean and "strip c" not in rust_clean

    assert _skip_rust_raw_string('br#"abc } def"# rest', 0) == len('br#"abc } def"#')
    assert _skip_rust_raw_string('cr#"abc } def"# rest', 0) == len('cr#"abc } def"#')
    assert _extract_brace_body('{ let x = br#"}"#; let y = cr#"}"#; } tail', 0, is_rust=True) == (
        ' let x = br#"}"#; let y = cr#"}"#; '
    )


def test_triple_quoted_and_cs_raw_string_scanning(tmp_path: Path) -> None:
    """Language-aware triple-quoted & C# 4+-quote raw strings work in strip_c_comments and _strip_brace_blocks."""
    # Kotlin: 3-quote raw strings (`\` never escapes `"`) and `""""hello"""` starts with 3 quotes + literal `"`
    kt_src = 'val p = """C:\\dir\\""" // strip kt1\nval q = """"hello""" // strip kt2\n'
    kt_clean = strip_c_comments(kt_src, is_raw_triple=True)
    assert "strip kt1" not in kt_clean
    assert "strip kt2" not in kt_clean
    assert r'"""C:\dir\"""' in kt_clean
    assert '""""hello"""' in kt_clean

    # Java: `""""hello"""` opens 3 quotes + literal `"`, and `\"""` escapes closing quotes
    java_src = 'String a = """"hello""" // strip j1\nString b = """escaped \\""" /* keep */"""; // strip j2\n'
    java_clean = strip_c_comments(java_src)
    assert "strip j1" not in java_clean
    assert "strip j2" not in java_clean
    assert "/* keep */" in java_clean

    # C#: 3-quote raw strings (`\` does not escape `"`) AND 4-quote raw strings (`""""...""""`)
    cs_src = (
        'var a = """C:\\dir\\"""; // strip cs1\n'
        'var b = """"\n'
        '  """ // keep inside 4-quote raw\n'
        "  \\\n"
        '  """"; // strip cs2\n'
    )
    cs_clean = strip_c_comments(cs_src, is_raw_triple=True, allow_multi_quote_raw=True)
    assert "strip cs1" not in cs_clean
    assert "strip cs2" not in cs_clean
    assert "keep inside 4-quote raw" in cs_clean

    # _strip_brace_blocks handles C# 4-quote raw strings and Kotlin trailing backslash without swallowing methods
    cs_chunk = 'void A() { var x = """" } """ } """"; var y = """C:\\}"""; } void B();'
    stripped_cs = _strip_brace_blocks(cs_chunk, is_raw_triple=True, allow_multi_quote_raw=True)
    assert "void A()" in stripped_cs and "void B();" in stripped_cs

    kt_chunk = 'fun a() { val x = """C:\\}"""; val y = """"hello}""" } fun b()'
    stripped_kt = _strip_brace_blocks(kt_chunk, is_raw_triple=True, allow_multi_quote_raw=False)
    assert "fun a()" in stripped_kt and "fun b()" in stripped_kt

    # End-to-end C# code_interface with 4-quote raw string containing `}` and `"""`
    cs_iface = write_text(
        tmp_path / "ITemplateStore.cs",
        "public interface ITemplateStore\n"
        "{\n"
        "    string Render()\n"
        "    {\n"
        '        var raw = """"\n'
        '            """ { "k": "}" } """\n'
        "            // not a comment\n"
        '            """";\n'
        '        var path = """C:\\templates\\""";\n'
        "        return raw + path;\n"
        "    }\n"
        "    void Save(string id);\n"
        "}\n",
    )
    cs_miss = make_contract_doc(
        tmp_path,
        "CTR-CS-RAW",
        "code_interface",
        "ITemplateStore.cs",
        "# Template Store\n\n* `interface ITemplateStore`\n* `method Render`\n",
    )
    cs_rep = ValidationReport()
    verify_code_interface_contract(cs_miss, cs_iface, cs_rep)
    assert any("Save" in e for e in cs_rep.broken_references)

    # End-to-end Kotlin code_interface with raw triple-quoted string ending in `\` and `""""hello"""`
    kt_iface = write_text(
        tmp_path / "PathProvider.kt",
        "interface PathProvider {\n"
        '    fun defaultDir(): String { val d = """C:\\work\\"""; val q = """"quoted}"""; return d + q }\n'
        "    fun resolve(name: String): String\n"
        "}\n",
    )
    kt_miss = make_contract_doc(
        tmp_path,
        "CTR-KT-RAW",
        "code_interface",
        "PathProvider.kt",
        "# Path Provider\n\n* `interface PathProvider`\n* `method defaultDir`\n",
    )
    kt_rep = ValidationReport()
    verify_code_interface_contract(kt_miss, kt_iface, kt_rep)
    assert any("resolve" in e for e in kt_rep.broken_references)


def test_brace_scanners_and_strip_c_comments_cs_raw_triple_quote_edge_cases(tmp_path: Path) -> None:
    """_extract_brace_body, _strip_brace_blocks, and strip_c_comments handle C# 4+/5-quote, empty, and quote-starting literals."""
    # Default kwargs: C# multi-line 4-quote and 5-quote raw strings containing `}` and `"""`
    cs_ml = '{ var a = """"\n  } """ }\n  """"; var b = """""\n  } """" }\n  """""; } tail'
    assert _extract_brace_body(cs_ml, 0) == ' var a = """"\n  } """ }\n  """"; var b = """""\n  } """" }\n  """""; '

    # Single-line 4-quote raw string, empty `""""""`, quote-starting `""""{"k": "}"}"""`, and raw `"""C:\}"""`
    mixed = '{ var a = """" } """ } """"; var e = """"""; var q = """"{"k": "}"}"""; var p = """C:\\}"""; } tail'
    assert (
        _extract_brace_body(mixed, 0)
        == ' var a = """" } """ } """"; var e = """"""; var q = """"{"k": "}"}"""; var p = """C:\\}"""; '
    )

    chunk = (
        'void A() { var a = """"\n  } """ }\n  """"; var e = """"""; '
        'var q = """"{"k": "}"}"""; var p = """C:\\}"""; } void B();'
    )
    stripped = _strip_brace_blocks(chunk)
    assert "void A()" in stripped and "void B();" in stripped

    # End-to-end C# code_interface with empty `""""""` and 4-quote raw string containing braces
    cs_iface = write_text(
        tmp_path / "IRawStore.cs",
        "public interface IRawStore\n"
        "{\n"
        "    string Format()\n"
        "    {\n"
        '        var empty = """""";\n'
        '        var raw = """"\n'
        '            } """ {\n'
        '            """";\n'
        "        return empty + raw;\n"
        "    }\n"
        "    void Persist(string key);\n"
        "}\n",
    )
    doc = make_contract_doc(
        tmp_path,
        "CTR-CS-BRACES",
        "code_interface",
        "IRawStore.cs",
        "# Raw Store\n\n* `interface IRawStore`\n* `method Format`\n",
    )
    rep = ValidationReport()
    verify_code_interface_contract(doc, cs_iface, rep)
    assert any("Persist" in e for e in rep.broken_references)

    # Quote-starting triple-quoted string `""""key": 1"""` (default kwargs AND allow_multi_quote_raw=True)
    quote_start = 'val j = """"key": 1""" // strip_qs\nval ok = 1;\n'
    for res in (
        strip_c_comments(quote_start),
        strip_c_comments(quote_start, allow_multi_quote_raw=True),
        strip_c_comments(quote_start, is_raw_triple=True, allow_multi_quote_raw=False),
    ):
        assert '""""key": 1"""' in res
        assert "strip_qs" not in res
        assert "val ok = 1;" in res

    # Empty `""""""` literal (including two on the same line)
    empty_lit = 'var a = """"""; var b = """"""; // strip_empty\nvar next = 2;\n'
    for res in (
        strip_c_comments(empty_lit),
        strip_c_comments(empty_lit, allow_multi_quote_raw=True),
        strip_c_comments(empty_lit, is_raw_triple=True, allow_multi_quote_raw=True),
    ):
        assert res.count('""""""') == 2
        assert "strip_empty" not in res
        assert "var next = 2;" in res

    # Raw backslash-ending `"""C:\"""` even with default kwargs AND followed by another triple-quoted string
    raw_bs = 'val p = """C:\\""" // strip_bs1\nval q = """hello""" // strip_bs2\n'
    res_default = strip_c_comments(raw_bs)
    assert r'"""C:\"""' in res_default
    assert '"""hello"""' in res_default
    assert "strip_bs1" not in res_default
    assert "strip_bs2" not in res_default

    # Java text block with escaped `\"""` still preserves inner comments and strips trailing comments
    java_tb = 'String s = """\n  foo \\""" /* keep_java */\n  """; // strip_java\nint x = 1;\n'
    res_java = strip_c_comments(java_tb)
    assert "/* keep_java */" in res_java
    assert "strip_java" not in res_java
    assert "int x = 1;" in res_java

    # C# 4-quote and 5-quote multi-line raw strings work with default kwargs too
    cs_raw = (
        'var s = """"\n  """ // keep_cs\n  """"; // strip_cs\nvar t = """""\n  """" // keep_5\n  """""; // strip_5\n'
    )
    res_cs = strip_c_comments(cs_raw)
    assert "keep_cs" in res_cs
    assert "keep_5" in res_cs
    assert "strip_cs" not in res_cs
    assert "strip_5" not in res_cs


def test_csharp_six_quote_single_line_raw_string_not_misparsed_as_empty(tmp_path: Path) -> None:
    """Single-line C# 11 6-quote raw strings are parsed to their matching closer while empty `\"\"\"\"\"\"` still works."""
    six_line = 'var s = """"""has """"" and } // not a comment""""""; // real_comment\nvar ok = 1;\n'
    open_idx = six_line.index('""""""')
    expected_end = six_line.index('"""""";') + 6
    assert _match_triple_or_raw_quote_end(six_line, open_idx, is_raw_triple=True, allow_multi_quote_raw=True) == (
        expected_end
    )

    for res in (
        strip_c_comments(six_line),
        strip_c_comments(six_line, is_raw_triple=True, allow_multi_quote_raw=True),
    ):
        assert '""""""has """"" and } // not a comment""""""' in res
        assert "real_comment" not in res
        assert "var ok = 1;" in res

    # Brace scanners must not terminate early on `}` inside single-line 6-quote raw string
    brace_src = '{ var s = """"""has """"" and } // not a comment""""""; } tail'
    assert _extract_brace_body(brace_src, 0) == ' var s = """"""has """"" and } // not a comment""""""; '
    stripped_blocks = _strip_brace_blocks(
        'void A() { var s = """"""has """"" and } // not a comment""""""; } void B();'
    )
    assert "void A()" in stripped_blocks and "void B();" in stripped_blocks

    # Actual empty triple-quoted string with NO closing 6-quote run later on the same line still returns idx + 6
    empty_single = 'var e = """"""; // strip_empty\nvar next = 2;\n'
    e_idx = empty_single.index('""""""')
    assert _match_triple_or_raw_quote_end(empty_single, e_idx, is_raw_triple=True, allow_multi_quote_raw=True) == (
        e_idx + 6
    )
    res_empty = strip_c_comments(empty_single, is_raw_triple=True, allow_multi_quote_raw=True)
    assert '""""""' in res_empty
    assert "strip_empty" not in res_empty
    assert "var next = 2;" in res_empty

    # Non-C# (allow_multi_quote_raw=False) preserves two empty `""""""` literals separated by a block comment
    kt_two_empty = 'val a = """"""; /* strip_mid */ val b = """""";\n'
    res_kt = strip_c_comments(kt_two_empty, is_raw_triple=True, allow_multi_quote_raw=False)
    assert "strip_mid" not in res_kt
    assert res_kt.count('""""""') == 2

    # Multiline 6-quote raw string still matches closing delimiter
    cs_ml6 = 'var m = """"""\n  """"" } // keep_ml6\n  """"""; // strip_ml6\n'
    res_ml6 = strip_c_comments(cs_ml6, is_raw_triple=True, allow_multi_quote_raw=True)
    assert "keep_ml6" in res_ml6
    assert "strip_ml6" not in res_ml6

    # End-to-end C# code_interface: `}` inside single-line 6-quote raw string must not truncate following interface methods
    cs_iface = write_text(
        tmp_path / "ISixQuoteStore.cs",
        "public interface ISixQuoteStore\n"
        "{\n"
        "    string Render()\n"
        "    {\n"
        '        return """"""has """"" and } // not a comment"""""";\n'
        "    }\n"
        "    void Persist(string key);\n"
        "}\n",
    )
    doc_miss = make_contract_doc(
        tmp_path,
        "CTR-CS-F16",
        "code_interface",
        "ISixQuoteStore.cs",
        "# Store\n\n* `interface ISixQuoteStore`\n* `method Render`\n",
    )
    rep_miss = ValidationReport()
    verify_code_interface_contract(doc_miss, cs_iface, rep_miss)
    assert any("Persist" in e and "not documented" in e for e in rep_miss.broken_references)


# ---------------------------------------------------------------------------
# Section 6: REST HTTP & OpenAPI contract parity
# ---------------------------------------------------------------------------


def test_rest_http_auth_expectation_auth_cell_precedence(tmp_path: Path) -> None:
    """_parse_doc_auth_expectation prioritizes explicit auth_cell and uses require_auth_name=True on description text."""
    parse = ContractParityValidator._parse_doc_auth_expectation

    # Repro: Depends(get_db) in description with Anonymous in auth_cell -> allow_anonymous
    assert parse("| GET | `/items` | Lists items via `Depends(get_db)` | Anonymous |", "Anonymous") == (
        "allow_anonymous",
        (),
        (),
    )
    # No auth_cell + non-auth Depends(get_db) in description -> None
    assert parse("| GET | `/items` | Lists items via `Depends(get_db)` |", "") is None
    # Authenticated in auth_cell + Depends(get_db) in description -> authorize with NO fake get_db policy
    assert parse("| GET | `/items` | Lists items via `Depends(get_db)` | Authenticated |", "Authenticated") == (
        "authorize",
        (),
        (),
    )
    # Explicit non-auth-named Depends(custom_gate) INSIDE auth_cell -> authorize with custom_gate policy
    assert parse("| GET | `/admin` | Admin | `Depends(custom_gate)` |", "Depends(custom_gate)") == (
        "authorize",
        ("custom_gate",),
        (),
    )
    # Auth-named Depends(get_current_user) without auth_cell -> still recognized
    assert parse("| GET | `/me` | Requires `Depends(get_current_user)` |", "") == (
        "authorize",
        ("get_current_user",),
        (),
    )

    # End-to-end REST HTTP parity with FastAPI Depends(get_db) + Anonymous contract row
    fa_py = write_text(
        tmp_path / "routes.py",
        "from fastapi import APIRouter, Depends\n"
        "router = APIRouter()\n\n"
        "@router.get('/items')\n"
        "async def list_items(db=Depends(get_db)):\n"
        "    return []\n",
    )
    doc = make_contract_doc(
        tmp_path,
        "CTR-FA-ANON",
        "rest_http",
        "routes.py",
        "# Items API\n\n"
        "| Method | Path | Description | Auth |\n"
        "| --- | --- | --- | --- |\n"
        "| `GET` | `/items` | Lists items via `Depends(get_db)` | Anonymous |\n",
    )
    rep = ValidationReport()
    ContractParityValidator()._verify_rest_http_contract(doc, fa_py, rep)
    assert rep.broken_references == [], f"Unexpected FastAPI auth drift: {rep.broken_references}"


def test_rest_http_table_backtick_routes_with_qualifiers_and_multiple_routes() -> None:
    """_extract_documented_rest_http_routes extracts backticked routes in table rows with qualifiers or multiple routes."""
    body = (
        "## Endpoints\n"
        "| Route | Description | Auth |\n"
        "| --- | --- | --- |\n"
        '| `GET /users` (paginated) | Unlike `GET /legacy`, lists users | `[Authorize(Roles = "Reader")]` |\n'
        "| `GET /items`, `POST /items` | Manage items | Required |\n"
        "| `GET /health?full=true` | Health probe | Public |\n"
    )
    routes = ContractParityValidator()._extract_documented_rest_http_routes(body)
    assert routes[("GET", "/users")] == ("authorize", (), ("Reader",))
    assert ("GET", "/legacy") not in routes
    assert routes[("GET", "/items")] == ("authorize", (), ())
    assert routes[("POST", "/items")] == ("authorize", (), ())
    assert routes[("GET", "/health")] == ("allow_anonymous", (), ())


def test_rest_http_notes_cross_ref_does_not_leak_row_auth() -> None:
    """Primary route rows do not leak row_auth onto cross-referenced routes in Notes columns."""
    body = (
        "## Endpoints\n"
        "| Method | Path | Notes | Auth |\n"
        "| --- | --- | --- | --- |\n"
        "| `POST` | `/users` | Follow up with `GET /health`, `GET /public/info`, or `GET /external/cb` "
        '| `[Authorize(Roles = "Admin")]` |\n'
        "| `GET` | `/health` | Health probe | Public |\n"
        "| `GET` | `/public/info` | Public metadata | Public |\n"
        "| `GET` | `/legacy/*` | Redirects to `GET /v2/home` | Required |\n"
        "| `GET` | `/v2/home` | Landing endpoint | Public |\n\n"
        "| Route | Notes | Auth |\n"
        "| --- | --- | --- |\n"
        "| `POST /orders` | Check status via `GET /status` | Required |\n"
        "| `GET /status` | Status check | Public |\n"
        '| `GET /items` (paginated) | See `GET /ping` for readiness | `[Authorize(Roles = "Reader")]` |\n'
        "| `GET /tags`, `POST /tags` | Manage tags; see `GET /ping` | Required |\n"
        "| `GET /ping` | Readiness probe | Public |\n"
    )
    routes = ContractParityValidator()._extract_documented_rest_http_routes(body)
    assert routes[("POST", "/users")] == ("authorize", (), ("Admin",))
    assert routes[("GET", "/health")] == ("allow_anonymous", (), ())
    assert routes[("GET", "/public/info")] == ("allow_anonymous", (), ())
    assert ("GET", "/external/cb") not in routes
    assert routes[("POST", "/orders")] == ("authorize", (), ())
    assert routes[("GET", "/status")] == ("allow_anonymous", (), ())
    assert routes[("GET", "/v2/home")] == ("allow_anonymous", (), ())
    assert routes[("GET", "/items")] == ("authorize", (), ("Reader",))
    assert routes[("GET", "/tags")] == ("authorize", (), ())
    assert routes[("POST", "/tags")] == ("authorize", (), ())
    assert routes[("GET", "/ping")] == ("allow_anonymous", (), ())
    assert ("GET", "/legacy/*") not in routes


def test_rest_http_prose_route_auth_does_not_leak_across_same_line_routes(tmp_path: Path) -> None:
    """Prose routes on the same line bound their auth snippets and truncate before contrast cues."""
    parity = ContractParityValidator()
    body = (
        "## Endpoints\n"
        '* `GET /health` (public) and `POST /orders` (`[Authorize(Roles = "Admin")]`)\n'
        "* `POST /pay` (`[Authorize]`) and `GET /ping` (`[AllowAnonymous]`)\n"
        '* `GET /status` is open, unlike admin routes requiring `[Authorize(Roles = "Admin")]` such as `POST /admin`.\n'
        '* `POST /checkout` (`[Authorize(Policy = "CanPay")]`), unlike legacy `[AllowAnonymous]` endpoints.\n'
    )
    routes = parity._extract_documented_rest_http_routes(body)
    assert routes[("GET", "/health")] is None
    assert routes[("POST", "/orders")] == ("authorize", (), ("Admin",))
    assert routes[("POST", "/pay")] == ("authorize", (), ())
    assert routes[("GET", "/ping")] == ("allow_anonymous", (), ())
    assert routes[("GET", "/status")] is None
    assert ("POST", "/admin") not in routes
    assert routes[("POST", "/checkout")] == ("authorize", ("CanPay",), ())

    # End-to-end ASP.NET Core verification: multi-route prose bullets produce zero false auth drift
    cs_ctrl = write_text(
        tmp_path / "OrdersController.cs",
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.Mvc;\n\n"
        "[ApiController]\n"
        "public class OrdersController : ControllerBase\n"
        "{\n"
        "    [AllowAnonymous]\n"
        '    [HttpGet("/health")]\n'
        "    public IActionResult Health() => Ok();\n\n"
        '    [Authorize(Roles = "Admin")]\n'
        '    [HttpPost("/orders")]\n'
        "    public IActionResult CreateOrder() => Ok();\n\n"
        "    [Authorize]\n"
        '    [HttpPost("/pay")]\n'
        "    public IActionResult Pay() => Ok();\n\n"
        "    [AllowAnonymous]\n"
        '    [HttpGet("/ping")]\n'
        "    public IActionResult Ping() => Ok();\n"
        "}\n",
    )
    doc_ok = make_contract_doc(
        tmp_path,
        "CTR-REST-F17",
        "rest_http",
        "OrdersController.cs",
        "# Orders API\n\n## Endpoints\n"
        '* `GET /health` (public) and `POST /orders` (`[Authorize(Roles = "Admin")]`)\n'
        "* `POST /pay` (`[Authorize]`) and `GET /ping` (`[AllowAnonymous]`)\n",
    )
    rep_ok = ValidationReport()
    parity._verify_rest_http_contract(doc_ok, cs_ctrl, rep_ok)
    assert rep_ok.broken_references == []


def test_rest_and_openapi_query_strings_and_optional_params(tmp_path: Path) -> None:
    """Query strings strip cleanly across REST HTTP & OpenAPI while preserving ASP.NET {id?} and Express :id? params."""
    # 1. Cell-level query-string routes (backticked and plain cells)
    qs_body = (
        "## Endpoints\n"
        "| Method | Path | Auth |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/items?page=1&limit=20` | Required |\n"
        "| GET | /health?full=true | Public |\n"
        "| POST /search?q=abc | Search items | Public |\n"
    )
    qs_routes = ContractParityValidator()._extract_documented_rest_http_routes(qs_body)
    assert qs_routes[("GET", "/items")] == ("authorize", (), ())
    assert qs_routes[("GET", "/health")] == ("allow_anonymous", (), ())
    assert qs_routes[("POST", "/search")] == ("allow_anonymous", (), ())

    # 2. Direct _strip_route_query_string helper & optional params
    assert _strip_route_query_string("/items?page=1&limit=20") == "/items"
    assert _strip_route_query_string("/users/{id?}") == "/users/{id?}"
    assert _strip_route_query_string("/users/{id?}/profile?tab=bio") == "/users/{id?}/profile"
    assert _strip_route_query_string("/users/{id:guid?}?v=2") == "/users/{id:guid?}"
    assert _strip_route_query_string("/users/:id?") == "/users/:id?"
    assert _strip_route_query_string("/users/:id?/profile") == "/users/:id?/profile"
    assert _strip_route_query_string("/users/:id?/profile?expand=1") == "/users/:id?/profile"
    assert _strip_route_query_string("/users/:id??expand=1") == "/users/:id?"
    assert _strip_route_query_string("/users/:id?expand=1") == "/users/:id"
    assert _strip_route_query_string("/docs/guide#intro") == "/docs/guide"

    opt_body = (
        "## Endpoints\n"
        "| Method | Path | Auth |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/users/{id?}` | Required |\n"
        "| `GET` | `/users/{id?}/profile?tab=bio` | Required |\n"
        "| `GET` | `/members/:id?/settings?expand=roles` | Public |\n"
        "| `POST /search/{slug?}/run?dryRun=true` | Run search | Required |\n"
        "| `DELETE /cache/:key?` | Clear cache | Required |\n\n"
        "- `GET /backtick/{id?}/details?full=1` `[AllowAnonymous]`\n"
        "- `PUT /express/:id?/avatar?size=lg` `[Authorize]`\n"
    )
    opt_routes = ContractParityValidator()._extract_documented_rest_http_routes(opt_body)
    assert opt_routes[("GET", "/users/{*}")] == ("authorize", (), ())
    assert opt_routes[("GET", "/users/{*}/profile")] == ("authorize", (), ())
    assert opt_routes[("GET", "/members/{*}/settings")] == ("allow_anonymous", (), ())
    assert opt_routes[("POST", "/search/{*}/run")] == ("authorize", (), ())
    assert opt_routes[("DELETE", "/cache/{*}")] == ("authorize", (), ())
    assert opt_routes[("GET", "/backtick/{*}/details")] == ("allow_anonymous", (), ())
    assert opt_routes[("PUT", "/express/{*}/avatar")] == ("authorize", (), ())

    # 3. OpenAPI parity strips query strings in table cells, plain cells, combined cells, and backticked prose
    openapi_qs = write_text(
        tmp_path / "openapi_qs.yaml",
        "openapi: 3.0.0\ninfo:\n  title: API\n  version: 1.0.0\npaths:\n  /users:\n    get:\n      summary: List\n",
    )
    oas_qs_doc = make_contract_doc(
        tmp_path,
        "CTR-OAS-QS",
        "openapi",
        "openapi_qs.yaml",
        "# API\n\n## Endpoints\n"
        "| Method | Path | Summary |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/users?active=true` | Active users |\n"
        "| `GET` | `/phantom?page=1` | Stale route |\n"
        "| GET /ghost?v=2 | Removed route | Old |\n",
    )
    oas_qs_rep = ValidationReport()
    ContractParityValidator()._verify_rest_openapi_contract(oas_qs_doc, openapi_qs, oas_qs_rep)
    joined_qs = "\n".join(oas_qs_rep.broken_references)
    assert "/phantom" in joined_qs
    assert "/ghost" in joined_qs
    assert "/users" not in joined_qs

    openapi_opt = write_text(
        tmp_path / "openapi_opt.yaml",
        "openapi: 3.0.0\ninfo:\n  title: API\n  version: 1.0.0\npaths:\n  /users:\n    get: {}\n  /items:\n    get: {}\n",
    )
    oas_opt_doc = make_contract_doc(
        tmp_path,
        "CTR-OAS-OPT",
        "openapi",
        "openapi_opt.yaml",
        "# API\n\n## Endpoints\n"
        "| Method | Path | Summary |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/users?active=true&limit=10` | Active users |\n"
        "| `GET /items?sort=asc` | Sorted items | List |\n"
        "| `GET` | `/phantom?filter=1` | Stale route |\n\n"
        "Also `GET /ghost?v=2`.\n",
    )
    oas_opt_rep = ValidationReport()
    ContractParityValidator()._verify_rest_openapi_contract(oas_opt_doc, openapi_opt, oas_opt_rep)
    joined_opt = "\n".join(oas_opt_rep.broken_references)
    assert "/phantom" in joined_opt
    assert "/ghost" in joined_opt
    assert "/users" not in joined_opt
    assert "/items" not in joined_opt


# ---------------------------------------------------------------------------
# Section 7: GraphQL, gRPC/Protobuf, Python Protocol, AsyncAPI, JSON-RPC, SQL DDL & Avro
# ---------------------------------------------------------------------------


def test_graphql_empty_root_stub_does_not_bleed(tmp_path: Path) -> None:
    """_verify_graphql_contract stops scanning at subsequent top-level SDL declarations so empty root stubs do not bleed."""
    sdl = write_text(
        tmp_path / "federated.graphql",
        "type Query\n"
        "type User {\n"
        "  id: ID!\n"
        "  email: String!\n"
        "}\n"
        "type Mutation @deprecated\n"
        '"""Order entity."""\n'
        "type Order {\n"
        "  orderId: ID!\n"
        "}\n"
        "extend type Query {\n"
        "  getUser(id: ID!): User\n"
        "}\n"
        "type Subscription implements Node & Auditable @auth(rules: { role: ADMIN }) {\n"
        "  userUpdated(id: ID!): User\n"
        "}\n",
    )
    doc = make_contract_doc(
        tmp_path,
        "CTR-GQL-FED",
        "graphql",
        "federated.graphql",
        "# Federated GraphQL\n\n* `getUser`\n* `userUpdated`\n",
    )
    rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(doc, sdl, rep)
    assert rep.broken_references == [], f"Unexpected GraphQL drift from empty root stub: {rep.broken_references}"

    # Negative check: missing real root operation still reports drift
    doc_miss = make_contract_doc(
        tmp_path,
        "CTR-GQL-MISS",
        "graphql",
        "federated.graphql",
        "# Federated GraphQL\n\n* `getUser`\n",
    )
    rep_miss = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(doc_miss, sdl, rep_miss)
    assert any("userUpdated" in msg for msg in rep_miss.broken_references)
    assert not any("'id'" in msg or "'orderId'" in msg for msg in rep_miss.broken_references)


def test_graphql_inline_descriptions_multifield_and_reverse_hygiene(tmp_path: Path) -> None:
    """GraphQL parity extracts inline-described & same-line root fields and avoids client-query & non-root field false positives."""
    sdl = write_text(
        tmp_path / "api.graphql",
        "type Query {\n"
        '  "Fetch user by ID" user(id: ID!): User\n'
        '  """Service diagnostics""" health: String! version: String!\n'
        "}\n"
        "type Mutation {\n"
        '  "Create order" createOrder(input: OrderInput!): Order\n'
        "}\n"
        "type User {\n"
        "  id: ID!\n"
        "  posts(limit: Int): [Post!]!\n"
        "}\n"
        "interface Node {\n"
        "  nodeKey(prefix: String): ID!\n"
        "}\n"
        "input OrderInput {\n"
        "  sku: String!\n"
        "}\n",
    )

    # Clean doc with client document query examples, non-root field signatures, contrast cues, fenced block, and Out of Scope H2
    clean_doc = make_contract_doc(
        tmp_path,
        "CTR-GQL-OK",
        "graphql",
        "api.graphql",
        "# GraphQL API\n\n"
        "## Operations\n"
        "* `user`, `health`, `version`, `createOrder`\n"
        "* Example client query: `query GetUser($id: ID!) { user(id: $id) { id } }`\n"
        "* Example header only: `query ListAll($limit: Int)` and `query QuickPing { health }`\n"
        "* Nested field on User: `posts(limit: Int): [Post!]!` and interface field `nodeKey(prefix: String): ID!`\n"
        "* Unlike `query legacyOp`, this contract only exposes v2 operations.\n\n"
        "```graphql\n"
        "`query FencedGhostOp`\n"
        "```\n\n"
        "## Out of Scope\n"
        "* `query billingAdminOp`\n",
    )
    clean_rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(clean_doc, sdl, clean_rep)
    assert clean_rep.broken_references == []

    # Missing inline-described and same-line root operations + real phantom root op & phantom field must be caught
    drift_doc = make_contract_doc(
        tmp_path,
        "CTR-GQL-DRIFT",
        "graphql",
        "api.graphql",
        "# GraphQL API\n\n## Operations\n* `health`\n* `query ghostRootOp`\n* `phantomField(id: ID!): String`\n",
    )
    drift_rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(drift_doc, sdl, drift_rep)
    joined = "\n".join(drift_rep.broken_references)
    assert "'user'" in joined
    assert "'version'" in joined
    assert "'createOrder'" in joined
    assert "'ghostRootOp'" in joined
    assert "'phantomField'" in joined


def test_grpc_proto_string_literals_ignored(tmp_path: Path) -> None:
    """_verify_grpc_proto_contract blanks string literals before scanning for service/rpc/message/enum keywords."""
    proto = write_text(
        tmp_path / "billing.proto",
        'syntax = "proto3";\n'
        'option (doc) = "Handles message routing";\n'
        "option (desc) = 'This service manages user accounts';\n"
        'option (example) = "Calls rpc FakeRpc(Req) inside { enum FakeEnum }";\n'
        "service BillingService {\n"
        "  rpc Charge(ChargeRequest) returns (ChargeReply);\n"
        "}\n"
        "message ChargeRequest {\n"
        '  string note = 1 [(desc) = "Contains \\" message EscapedFake"];\n'
        "}\n"
        "message ChargeReply {\n"
        "  bool ok = 1;\n"
        "}\n",
    )
    doc = make_contract_doc(
        tmp_path,
        "CTR-GRPC",
        "grpc_proto",
        "billing.proto",
        "# Billing gRPC\n\n* `service BillingService`\n* `rpc Charge`\n* `message ChargeRequest`\n* `message ChargeReply`\n",
    )
    rep = ValidationReport()
    ContractParityValidator()._verify_grpc_proto_contract(doc, proto, rep)
    assert rep.broken_references == [], f"Unexpected proto string-literal drift: {rep.broken_references}"


def test_proto_python_protocol_reverse_scoping_and_asyncapi_extensions(tmp_path: Path) -> None:
    """Protobuf & Python Protocol skip Non-Goals/Changelog/fences/contrast cues; AsyncAPI skips x-* keys."""
    parity = ContractParityValidator()

    # 1. Python Protocol
    py_proto = write_text(
        tmp_path / "store_proto.py",
        "from typing import Protocol\n\nclass StoreProtocol(Protocol):\n    def fetch(self, key: str) -> str: ...\n",
    )
    doc_py_ok = make_contract_doc(
        tmp_path,
        "CTR-PY-OK",
        "python_protocol",
        "store_proto.py",
        "# Store Protocol\n\n"
        "## Interface\n"
        "`StoreProtocol` exposes `def fetch(self, key: str)`. "
        "Unlike `def legacy_pull(self)`, this protocol is read-only.\n\n"
        "```python\n"
        "def example_wrapper(self, key: str): return self.fetch(key)\n"
        "```\n\n"
        "## Non-Goals\n"
        "Does not provide `def bulk_delete(self)`.\n\n"
        "## Changelog\n"
        "Removed `def deprecated_v1(self)` in v2.\n",
    )
    rep_py_ok = ValidationReport()
    parity._verify_python_protocol_contract(doc_py_ok, py_proto, rep_py_ok)
    assert rep_py_ok.broken_references == []

    # Real phantom in ## Interface is still caught
    doc_py_phantom = make_contract_doc(
        tmp_path,
        "CTR-PY-PHANTOM",
        "python_protocol",
        "store_proto.py",
        "# Store Protocol\n\n## Interface\n"
        "`StoreProtocol` provides `def fetch(self, key: str)` and `def ghost_write(self, key: str)`.\n",
    )
    rep_py_phantom = ValidationReport()
    parity._verify_python_protocol_contract(doc_py_phantom, py_proto, rep_py_phantom)
    assert any("ghost_write" in e and "does not exist" in e for e in rep_py_phantom.broken_references)

    # 2. gRPC / Protobuf
    proto_file = write_text(
        tmp_path / "billing.proto",
        'syntax = "proto3";\n'
        "service BillingService {\n"
        "  rpc GetInvoice (GetInvoiceRequest) returns (InvoiceReply);\n"
        "}\n"
        "message GetInvoiceRequest { string id = 1; }\n"
        "message InvoiceReply { InvoiceStatus status = 1; }\n"
        "enum InvoiceStatus { UNKNOWN = 0; PAID = 1; }\n",
    )
    doc_proto_ok = make_contract_doc(
        tmp_path,
        "CTR-PROTO-OK",
        "grpc_proto",
        "billing.proto",
        "# Billing gRPC\n\n"
        "## Interface\n"
        "`service BillingService` exposes `rpc GetInvoice` using `message GetInvoiceRequest`, "
        "`message InvoiceReply`, and `enum InvoiceStatus`. "
        "Unlike `rpc LegacyCharge` and `message LegacyPayload`, this RPC is idempotent.\n\n"
        "```protobuf\n"
        "// Example: `rpc ExampleRpc` and `message ExampleMsg`\n"
        "```\n\n"
        "## Non-Goals\n"
        "Excludes `service AdminService` and `enum AdminRole`.\n\n"
        "## Changelog\n"
        "Removed `rpc DeprecatedRefund` and `message OldReceipt`.\n",
    )
    rep_proto_ok = ValidationReport()
    parity._verify_grpc_proto_contract(doc_proto_ok, proto_file, rep_proto_ok)
    assert rep_proto_ok.broken_references == []

    # Real gRPC + Protobuf phantoms in ## Interface are still caught
    doc_proto_phantom = make_contract_doc(
        tmp_path,
        "CTR-PROTO-PHANTOM",
        "grpc_proto",
        "billing.proto",
        "# Billing gRPC\n\n## Interface\n"
        "`service BillingService` exposes `rpc GetInvoice` and `rpc PhantomRpc` "
        "with `message GetInvoiceRequest`, `message InvoiceReply`, `enum InvoiceStatus`, and `message PhantomMsg`.\n",
    )
    rep_proto_phantom = ValidationReport()
    parity._verify_grpc_proto_contract(doc_proto_phantom, proto_file, rep_proto_phantom)
    assert any("PhantomRpc" in e and "does not exist" in e for e in rep_proto_phantom.broken_references)
    assert any("PhantomMsg" in e and "does not exist" in e for e in rep_proto_phantom.broken_references)

    # 3. AsyncAPI 3.x with x-* specification extensions in channels and operations
    asyncapi_file = write_text(
        tmp_path / "events.asyncapi.yaml",
        "asyncapi: 3.0.0\n"
        "info:\n"
        "  title: Billing Events\n"
        "  version: 1.0.0\n"
        "channels:\n"
        "  x-channel-owner: billing-team\n"
        "  invoicePaid:\n"
        "    address: billing.invoice.paid\n"
        "operations:\n"
        "  x-ops-tier: critical\n"
        "  publishInvoicePaid:\n"
        "    action: send\n",
    )
    doc_async_ok = make_contract_doc(
        tmp_path,
        "CTR-ASYNC-OK",
        "asyncapi",
        "events.asyncapi.yaml",
        "# Billing Events\n\n## Channels & Operations\n"
        "Publishes to `channel billing.invoice.paid` via `operation publishInvoicePaid`.\n",
    )
    rep_async_ok = ValidationReport()
    parity._verify_asyncapi_contract(doc_async_ok, asyncapi_file, rep_async_ok)
    assert rep_async_ok.broken_references == []

    # Missing real channel/operation still caught (never masked by x-* skip)
    doc_async_miss = make_contract_doc(
        tmp_path,
        "CTR-ASYNC-MISS",
        "asyncapi",
        "events.asyncapi.yaml",
        "# Billing Events\n\n## Channels & Operations\nPublishes to `channel billing.invoice.paid`.\n",
    )
    rep_async_miss = ValidationReport()
    parity._verify_asyncapi_contract(doc_async_miss, asyncapi_file, rep_async_miss)
    assert any("publishInvoicePaid" in e and "not documented" in e for e in rep_async_miss.broken_references)
    assert not any("x-channel-owner" in e or "x-ops-tier" in e for e in rep_async_miss.broken_references)


def test_json_rpc_stdio_strips_comments_from_handlers(tmp_path: Path) -> None:
    """_verify_json_rpc_stdio_contract strips comments from Python and JS/TS handlers before extraction."""
    py_handler = write_text(
        tmp_path / "rpc_server.py",
        "# @rpc.tool()\n"
        "# def commented_out_tool():\n"
        "#     pass\n"
        '# if method == "ghost_py_rpc":\n'
        'URL = "https://example.com//rpc"\n'
        "def dispatch(method: str):\n"
        '    if method == "live_py_rpc":\n'
        "        return 1\n",
    )
    py_doc = make_contract_doc(
        tmp_path,
        "CTR-RPC-PY",
        "json_rpc_stdio",
        "rpc_server.py",
        "# Py RPC\n\n* `method live_py_rpc`\n",
    )
    py_rep = ValidationReport()
    ContractParityValidator()._verify_json_rpc_stdio_contract(py_doc, py_handler, py_rep)
    assert py_rep.broken_references == []

    ts_handler = write_text(
        tmp_path / "rpc_server.ts",
        '// server.registerTool("commented_ts_tool", () => {});\n'
        '/* case "block_commented_rpc": return; */\n'
        'const url = "https://example.com//keep";\n'
        'server.registerMethod("live_ts_rpc", () => ({}));\n',
    )
    ts_doc = make_contract_doc(
        tmp_path,
        "CTR-RPC-TS",
        "json_rpc_stdio",
        "rpc_server.ts",
        "# TS RPC\n\n* `method live_ts_rpc`\n",
    )
    ts_rep = ValidationReport()
    ContractParityValidator()._verify_json_rpc_stdio_contract(ts_doc, ts_handler, ts_rep)
    assert ts_rep.broken_references == []


def test_sql_ddl_supports_schema_qualified_and_base_object_names(tmp_path: Path) -> None:
    """SQL DDL forward/reverse parity accepts schema-qualified and base names while catching drift."""
    sql_file = write_text(
        tmp_path / "schema.sql",
        "CREATE TABLE billing.invoice_ledger (id INT PRIMARY KEY);\n"
        "CREATE OR REPLACE VIEW analytics.revenue_summary AS SELECT 1;\n"
        'CREATE TABLE "public"."audit_log" (id INT);\n'
        "CREATE TABLE [dbo].[OrderItems] (id INT);\n"
        "CREATE TABLE prod.billing.payments (id INT);\n",
    )

    # 1. Qualified names documented -> zero drift
    doc_qual = make_contract_doc(
        tmp_path,
        "CTR-SQL-QUAL",
        "sql_ddl",
        "schema.sql",
        "# Billing Schema\n\n## Tables\n"
        "| Table | Description |\n"
        "| --- | --- |\n"
        "| `billing.invoice_ledger` | Invoice ledger |\n"
        "| `analytics.revenue_summary` | Revenue view |\n"
        "| `public.audit_log` | Audit log |\n"
        "| `dbo.OrderItems` | Order items |\n"
        "| `prod.billing.payments` | Payments |\n",
    )
    rep_qual = ValidationReport()
    verify_sql_ddl_contract(doc_qual, sql_file, rep_qual)
    assert rep_qual.broken_references == []

    # 2. Unqualified base names documented -> zero drift
    doc_base = make_contract_doc(
        tmp_path,
        "CTR-SQL-BASE",
        "sql_ddl",
        "schema.sql",
        "# Billing Schema\n\n## Tables\n"
        "| Table | Description |\n"
        "| --- | --- |\n"
        "| `invoice_ledger` | Invoice ledger |\n"
        "| `revenue_summary` | Revenue view |\n"
        "| `audit_log` | Audit log |\n"
        "| `OrderItems` | Order items |\n"
        "| `payments` | Payments |\n",
    )
    rep_base = ValidationReport()
    verify_sql_ddl_contract(doc_base, sql_file, rep_base)
    assert rep_base.broken_references == []

    # 3. Missing table AND wrong-schema table caught cleanly
    doc_drift = make_contract_doc(
        tmp_path,
        "CTR-SQL-DRIFT",
        "sql_ddl",
        "schema.sql",
        "# Billing Schema\n\n## Tables\n"
        "| Table | Description |\n"
        "| --- | --- |\n"
        "| `other.invoice_ledger` | Wrong schema |\n"
        "| `analytics.revenue_summary` | Revenue view |\n"
        "| `public.audit_log` | Audit log |\n"
        "| `dbo.OrderItems` | Order items |\n",
    )
    rep_drift = ValidationReport()
    verify_sql_ddl_contract(doc_drift, sql_file, rep_drift)
    assert any("billing.invoice_ledger" in e and "not documented" in e for e in rep_drift.broken_references)
    assert any("prod.billing.payments" in e and "not documented" in e for e in rep_drift.broken_references)
    assert any("other.invoice_ledger" in e and "does not exist" in e for e in rep_drift.broken_references)

    # 4. Same base name in two schemas: documenting only one catches the other
    dual_sql = write_text(
        tmp_path / "dual.sql",
        "CREATE TABLE billing.event_ledger (id INT);\nCREATE TABLE audit.event_ledger (id INT);\n",
    )
    doc_dual = make_contract_doc(
        tmp_path,
        "CTR-SQL-DUAL",
        "sql_ddl",
        "dual.sql",
        "# Ledger\n\n## Tables\n| Table | Purpose |\n| --- | --- |\n| `billing.event_ledger` | Billing rows |\n",
    )
    rep_dual = ValidationReport()
    verify_sql_ddl_contract(doc_dual, dual_sql, rep_dual)
    assert any("audit.event_ledger" in e and "not documented" in e for e in rep_dual.broken_references)
    assert not any("billing.event_ledger" in e for e in rep_dual.broken_references)


def test_sql_ddl_colliding_table_names_across_schemas_not_masked(tmp_path: Path) -> None:
    """SQL DDL omits colliding suffix aliases so prose mentions cannot mask undocumented tables."""
    # 1. Two schemas with identical base name (case-insensitively) + one unique table
    sql_file = write_text(
        tmp_path / "multi_schema.sql",
        "CREATE TABLE billing.Event_Ledger (id INT);\n"
        "CREATE TABLE audit.event_ledger (id INT);\n"
        "CREATE TABLE analytics.revenue_summary (id INT);\n"
        "CREATE TABLE prod.billing.payments (id INT);\n"
        "CREATE TABLE staging.billing.payments (id INT);\n",
    )

    # Doc documents billing.Event_Ledger, prod.billing.payments, revenue_summary (unique alias OK!)
    # AND casually mentions unqualified `event_ledger` and `billing.payments` in prose!
    doc_masked = make_contract_doc(
        tmp_path,
        "CTR-SQL-F7-MASK",
        "sql_ddl",
        "multi_schema.sql",
        "# Multi Schema\n\n## Tables\n"
        "Each `event_ledger` row is stored in `billing.Event_Ledger`. "
        "All `billing.payments` records land in `prod.billing.payments` and roll up into `revenue_summary`.\n",
    )
    rep_masked = ValidationReport()
    verify_sql_ddl_contract(doc_masked, sql_file, rep_masked)
    assert any("audit.event_ledger" in e and "not documented" in e for e in rep_masked.broken_references)
    assert any("staging.billing.payments" in e and "not documented" in e for e in rep_masked.broken_references)
    assert not any("billing.Event_Ledger" in e for e in rep_masked.broken_references)
    assert not any("prod.billing.payments" in e for e in rep_masked.broken_references)
    assert not any("revenue_summary" in e for e in rep_masked.broken_references)

    # 2. Unqualified table colliding with schema-qualified table of the same name
    sql_unqual = write_text(
        tmp_path / "unqual_collide.sql",
        "CREATE TABLE event_ledger (id INT);\nCREATE TABLE audit.event_ledger (id INT);\n",
    )
    doc_unqual = make_contract_doc(
        tmp_path,
        "CTR-SQL-F7-UNQUAL",
        "sql_ddl",
        "unqual_collide.sql",
        "# Ledger\n\n## Tables\n| Table |\n| --- |\n| `event_ledger` |\n",
    )
    rep_unqual = ValidationReport()
    verify_sql_ddl_contract(doc_unqual, sql_unqual, rep_unqual)
    assert any("audit.event_ledger" in e and "not documented" in e for e in rep_unqual.broken_references)
    assert not any("'event_ledger'" in e for e in rep_unqual.broken_references)

    # 3. Duplicate CREATE OR REPLACE of the same qualified object across files still allows its unique alias
    mig_dir = tmp_path / "migrations"
    write_text(mig_dir / "01_init.sql", "CREATE VIEW analytics.daily_totals AS SELECT 1;\n")
    write_text(mig_dir / "02_replace.sql", "CREATE OR REPLACE VIEW ANALYTICS.DAILY_TOTALS AS SELECT 2;\n")
    doc_dup = make_contract_doc(
        tmp_path,
        "CTR-SQL-F7-DUP",
        "sql_ddl",
        "migrations",
        "# Analytics\n\n## Views\nExposes `daily_totals`.\n",
    )
    rep_dup = ValidationReport()
    verify_sql_ddl_contract(doc_dup, mig_dir, rep_dup)
    assert rep_dup.broken_references == []


def test_avro_avsc_enum_symbols_and_avdl_fields_enums_oneway(tmp_path: Path) -> None:
    """Avro parity allows .avsc enum symbols & .avdl fields/enum values, and enforces .avdl oneway messages."""
    # 1. .avsc with namespace + inline enum symbols
    avsc_file = write_text(
        tmp_path / "invoice.avsc",
        "{\n"
        '  "type": "record",\n'
        '  "name": "InvoiceEvent",\n'
        '  "namespace": "com.acme.billing",\n'
        '  "fields": [\n'
        '    {"name": "invoiceId", "type": "string"},\n'
        '    {"name": "status", "type": {"type": "enum", "name": "InvoiceStatus", "symbols": ["DRAFT", "PAID", "VOID"]}}\n'
        "  ]\n"
        "}\n",
    )
    # 1a. Documenting only type + fields (not listing every enum value) passes
    doc_avsc_min = make_contract_doc(
        tmp_path,
        "CTR-AVSC-MIN",
        "avro",
        "invoice.avsc",
        "# Invoice Event\n\n## Schema\n"
        "Record `com.acme.billing.InvoiceEvent` has `invoiceId` and `status` (`InvoiceStatus`).\n",
    )
    rep_avsc_min = ValidationReport()
    verify_avro_contract(doc_avsc_min, avsc_file, rep_avsc_min)
    assert rep_avsc_min.broken_references == []

    # 1b. Documenting valid enum values in | Symbol | table passes, while phantom value fails
    doc_avsc_syms = make_contract_doc(
        tmp_path,
        "CTR-AVSC-SYMS",
        "avro",
        "invoice.avsc",
        "# Invoice Event\n\n## Schema\n"
        "Record `InvoiceEvent` has `invoiceId` and `status` (`InvoiceStatus`).\n\n"
        "| Symbol | Meaning |\n| --- | --- |\n| `DRAFT` | Initial |\n| `PAID` | Settled |\n",
    )
    rep_avsc_syms = ValidationReport()
    verify_avro_contract(doc_avsc_syms, avsc_file, rep_avsc_syms)
    assert rep_avsc_syms.broken_references == []

    doc_avsc_phantom = make_contract_doc(
        tmp_path,
        "CTR-AVSC-PHANTOM",
        "avro",
        "invoice.avsc",
        "# Invoice Event\n\n## Schema\n"
        "Record `InvoiceEvent` has `invoiceId` and `status` (`InvoiceStatus`).\n\n"
        "| Symbol | Meaning |\n| --- | --- |\n| `DRAFT` | Initial |\n| `GHOST_STATE` | Removed |\n",
    )
    rep_avsc_phantom = ValidationReport()
    verify_avro_contract(doc_avsc_phantom, avsc_file, rep_avsc_phantom)
    assert any("GHOST_STATE" in e and "does not exist" in e for e in rep_avsc_phantom.broken_references)

    # 2. .avdl with enum, record (union + decimal + defaults), error, throws message, and oneway message
    avdl_file = write_text(
        tmp_path / "billing.avdl",
        '@namespace("com.acme.billing")\n'
        "protocol BillingProtocol {\n"
        "  enum LedgerState {\n"
        "    OPEN,\n"
        "    CLOSED\n"
        "  }\n\n"
        "  record InvoiceRecord {\n"
        "    string invoiceId;\n"
        "    union { null, string } memo = null;\n"
        "    decimal(10, 2) totalAmount;\n"
        '    @order("descending")\n'
        "    array<string> tags = [];\n"
        "  }\n\n"
        "  error BillingFault {\n"
        "    string errorCode;\n"
        "  }\n\n"
        "  LedgerState getState(string invoiceId) throws BillingFault;\n"
        "  void emitAuditEvent(InvoiceRecord rec) oneway;\n"
        "}\n",
    )

    doc_avdl_ok = make_contract_doc(
        tmp_path,
        "CTR-AVDL-OK",
        "avro",
        "billing.avdl",
        "# Billing IDL\n\n## Protocol\n"
        "Defines `BillingProtocol`, `LedgerState`, `InvoiceRecord`, `BillingFault`, `getState`, and `emitAuditEvent`.\n\n"
        "| Field | Description |\n"
        "| --- | --- |\n"
        "| `invoiceId` | Primary ID |\n"
        "| `memo` | Optional note |\n"
        "| `totalAmount` | Decimal total |\n"
        "| `tags` | Labels |\n"
        "| `errorCode` | Fault code |\n\n"
        "| Symbol | Description |\n"
        "| --- | --- |\n"
        "| `OPEN` | Open ledger |\n"
        "| `CLOSED` | Closed ledger |\n",
    )
    rep_avdl_ok = ValidationReport()
    verify_avro_contract(doc_avdl_ok, avdl_file, rep_avdl_ok)
    assert rep_avdl_ok.broken_references == []

    # 2b. Omitting oneway message emitAuditEvent triggers forward drift; documenting phantom message triggers reverse drift
    doc_avdl_drift = make_contract_doc(
        tmp_path,
        "CTR-AVDL-DRIFT",
        "avro",
        "billing.avdl",
        "# Billing IDL\n\n## Protocol\n"
        "Defines `BillingProtocol`, `LedgerState`, `InvoiceRecord`, `BillingFault`, and `message getState`.\n"
        "Also calls `message ghostNotify`.\n",
    )
    rep_avdl_drift = ValidationReport()
    verify_avro_contract(doc_avdl_drift, avdl_file, rep_avdl_drift)
    assert any("emitAuditEvent" in e and "not documented" in e for e in rep_avdl_drift.broken_references)
    assert any("ghostNotify" in e and "does not exist" in e for e in rep_avdl_drift.broken_references)


def test_avro_avdl_decimal_and_union_messages(tmp_path: Path) -> None:
    """.avdl message extraction handles decimal(p, s) and union { ... } in return types and parameters."""
    avdl_file = write_text(
        tmp_path / "ledger.avdl",
        '@namespace("com.acme.ledger")\n'
        "protocol LedgerProtocol {\n"
        '  import idl "common.avdl";\n'
        "  enum Status { OPEN, CLOSED } = OPEN;\n"
        "  fixed Hash16(16);\n"
        "  record Invoice {\n"
        "    string invoiceId;\n"
        "    decimal(10, 2) balance;\n"
        "  }\n"
        "  error LedgerFault {\n"
        "    string reason;\n"
        "  }\n\n"
        "  decimal(10, 2) getTotal(string invoiceId);\n"
        "  union { null, Invoice } findInvoice(string invoiceId);\n"
        "  void recordCharge(string invoiceId, decimal(10, 2) amount) oneway;\n"
        "  array<decimal(10, 2)> listTotals(map<decimal(10, 2)> weights, union { null, string } tag = null) throws LedgerFault;\n"
        "  union {\n"
        "    null,\n"
        "    decimal(10, 2)\n"
        "  } `getBalance`(string invoiceId);\n"
        "}\n",
    )

    # Full documentation -> zero drift
    doc_ok = make_contract_doc(
        tmp_path,
        "CTR-AVDL-F6-OK",
        "avro",
        "ledger.avdl",
        "# Ledger IDL\n\n## Protocol\n"
        "Defines `LedgerProtocol`, `Status`, `Hash16`, `Invoice`, `LedgerFault`.\n"
        "Messages: `getTotal`, `findInvoice`, `recordCharge`, `listTotals`, `getBalance`.\n",
    )
    rep_ok = ValidationReport()
    verify_avro_contract(doc_ok, avdl_file, rep_ok)
    assert rep_ok.broken_references == []

    # Omitting the 5 complex messages MUST report all 5 as undocumented (and must NOT report `fixed`/`import`/`OPEN`)
    doc_miss = make_contract_doc(
        tmp_path,
        "CTR-AVDL-F6-MISS",
        "avro",
        "ledger.avdl",
        "# Ledger IDL\n\n## Protocol\nDefines `LedgerProtocol`, `Status`, `Hash16`, `Invoice`, `LedgerFault`.\n",
    )
    rep_miss = ValidationReport()
    verify_avro_contract(doc_miss, avdl_file, rep_miss)
    for msg in ("getTotal", "findInvoice", "recordCharge", "listTotals", "getBalance"):
        assert any(f"'{msg}'" in e and "not documented" in e for e in rep_miss.broken_references), (
            f"Expected missing Avro message '{msg}', got: {rep_miss.broken_references}"
        )
    assert not any("Hash16" in e or "common" in e or "OPEN" in e for e in rep_miss.broken_references)


# ---------------------------------------------------------------------------
# Section 8: WebSocket / SignalR, tRPC, Code Interface & MCP contract parity
# ---------------------------------------------------------------------------


def test_signalr_unannotated_hub_methods_auth_drift(tmp_path: Path) -> None:
    """Unannotated SignalR hub methods are recorded as 'unannotated' and fail auth drift when contract documents [Authorize]."""
    hub_cs = write_text(
        tmp_path / "ChatHub.cs",
        "using Microsoft.AspNetCore.SignalR;\n"
        "public class ChatHub : Hub\n"
        "{\n"
        "    public async Task SendMessage(string user, string msg) { }\n"
        "    [Authorize]\n"
        "    public async Task AdminAlert(string msg) { }\n"
        "}\n",
    )

    # Documenting unannotated SendMessage as Authenticated ([Authorize]) MUST fail auth drift
    doc_drift = make_contract_doc(
        tmp_path,
        "CTR-WS-DRIFT",
        "websocket",
        "ChatHub.cs",
        "# Chat Hub\n\n"
        "| Method | Auth | Description |\n"
        "| --- | --- | --- |\n"
        "| `SendMessage` | Authenticated ([Authorize]) | Send chat |\n"
        "| `AdminAlert` | Authenticated ([Authorize]) | Admin alert |\n",
    )
    rep_drift = ValidationReport()
    verify_websocket_contract(
        doc_drift,
        hub_cs,
        rep_drift,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert any("SendMessage" in msg and "unannotated" in msg for msg in rep_drift.broken_references), (
        rep_drift.broken_references
    )
    assert not any("AdminAlert" in msg for msg in rep_drift.broken_references)

    # Documenting unannotated SendMessage as Anonymous MUST pass cleanly
    doc_anon = make_contract_doc(
        tmp_path,
        "CTR-WS-ANON",
        "websocket",
        "ChatHub.cs",
        "# Chat Hub\n\n"
        "| Method | Auth | Description |\n"
        "| --- | --- | --- |\n"
        "| `SendMessage` | Anonymous | Send chat |\n"
        "| `AdminAlert` | Authenticated | Admin alert |\n",
    )
    rep_anon = ValidationReport()
    verify_websocket_contract(
        doc_anon,
        hub_cs,
        rep_anon,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert rep_anon.broken_references == []

    # Omitting Auth column completely MUST pass cleanly
    doc_no_auth = make_contract_doc(
        tmp_path,
        "CTR-WS-NOAUTH",
        "websocket",
        "ChatHub.cs",
        "# Chat Hub\n\n| Method | Description |\n| --- | --- |\n| `SendMessage` | Send chat |\n| `AdminAlert` | Admin alert |\n",
    )
    rep_no_auth = ValidationReport()
    verify_websocket_contract(
        doc_no_auth,
        hub_cs,
        rep_no_auth,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert rep_no_auth.broken_references == []


def test_signalr_sealed_primary_ctor_and_additive_authorize(tmp_path: Path) -> None:
    """SignalR supports public sealed class, C# 12 primary constructors, and additive class+method [Authorize]."""
    hub_cs = write_text(
        tmp_path / "AdminHub.cs",
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.SignalR;\n\n"
        '[Authorize(Policy = "AuthenticatedUser")]\n'
        "public sealed class AdminHub(ILogger<AdminHub> logger) : Hub<IAdminClient>\n"
        "{\n"
        '    [Authorize(Roles = "Admin")]\n'
        "    public Task BroadcastAlert(string msg) => Task.CompletedTask;\n\n"
        "    [AllowAnonymous]\n"
        "    public Task Ping() => Task.CompletedTask;\n"
        "}\n",
    )

    ok_doc = make_contract_doc(
        tmp_path,
        "CTR-SIG-OK",
        "websocket",
        "AdminHub.cs",
        "# Admin Hub\n\n## Hub Methods\n"
        "| Method | Auth |\n"
        "| --- | --- |\n"
        '| `BroadcastAlert` | `[Authorize(Policy = "AuthenticatedUser", Roles = "Admin")]` |\n'
        "| `Ping` | `[AllowAnonymous]` |\n",
    )
    ok_rep = ValidationReport()
    verify_websocket_contract(
        ok_doc, hub_cs, ok_rep, parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation
    )
    assert ok_rep.broken_references == []

    bad_doc = make_contract_doc(
        tmp_path,
        "CTR-SIG-BAD",
        "websocket",
        "AdminHub.cs",
        "# Admin Hub\n\n## Hub Methods\n"
        "| Method | Auth |\n"
        "| --- | --- |\n"
        '| `BroadcastAlert` | `[Authorize(Policy = "WrongPolicy", Roles = "Admin")]` |\n'
        "| `Ping` | `[Authorize]` |\n",
    )
    bad_rep = ValidationReport()
    verify_websocket_contract(
        bad_doc, hub_cs, bad_rep, parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation
    )
    joined = "\n".join(bad_rep.broken_references)
    assert "WrongPolicy" in joined
    assert "Ping" in joined and "[AllowAnonymous]" in joined


def test_signalr_hub_ignores_nested_record_and_dto_declarations(tmp_path: Path) -> None:
    """Nested C# record/class/struct/delegate declarations in SignalR hubs are not misclassified as methods."""
    cs_hub = write_text(
        tmp_path / "ChatHub.cs",
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.SignalR;\n\n"
        "public class ChatHub : Hub\n"
        "{\n"
        "    public record ChatMessage(string User, string Text);\n"
        "    public sealed record struct Ping(int Id);\n"
        "    public readonly record struct EventKey(Guid Id);\n"
        "    public class NestedDto(string Name);\n"
        "    public record RichPayload(string Id)\n"
        "    {\n"
        "        public string Format() => Id;\n"
        "    }\n"
        "    public delegate void HubCallback(string msg);\n\n"
        '    [Authorize(Policy = "CanSend")]\n'
        "    public async Task SendMessage(ChatMessage msg)\n"
        "    {\n"
        '        await Clients.All.SendAsync("Receive", msg);\n'
        "    }\n\n"
        "    public Task<RecordDto> GetRecordAsync(int id) => Task.FromResult(new RecordDto());\n"
        "}\n",
    )

    # Tree-sitter SignalR extractor must never misclassify nested type declarations as hub methods
    nested_types_hub = (
        "public class TypesOnlyHub : Hub {\n"
        "    public record ChatMessage(string User, string Text);\n"
        "    public sealed record struct Ping(int Id);\n"
        "    public class NestedDto(string Name);\n"
        "    public delegate void HubCallback(string msg);\n"
        "}\n"
    )
    assert _extract_signalr_hub_methods_ast(nested_types_hub) == []

    # Documenting only real hub methods passes cleanly
    doc_ok = make_contract_doc(
        tmp_path,
        "CTR-WS-OK",
        "websocket",
        "ChatHub.cs",
        "# Chat Hub\n\n## Hub Methods\n"
        "| Event | Auth | Description |\n"
        "| --- | --- | --- |\n"
        '| `SendMessage` | `[Authorize(Policy = "CanSend")]` | Broadcast message |\n'
        "| `GetRecordAsync` | — | Fetch record DTO |\n",
    )
    rep_ok = ValidationReport()
    verify_websocket_contract(
        doc_ok,
        cs_hub,
        rep_ok,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert rep_ok.broken_references == []

    # Auth mismatch on real method still detected
    doc_bad_auth = make_contract_doc(
        tmp_path,
        "CTR-WS-AUTH",
        "websocket",
        "ChatHub.cs",
        "# Chat Hub\n\n## Hub Methods\n"
        "| Event | Auth | Description |\n"
        "| --- | --- | --- |\n"
        "| `SendMessage` | `[AllowAnonymous]` | Broadcast message |\n"
        "| `GetRecordAsync` | — | Fetch record DTO |\n",
    )
    rep_bad_auth = ValidationReport()
    verify_websocket_contract(
        doc_bad_auth,
        cs_hub,
        rep_bad_auth,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert any("SendMessage" in e and "Authorize" in e for e in rep_bad_auth.broken_references)


def test_websocket_python_hash_comments_stripped(tmp_path: Path) -> None:
    """verify_websocket_contract strips Python # comments while preserving # inside string literals."""
    ws_py = write_text(
        tmp_path / "ws.py",
        '# socket.emit("legacy_removed_event")\n'
        "def send_updates(socket):\n"
        '    # socket.on("commented_handler")\n'
        '    socket.emit("order_created")\n'
        '    socket.emit("channel#1")\n',
    )
    doc = make_contract_doc(
        tmp_path,
        "CTR-WS-PY",
        "websocket",
        "ws.py",
        "# WS\n\n| Event | Desc |\n| --- | --- |\n| `order_created` | Order |\n| `channel#1` | Channel |\n",
    )
    rep = ValidationReport()
    verify_websocket_contract(doc, ws_py, rep)
    assert rep.broken_references == [], f"Unexpected Python comment drift: {rep.broken_references}"


def test_extract_brace_body_strings_and_trpc_fallback(tmp_path: Path) -> None:
    """_extract_brace_body skips string literals (verbatim/raw/template), and verify_trpc_contract handles custom routers & object literals."""
    # (a) _extract_brace_body string skipping
    src_cs = '{ var s = "}"; var t = "{"; var v = @"C:\\dir\\}"; int x = 1; } trailing'
    assert _extract_brace_body(src_cs, 0) == ' var s = "}"; var t = "{"; var v = @"C:\\dir\\}"; int x = 1; '

    src_ts = "{ const a = `outer ${ `}` } }`; const b = '}'; return a + b; } tail"
    assert _extract_brace_body(src_ts, 0) == " const a = `outer ${ `}` } }`; const b = '}'; return a + b; "

    src_rs = "{ fn f<'a>(s: &'a str) -> &'static str { let _ = '}'; r#\"}\"# } } after"
    assert (
        _extract_brace_body(src_rs, 0, is_rust=True)
        == " fn f<'a>(s: &'a str) -> &'static str { let _ = '}'; r#\"}\"# } "
    )

    src_go = "{ s := `\\`; t := `}` } end"
    assert _extract_brace_body(src_go, 0, is_go=True) == " s := `\\`; t := `}` "

    # SignalR Hub with "}" in a string literal must still extract LeaveRoom below it
    hub_cs = write_text(
        tmp_path / "RoomHub.cs",
        "public class RoomHub : Hub {\n"
        '    public async Task SendMessage(string msg) { var s = "}"; var p = @"C:\\path\\"; }\n'
        "    public async Task LeaveRoom(string room) { }\n"
        "}\n",
    )
    ws_doc = make_contract_doc(
        tmp_path,
        "CTR-HUB",
        "websocket",
        "RoomHub.cs",
        "# Room Hub\n\n| Method | Description |\n| --- | --- |\n| `SendMessage` | Send |\n| `LeaveRoom` | Leave |\n",
    )
    ws_rep = ValidationReport()
    verify_websocket_contract(ws_doc, hub_cs, ws_rep)
    assert ws_rep.broken_references == []

    # (b) tRPC custom router helper + plain object literal + returned object literal
    trpc_custom = write_text(
        tmp_path / "userRouter.ts",
        'export const userRouter = createRouter({\n  getUser: publicProcedure.query(() => "}"),\n});\n',
    )
    bad_trpc_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-BAD",
        "trpc",
        "userRouter.ts",
        "# User Router\n\n* `query nonexistent`\n",
    )
    bad_trpc_rep = ValidationReport()
    verify_trpc_contract(bad_trpc_doc, trpc_custom, bad_trpc_rep)
    joined_trpc = "\n".join(bad_trpc_rep.broken_references)
    assert "getUser" in joined_trpc and "nonexistent" in joined_trpc

    # Non-*Router* custom helper & plain exported object literal fallback
    trpc_obj = write_text(
        tmp_path / "plainRouter.ts",
        "export const handlers = {\n"
        '  listItems: publicProcedure.query(() => "ok"),\n'
        '  updateItem: protectedProcedure.mutation(() => "ok"),\n'
        "};\n"
        "export function makeSub() {\n"
        "  return {\n"
        '    watchEvents: publicProcedure.subscription(() => "ok"),\n'
        "  };\n"
        "}\n",
    )
    ok_trpc_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-OK",
        "trpc",
        "plainRouter.ts",
        "# Plain Router\n\n* `query listItems`\n* `mutation updateItem`\n* `subscription watchEvents`\n",
    )
    ok_trpc_rep = ValidationReport()
    verify_trpc_contract(ok_trpc_doc, trpc_obj, ok_trpc_rep)
    assert ok_trpc_rep.broken_references == []


def test_trpc_v11_nested_plain_object_routers_and_colliding_leaf_names(tmp_path: Path) -> None:
    """tRPC v11 plain-object nested routers extract nested procedures and preserve forward drift on colliding leaves."""
    router_ts = write_text(
        tmp_path / "appRouter.ts",
        "export const appRouter = router({\n"
        '  health: publicProcedure.query(() => "ok"),\n'
        "  user: {\n"
        "    getById: publicProcedure\n"
        "      .input(z.object({ id: z.string() }))\n"
        "      .query(({ input }) => input),\n"
        "    update: protectedProcedure.mutation(() => true),\n"
        "    profile: {\n"
        '      getAvatar: publicProcedure.query(() => "url"),\n'
        "    },\n"
        "  },\n"
        "});\n",
    )
    raw_body = _extract_brace_body(
        router_ts.read_text(encoding="utf-8"), router_ts.read_text(encoding="utf-8").find("{")
    )
    assert _extract_trpc_procedures_from_chunk(raw_body) == ["health", "getById", "update", "getAvatar"]

    # Leaf names documented -> clean
    leaf_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-LEAF",
        "trpc",
        "appRouter.ts",
        "# App tRPC\n\n* `query health`\n* `query getById`\n* `mutation update`\n* `query getAvatar`\n",
    )
    leaf_rep = ValidationReport()
    verify_trpc_contract(leaf_doc, router_ts, leaf_rep)
    assert leaf_rep.broken_references == []

    # Dotted paths documented -> also clean
    dotted_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-DOTTED",
        "trpc",
        "appRouter.ts",
        "# App tRPC\n\n"
        "| Procedure | Kind |\n"
        "| --- | --- |\n"
        "| `health` | query |\n"
        "| `user.getById` | query |\n"
        "| `user.update` | mutation |\n"
        "| `user.profile.getAvatar` | query |\n",
    )
    dotted_rep = ValidationReport()
    verify_trpc_contract(dotted_doc, router_ts, dotted_rep)
    assert dotted_rep.broken_references == []

    # Missing nested procedure + phantom -> caught
    drift_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-DRIFT",
        "trpc",
        "appRouter.ts",
        "# App tRPC\n\n* `query health`\n* `query user.nonExistent`\n",
    )
    drift_rep = ValidationReport()
    verify_trpc_contract(drift_doc, router_ts, drift_rep)
    joined = "\n".join(drift_rep.broken_references)
    assert "getById" in joined and "update" in joined and "getAvatar" in joined and "user.nonExistent" in joined

    # Colliding leaf names: documenting users.list must NOT suppress forward drift for orders.list
    colliding_ts = write_text(
        tmp_path / "collidingRouter.ts",
        "export const appRouter = router({\n"
        "  users: {\n"
        "    list: publicProcedure.query(() => []),\n"
        "  },\n"
        "  orders: {\n"
        "    list: publicProcedure.query(() => []),\n"
        "  },\n"
        "});\n",
    )
    partial_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-PARTIAL",
        "trpc",
        "collidingRouter.ts",
        "# App tRPC\n\n* `query users.list`\n",
    )
    partial_rep = ValidationReport()
    verify_trpc_contract(partial_doc, colliding_ts, partial_rep)
    joined_col = "\n".join(partial_rep.broken_references)
    assert "orders.list" in joined_col
    assert "users.list" not in joined_col

    both_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-BOTH",
        "trpc",
        "collidingRouter.ts",
        "# App tRPC\n\n* `query users.list`\n* `query orders.list`\n",
    )
    both_rep = ValidationReport()
    verify_trpc_contract(both_doc, colliding_ts, both_rep)
    assert both_rep.broken_references == []

    # Bare ambiguous `list` does not satisfy colliding `users.list` and `orders.list`
    bare_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-BARE",
        "trpc",
        "collidingRouter.ts",
        "# App tRPC\n\n* `query list`\n",
    )
    bare_rep = ValidationReport()
    verify_trpc_contract(bare_doc, colliding_ts, bare_rep)
    bare_joined = "\n".join(bare_rep.broken_references)
    assert "users.list" in bare_joined and "orders.list" in bare_joined


def test_trpc_nested_router_calls_and_colliding_leaf_names(tmp_path: Path) -> None:
    """Nested router({...}) sub-routers preserve prefixes and never suppress colliding leaf drift."""
    router_src = (
        "export const appRouter = router({\n"
        "  users: router({\n"
        "    list: publicProcedure.query(() => []),\n"
        "    admin: t.router({\n"
        "      list: protectedProcedure.query(() => []),\n"
        "    }),\n"
        "  }),\n"
        "  orders: createTRPCRouter({\n"
        "    list: publicProcedure.query(() => []),\n"
        "    admin: trpc.router<AppCtx>({\n"
        "      list: protectedProcedure.query(() => []),\n"
        "    }),\n"
        "  }),\n"
        "});\n"
    )
    body = _extract_brace_body(router_src, router_src.find("{"))
    assert _extract_trpc_procedures_with_paths(body) == [
        ("list", "users.list"),
        ("list", "users.admin.list"),
        ("list", "orders.list"),
        ("list", "orders.admin.list"),
    ]

    router_ts = write_text(tmp_path / "nestedRouter.ts", router_src)

    # All four documented -> clean (no spurious unprefixed `list` expected!)
    ok_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-NEST-OK",
        "trpc",
        "nestedRouter.ts",
        "# App tRPC\n\n"
        "* `query users.list`\n"
        "* `query users.admin.list`\n"
        "* `query orders.list`\n"
        "* `query orders.admin.list`\n",
    )
    ok_rep = ValidationReport()
    verify_trpc_contract(ok_doc, router_ts, ok_rep)
    assert ok_rep.broken_references == []

    # Missing orders.list and orders.admin.list must be reported (not suppressed by users.list / users.admin.list)
    partial_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-NEST-PARTIAL",
        "trpc",
        "nestedRouter.ts",
        "# App tRPC\n\n* `query users.list`\n* `query users.admin.list`\n",
    )
    partial_rep = ValidationReport()
    verify_trpc_contract(partial_doc, router_ts, partial_rep)
    joined = "\n".join(partial_rep.broken_references)
    assert "orders.list" in joined
    assert "orders.admin.list" in joined
    assert "users.list" not in joined
    assert "users.admin.list" not in joined

    # Fallback non-standard wrapper must also preserve nested prefixes without double-extracting bare `list`
    fallback_ts = write_text(
        tmp_path / "customWrapper.ts",
        "export const api = defineApi({\n"
        "  users: { list: publicProcedure.query(() => []) },\n"
        "  orders: { list: publicProcedure.query(() => []) },\n"
        "});\n",
    )
    fb_doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC-FB",
        "trpc",
        "customWrapper.ts",
        "# Custom tRPC\n\n* `query users.list`\n",
    )
    fb_rep = ValidationReport()
    verify_trpc_contract(fb_doc, fallback_ts, fb_rep)
    fb_joined = "\n".join(fb_rep.broken_references)
    assert "orders.list" in fb_joined
    assert "users.list" not in fb_joined


def test_trpc_merge_routers_quoted_keys_and_wrapped_sub_routers(tmp_path: Path) -> None:
    """tRPC extraction supports mergeRouters, quoted keys, spreads, and exact visited brace tracking for wrapped routers."""
    router_src = (
        "export const appRouter = t.router({\n"
        '  health: publicProcedure.query(() => "ok"),\n'
        "  users: t.mergeRouters(\n"
        "    t.router({ list: publicProcedure.query(() => []) }),\n"
        '    t.router({ create: publicProcedure.mutation(() => ({ id: "1" })) }),\n'
        "    t.mergeRouters(\n"
        "      createTRPCRouter({ archive: protectedProcedure.mutation(() => true) }),\n"
        "    ),\n"
        "  ),\n"
        '  "v1": t.router({\n'
        "    list: publicProcedure.query(() => []),\n"
        "    'get-item': publicProcedure.query(() => ({})),\n"
        "  }),\n"
        "  nested: t.router({\n"
        "    ...t.router({\n"
        "      innerSpread: publicProcedure.query(() => 1),\n"
        "    }),\n"
        "  }),\n"
        "  ...t.router({\n"
        '    spreadDirect: publicProcedure.query(() => "spread"),\n'
        "  }),\n"
        "  wrapped: wrapWithAudit(\n"
        "    t.router({\n"
        "      auditPing: protectedProcedure.query(() => true),\n"
        "    }),\n"
        "  ),\n"
        "});\n"
    )
    outer_pos = router_src.find("{")
    outer_body = _extract_brace_body(router_src, outer_pos)
    visited: set[int] = {outer_pos}
    extracted = _extract_trpc_procedures_with_paths(
        outer_body,
        base_offset=outer_pos + 1,
        visited_router_braces=visited,
    )
    assert extracted == [
        ("health", "health"),
        ("list", "users.list"),
        ("create", "users.create"),
        ("archive", "users.archive"),
        ("list", "v1.list"),
        ("get-item", "v1.get-item"),
        ("innerSpread", "nested.innerSpread"),
        ("spreadDirect", "spreadDirect"),
    ]
    # Exact brace tracking: merged/quoted/spread routers were visited; wrapped router was NOT visited
    wrapped_brace = router_src.index("{\n      auditPing")
    v1_brace = router_src.index("{\n    list: publicProcedure.query(() => []),\n    'get-item'")
    users_list_brace = router_src.index("{ list: publicProcedure.query(() => []) }")
    assert users_list_brace in visited
    assert v1_brace in visited
    assert wrapped_brace not in visited

    router_ts = write_text(tmp_path / "appRouter.ts", router_src)

    # Full documentation -> zero drift (and NO duplicate unprefixed `list` expected!)
    doc_ok = make_contract_doc(
        tmp_path,
        "CTR-TRPC-F15-OK",
        "trpc",
        "appRouter.ts",
        "# App tRPC\n\n## Procedures\n"
        "* `query health`\n"
        "* `query users.list`\n"
        "* `mutation users.create`\n"
        "* `mutation users.archive`\n"
        "* `query v1.list`\n"
        "* `query v1.get-item`\n"
        "* `query nested.innerSpread`\n"
        "* `query spreadDirect`\n"
        "* `query auditPing`\n",
    )
    rep_ok = ValidationReport()
    verify_trpc_contract(doc_ok, router_ts, rep_ok)
    assert rep_ok.broken_references == []

    # Partial documentation must catch missing procedures across mergeRouters, quoted keys, spreads, and wrapped routers
    doc_partial = make_contract_doc(
        tmp_path,
        "CTR-TRPC-F15-PARTIAL",
        "trpc",
        "appRouter.ts",
        "# App tRPC\n\n## Procedures\n* `query health`\n* `query users.list`\n",
    )
    rep_partial = ValidationReport()
    verify_trpc_contract(doc_partial, router_ts, rep_partial)
    joined = "\n".join(rep_partial.broken_references)
    for missing_sym in ("create", "archive", "v1.list", "get-item", "innerSpread", "spreadDirect", "auditPing"):
        assert missing_sym in joined
    assert "users.list" not in joined
    assert "'health'" not in joined


def test_code_interface_default_params_and_qualified_names(tmp_path: Path) -> None:
    """verify_code_interface_contract ignores C#/Kotlin default-param/expression calls and accepts Interface.method / Trait::method."""
    cs_iface = write_text(
        tmp_path / "IPaymentGateway.cs",
        "public interface IPaymentGateway\n"
        "{\n"
        "    Task<Receipt> ChargeAsync(decimal amount, CancellationToken ct = default(CancellationToken));\n"
        "    string Currency => GetDefaultCurrency();\n"
        "    Task RefundAsync(string id) => RefundCoreAsync(id);\n"
        "    Task<bool> VerifyAsync(string id) { return CheckCoreAsync(id); }\n"
        "}\n",
    )
    cs_doc = make_contract_doc(
        tmp_path,
        "CTR-CS-IFACE",
        "code_interface",
        "IPaymentGateway.cs",
        "# Payment Gateway\n\n"
        "| Method | Description |\n"
        "| --- | --- |\n"
        "| `IPaymentGateway.ChargeAsync(amount)` | Charge card |\n"
        "| `IPaymentGateway.RefundAsync(id)` | Refund card |\n"
        "| `IPaymentGateway.VerifyAsync(id)` | Verify txn |\n",
    )
    cs_rep = ValidationReport()
    verify_code_interface_contract(cs_doc, cs_iface, cs_rep)
    assert cs_rep.broken_references == [], f"Unexpected C# interface drift: {cs_rep.broken_references}"

    kt_iface = write_text(
        tmp_path / "OrderRepository.kt",
        "interface OrderRepository {\n"
        "    fun findOrders(ids: List<String> = emptyList(), filter: Filter = Filter.all()): List<Order>\n"
        "    fun count(): Int = computeCount()\n"
        "}\n",
    )
    kt_doc = make_contract_doc(
        tmp_path,
        "CTR-KT-IFACE",
        "code_interface",
        "OrderRepository.kt",
        "# Order Repository\n\n"
        "| Method | Description |\n"
        "| --- | --- |\n"
        "| `OrderRepository.findOrders(ids)` | Find orders |\n"
        "| `OrderRepository.count()` | Count orders |\n",
    )
    kt_rep = ValidationReport()
    verify_code_interface_contract(kt_doc, kt_iface, kt_rep)
    assert kt_rep.broken_references == [], f"Unexpected Kotlin interface drift: {kt_rep.broken_references}"

    # TS interface with qualified table entries + phantom detection
    ts_iface = write_text(
        tmp_path / "payment.ts",
        "export interface PaymentGateway {\n  charge(amount: number): Promise<void>;\n  refund(id: string): Promise<void>;\n}\n",
    )
    ts_ok_doc = make_contract_doc(
        tmp_path,
        "CTR-TS-OK",
        "code_interface",
        "payment.ts",
        "# Payment\n\n| Method | Desc |\n| --- | --- |\n| `PaymentGateway.charge(amount)` | Charge |\n| `PaymentGateway.refund(id)` | Refund |\n",
    )
    ts_ok_rep = ValidationReport()
    verify_code_interface_contract(ts_ok_doc, ts_iface, ts_ok_rep)
    assert ts_ok_rep.broken_references == []

    ts_bad_doc = make_contract_doc(
        tmp_path,
        "CTR-TS-BAD",
        "code_interface",
        "payment.ts",
        "# Payment\n\n| Method | Desc |\n| --- | --- |\n| `PaymentGateway.charge(amount)` | Charge |\n| `PaymentGateway.void(id)` | Phantom |\n",
    )
    ts_bad_rep = ValidationReport()
    verify_code_interface_contract(ts_bad_doc, ts_iface, ts_bad_rep)
    joined = "\n".join(ts_bad_rep.broken_references)
    assert "refund" in joined and "PaymentGateway.void" in joined

    # Rust trait with Trait::method
    rs_trait = write_text(
        tmp_path / "store.rs",
        "pub trait Store {\n    fn put(&self, key: &str);\n    fn get(&self, key: &str);\n}\n",
    )
    rs_doc = make_contract_doc(
        tmp_path,
        "CTR-RS-TRAIT",
        "code_interface",
        "store.rs",
        "# Store\n\n| Method | Desc |\n| --- | --- |\n| `Store::put(key)` | Put |\n| `Store::get(key)` | Get |\n",
    )
    rs_rep = ValidationReport()
    verify_code_interface_contract(rs_doc, rs_trait, rs_rep)
    assert rs_rep.broken_references == []


def test_code_interface_cs_verbatim_strings_and_ts_nested_generics(tmp_path: Path) -> None:
    """verify_code_interface_contract handles C# verbatim strings in default bodies and TS nested generic methods."""
    cs_iface = write_text(
        tmp_path / "IFileStore.cs",
        "public interface IFileStore\n"
        "{\n"
        "    string Read(string path);\n"
        "    string DefaultRoot()\n"
        "    {\n"
        '        var dir = @"C:\\data\\";\n'
        '        var q = @"say ""{"" hi";\n'
        "        return Path.Combine(dir, q);\n"
        "    }\n"
        "    void Write(string path, string data);\n"
        "}\n",
    )
    cs_doc = make_contract_doc(
        tmp_path,
        "CTR-CS-OK",
        "code_interface",
        "IFileStore.cs",
        "# File Store\n\n* `interface IFileStore`\n* `method Read`\n* `method DefaultRoot`\n* `method Write`\n",
    )
    cs_rep = ValidationReport()
    verify_code_interface_contract(cs_doc, cs_iface, cs_rep)
    assert cs_rep.broken_references == []

    # Verify Write is genuinely required (not silently dropped!)
    cs_miss_doc = make_contract_doc(
        tmp_path,
        "CTR-CS-MISS",
        "code_interface",
        "IFileStore.cs",
        "# File Store\n\n* `interface IFileStore`\n* `method Read`\n* `method DefaultRoot`\n",
    )
    cs_miss_rep = ValidationReport()
    verify_code_interface_contract(cs_miss_doc, cs_iface, cs_miss_rep)
    assert any("Write" in e for e in cs_miss_rep.broken_references)

    ts_iface = write_text(
        tmp_path / "CacheStore.ts",
        "export interface CacheStore {\n"
        "  get<T extends Record<string, unknown>>(key: string): Promise<T | null>;\n"
        "  transform<T extends (x: Map<string, number>) => Array<string>>(fn: T): void;\n"
        "}\n",
    )
    ts_miss_doc = make_contract_doc(
        tmp_path,
        "CTR-TS-MISS",
        "code_interface",
        "CacheStore.ts",
        "# Cache Store\n\n* `interface CacheStore`\n",
    )
    ts_miss_rep = ValidationReport()
    verify_code_interface_contract(ts_miss_doc, ts_iface, ts_miss_rep)
    joined_ts = "\n".join(ts_miss_rep.broken_references)
    assert "'get'" in joined_ts and "'transform'" in joined_ts

    ts_ok_doc = make_contract_doc(
        tmp_path,
        "CTR-TS-OK",
        "code_interface",
        "CacheStore.ts",
        "# Cache Store\n\n* `interface CacheStore`\n* `method get`\n* `method transform`\n",
    )
    ts_ok_rep = ValidationReport()
    verify_code_interface_contract(ts_ok_doc, ts_iface, ts_ok_rep)
    assert ts_ok_rep.broken_references == []


def test_code_interface_ts_default_generic_params(tmp_path: Path) -> None:
    """TS interfaces/types with <T = ...> extract all methods while non-object aliases stay ignored."""
    ts_file = write_text(
        tmp_path / "repository.ts",
        "export interface Repository<T = unknown> {\n"
        "  find(id: string): Promise<T | null>;\n"
        "  save(entity: T): Promise<void>;\n"
        "}\n\n"
        "export type Wrapper<T = string, O = { strict?: boolean }> = {\n"
        "  wrap(value: T): O;\n"
        "  unwrap(): T;\n"
        "};\n\n"
        "export interface Extended<T extends { id: string } = { id: string }> extends Base<T> {\n"
        "  execute(item: T): void;\n"
        "}\n\n"
        "export type UnionAlias<T = string> = string | { ignoredField: number };\n"
        "export type SimpleAlias<T = string> = T;\n"
        "const notAnInterface = { shouldNotExtract(): void {} };\n",
    )

    # Missing methods must be caught (proving extraction worked, not silently dropped!)
    doc_missing = make_contract_doc(
        tmp_path,
        "CTR-TS-MISS",
        "code_interface",
        "repository.ts",
        "# Repo\n\n## Interface\nExposes `Repository`, `Wrapper`, `Extended`, `UnionAlias`, `SimpleAlias`.\n",
    )
    rep_missing = ValidationReport()
    verify_code_interface_contract(doc_missing, ts_file, rep_missing)
    for expected_meth in ("find", "save", "wrap", "unwrap", "execute"):
        assert any(f"'{expected_meth}'" in e and "not documented" in e for e in rep_missing.broken_references)
    assert not any("shouldNotExtract" in e for e in rep_missing.broken_references)
    assert not any("ignoredField" in e for e in rep_missing.broken_references)

    # Full documentation passes cleanly
    doc_ok = make_contract_doc(
        tmp_path,
        "CTR-TS-OK",
        "code_interface",
        "repository.ts",
        "# Repo\n\n## Interface\n"
        "Types: `Repository`, `Wrapper`, `Extended`, `UnionAlias`, `SimpleAlias`.\n"
        "Methods: `find`, `save`, `wrap`, `unwrap`, `execute`.\n",
    )
    rep_ok = ValidationReport()
    verify_code_interface_contract(doc_ok, ts_file, rep_ok)
    assert rep_ok.broken_references == []


def test_code_interface_go_generic_exported_and_private_jvm_cs_helpers(tmp_path: Path) -> None:
    """Go generic exported interfaces extracted, unexported Go skipped, private Java/C#/Kotlin helpers excluded."""
    # 1. Go
    go_file = write_text(
        tmp_path / "store.go",
        "package store\n\n"
        "type Store[T any] interface {\n"
        "    Get(id string) (T, error)\n"
        "    Save(item T) error\n"
        "    internalFlush()\n"
        "}\n\n"
        "type Codec[T []byte | string] interface {\n"
        "    Encode(v T) []byte\n"
        "}\n\n"
        "type internalStore[T any] interface {\n"
        "    Fetch(id string) T\n"
        "}\n",
    )
    doc_go = make_contract_doc(
        tmp_path,
        "CTR-GO-OK",
        "code_interface",
        "store.go",
        "# Store\n\n## Interface\n`Store`: `Get`, `Save`. `Codec`: `Encode`.\n",
    )
    rep_go = ValidationReport()
    verify_code_interface_contract(doc_go, go_file, rep_go)
    assert rep_go.broken_references == []

    doc_go_miss = make_contract_doc(
        tmp_path,
        "CTR-GO-MISS",
        "code_interface",
        "store.go",
        "# Store\n\n## Interface\n`Store` only.\n",
    )
    rep_go_miss = ValidationReport()
    verify_code_interface_contract(doc_go_miss, go_file, rep_go_miss)
    assert any("'Get'" in e for e in rep_go_miss.broken_references)
    assert any("'Save'" in e for e in rep_go_miss.broken_references)
    assert any("'Codec'" in e for e in rep_go_miss.broken_references)
    assert any("'Encode'" in e for e in rep_go_miss.broken_references)
    assert not any("internalStore" in e or "Fetch" in e or "internalFlush" in e for e in rep_go_miss.broken_references)

    # 2. Java 9+ interface with public/default/static AND private helpers
    java_file = write_text(
        tmp_path / "BillingService.java",
        "public interface BillingService {\n"
        "    Invoice createInvoice(String id);\n"
        "    default Invoice createDraft(String id) { return buildInternal(id); }\n"
        "    static BillingService createDefault() { return null; }\n"
        "    private Invoice buildInternal(String id) { return null; }\n"
        "    private static String normalizeId(String raw) { return raw.trim(); }\n"
        "    private <T> T unwrapHelper(T val) { return val; }\n"
        "}\n",
    )
    doc_java = make_contract_doc(
        tmp_path,
        "CTR-JAVA-OK",
        "code_interface",
        "BillingService.java",
        "# Billing\n\n## Interface\n`BillingService`: `createInvoice`, `createDraft`, `createDefault`.\n",
    )
    rep_java = ValidationReport()
    verify_code_interface_contract(doc_java, java_file, rep_java)
    assert rep_java.broken_references == []

    # 3. C# 8+ interface with public/static AND private helpers
    cs_file = write_text(
        tmp_path / "IBillingGateway.cs",
        "public interface IBillingGateway {\n"
        "    Task<Invoice> CreateAsync(string id);\n"
        "    public Task<Invoice> GetAsync(string id);\n"
        "    static IBillingGateway CreateDefault() => null!;\n"
        "    private string FormatKey(string raw) => raw.Trim();\n"
        "    private static void ValidateInput(string id) { }\n"
        "}\n",
    )
    doc_cs = make_contract_doc(
        tmp_path,
        "CTR-CS-OK",
        "code_interface",
        "IBillingGateway.cs",
        "# Gateway\n\n## Interface\n`IBillingGateway`: `CreateAsync`, `GetAsync`, `CreateDefault`.\n",
    )
    rep_cs = ValidationReport()
    verify_code_interface_contract(doc_cs, cs_file, rep_cs)
    assert rep_cs.broken_references == []

    # 4. Kotlin interface with private helpers, private val, and public methods immediately following
    kt_file = write_text(
        tmp_path / "PaymentGateway.kt",
        "interface PaymentGateway {\n"
        "    private val secret: Int\n"
        "    fun charge(amount: Long): Receipt\n"
        "    private fun computeRetry(): Int = 3\n"
        "    fun publicAfterExprPrivate(): Boolean\n"
        "    private\n"
        "    suspend fun <T> executeInternal(x: T): T {\n"
        "        return x\n"
        "    }\n"
        "    suspend fun refund(id: String): Boolean\n"
        "}\n",
    )
    doc_kt = make_contract_doc(
        tmp_path,
        "CTR-KT-OK",
        "code_interface",
        "PaymentGateway.kt",
        "# Payment\n\n## Interface\n`PaymentGateway`: `charge`, `publicAfterExprPrivate`, `refund`.\n",
    )
    rep_kt = ValidationReport()
    verify_code_interface_contract(doc_kt, kt_file, rep_kt)
    assert rep_kt.broken_references == []

    # Ensure publicAfterExprPrivate was NOT accidentally excluded!
    doc_kt_miss = make_contract_doc(
        tmp_path,
        "CTR-KT-MISS",
        "code_interface",
        "PaymentGateway.kt",
        "# Payment\n\n## Interface\n`PaymentGateway`: `charge`, `refund`.\n",
    )
    rep_kt_miss = ValidationReport()
    verify_code_interface_contract(doc_kt_miss, kt_file, rep_kt_miss)
    assert any("publicAfterExprPrivate" in e for e in rep_kt_miss.broken_references)
    assert not any("computeRetry" in e or "executeInternal" in e for e in rep_kt_miss.broken_references)


def test_code_interface_ts_multiline_generics_cs_modifiers_jvm_visibility_kotlin_multiline(tmp_path: Path) -> None:
    """Handles TS multiline generic constraints, C# internal/protected helpers, JVM non-public ifaces, Kotlin multiline exprs."""
    # 1. TypeScript multiline generic constraint with `type:` and `const:` properties
    ts_file = write_text(
        tmp_path / "event_bus.ts",
        "export interface EventBus<\n"
        "  T extends {\n"
        "    type: string;\n"
        "    const: number;\n"
        "  } = {\n"
        "    type: string;\n"
        "    const: number;\n"
        "  }\n"
        "> {\n"
        "  publish(event: T): Promise<void>;\n"
        "  subscribe(handler: (e: T) => void): () => void;\n"
        "}\n\n"
        "export type Dispatcher<\n"
        "  E extends {\n"
        "    type: string;\n"
        "  }\n"
        "> = {\n"
        "  dispatch(evt: E): void;\n"
        "};\n",
    )
    doc_ts_miss = make_contract_doc(
        tmp_path,
        "CTR-TS-F10-MISS",
        "code_interface",
        "event_bus.ts",
        "# Event Bus\n\n## Interface\n`EventBus` and `Dispatcher`.\n",
    )
    rep_ts_miss = ValidationReport()
    verify_code_interface_contract(doc_ts_miss, ts_file, rep_ts_miss)
    for meth in ("publish", "subscribe", "dispatch"):
        assert any(f"'{meth}'" in e and "not documented" in e for e in rep_ts_miss.broken_references)

    doc_ts_ok = make_contract_doc(
        tmp_path,
        "CTR-TS-F10-OK",
        "code_interface",
        "event_bus.ts",
        "# Event Bus\n\n## Interface\n`EventBus`: `publish`, `subscribe`. `Dispatcher`: `dispatch`.\n",
    )
    rep_ts_ok = ValidationReport()
    verify_code_interface_contract(doc_ts_ok, ts_file, rep_ts_ok)
    assert rep_ts_ok.broken_references == []

    # 2. C# internal / protected / protected internal / private protected interface helper methods excluded
    cs_file = write_text(
        tmp_path / "IOrderGateway.cs",
        "public interface IOrderGateway {\n"
        "    Task SubmitAsync(string id);\n"
        "    internal void LogInternal(string msg) { }\n"
        "    protected void OnValidate(string id) { }\n"
        "    protected internal string BuildTrace(string id) => id.Trim();\n"
        "    private protected bool IsRetryable(int code) => code == 429;\n"
        "    public Task CancelAsync(string id);\n"
        "}\n",
    )
    doc_cs_ok = make_contract_doc(
        tmp_path,
        "CTR-CS-F10-OK",
        "code_interface",
        "IOrderGateway.cs",
        "# Order Gateway\n\n## Interface\n`IOrderGateway`: `SubmitAsync`, `CancelAsync`.\n",
    )
    rep_cs_ok = ValidationReport()
    verify_code_interface_contract(doc_cs_ok, cs_file, rep_cs_ok)
    assert rep_cs_ok.broken_references == []

    doc_cs_miss = make_contract_doc(
        tmp_path,
        "CTR-CS-F10-MISS",
        "code_interface",
        "IOrderGateway.cs",
        "# Order Gateway\n\n## Interface\n`IOrderGateway`: `SubmitAsync`.\n",
    )
    rep_cs_miss = ValidationReport()
    verify_code_interface_contract(doc_cs_miss, cs_file, rep_cs_miss)
    assert any("CancelAsync" in e and "not documented" in e for e in rep_cs_miss.broken_references)
    for helper in ("LogInternal", "OnValidate", "BuildTrace", "IsRetryable"):
        assert not any(helper in e for e in rep_cs_miss.broken_references)

    # 3. Java & Kotlin private/internal/protected interfaces excluded; public interfaces kept (even after `import ...internal...`)
    java_file = write_text(
        tmp_path / "LedgerApi.java",
        "import com.example.internal.Helper;\n\n"
        "public interface LedgerApi {\n"
        "    void postEntry(String id);\n"
        "}\n"
        "private interface SecretJavaApi {\n"
        "    void hiddenOp();\n"
        "}\n"
        "protected static interface ProtectedJavaApi {\n"
        "    void subOp();\n"
        "}\n"
        "public @interface Audited {\n"
        "    String value();\n"
        "}\n",
    )
    doc_java_ok = make_contract_doc(
        tmp_path,
        "CTR-JAVA-F10-OK",
        "code_interface",
        "LedgerApi.java",
        "# Ledger API\n\n## Interface\n`LedgerApi`: `postEntry`.\n",
    )
    rep_java_ok = ValidationReport()
    verify_code_interface_contract(doc_java_ok, java_file, rep_java_ok)
    assert rep_java_ok.broken_references == []

    # 4. Kotlin non-public interfaces AND multiline expression-body functions (private & public)
    kt_file = write_text(
        tmp_path / "RetryGateway.kt",
        "import com.example.internal.Config\n\n"
        "private interface HiddenKotlinApi {\n"
        "    fun hiddenCall(): Unit\n"
        "}\n\n"
        "internal sealed interface InternalState {\n"
        "    fun internalStep(): Unit\n"
        "}\n\n"
        "interface RetryGateway {\n"
        "    fun charge(amount: Long): Receipt\n"
        "    private fun computeRetry(): Int =\n"
        "        baseRetry()\n"
        "            .coerceAtLeast(1)\n"
        "            .coerceAtMost(5)\n"
        "    fun defaultDelay(): Long =\n"
        "        items.map { it.ms }\n"
        "            .firstOrNull()\n"
        "            ?: fallbackDelay()\n"
        "    private fun pickBranch(flag: Boolean): Int =\n"
        "        if (flag)\n"
        "            firstBranch()\n"
        "        else\n"
        "            secondBranch()\n"
        "    private fun computeSum(): Int =\n"
        "        items.sumOf { it.cost }\n"
        "            + baseFee()\n"
        "    suspend fun refund(id: String): Boolean\n"
        "}\n",
    )
    doc_kt_ok = make_contract_doc(
        tmp_path,
        "CTR-KT-F10-OK",
        "code_interface",
        "RetryGateway.kt",
        "# Retry Gateway\n\n## Interface\n`RetryGateway`: `charge`, `defaultDelay`, `refund`.\n",
    )
    rep_kt_ok = ValidationReport()
    verify_code_interface_contract(doc_kt_ok, kt_file, rep_kt_ok)
    assert rep_kt_ok.broken_references == []

    doc_kt_miss = make_contract_doc(
        tmp_path,
        "CTR-KT-F10-MISS",
        "code_interface",
        "RetryGateway.kt",
        "# Retry Gateway\n\n## Interface\n`RetryGateway`: `charge`.\n",
    )
    rep_kt_miss = ValidationReport()
    verify_code_interface_contract(doc_kt_miss, kt_file, rep_kt_miss)
    assert any("defaultDelay" in e and "not documented" in e for e in rep_kt_miss.broken_references)
    assert any("refund" in e and "not documented" in e for e in rep_kt_miss.broken_references)
    for leaked in (
        "HiddenKotlinApi",
        "hiddenCall",
        "InternalState",
        "internalStep",
        "computeRetry",
        "baseRetry",
        "coerceAtLeast",
        "coerceAtMost",
        "firstOrNull",
        "fallbackDelay",
        "pickBranch",
        "firstBranch",
        "secondBranch",
        "computeSum",
        "baseFee",
    ):
        assert not any(leaked in e for e in rep_kt_miss.broken_references), (
            f"Unexpected leaked Kotlin symbol '{leaked}' in {rep_kt_miss.broken_references}"
        )


def test_mcp_stacked_decorators_and_glob_multi_target(tmp_path: Path) -> None:
    """verify_mcp_contract supports stacked Python decorators (linear-time) and skips non-manifest JSON/YAML in glob lists."""
    server_py = write_text(
        tmp_path / "server.py",
        "@mcp.tool()\n"
        "@require_auth\n"
        "@rate_limit(\n"
        "    max_calls=10,\n"
        "    key=lambda x: (x, 1),\n"
        ")\n"
        "async def search_docs(query: str) -> list[str]:\n"
        "    return []\n\n"
        '@mcp.tool(name="docs.fetch")\n'
        "@cached\n"
        "def fetch_impl(doc_id: str) -> str:\n"
        "    return doc_id\n",
    )
    data_json = write_text(tmp_path / "data.json", '["not", "an", "mcp", "manifest"]\n')

    # Linear-time non-backtracking guarantee on 50 stacked failing decorators
    adversarial = '@mcp.tool("a")\n' + ('@guard("bbbbbbbbbb")\n' * 50) + "x = 1\n"
    t0 = time.perf_counter()
    assert extract_mcp_symbols_from_text(".py", adversarial) == ([], [], [])
    assert (time.perf_counter() - t0) < 0.2

    # Multi-file list target (simulating glob expansion) skips non-manifest data.json and verifies server.py
    doc_ok = make_contract_doc(
        tmp_path,
        "CTR-MCP-OK",
        "mcp",
        "src/**",
        "# MCP Server\n\n| Tool | Desc |\n| --- | --- |\n| `search_docs` | Search |\n| `docs.fetch` | Fetch |\n",
    )
    rep_ok = ValidationReport()
    verify_mcp_contract(doc_ok, [data_json, server_py], rep_ok)
    assert rep_ok.broken_references == [], f"Unexpected MCP multi-target errors: {rep_ok.broken_references}"

    # Phantom tool in multi-file target is still caught
    doc_bad = make_contract_doc(
        tmp_path,
        "CTR-MCP-BAD",
        "mcp",
        "src/**",
        "# MCP Server\n\n| Tool | Desc |\n| --- | --- |\n| `search_docs` | Search |\n| `docs.fetch` | Fetch |\n| `ghost_tool` | Ghost |\n",
    )
    rep_bad = ValidationReport()
    verify_mcp_contract(doc_bad, [data_json, server_py], rep_bad)
    assert any("ghost_tool" in msg for msg in rep_bad.broken_references)

    # Single explicit invalid JSON manifest MUST still report an error
    rep_single_bad = ValidationReport()
    verify_mcp_contract(doc_ok, data_json, rep_single_bad)
    assert any("Invalid MCP specification_file" in msg for msg in rep_single_bad.broken_references)


def test_mcp_decorator_explicit_name_ignores_nested_description_strings(tmp_path: Path) -> None:
    """MCP AST extraction parses top-level kwargs and ignores name=/uri= inside description literals."""
    py_cases = (
        "@mcp.tool(description='Search items where name=\"foo\" matches')\n"
        "def fallback_desc_fn():\n"
        "    pass\n\n"
        "@mcp.resource(description=\"Lookup uri='bad://x'\", uri='eidos://good')\n"
        "def res_fn():\n"
        "    pass\n\n"
        "@mcp.tool(description='name=\"wrong\"', name='real_tool')\n"
        "def kw_tool_fn():\n"
        "    pass\n\n"
        "@mcp.tool('pos_tool', description='name=\"wrong\"')\n"
        "def pos_tool_fn():\n"
        "    pass\n\n"
        "@mcp.tool(meta={'name': 'nested'})\n"
        "def nested_meta_fn():\n"
        "    pass\n"
    )
    tools, resources, prompts = extract_mcp_symbols_from_text(".py", py_cases)
    assert tools == ["fallback_desc_fn", "real_tool", "pos_tool", "nested_meta_fn"]
    assert resources == ["eidos://good"]
    assert prompts == []

    mcp_py = write_text(
        tmp_path / "server.py",
        "@mcp.tool(description='Search items where name=\"foo\" matches')\n"
        "def search_items(q: str) -> list[str]:\n"
        "    return []\n",
    )
    mcp_doc = make_contract_doc(
        tmp_path,
        "CTR-MCP-DESC",
        "mcp",
        "server.py",
        "# MCP\n\n* `tool search_items`\n",
    )
    mcp_rep = ValidationReport()
    verify_mcp_contract(mcp_doc, mcp_py, mcp_rep)
    assert mcp_rep.broken_references == []


# ---------------------------------------------------------------------------
# Section 9: CLI contract parity (Python Typer/Click & polyglot Rust Clap)
# ---------------------------------------------------------------------------


def test_cli_sibling_tree_dotted_resolution_and_cache(tmp_path: Path) -> None:
    """_get_sibling_tree checks full dotted module paths before flat leaf fallback and does not collide cache on leaf."""
    repo = tmp_path / "cli_collision_repo"
    write_text(repo / "pyproject.toml", '[project]\nname = "myapp"\n')
    write_text(repo / "src" / "myapp" / "__init__.py", "")
    write_text(repo / "src" / "myapp" / "admin" / "__init__.py", "")
    write_text(
        repo / "src" / "myapp" / "users.py",
        "import typer\n\napp = typer.Typer()\n\n@app.command()\ndef list_users() -> None:\n    pass\n",
    )
    write_text(
        repo / "src" / "myapp" / "admin" / "users.py",
        "import typer\n\napp = typer.Typer()\n\n@app.command()\ndef ban_user() -> None:\n    pass\n",
    )
    cli_py = write_text(
        repo / "src" / "myapp" / "cli.py",
        "import typer\n"
        "from myapp.users import app as users_app\n"
        "from myapp.admin.users import app as admin_users_app\n\n"
        "root = typer.Typer()\n"
        'root.add_typer(users_app, name="users")\n'
        'root.add_typer(admin_users_app, name="admin-users")\n',
    )

    _, subs, _, _, _, _, _ = _extract_python_cli_model(cli_py, "")
    assert subs == {"users": {"list-users"}, "admin-users": {"ban-user"}}

    # Reverse import order (admin.users imported BEFORE users) must also resolve both cleanly
    cli_rev = write_text(
        repo / "src" / "myapp" / "cli_rev.py",
        "import typer\n"
        "from myapp.admin.users import app as admin_users_app\n"
        "from myapp.users import app as users_app\n\n"
        "root = typer.Typer()\n"
        'root.add_typer(admin_users_app, name="admin-users")\n'
        'root.add_typer(users_app, name="users")\n',
    )
    _, subs_rev, _, _, _, _, _ = _extract_python_cli_model(cli_rev, "")
    assert subs_rev == {"users": {"list-users"}, "admin-users": {"ban-user"}}

    # End-to-end contract parity catches missing ban-user and passes when both are documented
    doc_ok = make_contract_doc(
        tmp_path,
        "CTR-CLI-OK",
        "cli_args",
        "src/myapp/cli.py",
        "# CLI\n\n"
        "### `users`\n"
        "* **Sub-commands**:\n"
        "  - `list-users`: List users\n\n"
        "### `admin-users`\n"
        "* **Sub-commands**:\n"
        "  - `ban-user`: Ban user\n",
    )
    rep_ok = ValidationReport()
    verify_cli_contract_commands(doc_ok, cli_py, rep_ok)
    assert rep_ok.broken_references == []

    doc_miss = make_contract_doc(
        tmp_path,
        "CTR-CLI-MISS",
        "cli_args",
        "src/myapp/cli.py",
        "# CLI\n\n"
        "### `users`\n"
        "* **Sub-commands**:\n"
        "  - `list-users`: List users\n\n"
        "### `admin-users`\n"
        "* **Sub-commands**:\n"
        "  - `list-users`: Wrong subcommand\n",
    )
    rep_miss = ValidationReport()
    verify_cli_contract_commands(doc_miss, cli_py, rep_miss)
    assert any("ban-user" in msg for msg in rep_miss.broken_references)


def test_cli_multi_side_effect_hidden_command_ignored(tmp_path: Path) -> None:
    """verify_cli_contract_commands_multi ignores @app.command(hidden=True) in side-effect sibling Typer modules."""
    app_py = write_text(
        tmp_path / "app.py",
        "import typer\n\napp = typer.Typer()\n\n@app.command()\ndef status() -> None:\n    pass\n",
    )
    extra_py = write_text(
        tmp_path / "extra.py",
        "from app import app\n\n"
        "@app.command()\n"
        "def sync_data() -> None:\n"
        "    pass\n\n"
        "@app.command(hidden=True)\n"
        "def secret_debug() -> None:\n"
        "    pass\n",
    )
    doc = make_contract_doc(
        tmp_path,
        "CTR-CLI-MULTI",
        "cli_args",
        "cli/",
        "# CLI\n\n| Command | Desc |\n| --- | --- |\n| `status` | Status |\n| `sync-data` | Sync |\n",
    )
    rep = ValidationReport()
    verify_cli_contract_commands_multi(doc, [app_py, extra_py], rep)
    assert rep.broken_references == [], f"Unexpected drift for hidden side-effect command: {rep.broken_references}"


def test_python_cli_options_placeholder_and_posonly_args(tmp_path: Path) -> None:
    """Python CLI parity ignores [OPTIONS]/[FLAGS]/[OPTS] placeholders and handles positional-only '/' arguments."""
    cli_py = write_text(
        tmp_path / "app.py",
        "import typer\n\n"
        "app = typer.Typer()\n\n"
        "@app.command()\n"
        "def status(verbose: bool = False) -> None:\n"
        "    pass\n\n"
        "@app.command()\n"
        'def deploy(env: str, region: str = typer.Argument("us-east-1"), /, force: bool = False) -> None:\n'
        "    pass\n",
    )

    ok_doc = make_contract_doc(
        tmp_path,
        "CTR-CLI-OK",
        "cli_args",
        "app.py",
        "# My CLI\n\n### `mycli status [OPTIONS]`\nCheck status.\n\n### `mycli deploy [FLAGS] <ENV> [REGION]`\nDeploy release.\n",
    )
    ok_rep = ValidationReport()
    verify_cli_contract_commands(ok_doc, cli_py, ok_rep)
    assert ok_rep.broken_references == []

    # Missing required positional-only <ENV> must still fail parity
    bad_doc = make_contract_doc(
        tmp_path,
        "CTR-CLI-BAD",
        "cli_args",
        "app.py",
        "# My CLI\n\n### `mycli status [OPTS]`\nCheck status.\n\n### `mycli deploy [OPTIONS]`\nDeploy release.\n",
    )
    bad_rep = ValidationReport()
    verify_cli_contract_commands(bad_doc, cli_py, bad_rep)
    assert any("deploy" in e and "positional" in e for e in bad_rep.broken_references)
    assert not any("status" in e for e in bad_rep.broken_references)


def test_typer_kwonly_positional_args(tmp_path: Path) -> None:
    """_extract_typer_positional_args inspects kwonlyargs/kw_defaults accurately."""
    cli_py = write_text(
        tmp_path / "kw_cli.py",
        "from typing import Annotated\n"
        "import typer\n\n"
        "app = typer.Typer()\n\n"
        "@app.command()\n"
        "def deploy(\n"
        "    *,\n"
        "    env: str,\n"
        '    region: str = typer.Argument("us-east-1"),\n'
        "    force: bool = False,\n"
        "    token: Annotated[str, typer.Option()],\n"
        ") -> None:\n"
        "    pass\n\n"
        "@app.command()\n"
        "def push(\n"
        "    *,\n"
        '    target: Annotated[str, typer.Argument(metavar="DEST")],\n'
        '    tag: Annotated[str, typer.Argument()] = "latest",\n'
        "    dry_run: bool = False,\n"
        ") -> None:\n"
        "    pass\n",
    )

    ok_doc = make_contract_doc(
        tmp_path,
        "CTR-CLI-KW-OK",
        "cli_args",
        "kw_cli.py",
        "# CLI\n\n### `mycli deploy <ENV> [REGION]`\nDeploy app.\n\n### `mycli push <DEST> [TAG]`\nPush artifact.\n",
    )
    ok_rep = ValidationReport()
    verify_cli_contract_commands(ok_doc, cli_py, ok_rep)
    assert ok_rep.broken_references == []

    # Omitting required kwonly positional arg <ENV> or <DEST> must be caught as drift
    bad_doc = make_contract_doc(
        tmp_path,
        "CTR-CLI-KW-BAD",
        "cli_args",
        "kw_cli.py",
        "# CLI\n\n### `mycli deploy [OPTIONS]`\nDeploy app.\n\n### `mycli push [TAG]`\nPush artifact.\n",
    )
    bad_rep = ValidationReport()
    verify_cli_contract_commands(bad_doc, cli_py, bad_rep)
    joined = "\n".join(bad_rep.broken_references)
    assert "deploy" in joined and "positional" in joined
    assert "push" in joined and "positional" in joined


def test_typer_posonly_registrar_and_sibling_register(tmp_path: Path) -> None:
    """_is_typer_registrar_function and sibling register() handle positional-only '/' app parameters."""
    # Direct unit test of _is_typer_registrar_function with posonlyargs
    mod = ast.parse(
        "def register_sub(app: typer.Typer, /) -> None:\n"
        "    @app.command()\n"
        "    def run() -> None:\n"
        "        pass\n"
        "def no_params() -> None:\n"
        "    pass\n"
    )
    fn_reg = mod.body[0]
    fn_empty = mod.body[1]
    assert isinstance(fn_reg, ast.FunctionDef)
    assert isinstance(fn_empty, ast.FunctionDef)
    assert _is_typer_registrar_function(fn_reg) == "app"
    assert _is_typer_registrar_function(fn_empty) is None

    # End-to-end sibling register(app, /) and lazy registrar_sub(app, /)
    write_text(
        tmp_path / "sub_cmds.py",
        "import typer\n\n"
        "def register(app: typer.Typer, /) -> None:\n"
        "    @app.command()\n"
        "    def sync_now() -> None:\n"
        "        pass\n",
    )
    write_text(
        tmp_path / "lazy_cmds.py",
        "import typer\n\n"
        "def register_audit(cli_app: typer.Typer, /) -> None:\n"
        "    @cli_app.command()\n"
        "    def audit() -> None:\n"
        "        pass\n",
    )
    main_py = write_text(
        tmp_path / "main.py",
        "import typer\n"
        "import sub_cmds\n\n"
        "class LazyGroup(typer.core.TyperGroup):\n"
        '    lazy_subcommands = {"audit": "lazy_cmds:register_audit"}\n\n'
        "app = typer.Typer(cls=LazyGroup)\n"
        "sub_cmds.register(app)\n",
    )

    ok_doc = make_contract_doc(
        tmp_path,
        "CTR-CLI-POSONLY-OK",
        "cli_args",
        "main.py",
        "# CLI\n\n### `mycli sync-now`\nSync.\n\n### `mycli audit`\nAudit.\n",
    )
    ok_rep = ValidationReport()
    verify_cli_contract_commands(ok_doc, main_py, ok_rep)
    assert ok_rep.broken_references == []

    miss_doc = make_contract_doc(
        tmp_path,
        "CTR-CLI-POSONLY-MISS",
        "cli_args",
        "main.py",
        "# CLI\n\n### `mycli ghost`\nGhost.\n",
    )
    miss_rep = ValidationReport()
    verify_cli_contract_commands(miss_doc, main_py, miss_rep)
    joined = "\n".join(miss_rep.broken_references)
    assert "sync-now" in joined
    assert "audit" in joined
    assert "ghost" in joined


def test_multi_file_click_add_command_resolves_sibling_modules(tmp_path: Path) -> None:
    """Click <group>.add_command(...) resolves imported commands/groups and marks sibling files consumed."""
    repo = tmp_path / "click_repo"
    (repo / ".git").mkdir(parents=True)
    cli_dir = repo / "src" / "app" / "cli"

    deploy_py = write_text(
        cli_dir / "deploy.py",
        'import click\n\n@click.command(name="deploy-cmd")\ndef deploy_cmd():\n    pass\n',
    )
    status_py = write_text(
        cli_dir / "status.py",
        'import click\n\n@click.command(name="health-check")\ndef status_cmd():\n    pass\n',
    )
    extra_py = write_text(
        cli_dir / "extra.py",
        'import click\n\n@click.command(name="ping")\ndef ping_cmd():\n    pass\n',
    )
    admin_py = write_text(
        cli_dir / "admin.py",
        "import click\n\n"
        "@click.group()\n"
        "def admin():\n"
        "    pass\n\n"
        '@admin.command(name="reset-db")\n'
        "def reset_db():\n"
        "    pass\n\n"
        "@admin.group()\n"
        "def users():\n"
        "    pass\n\n"
        "@users.command()\n"
        "def promote():\n"
        "    pass\n",
    )
    main_py = write_text(
        cli_dir / "main.py",
        "import click\n"
        "from .deploy import deploy_cmd\n"
        "from .status import status_cmd\n"
        "from .admin import admin\n"
        "from . import extra\n\n"
        "@click.group()\n"
        "def cli():\n"
        "    pass\n\n"
        'cli.add_command(deploy_cmd, name="ship")\n'
        "cli.add_command(status_cmd)\n"
        "cli.add_command(extra.ping_cmd)\n"
        'cli.add_command(admin, name="admin")\n',
    )

    all_files = [admin_py, deploy_py, extra_py, main_py, status_py]

    # 1. Accurate contract documenting mounted alias `ship`, `health-check`, `ping`, `admin`, and `admin reset-db` -> zero drift
    ok_body = (
        "# App CLI\n\n## Commands\n\n"
        "### `app ship`\nDeploy release.\n\n"
        "### `app health-check`\nCheck health.\n\n"
        "### `app ping`\nPing server.\n\n"
        "### `app admin`\nAdmin group.\n\n"
        "* **Sub-commands**:\n"
        "  - `app admin reset-db` — Reset database\n"
        "  - `app admin users promote` — Promote user\n"
    )
    cmds, subs, nested, _c_pos, _s_pos, consumed, _roots = _extract_python_cli_model(main_py, ok_body)
    assert cmds == {"ship", "health-check", "ping", "admin"}
    assert "reset-db" in subs["admin"]
    assert "users" in subs["admin"]
    assert nested[("admin", "users")] == {"promote"}
    assert {deploy_py.resolve(), status_py.resolve(), extra_py.resolve(), admin_py.resolve()}.issubset(consumed)

    doc_ok = make_contract_doc(
        repo / "eidos",
        "CTR-CLICK-OK",
        "cli_args",
        "src/app/cli",
        ok_body,
    )
    rep_ok = ValidationReport()
    verify_cli_contract_commands_multi(doc_ok, all_files, rep_ok)
    assert rep_ok.broken_references == []

    # Single-file entrypoint invocation also resolves all sibling commands/groups
    rep_single = ValidationReport()
    verify_cli_contract_commands(doc_ok, main_py, rep_single)
    assert rep_single.broken_references == []

    # 2. Omitting `ship` / `reset-db` and documenting stale unmounted `deploy-cmd` & phantom subcommand triggers drift
    doc_drift = make_contract_doc(
        repo / "eidos",
        "CTR-CLICK-DRIFT",
        "cli_args",
        "src/app/cli",
        "# App CLI\n\n## Commands\n\n"
        "### `app deploy-cmd`\nOld unaliased name.\n\n"
        "### `app health-check`\nCheck health.\n\n"
        "### `app ping`\nPing server.\n\n"
        "### `app admin`\nAdmin group.\n\n"
        "* **Sub-commands**:\n"
        "  - `app admin users promote` — Promote user\n"
        "  - `app admin ghost-sub` — Phantom subcommand\n",
    )
    rep_drift = ValidationReport()
    verify_cli_contract_commands_multi(doc_drift, all_files, rep_drift)
    assert any("ship" in e and "not documented" in e for e in rep_drift.broken_references)
    assert any("reset-db" in e and "not documented" in e for e in rep_drift.broken_references)
    assert any("deploy-cmd" in e and "does not exist" in e for e in rep_drift.broken_references)
    assert any("ghost-sub" in e and "does not exist" in e for e in rep_drift.broken_references)


def test_click_sibling_group_ctor_and_local_hidden_commands(tmp_path: Path) -> None:
    """Sibling click.Group(...) constructors are resolved and local hidden=True Click cmds/groups are skipped."""
    repo = tmp_path / "click_f11_repo"
    (repo / ".git").mkdir(parents=True)
    cli_dir = repo / "src" / "app" / "cli"

    admin_py = write_text(
        cli_dir / "admin.py",
        "import click\n\n"
        'admin = click.Group(name="admin-ops")\n\n'
        '@admin.command(name="reset-db")\n'
        "def reset_db():\n"
        "    pass\n\n"
        "@admin.group()\n"
        "def users():\n"
        "    pass\n\n"
        "@users.command()\n"
        "def promote():\n"
        "    pass\n",
    )
    tools_py = write_text(
        cli_dir / "tools.py",
        "from click import Group\n\n"
        "class OrderedGroup(Group):\n"
        "    pass\n\n"
        'tools: Group = Group(name="ops-tools")\n\n'
        "@tools.command()\n"
        "def inspect_cache():\n"
        "    pass\n\n"
        'custom_grp = OrderedGroup(name="custom-ops")\n\n'
        "@custom_grp.command()\n"
        "def prune_logs():\n"
        "    pass\n\n"
        'secret_sib = Group(name="secret-sib", hidden=True)\n',
    )
    main_py = write_text(
        cli_dir / "main.py",
        "import click\n"
        "from .admin import admin\n"
        "from .tools import tools, custom_grp, secret_sib\n\n"
        "@click.group()\n"
        "def cli():\n"
        "    pass\n\n"
        "@click.command()\n"
        "def deploy():\n"
        "    pass\n\n"
        "@click.command(hidden=True)\n"
        "def secret_cmd():\n"
        "    pass\n\n"
        "@click.group(hidden=True)\n"
        "def secret_grp():\n"
        "    pass\n\n"
        "@secret_grp.command()\n"
        "def secret_sub():\n"
        "    pass\n\n"
        "@click.command()\n"
        "def attached_to_hidden():\n"
        "    pass\n\n"
        "secret_grp.add_command(attached_to_hidden)\n"
        'hidden_ctor_grp = click.Group(name="hidden-ctor-grp", hidden=True)\n'
        'hidden_ctor_cmd = click.Command(name="hidden-ctor-cmd", hidden=True)\n\n'
        "cli.add_command(deploy)\n"
        "cli.add_command(admin)\n"
        "cli.add_command(tools)\n"
        "cli.add_command(custom_grp)\n"
        "cli.add_command(secret_sib)\n"
        "cli.add_command(secret_cmd)\n"
        'cli.add_command(secret_cmd, name="renamed-secret")\n'
        "cli.add_command(secret_grp)\n"
        "cli.add_command(hidden_ctor_grp)\n"
        "cli.add_command(hidden_ctor_cmd)\n",
    )

    ok_body = (
        "# App CLI\n\n## Commands\n\n"
        "### `app deploy`\nDeploy app.\n\n"
        "### `app admin-ops`\nAdmin operations.\n\n"
        "* **Sub-commands**:\n"
        "  - `app admin-ops reset-db` — Reset database\n"
        "  - `app admin-ops users promote` — Promote user\n\n"
        "### `app ops-tools`\nOps tools.\n\n"
        "* **Sub-commands**:\n"
        "  - `app ops-tools inspect-cache` — Inspect cache\n\n"
        "### `app custom-ops`\nCustom ops.\n\n"
        "* **Sub-commands**:\n"
        "  - `app custom-ops prune-logs` — Prune logs\n"
    )

    cmds, subs, nested, _c_pos, _s_pos, consumed, _roots = _extract_python_cli_model(main_py, ok_body)
    assert cmds == {"deploy", "admin-ops", "ops-tools", "custom-ops"}
    assert "reset-db" in subs["admin-ops"]
    assert "users" in subs["admin-ops"]
    assert nested[("admin-ops", "users")] == {"promote"}
    assert subs["ops-tools"] == {"inspect-cache"}
    assert subs["custom-ops"] == {"prune-logs"}
    assert {admin_py.resolve(), tools_py.resolve()}.issubset(consumed)

    for hidden_name in (
        "secret-sib",
        "secret-cmd",
        "renamed-secret",
        "secret-grp",
        "secret-sub",
        "attached-to-hidden",
        "hidden-ctor-grp",
        "hidden-ctor-cmd",
    ):
        assert hidden_name not in cmds
        assert hidden_name not in subs

    all_files = [admin_py, main_py, tools_py]
    doc_ok = make_contract_doc(repo / "eidos", "CTR-CLICK-F11-OK", "cli_args", "src/app/cli", ok_body)
    rep_multi = ValidationReport()
    verify_cli_contract_commands_multi(doc_ok, all_files, rep_multi)
    assert rep_multi.broken_references == []

    rep_single = ValidationReport()
    verify_cli_contract_commands(doc_ok, main_py, rep_single)
    assert rep_single.broken_references == []

    # Omitting `reset-db` and `inspect-cache` under Sub-commands MUST trigger forward drift
    doc_miss = make_contract_doc(
        repo / "eidos",
        "CTR-CLICK-F11-MISS",
        "cli_args",
        "src/app/cli",
        "# App CLI\n\n## Commands\n\n"
        "### `app deploy`\nDeploy app.\n\n"
        "### `app admin-ops`\nAdmin ops.\n\n"
        "* **Sub-commands**:\n"
        "  - `app admin-ops users promote` — Promote user\n\n"
        "### `app ops-tools`\nOps tools.\n\n"
        "* **Sub-commands**:\n"
        "  - `app ops-tools ghost-tool` — Phantom subcommand\n",
    )
    rep_miss = ValidationReport()
    verify_cli_contract_commands_multi(doc_miss, all_files, rep_miss)
    assert any("reset-db" in e and "not documented" in e for e in rep_miss.broken_references)
    assert any("inspect-cache" in e and "not documented" in e for e in rep_miss.broken_references)
    assert any("ghost-tool" in e and "does not exist" in e for e in rep_miss.broken_references)
    assert not any("secret" in e or "hidden" in e or "attached" in e for e in rep_miss.broken_references)


def test_polyglot_cli_rust_multiline_variants_and_builtin_flags(tmp_path: Path) -> None:
    """verify_polyglot_cli_contract tracks paren/brace/bracket depth in Rust Clap enums and exempts --help/-h/--version/-V."""
    cli_rs = write_text(
        tmp_path / "cli.rs",
        "#[derive(Subcommand)]\n"
        "pub enum Commands {\n"
        "    Deploy(\n"
        "        DeployArgs,\n"
        "    ),\n"
        "    Build {\n"
        "        TargetDir: PathBuf,\n"
        "    },\n"
        "    #[command(\n"
        '        about = "Run (mode)",\n'
        "    )]\n"
        "    Run,\n"
        "}\n"
        "pub struct GlobalOpts {\n"
        "    #[arg(long)]\n"
        "    pub verbose: bool,\n"
        "}\n",
    )
    doc_ok = make_contract_doc(
        tmp_path,
        "CTR-CLI-RS-OK",
        "cli_args",
        "cli.rs",
        "# Rust CLI\n\n"
        "| Command | Description |\n"
        "| --- | --- |\n"
        "| `deploy` | Deploy |\n"
        "| `build` | Build |\n"
        "| `run` | Run |\n\n"
        "Flags: `--verbose`, `--help`, `-h`, `--version`, `-V`.\n",
    )
    rep_ok = ValidationReport()
    verify_polyglot_cli_contract(doc_ok, cli_rs, rep_ok)
    assert rep_ok.broken_references == [], f"Unexpected Rust CLI drift: {rep_ok.broken_references}"

    # Phantom non-builtin flag MUST still trigger drift
    doc_bad = make_contract_doc(
        tmp_path,
        "CTR-CLI-RS-BAD",
        "cli_args",
        "cli.rs",
        "# Rust CLI\n\n* `command deploy`\n* `command build`\n* `command run`\nFlags: `--verbose`, `--help`, `--phantom-flag`.\n",
    )
    rep_bad = ValidationReport()
    verify_polyglot_cli_contract(doc_bad, cli_rs, rep_bad)
    assert any("--phantom-flag" in msg for msg in rep_bad.broken_references)
    assert not any("--help" in msg or "deploy-args" in msg or "target-dir" in msg for msg in rep_bad.broken_references)


def test_polyglot_cli_rust_clap_multiline_raw_strings_and_py_mcp_comments(tmp_path: Path) -> None:
    """Rust Clap multiline raw strings, Python MCP `#` comments/triple-quotes, and C#/Kotlin string literals in interfaces."""
    # Multiline raw string `r#"...\n..."#` with unbalanced parens/braces inside Clap Subcommand enum
    cli_rs = write_text(
        tmp_path / "cli_raw.rs",
        "#[derive(Subcommand)]\n"
        "pub enum Commands {\n"
        '    #[command(long_about = r#"\n'
        "Deploy the service (\n"
        "  FakeInsideString {\n"
        '"#)]\n'
        "    Deploy,\n"
        '    #[command(about = "Line1 (\nLine2 {")]\n'
        "    Rollback,\n"
        "}\n",
    )
    doc_rs = make_contract_doc(
        tmp_path,
        "CTR-CLI-RS-RAW",
        "cli_args",
        "cli_raw.rs",
        "# Rust CLI Raw\n\n* `command deploy`\n* `command rollback`\n",
    )
    rep_rs = ValidationReport()
    verify_polyglot_cli_contract(doc_rs, cli_rs, rep_rs)
    assert rep_rs.broken_references == [], f"Unexpected Rust Clap multiline-string drift: {rep_rs.broken_references}"

    # Python MCP decorator with `# )` comment inside call args + trailing `#` comment on stacked decorator
    py_mcp = (
        "@mcp.tool(\n"
        "    # note: closing ) inside comment\n"
        '    name="orders.create",\n'
        ")\n"
        "@require_auth  # enforce auth with ) in comment\n"
        "async def create_order_impl() -> None:\n"
        "    pass\n\n"
        "@mcp.tool()\n"
        "@cached  # trailing comment\n"
        "def list_orders() -> list[str]:\n"
        "    return []\n"
    )
    tools, resources, prompts = extract_mcp_symbols_from_text(".py", py_mcp)
    assert tools == ["orders.create", "list_orders"]
    assert resources == []
    assert prompts == []

    # Triple-quoted strings, escapes, blank/comment lines between decorators, and C#/Kotlin string literals in interface bodies
    py_mcp_triple = (
        '@mcp.tool(\n    description="""Line with \\" and ) inside""",\n    name="orders.cancel",\n)\n'
        "\n"
        "# standalone comment between decorator and def\n"
        '@tag("a\\"b")\n'
        "def cancel_order_impl() -> None:\n"
        "    pass\n"
    )
    t2, _, _ = extract_mcp_symbols_from_text(".py", py_mcp_triple)
    assert t2 == ["orders.cancel"]

    cs_verbatim_iface = write_text(
        tmp_path / "IVerbatim.cs",
        "public interface IVerbatim {\n"
        '    string Tag => @"C:\\dir\\""\\";\n'
        '    void Emit(string sep = "a\\"b", string raw = @"x(y)");\n'
        "}\n",
    )
    cs_v_doc = make_contract_doc(
        tmp_path,
        "CTR-CS-VERB",
        "code_interface",
        "IVerbatim.cs",
        "# Verbatim\n\n* `IVerbatim.Emit(sep, raw)`\n",
    )
    cs_v_rep = ValidationReport()
    verify_code_interface_contract(cs_v_doc, cs_verbatim_iface, cs_v_rep)
    assert cs_v_rep.broken_references == []

    kt_semi_iface = write_text(
        tmp_path / "ISemi.kt",
        'interface ISemi {\n    fun label(): String = "a\\"b";\n}\n',
    )
    kt_s_doc = make_contract_doc(
        tmp_path,
        "CTR-KT-SEMI",
        "code_interface",
        "ISemi.kt",
        "# Semi\n\n* `ISemi.label()`\n",
    )
    kt_s_rep = ValidationReport()
    verify_code_interface_contract(kt_s_doc, kt_semi_iface, kt_s_rep)
    assert kt_s_rep.broken_references == []


def test_polyglot_cli_rust_clap_custom_long_parens_and_intervening_attrs(tmp_path: Path) -> None:
    """Rust Clap CLI parity handles #[arg(long = '...')], ')' in help strings, and attributes before Subcommand enum."""
    clap_rs = write_text(
        tmp_path / "cli.rs",
        "use clap::{Parser, Subcommand};\n\n"
        "#[derive(Parser)]\n"
        "pub struct Cli {\n"
        '    #[arg(long = "output-format", help = "Format (json or yaml)")]\n'
        "    pub fmt: String,\n"
        "    #[arg(short = 'v', help = \"Verbose output (debug mode)\", long)]\n"
        "    #[allow(dead_code)]\n"
        "    pub verbose_logs: bool,\n"
        '    #[arg(help = "A very long positional input (required)")]\n'
        "    pub positional_target: String,\n"
        "}\n\n"
        "#[derive(Debug, Subcommand)]\n"
        '#[command(rename_all = "kebab-case")]\n'
        "#[allow(clippy::large_enum_variant)]\n"
        "pub(crate) enum Commands {\n"
        "    DeployRelease,\n"
        "    CheckStatus,\n"
        "}\n",
    )

    ok_doc = make_contract_doc(
        tmp_path,
        "CTR-CLAP-OK",
        "cli_args",
        "cli.rs",
        "# Rust CLI\n\n"
        "## Commands\n"
        "* `command deploy-release`\n"
        "* `command check-status`\n"
        "* Flags: `--output-format`, `--verbose-logs`\n",
    )
    ok_rep = ValidationReport()
    verify_polyglot_cli_contract(ok_doc, clap_rs, ok_rep)
    assert ok_rep.broken_references == []

    # Verify --fmt (the field name) is NOT accepted when long = "output-format" was specified, and --positional-target wasn't extracted
    bad_doc = make_contract_doc(
        tmp_path,
        "CTR-CLAP-BAD",
        "cli_args",
        "cli.rs",
        "# Rust CLI\n\n## Commands\n* `command deploy-release`\n* Flags: `--fmt`\n",
    )
    bad_rep = ValidationReport()
    verify_polyglot_cli_contract(bad_doc, clap_rs, bad_rep)
    joined = "\n".join(bad_rep.broken_references)
    assert "check-status" in joined
    assert "--output-format" in joined
    assert "--verbose-logs" in joined
    assert "--fmt" in joined
    assert "--positional-target" not in joined


def test_polyglot_cli_rust_clap_arg_function_call_long_syntax(tmp_path: Path) -> None:
    """_extract_rust_clap_arg_flags supports Clap 4 long('...') and long(r#'...'#) syntax."""
    rust_src = (
        "use clap::{Parser, Subcommand};\n\n"
        "#[derive(Parser)]\n"
        "pub struct Cli {\n"
        '    #[arg(long("custom-flag"), help = "Custom (mode)")]\n'
        "    pub flag_a: String,\n"
        "    #[arg(short = 'r', long(r#\"raw-flag\"#))]\n"
        "    pub flag_b: String,\n"
        '    #[arg(long(r##"double-hash"##))]\n'
        "    pub flag_c: bool,\n"
        '    #[arg(long = r#"eq-raw"#)]\n'
        "    pub flag_d: bool,\n"
        '    #[arg(long(r#"mismatched"##))]\n'
        "    pub flag_bad: bool,\n"
        "}\n\n"
        "#[derive(Subcommand)]\n"
        "pub enum Commands {\n"
        "    RunCheck,\n"
        "}\n"
    )
    assert _extract_rust_clap_arg_flags(rust_src) == [
        "--custom-flag",
        "--raw-flag",
        "--double-hash",
        "--eq-raw",
    ]

    rs_file = write_text(tmp_path / "cli.rs", rust_src)
    ok_doc = make_contract_doc(
        tmp_path,
        "CTR-CLAP-FN-OK",
        "cli_args",
        "cli.rs",
        "# CLI\n\n- `command run-check`\n- Flags: `--custom-flag`, `--raw-flag`, `--double-hash`, `--eq-raw`\n",
    )
    ok_rep = ValidationReport()
    verify_polyglot_cli_contract(ok_doc, rs_file, ok_rep)
    assert ok_rep.broken_references == []
