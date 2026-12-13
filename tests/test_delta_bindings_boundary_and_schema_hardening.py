"""Regression tests for Track 3C: boundary ratchets, delta verifier, test bindings, design validation, audit, initializer, schemas, and changelog."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from eidos.core.index.ast.preprocess import matches_bound_test_symbol
from eidos.core.index.ast.test_spans import iter_test_function_spans
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_verifier import verify_delta_mutations
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.test_bindings import test_symbol_exists as check_test_symbol_exists
from eidos.core.spec.test_bindings import validate_test_bindings
from eidos.core.spec.validator import SpecValidator


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci@example.com")
    _git(repo, "config", "user.name", "CI Bot")


def test_s1_boundary_validator_mixed_cnt_cmp_ratchets_and_shrink_counts(tmp_path: Path) -> None:
    """S1: Mixed (CNT-*, CMP-*) ratchets enforce ceilings accurately and emit true observed_imports shrink counts."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    init_repository(repo, force=True)
    eidos_dir = repo / "eidos"

    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "web.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/web/\n"
        "import_boundary:\n"
        "  deny:\n"
        "    - CNT-DB\n"
        "---\n"
        "= Container: Web\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "db.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-DB\n"
        "title: DB\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python\n"
        "source_path: src/db/\n"
        "---\n"
        "= Container: DB\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "web-api.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-WEB-API\n"
        "title: Web API\n"
        "container: CNT-WEB\n"
        "status: active\n"
        "source_path: src/web/api.py\n"
        "---\n"
        "= Component: Web API\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "db-legacy.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DB-LEGACY\n"
        "title: DB Legacy\n"
        "container: CNT-DB\n"
        "status: active\n"
        "source_path: src/db/legacy.py\n"
        "---\n"
        "= Component: DB Legacy\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "arch.adoc").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-MAIN\n"
        "title: Main Architecture\n"
        "status: active\n"
        "import_boundaries:\n"
        "  ratchet_baseline:\n"
        "    - source: CNT-WEB\n"
        "      target: CMP-DB-LEGACY\n"
        "      max_imports: 2\n"
        "      reason: Legacy migration\n"
        "---\n"
        "= Architecture: Main\n",
        encoding="utf-8",
    )

    (repo / "src" / "web").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "db").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "db" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "db" / "legacy.py").write_text("def query() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "src" / "web" / "api.py").write_text(
        "from db.legacy import query\n\ndef handle() -> int:\n    return query()\n",
        encoding="utf-8",
    )

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)

    violations, shrinks = evaluate_import_boundaries(eidos_dir, repo_root=repo)
    assert violations == []
    assert len(shrinks) == 1
    assert shrinks[0]["source"] == "CNT-WEB"
    assert shrinks[0]["target"] == "CMP-DB-LEGACY"
    assert shrinks[0]["observed_imports"] == 1
    assert shrinks[0]["suggested_max_imports"] == 1
    assert shrinks[0]["action"] == "lower max_imports to 1"

    # Shared (CMP-WEB-API, CNT-DB) ratchet across both CMP-WEB-API.deny and CNT-WEB.deny must count ALL 3 imports
    (eidos_dir / "architecture" / "components" / "db-other.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DB-OTHER\n"
        "title: DB Other\n"
        "container: CNT-DB\n"
        "status: active\n"
        "source_path:\n"
        "  - src/db/other.py\n"
        "  - src/db/extra.py\n"
        "---\n"
        "= Component: DB Other\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "web-api.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-WEB-API\n"
        "title: Web API\n"
        "container: CNT-WEB\n"
        "status: active\n"
        "source_path: src/web/api.py\n"
        "import_boundary:\n"
        "  deny:\n"
        "    - CMP-DB-LEGACY\n"
        "---\n"
        "= Component: Web API\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "arch.adoc").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-MAIN\n"
        "title: Main Architecture\n"
        "status: active\n"
        "import_boundaries:\n"
        "  ratchet_baseline:\n"
        "    - source: CMP-WEB-API\n"
        "      target: CNT-DB\n"
        "      max_imports: 2\n"
        "      reason: Shared CMP->CNT ceiling\n"
        "---\n"
        "= Architecture: Main\n",
        encoding="utf-8",
    )
    (repo / "src" / "db" / "other.py").write_text("def other_a() -> int:\n    return 2\n", encoding="utf-8")
    (repo / "src" / "db" / "extra.py").write_text("def extra_b() -> int:\n    return 3\n", encoding="utf-8")
    (repo / "src" / "web" / "api.py").write_text(
        "from db.legacy import query\nfrom db.other import other_a\nfrom db.extra import extra_b\n\ndef handle() -> int:\n    return query() + other_a() + extra_b()\n",
        encoding="utf-8",
    )
    idx.sync(force=True)
    violations2, shrinks2 = evaluate_import_boundaries(eidos_dir, repo_root=repo)
    assert len(violations2) == 1
    assert violations2[0]["source"] == "CMP-WEB-API"
    assert violations2[0]["target"] == "CNT-DB"
    assert violations2[0]["observed_imports"] == 3
    assert violations2[0]["max_imports"] == 2
    assert shrinks2 == []


def test_s2_s8_delta_verifier_deprecate_missing_and_body_triple_dash(tmp_path: Path) -> None:
    """S2 & S8: operation: deprecate fails closed on missing targets, and expect.body handles bodies starting with ---."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    init_repository(repo, force=True)
    eidos_dir = repo / "eidos"

    cap_path = eidos_dir / "capabilities" / "demo.adoc"
    cap_path.parent.mkdir(parents=True, exist_ok=True)
    cap_path.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-DEMO\n"
        "title: Demo\n"
        "status: active\n"
        "domain: DOM-CORE\n"
        "---\n"
        "= Capability: Demo\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")

    # Modify CAP-DEMO so its body starts with '---' and has both AsciiDoc comments and '#' code lines
    cap_path.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-DEMO\n"
        "title: Demo\n"
        "status: active\n"
        "domain: DOM-CORE\n"
        "---\n"
        "---\n"
        "= Capability: Demo\n"
        "// commented out needle\n"
        "```python\n"
        "# keep_hash_inside_code\n"
        "```\n",
        encoding="utf-8",
    )

    # S2: deprecate on a nonexistent target MUST fail with MISSING (never ABSENT_AS_EXPECTED)
    delta_dep = eidos_dir / "deltas" / "dlt-2026-001-dep.adoc"
    delta_dep.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-DEP\n"
        "title: Deprecate nonexistent\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test deprecate missing target\n"
        "mutations:\n"
        "  - target: CAP-TYPO-DOES-NOT-EXIST\n"
        "    operation: deprecate\n"
        "    details: Should fail missing\n"
        "---\n"
        "= Delta: Deprecate nonexistent\n",
        encoding="utf-8",
    )
    ok_dep, _msg_dep, rep_dep = verify_delta_mutations(eidos_dir, str(delta_dep), git_repo_root=repo)
    assert ok_dep is False
    assert rep_dep is not None
    assert rep_dep.mutations[0].status == "MISSING"

    # S8: body starting with '---' must strip AsciiDoc '//' comments and preserve '#' lines inside code blocks
    delta_body = eidos_dir / "deltas" / "dlt-2026-002-body.adoc"
    delta_body.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002-BODY\n"
        "title: Verify triple-dash body\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test body starting with ---\n"
        "mutations:\n"
        "  - target: CAP-DEMO\n"
        "    operation: modify\n"
        "    details: Check body expect\n"
        "    expect:\n"
        "      body:\n"
        "        contains: '# keep_hash_inside_code'\n"
        "        not_contains: 'commented out needle'\n"
        "---\n"
        "= Delta: Verify triple-dash body\n",
        encoding="utf-8",
    )
    ok_body, _msg_body, rep_body = verify_delta_mutations(eidos_dir, str(delta_body), git_repo_root=repo)
    assert ok_body is True
    assert rep_body is not None


def test_s3_s11_delta_and_system_schema_hardening(tmp_path: Path) -> None:
    """S3 & S11: delta.schema.yaml allows null/list on expect.frontmatter; system.schema.yaml blocks unsafe manifest paths."""
    validator = SpecValidator()

    # S3: null and list[str] on typed expect.frontmatter keys pass schema validation
    delta_file = tmp_path / "dlt-2026-099-schema.adoc"
    delta_file.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-099-SCHEMA\n"
        "title: Schema parity test\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Verify null and list frontmatter expectations\n"
        "mutations:\n"
        "  - target: POL-DEMO\n"
        "    operation: modify\n"
        "    details: Test typed frontmatter expect\n"
        "    expect:\n"
        "      frontmatter:\n"
        "        rule:\n"
        "          - must enforce\n"
        "          - containment\n"
        "        category: null\n"
        "        severity: null\n"
        "        status:\n"
        "          - active\n"
        "        version: null\n"
        "        source_path: null\n"
        "        test_binding:\n"
        "          - tests/test_demo.py::test_parity\n"
        "---\n"
        "= Delta: Schema parity test\n",
        encoding="utf-8",
    )
    delta_doc = parse_spec_file(delta_file)
    assert validator.validate_document(delta_doc, check_mermaid=False) == []

    # S11: system.schema.yaml rejects Windows drive paths, backslash traversal, leading spaces, and newlines
    for bad_manifest in (
        "..\\..\\secret.json",
        "C:\\secret.json",
        "tokens.json\nevil",
        "tokens.json\n",
        "  /etc/passwd",
        "  C:\\secret.json",
    ):
        ds_file = tmp_path / "ds-bad.adoc"
        ds_file.write_text(
            "---\n"
            "type: design/system\n"
            "id: DS-BAD\n"
            "title: Bad DS\n"
            "status: draft\n"
            "tokens:\n"
            "  spec_format: w3c_design_tokens\n"
            f"  manifest: {json.dumps(bad_manifest)}\n"
            "---\n"
            "= Design System: Bad DS\n",
            encoding="utf-8",
        )
        ds_doc = parse_spec_file(ds_file)
        errs = validator.validate_document(ds_doc, check_mermaid=False)
        assert errs, f"Expected schema error for unsafe tokens.manifest={bad_manifest!r}"


def test_s4_s5_polyglot_test_bindings_rust_mod_ts_describe_colons_and_pytest_params(tmp_path: Path) -> None:
    """S4 & S5: Rust mod_item, TS describe::it, :: in titles, and pytest [...] parametrize bindings validate cleanly."""
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)

    # S4: Rust nested mod_item
    rs_file = repo / "tests" / "lib_test.rs"
    rs_file.write_text(
        "mod tests {\n    mod nested {\n        #[test]\n        fn it_works() { assert!(true); }\n    }\n}\n",
        encoding="utf-8",
    )
    rs_spans = {name for name, *_ in iter_test_function_spans(rs_file)}
    assert "tests::nested::it_works" in rs_spans
    assert check_test_symbol_exists(rs_file, ["tests", "nested", "it_works"]) is True
    assert check_test_symbol_exists(rs_file, ["nested", "it_works"]) is True

    # S5: TS describe::it and embedded " :: " in title
    ts_file = repo / "tests" / "parser.test.ts"
    ts_file.write_text(
        "describe('Parser Suite', () => {\n"
        "  it('parses A :: B cleanly', () => {\n"
        "    expect(true).toBe(true);\n"
        "  });\n"
        "});\n",
        encoding="utf-8",
    )
    ts_spans_bare = {name for name, *_ in iter_test_function_spans(ts_file)}
    assert ts_spans_bare == {"parses A :: B cleanly"}
    ts_spans = {name for name, *_ in iter_test_function_spans(ts_file, include_ts_suite_prefix=True)}
    assert "Parser Suite::parses A :: B cleanly" in ts_spans
    assert "parses A :: B cleanly" in ts_spans
    assert check_test_symbol_exists(ts_file, ["Parser Suite", "parses A :: B cleanly"]) is True
    assert check_test_symbol_exists(ts_file, ["Wrong Suite", "parses A :: B cleanly"]) is False

    # S5: Python pytest parametrize [...] suffix
    py_file = repo / "tests" / "test_param.py"
    py_file.write_text(
        "class TestSuite:\n    def test_case(self, x):\n        assert x\n\ndef test_top(x):\n    assert x\n",
        encoding="utf-8",
    )
    assert check_test_symbol_exists(py_file, ["test_top[case-1]"]) is True
    assert check_test_symbol_exists(py_file, ["TestSuite", "test_case[a-b]"]) is True
    assert matches_bound_test_symbol("TestSuite::test_case", "TestSuite::test_case[a-b]", "test_param.py") is True

    # Validate end-to-end through validate_test_bindings (preserving " :: " inside test titles!)
    inv_rs = "-".join(("INV", "TEST", "RUST", "MOD"))
    inv_ts_suite = "-".join(("INV", "TEST", "TS", "SUITE"))
    inv_ts_plain = "-".join(("INV", "TEST", "TS", "COLON"))
    inv_py_param = "-".join(("INV", "TEST", "PY", "PARAM"))
    spec_path = repo / "eidos" / "architecture" / "components" / "sample.adoc"
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_doc = SpecDocument(
        file_path=spec_path,
        frontmatter={
            "type": "tech/component",
            "id": "CMP-SAMPLE",
            "title": "Sample",
            "container": "CNT-SAMPLE",
            "status": "active",
            "invariants": [
                {"id": inv_rs, "rule": "Rust mod", "test_binding": "tests/lib_test.rs::tests::nested::it_works"},
                {
                    "id": inv_ts_suite,
                    "rule": "TS suite",
                    "test_binding": "tests/parser.test.ts::Parser Suite::parses A :: B cleanly",
                },
                {
                    "id": inv_ts_plain,
                    "rule": "TS colon title",
                    "test_binding": "tests/parser.test.ts::parses A :: B cleanly",
                },
                {
                    "id": inv_py_param,
                    "rule": "Pytest param",
                    "test_binding": "tests/test_param.py::TestSuite::test_case[a-b]",
                },
            ],
        },
        body="= Sample\n",
        doc_type="tech/component",
        doc_id="CMP-SAMPLE",
    )
    report = ValidationReport(documents=[spec_doc])
    validate_test_bindings(report, repo, repo / "eidos", has_test_tree=True)
    assert report.broken_references == []


def test_s6_s7_design_validation_dtcg_null_root_value_and_active_client(tmp_path: Path) -> None:
    """S6 & S7: Reject $value: null and root $value without short-circuiting, and require active CLT-* for active SCR-*."""
    repo = tmp_path / "repo"
    init_repository(repo, force=True)
    eidos_dir = repo / "eidos"

    tokens_path = eidos_dir / "design" / "systems" / "tokens.json"
    tokens_path.parent.mkdir(parents=True, exist_ok=True)
    tokens_path.write_text(
        json.dumps(
            {
                "$value": "#000000",
                "color": {
                    "primary": {"$type": "color", "$value": None},
                    "broken": {"$type": "not_a_real_dtcg_type", "$value": "#fff"},
                },
            }
        ),
        encoding="utf-8",
    )
    (eidos_dir / "design" / "systems" / "ds-app.adoc").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-APP\n"
        "title: App DS\n"
        "status: active\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "= Design System: App DS\n",
        encoding="utf-8",
    )

    # S7: Retired design/client claiming active design/screen MUST NOT satisfy INV-DESIGN-SCREEN-CLIENT-OWNERSHIP
    clt_dir = eidos_dir / "design" / "clients" / "web"
    (clt_dir / "screens").mkdir(parents=True, exist_ok=True)
    (clt_dir / "client.adoc").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "status: retired\n"
        "client_type: web_spa\n"
        "design_system: DS-APP\n"
        "screens:\n"
        "  - SCR-HOME\n"
        "---\n"
        "= Client: Web\n",
        encoding="utf-8",
    )
    (clt_dir / "screens" / "home.adoc").write_text(
        "---\ntype: design/screen\nid: SCR-HOME\ntitle: Home\nstatus: active\nroute: /\n---\n= Screen: Home\n",
        encoding="utf-8",
    )

    report = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    broken = "\n".join(report.broken_references)
    assert "root object must not declare '$value'" in broken
    assert "has null '$value'" in broken
    assert "unsupported $type 'not_a_real_dtcg_type'" in broken
    assert "SCR-HOME" in broken and "INV-DESIGN-SCREEN-CLIENT-OWNERSHIP" in broken


def test_s9_audit_polyglot_tombstone_comment_prefixes(tmp_path: Path) -> None:
    """S9: AuditEngine recognizes //, /*, --, <!--, and # inline eidos:tombstone / eidos:allow-retired comments."""
    engine = AuditEngine(repo_root=tmp_path, eidos_dir=tmp_path / "eidos")
    for line in (
        "const x = OLD_TOKEN; // eidos:tombstone legacy compat",
        "/* eidos:allow-retired */ const y = OLD_TOKEN;",
        "-- eidos:tombstone SQL view",
        "<!-- eidos:allow-retired --> OLD_TOKEN",
        "# eidos:tombstone python note",
    ):
        finding = engine._classify_occurrence(
            rel_path=Path("src/app.ts"),
            line_number=10,
            line_text=line,
            matched_term="OLD_TOKEN",
            delta_rel=None,
            allowed_reasons=[],
            prev_line="",
            doc_type="code/source",
        )
        assert finding.classification == "tombstone_exempt", f"Failed for {line!r}"
        assert finding.is_approved is True


def test_s10_initializer_polyglot_markers_named_eidos(tmp_path: Path) -> None:
    """S10: Non-Git polyglot project roots named 'eidos' create specs inside eidos/eidos rather than parent dir."""
    for idx_i, marker in enumerate(("pom.xml", "build.gradle.kts", "Gemfile", "App.csproj", "mix.exs")):
        parent = tmp_path / f"case_{idx_i}"
        proj = parent / "eidos"
        proj.mkdir(parents=True)
        (proj / marker).write_text("marker", encoding="utf-8")

        ok, _msg, _created = init_repository(proj, title="Demo", force=True, ci="github")
        assert ok is True
        assert (proj / "eidos" / "system.adoc").is_file()
        assert (proj / ".github" / "workflows" / "eidos-drift.yml").is_file()
        assert not (parent / ".github").exists()


def test_bonus_changelog_diff_relative_isolation(tmp_path: Path) -> None:
    """Bonus: ChangelogGenerator passes -c diff.relative=false on git log and git diff in monorepo subprojects."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    sub = repo / "packages" / "app"
    sub.mkdir(parents=True)
    init_repository(sub, title="App", force=True)
    eidos_dir = sub / "eidos"

    committed_delta = eidos_dir / "deltas" / "dlt-2026-001-released.adoc"
    committed_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-RELEASED\n"
        "title: Released change\n"
        "status: applied\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Test git log diff.relative isolation\n"
        "mutations:\n"
        "  - target: SYS-APP\n"
        "    operation: modify\n"
        "    details: Released\n"
        "---\n"
        "= Delta: Released change\n",
        encoding="utf-8",
    )
    dirty_delta = eidos_dir / "deltas" / "dlt-2026-002-dirty.adoc"
    dirty_delta.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002-DIRTY\n"
        "title: Unreleased dirty change\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Test git diff diff.relative isolation\n"
        "mutations:\n"
        "  - target: SYS-APP\n"
        "    operation: modify\n"
        "    details: Dirty\n"
        "---\n"
        "= Delta: Unreleased dirty change\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "release 1.0.0")
    _git(repo, "tag", "v1.0.0")
    _git(repo, "config", "diff.relative", "true")

    # Transition dirty_delta to applied in uncommitted working tree
    dirty_delta.write_text(
        dirty_delta.read_text(encoding="utf-8").replace("status: proposed", "status: applied"),
        encoding="utf-8",
    )
    md = ChangelogGenerator(repo_root=sub, eidos_dir=eidos_dir).generate_changelog(include_unreleased=True)
    assert "## [1.0.0]" in md
    assert "DLT-2026-001-RELEASED" in md
    assert "## [Unreleased]" in md
    assert "DLT-2026-002-DIRTY" in md
    # Verify DLT-2026-001-RELEASED was attributed to [1.0.0], NOT stalled in [Unreleased]
    unrel_section, rel_section = md.split("## [1.0.0]", 1)
    assert "DLT-2026-002-DIRTY" in unrel_section
    assert "DLT-2026-001-RELEASED" in rel_section


def test_inv_delta_bindings_boundary_and_schema_parity(tmp_path: Path) -> None:
    """Verify INV-DELTA-BINDINGS-BOUNDARY-AND-SCHEMA-PARITY end-to-end across Track 3C invariants."""

    def _sub(name: str) -> Path:
        d = tmp_path / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    test_s1_boundary_validator_mixed_cnt_cmp_ratchets_and_shrink_counts(_sub("s1"))
    test_s2_s8_delta_verifier_deprecate_missing_and_body_triple_dash(_sub("s2_s8"))
    test_s3_s11_delta_and_system_schema_hardening(_sub("s3_s11"))
    test_s4_s5_polyglot_test_bindings_rust_mod_ts_describe_colons_and_pytest_params(_sub("s4_s5"))
    test_s6_s7_design_validation_dtcg_null_root_value_and_active_client(_sub("s6_s7"))
    test_s9_audit_polyglot_tombstone_comment_prefixes(_sub("s9"))
    test_s10_initializer_polyglot_markers_named_eidos(_sub("s10"))
    test_bonus_changelog_diff_relative_isolation(_sub("bonus"))
