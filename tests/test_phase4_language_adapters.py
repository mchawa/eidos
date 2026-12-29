"""Comprehensive tests for Phase 4 LanguageAdapter package and ast_diff decomposition."""

from __future__ import annotations

import ast
import importlib
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from eidos.core.index import ast_diff, ast_diff_members
from eidos.core.index import languages as lang_pkg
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


def _collect_eidos_imports(py_file: Path, module_name: str) -> set[str]:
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


def _find_cycle(adj: dict[str, set[str]]) -> list[str] | None:
    state: dict[str, int] = {}
    stack: list[str] = []

    def _dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(adj.get(node, ())):
            if nxt not in adj:
                continue
            st = state.get(nxt, 0)
            if st == 1:
                return [*stack[stack.index(nxt) :], nxt]
            if st == 0:
                cyc = _dfs(nxt)
                if cyc is not None:
                    return cyc
        stack.pop()
        state[node] = 2
        return None

    for n in sorted(adj):
        if state.get(n, 0) == 0:
            cyc = _dfs(n)
            if cyc is not None:
                return cyc
    return None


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
        with pytest.raises(FrozenInstanceError):
            adapter.name = "mutated"  # type: ignore[misc]
        with pytest.raises(FrozenInstanceError):
            adapter.capabilities.ast_symbols = False  # type: ignore[misc]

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
    from eidos.core.index.ast import indexer as indexer_mod
    from eidos.core.spec.boundary_validator import evaluate_import_boundaries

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
        imports = _collect_eidos_imports(lf, mod_name)
        for imp in imports:
            for bad in forbidden_lang_prefixes:
                assert not (imp == bad or imp.startswith(f"{bad}.")), f"{mod_name} has forbidden import {imp}"

    members_imports = _collect_eidos_imports(
        dag_modules["eidos.core.index.ast_diff_members"], "eidos.core.index.ast_diff_members"
    )
    assert all(
        imp != "eidos.core.index.ast_diff" and not imp.startswith("eidos.core.index.ast_diff.")
        for imp in members_imports
    )

    adj: dict[str, set[str]] = {m: set() for m in dag_modules}
    for mod_name, py_file in dag_modules.items():
        for imp in _collect_eidos_imports(py_file, mod_name):
            if imp in dag_modules and imp != mod_name:
                adj[mod_name].add(imp)
    cycle = _find_cycle(adj)
    assert cycle is None, f"Circular import detected: {' -> '.join(cycle)}"

    # 4. Zero direct SgRoot(...) calls across all Phase 4 owned source files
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
