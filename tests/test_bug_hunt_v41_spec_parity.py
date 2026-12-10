"""Regression tests for verified Section 5 spec validation, boundary, surface, Mermaid, and contract parity bugs (5.1-5.16)."""

from __future__ import annotations

import time
from pathlib import Path

from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.contracts.cli import (
    _extract_python_cli_model,
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.source_parity import (
    _extract_brace_body,
    extract_mcp_symbols_from_text,
    verify_code_interface_contract,
    verify_mcp_contract,
    verify_polyglot_cli_contract,
    verify_trpc_contract,
    verify_websocket_contract,
)
from eidos.core.spec.mermaid_validator import extract_mermaid_blocks
from eidos.core.spec.models import (
    SpecDocument,
    ValidationReport,
    infer_entity_type_from_path,
)
from eidos.core.spec.surface_validator import (
    PUBLIC_SURFACE_EXTRACTOR_VERSION,
    PublicSurfaceValidator,
)
from eidos.core.spec.validator import SpecValidator, is_entity_id


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_contract_doc(
    tmp_path: Path,
    doc_id: str,
    protocol: str,
    spec_file: str,
    body: str,
) -> SpecDocument:
    return SpecDocument(
        file_path=tmp_path / f"{doc_id.lower()}.adoc",
        doc_id=doc_id,
        doc_type="tech/contract",
        frontmatter={
            "type": "tech/contract",
            "id": doc_id,
            "title": doc_id,
            "status": "active",
            "protocol": protocol,
            "specification_file": spec_file,
        },
        body=body,
    )


def test_bug_5_1_component_deny_ratchet_granularity(tmp_path: Path) -> None:
    """5.1: CMP-*.import_boundary.deny honors complementary component/container ratchet_baseline entries without contradiction."""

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
        _write(
            ed / "system.adoc",
            "---\ntype: product/system\nid: SYS-BOUND\ntitle: Boundary Sys\nstatus: active\narchetypes: [library]\n---\n= Sys\n",
        )
        _write(
            ed / "architecture" / "arch-core.adoc",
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
            f"---\n= Arch\n",
        )
        _write(
            ed / "architecture" / "containers" / "cnt-a.adoc",
            "---\ntype: tech/container\nid: CNT-A\ntitle: Cnt A\nstatus: active\ncontainer_type: library\nruntime: python\nsource_path: src/a\n---\n= A\n",
        )
        _write(
            ed / "architecture" / "containers" / "cnt-b.adoc",
            "---\ntype: tech/container\nid: CNT-B\ntitle: Cnt B\nstatus: active\ncontainer_type: library\nruntime: python\nsource_path: src/b\n---\n= B\n",
        )
        _write(
            ed / "architecture" / "components" / "cmp-a.adoc",
            f"---\n"
            f"type: tech/component\n"
            f"id: CMP-A\n"
            f"title: Cmp A\n"
            f"status: active\n"
            f"container: CNT-A\n"
            f"source_path: src/a\n"
            f"import_boundary:\n"
            f"  deny: [{cmp_a_deny}]\n"
            f"---\n= Cmp A\n",
        )
        _write(
            ed / "architecture" / "components" / "cmp-b.adoc",
            "---\ntype: tech/component\nid: CMP-B\ntitle: Cmp B\nstatus: active\ncontainer: CNT-B\nsource_path: src/b/mod_b.py\n---\n= Cmp B\n",
        )
        _write(repo / "src" / "b" / "mod_b.py", "def helper_b() -> int:\n    return 1\n")
        if extra_b2 is True:
            _write(
                ed / "architecture" / "components" / "cmp-b2.adoc",
                "---\ntype: tech/component\nid: CMP-B2\ntitle: Cmp B2\nstatus: active\ncontainer: CNT-B\nsource_path: src/b/mod_b2.py\n---\n= Cmp B2\n",
            )
            _write(repo / "src" / "b" / "mod_b2.py", "def helper_b2() -> int:\n    return 2\n")
        _write(repo / "src" / "a" / "mod_a.py", cmp_a_src)
        if isinstance(extra_b2, str):
            _write(repo / "src" / "a" / "mod_a2.py", extra_b2)

        idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
        idx.sync(force=True)
        return evaluate_import_boundaries(ed, repo_root=repo)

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


def test_bug_5_2_public_surface_ts_js_and_rust_reexports(tmp_path: Path) -> None:
    """5.2: PublicSurfaceValidator resolves TS/JS barrel/aliased/namespace/type/CJS re-exports and Rust pub use re-exports."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 4
    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()

    repo = tmp_path / "reexport_repo"
    eidos_dir = repo / "eidos"
    _write(
        eidos_dir / "system.adoc",
        "---\ntype: product/system\nid: SYS-REEXP\ntitle: Reexport Sys\nstatus: active\narchetypes: [library]\n---\n= Sys\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-sdk.adoc",
        "---\ntype: tech/container\nid: CNT-SDK\ntitle: SDK\nstatus: active\ncontainer_type: library\nruntime: polyglot\nsource_path: src\n---\n= SDK\n",
    )

    # TS barrel file with aliased re-exports, local re-exports, type re-exports, and namespace re-export
    _write(
        repo / "src" / "index.ts",
        'export { createClient, publicRun as runApp, default as DefaultClient } from "./impl";\n'
        'export type { UserRecord, RawOrder as Order } from "./types";\n'
        'export { type SessionToken, type InternalId as PublicId } from "./auth";\n'
        'export * as implNs from "./ns";\n'
        "function localHelper(): void {}\n"
        "const secretVal = 42;\n"
        "export { localHelper, secretVal as exposedVal };\n",
    )
    _write(
        repo / "src" / "cjs_barrel.js",
        "const rawFn = () => 1;\n"
        "const makeStore = () => ({});\n"
        "module.exports = { makeStore, aliasFn: rawFn };\n"
        "exports.extraExport = true;\n",
    )
    _write(
        repo / "src" / "lib.rs",
        "pub use crate::engine::Engine;\n"
        "pub use crate::engine::OldName as NewName;\n"
        "pub use crate::core::{Alpha, Beta as Gamma, nested::{Delta, Eps as Zeta}, self};\n"
        "pub(crate) use crate::internal::CrateHelper;\n"
        "pub use crate::traits::MyTrait as _;\n"
        "use crate::private::SecretItem;\n",
    )

    _write(
        eidos_dir / "architecture" / "components" / "cmp-web.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-WEB\n"
        "title: Web Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/index.ts\n"
        "---\n"
        "= Web Barrel\n\n"
        "== Public Surface\n\n"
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
    _write(
        eidos_dir / "architecture" / "components" / "cmp-cjs.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-CJS\n"
        "title: CJS Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/cjs_barrel.js\n"
        "---\n"
        "= CJS Barrel\n\n"
        "== Public Surface\n\n"
        "* `makeStore()`\n"
        "* `aliasFn()`\n"
        "* `extraExport`\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "cmp-rs.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-RS\n"
        "title: Rust Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/lib.rs\n"
        "---\n"
        "= Rust Barrel\n\n"
        "== Public Surface\n\n"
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
    _write(
        eidos_dir / "architecture" / "components" / "cmp-web.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-WEB\n"
        "title: Web Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/index.ts\n"
        "---\n"
        "= Web Barrel\n\n"
        "== Public Surface\n\n"
        "* `publicRun()`\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "cmp-rs.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-RS\n"
        "title: Rust Barrel\n"
        "status: active\n"
        "container: CNT-SDK\n"
        "source_path: src/lib.rs\n"
        "---\n"
        "= Rust Barrel\n\n"
        "== Public Surface\n\n"
        "* `SecretItem`\n"
        "* `OldName`\n",
    )
    bad_rep = validator.validate_directory(eidos_dir, check_import_boundaries=False)
    joined = "\n".join(bad_rep.broken_references)
    assert "publicRun" in joined
    assert "SecretItem" in joined
    assert "OldName" in joined


def test_bug_5_3_signalr_unannotated_hub_methods_auth_drift(tmp_path: Path) -> None:
    """5.3: Unannotated SignalR hub methods are recorded as 'unannotated' and fail auth drift when contract documents [Authorize]."""
    hub_cs = _write(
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
    doc_drift = _make_contract_doc(
        tmp_path,
        "CTR-WS-DRIFT",
        "websocket",
        "ChatHub.cs",
        "= Chat Hub\n\n"
        "|===\n"
        "| Method | Auth | Description\n"
        "| `SendMessage` | Authenticated ([Authorize]) | Send chat\n"
        "| `AdminAlert` | Authenticated ([Authorize]) | Admin alert\n"
        "|===\n",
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
    doc_anon = _make_contract_doc(
        tmp_path,
        "CTR-WS-ANON",
        "websocket",
        "ChatHub.cs",
        "= Chat Hub\n\n"
        "|===\n"
        "| Method | Auth | Description\n"
        "| `SendMessage` | Anonymous | Send chat\n"
        "| `AdminAlert` | Authenticated | Admin alert\n"
        "|===\n",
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
    doc_no_auth = _make_contract_doc(
        tmp_path,
        "CTR-WS-NOAUTH",
        "websocket",
        "ChatHub.cs",
        "= Chat Hub\n\n|===\n| Method | Description\n| `SendMessage` | Send chat\n| `AdminAlert` | Admin alert\n|===\n",
    )
    rep_no_auth = ValidationReport()
    verify_websocket_contract(
        doc_no_auth,
        hub_cs,
        rep_no_auth,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert rep_no_auth.broken_references == []


def test_bug_5_4_cli_sibling_tree_dotted_resolution_and_cache(tmp_path: Path) -> None:
    """5.4: _get_sibling_tree checks full dotted module paths before flat leaf fallback and does not collide cache on leaf."""
    repo = tmp_path / "cli_collision_repo"
    _write(repo / "pyproject.toml", '[project]\nname = "myapp"\n')
    _write(repo / "src" / "myapp" / "__init__.py", "")
    _write(repo / "src" / "myapp" / "admin" / "__init__.py", "")
    _write(
        repo / "src" / "myapp" / "users.py",
        "import typer\n\napp = typer.Typer()\n\n@app.command()\ndef list_users() -> None:\n    pass\n",
    )
    _write(
        repo / "src" / "myapp" / "admin" / "users.py",
        "import typer\n\napp = typer.Typer()\n\n@app.command()\ndef ban_user() -> None:\n    pass\n",
    )
    cli_py = _write(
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
    cli_rev = _write(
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
    doc_ok = _make_contract_doc(
        tmp_path,
        "CTR-CLI-OK",
        "cli_args",
        "src/myapp/cli.py",
        "= CLI\n\n"
        "=== `users`\n"
        "* **Sub-commands**:\n"
        "  - `list-users`: List users\n\n"
        "=== `admin-users`\n"
        "* **Sub-commands**:\n"
        "  - `ban-user`: Ban user\n",
    )
    rep_ok = ValidationReport()
    verify_cli_contract_commands(doc_ok, cli_py, rep_ok)
    assert rep_ok.broken_references == []

    doc_miss = _make_contract_doc(
        tmp_path,
        "CTR-CLI-MISS",
        "cli_args",
        "src/myapp/cli.py",
        "= CLI\n\n"
        "=== `users`\n"
        "* **Sub-commands**:\n"
        "  - `list-users`: List users\n\n"
        "=== `admin-users`\n"
        "* **Sub-commands**:\n"
        "  - `list-users`: Wrong subcommand\n",
    )
    rep_miss = ValidationReport()
    verify_cli_contract_commands(doc_miss, cli_py, rep_miss)
    assert any("ban-user" in msg for msg in rep_miss.broken_references)


def test_bug_5_5_is_entity_id_and_check_eidos_ref_non_id_strings(tmp_path: Path) -> None:
    """5.5: is_entity_id() and _check_eidos_ref() require valid whitespace-free uppercase entity ID token syntax."""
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
    _write(
        eidos_dir / "system.adoc",
        "---\ntype: product/system\nid: SYS-FLOW\ntitle: Flow Sys\nstatus: active\narchetypes: [web_app]\n---\n= Sys\n",
    )
    flow_path = _write(
        eidos_dir / "design" / "flows" / "onboarding.adoc",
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
        "---\n= Onboarding\n",
    )
    validator = SpecValidator()
    rep = validator.validate_directory(eidos_dir, check_import_boundaries=False)
    assert rep.is_clean, f"Expected non-ID strings to pass allow_non_id_string: {rep.broken_references}"

    # Real uppercase entity IDs that are missing or have wrong prefix MUST still fail
    _write(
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
        "---\n= Onboarding\n",
    )
    bad_rep = validator.validate_directory(eidos_dir, check_import_boundaries=False)
    joined = "\n".join(bad_rep.broken_references)
    assert "SCR-MISSING" in joined
    assert "PER-WRONG" in joined and "must start with CLT-" in joined


def test_bug_5_6_extract_brace_body_strings_and_trpc_fallback(tmp_path: Path) -> None:
    """5.6: _extract_brace_body skips string literals (including verbatim/raw/template), and verify_trpc_contract handles custom routers & object literals."""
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
    hub_cs = _write(
        tmp_path / "RoomHub.cs",
        "public class RoomHub : Hub {\n"
        '    public async Task SendMessage(string msg) { var s = "}"; var p = @"C:\\path\\"; }\n'
        "    public async Task LeaveRoom(string room) { }\n"
        "}\n",
    )
    ws_doc = _make_contract_doc(
        tmp_path,
        "CTR-HUB",
        "websocket",
        "RoomHub.cs",
        "= Room Hub\n\n|===\n| Method | Description\n| `SendMessage` | Send\n| `LeaveRoom` | Leave\n|===\n",
    )
    ws_rep = ValidationReport()
    verify_websocket_contract(ws_doc, hub_cs, ws_rep)
    assert ws_rep.broken_references == []

    # (b) tRPC custom router helper + plain object literal + returned object literal
    trpc_custom = _write(
        tmp_path / "userRouter.ts",
        'export const userRouter = createRouter({\n  getUser: publicProcedure.query(() => "}"),\n});\n',
    )
    bad_trpc_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-BAD",
        "trpc",
        "userRouter.ts",
        "= User Router\n\n* `query nonexistent`\n",
    )
    bad_trpc_rep = ValidationReport()
    verify_trpc_contract(bad_trpc_doc, trpc_custom, bad_trpc_rep)
    joined_trpc = "\n".join(bad_trpc_rep.broken_references)
    assert "getUser" in joined_trpc and "nonexistent" in joined_trpc

    # Non-*Router* custom helper & plain exported object literal fallback
    trpc_obj = _write(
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
    ok_trpc_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-OK",
        "trpc",
        "plainRouter.ts",
        "= Plain Router\n\n* `query listItems`\n* `mutation updateItem`\n* `subscription watchEvents`\n",
    )
    ok_trpc_rep = ValidationReport()
    verify_trpc_contract(ok_trpc_doc, trpc_obj, ok_trpc_rep)
    assert ok_trpc_rep.broken_references == []


def test_bug_5_7_infer_entity_type_from_path_eidos_slugs_and_custom_roots() -> None:
    """5.7: infer_entity_type_from_path handles 'eidos' entity slugs and custom spec roots under repos named 'eidos'."""
    assert infer_entity_type_from_path("design/systems/eidos/system.adoc") == ("DS-", "design/system", "DS-EIDOS")
    assert infer_entity_type_from_path("design/systems/eidos/components/button.adoc") == (
        "UIC-",
        "design/ui-component",
        "UIC-BUTTON",
    )
    assert infer_entity_type_from_path("domains/eidos/domain.adoc") == ("DOM-", "product/domain", "DOM-EIDOS")
    assert infer_entity_type_from_path("/workspaces/eidos/specs/domains/auth/domain.adoc") == (
        "DOM-",
        "product/domain",
        "DOM-AUTH",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/specs/domains/eidos/domain.adoc") == (
        "DOM-",
        "product/domain",
        "DOM-EIDOS",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/eidos/domains/eidos/domain.adoc") == (
        "DOM-",
        "product/domain",
        "DOM-EIDOS",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/eidos/design/systems/eidos/system.adoc") == (
        "DS-",
        "design/system",
        "DS-EIDOS",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/eidos/system.adoc") == (
        "SYS-",
        "product/system",
        "SYS-SYSTEM",
    )
    assert infer_entity_type_from_path("/workspaces/memory/myrepo/eidos/system.adoc") == (
        "SYS-",
        "product/system",
        "SYS-SYSTEM",
    )
    assert infer_entity_type_from_path("/workspaces/eidos/specs/memory/deltas/mem-x.adoc") == (
        "MEM-",
        "agent/memory",
        "MEM-X",
    )
    assert infer_entity_type_from_path("systems/eidos/system.adoc") == ("DS-", "design/system", "DS-EIDOS")
    assert infer_entity_type_from_path("clients/eidos/client.adoc") == ("CLT-", "design/client", "CLT-EIDOS")


def test_bug_5_8_extract_mermaid_blocks_inline_and_unclosed_fences() -> None:
    """5.8: extract_mermaid_blocks ignores line-leading inline backtick spans and unclosed fences without swallowing subsequent diagrams."""
    inline_body = "```mermaid``` is Markdown syntax.\n\n[mermaid]\n----\nflowchart TD\n  A --> --> B\n----\n"
    inline_blocks = extract_mermaid_blocks(inline_body)
    assert len(inline_blocks) == 1
    assert "A --> --> B" in inline_blocks[0].code

    unclosed_md_body = "```text\nunclosed markdown fence\n\n[mermaid]\n----\nflowchart TD\n  X --> Y\n----\n"
    assert len(extract_mermaid_blocks(unclosed_md_body)) == 1

    unclosed_passthrough_body = "++++\nunclosed passthrough\n\n[mermaid]\n----\nflowchart TD\n  P --> Q\n----\n"
    assert len(extract_mermaid_blocks(unclosed_passthrough_body)) == 1

    unclosed_literal_body = "....\nunclosed literal\n\n[mermaid]\n----\nflowchart TD\n  L --> M\n----\n"
    assert len(extract_mermaid_blocks(unclosed_literal_body)) == 1

    # Properly closed Markdown and AsciiDoc fences MUST still skip embedded examples
    closed_md_body = "```asciidoc\n[mermaid]\n----\nflowchart TD\n  A --> B\n----\n```\n"
    assert extract_mermaid_blocks(closed_md_body) == []


def test_bug_5_9_graphql_empty_root_stub_does_not_bleed(tmp_path: Path) -> None:
    """5.9: _verify_graphql_contract stops scanning at subsequent top-level SDL declarations so empty root stubs do not bleed."""
    sdl = _write(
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
    doc = _make_contract_doc(
        tmp_path,
        "CTR-GQL-FED",
        "graphql",
        "federated.graphql",
        "= Federated GraphQL\n\n* `getUser`\n* `userUpdated`\n",
    )
    rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(doc, sdl, rep)
    assert rep.broken_references == [], f"Unexpected GraphQL drift from empty root stub: {rep.broken_references}"

    # Negative check: missing real root operation still reports drift
    doc_miss = _make_contract_doc(
        tmp_path,
        "CTR-GQL-MISS",
        "graphql",
        "federated.graphql",
        "= Federated GraphQL\n\n* `getUser`\n",
    )
    rep_miss = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(doc_miss, sdl, rep_miss)
    assert any("userUpdated" in msg for msg in rep_miss.broken_references)
    assert not any("'id'" in msg or "'orderId'" in msg for msg in rep_miss.broken_references)


def test_bug_5_10_grpc_proto_string_literals_ignored(tmp_path: Path) -> None:
    """5.10: _verify_grpc_proto_contract blanks string literals before scanning for service/rpc/message/enum keywords."""
    proto = _write(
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
    doc = _make_contract_doc(
        tmp_path,
        "CTR-GRPC",
        "grpc_proto",
        "billing.proto",
        "= Billing gRPC\n\n* `service BillingService`\n* `rpc Charge`\n* `message ChargeRequest`\n* `message ChargeReply`\n",
    )
    rep = ValidationReport()
    ContractParityValidator()._verify_grpc_proto_contract(doc, proto, rep)
    assert rep.broken_references == [], f"Unexpected proto string-literal drift: {rep.broken_references}"


def test_bug_5_11_code_interface_default_params_and_qualified_names(tmp_path: Path) -> None:
    """5.11: verify_code_interface_contract ignores C#/Kotlin default-param/expression calls and accepts Interface.method / Trait::method."""
    cs_iface = _write(
        tmp_path / "IPaymentGateway.cs",
        "public interface IPaymentGateway\n"
        "{\n"
        "    Task<Receipt> ChargeAsync(decimal amount, CancellationToken ct = default(CancellationToken));\n"
        "    string Currency => GetDefaultCurrency();\n"
        "    Task RefundAsync(string id) => RefundCoreAsync(id);\n"
        "    Task<bool> VerifyAsync(string id) { return CheckCoreAsync(id); }\n"
        "}\n",
    )
    cs_doc = _make_contract_doc(
        tmp_path,
        "CTR-CS-IFACE",
        "code_interface",
        "IPaymentGateway.cs",
        "= Payment Gateway\n\n"
        "|===\n"
        "| Method | Description\n"
        "| `IPaymentGateway.ChargeAsync(amount)` | Charge card\n"
        "| `IPaymentGateway.RefundAsync(id)` | Refund card\n"
        "| `IPaymentGateway.VerifyAsync(id)` | Verify txn\n"
        "|===\n",
    )
    cs_rep = ValidationReport()
    verify_code_interface_contract(cs_doc, cs_iface, cs_rep)
    assert cs_rep.broken_references == [], f"Unexpected C# interface drift: {cs_rep.broken_references}"

    kt_iface = _write(
        tmp_path / "OrderRepository.kt",
        "interface OrderRepository {\n"
        "    fun findOrders(ids: List<String> = emptyList(), filter: Filter = Filter.all()): List<Order>\n"
        "    fun count(): Int = computeCount()\n"
        "}\n",
    )
    kt_doc = _make_contract_doc(
        tmp_path,
        "CTR-KT-IFACE",
        "code_interface",
        "OrderRepository.kt",
        "= Order Repository\n\n"
        "|===\n"
        "| Method | Description\n"
        "| `OrderRepository.findOrders(ids)` | Find orders\n"
        "| `OrderRepository.count()` | Count orders\n"
        "|===\n",
    )
    kt_rep = ValidationReport()
    verify_code_interface_contract(kt_doc, kt_iface, kt_rep)
    assert kt_rep.broken_references == [], f"Unexpected Kotlin interface drift: {kt_rep.broken_references}"

    # TS interface with qualified table entries + phantom detection
    ts_iface = _write(
        tmp_path / "payment.ts",
        "export interface PaymentGateway {\n  charge(amount: number): Promise<void>;\n  refund(id: string): Promise<void>;\n}\n",
    )
    ts_ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-TS-OK",
        "code_interface",
        "payment.ts",
        "= Payment\n\n|===\n| Method | Desc\n| `PaymentGateway.charge(amount)` | Charge\n| `PaymentGateway.refund(id)` | Refund\n|===\n",
    )
    ts_ok_rep = ValidationReport()
    verify_code_interface_contract(ts_ok_doc, ts_iface, ts_ok_rep)
    assert ts_ok_rep.broken_references == []

    ts_bad_doc = _make_contract_doc(
        tmp_path,
        "CTR-TS-BAD",
        "code_interface",
        "payment.ts",
        "= Payment\n\n|===\n| Method | Desc\n| `PaymentGateway.charge(amount)` | Charge\n| `PaymentGateway.void(id)` | Phantom\n|===\n",
    )
    ts_bad_rep = ValidationReport()
    verify_code_interface_contract(ts_bad_doc, ts_iface, ts_bad_rep)
    joined = "\n".join(ts_bad_rep.broken_references)
    assert "refund" in joined and "PaymentGateway.void" in joined

    # Rust trait with Trait::method
    rs_trait = _write(
        tmp_path / "store.rs",
        "pub trait Store {\n    fn put(&self, key: &str);\n    fn get(&self, key: &str);\n}\n",
    )
    rs_doc = _make_contract_doc(
        tmp_path,
        "CTR-RS-TRAIT",
        "code_interface",
        "store.rs",
        "= Store\n\n|===\n| Method | Desc\n| `Store::put(key)` | Put\n| `Store::get(key)` | Get\n|===\n",
    )
    rs_rep = ValidationReport()
    verify_code_interface_contract(rs_doc, rs_trait, rs_rep)
    assert rs_rep.broken_references == []


def test_bug_5_12_mcp_stacked_decorators_and_glob_multi_target(tmp_path: Path) -> None:
    """5.12: verify_mcp_contract supports stacked Python decorators (linear-time) and skips non-manifest JSON/YAML in glob lists."""
    server_py = _write(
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
    data_json = _write(tmp_path / "data.json", '["not", "an", "mcp", "manifest"]\n')

    # Linear-time non-backtracking guarantee on 50 stacked failing decorators
    adversarial = '@mcp.tool("a")\n' + ('@guard("bbbbbbbbbb")\n' * 50) + "x = 1\n"
    t0 = time.perf_counter()
    assert extract_mcp_symbols_from_text(".py", adversarial) == ([], [], [])
    assert (time.perf_counter() - t0) < 0.2

    # Multi-file list target (simulating glob expansion) skips non-manifest data.json and verifies server.py
    doc_ok = _make_contract_doc(
        tmp_path,
        "CTR-MCP-OK",
        "mcp",
        "src/**",
        "= MCP Server\n\n|===\n| Tool | Desc\n| `search_docs` | Search\n| `docs.fetch` | Fetch\n|===\n",
    )
    rep_ok = ValidationReport()
    verify_mcp_contract(doc_ok, [data_json, server_py], rep_ok)
    assert rep_ok.broken_references == [], f"Unexpected MCP multi-target errors: {rep_ok.broken_references}"

    # Phantom tool in multi-file target is still caught
    doc_bad = _make_contract_doc(
        tmp_path,
        "CTR-MCP-BAD",
        "mcp",
        "src/**",
        "= MCP Server\n\n|===\n| Tool | Desc\n| `search_docs` | Search\n| `docs.fetch` | Fetch\n| `ghost_tool` | Ghost\n|===\n",
    )
    rep_bad = ValidationReport()
    verify_mcp_contract(doc_bad, [data_json, server_py], rep_bad)
    assert any("ghost_tool" in msg for msg in rep_bad.broken_references)

    # Single explicit invalid JSON manifest MUST still report an error
    rep_single_bad = ValidationReport()
    verify_mcp_contract(doc_ok, data_json, rep_single_bad)
    assert any("Invalid MCP specification_file" in msg for msg in rep_single_bad.broken_references)


def test_bug_5_13_websocket_python_hash_comments_stripped(tmp_path: Path) -> None:
    """5.13: verify_websocket_contract strips Python # comments while preserving # inside string literals."""
    ws_py = _write(
        tmp_path / "ws.py",
        '# socket.emit("legacy_removed_event")\n'
        "def send_updates(socket):\n"
        '    # socket.on("commented_handler")\n'
        '    socket.emit("order_created")\n'
        '    socket.emit("channel#1")\n',
    )
    doc = _make_contract_doc(
        tmp_path,
        "CTR-WS-PY",
        "websocket",
        "ws.py",
        "= WS\n\n|===\n| Event | Desc\n| `order_created` | Order\n| `channel#1` | Channel\n|===\n",
    )
    rep = ValidationReport()
    verify_websocket_contract(doc, ws_py, rep)
    assert rep.broken_references == [], f"Unexpected Python comment drift: {rep.broken_references}"


def test_bug_5_14_polyglot_cli_rust_multiline_variants_and_builtin_flags(tmp_path: Path) -> None:
    """5.14: verify_polyglot_cli_contract tracks paren/brace/bracket depth in Rust Clap enums and exempts --help/-h/--version/-V."""
    cli_rs = _write(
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
    doc_ok = _make_contract_doc(
        tmp_path,
        "CTR-CLI-RS-OK",
        "cli_args",
        "cli.rs",
        "= Rust CLI\n\n"
        "|===\n"
        "| Command | Description\n"
        "| `deploy` | Deploy\n"
        "| `build` | Build\n"
        "| `run` | Run\n"
        "|===\n\n"
        "Flags: `--verbose`, `--help`, `-h`, `--version`, `-V`.\n",
    )
    rep_ok = ValidationReport()
    verify_polyglot_cli_contract(doc_ok, cli_rs, rep_ok)
    assert rep_ok.broken_references == [], f"Unexpected Rust CLI drift: {rep_ok.broken_references}"

    # Phantom non-builtin flag MUST still trigger drift
    doc_bad = _make_contract_doc(
        tmp_path,
        "CTR-CLI-RS-BAD",
        "cli_args",
        "cli.rs",
        "= Rust CLI\n\n* `command deploy`\n* `command build`\n* `command run`\nFlags: `--verbose`, `--help`, `--phantom-flag`.\n",
    )
    rep_bad = ValidationReport()
    verify_polyglot_cli_contract(doc_bad, cli_rs, rep_bad)
    assert any("--phantom-flag" in msg for msg in rep_bad.broken_references)
    assert not any("--help" in msg or "deploy-args" in msg or "target-dir" in msg for msg in rep_bad.broken_references)


def test_bug_5_15_cli_multi_side_effect_hidden_command_ignored(tmp_path: Path) -> None:
    """5.15: verify_cli_contract_commands_multi ignores @app.command(hidden=True) in side-effect sibling Typer modules."""
    app_py = _write(
        tmp_path / "app.py",
        "import typer\n\napp = typer.Typer()\n\n@app.command()\ndef status() -> None:\n    pass\n",
    )
    extra_py = _write(
        tmp_path / "extra.py",
        "from app import app\n\n"
        "@app.command()\n"
        "def sync_data() -> None:\n"
        "    pass\n\n"
        "@app.command(hidden=True)\n"
        "def secret_debug() -> None:\n"
        "    pass\n",
    )
    doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-MULTI",
        "cli_args",
        "cli/",
        "= CLI\n\n|===\n| Command | Desc\n| `status` | Status\n| `sync-data` | Sync\n|===\n",
    )
    rep = ValidationReport()
    verify_cli_contract_commands_multi(doc, [app_py, extra_py], rep)
    assert rep.broken_references == [], f"Unexpected drift for hidden side-effect command: {rep.broken_references}"


def test_bug_5_16_parse_doc_auth_expectation_auth_cell_precedence(tmp_path: Path) -> None:
    """5.16: _parse_doc_auth_expectation prioritizes explicit auth_cell and uses require_auth_name=True on description text."""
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
    fa_py = _write(
        tmp_path / "routes.py",
        "from fastapi import APIRouter, Depends\n"
        "router = APIRouter()\n\n"
        "@router.get('/items')\n"
        "async def list_items(db=Depends(get_db)):\n"
        "    return []\n",
    )
    doc = _make_contract_doc(
        tmp_path,
        "CTR-FA-ANON",
        "rest_http",
        "routes.py",
        "= Items API\n\n"
        "|===\n"
        "| Method | Path | Description | Auth\n"
        "| `GET` | `/items` | Lists items via `Depends(get_db)` | Anonymous\n"
        "|===\n",
    )
    rep = ValidationReport()
    ContractParityValidator()._verify_rest_http_contract(doc, fa_py, rep)
    assert rep.broken_references == [], f"Unexpected FastAPI auth drift: {rep.broken_references}"


def test_review_b_rust_clap_multiline_raw_strings_and_py_mcp_hash_comments(tmp_path: Path) -> None:
    """Adversarial review #1 & #2: Rust Clap multiline raw strings and Python MCP `#` comments in/after decorators."""
    # Review #1: Multiline raw string `r#"...\n..."#` with unbalanced parens/braces inside Clap Subcommand enum
    cli_rs = _write(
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
    doc_rs = _make_contract_doc(
        tmp_path,
        "CTR-CLI-RS-RAW",
        "cli_args",
        "cli_raw.rs",
        "= Rust CLI Raw\n\n* `command deploy`\n* `command rollback`\n",
    )
    rep_rs = ValidationReport()
    verify_polyglot_cli_contract(doc_rs, cli_rs, rep_rs)
    assert rep_rs.broken_references == [], f"Unexpected Rust Clap multiline-string drift: {rep_rs.broken_references}"

    # Review #2: Python MCP decorator with `# )` comment inside call args + trailing `#` comment on stacked decorator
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

    # Review #2 extra: triple-quoted strings, escapes, blank/comment lines between decorators, and C#/Kotlin string literals in interface bodies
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

    cs_verbatim_iface = _write(
        tmp_path / "IVerbatim.cs",
        "public interface IVerbatim {\n"
        '    string Tag => @"C:\\dir\\""\\";\n'
        '    void Emit(string sep = "a\\"b", string raw = @"x(y)");\n'
        "}\n",
    )
    cs_v_doc = _make_contract_doc(
        tmp_path,
        "CTR-CS-VERB",
        "code_interface",
        "IVerbatim.cs",
        "= Verbatim\n\n* `IVerbatim.Emit(sep, raw)`\n",
    )
    cs_v_rep = ValidationReport()
    verify_code_interface_contract(cs_v_doc, cs_verbatim_iface, cs_v_rep)
    assert cs_v_rep.broken_references == []

    kt_semi_iface = _write(
        tmp_path / "ISemi.kt",
        'interface ISemi {\n    fun label(): String = "a\\"b";\n}\n',
    )
    kt_s_doc = _make_contract_doc(
        tmp_path,
        "CTR-KT-SEMI",
        "code_interface",
        "ISemi.kt",
        "= Semi\n\n* `ISemi.label()`\n",
    )
    kt_s_rep = ValidationReport()
    verify_code_interface_contract(kt_s_doc, kt_semi_iface, kt_s_rep)
    assert kt_s_rep.broken_references == []
