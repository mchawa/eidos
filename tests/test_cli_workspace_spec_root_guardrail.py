"""Guardrail & regression tests for INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT (DLT-2026-227).

Covers all 15 bugs fixed in DLT-2026-227 across CLI workspace spec_root/target_dir split,
marker-gated child eidos/ discovery, brace-glob hint routing/prefix stripping,
glob-aware '..' refusal and contained-symlink preservation, four-stage context seed
normalization, canonical AsciiDoc fence stripping, lifecycle root/symlink helpers,
and polyglot contract parity extractors.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eidos.cli._shared import normalize_cli_repo_paths
from eidos.cli._workspace import (
    resolve_cli_eidos_dir,
    resolve_cli_workspace,
    resolve_hint_eidos_dirs,
)
from eidos.cli.main import app
from eidos.core.index.context.globs import _expand_context_file_pattern
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.scaffolder import create_spec
from eidos.core.spec.contracts.cli import verify_cli_contract_commands
from eidos.core.spec.contracts.cli_python import _extract_python_cli_model
from eidos.core.spec.contracts.dsl_parsers import parse_sql_ddl_declarations
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    check_forward_and_reverse_symbols,
    strip_fenced_code_blocks,
)
from eidos.core.spec.contracts.source_cli import _extract_rust_clap_cli_ast
from eidos.core.spec.contracts.source_parity import _extract_code_interface_symbols_ast
from eidos.core.spec.contracts.source_rpc import extract_json_rpc_methods_from_text
from eidos.core.spec.models import ValidationReport
from eidos.core.spec.parser import parse_spec_file, strip_asciidoc_fenced_blocks
from eidos.core.workspace import project as project_facade
from eidos.core.workspace.project_paths import normalize_repo_rel_path

runner = CliRunner()


def _init_minimal_spec_tree(eidos_dir: Path, *, sys_id: str = "SYS-DEMO") -> None:
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        f"---\ntype: tech/system\nid: {sys_id}\ntitle: Demo System\nstatus: active\n---\n= System: Demo\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\ncontainer_type: service\nstatus: active\n"
        "source_path:\n  - src/\n---\n= Container: App\n\n== Public Surface\n",
        encoding="utf-8",
    )


def test_inv_cli_workspace_spec_root_and_containment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT: verifies all 15 DLT-2026-227 fixes."""
    # Exact facade re-export identity for normalize_repo_rel_path
    assert project_facade.normalize_repo_rel_path is normalize_repo_rel_path

    # 1. Marker-gated child eidos/ discovery: non-spec src/eidos/ must NOT hijack discovery
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    spec_root = repo / "eidos"
    _init_minimal_spec_tree(spec_root)
    (repo / "src" / "eidos").mkdir(parents=True)
    (repo / "src" / "eidos" / "__init__.py").write_text("# python package\n", encoding="utf-8")

    monkeypatch.chdir(repo)
    resolved_from_src = resolve_cli_eidos_dir(repo / "src", explicit_target=True)
    assert resolved_from_src.resolve() == spec_root.resolve()

    # 2. CliWorkspace spec_root vs target_dir split on spec subdirectory (-p eidos/architecture)
    arch_sub = spec_root / "architecture"
    ws = resolve_cli_workspace(arch_sub, explicit_target=True)
    assert ws.spec_root == spec_root.resolve()
    assert ws.eidos_dir == spec_root.resolve()
    assert ws.target_dir == arch_sub.resolve()
    assert ws.raw_eidos_dir == arch_sub

    # Workspace-level commands (e.g., doctor) use spec_root and never spawn stray subdir .cache/
    doc_res = runner.invoke(app, ["doctor", "--path", str(arch_sub), "--json"])
    assert doc_res.exit_code in (0, 1)
    assert not (arch_sub / ".cache").exists()
    assert not (arch_sub / "eidos.yaml").exists()

    # eidos validate <subdir> scopes validation strictly to target_dir (1 container doc, not root system.adoc)
    val_res = runner.invoke(app, ["validate", str(arch_sub), "--json"])
    val_payload = json.loads(val_res.output)
    assert val_payload["total_docs"] == 1

    # 3. Brace-glob monorepo hint routing & sub-project prefix stripping
    mono = tmp_path / "monorepo"
    (mono / ".git").mkdir(parents=True)
    for svc in ("billing", "payments"):
        svc_eidos = mono / "services" / svc / "eidos"
        _init_minimal_spec_tree(svc_eidos, sys_id=f"SYS-{svc.upper()}")
        (mono / "services" / svc / "src").mkdir(parents=True, exist_ok=True)
        (mono / "services" / svc / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")

    monkeypatch.chdir(mono)
    hint_dirs = resolve_hint_eidos_dirs(["services/{billing,payments}/src/app.py"])
    assert {p.resolve() for p in hint_dirs} == {
        (mono / "services" / "billing" / "eidos").resolve(),
        (mono / "services" / "payments" / "eidos").resolve(),
    }
    stripped = normalize_cli_repo_paths(
        ["{services/billing/src/a.py,services/billing/src/b.py}"],
        repo_root=(mono / "services" / "billing").resolve(),
    )
    assert stripped == ["src/a.py", "src/b.py"]

    # 4. Glob-aware '..' refusal vs literal [id] / [...slug] preservation
    for bad in ("src/*/../secret.py", "src/{a/b,c/d}/..", "src/[a-z]/../secret.py"):
        norm, escaped = normalize_repo_rel_path(bad, repo_root=repo)
        assert escaped is True, f"expected escaped=True for {bad}, got ({norm!r}, {escaped})"

    norm_id, esc_id = normalize_repo_rel_path("app/users/[id]/../profile.ts", repo_root=repo)
    assert (norm_id, esc_id) == ("app/users/profile.ts", False)
    norm_slug, esc_slug = normalize_repo_rel_path("app/docs/[...slug]/../page.tsx", repo_root=repo)
    assert (norm_slug, esc_slug) == ("app/docs/page.tsx", False)

    # 5. Contained intra-repo symlink preservation (relative & absolute) vs escaping symlink rejection
    real_pkg = repo / "real_pkg"
    real_pkg.mkdir(parents=True)
    real_mod = real_pkg / "mod.py"
    real_mod.write_text("def handle():\n    return 1\n", encoding="utf-8")
    alias_pkg = repo / "alias_pkg"
    alias_pkg.mkdir(parents=True)
    contained_link = alias_pkg / "link.py"
    contained_link.symlink_to(real_mod)

    outside_file = tmp_path / "outside.py"
    outside_file.write_text("SECRET = 1\n", encoding="utf-8")
    escape_link = alias_pkg / "escape.py"
    escape_link.symlink_to(outside_file)

    assert normalize_repo_rel_path(
        "alias_pkg/link.py",
        repo_root=repo,
        reject_escaping_symlinks=True,
        preserve_contained_symlinks=True,
    ) == ("alias_pkg/link.py", False)
    assert normalize_repo_rel_path(
        str(contained_link),
        repo_root=repo,
        reject_escaping_symlinks=True,
        preserve_contained_symlinks=True,
    ) == ("alias_pkg/link.py", False)
    _, esc_rel = normalize_repo_rel_path(
        "alias_pkg/escape.py",
        repo_root=repo,
        reject_escaping_symlinks=True,
        preserve_contained_symlinks=True,
    )
    assert esc_rel is True
    _, esc_abs = normalize_repo_rel_path(
        str(escape_link),
        repo_root=repo,
        reject_escaping_symlinks=True,
        preserve_contained_symlinks=True,
    )
    assert esc_abs is True

    # 6. Four-stage context seed normalization: reject pre-brace <glob>/.. & resolve contained symlink ownership
    assert _expand_context_file_pattern(repo, None, "{a,b}/*/../secret.py") == []
    assert _expand_context_file_pattern(repo, None, "src/{a/b,c/d}/..") == []

    (spec_root / "architecture" / "components" / "alias-mod.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-ALIAS-MOD\ntitle: AliasMod\ncontainer: CNT-APP\n"
        "status: active\nsource_path: alias_pkg/link.py\n---\n= Component: AliasMod\n\n== Public Surface\n* `handle()`\n",
        encoding="utf-8",
    )
    idx = ArchitecturalIndex(eidos_dir=spec_root, repo_root=repo)
    idx.sync()
    slc = idx.get_tiered_context_slice(files=["alias_pkg/link.py"])
    comp_ids = [c["id"] for c in slc.to_dict().get("components", [])]
    assert "CMP-ALIAS-MOD" in comp_ids

    # 7. Canonical strip_asciidoc_fenced_blocks chokepoint (----, ...., ++++, ```, ~~~ + CommonMark >=)
    adoc_sample = (
        "Visible top\n"
        "----\nhidden listing\n----\n"
        "....\nhidden literal\n....\n"
        "++++\nhidden passthrough\n++++\n"
        "```\nhidden backtick\n````\n"
        "~~~\nhidden tilde\n~~~~\n"
        "Visible bottom\n"
    )
    stripped_doc = strip_asciidoc_fenced_blocks(adoc_sample)
    assert "Visible top" in stripped_doc and "Visible bottom" in stripped_doc
    for hidden in ("hidden listing", "hidden literal", "hidden passthrough", "hidden backtick", "hidden tilde"):
        assert hidden not in stripped_doc
    assert strip_fenced_code_blocks(adoc_sample) == stripped_doc

    # 8. AuditEngine & ChangelogGenerator derive repo_root via resolve_spec_and_repo_roots (root-level specs)
    root_specs_repo = tmp_path / "root_specs_repo"
    (root_specs_repo / ".git").mkdir(parents=True)
    _init_minimal_spec_tree(root_specs_repo)
    audit_engine = AuditEngine(eidos_dir=root_specs_repo)
    assert audit_engine.repo_root == root_specs_repo.resolve()
    changelog_gen = ChangelogGenerator(eidos_dir=root_specs_repo)
    assert changelog_gen.root == root_specs_repo.resolve()

    # 9. create_spec delegates ancestor symlink checks to validate_contained_path
    sym_eidos = tmp_path / "sym_eidos"
    sym_eidos.symlink_to(spec_root)
    with pytest.raises(ValueError, match="symlink"):
        create_spec(sym_eidos, "component", "CMP-BAD", title="Bad")
    created = create_spec(spec_root, "component", "CMP-GOOD", title="Good")
    assert created.exists()

    # 10. Nested Click add_command chains & sibling group targets
    click_src = tmp_path / "cli_nested.py"
    click_src.write_text(
        "import click\n\n"
        "@click.group()\ndef root(): pass\n\n"
        "@click.group()\ndef grp(): pass\n\n"
        "@click.group()\ndef sub(): pass\n\n"
        "@click.command()\ndef leaf(): pass\n\n"
        "@click.command()\ndef sibling(): pass\n\n"
        "sub.add_command(leaf)\n"
        "grp.add_command(sub)\n"
        "root.add_command(grp)\n"
        "sub.add_command(sibling, name='sib')\n",
        encoding="utf-8",
    )
    click_cmds, click_subs, click_nested, *_ = _extract_python_cli_model(
        click_src, "== Interface\n* `tool grp sub leaf`\n"
    )
    assert "grp" in click_cmds
    assert "sub" in click_subs.get("grp", set())
    assert "leaf" in click_nested.get(("grp", "sub"), set())
    assert "sib" in click_nested.get(("grp", "sub"), set())
    assert "leaf" not in click_cmds

    # 11. --flag=value <positional> lookahead guard in contracts/cli.py
    typer_cli = tmp_path / "deploy_cli.py"
    typer_cli.write_text(
        "import typer\n"
        "app = typer.Typer()\n"
        "@app.command()\n"
        "def deploy(target: str, env: str = typer.Option('prod', '--env')):\n"
        "    pass\n",
        encoding="utf-8",
    )
    cli_contract_path = spec_root / "architecture" / "contracts" / "deploy-cli.adoc"
    cli_contract_path.parent.mkdir(parents=True, exist_ok=True)
    cli_contract_path.write_text(
        "---\ntype: tech/contract\nid: CTR-DEPLOY-CLI\ntitle: Deploy CLI\nowner: CNT-APP\n"
        "protocol: cli_args\nstatus: active\nspecification_file: deploy_cli.py\n---\n"
        "= Contract: Deploy CLI\n\n== Interface\n* `tool deploy --env=prod <target>`\n",
        encoding="utf-8",
    )
    cli_report = ValidationReport()
    verify_cli_contract_commands(parse_spec_file(cli_contract_path), typer_cli, cli_report)
    assert not cli_report.schema_errors, f"Unexpected CLI parity errors: {cli_report.schema_errors}"

    # 12. JSON-RPC match/switch restricted to method subjects
    py_rpc_src = (
        "def dispatch(req):\n"
        "    status = req.get('status')\n"
        "    match status:\n"
        "        case 'not_a_method':\n"
        "            return None\n"
        "    match req.method:\n"
        "        case 'tools/list':\n"
        "            return []\n"
    )
    assert set(extract_json_rpc_methods_from_text(".py", py_rpc_src)) == {"tools/list"}

    ts_rpc_src = (
        "export function dispatch(req: any) {\n"
        "  switch (req.kind) {\n"
        "    case 'ignore/kind': return null;\n"
        "  }\n"
        "  switch (req.method) {\n"
        "    case 'resources/read': return {};\n"
        "  }\n"
        "}\n"
    )
    assert set(extract_json_rpc_methods_from_text(".ts", ts_rpc_src)) == {"resources/read"}

    # 13. Rust #[cfg(test)] / private mod filtering for code_interface & clap CLI
    rs_mod = tmp_path / "lib.rs"
    rs_text = (
        "pub trait PublicService { fn ping(&self); }\n"
        "mod private_mod {\n"
        "    pub trait HiddenTrait { fn secret(&self); }\n"
        "}\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    pub trait TestTrait { fn fake(&self); }\n"
        "    #[derive(Subcommand)]\n"
        "    enum TestSub { FakeCmd }\n"
        '    fn helper() { let _ = Command::new("fake-sub"); }\n'
        "}\n"
        "#[derive(Subcommand)]\n"
        "pub enum RealSub { Sync }\n"
    )
    rs_mod.write_text(rs_text, encoding="utf-8")
    rs_ifaces = {name for name, _ in _extract_code_interface_symbols_ast(rs_mod, rs_text)}
    assert "PublicService" in rs_ifaces
    assert "HiddenTrait" not in rs_ifaces
    assert "TestTrait" not in rs_ifaces

    rs_cmds, _ = _extract_rust_clap_cli_ast(rs_text)
    assert "sync" in rs_cmds
    assert "fake-cmd" not in rs_cmds
    assert "fake-sub" not in rs_cmds

    # 14. Reverse table-row backtick fallthrough (schema.py & parity.py)
    phantom_contract_body = (
        "== Interface\n|===\n| Method | Notes\n| `RPC tools/list` | ok\n| `RPC phantom/op` | stale\n|===\n"
    )
    spec_doc_path = spec_root / "architecture" / "contracts" / "rpc.adoc"
    spec_doc_path.write_text(
        "---\ntype: tech/contract\nid: CTR-RPC\ntitle: RPC\nowner: CNT-APP\n"
        "protocol: json_rpc_stdio\nstatus: active\n"
        "specification_file: rpc_handler.py\n---\n= Contract: RPC\n\n" + phantom_contract_body,
        encoding="utf-8",
    )
    (repo / "rpc_handler.py").write_text(py_rpc_src, encoding="utf-8")
    rpc_doc = parse_spec_file(spec_doc_path)

    # Check schema.py check_forward_and_reverse_symbols reverse table-row fallthrough
    schema_report = ValidationReport()
    check_forward_and_reverse_symbols(
        rpc_doc,
        "rpc_handler.py",
        rpc_doc.body,
        ["tools/list"],
        entity_label="RPC method",
        table_header_re=r"method",
        backtick_prefixes=("RPC",),
        report=schema_report,
    )
    assert any("phantom/op" in err for err in schema_report.broken_references), schema_report.broken_references

    # Check parity.py JSON-RPC reverse table-row fallthrough
    parity_report = ValidationReport()
    parity_val = ContractParityValidator()
    parity_val._verify_json_rpc_stdio_contract(rpc_doc, repo / "rpc_handler.py", parity_report)
    assert any("phantom/op" in err for err in parity_report.broken_references), parity_report.broken_references

    # 15. T-SQL CREATE OR ALTER support in dsl_parsers.py
    tsql = (
        "CREATE OR ALTER PROCEDURE dbo.usp_SyncOrders AS BEGIN SELECT 1; END;\n"
        "CREATE OR ALTER VIEW dbo.v_ActiveOrders AS SELECT 1 AS id;\n"
    )
    sql_syms = {name for name, _ in parse_sql_ddl_declarations(tsql)}
    assert "dbo.usp_SyncOrders" in sql_syms or "usp_SyncOrders" in sql_syms
    assert "dbo.v_ActiveOrders" in sql_syms or "v_ActiveOrders" in sql_syms


def test_track2_symlink_containment_and_glob_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Track 2 fixes: scaffolder nested-.git escape & relative mount anchor, bounce-symlink preservation, glob contained-symlinks, absolute glob '..', and monorepo dot-prefix/abs brace globs."""
    from eidos.cli._shared import normalize_cli_repo_paths
    from eidos.core.index.context.globs import _expand_single_context_file_pattern
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.workspace.project_paths import normalize_repo_rel_path

    # 1. Scaffolder blocks symlink escape into nested external .git repo, while allowing relative mount-symlink paths
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    (repo / ".git").mkdir(parents=True)
    (outside / "victim_repo" / ".git").mkdir(parents=True)
    (outside / "victim_repo" / "eidos" / "architecture" / "components").mkdir(parents=True)
    (repo / "sym_out").symlink_to(outside)
    with pytest.raises(ValueError, match=r"symlink|escapes"):
        create_spec(repo / "sym_out" / "victim_repo" / "eidos", "component", "CMP-X", "X")

    real_mount = tmp_path / "real_mount"
    mount_repo = real_mount / "mrepo"
    (mount_repo / ".git").mkdir(parents=True)
    (mount_repo / "a" / "b").mkdir(parents=True)
    (mount_repo / "a" / "other" / "eidos" / "architecture" / "components").mkdir(parents=True)
    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(real_mount)
    monkeypatch.chdir(mnt_link / "mrepo" / "a" / "b")
    created_rel = create_spec(Path("../other/eidos"), "component", "CMP-REL", "Rel")
    assert created_rel.is_file()

    # 2. normalize_cli_repo_paths never dereferences escaping bounce-symlinks (both CWD==root and subproject)
    (repo / "real").mkdir()
    (repo / "real" / "secret.py").write_text("x = 1\n", encoding="utf-8")
    (outside / "bounce.py").symlink_to(repo / "real" / "secret.py")
    (repo / "escape_dir").symlink_to(outside)
    monkeypatch.chdir(repo)
    assert normalize_cli_repo_paths(["escape_dir/bounce.py"], repo) == ["escape_dir/bounce.py"]
    nested_dir = repo / "nested"
    nested_dir.mkdir()
    monkeypatch.chdir(nested_dir)
    assert normalize_cli_repo_paths(["../escape_dir/bounce.py"], repo) == ["../escape_dir/bounce.py"]
    monkeypatch.chdir(repo)

    # 3. context/globs preserves contained intra-repo symlinks and rejects escaping bounce-symlinks
    (repo / "real_pkg").mkdir()
    (repo / "real_pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "alias_pkg").mkdir()
    (repo / "alias_pkg" / "link.py").symlink_to(repo / "real_pkg" / "mod.py")
    r_res = repo.resolve()
    assert _expand_single_context_file_pattern(r_res, None, "alias_pkg/*.py", existing_only=True) == [
        "alias_pkg/link.py"
    ]
    assert _expand_single_context_file_pattern(r_res, None, "alias_pkg/link.py", existing_only=True) == [
        "alias_pkg/link.py"
    ]
    assert _expand_single_context_file_pattern(r_res, None, "escape_dir/*.py", existing_only=True) == []
    assert _expand_single_context_file_pattern(r_res, None, "escape_dir/bounce.py", existing_only=True) == []

    # 4. Absolute glob '..' refusal (and valid non-glob '..' normalization) in normalize_repo_rel_path
    assert normalize_repo_rel_path(f"{r_res}/src/*/../README.md", repo_root=r_res)[1] is True
    assert normalize_repo_rel_path(f"{r_res}/{{src/eidos,tests}}/..", repo_root=r_res)[1] is True
    assert normalize_repo_rel_path(f"{r_res}/src/[0-9]/../README.md", repo_root=r_res)[1] is True
    assert normalize_repo_rel_path(f"{r_res}/src/sub/../README.md", repo_root=r_res) == ("src/README.md", False)

    # 5. Monorepo brace-glob prefix stripping for dot-prefixed subprojects, ./ prefixes, and absolute brace globs
    dot_sub = repo / ".services" / "billing"
    (dot_sub / "src").mkdir(parents=True)
    (dot_sub / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
    (dot_sub / "src" / "b.py").write_text("b = 2\n", encoding="utf-8")
    assert normalize_cli_repo_paths(["{.services/billing/src/a.py,./.services/billing/src/b.py}"], dot_sub) == [
        "src/a.py",
        "src/b.py",
    ]
    abs_sub = repo / "services" / "billing"
    (abs_sub / "src").mkdir(parents=True)
    (abs_sub / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
    (abs_sub / "src" / "b.py").write_text("b = 2\n", encoding="utf-8")
    assert normalize_cli_repo_paths(
        [f"{r_res.as_posix()}/{{services/billing/src/a.py,services/billing/src/b.py}}"],
        abs_sub,
    ) == ["src/a.py", "src/b.py"]
