"""Wave 1 regression tests for consolidated core spec, workspace, lifecycle, and plugin primitives."""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from eidos.core.lifecycle.archiver import archive_deltas, archive_explorations
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.catalog import (
    resolve_safe_archive_dest,
    unlink_spec_with_ref_check_and_prune_parent,
)
from eidos.core.lifecycle.delta_engine import create_delta, delete_delta, set_delta_status
from eidos.core.lifecycle.delta_verifier import _strip_spec_comments
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory_engine import (
    _load_normalized_spec_embeddings,
    add_memory,
    archive_memory,
    detect_memory_overlaps,
    promote_memory,
    update_memory,
    verify_memory,
)
from eidos.core.spec.contract_parity import ContractParityValidator
from eidos.core.spec.models import SpecDocument, ValidationReport, infer_entity_type_from_path
from eidos.core.spec.parser import (
    extract_asciidoc_section_summary,
    extract_frontmatter,
    is_root_system_spec_file,
    parse_spec_file,
    resolve_local_schema_ref,
    scan_asciidoc_h2_sections,
    split_yaml_inline_comment,
    strip_asciidoc_comments,
)
from eidos.core.spec.schema_contract_parity import (
    collect_protocol_source_files,
    iter_contract_interface_sections,
    iter_section_lines_with_auth_column,
    load_contract_mapping_file,
)
from eidos.core.spec.source_contract_parity import (
    extract_json_rpc_methods_from_text,
    extract_mcp_symbols_from_text,
    find_auth_contradictions,
    verify_websocket_contract,
)
from eidos.core.spec.surface_validator import (
    PublicSurfaceValidator,
    resolve_all_source_paths,
    resolve_source_path,
)
from eidos.core.workspace.config import (
    EidosConfig,
    WorkspaceConfig,
    WorkspaceTestsConfig,
    expand_brace_globs,
    has_brace_glob,
    init_config_file,
    parse_first_brace_group,
)
from eidos.core.workspace.project import (
    atomic_write_bytes,
    check_not_symlink,
    discover_container_package_paths,
    discover_nested_subproject_prefixes,
    discover_polyglot_test_files,
    is_shallow_git_repository,
    is_test_binding_path_allowed,
    parse_test_binding,
    read_git_head_sha,
    resolve_git_dirs,
    resolve_spec_and_repo_roots,
    scope_git_paths_to_subproject,
)
from eidos.plugin.installer import (
    _remove_project_aider_conf,
    _update_project_aider_conf,
    install_plugin,
    uninstall_plugin,
    update_plugin,
)
from eidos.plugin.managed_block import BlockStatus, remove_managed_block, upsert_managed_block
from eidos.plugin.skills_lock import remove_skills_lock_entry, upsert_skills_lock_entry
from eidos.plugin.validator import validate_plugin_package
from eidos.plugin.version import resolve_plugin_root


def _git_init_with_commit(repo_root: Path) -> str:
    subprocess.run(["git", "init", "-q"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.email", "dev@acme.test"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "Acme Dev"], cwd=repo_root, check=True)
    readme = repo_root / "README.md"
    readme.write_text("# Acme\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo_root, check=True)
    res = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def test_inv_core_shared_primitives_dedup(tmp_path: Path) -> None:
    """Verify INV-CORE-SHARED-PRIMITIVES-DEDUP across SpecParser, DomainModels, RepoConfig, ProjectResolver, PublicSurfaceValidator, and ContractParityValidator."""
    # 1. Root system.adoc detection excludes memory/ and nested design/systems/*/system.adoc
    root_sys = tmp_path / "eidos" / "system.adoc"
    dot_spec_sys = tmp_path / ".spec" / "system.adoc"
    mem_sys = tmp_path / "eidos" / "memory" / "system.adoc"
    mem_arch_sys = tmp_path / "eidos" / "memory" / "archive" / "system.adoc"
    design_sys = tmp_path / "eidos" / "design" / "systems" / "acme" / "system.adoc"
    design_named_eidos = tmp_path / "eidos" / "design" / "systems" / "eidos" / "system.adoc"

    for p in (root_sys, dot_spec_sys, mem_sys, mem_arch_sys, design_sys, design_named_eidos):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("", encoding="utf-8")

    assert is_root_system_spec_file(root_sys) is True
    assert is_root_system_spec_file(dot_spec_sys) is True
    assert is_root_system_spec_file(mem_sys) is False
    assert is_root_system_spec_file(mem_arch_sys) is False
    assert is_root_system_spec_file(design_sys) is False
    assert is_root_system_spec_file(design_named_eidos) is False
    assert is_root_system_spec_file(tmp_path / "eidos" / "architecture" / "arch.adoc") is False

    # Empty root system.adoc hydrates SYS-UNINITIALIZED; empty nested system.adoc reports missing frontmatter
    assert parse_spec_file(root_sys).doc_id == "SYS-UNINITIALIZED"
    nested_doc = parse_spec_file(mem_sys)
    assert nested_doc.doc_type == "unknown"
    assert nested_doc.errors

    # Subdir entity inference parity across spec-root-relative and nested paths
    assert infer_entity_type_from_path("memory/mem-cache-rule-1234.adoc")[:2] == ("MEM-", "agent/memory")
    assert infer_entity_type_from_path("eidos/memory/mem-cache-rule-1234.adoc")[:2] == ("MEM-", "agent/memory")
    assert infer_entity_type_from_path("domains/memory/domain.adoc")[:2] == ("DOM-", "product/domain")
    assert infer_entity_type_from_path("design/clients/web/screens/orders.adoc")[:2] == ("SCR-", "design/screen")

    # 2. Brace-glob parsing & bounded linear-time deduplicated expansion
    assert parse_first_brace_group("src/{billing,ledger}/api.py") == (4, 19, ["billing", "ledger"])
    assert parse_first_brace_group("src/{unclosed/api/{a,b}.py") == (18, 22, ["a", "b"])
    assert parse_first_brace_group("src/[id]/page.tsx") is None
    assert has_brace_glob("src/{a,b}.py") is True
    assert has_brace_glob("src/{single}.py") is False
    assert expand_brace_globs("src/{unclosed/{a,b}.py") == ["src/{unclosed/a.py", "src/{unclosed/b.py"]
    assert expand_brace_globs("{a,a}" * 30) == ["a" * 30]

    # 3. Cycle-safe local #/$defs schema reference resolution merging sibling keys
    defs = {
        "a": {"$ref": "#/$defs/b", "description": "from-a"},
        "b": {"$ref": "#/$defs/c", "type": "string"},
        "c": {"$ref": "#/$defs/a", "minLength": 1},
    }
    resolved_ref = resolve_local_schema_ref({"$ref": "#/$defs/a", "title": "Leaf"}, defs)
    assert resolved_ref["title"] == "Leaf"
    assert resolved_ref["description"] == "from-a"
    assert resolved_ref["type"] == "string"
    assert resolved_ref["minLength"] == 1

    # 4. Fence-aware AsciiDoc comment stripping, H2 scanning, and section summary extraction
    adoc_body = (
        "= Spec: Billing\n"
        ":toc: left\n\n"
        "Preamble https://acme.example/api//v1 stays intact.\n"
        "// Full-line comment removed\n"
        "////\n"
        "== Hidden Comment Heading\n"
        "////\n\n"
        "== Problem Statement\n"
        "[source,python]\n"
        "----\n"
        "== Not A Heading Inside Listing\n"
        "x = 1\n"
        "----\n"
        "First prose line\n"
        "continues cleanly.\n\n"
        "Second paragraph.\n\n"
        "== Architectural Boundary\n"
        "Non-interface prose.\n"
    )
    stripped = strip_asciidoc_comments(adoc_body)
    assert "https://acme.example/api//v1" in stripped
    assert "Full-line comment" not in stripped
    assert "Hidden Comment Heading" not in stripped

    sections, has_h2 = scan_asciidoc_h2_sections(stripped)
    assert has_h2 is True
    assert [h for h, _ in sections] == ["", "Problem Statement", "Architectural Boundary"]
    raw_sections, raw_has_h2 = scan_asciidoc_h2_sections(adoc_body)
    assert raw_has_h2 is True
    assert [h for h, _ in raw_sections] == ["", "Problem Statement", "Architectural Boundary"]
    assert extract_asciidoc_section_summary(adoc_body, r"problem\s+statement") == "First prose line continues cleanly."
    full_sec = extract_asciidoc_section_summary(adoc_body, r"problem\s+statement", first_paragraph_only=False)
    assert "Second paragraph." in full_sec

    bullet_only_body = (
        "= Exploration\n\n"
        "```yaml\n"
        "*Context:* ignored inside code fence\n"
        "```\n\n"
        "* *Context:* Chosen architecture summary.\n"
    )
    assert (
        extract_asciidoc_section_summary(bullet_only_body, r"summary", bullet_label_pattern=r"context")
        == "Chosen architecture summary."
    )

    # Fence-aware strip_asciidoc_comments & unclosed-//// guard in strip_asciidoc_comments + scan_asciidoc_h2_sections
    verbatim_and_unclosed_adoc = (
        "= Spec: Verbatim & Unclosed Delimiters\n\n"
        "== Code Listing\n"
        "[source,csharp]\n"
        "----\n"
        "// keep listing line comment\n"
        "////\n"
        "const int x = 1;\n"
        "----\n"
        "```ts\n"
        "// keep markdown fenced comment\n"
        "////\n"
        "```\n"
        "====\n"
        "// strip comment inside prose example container\n"
        "Visible prose example.\n"
        "====\n"
        "//////\n\n"
        "== Trailing Section\n"
        "Preserved after lone unclosed comment delimiter.\n"
    )
    stripped_verbatim = strip_asciidoc_comments(verbatim_and_unclosed_adoc)
    assert "// keep listing line comment" in stripped_verbatim
    assert "// keep markdown fenced comment" in stripped_verbatim
    assert "strip comment inside prose example" not in stripped_verbatim
    assert "Visible prose example." in stripped_verbatim
    assert "Preserved after lone unclosed comment delimiter." in stripped_verbatim
    assert "//////" not in stripped_verbatim

    v_sections, v_has_h2 = scan_asciidoc_h2_sections(verbatim_and_unclosed_adoc)
    assert v_has_h2 is True
    assert [h for h, _ in v_sections] == ["Code Listing", "Trailing Section"]
    assert extract_asciidoc_section_summary(verbatim_and_unclosed_adoc, r"trailing\s+section") == (
        "Preserved after lone unclosed comment delimiter."
    )

    # 5. PublicSurfaceValidator derives _PROSE_ENTITY_PREFIXES from ENTITY_ID_PREFIXES (including MEM)
    assert "MEM" in PublicSurfaceValidator._PROSE_ENTITY_PREFIXES
    src_dir = tmp_path / "src" / "ledger"
    src_dir.mkdir(parents=True)
    mod_py = src_dir / "service.py"
    mod_py.write_text("def post_entry() -> bool:\n    return True\n", encoding="utf-8")
    assert resolve_source_path(tmp_path, tmp_path / "eidos", "src/{billing,ledger}/service.py") == mod_py
    assert resolve_all_source_paths(tmp_path, tmp_path / "eidos", "src/ledger/*.py") == [mod_py]

    cmp_doc = SpecDocument(
        file_path=tmp_path / "eidos" / "architecture" / "components" / "ledger.adoc",
        frontmatter={
            "type": "tech/component",
            "id": "CMP-LEDGER",
            "title": "Ledger",
            "container": "CNT-BILLING",
            "status": "active",
            "source_path": "src/ledger/service.py",
        },
        body=(
            "= Component: Ledger\n\n"
            "== Key Responsibilities\n"
            "Honors `MEM-CACHE-RULE-1234.guidance` without emitting false prose symbol warnings.\n\n"
            "== Public Surface\n"
            "* `post_entry() -> bool`\n"
        ),
        doc_type="tech/component",
        doc_id="CMP-LEDGER",
    )
    surf_report = ValidationReport(documents=[cmp_doc])
    psv = PublicSurfaceValidator()
    repo_acc: dict[str, object] = {
        "symbols": set(),
        "classes": set(),
        "methods": set(),
        "methods_by_class": {},
        "bases_by_class": {},
        "parsed_files": set(),
    }
    psv._verify_entity_public_surface(cmp_doc, tmp_path, tmp_path / "eidos", surf_report, repo_symbol_acc=repo_acc)
    psv._verify_prose_symbol_drift([cmp_doc], tmp_path, tmp_path / "eidos", surf_report, repo_acc)
    assert surf_report.broken_references == []
    assert surf_report.warnings == []

    # 6. Single-H2 contract section preservation vs multi-H2 non-interface filtering
    single_h2 = "= Contract\n\n== Bounded Context API\n|===\n| `/orders` | GET |\n|===\n"
    single_chunks = iter_contract_interface_sections(single_h2)
    assert len(single_chunks) == 1
    assert "/orders" in single_chunks[0]

    multi_h2 = (
        "= Contract\n\n"
        "== Endpoints\n"
        "|===\n| `/orders` | GET |\n|===\n\n"
        "== Architectural Context\n"
        "Mentions `/legacy-ignored` only as background prose.\n"
    )
    multi_chunks = iter_contract_interface_sections(multi_h2)
    assert len(multi_chunks) == 1
    assert "/legacy-ignored" not in multi_chunks[0]

    # 7. Test-pruned rest_http directory scanning (excluding __tests__/, *Tests.cs, singular *Test.cs, *Test.java)
    api_dir = tmp_path / "services" / "orders"
    (api_dir / "__tests__").mkdir(parents=True)
    live_route = api_dir / "routes.py"
    live_route.write_text(
        "from fastapi import APIRouter\nrouter = APIRouter()\n\n@router.get('/orders')\ndef list_orders():\n    return []\n",
        encoding="utf-8",
    )
    (api_dir / "__tests__" / "mock_routes.ts").write_text("app.get('/mock-only', handler);\n", encoding="utf-8")
    (api_dir / "OrdersControllerTest.cs").write_text(
        '[ApiController]\n[Route("test-only")]\npublic class OrdersControllerTest { [HttpGet] public void Get() {} }\n',
        encoding="utf-8",
    )
    (api_dir / "OrdersResourceTest.java").write_text(
        '@RestController\npublic class OrdersResourceTest { @GetMapping("/java-test") public void get() {} }\n',
        encoding="utf-8",
    )

    collected_files = collect_protocol_source_files(api_dir, frozenset({".py", ".ts", ".cs", ".java"}), skip_tests=True)
    assert collected_files == [live_route]

    rest_doc = SpecDocument(
        file_path=tmp_path / "eidos" / "architecture" / "contracts" / "orders-http.adoc",
        frontmatter={
            "type": "tech/contract",
            "id": "CTR-ORDERS",
            "title": "Orders API",
            "provider": "CNT-BILLING",
            "protocol": "rest_http",
            "status": "active",
            "specification_file": "services/orders",
        },
        body="= Contract: Orders API\n\n== Endpoints\n* `GET /orders`\n",
        doc_type="tech/contract",
        doc_id="CTR-ORDERS",
    )
    cpv = ContractParityValidator()
    rest_report = ValidationReport(documents=[rest_doc])
    cpv._verify_contract_protocol("rest_http", rest_doc, api_dir, rest_report)
    assert rest_report.broken_references == []

    # 8. Headerless |=== table row 1 auth contradiction detection on SignalR websocket contracts
    hub_cs = tmp_path / "OrdersHub.cs"
    hub_cs.write_text(
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.SignalR;\n"
        "[Authorize]\n"
        "public class OrdersHub : Hub {\n"
        "    [AllowAnonymous]\n"
        "    public Task BroadcastOrder(string id) => Task.CompletedTask;\n"
        "}\n",
        encoding="utf-8",
    )
    ws_doc = SpecDocument(
        file_path=tmp_path / "eidos" / "architecture" / "contracts" / "orders-ws.adoc",
        frontmatter={
            "type": "tech/contract",
            "id": "CTR-ORDERS-WS",
            "title": "Orders Hub",
            "provider": "CNT-BILLING",
            "protocol": "websocket",
            "status": "active",
            "specification_file": "OrdersHub.cs",
        },
        body=(
            "= Contract: Orders Hub\n\n"
            "== Hub Methods\n"
            "|===\n"
            '| `BroadcastOrder` | `[Authorize(Policy = "OrdersWrite")]` |\n'
            "|===\n"
        ),
        doc_type="tech/contract",
        doc_id="CTR-ORDERS-WS",
    )
    ws_report = ValidationReport(documents=[ws_doc])
    verify_websocket_contract(
        ws_doc,
        hub_cs,
        ws_report,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert any("BroadcastOrder" in err and "[AllowAnonymous]" in err for err in ws_report.broken_references)


def test_inv_lifecycle_plugin_atomic_and_archive_dedup(tmp_path: Path) -> None:
    """Verify INV-LIFECYCLE-PLUGIN-ATOMIC-AND-ARCHIVE-DEDUP across Workspace, Lifecycle, AuditEngine, and Plugin operations."""
    # 1. Zero upward CNT-EIDOS-CORE -> CNT-EIDOS-VCS imports in delta_verifier.py
    dv_src = (
        Path(__file__).resolve().parents[1] / "src" / "eidos" / "core" / "lifecycle" / "delta_verifier.py"
    ).read_text(encoding="utf-8")
    dv_tree = ast.parse(dv_src)
    vcs_imports = [
        node
        for node in ast.walk(dv_tree)
        if (isinstance(node, ast.ImportFrom) and (node.module or "").startswith("eidos.vcs"))
        or (isinstance(node, ast.Import) and any(alias.name.startswith("eidos.vcs") for alias in node.names))
    ]
    assert vcs_imports == []

    # 2. Symlink rejection (including symlinked target roots and skills-lock removal)
    real_proj = tmp_path / "real_proj"
    real_proj.mkdir()
    init_repository(real_proj, title="Acme Platform")
    head_sha = _git_init_with_commit(real_proj)

    symlink_root = tmp_path / "linked_proj"
    symlink_root.symlink_to(real_proj, target_is_directory=True)

    with pytest.raises(FileExistsError, match="symlink"):
        upsert_managed_block(
            symlink_root / "AGENTS.md",
            "agents-md",
            "managed content\n",
            target="codex",
            skills_dir=".agents/skills",
            root=symlink_root,
        )

    with pytest.raises(FileExistsError, match="symlink"):
        remove_skills_lock_entry(symlink_root)

    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(symlink_root / "eidos")
    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(symlink_root / "eidos", force=True)
    assert not (real_proj / "eidos" / "eidos.yaml").exists()

    linked_eidos = tmp_path / "direct_eidos_link"
    linked_eidos.symlink_to(real_proj / "eidos", target_is_directory=True)
    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(linked_eidos, force=True)

    lock_target = tmp_path / "outside_lock.json"
    lock_target.write_text('{"skills": {"eidos": {}}}\n', encoding="utf-8")
    (real_proj / "skills-lock.json").symlink_to(lock_target)
    assert remove_skills_lock_entry(real_proj) is False
    assert lock_target.exists()
    (real_proj / "skills-lock.json").unlink()

    # 3. Mode-preserving / umask-compatible atomic writes (never clobbering to 0o600)
    cur_umask = os.umask(0o022)
    os.umask(cur_umask)
    expected_default_mode = 0o666 & ~cur_umask

    cfg_path = init_config_file(real_proj / "eidos")
    assert (cfg_path.stat().st_mode & 0o777) == expected_default_mode
    os.chmod(cfg_path, 0o640)
    init_config_file(real_proj / "eidos", force=True)
    assert (cfg_path.stat().st_mode & 0o777) == 0o640

    skill_dir = real_proj / ".agents" / "skills" / "eidos"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: eidos\ndescription: skill\n---\nBody\n", encoding="utf-8")

    lock_file = upsert_skills_lock_entry(real_proj, skill_dir=skill_dir)
    assert (lock_file.stat().st_mode & 0o777) == expected_default_mode
    os.chmod(lock_file, 0o640)
    upsert_skills_lock_entry(real_proj, skill_dir=skill_dir)
    assert (lock_file.stat().st_mode & 0o777) == 0o640
    assert remove_skills_lock_entry(real_proj) is True

    agents_md = real_proj / "AGENTS.md"
    res_block = upsert_managed_block(
        agents_md,
        "agents-md",
        "managed body\n",
        target="codex",
        skills_dir=".agents/skills",
        root=real_proj,
    )
    assert res_block.status == BlockStatus.CREATED
    assert (agents_md.stat().st_mode & 0o777) == expected_default_mode
    os.chmod(agents_md, 0o640)
    upsert_managed_block(
        agents_md,
        "agents-md",
        "updated managed body\n",
        target="codex",
        skills_dir=".agents/skills",
        force=True,
        root=real_proj,
    )
    assert (agents_md.stat().st_mode & 0o777) == 0o640
    assert (
        remove_managed_block(agents_md, "agents-md", unlink_if_empty=True, root=real_proj).status == BlockStatus.REMOVED
    )

    # 4. Git worktree / HEAD / shallow helpers in CNT-EIDOS-CORE (project.py)
    git_dirs = resolve_git_dirs(real_proj)
    assert git_dirs is not None
    assert read_git_head_sha(real_proj) == head_sha
    assert read_git_head_sha(real_proj, ref="--unsafe-flag") is None
    assert is_shallow_git_repository(real_proj) is False

    # Linked worktree simulation (.git file + commondir + packed-refs + shallow)
    wt_root = tmp_path / "linked_worktree"
    wt_git_dir = real_proj / ".git" / "worktrees" / "wt1"
    wt_git_dir.mkdir(parents=True)
    wt_root.mkdir()
    (wt_root / ".git").write_text(f"gitdir: {wt_git_dir}\n", encoding="utf-8")
    (wt_git_dir / "commondir").write_text("../..\n", encoding="utf-8")
    (wt_git_dir / "HEAD").write_text("ref: refs/heads/packed-branch\n", encoding="utf-8")
    (real_proj / ".git" / "packed-refs").write_text(
        f"# pack-refs with: peeled fully-peeled sorted\n{head_sha} refs/heads/packed-branch\n",
        encoding="utf-8",
    )
    assert read_git_head_sha(wt_root) == head_sha
    (real_proj / ".git" / "shallow").write_text(f"{head_sha}\n", encoding="utf-8")
    assert is_shallow_git_repository(wt_root) is True
    (real_proj / ".git" / "shallow").unlink()

    # 5. AuditEngine.audit_delta handles ambiguous SpecDelta prefixes without uncaught ValueError
    d1 = create_delta(real_proj / "eidos", raw_id="DLT-2026-001", title="Billing Cleanup", slug_suffix=True)
    d2 = create_delta(real_proj / "eidos", raw_id="DLT-2026-001", title="Orders Cleanup", slug_suffix=True)
    assert d1.exists() and d2.exists()

    auditor = AuditEngine(repo_root=real_proj, eidos_dir=real_proj / "eidos")
    ambig_res = auditor.audit_delta("DLT-2026-001")
    assert ambig_res.status == "ERROR"
    assert ambig_res.is_clean is False
    assert "Multiple specifications match" in (ambig_res.error_message or "") or "Ambiguous" in (
        ambig_res.error_message or ""
    )

    ok_del1, _, _ = delete_delta(real_proj / "eidos", d1.stem)
    ok_del2, _, _ = delete_delta(real_proj / "eidos", d2.stem)
    assert ok_del1 and ok_del2

    # 6. SKILL.md BOM + multiline '---' frontmatter validation & .aider.conf.yml '' inline comment handling
    plugin_pkg = tmp_path / "plugin_pkg"
    skill_sub = plugin_pkg / "skills" / "acme-helper"
    skill_sub.mkdir(parents=True)
    (plugin_pkg / "VERSION").write_text("1.2.0\n", encoding="utf-8")
    (skill_sub / "SKILL.md").write_text(
        "\ufeff---\n"
        "name: acme-helper\n"
        "description: |\n"
        "  First line of skill description\n"
        "  ---\n"
        "  Second line after embedded horizontal rule\n"
        "---\n"
        "# Acme Helper\n",
        encoding="utf-8",
    )
    pv_report = validate_plugin_package(plugin_pkg)
    assert pv_report.is_valid is True, pv_report.errors

    aider_conf = real_proj / ".aider.conf.yml"
    aider_conf.write_text(
        "read:\n  - 'docs/guide''s#1.md' # keep user's inline comment\n",
        encoding="utf-8",
    )
    assert _update_project_aider_conf(aider_conf) == aider_conf
    updated_aider = aider_conf.read_text(encoding="utf-8")
    assert "AGENTS.md" in updated_aider
    assert "# keep user's inline comment" in updated_aider
    assert _remove_project_aider_conf(aider_conf) is True
    restored_aider = aider_conf.read_text(encoding="utf-8")
    assert "AGENTS.md" not in restored_aider
    assert "'docs/guide''s#1.md' # keep user's inline comment" in restored_aider


def test_wave1_workspace_test_discovery_and_lifecycle_helpers(tmp_path: Path) -> None:
    """Exercise polyglot test discovery, subproject path scoping, test_binding helpers, and archive/memory flows."""
    init_repository(tmp_path, title="Acme Workspace")
    eidos_dir = tmp_path / "eidos"

    cnt_file = eidos_dir / "architecture" / "containers" / "billing.adoc"
    cnt_file.parent.mkdir(parents=True, exist_ok=True)
    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "container_type: service\n"
        "status: active\n"
        "source_path:\n"
        "  - services/billing/**\n"
        "---\n"
        "= Container: Billing Service\n",
        encoding="utf-8",
    )
    assert discover_container_package_paths(eidos_dir) == ["services/billing"]

    # Nested subproject discovery & Git path scoping
    sub_root = tmp_path / "packages" / "subapp"
    init_repository(sub_root, title="Sub App")
    prefixes = discover_nested_subproject_prefixes(tmp_path)
    assert prefixes == ("packages/subapp/",)

    scoped = scope_git_paths_to_subproject(
        [
            "services/billing/app.py",
            "packages/subapp/src/index.ts",
            "",
        ],
        git_root=tmp_path,
        repo_root=tmp_path,
    )
    assert scoped == ["services/billing/app.py"]
    sub_scoped = scope_git_paths_to_subproject(
        ["packages/subapp/src/index.ts", "services/billing/app.py"],
        git_root=tmp_path,
        repo_root=sub_root,
    )
    assert sub_scoped == ["src/index.ts"]

    # Non-Git polyglot test discovery + nested subproject exclusion
    py_test = tmp_path / "tests" / "test_billing.py"
    py_test.parent.mkdir(parents=True, exist_ok=True)
    py_test.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (sub_root / "tests").mkdir(parents=True, exist_ok=True)
    (sub_root / "tests" / "test_sub.py").write_text("def test_sub():\n    assert True\n", encoding="utf-8")

    discovered_tests = discover_polyglot_test_files(tmp_path, eidos_dir=eidos_dir)
    assert list(discovered_tests.keys()) == ["tests/test_billing.py"]

    # parse_test_binding & is_test_binding_path_allowed
    assert parse_test_binding("./tests/test_billing.py::TestSuite::test_ok") == (
        "tests/test_billing.py",
        "TestSuite::test_ok",
    )
    assert parse_test_binding("tests/test_billing.py", allow_bare_file=False) is None
    assert parse_test_binding("./tests/test_billing.py", allow_bare_file=True) == ("tests/test_billing.py", "")
    assert parse_test_binding("TBD") is None
    assert parse_test_binding("tests/test_billing.py::") is None
    assert parse_test_binding(None) is None

    ok_path, abs_test = is_test_binding_path_allowed("tests/test_billing.py", tmp_path, eidos_dir=eidos_dir)
    assert ok_path is True and abs_test == py_test.resolve()
    assert is_test_binding_path_allowed("../outside.py", tmp_path, eidos_dir=eidos_dir) == (False, None)
    assert is_test_binding_path_allowed("/abs/test.py", tmp_path, eidos_dir=eidos_dir) == (False, None)

    excl_cfg = EidosConfig(workspace=WorkspaceConfig(tests=WorkspaceTestsConfig(exclude=("tests/excluded/**",))))
    assert is_test_binding_path_allowed("tests/excluded/test_skip.py", tmp_path, repo_config=excl_cfg) == (False, None)

    # YAML inline comment splitting, MCP/JSON-RPC extraction, mapping loader, and archive/memory helpers
    val_s, cmt_s = split_yaml_inline_comment("{a: 'x#1', b: [1, 2]}  # trailing")
    assert val_s == "{a: 'x#1', b: [1, 2]}"
    assert cmt_s == "  # trailing"

    tools, resources, prompts = extract_mcp_symbols_from_text(
        ".py",
        "@mcp.tool(name='query_ledger')\ndef _impl():\n    pass\n"
        "@mcp.resource('ledger://balances')\ndef _res():\n    pass\n"
        "@mcp.prompt()\ndef summarize_ledger():\n    pass\n",
    )
    assert (tools, resources, prompts) == (["query_ledger"], ["ledger://balances"], ["summarize_ledger"])
    assert "ping_rpc" in extract_json_rpc_methods_from_text(".ts", "server.registerTool('ping_rpc', handler);")
    assert find_auth_contradictions(("allow_anonymous", (), ()), "authorize", (), ()) == [
        ("expected_anonymous", "authorize")
    ]

    bad_yaml = tmp_path / "bad_openapi.yaml"
    bad_yaml.write_text("- not-a-mapping\n", encoding="utf-8")
    dummy_doc = SpecDocument(file_path=cnt_file, frontmatter={}, body="", doc_type="tech/contract", doc_id="CTR-X")
    map_rep = ValidationReport()
    assert load_contract_mapping_file(dummy_doc, bad_yaml, "OpenAPI", map_rep) is None
    assert any("root must be a mapping" in e for e in map_rep.broken_references)

    rows = list(
        iter_section_lines_with_auth_column("|===\n| Path | Auth |\n| `/a` | `jwt` |\n|===\n", lambda _c, _l: False)
    )
    assert len(rows) == 1 and rows[0][2] == "jwt"

    # Memory add -> update -> archive + exploration/delta archive collection
    created_mem = add_memory(
        eidos_dir,
        title="Ledger Decimal Rounding",
        category="project",
        guidance="Always quantize ledger amounts with ROUND_HALF_EVEN.",
        why="Prevents penny drift.",
        use_semantic=False,
    )
    updated_mem = update_memory(
        eidos_dir,
        created_mem["id"],
        why="Prevents cumulative rounding drift across batch settlements.",
    )
    assert updated_mem["id"] == created_mem["id"]
    archived_mem = archive_memory(eidos_dir, created_mem["id"], reason="Superseded by formal policy.")
    assert archived_mem["moved"] is True

    exp_dir = eidos_dir / "explorations"
    exp_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(2):
        (exp_dir / f"exp-2026-00{idx + 1}-spike.adoc").write_text(
            f"---\ntype: product/exploration\nid: EXP-2026-00{idx + 1}\ntitle: Spike {idx + 1}\nstatus: adopted\n---\n"
            f"= Exploration: Spike {idx + 1}\n\n== Summary\nAdopted design {idx + 1}.\n",
            encoding="utf-8",
        )
    exp_arch = archive_explorations(eidos_dir, keep_recent=1)
    assert exp_arch["archived_count"] == 1
    assert archive_deltas(eidos_dir, keep_recent=1)["deltas"]["archived_count"] == 0

    # set_delta_status refuses to mutate archived SpecDeltas in-place
    create_delta(eidos_dir, raw_id="DLT-2026-077", title="Rejected Billing Trial")
    ok_rej, _, _, _ = set_delta_status(eidos_dir, "DLT-2026-077", "rejected")
    assert ok_rej is True
    dlt_arch_res = archive_deltas(eidos_dir, keep_recent=0, include_explorations=False)
    assert dlt_arch_res["deltas"]["archived_count"] == 1
    archived_dlt_path = next((eidos_dir / "deltas" / "archive").glob("*dlt-2026-077*.adoc"))
    archived_before = archived_dlt_path.read_text(encoding="utf-8")
    ok_mut_arch, msg_mut_arch, ret_arch_path, prev_arch_status = set_delta_status(eidos_dir, "DLT-2026-077", "approved")
    assert ok_mut_arch is False
    assert "Cannot update status of archived SpecDelta" in msg_mut_arch
    assert ret_arch_path == archived_dlt_path.resolve()
    assert prev_arch_status == "rejected"
    assert archived_dlt_path.read_text(encoding="utf-8") == archived_before

    # resolve_safe_archive_dest collision fallback & atomic_write_bytes / check_not_symlink / resolve_plugin_root
    arch_dest_dir = tmp_path / "custom_archive"
    first_dest = resolve_safe_archive_dest(arch_dest_dir, "item.adoc", "EXP-2026-099")
    first_dest.write_text(
        "---\ntype: product/exploration\nid: EXP-2026-098\ntitle: Other\nstatus: adopted\n---\n", encoding="utf-8"
    )
    second_dest = resolve_safe_archive_dest(arch_dest_dir, "item.adoc", "EXP-2026-099")
    assert second_dest != first_dest

    scratch = tmp_path / "scratch" / "note.adoc"
    atomic_write_bytes(scratch, b"hello\n", root=tmp_path)
    check_not_symlink(scratch, root=tmp_path, stop_at=tmp_path)
    sym_parent = tmp_path / "sym_scratch"
    sym_parent.symlink_to(tmp_path / "scratch", target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        check_not_symlink(sym_parent / "note.adoc", root=tmp_path)

    no_git_dir = tmp_path / "plain_non_git"
    no_git_dir.mkdir()
    assert resolve_git_dirs(no_git_dir) is None
    assert is_shallow_git_repository(no_git_dir) is False
    assert read_git_head_sha(no_git_dir) is None
    assert discover_container_package_paths(tmp_path / "missing_eidos") == []
    assert discover_polyglot_test_files(tmp_path / "missing_repo") == {}

    bad_wt1 = tmp_path / "bad_wt1"
    bad_wt1.mkdir()
    (bad_wt1 / ".git").write_text("corrupt-header\n", encoding="utf-8")
    assert resolve_git_dirs(bad_wt1) is None
    (bad_wt1 / ".git").write_text("gitdir:   \n", encoding="utf-8")
    assert resolve_git_dirs(bad_wt1) is None

    git_test_repo = tmp_path / "git_test_repo"
    git_test_repo.mkdir()
    git_sha = _git_init_with_commit(git_test_repo)
    assert read_git_head_sha(git_test_repo, ref="HEAD~0") == git_sha
    head_file = git_test_repo / ".git" / "HEAD"
    orig_head = head_file.read_text(encoding="utf-8")
    head_file.write_text(f"{git_sha}\n", encoding="utf-8")
    assert read_git_head_sha(git_test_repo) == git_sha
    head_file.write_text("ref: ../outside\n", encoding="utf-8")
    assert read_git_head_sha(git_test_repo) is None
    head_file.write_text("malformed-head\n", encoding="utf-8")
    assert read_git_head_sha(git_test_repo) is None
    head_file.write_text(orig_head, encoding="utf-8")

    (git_test_repo / "tests").mkdir()
    (git_test_repo / "tests" / "test_unit.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "add", "tests/test_unit.py"], cwd=git_test_repo, check=True)
    git_discovered = discover_polyglot_test_files(git_test_repo)
    assert list(git_discovered.keys()) == ["tests/test_unit.py"]

    ws_excl_cfg = EidosConfig(workspace=WorkspaceConfig(exclude=("ignored_dir/**", "tests/test_skip_me.py")))
    (no_git_dir / "ignored_dir").mkdir()
    (no_git_dir / "ignored_dir" / "test_ignored.py").write_text("def test_i():\n    pass\n", encoding="utf-8")
    (no_git_dir / "tests").mkdir()
    (no_git_dir / "tests" / "test_skip_me.py").write_text("def test_s():\n    pass\n", encoding="utf-8")
    (no_git_dir / "tests" / "test_keep_me.py").write_text("def test_k():\n    pass\n", encoding="utf-8")
    assert list(discover_polyglot_test_files(no_git_dir, repo_config=ws_excl_cfg).keys()) == ["tests/test_keep_me.py"]

    assert parse_test_binding("./", allow_bare_file=True) is None
    assert parse_test_binding("tests/a.py::TBD") is None
    assert is_test_binding_path_allowed("./TBD", no_git_dir) == (False, None)
    assert is_test_binding_path_allowed("tests/test_keep_me.py", no_git_dir)[0] is True
    assert is_test_binding_path_allowed("tests/test_skip_me.py", no_git_dir, repo_config=ws_excl_cfg) == (False, None)

    ok_unl, _, _ = unlink_spec_with_ref_check_and_prune_parent(
        eidos_dir,
        cnt_file,
        "CNT-BILLING",
        entity_noun="specification",
        force=True,
    )
    assert ok_unl is True
    assert resolve_plugin_root(tmp_path) == tmp_path.resolve()
    assert resolve_spec_and_repo_roots(eidos_dir)[0] == eidos_dir.resolve()
    fm_parsed, _, fm_err = extract_frontmatter("\ufeff---\nid: SYS-ACME\n---\n= System\n")
    assert fm_err is None and fm_parsed == {"id": "SYS-ACME"}


def test_wave1_differential_review_dr01_to_dr07_regressions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression suite for Wave 1 differential review findings DR-01 through DR-07."""
    # --- DR-01: Plugin installer/uninstaller/updater symlinked project_dir + atomic .aider.conf.yml ---
    real_repo = tmp_path / "acme_real"
    real_repo.mkdir()
    init_repository(real_repo, title="Acme Real")
    _git_init_with_commit(real_repo)
    (real_repo / "sub").mkdir()

    linked_repo = tmp_path / "acme_link"
    linked_repo.symlink_to(real_repo, target_is_directory=True)

    for sym_dir in (linked_repo, linked_repo / "sub"):
        with pytest.raises(FileExistsError, match="symlink"):
            install_plugin("codex", project_dir=sym_dir, allow_external_cli=False)
        with pytest.raises(FileExistsError, match="symlink"):
            uninstall_plugin("codex", project_dir=sym_dir, allow_external_cli=False)
        with pytest.raises(FileExistsError, match="symlink"):
            update_plugin("codex", project_dir=sym_dir, allow_external_cli=False)
    assert not (real_repo / "AGENTS.md").exists()

    aider_conf = real_repo / ".aider.conf.yml"
    aider_conf.write_text("model: sonnet\n", encoding="utf-8")
    os.chmod(aider_conf, 0o640)
    _update_project_aider_conf(aider_conf)
    assert (aider_conf.stat().st_mode & 0o777) == 0o640
    assert _remove_project_aider_conf(aider_conf) is True
    assert (aider_conf.stat().st_mode & 0o777) == 0o640

    with pytest.raises(FileExistsError, match="symlink"):
        _remove_project_aider_conf(linked_repo / ".aider.conf.yml")

    ext_aider = tmp_path / "ext_aider.yml"
    ext_aider.write_text("read:\n  - AGENTS.md\n", encoding="utf-8")
    sym_aider = real_repo / "sym_aider.yml"
    sym_aider.symlink_to(ext_aider)
    with pytest.raises(FileExistsError, match="symlink"):
        _remove_project_aider_conf(sym_aider)
    sym_aider.unlink()

    # --- DR-02: Memory engine & archiver symlinked eidos_dir / memory dir + atomic writes ---
    eidos_dir = real_repo / "eidos"
    pol_path = eidos_dir / "policies" / "pol-rounding.adoc"
    pol_path.parent.mkdir(parents=True, exist_ok=True)
    pol_path.write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-ROUNDING\n"
        "title: Ledger Rounding Policy\n"
        "status: active\n"
        "---\n"
        "= Policy: Ledger Rounding Policy\n\n"
        "Quantize settlement totals with ROUND_HALF_EVEN.\n",
        encoding="utf-8",
    )
    mem_res = add_memory(
        eidos_dir,
        title="Settlement Rounding Rule",
        category="project",
        guidance="Quantize settlement totals with ROUND_HALF_EVEN.",
        why="Avoids cumulative drift.",
        use_semantic=False,
    )
    mem_file = Path(mem_res["path"])
    os.chmod(mem_file, 0o640)
    update_memory(eidos_dir, mem_res["id"], why="Avoids penny drift across batches.", use_semantic=False)
    assert (mem_file.stat().st_mode & 0o777) == 0o640

    sym_eidos = tmp_path / "sym_eidos"
    sym_eidos.symlink_to(eidos_dir, target_is_directory=True)
    for sym_ed in (sym_eidos, linked_repo / "eidos"):
        with pytest.raises(ValueError, match="symbolic link"):
            add_memory(sym_ed, title="Blocked", category="project", guidance="Rule.", use_semantic=False)
        with pytest.raises(ValueError, match="symbolic link"):
            update_memory(sym_ed, mem_res["id"], why="Blocked", use_semantic=False)
        with pytest.raises(ValueError, match="symbolic link"):
            verify_memory(sym_ed, mem_res["id"])
        with pytest.raises(ValueError, match="symbolic link"):
            archive_memory(sym_ed, mem_res["id"])
        with pytest.raises(ValueError, match="symbolic link"):
            promote_memory(sym_ed, mem_res["id"], to_kind="policy", spec_id="POL-ROUNDING")
        with pytest.raises(ValueError, match="symbolic link"):
            archive_explorations(sym_ed, keep_recent=0)
        with pytest.raises(ValueError, match="symbolic link"):
            archive_deltas(sym_ed, keep_recent=0)

    alt_repo = tmp_path / "alt_repo"
    init_repository(alt_repo, title="Alt Repo")
    outside_mem_dir = tmp_path / "outside_mem"
    outside_mem_dir.mkdir()
    if (alt_repo / "eidos" / "memory").exists():
        shutil.rmtree(alt_repo / "eidos" / "memory")
    (alt_repo / "eidos" / "memory").symlink_to(outside_mem_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        add_memory(
            alt_repo / "eidos",
            title="Blocked Via Memory Symlink",
            category="project",
            guidance="Never traverse symlinked memory dir.",
            use_semantic=False,
        )
    assert list(outside_mem_dir.iterdir()) == []

    # --- DR-03: is_root_system_spec_file repo names & nested monorepo subprojects ---
    for repo_name in ("systems", "clients", "archive", "memory", "design", "domains"):
        assert is_root_system_spec_file(tmp_path / repo_name / "eidos" / "system.adoc") is True
        assert is_root_system_spec_file(tmp_path / repo_name / ".spec" / "system.adoc") is True

    assert is_root_system_spec_file(tmp_path / "design" / "systems" / "acme" / "system.adoc") is False
    assert is_root_system_spec_file(tmp_path / "design" / "systems" / "eidos" / "system.adoc") is False
    assert is_root_system_spec_file(tmp_path / "design" / "systems" / ".spec" / "system.adoc") is False
    assert is_root_system_spec_file(tmp_path / "eidos" / "domains" / "eidos" / "system.adoc") is False

    mono_named_eidos = tmp_path / "eidos"
    (mono_named_eidos / ".git").mkdir(parents=True)
    (mono_named_eidos / "eidos").mkdir(parents=True)
    nested_sub_sys = mono_named_eidos / "packages" / "clients" / "app" / "eidos" / "system.adoc"
    assert is_root_system_spec_file(nested_sub_sys) is True
    mono_named_spec = tmp_path / ".spec"
    (mono_named_spec / ".git").mkdir(parents=True)
    (mono_named_spec / ".spec").mkdir(parents=True)
    assert is_root_system_spec_file(mono_named_spec / "packages" / "clients" / "app" / ".spec" / "system.adoc") is True

    # --- DR-04: _match_open_md_fence inline ```foo``` and unclosed ``` handling ---
    inline_and_unclosed_adoc = (
        "= Spec: Fence Edge Cases\n\n"
        "== Overview\n"
        "```inline_token``` introduces the primary paragraph.\n\n"
        "// comment after inline backticks is stripped\n"
        "~~~\n\n"
        "== Followup Section\n"
        "```\n\n"
        "Summary after lone unclosed fence.\n"
    )
    cleaned_fences = strip_asciidoc_comments(inline_and_unclosed_adoc)
    assert "comment after inline backticks" not in cleaned_fences
    f_sections, f_has_h2 = scan_asciidoc_h2_sections(cleaned_fences)
    assert f_has_h2 is True
    assert [h for h, _ in f_sections] == ["Overview", "Followup Section"]
    assert (
        extract_asciidoc_section_summary(inline_and_unclosed_adoc, r"overview")
        == "```inline_token``` introduces the primary paragraph."
    )
    assert (
        extract_asciidoc_section_summary(inline_and_unclosed_adoc, r"followup\s+section")
        == "Summary after lone unclosed fence."
    )
    bullet_unclosed = "= Spike\n\n```inline_code``` preamble.\n\n```\n\n* *Outcome:* Validated cleanly.\n"
    assert (
        extract_asciidoc_section_summary(bullet_unclosed, r"missing", bullet_label_pattern=r"outcome")
        == "Validated cleanly."
    )

    # --- DR-05: iter_section_lines_with_auth_column header scan before is_first_row_data_fn ---
    hub_notes_cs = tmp_path / "NotesHub.cs"
    hub_notes_cs.write_text(
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.SignalR;\n"
        "[Authorize]\n"
        "public class NotesHub : Hub {\n"
        "    [AllowAnonymous]\n"
        "    public Task Notes(string id) => Task.CompletedTask;\n"
        "    public Task Status() => Task.CompletedTask;\n"
        "}\n",
        encoding="utf-8",
    )
    ws_notes_doc = SpecDocument(
        file_path=tmp_path / "eidos" / "architecture" / "contracts" / "notes-ws.adoc",
        frontmatter={
            "type": "tech/contract",
            "id": "CTR-NOTES-WS",
            "title": "Notes Hub",
            "provider": "CNT-BILLING",
            "protocol": "websocket",
            "status": "active",
            "specification_file": "NotesHub.cs",
        },
        body=(
            "= Contract: Notes Hub\n\n"
            "== Hub Methods\n"
            "|===\n"
            "| Method | Auth | Notes |\n"
            "| `Notes` | `Required` | Publicly callable note sync |\n"
            "| `Status` | `Required` | Authenticated status check |\n"
            "|===\n"
        ),
        doc_type="tech/contract",
        doc_id="CTR-NOTES-WS",
    )
    ws_notes_rep = ValidationReport(documents=[ws_notes_doc])
    verify_websocket_contract(
        ws_notes_doc,
        hub_notes_cs,
        ws_notes_rep,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert any("Notes" in err and "[AllowAnonymous]" in err for err in ws_notes_rep.broken_references)

    headerless_auth_path_rows = list(
        iter_section_lines_with_auth_column(
            "|===\n| `GET` | `/auth/login` | `[AllowAnonymous]` |\n|===\n",
            lambda _c, _l: True,
        )
    )
    assert len(headerless_auth_path_rows) == 1

    # --- DR-06: check_not_symlink breaks at OS root /tmp, /var, /etc when unbounded ---
    orig_is_symlink = Path.is_symlink

    def _fake_macos_tmp_is_symlink(self: Path) -> bool:
        if self == Path("/tmp"):
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", _fake_macos_tmp_is_symlink)
    check_not_symlink(Path("/tmp/acme_unbounded_dir/file.txt"))
    monkeypatch.setattr(Path, "is_symlink", orig_is_symlink)

    # --- DR-07: _strip_spec_comments, read_git_head_sha, brace pkg paths, broken test symlink,
    #            Jest/Vitest parse_test_binding, zero-norm embeddings, and Windows init_config_file ---
    bom_block_spec = (
        "\ufeff---\n"
        "# strip top-level yaml comment\n"
        "id: CMP-LEDGER\n"
        "summary: |\n"
        "  First scalar line\n"
        "  ---\n"
        "  https://acme.test//keep-in-yaml\n"
        "---\n"
        "// strip body comment\n"
        "Body prose.\n"
    )
    stripped_bom_spec = _strip_spec_comments(bom_block_spec)
    assert "# strip top-level yaml comment" not in stripped_bom_spec
    assert "  ---" in stripped_bom_spec
    assert "https://acme.test//keep-in-yaml" in stripped_bom_spec
    assert "strip body comment" not in stripped_bom_spec
    assert "Body prose." in stripped_bom_spec

    # Corrupt .git file inside an outer Git repo returns None for any ref without escaping to parent repo
    corrupt_nested = real_repo / "corrupt_nested_worktree"
    corrupt_nested.mkdir()
    (corrupt_nested / ".git").write_text("corrupt-gitdir-header\n", encoding="utf-8")
    assert read_git_head_sha(corrupt_nested, ref="HEAD") is None
    assert read_git_head_sha(corrupt_nested, ref="HEAD~0") is None
    shutil_rm = corrupt_nested / ".git"
    shutil_rm.unlink()
    corrupt_nested.rmdir()

    # Annotated tag peels to commit SHA; blob OID returns None; non-refs/ symref is rejected
    subprocess.run(["git", "tag", "-a", "v1.0.0", "-m", "Annotated release"], cwd=real_repo, check=True)
    commit_sha = read_git_head_sha(real_repo)
    assert commit_sha is not None
    assert read_git_head_sha(real_repo, ref="v1.0.0") == commit_sha
    blob_sha = subprocess.run(
        ["git", "rev-parse", "HEAD:README.md"],
        cwd=real_repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert read_git_head_sha(real_repo, ref=blob_sha) is None

    head_p = real_repo / ".git" / "HEAD"
    saved_head = head_p.read_text(encoding="utf-8")
    head_p.write_text("ref: config\n", encoding="utf-8")
    assert read_git_head_sha(real_repo) is None
    head_p.write_text("ref: refs\\heads\\main\n", encoding="utf-8")
    assert read_git_head_sha(real_repo) is None
    head_p.write_text(saved_head, encoding="utf-8")

    # Brace-expanded container source_path discovery & broken-symlink skip in os.walk test discovery
    brace_ws = tmp_path / "brace_ws"
    init_repository(brace_ws, title="Brace Workspace")
    brace_cnt = brace_ws / "eidos" / "architecture" / "containers" / "multi.adoc"
    brace_cnt.parent.mkdir(parents=True, exist_ok=True)
    brace_cnt.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-MULTI\n"
        "title: Multi Service\n"
        "container_type: service\n"
        "status: active\n"
        "source_path:\n"
        '  - "services/{billing,ledger}/**"\n'
        "---\n"
        "= Container: Multi Service\n",
        encoding="utf-8",
    )
    assert discover_container_package_paths(brace_ws / "eidos") == ["services/billing", "services/ledger"]

    (brace_ws / "tests").mkdir(parents=True, exist_ok=True)
    (brace_ws / "tests" / "test_valid.py").write_text("def test_v():\n    assert True\n", encoding="utf-8")
    (brace_ws / "tests" / "test_broken.py").symlink_to(brace_ws / "tests" / "does_not_exist.py")
    assert list(discover_polyglot_test_files(brace_ws, eidos_dir=brace_ws / "eidos").keys()) == ["tests/test_valid.py"]

    # Jest/Vitest prose test_binding with spaces around '::' and '::::'
    assert parse_test_binding("src/ledger.test.ts::Suite::handles a :: b") == (
        "src/ledger.test.ts",
        "Suite::handles a :: b",
    )
    assert parse_test_binding("src/ledger.test.ts::Suite::handles :::: case") == (
        "src/ledger.test.ts",
        "Suite::handles :::: case",
    )
    assert parse_test_binding("tests/test_ledger.py::::test_bad") is None
    assert parse_test_binding("src/ledger.test.ts::::handles case") is None

    # Zero-norm spec embedding returns None so overlap detection falls back to BM25
    import sqlite3
    import struct

    from eidos.core.index.graph_index import get_architectural_index

    idx_mem = get_architectural_index(repo_root=real_repo, eidos_dir=eidos_dir)
    idx_mem.sync(force=True)
    conn_mem: sqlite3.Connection = idx_mem._get_connection()
    conn_mem.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_status', 'complete');")
    zero_blob = struct.pack("<4f", 0.0, 0.0, 0.0, 0.0)
    for row_id, _etype in conn_mem.execute(
        "SELECT id, type FROM entities WHERE type IN ('agent/memory', 'product/policy', 'invariant');"
    ).fetchall():
        conn_mem.execute(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, 'h', 'm', ?);",
            (row_id, zero_blob),
        )
    conn_mem.commit()
    monkeypatch.setattr("eidos.core.index.semantic.is_semantic_index_complete", lambda _conn: True)
    assert _load_normalized_spec_embeddings(conn_mem) is None
    bm25_fallback = detect_memory_overlaps(
        eidos_dir,
        "Ledger Rounding Policy",
        "Quantize settlement totals with ROUND_HALF_EVEN.",
        exclude_id=mem_res["id"],
        use_semantic=True,
    )
    assert isinstance(bm25_fallback["spec_overlaps"], list)

    # Windows-parity symlink guard before os.open in init_config_file(force=False)
    broken_cfg_ws = tmp_path / "broken_cfg_ws"
    init_repository(broken_cfg_ws, title="Broken Cfg")
    (broken_cfg_ws / "eidos" / "eidos.yaml").symlink_to(tmp_path / "missing_target_cfg.yaml")
    called_os_open = False
    orig_os_open = os.open

    def _spy_os_open(*args: object, **kwargs: object) -> int:
        nonlocal called_os_open
        called_os_open = True
        return orig_os_open(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", _spy_os_open)
    with pytest.raises(FileExistsError, match="already exists"):
        init_config_file(broken_cfg_ws / "eidos", force=False)
    assert called_os_open is False
    monkeypatch.setattr(os, "open", orig_os_open)
