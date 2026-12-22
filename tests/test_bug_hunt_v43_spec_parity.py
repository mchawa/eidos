"""Regression tests for Track 4 (v43) Spec Parsing, Boundary Validation & Contract Parity bugs (24-36)."""

from __future__ import annotations

import ast
from pathlib import Path

from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.sync import sync_index
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.contracts.cli import (
    _is_typer_registrar_function,
    verify_cli_contract_commands,
)
from eidos.core.spec.contracts.parity import (
    ContractParityValidator,
    _strip_route_query_string,
)
from eidos.core.spec.contracts.schema import (
    _parse_asciidoc_cols_count,
    _split_asciidoc_table_cells,
    iter_asciidoc_section_rows,
    strip_c_comments,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_brace_body,
    _extract_rust_clap_arg_flags,
    _extract_trpc_procedures_with_paths,
    _strip_brace_blocks,
    verify_code_interface_contract,
    verify_polyglot_cli_contract,
    verify_trpc_contract,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import (
    extract_asciidoc_section_summary,
    parse_spec_file,
    scan_asciidoc_h2_sections,
)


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


def test_bug_24_cmp_import_boundary_aggregates_deny_and_allow_for_ratchet(tmp_path: Path) -> None:
    """Bug 24: CMP import_boundary aggregates deny + allow couplings per target_key before ratchet evaluation."""
    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"

    _write(
        eidos_dir / "system.adoc",
        "---\ntype: product/system\nid: SYS-APP\ntitle: App\nstatus: active\n---\n= App\n",
    )
    arch_path = _write(
        eidos_dir / "architecture" / "architecture.adoc",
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
        "---\n= Architecture\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "api.adoc",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\n---\n= API\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "ok.adoc",
        "---\ntype: tech/container\nid: CNT-OK\ntitle: OK\nstatus: active\n"
        "container_type: library\nruntime: Python\nsource_path: src/ok\n---\n= OK\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "other.adoc",
        "---\ntype: tech/container\nid: CNT-OTHER\ntitle: Other\nstatus: active\n"
        "container_type: library\nruntime: Python\nsource_path: src/other\n---\n= Other\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "src.adoc",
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
        "---\n= Src\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "bad.adoc",
        "---\ntype: tech/component\nid: CMP-BAD\ntitle: Bad\nstatus: active\n"
        "container: CNT-OTHER\nsource_path: src/other/bad_mod.py\n---\n= Bad\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "extra.adoc",
        "---\ntype: tech/component\nid: CMP-EXTRA\ntitle: Extra\nstatus: active\n"
        "container: CNT-OTHER\nsource_path: src/other/extra_mod.py\n---\n= Extra\n",
    )
    _write(repo / "src" / "api" / "src_mod.py", "X = 1\n")
    _write(repo / "src" / "other" / "bad_mod.py", "Y = 1\n")
    _write(repo / "src" / "other" / "extra_mod.py", "Z = 1\n")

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
            docs = [parse_spec_file(fp) for fp in sorted(eidos_dir.rglob("*.adoc"))]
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

    _write(
        eidos_dir / "system.adoc",
        "---\ntype: product/system\nid: SYS-CS\ntitle: CS App\nstatus: active\n---\n= CS App\n",
    )
    arch_path = _write(
        eidos_dir / "architecture" / "architecture.adoc",
        "---\ntype: tech/architecture\nid: ARCH-CS\ntitle: Arch\nstatus: active\n---\n= Arch\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "gateways.adoc",
        "---\n"
        "id: CNT-GW\n"
        "type: tech/container\n"
        "title: Gateways\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: .NET\n"
        "tier: service\n"
        "source_path: src/gw\n"
        "---\n\n= Gateways\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "core.adoc",
        "---\n"
        "id: CNT-CORE\n"
        "type: tech/container\n"
        "title: Core\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: .NET\n"
        "tier: core\n"
        "source_path: src/core\n"
        "---\n\n= Core\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "gw-helper.adoc",
        "---\n"
        "id: CMP-GW-HELPER\n"
        "type: tech/component\n"
        "title: GW Helper\n"
        "status: active\n"
        "container: CNT-GW\n"
        "source_path: src/gw/helper.cs\n"
        "---\n\n= GW Helper\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "core-kernel.adoc",
        "---\n"
        "id: CMP-CORE-KERNEL\n"
        "type: tech/component\n"
        "title: Core Kernel\n"
        "status: active\n"
        "container: CNT-CORE\n"
        "source_path: src/core/kernel.cs\n"
        "---\n\n= Core Kernel\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "core-models.adoc",
        "---\n"
        "id: CMP-CORE-MODELS\n"
        "type: tech/component\n"
        "title: Core Models\n"
        "status: active\n"
        "container: CNT-CORE\n"
        "source_path: src/core/models.cs\n"
        "---\n\n= Core Models\n",
    )
    _write(repo / "src" / "gw" / "helper.cs", "namespace Gw;\n")
    _write(repo / "src" / "core" / "kernel.cs", "namespace Core.Common;\n")
    _write(repo / "src" / "core" / "models.cs", "namespace Core.Common;\n")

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
            docs = [parse_spec_file(fp) for fp in sorted(eidos_dir.rglob("*.adoc"))]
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

        # 3. Fallback obs_rem shrink-candidate loop (when no boundary rule fires on CNT-GW -> CNT-CORE)
        # must also count 2 distinct sites (not 4 raw rows), emitting a shrink candidate for max_imports=3.
        v_fb, s_fb = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_docs(max_imports=3, enforce_tier_deny=False)
        )
        assert v_fb == []
        assert len(s_fb) == 1
        assert s_fb[0]["observed_imports"] == 2
        assert s_fb[0]["suggested_max_imports"] == 2

        # 4. Fallback obs_rem for CMP-source ratchet entries (without and with cmp_bounds) also deduplicates sites
        def _load_cmp_ratchet_docs(*, max_imports: int, allow_only_unrelated: bool = False) -> list[SpecDocument]:
            docs = [parse_spec_file(fp) for fp in sorted(eidos_dir.rglob("*.adoc"))]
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
        assert s_cmp_fb[0]["observed_imports"] == 2
        assert s_cmp_fb[0]["suggested_max_imports"] == 2

        v_cmp_allow_fb, s_cmp_allow_fb = evaluate_import_boundaries(
            eidos_dir, repo_root=repo, documents=_load_cmp_ratchet_docs(max_imports=3, allow_only_unrelated=True)
        )
        assert v_cmp_allow_fb == []
        assert len(s_cmp_allow_fb) == 1
        assert s_cmp_allow_fb[0]["observed_imports"] == 0
        assert s_cmp_allow_fb[0]["action"] == "remove_entry"
    finally:
        idx.close()


def test_bug_25_rest_http_notes_cross_ref_does_not_leak_row_auth() -> None:
    """Bug 25: Primary route rows do not leak row_auth onto cross-referenced routes in Notes columns."""
    body = (
        "== Endpoints\n"
        "|===\n"
        "| Method | Path | Notes | Auth\n"
        "| `POST` | `/users` | Follow up with `GET /health`, `GET /public/info`, or `GET /external/cb` "
        '| `[Authorize(Roles = "Admin")]`\n'
        "| `GET` | `/health` | Health probe | Public\n"
        "| `GET` | `/public/info` | Public metadata | Public\n"
        "| `GET` | `/legacy/*` | Redirects to `GET /v2/home` | Required\n"
        "| `GET` | `/v2/home` | Landing endpoint | Public\n"
        "|===\n\n"
        "|===\n"
        "| Route | Notes | Auth\n"
        "| `POST /orders` | Check status via `GET /status` | Required\n"
        "| `GET /status` | Status check | Public\n"
        '| `GET /items` (paginated) | See `GET /ping` for readiness | `[Authorize(Roles = "Reader")]`\n'
        "| `GET /tags`, `POST /tags` | Manage tags; see `GET /ping` | Required\n"
        "| `GET /ping` | Readiness probe | Public\n"
        "|===\n"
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


def test_bug_26_rest_and_openapi_query_strings_and_optional_params(tmp_path: Path) -> None:
    """Bug 26: Query strings are stripped cleanly while preserving ASP.NET {id?} and Express :id?/subpath params."""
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

    rest_body = (
        "== Endpoints\n"
        "|===\n"
        "| Method | Path | Auth\n"
        "| `GET` | `/users/{id?}` | Required\n"
        "| `GET` | `/users/{id?}/profile?tab=bio` | Required\n"
        "| `GET` | `/members/:id?/settings?expand=roles` | Public\n"
        "| `POST /search/{slug?}/run?dryRun=true` | Run search | Required\n"
        "| `DELETE /cache/:key?` | Clear cache | Required\n"
        "|===\n\n"
        "* `GET /backtick/{id?}/details?full=1` `[AllowAnonymous]`\n"
        "* `PUT /express/:id?/avatar?size=lg` `[Authorize]`\n"
    )
    routes = ContractParityValidator()._extract_documented_rest_http_routes(rest_body)
    assert routes[("GET", "/users/{*}")] == ("authorize", (), ())
    assert routes[("GET", "/users/{*}/profile")] == ("authorize", (), ())
    assert routes[("GET", "/members/{*}/settings")] == ("allow_anonymous", (), ())
    assert routes[("POST", "/search/{*}/run")] == ("authorize", (), ())
    assert routes[("DELETE", "/cache/{*}")] == ("authorize", (), ())
    assert routes[("GET", "/backtick/{*}/details")] == ("allow_anonymous", (), ())
    assert routes[("PUT", "/express/{*}/avatar")] == ("authorize", (), ())

    # OpenAPI parity strips query strings in table cells, combined cells, and backticked routes
    openapi = _write(
        tmp_path / "openapi.yaml",
        "openapi: 3.0.0\ninfo:\n  title: API\n  version: 1.0.0\npaths:\n  /users:\n    get: {}\n  /items:\n    get: {}\n",
    )
    oas_doc = _make_contract_doc(
        tmp_path,
        "CTR-OAS-OPT",
        "openapi",
        "openapi.yaml",
        "= API\n\n== Endpoints\n"
        "|===\n"
        "| Method | Path | Summary\n"
        "| `GET` | `/users?active=true&limit=10` | Active users\n"
        "| `GET /items?sort=asc` | Sorted items | List\n"
        "| `GET` | `/phantom?filter=1` | Stale route\n"
        "|===\n"
        "Also `GET /ghost?v=2`.\n",
    )
    oas_rep = ValidationReport()
    ContractParityValidator()._verify_rest_openapi_contract(oas_doc, openapi, oas_rep)
    joined = "\n".join(oas_rep.broken_references)
    assert "/phantom" in joined
    assert "/ghost" in joined
    assert "/users" not in joined
    assert "/items" not in joined


def test_bug_27_trpc_nested_router_calls_and_colliding_leaf_names(tmp_path: Path) -> None:
    """Bug 27: Nested router({...}) sub-routers preserve prefixes and never suppress colliding leaf drift."""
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

    router_ts = _write(tmp_path / "nestedRouter.ts", router_src)

    # All four documented -> clean (no spurious unprefixed `list` expected!)
    ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-NEST-OK",
        "trpc",
        "nestedRouter.ts",
        "= App tRPC\n\n"
        "* `query users.list`\n"
        "* `query users.admin.list`\n"
        "* `query orders.list`\n"
        "* `query orders.admin.list`\n",
    )
    ok_rep = ValidationReport()
    verify_trpc_contract(ok_doc, router_ts, ok_rep)
    assert ok_rep.broken_references == []

    # Missing orders.list and orders.admin.list must be reported (not suppressed by users.list / users.admin.list)
    partial_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-NEST-PARTIAL",
        "trpc",
        "nestedRouter.ts",
        "= App tRPC\n\n* `query users.list`\n* `query users.admin.list`\n",
    )
    partial_rep = ValidationReport()
    verify_trpc_contract(partial_doc, router_ts, partial_rep)
    joined = "\n".join(partial_rep.broken_references)
    assert "orders.list" in joined
    assert "orders.admin.list" in joined
    assert "users.list" not in joined
    assert "users.admin.list" not in joined

    # Fallback non-standard wrapper must also preserve nested prefixes without double-extracting bare `list`
    fallback_ts = _write(
        tmp_path / "customWrapper.ts",
        "export const api = defineApi({\n"
        "  users: { list: publicProcedure.query(() => []) },\n"
        "  orders: { list: publicProcedure.query(() => []) },\n"
        "});\n",
    )
    fb_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-FB",
        "trpc",
        "customWrapper.ts",
        "= Custom tRPC\n\n* `query users.list`\n",
    )
    fb_rep = ValidationReport()
    verify_trpc_contract(fb_doc, fallback_ts, fb_rep)
    fb_joined = "\n".join(fb_rep.broken_references)
    assert "orders.list" in fb_joined
    assert "users.list" not in fb_joined


def test_bug_28_brace_scanners_handle_cs_raw_and_triple_quoted_strings(tmp_path: Path) -> None:
    """Bug 28: _extract_brace_body and _strip_brace_blocks handle C# 4+-quote raw strings and triple-quoted strings."""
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
    cs_iface = _write(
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
    doc = _make_contract_doc(
        tmp_path,
        "CTR-CS-BRACES",
        "code_interface",
        "IRawStore.cs",
        "= Raw Store\n\n* `interface IRawStore`\n* `method Format`\n",
    )
    rep = ValidationReport()
    verify_code_interface_contract(doc, cs_iface, rep)
    assert any("Persist" in e for e in rep.broken_references)


def test_bug_29_strip_c_comments_triple_quote_edge_cases() -> None:
    """Bug 29: strip_c_comments preserves quote-starting, empty, raw backslash-ending, and C# 4+-quote raw strings."""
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


def test_bug_30_asciidoc_table_multiparagraph_a_cells_and_blank_line_cells() -> None:
    """Bug 30: _parse_asciidoc_table_block preserves multi-paragraph a| cells and blank-line-separated cells."""
    # 1. Multi-paragraph a| cell with blank line separating paragraphs
    multi_para_tbl = (
        "== Endpoints\n"
        '[cols="1,2,2", options="header"]\n'
        "|===\n"
        "| Method | Path | Auth\n\n"
        "| `GET`\n"
        "| `/orders`\n"
        "a|\n"
        "Requires authenticated session.\n\n"
        'Enforces `[Authorize(Roles = "Auditor")]`.\n\n'
        "| `POST`\n"
        "| `/orders`\n"
        "| Public\n"
        "|===\n"
    )
    rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(multi_para_tbl) if cells]
    assert rows == [
        ["Method", "Path", "Auth"],
        ["GET", "/orders", 'Requires authenticated session. Enforces `[Authorize(Roles = "Auditor")]`.'],
        ["POST", "/orders", "Public"],
    ]
    routes = ContractParityValidator()._extract_documented_rest_http_routes(multi_para_tbl)
    assert routes[("GET", "/orders")] == ("authorize", (), ("Auditor",))
    assert routes[("POST", "/orders")] == ("allow_anonymous", (), ())

    # 2. Blank-line-separated cells inside an incomplete row (must NOT flush early!)
    blank_sep_tbl = (
        "== Endpoints\n"
        '[cols="1,2,1", options="header"]\n'
        "|===\n"
        "| Method | Path | Auth\n\n"
        "| `GET`\n\n"
        "| `/accounts`\n\n"
        "| Required\n\n"
        "| `DELETE`\n\n"
        "| `/accounts/{id}`\n\n"
        "| Public\n"
        "|===\n"
    )
    sep_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(blank_sep_tbl) if cells]
    assert sep_rows == [
        ["Method", "Path", "Auth"],
        ["GET", "/accounts", "Required"],
        ["DELETE", "/accounts/{id}", "Public"],
    ]
    sep_routes = ContractParityValidator()._extract_documented_rest_http_routes(blank_sep_tbl)
    assert sep_routes[("GET", "/accounts")] == ("authorize", (), ())
    assert sep_routes[("DELETE", "/accounts/{*}")] == ("allow_anonymous", (), ())

    # 3. Multi-paragraph a| cell in a middle column before the final cell
    mid_a_tbl = (
        '[cols="1,2,1"]\n'
        "|===\n"
        "| Method | Notes | Auth\n\n"
        "| `GET`\n"
        "a|\n"
        "First detail.\n\n"
        "Second detail.\n"
        "| Required\n"
        "|===\n"
    )
    mid_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(mid_a_tbl) if cells]
    assert mid_rows == [
        ["Method", "Notes", "Auth"],
        ["GET", "First detail. Second detail.", "Required"],
    ]


def test_bug_31_typer_kwonly_positional_args(tmp_path: Path) -> None:
    """Bug 31: _extract_typer_positional_args inspects kwonlyargs/kw_defaults accurately."""
    cli_py = _write(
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

    ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-KW-OK",
        "cli_args",
        "kw_cli.py",
        "= CLI\n\n=== `mycli deploy <ENV> [REGION]`\nDeploy app.\n\n=== `mycli push <DEST> [TAG]`\nPush artifact.\n",
    )
    ok_rep = ValidationReport()
    verify_cli_contract_commands(ok_doc, cli_py, ok_rep)
    assert ok_rep.broken_references == []

    # Omitting required kwonly positional arg <ENV> or <DEST> must be caught as drift
    bad_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-KW-BAD",
        "cli_args",
        "kw_cli.py",
        "= CLI\n\n=== `mycli deploy [OPTIONS]`\nDeploy app.\n\n=== `mycli push [TAG]`\nPush artifact.\n",
    )
    bad_rep = ValidationReport()
    verify_cli_contract_commands(bad_doc, cli_py, bad_rep)
    joined = "\n".join(bad_rep.broken_references)
    assert "deploy" in joined and "positional" in joined
    assert "push" in joined and "positional" in joined


def test_bug_32_typer_posonly_registrar_and_sibling_register(tmp_path: Path) -> None:
    """Bug 32: _is_typer_registrar_function and sibling register() handle positional-only '/' app parameters."""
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
    _write(
        tmp_path / "sub_cmds.py",
        "import typer\n\n"
        "def register(app: typer.Typer, /) -> None:\n"
        "    @app.command()\n"
        "    def sync_now() -> None:\n"
        "        pass\n",
    )
    _write(
        tmp_path / "lazy_cmds.py",
        "import typer\n\n"
        "def register_audit(cli_app: typer.Typer, /) -> None:\n"
        "    @cli_app.command()\n"
        "    def audit() -> None:\n"
        "        pass\n",
    )
    main_py = _write(
        tmp_path / "main.py",
        "import typer\n"
        "import sub_cmds\n\n"
        "class LazyGroup(typer.core.TyperGroup):\n"
        '    lazy_subcommands = {"audit": "lazy_cmds:register_audit"}\n\n'
        "app = typer.Typer(cls=LazyGroup)\n"
        "sub_cmds.register(app)\n",
    )

    ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-POSONLY-OK",
        "cli_args",
        "main.py",
        "= CLI\n\n=== `mycli sync-now`\nSync.\n\n=== `mycli audit`\nAudit.\n",
    )
    ok_rep = ValidationReport()
    verify_cli_contract_commands(ok_doc, main_py, ok_rep)
    assert ok_rep.broken_references == []

    miss_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-POSONLY-MISS",
        "cli_args",
        "main.py",
        "= CLI\n\n=== `mycli ghost`\nGhost.\n",
    )
    miss_rep = ValidationReport()
    verify_cli_contract_commands(miss_doc, main_py, miss_rep)
    joined = "\n".join(miss_rep.broken_references)
    assert "sync-now" in joined
    assert "audit" in joined
    assert "ghost" in joined


def test_bug_33_asciidoc_semicolon_cols_inline_specifiers_and_empty_trailing_cells() -> None:
    """Bug 33: Semicolon cols, inline cell specifiers on non-first cells, and trailing empty cells work cleanly."""
    assert _parse_asciidoc_cols_count('[cols=1;2;3,options="header"]') == 3
    assert _parse_asciidoc_cols_count('[cols="1;2;3",options="header"]') == 3

    # Inline cell specifiers on non-first cells must be stripped from the preceding cell
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | `/users` a| Notes")] == ["GET", "`/users`", "Notes"]
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | `/users` m| Mono")] == ["GET", "`/users`", "Mono"]
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | `/users` 2+| Span")] == ["GET", "`/users`", "Span"]
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | `/users` .2+| RowSpan")] == [
        "GET",
        "`/users`",
        "RowSpan",
    ]
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | `/users` <a| LeftAdoc")] == [
        "GET",
        "`/users`",
        "LeftAdoc",
    ]
    # Non-specifiers (no leading whitespace, space before `|`, or escaped `\|`) must NOT be corrupted
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | fooa| Notes")] == ["GET", "fooa", "Notes"]
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | a | Notes")] == ["GET", "a", "Notes"]
    assert [c.strip() for c in _split_asciidoc_table_cells(r"| GET | a \| b | Notes")] == ["GET", "a | b", "Notes"]

    # Trailing empty cell preserved when strip_trailing_empty=False (AsciiDoc |===) and popped when True (Markdown)
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | `/users` |", strip_trailing_empty=False)] == [
        "GET",
        "`/users`",
        "",
    ]
    assert [c.strip() for c in _split_asciidoc_table_cells("| GET | `/users` |", strip_trailing_empty=True)] == [
        "GET",
        "`/users`",
    ]

    # End-to-end table with semicolon cols, inline `a|`, and genuine empty trailing cell
    tbl = (
        "== Endpoints\n"
        '[cols=1;2;2,options="header"]\n'
        "|===\n"
        "| Method | Path | Notes\n"
        "| `GET` | `/users` a| Lists users\n\nSecond paragraph.\n"
        "| `POST` | `/users` |\n"
        "|===\n"
    )
    rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(tbl) if cells]
    assert rows == [
        ["Method", "Path", "Notes"],
        ["GET", "/users", "Lists users Second paragraph."],
        ["POST", "/users", ""],
    ]
    routes = ContractParityValidator()._extract_documented_rest_http_routes(tbl)
    assert ("GET", "/users") in routes
    assert ("POST", "/users") in routes


def test_bug_34_rust_clap_arg_function_call_long_syntax(tmp_path: Path) -> None:
    """Bug 34: _extract_rust_clap_arg_flags supports Clap 4 long('...') and long(r#'...'#) syntax."""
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

    rs_file = _write(tmp_path / "cli.rs", rust_src)
    ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLAP-FN-OK",
        "cli_args",
        "cli.rs",
        "= CLI\n\n* `command run-check`\n* Flags: `--custom-flag`, `--raw-flag`, `--double-hash`, `--eq-raw`\n",
    )
    ok_rep = ValidationReport()
    verify_polyglot_cli_contract(ok_doc, rs_file, ok_rep)
    assert ok_rep.broken_references == []


def test_bug_35_extract_asciidoc_section_summary_skips_table_only_sections() -> None:
    """Bug 35: extract_asciidoc_section_summary skips matching H2 sections with only tables/blocks."""
    # 1. Table-only first matching H2 falls through to second matching H2 with prose
    body_two_h2 = (
        "= Spec\n\n== Overview\n|===\n| Key | Value\n| A | B\n|===\n\n== Summary\nReal prose summary paragraph.\n"
    )
    assert extract_asciidoc_section_summary(body_two_h2, r"Overview|Summary") == "Real prose summary paragraph."

    # 2. Code-block-only matching H2 falls through to bullet_label_pattern fallback
    body_bullet_fb = "= Spec\n\n== Overview\n----\ncode only\n----\n\n== Notes\n*Summary:* Bullet fallback summary.\n"
    assert (
        extract_asciidoc_section_summary(
            body_bullet_fb,
            r"Overview",
            bullet_label_pattern=r"Summary",
        )
        == "Bullet fallback summary."
    )

    # 3. first_paragraph_only=False still returns raw content of the first matching section
    raw_res = extract_asciidoc_section_summary(body_two_h2, r"Overview|Summary", first_paragraph_only=False)
    assert "|===" in raw_res


def test_bug_36_scan_asciidoc_h2_unset_attrs_and_table_delimiters() -> None:
    """Bug 36: scan_asciidoc_h2_sections handles unset header attributes and masks |=== table blocks."""
    body = (
        "= Document Title\n"
        ":!toc:\n"
        ":sectnums!:\n"
        ":icons: font\n\n"
        "== Overview\n"
        "|===\n"
        "| Col\n"
        "a|\n"
        "== Fake Heading Inside Table\n"
        "*Summary:* Fake summary inside table.\n"
        "|===\n\n"
        "== Details\n"
        "Real details body.\n"
        "*Summary:* Real summary outside table.\n"
    )
    sections, has_h2 = scan_asciidoc_h2_sections(body)
    assert has_h2 is True
    headings = [h for h, _ in sections]
    # Unset attributes must NOT leak into an empty-heading preamble, and fake H2 inside |=== must be ignored
    assert headings == ["Overview", "Details"]
    assert "== Fake Heading Inside Table" in sections[0][1]

    # extract_asciidoc_section_summary bullet fallback must mask |=== tables too
    summary = extract_asciidoc_section_summary(
        body,
        r"Overview",
        bullet_label_pattern=r"Summary",
    )
    assert summary == "Real summary outside table."
