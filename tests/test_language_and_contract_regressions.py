"""Regression tests for LanguageAdapter ecosystem, ast_diff decomposition, contract/DSL parsers, and CommonMark/delta guardrails."""

from __future__ import annotations

import ast
import importlib
import os
import sys
import time
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from eidos.core.index import ast_diff, ast_diff_members
from eidos.core.index import languages as lang_pkg
from eidos.core.index.ast import indexer as indexer_mod
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.languages import (
    CapabilityTier,
    ImportKind,
    LanguageAdapter,
    LanguageAdapterSpec,
    LanguageCapabilities,
    clean_member_text,
    get_language_adapter,
    get_language_adapter_by_name,
    list_language_adapters,
    normalize_extension,
    parse_tree_root,
    summarize_language_capabilities,
)
from eidos.core.index.languages import base as lang_base
from eidos.core.index.languages import dotnet as dotnet_lang
from eidos.core.index.languages import go as go_lang
from eidos.core.index.languages import iac as iac_lang
from eidos.core.index.languages import js_ts as js_ts_lang
from eidos.core.index.languages import jvm as jvm_lang
from eidos.core.index.languages import php as php_lang
from eidos.core.index.languages import python as python_lang
from eidos.core.index.languages import registry as lang_registry
from eidos.core.index.languages import ruby as ruby_lang
from eidos.core.index.languages import rust as rust_lang
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.delta_expectations import _evaluate_declarative_postcondition
from eidos.core.lifecycle.delta_verifier import verify_delta_mutations
from eidos.core.lifecycle.memory import add_memory
from eidos.core.lifecycle.memory.format import sanitize_memory_markdown_body
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.contracts.cli import verify_cli_contract_commands
from eidos.core.spec.contracts.dsl_parsers import parse_sql_ddl_declarations
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    iter_markdown_section_rows,
    split_markdown_table_cells,
    verify_avro_contract,
    verify_sql_ddl_contract,
)
from eidos.core.spec.contracts.source_cli import (
    _parse_graphql_file_checked,
    _parse_proto_file_checked,
    _validate_sql_ddl_file,
    verify_polyglot_cli_contract,
)
from eidos.core.spec.contracts.source_parity import verify_websocket_contract
from eidos.core.spec.contracts.source_rpc import (
    _extract_trpc_file_procedures_ast,
    verify_mcp_contract,
    verify_trpc_contract,
)
from eidos.core.spec.contracts.sql_lexer import tokenize_sql
from eidos.core.spec.markdown_blocks import (
    is_matching_fence_close,
    neutralize_inline_tilde_spans,
)
from eidos.core.spec.mermaid_validator import extract_mermaid_blocks
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.parser import (
    scan_markdown_h2_sections,
    strip_markdown_comments,
    strip_markdown_fenced_blocks,
)
from eidos.core.spec.surface_validator import PublicSurfaceValidator
from eidos.core.spec.validator import SpecValidator
from tests._helpers import find_import_cycle, make_contract_doc, write_text

REPO_ROOT = Path(__file__).resolve().parent.parent
LANGUAGES_DIR = REPO_ROOT / "src/eidos/core/index/languages"
EXPECTED_ADAPTER_NAMES = ("dotnet", "go", "iac", "js_ts", "jvm", "php", "python", "ruby", "rust")
EXPECTED_CAPABILITY_KEYS = (
    "ast_symbols",
    "visibility",
    "structural_members",
    "import_resolution",
    "barrel_consumers",
    "same_package_consumers",
    "test_spans",
    "public_surface",
    "http_topology",
    "unresolved_import_diagnostics",
)


def _collect_resolved_eidos_imports(py_file: Path, module_name: str) -> set[str]:
    """Collect absolute and relative `eidos.*` imports resolved relative to `module_name`."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    pkg_parts = module_name.split(".") if py_file.name == "__init__.py" else module_name.split(".")[:-1]
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("eidos."):
                    imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                mod = ".".join([*base, node.module]) if node.module else ".".join(base)
            else:
                mod = node.module or ""
            if mod.startswith("eidos."):
                imported.add(mod)
                for alias in node.names:
                    if alias.name != "*":
                        imported.add(f"{mod}.{alias.name}")
    return imported


# =============================================================================
# 1. LanguageAdapter Registry, Extension Resolution, Structural Members & ast_diff
# =============================================================================


def test_all_nine_language_adapters_registered_and_protocol_compliant() -> None:
    """All 9 cohesive ecosystem adapters are registered, frozen, disjoint in extensions, and satisfy LanguageAdapter."""
    adapters = list_language_adapters()
    assert tuple(a.name for a in adapters) == EXPECTED_ADAPTER_NAMES

    seen_extensions: dict[str, str] = {}
    for adapter in adapters:
        assert isinstance(adapter, LanguageAdapterSpec)
        assert isinstance(adapter, LanguageAdapter)
        assert adapter.display_name
        assert adapter.extensions
        assert adapter.tier in (CapabilityTier.TIER_1_SEMANTIC, CapabilityTier.TIER_2_SYNTACTIC)

        cap_dict = adapter.capabilities.to_dict()
        assert tuple(cap_dict.keys()) == EXPECTED_CAPABILITY_KEYS
        assert all(isinstance(v, bool) for v in cap_dict.values())
        assert adapter.capabilities.enabled_names() == tuple(k for k, v in cap_dict.items() if v)

        # Frozen immutability checks
        adapter_mut: Any = adapter
        caps_mut: Any = adapter.capabilities
        with pytest.raises(FrozenInstanceError):
            adapter_mut.name = "mutated"
        with pytest.raises(FrozenInstanceError):
            caps_mut.ast_symbols = False

        for ext in adapter.extensions:
            assert ext.startswith(".") and ext == ext.lower()
            assert ext not in seen_extensions, f"Duplicate ext {ext} in {adapter.name} and {seen_extensions[ext]}"
            seen_extensions[ext] = adapter.name

        assert get_language_adapter_by_name(adapter.name) is adapter
        assert get_language_adapter_by_name(f"  {adapter.name.upper()}  ") is adapter

    assert get_language_adapter_by_name("") is None
    assert get_language_adapter_by_name("   ") is None
    assert get_language_adapter_by_name("cobol") is None

    # Explicit Tier 1 vs Tier 2 classification check
    tier1 = {a.name for a in adapters if a.tier is CapabilityTier.TIER_1_SEMANTIC}
    tier2 = {a.name for a in adapters if a.tier is CapabilityTier.TIER_2_SYNTACTIC}
    assert tier1 == {"python", "js_ts", "go", "rust", "jvm", "dotnet", "php"}
    assert tier2 == {"ruby", "iac"}

    # Key capability invariants across ecosystems
    assert python_lang.ADAPTER.capabilities.barrel_consumers is True
    assert js_ts_lang.ADAPTER.capabilities.barrel_consumers is True
    assert rust_lang.ADAPTER.capabilities.barrel_consumers is True
    assert go_lang.ADAPTER.capabilities.same_package_consumers is True
    assert jvm_lang.ADAPTER.capabilities.same_package_consumers is True
    assert dotnet_lang.ADAPTER.capabilities.same_package_consumers is True
    assert php_lang.ADAPTER.capabilities.same_package_consumers is True
    assert iac_lang.ADAPTER.capabilities.public_surface is False
    assert iac_lang.ADAPTER.capabilities.structural_members is False
    assert jvm_lang.ADAPTER.capabilities.unresolved_import_diagnostics is True
    assert ruby_lang.ADAPTER.capabilities.unresolved_import_diagnostics is True
    for adapter in adapters:
        assert adapter.capabilities.structural_members == (adapter.structural_member_extractor is not None)


@pytest.mark.parametrize(
    ("path_or_ext", "expected_name"),
    [
        # Direct extensions & case-insensitivity
        (".py", "python"),
        (".PY", "python"),
        ("py", "python"),
        (".ts", "js_ts"),
        (".tsx", "js_ts"),
        (".mts", "js_ts"),
        (".cts", "js_ts"),
        (".js", "js_ts"),
        (".jsx", "js_ts"),
        (".mjs", "js_ts"),
        (".cjs", "js_ts"),
        (".vue", "js_ts"),
        (".svelte", "js_ts"),
        ("VUE", "js_ts"),
        (".go", "go"),
        (".GO", "go"),
        (".rs", "rust"),
        (".java", "jvm"),
        (".kt", "jvm"),
        (".kts", "jvm"),
        (".cs", "dotnet"),
        (".php", "php"),
        (".rb", "ruby"),
        (".tf", "iac"),
        (".tofu", "iac"),
        (".hcl", "iac"),
        (".yaml", "iac"),
        (".yml", "iac"),
        # Compound & multi-dot extensions
        ("src/utils.test.mts", "js_ts"),
        (".test.mts", "js_ts"),
        ("web/Button.stories.TSX", "js_ts"),
        ("infra/prod.cluster.HCL", "iac"),
        ("deploy/k8s.prod.YAML", "iac"),
        # Dotfiles and dot-directories
        (".eslintrc.js", "js_ts"),
        (".prettierrc.yaml", "iac"),
        (".github/workflows/ci.yml", "iac"),
        (".config/scripts/tool.PY", "python"),
        (".hidden/nested/App.Svelte", "js_ts"),
        # Windows separators & Path objects
        (r"src\billing\InvoiceService.CS", "dotnet"),
        (Path("src/orders/OrderController.KT"), "jvm"),
        (Path("app/models/user.rb"), "ruby"),
        (Path("src/Billing/Tax.php"), "php"),
        (Path("crates/core/src/lib.rs"), "rust"),
        (Path("cmd/server/main.go"), "go"),
        # Negative cases (unmapped, unanalyzed, extensionless, hidden dotfiles without suffix)
        (".pyi", None),
        (".csx", None),
        (".sql", None),
        ("", None),
        ("   ", None),
        (".", None),
        ("..", None),
        ("...", None),
        ("foo.", None),
        (".gitignore", None),
        (".env", None),
        (".git/.py", None),
        ("bin/go", None),
        ("Makefile", None),
        ("src/native.cpp", None),
        ("README.md", None),
    ],
)
def test_extension_resolution_matrix(path_or_ext: str | Path, expected_name: str | None) -> None:
    """Extension resolution handles case-insensitivity, dotfiles, compound suffixes, Windows paths, and misses."""
    resolved = get_language_adapter(path_or_ext)
    if expected_name is None:
        assert resolved is None
    else:
        assert resolved is not None
        assert resolved.name == expected_name
        assert resolved.matches_extension(path_or_ext) is True


def test_normalize_extension_and_barrel_helpers() -> None:
    """Verify allow_bare_ext strict file-path mode, matches_extension, and barrel file detection."""
    assert normalize_extension("go", allow_bare_ext=True) == ".go"
    assert normalize_extension("go", allow_bare_ext=False) == ""
    assert normalize_extension(".py", allow_bare_ext=True) == ".py"
    assert normalize_extension(".py", allow_bare_ext=False) == ""
    assert normalize_extension(".eslintrc.js", allow_bare_ext=False) == ".js"
    assert normalize_extension("src/foo.test.mts", allow_bare_ext=False) == ".mts"
    assert normalize_extension("", allow_bare_ext=False) == ""

    assert python_lang.ADAPTER.is_barrel_file("pkg/__init__.py") is True
    assert python_lang.ADAPTER.is_barrel_file(r"pkg\__INIT__.PY") is True
    assert python_lang.ADAPTER.is_barrel_file("pkg/service.py") is False
    assert python_lang.ADAPTER.is_barrel_file("") is False
    assert js_ts_lang.ADAPTER.is_barrel_file("src/ui/index.mts") is True
    assert rust_lang.ADAPTER.is_barrel_file("src/lib.rs") is True
    assert rust_lang.ADAPTER.is_barrel_file("src/net/mod.rs") is True
    assert go_lang.ADAPTER.is_barrel_file("pkg/doc.go") is False

    # Bare spec with no hooks falls back cleanly
    minimal = LanguageAdapterSpec(
        name="custom",
        display_name="Custom",
        tier=CapabilityTier.TIER_2_SYNTACTIC,
        extensions=frozenset({".cst"}),
        capabilities=LanguageCapabilities(),
    )
    assert minimal.extract_structural_members("enum A {}", ".cst") == {}
    assert minimal.classify_import_specifier("foo") is ImportKind.UNKNOWN
    assert minimal.is_barrel_file("index.cst") is False
    assert minimal.matches_extension("a.cst") is True
    assert minimal.matches_extension("a.py") is False


def test_summarize_language_capabilities_deterministic_telemetry() -> None:
    """summarize_language_capabilities produces sorted, permutation-invariant telemetry ready for analysis_coverage."""
    empty = summarize_language_capabilities([])
    assert empty == {
        "languages": [],
        "detected_tiers": {},
        "tier_counts": {
            CapabilityTier.TIER_1_SEMANTIC.value: 0,
            CapabilityTier.TIER_2_SYNTACTIC.value: 0,
        },
        "total_files": 0,
        "covered_files": 0,
        "unmapped_file_count": 0,
        "unmapped_extensions": {},
    }

    paths = [
        "src/app.py",
        "src/app.py",  # duplicate normalized path deduplicated
        r"src\ui\App.TSX",
        "src/ui/Button.vue",
        "src/ui/Counter.svelte",
        ".eslintrc.js",
        "cmd/api/main.go",
        "crates/core/src/lib.rs",
        "jvm/Order.java",
        "jvm/Service.kt",
        "dotnet/Billing.cs",
        "php/Invoice.php",
        "ruby/worker.rb",
        "infra/main.tf",
        "infra/vars.hcl",
        ".github/workflows/ci.yml",
        "migrations/001_init.sql",
        "Makefile",
        "go",  # extensionless file must NOT be misclassified as Go
        ".gitignore",
        ".py",  # hidden dotfile with no extension must NOT be misclassified as Python
        "docs/readme.md",
        "native/fast.cpp",
        "",
        "   ",
    ]
    summary_fwd = summarize_language_capabilities(paths)
    summary_rev = summarize_language_capabilities(list(reversed(paths)))
    assert summary_fwd == summary_rev

    assert [lang["name"] for lang in summary_fwd["languages"]] == list(EXPECTED_ADAPTER_NAMES)
    assert summary_fwd["detected_tiers"] == {
        "dotnet": "tier1_semantic",
        "go": "tier1_semantic",
        "iac": "tier2_syntactic",
        "js_ts": "tier1_semantic",
        "jvm": "tier1_semantic",
        "php": "tier1_semantic",
        "python": "tier1_semantic",
        "ruby": "tier2_syntactic",
        "rust": "tier1_semantic",
    }
    assert summary_fwd["covered_files"] == 15
    assert summary_fwd["unmapped_file_count"] == 7
    assert summary_fwd["total_files"] == 22
    assert summary_fwd["tier_counts"] == {
        "tier1_semantic": 11,
        "tier2_syntactic": 4,
    }
    assert summary_fwd["unmapped_extensions"] == {
        "<none>": 4,
        ".cpp": 1,
        ".md": 1,
        ".sql": 1,
    }
    by_name = {entry["name"]: entry for entry in summary_fwd["languages"]}
    assert by_name["js_ts"]["file_count"] == 4
    assert by_name["js_ts"]["extensions"] == [".js", ".svelte", ".tsx", ".vue"]
    assert by_name["iac"]["file_count"] == 3
    assert by_name["iac"]["extensions"] == [".hcl", ".tf", ".yml"]
    assert by_name["iac"]["capabilities"]["structural_members"] is False
    assert by_name["jvm"]["extensions"] == [".java", ".kt"]
    assert by_name["python"]["capabilities"]["barrel_consumers"] is True


def test_ecosystem_import_classifiers_and_iac_file_kinds() -> None:
    """Exercise every import classification branch across all 9 ecosystem adapters."""
    # Python
    assert python_lang.ADAPTER.classify_import_specifier(".utils") is ImportKind.RELATIVE
    assert python_lang.ADAPTER.classify_import_specifier("..core") is ImportKind.RELATIVE
    assert python_lang.ADAPTER.classify_import_specifier("pathlib") is ImportKind.STDLIB
    assert python_lang.ADAPTER.classify_import_specifier("os.path") is ImportKind.STDLIB
    assert python_lang.ADAPTER.classify_import_specifier("fastapi.routing") is ImportKind.PACKAGE
    assert python_lang.ADAPTER.classify_import_specifier("123bad") is ImportKind.UNKNOWN
    assert python_lang.ADAPTER.classify_import_specifier("") is ImportKind.UNKNOWN
    assert python_lang.classify_python_import_specifier("   ") is ImportKind.UNKNOWN

    # JS/TS
    assert js_ts_lang.ADAPTER.classify_import_specifier("./helper") is ImportKind.RELATIVE
    assert js_ts_lang.ADAPTER.classify_import_specifier("../shared?raw#top") is ImportKind.RELATIVE
    assert js_ts_lang.ADAPTER.classify_import_specifier(".") is ImportKind.RELATIVE
    assert js_ts_lang.ADAPTER.classify_import_specifier("node:fs/promises") is ImportKind.STDLIB
    assert js_ts_lang.ADAPTER.classify_import_specifier("bun:test") is ImportKind.STDLIB
    assert js_ts_lang.ADAPTER.classify_import_specifier("virtual:pwa-register") is ImportKind.VIRTUAL
    assert js_ts_lang.ADAPTER.classify_import_specifier("$app/navigation") is ImportKind.VIRTUAL
    assert js_ts_lang.ADAPTER.classify_import_specifier("#imports") is ImportKind.VIRTUAL
    assert js_ts_lang.ADAPTER.classify_import_specifier("https://esm.sh/react") is ImportKind.EXTERNAL
    assert js_ts_lang.ADAPTER.classify_import_specifier("@/components/Button") is ImportKind.ALIAS
    assert js_ts_lang.ADAPTER.classify_import_specifier("#utils/date") is ImportKind.ALIAS
    assert js_ts_lang.ADAPTER.classify_import_specifier("react") is ImportKind.PACKAGE
    assert js_ts_lang.ADAPTER.classify_import_specifier("?raw") is ImportKind.UNKNOWN

    # Go
    assert go_lang.ADAPTER.classify_import_specifier("./local") is ImportKind.RELATIVE
    assert go_lang.ADAPTER.classify_import_specifier("fmt") is ImportKind.STDLIB
    assert go_lang.ADAPTER.classify_import_specifier('"net/http"') is ImportKind.STDLIB
    assert go_lang.ADAPTER.classify_import_specifier("github.com/acme/service/pkg") is ImportKind.PACKAGE
    assert go_lang.ADAPTER.classify_import_specifier('""') is ImportKind.UNKNOWN

    # Rust
    assert rust_lang.ADAPTER.classify_import_specifier("crate::index::graph") is ImportKind.RELATIVE
    assert rust_lang.ADAPTER.classify_import_specifier("super::utils") is ImportKind.RELATIVE
    assert rust_lang.ADAPTER.classify_import_specifier("self::inner") is ImportKind.RELATIVE
    assert rust_lang.ADAPTER.classify_import_specifier("std::collections::HashMap") is ImportKind.STDLIB
    assert rust_lang.ADAPTER.classify_import_specifier("::core::fmt") is ImportKind.STDLIB
    assert rust_lang.ADAPTER.classify_import_specifier("serde::Serialize") is ImportKind.PACKAGE
    assert rust_lang.ADAPTER.classify_import_specifier("::") is ImportKind.UNKNOWN
    assert rust_lang.ADAPTER.classify_import_specifier("123::bad") is ImportKind.UNKNOWN

    # JVM
    assert jvm_lang.ADAPTER.classify_import_specifier("java.util.List") is ImportKind.STDLIB
    assert jvm_lang.ADAPTER.classify_import_specifier("static java.lang.Math.max") is ImportKind.STDLIB
    assert jvm_lang.ADAPTER.classify_import_specifier("kotlin.collections.Map") is ImportKind.STDLIB
    assert jvm_lang.ADAPTER.classify_import_specifier("com.acme.orders.Order") is ImportKind.PACKAGE
    assert jvm_lang.ADAPTER.classify_import_specifier("static ") is ImportKind.UNKNOWN
    assert jvm_lang.ADAPTER.classify_import_specifier("123.bad") is ImportKind.UNKNOWN

    # .NET
    assert dotnet_lang.ADAPTER.classify_import_specifier("System") is ImportKind.STDLIB
    assert dotnet_lang.ADAPTER.classify_import_specifier("System.Collections.Generic") is ImportKind.STDLIB
    assert dotnet_lang.ADAPTER.classify_import_specifier("global::System.Text") is ImportKind.STDLIB
    assert dotnet_lang.ADAPTER.classify_import_specifier("static Microsoft.CSharp.RuntimeBinder") is ImportKind.STDLIB
    assert dotnet_lang.ADAPTER.classify_import_specifier("Acme.Billing.Invoice") is ImportKind.PACKAGE
    assert dotnet_lang.ADAPTER.classify_import_specifier("global::") is ImportKind.UNKNOWN
    assert dotnet_lang.ADAPTER.classify_import_specifier("123.Bad") is ImportKind.UNKNOWN

    # PHP
    assert php_lang.ADAPTER.classify_import_specifier("./helpers.php") is ImportKind.RELATIVE
    assert php_lang.ADAPTER.classify_import_specifier("__DIR__ . '/boot.php'") is ImportKind.RELATIVE
    assert php_lang.ADAPTER.classify_import_specifier("util.php") is ImportKind.RELATIVE
    assert php_lang.ADAPTER.classify_import_specifier(r"\DateTimeImmutable") is ImportKind.STDLIB
    assert php_lang.ADAPTER.classify_import_specifier(r"App\Billing\Invoice") is ImportKind.PACKAGE
    assert php_lang.ADAPTER.classify_import_specifier("\\") is ImportKind.UNKNOWN
    assert php_lang.ADAPTER.classify_import_specifier(r"123\Bad") is ImportKind.UNKNOWN
    assert php_lang.classify_php_import_specifier('""') is ImportKind.UNKNOWN

    # Ruby
    assert ruby_lang.ADAPTER.classify_import_specifier("./helper") is ImportKind.RELATIVE
    assert ruby_lang.ADAPTER.classify_import_specifier("require_relative:boot") is ImportKind.RELATIVE
    assert ruby_lang.ADAPTER.classify_import_specifier("json") is ImportKind.STDLIB
    assert ruby_lang.ADAPTER.classify_import_specifier("net/http") is ImportKind.STDLIB
    assert ruby_lang.ADAPTER.classify_import_specifier("active_support") is ImportKind.PACKAGE
    assert ruby_lang.classify_ruby_import_specifier("''") is ImportKind.UNKNOWN

    # IaC
    assert iac_lang.ADAPTER.classify_import_specifier("./modules/vpc") is ImportKind.RELATIVE
    assert iac_lang.ADAPTER.classify_import_specifier("git::https://example.com/mod.git") is ImportKind.EXTERNAL
    assert iac_lang.ADAPTER.classify_import_specifier("terraform-aws-modules/vpc/aws") is ImportKind.PACKAGE
    assert iac_lang.ADAPTER.classify_import_specifier("local_only") is ImportKind.UNKNOWN
    assert iac_lang.classify_iac_import_specifier('""') is ImportKind.UNKNOWN
    assert iac_lang.classify_iac_file_kind("main.tf") == "hcl"
    assert iac_lang.classify_iac_file_kind("vars.tofu") == "hcl"
    assert iac_lang.classify_iac_file_kind("deploy.yaml") == "yaml"
    assert iac_lang.classify_iac_file_kind("schema.sql") == "sql"
    assert iac_lang.classify_iac_file_kind("config.json") == "unknown"


def test_structural_member_extractors_and_parse_error_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise all structural member extractors, wrong-suffix guards, comment cleaning, and parse error fallbacks."""
    # Python: Enum, TypedDict, NamedTuple, dataclass, nested ignored, private ignored
    py_src = (
        "from dataclasses import dataclass\n"
        "from enum import Enum\n"
        "from typing import TypedDict\n"
        "class Status(Enum):\n"
        "    OPEN = 'open'  # active state\n"
        "    _HIDDEN = 'x'\n"
        "class Payload(TypedDict):\n"
        "    id: str\n"
        "    def helper(self): pass\n"
        "    class Nested(Enum):\n"
        "        A = 1\n"
        "@dataclass(frozen=True)\n"
        "class Record:\n"
        "    count: int = 0\n"
        "    untyped = 1\n"
        "class Plain:\n"
        "    x: int = 1\n"
    )
    py_members = ast_diff._extract_structural_member_summaries(py_src, ".py")
    assert py_members[("class", "", "Status")] == "OPEN = 'open'"
    assert py_members[("class", "", "Payload")] == "id: str"
    assert py_members[("class", "", "Record")] == "count: int = 0"
    assert ("class", "", "Nested") not in py_members
    assert ("class", "", "Plain") not in py_members
    assert python_lang.extract_python_structural_members(py_src, ".js") == {}

    # JS/TS + Vue SFC
    ts_src = (
        "export namespace Billing {\n"
        "  export enum Mode { FAST = 1, /* slow */ SLOW = 2 }\n"
        "  export abstract class Engine {\n"
        "    readonly id: string = 'x';\n"
        "    private secret: string = 'y';\n"
        "    _internal: number = 1;\n"
        "    #priv: number = 2;\n"
        "  }\n"
        "}\n"
    )
    ts_members = ast_diff._extract_structural_member_summaries(ts_src, ".ts")
    assert ts_members[("enum", "Billing", "Mode")] == "FAST = 1; SLOW = 2"
    assert ts_members[("class", "Billing", "Engine")] == "readonly id: string"
    vue_src = '<template><div/></template>\n<script lang="ts">\nexport enum View { LIST, GRID }\n</script>\n'
    assert ast_diff._extract_structural_member_summaries(vue_src, ".vue") == {("enum", "", "View"): "LIST; GRID"}
    assert js_ts_lang.extract_js_ts_structural_members(ts_src, ".js") == {}

    # Go
    go_src = (
        "package billing\n"
        "type Alias int\n"
        "type Invoice struct {\n"
        '    ID string `json:"id"` // id field\n'
        "    secret int\n"
        "    *BaseModel\n"
        "    unexportedBase\n"
        "}\n"
    )
    assert ast_diff._extract_structural_member_summaries(go_src, ".go") == {
        ("struct", "", "Invoice"): 'ID string `json:"id"`; *BaseModel'
    }
    assert go_lang.extract_go_structural_members(go_src, ".rs") == {}

    # Rust: enum, named struct, tuple struct
    rs_src = (
        "pub enum Color { Red, Green(u8) }\n"
        "pub struct Point { pub x: i32, pub(crate) y: i32, z: i32 }\n"
        "pub struct Pair(#[doc = 'a'] pub u32, u32, /* c */ pub(super) String);\n"
    )
    rs_members = ast_diff._extract_structural_member_summaries(rs_src, ".rs")
    assert rs_members[("enum", "", "Color")] == "Red; Green(u8)"
    assert rs_members[("struct", "", "Point")] == "pub x: i32; pub(crate) y: i32"
    assert rs_members[("struct", "", "Pair")] == "0: pub u32; 2: pub(super) String"
    assert rust_lang.extract_rust_structural_members(rs_src, ".go") == {}

    # JVM (.java vs .kt)
    java_src = 'public enum Role { ADMIN("all"), GUEST; }\n'
    assert ast_diff._extract_structural_member_summaries(java_src, ".java") == {
        ("enum", "", "Role"): 'ADMIN("all"); GUEST'
    }
    assert jvm_lang.extract_jvm_structural_members(java_src, ".kt") == {}

    # .NET (.cs analyzed; .csx unanalyzed)
    cs_src = "public enum Tier { Free = 0, Pro = 1 }\n"
    assert ast_diff._extract_structural_member_summaries(cs_src, ".cs") == {("enum", "", "Tier"): "Free = 0; Pro = 1"}
    assert ast_diff._extract_structural_member_summaries(cs_src, ".csx") == {}
    assert dotnet_lang.extract_dotnet_structural_members(cs_src, ".java") == {}

    # Unsupported / empty / unmapped extensions
    assert ast_diff._extract_structural_member_summaries("enum X {}", ".php") == {}
    assert ast_diff._extract_structural_member_summaries("int x;", ".c") == {}
    assert ast_diff._extract_structural_member_summaries("", ".py") == {}
    assert clean_member_text("a: int  # cmt", ".py") == "a: int"
    assert clean_member_text("a: int  /* cmt */", ".ts") == "a: int"

    # Fail-closed parse error path in parse_tree_root across all 6 structural extractors
    def _boom(_src: str, _lang: str) -> object:
        raise RuntimeError("simulated parser failure")

    monkeypatch.setattr(lang_base, "parse_sg_root", _boom)
    assert parse_tree_root("class A: pass", "python") is None
    assert python_lang.extract_python_structural_members(py_src, ".py") == {}
    assert js_ts_lang.extract_js_ts_structural_members(ts_src, ".ts") == {}
    assert go_lang.extract_go_structural_members(go_src, ".go") == {}
    assert rust_lang.extract_rust_structural_members(rs_src, ".rs") == {}
    assert jvm_lang.extract_jvm_structural_members(java_src, ".java") == {}
    assert dotnet_lang.extract_dotnet_structural_members(cs_src, ".cs") == {}


def test_ast_diff_facade_parity_loc_caps_acyclic_dag_and_boundaries() -> None:
    """Verify LOC caps (< 800 on languages/*, < 1,200 on ast_diff*), facade parity, acyclic DAG, and import boundaries."""
    # 1. Strict LOC caps
    lang_files = sorted(LANGUAGES_DIR.glob("*.py"))
    assert len(lang_files) == 12  # __init__, base, registry, + 9 ecosystems
    for lf in lang_files:
        loc = len(lf.read_text(encoding="utf-8").splitlines())
        assert loc < 800, f"{lf.name} has {loc} LOC (must be < 800)"

    for rel_path in ("src/eidos/core/index/ast_diff.py", "src/eidos/core/index/ast_diff_members.py"):
        loc = len((REPO_ROOT / rel_path).read_text(encoding="utf-8").splitlines())
        assert loc < 1200, f"{rel_path} has {loc} LOC (must be < 1200)"

    # 2. Facade identity parity: every public and moved private symbol on ast_diff_members is re-exported identically on ast_diff
    moved_private_exports = (
        "_AT_TOKEN_BLOCK_RE",
        "_CSS_COMMENT_RE",
        "_CSS_CUSTOM_PROP_DECL_RE",
        "_PREPROC_VAR_DECL_RE",
        "_PY_DATACLASS_DECO_RE",
        "_PY_ENUM_BASE_NAMES",
        "_PY_FIELD_BASE_NAMES",
        "_ROUTE_RE",
        "_SVELTE_PROP_RE",
        "_VUE_PROPS_START_RE",
        "_balanced_block",
        "_clean_member_text",
        "_extract_css_custom_props",
        "_extract_preproc_vars",
        "_extract_structural_member_summaries",
        "_extract_style_tokens",
        "_extract_ui_contract",
        "_extract_vue_define_props",
        "_normalize_ws",
        "_parse_diff_root",
        "_scan_style_value",
        "_strip_css_and_preproc_comments",
        "_strip_html_and_script_comments",
    )
    assert all(not sym.startswith("_") for sym in ast_diff_members.__all__)
    for sym in (*ast_diff_members.__all__, *moved_private_exports):
        assert hasattr(ast_diff, sym), f"ast_diff missing re-export {sym}"
        assert getattr(ast_diff, sym) is getattr(ast_diff_members, sym), f"ast_diff.{sym} identity mismatch"

    # Every lazy indexer re-export resolves on ast_diff
    for sym in indexer_mod._LAZY_AST_DIFF_EXPORTS:
        assert hasattr(ast_diff, sym), f"ast_diff missing lazy indexer export {sym}"

    # Languages package __init__ re-exports match base/registry
    for sym in lang_pkg.__all__:
        obj = getattr(lang_pkg, sym)
        canonical = getattr(lang_base, sym) if hasattr(lang_base, sym) else getattr(lang_registry, sym)
        assert obj is canonical

    # 3. Strict import boundaries & zero forbidden imports in languages/* and ast_diff_members.py
    forbidden_lang_prefixes = (
        "eidos.vcs",
        "eidos.cli",
        "eidos.portal",
        "eidos.core.index.ast_diff",
        "eidos.core.index.ast_diff_members",
        "eidos.core.index.ast.indexer",
        "eidos.core.index.ast.preprocess",
        "eidos.core.index.sync",
        "eidos.core.index.graph",
        "eidos.core.index.context",
        "eidos.core.index.http",
    )
    dag_modules: dict[str, Path] = {
        "eidos.core.index.ast.lexers": REPO_ROOT / "src/eidos/core/index/ast/lexers.py",
        "eidos.core.index.ast.signatures": REPO_ROOT / "src/eidos/core/index/ast/signatures.py",
        "eidos.core.index.ast.visibility": REPO_ROOT / "src/eidos/core/index/ast/visibility.py",
        "eidos.core.index.ast.preprocess": REPO_ROOT / "src/eidos/core/index/ast/preprocess.py",
        "eidos.core.index.ast.iac": REPO_ROOT / "src/eidos/core/index/ast/iac.py",
        "eidos.core.index.ast.indexer": REPO_ROOT / "src/eidos/core/index/ast/indexer.py",
        "eidos.core.index.ast_diff_members": REPO_ROOT / "src/eidos/core/index/ast_diff_members.py",
        "eidos.core.index.ast_diff": REPO_ROOT / "src/eidos/core/index/ast_diff.py",
    }
    for lf in lang_files:
        mod_name = "eidos.core.index.languages" if lf.name == "__init__.py" else f"eidos.core.index.languages.{lf.stem}"
        dag_modules[mod_name] = lf
        imports = _collect_resolved_eidos_imports(lf, mod_name)
        for imp in imports:
            for bad in forbidden_lang_prefixes:
                assert not (imp == bad or imp.startswith(f"{bad}.")), f"{mod_name} has forbidden import {imp}"

    members_imports = _collect_resolved_eidos_imports(
        dag_modules["eidos.core.index.ast_diff_members"], "eidos.core.index.ast_diff_members"
    )
    assert all(
        imp != "eidos.core.index.ast_diff" and not imp.startswith("eidos.core.index.ast_diff.")
        for imp in members_imports
    )

    adj: dict[str, set[str]] = {m: set() for m in dag_modules}
    for mod_name, py_file in dag_modules.items():
        for imp in _collect_resolved_eidos_imports(py_file, mod_name):
            if imp in dag_modules and imp != mod_name:
                adj[mod_name].add(imp)
    cycle = find_import_cycle(adj)
    assert cycle is None, f"Circular import detected: {' -> '.join(cycle)}"

    # 4. Zero direct SgRoot(...) calls across all owned language/ast_diff source files
    owned_src = [
        *lang_files,
        dag_modules["eidos.core.index.ast_diff"],
        dag_modules["eidos.core.index.ast_diff_members"],
    ]
    for src_file in owned_src:
        tree = ast.parse(src_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                is_sg = (isinstance(fn, ast.Name) and fn.id == "SgRoot") or (
                    isinstance(fn, ast.Attribute) and fn.attr == "SgRoot"
                )
                assert not is_sg, f"Direct SgRoot() call forbidden in {src_file.name}:{node.lineno}"

    # 5. Live import boundary check across repo specs
    boundary_errors, _ = evaluate_import_boundaries(REPO_ROOT / "eidos", repo_root=REPO_ROOT)
    assert not boundary_errors, f"Import boundary errors: {boundary_errors}"
    assert importlib.import_module("eidos.core.index.languages") is lang_pkg


def test_ast_diff_core_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover constant normalization, Rust/Python/TS boundary re-exports, and overload canonicalization branches."""
    # 1. Constant signature normalization (PHP define, generics, lifetimes, comments, quotes, operators)
    assert ast_diff._normalize_constant_signature_for_diff("") == ""
    assert ast_diff._normalize_constant_signature_for_diff("define('API_VER', '1.0')") == "define('API_VER')"
    assert (
        ast_diff._normalize_constant_signature_for_diff("define(value: 2, constant_name: 'API_VER')")
        == "define('API_VER')"
    )
    assert (
        ast_diff._normalize_constant_signature_for_diff('export const MAP: Record<string, "a\\"b"> /* c */ = { a: 1 };')
        == 'export const MAP: Record<string, "a\\"b"> /* c */'
    )
    assert ast_diff._normalize_constant_signature_for_diff("pub const TAG: &'static str = 'x';") == (
        "pub const TAG: &'static str"
    )
    assert ast_diff._normalize_constant_signature_for_diff("const FN = (a) => a == 1") == "const FN"
    assert ast_diff._normalize_constant_signature_for_diff("const CALL: Fn(int, int) = f(1, 2)") == (
        "const CALL: Fn(int, int)"
    )
    assert ast_diff._signature_changed("const X: int = 1", "const X: int = 2", kind="constant") is False
    assert ast_diff._signature_changed("const X: int = 1", "const X: str = 1", kind="constant") is True

    # 2. Overload parameter suffix edge cases (generics with quotes/escapes/lifetimes, unclosed parens)
    assert (
        ast_diff._extract_overload_param_suffix('fn parse<\'a, const S: &str = "a\\\\\\"b">(x: &\'a str)', "parse")
        == '<\'a, const S: &str = "a\\\\\\"b">(x: &\'a str)'
    )
    assert ast_diff._extract_overload_param_suffix("fn broken<T>(x: int", "broken") == "<T>"
    assert ast_diff._extract_overload_param_suffix("(int x) -> void", "missing") == "(int x)"

    # 3. Overload canonicalization with HTTP endpoints, duplicate param suffixes, and missing boundary maps
    old_map = {
        ("http_endpoint", "", "GET /api/v1"): "GET /api/v1",
        ("function", "", "run"): "fn run(x: int)",
        ("function", "", "run#2"): "fn run(x: int)",
        ("constant", "", "FLAG"): "const FLAG",
        ("constant", "", "FLAG#2"): "const FLAG",
    }
    new_map = {
        ("http_endpoint", "", "GET /api/v1"): "GET /api/v1",
        ("function", "", "run"): "fn run(x: int)",
    }
    diff = ast_diff.diff_symbol_maps(old_map, new_map)
    assert ("function", "", "run(x: int)#2") in diff.removed
    assert diff.boundary_removed == diff.removed

    # 4. Python __init__.py import_statement & __all__ boundary exports
    py_init = "__all__ = ['os_mod', 'sys', '_priv']\nimport os as os_mod\nimport sys.path\nimport _priv as _priv\n"
    py_b = ast_diff.boundary_symbol_map(py_init, "pkg/__init__.py")
    assert ("export", "", "os_mod") in py_b
    assert ("export", "", "sys") in py_b
    assert ("export", "", "_priv") in py_b

    # 5. Rust lib.rs pub use (bare, wildcard, scoped, alias, self, nested list) & pub mod + restricted mod exclusion
    rs_lib = (
        "pub use root_sym;\n"
        "pub use prelude::*;\n"
        "pub use net::Client;\n"
        "pub use net::Server as HttpServer;\n"
        "pub use codec::{self, Encoder, Decoder as Dec, sub::Frame, sub::*};\n"
        "pub mod router;\n"
        "mod private_mod { pub use hidden_sym; pub mod hidden_sub; }\n"
        "#[cfg(test)] mod tests { pub use test_sym; }\n"
        "use internal_only::Nope;\n"
    )
    rs_b = ast_diff.boundary_symbol_map(rs_lib, "src/lib.rs")
    for expected in (
        "root_sym",
        "prelude::*",
        "Client",
        "HttpServer",
        "codec",
        "Encoder",
        "Dec",
        "Frame",
        "codec::sub::*",
        "router",
    ):
        assert ("export", "", expected) in rs_b
    assert ("export", "", "hidden_sym") not in rs_b
    assert ("export", "", "hidden_sub") not in rs_b
    assert ("export", "", "test_sym") not in rs_b
    assert ("export", "", "Nope") not in rs_b

    # 6. Fail-closed parse error recovery in boundary_symbol_map (py, ts, rs) and non-AST diff_public_symbols
    assert ast_diff.diff_public_symbols("a", "b", "notes.txt") == ast_diff.PublicSymbolDiff()
    assert ast_diff.public_symbol_map(None, "a.py") == {}
    assert ast_diff.boundary_symbol_map(None, "a.py") == {}
    assert ast_diff.boundary_symbol_map("hello", "notes.txt") == {}
    assert ast_diff.has_structural_changes("same", "same", "a.py") == (False, [])

    def _boom(_src: str, _lang: str) -> object:
        raise RuntimeError("boom")

    monkeypatch.setattr(ast_diff, "parse_sg_root", _boom)
    assert isinstance(ast_diff.boundary_symbol_map("__all__ = ['x']\n", "pkg/__init__.py", _symbols=[]), dict)
    assert isinstance(ast_diff.boundary_symbol_map("export const x = 1;\n", "index.ts", _symbols=[]), dict)
    assert isinstance(ast_diff.boundary_symbol_map("pub use foo::Bar;\n", "src/lib.rs", _symbols=[]), dict)


def test_ast_diff_members_design_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover Vue defineProps comments/escapes, CSS url/EOF comments, balanced blocks, HTML/Svelte contracts, and parse errors."""
    # 1. Vue defineProps with nested generics, block/line comments, escaped strings in type & runtime args
    vue_props = (
        '<script setup lang="ts">\n'
        "const props = defineProps<\n"
        "  /* type comment */\n"
        "  // line comment\n"
        "  { label: 'a\\'b', items: Array<{ id: number }>, cb: () => void }\n"
        ">(\n"
        "  /* runtime comment */\n"
        "  // runtime line comment\n"
        "  { defaultLabel: 'x\\\"y', fn: (a) => a }\n"
        ");\n"
        "</script>\n"
    )
    extracted = ast_diff_members._extract_vue_define_props(vue_props)
    assert len(extracted) == 1
    assert "label" in extracted[0][0]
    assert "defaultLabel" in extracted[0][1]

    # 2. _balanced_block with escaped quotes and unclosed brace fallback
    assert ast_diff_members._balanced_block('{ content: "a\\"}b"; } tail', 0) == '{ content: "a\\"}b"; }'
    assert ast_diff_members._balanced_block("{ unclosed: 1", 0) == "{ unclosed: 1"

    # 3. CSS comment stripping: escaped quotes in url(), line comment at EOF without trailing newline
    stripped = ast_diff_members._strip_css_and_preproc_comments(
        ':root { --a: url("x\\"y"); --b: "k\\"v"; } // eof comment',
        allow_line_comments=True,
    )
    assert "eof comment" not in stripped
    assert 'url("x\\"y")' in stripped

    # 4. HTML and Svelte design classification
    html_old = '<!-- path="/ignored" --><a path="/home">Home</a>'
    html_new = '<!-- path="/changed-comment" --><a path="/dashboard">Home</a>'
    assert ast_diff.classify_design_changes(html_old, html_new, "index.html")[0] == "ui_contract"
    assert ast_diff.classify_design_changes("<div>a</div>", "<div>a</div>", "index.html") == ("body_only", [])

    svelte_old = '<script lang="ts">export let size = "md";</script><div>hi</div>'
    svelte_new = '<script lang="ts">export let size = "md"; export let tone = "primary";</script><div>hi</div>'
    assert ast_diff.classify_design_changes(svelte_old, svelte_new, "Badge.svelte")[0] == "ui_contract"

    # 5. Fail-closed parse error inside _extract_ui_contract
    def _boom(_src: str, _lang: str) -> object:
        raise RuntimeError("boom")

    monkeypatch.setattr(ast_diff_members, "parse_sg_root", _boom)
    contract = ast_diff_members._extract_ui_contract('export const path = "/v1";', ".tsx")
    assert contract["exports"] == set()
    assert "/v1" in contract["routes"]


# =============================================================================
# 2. SQL DDL, GFM Public Surface, OpenAPI, CLI & Boundary Ratchet Regressions
# =============================================================================


def test_sql_ddl_backslash_defaults_begin_context_deferrable_and_virtual_tables(tmp_path: Path) -> None:
    """SQL DDL parser handles DEFAULT '\\' NOT NULL, column/identifier `begin`, BEGIN [NOT] DEFERRABLE, and CREATE VIRTUAL TABLE."""
    # 1. PostgreSQL/SQLite trailing backslash followed by whitespace/operators must not swallow subsequent statements,
    #    while MySQL contraction escapes like `'it\'s CREATE TABLE spoof'` remain suppressed.
    sql_backslash = (
        "CREATE TABLE users (id INT, sep TEXT DEFAULT '\\' NOT NULL, cast_sep TEXT DEFAULT '\\'::text, "
        "concat_sep TEXT DEFAULT '\\'||'a', note VARCHAR(50) DEFAULT 'it\\'s CREATE TABLE spoof_mysql (x INT)');\n"
        "CREATE TABLE orders (id INT);\n"
    )
    bs_names = [name for name, _ in parse_sql_ddl_declarations(sql_backslash)]
    assert bs_names == ["users", "orders"]

    # 2. Identifier/column `begin` (ADD COLUMN begin, ADD begin, t.begin, comma/SET) must never bump begin_depth.
    sql_ident_begin = (
        "CREATE TABLE events (id INT);\n"
        "ALTER TABLE events ADD COLUMN begin TIMESTAMPTZ;\n"
        "ALTER TABLE events ADD begin TIMESTAMPTZ;\n"
        "SELECT t.begin, id, begin FROM events t;\n"
        "UPDATE events SET begin = NOW();\n"
        "CREATE TABLE invoices (id INT);\n"
    )
    assert [name for name, _ in parse_sql_ddl_declarations(sql_ident_begin)] == ["events", "invoices"]

    # 3. PostgreSQL BEGIN DEFERRABLE / BEGIN NOT DEFERRABLE transactions do not enter a compound block.
    sql_deferrable = (
        "BEGIN DEFERRABLE;\n"
        "CREATE TABLE accounts (id INT);\n"
        "COMMIT;\n"
        "BEGIN NOT DEFERRABLE;\n"
        "CREATE TABLE wallets (id INT);\n"
        "COMMIT;\n"
    )
    assert [name for name, _ in parse_sql_ddl_declarations(sql_deferrable)] == ["accounts", "wallets"]

    # 4. Routine/trigger BEGIN...END blocks still suppress internal temp tables even when `begin` appears as a column,
    #    and T-SQL GO resets block/routine state cleanly.
    sql_blocks = (
        "CREATE TRIGGER tr_events AFTER UPDATE OF begin ON events FOR EACH ROW BEGIN "
        "CREATE TABLE tmp_in_trig (id INT); END;\n"
        "CREATE TABLE after_trig (id INT);\n"
        "CREATE PROCEDURE sp_check() BEGIN SELECT t.begin FROM events t; CREATE TABLE tmp_in_proc (id INT); END;\n"
        "CREATE TABLE after_proc (id INT);\n"
        "CREATE PROCEDURE sp_go AS BEGIN CREATE TABLE tmp_in_go (id INT);\n"
        "GO\n"
        "CREATE VIRTUAL TABLE docs_fts USING fts5(title, body);\n"
        "CREATE VIRTUAL TABLE IF NOT EXISTS main.items_fts USING fts5(name);\n"
    )
    block_names = [name for name, _ in parse_sql_ddl_declarations(sql_blocks)]
    assert block_names == ["after_trig", "sp_check", "after_proc", "sp_go", "docs_fts", "main.items_fts"]

    # 5. End-to-end verify_sql_ddl_contract catches drift on tables after DEFAULT '\' NOT NULL and VIRTUAL tables.
    ddl_file = write_text(
        tmp_path / "schema.sql",
        "CREATE TABLE users (id INT, sep TEXT DEFAULT '\\' NOT NULL);\n"
        "CREATE TABLE orders (id INT);\n"
        "CREATE VIRTUAL TABLE docs_fts USING fts5(title, body);\n",
    )
    doc = make_contract_doc(tmp_path, "CTR-SQL-B6", "sql_ddl", "schema.sql", "# DB\n\n## Tables\n* `users`\n")
    rep = ValidationReport()
    verify_sql_ddl_contract(doc, ddl_file, rep)
    joined = "\n".join(rep.broken_references)
    assert "orders" in joined
    assert "docs_fts" in joined
    assert "'users'" not in joined


def test_gfm_table_escaped_pipe_with_backticks_public_surface_drift(tmp_path: Path) -> None:
    """iter_markdown_section_rows escapes pipes only outside backtick spans so Public Surface drift cannot hide behind `\\|`."""
    table_md = (
        "| Symbol | Description |\n"
        "| --- | --- |\n"
        "| `real_foo` \\| `phantom_bar` | Two symbols |\n"
        "| ``a ` b \\| c`` \\| `phantom_baz` | Multi-backtick |\n"
        "| `left \\| right` | Pipe inside code span |\n"
        "| unclosed`tick \\| tail | Unclosed backtick |\n"
        "| plain \\| pipe | No backticks |\n"
    )
    parsed_rows = [(raw_row, clean) for raw_row, clean, in_gfm, _ in iter_markdown_section_rows(table_md) if in_gfm]
    assert len(parsed_rows) == 6
    for raw_row, clean in parsed_rows:
        resplit = split_markdown_table_cells(raw_row)
        assert len(resplit) == 2, f"Row split into wrong column count: {raw_row!r} -> {resplit!r}"
        assert len(clean or []) == 2
    assert "`real_foo`" in split_markdown_table_cells(parsed_rows[1][0])[0]
    assert "`phantom_bar`" in split_markdown_table_cells(parsed_rows[1][0])[0]
    assert "``a ` b | c``" in split_markdown_table_cells(parsed_rows[2][0])[0]
    assert "`phantom_baz`" in split_markdown_table_cells(parsed_rows[2][0])[0]
    assert split_markdown_table_cells(parsed_rows[3][0])[0] == "`left | right`"

    # End-to-end PublicSurfaceValidator check.
    repo = tmp_path / "b7_repo"
    eidos_dir = repo / "eidos"
    write_text(repo / "src" / "mod.py", "def real_foo() -> int:\n    return 1\n")
    write_text(
        eidos_dir / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/\n---\n# Core\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "mod.md",
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\n"
        "container: CNT-CORE\nsource_path: src/mod.py\n---\n# Mod\n\n## Public Surface\n\n"
        "| Symbol | Description |\n"
        "| --- | --- |\n"
        "| `real_foo` \\| `phantom_bar` | Two symbols |\n",
    )
    rep = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    joined = "\n".join(rep.broken_references)
    assert "phantom_bar" in joined, f"Expected phantom_bar drift, got: {rep.broken_references}"
    assert "real_foo" not in joined


def test_openapi_column_binding_path_only_tables_subdelims_and_forward_ops(tmp_path: Path) -> None:
    """OpenAPI parity binds verbs to Method column, validates path-only tables, supports @/$/+ routes, and checks forward methods."""
    validator = ContractParityValidator()

    # 1. Description cells containing verb-like English words ("Options", "Delete", "Head", "Get", even "OPTIONS")
    #    must not trigger false-positive operations when a Method column is declared (or when title-cased without one).
    oa_verbs = write_text(
        tmp_path / "verbs.openapi.yaml",
        "openapi: '3.1.0'\ninfo:\n  title: Users\n  version: '1.0.0'\n"
        "paths:\n"
        "  /users/{id}:\n"
        "    get:\n"
        "      summary: Fetch user\n"
        "  /items/{id}:\n"
        "    get:\n"
        "      summary: Fetch item\n",
    )
    doc_verbs = make_contract_doc(
        tmp_path,
        "CTR-OAS-VERBS",
        "openapi",
        "verbs.openapi.yaml",
        "# Users API\n\n## Endpoints\n"
        "| Method | Path | Description |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/users/{id}` | Options |\n"
        "| `get` | `/users/{id}` | OPTIONS |\n\n"
        "| Action | Endpoint | Notes |\n"
        "| --- | --- | --- |\n"
        "| `GET` | `/items/{id}` | Delete |\n\n"
        "| File | Purpose |\n"
        "| --- | --- |\n"
        "| `/etc/app/config.yaml` | Config file |\n",
    )
    rep_verbs = ValidationReport()
    validator._verify_rest_openapi_contract(doc_verbs, oa_verbs, rep_verbs)
    assert rep_verbs.broken_references == [], rep_verbs.broken_references

    # 2. Path-only tables (`| Endpoint | Description |`) validate valid paths without spurious missing-method errors
    #    and catch phantom paths even when no HTTP verb column exists.
    doc_path_only = make_contract_doc(
        tmp_path,
        "CTR-OAS-PATH-ONLY",
        "openapi",
        "verbs.openapi.yaml",
        "# Users API\n\n## Endpoints\n"
        "| Endpoint | Description |\n"
        "| --- | --- |\n"
        "| `/users/{id}` | Options |\n"
        "| `/items/{id}` | Head |\n"
        "| `/ghost/deleted/endpoint` | Stale route |\n",
    )
    rep_path_only = ValidationReport()
    validator._verify_rest_openapi_contract(doc_path_only, oa_verbs, rep_path_only)
    joined_po = "\n".join(rep_path_only.broken_references)
    assert "/ghost/deleted/endpoint" in joined_po
    assert "OPTIONS" not in joined_po
    assert "HEAD" not in joined_po
    assert "OpenAPI operation" not in joined_po

    # 3. RFC-3986 sub-delims (@, $, +) in OpenAPI paths and reverse drift + lookbehind guard on `/@/users`.
    oa_subdelims = write_text(
        tmp_path / "subdelims.openapi.yaml",
        "openapi: '3.1.0'\ninfo:\n  title: Subdelims\n  version: '1.0.0'\n"
        "paths:\n"
        "  /users/@me:\n"
        "    get: {}\n"
        "  /api/$batch:\n"
        "    post: {}\n"
        "  /tags/a+b:\n"
        "    get: {}\n"
        "  /users:\n"
        "    get: {}\n",
    )
    doc_subdelims = make_contract_doc(
        tmp_path,
        "CTR-OAS-SUBDELIMS",
        "openapi",
        "subdelims.openapi.yaml",
        "# Subdelims API\n\n## Endpoints\n"
        "* `GET /users/@me`\n"
        "* `DELETE /users/@me`\n"
        "* `POST /api/$batch`\n"
        "* `GET /tags/a+b`\n"
        "* `GET /ghost/@deleted`\n"
        "* `POST /ghost/$batch`\n"
        "* `GET /ghost/a+b`\n"
        "Note: `/@/users` does not document root users.\n",
    )
    rep_sub = ValidationReport()
    validator._verify_rest_openapi_contract(doc_subdelims, oa_subdelims, rep_sub)
    joined_sub = "\n".join(rep_sub.broken_references)
    assert "DELETE /users/@me" in joined_sub
    assert "/ghost/@deleted" in joined_sub
    assert "/ghost/$batch" in joined_sub
    assert "/ghost/a+b" in joined_sub
    assert "OpenAPI path '/users'" in joined_sub
    assert "OpenAPI path '/users/@me'" not in joined_sub
    assert "OpenAPI path '/api/$batch'" not in joined_sub
    assert "OpenAPI path '/tags/a+b'" not in joined_sub

    # 4. Forward (method, path) checks catch omitted DELETE when GET is documented, while honoring servers base prefix
    #    and non-backtick headings / bold verbs.
    oa_fwd = write_text(
        tmp_path / "fwd.openapi.yaml",
        "openapi: '3.1.0'\ninfo:\n  title: Fwd\n  version: '1.0.0'\n"
        "servers:\n  - url: https://api.example.com/v1\n"
        "paths:\n"
        "  /:\n"
        "    get: {}\n"
        "    post: {}\n"
        "  /users/{id}:\n"
        "    get: {}\n"
        "    delete: {}\n",
    )
    doc_fwd_missing = make_contract_doc(
        tmp_path,
        "CTR-OAS-FWD-MISS",
        "openapi",
        "fwd.openapi.yaml",
        "# Fwd API\n\n## Endpoints\n| Method | Path |\n| --- | --- |\n| `GET` | `/v1/` |\n| `GET` | `/v1/users/{id}` |\n",
    )
    rep_fwd_miss = ValidationReport()
    validator._verify_rest_openapi_contract(doc_fwd_missing, oa_fwd, rep_fwd_miss)
    joined_fwd = "\n".join(rep_fwd_miss.broken_references)
    assert "OpenAPI operation 'DELETE /users/{id}'" in joined_fwd
    assert "OpenAPI operation 'POST /'" in joined_fwd
    assert "GET /users/{id}" not in joined_fwd

    doc_fwd_ok = make_contract_doc(
        tmp_path,
        "CTR-OAS-FWD-OK",
        "openapi",
        "fwd.openapi.yaml",
        "# Fwd API\n\n## Endpoints\n### GET /v1/\n**POST** `/v1/`\n### GET /v1/users/{id}\n**DELETE** `/v1/users/{id}`\n",
    )
    rep_fwd_ok = ValidationReport()
    validator._verify_rest_openapi_contract(doc_fwd_ok, oa_fwd, rep_fwd_ok)
    assert rep_fwd_ok.broken_references == [], rep_fwd_ok.broken_references

    # Un-delimited pipe row fallback resets table column bindings cleanly.
    doc_undelim = make_contract_doc(
        tmp_path,
        "CTR-OAS-UNDELIM",
        "openapi",
        "verbs.openapi.yaml",
        "# Users API\n\n| GET | `/users/{id}` | Options |\n| GET | `/items/{id}` | Head |\n",
    )
    rep_undelim = ValidationReport()
    validator._verify_rest_openapi_contract(doc_undelim, oa_verbs, rep_undelim)
    assert rep_undelim.broken_references == [], rep_undelim.broken_references


def test_polyglot_single_command_cli_flags_and_click_argparse_plain_prose(tmp_path: Path) -> None:
    """Single-command polyglot CLIs verify flags even with 0 subcommands; Click/argparse enforce parity on plain-prose bodies."""
    # 1. Single-command Rust Clap (`#[derive(Parser)]`) with flags and 0 subcommands
    rs_file = write_text(
        tmp_path / "rust_single" / "main.rs",
        "use clap::Parser;\n"
        "#[derive(Parser)]\n"
        "struct Cli {\n"
        "    #[arg(long)]\n"
        "    output_format: String,\n"
        "    #[arg(long)]\n"
        "    strict: bool,\n"
        "}\n",
    )
    rs_bad_doc = make_contract_doc(
        tmp_path,
        "CTR-RS-SINGLE",
        "cli_args",
        "rust_single/main.rs",
        "# Lint CLI\n\nSupports `--nonexistent-flag`.\n",
    )
    rs_bad_rep = ValidationReport()
    verify_polyglot_cli_contract(rs_bad_doc, rs_file, rs_bad_rep)
    joined_rs = "\n".join(rs_bad_rep.broken_references)
    assert "--output-format" in joined_rs
    assert "--strict" in joined_rs
    assert "--nonexistent-flag" in joined_rs

    rs_ok_doc = make_contract_doc(
        tmp_path,
        "CTR-RS-SINGLE-OK",
        "cli_args",
        "rust_single/main.rs",
        "# Lint CLI\n\nOptions: `--output-format`, `--strict`, `--help`.\nUnlike `--old-flag`, strict mode fails fast.\n",
    )
    rs_ok_rep = ValidationReport()
    verify_polyglot_cli_contract(rs_ok_doc, rs_file, rs_ok_rep)
    assert rs_ok_rep.broken_references == []

    # 2. Single-command Go, TS, and C# CLIs with flags only (0 subcommands)
    go_file = write_text(
        tmp_path / "go_single" / "flags.go",
        'package main\nfunc init() { rootCmd.Flags().String("config-path", "", "cfg") }\n',
    )
    ts_file = write_text(
        tmp_path / "ts_single" / "cli.ts",
        'program.option("--dry-run", "Dry run");\n',
    )
    cs_file = write_text(
        tmp_path / "cs_single" / "Program.cs",
        'var opt = new Option<string>("--output-dir");\n',
    )
    for doc_id, src_file, expected_flag in (
        ("CTR-GO-SINGLE", go_file, "--config-path"),
        ("CTR-TS-SINGLE", ts_file, "--dry-run"),
        ("CTR-CS-SINGLE", cs_file, "--output-dir"),
    ):
        bad_rep = ValidationReport()
        verify_polyglot_cli_contract(
            make_contract_doc(tmp_path, doc_id, "cli_args", src_file.name, "# CLI\nUses `--phantom-opt`.\n"),
            src_file,
            bad_rep,
        )
        joined = "\n".join(bad_rep.broken_references)
        assert expected_flag in joined
        assert "--phantom-opt" in joined

    # 3. Click and argparse contracts with plain-prose bodies (no ##, |, -, *, `) must still run forward checks
    click_file = write_text(
        tmp_path / "click_app.py",
        "import click\n\n@click.group()\ndef cli():\n    pass\n\n@cli.command()\ndef deploy():\n    pass\n",
    )
    click_prose_missing = make_contract_doc(
        tmp_path,
        "CTR-CLICK-PROSE",
        "cli_args",
        "click_app.py",
        "# Deploy CLI\n\nManages production releases without listing commands.\n",
    )
    click_rep = ValidationReport()
    verify_cli_contract_commands(click_prose_missing, click_file, click_rep)
    assert any("deploy" in err for err in click_rep.broken_references)

    click_prose_ok = make_contract_doc(
        tmp_path,
        "CTR-CLICK-PROSE-OK",
        "cli_args",
        "click_app.py",
        "# Deploy CLI\n\nRuns deploy for production releases.\n",
    )
    click_ok_rep = ValidationReport()
    verify_cli_contract_commands(click_prose_ok, click_file, click_ok_rep)
    assert click_ok_rep.broken_references == []

    # H1-only stub body still skips Click forward checks (preserving DLT-2026-049 compatibility)
    click_stub = make_contract_doc(tmp_path, "CTR-CLICK-STUB", "cli_args", "click_app.py", "# Click Stub\n")
    click_stub_rep = ValidationReport()
    verify_cli_contract_commands(click_stub, click_file, click_stub_rep)
    assert click_stub_rep.broken_references == []

    # argparse with plain-prose body
    arg_file = write_text(
        tmp_path / "arg_app.py",
        "import argparse\np = argparse.ArgumentParser()\ns = p.add_subparsers()\ns.add_parser('migrate')\n",
    )
    arg_prose_missing = make_contract_doc(
        tmp_path,
        "CTR-ARG-PROSE",
        "cli_args",
        "arg_app.py",
        "# Migration Tool\n\nUpdates database schemas.\n",
    )
    arg_rep = ValidationReport()
    verify_cli_contract_commands(arg_prose_missing, arg_file, arg_rep)
    assert any("migrate" in err for err in arg_rep.broken_references)


def test_boundary_valid_tiers_retired_filter_and_stale_ratchet_removal(tmp_path: Path) -> None:
    """Retired/deprecated containers are excluded from valid_tiers, and stale ratchets emit remove_entry with observed_imports=0."""
    # 1. Retired and deprecated container tiers must NOT pollute valid_tiers in validate_import_boundary_declarations.
    tier_repo = tmp_path / "tier_repo"
    tier_eidos = tier_repo / "eidos"
    write_text(tier_repo / "src" / "core" / "app.py", "def run() -> int:\n    return 1\n")
    write_text(tier_repo / "src" / "legacy" / "old.py", "def old() -> int:\n    return 0\n")
    write_text(tier_repo / "src" / "dep" / "dep.py", "def dep() -> int:\n    return 0\n")
    write_text(
        tier_eidos / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\ntier: custom_active\nsource_path: src/core/\n---\n# Core\n",
    )
    write_text(
        tier_eidos / "architecture" / "containers" / "retired.md",
        "---\ntype: tech/container\nid: CNT-RETIRED\ntitle: Retired\nstatus: retired\n"
        "container_type: library\nruntime: Python 3.12\ntier: ghost_tier\nsource_path: src/legacy/\n---\n# Retired\n",
    )
    write_text(
        tier_eidos / "architecture" / "containers" / "deprecated.md",
        "---\ntype: tech/container\nid: CNT-DEP\ntitle: Deprecated\nstatus: deprecated\n"
        "container_type: library\nruntime: Python 3.12\ntier: dep_tier\nsource_path: src/dep/\n---\n# Deprecated\n",
    )
    write_text(
        tier_eidos / "architecture" / "arch.md",
        "---\ntype: tech/architecture\nid: ARCH-MAIN\ntitle: Main\nstatus: active\n"
        "c4_context:\n  actors: []\n  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    custom_active:\n"
        "      deny: [ghost_tier, dep_tier]\n"
        "    ghost_tier:\n"
        "      deny: [custom_active]\n"
        "---\n# Main\n",
    )
    rep = SpecValidator().validate_directory(tier_eidos, check_import_boundaries=False)
    flat_errs = "\n".join(msg for msgs in rep.schema_errors.values() for msg in msgs)
    assert "unresolved tier 'ghost_tier'" in flat_errs
    assert "unresolved tier 'dep_tier'" in flat_errs
    assert "unresolved tier 'custom_active'" not in flat_errs

    # 2. Stale ratchets for retired/missing entities and explicitly allowed container/tier pairs emit remove_entry (observed_imports=0)
    #    even when non-violating couplings exist and exceed max_imports.
    ratchet_repo = tmp_path / "ratchet_repo"
    ratchet_eidos = ratchet_repo / "eidos"
    write_text(ratchet_repo / "src" / "ui" / "__init__.py", "")
    write_text(
        ratchet_repo / "src" / "ui" / "view.py",
        "from legacy.old import legacy_fn\n\ndef render() -> str:\n    return str(legacy_fn())\n",
    )
    write_text(ratchet_repo / "src" / "core" / "__init__.py", "")
    write_text(
        ratchet_repo / "src" / "core" / "svc.py",
        "from ui.view import render\n\ndef run() -> str:\n    return render()\n",
    )
    write_text(ratchet_repo / "src" / "legacy" / "__init__.py", "")
    write_text(ratchet_repo / "src" / "legacy" / "old.py", "def legacy_fn() -> int:\n    return 1\n")
    write_text(ratchet_repo / "src" / "gw" / "__init__.py", "")
    write_text(
        ratchet_repo / "src" / "gw" / "handler.py",
        "from core.svc import run\n\ndef handle() -> str:\n    return run()\n",
    )

    write_text(
        ratchet_eidos / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\ntier: core\nsource_path: src/core/\n"
        "import_boundary:\n  allow:\n    - CNT-UI\n---\n# Core\n",
    )
    write_text(
        ratchet_eidos / "architecture" / "containers" / "ui.md",
        "---\ntype: tech/container\nid: CNT-UI\ntitle: UI\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\ntier: presentation\nsource_path: src/ui/\n---\n# UI\n",
    )
    write_text(
        ratchet_eidos / "architecture" / "containers" / "gw.md",
        "---\ntype: tech/container\nid: CNT-GW\ntitle: GW\nstatus: active\n"
        "container_type: service\nruntime: Python 3.12\ntier: service\nsource_path: src/gw/\n---\n# GW\n",
    )
    write_text(
        ratchet_eidos / "architecture" / "containers" / "legacy.md",
        "---\ntype: tech/container\nid: CNT-LEGACY\ntitle: Legacy\nstatus: retired\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/legacy/\n---\n# Legacy\n",
    )
    write_text(
        ratchet_eidos / "architecture" / "arch.md",
        "---\ntype: tech/architecture\nid: ARCH-MAIN\ntitle: Main\nstatus: active\n"
        "c4_context:\n  actors: []\n  external_systems: []\n"
        "import_boundaries:\n"
        "  tier_rules:\n"
        "    service:\n"
        "      allow: [core]\n"
        "  ratchet_baseline:\n"
        "    - source: CNT-CORE\n"
        "      target: CNT-UI\n"
        "      max_imports: 1\n"
        "      reason: Old CNT allow migration\n"
        "    - source: CNT-GW\n"
        "      target: CNT-CORE\n"
        "      max_imports: 1\n"
        "      reason: Old tier allow migration\n"
        "    - source: CNT-UI\n"
        "      target: CNT-LEGACY\n"
        "      max_imports: 1\n"
        "      reason: Retired target\n"
        "    - source: CNT-MISSING\n"
        "      target: CNT-UI\n"
        "      max_imports: 2\n"
        "      reason: Deleted source\n"
        "---\n# Main\n",
    )
    idx = get_architectural_index(repo_root=ratchet_repo, eidos_dir=ratchet_eidos, force_new=True)
    try:
        idx.sync(force=True)
        violations, shrinks = evaluate_import_boundaries(ratchet_eidos, repo_root=ratchet_repo)
        assert violations == []
        by_pair = {(s["source"], s["target"]): s for s in shrinks}
        assert set(by_pair) == {
            ("CNT-CORE", "CNT-UI"),
            ("CNT-GW", "CNT-CORE"),
            ("CNT-UI", "CNT-LEGACY"),
            ("CNT-MISSING", "CNT-UI"),
        }
        for pair, entry in by_pair.items():
            assert entry["observed_imports"] == 0, f"Expected 0 for {pair}, got {entry}"
            assert entry["suggested_max_imports"] == 0, f"Expected 0 for {pair}, got {entry}"
            assert entry["action"] == "remove_entry", f"Expected remove_entry for {pair}, got {entry}"
    finally:
        idx.close()


# =============================================================================
# 3. Contract & DSL Fail-Closed Parsers (SQL, MCP, REST, Avro/GQL/Proto/Prisma, tRPC)
# =============================================================================


def test_mysql_escaped_quotes_and_pg_trailing_backslash(tmp_path: Path) -> None:
    """MySQL \\' literals never close prematurely while PG/SQLite trailing-backslash literals stay intact."""
    sql_comment = "CREATE TABLE t1 (msg VARCHAR(255) COMMENT 'Use \\'foo\\' here');\nCREATE TABLE t2 (id INT);\n"
    f1 = write_text(tmp_path / "s1.sql", sql_comment)
    r1 = ValidationReport()
    _validate_sql_ddl_file(make_contract_doc(tmp_path, "CTR-DB1", "sql_ddl", "s1.sql", ""), f1, r1)
    assert r1.broken_references == []
    assert [full for full, _ in parse_sql_ddl_declarations(sql_comment)] == ["t1", "t2"]

    # Paired MySQL literals with space after \' must not swallow intermediate tables (incl. \\ and '' after \')
    sql_paired = (
        "CREATE TABLE t1 (c1 TEXT COMMENT 'a \\' b', c2 TEXT COMMENT 'a \\', b', "
        "c3 TEXT COMMENT 'Use \\' or \\' here', c6 TEXT COMMENT 'a \\' b\\\\n''c');\n"
        "CREATE TABLE mid (id INT);\n"
        "CREATE TABLE t2 (c4 TEXT COMMENT 'c \\' d', c5 TEXT COMMENT 'tail \\' ');\n"
    )
    f2 = write_text(tmp_path / "s2.sql", sql_paired)
    r2 = ValidationReport()
    _validate_sql_ddl_file(make_contract_doc(tmp_path, "CTR-DB2", "sql_ddl", "s2.sql", ""), f2, r2)
    assert r2.broken_references == []
    assert [full for full, _ in parse_sql_ddl_declarations(sql_paired)] == ["t1", "mid", "t2"]

    # PG/SQLite trailing-backslash literals remain cleanly closed
    pg_cases = (
        "CREATE TABLE pg_t (a TEXT DEFAULT '\\' NOT NULL, b TEXT DEFAULT '\\'::text, c TEXT DEFAULT '\\'||'a');\n"
        "INSERT INTO pg_t VALUES ('C:\\', 'next');\n"
        "SELECT * FROM pg_t WHERE a = '\\' OR b = 'x';\n"
        "SELECT '\\' 'concat', '\\';\n"
        "CREATE TABLE pg_after (id INT);\n"
    )
    assert [full for full, _ in parse_sql_ddl_declarations(pg_cases)] == ["pg_t", "pg_after"]
    pg_strings = [
        t.text for t in tokenize_sql("SELECT '\\' NOT NULL, 'C:\\', 'next', 'Use \\'foo\\' here'") if t.kind == "string"
    ]
    assert pg_strings == ["\\", "C:\\", "next", "Use 'foo' here"]

    # O(N) guard on repeated backslash-quote + space sequences
    is_inst = "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    budget_s = 2.5 if is_inst else 0.5
    t0 = time.perf_counter()
    tokenize_sql("'\\' " * 5_000)
    tokenize_sql("'" + "\\' " * 5_000)
    assert time.perf_counter() - t0 < budget_s


def test_tsql_try_catch_without_outer_begin_and_case_operator_sanity(tmp_path: Path) -> None:
    """T-SQL END TRY followed by BEGIN CATCH stays scoped to the procedure; CASE -1 stays valid."""
    tsql = (
        "CREATE PROCEDURE dbo.sync_data AS\n"
        "BEGIN TRY\n"
        "  SELECT 1;\n"
        "END TRY\n"
        "BEGIN CATCH\n"
        "  CREATE TABLE #err_log (msg NVARCHAR(MAX));\n"
        "  CREATE TABLE dbo.temp_scratch (id INT);\n"
        "END CATCH;\n"
        "CREATE PROCEDURE dbo.sync_semi AS\n"
        "BEGIN TRY\n"
        "  SELECT 2;\n"
        "END TRY;\n"
        "BEGIN CATCH\n"
        "  CREATE TABLE #err_semi (id INT);\n"
        "END CATCH;\n"
        "BEGIN TRY\n"
        "  SELECT 3;\n"
        "END TRY\n"
        "BEGIN CATCH\n"
        "  CREATE TABLE #standalone_catch (id INT);\n"
        "END CATCH;\n"
        "CREATE TABLE dbo.real_orders (id INT);\n"
    )
    assert [full for full, _ in parse_sql_ddl_declarations(tsql)] == [
        "dbo.sync_data",
        "dbo.sync_semi",
        "dbo.real_orders",
    ]

    sql_file = write_text(
        tmp_path / "sync.sql",
        "CREATE PROCEDURE dbo.sync_data AS\n"
        "BEGIN TRY\nSELECT 1;\nEND TRY\n"
        "BEGIN CATCH\nCREATE TABLE #err_log (msg NVARCHAR(MAX));\nCREATE TABLE dbo.temp_scratch (id INT);\nEND CATCH;\n",
    )
    doc = make_contract_doc(tmp_path, "CTR-TSQL", "sql_ddl", "sync.sql", "# DB\n\n## Objects\n* `dbo.sync_data`\n")
    rep = ValidationReport()
    verify_sql_ddl_contract(doc, sql_file, rep)
    assert rep.broken_references == []

    # Valid CASE -1 WHEN -1 THEN 'a' END must keep balancing END cleanly
    case_sql = "CREATE PROCEDURE p() BEGIN SELECT CASE -1 WHEN -1 THEN 'a' END; END; CREATE TABLE orders (id INT);"
    assert [full for full, _ in parse_sql_ddl_declarations(case_sql)] == ["p", "orders"]


def test_python_mcp_syntax_error_fails_closed(tmp_path: Path) -> None:
    """Syntax-broken Python MCP server fails closed instead of silently returning zero errors."""
    broken_py = write_text(tmp_path / "server.py", "def broken(:\n    pass\n")
    doc = make_contract_doc(tmp_path, "CTR-MCP", "mcp", "server.py", "# MCP\n")
    rep = ValidationReport()
    verify_mcp_contract(doc, broken_py, rep)
    assert any("Invalid MCP specification_file" in e and "server.py" in e for e in rep.broken_references)

    valid_empty_py = write_text(tmp_path / "empty_server.py", "def helper():\n    return 1\n")
    rep_ok = ValidationReport()
    verify_mcp_contract(doc, valid_empty_py, rep_ok)
    assert rep_ok.broken_references == []


def test_rest_http_polyglot_syntax_errors_fail_closed(tmp_path: Path) -> None:
    """Syntax-broken .go, .rs, .java, .kt, .kts, and .cs REST controllers fail closed."""
    validator = ContractParityValidator()
    broken_samples = {
        "ctrl.go": "package main\nfunc broken( {",
        "ctrl.rs": "fn broken( {",
        "ctrl.java": "class Broken { void m() {",
        "ctrl.kt": "fun broken( {",
        "ctrl.kts": "fun broken( {",
        "ctrl.cs": "class Broken { void M( {",
    }
    for fname, src in broken_samples.items():
        p = write_text(tmp_path / fname, src)
        doc = make_contract_doc(tmp_path, f"CTR-{fname}", "rest_http", fname, "# API\n")
        rep = ValidationReport()
        validator._verify_rest_http_contract(doc, p, rep)
        assert any("Invalid REST HTTP specification_file" in e and fname in e for e in rep.broken_references), (
            f"Expected fail-closed syntax error for {fname}, got: {rep.broken_references}"
        )

    valid_samples = {
        "ok.go": "package main\nfunc ok() {}\n",
        "ok.rs": "fn ok() {}\n",
        "ok.java": "class Ok { void m() {} }\n",
        "ok.kt": "fun ok() {}\n",
        "ok.kts": "fun ok() {}\n",
        "ok.cs": "class Ok { void M() {} }\n",
    }
    for fname, src in valid_samples.items():
        p = write_text(tmp_path / fname, src)
        doc = make_contract_doc(tmp_path, f"CTR-{fname}", "rest_http", fname, "# API\n")
        rep = ValidationReport()
        validator._verify_rest_http_contract(doc, p, rep)
        assert rep.broken_references == [], f"Unexpected error on valid {fname}: {rep.broken_references}"


def test_dsl_lexical_and_delimiter_fail_closed(tmp_path: Path) -> None:
    """Malformed .avdl, .graphql, .proto, and .prisma fail closed on unclosed strings/comments/delimiters."""
    # 1. Avro .avdl
    for name, content, expect_sub in (
        ("garbage.avdl", "{{{ not valid avdl", "unclosed '{'"),
        ("unclosed.avdl", "protocol Broken {\n  record R {\n", "unclosed '{'"),
        ("unmatched.avdl", "protocol P { } }", "unmatched '}'"),
        ("cmt.avdl", "protocol P { /* unclosed", "unclosed block comment"),
        ("str.avdl", 'protocol P { @namespace("unterminated\n}', "unterminated string literal"),
        ("str_bs_eof.avdl", 'protocol P { @namespace("eof\\', "unterminated string literal"),
        ("bt.avdl", "protocol P { record `unterminated {} }", "unterminated quoted identifier"),
        ("bt_nl.avdl", "protocol P { record `unterminated\n{} }", "unterminated quoted identifier"),
    ):
        f = write_text(tmp_path / name, content)
        doc = make_contract_doc(tmp_path, "CTR-AVDL", "avro", name, "# Avro\n* `Broken`\n* `R`\n* `P`\n")
        rep = ValidationReport()
        verify_avro_contract(doc, f, rep)
        assert any("Invalid Avro specification_file" in e and expect_sub in e for e in rep.broken_references), (
            f"{name}: expected {expect_sub!r}, got {rep.broken_references}"
        )

    good_avdl = write_text(
        tmp_path / "good.avdl",
        '// header\n/* block */\n@namespace("com.acme\\"v1")\nprotocol Demo {\n  record `Item` { string `n``ame`; }\n}\n',
    )
    rep_avdl_ok = ValidationReport()
    verify_avro_contract(
        make_contract_doc(tmp_path, "CTR-AVDL-OK", "avro", "good.avdl", "# Avro\n* `Demo`\n* `Item`\n"),
        good_avdl,
        rep_avdl_ok,
    )
    assert rep_avdl_ok.broken_references == []

    # 2. GraphQL .graphql
    for name, content, expect_sub in (
        ("blk.graphql", '"""unterminated\ntype Query { hello: String }', "unterminated block string"),
        ("str.graphql", '"unterminated\ntype Query { hello: String }', "unterminated string literal"),
    ):
        f = write_text(tmp_path / name, content)
        rep = ValidationReport()
        res = _parse_graphql_file_checked(make_contract_doc(tmp_path, "CTR-GQL", "graphql", name, ""), f, rep)
        assert res is None
        assert any("Invalid GraphQL specification_file" in e and expect_sub in e for e in rep.broken_references)

    good_gql = write_text(
        tmp_path / "good.graphql",
        '# comment\n"""doc with \\""" escaped"""\ntype Query { hello: String }\n',
    )
    rep_gql_ok = ValidationReport()
    assert (
        _parse_graphql_file_checked(
            make_contract_doc(tmp_path, "CTR-GQL-OK", "graphql", "good.graphql", ""), good_gql, rep_gql_ok
        )
        is not None
    )
    assert rep_gql_ok.broken_references == []

    # 3. Protobuf .proto
    for name, content, expect_sub in (
        ("cmt.proto", 'syntax = "proto3";\n/* unclosed', "unclosed block comment"),
        ("dstr.proto", 'syntax = "proto3;\nmessage Foo {}', "unterminated string literal"),
        ("sstr.proto", "syntax = 'proto3;\nmessage Foo {}", "unterminated string literal"),
    ):
        f = write_text(tmp_path / name, content)
        rep = ValidationReport()
        res = _parse_proto_file_checked(make_contract_doc(tmp_path, "CTR-PROTO", "grpc", name, ""), f, rep)
        assert res is None
        assert any("Invalid Protobuf specification_file" in e and expect_sub in e for e in rep.broken_references)

    # 4. Prisma .prisma
    for name, content, expect_sub in (
        ("cmt.prisma", "model User { id Int }\n/* unclosed", "unclosed block comment"),
        ("str.prisma", 'model User { name String @default("unterminated) }', "unterminated string literal"),
        ("paren.prisma", "model User { id Int @default(autoincrement( }", "unclosed '('"),
    ):
        f = write_text(tmp_path / name, content)
        rep = ValidationReport()
        _validate_sql_ddl_file(make_contract_doc(tmp_path, "CTR-PRISMA", "sql_ddl", name, ""), f, rep)
        assert any("Invalid SQL/DDL specification_file" in e and expect_sub in e for e in rep.broken_references)


def test_trpc_var_bound_merge_routers_namespace(tmp_path: Path) -> None:
    """Variable identifiers bound to mergeRouters(...) resolve cleanly under parent router namespaces."""
    ts_nested = (
        "const aRouter = router({ getA: publicProcedure.query(() => 'a') });\n"
        "const bRouter = router({ getB: publicProcedure.query(() => 'b') });\n"
        "const combined = mergeRouters(aRouter, bRouter);\n"
        "export const appRouter = router({ v1: combined });\n"
    )
    assert _extract_trpc_file_procedures_ast(ts_nested, ".ts") == [("getA", "v1.getA"), ("getB", "v1.getB")]

    router_file = write_text(tmp_path / "router.ts", ts_nested)
    doc = make_contract_doc(
        tmp_path,
        "CTR-TRPC",
        "trpc",
        "router.ts",
        "# tRPC\n\n## Procedures\n| Procedure | Kind |\n| --- | --- |\n| `v1.getA` | query |\n| `v1.getB` | query |\n",
    )
    rep = ValidationReport()
    verify_trpc_contract(doc, router_file, rep)
    assert rep.broken_references == []

    # Chained mergeRouters + spread + shorthand + top-level mergeRouters
    ts_chained = (
        "const a = router({ pA: publicProcedure.query(() => 1) });\n"
        "const b = router({ pB: publicProcedure.query(() => 2) });\n"
        "const c = router({ pC: publicProcedure.query(() => 3) });\n"
        "const m1 = mergeRouters(a, b);\n"
        "const m2 = mergeRouters(m1, c);\n"
        "export const appRouter = router({ api: m2 });\n"
    )
    assert _extract_trpc_file_procedures_ast(ts_chained, ".ts") == [
        ("pA", "api.pA"),
        ("pB", "api.pB"),
        ("pC", "api.pC"),
    ]

    ts_spread = (
        "const a = router({ pA: publicProcedure.query(() => 1) });\n"
        "const b = router({ pB: publicProcedure.query(() => 2) });\n"
        "const combined = mergeRouters(a, b);\n"
        "export const appRouter = router({ ...combined });\n"
    )
    assert _extract_trpc_file_procedures_ast(ts_spread, ".ts") == [("pA", "pA"), ("pB", "pB")]

    ts_shorthand = (
        "const a = router({ pA: publicProcedure.query(() => 1) });\n"
        "const combined = mergeRouters(a);\n"
        "export const appRouter = router({ combined });\n"
    )
    assert _extract_trpc_file_procedures_ast(ts_shorthand, ".ts") == [("pA", "combined.pA")]


def test_auth_negation_precedence_and_websocket_contrast_clauses(tmp_path: Path) -> None:
    """Negated AllowAnonymous returns authorize, and WebSocket strips contrast clauses before auth parsing."""
    parse_auth = ContractParityValidator._parse_doc_auth_expectation
    assert parse_auth("| GET | /x | not AllowAnonymous |", "not AllowAnonymous") == ("authorize", (), ())
    assert parse_auth("| GET | /x | No AllowAnonymous |", "No AllowAnonymous") == ("authorize", (), ())
    assert parse_auth("| GET | /x | not [AllowAnonymous] |", "not [AllowAnonymous]") == ("authorize", (), ())
    assert parse_auth(
        '| GET | /x | [Authorize(Roles="Admin")] (not AllowAnonymous) |',
        '[Authorize(Roles="Admin")] (not AllowAnonymous)',
    ) == ("authorize", (), ("Admin",))
    assert parse_auth(
        '| GET | /x | [Authorize(Policy="Ops")] | not AllowAnonymous |',
        "not AllowAnonymous",
    ) == ("authorize", ("Ops",), ())
    assert parse_auth("| GET | /health | [AllowAnonymous] |", "[AllowAnonymous]") == ("allow_anonymous", (), ())

    hub_cs = write_text(
        tmp_path / "ChatHub.cs",
        "[Authorize]\npublic class ChatHub : Hub {\n  public Task SendMessage(string msg) => Task.CompletedTask;\n}\n",
    )
    ws_body = (
        "# Chat Hub\n\n## Methods\n"
        "| Method | Notes |\n| --- | --- |\n"
        "| `SendMessage` | Requires `[Authorize]` (not `[AllowAnonymous]`) |\n\n"
        "| Method | Auth |\n| --- | --- |\n"
        "| `SendMessage` | `[Authorize]` (unlike `[AllowAnonymous]`) |\n"
    )
    doc_ws = make_contract_doc(tmp_path, "CTR-WS", "websocket", "ChatHub.cs", ws_body)
    rep_ws = ValidationReport()
    verify_websocket_contract(doc_ws, hub_cs, rep_ws, parse_doc_auth=parse_auth)
    assert rep_ws.broken_references == []


# =============================================================================
# 4. SpecDelta Guardrails, Unified CommonMark Scanning & Memory Sanitization
# =============================================================================


def test_audit_delta_malformed_mutations_fail_closed(tmp_path: Path) -> None:
    """AuditEngine.audit_delta fails closed (status='ERROR', is_clean=False) on malformed mutations."""
    eidos_dir = tmp_path / "eidos"
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True)
    engine = AuditEngine(repo_root=tmp_path, eidos_dir=eidos_dir)

    for idx, mut_yaml in enumerate(
        ("mutations: null", "mutations: 42", 'mutations: "remove CMP-OLD"', 'mutations:\n  - "remove CMP-OLD"')
    ):
        dfile = write_text(
            deltas_dir / f"dlt-2026-90{idx}-bad.md",
            f"---\ntype: delta/mutation\nid: DLT-2026-90{idx}-BAD\ntitle: Bad\nstatus: proposed\n"
            f"intent:\n  kind: bug\n  motivation: Test.\n{mut_yaml}\n---\n# Bad\n",
        )
        res = engine.audit_delta(str(dfile))
        assert res.status == "ERROR"
        assert res.is_clean is False
        assert res.error_message and "mutations" in res.error_message


def test_delta_verifier_add_validates_utf8_and_frontmatter(tmp_path: Path) -> None:
    """op=='add' on path targets verifies UTF-8 and valid YAML frontmatter even without expect:."""
    eidos_dir = tmp_path / "eidos"
    cmp_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"
    cmp_dir.mkdir(parents=True)
    deltas_dir.mkdir(parents=True)

    # 1. Binary non-UTF-8 .md target
    (cmp_dir / "broken_bin.md").write_bytes(b"\xff\xfe\x00\x01binary garbage")
    write_text(
        deltas_dir / "dlt-2026-910-bin.md",
        "---\ntype: delta/mutation\nid: DLT-2026-910-BIN\ntitle: Add Bin\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Add spec.\n"
        "mutations:\n  - operation: add\n    target: architecture/components/broken_bin.md\n---\n# Add\n",
    )
    ok_bin, _msg, rep_bin = verify_delta_mutations(eidos_dir, "DLT-2026-910-BIN")
    assert ok_bin is False and rep_bin is not None
    assert rep_bin.mutations[0].verified is False and rep_bin.mutations[0].status == "UNMODIFIED"

    # 2. Invalid YAML frontmatter .md target
    write_text(cmp_dir / "broken_yaml.md", "---\ntype: tech/component\nid: [unclosed yaml\n---\n# Broken\n")
    write_text(
        deltas_dir / "dlt-2026-911-yaml.md",
        "---\ntype: delta/mutation\nid: DLT-2026-911-YAML\ntitle: Add Bad YAML\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Add spec.\n"
        "mutations:\n  - operation: add\n    target: architecture/components/broken_yaml.md\n---\n# Add\n",
    )
    ok_yaml, _msg, rep_yaml = verify_delta_mutations(eidos_dir, "DLT-2026-911-YAML")
    assert ok_yaml is False and rep_yaml is not None
    assert rep_yaml.mutations[0].verified is False and rep_yaml.mutations[0].status == "UNMODIFIED"

    # 3. Non-.md binary target
    (cmp_dir / "raw.yaml").write_bytes(b"\xff\xfe\x00\x01")
    write_text(
        deltas_dir / "dlt-2026-912-nonmd.md",
        "---\ntype: delta/mutation\nid: DLT-2026-912-NONMD\ntitle: Add Raw\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Add raw.\n"
        "mutations:\n  - operation: add\n    target: architecture/components/raw.yaml\n---\n# Add\n",
    )
    ok_nonmd, _msg, rep_nonmd = verify_delta_mutations(eidos_dir, "DLT-2026-912-NONMD")
    assert ok_nonmd is False and rep_nonmd is not None

    # 4. Valid UTF-8 spec with valid YAML frontmatter passes
    write_text(
        cmp_dir / "good.md",
        "---\ntype: tech/component\nid: CMP-GOOD\ntitle: Good\nstatus: active\ncontainer: CNT-X\n---\n# Good\n",
    )
    write_text(
        deltas_dir / "dlt-2026-913-good.md",
        "---\ntype: delta/mutation\nid: DLT-2026-913-GOOD\ntitle: Add Good\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Add good.\n"
        "mutations:\n  - operation: add\n    target: architecture/components/good.md\n---\n# Add\n",
    )
    ok_good, msg_good, rep_good = verify_delta_mutations(eidos_dir, "DLT-2026-913-GOOD")
    assert ok_good is True, msg_good
    assert rep_good is not None and rep_good.mutations[0].status == "FOUND"


def test_delta_expectations_scalar_list_correlation_and_null_projection(tmp_path: Path) -> None:
    """Scalar-list correlated selectors and single-key None projections on list-of-dicts work cleanly."""
    dummy = tmp_path / "cnt.md"
    fm_ok: dict[str, Any] = {
        "decisions": [
            {"id": "DEC-001", "status": "accepted", "superseded_by": None, "tags": ["alpha", "beta"]},
            {"id": "DEC-002", "status": "accepted", "superseded_by": None, "tags": ["gamma"]},
        ],
        "empty_list": [],
    }
    specs_ok = {"CNT-X": (dummy, "tech/container", fm_ok)}

    # 1. Multi-key correlated scalar-list expectation passes when every required ID satisfies sibling constraints
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.id": ["DEC-001", "DEC-002"], "decisions.status": "accepted"}}},
            "CNT-X",
            specs_ok,
            {},
        )
        is True
    )

    # Fails if one required ID fails the sibling constraint
    fm_mismatch: dict[str, Any] = {
        "decisions": [
            {"id": "DEC-001", "status": "accepted", "superseded_by": None},
            {"id": "DEC-002", "status": "proposed", "superseded_by": "DEC-003"},
        ]
    }
    specs_mm = {"CNT-X": (dummy, "tech/container", fm_mismatch)}
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.id": ["DEC-001", "DEC-002"], "decisions.status": "accepted"}}},
            "CNT-X",
            specs_mm,
            {},
        )
        is False
    )

    # List-valued field (tags) still enforces strict single-element correlation
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.id": "DEC-001", "decisions.tags": ["alpha", "gamma"]}}},
            "CNT-X",
            specs_ok,
            {},
        )
        is False
    )

    # 2. Single-key null expectation passes when all projected list-of-dicts elements are None/absent
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.superseded_by": None}}},
            "CNT-X",
            specs_ok,
            {},
        )
        is True
    )

    # Single-key null fails when any element has a non-None value, reporting frontmatter.decisions.superseded_by
    diag: list[str] = []
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"decisions.superseded_by": None}}},
            "CNT-X",
            specs_mm,
            {},
            diagnostics=diag,
        )
        is False
    )
    assert any("frontmatter.decisions.superseded_by" in d for d in diag)

    # Direct empty list is NOT None
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {"empty_list": None}}},
            "CNT-X",
            specs_ok,
            {},
        )
        is False
    )


def test_unified_commonmark_fences_comments_and_mermaid(tmp_path: Path) -> None:
    """<=3-space close-fence rule, list/blockquote-nested fences, and O(N) comment stripping stay accurate."""
    # CommonMark <=3-space fence-close rule
    assert is_matching_fence_close("```", "`", 3) is True
    assert is_matching_fence_close("   ```  ", "`", 3) is True
    assert is_matching_fence_close("    ```", "`", 3) is False
    assert is_matching_fence_close("\t```", "`", 3) is False
    assert is_matching_fence_close(" \t```", "`", 3) is False
    assert is_matching_fence_close("```", "", 3) is False
    assert is_matching_fence_close("```", "`", 0) is False

    # Mermaid extraction: list-nested fence and 4-space inner ``` never corrupt ~~~...~~~
    m1 = extract_mermaid_blocks("- ```mermaid\n  flowchart TD\n  ~~~A~~~ --> B\n  ```\n")
    assert len(m1) == 1 and "\\~~~" not in m1[0].code and "~~~A~~~ --> B" in m1[0].code

    m2 = extract_mermaid_blocks('```mermaid\nflowchart TD\n  A["```\n    ```\n~~~test~~~"] --> B\n```\n')
    assert len(m2) == 1 and "\\~~~" not in m2[0].code and "~~~test~~~" in m2[0].code

    # List continuation, ordered list, blockquote+bullet, tab bullet, thematic break, real bullet tilde span
    assert "\\~~~" not in neutralize_inline_tilde_spans("- item\n\n    ```mermaid\n    ~~~A~~~\n    ```\n")
    assert "\\~~~" not in neutralize_inline_tilde_spans("10. ```mermaid\n    ~~~A~~~\n    ```\n")
    assert "\\~~~" not in neutralize_inline_tilde_spans("> - ```mermaid\n>\n>   ~~~A~~~\n>   ```\n")
    assert "\\~~~" not in neutralize_inline_tilde_spans("-\t```mermaid\n \t~~~A~~~\n \t```\n")
    assert neutralize_inline_tilde_spans(">\t~~~strike~~~\n") == ">\t\\~~~strike~~~\n"
    assert neutralize_inline_tilde_spans("10x\n10.x\n-\n  ~~~strike~~~\n") == "10x\n10.x\n-\n  \\~~~strike~~~\n"
    assert neutralize_inline_tilde_spans("-     ~~~indented~~~\n") == "-     ~~~indented~~~\n"
    assert neutralize_inline_tilde_spans("> ```\n> ~~~in~~~\n\n~~~out~~~\n") == "> ```\n> ~~~in~~~\n\n\\~~~out~~~\n"
    assert neutralize_inline_tilde_spans("> ```\n> ~~~in~~~\n~~~out~~~\n") == "> ```\n> ~~~in~~~\n\\~~~out~~~\n"
    assert neutralize_inline_tilde_spans("- ```\n  ~~~in~~~\n~~~out~~~\n") == "- ```\n  ~~~in~~~\n\\~~~out~~~\n"
    assert neutralize_inline_tilde_spans("- ~~~strike~~~\n") == "- \\~~~strike~~~\n"
    assert neutralize_inline_tilde_spans("- - -\n~~~strike~~~\n") == "- - -\n\\~~~strike~~~\n"

    # strip_markdown_comments never swallows doc tail after <!-- inside bullet/blockquote/4-space fences
    bullet_comment_doc = "## Endpoints\n- `GET /users`\n- ```html\n  <!-- unclosed\n  ```\n- `GET /orders`\n"
    stripped_c = strip_markdown_comments(bullet_comment_doc)
    assert "- `GET /orders`" in stripped_c
    assert "<!-- unclosed" in stripped_c

    bq_comment_doc = "> ```html\n> <!-- unclosed\n> ```\nKeep tail\n"
    assert "Keep tail" in strip_markdown_comments(bq_comment_doc)

    # Backtick inside HTML comment and unclosed backtick before comment stay O(N) and accurate
    assert "`<!-- keep -->`" in strip_markdown_comments("A <!-- ` --> B `<!-- keep -->` C\n")
    assert strip_markdown_comments("A ` B <!-- drop --> C\n") == "A ` B  C\n"

    # strip_markdown_fenced_blocks strips bullet-nested, blockquote-nested, and 4-space-inner-``` fences
    nested_fences = (
        "Top\n"
        "> ```markdown\n> `DELETE /also-not-real`\n> ```\n"
        "- ```python\n  `ghost_fn()`\n  ```\n"
        "```markdown\n    ```\n`DELETE /ghost-inside-fence`\n```\n"
        "Bottom\n"
    )
    stripped_f = strip_markdown_fenced_blocks(nested_fences)
    assert "Top" in stripped_f and "Bottom" in stripped_f
    assert "DELETE /also-not-real" not in stripped_f
    assert "ghost_fn" not in stripped_f
    assert "DELETE /ghost-inside-fence" not in stripped_f

    # PublicSurfaceValidator & OpenAPI contract parity see zero phantom drift from nested/4-space fences
    spec_yaml = write_text(
        tmp_path / "openapi.yaml",
        "openapi: 3.1.0\ninfo:\n  title: Demo\n  version: 1.0.0\npaths:\n  /users:\n    get:\n      responses:\n        '200':\n          description: ok\n",
    )
    oa_doc = make_contract_doc(
        tmp_path,
        "CTR-OA",
        "rest_openapi",
        "openapi.yaml",
        "# API\n\n## Endpoints\n* `GET /users`\n\n> ```markdown\n> `DELETE /also-not-real`\n> ```\n\n"
        "```markdown\n    ```\n`DELETE /ghost-inside-fence`\n```\n",
    )
    oa_rep = ValidationReport()
    ContractParityValidator()._verify_rest_openapi_contract(oa_doc, spec_yaml, oa_rep)
    assert oa_rep.broken_references == []

    write_text(tmp_path / "mod.py", "def real_fn() -> int:\n    return 1\n")
    comp_doc = SpecDocument(
        file_path=tmp_path / "cmp.md",
        doc_type="tech/component",
        doc_id="CMP-DEMO",
        title="Demo",
        frontmatter={
            "type": "tech/component",
            "id": "CMP-DEMO",
            "title": "Demo",
            "status": "active",
            "container": "CNT-DEMO",
            "source_path": "mod.py",
        },
        body=(
            "# Demo\n\n## Public Surface\n- `real_fn()`\n\n"
            "## Examples\n- ```python\n  `ghost_fn()`\n  ```\n\n"
            "> ```python\n> `ghost_bq()`\n> ```\n\n"
            "```python\n    ```\n`ghost_4sp()`\n```\n"
        ),
    )
    ps_rep = ValidationReport()
    PublicSurfaceValidator()._verify_entity_public_surface(comp_doc, tmp_path, tmp_path, ps_rep)
    assert ps_rep.broken_references == []

    # Strictly O(N) performance check on adversarial parser.py inputs (INV-MARKDOWN-LINEAR-TIME-SCANNING)
    is_inst = "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    budget_s = 2.5 if is_inst else 0.35
    t0 = time.perf_counter()
    secs_many, _ = scan_markdown_h2_sections("````a\n" * 6 + "```\n~~~\n## Real\nBody\n")
    assert any(h == "Real" for h, _ in secs_many)
    scan_markdown_h2_sections("```a\n" * 4_000 + "## Real\nBody\n")
    strip_markdown_comments("` " * 6_000 + "<!-- x -->\n")
    neutralize_inline_tilde_spans("- " * 1_500 + "\n" * 1_500 + "~~~x~~~\n")
    assert time.perf_counter() - t0 < budget_s


def test_memory_sanitization_setext_space_tab_and_4space_fence(tmp_path: Path) -> None:
    """sanitize_memory_markdown_body & add_memory handle 1-2 char Setext, space+tab indents, and 4-space fences."""
    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir()

    for idx, guidance in enumerate(
        (
            "Summary\n==\nUse uv run pytest.",
            "Summary\n=\nUse uv run pytest.",
            "Summary\n--\nUse uv run pytest.",
            "Summary\n-\nUse uv run pytest.",
            "Step 1.\n\n \tindented via space+tab",
            "Step 1.\n\n  \tindented via two spaces+tab",
            "Step 1.\n\n   \tindented via three spaces+tab",
            "```markdown\n    ```\n<div>raw</div>\n```",
        )
    ):
        res = add_memory(eidos_dir, title=f"Mem {idx}", guidance=guidance, use_semantic=False)
        assert res["id"].startswith("MEM-")

    sanitized_fence = sanitize_memory_markdown_body("```markdown\n    ```\n<div>raw</div>\n```")
    assert sanitized_fence == "````markdown\n    ```\n<div>raw</div>\n````"

    sanitized_indented_fence = sanitize_memory_markdown_body("    ```python\n    x = 1\n    ```")
    assert sanitized_indented_fence == "```python\n    x = 1\n```"
