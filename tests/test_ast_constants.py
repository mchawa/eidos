"""Tests for polyglot public module constant and type alias indexing (DLT-2026-208)."""

from __future__ import annotations

import struct
from pathlib import Path

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast.preprocess import classify_python_module_constant_or_type
from eidos.core.index.ast_diff import _normalize_constant_signature_for_diff, diff_public_symbols
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import SCHEMA_VERSION
from eidos.core.index.graph.traversal import resolve_symbol_or_path_in_db
from eidos.core.spec.surface_validator import PUBLIC_SURFACE_EXTRACTOR_VERSION


def test_polyglot_public_module_constants_and_type_aliases_indexed(tmp_path: Path) -> None:
    """Verify INV-AST-PUBLIC-CONSTANTS-AND-TYPE-ALIASES across 9 languages, signature compaction, AST diffing, lookup, and non-destructive backfill."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 3
    idx = get_ast_indexer()

    # 1. Direct classifier unit coverage for Python constant/type rules (including nested annotation rejection)
    assert classify_python_module_constant_or_type("") is None
    assert classify_python_module_constant_or_type("X") is None
    assert classify_python_module_constant_or_type("__version__") is None
    assert classify_python_module_constant_or_type("_PRIVATE") is None
    assert classify_python_module_constant_or_type("_EXPORTED", py_dunder_all={"_EXPORTED"}) == "constant"
    assert classify_python_module_constant_or_type("TokenMap", "TypeAlias") == "type"
    assert classify_python_module_constant_or_type("TokenMap", "'typing.TypeAlias'") == "type"
    assert classify_python_module_constant_or_type("LIMIT", "typing_extensions.Final[int]") == "constant"
    assert classify_python_module_constant_or_type("LIMIT", '"Final[int]"') == "constant"
    assert classify_python_module_constant_or_type("helper", "list[Final]") is None
    assert classify_python_module_constant_or_type("helper", "dict[str, Final[int]]") is None
    assert classify_python_module_constant_or_type("helper", 'Annotated[int, "Final"]') is None
    assert classify_python_module_constant_or_type("helper", "dict[str, TypeAlias]") is None
    assert classify_python_module_constant_or_type("AST_LANGUAGE_MAP") == "constant"
    assert classify_python_module_constant_or_type("exported_name", py_dunder_all={"exported_name"}) == "constant"
    assert classify_python_module_constant_or_type("plain_var") is None

    # 2. Python extraction: UPPER_SNAKE_CASE, Final, TypeAlias, PEP 695 type, chained/tuple, top-level blocks, exclusions
    huge_entries = ",\n".join(f'    "ext_{i}": "lang_{i}_value"' for i in range(40))
    py_src = (
        "from typing import Final, TypeAlias, TYPE_CHECKING\n"
        f"HUGE_LANG_MAP = {{\n{huge_entries}\n}}\n"
        "MAX_RETRIES = 3\n"
        "CHAIN_A = CHAIN_B = 10\n"
        "TUPLE_A, TUPLE_B = 1, 2\n"
        "TIMEOUT: Final[int] = 30\n"
        "TokenMap: TypeAlias = dict[str, int]\n"
        "type Payload[T] = list[T]\n"
        "_PRIVATE_KEY = 'secret'\n"
        "__version__ = '1.0.0'\n"
        "plain_helper: list[Final] = []\n"
        "if TYPE_CHECKING:\n"
        "    COND_CONST = 'typed'\n"
        "try:\n"
        "    FALLBACK_LIMIT = 5\n"
        "except Exception:\n"
        "    FALLBACK_LIMIT = 1\n"
        'if __name__ != "__main__":\n'
        "    IMPORTED_CONST = 7\n"
        'if __name__ == "__main__":\n'
        "    MAIN_ONLY_CONST = 99\n"
        "else:\n"
        "    NON_MAIN_ELSE = 88\n"
        "class Box:\n"
        "    CLASS_CONST = 1\n"
        "def compute() -> int:\n"
        "    LOCAL_CONST = 7\n"
        "    return LOCAL_CONST\n"
    )
    py_syms = {s.name: s for s in idx.extract_symbols("src/py_mod.py", py_src)}
    assert py_syms["HUGE_LANG_MAP"].kind == "constant" and py_syms["HUGE_LANG_MAP"].is_public is True
    assert py_syms["HUGE_LANG_MAP"].is_boundary_export is False
    assert py_syms["HUGE_LANG_MAP"].signature is not None
    assert len(py_syms["HUGE_LANG_MAP"].signature) <= 200
    assert py_syms["HUGE_LANG_MAP"].signature.endswith("...")
    for cname in (
        "MAX_RETRIES",
        "CHAIN_A",
        "CHAIN_B",
        "TUPLE_A",
        "TUPLE_B",
        "TIMEOUT",
        "COND_CONST",
        "FALLBACK_LIMIT",
        "IMPORTED_CONST",
        "NON_MAIN_ELSE",
    ):
        assert py_syms[cname].kind == "constant" and py_syms[cname].parent_symbol is None
    assert py_syms["TokenMap"].kind == "type"
    assert py_syms["Payload"].kind == "type"
    for excluded in ("_PRIVATE_KEY", "__version__", "plain_helper", "MAIN_ONLY_CONST", "CLASS_CONST", "LOCAL_CONST"):
        assert excluded not in py_syms

    # Python explicit __all__ and __init__.py boundary exports
    py_all_src = (
        '__all__ = ["exported_cfg", "_explicit_priv", "PublicAlias"]\n'
        "exported_cfg = {'ok': True}\n"
        "_explicit_priv = 1\n"
        "type PublicAlias = int\n"
        "UNLISTED_CONST = 99\n"
        "type UnlistedAlias = str\n"
    )
    py_all_syms = {s.name: s for s in idx.extract_symbols("src/py_all.py", py_all_src)}
    assert (
        py_all_syms["exported_cfg"].kind,
        py_all_syms["exported_cfg"].is_public,
        py_all_syms["exported_cfg"].is_boundary_export,
    ) == ("constant", True, True)
    assert (py_all_syms["_explicit_priv"].kind, py_all_syms["_explicit_priv"].is_public) == ("constant", True)
    assert (py_all_syms["PublicAlias"].kind, py_all_syms["PublicAlias"].is_public) == ("type", True)
    assert "UNLISTED_CONST" not in py_all_syms
    assert "UnlistedAlias" not in py_all_syms

    # 3. Rust: pub const / pub static / pub type; exclude private RHS spoofs, cfg(test), private mods, block-nested, `_`
    rs_src = (
        "pub const RS_MAX_RETRIES: usize = 3;\n"
        'const RS_SECRET: &str = " pub const SPOOF";\n'
        "pub static RS_TIMEOUT: u64 = 30;\n"
        'static RS_HIDDEN: &str = " pub static SPOOF";\n'
        "pub type RsTokenMap = std::collections::HashMap<String, i32>;\n"
        "type RsPrivateAlias = i32;\n"
        "pub const _: () = ();\n"
        "pub const RS_BLOCK_OUTER: i32 = { pub const RS_BLOCK_INNER: i32 = 1; RS_BLOCK_INNER };\n"
        "pub mod pub_sub { pub const RS_PUB_MOD_CONST: i32 = 1; }\n"
        "mod priv_sub { pub const RS_PRIV_MOD_CONST: i32 = 1; }\n"
        "#[cfg(test)]\n"
        "pub mod tests { pub const RS_CFG_TEST_CONST: i32 = 1; }\n"
        "#[cfg(test)]\n"
        "pub const RS_CFG_TEST_ITEM: i32 = 1;\n"
        "struct S;\n"
        "impl S { const IMPL_CONST: i32 = 1; }\n"
        "pub fn run() { const LOCAL_RS: i32 = 1; }\n"
    )
    rs_syms = {s.name: s for s in idx.extract_symbols("src/lib.rs", rs_src)}
    assert (rs_syms["RS_MAX_RETRIES"].kind, rs_syms["RS_MAX_RETRIES"].is_public) == ("constant", True)
    assert (rs_syms["RS_TIMEOUT"].kind, rs_syms["RS_TIMEOUT"].is_public) == ("constant", True)
    assert (rs_syms["RS_BLOCK_OUTER"].kind, rs_syms["RS_PUB_MOD_CONST"].kind) == ("constant", "constant")
    assert (rs_syms["RsTokenMap"].kind, rs_syms["RsTokenMap"].is_public) == ("type", True)
    for excluded in (
        "RS_SECRET",
        "RS_HIDDEN",
        "RsPrivateAlias",
        "_",
        "RS_BLOCK_INNER",
        "RS_PRIV_MOD_CONST",
        "RS_CFG_TEST_CONST",
        "RS_CFG_TEST_ITEM",
        "IMPL_CONST",
        "LOCAL_RS",
    ):
        assert excluded not in rs_syms

    # 4. Go: const_spec / exported var_spec / type_alias; exclude unexported and function-local
    go_src = (
        "package cfg\n"
        "const (\n"
        "    GoMaxRetries = 3\n"
        "    goPrivateConst = 1\n"
        "    GoAlpha, GoBeta int = 1, 2\n"
        ")\n"
        "var GoDefaultTimeout = 30\n"
        "var goHiddenVar = 1\n"
        "type GoTokenMap = map[string]int\n"
        "type goPrivateAlias = int\n"
        "func Run() { const LocalGo = 1; var LocalVar = 2 }\n"
    )
    go_syms = {s.name: s for s in idx.extract_symbols("src/cfg.go", go_src)}
    assert (go_syms["GoMaxRetries"].kind, go_syms["GoMaxRetries"].is_public) == ("constant", True)
    assert (go_syms["GoAlpha"].kind, go_syms["GoBeta"].kind) == ("constant", "constant")
    assert (go_syms["GoDefaultTimeout"].kind, go_syms["GoDefaultTimeout"].is_public) == ("constant", True)
    assert (go_syms["GoTokenMap"].kind, go_syms["GoTokenMap"].is_public) == ("type", True)
    for excluded in ("goPrivateConst", "goHiddenVar", "goPrivateAlias", "LocalGo", "LocalVar"):
        assert excluded not in go_syms

    # 5. TypeScript / TSX: exported type_alias_declaration & variable bindings preserved
    ts_src = (
        "export const TS_MAX_RETRIES = 3;\n"
        "export type TsTokenMap = Record<string, number>;\n"
        "type TsPrivateAlias = string;\n"
        "const TS_PRIVATE = 1;\n"
    )
    ts_syms = {s.name: s for s in idx.extract_symbols("src/mod.tsx", ts_src)}
    assert ts_syms["TS_MAX_RETRIES"].is_public is True
    assert ts_syms["TsTokenMap"].is_public is True
    assert ts_syms["TsPrivateAlias"].is_public is False
    assert ts_syms["TS_PRIVATE"].is_public is False

    # 6. PHP: const_declaration, define() positional & PHP 8 named args, PHPDoc, validation, comment stripping
    php_huge = ", ".join(f"'k{i}' => 'val_{i}_padding'" for i in range(30))
    php_src = (
        "<?php\n"
        "namespace App\\Cfg;\n"
        "const PHP_MAX_RETRIES = 3;\n"
        f"const PHP_HUGE_MAP = [{php_huge}];\n"
        "/** Public API version constant. */\n"
        'define(/* a, b */ "PHP_API_VERSION", "2.0");\n'
        'define(value: "BAD_NAME", constant_name: "PHP_NAMED_CONST");\n'
        'define(value: "NO_NAME_ARG");\n'
        'define("ONLY_ONE_ARG");\n'
        'define("not valid name!", 1);\n'
        'define("PHP_API_VERSION", "dup");\n'
        'other_call("IGNORED", 1);\n'
        f'define("PHP_HUGE_DEF", "{("x" * 240)}");\n'
        'define("_PHP_SECRET", "hidden");\n'
        'function boot() { define("LOCAL_PHP_CONST", 1); }\n'
    )
    php_syms = {s.name: s for s in idx.extract_symbols("src/cfg.php", php_src)}
    assert php_syms["App\\Cfg\\PHP_MAX_RETRIES"].kind == "constant"
    assert php_syms["App\\Cfg\\PHP_HUGE_MAP"].signature is not None
    assert len(php_syms["App\\Cfg\\PHP_HUGE_MAP"].signature) <= 200
    assert php_syms["PHP_API_VERSION"].kind == "constant" and php_syms["PHP_API_VERSION"].is_public is True
    assert (
        php_syms["PHP_API_VERSION"].docstring is not None
        and "Public API version" in php_syms["PHP_API_VERSION"].docstring
    )
    assert "/*" not in (php_syms["PHP_API_VERSION"].signature or "")
    assert php_syms["PHP_NAMED_CONST"].kind == "constant" and php_syms["PHP_NAMED_CONST"].is_public is True
    assert php_syms["PHP_HUGE_DEF"].signature is not None and len(php_syms["PHP_HUGE_DEF"].signature) <= 200
    for excluded in ("BAD_NAME", "ONLY_ONE_ARG", "not valid name!", "IGNORED", "_PHP_SECRET", "LOCAL_PHP_CONST"):
        assert excluded not in php_syms

    # 7. Ruby: top-level & nested module constants; qualified private_constant isolation
    rb_src = (
        "RB_MAX_RETRIES = 3\n"
        "module RbCfg\n"
        '  RB_API_VERSION = "1.0"\n'
        '  RB_SECRET_SYM = "x"\n'
        '  RB_SECRET_STR = "y"\n'
        "  private_constant :RB_SECRET_SYM\n"
        '  private_constant "RB_SECRET_STR"\n'
        "  def run\n"
        "    x = 1\n"
        "  end\n"
        "end\n"
        "module ModA\n"
        "  module Inner\n"
        "    SCOPED_X = 1\n"
        "    private_constant :SCOPED_X\n"
        "  end\n"
        "end\n"
        "module ModB\n"
        "  module Inner\n"
        "    SCOPED_X = 2\n"
        "  end\n"
        "end\n"
    )
    rb_syms = {(s.parent_symbol, s.name): s for s in idx.extract_symbols("src/cfg.rb", rb_src)}
    assert rb_syms[(None, "RB_MAX_RETRIES")].kind == "constant"
    assert rb_syms[("RbCfg", "RB_API_VERSION")].kind == "constant"
    assert ("RbCfg", "RB_SECRET_SYM") not in rb_syms
    assert ("RbCfg", "RB_SECRET_STR") not in rb_syms
    assert ("ModA::Inner", "SCOPED_X") not in rb_syms
    assert rb_syms[("ModB::Inner", "SCOPED_X")].kind == "constant"

    # 8. Kotlin: top-level val & typealias (with annotations containing `=`); exclude lambdas, getters, anonymous objects
    kt_src = (
        "const val KT_MAX_RETRIES = 3\n"
        '@Deprecated(message = "old")\n'
        "val KT_ANNOTATED = 9\n"
        'val KT_MODE = "internal"\n'
        "var KT_MUTABLE = 1\n"
        "val KT_LAMBDA_HOLDER = { val innerLambdaVal = 1; innerLambdaVal }\n"
        "val KT_GETTER_PROP: Int\n"
        "    get() { val localInGetter = 1; return localInGetter }\n"
        "val KT_ANON_OBJ = object : Any() { val memberInObj = 1 }\n"
        "private val KT_SECRET = 1\n"
        "internal val KT_INTERNAL = 2\n"
        "typealias KtTokenMap = Map<String, Int>\n"
        "private typealias KtHidden = String\n"
        "class KtBox { val memberVal = 1 }\n"
        "fun ktRun() { val localVal = 1 }\n"
    )
    kt_syms = {s.name: s for s in idx.extract_symbols("src/cfg.kt", kt_src)}
    assert (kt_syms["KT_MAX_RETRIES"].kind, kt_syms["KT_MAX_RETRIES"].is_public) == ("constant", True)
    assert (kt_syms["KT_ANNOTATED"].kind, kt_syms["KT_ANNOTATED"].is_public) == ("constant", True)
    assert (kt_syms["KT_MODE"].kind, kt_syms["KT_MODE"].is_public) == ("constant", True)
    assert (kt_syms["KtTokenMap"].kind, kt_syms["KtTokenMap"].is_public) == ("type", True)
    for excluded in (
        "KT_MUTABLE",
        "innerLambdaVal",
        "localInGetter",
        "memberInObj",
        "KT_SECRET",
        "KT_INTERNAL",
        "KtHidden",
        "memberVal",
        "localVal",
    ):
        assert excluded not in kt_syms

    # 9. Swift: top-level let (annotations, multi-binding, tuple patterns) & typealias; exclude computed var & closures
    swift_src = (
        "public let SWIFT_MAX_RETRIES = 3\n"
        '@available(*, message: "a=b")\n'
        "public let SWIFT_ATTR_LET = 4\n"
        "public let SWIFT_MULTI_A = 1, SWIFT_MULTI_B = 2\n"
        "public let (SWIFT_TUP_A, SWIFT_TUP_B) = (1, 2)\n"
        'public let SWIFT_TAG = "private"\n'
        "public var SWIFT_COMPUTED: Int { let localInComputed = 1; return localInComputed }\n"
        "public let SWIFT_CLOSURE = { let innerClosureLet = 1; return innerClosureLet }()\n"
        "private let SWIFT_SECRET = 1\n"
        "fileprivate let SWIFT_FILE_SECRET = 2\n"
        "internal let SWIFT_INTERNAL = 3\n"
        "public typealias SwiftTokenMap = [String: Int]\n"
        "private typealias SwiftHidden = String\n"
        "struct SwiftBox { let prop = 1 }\n"
        "func swiftRun() { let localLet = 1 }\n"
    )
    swift_syms = {s.name: s for s in idx.extract_symbols("src/cfg.swift", swift_src)}
    for cname in (
        "SWIFT_MAX_RETRIES",
        "SWIFT_ATTR_LET",
        "SWIFT_MULTI_A",
        "SWIFT_MULTI_B",
        "SWIFT_TUP_A",
        "SWIFT_TUP_B",
        "SWIFT_TAG",
        "SWIFT_CLOSURE",
    ):
        assert (swift_syms[cname].kind, swift_syms[cname].is_public) == ("constant", True)
    assert (swift_syms["SwiftTokenMap"].kind, swift_syms["SwiftTokenMap"].is_public) == ("type", True)
    for excluded in (
        "SWIFT_COMPUTED",
        "localInComputed",
        "innerClosureLet",
        "SWIFT_SECRET",
        "SWIFT_FILE_SECRET",
        "SWIFT_INTERNAL",
        "SwiftHidden",
        "prop",
        "localLet",
    ):
        assert excluded not in swift_syms

    # 10. C and C++: const/constexpr, const pointer, multi-declarator typedef (no source-type spoof), named vs anon namespace, no out-of-line static
    c_src = (
        "const int C_MAX_RETRIES = 3;\n"
        'const char *C_LABEL = "static";\n'
        "char *const C_CONST_PTR = 0;\n"
        "const int C_MULTI_A = 1, C_MULTI_B = 2;\n"
        "static const int C_SECRET = 1;\n"
        "const char *c_proto(void);\n"
        "typedef unsigned long CUserId;\n"
        "typedef SourceType CAliasOne, *CAliasTwo;\n"
        "void c_run(void) { const int local_c = 1; }\n"
    )
    c_syms = {s.name: s for s in idx.extract_symbols("src/cfg.c", c_src)}
    for cname in ("C_MAX_RETRIES", "C_LABEL", "C_CONST_PTR", "C_MULTI_A", "C_MULTI_B"):
        assert (c_syms[cname].kind, c_syms[cname].is_public) == ("constant", True)
    for tname in ("CUserId", "CAliasOne", "CAliasTwo"):
        assert (c_syms[tname].kind, c_syms[tname].is_public) == ("type", True)
    assert c_syms["c_proto"].kind == "function"
    for excluded in ("C_SECRET", "SourceType", "local_c"):
        assert excluded not in c_syms

    cpp_src = (
        "constexpr int CPP_MAX_RETRIES = 42;\n"
        "static constexpr int CPP_SECRET = 1;\n"
        "using CppTokenMap = int;\n"
        "typedef long CppUserId;\n"
        "namespace NamedNs { constexpr int CPP_NS_CONST = 5; }\n"
        "namespace { constexpr int CPP_ANON_CONST = 6; }\n"
        "const int Foo::OUT_OF_LINE = 9;\n"
        "class CppBox { static constexpr int MEMBER_C = 1; };\n"
        "void cpp_run() { constexpr int local_cpp = 1; }\n"
    )
    cpp_syms = {s.name: s for s in idx.extract_symbols("src/cfg.cpp", cpp_src)}
    assert (cpp_syms["CPP_MAX_RETRIES"].kind, cpp_syms["CPP_MAX_RETRIES"].is_public) == ("constant", True)
    assert (cpp_syms["CPP_NS_CONST"].kind, cpp_syms["CPP_NS_CONST"].is_public) == ("constant", True)
    assert (cpp_syms["CppTokenMap"].kind, cpp_syms["CppTokenMap"].is_public) == ("type", True)
    assert (cpp_syms["CppUserId"].kind, cpp_syms["CppUserId"].is_public) == ("type", True)
    for excluded in ("CPP_SECRET", "CPP_ANON_CONST", "OUT_OF_LINE", "MEMBER_C", "local_cpp"):
        assert excluded not in cpp_syms

    # 11. AST diff: constant value tweaks (including Rust lifetimes, comments, Go raw strings, PHP named args, C++ templates) vs structural changes
    assert _normalize_constant_signature_for_diff("") == ""
    assert _normalize_constant_signature_for_diff(r'DEFAULT_RATE = "a\"=b"') == "DEFAULT_RATE"
    assert _normalize_constant_signature_for_diff("const TAG = `raw\\`") == "const TAG"
    assert _normalize_constant_signature_for_diff("const FOO = (1 + 2)") == "const FOO"
    assert _normalize_constant_signature_for_diff('define("API_VER", "1,2")') == 'define("API_VER")'
    assert (
        _normalize_constant_signature_for_diff('define(value: "1,2", constant_name: "API_VER")') == 'define("API_VER")'
    )
    assert _normalize_constant_signature_for_diff("extern const int MAX;") == "extern const int MAX;"
    assert _normalize_constant_signature_for_diff("constexpr Foo<int, T=1> X = {};") == "constexpr Foo<int, T=1> X"
    assert not diff_public_symbols("DEFAULT_RATE = 10\n", "DEFAULT_RATE = 20\n", "src/a.py")
    assert not diff_public_symbols(
        'pub const GREETING: &\'static str = "hello";\n',
        'pub const GREETING: &\'static str = "world";\n',
        "src/lib.rs",
    )
    assert diff_public_symbols(
        "const /* a = 1 */ int X = 1;\n",
        "const /* a = 1 */ long X = 1;\n",
        "src/a.c",
    ).changed == [("constant", "", "X")]
    assert diff_public_symbols(
        "const int A = 1, *B = 0;\n",
        "const int A = 1, B = 0;\n",
        "src/a.c",
    ).changed == [("constant", "", "B")]
    assert diff_public_symbols("DEFAULT_RATE: int = 10\n", "DEFAULT_RATE: float = 10.0\n", "src/a.py").changed == [
        ("constant", "", "DEFAULT_RATE")
    ]
    assert diff_public_symbols("type UserId = int\n", "type UserId = str\n", "src/a.py").changed == [
        ("type", "", "UserId")
    ]
    assert not diff_public_symbols(
        '<?php\ndefine(/* a, b */ "API_VER", "1.0");\n',
        '<?php\ndefine(/* a, b */ "API_VER", "2.0");\n',
        "src/a.php",
    )
    assert not diff_public_symbols(
        '<?php\ndefine(value: "1.0", constant_name: "API_VER");\n',
        '<?php\ndefine(value: "2.0", constant_name: "API_VER");\n',
        "src/a.php",
    )

    # 12. End-to-end SQLite index, find_symbol, qualified Ruby/PHP resolution, task context, and non-destructive backfill
    repo = tmp_path / "polyglot_const_repo"
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (repo / "src").mkdir(parents=True)

    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-CONST\ntitle: Const Repo\nstatus: active\nversion: 1.0.0\n---\n= Const Repo\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Polyglot\nsource_path: src\n---\n= App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "polyglot.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-POLYGLOT\ntitle: Polyglot Config\ncontainer: CNT-APP\n"
        "status: active\nsource_path:\n"
        "  - src/py_mod.py\n  - src/lib.rs\n  - src/cfg.go\n  - src/mod.tsx\n"
        "  - src/cfg.php\n  - src/cfg.rb\n  - src/cfg.kt\n  - src/cfg.swift\n  - src/cfg.cpp\n"
        "---\n= Polyglot Config\n",
        encoding="utf-8",
    )
    for rel, body in (
        ("src/py_mod.py", py_src),
        ("src/lib.rs", rs_src),
        ("src/cfg.go", go_src),
        ("src/mod.tsx", ts_src),
        ("src/cfg.php", php_src),
        ("src/cfg.rb", rb_src),
        ("src/cfg.kt", kt_src),
        ("src/cfg.swift", swift_src),
        ("src/cfg.cpp", cpp_src),
    ):
        (repo / rel).write_text(body, encoding="utf-8")

    graph = ArchitecturalIndex(eidos_dir=eidos_dir)
    try:
        graph.sync()
        for sym_name, expected_kind in (
            ("HUGE_LANG_MAP", "constant"),
            ("TokenMap", "type"),
            ("Payload", "type"),
            ("RS_MAX_RETRIES", "constant"),
            ("RsTokenMap", "type"),
            ("GoMaxRetries", "constant"),
            ("GoTokenMap", "type"),
            ("PHP_API_VERSION", "constant"),
            ("PHP_NAMED_CONST", "constant"),
            ("RB_API_VERSION", "constant"),
            ("KT_MAX_RETRIES", "constant"),
            ("KtTokenMap", "type"),
            ("SWIFT_MAX_RETRIES", "constant"),
            ("SwiftTokenMap", "type"),
            ("CPP_MAX_RETRIES", "constant"),
            ("CppTokenMap", "type"),
        ):
            hits = graph.find_symbol(sym_name)
            assert any(h["symbol"] == sym_name and h["kind"] == expected_kind for h in hits), (
                f"Expected {sym_name} ({expected_kind}) in find_symbol hits: {hits}"
            )

        # Qualified Ruby module constant resolves with exact kind='constant' and non-None location (never bogus 'method')
        rb_q_hits = graph.find_symbol("RbCfg::RB_API_VERSION")
        assert any(
            h["symbol"] == "RbCfg::RB_API_VERSION" and h["kind"] == "constant" and h["location"] is not None
            for h in rb_q_hits
        ), rb_q_hits
        rb_bare_hits = graph.find_symbol("RB_API_VERSION")
        assert not any(h["kind"] == "method" for h in rb_bare_hits), rb_bare_hits

        conn = graph._get_connection()
        q_hits = resolve_symbol_or_path_in_db(conn, "RbCfg::RB_API_VERSION")
        assert any(
            h["entity_id"] == "CMP-POLYGLOT" and h["symbol"] == "RbCfg::RB_API_VERSION" and h["kind"] == "constant"
            for h in q_hits
        ), q_hits

        # Index status counts constants and types under their own kinds
        status = graph.get_index_status()
        assert status["ast"]["symbols_by_kind"].get("constant", 0) > 0
        assert status["ast"]["symbols_by_kind"].get("type", 0) > 0

        # Task context lookup resolves newly indexed constants & type aliases via specs_fts.symbols
        ctx = graph.get_tiered_context_slice(task="HUGE_LANG_MAP RsTokenMap", tier="guardrails")
        assert any(e["id"] == "CMP-POLYGLOT" for e in ctx.components)

        # Non-destructive ast_constants_indexed backfill preserves warm spec_embeddings without bumping SCHEMA_VERSION
        warm_blob = struct.pack("<4f", 0.25, 0.5, 0.75, 1.0)
        conn.execute(
            """
            INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding)
            VALUES ('CMP-POLYGLOT', 'deadbeef', 'test-model', ?);
            """,
            (warm_blob,),
        )
        conn.execute("DELETE FROM metadata WHERE key = 'ast_constants_indexed';")
        conn.execute("DELETE FROM code_symbols WHERE kind IN ('constant', 'type');")
        conn.commit()
        graph._last_synced_check = 0.0

        dirty, _, _ = graph.is_dirty()
        assert dirty is True

        graph.sync()
        schema_row = conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()
        assert schema_row is not None and schema_row[0] == SCHEMA_VERSION
        backfill_row = conn.execute("SELECT value FROM metadata WHERE key = 'ast_constants_indexed';").fetchone()
        assert backfill_row is not None and backfill_row[0] == "1"

        emb_row = conn.execute(
            "SELECT model_id, content_sha256, embedding FROM spec_embeddings WHERE entity_id = 'CMP-POLYGLOT';"
        ).fetchone()
        assert emb_row is not None
        assert emb_row["model_id"] == "test-model"
        assert emb_row["content_sha256"] == "deadbeef"
        assert bytes(emb_row["embedding"]) == warm_blob

        assert any(
            h["symbol"] == "HUGE_LANG_MAP" and h["kind"] == "constant" for h in graph.find_symbol("HUGE_LANG_MAP")
        )
        assert any(h["symbol"] == "RsTokenMap" and h["kind"] == "type" for h in graph.find_symbol("RsTokenMap"))
        dirty_after, _, _ = graph.is_dirty()
        assert dirty_after is False
    finally:
        graph.close()
